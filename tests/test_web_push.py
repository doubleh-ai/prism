"""Interoperability, account isolation and install assets for native Web Push."""

import base64
import hashlib
import json
import logging
import shutil
import struct
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from server import web_push
from server.auth import create_session
from server.database import create_user, delete_user_account, get_db

ROOT = Path(__file__).resolve().parents[1]
API = "/api/web-push"
SUBJECT = "mailto:notify@example.com"
# The NIST P-256 generator corresponds to the synthetic recipient scalar 1.
RECIPIENT_PUBLIC = bytes.fromhex(
    "04"
    "6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296"
    "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5"
)
AUTH_SECRET = bytes(range(16))


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _subscribe_body(device="sample-browser"):
    return {
        "endpoint": f"https://fcm.googleapis.com/fcm/send/{device}",
        "keys": {"p256dh": _b64(RECIPIENT_PUBLIC), "auth": _b64(AUTH_SECRET)},
        "device_label": device,
    }


def _node(*args, input=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for Web Push interoperability tests")
    result = subprocess.run(
        [node, *args], cwd=ROOT, input=input, text=True, capture_output=True, timeout=15, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(autouse=True)
def isolated_vapid_environment(monkeypatch):
    monkeypatch.delenv("PRISM_VAPID_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("PRISM_VAPID_SUBJECT", raising=False)


def test_rfc8291_and_vapid_cross_verify_in_node(monkeypatch):
    payload = json.dumps({"title": "风向雷达", "body": "中文 🌍" * 80}, ensure_ascii=False).encode()
    audience = "https://fcm.googleapis.com"
    now = int(time.time())
    monkeypatch.setattr(web_push.time, "time", lambda: now)
    jwt = web_push.create_vapid_jwt(audience, 2, SUBJECT)
    assert web_push.create_vapid_jwt(audience, 2, SUBJECT) == jwt
    record = web_push.encrypt_web_push(payload, _b64(RECIPIENT_PUBLIC), _b64(AUTH_SECRET))
    _node(
        "-e",
        """
        const assert = require('node:assert/strict');
        const fs = require('node:fs');
        const crypto = require('node:crypto');
        const input = JSON.parse(fs.readFileSync(0, 'utf8'));
        const [header, claims, signature] = input.jwt.split('.');
        const decode = value => Buffer.from(value, 'base64url');
        assert.deepEqual(JSON.parse(decode(header)), {typ: 'JWT', alg: 'ES256'});
        const {aud, sub, exp} = JSON.parse(decode(claims));
        assert.equal(aud, input.audience);
        assert.equal(sub, input.subject);
        assert.equal(exp, input.now + 43200);
        const sender = crypto.createECDH('prime256v1');
        sender.setPrivateKey(Buffer.from([2]));
        const publicKey = sender.getPublicKey();
        const verifyingKey = crypto.createPublicKey({format: 'jwk', key: {
          kty: 'EC', crv: 'P-256', x: publicKey.subarray(1, 33).toString('base64url'),
          y: publicKey.subarray(33).toString('base64url'),
        }});
        assert.equal(decode(signature).length, 64);
        assert.ok(crypto.verify('sha256', Buffer.from(header + '.' + claims),
          {key: verifyingKey, dsaEncoding: 'ieee-p1363'}, decode(signature)));

        const record = decode(input.record);
        assert.equal(record.readUInt32BE(16), 4096);
        assert.equal(record[20], 65);
        const ephemeralKey = record.subarray(21, 86);
        const recipient = crypto.createECDH('prime256v1');
        recipient.setPrivateKey(Buffer.from([1]));
        const secret = recipient.computeSecret(ephemeralKey);
        const info = Buffer.concat([Buffer.from('WebPush: info\\0'), recipient.getPublicKey(), ephemeralKey]);
        const hkdf = (ikm, salt, label, size) => Buffer.from(crypto.hkdfSync('sha256', ikm, salt, label, size));
        const ikm = hkdf(secret, decode(input.auth), info, 32);
        const salt = record.subarray(0, 16);
        const key = hkdf(ikm, salt, 'Content-Encoding: aes128gcm\\0', 16);
        const nonce = hkdf(ikm, salt, 'Content-Encoding: nonce\\0', 12);
        const decipher = crypto.createDecipheriv('aes-128-gcm', key, nonce);
        decipher.setAuthTag(record.subarray(-16));
        const plaintext = Buffer.concat([decipher.update(record.subarray(86, -16)), decipher.final()]);
        assert.equal(plaintext.at(-1), 2);
        assert.deepEqual(plaintext.subarray(0, -1), decode(input.payload));
        """,
        input=json.dumps(
            {
                "jwt": jwt,
                "audience": audience,
                "subject": SUBJECT,
                "now": now,
                "auth": _b64(AUTH_SECRET),
                "record": _b64(record),
                "payload": _b64(payload),
            }
        ),
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/send",
        "https://fcm.googleapis.com:444/send",
        "https://fcm.googleapis.com",
        "https://fcm.googleapis.com.example.net/send",
        "https://extra.fcm.googleapis.com/send",
        "https://push.apple.com/send",
        "https://notpush.apple.com/send",
        "https://user@fcm.googleapis.com/send",
        "https://fcm.googleapis.com@127.0.0.1/send",
        "https://127.0.0.1/send",
        "https://[::1]/send",
    ],
)
def test_rejects_unsupported_push_endpoints(endpoint):
    with pytest.raises(ValueError, match="^unsupported_push_endpoint$"):
        web_push.validate_push_endpoint(endpoint)


@pytest.mark.parametrize(
    "host",
    [
        "fcm.googleapis.com:443",
        "web.push.apple.com",
        "wns.notify.windows.com",
        "updates.push.services.mozilla.com",
        "push.mozaws.net",
    ],
)
def test_accepts_browser_push_gateways(host):
    web_push.validate_push_endpoint(f"https://{host}/send")


@pytest.mark.parametrize("public_key", [b"\x04" + bytes(64), b"\x04" + RECIPIENT_PUBLIC[1:-1] + b"\xf4"])
def test_rejects_invalid_p256_points(public_key):
    with pytest.raises(ValueError, match="^invalid_p256dh_key$"):
        web_push.validate_p256dh(_b64(public_key))


def test_rejects_invalid_auth_length():
    with pytest.raises(ValueError, match="^invalid_auth_secret$"):
        web_push.validate_auth_secret(_b64(AUTH_SECRET[:-1]))


def test_payload_trims_utf8_body_and_preserves_notification_fields():
    headings = {
        "title": "风向雷达",
        "subtitle": "T0",
        "tag": "sample",
        "url": "/prism?mode=radar",
        "tier": "T0",
    }
    body = ('大宗🌏\n"' * 800) + "end"
    encoded = web_push._encode_payload({**headings, "body": body})
    assert len(encoded) <= 3600
    decoded = json.loads(encoded)
    trimmed = decoded.pop("body")
    assert len(trimmed) < len(body) and body.startswith(trimmed.rstrip("…"))
    assert decoded == headings


async def test_vapid_env_override_and_redacted_configuration_error(client, auth_cookies, monkeypatch):
    monkeypatch.setenv("PRISM_VAPID_PRIVATE_KEY", _b64((1).to_bytes(32, "big")))
    monkeypatch.setenv("PRISM_VAPID_SUBJECT", SUBJECT)
    response = await client.get(f"{API}/vapid-public-key", cookies=auth_cookies)
    assert response.json() == {"public_key": _b64(RECIPIENT_PUBLIC)}
    with get_db() as db:
        assert db.execute("SELECT subject FROM web_push_settings").fetchone()[0] == SUBJECT
    monkeypatch.setenv("PRISM_VAPID_SUBJECT", "invalid-subject-example")
    response = await client.get(f"{API}/vapid-public-key", cookies=auth_cookies)
    assert response.status_code == 503
    assert "invalid-subject-example" not in response.text


async def test_subscription_api_and_account_cleanup(client, auth_cookies):
    assert (await client.get(f"{API}/status")).status_code == 401
    assert (await client.get(f"{API}/vapid-public-key")).status_code == 401
    key_path = f"{API}/vapid-public-key"
    public_key = (await client.get(key_path, cookies=auth_cookies)).json()["public_key"]
    web_push.validate_p256dh(public_key)
    assert (await client.get(key_path, cookies=auth_cookies)).json()["public_key"] == public_key
    with get_db() as db:
        assert db.execute("SELECT public_key_b64 FROM web_push_settings").fetchone()[0] == public_key

    body = _subscribe_body()
    csrf_rejected = await client.post(
        f"{API}/subscribe", json=body, headers={"X-Requested-With": ""}, cookies=auth_cookies
    )
    assert csrf_rejected.status_code == 403
    closed_model = await client.post(f"{API}/subscribe", json={**body, "enabled": True}, cookies=auth_cookies)
    assert closed_model.status_code == 422

    response = await client.post(f"{API}/subscribe", json=body, cookies=auth_cookies)
    assert response.status_code == 200, response.text
    device = response.json()["subscription"]
    sub_id = device["id"]
    assert device["gateway_host"] == "fcm.googleapis.com"
    assert device["endpoint_id"] == hashlib.sha256(body["endpoint"].encode()).hexdigest()[:24]
    prefs = {"subscription_id": sub_id, "min_tier": "T1", "notify_watchman": False, "notify_briefing": True}
    response = await client.put(f"{API}/preferences", json=prefs, cookies=auth_cookies)
    assert response.status_code == 200
    assert response.json()["subscription"]["min_tier"] == "T1"

    response = await client.get(f"{API}/status", cookies=auth_cookies)
    assert response.json()["max_subscriptions"] == 12
    assert response.json()["subscriptions"][0]["notify_briefing"] is True
    assert response.json()["subscriptions"][0]["notify_watchman"] is False
    for private_value in (body["endpoint"], *body["keys"].values()):
        assert private_value not in response.text

    create_user("otheruser", "hash")
    other = {"token": create_session("otheruser")}
    assert (await client.get(f"{API}/status", cookies=other)).json()["subscriptions"] == []
    collision = await client.post(f"{API}/subscribe", json=body, cookies=other)
    assert collision.status_code == 409
    assert (await client.put(f"{API}/preferences", json=prefs, cookies=other)).status_code == 404
    assert (
        await client.post(f"{API}/test", json={"subscription_id": sub_id}, cookies=other)
    ).status_code == 404
    assert (await client.delete(f"{API}/subscriptions/{sub_id}", cookies=other)).status_code == 404

    response = await client.delete(f"{API}/subscriptions/{sub_id}", cookies=auth_cookies)
    assert response.status_code == 200
    response = await client.post(f"{API}/subscribe", json=body, cookies=auth_cookies)
    assert response.status_code == 200
    response = await client.post(
        f"{API}/unsubscribe", json={"endpoint": body["endpoint"]}, cookies=auth_cookies
    )
    assert response.status_code == 200
    assert (await client.get(f"{API}/status", cookies=auth_cookies)).json()["subscriptions"] == []

    for number in range(12):
        response = await client.post(
            f"{API}/subscribe", json=_subscribe_body(f"device-{number}"), cookies=auth_cookies
        )
        assert response.status_code == 200
    extra = await client.post(f"{API}/subscribe", json=_subscribe_body("over-cap"), cookies=auth_cookies)
    assert 400 <= extra.status_code < 500
    assert (
        await client.post(f"{API}/subscribe", json=_subscribe_body("device-0"), cookies=auth_cookies)
    ).status_code == 200
    assert (
        await client.post(f"{API}/subscribe", json=_subscribe_body("other"), cookies=other)
    ).status_code == 200
    assert delete_user_account("testuser")
    with get_db() as db:
        assert [row[0] for row in db.execute("SELECT username FROM web_push_subscriptions")] == ["otheruser"]


async def test_push_delivery_headers_redaction_and_expired_pruning(client, auth_cookies, monkeypatch, caplog):
    requests = []
    codes = iter([201, 302, 502, 410])
    body = _subscribe_body()

    def gateway(request):
        requests.append(request)
        logging.getLogger("httpcore.http11").debug("synthetic response header: %s", body["endpoint"])
        return httpx.Response(
            next(codes), text=body["endpoint"], headers={"Location": "https://example.net/"}
        )

    monkeypatch.setattr(
        web_push.public_network,
        "sync_client",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(gateway)),
    )
    caplog.set_level("INFO", logger="httpx")
    caplog.set_level("DEBUG", logger="httpcore.http11")
    key = (await client.get(f"{API}/vapid-public-key", cookies=auth_cookies)).json()["public_key"]
    response = await client.post(f"{API}/subscribe", json=body, cookies=auth_cookies)
    sub_id = response.json()["subscription"]["id"]
    for expected in ("ok (201)", "http_302", "http_502", "expired_410"):
        response = await client.post(f"{API}/test", json={"subscription_id": sub_id}, cookies=auth_cookies)
        result = response.json()
        assert result["ok"] == (expected == "ok (201)")
        assert result["status"] == expected
        assert body["endpoint"] not in response.text
    assert body["endpoint"] not in caplog.text
    assert (await client.get(f"{API}/status", cookies=auth_cookies)).json()["subscriptions"] == []
    assert len(requests) == 4
    headers = requests[0].headers
    assert headers["content-type"] == "application/octet-stream"
    assert headers["content-encoding"] == "aes128gcm"
    assert headers["ttl"] == "86400"
    assert headers["urgency"] in {"high", "normal"}
    assert headers["authorization"].startswith("vapid t=")
    assert headers["authorization"].endswith(", k=" + key)
    assert "crypto-key" not in headers
    assert all(request.url == body["endpoint"] for request in requests)


async def test_producers_honor_device_preferences_and_owned_watchlists(client, auth_cookies, monkeypatch):
    create_user("otheruser", "hash")
    other = {"token": create_session("otheruser")}
    for name, cookies, preferences in (
        ("watchlist", auth_cookies, {"notify_briefing": False}),
        ("t1", other, {"min_tier": "T1", "notify_watchman": False}),
        ("t0", other, {"notify_briefing": False}),
        ("paused", auth_cookies, {"enabled": False}),
    ):
        response = await client.post(f"{API}/subscribe", json=_subscribe_body(name), cookies=cookies)
        assert response.status_code == 200
        device_id = response.json()["subscription"]["id"]
        response = await client.put(
            f"{API}/preferences", json={"subscription_id": device_id, **preferences}, cookies=cookies
        )
        assert response.status_code == 200
    with get_db() as db:
        db.execute("INSERT INTO user_watchlist (username, ticker, updated_at) VALUES ('testuser','600519',0)")

    delivered = {}

    def gateway(subscription, payload, *, urgent):
        delivered[subscription["device_label"]] = (payload, urgent)
        return True, "ok (201)"

    monkeypatch.setattr(web_push, "_gateway_request", gateway)
    assert web_push.dispatch_radar_events([{"id": "event", "tier": "T1", "tickers": ["600519"]}]) == 2
    assert set(delivered) == {"watchlist", "t1"}
    radar_payload, urgent = delivered["watchlist"]
    assert radar_payload["tag"] == "prism-radar-event"
    assert radar_payload["url"] == "/prism?mode=radar"
    assert radar_payload["tier"] == "T1" and not urgent
    delivered.clear()
    assert web_push.dispatch_global_briefing({"title": "盘前观察"}) == 1
    assert set(delivered) == {"t1"}
    assert delivered["t1"][0]["url"] == "/prism?mode=radar"
    delivered.clear()
    assert (
        web_push.deliver_user_watchman_alert(
            "testuser", title="私人守望", subtitle="价格条件", body="命中", url="/prism?mode=intel"
        )
        is True
    )
    assert set(delivered) == {"watchlist"}
    watchman_payload, urgent = delivered["watchlist"]
    assert watchman_payload["url"] == "/prism?mode=intel" and urgent


async def test_install_assets_and_root_worker_scope(client):
    manifest = await client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.headers["cache-control"] == "no-cache"
    assert manifest.json()["id"] == manifest.json()["start_url"] == "/prism"
    assert manifest.json()["scope"] == "/"
    assert manifest.json()["display"] == "standalone"
    assert len(manifest.json()["shortcuts"]) == 3
    for filename, size in (("180", 180), ("192", 192), ("512", 512), ("maskable-512", 512)):
        icon = await client.get(f"/static/icons/pwa-{filename}.png")
        assert icon.status_code == 200
        assert icon.headers["content-type"] == "image/png"
        assert icon.content[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", icon.content[16:24]) == (size, size)
    worker = await client.get("/static/sw.js")
    assert worker.headers["service-worker-allowed"] == "/"
    assert worker.headers["cache-control"] == "no-cache, no-store, must-revalidate"
    assert "worker-src 'self'" in manifest.headers["content-security-policy"]
    assert "manifest-src 'self'" in manifest.headers["content-security-policy"]


def test_service_worker_notification_events_in_node():
    _node("--test", "tests/service_worker_cache.cjs")
