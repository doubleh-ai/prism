"""Bounded direct Google Gemini REST SSE adapter; never an SDK or provider fallback.

Protocol: https://ai.google.dev/api/generate-content#method:-models.streamgeneratecontent
Authentication uses the official `x-goog-api-key` header, supporting both Google AI Studio
(`AIza...`) and Google AI Ultra / Vertex Express (`AQ....`) keys without URL query leakage.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import time
from collections.abc import AsyncIterator

import httpx

from . import provider as P

ENDPOINTS = P._GEMINI_ENDPOINTS
_GEMINI_ALLOWED_SCHEMA_KEYS = frozenset(
    {
        "type",
        "description",
        "nullable",
        "enum",
        "items",
        "maxItems",
        "minItems",
        "properties",
        "required",
        "minimum",
        "maximum",
        "anyOf",
    }
)


def _clean_schema(node, defs: dict | None = None, seen_refs: frozenset[str] = frozenset()):
    """Normalize JSON Schema into strict Google Gemini v1beta FunctionDeclaration Schema."""
    if isinstance(node, list):
        return [_clean_schema(item, defs, seen_refs) for item in node]
    if not isinstance(node, dict):
        return node

    if defs is None:
        raw_defs = node.get("$defs") or node.get("definitions")
        defs = raw_defs if isinstance(raw_defs, dict) else {}

    ref = node.get("$ref")
    if isinstance(ref, str):
        ref_name = ref.rsplit("/", 1)[-1]
        if ref_name in defs and ref_name not in seen_refs and isinstance(defs[ref_name], dict):
            merged = dict(defs[ref_name])
            if "description" in node and "description" not in merged:
                merged["description"] = node["description"]
            return _clean_schema(merged, defs, seen_refs | {ref_name})
        return {"type": "object"}

    variants = node.get("anyOf") or node.get("oneOf")
    if isinstance(variants, list) and variants:
        non_null = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
        has_null = len(non_null) < len(variants)
        if len(non_null) == 1 and isinstance(non_null[0], dict):
            collapsed = dict(non_null[0])
            for k in ("description", "enum", "minimum", "maximum"):
                if k in node and k not in collapsed:
                    collapsed[k] = node[k]
            cleaned = _clean_schema(collapsed, defs, seen_refs)
            if has_null and isinstance(cleaned, dict):
                cleaned["nullable"] = True
            return cleaned
        if non_null:
            cleaned_variants = [_clean_schema(v, defs, seen_refs) for v in non_null]
            prim_types = {v.get("type") for v in cleaned_variants if isinstance(v, dict)}
            if "string" in prim_types and prim_types <= {"string", "integer", "number", "boolean"}:
                res = {"type": "string"}
                if isinstance(node.get("description"), str) and node["description"]:
                    res["description"] = node["description"]
                if has_null:
                    res["nullable"] = True
                return res
            if has_null and cleaned_variants and isinstance(cleaned_variants[0], dict):
                cleaned_variants[0] = {**cleaned_variants[0], "nullable": True}
            res = {"anyOf": cleaned_variants}
            if isinstance(node.get("description"), str) and node["description"]:
                res["description"] = node["description"]
            return res

    out: dict = {}
    nullable = bool(node.get("nullable"))
    for key, val in node.items():
        if key == "type" and isinstance(val, list):
            non_null_types = [t for t in val if t != "null"]
            if len(non_null_types) < len(val):
                nullable = True
            out["type"] = non_null_types[0] if non_null_types else "string"
            continue
        if key not in _GEMINI_ALLOWED_SCHEMA_KEYS:
            continue
        if key == "properties" and isinstance(val, dict):
            props = {str(pk): _clean_schema(pv, defs, seen_refs) for pk, pv in val.items()}
            if props:
                out["properties"] = props
            continue
        if key == "enum" and isinstance(val, list):
            clean_enum = [str(x) for x in val if isinstance(x, str) and x != ""]
            if clean_enum:
                out["enum"] = clean_enum
            continue
        out[key] = _clean_schema(val, defs, seen_refs)

    if nullable:
        out["nullable"] = True
    if out.get("enum") and "type" not in out:
        out["type"] = "string"
    if out.get("type") == "object" and not out.get("properties"):
        # Gemini v1beta rejects OBJECT schemas with empty `properties: {}` inside nested fields.
        out.pop("properties", None)
        out.pop("required", None)
    elif isinstance(out.get("required"), list) and isinstance(out.get("properties"), dict):
        valid_req = [r for r in out["required"] if r in out["properties"]]
        if valid_req:
            out["required"] = valid_req
        else:
            out.pop("required", None)
    if out.get("type") not in {"number", "integer"}:
        out.pop("minimum", None)
        out.pop("maximum", None)
    if out.get("type") != "array":
        out.pop("items", None)
        out.pop("minItems", None)
        out.pop("maxItems", None)
    return out


def _contents(messages: list[dict]) -> list[dict]:
    """Translate Prism Anthropic-shaped messages into Gemini `contents`."""
    tool_names: dict[str, str] = {}
    for msg in messages:
        content = msg.get("content")
        if msg.get("role") == "assistant" and isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tid = block.get("id")
                    name = block.get("name")
                    if isinstance(tid, str) and isinstance(name, str):
                        tool_names[tid] = name

    out: list[dict] = []
    for msg in messages:
        role = "model" if msg.get("role") == "assistant" else "user"
        content = msg.get("content")
        parts: list[dict] = []
        if isinstance(content, str):
            if content:
                parts.append({"text": content})
        elif isinstance(content, list):
            for block in content:
                P._need(type(block) is dict, "provider_input_error")
                kind = block.get("type")
                if kind == "_gemini_part" and role == "model":
                    raw_part = block.get("part")
                    P._need(type(raw_part) is dict, "provider_input_error")
                    parts.append(copy.deepcopy(raw_part))
                elif kind == "text" and isinstance(block.get("text"), str):
                    if block["text"]:
                        parts.append({"text": block["text"]})
                elif kind == "tool_use" and role == "model":
                    P._need(isinstance(block.get("input"), dict), "provider_input_error")
                    part: dict = {
                        "functionCall": {
                            "name": str(block.get("name") or ""),
                            "args": copy.deepcopy(block["input"]),
                        }
                    }
                    sig = block.get("_thought_signature")
                    if isinstance(sig, str) and sig:
                        part["thoughtSignature"] = sig
                    parts.append(part)
                elif kind == "tool_result" and role == "user":
                    tid = str(block.get("tool_use_id") or "")
                    output = block.get("content")
                    P._need(isinstance(output, str), "provider_input_error")
                    fn_name = tool_names.get(tid, "tool_output")
                    parts.append(
                        {
                            "functionResponse": {
                                "name": fn_name,
                                "response": {"output": output},
                            }
                        }
                    )
                elif kind in {"thinking", "redacted_thinking"}:
                    continue
                else:
                    raise P.ProviderError("provider_input_error")
        else:
            raise P.ProviderError("provider_input_error")

        if not parts:
            parts.append({"text": " "})
        if role == "user":
            parts.sort(key=lambda part: "functionResponse" not in part)
        if out and out[-1]["role"] == role:
            out[-1]["parts"].extend(parts)
        else:
            out.append({"role": role, "parts": parts})
    # A merged user turn can introduce text before a later tool response.
    for previous, current in zip(out, out[1:], strict=False):
        if (
            current["role"] == "user"
            and previous["role"] == "model"
            and any("functionCall" in part for part in previous["parts"])
        ):
            current["parts"].sort(key=lambda part: "functionResponse" not in part)
    if out and out[-1]["role"] == "model":
        out.append(
            {
                "role": "user",
                "parts": [{"text": "请按当前系统指令继续完成本轮操作或续写，不要重复已输出的内容。"}],
            }
        )
    return out


def _tools(tools: list[dict]) -> list[dict]:
    decls = []
    has_search = False
    for tool in tools:
        if tool.get("type") == "web_search_20250305":
            has_search = True
            continue
        name = tool.get("name")
        P._need(isinstance(name, str) and 0 < len(name) <= 128, "provider_input_error")
        schema = _clean_schema(tool.get("input_schema") or {"type": "object", "properties": {}})
        decl: dict = {
            "name": name,
            "description": str(tool.get("description") or "")[:1024],
        }
        if isinstance(schema, dict) and schema.get("properties"):
            decl["parameters"] = schema
        decls.append(decl)

    result: list[dict] = []
    if decls:
        result.append({"functionDeclarations": decls})
    elif has_search:
        result.append({"google_search": {}})
    return result


async def _gemini_sse_chunks(
    response: httpx.Response,
    limits: P.ProviderLimits,
    deadline: float,
) -> AsyncIterator[dict]:
    """Read bounded SSE `data:` JSON objects from Gemini streamGenerateContent."""
    total_bytes = 0
    event_count = 0
    buf = b""
    data_lines: list[bytes] = []

    async for raw_chunk in response.aiter_bytes():
        if time.monotonic() > deadline:
            raise P.ProviderError("provider_timeout")
        total_bytes += len(raw_chunk)
        P._need(total_bytes <= limits.max_response_bytes, "provider_response_too_large")
        buf += raw_chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.rstrip(b"\r")
            if not line:
                if data_lines:
                    payload = b"\n".join(data_lines).strip()
                    data_lines = []
                    if not payload or payload == b"[DONE]":
                        continue
                    P._need(len(payload) <= limits.max_event_bytes, "provider_event_too_large")
                    event_count += 1
                    P._need(event_count <= limits.max_events, "provider_response_too_large")
                    try:
                        obj = json.loads(payload.decode("utf-8"))
                    except (ValueError, UnicodeError):
                        raise P.ProviderError("provider_protocol_error") from None
                    if isinstance(obj, dict):
                        yield obj
                continue
            if line.startswith(b"data:"):
                data_lines.append(line[5:].lstrip(b" "))
    if data_lines:
        payload = b"\n".join(data_lines).strip()
        if payload and payload != b"[DONE]":
            try:
                obj = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeError):
                raise P.ProviderError("provider_protocol_error") from None
            if isinstance(obj, dict):
                yield obj


class GeminiGenerateContentProvider:
    """Direct bounded Gemini SSE streaming provider."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        limits: P.ProviderLimits | None = None,
    ):
        self.transport = transport
        self.limits = limits or P.ProviderLimits()

    async def stream(
        self,
        messages: list[dict],
        *,
        system: str,
        tools: list[dict],
        model_cfg: dict,
        max_tokens: int,
        timeout_seconds: float,
    ) -> AsyncIterator[dict]:
        P._need(type(model_cfg) is dict, "provider_configuration_error")
        base, key, model = (model_cfg.get(k) for k in ("base_url", "api_key", "model"))
        P._need(type(base) is str and base.rstrip("/") in ENDPOINTS, "provider_configuration_error")
        logical_endpoint = base.rstrip("/")
        P._need(
            type(key) is str and 0 < len(key) <= 8192 and all(33 <= ord(c) <= 126 for c in key),
            "provider_configuration_error",
        )
        P._need(
            type(model) is str and 0 < len(model) <= 128 and all(c.isalnum() or c in "._-" for c in model),
            "provider_configuration_error",
        )
        P._need(
            P._valid_messages(messages)
            and type(system) is str
            and type(tools) is list
            and len(tools) <= 256
            and all(type(t) is dict for t in tools)
            and type(max_tokens) is int
            and 1 <= max_tokens <= 65536
            and type(timeout_seconds) in {int, float}
            and math.isfinite(timeout_seconds)
            and 0 < timeout_seconds <= 600,
            "provider_input_error",
        )

        payload: dict = {
            "contents": _contents(messages),
            "generationConfig": {"maxOutputTokens": max_tokens},
        }
        if system.strip():
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        gem_tools = _tools(tools)
        if gem_tools:
            payload["tools"] = gem_tools

        body = P._json_bytes(payload, "provider_input_error")
        P._need(len(body) <= self.limits.max_request_bytes, "provider_input_error")
        url = f"{logical_endpoint}/models/{model}:streamGenerateContent?alt=sse"
        # NativeTools reserves IDs for the entire run, across HTTP requests.
        history_tool_ids = {
            block["id"]
            for entry in messages
            if entry.get("role") == "assistant" and isinstance(entry.get("content"), list)
            for block in entry["content"]
            if isinstance(block, dict)
            and block.get("type") == "tool_use"
            and isinstance(block.get("id"), str)
        }

        client = httpx.AsyncClient(
            transport=P._transport(model_cfg, logical_endpoint, self.transport),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(timeout_seconds),
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
        )
        response = None
        deadline = time.monotonic() + timeout_seconds
        try:
            request = client.build_request(
                "POST",
                url,
                content=body,
                headers={
                    "x-goog-api-key": key,
                    "content-type": "application/json",
                    "accept": "text/event-stream",
                    "accept-encoding": "identity",
                },
            )
            response = await asyncio.wait_for(client.send(request, stream=True), timeout_seconds)
            if response.status_code != 200:
                code = {
                    401: "provider_auth_error",
                    403: "provider_auth_error",
                    429: "provider_rate_limited",
                }.get(response.status_code, "provider_http_error")
                raise P.ProviderError(code, http_status=response.status_code)

            text_parts: list[str] = []
            public_blocks: list[dict] = []
            raw_blocks: list[dict] = []
            pending_calls: list[dict] = []
            finish_reason = ""
            input_tokens = 0
            output_tokens = 0
            usage_seen = False
            call_seq = 0

            async for chunk in _gemini_sse_chunks(response, self.limits, deadline):
                um = chunk.get("usageMetadata")
                if isinstance(um, dict):
                    pt = um.get("promptTokenCount")
                    ct = um.get("candidatesTokenCount")
                    if isinstance(pt, int) and pt >= 0:
                        input_tokens = pt
                        usage_seen = True
                    if isinstance(ct, int) and ct >= 0:
                        output_tokens = ct
                        usage_seen = True

                candidates = chunk.get("candidates") or []
                if not candidates or not isinstance(candidates[0], dict):
                    continue
                cand = candidates[0]
                if isinstance(cand.get("finishReason"), str) and cand["finishReason"]:
                    finish_reason = cand["finishReason"]
                content_obj = cand.get("content") or {}
                for part in content_obj.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    if part.get("thought") is True:
                        raw_blocks.append({"type": "_gemini_part", "part": copy.deepcopy(part)})
                        continue
                    if isinstance(part.get("text"), str) and part["text"]:
                        t = part["text"]
                        text_parts.append(t)
                        raw_blocks.append({"type": "_gemini_part", "part": copy.deepcopy(part)})
                        yield {"type": "text_delta", "text": t}
                    fc = part.get("functionCall")
                    if isinstance(fc, dict) and isinstance(fc.get("name"), str) and fc["name"]:
                        call_seq += 1
                        while (cid := f"gemini_call_{call_seq}") in history_tool_ids:
                            call_seq += 1
                        history_tool_ids.add(cid)
                        args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                        tu_block: dict = {
                            "type": "tool_use",
                            "id": cid,
                            "name": fc["name"],
                            "input": copy.deepcopy(args),
                        }
                        if isinstance(part.get("thoughtSignature"), str):
                            tu_block["_thought_signature"] = part["thoughtSignature"]
                        public_blocks.append(
                            {"type": "tool_use", "id": cid, "name": fc["name"], "input": copy.deepcopy(args)}
                        )
                        raw_blocks.append(tu_block)
                        pending_calls.append(
                            {
                                "type": "tool_call",
                                "id": cid,
                                "name": fc["name"],
                                "arguments": copy.deepcopy(args),
                            }
                        )

            await P._close_transport(response, client)
            response = None

            if usage_seen:
                yield {"type": "usage", "input_tokens": input_tokens, "output_tokens": output_tokens}
            if text_parts:
                public_blocks.insert(0, {"type": "text", "text": "".join(text_parts)})
            for call in pending_calls:
                yield call
            stop_reason = (
                "tool_use" if pending_calls else "max_tokens" if finish_reason == "MAX_TOKENS" else "end_turn"
            )
            yield {
                "type": "done",
                "stop_reason": stop_reason,
                "content": P.AssistantContent(public_blocks, raw_blocks or public_blocks),
                "usage_complete": usage_seen and input_tokens > 0 and output_tokens > 0,
            }
        except (TimeoutError, httpx.TimeoutException):
            raise P.ProviderError("provider_timeout") from None
        except httpx.HTTPError:
            raise P.ProviderError("provider_connection_error") from None
        finally:
            await P._close_transport(response, client)
