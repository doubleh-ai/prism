"""Provider Protocol + error types — interface contract."""

from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from server.market import tencent_provider
from server.market.cache import MarketCache
from server.market.chain import ProviderChain
from server.market.models import Fundamentals, Quote, SearchHit
from server.market.provider import (
    MarketDataProvider,
    NoProviderAvailable,
    ProviderError,
    ProviderNotFound,
    ProviderUnavailable,
)


def test_provider_error_inherits_exception():
    assert issubclass(ProviderError, Exception)


def test_provider_not_found_inherits_provider_error():
    assert issubclass(ProviderNotFound, ProviderError)


def test_provider_unavailable_inherits_provider_error():
    assert issubclass(ProviderUnavailable, ProviderError)


def test_no_provider_available_inherits_provider_error():
    assert issubclass(NoProviderAvailable, ProviderError)


def test_protocol_is_runtime_checkable():
    class Fake:
        name = "fake"

        async def get_quote(self, ticker):
            return Quote(ticker=ticker, price=1.0, timestamp=1, source="fake")

        async def get_kline(self, ticker, period="1d", limit=120, *, adjustment="none"):
            return []

        async def get_fundamentals(self, ticker):
            return Fundamentals(ticker=ticker, timestamp=1, source="fake")

        async def search(self, query, limit=10):
            return []

        async def health(self):
            return True

    f = Fake()
    assert isinstance(f, MarketDataProvider)


class _FakeStockFrame:
    empty = False

    def __init__(self, rows):
        self.rows = rows

    def iterrows(self):
        yield from enumerate(self.rows)


@pytest.mark.asyncio
async def test_akshare_search_ranks_exact_code_and_initials(monkeypatch):
    from server.market import akshare_provider as provider_mod

    monkeypatch.setattr(provider_mod, "_AKSHARE_AVAILABLE", True)
    monkeypatch.setattr(
        provider_mod,
        "_stock_list_cache",
        lambda: _FakeStockFrame(
            [
                {"code": "300600", "name": "国瑞科技"},
                {"code": "300601", "name": "康泰生物"},
                {"code": "300607", "name": "拓斯达"},
                {"code": "600519", "name": "贵州茅台"},
            ]
        ),
    )

    provider = provider_mod.AkshareProvider()

    hits = await provider.search("300607", limit=5)
    assert hits[0].ticker == "300607"
    assert hits[0].name == "拓斯达"

    hits = await provider.search("sz300607", limit=5)
    assert hits[0].ticker == "300607"

    hits = await provider.search("tsd", limit=5)
    assert hits[0].ticker == "300607"

    hits = await provider.search("gzm", limit=5)
    assert hits[0].ticker == "600519"


async def test_tencent_search_parses_mainland_securities_and_preserves_symbol_identity(monkeypatch):
    category = r'v_cate_hint="idx_sh000001~\u4e0a\u8bc1\u6307\u6570~SZZS";'
    payload = (
        f"{category}\r\n"
        r'v_hint="sh~510300~\u6caa\u6df1300ETF~hs300etf~ETF'
        r"^sh~000001~\u4e0a\u8bc1\u6307\u6570~szzs~ZS"
        r"^sz~000001~\u5e73\u5b89\u94f6\u884c~payh~GP-A"
        r"^sz~000001~duplicate~dup~GP-A"
        r"^hk~000001~foreign~hk~GP^jj~000001~off-exchange~jj~KJ"
        r"^sz~200002~B share~wkb~GP-B^sz~12345~bad code~bad~GP-A"
        r"^sz~000002~\ud800~bad~GP-A^malformed"
        r"^bj~920001~\u5317\u4ea4\u6240\u793a\u4f8b~bj~GP-A"
        r'^sh~000300~\u6caa\u6df1300~hs300~ZS";'
    ).encode("ascii")
    calls = []

    def fetch(req, timeout, max_bytes):
        calls.append((req.full_url, timeout, max_bytes))
        return payload

    monkeypatch.setattr(tencent_provider, "_fetch_public", fetch)
    fallback = AsyncMock()
    provider = tencent_provider.TencentProvider()
    chain = ProviderChain([provider, SimpleNamespace(search=fallback)], cache=MarketCache())

    hits = await chain.search("平安 &/")
    assert hits == [
        SearchHit(ticker="510300", name="沪深300ETF", market="SH"),
        SearchHit(ticker="000001", name="平安银行", market="SZ"),
        SearchHit(ticker="920001", name="北交所示例", market="BJ"),
        SearchHit(ticker="000300", name="沪深300", market="SH"),
    ]
    fallback.assert_not_awaited()
    assert await provider.search("平安 &/", limit=2) == hits[:2]
    assert await provider.search("000001.SH", limit=1) == [
        SearchHit(ticker="000001", name="上证指数", market="SH")
    ]
    assert calls == [
        ("https://smartbox.gtimg.cn/s3/?v=2&t=all&c=1&q=%E5%B9%B3%E5%AE%89%20%26%2F", 2.5, 65536),
        ("https://smartbox.gtimg.cn/s3/?v=2&t=all&c=1&q=%E5%B9%B3%E5%AE%89%20%26%2F", 2.5, 65536),
        ("https://smartbox.gtimg.cn/s3/?v=2&t=all&c=1&q=000001", 2.5, 65536),
    ]


@pytest.mark.parametrize("payload", [b'v_hint="N";', b'{"unexpected":true}', b"x" * 65537, None])
async def test_tencent_search_falls_back_on_empty_or_failed_response(monkeypatch, payload):
    def urlopen(req, timeout):
        if payload is None:
            raise TimeoutError
        return BytesIO(payload)

    monkeypatch.setattr(tencent_provider.urllib.request, "urlopen", urlopen)
    hits = [SearchHit(ticker="600519", name="贵州茅台", market="SH")]
    fallback = AsyncMock(return_value=hits)
    chain = ProviderChain(
        [tencent_provider.TencentProvider(), SimpleNamespace(search=fallback)],
        cache=MarketCache(),
    )

    assert await chain.search("gzm", limit=5) == hits
    fallback.assert_awaited_once_with("gzm", limit=5)
