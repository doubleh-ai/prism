"""Dated CZCE daily settlements from the exchange's fixed public text file.

Only the fixed daily text report is fetched. The file lists product codes and
prices, not Chinese product names; the names below are the exchange's official
product names confirmed against the same-date warehouse-receipt and holding
reports. Member positions are not read by this adapter.
"""

from __future__ import annotations

import contextlib
import re
from datetime import date

import httpx

from .data_availability import source_failure
from .exchange_futures import (
    LIMIT,
    _daily_value,
    _fetch,
    _grouped_number,
    _unavailable_daily,
)

BASE = "https://www.czce.com.cn"
PRODUCTS = {
    "MA": "甲醇",
    "CF": "棉花",
    "CY": "棉纱",
    "SR": "白糖",
    "FG": "玻璃",
    "TA": "精对苯二甲酸",
    "PX": "对二甲苯",
    "PR": "瓶片",
    "RM": "菜籽粕",
    "OI": "菜籽油",
    "RS": "油菜籽",
    "PF": "涤纶短纤",
    "AP": "苹果",
    "CJ": "红枣",
    "PK": "花生",
    "SA": "纯碱",
    "SH": "烧碱",
    "UR": "尿素",
    "SF": "硅铁",
    "SM": "锰硅",
}
PRICE_UNITS = {
    "MA": "元/吨",
    "CF": "元/吨",
    "CY": "元/吨",
    "SR": "元/吨",
    "FG": "元/吨",
    "TA": "元/吨",
    "PX": "元/吨",
    "PR": "元/吨",
    "RM": "元/吨",
    "OI": "元/吨",
    "RS": "元/吨",
    "PF": "元/吨",
    "AP": "元/吨",
    "CJ": "元/吨",
    "PK": "元/吨",
    "SA": "元/吨",
    "SH": "元/吨（折百）",
    "UR": "元/吨",
    "SF": "元/吨",
    "SM": "元/吨",
}
TITLE = "郑州商品交易所期货每日行情表"
HEADER = [
    "合约代码",
    "昨结算",
    "今开盘",
    "最高价",
    "最低价",
    "今收盘",
    "今结算",
    "涨跌1",
    "涨跌2",
    "成交量(手)",
    "持仓量",
    "增减量",
    "成交额(万元)",
    "交割结算价",
]
NOTICE = (
    "同日交易所期货每日行情表中的具体合约收盘价与结算价；小计与总计行不计入合约，"
    "价格为零表示当日无成交。远月减近月是价差，不是现货基差；会员持仓排名另表披露，"
    "本适配器不读取，也不据此推断资金流向。"
)


def report_url(day: date):
    return f"{BASE}/cn/DFSStaticFiles/Future/{day:%Y}/{day:%Y%m%d}/FutureDataDaily.txt"


def _decode(raw: bytes):
    if not raw or len(raw) > LIMIT:
        raise ValueError("CZCE report size")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("CZCE report encoding") from None


def _month(code: str, symbol: str, day: date):
    match = re.fullmatch(re.escape(symbol) + r"(\d{3,4})", code)
    if not match:
        raise ValueError("invalid CZCE contract")
    digits = match.group(1)
    if len(digits) == 4:
        year, number = 2000 + int(digits[:2]), int(digits[2:])
    else:
        # CZCE prints a three digit year/month code (e.g. MA612 is 2026-12).
        year = (day.year // 10) * 10 + int(digits[0])
        if year < day.year - 1:
            year += 10
        number = int(digits[1:])
    if not 1 <= number <= 12 or not day.year - 1 <= year <= day.year + 5:
        raise ValueError("invalid CZCE contract month")
    return year, number


def _price(cell: str):
    if cell == "":
        return None
    number = _grouped_number(cell)
    return None if number == 0 else number


def parse_daily(raw: bytes, symbol: str, day: date):
    if symbol not in PRODUCTS:
        raise ValueError("unsupported CZCE product")
    lines = _decode(raw).splitlines()
    if len(lines) < 3 or lines[0].strip() != f"{TITLE}({day:%Y-%m-%d})":
        raise ValueError("CZCE report date")
    if [cell.strip() for cell in lines[1].split("|")] != HEADER:
        raise ValueError("CZCE report header")
    contracts, seen = [], set()
    for line in lines[2:]:
        if not line.strip():
            continue
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) != len(HEADER):
            raise ValueError("CZCE report row")
        code = cells[0]
        if code in {"", "小计", "总计"}:
            continue
        code_prefix = re.match(r"[A-Z]{1,2}", code)
        if code_prefix is None or code_prefix.group(0) != symbol:
            # Keep unrelated product rows from failing this product's report.
            continue
        year, number = _month(code, symbol, day)
        if code in seen:
            raise ValueError("duplicate CZCE contract")
        seen.add(code)
        contracts.append(
            {
                "contract": symbol.lower() + code[len(symbol) :],
                "delivery_month": f"{year:04d}-{number:02d}",
                "close": _price(cells[5]),
                "settlement": _price(cells[6]),
                "volume": _grouped_number(cells[9], integer=True),
                "open_interest": _grouped_number(cells[10], integer=True),
            }
        )
    if not contracts or len(contracts) > 60:
        raise ValueError("missing CZCE contracts")
    return _daily_value(
        contracts,
        day=day,
        source_url=report_url(day),
        raw=raw,
        quote_unit=PRICE_UNITS[symbol],
        notice=NOTICE,
        date_provenance="reported_date",
    )


async def read_daily(client, symbol, day, deadline):
    url = report_url(day)
    errors = (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError, TimeoutError, RecursionError)
    try:
        raw = await _fetch(client, url, deadline)
        return parse_daily(raw, symbol, day)
    except errors as error:
        return _unavailable_daily(day, url, source_failure(error))


HOLDING_CACHE_TTL = 3600.0
_HOLDING_CACHE: dict[str, tuple[float, bytes]] = {}


def holding_url(day: date) -> str:
    return f"{BASE}/cn/DFSStaticFiles/Future/{day:%Y}/{day:%Y%m%d}/FutureDataHolding.txt"


def _index_holding_blocks(raw: bytes, day: date) -> dict[str, list[tuple[str, int, list[list[str]]]]]:
    lines = _decode(raw).splitlines()
    if not lines or f"{day:%Y-%m-%d}" not in lines[0]:
        raise ValueError("CZCE holding report date")

    blocks: dict[str, list[tuple[str, int, list[list[str]]]]] = {}
    contract_header = re.compile(rf"^合约：([A-Z]{{1,2}})(\d{{3,4}})\s+日期：{day:%Y-%m-%d}")
    product_header = re.compile(rf"^品种：.*?(?<![A-Z])([A-Z]{{1,2}})\s+日期：{day:%Y-%m-%d}")
    symbol = ""
    rows: list[list[str]] = []
    reading_rows = False
    for line in lines:
        line = line.strip()
        if line.startswith(("品种：", "合约：")):
            contract = contract_header.match(line)
            product = product_header.match(line)
            header = contract or product
            symbol = header[1] if header else ""
            reading_rows = False
            rows = []
            if symbol:
                label = (symbol + contract[2]).lower() if contract else f"{symbol}全合约"
                blocks.setdefault(symbol, []).append((label, int(contract is not None), rows))
        elif symbol and line.startswith("名次"):
            reading_rows = True
        elif reading_rows:
            if not line or line.startswith("合计"):
                symbol = ""
                reading_rows = False
                continue
            cells = [cell.strip() for cell in line.split("|")]
            if len(cells) >= 10 and cells[0].isdigit():
                rows.append(cells[:10])
    return blocks


def parse_holdings(raw: bytes, symbol: str, day: date) -> dict:
    """Parse CZCE official FutureDataHolding.txt for one variety's member rankings."""
    import hashlib

    symbol = symbol.strip().upper()
    result = _parse_holding_blocks(_index_holding_blocks(raw, day).get(symbol, []), symbol, day)
    if "sides" in result:
        result["body_sha256"] = hashlib.sha256(raw).hexdigest()
    return result


def _parse_holding_blocks(blocks, sym_upper: str, day: date) -> dict:
    blocks = [block for block in blocks if block[2]]
    if not blocks:
        return {
            "status": "not_reported",
            "data_as_of": day.isoformat(),
            "source_url": holding_url(day),
            "contract": sym_upper.lower(),
        }

    def _block_score(b: tuple[str, int, list[list[str]]]) -> tuple[int, int]:
        _, is_con, brows = b
        total_oi = 0
        for cells in brows:
            for idx in (5, 8):
                if cells[idx] and cells[idx] != "-":
                    with contextlib.suppress(ValueError):
                        total_oi += _grouped_number(cells[idx], integer=True)
        return (is_con, total_oi)

    chosen_label, _, chosen_rows = max(blocks, key=_block_score)
    sides = {}
    for col_start, side_key in ((1, "volume"), (4, "long"), (7, "short")):
        members = []
        for cells in chosen_rows:
            rank = int(cells[0])
            m_name = cells[col_start]
            q_str = cells[col_start + 1]
            c_str = cells[col_start + 2]
            if not m_name or m_name == "-" or not q_str or q_str == "-":
                continue
            qty = _grouped_number(q_str, integer=True)
            chg = _grouped_number(c_str, signed=True, integer=True) if c_str and c_str != "-" else 0
            members.append({"rank": rank, "member": m_name, "quantity": qty, "change": chg})
        sides[side_key] = {
            "status": "collected" if members else "not_reported",
            "ranked_members": len(members),
            "quantity_sum": sum(m["quantity"] for m in members) if members else None,
            "change_sum": sum(m["change"] for m in members) if members else None,
            "members": members,
        }

    return {
        "status": "collected" if any(s["ranked_members"] for s in sides.values()) else "not_reported",
        "data_as_of": day.isoformat(),
        "source_url": holding_url(day),
        "contract": chosen_label,
        "sides": sides,
        "notice": "郑州商品交易所公开期货持仓排名表快照；三列分别统计当日成交、持买、持卖前20名会员手数及增减，三列会员集合不同，不代表单一投资者净资金方向。",
    }


async def read_holdings(symbol: str, today: date) -> dict:
    """Fetch and cache the newest CZCE FutureDataHolding.txt within a 7-day lookback."""
    import asyncio
    import time
    from datetime import timedelta

    from . import public_network

    errors = (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError, TimeoutError, RecursionError)
    now_mono = time.monotonic()
    loop = asyncio.get_running_loop()

    async with public_network.async_client(timeout=8) as client:
        for delta in range(8):
            day = today - timedelta(days=delta)
            if day.weekday() >= 5:
                continue
            key = day.isoformat()
            cached = _HOLDING_CACHE.get(key)
            raw = cached[1] if cached and (now_mono - cached[0]) < HOLDING_CACHE_TTL else None
            if raw is None:
                url = holding_url(day)
                try:
                    raw = await _fetch(client, url, loop.time() + 6.0)
                    _HOLDING_CACHE[key] = (now_mono, raw)
                except errors:
                    continue
            try:
                parsed = parse_holdings(raw, symbol, day)
                if parsed.get("status") == "collected":
                    return parsed
            except errors:
                continue
    return {"status": "unavailable", "error_code": "rankings_unavailable"}
