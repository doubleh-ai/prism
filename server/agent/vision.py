"""Ephemeral one-turn vision digest for Prism Native Agent (zero context pollution).

Parses a user-attached image strictly in RAM for the current turn, extracts a concise
structured text digest (chart trend/levels, financial table rows, broker holdings, or UI
elements), and immediately discards raw image bytes so base64 data never enters SQLite
conversation history or bloats subsequent turns' context windows.
"""

from __future__ import annotations

import base64
import re

import httpx
from fastapi import HTTPException

from .. import config, model_network, public_network
from ..billing_ops import sync_ops_provider_credentials
from ..database import get_db
from ..source_urls import redact_source_text

_DATA_URL_RE = re.compile(r"^data:(image/(?:png|jpeg|jpg|webp));base64,([A-Za-z0-9+/=\s]+)$", re.I)
MAX_IMAGE_BYTES = 4 * 1024 * 1024


def validate_image_data_url(image_data_url: str, *, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[str, str]:
    """Validate a PNG/JPEG/WEBP data URL and return ``(mime_type, clean_b64)``."""
    raw = str(image_data_url or "").strip()
    m = _DATA_URL_RE.match(raw)
    if not m:
        raise HTTPException(422, "仅支持 PNG / JPG / WEBP 格式图片")
    mime_type = m.group(1).lower()
    if mime_type == "image/jpg":
        mime_type = "image/jpeg"
    b64_clean = re.sub(r"\s+", "", m.group(2))
    try:
        decoded = base64.b64decode(b64_clean, validate=True)
    except Exception:
        raise HTTPException(422, "图片 Base64 数据无效，请重新粘贴或选择图片") from None
    size = len(decoded)
    del decoded
    if size < 16:
        raise HTTPException(422, "图片内容为空或已损坏")
    if size > max_bytes:
        raise HTTPException(413, f"单张图片大小请控制在 {max_bytes // (1024 * 1024)}MB 以内")
    return mime_type, b64_clean


def _resolve_gemini_key() -> str:
    sync_ops_provider_credentials()
    try:
        with get_db() as db:
            row = db.execute("SELECT api_key FROM ops_provider_credentials WHERE slot='gemini'").fetchone()
            if row and row["api_key"]:
                return str(row["api_key"]).strip()
    except Exception:
        pass
    return str(getattr(config, "GEMINI_API_KEY", "") or "").strip()


def _resolve_openai_vision() -> tuple[str, str]:
    sync_ops_provider_credentials()
    api_key = ""
    base_url = str(getattr(config, "OPENAI_BASE_URL", "") or "https://api.openai.com/v1").strip().rstrip("/")
    try:
        with get_db() as db:
            row = db.execute(
                "SELECT api_key, base_url FROM ops_provider_credentials WHERE slot='openai'"
            ).fetchone()
            if row and row["api_key"]:
                api_key = str(row["api_key"]).strip()
                if row["base_url"]:
                    base_url = str(row["base_url"]).strip().rstrip("/")
    except Exception:
        pass
    if not api_key:
        api_key = str(getattr(config, "OPENAI_API_KEY", "") or "").strip()
    return api_key, base_url


def extract_ephemeral_image_digest(image_data_url: str, user_question: str = "") -> str:
    """Run a bounded multimodal pass in RAM and return only sanitized text digest."""
    mime_type, b64_clean = validate_image_data_url(image_data_url)
    q_hint = (user_question or "").strip()[:300]
    prompt = (
        "你是 Prism 投研工作台的瞬时视觉提取器。请用简体中文客观、紧凑地提取这张图片中的可见事实信息（控制在 500 字以内）：\n"
        "1. 图片类型（K线走势/研报图表/财务数据表/券商持仓或交割单/平台界面截图/其他）。\n"
        "2. 图中明确可见的证券代码、品种名称、时间范围、最新价格/涨跌幅、关键均线或技术形态、核心数据行列，或界面报错文字。\n"
        "3. 严禁编造或推算图中看不清的数字；看不清的字段明确写‘图中未清晰显示’。\n"
        + (f"用户本轮提问关注点：{q_hint}\n" if q_hint else "")
    )

    gemini_key = _resolve_gemini_key()
    last_err = "unconfigured"
    timeout = httpx.Timeout(20.0, connect=6.0)
    if gemini_key:
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inlineData": {"mimeType": mime_type, "data": b64_clean}},
                        {"text": prompt},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 900},
        }
        headers = {"Content-Type": "application/json", "x-goog-api-key": gemini_key}
        ai_endpoint = "https://generativelanguage.googleapis.com/v1beta"
        vertex_endpoint = "https://aiplatform.googleapis.com/v1"
        for mdl in ("gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-2.0-flash"):
            ai_ep = f"{ai_endpoint}/models/{mdl}:generateContent"
            vx_ep = f"{vertex_endpoint}/publishers/google/models/{mdl}:generateContent"
            try:
                with model_network.sync_client(endpoint=ai_endpoint, model=mdl, timeout=timeout) as client:
                    resp = client.post(ai_ep, json=body, headers=headers)
                if resp.status_code in {400, 401, 403} and gemini_key.startswith("AQ."):
                    with model_network.sync_client(
                        endpoint=vertex_endpoint, model=mdl, timeout=timeout
                    ) as client:
                        resp = client.post(vx_ep, json=body, headers=headers)
                if resp.status_code != 200:
                    last_err = f"gemini_http_{resp.status_code}"
                    continue
                cands = (resp.json() or {}).get("candidates") or []
                parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                txt = "".join(str(p.get("text") or "") for p in parts).strip()
                if txt:
                    del b64_clean
                    return redact_source_text(txt)[:1600]
            except Exception as exc:
                last_err = type(exc).__name__
                continue

    oai_key, oai_base = _resolve_openai_vision()
    if oai_key:
        oai_model = str(getattr(config, "OPENAI_MODEL_ID", "") or "gpt-4o-mini")
        oai_body = {
            "model": oai_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64_clean}"}},
                    ],
                }
            ],
            "max_tokens": 900,
            "temperature": 0.1,
        }
        oai_headers = {"Content-Type": "application/json", "Authorization": f"Bearer {oai_key}"}
        ep = oai_base if oai_base.endswith("/chat/completions") else f"{oai_base}/chat/completions"
        endpoint = next((base for base in model_network.SYNC_ENDPOINTS if ep.startswith(f"{base}/")), None)
        try:
            client = (
                model_network.sync_client(endpoint=endpoint, model=oai_model, timeout=timeout)
                if endpoint is not None
                else public_network.sync_client(timeout=timeout)
            )
            with client:
                resp = client.post(ep, json=oai_body, headers=oai_headers)
            if resp.status_code == 200:
                choices = (resp.json() or {}).get("choices") or []
                txt = str(((choices[0].get("message") or {}).get("content")) or "").strip() if choices else ""
                if txt:
                    del b64_clean
                    return redact_source_text(txt)[:1600]
            else:
                last_err = f"openai_http_{resp.status_code}"
        except Exception as exc:
            last_err = type(exc).__name__

    del b64_clean
    if last_err == "unconfigured":
        raise HTTPException(
            503,
            "当前尚未配置多模态视觉密钥（需在运维台配置 Gemini 或 OpenAI 密钥）；若是上报界面异常，请点击输入框旁『反馈』直接提交截图。",
        )
    raise HTTPException(502, f"附图瞬时识别暂不可用（{last_err}），请稍后重试或用文字补充关键信息。")
