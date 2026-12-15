"""Screen A-share cash dividends against disclosed ownership evidence."""

import asyncio
import json
import math
import re
import sqlite3
import time
from collections import defaultdict
from collections.abc import Mapping
from contextlib import suppress
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from weakref import WeakValueDictionary

import httpx

from .. import config, database, market_thermometer, public_network
from ..ashare_calendar import fetch_cash_distributions, parse_source_date, read_public_bytes
from ..source_urls import public_source_url, redact_source_text
from ..work_lifecycle import get_manager
from .clock import MARKET_TZ
from .factory import get_chain
from .swr_cache import AsyncSWRCache
from .tencent_provider import _sina_symbol

_F10 = "https://emweb.securities.eastmoney.com/PC_HSF10/ShareholderResearch"
_PER_STOCK_TIMEOUT = 3.5
_SCREEN_DISCLOSURE_BUDGET = 16.0
_OWNERSHIP_TTL = 30 * 86400
_OWNERSHIP_MEMORY_TTL = 300
_POOL_TTL = 86400
_DIVIDEND_TTL = 3600
_MAX_CANDIDATES = 120
_MAX_CONCURRENCY = 8
_OWNERSHIP_CACHE = AsyncSWRCache(max_entries=4096)
_DIVIDEND_CACHE = AsyncSWRCache(max_entries=4096)
_POOL_CACHE = AsyncSWRCache(max_entries=8)
_LOOP_SLOTS = WeakValueDictionary()
_SLOTS_LOCK = Lock()
_NO_HOLDER = {"", "-", "--", "无", "暂无", "无实际控制人"}
_CENTRAL_SASAC = ("国务院国有资产监督管理委员会", "国务院国资委")
_CENTRAL_OTHER = (
    "财政部",
    "中央汇金",
    "全国社会保障基金理事会",
    "中华人民共和国国务院",
    "中国中信集团",
    "中国光大集团",
)
_LOCAL_STATE = (
    "国有资产监督管理委员会",
    "国资委",
    "国有资产监督管理局",
    "国有资本运营",
    "人民政府",
    "财政厅",
    "财政局",
)
_OWNERSHIP_LABELS = {
    "central_sasac": "国务院国资委",
    "central_state_other": "其他中央国有",
    "local_sasac": "地方国资委",
    "non_state": "非国有/无实控国有主体",
    "unverified": "披露暂缺",
}
_SCOPE_LABELS = {
    "central_sasac": "国务院国资委",
    "all_central": "全部中央国有",
    "local_sasac": "地方国资委",
    "all_state": "全部国有",
    "any": "不限",
}
_SCOPE_TIERS = {
    "central_sasac": {"central_sasac"},
    "all_central": {"central_sasac", "central_state_other"},
    "local_sasac": {"local_sasac"},
    "all_state": {"central_sasac", "central_state_other", "local_sasac"},
}
_CSI_INDEXES = ("000825", "932039", "000922", "000824", "000926")
# These symbols seed requests for disclosures when index constituent files cannot be read.
_FALLBACK_CODES = (  # fmt: skip
    "601088",
    "600938",
    "601857",
    "600028",
    "600900",
    "601985",
    "600886",
    "600795",
    "600011",
    "600027",
    "601006",
    "601816",
    "601111",
    "600029",
    "600115",
    "601919",
    "600026",
    "601872",
    "600018",
    "600025",
    "600050",
    "601728",
    "600941",
    "601668",
    "601390",
    "601186",
    "601800",
    "601669",
    "601618",
    "601117",
    "600583",
    "600150",
    "600019",
    "000898",
    "600048",
    "600036",
    "601398",
    "601288",
    "601939",
    "601988",
    "601328",
    "601658",
    "601998",
    "601818",
    "600000",
    "600015",
    "600016",
    "600519",
    "000858",
    "000568",
    "600809",
    "000596",
    "600674",
    "600236",
    "600578",
    "600023",
    "600350",
    "000429",
    "000937",
    "600188",
    "601225",
    "600546",
    "601699",
    "600985",
)
_NOTABLE_EXCLUSIONS = {"601398", "600519"}


def _stock_symbol(value: str) -> str | None:
    try:
        instrument = market_thermometer.classify_ashare_instrument(value)
    except ValueError:
        return None
    return instrument["symbol"] if instrument["asset_kind"] == "stock" else None


def _upstream_slots() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    with _SLOTS_LOCK:
        slots = _LOOP_SLOTS.get(loop)
        if slots is None:
            slots = _LOOP_SLOTS[loop] = asyncio.Semaphore(_MAX_CONCURRENCY)
        return slots


def _text(value, limit=240):
    return redact_source_text(value.strip()[:limit]) if isinstance(value, str) else ""


def _holder_name(row):
    name = _text(row.get("HOLDER_NAME"))
    return "" if name in _NO_HOLDER else name


def _holder_rows(payload, key):
    rows = payload.get(key)
    return [row if isinstance(row, dict) else {} for row in rows] if isinstance(rows, list) else []


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().removesuffix("%").replace(",", "")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _event_date(value):
    if isinstance(value, datetime):
        return value.date()
    return value if type(value) is date else parse_source_date(value)


def _shareholder_report_date(payload, holder, date_key):
    if report := parse_source_date(holder.get("END_DATE")):
        return report.isoformat()
    dates = payload.get(date_key) or payload.get("sdgd_date")
    if isinstance(dates, list):
        dates = dates[0] if dates else None
    if isinstance(dates, dict):
        dates = dates.get("END_DATE")
    report = parse_source_date(dates)
    return report.isoformat() if report else ""


def classify_ownership_payload(symbol, payload) -> dict:
    """Use F10 controllers and ranked holders as the only classification inputs."""
    stock_code = _stock_symbol(symbol)
    symbol = stock_code or symbol
    payload = payload if isinstance(payload, dict) else {}
    controllers = _holder_rows(payload, "sjkzr")
    shareholders = _holder_rows(payload, "sdgd")
    circulating = _holder_rows(payload, "sdltgd")
    controller_names = list(dict.fromkeys(name for row in controllers if (name := _holder_name(row))))
    central_names = controller_names or [_holder_name(row) for row in shareholders[:2]]
    local_names = controller_names or [
        name
        for row in shareholders[:1]
        if (name := _holder_name(row)) and not any(term in name for term in _CENTRAL_SASAC)
    ]
    leading = shareholders[0] if shareholders and _holder_name(shareholders[0]) else None
    date_key = "sdgd_date" if leading else "sdltgd_date"
    leading = leading or (circulating[0] if circulating else {})
    has_holders = any(_holder_name(row) for row in (*shareholders, *circulating))
    if any(term in name for name in controller_names for term in _CENTRAL_SASAC):
        tier = "central_sasac"
    elif any(name == "国务院" or any(term in name for term in _CENTRAL_OTHER) for name in central_names):
        tier = "central_state_other"
    elif any(term in name for name in local_names for term in _LOCAL_STATE):
        tier = "local_sasac"
    else:
        tier = "non_state" if has_holders else "unverified"
    basis = "actual_controller" if controller_names else "controlling_shareholder" if has_holders else ""
    name = next(
        (
            name
            for row in (payload, *controllers, leading)
            if (
                name := _text(
                    row.get("SECURITY_NAME_ABBR") or row.get("SECURITY_NAME") or row.get("name"), 80
                )
            )
        ),
        "",
    )
    return {
        "symbol": symbol,
        "name": name,
        "ownership_tier": tier,
        "ownership_label": _OWNERSHIP_LABELS[tier],
        "classification_basis": basis if tier != "unverified" else "",
        "actual_controller": "、".join(controller_names),
        "top_holder_name": _holder_name(leading),
        "top_holder_ratio": _number(leading.get("HOLD_RATIO")),
        "report_date": _shareholder_report_date(payload, leading, date_key),
        "source_url": f"{_F10}/Index?type=web&code={_sina_symbol(symbol).upper()}" if stock_code else "",
        "stale": False,
    }


def matches_ownership_scope(tier: str, scope: str) -> bool:
    return scope == "any" or tier in _SCOPE_TIERS.get(scope, ())


def _lookup_ownership(symbol):
    with suppress(sqlite3.Error), database.get_cache_db() as db:
        row = db.execute("SELECT * FROM stock_ownership_cache WHERE symbol = ?", (symbol,)).fetchone()
        if row and row["ownership_tier"] in _OWNERSHIP_LABELS and row["ownership_tier"] != "unverified":
            return dict(row) | {"ownership_label": _OWNERSHIP_LABELS[row["ownership_tier"]]}
    return None


def _remember_ownership(row):
    with suppress(sqlite3.Error), database.get_cache_db() as db:
        db.execute(
            """INSERT INTO stock_ownership_cache (
                symbol, name, ownership_tier, classification_basis, actual_controller,
                top_holder_name, top_holder_ratio, report_date, source_url, fetched_at, expires_at
            ) VALUES (
                :symbol, :name, :ownership_tier, :classification_basis, :actual_controller,
                :top_holder_name, :top_holder_ratio, :report_date, :source_url, :fetched_at, :expires_at
            ) ON CONFLICT(symbol) DO UPDATE SET
                name = excluded.name, ownership_tier = excluded.ownership_tier,
                classification_basis = excluded.classification_basis,
                actual_controller = excluded.actual_controller, top_holder_name = excluded.top_holder_name,
                top_holder_ratio = excluded.top_holder_ratio, report_date = excluded.report_date,
                source_url = excluded.source_url, fetched_at = excluded.fetched_at, expires_at = excluded.expires_at
            WHERE excluded.fetched_at >= stock_ownership_cache.fetched_at""",
            row,
        )


async def _fetch_ownership_payload(symbol):
    async with public_network.async_client(
        timeout=_PER_STOCK_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"}
    ) as client:
        return json.loads(
            await read_public_bytes(client, f"{_F10}/PageAjax", params={"code": _sina_symbol(symbol).upper()})
        )


async def fetch_stock_ownership(symbol: str) -> dict:
    """Return a verified cache row or read the current public disclosure."""
    code = _stock_symbol(symbol)
    if code is None:
        return classify_ownership_payload(symbol, None)

    async def load():
        cached = _lookup_ownership(code)
        if cached and cached["expires_at"] > time.time():
            return cached | {"stale": False}
        try:
            async with _upstream_slots(), asyncio.timeout(_PER_STOCK_TIMEOUT):
                payload = await _fetch_ownership_payload(code)
        except (httpx.HTTPError, OSError, ValueError, RuntimeError):
            payload = None
        row = classify_ownership_payload(code, payload)
        if row["ownership_tier"] == "unverified":
            return cached | {"stale": True} if cached else row
        now = int(time.time())
        row.update(fetched_at=now, expires_at=now + _OWNERSHIP_TTL)
        _remember_ownership(row)
        return row

    return await _OWNERSHIP_CACHE.get_or_fetch(
        (
            database._effective_cache_db_path(),
            code,
            _fetch_ownership_payload,
            public_network.async_client,
            read_public_bytes,
        ),
        fresh_ttl=_OWNERSHIP_MEMORY_TTL,
        swr_ttl=_OWNERSHIP_MEMORY_TTL,
        loader=load,
        mark_cached=False,
        can_cache=lambda row: (
            row.get("expires_at", 0) > time.time() + _OWNERSHIP_MEMORY_TTL and not row["stale"]
        ),
    )


def _cached_candidates(scope):
    tiers = sorted(_SCOPE_TIERS.get(scope, ()))
    if scope == "any":
        tiers = [tier for tier in _OWNERSHIP_LABELS if tier != "unverified"]
    if not tiers:
        return []
    with suppress(sqlite3.Error), database.get_cache_db() as db:
        placeholders = ", ".join("?" for _ in tiers)
        rows = db.execute(
            f"""SELECT symbol FROM stock_ownership_cache
            WHERE ownership_tier IN ({placeholders}) AND expires_at > ?
            ORDER BY fetched_at DESC, symbol LIMIT ?""",
            (*tiers, int(time.time()), _MAX_CANDIDATES),
        )
        return [row["symbol"] for row in rows]
    return []


def _normalize_csi_codes(values):
    if isinstance(values, (list, tuple)):
        return list(dict.fromkeys(code for raw in values[:500] if (code := _stock_symbol(str(raw).zfill(6)))))
    return []


def _fetch_csi_constituents(index):
    import akshare as ak

    frame = ak.index_stock_cons_csindex(symbol=index)
    return _normalize_csi_codes(frame["成分券代码"].tolist())


def _read_pool(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        pools = payload["pools"]
        saved_at = float(payload["saved_at"])
        if not isinstance(pools, dict):
            return {}, 0.0
        return {
            index: codes for index in _CSI_INDEXES if (codes := _normalize_csi_codes(pools.get(index)))
        }, saved_at
    except (OSError, ValueError, TypeError, KeyError):
        return {}, 0.0


def _write_pool(path, pools, saved_at):
    temp_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            json.dump({"saved_at": saved_at, "pools": pools}, temp)
        temp_path.replace(path)
    except OSError:
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink()


async def _load_csi_pools(path):
    cached, saved_at = _read_pool(path)
    if cached and 0 <= time.time() - saved_at < _POOL_TTL:
        return {"pools": cached, "saved_at": saved_at}
    fetched = {}

    async def fetch(index):
        try:
            if codes := await get_manager().run_blocking("request", _fetch_csi_constituents, index):
                fetched[index] = codes
        except Exception:
            # An optional or unreachable index does not invalidate other constituent files.
            return

    with suppress(TimeoutError):
        async with asyncio.timeout(_PER_STOCK_TIMEOUT):
            await asyncio.gather(*(fetch(index) for index in _CSI_INDEXES))
    if not fetched:
        return {"pools": cached, "saved_at": saved_at}
    now = time.time()
    pools = cached | fetched
    _write_pool(path, pools, now)
    return {"pools": pools, "saved_at": now}


async def discover_soe_dividend_candidates(ownership_scope: str) -> list[str]:
    """Prioritize dividend index constituents, then add disclosed and broader candidates."""
    path = config.DATA_DIR / "csi_soe_dividend_pools.json"
    memory_ttl = 300
    result = await _POOL_CACHE.get_or_fetch(
        (path, _fetch_csi_constituents),
        fresh_ttl=memory_ttl,
        swr_ttl=memory_ttl,
        loader=lambda: _load_csi_pools(path),
        mark_cached=False,
        can_cache=lambda result: 0 <= time.time() - result["saved_at"] < _POOL_TTL - memory_ttl,
        failure_ttl=60,
    )
    pools = result["pools"]
    priority = pools.get("000825", [])[:32] + pools.get("932039", [])[:32] + pools.get("000922", [])[:48]
    broader = pools.get("000824", [])[:35] + pools.get("000926", [])[:25]
    extras = _FALLBACK_CODES if not priority or time.time() - result["saved_at"] >= _POOL_TTL else ()
    candidates = dict.fromkeys((*priority, *_cached_candidates(ownership_scope), *broader, *extras))
    return list(candidates)[:_MAX_CANDIDATES]


def _event_value(event, field, default=None):
    return event.get(field, default) if isinstance(event, Mapping) else getattr(event, field, default)


def _cash_dps(event):
    return _number(_event_value(event, "per_share_cash_rmb", _event_value(event, "cash_per_unit")))


def compute_dividend_metrics(events, price, today) -> dict:
    """Calculate paid cash per share, avoiding two annual payouts in a single trailing window."""
    positive = {}
    for event in events:
        amount = _cash_dps(event)
        if amount is not None and amount > 0:
            ex_date = _event_date(_event_value(event, "ex_date"))
            report = _event_date(_event_value(event, "report_date"))
            positive[ex_date, report, amount] = None

    has_ex_dates = any(ex_date is not None and ex_date <= today for ex_date, _, _ in positive)
    yearly = defaultdict(float)
    trailing = []
    cutoff = today - timedelta(days=365)
    for ex_date, report, amount in positive:
        if ex_date is not None and ex_date > today:
            continue
        if ex_date is None and (has_ex_dates or report is None or report > today):
            continue
        fiscal_year = report.year if report else ex_date.year - 1
        yearly[fiscal_year] += amount
        if ex_date and ex_date > cutoff:
            is_annual = report is not None and (report.month, report.day) == (12, 31)
            trailing.append((fiscal_year, is_annual, amount))

    annual_years = {year for year, annual, _ in trailing if annual}
    if len(annual_years) > 1:
        current_annual_year = max(annual_years)
        dps = sum(amount for year, annual, amount in trailing if not annual or year == current_annual_year)
        window = "ttm_deduped"
    elif trailing:
        dps = sum(amount for _, _, amount in trailing)
        window = "ttm_365d"
    else:
        latest_fy = max((year for year in yearly if today.year - 2 <= year < today.year), default=None)
        dps = yearly[latest_fy] if latest_fy is not None else 0.0
        window = f"fy_{latest_fy}" if latest_fy is not None else None

    latest_paying_year = max(yearly, default=0)
    consecutive = 0
    if latest_paying_year >= today.year - 2:
        while yearly.get(latest_paying_year - consecutive, 0) > 0:
            consecutive += 1
    price = _number(price)
    return {
        "dividend_per_share_ttm": dps,
        "dividend_yield_ttm": round(dps / price * 100.0, 2) if price is not None and price > 0 else None,
        "dividend_window": window,
        "consecutive_dividend_years": consecutive,
    }


async def _cash_distributions(symbol):
    async def load():
        try:
            async with (
                _upstream_slots(),
                asyncio.timeout(_PER_STOCK_TIMEOUT),
                public_network.async_client(
                    timeout=_PER_STOCK_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"}
                ) as client,
            ):
                return {"events": await fetch_cash_distributions(client, symbol, "stock")}
        except (httpx.HTTPError, OSError, ValueError, RuntimeError):
            return None

    return await _DIVIDEND_CACHE.get_or_fetch(
        (symbol, fetch_cash_distributions, public_network.async_client),
        fresh_ttl=_DIVIDEND_TTL,
        swr_ttl=_DIVIDEND_TTL,
        loader=load,
        mark_cached=False,
    )


async def _fetch_quotes(codes):
    return await market_thermometer.fetch_autopilot_quotes(codes)


async def _fetch_valuations(codes):
    fundamentals = await get_chain().get_fundamentals_batch(codes)
    return {
        code: {"pe_ttm": fund.pe_ttm, "pb": fund.pb}
        for code, (fund, stale) in fundamentals.items()
        if not (fund.stale or stale)
    }


def _dividend_fields(result, price, today):
    events = result.get("events") if result else None
    if events is None:
        return {
            "dividend_status": "unavailable",
            "dividend_per_share_ttm": None,
            "dividend_yield_ttm": None,
            "dividend_window": None,
            "consecutive_dividend_years": None,
            "dividend_source_url": None,
            "dividend_ex_date": None,
        }

    metrics = compute_dividend_metrics(events, price, today)
    latest = None
    latest_ex = None
    unknown_cash = False
    cutoff = today - timedelta(days=365)
    for event in events:
        ex_date = _event_date(_event_value(event, "ex_date"))
        if ex_date is None or ex_date > today:
            continue
        amount = _cash_dps(event)
        if amount is None:
            report = _event_date(_event_value(event, "report_date"))
            fiscal_year = report.year if report else ex_date.year - 1
            fiscal_fallback = not (metrics["dividend_window"] or "").startswith("ttm_")
            unknown_cash |= ex_date > cutoff or (fiscal_fallback and fiscal_year >= today.year - 2)
        elif amount > 0 and (latest_ex is None or ex_date > latest_ex):
            latest, latest_ex = event, ex_date
    if unknown_cash:
        metrics.update(dividend_per_share_ttm=None, dividend_yield_ttm=None, dividend_window=None)
    return metrics | {
        "dividend_status": "unavailable" if unknown_cash else "available",
        "dividend_source_url": public_source_url(_event_value(latest, "source_url")),
        "dividend_ex_date": latest_ex.isoformat() if latest_ex else None,
    }


def _enriched_row(ownership, quote, dividends, today):
    price = _number(quote.get("price"))
    price = price if price and price > 0 and not quote.get("suspect_tick") else None
    quote_stale = quote.get("status") == "stale" or bool(quote.get("stale"))
    quote_status = ("stale" if quote_stale else "available") if price is not None else "unavailable"
    return ownership | {
        "name": _text(quote.get("name"), 80) or ownership["name"] or ownership["symbol"],
        "price": price,
        "change_pct": _number(quote.get("change_pct")),
        "float_market_cap": _number(quote.get("float_market_cap")),
        "pe_ttm": _number(quote.get("pe_ttm")),
        "pb": _number(quote.get("pb")),
        "quote_status": quote_status,
        "quote_data_as_of": quote.get("data_as_of"),
        "quote_source_url": public_source_url(quote.get("source_url")),
        "quote_stale": quote_stale,
        "ownership_stale": ownership["stale"],
        "stale": ownership["stale"] or quote_stale,
        **_dividend_fields(dividends, price, today),
    }


async def _enrich(codes, today, *, concurrency, ownership_scope, budget=None):
    ownership, dividends, quotes = {}, {}, {}
    pending = iter(codes)
    quote_batches = iter(codes[i : i + 50] for i in range(0, len(codes), 50))

    async def disclose():
        for code in pending:
            row = ownership[code] = await fetch_stock_ownership(code)
            if matches_ownership_scope(row["ownership_tier"], ownership_scope):
                dividends[code] = await _cash_distributions(code)

    async def quote():
        for batch in quote_batches:
            try:
                async with asyncio.timeout(_PER_STOCK_TIMEOUT):
                    quotes.update(await _fetch_quotes(batch))
            except Exception:
                continue

    with suppress(TimeoutError):
        async with asyncio.timeout(budget):
            await asyncio.gather(
                *(disclose() for _ in range(min(len(codes), max(1, min(concurrency, _MAX_CONCURRENCY))))),
                *(quote() for _ in range(min(3, (len(codes) + 49) // 50))),
            )
    return {
        code: _enriched_row(
            ownership.get(code) or classify_ownership_payload(code, None),
            quotes.get(code, {}),
            dividends.get(code),
            today,
        )
        for code in codes
    }


async def enrich_ownership_and_dividends(
    codes: list[str], *, concurrency: int = 8, ownership_scope: str = "any"
) -> dict[str, dict]:
    """Share the same disclosure and yield calculation with the quant screener."""
    valid = list(dict.fromkeys(code for value in codes if (code := _stock_symbol(value))))
    return await _enrich(
        valid, datetime.now(MARKET_TZ).date(), concurrency=concurrency, ownership_scope=ownership_scope
    )


def _is_st_name(name):
    return bool(re.match(r"^(?:S?\*?ST|退市)", name, re.I)) or name.endswith("退")


async def screen_state_owned_dividend_stocks(
    ownership_scope="central_sasac",
    symbols=None,
    min_dividend_yield_pct=3.5,
    min_consecutive_years=1,
    exclude_st=True,
    limit=20,
) -> dict:
    """Screen a bounded candidate set and return dated disclosure and quote evidence."""
    candidates = symbols if symbols is not None else await discover_soe_dividend_candidates(ownership_scope)
    codes = list(dict.fromkeys(code for value in candidates if (code := _stock_symbol(value))))
    today = datetime.now(MARKET_TZ).date()
    rows = await _enrich(
        codes,
        today,
        concurrency=_MAX_CONCURRENCY,
        ownership_scope=ownership_scope,
        budget=_SCREEN_DISCLOSURE_BUDGET,
    )
    matched, excluded, unavailable = [], [], []
    for code, row in rows.items():
        if row["ownership_tier"] == "unverified":
            unavailable.append(code)
        elif not matches_ownership_scope(row["ownership_tier"], ownership_scope):
            if symbols is not None or code in _NOTABLE_EXCLUSIONS:
                excluded.append(row)
        elif exclude_st and _is_st_name(row["name"]):
            continue
        elif row["dividend_yield_ttm"] is None:
            unavailable.append(code)
        elif (
            row["dividend_yield_ttm"] >= min_dividend_yield_pct
            and row["consecutive_dividend_years"] >= min_consecutive_years
        ):
            matched.append(row)
    matched.sort(
        key=lambda row: (-row["dividend_yield_ttm"], -row["consecutive_dividend_years"], row["symbol"])
    )
    items = matched[:limit]
    missing_valuations = [row["symbol"] for row in items if row["pe_ttm"] is None or row["pb"] is None]
    if missing_valuations:
        try:
            async with asyncio.timeout(_PER_STOCK_TIMEOUT):
                valuations = await _fetch_valuations(missing_valuations)
            for row in items:
                for field, value in valuations.get(row["symbol"], {}).items():
                    if row[field] is None:
                        row[field] = _number(value)
        except Exception:
            pass

    stale = any(row["stale"] for row in (*items, *excluded))
    if not rows or len(unavailable) == len(rows):
        status = "unavailable"
    elif unavailable or stale or any(row["ownership_stale"] for row in rows.values()):
        status = "partial"
    else:
        status = "ok"
    return {
        "status": status,
        "ownership_scope": ownership_scope,
        "ownership_scope_label": _SCOPE_LABELS.get(ownership_scope, ""),
        "min_dividend_yield_pct": min_dividend_yield_pct,
        "min_consecutive_years": min_consecutive_years,
        "checked_count": len(rows),
        "matched_count": len(matched),
        "data_as_of": today.isoformat(),
        "stale": stale,
        "items": items,
        "excluded_by_ownership_examples": excluded,
        "unavailable_symbols": unavailable,
    }
