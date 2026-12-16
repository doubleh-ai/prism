"""Bounded stateless model tasks through the native direct Messages transport.

No tools, subprocesses, sessions, skills, retries or alternate execution backend.
``json`` returns a single JSON object, without a CLI envelope or Markdown fence.
"""

from __future__ import annotations

import asyncio
import json
import math
from contextlib import aclosing, contextmanager, suppress
from uuid import uuid4

from fastapi import HTTPException

from .. import config
from ..agent import provider
from ..work_lifecycle import get_manager

MAX_OUTPUT_BYTES = 256_000
MAX_TOKENS = 16_384


class AuxiliaryModelUnavailable(RuntimeError):
    """A safe failure that never embeds prompts, credentials or upstream errors."""


def _model(model_id):
    if model_id is not None and not isinstance(model_id, str):
        raise AuxiliaryModelUnavailable("辅助模型尚未配置")
    model = config.MODELS.get(model_id or config.DEFAULT_MODEL)
    if not isinstance(model, dict) or not all(
        isinstance(model.get(key), str) and model[key] for key in ("api_key", "model", "base_url")
    ):
        raise AuxiliaryModelUnavailable("辅助模型尚未配置")
    return {**model, "_model_purpose": "auxiliary"}


def _object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON member")
        value[key] = item
    return value


def _invalid_constant(_):
    raise ValueError("nonfinite JSON number")


def _output(text, credential, output_format):
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text.encode("utf-8")) > MAX_OUTPUT_BYTES
        or credential in text
    ):
        raise AuxiliaryModelUnavailable("辅助模型未完成请求")
    text = text.strip()
    if output_format == "json":
        value = json.loads(text, object_pairs_hook=_object, parse_constant=_invalid_constant)
        normalized = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if credential in normalized:
            raise AuxiliaryModelUnavailable("辅助模型未完成请求")
        if not isinstance(value, dict):
            raise AuxiliaryModelUnavailable("辅助模型未完成请求")
    return text


def system_prompt(output_format):
    system = "Return only the requested final text. Do not call tools."
    if output_format == "json":
        system += " Return exactly one valid JSON object, without Markdown fences or surrounding prose."
    return system


async def _consume(prompt, model, output_format, timeout, *, max_tokens=MAX_TOKENS, usage=None):
    """Consume one tool-free response on the caller's active Native work lease."""
    pieces, byte_count = [], 0
    stream = provider.stream(
        [{"role": "user", "content": prompt}],
        system=system_prompt(output_format),
        tools=[],
        model_cfg=model,
        max_tokens=max_tokens,
        timeout_seconds=timeout,
    )
    async with aclosing(stream):
        async for event in stream:
            if not isinstance(event, dict):
                raise AuxiliaryModelUnavailable("辅助模型未完成请求")
            kind = event.get("type")
            if kind == "text_delta":
                text = event.get("text")
                if not isinstance(text, str):
                    raise AuxiliaryModelUnavailable("辅助模型未完成请求")
                byte_count += len(text.encode("utf-8"))
                if byte_count > MAX_OUTPUT_BYTES:
                    raise AuxiliaryModelUnavailable("辅助模型未完成请求")
                pieces.append(text)
            elif kind == "done":
                if usage is not None:
                    usage["complete"] = event.get("usage_complete") is True
                content = event.get("content")
                if (
                    event.get("stop_reason") != "end_turn"
                    or not isinstance(content, list)
                    or any(not isinstance(b, dict) or b.get("type") != "text" for b in content)
                    or any(not isinstance(b.get("text"), str) for b in content)
                ):
                    raise AuxiliaryModelUnavailable("辅助模型未完成请求")
                final = "".join(block["text"] for block in content)
                if final != "".join(pieces):
                    raise AuxiliaryModelUnavailable("辅助模型未完成请求")
                return _output(final, model["api_key"], output_format)
            elif kind == "usage":
                if usage is not None:
                    for key in ("input_tokens", "output_tokens"):
                        if type(event.get(key)) is int and event[key] >= 0:
                            usage[key] = event[key]
            else:
                # Includes local/server tool calls and server-side tool results.
                raise AuxiliaryModelUnavailable("辅助模型未完成请求")
    raise AuxiliaryModelUnavailable("辅助模型未完成请求")


async def _cancel_and_close(task):
    # Cancel the request once. Further caller cancellations cannot interrupt its
    # transport cleanup or publish an empty work census while HTTP is still open.
    task.cancel()
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    with suppress(BaseException):
        task.result()


async def consume_text(prompt, model, output_format, timeout, *, max_tokens=MAX_TOKENS, usage=None):
    """Keep the caller's active lease through cancellation and actual transport close."""
    task = asyncio.create_task(
        _consume(prompt, model, output_format, timeout, max_tokens=max_tokens, usage=usage)
    )
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
    except (Exception, asyncio.CancelledError):
        if not task.done():
            await _cancel_and_close(task)
        raise


@contextmanager
def meter_request(owner, model_id, route, prompt, system, max_tokens):
    """Reserve once before the first provider event. Output validity is independent of billing."""
    from .. import model_routes

    rid = f"aux-{uuid4().hex}"
    model_routes.reserve(
        "research",
        owner,
        rid,
        model_id,
        expected_route_version=route["version"],
        input_bytes=model_routes.request_input_bytes([{"role": "user", "content": prompt}], system, []),
        output_limit=max_tokens,
    )
    usage = {}
    try:
        yield usage
    finally:
        model_routes.finish(rid, **usage)


def run_text(
    prompt: str, *, timeout: float = 40, output_format: str = "text", model_id: str | None = None, owner=None
) -> str:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise AuxiliaryModelUnavailable("同步辅助模型不能在事件循环中调用")
    return asyncio.run(
        run_text_async(prompt, timeout=timeout, output_format=output_format, model_id=model_id, owner=owner)
    )


async def run_text_async(
    prompt: str, *, timeout: float = 15, output_format: str = "text", model_id: str | None = None, owner=None
) -> str:
    if output_format not in {"text", "json"}:
        raise ValueError("unsupported output format")
    try:
        if (
            not isinstance(prompt, str)
            or not prompt.strip()
            or type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout <= 600
        ):
            raise AuxiliaryModelUnavailable("辅助模型暂不可用")
        with get_manager().admit("auxiliary", persist_required=False):
            if owner is None:
                return await consume_text(prompt, _model(model_id), output_format, timeout)
            from .. import model_routes

            current, model, route = model_routes.resolve("research")
            if model_id is not None and current != model_id:
                raise HTTPException(409, "模型路由已更新，请重新核对")
            tokens = min(route.get("output_tokens_max", MAX_TOKENS), MAX_TOKENS)
            with meter_request(owner, current, route, prompt, system_prompt(output_format), tokens) as usage:
                return await consume_text(
                    prompt,
                    model,
                    output_format,
                    min(timeout, route.get("wall_seconds_max", timeout)),
                    max_tokens=tokens,
                    usage=usage,
                )
    except HTTPException:
        raise
    except Exception:
        raise AuxiliaryModelUnavailable("辅助模型暂不可用") from None
