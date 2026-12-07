"""Read dated futures curves and compare warehouse receipts in compatible units."""

from __future__ import annotations

import asyncio
import copy
import math
import re
import time
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx

from . import dce_futures, exchange_futures, futures, futures_inventory, public_network
from .data_availability import source_failure

DEFAULT_SYMBOLS = (
    "AU",
    "CU",
    "AL",
    "RB",
    "HC",
    "I",
    "SC",
    "TA",
    "MA",
    "FG",
    "SA",
    "M",
    "SR",
    "CF",
    "LC",
    "IF",
)
TOTAL_SECONDS = 18
_REQUEST_SECONDS = 5
_LOOKBACK_WEEKDAYS = 5
_FRESH_DAYS = 4
_CACHE_SECONDS = 120
_PARTIAL_CACHE_SECONDS = 30
_CACHE: dict[str, tuple[date, float, dict]] = {}
_SINA_QUOTES_URL = "https://hq.sinajs.cn/list="
_SINA_QUOTE_ROW = re.compile(r'^var hq_str_(nf_[A-Z]+\d{4})="([^"\r\n]*)";?[ \t]*\r?$', re.MULTILINE)
_SINA_SOURCE_METHOD = "sina_contract_quotes"
_SINA_FALLBACK_ERRORS = {"automated_access_restricted", "access_denied", "symbol_not_covered"}
_SINA_RECEIPT_LAG_DAYS = 3

_SHFE_SPEC = "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/"
_CZCE_SPEC = (
    "https://www.czce.com.cn/cn/content_file/jysj/ydscbg/2026/6/085dd92a2afe42cd9644c0346b493c9e.pdf#page=3"
)
_DCE_SPEC = "https://np-newsimg.dfcfw.com/download/A2_cms_f_20240621153149706692?abc7503.pdf%3F=&direct=1"
_GFEX_SPEC = "https://www.gfex.com.cn/gfex/sspzb/sspz.shtml"
_CFFEX_INDEX_SPEC = "https://www.cfachina.org/servicesupport/sspz/?type=6"
_CFFEX_BOND_SPEC = "https://www.itf.com.cn/upfile/file/20230417/20230417111937_1186.pdf"

# Exchange contract sizes, kept separate from report prices and from delivery units.
_CONTRACT_SPECS = {
    **dict.fromkeys(("CU", "BC", "AL", "ZN", "PB", "SS", "BR"), (5, "吨", _SHFE_SPEC)),
    **dict.fromkeys(("NI", "SN"), (1, "吨", _SHFE_SPEC)),
    **dict.fromkeys(("AD", "RB", "WR", "HC", "LU", "FU", "BU", "RU", "NR", "SP"), (10, "吨", _SHFE_SPEC)),
    "AO": (20, "吨", _SHFE_SPEC),
    "AU": (1000, "克", _SHFE_SPEC),
    "AG": (15, "千克", _SHFE_SPEC),
    "SC": (1000, "桶", _SHFE_SPEC),
    "EC": (50, "元/点", _SHFE_SPEC),
    **dict.fromkeys(("CF", "CJ", "CY", "PF", "PK", "PX", "SF", "SM", "TA"), (5, "吨", _CZCE_SPEC)),
    **dict.fromkeys(("AP", "MA", "OI", "RM", "RS", "SR"), (10, "吨", _CZCE_SPEC)),
    **dict.fromkeys(("FG", "SA", "UR"), (20, "吨", _CZCE_SPEC)),
    "PR": (15, "吨", _CZCE_SPEC),
    "SH": (30, "吨", _CZCE_SPEC),
    **dict.fromkeys(("M", "C", "CS", "A", "B", "Y", "P", "EG", "RR"), (10, "吨", _DCE_SPEC)),
    **dict.fromkeys(("L", "PP", "V", "EB", "JD"), (5, "吨", _DCE_SPEC)),
    **dict.fromkeys(("I", "J"), (100, "吨", _DCE_SPEC)),
    "PG": (20, "吨", _DCE_SPEC),
    "JM": (60, "吨", _DCE_SPEC),
    "LH": (16, "吨", _DCE_SPEC),
    "BZ": (
        30,
        "吨",
        "https://np-newsimg.dfcfw.com/download/A2_cms_f_20250627181855263871?abc4328.pdf=&direct=1",
    ),
    "LG": (
        90,
        "立方米",
        "https://np-newsimg.dfcfw.com/download/A2_cms_f_20241025181026180518?abc7709.pdf=&direct=1",
    ),
    "FB": (
        10,
        "立方米",
        "https://np-newsimg.dfcfw.com/download/A2_cms_f_20260424165416226518?abc3861.pdf%3F=&direct=1",
    ),
    "BB": (
        500,
        "张",
        "https://np-newsimg.dfcfw.com/download/A2_cms_f_20260424165635729819?abc4708.pdf=&direct=1",
    ),
    "SI": (5, "吨", _GFEX_SPEC),
    "LC": (1, "吨", "https://www.gfex.com.cn/gfex/sytslqhhy/202307/9ad927b8ec4c458594e172fd1ada2a9b.shtml"),
    "PS": (3, "吨", _GFEX_SPEC),
    **dict.fromkeys(("PT", "PD"), (1000, "克", _GFEX_SPEC)),
    **dict.fromkeys(("IF", "IH"), (300, "元/点", _CFFEX_INDEX_SPEC)),
    **dict.fromkeys(("IC", "IM"), (200, "元/点", _CFFEX_INDEX_SPEC)),
    **dict.fromkeys(("T", "TF", "TL"), (10000, "元/报价点", _CFFEX_BOND_SPEC)),
    "TS": (20000, "元/报价点", _CFFEX_BOND_SPEC),
}
# Each product header in the CZCE warehouse report states the lots per warrant.
# CF is 40 tonnes per warrant. CY is 30 tonnes from contract CY2503 onward.
_CZCE_LOTS_PER_WARRANT = {
    **dict.fromkeys(("TA", "MA", "FG", "SA", "SR", "RM", "OI", "PF", "UR", "SH", "CJ", "PK"), 1),
    "CF": 8,
    "CY": 6,
}
_MASS_IN_GRAMS = {"克": 1, "千克": 1000, "吨": 1000000}
_SHAPES = {"backwardation": "近强远弱贴水", "contango": "近弱远强升水", "flat": "平水"}
_LOW_RECEIPTS = Decimal("0.10")
_HIGH_RECEIPTS = Decimal("0.50")
_HIGH_BACKWARDATION = Decimal("10")
_ROLL_FORMULA = "(near_price - deferred_price) / near_price * (12 / month_gap) * 100"
_REASONS = {
    "access_denied": "交易所拒绝读取结算日报。",
    "automated_access_restricted": "交易所限制自动化读取结算日报。",
    "report_not_found": "查询窗口内尚未取得已发布的交易所结算日报。",
    "source_timeout": "读取交易所结算日报超时。",
    "network_error": "连接交易所结算日报失败。",
    "http_error": "交易所结算日报返回异常状态。",
    "invalid_source_data": "交易所结算日报的格式或观察日期无法核对。",
    "symbol_not_covered": "该品种的交易所结算日报尚未接入。",
    "insufficient_settled_contracts": "同日有成交、持仓和有效同口径价格的不同交割月不足两个。",
}
_ERRORS = (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError, RecursionError, TimeoutError)


def _today():
    return datetime.now(futures.SHANGHAI)


def _report_days(now: datetime) -> list[date]:
    first = now.date()
    if (now.hour, now.minute) < (15, 35):
        first -= timedelta(days=1)
    candidates = [first - timedelta(days=offset) for offset in range(7)]
    return [day for day in candidates if day.weekday() < 5][:_LOOKBACK_WEEKDAYS]


async def _latest(client, symbol: str, candidates: list[date], deadline: float) -> dict:
    loop = asyncio.get_running_loop()
    last = {}
    for day in candidates:
        if loop.time() >= deadline:
            return {**last, "status": "unavailable", "error_code": "source_timeout"}
        attempt_end = min(deadline, loop.time() + _REQUEST_SECONDS)
        try:
            if symbol == "I":
                last = await dce_futures.read_daily(client, day, attempt_end, symbol=symbol)
            else:
                last = await exchange_futures.read_settlements(client, symbol, day, attempt_end)
        except _ERRORS as error:
            last = {"status": "unavailable", **source_failure(error)}
        if last["status"] == "not_covered":
            return {**last, "error_code": "symbol_not_covered"}
        if last["status"] == "collected" and last.get("data_as_of") != day.isoformat():
            return {**last, "status": "unavailable", "error_code": "invalid_source_data"}
        if last.get("error_code") != "report_not_found":
            break
    return last


def _positive_price(value: str) -> float | None:
    try:
        price = exchange_futures._number(value)
    except ValueError:
        return None
    # Bound the price before annualization, including when another leg is 1e-8.
    return price if 0 < price <= 10**12 else None


async def _sina_contract_quotes(client, symbol: str, today: date, candidates: list[date], deadline: float):
    months = {}
    # Sina keys use YYMM even when the exchange displays its contracts as YMM.
    contract_digits = 3 if futures.PRODUCTS[symbol][1] == "CZCE" else 4
    for offset in range(12):
        year, month = divmod(today.year * 12 + today.month - 1 + offset, 12)
        months[f"nf_{symbol}{year % 100:02d}{month + 1:02d}"] = f"{year:04d}-{month + 1:02d}"
    raw = await exchange_futures._fetch(
        client,
        _SINA_QUOTES_URL + ",".join(months),
        deadline,
        headers={"Referer": "https://finance.sina.com.cn/"},
    )
    # The quote protocol uses ASCII for the requested identifiers, dates and
    # numbers. Scan in an encoding that preserves delimiters for either GBK or UTF-8.
    rows = {}
    allowed_days = {day.isoformat() for day in (*candidates, today) if day <= today and day.weekday() < 5}
    for key, payload in _SINA_QUOTE_ROW.findall(raw.decode("latin-1")):
        cells = payload.split(",")
        if key in months and len(cells) >= 18 and cells[0].strip() and cells[17].strip() in allowed_days:
            rows[key] = (cells[17].strip(), cells)
    if not rows:
        return None
    observed = max(day for day, _ in rows.values())
    contracts = []
    for key, (day, cells) in rows.items():
        if day != observed:
            continue
        try:
            interest, volume = int(float(cells[13])), int(float(cells[14]))
        except (ValueError, OverflowError):
            continue
        if interest > 0 and volume > 0:
            contracts.append(
                {
                    "contract": symbol.lower() + key[-contract_digits:],
                    "delivery_month": months[key],
                    "settlement": _positive_price(cells[9]),
                    "close": _positive_price(cells[8]),
                    "open_interest": interest,
                    "volume": volume,
                }
            )
    price_kind = "settlement" if all(row["settlement"] is not None for row in contracts) else "close"
    if any(row[price_kind] is None for row in contracts):
        contracts = []
    return {
        "status": "collected",
        "data_as_of": observed,
        "contracts": contracts,
        "price_kind": price_kind,
        "source": "新浪财经期货合约行情",
        "source_url": f"https://finance.sina.com.cn/futures/quotes/{symbol}0.shtml",
        "source_method": _SINA_SOURCE_METHOD,
        "date_provenance": "reported_date",
        "original_verified": False,
    }


def _active_contracts(report: dict) -> list[dict]:
    observed_month = report["data_as_of"][:7]
    price_kind = report.get("price_kind", "settlement")
    active = []
    for row in report["contracts"]:
        month = row["delivery_month"]
        if month < observed_month:
            continue
        price = row.get(price_kind)
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price):
            continue
        if price > 0 and row["volume"] > 0 and row["open_interest"] > 0:
            active.append(
                {
                    "contract": row["contract"],
                    "delivery_month": month,
                    "price": price,
                    "price_kind": price_kind,
                    "open_interest": row["open_interest"],
                    "volume": row["volume"],
                }
            )
    return sorted(active, key=lambda row: (row["delivery_month"], row["contract"]))


def _curve(near: dict, deferred: dict) -> tuple[str, int, Decimal, Decimal]:
    near_year, near_month = map(int, near["delivery_month"].split("-"))
    far_year, far_month = map(int, deferred["delivery_month"].split("-"))
    month_gap = (far_year - near_year) * 12 + far_month - near_month
    start, end = Decimal(str(near["price"])), Decimal(str(deferred["price"]))
    spread = (end - start) / start * 100
    structure = "backwardation" if spread < 0 else "contango" if spread > 0 else "flat"
    return structure, month_gap, spread, -spread * 12 / month_gap


def _receipt_ratio(
    quantity: int, unit: str, interest: int, multiplier: int | None, multiplier_unit: str, *, symbol=None
):
    if unit in {"手", "lot", "lots"}:
        return Decimal(quantity) / interest, "仓单与主力持仓均按手计算。"
    if unit == "张" and symbol in _CZCE_LOTS_PER_WARRANT:
        lots = _CZCE_LOTS_PER_WARRANT[symbol]
        return Decimal(
            quantity * lots
        ) / interest, f"郑商所 1 张标准仓单折算 {lots} 手合约，与主力持仓手数同口径比较。"
    if multiplier is not None and unit == multiplier_unit and unit in {"吨", "千克", "克", "桶"}:
        return Decimal(quantity) / (interest * multiplier), "按交易单位将主力持仓换算为仓单披露单位。"
    if multiplier is not None and unit in _MASS_IN_GRAMS and multiplier_unit in _MASS_IN_GRAMS:
        receipt_grams = quantity * _MASS_IN_GRAMS[unit]
        oi_grams = interest * multiplier * _MASS_IN_GRAMS[multiplier_unit]
        return Decimal(receipt_grams) / oi_grams, "仓单与主力持仓按同一质量单位换算。"
    return None, "仓单披露单位缺少与主力持仓手数可核对的换算口径。"


async def _warehouse(client, symbol: str, observed: date, deadline: float, max_lag_days: int) -> dict:
    if symbol not in futures_inventory.COVERED:
        return {
            "status": "unavailable",
            "unavailable_reason": futures_inventory.UNCOVERED_REASONS.get(
                symbol, "该品种的仓单来源尚未接入。"
            ),
        }
    try:
        async with asyncio.timeout_at(deadline):
            read = await futures_inventory.read_inventory(client, symbol, observed, deadline)
            for offset in range(1, max_lag_days + 1):
                if read.get("error_code") != "report_not_found":
                    break
                day = observed - timedelta(days=offset)
                if day.weekday() < 5:
                    read = await futures_inventory.read_inventory(client, symbol, day, deadline)
    except _ERRORS as error:
        read = {"status": "inventory_unavailable", **source_failure(error)}
    quantity, unit = read.get("quantity"), read.get("unit")
    if read["status"] == "collected" and type(quantity) is int and quantity >= 0 and isinstance(unit, str):
        return {
            "status": "available",
            **{
                field: read.get(field)
                for field in (
                    "data_as_of",
                    "quantity",
                    "unit",
                    "change",
                    "basis",
                    "segment",
                    "date_provenance",
                )
            },
            "source": read.get("source_name"),
            "source_kind": read.get("source_kind", "exchange_warehouse_report"),
            "source_url": read.get("source_url"),
        }
    code = read.get("error_code") or "invalid_source_data"
    return {
        "status": "unavailable",
        "source_url": read.get("source_url"),
        "error_code": code,
        "unavailable_reason": futures_inventory.FAILURE_REASONS.get(code, "未取得同日仓单观察。"),
    }


def _squeeze_signal(ratio: Decimal | None, annualized: Decimal | None, stale: bool) -> str:
    if ratio is None or annualized is None or stale:
        return "仓单待核"
    if ratio <= _LOW_RECEIPTS and annualized >= _HIGH_BACKWARDATION:
        return "低库存高贴水（多头逼仓结构）"
    if ratio >= _HIGH_RECEIPTS and annualized < 0:
        return "高库存升水承压"
    return "均衡结构"


async def _symbol(client, symbol: str, today: date, candidates: list[date], deadline: float) -> dict:
    name, exchange, official_url, _ = futures.PRODUCTS[symbol]
    multiplier, multiplier_unit, spec_url = _CONTRACT_SPECS.get(symbol, (None, "", None))
    report = await _latest(client, symbol, candidates, deadline)
    loop = asyncio.get_running_loop()
    if report["status"] != "collected" and report.get("error_code") in _SINA_FALLBACK_ERRORS:
        try:
            fallback = await _sina_contract_quotes(
                client, symbol, today, candidates, min(deadline, loop.time() + _REQUEST_SECONDS)
            )
        except _ERRORS:
            fallback = None
        if fallback is not None:
            report = fallback
    available = report["status"] == "collected"
    observed = report["data_as_of"] if available else None
    quote_unit = report.get("quote_unit") or futures._QUOTE_UNITS.get(symbol)
    if symbol in {"T", "TF", "TS", "TL"}:
        quote_unit = "元/百元面值"
    multiplier_label = (
        multiplier_unit if "/" in multiplier_unit else f"{multiplier_unit}/手" if multiplier_unit else None
    )
    result = {
        "symbol": symbol,
        "name": name,
        "exchange": exchange,
        "status": "unavailable",
        "data_as_of": observed,
        "quote_unit": quote_unit,
        "contract_multiplier": multiplier,
        "contract_multiplier_unit": multiplier_label,
        "contract_multiplier_source_url": spec_url,
        "source": report.get("source") or futures._exchange_source(exchange),
        "source_url": report.get("source_url") or official_url,
        "date_provenance": report.get("date_provenance"),
        "source_method": report.get("source_method"),
        "transport_authenticated": report.get("transport_authenticated"),
        "original_verified": report.get("original_verified"),
        "near_contract": None,
        "dominant_contract": None,
        "deferred_contract": None,
        "structure": None,
        "structure_cn": None,
        "month_gap": None,
        "spread_pct": None,
        "annualized_roll_yield_pct": None,
        "warehouse_receipts": None,
        "dominant_open_interest_lots": None,
        "dominant_open_interest_tonnage": None,
        "receipt_to_dominant_oi_ratio": None,
        "unit_note": "缺少同日仓单或主力持仓观察。",
        "squeeze_signal": "仓单待核",
        "stale": False,
        "error_code": None,
        "unavailable_reason": None,
    }
    if not available:
        code = report.get("error_code") or "symbol_not_covered"
        return {
            **result,
            "error_code": code,
            "unavailable_reason": _REASONS.get(code, "交易所结算日报暂不可用。"),
            "http_status": report.get("http_status"),
        }

    observed_day = date.fromisoformat(observed)
    stale = (today - observed_day).days > _FRESH_DAYS
    active = _active_contracts(report)
    # Each month's official future uses one contract. Keep distinct maturity
    # legs even if two source rows carry the same delivery month.
    by_month = {}
    for row in active:
        by_month.setdefault(row["delivery_month"], row)
    months = list(by_month)
    result["stale"] = stale
    if not active:
        code = "insufficient_settled_contracts"
        return {**result, "error_code": code, "unavailable_reason": _REASONS[code]}
    near = by_month[months[0]]
    dominant = max(active, key=lambda row: (row["volume"], row["open_interest"], row["contract"]))
    interest = dominant["open_interest"]
    result.update(
        near_contract=near,
        dominant_contract=dominant,
        dominant_open_interest_lots=interest,
        dominant_open_interest_tonnage=interest * multiplier if multiplier_unit == "吨" else None,
    )
    annualized = None
    if len(months) >= 2:
        deferred = by_month[months[2] if len(months) >= 3 else months[1]]
        structure, gap, spread, annualized = _curve(near, deferred)
        result.update(
            status="stale" if stale else "available",
            deferred_contract=deferred,
            deferred_selection="third_active_month" if len(months) >= 3 else "second_of_two_active_months",
            structure=structure,
            structure_cn=_SHAPES[structure],
            month_gap=gap,
            spread_pct=float(round(spread, 4)),
            annualized_roll_yield_pct=float(round(annualized, 4)),
        )
    else:
        code = "insufficient_settled_contracts"
        result.update(error_code=code, unavailable_reason=_REASONS[code])

    max_lag = _SINA_RECEIPT_LAG_DAYS if report.get("source_method") == _SINA_SOURCE_METHOD else 0
    receipt = await _warehouse(
        client, symbol, observed_day, min(deadline, loop.time() + _REQUEST_SECONDS), max_lag
    )
    result["warehouse_receipts"] = receipt
    if receipt["status"] != "available":
        result["unit_note"] = receipt["unavailable_reason"]
        return result
    receipt_date = receipt["data_as_of"]
    date_note = ""
    if receipt_date != observed:
        try:
            receipt_day = date.fromisoformat(receipt_date)
        except (TypeError, ValueError):
            receipt_day = None
        if (
            receipt_day is None
            or receipt_day.isoformat() != receipt_date
            or receipt_day.weekday() >= 5
            or not 0 < (observed_day - receipt_day).days <= max_lag
        ):
            result["unit_note"] = "仓单观察日期与结算日报不同，比例暂缺。"
            return result
        date_note = f"合约行情日期 {observed}，仓单披露日期 {receipt_date}。"
    ratio, note = _receipt_ratio(
        receipt["quantity"], receipt["unit"], interest, multiplier, multiplier_unit, symbol=symbol
    )
    result["unit_note"] = date_note + note
    result["receipt_to_dominant_oi_ratio"] = float(round(ratio, 6)) if ratio is not None else None
    result["squeeze_signal"] = _squeeze_signal(ratio, annualized, stale)
    return result


async def snapshot(symbols: list[str] | None = None) -> dict:
    """Return ordered exchange or Sina observations, with independent source failures."""
    requested = list(DEFAULT_SYMBOLS) if symbols is None else symbols
    now = _today()
    candidates = _report_days(now)
    latest_candidate = candidates[0]
    stamp = time.monotonic()
    cached, pending = {}, []
    for symbol in dict.fromkeys(requested):
        entry = _CACHE.get(symbol)
        if entry is not None and entry[0] == latest_candidate and stamp < entry[1]:
            cached[symbol] = entry[2]
        else:
            pending.append(symbol)
    results = dict(cached)
    if pending:
        slots = asyncio.Semaphore(8)
        deadline = asyncio.get_running_loop().time() + TOTAL_SECONDS

        async def fetch(client, symbol):
            async with slots:
                item = await _symbol(client, symbol, now.date(), candidates, deadline)
                complete = item["status"] == "available" and (
                    item["warehouse_receipts"]
                    and item["warehouse_receipts"]["status"] == "available"
                    or symbol not in futures_inventory.COVERED
                )
                ttl = _CACHE_SECONDS if complete else _PARTIAL_CACHE_SECONDS
                _CACHE[symbol] = (latest_candidate, time.monotonic() + ttl, item)
                return item

        async with public_network.async_client(timeout=_REQUEST_SECONDS) as client:
            fetched = await asyncio.gather(*(fetch(client, symbol) for symbol in pending))
        results.update(zip(pending, fetched, strict=True))

    items = [copy.deepcopy(results[symbol]) for symbol in requested]
    statuses = {item["status"] for item in items}
    status = next(iter(statuses)) if len(statuses) == 1 else "partial"
    errors = {item["error_code"] for item in items if item["error_code"]}
    return {
        "status": status,
        "items": items,
        "symbol_count": len(items),
        "unavailable_symbols": [item["symbol"] for item in items if item["status"] == "unavailable"],
        "error_code": next(iter(errors)) if status == "unavailable" and len(errors) == 1 else None,
        "stale": any(item["stale"] for item in items),
        "cached": not pending,
        "timezone": "Asia/Shanghai",
        "roll_yield_formula": _ROLL_FORMULA,
        "methodology": {
            "contract_selection": (
                "优先读取交易所结算价。日报受限或未覆盖时，新浪合约使用同日统一的结算价或最新价。"
                "价格、成交量和持仓量均为正。近月取最早交割月，主力按当日成交量、持仓量和合约代码排序，"
                "远月取第三个有效交割月。只有两个有效交割月时取第二个月。"
            ),
            "roll_yield": "按两个交割月的间隔做线性年化。近月价格高于远月时，多头展期估算值为正。",
            "low_receipt_to_oi_ratio_max": float(_LOW_RECEIPTS),
            "high_receipt_to_oi_ratio_min": float(_HIGH_RECEIPTS),
            "backwardation_annualized_roll_yield_pct_min": float(_HIGH_BACKWARDATION),
            "receipt_scope": (
                "仓单取已披露的品种分项，分母为主力合约持仓。广期所仓单以披露的手数直接比较。"
                "交易所结算价仅比较同日仓单，"
                "新浪行情可比较三日内最近披露的仓单并注明日期。"
            ),
            "stale_after_calendar_days": _FRESH_DAYS,
        },
    }
