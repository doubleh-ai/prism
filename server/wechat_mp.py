"""Official WeChat Public Platform binding and template delivery."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import string
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import event_radar, public_network
from .auth import require_account_context, require_admin, require_auth, verify_csrf
from .database import check_rate_limit, get_db

user_router = APIRouter(prefix="/api/wechat/mp", tags=["wechat-mp"])
admin_router = APIRouter(prefix="/api/admin/wechat-mp", tags=["admin"])

_CALLBACK_PATH = "/api/wechat/mp/callback"
_API_BASE = "https://api.weixin.qq.com"
_QR_BASE = "https://mp.weixin.qq.com/cgi-bin/showqrcode"
_DEFAULT_ACCOUNT_LABEL = "微信官方公众号/测试号"
_BIND_TTL = 600
_CALLBACK_BODY_LIMIT = 65536
_QR_IMAGE_LIMIT = 512 * 1024
_TOKEN_ERRORS = {40001, 40014, 42001}
_BIND_CODE_RE = re.compile(r"(?:绑定\s*)?([0-9]{6})")
_UNBIND_COMMANDS = {"解绑", "退订", "取消绑定", "unbind"}
_CONFIG_ENV = {
    "app_id": "WECHAT_MP_APP_ID",
    "app_secret": "WECHAT_MP_APP_SECRET",
    "callback_token": "WECHAT_MP_TOKEN",
    "template_id": "WECHAT_MP_TEMPLATE_ID",
    "click_url": "WECHAT_MP_CLICK_URL",
    "account_label": "WECHAT_MP_ACCOUNT_LABEL",
}

SHANGHAI = ZoneInfo("Asia/Shanghai")
_token_lock = threading.Lock()
_token_cache: tuple[str, str, float] = ("", "", 0.0)
_token_secret_digest = b""


def init_wechat_mp_db(db=None) -> None:
    if db is None:
        with get_db() as conn:
            init_wechat_mp_db(conn)
        return

    db.execute("""
        CREATE TABLE IF NOT EXISTS wechat_mp_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 0,
            app_id TEXT NOT NULL DEFAULT '',
            app_secret TEXT NOT NULL DEFAULT '',
            callback_token TEXT NOT NULL DEFAULT '',
            template_id TEXT NOT NULL DEFAULT '',
            click_url TEXT NOT NULL DEFAULT '',
            account_label TEXT NOT NULL DEFAULT '微信官方公众号/测试号',
            updated_at REAL NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS wechat_mp_bind_tickets (
            scene_str TEXT PRIMARY KEY,
            bind_code TEXT NOT NULL,
            target_scope TEXT NOT NULL DEFAULT 'user',
            username TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            openid TEXT NOT NULL DEFAULT '',
            expires_at REAL NOT NULL,
            created_at REAL NOT NULL
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_wechat_mp_tickets_code
            ON wechat_mp_bind_tickets(bind_code, status, expires_at)
    """)


@contextmanager
def _write_transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _runtime_config(row) -> dict:
    cfg = {
        field: (row[field] if row else "") or os.environ.get(env_name, "").strip()
        for field, env_name in _CONFIG_ENV.items()
    }
    cfg["account_label"] = cfg["account_label"] or _DEFAULT_ACCOUNT_LABEL
    cfg["enabled"] = bool(row and row["enabled"])
    cfg["ready"] = bool(cfg["enabled"] and cfg["app_id"] and cfg["app_secret"] and cfg["template_id"])
    return cfg


def _load_runtime_config(db=None) -> dict:
    if db is None:
        with get_db() as conn:
            init_wechat_mp_db(conn)
            return _load_runtime_config(conn)
    return _runtime_config(db.execute("SELECT * FROM wechat_mp_settings WHERE id=1").fetchone())


def _mask(value: str) -> str:
    if not value:
        return ""
    return "****" + (value[-4:] if len(value) > 4 else "")


def _admin_summary(cfg: dict) -> dict:
    return {
        "enabled": cfg["enabled"],
        "ready": cfg["ready"],
        "app_id": cfg["app_id"],
        "has_secret": bool(cfg["app_secret"]),
        "masked_secret": _mask(cfg["app_secret"]),
        "callback_token": cfg["callback_token"],
        "has_callback_token": bool(cfg["callback_token"]),
        "template_id": cfg["template_id"],
        "click_url": cfg["click_url"],
        "account_label": cfg["account_label"],
        "callback_path": _CALLBACK_PATH,
    }


def get_admin_wechat_mp_config() -> dict:
    return _admin_summary(_load_runtime_config())


def _validate_click_url(url: str) -> None:
    if not url:
        return
    if len(url) > 256 or not url.startswith(("https://", "http://")) or any(c.isspace() for c in url):
        raise ValueError("invalid_click_url")
    try:
        hostname = urlsplit(url).hostname
    except ValueError:
        raise ValueError("invalid_click_url") from None
    if not hostname:
        raise ValueError("invalid_click_url")


def save_admin_wechat_mp_config(
    *,
    enabled: bool | None = None,
    app_id: str | None = None,
    app_secret: str | None = None,
    callback_token: str | None = None,
    template_id: str | None = None,
    click_url: str | None = None,
    account_label: str | None = None,
    clear_secret: bool = False,
    generate_token: bool = False,
) -> dict:
    secret = (app_secret or "").strip()
    if "..." in secret or "****" in secret:
        raise ValueError("masked_secret")
    if click_url is not None:
        _validate_click_url(click_url)

    edits = {
        "app_id": app_id,
        "app_secret": "" if clear_secret else secret or None,
        "callback_token": callback_token,
        "template_id": template_id,
        "click_url": click_url,
        "account_label": account_label,
    }
    event_radar.init_event_radar_db()
    init_wechat_mp_db()
    with get_db() as db, _write_transaction(db):
        row = db.execute("SELECT * FROM wechat_mp_settings WHERE id=1").fetchone()
        previous = _runtime_config(row)
        values = {field: row[field] if row else "" for field in _CONFIG_ENV}
        for field, value in edits.items():
            if value is not None:
                values[field] = value if field == "click_url" else value.strip()
        values["enabled"] = int(previous["enabled"] if enabled is None else enabled)
        effective_token = _runtime_config(values)["callback_token"]
        if generate_token or (values["enabled"] and not effective_token):
            values["callback_token"] = "".join(
                secrets.choice(string.ascii_letters + string.digits) for _ in range(32)
            )
        now = time.time()
        db.execute(
            """INSERT INTO wechat_mp_settings
               (id, enabled, app_id, app_secret, callback_token, template_id, click_url, account_label, updated_at)
               VALUES (1, :enabled, :app_id, :app_secret, :callback_token, :template_id, :click_url,
                       :account_label, :updated_at)
               ON CONFLICT(id) DO UPDATE SET
                   enabled=excluded.enabled, app_id=excluded.app_id, app_secret=excluded.app_secret,
                   callback_token=excluded.callback_token, template_id=excluded.template_id,
                   click_url=excluded.click_url, account_label=excluded.account_label, updated_at=excluded.updated_at""",
            {**values, "updated_at": now},
        )
        cfg = _runtime_config(values)
        if cfg["app_id"] != previous["app_id"]:
            # OpenIDs and QR scenes belong to the original official account.
            db.execute("DELETE FROM wechat_mp_bind_tickets")
            db.execute("DELETE FROM radar_push_endpoints WHERE provider='wechat_mp'")
            db.execute(
                "UPDATE user_radar_channels SET enabled=0, endpoint_secret='', updated_at=? "
                "WHERE provider='wechat_mp'",
                (now,),
            )
    return _admin_summary(cfg)


def _wechat_errcode(result: dict) -> int | str:
    code = result.get("errcode")
    if type(code) is int and abs(code) < 1_000_000_000:
        return code
    if isinstance(code, str) and re.fullmatch(r"-?[0-9]{1,9}", code):
        return int(code)
    return "invalid_response"


def _request_json(method: str, path: str, *, params: dict, json_body=None, error_prefix: str) -> dict:
    try:
        with public_network.sync_client(timeout=8.0) as client:
            response = client.request(method, _API_BASE + path, params=params, json=json_body)
            response.raise_for_status()
            result = response.json()
    except httpx.HTTPError:
        raise ValueError(f"{error_prefix}_unreachable") from None
    except ValueError:
        raise ValueError(f"{error_prefix}_invalid_response") from None
    if not isinstance(result, dict):
        raise ValueError(f"{error_prefix}_invalid_response")
    return result


def _get_access_token(
    force_refresh: bool = False, *, rejected_token: str | None = None, expected_app_id: str | None = None
) -> str:
    global _token_cache, _token_secret_digest
    with _token_lock:
        cfg = _load_runtime_config()
        app_id, app_secret = cfg["app_id"], cfg["app_secret"]
        if not app_id or not app_secret:
            raise ValueError("wechat_mp_credentials_missing")
        if expected_app_id is not None and app_id != expected_app_id:
            raise ValueError("wechat_mp_config_changed")
        secret_digest = hashlib.sha256(app_secret.encode("utf-8")).digest()
        cached_app_id, token, expires_at = _token_cache
        if (
            token
            and app_id == cached_app_id
            and secret_digest == _token_secret_digest
            and time.monotonic() < expires_at
            and (not force_refresh or (rejected_token is not None and rejected_token != token))
        ):
            return token

        result = _request_json(
            "GET",
            "/cgi-bin/token",
            params={"grant_type": "client_credential", "appid": app_id, "secret": app_secret},
            error_prefix="wechat_token_err",
        )
        token = result.get("access_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError(f"wechat_token_err_{_wechat_errcode(result)}")
        try:
            ttl = max(60, int(result.get("expires_in") or 7200) - 300)
            expires_at = time.monotonic() + ttl
        except (TypeError, ValueError, OverflowError):
            raise ValueError("wechat_token_err_invalid_response") from None
        _token_cache = (app_id, token, expires_at)
        _token_secret_digest = secret_digest
        return token


def get_access_token(force_refresh: bool = False) -> str:
    return _get_access_token(force_refresh)


def _call_mp_json(method, path, *, json_body=None, expected_app_id: str | None = None) -> dict:
    token = _get_access_token(expected_app_id=expected_app_id)
    for attempt in range(2):
        result = _request_json(
            method, path, params={"access_token": token}, json_body=json_body, error_prefix="wechat_mp"
        )
        if attempt or _wechat_errcode(result) not in _TOKEN_ERRORS:
            return result
        token = _get_access_token(True, rejected_token=token, expected_app_id=expected_app_id)


def _fetch_qr_data_url(ticket: str) -> str:
    image = bytearray()
    try:
        with (
            public_network.sync_client(timeout=8.0) as client,
            client.stream("GET", f"{_QR_BASE}?ticket={quote(ticket, safe='')}") as response,
        ):
            response.raise_for_status()
            for chunk in response.iter_bytes(chunk_size=64 * 1024):
                image.extend(chunk)
                if len(image) > _QR_IMAGE_LIMIT:
                    break
    except (httpx.HTTPError, ValueError):
        raise ValueError("wechat_mp_qr_unreachable") from None
    if not image.startswith(b"\xff\xd8") or len(image) > _QR_IMAGE_LIMIT:
        raise ValueError("wechat_mp_qr_invalid_response")
    return "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")


def _next_bind_code(db) -> str:
    for _ in range(32):
        bind_code = f"{secrets.randbelow(900000) + 100000}"
        if not db.execute("SELECT 1 FROM wechat_mp_bind_tickets WHERE bind_code=?", (bind_code,)).fetchone():
            return bind_code
    raise ValueError("wechat_mp_bind_code_unavailable")


def create_bind_session(username: str, *, target_scope: str = "user", label: str = "") -> dict:
    if target_scope not in {"user", "ops"}:
        raise ValueError("invalid_ticket_scope")
    cfg = _load_runtime_config()
    if not cfg["ready"]:
        raise ValueError("wechat_mp_not_configured")
    scene_str = f"pbind_{secrets.token_urlsafe(16)}"
    result = _call_mp_json(
        "POST",
        "/cgi-bin/qrcode/create",
        json_body={
            "expire_seconds": _BIND_TTL,
            "action_name": "QR_STR_SCENE",
            "action_info": {"scene": {"scene_str": scene_str}},
        },
        expected_app_id=cfg["app_id"],
    )
    code = _wechat_errcode(result)
    ticket = result.get("ticket")
    reason = ""
    qr_data_url = ""
    if code == 48001:
        reason = "api_unauthorized_use_bind_code"
    elif isinstance(ticket, str) and ticket and (code == 0 or "errcode" not in result):
        qr_data_url = _fetch_qr_data_url(ticket)
    else:
        raise ValueError(f"wechat_mp_err_{code}")

    with get_db() as db, _write_transaction(db):
        current = _load_runtime_config(db)
        if not current["ready"] or current["app_id"] != cfg["app_id"]:
            raise ValueError("wechat_mp_config_changed")
        now = time.time()
        db.execute("DELETE FROM wechat_mp_bind_tickets WHERE expires_at < ?", (now - 3600,))
        bind_code = _next_bind_code(db)
        db.execute(
            """INSERT INTO wechat_mp_bind_tickets
               (scene_str, bind_code, target_scope, username, label, expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (scene_str, bind_code, target_scope, username, label.strip()[:40], now + _BIND_TTL, now),
        )
    return {
        "scene_str": scene_str,
        "bind_code": bind_code,
        "qr_data_url": qr_data_url,
        "expires_in": _BIND_TTL,
        "account_label": current["account_label"],
        "qr_unavailable_reason": reason,
    }


def get_bind_session_status(scene_str: str, *, username: str, target_scope: str = "user") -> dict:
    with get_db() as db:
        init_wechat_mp_db(db)
        ticket = db.execute(
            "SELECT status, openid, expires_at FROM wechat_mp_bind_tickets "
            "WHERE scene_str=? AND username=? AND target_scope=?",
            (scene_str, username, target_scope),
        ).fetchone()
    if not ticket:
        raise ValueError("ticket_not_found")
    if ticket["status"] == "bound":
        return {"status": "bound", "masked_openid": event_radar._mask_secret(ticket["openid"])}
    return {"status": "expired" if ticket["expires_at"] <= time.time() else "pending", "masked_openid": ""}


def verify_mp_signature(token: str, signature: str, timestamp: str, nonce: str) -> bool:
    if not token:
        return False
    expected = hashlib.sha1("".join(sorted([token, timestamp, nonce])).encode("utf-8")).hexdigest()
    actual = (signature or "").strip().lower()
    return actual.isascii() and hmac.compare_digest(expected, actual)


def _verified_config(signature: str, timestamp: str, nonce: str) -> dict:
    cfg = _load_runtime_config()
    if not cfg["callback_token"]:
        raise HTTPException(503, "wechat_mp_callback_not_configured")
    if not verify_mp_signature(cfg["callback_token"], signature, timestamp, nonce):
        raise HTTPException(403, "wechat_mp_invalid_signature")
    return cfg


def _text_response(body: str) -> Response:
    return Response(
        content=body, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"}
    )


def _cdata(body: str) -> str:
    return "<![CDATA[" + body.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _passive_text_reply(openid: str, account: str, content: str) -> Response:
    return Response(
        content=(
            f"<xml><ToUserName>{_cdata(openid)}</ToUserName>"
            f"<FromUserName>{_cdata(account)}</FromUserName>"
            f"<CreateTime>{int(time.time())}</CreateTime><MsgType><![CDATA[text]]></MsgType>"
            f"<Content>{_cdata(content)}</Content></xml>"
        ),
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


def _parse_callback(raw_body: bytes) -> ET.Element:
    try:
        body = raw_body.decode("utf-8")
        upper = body.upper()
        if "\x00" in body or "<!DOCTYPE" in upper or "<!ENTITY" in upper:
            raise ValueError("unsafe_wechat_mp_xml")
        return ET.fromstring(body)
    except (ET.ParseError, ValueError):
        raise HTTPException(400, "wechat_mp_invalid_xml") from None


def _disable_openid(db, openid: str) -> None:
    now = time.time()
    db.execute(
        "UPDATE user_radar_channels SET enabled=0, endpoint_secret='', updated_at=? "
        "WHERE provider='wechat_mp' AND endpoint_secret=?",
        (now, openid),
    )
    db.execute(
        "UPDATE radar_push_endpoints SET enabled=0, updated_at=? WHERE provider='wechat_mp' AND endpoint_secret=?",
        (now, openid),
    )


def _apply_ticket(db, ticket, openid: str) -> bool:
    if ticket["target_scope"] == "user":
        owner = ticket["username"]
        if not db.execute(
            "SELECT 1 FROM users WHERE username=? AND disabled_at IS NULL", (owner,)
        ).fetchone():
            return False
        event_radar.save_user_push_config(
            owner,
            provider="wechat_mp",
            secret=openid,
            enabled=True,
            min_tier="T0",
            bark_level="markdown",
            notify_watchlist=True,
            db=db,
        )
        db.execute(
            "UPDATE wechat_mp_bind_tickets SET expires_at=? "
            "WHERE username=? AND target_scope='user' AND status='pending' AND scene_str<>?",
            (time.time(), owner, ticket["scene_str"]),
        )
    elif ticket["target_scope"] == "ops":
        updated = db.execute(
            "UPDATE radar_push_endpoints SET enabled=1, updated_at=? "
            "WHERE owner=? AND provider='wechat_mp' AND endpoint_secret=?",
            (time.time(), event_radar.SYSTEM_OWNER, openid),
        )
        if not updated.rowcount:
            event_radar.add_ops_push_channel(
                event_radar.SYSTEM_OWNER,
                label=ticket["label"] or "运维微信直推",
                provider="wechat_mp",
                secret=openid,
                enabled=True,
                min_tier="T0",
                bark_level="markdown",
                notify_watchlist=True,
                db=db,
            )
    else:
        return False
    db.execute(
        "UPDATE wechat_mp_bind_tickets SET status='bound', openid=? WHERE scene_str=?",
        (openid, ticket["scene_str"]),
    )
    return True


def _handle_callback(raw_body: bytes, cfg: dict) -> Response:
    root = _parse_callback(raw_body)
    openid = root.findtext("FromUserName", "").strip()
    if not event_radar.WECHAT_MP_OPENID_RE.fullmatch(openid):
        return _text_response("success")

    msg_type = root.findtext("MsgType", "").strip().lower()
    account = root.findtext("ToUserName", "").strip()
    content = root.findtext("Content", "").strip()
    unbind = msg_type == "text" and content.lower() in _UNBIND_COMMANDS
    scene_str = ""
    bind_code = ""
    if msg_type == "event" and root.findtext("Event", "").strip().lower() in {"subscribe", "scan"}:
        scene_str = root.findtext("EventKey", "").strip().removeprefix("qrscene_")
    elif msg_type == "text" and (match := _BIND_CODE_RE.fullmatch(content)):
        bind_code = match.group(1)
    if not (unbind or scene_str or bind_code):
        return _text_response("success")
    if bind_code:
        openid_key = hashlib.sha256(openid.encode("ascii")).hexdigest()
        if not check_rate_limit(f"wechat_mp_bind_code:{openid_key}", max_req=5, window=_BIND_TTL):
            return _passive_text_reply(openid, account, "尝试次数过多，请稍后重新获取绑定码。")

    event_radar.init_event_radar_db()
    with get_db() as db, _write_transaction(db):
        current = _load_runtime_config(db)
        if current["app_id"] != cfg["app_id"] or current["callback_token"] != cfg["callback_token"]:
            return _text_response("success")
        if unbind:
            _disable_openid(db, openid)
            return _passive_text_reply(openid, account, "已解除 Prism 微信绑定，微信提醒已停止。")
        if not current["ready"]:
            return _text_response("success")

        key_filter = "scene_str=?" if scene_str else "bind_code=?"
        ticket = db.execute(
            f"SELECT * FROM wechat_mp_bind_tickets WHERE {key_filter} AND status='pending' AND expires_at>?",
            (scene_str or bind_code, time.time()),
        ).fetchone()
        if ticket and _apply_ticket(db, ticket, openid):
            return _passive_text_reply(openid, account, "Prism 微信绑定成功。回复“解绑”可随时停止推送。")
    return _text_response("success")


def send_template_alert(
    openid: str, *, title: str, subtitle: str = "", body: str = "", url: str | None = None
) -> tuple[bool, str]:
    if not event_radar.WECHAT_MP_OPENID_RE.fullmatch(openid):
        return False, "invalid_wechat_mp_openid"
    cfg = _load_runtime_config()
    if not cfg["ready"]:
        return False, "wechat_mp_not_configured"
    target_url = url or cfg["click_url"]
    payload = {
        "touser": openid,
        "template_id": cfg["template_id"],
        "data": {
            "first": {"value": str(title or "Prism 投研提醒")[:120]},
            "keyword1": {"value": str(subtitle or "实时风向与盯盘")[:80]},
            "keyword2": {"value": str(body or "")[:180]},
            "keyword3": {"value": datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S")},
            "remark": {"value": "点击查看 Prism 工作台详情（回复“解绑”可随时停止推送）"},
        },
    }
    try:
        _validate_click_url(target_url)
        if target_url:
            payload["url"] = target_url
        result = _call_mp_json(
            "POST", "/cgi-bin/message/template/send", json_body=payload, expected_app_id=cfg["app_id"]
        )
    except ValueError as exc:
        return False, str(exc)
    code = _wechat_errcode(result)
    return (True, "ok (wechat_mp)") if code == 0 else (False, f"wechat_mp_err_{code}")


class _GatewaySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    app_id: str | None = Field(default=None, max_length=128)
    app_secret: str | None = Field(default=None, max_length=256)
    callback_token: str | None = Field(default=None, max_length=128)
    template_id: str | None = Field(default=None, max_length=128)
    click_url: str | None = Field(default=None, max_length=256)
    account_label: str | None = Field(default=None, max_length=80)
    clear_secret: bool = False
    generate_token: bool = False


class _OpsBindRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(default="", max_length=40)


def _user_owner(request: Request, response: Response) -> str:
    response.headers["Cache-Control"] = "private, no-store"
    user = require_auth(request)
    require_account_context(request, user)
    return user


def _admin_owner(request: Request, response: Response) -> str:
    response.headers["Cache-Control"] = "private, no-store"
    return require_admin(request)


_User = Annotated[str, Depends(_user_owner)]
_Admin = Annotated[str, Depends(_admin_owner)]


@user_router.get("/callback")
def checked_callback(signature: str = "", timestamp: str = "", nonce: str = "", echostr: str = ""):
    _verified_config(signature, timestamp, nonce)
    return _text_response(echostr)


@user_router.post("/callback")
async def inbound_callback(request: Request, signature: str = "", timestamp: str = "", nonce: str = ""):
    cfg = await run_in_threadpool(_verified_config, signature, timestamp, nonce)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > _CALLBACK_BODY_LIMIT:
            raise HTTPException(413, "wechat_mp_body_too_large")
        raw.extend(chunk)
    return await run_in_threadpool(_handle_callback, bytes(raw), cfg)


@user_router.get("/status")
def user_status(user: _User):
    cfg = _load_runtime_config()
    push = event_radar.get_user_push_config(user)
    bound = push["provider"] == "wechat_mp" and bool(push["has_secret"])
    return {
        "available": cfg["ready"],
        "account_label": cfg["account_label"],
        "bound": bound,
        "enabled": bound and push["enabled"],
        "masked_openid": push["masked_secret"] if bound else "",
    }


def _create_session_route(user: str, *, scope: str, label: str = "") -> dict:
    try:
        return create_bind_session(user, target_scope=scope, label=label)
    except ValueError as exc:
        code = str(exc)
        status = 422 if code == "wechat_mp_not_configured" else 502
        raise HTTPException(status, code) from None


def _session_status_route(scene_str: str, user: str, *, scope: str) -> dict:
    try:
        return get_bind_session_status(scene_str, username=user, target_scope=scope)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from None


@user_router.post("/bind-session")
def bind_user(request: Request, user: _User):
    verify_csrf(request)
    return _create_session_route(user, scope="user")


@user_router.get("/bind-session/{scene_str}")
def bound_user(scene_str: str, user: _User):
    return _session_status_route(scene_str, user, scope="user")


@user_router.post("/unbind")
def unbind_user(request: Request, user: _User):
    verify_csrf(request)
    event_radar.init_event_radar_db()
    init_wechat_mp_db()
    now = time.time()
    with get_db() as db, _write_transaction(db):
        db.execute(
            "UPDATE user_radar_channels SET enabled=0, endpoint_secret='', updated_at=? "
            "WHERE username=? AND provider='wechat_mp'",
            (now, user),
        )
        db.execute(
            "UPDATE wechat_mp_bind_tickets SET expires_at=? "
            "WHERE username=? AND target_scope='user' AND status='pending'",
            (now, user),
        )
    return {"ok": True}


@admin_router.get("")
def read_settings(_admin: _Admin):
    return get_admin_wechat_mp_config()


@admin_router.put("")
def write_settings(request: Request, body: _GatewaySettings, _admin: _Admin):
    verify_csrf(request)
    try:
        return save_admin_wechat_mp_config(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@admin_router.post("/test-token")
def test_token(request: Request, _admin: _Admin):
    verify_csrf(request)
    try:
        get_access_token(force_refresh=True)
    except ValueError as exc:
        code = str(exc)
        status = 422 if code == "wechat_mp_credentials_missing" else 502
        raise HTTPException(status, code) from None
    with _token_lock:
        expires_in = max(0, int(_token_cache[2] - time.monotonic()))
    return {"ok": True, "expires_in": expires_in}


@admin_router.post("/bind-ops-qr")
def bind_ops(request: Request, admin: _Admin, body: _OpsBindRequest | None = None):
    verify_csrf(request)
    return _create_session_route(admin, scope="ops", label=body.label if body else "")


@admin_router.get("/bind-ops-qr/{scene_str}")
def bound_ops(scene_str: str, admin: _Admin):
    return _session_status_route(scene_str, admin, scope="ops")
