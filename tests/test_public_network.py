"""Startup-only transport injection must never enable an implicit fallback."""

import io
import urllib.request

import httpx
import pytest

from server import public_network
from server.market import tencent_provider
from server.market.provider import ProviderUnavailable


@pytest.fixture(autouse=True)
def empty_adapter(monkeypatch):
    monkeypatch.setattr(public_network, "_network", None)


class Adapter:
    def __init__(self):
        self.requests = []

    def handle(self, request):
        self.requests.append(request)
        return httpx.Response(
            302, headers={"Location": "https://other.invalid/", "Set-Cookie": "fixture=value"}
        )

    def sync_transport(self):
        return httpx.MockTransport(self.handle)

    def async_transport(self):
        return httpx.MockTransport(self.handle)

    def connect_tls(self, host, timeout):
        raise OSError("synthetic relay unavailable")


@pytest.mark.parametrize("invalid", [None, object(), {}, "http://proxy.invalid"])
def test_invalid_injection_is_not_installed(invalid):
    with pytest.raises(ValueError, match="configuration_invalid"):
        public_network.install(invalid)
    assert public_network.delegated() is False


def test_network_cannot_be_replaced_after_startup():
    public_network.install(Adapter())
    with pytest.raises(ValueError, match="configuration_invalid"):
        public_network.install(Adapter())
    assert public_network.delegated() is True
    with pytest.raises(OSError, match="relay unavailable"):
        public_network.connect_tls("www.sse.com.cn", 2)


async def test_sync_async_clients_share_injected_policy_without_redirects_or_cookies(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://private-proxy.invalid:9999")
    adapter = Adapter()
    public_network.install(adapter)
    with public_network.sync_client() as client:
        assert client.get("https://www.sse.com.cn/first").status_code == 302
    async with public_network.async_client() as client:
        assert (await client.get("https://www.shfe.com.cn/second")).status_code == 302
    assert [request.url.host for request in adapter.requests] == ["www.sse.com.cn", "www.shfe.com.cn"]
    assert all("cookie" not in r.headers and "authorization" not in r.headers for r in adapter.requests)


async def test_direct_clients_reuse_transports_and_isolate_cookies(monkeypatch):
    sync_calls, async_calls = [], []

    def handle_sync(transport, request):
        sync_calls.append((transport, request.headers.get("Cookie")))
        return httpx.Response(200, headers={"Set-Cookie": "fixture=sync"})

    async def handle_async(transport, request):
        async_calls.append((transport, request.headers.get("Cookie")))
        return httpx.Response(200, headers={"Set-Cookie": "fixture=async"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle_sync)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async)
    url = "https://example.invalid/public-data"
    try:
        with public_network.sync_client() as first:
            first.get(url)
            assert first.cookies["fixture"] == "sync"
        with public_network.sync_client() as second:
            second.get(url)
        async with public_network.async_client() as first:
            await first.get(url)
            assert first.cookies["fixture"] == "async"
        async with public_network.async_client() as second:
            await second.get(url)
        async with public_network.async_client(limits=httpx.Limits(max_connections=1)) as custom:
            await custom.get(url)

        assert sync_calls[0][0] is sync_calls[1][0]
        assert async_calls[0][0] is async_calls[1][0] and async_calls[1][0] is not async_calls[2][0]
        assert all(cookie is None for _, cookie in sync_calls + async_calls)
    finally:
        await public_network.close_shared_transports()


def test_tencent_honors_a_replaced_urlopen_with_the_same_body_limit(monkeypatch):
    seen = []

    def urlopen(request, *, timeout):
        seen.append((request.full_url, timeout))
        return io.BytesIO(b"synthetic public response")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    req = urllib.request.Request("https://example.invalid/public-data")
    assert tencent_provider._fetch_public(req, 2.5) == b"synthetic public response"
    with pytest.raises(ProviderUnavailable, match="response too large"):
        tencent_provider._fetch_public(req, 2.5, max_bytes=4)
    assert seen == [(req.full_url, 2.5), (req.full_url, 2.5)]


@pytest.mark.parametrize("value", [None, object(), "http://proxy.invalid"])
def test_invalid_sync_transport_cannot_fall_back_to_direct(value):
    class Invalid(Adapter):
        def sync_transport(self):
            return value

    public_network.install(Invalid())
    with pytest.raises(ValueError, match="transport_invalid"):
        public_network.sync_client()


@pytest.mark.parametrize("value", [None, object(), "http://proxy.invalid"])
def test_invalid_async_transport_cannot_fall_back_to_direct(value):
    class Invalid(Adapter):
        def async_transport(self):
            return value

    public_network.install(Invalid())
    with pytest.raises(ValueError, match="transport_invalid"):
        public_network.async_client()
