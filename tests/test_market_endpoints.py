"""Market data HTTP endpoints — happy + 503 + stale + 404."""

from unittest.mock import AsyncMock, patch

import pytest

from server.market.models import KLine, Quote


@pytest.fixture
async def market_client(client, auth_cookies):
    client.cookies.update(auth_cookies)
    return client


@pytest.mark.asyncio
async def test_quote_endpoint_happy_path(market_client):
    fake_quote = Quote(
        ticker="600519",
        price=1680.5,
        change=12.3,
        change_pct=0.74,
        timestamp=1718700000,
        source="akshare",
    )
    with patch("server.market.router.get_chain") as gc:
        chain = gc.return_value
        chain.get_quote = AsyncMock(return_value=(fake_quote, False))
        r = await market_client.get("/api/quote/600519")
    assert r.status_code == 200
    data = r.json()
    assert data["ticker"] == "600519"
    assert data["price"] == 1680.5
    assert data["stale"] is False
    assert data["source"] == "akshare"


@pytest.mark.asyncio
async def test_quote_endpoint_stale_path(market_client):
    fake_quote = Quote(
        ticker="600519",
        price=999.0,
        timestamp=1718700000,
        source="akshare",
        stale=True,
    )
    with patch("server.market.router.get_chain") as gc:
        chain = gc.return_value
        chain.get_quote = AsyncMock(return_value=(fake_quote, True))
        r = await market_client.get("/api/quote/600519")
    assert r.status_code == 200
    data = r.json()
    assert data["stale"] is True
    assert data["price"] == 999.0


@pytest.mark.asyncio
async def test_quote_endpoint_no_provider(market_client):
    from server.market.provider import NoProviderAvailable

    with patch("server.market.router.get_chain") as gc:
        chain = gc.return_value
        chain.get_quote = AsyncMock(side_effect=NoProviderAvailable("none"))
        r = await market_client.get("/api/quote/600519")
    assert r.status_code == 503
    body = r.json()
    assert body["error"] == "no_provider_available"


@pytest.mark.asyncio
async def test_quote_endpoint_invalid_ticker_rejected(market_client):
    r = await market_client.get("/api/quote/!!!invalid!!!")
    # 404 from the route param, or 422 from the chain — both acceptable
    assert r.status_code in (400, 404, 422)


@pytest.mark.asyncio
async def test_quote_endpoint_requires_auth(client):
    """The shared HTTP client is anonymous until a session is explicitly set."""
    with patch("server.market.router.get_chain") as factory:
        response = await client.get("/api/quote/600519")
    assert response.status_code == 401
    factory.assert_not_called()


async def test_quotes_batch_fetches_twenty_tickers_upstream_once(market_client, monkeypatch):
    from server.market import router, tencent_provider
    from server.market.cache import MarketCache
    from server.market.chain import ProviderChain

    tickers = [str(code) for code in range(600001, 600021)]
    calls = []

    def fetch(request, timeout):
        calls.append(request.full_url)
        return "\n".join(f'v_sh{ticker}="1~样本~{ticker}~2~1.95~1.98~100";' for ticker in tickers).encode(
            "gbk"
        )

    monkeypatch.setattr(tencent_provider, "_fetch_public", fetch)
    chain = ProviderChain([tencent_provider.TencentProvider()], cache=MarketCache())
    monkeypatch.setattr(router, "get_chain", lambda: chain)

    response = await market_client.get("/api/quotes", params={"tickers": ",".join(tickers)})

    assert response.status_code == 200
    quotes = response.json()["quotes"]
    assert list(quotes) == tickers
    assert all(quote["price"] == 2 and quote["volume"] == 10000 for quote in quotes.values())
    cached = await market_client.get(f"/api/quote/{tickers[0]}")
    assert cached.json() == quotes[tickers[0]]
    assert calls == ["https://qt.gtimg.cn/q=" + ",".join(f"sh{ticker}" for ticker in tickers)]


async def test_quotes_batch_uses_wrapped_batch_method(market_client, monkeypatch):
    from server.market import router

    batch = AsyncMock(return_value={"600519": {"ticker": "600519", "price": 1}})

    class WrappedChain:
        def get_quotes_batch(self, tickers):
            return batch(tickers)

    monkeypatch.setattr(router, "get_chain", WrappedChain)
    response = await market_client.get("/api/quotes?tickers=600519")

    assert response.status_code == 200
    assert response.json() == {"quotes": {"600519": {"ticker": "600519", "price": 1}}}
    batch.assert_awaited_once_with(["600519"])


async def test_quotes_batch_uses_single_quote_on_chains_without_batch_support(market_client):
    fake_quote = Quote(ticker="600519", price=1, timestamp=1, source="fixture")
    with patch("server.market.router.get_chain") as factory:
        chain = factory.return_value
        chain.get_quote = AsyncMock(return_value=(fake_quote, False))
        response = await market_client.get("/api/quotes", params={"tickers": "600519,invalid&param"})

    assert response.status_code == 200
    assert response.json()["quotes"] == {
        "600519": fake_quote.model_dump(),
        "invalid&param": {"error": "unavailable"},
    }
    chain.get_quote.assert_awaited_once_with("600519")
    chain.get_quotes_batch.assert_not_called()


@pytest.mark.asyncio
async def test_search_exact_code_has_direct_fallback(market_client):
    with patch("server.market.router.get_chain") as gc:
        chain = gc.return_value
        chain.search = AsyncMock(return_value=[])
        r = await market_client.get("/api/search?q=300607&limit=8")

    assert r.status_code == 200
    data = r.json()
    assert data["hits"][0]["ticker"] == "300607"
    assert data["hits"][0]["market"] == "SZ"


@pytest.mark.parametrize("adjustment", [None, "none", "qfq", "hfq"])
async def test_kline_http_preserves_requested_adjustment(market_client, adjustment):
    expected = adjustment or "none"
    bar = KLine(timestamp=1, open=10, high=10, low=10, close=10, volume=1, adjustment=expected)
    with patch("server.market.router.get_chain") as factory:
        chain = factory.return_value
        chain.get_kline = AsyncMock(return_value=([bar], False))
        response = await market_client.get(
            "/api/quote/600519/kline", params={} if adjustment is None else {"adjustment": adjustment}
        )
    assert response.status_code == 200
    chain.get_kline.assert_awaited_once_with("600519", period="1d", limit=120, adjustment=expected)
    data = response.json()
    assert data["adjustment"] == data["kline"][0]["adjustment"] == expected
    assert data["kline"][0]["turnover"] is None


async def test_invalid_adjustment_does_not_query_providers(market_client):
    with patch("server.market.router.get_chain") as factory:
        response = await market_client.get("/api/quote/600519/kline?adjustment=unknown")
    assert response.status_code == 422
    factory.assert_not_called()
