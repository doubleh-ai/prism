"""Synthetic model traffic verifies startup injection and purpose isolation."""

import asyncio
import json

import httpx
import pytest

from server import model_network, public_network
from server.agent import provider, vision


@pytest.fixture(autouse=True)
def isolated_networks(monkeypatch):
    monkeypatch.setattr(model_network, "_network", None)
    monkeypatch.setattr(public_network, "_network", None)


@pytest.fixture(autouse=True)
def temp_data_dir(tmp_path):
    return tmp_path


def frame(kind, **fields):
    return ("event: " + kind + "\ndata: " + json.dumps({"type": kind, **fields}) + "\n\n").encode()


def answer():
    return b"".join(
        [
            frame(
                "message_start", message={"role": "assistant", "content": [], "usage": {"input_tokens": 2}}
            ),
            frame("content_block_start", index=0, content_block={"type": "text", "text": ""}),
            frame("content_block_delta", index=0, delta={"type": "text_delta", "text": "synthetic answer"}),
            frame("content_block_stop", index=0),
            frame("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 2}),
            frame("message_stop"),
        ]
    )


def config(*, purpose="research", vendor="deepseek"):
    return {
        "base_url": {
            "deepseek": "https://api.deepseek.com/anthropic",
            "minimax": "https://api.minimax.io/anthropic/v1",
            "minimax-cn": "https://api.minimaxi.com/anthropic/v1",
            "minimax-cn-current": "https://api.minimax.cn/anthropic/v1",
            "openai": "https://api.openai.com/v1",
        }[vendor],
        "model": "synthetic-model",
        "api_key": "synthetic-provider-authentication",
        "protocol": "openai_responses" if vendor == "openai" else "anthropic_messages",
        "_model_purpose": purpose,
    }


async def consume(cfg, **changes):
    options = dict(system="synthetic system", tools=[], model_cfg=cfg, max_tokens=100, timeout_seconds=2)
    options.update(changes)
    return [event async for event in provider.stream([{"role": "user", "content": "synthetic"}], **options)]


class Adapter:
    def __init__(self, *, status=200):
        self.status, self.routes, self.requests, self.transports = status, [], [], []

    def async_transport(self, **route):
        self.routes.append(route)

        def handle(request):
            self.requests.append(request)
            return httpx.Response(
                self.status, content=answer(), headers={"content-type": "text/event-stream"}
            )

        transport = httpx.MockTransport(handle)
        self.transports.append(transport)
        return transport


@pytest.mark.parametrize("value", [None, {}, object(), "https://arbitrary.invalid"])
def test_only_startup_network_objects_can_be_installed(value):
    with pytest.raises(model_network.ModelNetworkError, match="configuration_invalid"):
        model_network.install(value)
    assert not model_network.delegated()


def test_installed_network_cannot_be_replaced():
    model_network.install(Adapter())
    with pytest.raises(model_network.ModelNetworkError, match="configuration_invalid"):
        model_network.install(Adapter())


@pytest.mark.parametrize("vendor", ["deepseek", "minimax", "minimax-cn", "minimax-cn-current", "openai"])
async def test_native_protocols_use_their_fixed_model_transport_without_giving_it_credentials(vendor):
    adapter = Adapter(status=401)
    model_network.install(adapter)
    cfg = config(vendor=vendor)
    with pytest.raises(provider.ProviderError, match="provider_auth_error"):
        await consume(cfg)
    assert len(adapter.requests) == len(adapter.routes) == 1
    route = adapter.routes[0]
    assert route == {"purpose": "research", "model": cfg["model"], "endpoint": str(adapter.requests[0].url)}
    assert cfg["api_key"] not in repr(route)
    assert str(adapter.requests[0].url) in model_network.ENDPOINTS


async def test_each_purpose_call_owns_a_fresh_transport_and_keeps_payload_metadata_local(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://synthetic-must-not-be-used.invalid:9")
    adapter = Adapter()
    model_network.install(adapter)
    for purpose in ("research", "auxiliary"):
        events = await consume(config(purpose=purpose))
        assert events[-1]["type"] == "done"
    assert len({id(t) for t in adapter.transports}) == 2
    assert [r["purpose"] for r in adapter.routes] == ["research", "auxiliary"]
    for req in adapter.requests:
        body = json.loads(req.content)
        assert body["model"] == "synthetic-model" and "_model_purpose" not in body
        assert req.headers["x-api-key"] == "synthetic-provider-authentication"
        assert "cookie" not in req.headers and "proxy-authorization" not in req.headers


@pytest.mark.parametrize("value", [None, object(), "https://direct.invalid"])
async def test_missing_delegated_transport_never_falls_back_to_direct_http(value, monkeypatch):
    class Invalid:
        def async_transport(self, **route):
            return value

    model_network.install(Invalid())
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kw: pytest.fail("direct connection"))
    with pytest.raises(provider.ProviderError, match="provider_configuration_error"):
        await consume(config())


@pytest.mark.parametrize("purpose", [None, "work_planning", "repair", "research?scope=all", ["research"]])
async def test_unknown_or_missing_purpose_is_rejected_before_transport_creation(purpose):
    adapter = Adapter()
    model_network.install(adapter)
    with pytest.raises(provider.ProviderError, match="provider_configuration_error"):
        await consume(config(purpose=purpose))
    assert adapter.routes == adapter.requests == []


async def test_delegated_failure_does_not_leak_diagnostics_or_select_a_different_provider():
    class Broken:
        def async_transport(self, **route):
            raise ValueError("synthetic-private-diagnostic-and-key")

    model_network.install(Broken())
    with pytest.raises(provider.ProviderError) as caught:
        await consume(config())
    assert str(caught.value) == "provider_configuration_error"
    assert "synthetic" not in repr(caught.value)


async def test_invalid_model_request_does_not_allocate_a_transport():
    adapter = Adapter()
    model_network.install(adapter)
    with pytest.raises(provider.ProviderError, match="provider_input_error"):
        await consume(config(), max_tokens=0)
    assert adapter.routes == []


async def test_explicit_provider_transport_cannot_override_installed_policy():
    adapter = Adapter()
    model_network.install(adapter)
    local = provider.AnthropicMessagesProvider(
        transport=httpx.MockTransport(lambda req: pytest.fail("override"))
    )
    with pytest.raises(provider.ProviderError, match="provider_configuration_error"):
        _ = [
            e
            async for e in local.stream(
                [{"role": "user", "content": "synthetic"}],
                system="synthetic",
                tools=[],
                model_cfg=config(),
                max_tokens=10,
                timeout_seconds=1,
            )
        ]
    assert adapter.routes == []


async def test_factory_cancellation_propagates_without_replacing_the_network():
    class Cancelled:
        def async_transport(self, **route):
            raise asyncio.CancelledError()

    model_network.install(Cancelled())
    with pytest.raises(asyncio.CancelledError):
        await consume(config())
    assert model_network.delegated()


def test_public_data_attachment_does_not_enable_model_network():
    class DataOnly:
        def async_transport(self):
            return httpx.MockTransport(lambda req: pytest.fail("public data must not carry model requests"))

        sync_transport = async_transport

        def connect_tls(self, host, timeout):
            raise OSError("synthetic")

    public_network.install(DataOnly())
    assert public_network.delegated() and not model_network.delegated()


class SyncAdapter(Adapter):
    def __init__(self, handler):
        super().__init__()
        self.handler = handler

    def sync_transport(self, **route):
        self.routes.append(route)

        def handle(request):
            self.requests.append(request)
            return self.handler(request)

        transport = httpx.MockTransport(handle)
        self.transports.append(transport)
        return transport


def test_install_rejects_noncallable_sync_factory():
    adapter = Adapter()
    adapter.sync_transport = False
    with pytest.raises(model_network.ModelNetworkError, match="^model_network_configuration_invalid$"):
        model_network.install(adapter)
    assert not model_network.delegated()


def test_sync_client_delegates_with_fresh_transport_and_preserves_http_settings(monkeypatch):
    monkeypatch.setattr(public_network, "sync_client", lambda **kw: pytest.fail("public fallback"))
    adapter = SyncAdapter(lambda _: httpx.Response(302, headers={"Location": "https://redirect.invalid"}))
    model_network.install(adapter)
    endpoint = "https://api.openai.com/v1"
    route = {"purpose": "auxiliary", "endpoint": endpoint, "model": "probe"}
    assert model_network.sync_transport(**route) is adapter.transports[0]
    with model_network.sync_client(endpoint=endpoint, timeout=3, headers={"X-Test": "synthetic"}) as client:
        assert not client.trust_env
        response = client.get(f"{endpoint}/models")
        assert response.status_code == 302
        assert response.history == []
        assert response.request.headers["X-Test"] == "synthetic"
        assert response.request.extensions["timeout"]["read"] == 3
    assert adapter.routes == [route, route]
    assert len(adapter.requests) == 1
    assert adapter.transports[0] is not adapter.transports[1]


@pytest.mark.parametrize(
    "adapter", [None, Adapter(), type("AsyncOnly", (Adapter,), {"sync_transport": None})()]
)
def test_sync_client_preserves_public_fallback_without_sync_factory(adapter, monkeypatch):
    if adapter is not None:
        model_network.install(adapter)
    public_client = object()
    calls = []

    def public_sync_client(**options):
        calls.append(options)
        return public_client

    monkeypatch.setattr(public_network, "sync_client", public_sync_client)
    headers = {"Accept": "application/json"}
    limits = httpx.Limits(max_connections=2)
    endpoint = "https://unlisted.invalid/v1"
    assert model_network.sync_transport(purpose=None, endpoint=endpoint, model="probe") is None
    assert (
        model_network.sync_client(endpoint=endpoint, timeout=2, headers=headers, limits=limits)
        is public_client
    )
    assert calls == [{"timeout": 2, "headers": headers, "limits": limits}]


@pytest.mark.parametrize(
    "change",
    [
        {"purpose": None},
        {"purpose": "other"},
        {"endpoint": "https://unlisted.invalid/v1"},
        {"endpoint": 5},
        {"model": ""},
        {"model": "x" * 129},
        {"model": "nonascii-模型"},
        {"model": "with\ncontrol"},
    ],
)
def test_sync_transport_rejects_invalid_routes_before_delegating(change):
    adapter = SyncAdapter(lambda _: pytest.fail("unexpected model request"))
    model_network.install(adapter)
    route = {"purpose": "auxiliary", "endpoint": "https://api.deepseek.com", "model": "probe"}
    with pytest.raises(model_network.ModelNetworkError, match="^model_network_route_invalid$"):
        model_network.sync_transport(**(route | change))
    assert adapter.routes == []


def test_sync_transport_accepts_existing_async_endpoint():
    adapter = SyncAdapter(lambda _: pytest.fail("unexpected model request"))
    model_network.install(adapter)
    transport = model_network.sync_transport(
        purpose="research", endpoint="https://api.openai.com/v1/responses", model="x" * 128
    )
    assert transport is adapter.transports[0]


@pytest.mark.parametrize("raises", [False, True])
def test_sync_factory_failure_is_sanitized_without_public_fallback(raises, monkeypatch):
    class Broken(Adapter):
        def sync_transport(self, **route):
            if raises:
                raise ValueError("synthetic-private-diagnostic-and-key")
            return None

    model_network.install(Broken())
    monkeypatch.setattr(public_network, "sync_client", lambda **kw: pytest.fail("public fallback"))
    expected = "model_network_unavailable" if raises else "model_network_transport_invalid"
    with pytest.raises(model_network.ModelNetworkError, match=f"^{expected}$") as caught:
        model_network.sync_client(endpoint="https://api.deepseek.com")
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    "base, endpoint",
    [
        ("https://api.openai.com/v1/chat/completions", "https://api.openai.com/v1"),
        ("https://open.bigmodel.cn/api/paas/v4", "https://open.bigmodel.cn/api"),
        ("https://open.bigmodel.cn/apix", None),
        ("https://gateway.invalid/v1", None),
    ],
)
def test_vision_routes_known_endpoints_and_preserves_custom_fallback(base, endpoint, monkeypatch):
    def respond(request):
        assert request.headers["Authorization"] == "Bearer synthetic-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "synthetic digest"}}]})

    public_calls = []

    def public_client(**options):
        public_calls.append(options)
        return httpx.Client(transport=httpx.MockTransport(respond), **options)

    monkeypatch.setattr(vision, "_resolve_gemini_key", lambda: "")
    monkeypatch.setattr(vision, "_resolve_openai_vision", lambda: ("synthetic-key", base))
    monkeypatch.setattr(vision.config, "OPENAI_MODEL_ID", "synthetic-model", raising=False)
    monkeypatch.setattr(public_network, "sync_client", public_client)
    adapter = SyncAdapter(respond)
    model_network.install(adapter)
    assert vision.extract_ephemeral_image_digest("data:image/png;base64,YWFhYWFhYWFhYWFhYWFhYQ==") == (
        "synthetic digest"
    )
    if endpoint:
        assert adapter.routes == [{"purpose": "auxiliary", "endpoint": endpoint, "model": "synthetic-model"}]
        assert public_calls == []
    else:
        assert adapter.routes == []
        assert len(public_calls) == 1


def test_vision_vertex_retry_delegates_its_own_endpoint(monkeypatch):
    def respond(request):
        if request.url.host == "generativelanguage.googleapis.com":
            return httpx.Response(403)
        return httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": "synthetic digest"}]}}]}
        )

    monkeypatch.setattr(vision, "_resolve_gemini_key", lambda: "AQ.synthetic-key")
    monkeypatch.setattr(vision, "_resolve_openai_vision", lambda: pytest.fail("unexpected OpenAI fallback"))
    monkeypatch.setattr(public_network, "sync_client", lambda **kw: pytest.fail("public fallback"))
    adapter = SyncAdapter(respond)
    model_network.install(adapter)
    assert vision.extract_ephemeral_image_digest("data:image/png;base64,YWFhYWFhYWFhYWFhYWFhYQ==") == (
        "synthetic digest"
    )
    assert [route["endpoint"] for route in adapter.routes] == [
        "https://generativelanguage.googleapis.com/v1beta",
        "https://aiplatform.googleapis.com/v1",
    ]
    assert all(route["model"] == "gemini-2.5-flash" for route in adapter.routes)
