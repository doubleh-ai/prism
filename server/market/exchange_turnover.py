"""Dated yuan turnover from the public Shanghai and Shenzhen exchange quotes."""

import json
import math
import re
from datetime import date, datetime
from typing import Literal

import httpx

from .. import public_network
from ..ashare_calendar import parse_source_date, read_public_bytes

_SSE_HISTORY = "https://yunhq.sse.com.cn:32042/v1/sh1/dayk/"
_SZSE_HISTORY = "https://www.szse.cn/api/market/ssjjhq/getHistoryData"


def _compact_date(value):
    if re.fullmatch(r"[0-9]{8}", str(value)):
        try:
            return datetime.strptime(str(value), "%Y%m%d").date()
        except ValueError:
            pass
    return None


async def fetch_exchange_daily_turnover(
    symbol: str, exchange: Literal["SH", "SZ"]
) -> tuple[dict[date, float], str | None]:
    """Return observed turnover by trading date, with the actual source URL."""
    if exchange not in {"SH", "SZ"} or not re.fullmatch(r"[0-9]{6}", symbol):
        return {}, None
    shanghai = exchange == "SH"
    if shanghai:
        url, params = _SSE_HISTORY + symbol, {"begin": -32, "end": -1, "period": "day"}
        referer = "https://www.sse.com.cn/"
    else:
        url, params = _SZSE_HISTORY, {"marketId": 1, "code": symbol, "cycleType": 32}
        referer = "https://www.szse.cn/market/trend/index.html"
    try:
        async with public_network.async_client(timeout=4.0, headers={"Referer": referer}) as client:
            payload = json.loads(await read_public_bytes(client, url, params=params))
    except (ValueError, httpx.HTTPError, TimeoutError):
        return {}, None
    if not isinstance(payload, dict):
        return {}, None
    data = payload if shanghai else payload.get("data")
    if not isinstance(data, dict) or data.get("code") != symbol:
        return {}, None
    rows = data.get("kline" if shanghai else "picupdata")
    amount_column = 6 if shanghai else 8
    values = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, list) or len(row) <= amount_column or isinstance(row[amount_column], bool):
            continue
        day = _compact_date(row[0]) if shanghai else parse_source_date(row[0])
        try:
            amount = float(row[amount_column])
        except (TypeError, ValueError, OverflowError):
            continue
        if day and math.isfinite(amount) and amount > 0:
            values[day] = amount
    return values, str(httpx.URL(url, params=params)) if values else None
