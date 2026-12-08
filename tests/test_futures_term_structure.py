"""Exchange reports and listed contract quotes use an offline HTTP transport."""

import json
from datetime import date, datetime, time
from pathlib import Path

import httpx
import pytest

from server import (
    cffex_futures,
    czce_futures,
    dce_futures,
    exchange_futures,
    futures,
    gfex_futures,
    warehouse_receipts,
)
from server import futures_inventory as inventory
from server import futures_term_structure as term

DAY = date(2026, 11, 20)
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def term_cache(monkeypatch):
    term._CACHE.clear()
    monkeypatch.setattr(term, "_today", lambda: datetime.combine(DAY, time(16), futures.SHANGHAI))
    yield
    term._CACHE.clear()


def mock_network(monkeypatch, handler):
    monkeypatch.setattr(
        term.public_network,
        "async_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs),
    )


def shfe_report(day, **products):
    rows = []
    for symbol, legs in products.items():
        product, name = exchange_futures.PRODUCTS[symbol]
        for month, settlement, volume, oi in legs:
            rows.append(
                {
                    "PRODUCTID": product,
                    "PRODUCTNAME": name,
                    "DELIVERYMONTH": month,
                    "SETTLEMENTPRICE": settlement,
                    "CLOSEPRICE": 999,
                    "VOLUME": volume,
                    "OPENINTEREST": oi,
                }
            )
    return {"o_code": "0000", "report_date": day.strftime("%Y%m%d"), "o_curinstrument": rows}


def czce_report(day, **products):
    lines = [f"{czce_futures.TITLE}({day})", "|".join(czce_futures.HEADER)]
    for symbol, legs in products.items():
        for month, settlement, volume, oi in legs:
            row = [""] * len(czce_futures.HEADER)
            row[0], row[6], row[9], row[10] = symbol + month, str(settlement), str(volume), str(oi)
            lines.append("|".join(row))
    return "\n".join(lines).encode()


def cffex_report(**products):
    lines = [",".join(cffex_futures.HEADER)]
    for symbol, legs in products.items():
        for month, settlement, volume, oi in legs:
            row = [""] * len(cffex_futures.HEADER)
            row[0], row[9], row[4], row[6] = symbol + month, str(settlement), str(volume), str(oi)
            lines.append(",".join(row))
    return "\n".join(lines).encode("gbk")


def sina_quote(contract, day, settlement, close, volume, interest):
    cells = ["0"] * 18
    cells[0] = "期货合约"
    cells[8], cells[9], cells[13], cells[14], cells[17] = map(str, (close, settlement, interest, volume, day))
    return f'var hq_str_nf_{contract}="{",".join(cells)}";'


async def test_official_curve_and_tonne_receipts_conserve_units_and_classify_both_shapes(monkeypatch):
    calls = []
    report = shfe_report(
        DAY,
        RB=[
            ("2703", 3150, 100, 1000),
            ("2611", 3600, 0, 100),
            ("2701", 3400, 1000, 100000),
            ("2612", 3500, 100, 2000),
            ("2702", 3300, 12, 0),
            ("2705", 3000, 30, 1000),
        ],
        CU=[("2612", 90000, 100, 1000), ("2701", 90500, 1000, 1000), ("2703", 92000, 150, 1000)],
    )
    stock = (FIXTURES / "shfe_dailystock_20261120.html").read_bytes()

    def serve(request):
        calls.append(str(request.url))
        if str(request.url) == inventory.shfe_report_url(DAY):
            return httpx.Response(200, content=stock)
        assert str(request.url) == exchange_futures.report_url("CU", DAY)
        return httpx.Response(200, json=report)

    mock_network(monkeypatch, serve)
    result = await term.snapshot(["RB", "CU"])
    assert result["status"] == "available" and result["symbol_count"] == 2
    assert result["timezone"] == "Asia/Shanghai" and "12 / month_gap" in result["roll_yield_formula"]
    assert result["unavailable_symbols"] == []
    rb, cu = result["items"]
    assert rb["structure"] == "backwardation" and rb["structure_cn"] == "近强远弱贴水"
    assert rb["near_contract"] == {
        "contract": "rb2612",
        "delivery_month": "2026-12",
        "price": 3500,
        "price_kind": "settlement",
        "open_interest": 2000,
        "volume": 100,
    }
    assert rb["dominant_contract"]["contract"] == "rb2701"
    assert rb["deferred_contract"]["contract"] == "rb2703"
    assert rb["deferred_selection"] == "third_active_month" and rb["month_gap"] == 3
    assert rb["spread_pct"] == -10 and rb["annualized_roll_yield_pct"] == 40
    assert rb["contract_multiplier"] == 10 and rb["contract_multiplier_unit"] == "吨/手"
    assert rb["dominant_open_interest_lots"] == 100000 and rb["dominant_open_interest_tonnage"] == 1000000
    assert rb["warehouse_receipts"]["quantity"] == 10058
    assert rb["warehouse_receipts"]["source_url"] == inventory.shfe_report_url(DAY)
    assert rb["warehouse_receipts"]["segment"] == "螺纹钢(仓库)"
    assert rb["data_as_of"] == DAY.isoformat() and rb["quote_unit"] == "元/吨"
    assert rb["receipt_to_dominant_oi_ratio"] == 0.010058
    assert rb["squeeze_signal"] == "低库存高贴水（多头逼仓结构）"
    assert cu["structure"] == "contango" and cu["structure_cn"] == "近弱远强升水"
    assert cu["spread_pct"] == 2.2222 and cu["annualized_roll_yield_pct"] == -8.8889
    assert cu["receipt_to_dominant_oi_ratio"] == 1.2106 and cu["squeeze_signal"] == "高库存升水承压"

    rb["near_contract"]["price"] = -1
    previous_calls = len(calls)
    again = await term.snapshot(["RB", "RB"])
    assert again["cached"] and again["symbol_count"] == 2 and len(calls) == previous_calls
    assert [item["near_contract"]["price"] for item in again["items"]] == [3500, 3500]


@pytest.mark.parametrize(("symbol", "quantity", "lots"), [("TA", 3005, 1), ("CF", 38, 8), ("CY", 4, 6)])
async def test_two_active_months_and_official_czce_warrant_units(monkeypatch, symbol, quantity, lots):
    report = czce_report(DAY, **{symbol: [("611", 15000, 10, 500), ("701", 15000, 100, 1500)]})
    stock = (FIXTURES / "czce_whsheet_20261120.xlsx").read_bytes()

    def serve(request):
        if str(request.url) == inventory.czce_report_url(DAY):
            return httpx.Response(200, content=stock)
        assert str(request.url) == czce_futures.report_url(DAY)
        return httpx.Response(200, content=report)

    mock_network(monkeypatch, serve)
    (item,) = (await term.snapshot([symbol]))["items"]
    assert item["status"] == "available"
    assert item["structure"] == "flat" and item["spread_pct"] == item["annualized_roll_yield_pct"] == 0
    assert item["deferred_contract"]["contract"] == symbol.lower() + "701"
    assert item["deferred_selection"] == "second_of_two_active_months"
    assert item["warehouse_receipts"]["unit"] == "张"
    assert item["warehouse_receipts"]["quantity"] == quantity
    assert item["receipt_to_dominant_oi_ratio"] == round(quantity * lots / 1500, 6)
    assert f"折算 {lots} 手" in item["unit_note"] and item["squeeze_signal"] == "均衡结构"


async def test_gfex_curve_compares_official_warrants_in_lots(monkeypatch):
    rows = [
        {
            "varietyOrder": "si",
            "variety": "工业硅",
            "delivMonth": month,
            "close": price,
            "clearPrice": price,
            "volumn": volume,
            "openInterest": oi,
        }
        for month, price, volume, oi in [("2612", 11000, 10, 200), ("2701", 10000, 100, 1500)]
    ]

    def serve(request):
        if str(request.url) == warehouse_receipts.GFEX_URL:
            return httpx.Response(
                200,
                json={
                    "code": "0",
                    "param": {"gen_date": [f"{DAY:%Y%m%d}"]},
                    "data": [{"varietyOrder": "si", "variety": "工业硅小计", "wbillQty": 120, "diff": -3}],
                },
            )
        assert str(request.url) == gfex_futures.URL
        return httpx.Response(
            200, json={"code": "0", "param": {"trade_date": [f"{DAY:%Y%m%d}"]}, "data": rows}
        )

    mock_network(monkeypatch, serve)
    (item,) = (await term.snapshot(["SI"]))["items"]
    assert item["status"] == "available"
    assert item["warehouse_receipts"]["source_url"] == warehouse_receipts.GFEX_SOURCE_URL
    assert item["warehouse_receipts"]["source"] == "广州期货交易所"
    assert item["warehouse_receipts"]["unit"] == "手"
    assert item["warehouse_receipts"]["change"] == -3
    assert item["receipt_to_dominant_oi_ratio"] == 0.08


async def test_dce_challenge_keeps_other_exchange_and_uncovered_symbols_available_to_read(monkeypatch):
    calls = []
    body = cffex_report(IF=[("2612", 4100, 500, 1000), ("2701", 4150, 900, 3000), ("2703", 4200, 200, 2000)])

    def serve(request):
        calls.append((request.method, str(request.url)))
        if str(request.url) == dce_futures.URLS["daily"]:
            assert json.loads(request.content)["tradeDate"] == "20261120"
            return httpx.Response(412, content=b"<html>challenge marker $_ts</html>")
        if request.url.host == "hq.sinajs.cn":
            return httpx.Response(200, text='var hq_str_nf_I2612="";')
        assert str(request.url) == cffex_futures.report_url(DAY)
        return httpx.Response(200, content=body)

    mock_network(monkeypatch, serve)
    result = await term.snapshot(["I", "IF", "JD"])
    assert result["status"] == "partial" and result["unavailable_symbols"] == ["I", "JD"]
    blocked, financial, uncovered = result["items"]
    assert blocked["error_code"] == "automated_access_restricted" and blocked["http_status"] == 412
    assert blocked["source_url"] == dce_futures.URLS["daily"] and blocked["source_method"] == "POST"
    assert blocked["near_contract"] is None and blocked["warehouse_receipts"] is None
    assert "challenge marker" not in json.dumps(result)
    assert uncovered["error_code"] == "symbol_not_covered" and uncovered["source_url"]
    assert financial["status"] == "available" and financial["contract_multiplier"] == 300
    assert financial["date_provenance"] == "request_parameter"
    assert (
        financial["receipt_to_dominant_oi_ratio"] is None
        and financial["dominant_open_interest_tonnage"] is None
    )
    assert "仓单" in financial["warehouse_receipts"]["unavailable_reason"]
    assert [method for method, url in calls if url == dce_futures.URLS["daily"]] == ["POST"]
    assert [method for method, url in calls if url == cffex_futures.report_url(DAY)] == ["GET"]
    assert (
        len([url for method, url in calls if method == "GET" and url.startswith(term._SINA_QUOTES_URL)]) == 2
    )
    dce_only = await term.snapshot(["I"])
    assert dce_only["status"] == "unavailable" and dce_only["error_code"] == "automated_access_restricted"


@pytest.mark.parametrize(
    ("symbol", "price_kind", "settlement", "prices", "unit", "quantity", "tonnage"),
    [
        ("M", "close", [3300, 0, 3000], [3180, 3090, 2903], "吨", 1000, 10000),
        ("I", "settlement", [695, 680, 655], [690, 675.5, 654.5], "手", 100, 100000),
    ],
)
async def test_dce_sina_curve_uses_one_date_and_one_price_kind(
    monkeypatch, symbol, price_kind, settlement, prices, unit, quantity, tonnage
):
    now = date(2026, 11, 23)  # Monday night quotes can precede the next warrant publication.
    monkeypatch.setattr(term, "_today", lambda: datetime.combine(now, time(21, 30), futures.SHANGHAI))
    requests = []
    receipt_dates = []
    body = "\r\n".join(
        [
            sina_quote(symbol + "2612", now, settlement[0], prices[0], 50, 500),
            sina_quote(symbol + "2701", now, settlement[1], prices[1], 500, 1000),
            sina_quote(symbol + "2702", DAY, 800, 810, 9999, 9999),
            sina_quote(symbol + "2703", date(2026, 11, 24), 900, 910, 9999, 9999),
            sina_quote(symbol + "2704", now, 0, 0, "inf", 50),
            sina_quote(symbol + "2705", now, settlement[2], prices[2], 25, 400),
            sina_quote(symbol + "2711", now, 600, 601, 9999, 9999),
        ]
    ).encode("gb18030")

    def serve(request):
        requests.append(request)
        if str(request.url) == dce_futures.URLS["daily"]:
            assert request.method == "POST"
            return httpx.Response(412)
        assert request.url.host == "hq.sinajs.cn" and request.method == "GET"
        assert request.headers["Referer"] == "https://finance.sina.com.cn/"
        months = ["2611", "2612", *(f"27{month:02d}" for month in range(1, 11))]
        assert str(request.url) == term._SINA_QUOTES_URL + ",".join(f"nf_{symbol}{month}" for month in months)
        return httpx.Response(200, content=body)

    async def receipts(client, requested_symbol, day, deadline):
        assert requested_symbol == symbol
        receipt_dates.append(day)
        if day != DAY:
            return {"status": "unavailable", "error_code": "report_not_found"}
        return {
            "status": "collected",
            "data_as_of": day.isoformat(),
            "quantity": quantity,
            "unit": unit,
            "source_name": "99期货",
        }

    mock_network(monkeypatch, serve)
    monkeypatch.setattr(inventory, "read_inventory", receipts)
    (item,) = (await term.snapshot([symbol]))["items"]
    assert [request.method for request in requests] == ["POST", "GET"]
    assert item["status"] == "available" and item["data_as_of"] == now.isoformat()
    assert item["source"] == "新浪财经期货合约行情" and item["source_method"] == "sina_contract_quotes"
    assert item["source_url"] == f"https://finance.sina.com.cn/futures/quotes/{symbol}0.shtml"
    assert item["original_verified"] is False
    legs = [item[key] for key in ("near_contract", "dominant_contract", "deferred_contract")]
    assert [leg["contract"] for leg in legs] == [symbol.lower() + month for month in ("2612", "2701", "2705")]
    assert [leg["price_kind"] for leg in legs] == [price_kind] * 3
    assert [leg["price"] for leg in legs] == (settlement if price_kind == "settlement" else prices)
    assert item["dominant_open_interest_tonnage"] == tonnage
    assert receipt_dates == [now, DAY]
    assert item["warehouse_receipts"]["data_as_of"] == DAY.isoformat()
    assert item["receipt_to_dominant_oi_ratio"] == 0.1
    assert DAY.isoformat() in item["unit_note"] and now.isoformat() in item["unit_note"]


async def test_uncovered_dce_contracts_use_sina_directly(monkeypatch):
    def serve(request):
        assert request.url.host == "hq.sinajs.cn"
        assert "nf_BZ2611,nf_BZ2612,nf_BZ2701" in str(request.url)
        body = "\n".join(
            [sina_quote("BZ2612", DAY, 7200, 7220, 5, 20), sina_quote("BZ2701", DAY, 7300, 7300, 10, 40)]
        )
        return httpx.Response(200, text=body)

    mock_network(monkeypatch, serve)
    (item,) = (await term.snapshot(["BZ"]))["items"]
    assert item["status"] == "available" and item["quote_unit"] == "元/吨"
    assert item["dominant_open_interest_tonnage"] == 1200
    assert item["warehouse_receipts"]["status"] == "unavailable"


async def test_covered_dce_egg_contracts_preserve_quote_unit_and_lot_receipts(monkeypatch):
    def serve(request):
        assert request.url.host == "hq.sinajs.cn"
        assert "nf_JD2611,nf_JD2612,nf_JD2701" in str(request.url)
        body = "\n".join(
            [sina_quote("JD2612", DAY, 3200, 3220, 5, 20), sina_quote("JD2701", DAY, 3300, 3300, 10, 40)]
        )
        return httpx.Response(200, text=body)

    async def receipts(client, requested_symbol, day, deadline):
        assert requested_symbol == "JD"
        return {
            "status": "collected",
            "data_as_of": day.isoformat(),
            "quantity": 4,
            "unit": "手",
            "source_name": "99期货",
        }

    mock_network(monkeypatch, serve)
    monkeypatch.setattr(inventory, "read_inventory", receipts)
    (item,) = (await term.snapshot(["JD"]))["items"]
    assert item["status"] == "available" and item["quote_unit"] == "元/500千克"
    assert item["dominant_open_interest_tonnage"] == 200
    assert item["receipt_to_dominant_oi_ratio"] == 0.1


async def test_sina_czce_contract_request_uses_four_digits(monkeypatch):
    stock = (FIXTURES / "czce_whsheet_20261120.xlsx").read_bytes()

    def serve(request):
        url = str(request.url)
        if url == czce_futures.report_url(DAY):
            return httpx.Response(403)
        if url == inventory.czce_report_url(DAY):
            return httpx.Response(200, content=stock)
        assert url.startswith(term._SINA_QUOTES_URL + "nf_TA2611,nf_TA2612,nf_TA2701")
        body = "\n".join(
            [sina_quote("TA2612", DAY, 0, 5500, 10, 500), sina_quote("TA2701", DAY, "1e100", 5450, 100, 1500)]
        )
        return httpx.Response(200, text=body)

    mock_network(monkeypatch, serve)
    (item,) = (await term.snapshot(["TA"]))["items"]
    assert item["status"] == "available"
    assert item["dominant_contract"]["contract"] == "ta701"
    assert item["dominant_contract"]["price"] == 5450 and item["dominant_contract"]["price_kind"] == "close"
    assert item["receipt_to_dominant_oi_ratio"] == round(3005 / 1500, 6)


async def test_iron_ore_report_and_lot_receipts_use_reported_quantity(monkeypatch):
    def serve(request):
        assert str(request.url) == dce_futures.URLS["daily"]
        contracts = [
            {
                "variety": "铁矿石",
                "contractId": "i" + month,
                "clearPrice": settlement,
                "volumn": volume,
                "openInterest": interest,
            }
            for month, settlement, volume, interest in [("2612", 850, 500, 800), ("2701", 800, 800, 1000)]
        ]
        contracts.insert(0, {"variety": "豆粕", "contractId": "m2612", "clearPrice": 9000})
        return httpx.Response(200, json={"code": 200, "tradeDate": "20261120", "data": contracts})

    async def receipts(client, symbol, day, deadline):
        assert symbol == "I" and day == DAY
        return {
            "status": "collected",
            "data_as_of": day.isoformat(),
            "quantity": 100,
            "unit": "手",
            "source_name": "99期货",
            "source_kind": "secondary_exchange_warehouse_series",
        }

    mock_network(monkeypatch, serve)
    monkeypatch.setattr(inventory, "read_inventory", receipts)
    (item,) = (await term.snapshot(["I"]))["items"]
    assert item["near_contract"]["contract"] == "i2612"
    assert item["receipt_to_dominant_oi_ratio"] == 0.1
    assert item["dominant_open_interest_tonnage"] == 100000
    assert item["warehouse_receipts"]["source"] == "99期货"
    assert item["squeeze_signal"] == "低库存高贴水（多头逼仓结构）"


async def test_market_date_fallback_can_mark_stale_and_missing_receipt_stays_independent(monkeypatch):
    observed = date(2026, 11, 16)
    now = date(2026, 11, 23)  # Monday morning, first candidate is previous Friday.
    monkeypatch.setattr(term, "_today", lambda: datetime.combine(now, time(10), futures.SHANGHAI))
    calls = []
    report = shfe_report(
        observed, CU=[("2612", 100, 50, 1000), ("2701", 98, 60, 2000), ("2703", 90, 50, 1000)]
    )

    def serve(request):
        url = str(request.url)
        calls.append(url)
        if url == exchange_futures.report_url("CU", observed):
            return httpx.Response(200, json=report)
        return httpx.Response(404)

    mock_network(monkeypatch, serve)
    result = await term.snapshot(["CU"])
    (item,) = result["items"]
    assert result["status"] == "stale" and result["stale"] and item["stale"]
    assert item["data_as_of"] == observed.isoformat() and item["annualized_roll_yield_pct"] == 40
    assert item["warehouse_receipts"]["error_code"] == "report_not_found"
    assert item["receipt_to_dominant_oi_ratio"] is None and item["squeeze_signal"] == "仓单待核"
    assert calls[0] == exchange_futures.report_url("CU", DAY)
    assert len(calls) == 6 and calls[-1] == inventory.shfe_report_url(observed)


@pytest.mark.parametrize(
    ("reported_day", "unit", "expected_ratio"),
    [("2026-11-19", "千克", None), ("2026-11-20", "千克", 0.05), ("2026-11-20", "桶", None)],
)
async def test_warehouse_quantity_requires_aligned_date_and_convertible_unit(
    monkeypatch, reported_day, unit, expected_ratio
):
    async def receipts(*args):
        return {"status": "collected", "data_as_of": reported_day, "unit": unit, "quantity": 50}

    report = shfe_report(DAY, AU=[("2612", 800, 100, 1000), ("2701", 799, 50, 300)])
    mock_network(monkeypatch, lambda request: httpx.Response(200, json=report))
    monkeypatch.setattr(inventory, "read_inventory", receipts)
    (item,) = (await term.snapshot(["AU"]))["items"]
    assert item["receipt_to_dominant_oi_ratio"] == expected_ratio
    assert item["dominant_open_interest_tonnage"] is None
    assert item["squeeze_signal"] == ("均衡结构" if expected_ratio is not None else "仓单待核")
    if reported_day != DAY.isoformat():
        assert item["unit_note"] == "仓单观察日期与结算日报不同，比例暂缺。"


async def test_single_active_contract_keeps_observation_without_synthetic_spread(monkeypatch):
    report = shfe_report(DAY, RB=[("2612", 3500, 100, 2000), ("2701", 3400, 0, 1000)])

    def serve(request):
        if str(request.url) == exchange_futures.report_url("RB", DAY):
            return httpx.Response(200, json=report)
        return httpx.Response(404)

    mock_network(monkeypatch, serve)
    result = await term.snapshot(["RB"])
    (item,) = result["items"]
    assert result["status"] == "unavailable"
    assert item["error_code"] == "insufficient_settled_contracts"
    assert item["data_as_of"] == DAY.isoformat() and item["near_contract"]["price"] == 3500
    assert item["deferred_contract"] is item["annualized_roll_yield_pct"] is item["spread_pct"] is None
