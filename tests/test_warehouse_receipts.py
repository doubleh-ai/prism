import asyncio
from collections import OrderedDict
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from server import futures_inventory as inventory
from server import warehouse_receipts as receipts

DAY = date(2026, 10, 30)


def sample(title="铜", quantity=17, total_label="总计"):
    def table(title, number, label):
        other_total = '<tr><td colspan="2">总计</td><td>999</td><td>2</td></tr>' if label != "总计" else ""
        return f"""
            <table class="el-table_table">
            <thead><tr><th>地区</th><th>仓库</th><th>期货</th><th>增减</th></tr></thead>
            <tr class="special_row_type"><td>{title}</td><td>单位：吨</td></tr>
            <tr><td>合计</td><td>99</td><td>3</td></tr>
            <tr><td colspan="2">{label}</td><td>{number}</td><td>-2</td></tr>{other_total}</table>"""

    return (
        '<div id="stock"><table class="content_intro"><tr><td>2026-10-30 2026年 第198期</td></tr></table>'
        + table("铜(BC)", 123, "总计")
        + table(title, quantity, total_label)
        + "</div>"
    )


async def test_exact_exchange_total_uses_bar_date_and_separates_bonded_copper():
    def serve(request):
        assert str(request.url) == receipts.report_url(DAY)
        return httpx.Response(200, text=sample())

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        result = await receipts.read_report(client, "CU", DAY, asyncio.get_running_loop().time() + 3)
    assert (result["status"], result["quantity"], result["change"], result["unit"]) == (
        "collected",
        17,
        -2,
        "吨",
    )
    assert result["data_as_of"] == DAY.isoformat() and result["source_url"].endswith("20261030/ZH/all.html")


@pytest.mark.parametrize(
    "symbol,title,label",
    [
        ("SN", "锡", "总计"),
        ("AO", "氧化铝(仓库)", "总计"),
        ("HC", "热轧卷板(仓库)", "总计"),
        ("SS", "不锈钢(仓库)", "总计"),
        ("SP", "纸浆(仓库)", "总计"),
        ("PB", "铅", "总计"),
        ("WR", "线材", "总计"),
        ("FU", "燃料油", "保税商品总计"),
        ("BR", "丁二烯橡胶(仓库)", "总计"),
        ("AD", "铸造铝合金", "总计"),
    ],
)
async def test_added_shfe_products_read_the_dated_warehouse_total(symbol, title, label):
    def serve(request):
        assert str(request.url) == receipts.report_url(DAY)
        return httpx.Response(200, text=sample(title, 0, label))

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        deadline = asyncio.get_running_loop().time() + 3
        result = await receipts.read_report(client, symbol, DAY, deadline)
        fallback = await inventory.read_inventory(client, symbol, DAY, deadline)
    assert result["status"] == "collected" and result["data_as_of"] == DAY.isoformat()
    assert (result["table"], result["row"], result["quantity"], result["unit"]) == (title, label, 0, "吨")
    assert (fallback["segment"], fallback["basis"], fallback["quantity"], fallback["unit"]) == (
        title,
        label,
        0,
        "吨",
    )


@pytest.mark.parametrize("symbol,quantity", [("BC", 427), ("BU", 0)])
async def test_bonded_copper_and_asphalt_use_report_totals_in_public_fixture(symbol, quantity):
    day = date(2026, 11, 20)
    fixture = Path(__file__).parent / "fixtures" / "shfe_dailystock_20261120.html"

    def serve(request):
        assert str(request.url) == receipts.report_url(day)
        return httpx.Response(200, content=fixture.read_bytes())

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        result = await receipts.read_report(client, symbol, day, asyncio.get_running_loop().time() + 3)
    assert (result["status"], result["row"], result["quantity"], result["unit"]) == (
        "collected",
        "总计",
        quantity,
        "吨",
    )
    assert result["data_as_of"] == day.isoformat()


@pytest.mark.parametrize(
    "before,after",
    [
        ("2026-10-30", "2026-10-29"),
        ("单位：吨", "单位：手"),
        ("总计", "合计"),
        ("期货", "总持仓"),
        ("铜(BC)", "铜"),
        ("<td>17</td>", "<td>-1</td>"),
    ],
)
def test_ambiguous_or_mismatched_public_data_is_never_used(before, after):
    with pytest.raises(ValueError):
        receipts.parse_report(sample().replace(before, after).encode(), "CU", DAY)


async def test_unsupported_exchange_sends_no_request():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: pytest.fail("unexpected fetch"))
    ) as client:
        assert await receipts.read_report(client, "UNSUPPORTED", DAY, 0) == {"status": "not_covered"}


@pytest.mark.parametrize("symbol,day", [("CU", date(2026, 11, 20)), ("LC", DAY)])
async def test_exchange_bytes_shared_across_readers_with_ttl_and_mock_bypass(monkeypatch, symbol, day):
    clock = 0
    live_calls = 0
    mock_calls = 0
    monkeypatch.setattr(receipts, "_RAW_REPORTS", OrderedDict())
    monkeypatch.setattr(receipts, "time", SimpleNamespace(monotonic=lambda: clock))

    def response():
        if symbol == "CU":
            return httpx.Response(200, text=sample().replace("2026-10-30", day.isoformat()))
        return httpx.Response(
            200,
            json={
                "code": "0",
                "param": {"gen_date": [f"{day:%Y%m%d}"]},
                "data": [
                    {"varietyOrder": "lc", "variety": "碳酸锂小计", "whAbbr": "", "wbillQty": 17, "diff": -2}
                ],
            },
        )

    class ExchangeTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            nonlocal live_calls
            live_calls += 1
            await asyncio.sleep(0)
            return response()

    def serve_mock(request):
        nonlocal mock_calls
        mock_calls += 1
        return response()

    deadline = asyncio.get_running_loop().time() + 3
    async with (
        httpx.AsyncClient(transport=ExchangeTransport()) as first,
        httpx.AsyncClient(transport=ExchangeTransport()) as other,
        httpx.AsyncClient(transport=httpx.MockTransport(serve_mock)) as mock,
    ):
        results = await asyncio.gather(
            receipts.read_report(first, symbol, day, deadline),
            inventory.read_inventory(other, symbol, day, deadline),
            receipts.read_report(other, symbol, day, deadline),
        )
        assert all(row["quantity"] == 17 for row in results)
        assert live_calls == 1
        for _ in range(2):
            assert (await receipts.read_report(mock, symbol, day, deadline))["quantity"] == 17
        assert mock_calls == 2
        clock = 119
        assert (await inventory.read_inventory(first, symbol, day, deadline))["quantity"] == 17
        assert live_calls == 1
        clock = 120
        assert (await receipts.read_report(first, symbol, day, deadline))["quantity"] == 17
        assert live_calls == 2
