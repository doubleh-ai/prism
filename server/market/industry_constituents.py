"""Dated A-share index membership. An industry classification does not measure exposure."""

import asyncio
import re
from datetime import date, datetime
from functools import partial

import httpx
from bs4 import BeautifulSoup
from pydantic import Field

from .. import database, public_network
from ..request_validation import ClosedModel
from .cache import MarketCache
from .clock import MARKET_TZ
from .swr_cache import AsyncSWRCache

INDUSTRIES = {
    "801950": "煤炭",
    "801040": "钢铁",
    "859511": "动力煤",
    "859512": "焦煤",
    "859521": "焦炭Ⅲ",
    "850431": "铁矿石",
    "850432": "冶钢辅料",
    "850441": "长材",
    "850442": "板材",
    "850443": "钢铁管材",
    "850412": "特钢Ⅲ",
}
BASE = "https://legulegu.com/stockdata/index-composition?industryCode="
VERSION = "ashare.industry.v1"
_TTL = 86400
_FLIGHTS = AsyncSWRCache()


class IndustryArgs(ClosedModel):
    industry_code: str = Field(pattern="^(" + "|".join(INDUSTRIES) + ")$")


class Throttled(ValueError):
    pass


def parse_page(html: str, code: str, today: date) -> dict:
    doc = BeautifulSoup(html, "html.parser")
    if doc.title and "访问过于频繁" in doc.title.get_text():
        raise Throttled
    level = 1 if code.startswith("801") else 3
    stamp = re.search(
        rf"申万{level}级\s+{code}\.SI（\s*(\d+)\s*只）\s+(\d{{4}}-\d\d-\d\d)",
        " ".join(doc.stripped_strings),
    )
    if not stamp or not 0 < int(stamp[1]) <= 200 or date.fromisoformat(stamp[2]) > today:
        raise ValueError("invalid index date or coverage")
    table = doc.select_one("tr.index-basic-composition-item")
    if not table or not (parent := table.find_parent("table")):
        raise ValueError("missing membership table")
    headers = [c.get_text(strip=True) for c in parent.select("tr")[0].select("th,td")]
    if headers[:5] != ["序号", "股票代码", "股票简称", "纳入时间", f"申万{level}级"]:
        raise ValueError("unexpected membership fields")
    items = {}
    for row in parent.select("tr.index-basic-composition-item"):
        cells = [c.get_text(strip=True) for c in row.select("td")[:5]]
        if len(cells) != 5 or cells[4] != INDUSTRIES[code]:
            raise ValueError("invalid industry")
        _, ticker, name, included, _ = cells
        if not re.fullmatch(r"(?:6\d{5}\.SH|[03]\d{5}\.SZ|[489]\d{5}\.BJ)", ticker):
            raise ValueError("unexpected symbol")
        symbol = ticker[:6]
        if ticker != row.get("data-stock-code") or symbol in items or not 0 < len(name) <= 32:
            raise ValueError("inconsistent constituent")
        since = None if included in ("", "-", "--") else date.fromisoformat(included).isoformat()
        if since and since > stamp[2]:
            raise ValueError("future inclusion")
        items[symbol] = {"symbol": symbol, "name": name, "included_on": since}
    if len(items) != int(stamp[1]):
        raise ValueError("partial membership table")
    return {"items": list(items.values()), "count": len(items), "data_as_of": stamp[2]}


async def _page(code):
    async with (
        asyncio.timeout(6),
        public_network.async_client(timeout=5, headers={"User-Agent": "Mozilla/5.0"}) as client,
        client.stream("GET", BASE + code + ".SI") as response,
    ):
        if response.status_code == 429:
            raise Throttled
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body.extend(chunk)
            if len(body) > 1024 * 1024:
                raise ValueError("oversized industry response")
        return body.decode("utf-8")


async def _load(code):
    cache = MarketCache()
    key = f"{VERSION}:{code}"
    result, _ = await asyncio.to_thread(cache.get, key)
    hit = result is not None
    reason = None
    if not hit:
        try:
            html = await _page(code)
            result = await asyncio.to_thread(parse_page, html, code, datetime.now(MARKET_TZ).date())
            await asyncio.to_thread(cache.set, key, result, _TTL)
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            reason = "rate_limited" if isinstance(exc, Throttled) else "source_unavailable"
            result, _ = await asyncio.to_thread(cache.get_stale, key)
            hit = result is not None
    result = result or {"items": [], "count": 0, "data_as_of": None}
    stamp = result["data_as_of"]
    stale = bool(stamp and (reason or (datetime.now(MARKET_TZ).date() - date.fromisoformat(stamp)).days > 7))
    return {
        **result,
        "schema": VERSION,
        "source": "乐咕乐股 · 申万行业成分",
        "source_ref": BASE + code + ".SI",
        "industry_code": code,
        "industry": INDUSTRIES[code],
        "status": "unavailable" if not stamp else "stale" if stale else "available",
        "stale": stale,
        "cache_hit": hit,
        "reason_code": reason,
    }


async def constituents(industry_code: str):
    if industry_code not in INDUSTRIES:
        raise ValueError("invalid industry")
    return await _FLIGHTS.get_or_fetch(
        (database.CACHE_DB_PATH, industry_code),
        fresh_ttl=60,
        swr_ttl=60,
        loader=partial(_load, industry_code),
        failure_ttl=60,
        can_cache=lambda result: result["status"] == "available",
    )
