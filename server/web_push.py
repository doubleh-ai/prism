"""Browser Web Push over RFC 8291 (aes128gcm) and RFC 8292 (VAPID)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import struct
import time
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from sqlite3 import Connection, Row
from typing import Annotated, Literal
from urllib.parse import SplitResult, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from . import background_monitor, public_network
from .auth import require_account_context, require_active_account, require_auth, verify_csrf
from .database import check_rate_limit, get_db

# NIST P-256, with a = -3. A Jacobian point with z = 0 represents infinity.
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_G = (
    0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
)
_INFINITY = (0, 1, 0)
_DEFAULT_SUBJECT = "mailto:prism-notify@example.com"
_MAX_PAYLOAD_BYTES = 3600
_MAX_SUBSCRIPTIONS = 12
_MAX_SUBSCRIPTION_ID = 2**63 - 1
_ALLOWED_PUSH_HOST_SUFFIXES = (
    ".push.apple.com",
    "fcm.googleapis.com",
    ".notify.windows.com",
    ".push.services.mozilla.com",
    ".mozaws.net",
)
_DNS_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
_B64URL = re.compile(r"[A-Za-z0-9_-]+={0,2}")
_PRIVATE_HTTP_TRACE = ContextVar("web_push_private_http_trace", default=False)


class _RedactedValidationRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def route(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError:
                raise HTTPException(422, "invalid_web_push_request") from None

        return route


router = APIRouter(prefix="/api/web-push", tags=["web-push"], route_class=_RedactedValidationRoute)


def _allowed_push_host(host: str) -> bool:
    return host == "fcm.googleapis.com" or any(
        suffix.startswith(".") and host.endswith(suffix) for suffix in _ALLOWED_PUSH_HOST_SUFFIXES
    )


def validate_push_endpoint(endpoint: str) -> SplitResult:
    try:
        parsed = urlsplit(endpoint)
        host = parsed.hostname or ""
        port = parsed.port
        if (
            len(endpoint) <= 2048
            and endpoint.isascii()
            and "\\" not in endpoint
            and "#" not in endpoint
            and all(ord(char) > 32 and ord(char) != 127 and not char.isspace() for char in endpoint)
            and parsed.scheme == "https"
            and parsed.path
            and port in (None, 443)
            and parsed.netloc.lower() == host + (":443" if port else "")
            and len(host) <= 253
            and _DNS_NAME.fullmatch(host)
            and _allowed_push_host(host)
        ):
            return parsed
    except ValueError:
        pass
    raise ValueError("unsupported_push_endpoint")


class _PushRequestLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _PRIVATE_HTTP_TRACE.get()


_push_request_log_filter = _PushRequestLogFilter()
for _logger_name in (
    "httpx",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
    "hpack.hpack",
):
    logging.getLogger(_logger_name).addFilter(_push_request_log_filter)


@contextmanager
def _hide_push_http_trace() -> Iterator[None]:
    # HTTPX logs capability URLs, while lower-level debug logs can include gateway headers.
    previous = _PRIVATE_HTTP_TRACE.set(True)
    try:
        yield
    finally:
        _PRIVATE_HTTP_TRACE.reset(previous)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_key(value: str, size: int, error: str) -> bytes:
    if not _B64URL.fullmatch(value):
        raise ValueError(error)
    unpadded = value.rstrip("=")
    padded = unpadded + "=" * (-len(unpadded) % 4)
    if value not in {padded, unpadded}:
        raise ValueError(error)
    try:
        raw = base64.urlsafe_b64decode(padded)
    except ValueError:
        raise ValueError(error) from None
    if len(raw) != size or _b64url(raw) != unpadded:
        raise ValueError(error)
    return raw


def validate_p256dh(value: str) -> tuple[int, int]:
    raw = _decode_key(value, 65, "invalid_p256dh_key")
    x = int.from_bytes(raw[1:33], "big")
    y = int.from_bytes(raw[33:], "big")
    if raw[0] != 4 or not 0 < x < _P or not 0 < y < _P or (y * y - (x**3 - 3 * x + _B)) % _P:
        raise ValueError("invalid_p256dh_key")
    return x, y


def validate_auth_secret(value: str) -> bytes:
    return _decode_key(value, 16, "invalid_auth_secret")


def _double_point(point: tuple[int, int, int]) -> tuple[int, int, int]:
    x, y, z = point
    if not z or not y:
        return _INFINITY
    z_squared = z * z % _P
    y_squared = y * y % _P
    beta = x * y_squared % _P
    alpha = 3 * (x - z_squared) * (x + z_squared) % _P
    next_x = (alpha * alpha - 8 * beta) % _P
    next_y = (alpha * (4 * beta - next_x) - 8 * y_squared * y_squared) % _P
    return next_x, next_y, 2 * y * z % _P


def _add_point(point: tuple[int, int, int], affine: tuple[int, int]) -> tuple[int, int, int]:
    """Add an affine point to a Jacobian point without a field inversion."""
    x, y, z = point
    other_x, other_y = affine
    if not z:
        return other_x, other_y, 1
    z_squared = z * z % _P
    dx = (other_x * z_squared - x) % _P
    dy = (other_y * z * z_squared - y) % _P
    if not dx:
        return _double_point(point) if not dy else _INFINITY
    dx_squared = dx * dx % _P
    dx_cubed = dx * dx_squared % _P
    scaled_x = x * dx_squared % _P
    next_x = (dy * dy - dx_cubed - 2 * scaled_x) % _P
    next_y = (dy * (scaled_x - next_x) - y * dx_cubed) % _P
    return next_x, next_y, z * dx % _P


def _multiply_point(scalar: int, affine: tuple[int, int] = _G) -> tuple[int, int]:
    # Every accepted point has order N. Randomize the scalar representation before processing it.
    blinded_scalar = scalar + _N * ((1 << 128) | secrets.randbits(128))
    result = _INFINITY
    for bit in f"{blinded_scalar:0385b}":
        result = _double_point(result)
        if bit == "1":
            result = _add_point(result, affine)
    x, y, z = result
    z_inv = pow(z, -1, _P)
    z_inv_squared = z_inv * z_inv % _P
    return x * z_inv_squared % _P, y * z_inv_squared * z_inv % _P


def _encode_public(point: tuple[int, int]) -> bytes:
    return b"\x04" + point[0].to_bytes(32, "big") + point[1].to_bytes(32, "big")


def _hmac(key: bytes, message: bytes) -> bytes:
    return hmac.digest(key, message, "sha256")


def _rfc6979_nonces(private_key: int, digest: bytes) -> Iterator[int]:
    seed = private_key.to_bytes(32, "big") + (int.from_bytes(digest, "big") % _N).to_bytes(32, "big")
    value = b"\x01" * 32
    key = _hmac(bytes(32), value + b"\x00" + seed)
    value = _hmac(key, value)
    key = _hmac(key, value + b"\x01" + seed)
    value = _hmac(key, value)
    while True:
        value = _hmac(key, value)
        candidate = int.from_bytes(value, "big")
        if 0 < candidate < _N:
            yield candidate
        key = _hmac(key, value + b"\x00")
        value = _hmac(key, value)


def _es256_sign(private_key: int, message: bytes) -> bytes:
    digest = hashlib.sha256(message).digest()
    digest_int = int.from_bytes(digest, "big")
    for nonce in _rfc6979_nonces(private_key, digest):
        r = _multiply_point(nonce)[0] % _N
        mask = secrets.randbelow(_N - 1) + 1
        nonce_inverse = pow(nonce * mask % _N, -1, _N) * mask % _N
        s = (digest_int + r * private_key) * nonce_inverse % _N
        if r and s:
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")
    raise RuntimeError("es256_nonce_exhausted")


def _json_bytes(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8", errors="replace")


def create_vapid_jwt(audience: str, private_key: int, subject: str) -> str:
    header = _b64url(b'{"typ":"JWT","alg":"ES256"}')
    claims = _b64url(_json_bytes({"aud": audience, "exp": int(time.time()) + 43200, "sub": subject}))
    signing_input = f"{header}.{claims}"
    signature = _es256_sign(private_key, signing_input.encode("ascii"))
    return f"{signing_input}.{_b64url(signature)}"


# AES SubBytes table from FIPS 197, §5.1.1.
_AES_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)
_AES_XTIME = tuple(((value << 1) ^ (0x11B if value & 0x80 else 0)) for value in range(256))
_AES_SHIFT_ROWS = (0, 5, 10, 15, 4, 9, 14, 3, 8, 13, 2, 7, 12, 1, 6, 11)
_GCM_REDUCTION = 0xE1000000000000000000000000000000


def _xor_bytes(left: bytes, right: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(left, right, strict=True))


def _aes_round_keys(key: bytes) -> list[bytes]:
    round_keys = [key]
    round_constant = 1
    for _ in range(10):
        trailing = key[-4:]
        word = bytes(_AES_SBOX[byte] for byte in trailing[1:] + trailing[:1])
        word = bytes([word[0] ^ round_constant]) + word[1:]
        next_key = bytearray()
        for offset in range(0, 16, 4):
            word = _xor_bytes(word, key[offset : offset + 4])
            next_key.extend(word)
        key = bytes(next_key)
        round_keys.append(key)
        round_constant = _AES_XTIME[round_constant]
    return round_keys


def _aes_encrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    state = _xor_bytes(block, round_keys[0])
    for round_index, round_key in enumerate(round_keys[1:], start=1):
        shifted = [_AES_SBOX[state[i]] for i in _AES_SHIFT_ROWS]
        if round_index < 10:
            for offset in range(0, 16, 4):
                a, b, c, d = shifted[offset : offset + 4]
                total = a ^ b ^ c ^ d
                shifted[offset : offset + 4] = [
                    a ^ total ^ _AES_XTIME[a ^ b],
                    b ^ total ^ _AES_XTIME[b ^ c],
                    c ^ total ^ _AES_XTIME[c ^ d],
                    d ^ total ^ _AES_XTIME[d ^ a],
                ]
        state = _xor_bytes(bytes(shifted), round_key)
    return state


def _ghash_multiply(value: int, hash_subkey: int) -> int:
    product = 0
    for bit in range(127, -1, -1):
        if (value >> bit) & 1:
            product ^= hash_subkey
        hash_subkey = (hash_subkey >> 1) ^ (_GCM_REDUCTION if hash_subkey & 1 else 0)
    return product


def _aes128_gcm_encrypt(key: bytes, nonce: bytes, plaintext: bytes) -> bytes:
    """GCM with the Web Push profile's 96-bit IV, no AAD and a full 128-bit tag."""
    round_keys = _aes_round_keys(key)
    hash_subkey = int.from_bytes(_aes_encrypt_block(bytes(16), round_keys), "big")
    ciphertext = bytearray()
    hashed = 0
    for offset in range(0, len(plaintext), 16):
        counter = 2 + offset // 16
        block = plaintext[offset : offset + 16]
        key_stream = _aes_encrypt_block(nonce + counter.to_bytes(4, "big"), round_keys)
        encrypted = _xor_bytes(block, key_stream[: len(block)])
        ciphertext.extend(encrypted)
        hashed = _ghash_multiply(hashed ^ int.from_bytes(encrypted.ljust(16, b"\x00"), "big"), hash_subkey)
    # The high 64 bits of the GCM length block are zero because there is no AAD.
    hashed = _ghash_multiply(hashed ^ (len(ciphertext) * 8), hash_subkey)
    tag_mask = _aes_encrypt_block(nonce + b"\x00\x00\x00\x01", round_keys)
    return bytes(ciphertext) + _xor_bytes(tag_mask, hashed.to_bytes(16, "big"))


def encrypt_web_push(payload: bytes, p256dh: str, auth: str) -> bytes:
    """Encode one final aes128gcm record, with a fresh ephemeral key and salt."""
    if len(payload) > _MAX_PAYLOAD_BYTES:
        raise ValueError("push_payload_too_large")
    peer = validate_p256dh(p256dh)
    auth_secret = validate_auth_secret(auth)
    ephemeral_key = secrets.randbelow(_N - 1) + 1
    sender_public = _encode_public(_multiply_point(ephemeral_key))
    shared_secret = _multiply_point(ephemeral_key, peer)[0].to_bytes(32, "big")
    prk_key = _hmac(auth_secret, shared_secret)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + _encode_public(peer) + sender_public + b"\x01")
    salt = secrets.token_bytes(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    header = salt + struct.pack(">I", 4096) + b"\x41" + sender_public
    return header + _aes128_gcm_encrypt(cek, nonce, payload + b"\x02")


def _encode_payload(payload: dict[str, str]) -> bytes:
    data = {
        field: payload[field][:limit]
        for field, limit in (("title", 128), ("subtitle", 128), ("tag", 100), ("url", 128))
        if field in payload
    }
    if "tier" in payload:
        data["tier"] = payload["tier"]
    body = payload.get("body", "")[:_MAX_PAYLOAD_BYTES]
    data["body"] = body
    result = _json_bytes(data)
    if len(result) <= _MAX_PAYLOAD_BYTES:
        return result
    # Search the JSON wire size because escaping control characters expands the body further.
    low, high = 0, len(body) - 1
    while low < high:
        mid = (low + high + 1) // 2
        data["body"] = body[:mid] + "…"
        if len(_json_bytes(data)) <= _MAX_PAYLOAD_BYTES:
            low = mid
        else:
            high = mid - 1
    data["body"] = body[:low] + "…"
    return _json_bytes(data)


def init_web_push_db() -> None:
    with get_db() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS web_push_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                private_key_b64 TEXT NOT NULL,
                public_key_b64 TEXT NOT NULL,
                subject TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS web_push_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                endpoint TEXT NOT NULL UNIQUE,
                endpoint_id TEXT NOT NULL,
                p256dh TEXT NOT NULL,
                auth TEXT NOT NULL,
                device_label TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
                min_tier TEXT NOT NULL DEFAULT 'T0' CHECK (min_tier IN ('T0', 'T1')),
                notify_watchlist INTEGER NOT NULL DEFAULT 1 CHECK (notify_watchlist IN (0, 1)),
                notify_watchman INTEGER NOT NULL DEFAULT 1 CHECK (notify_watchman IN (0, 1)),
                notify_briefing INTEGER NOT NULL DEFAULT 1 CHECK (notify_briefing IN (0, 1)),
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                last_sent_at REAL,
                last_status TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS web_push_subscriptions_owner ON web_push_subscriptions(username);
            CREATE TABLE IF NOT EXISTS web_push_deliveries (
                event_id TEXT NOT NULL,
                subscription_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                sent_at REAL NOT NULL,
                PRIMARY KEY (event_id, subscription_id)
            );
        """)


@dataclass(frozen=True, repr=False)
class _VapidKeypair:
    private_key: int
    public_key: str
    subject: str


def _vapid_scalar(value: str) -> int:
    scalar = int.from_bytes(_decode_key(value, 32, "invalid_vapid_private_key"), "big")
    if not 0 < scalar < _N:
        raise ValueError("invalid_vapid_private_key")
    return scalar


def _validate_subject(subject: str) -> None:
    if (
        len(subject) > 512
        or any(ord(char) < 33 or ord(char) == 127 or char.isspace() for char in subject)
        or not (
            (subject.startswith("mailto:") and len(subject) > 7)
            or (subject.startswith("https://") and len(subject) > 8)
        )
    ):
        raise ValueError("invalid_vapid_subject")


def _get_vapid_keypair() -> _VapidKeypair:
    private_override = os.environ.get("PRISM_VAPID_PRIVATE_KEY", "").strip()
    private_key = _vapid_scalar(private_override) if private_override else None
    subject_override = os.environ.get("PRISM_VAPID_SUBJECT", "").strip()
    if subject_override:
        _validate_subject(subject_override)
    with get_db() as db:
        row = db.execute("SELECT * FROM web_push_settings WHERE id=1").fetchone()
        if row is None:
            scalar = private_key if private_key is not None else secrets.randbelow(_N - 1) + 1
            db.execute(
                "INSERT OR IGNORE INTO web_push_settings VALUES (1, ?, ?, ?, ?)",
                (
                    _b64url(scalar.to_bytes(32, "big")),
                    _b64url(_encode_public(_multiply_point(scalar))),
                    subject_override or _DEFAULT_SUBJECT,
                    time.time(),
                ),
            )
            # Another request can initialize the singleton while this request generates its key.
            row = db.execute("SELECT * FROM web_push_settings WHERE id=1").fetchone()
    saved_scalar = _vapid_scalar(row["private_key_b64"])
    scalar = private_key if private_key is not None else saved_scalar
    public_key = row["public_key_b64"]
    if scalar != saved_scalar:
        public_key = _b64url(_encode_public(_multiply_point(scalar)))
    subject = subject_override or row["subject"]
    _validate_subject(subject)
    return _VapidKeypair(scalar, public_key, subject)


def _serialize_subscription(sub: Row) -> dict:
    return {
        "id": sub["id"],
        "endpoint_id": sub["endpoint_id"],
        "gateway_host": urlsplit(sub["endpoint"]).hostname,
        "device_label": sub["device_label"],
        "enabled": bool(sub["enabled"]),
        "min_tier": sub["min_tier"],
        "notify_watchlist": bool(sub["notify_watchlist"]),
        "notify_watchman": bool(sub["notify_watchman"]),
        "notify_briefing": bool(sub["notify_briefing"]),
        "created_at": sub["created_at"],
        "last_sent_at": sub["last_sent_at"],
        "last_status": sub["last_status"],
    }


def get_user_web_push_status(owner: str) -> dict:
    init_web_push_db()
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM web_push_subscriptions WHERE username=? ORDER BY created_at DESC, id DESC",
            (owner,),
        ).fetchall()
    return {
        "subscriptions": [_serialize_subscription(row) for row in rows],
        "max_subscriptions": _MAX_SUBSCRIPTIONS,
    }


def get_web_push_ops_summary() -> dict:
    init_web_push_db()
    with get_db() as db:
        row = db.execute("""
            SELECT COUNT(*) AS subscriptions,
                   COALESCE(SUM(sub.enabled), 0) AS enabled_subscriptions,
                   COUNT(DISTINCT sub.username) AS subscribed_users,
                   MAX(sub.last_sent_at) AS last_sent_at
            FROM web_push_subscriptions sub
            JOIN users ON users.username = sub.username AND users.disabled_at IS NULL
        """).fetchone()
    return dict(row)


def _gateway_request(sub: Row, payload: dict[str, str], *, urgent: bool) -> tuple[bool, str]:
    try:
        endpoint = validate_push_endpoint(sub["endpoint"])
        keypair = _get_vapid_keypair()
        jwt = create_vapid_jwt(f"{endpoint.scheme}://{endpoint.netloc}", keypair.private_key, keypair.subject)
        content = encrypt_web_push(_encode_payload(payload), sub["p256dh"], sub["auth"])
    except ValueError:
        return False, "delivery_configuration_error"
    headers = {
        "Authorization": f"vapid t={jwt}, k={keypair.public_key}",
        "Content-Type": "application/octet-stream",
        "Content-Encoding": "aes128gcm",
        "TTL": "86400",
        "Urgency": "high" if urgent else "normal",
    }
    try:
        with (
            _hide_push_http_trace(),
            public_network.sync_client(timeout=httpx.Timeout(7, connect=3)) as client,
            client.stream(
                "POST", sub["endpoint"], content=content, headers=headers, follow_redirects=False
            ) as response,
        ):
            status = response.status_code
    except (httpx.TimeoutException, TimeoutError):
        return False, "delivery_timeout"
    except Exception:
        # Delegated transports may raise their own exceptions containing request credentials.
        return False, "delivery_network_error"
    if status in {200, 201, 202}:
        return True, f"ok ({status})"
    if status in {404, 410}:
        return False, f"expired_{status}"
    return False, f"http_{status}"


def _deliver_subscription(sub: Row, payload: dict[str, str], *, urgent: bool = False) -> tuple[bool, str]:
    identity = (sub["id"], sub["p256dh"], sub["auth"])
    with get_db() as db:
        current = db.execute(
            """SELECT 1 FROM web_push_subscriptions sub
               JOIN users ON users.username = sub.username AND users.disabled_at IS NULL
               WHERE sub.id=? AND sub.p256dh=? AND sub.auth=? AND sub.enabled=1""",
            identity,
        ).fetchone()
    if current is None:
        return False, "web_push_subscription_inactive"
    ok, status = _gateway_request(sub, payload, urgent=urgent)
    expired = status in {"expired_404", "expired_410"}
    with get_db() as db:
        if expired:
            db.execute("DELETE FROM web_push_subscriptions WHERE id=? AND p256dh=? AND auth=?", identity)
        else:
            db.execute(
                """UPDATE web_push_subscriptions SET last_sent_at=?, last_status=?
                   WHERE id=? AND p256dh=? AND auth=?""",
                (time.time(), status, *identity),
            )
    streak_key = f"web_push:{sub['id']}"
    if ok:
        background_monitor.record_streak_success(streak_key)
    elif not expired:
        background_monitor.record_streak_failure(
            streak_key,
            kind="server_push_delivery_failed",
            component="push.web_push",
            page="/api/web-push/status",
            message=f"Web Push delivery failed: {status}",
            context={"route": "/api/web-push/status"},
        )
    return ok, status


def _enabled_subscriptions(db: Connection) -> list[Row]:
    return db.execute("""
        SELECT sub.* FROM web_push_subscriptions sub
        JOIN users ON users.username = sub.username AND users.disabled_at IS NULL
        WHERE sub.enabled=1
    """).fetchall()


def dispatch_radar_events(events: list[dict[str, object]]) -> int:
    """Send each matching event to each device at most once."""
    from .event_radar import format_event_push_copy

    if not events:
        return 0
    init_web_push_db()
    watchlists: dict[str, set[str]] = defaultdict(set)
    with get_db() as db:
        subscriptions = _enabled_subscriptions(db)
        if any(sub["notify_watchlist"] for sub in subscriptions):
            rows = db.execute("""
                SELECT username, ticker FROM user_watchlist
                WHERE username IN (
                    SELECT username FROM web_push_subscriptions WHERE enabled=1 AND notify_watchlist=1
                )
            """)
            for row in rows:
                watchlists[row["username"]].add(row["ticker"])
    sent = 0
    for event in events:
        tier = str(event.get("tier") or "T2")
        if tier not in {"T0", "T1"} or not subscriptions:
            continue
        event_id = str(event["id"])
        tickers = set(event.get("tickers") or [])
        title, subtitle, body = format_event_push_copy(event)
        payload = {
            "title": title,
            "subtitle": subtitle,
            "body": body,
            "tag": f"prism-radar-{event_id}",
            "url": "/prism?mode=radar",
            "tier": tier,
        }
        for sub in subscriptions:
            if not (
                tier == "T0"
                or sub["min_tier"] == "T1"
                or (sub["notify_watchlist"] and bool(tickers & watchlists[sub["username"]]))
            ):
                continue
            delivery = (event_id, sub["id"])
            # Claim before sending so concurrent collectors cannot both deliver the same event.
            with get_db() as db:
                claimed = db.execute(
                    """INSERT OR IGNORE INTO web_push_deliveries (event_id, subscription_id, status, sent_at)
                       VALUES (?, ?, 'pending', ?)""",
                    (*delivery, time.time()),
                ).rowcount
            if not claimed:
                continue
            ok, status = _deliver_subscription(sub, payload, urgent=tier == "T0")
            with get_db() as db:
                db.execute(
                    "UPDATE web_push_deliveries SET status=?, sent_at=? WHERE event_id=? AND subscription_id=?",
                    (status, time.time(), *delivery),
                )
            sent += int(ok)
    return sent


def dispatch_global_briefing(brief: dict[str, object]) -> int:
    init_web_push_db()
    with get_db() as db:
        subscriptions = _enabled_subscriptions(db)
    payload = {
        "title": f"[全球简报] Prism · {brief.get('title', '')}",
        "subtitle": str(brief.get("engine") or "Prism 全球风向雷达"),
        "body": f"{brief.get('overview', '')}\n纪律：{brief.get('action_plan', '')}",
        "tag": "prism-global-briefing",
        "url": "/prism?mode=radar",
    }
    return sum(_deliver_subscription(sub, payload)[0] for sub in subscriptions if sub["notify_briefing"])


def deliver_user_watchman_alert(owner: str, *, title: str, subtitle: str, body: str, url: str) -> bool | None:
    init_web_push_db()
    with get_db() as db:
        subs = db.execute(
            """SELECT sub.* FROM web_push_subscriptions sub
               JOIN users ON users.username = sub.username AND users.disabled_at IS NULL
               WHERE sub.username=? AND sub.enabled=1 AND sub.notify_watchman=1""",
            (owner,),
        ).fetchall()
    if not subs:
        return None
    payload = {"title": title, "subtitle": subtitle, "body": body, "url": url}
    deliveries = [_deliver_subscription(sub, payload, urgent=True) for sub in subs]
    if all(status == "web_push_subscription_inactive" for _, status in deliveries):
        return None
    return any(ok for ok, _ in deliveries)


class _ClosedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _SubscriptionKeys(_ClosedRequest):
    p256dh: str = Field(min_length=1, max_length=100)
    auth: str = Field(min_length=1, max_length=32)


class _EndpointRequest(_ClosedRequest):
    endpoint: str = Field(min_length=1, max_length=2048)


class _SubscribeRequest(_EndpointRequest):
    keys: _SubscriptionKeys
    device_label: str = Field(default="此设备", min_length=1, max_length=80)


class _DeviceRequest(_ClosedRequest):
    subscription_id: int = Field(gt=0, le=_MAX_SUBSCRIPTION_ID)


class _PreferencesRequest(_DeviceRequest):
    enabled: bool | None = None
    min_tier: Literal["T0", "T1"] | None = None
    notify_watchlist: bool | None = None
    notify_watchman: bool | None = None
    notify_briefing: bool | None = None


def _owner(request: Request, response: Response) -> str:
    owner = require_auth(request)
    require_account_context(request, owner)
    response.headers["Cache-Control"] = "private, no-store"
    return owner


_Owner = Annotated[str, Depends(_owner)]


def _write_owner(request: Request, owner: _Owner) -> str:
    verify_csrf(request)
    return owner


_WriteOwner = Annotated[str, Depends(_write_owner)]


def _get_owned_subscription(db: Connection, owner: str, sub_id: int) -> Row:
    row = db.execute(
        "SELECT * FROM web_push_subscriptions WHERE id=? AND username=?", (sub_id, owner)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "web_push_subscription_not_found")
    return row


@router.get("/vapid-public-key")
def api_vapid_public_key(owner: _Owner) -> dict:
    init_web_push_db()
    try:
        return {"public_key": _get_vapid_keypair().public_key}
    except ValueError:
        raise HTTPException(503, "web_push_unavailable") from None


@router.get("/status")
def api_web_push_status(owner: _Owner) -> dict:
    return get_user_web_push_status(owner)


@router.post("/subscribe")
def api_subscribe(body: _SubscribeRequest, owner: _WriteOwner) -> dict:
    try:
        validate_push_endpoint(body.endpoint)
        p256dh = _b64url(_encode_public(validate_p256dh(body.keys.p256dh)))
        auth = _b64url(validate_auth_secret(body.keys.auth))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    label = " ".join(body.device_label.split()) or "此设备"
    endpoint_id = hashlib.sha256(body.endpoint.encode("utf-8")).hexdigest()[:24]
    init_web_push_db()
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            require_active_account(db, owner)
            existing = db.execute(
                "SELECT * FROM web_push_subscriptions WHERE endpoint=?", (body.endpoint,)
            ).fetchone()
            now = time.time()
            if existing is None:
                device_count = db.execute(
                    "SELECT COUNT(*) FROM web_push_subscriptions WHERE username=?", (owner,)
                ).fetchone()[0]
                if device_count >= _MAX_SUBSCRIPTIONS:
                    raise HTTPException(409, "subscription_limit_reached")
                sub_id = db.execute(
                    """INSERT INTO web_push_subscriptions
                       (username, endpoint, endpoint_id, p256dh, auth, device_label, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (owner, body.endpoint, endpoint_id, p256dh, auth, label, now, now),
                ).lastrowid
            else:
                if existing["username"] != owner:
                    raise HTTPException(409, "endpoint_owned_by_another_account")
                sub_id = existing["id"]
                unchanged_keys = p256dh == existing["p256dh"] and auth == existing["auth"]
                db.execute(
                    """UPDATE web_push_subscriptions SET p256dh=?, auth=?, device_label=?, enabled=1,
                       updated_at=?, last_sent_at=?, last_status=? WHERE id=? AND username=?""",
                    (
                        p256dh,
                        auth,
                        label,
                        now,
                        existing["last_sent_at"] if unchanged_keys else None,
                        existing["last_status"] if unchanged_keys else "",
                        sub_id,
                        owner,
                    ),
                )
            row = _get_owned_subscription(db, owner, sub_id)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return {"ok": True, "subscription": _serialize_subscription(row)}


@router.put("/preferences")
def api_preferences(body: _PreferencesRequest, owner: _WriteOwner) -> dict:
    init_web_push_db()
    with get_db() as db:
        require_active_account(db, owner)
        row = db.execute(
            """UPDATE web_push_subscriptions
               SET enabled=COALESCE(?, enabled), min_tier=COALESCE(?, min_tier),
                   notify_watchlist=COALESCE(?, notify_watchlist), notify_watchman=COALESCE(?, notify_watchman),
                   notify_briefing=COALESCE(?, notify_briefing), updated_at=?
               WHERE id=? AND username=?
               RETURNING *""",
            (
                body.enabled,
                body.min_tier,
                body.notify_watchlist,
                body.notify_watchman,
                body.notify_briefing,
                time.time(),
                body.subscription_id,
                owner,
            ),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "web_push_subscription_not_found")
    return {"ok": True, "subscription": _serialize_subscription(row)}


@router.post("/unsubscribe")
def api_unsubscribe(body: _EndpointRequest, owner: _WriteOwner) -> dict:
    try:
        validate_push_endpoint(body.endpoint)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    init_web_push_db()
    with get_db() as db:
        require_active_account(db, owner)
        db.execute(
            "DELETE FROM web_push_subscriptions WHERE endpoint=? AND username=?", (body.endpoint, owner)
        )
    return {"ok": True}


@router.delete("/subscriptions/{sub_id}")
def api_delete_subscription(
    sub_id: Annotated[int, Path(gt=0, le=_MAX_SUBSCRIPTION_ID)], owner: _WriteOwner
) -> dict:
    init_web_push_db()
    with get_db() as db:
        require_active_account(db, owner)
        removed = db.execute("DELETE FROM web_push_subscriptions WHERE id=? AND username=?", (sub_id, owner))
    if not removed.rowcount:
        raise HTTPException(404, "web_push_subscription_not_found")
    return {"ok": True}


@router.post("/test")
def api_test_push(body: _DeviceRequest, owner: _WriteOwner) -> dict:
    init_web_push_db()
    with get_db() as db:
        require_active_account(db, owner)
        sub = _get_owned_subscription(db, owner, body.subscription_id)
    if not sub["enabled"]:
        raise HTTPException(409, "web_push_subscription_disabled")
    if not check_rate_limit(f"web_push_test:{owner}", max_req=12, window=60):
        raise HTTPException(429, "web_push_test_rate_limited")
    ok, status = _deliver_subscription(
        sub,
        {
            "title": "Prism · 推送测试",
            "subtitle": "Web Push",
            "body": "这台设备已收到 Prism 推送。",
            "tag": "prism-web-push-test",
            "url": "/prism?mode=intel",
        },
    )
    return {"ok": ok, "status": status}
