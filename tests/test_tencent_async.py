"""Synthetic public transport; worker ownership, bounds and market semantics."""

import asyncio
import json
import threading
from pathlib import Path

import httpx
import pandas as pd
import pytest

from server import public_network
from server.market import tencent_provider
from server.market.provider import ProviderUnavailable


@pytest.fixture
def network(monkeypatch):
    state = {"requests": [], "handler": None}

    def handle(request):
        state["requests"].append(request)
        return state["handler"](request)

    class Adapter:
        def sync_transport(self):
            return httpx.MockTransport(handle)

        def async_transport(self):
            return httpx.MockTransport(handle)

        def connect_tls(self, *args):
            raise AssertionError("market HTTP must use its installed transport")

    monkeypatch.setattr(public_network, "_network", None)
    public_network.install(Adapter())
    return state


QUOTE = 'v_sz002050="51~三花智控~002050~45.74~45.50~45.80~1000000~500000~45.74~45.50~45.74"'
BAR = {"day": "2024-01-01", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 1000.0}


@pytest.mark.parametrize("kind", ["quote", "kline"])
async def test_public_reads_are_owned_workers_and_leave_event_loop_free(network, kind):
    started, release = threading.Event(), threading.Event()
    caller = threading.get_ident()

    def handle(request):
        assert threading.get_ident() != caller
        started.set()
        assert release.wait(2), "event loop did not release the owned HTTP worker"
        return httpx.Response(
            200, content=QUOTE.encode("gbk") if kind == "quote" else json.dumps([BAR]).encode()
        )

    network["handler"] = handle
    provider = tencent_provider.TencentProvider()
    task = asyncio.create_task(
        provider.get_quote("002050") if kind == "quote" else provider.get_kline("600519", "1d", 10)
    )

    async def wait_started():
        while not started.is_set():
            await asyncio.sleep(0.001)

    try:
        await asyncio.wait_for(wait_started(), 1)
        assert not task.done()
    finally:
        release.set()
        result = await task
    if kind == "quote":
        assert (result.ticker, result.name, result.price, result.source) == (
            "002050",
            "三花智控",
            45.74,
            "tencent",
        )
    else:
        assert len(result) == 1 and result[0].close == 1.5
    assert len(network["requests"]) == 1


async def test_weekly_bars_keep_sina_provenance_and_fetch_enough_daily_history(network):
    payload = [
        {"day": "2024-01-29", "open": 10, "high": 12, "low": 9, "close": 11, "volume": 100},
        {"day": "2024-02-02", "open": 11, "high": 14, "low": 10, "close": 13, "volume": 200},
        {"day": "2024-02-05", "open": 13, "high": 15, "low": 12, "close": 14, "volume": 300},
    ]
    network["handler"] = lambda request: httpx.Response(200, json=payload)
    bars = await tencent_provider.TencentProvider().get_kline("600519", "1w", 2)
    assert "datalen=60" in str(network["requests"][0].url)
    assert len(bars) == 2
    assert (bars[0].open, bars[0].high, bars[0].low, bars[0].close, bars[0].volume) == (10, 14, 9, 13, 300)
    assert bars[0].provenance.source == "sina"


@pytest.mark.parametrize("status", [301, 302, 307, 401, 429, 500])
async def test_market_failure_does_not_redirect_or_retry(network, status):
    network["handler"] = lambda request: httpx.Response(
        status, headers={"Location": "https://other.invalid/"}
    )
    with pytest.raises(ProviderUnavailable):
        await tencent_provider.TencentProvider().get_quote("002050")
    assert len(network["requests"]) == 1


async def test_market_response_is_bounded(network, monkeypatch):
    monkeypatch.setattr(tencent_provider, "MAX_BODY_BYTES", 32)
    network["handler"] = lambda request: httpx.Response(200, content=b"x" * 33)
    with pytest.raises(ProviderUnavailable, match="response too large"):
        await tencent_provider.TencentProvider().get_kline("600519")
    assert len(network["requests"]) == 1


# Public closing quotes captured in PR #34; compare real provider conversion paths.
UNIT_SAMPLES = json.loads((Path(__file__).parent / "fixtures" / "quote_units_20261113.json").read_text())[
    "samples"
]


@pytest.mark.parametrize("sample", UNIT_SAMPLES, ids=lambda row: row["symbol"])
@pytest.mark.parametrize("field", ["volume", "turnover"])
async def test_quote_units_match_akshare_within_one_percent(network, monkeypatch, sample, field):
    from server.market import akshare_provider

    fields = [""] * 38
    for index, value in sample["tencent_fields"].items():
        fields[int(index)] = value
    payload = f'v_{sample["symbol"]}="' + "~".join(fields) + '";'
    network["handler"] = lambda request: httpx.Response(200, content=payload.encode("gbk"))

    def daily(*, symbol, adjust):
        assert symbol == sample["symbol"]
        assert adjust == "qfq"
        return pd.DataFrame([sample["akshare_row"]])

    monkeypatch.setattr(akshare_provider, "_AKSHARE_AVAILABLE", True)
    monkeypatch.setattr(akshare_provider.ak, "stock_zh_a_daily", daily)
    ticker = sample["symbol"][2:]
    tencent = await tencent_provider.TencentProvider().get_quote(ticker)
    akshare = await akshare_provider.AkshareProvider().get_quote(ticker)
    assert network["requests"][0].url.path == "/q=" + sample["symbol"]
    actual, reference = getattr(tencent, field), getattr(akshare, field)
    raw_field = "volume" if field == "volume" else "amount"
    assert reference == sample["akshare_row"][raw_field]
    assert abs(actual - reference) / reference < 0.01


@pytest.mark.parametrize("raw", [None, "", "0"])
async def test_quote_unit_conversion_keeps_missing_and_zero_values(network, raw):
    fields = ["51", "三花智控", "002050", "45.74", "45.50", "45.80"]
    if raw is not None:
        fields += [""] * (38 - len(fields))
        fields[6] = fields[37] = raw
    payload = 'v_sz002050="' + "~".join(fields) + '";'
    network["handler"] = lambda request: httpx.Response(200, content=payload.encode("gbk"))
    quote = await tencent_provider.TencentProvider().get_quote("002050")
    assert quote.volume == 0
    assert quote.turnover == 0


async def test_tencent_batch_keeps_valid_quotes_when_rows_are_missing_or_malformed(network):
    payload = "\n".join(
        [
            QUOTE,
            'v_sh600519="51~样本~600519~invalid~5";',
            'v_sh600036="51~样本~600036~inf~5";',
        ]
    )
    network["handler"] = lambda request: httpx.Response(200, content=payload.encode("gbk"))
    quotes = await tencent_provider.TencentProvider().get_quotes_batch(
        ["002050", "600519", "600036", "000001"]
    )
    assert list(quotes) == ["002050"]
    assert quotes["002050"].price == 45.74
    assert len(network["requests"]) == 1


async def test_tencent_fundamentals_parses_live_valuation_fields(network):
    fields = [""] * 85
    fields[0] = "1"
    fields[1] = "工业富联"
    fields[2] = "601138"
    fields[3] = "44.74"
    fields[30] = "20261127161442"
    fields[39] = "16.70"
    fields[45] = "8878.25"
    fields[46] = "4.66"
    fields[53] = "25.16"
    fields[82] = "CNY"
    payload = 'v_sh601138="' + "~".join(fields) + '";'
    network["handler"] = lambda request: httpx.Response(200, content=payload.encode("gbk"))

    fund = await tencent_provider.TencentProvider().get_fundamentals("601138")
    assert fund.ticker == "601138"
    assert fund.name == "工业富联"
    assert fund.pe_ttm == 16.70
    assert fund.pe_static == 25.16
    assert fund.pb == 4.66
    assert fund.market_cap == pytest.approx(8878.25 * 1e8)
    assert fund.currency == "CNY"
    assert fund.source == "tencent"
    assert fund.reporting_period is None
    assert fund.accounting_scope == "腾讯实时行情估值快照"


@pytest.mark.parametrize(
    ("ticker", "name", "exchange", "float_cap", "total_cap", "expected_cap"),
    [
        ("500001", "样本基金", "sh", "", "", None),
        ("510300", "样本基金", "sh", "8.5", "12.3", 12.3e8),
        ("520001", "样本基金", "sh", "8.5", "", 8.5e8),
        ("560001", "样本基金", "sh", "0", "", None),
        ("580001", "样本基金", "sh", "-1", "", None),
        ("159001", "样本基金", "sz", "", "0", None),
        ("160001", "样本基金", "sz", "8.5", "0", 8.5e8),
        ("002050", "样本ETF", "sz", "", "", None),
    ],
)
async def test_tencent_fundamentals_returns_fund_quote_snapshot(
    network, ticker, name, exchange, float_cap, total_cap, expected_cap
):
    fields = [""] * 47
    fields[:4] = ["51", name, ticker, "4.5"]
    fields[44] = float_cap
    fields[45] = total_cap
    payload = f'v_{exchange}{ticker}="' + "~".join(fields) + '";'
    network["handler"] = lambda request: httpx.Response(200, content=payload.encode("gbk"))

    fund = await tencent_provider.TencentProvider().get_fundamentals(ticker)

    quote_path = f"/q={exchange}{ticker}"
    assert any(request.url.path == quote_path for request in network["requests"])
    if ticker != "002050":
        assert len(network["requests"]) == 1
    assert fund.name == name and fund.source == "tencent"
    assert fund.pe_ttm is fund.pe_static is fund.pb is None
    assert fund.market_cap == expected_cap
    assert fund.accounting_scope == "场内基金/ETF实时行情快照（无个股财报PE/PB口径）"


@pytest.mark.parametrize("price", ["", "0", "-1", "inf"])
async def test_tencent_fundamentals_requires_positive_fund_price_for_snapshot(network, price):
    payload = f'v_sh510300="1~样本ETF~510300~{price}";'
    network["handler"] = lambda request: httpx.Response(200, content=payload.encode("gbk"))
    with pytest.raises(ProviderUnavailable):
        await tencent_provider.TencentProvider().get_fundamentals("510300")


async def test_tencent_fundamentals_unavailable_when_valuation_fields_blank(network):
    fields = ["51", "三花智控", "002050", "45.74", "45.50", "45.80"] + [""] * 38 + ["8.5"]
    payload = 'v_sz002050="' + "~".join(fields) + '";'
    network["handler"] = lambda request: httpx.Response(200, content=payload.encode("gbk"))
    with pytest.raises(ProviderUnavailable):
        await tencent_provider.TencentProvider().get_fundamentals("002050")


async def test_tencent_qfq_hfq_and_60m_kline_support(network):
    tencent_provider._FACTOR_CACHE.clear()
    kline_payload = [
        {
            "day": "2026-10-19",
            "open": "20.00",
            "high": "22.00",
            "low": "19.00",
            "close": "21.00",
            "volume": "500",
        },
        {
            "day": "2026-10-20",
            "open": "21.00",
            "high": "24.00",
            "low": "20.00",
            "close": "22.00",
            "volume": "800",
        },
    ]
    intraday_payload = [
        {
            "day": "2026-10-20 10:30:00",
            "open": "21.00",
            "high": "21.80",
            "low": "20.90",
            "close": "21.50",
            "volume": "300",
        },
        {
            "day": "2026-10-20 11:30:00",
            "open": "21.50",
            "high": "22.10",
            "low": "21.40",
            "close": "22.00",
            "volume": "400",
        },
    ]
    qfq_js = 'var _sz000977_qfq={"total":2,"data":[{d:"2026-10-19",f:"2.0000"},{d:"2026-10-20",f:"1.0000"}]};'
    hfq_js = 'var _sz000977_hfq={"total":2,"data":[{d:"2026-10-19",f:"1.5000"},{d:"2026-10-20",f:"2.0000"}]};'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "scale=60" in url:
            return httpx.Response(200, json=intraday_payload)
        if "qfq.js" in url:
            return httpx.Response(200, text=qfq_js)
        if "hfq.js" in url:
            return httpx.Response(200, text=hfq_js)
        return httpx.Response(200, json=kline_payload)

    network["handler"] = handler
    provider = tencent_provider.TencentProvider()

    qfq_bars = await provider.get_kline("000977", "1d", 10, adjustment="qfq")
    assert len(qfq_bars) == 2
    assert qfq_bars[0].adjustment == "qfq"
    assert qfq_bars[0].close == pytest.approx(10.5)
    assert qfq_bars[1].close == pytest.approx(22.0)
    assert qfq_bars[0].provenance.source == "sina"

    hfq_bars = await provider.get_kline("000977", "1d", 10, adjustment="hfq")
    assert len(hfq_bars) == 2
    assert hfq_bars[0].adjustment == "hfq"
    assert hfq_bars[0].close == pytest.approx(31.5)
    assert hfq_bars[1].close == pytest.approx(44.0)

    m60_bars = await provider.get_kline("000977", "60m", 10, adjustment="none")
    assert len(m60_bars) == 2
    assert m60_bars[0].close == pytest.approx(21.5)
    assert m60_bars[1].close == pytest.approx(22.0)
    assert m60_bars[1].timestamp > m60_bars[0].timestamp


def test_stock_chain_radar_and_broken_pipe_table_normalizer(monkeypatch):
    import shutil
    import subprocess

    from server import industry_router, private_agent

    fake_quotes = {
        "000977": {"price": 46.81, "change_pct": 10.01, "name": "浪潮信息"},
        "688256": {"price": 620.0, "change_pct": 4.20, "name": "寒武纪"},
        "002463": {"price": 39.50, "change_pct": 3.10, "name": "沪电股份"},
        "601138": {"price": 44.74, "change_pct": 5.12, "name": "工业富联"},
        "603019": {"price": 68.20, "change_pct": 6.40, "name": "中科曙光"},
        "CU": {"price": 78500.0, "change_pct": -1.08, "name": "沪铜"},
        "SN": {"price": 241000.0, "change_pct": 1.85, "name": "沪锡"},
    }
    monkeypatch.setattr(
        private_agent,
        "fetch_fast_quotes",
        lambda codes: {c: fake_quotes[c] for c in codes if c in fake_quotes},
    )
    radar = industry_router._build_stock_radar_sync("tester", "000977")
    assert radar["category"] == "AI算力与服务器"
    assert radar["tier"] == 1
    assert radar["resonance"]["tone"] == "lead"
    assert len(radar["stages"]["upstream"]) >= 2
    assert len(radar["stages"]["peers"]) >= 1
    assert len(radar["stages"]["downstream"]) >= 1
    cu_item = next(c for c in radar["commodities"] if c["symbol"] == "CU")
    assert cu_item["polarity"] == "cost_input"
    assert cu_item["impact_tone"] == "favorable"

    node = shutil.which("node")
    assert node
    js_check = r"""
    const fs = require('fs'), vm = require('vm'), assert = require('assert');
    global.marked = {
      Renderer: function(){ this.link=()=>''; this.image=()=>''; },
      setOptions(){},
      parse(s){ return s; }
    };
    vm.runInThisContext(fs.readFileSync('static/js/app.util.js', 'utf8'));
    const broken = '【检验条件】\n\n|\n检验项\n|\n当前状态\n|\n尚未满足\n|\n|---|---|---|\n|\n价格结构\n|\n由3878点反弹到4063点，\n+4.8%\n|\n需回踩不破3950点\n|\n|';
    const fixed = _balanceMarkdown(broken);
    assert(fixed.includes('| 检验项 | 当前状态 | 尚未满足 |'), fixed);
    assert(fixed.includes('| 价格结构 | 由3878点反弹到4063点， +4.8% | 需回踩不破3950点 |'), fixed);
    console.log('PIPE_TABLE_OK');
    """
    proc = subprocess.run([node, "-e", js_check], capture_output=True, text=True, timeout=8)
    assert proc.returncode == 0 and "PIPE_TABLE_OK" in proc.stdout, proc.stderr
