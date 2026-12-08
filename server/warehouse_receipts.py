"""Read one dated warrant report per covered product.

SHFE/INE and GFEX reports supply exchange-published warehouse totals. DCE
varieties use the public 99期货 series, which keeps the disclosed lot unit and
marks the row as a secondary source.
"""

import asyncio
import json
import re
import time
from collections import OrderedDict
from datetime import date
from weakref import WeakValueDictionary

import httpx
from bs4 import BeautifulSoup

from . import dce_alt
from .data_availability import source_failure
from .exchange_futures import _fetch

# Match the published table and row exactly. In particular, CU excludes BC copper
# and the RB warehouse table excludes the separately reported factory warrants.
TABLES = {
    "CU": ("铜", "吨", "仓库", "期货", "总计"),
    "AU": ("黄金", "千克", "仓库", "期货", "上期所指定交割金库"),
    "RB": ("螺纹钢(仓库)", "吨", "仓库", "期货", "总计"),
    "SC": ("中质含硫原油", "桶", "交割仓库", "本日数量", "总计"),
    "AL": ("铝", "吨", "仓库", "期货", "总计"),
    "ZN": ("锌", "吨", "仓库", "期货", "总计"),
    "NI": ("镍", "吨", "仓库", "期货", "总计"),
    "AG": ("白银", "千克", "仓库", "期货", "总计"),
    "RU": ("天然橡胶", "吨", "仓库", "期货", "总计"),
    "BU": ("石油沥青(仓库)", "吨", "仓库", "期货", "总计"),
    "NR": ("20号胶(仓库)", "吨", "仓库", "期货", "总计"),
    "LU": ("低硫燃料油(仓库)", "吨", "仓库", "期货", "总计"),
    "SN": ("锡", "吨", "仓库", "期货", "总计"),
    "AO": ("氧化铝(仓库)", "吨", "仓库", "期货", "总计"),
    "HC": ("热轧卷板(仓库)", "吨", "仓库", "期货", "总计"),
    "SS": ("不锈钢(仓库)", "吨", "仓库", "期货", "总计"),
    "SP": ("纸浆(仓库)", "吨", "仓库", "期货", "总计"),
    "PB": ("铅", "吨", "仓库", "期货", "总计"),
    "WR": ("线材", "吨", "仓库", "期货", "总计"),
    "FU": ("燃料油", "吨", "仓库", "期货", "保税商品总计"),
    "BR": ("丁二烯橡胶(仓库)", "吨", "仓库", "期货", "总计"),
    "AD": ("铸造铝合金", "吨", "仓库", "期货", "总计"),
    "BC": ("铜(BC)", "吨", "仓库", "期货", "总计"),
}
GFEX_SEGMENTS = {
    "LC": ("lc", "碳酸锂小计"),
    "SI": ("si", "工业硅小计"),
    "PS": ("ps", "多晶硅小计"),
    "PT": ("pt", "铂小计"),
    "PD": ("pd", "钯小计"),
}
GFEX_URL = "http://www.gfex.com.cn/u/interfacesWebTdWbillWeeklyQuotes/loadList"
GFEX_SOURCE_URL = "http://www.gfex.com.cn/gfex/cdrb/hqsj_tjsj.shtml"
GFEX_SOURCE_NAME = "广州期货交易所"
_GFEX_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": GFEX_SOURCE_URL,
    "Content-Type": "application/x-www-form-urlencoded",
}
_RAW_REPORT_TTL = 120
_RAW_REPORT_LIMIT = 32
_RAW_REPORTS: OrderedDict[tuple[str, date], tuple[float, bytes]] = OrderedDict()
_REPORT_LOCKS: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str, date], asyncio.Lock] = (
    WeakValueDictionary()
)


def report_url(day: date):
    return f"https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{day:%Y%m%d}/ZH/all.html"


async def _fetch_raw(client, url: str, day: date, deadline: float, **request) -> bytes:
    if isinstance(getattr(client, "_transport", None), httpx.MockTransport):
        return await _fetch(client, url, deadline, **request)

    loop = asyncio.get_running_loop()
    if deadline <= loop.time():
        raise TimeoutError()
    key = (url, day)
    # Use a lock for each exchange day so unrelated reports can load concurrently.
    lock_key = (loop, url, day)
    lock = _REPORT_LOCKS.get(lock_key)
    if lock is None:
        lock = asyncio.Lock()
        _REPORT_LOCKS[lock_key] = lock
    async with asyncio.timeout_at(deadline), lock:
        cached = _RAW_REPORTS.get(key)
        if cached is not None and cached[0] > time.monotonic():
            _RAW_REPORTS.move_to_end(key)
            return cached[1]
        raw = await _fetch(client, url, deadline, **request)
        _RAW_REPORTS[key] = (time.monotonic() + _RAW_REPORT_TTL, raw)
        _RAW_REPORTS.move_to_end(key)
        if len(_RAW_REPORTS) > _RAW_REPORT_LIMIT:
            _RAW_REPORTS.popitem(last=False)
        return raw


async def fetch_shfe_report(client, day: date, deadline: float) -> bytes:
    return await _fetch_raw(client, report_url(day), day, deadline)


def parse_report(raw: bytes, symbol: str, day: date):
    title, unit, location, measure, label = TABLES[symbol]
    page = BeautifulSoup(raw.decode("utf-8"), "html.parser")
    datelines = page.select("#stock > table.content_intro tr:first-child td")
    if len(datelines) != 1 or datelines[0].get_text(strip=True).split()[:1] != [day.isoformat()]:
        raise ValueError("report date mismatch")

    def cells(row):
        return [cell.get_text(strip=True) for cell in row.find_all(["td", "th"], recursive=False)]

    matches = []
    for table in page.select("#stock > table.el-table_table"):
        heading = table.select("tr.special_row_type")
        if len(heading) == 1 and cells(heading[0]) == [title, "单位：" + unit]:
            matches.append(table)
    if len(matches) != 1:
        raise ValueError("missing or ambiguous report table")
    table = matches[0]
    if [cell.get_text(strip=True) for cell in table.select("thead th")] != [
        "地区",
        location,
        measure,
        "增减",
    ]:
        raise ValueError("unrecognized report columns")
    rows = [cells(row) for row in table.select("tr")]
    totals = [row for row in rows if row[:1] == [label]]
    if len(totals) != 1 or len(totals[0]) != 3:
        raise ValueError("missing or ambiguous report total")
    _, quantity, change = totals[0]
    if not re.fullmatch(r"[0-9]{1,15}", quantity) or not re.fullmatch(r"[+-]?[0-9]{1,15}", change):
        raise ValueError("unrecognized warrant quantity")
    return {
        "status": "collected",
        "data_as_of": day.isoformat(),
        "source_url": report_url(day),
        "table": title,
        "row": label,
        "unit": unit,
        "quantity": int(quantity),
        "change": int(change),
    }


def parse_gfex_report(raw: bytes, day: date) -> list[dict]:
    document = json.loads(raw.decode("utf-8"))
    if not isinstance(document, dict) or document.get("code") != "0":
        raise ValueError("GFEX report status")
    param = document.get("param")
    if not isinstance(param, dict) or param.get("gen_date") != [f"{day:%Y%m%d}"]:
        raise ValueError("GFEX report date mismatch")
    rows = document.get("data")
    if not isinstance(rows, list) or len(rows) > 20000 or any(not isinstance(row, dict) for row in rows):
        raise ValueError("GFEX report rows")
    # Unpublished dates can still contain a grand-total row without a variety code.
    return rows if any(str(row.get("varietyOrder") or "").strip() for row in rows) else []


async def load_gfex(client, day: date, deadline: float) -> list[dict]:
    raw = await _fetch_raw(
        client,
        GFEX_URL,
        day,
        deadline,
        method="POST",
        content=f"gen_date={day:%Y%m%d}".encode("ascii"),
        headers=_GFEX_HEADERS,
    )
    return await asyncio.to_thread(parse_gfex_report, raw, day)


def gfex_observation(rows: list[dict], symbol: str, day: date) -> dict:
    code, subtotal = GFEX_SEGMENTS[symbol]
    totals = [
        row
        for row in rows
        if str(row.get("varietyOrder") or "").strip().lower() == code
        and str(row.get("variety") or "").strip() == subtotal
        and not str(row.get("whAbbr") or "").strip()
    ]
    if len(totals) != 1:
        raise ValueError("missing or ambiguous GFEX subtotal")
    quantity = str(totals[0].get("wbillQty")).strip()
    change = str(totals[0].get("diff")).strip()
    if not re.fullmatch(r"[0-9]{1,15}", quantity) or not re.fullmatch(r"[+-]?[0-9]{1,15}", change):
        raise ValueError("invalid GFEX warrant quantity or change")
    return {
        "status": "collected",
        "data_as_of": day.isoformat(),
        "date_provenance": "request_parameter",
        "source_name": GFEX_SOURCE_NAME,
        "source_url": GFEX_SOURCE_URL,
        "table": subtotal.removesuffix("小计"),
        "row": subtotal,
        "segment": subtotal.removesuffix("小计"),
        "basis": subtotal,
        "unit": "手",
        "quantity": int(quantity),
        "change": int(change),
    }


async def read_report(client, symbol, day, deadline):
    if symbol in dce_alt.PRODUCTS:
        return await dce_alt.read_report(client, symbol, day, deadline)
    is_gfex = symbol in GFEX_SEGMENTS
    if not is_gfex and symbol not in TABLES:
        return {"status": "not_covered"}
    url = GFEX_SOURCE_URL if is_gfex else report_url(day)
    unavailable = {"status": "unavailable", "requested_date": day.isoformat(), "source_url": url}
    try:
        async with asyncio.timeout_at(deadline):
            if is_gfex:
                rows = await load_gfex(client, day, deadline)
                if not rows:
                    return {**unavailable, "error_code": "report_not_found"}
                return gfex_observation(rows, symbol, day)
            raw = await fetch_shfe_report(client, day, deadline)
            if len(raw) > 512 * 1024:
                raise ValueError("report size")
            return await asyncio.to_thread(parse_report, raw, symbol, day)
    except (ValueError, httpx.HTTPError, TimeoutError, RecursionError) as error:
        return {**unavailable, **source_failure(error)}
