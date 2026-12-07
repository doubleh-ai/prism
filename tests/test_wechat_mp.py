import hashlib
import json
import logging
import xml.etree.ElementTree as ET

import httpx
import pytest

from server import event_radar, wechat_mp
from server.database import get_db

CALLBACK = "/api/wechat/mp/callback"
ADMIN = "/api/admin/wechat-mp"
USER = "/api/wechat/mp"
APP_ID = "synthetic-wechat-app"
APP_SECRET = "synthetic-wechat-secret"
CALLBACK_TOKEN = "syntheticCallbackToken"
OPENID = "synthetic_openid_01"
CSRF = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture(autouse=True)
def isolated_wechat_settings(monkeypatch):
    for field in ("APP_ID", "APP_SECRET", "TOKEN", "TEMPLATE_ID", "CLICK_URL", "ACCOUNT_LABEL"):
        monkeypatch.delenv(f"WECHAT_MP_{field}", raising=False)
    monkeypatch.setattr(wechat_mp, "_token_cache", ("", "", 0.0))


@pytest.fixture
def configured_gateway():
    return wechat_mp.save_admin_wechat_mp_config(
        enabled=True,
        app_id=APP_ID,
        app_secret=APP_SECRET,
        callback_token=CALLBACK_TOKEN,
        template_id="synthetic-template",
        click_url="https://example.com/prism",
        account_label="微信测试号",
    )


@pytest.fixture
async def raw_client():
    from server.main import app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


def signed_params(**fields):
    timestamp, nonce = "1700000000", "654321"
    signature = hashlib.sha1("".join(sorted((CALLBACK_TOKEN, timestamp, nonce))).encode()).hexdigest()
    return {"timestamp": timestamp, "nonce": nonce, "signature": signature, **fields}


def callback_xml(**fields):
    root = ET.Element("xml")
    messages = {"FromUserName": OPENID, "ToUserName": "synthetic-account", **fields}
    for key, value in messages.items():
        ET.SubElement(root, key).text = value
    return ET.tostring(root, encoding="utf-8")


def stub_wechat(monkeypatch, handler):
    def client(*, timeout):
        assert timeout == 8.0
        return httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout)

    monkeypatch.setattr(wechat_mp.public_network, "sync_client", client)


def stub_qrcode(monkeypatch, *, unauthorized=False):
    seen = []

    def handler(request):
        seen.append(request)
        match request.url.path:
            case "/cgi-bin/token":
                return httpx.Response(200, json={"access_token": "synthetic-access", "expires_in": 7200})
            case "/cgi-bin/qrcode/create":
                if unauthorized:
                    return httpx.Response(200, json={"errcode": 48001})
                return httpx.Response(200, json={"ticket": "qr+/="})
            case "/cgi-bin/showqrcode":
                return httpx.Response(
                    200, content=b"\xff\xd8\xff\xd9", headers={"Content-Type": "image/jpeg"}
                )
        pytest.fail(f"unexpected WeChat request: {request.url.path}")

    stub_wechat(monkeypatch, handler)
    return seen


async def test_callback_url_challenge_before_gateway_is_enabled(raw_client):
    params = signed_params(echostr="挑战-response")
    assert (await raw_client.get(CALLBACK, params=params)).status_code == 503
    wechat_mp.save_admin_wechat_mp_config(callback_token=CALLBACK_TOKEN)
    challenge = await raw_client.get(CALLBACK, params=params)
    assert challenge.status_code == 200
    assert challenge.text == "挑战-response"
    assert challenge.headers["content-type"] == "text/plain; charset=utf-8"
    assert (await raw_client.get(CALLBACK, params={**params, "signature": "invalid"})).status_code == 403
    assert (
        await raw_client.post(CALLBACK, params={**params, "signature": "invalid"}, content=b"<xml/>")
    ).status_code == 403


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        (b"<!DOCTYPE xml><xml/>", 400),
        (b"<!eNtItY blocked 'value'><xml/>", 400),
        (b"<xml>" + (b"x" * 65536) + b"</xml>", 413),
    ],
)
async def test_callback_rejects_unsafe_xml(raw_client, configured_gateway, payload, status):
    response = await raw_client.post(CALLBACK, params=signed_params(), content=payload)
    assert response.status_code == status


@pytest.mark.parametrize("event", ["subscribe", "SCAN"])
@pytest.mark.parametrize("scope", ["user", "ops"])
async def test_qr_callback_binds_only_its_scope(
    raw_client, auth_cookies, ops_headers, test_user, configured_gateway, monkeypatch, event, scope
):
    stub_qrcode(monkeypatch)
    owner = test_user["username"]
    if scope == "ops":
        bind = await raw_client.post(f"{ADMIN}/bind-ops-qr", headers=ops_headers, json={"label": "值班微信"})
    else:
        bind = await raw_client.post(f"{USER}/bind-session", cookies=auth_cookies, headers=CSRF)
    assert bind.status_code == 200
    scene = bind.json()["scene_str"]
    key = f"qrscene_{scene}" if event == "subscribe" else scene
    payload = callback_xml(MsgType="event", Event=event, EventKey=key, ToUserName="account]]>name")
    reply = await raw_client.post(CALLBACK, params=signed_params(), content=payload)
    assert reply.status_code == 200
    xml = ET.fromstring(reply.content)
    assert xml.findtext("ToUserName") == OPENID
    assert xml.findtext("FromUserName") == "account]]>name"
    assert xml.findtext("MsgType") == "text"
    assert "绑定" in xml.findtext("Content")

    paths = {"user": f"{USER}/bind-session/{scene}", "ops": f"{ADMIN}/bind-ops-qr/{scene}"}
    user_poll = await raw_client.get(paths["user"], cookies=auth_cookies)
    ops_poll = await raw_client.get(paths["ops"], headers=ops_headers)
    with get_db() as db:
        personal = db.execute("SELECT * FROM user_radar_channels WHERE username=?", [owner]).fetchone()
        ops = db.execute("SELECT * FROM radar_push_endpoints WHERE provider='wechat_mp'").fetchall()
    if scope == "ops":
        assert personal is None
        assert len(ops) == 1
        assert ops[0]["owner"] == event_radar.SYSTEM_OWNER
        assert ops[0]["endpoint_secret"] == OPENID
        assert ops[0]["label"] == "值班微信"
        assert ops_poll.json()["status"] == "bound"
        assert user_poll.status_code == 404
    else:
        assert not ops
        assert personal["provider"] == "wechat_mp"
        assert personal["endpoint_secret"] == OPENID and personal["enabled"] == 1
        assert user_poll.json()["status"] == "bound"
        assert ops_poll.status_code == 404


async def test_bind_code_fallback_and_wechat_unbind(
    raw_client, test_user, auth_cookies, configured_gateway, monkeypatch
):
    seen = stub_qrcode(monkeypatch, unauthorized=True)
    owner = test_user["username"]
    session = wechat_mp.create_bind_session(owner)
    assert session["qr_data_url"] == ""
    assert session["qr_unavailable_reason"] == "api_unauthorized_use_bind_code"
    assert len(session["bind_code"]) == 6 and session["bind_code"].isdigit()
    assert all(request.url.path != "/cgi-bin/showqrcode" for request in seen)
    reply = await raw_client.post(
        CALLBACK,
        params=signed_params(),
        content=callback_xml(MsgType="text", Content=f" 绑定 {session['bind_code']} "),
    )
    assert ET.fromstring(reply.content).findtext("MsgType") == "text"
    status = (await raw_client.get(f"{USER}/status", cookies=auth_cookies)).json()
    assert status["bound"] and status["enabled"] and status["masked_openid"] != OPENID
    event_radar.add_ops_push_channel(provider="wechat_mp", secret=OPENID)

    reply = await raw_client.post(
        CALLBACK, params=signed_params(), content=callback_xml(MsgType="text", Content="解绑")
    )
    assert "微信提醒已停止" in ET.fromstring(reply.content).findtext("Content")
    cfg = event_radar.get_user_push_config(owner)
    assert not cfg["enabled"] and not cfg["has_secret"]
    assert not event_radar.list_ops_push_channels()[0]["enabled"]


def test_qrcode_image_uses_direct_host_and_embedded_data(configured_gateway, monkeypatch):
    seen = stub_qrcode(monkeypatch)
    session = wechat_mp.create_bind_session("owner")
    assert [req.url.host for req in seen[-2:]] == ["api.weixin.qq.com", "mp.weixin.qq.com"]
    assert json.loads(seen[-2].content) == {
        "expire_seconds": 600,
        "action_name": "QR_STR_SCENE",
        "action_info": {"scene": {"scene_str": session["scene_str"]}},
    }
    assert seen[-1].url.query == b"ticket=qr%2B%2F%3D"
    assert session["qr_data_url"] == "data:image/jpeg;base64,/9j/2Q=="


def test_token_cache_refresh_retry_and_radar_delivery(configured_gateway, monkeypatch):
    tokens = []
    pushes = []

    def handler(request):
        assert request.url.host == "api.weixin.qq.com"
        if request.url.path == "/cgi-bin/token":
            assert request.url.params["appid"] == APP_ID
            assert request.url.params["secret"] == APP_SECRET
            assert request.url.params["grant_type"] == "client_credential"
            tokens.append(f"cached-token-{len(tokens) + 1}")
            return httpx.Response(200, json={"access_token": tokens[-1], "expires_in": 7200})
        assert request.url.path == "/cgi-bin/message/template/send"
        pushes.append((request.url.params["access_token"], json.loads(request.content)))
        return httpx.Response(200, json={"errcode": 40001 if len(pushes) == 1 else 0})

    stub_wechat(monkeypatch, handler)
    first = wechat_mp.get_access_token(force_refresh=True)
    assert wechat_mp.get_access_token() == first
    assert len(tokens) == 1
    assert event_radar.send_push_notification(
        "wechat_mp", OPENID, title="风向雷达", subtitle="事件", body="摘要"
    ) == (True, "ok (wechat_mp)")
    assert len(tokens) == 2
    assert [token for token, _ in pushes] == tokens
    assert pushes[0][1] == pushes[1][1]
    payload = pushes[-1][1]
    assert payload["touser"] == OPENID and payload["template_id"] == "synthetic-template"
    assert payload["url"] == "https://example.com/prism"
    assert payload["data"]["first"] == {"value": "风向雷达"}
    assert payload["data"]["keyword2"] == {"value": "摘要"}


def test_signed_callback_query_is_redacted_from_uvicorn_access_log():
    from server.middleware import _wechat_url_filter

    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("local", "POST", f"{CALLBACK}?signature=synthetic-signature", "1.1", 200),
        None,
    )
    assert _wechat_url_filter.filter(record)
    assert record.getMessage() == f'local - "POST {CALLBACK} HTTP/1.1" 200'


@pytest.mark.parametrize(
    ("url", "query"),
    [
        ("https://api.weixin.qq.com/cgi-bin/token", f"secret={APP_SECRET}"),
        ("https://api.weixin.qq.com/cgi-bin/message/template/send", "access_token=synthetic-access"),
        ("https://mp.weixin.qq.com/cgi-bin/showqrcode", "ticket=synthetic-ticket"),
    ],
)
def test_credentials_are_redacted_from_httpx_request_logs(url, query):
    from server.middleware import _wechat_url_filter

    record = logging.LogRecord(
        "httpx",
        logging.INFO,
        "",
        0,
        'HTTP Request: %s %s "%s %d %s"',
        ("GET", httpx.URL(f"{url}?{query}"), "HTTP/1.1", 200, "OK"),
        None,
    )
    assert _wechat_url_filter.filter(record)
    assert record.getMessage() == f'HTTP Request: GET {url} "HTTP/1.1 200 OK"'


async def test_private_ticket_isolation_and_bind_csrf(
    raw_client, auth_cookies, configured_gateway, monkeypatch
):
    stub_qrcode(monkeypatch)
    other = wechat_mp.create_bind_session("other-user")
    assert (
        await raw_client.get(f"{USER}/bind-session/{other['scene_str']}", cookies=auth_cookies)
    ).status_code == 404
    assert (await raw_client.post(f"{USER}/bind-session", cookies=auth_cookies)).status_code == 403
    assert (await raw_client.post(f"{USER}/unbind", cookies=auth_cookies)).status_code == 403


async def test_admin_secret_is_masked_and_blank_edit_preserves_it(
    raw_client, auth_cookies, ops_headers, configured_gateway
):
    assert (await raw_client.get(ADMIN, cookies=auth_cookies)).status_code == 403
    cfg = (await raw_client.get(ADMIN, headers=ops_headers)).json()
    assert cfg["masked_secret"] == "****" + APP_SECRET[-4:]
    assert cfg["has_secret"] and cfg["ready"] and "app_secret" not in cfg
    assert cfg["callback_path"] == CALLBACK and cfg["callback_token"] == CALLBACK_TOKEN
    response = await raw_client.put(ADMIN, headers=ops_headers, json={"app_secret": cfg["masked_secret"]})
    assert response.status_code == 422
    response = await raw_client.put(
        ADMIN, headers=ops_headers, json={"app_secret": "", "generate_token": True}
    )
    assert response.status_code == 200
    cfg = (await raw_client.get(ADMIN, headers=ops_headers)).json()
    assert cfg["masked_secret"] == "****" + APP_SECRET[-4:]
    assert len(cfg["callback_token"]) == 32 and cfg["callback_token"].isalnum()
