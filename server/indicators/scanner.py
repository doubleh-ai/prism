"""Persistent background scanner for indicator-based A-share selection."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import re
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from ..database import get_db
from ..diagnostics import record_diagnostic
from ..market.clock import MARKET_TZ
from ..market.state_ownership import (
    discover_soe_dividend_candidates,
    enrich_ownership_and_dividends,
    matches_ownership_scope,
)
from ..work_lifecycle import LifecycleError, WorkHandle, get_manager
from .dsl import (
    DSLError,
    MissingData,
    evaluate,
    is_signal,
    uses_barslast,
    uses_turnover_rate,
    uses_vol_ratio,
)

log = logging.getLogger("prism.indicator-scanner")

FREE_SCAN_INDICATOR_NAME = "量价换手自由筛选(配合左侧均量/换手/量比面板)"
FREE_SCAN_INDICATOR_DSL = {"gt": [{"vol": 0}, {"const": 0}]}
_UNIVERSE_CACHE: list[dict[str, str]] = []
_UNIVERSE_CACHE_AT = 0.0
_UNIVERSE_TTL = 1800
_TASKS: dict[str, WorkHandle] = {}
_CANCEL_REQUESTED: set[str] = set()
_GATES: dict[int, asyncio.Semaphore] = {}
_MAX_SCAN_WORKERS = 4
_DIVIDEND_BATCH_SIZE = 40
_ASHARE_CODE = re.compile(r"^(?:(?:sh|sz|bj)\.?)?([0-9]{6})(?:\.(?:sh|sz|bj))?$", re.I)


def normalize_ticker(ticker: str) -> str:
    ticker = ticker.strip()
    match = _ASHARE_CODE.fullmatch(ticker)
    return match[1] if match else ticker


def _market_for_code(code: str) -> str:
    if code.startswith(("5", "6")):
        return "SH"
    if code.startswith(("4", "8", "92")):
        return "BJ"
    return "SZ"


def _board_for_code(code: str) -> str:
    if code.startswith(("4", "8", "92")):
        return "bse"
    if code.startswith(("300", "301")):
        return "gem"
    if code.startswith(("688", "689")):
        return "star"
    return "main"


def _universe_from_frame(frame) -> list[dict[str, str]]:
    if frame is None or getattr(frame, "empty", True):
        return []
    code_col = next((c for c in ("code", "证券代码", "股票代码") if c in frame.columns), None)
    name_col = next((c for c in ("name", "证券简称", "股票简称") if c in frame.columns), None)
    if not code_col:
        return []
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for _, raw in frame.iterrows():
        code = re.sub(r"\D", "", str(raw.get(code_col, ""))).zfill(6)
        if not re.fullmatch(r"\d{6}", code) or code in seen:
            continue
        market = _market_for_code(code)
        if market not in {"SH", "SZ", "BJ"}:
            continue
        seen.add(code)
        rows.append(
            {
                "ticker": code,
                "name": str(raw.get(name_col, code) if name_col else code).strip() or code,
                "market": market,
                "board": _board_for_code(code),
            }
        )
    return rows


def _load_universe_sync() -> list[dict[str, str]]:
    try:
        from ..market.akshare_provider import _stock_list_cache

        rows = _universe_from_frame(_stock_list_cache())
        if rows:
            return rows
    except Exception as exc:
        log.warning("akshare universe unavailable: %s", exc)

    try:
        import baostock as bs

        from ..market.baostock_provider import run_serial_transaction

        def load_baostock():
            login = bs.login()
            if getattr(login, "error_code", "1") != "0":
                return []
            try:
                rs = bs.query_stock_basic()
                data = []
                fields = list(getattr(rs, "fields", []) or [])
                while getattr(rs, "error_code", "1") == "0" and rs.next():
                    values = rs.get_row_data()
                    row = dict(zip(fields, values, strict=False))
                    if row.get("type") not in (None, "", "1") or row.get("status") == "0":
                        continue
                    code = str(row.get("code", "")).split(".")[-1]
                    data.append({"code": code, "name": row.get("code_name", code)})
                return data
            finally:
                bs.logout()

        data = run_serial_transaction(load_baostock)
        if data:
            import pandas as pd

            return _universe_from_frame(pd.DataFrame(data))
    except Exception as exc:
        log.warning("baostock universe unavailable: %s", exc)
    return []


async def load_universe() -> list[dict[str, str]]:
    global _UNIVERSE_CACHE, _UNIVERSE_CACHE_AT
    now = time.time()
    if _UNIVERSE_CACHE and now - _UNIVERSE_CACHE_AT < _UNIVERSE_TTL:
        return [dict(row) for row in _UNIVERSE_CACHE]
    rows = await get_manager().run_blocking("scan", _load_universe_sync)
    if rows:
        _UNIVERSE_CACHE = rows
        _UNIVERSE_CACHE_AT = now
    return [dict(row) for row in (_UNIVERSE_CACHE or rows)]


def filter_universe(rows: list[dict[str, str]], config: dict[str, Any]) -> list[dict[str, str]]:
    markets = {str(x).upper() for x in (config.get("markets") or ["SH", "SZ", "BJ"])}
    boards = {str(x).lower() for x in (config.get("boards") or ["main", "gem", "star", "bse"])}
    exclude_st = bool(config.get("exclude_st", True))
    out = []
    for row in rows:
        name = str(row.get("name") or "")
        if row.get("market") not in markets or row.get("board") not in boards:
            continue
        if exclude_st and _is_st_name(name):
            continue
        out.append(row)
    limit = int(config.get("max_universe") or 0)
    return out[:limit] if limit else out


def _is_st_name(name: str) -> bool:
    return "ST" in name.upper() or "退" in name


def reference_names(tickers: list[str]) -> dict[str, str]:
    selected = set(tickers)
    return {row["ticker"]: row["name"] for row in _UNIVERSE_CACHE if row["ticker"] in selected}


def watchlist_pool(username: str) -> dict[str, Any]:
    from ..watchlist import get_watchlist

    names = {}
    for item in get_watchlist(username):
        if code := _ASHARE_CODE.fullmatch(item["ticker"]):
            names.setdefault(code[1], item["name"])
    return {"tickers": list(names)[:200], "ticker_names": names}


async def _scan_rows(config: dict[str, Any]) -> list[dict[str, str]]:
    tickers = config.get("tickers")
    if not tickers and config.get("scope") == "market":
        _, rows = await _market_scan_pool(config)
        return rows
    codes = list(dict.fromkeys(re.sub(r"\D", "", str(raw))[-6:] for raw in tickers or []))
    names = {**reference_names(codes), **(config.get("ticker_names") or {})}
    return [
        {
            "ticker": code,
            "name": str(names.get(code) or code)[:80],
            "market": _market_for_code(code),
            "board": _board_for_code(code),
        }
        for code in codes
        if re.fullmatch(r"[0-9]{6}", code)
    ]


async def _market_scan_pool(config: dict[str, Any]) -> tuple[int, list[dict[str, str]]]:
    scope = str(config.get("ownership_filter") or "any")
    if scope == "any":
        rows = await load_universe()
        return len(rows), filter_universe(rows, config)
    rows, candidates = await asyncio.gather(load_universe(), discover_soe_dividend_candidates(scope))
    by_ticker = {row["ticker"]: row for row in rows}
    prioritized = [by_ticker[code] for code in candidates if code in by_ticker]
    return len(rows), filter_universe(prioritized, config)


async def universe_summary(config: dict[str, Any]) -> dict[str, Any]:
    total, filtered = await _market_scan_pool(config)
    return {
        "total": total,
        "selected": len(filtered),
        "markets": dict(Counter(row["market"] for row in filtered)),
        "boards": dict(Counter(row["board"] for row in filtered)),
    }


def _json(raw: str | None, default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except Exception:
        return default


def _job_row(row) -> dict[str, Any] | None:
    if not row:
        return None
    job = dict(row)
    job["config"] = _json(job.pop("config_json", "{}"), {})
    job["matches"] = _json(job.pop("results_json", "[]"), [])
    total = max(0, int(job.get("total") or 0))
    processed = max(0, int(job.get("processed") or 0))
    job["progress"] = round(processed / total * 100, 1) if total else 0
    return job


def create_job(username: str, indicator: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    now = int(time.time())
    job_id = uuid.uuid4().hex[:16]
    with get_db() as db:
        db.execute("DELETE FROM indicator_scan_jobs WHERE created_at < ?", [now - 30 * 86400])
        db.execute(
            """
            INSERT INTO indicator_scan_jobs(
                id,username,indicator_id,indicator_name,status,config_json,results_json,
                total,processed,matched,failed,error,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                job_id,
                username,
                indicator["id"],
                indicator.get("name", ""),
                "queued",
                json.dumps(config, ensure_ascii=False),
                "[]",
                0,
                0,
                0,
                0,
                "",
                now,
                now,
            ],
        )
    return get_job(job_id, username)


def get_job(job_id: str, username: str) -> dict[str, Any] | None:
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM indicator_scan_jobs WHERE id=? AND username=?",
            [job_id, username],
        ).fetchone()
    return _job_row(row)


def list_jobs(username: str, limit: int = 10) -> list[dict[str, Any]]:
    reconcile_jobs(username)
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM indicator_scan_jobs WHERE username=? ORDER BY created_at DESC LIMIT ?",
            [username, max(1, min(30, int(limit)))],
        ).fetchall()
    return [_job_row(row) for row in rows]


def reconcile_jobs(username: str) -> None:
    """A lost process is interrupted, never silently queued for another execution."""
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM indicator_scan_jobs WHERE username=? AND status IN ('queued','running','cancelling')",
            [username],
        ).fetchall()
    for row in rows:
        task = _TASKS.get(row["id"])
        if task is None or task.done():
            _persist_job(
                _job_row(row), status="interrupted", error="服务重启或任务已失去执行上下文", completed=True
            )


def active_job(username: str) -> dict[str, Any] | None:
    with get_db() as db:
        row = db.execute(
            """
            SELECT * FROM indicator_scan_jobs
            WHERE username=? AND status IN ('queued','running','cancelling')
            ORDER BY created_at DESC LIMIT 1
            """,
            [username],
        ).fetchone()
    job = _job_row(row)
    if job and job["id"] not in _TASKS:
        _persist_job(job, status="interrupted", error="服务重启或任务已失去执行上下文", completed=True)
        return None
    return job


def _persist_job(
    job: dict[str, Any],
    *,
    status: str | None = None,
    error: str | None = None,
    completed: bool = False,
) -> None:
    if status:
        job["status"] = status
    if job["id"] in _CANCEL_REQUESTED and job.get("status") in {"queued", "running"}:
        job["status"] = "cancelling"
    if error is not None:
        job["error"] = error
    now = int(time.time())
    completed_at = now if completed else job.get("completed_at")
    job["updated_at"] = now
    job["completed_at"] = completed_at
    with get_db() as db:
        db.execute(
            """
            UPDATE indicator_scan_jobs SET
                status=?,results_json=?,total=?,processed=?,matched=?,failed=?,error=?,
                updated_at=?,completed_at=?,evaluated=?,insufficient=?,excluded=? WHERE id=? AND username=?
            """,
            [
                job.get("status", "running"),
                json.dumps(job.get("matches", []), ensure_ascii=False),
                int(job.get("total") or 0),
                int(job.get("processed") or 0),
                int(job.get("matched") or 0),
                int(job.get("failed") or 0),
                str(job.get("error") or "")[:500],
                now,
                completed_at,
                int(job.get("evaluated") or 0),
                int(job.get("insufficient") or 0),
                int(job.get("excluded") or 0),
                job["id"],
                job["username"],
            ],
        )


def uses_amount(node: Any) -> bool:
    if isinstance(node, dict):
        if "amount" in node or node.get("price") == "amount":
            return True
        return any(uses_amount(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(uses_amount(value) for value in node)
    return False


def uses_fundamentals(node: Any) -> bool:
    if isinstance(node, dict):
        if "fund" in node:
            return True
        return any(uses_fundamentals(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(uses_fundamentals(value) for value in node)
    return False


def uses_security_name(node: Any) -> bool:
    if isinstance(node, dict):
        return "namelike" in node or any(uses_security_name(value) for value in node.values())
    if isinstance(node, (list, tuple)):
        return any(uses_security_name(value) for value in node)
    return False


def _scalar_value(node: Any, params: dict[str, Any]) -> float | None:
    if isinstance(node, (int, float)) and not isinstance(node, bool):
        return float(node)
    if isinstance(node, dict) and len(node) == 1:
        op, arg = next(iter(node.items()))
        if op == "const" and isinstance(arg, (int, float)):
            return float(arg)
        if op == "param":
            key = arg[0] if isinstance(arg, (list, tuple)) and arg else arg
            default = arg[1] if isinstance(arg, (list, tuple)) and len(arg) > 1 else None
            val = params.get(str(key), default)
            try:
                return float(val) if val is not None else None
            except (TypeError, ValueError):
                return None
    return None


def _extract_turnover_prefilter(node: Any, params: dict[str, Any]) -> tuple[float | None, float | None]:
    """Extract top-level conjunction bounds on turnover_rate for trigger_window=1 fast pre-screening."""
    if not isinstance(node, dict) or len(node) != 1:
        return None, None
    op, arg = next(iter(node.items()))
    if op == "and" and isinstance(arg, list) and len(arg) == 2:
        lo1, hi1 = _extract_turnover_prefilter(arg[0], params)
        lo2, hi2 = _extract_turnover_prefilter(arg[1], params)
        lo = max(x for x in (lo1, lo2) if x is not None) if (lo1 is not None or lo2 is not None) else None
        hi = min(x for x in (hi1, hi2) if x is not None) if (hi1 is not None or hi2 is not None) else None
        return lo, hi
    if op in {"gt", "ge", "lt", "le"} and isinstance(arg, list) and len(arg) == 2:
        left, right = arg
        if isinstance(left, dict) and "turnover_rate" in left:
            val = _scalar_value(right, params)
            if val is not None:
                return (val, None) if op in {"gt", "ge"} else (None, val)
    return None, None


def _extract_vol_ratio_prefilter(node: Any, params: dict[str, Any]) -> tuple[float | None, float | None]:
    """Extract top-level conjunction bounds on vol_ratio for trigger_window=1 fast pre-screening."""
    if not isinstance(node, dict) or len(node) != 1:
        return None, None
    op, arg = next(iter(node.items()))
    if op == "and" and isinstance(arg, list) and len(arg) == 2:
        lo1, hi1 = _extract_vol_ratio_prefilter(arg[0], params)
        lo2, hi2 = _extract_vol_ratio_prefilter(arg[1], params)
        lo = max(x for x in (lo1, lo2) if x is not None) if (lo1 is not None or lo2 is not None) else None
        hi = min(x for x in (hi1, hi2) if x is not None) if (hi1 is not None or hi2 is not None) else None
        return lo, hi
    if op in {"gt", "ge", "lt", "le"} and isinstance(arg, list) and len(arg) == 2:
        left, right = arg
        if isinstance(left, dict) and "vol_ratio" in left:
            val = _scalar_value(right, params)
            if val is not None:
                return (val, None) if op in {"gt", "ge"} else (None, val)
    return None, None


def _build_extra_filter_dsl(config: dict[str, Any]) -> dict[str, Any] | None:
    """Compile optional screener panel filters into whitelisted DSL."""
    conds: list[dict[str, Any]] = []
    mavol_win = max(2, min(120, int(config.get("mavol_window") or 5)))
    if config.get("require_vol_above_mavol"):
        conds.append({"gt": [{"vol": 0}, {"ma_vol": mavol_win}]})
    if config.get("require_above_ma20"):
        conds.append({"gt": [{"price": "close"}, {"ma": 20}]})
    if config.get("require_yang_candle"):
        # True bullish bar closing in the upper half of its daily range (filters out shooting-star / gravestone traps)
        conds.append({"gt": [{"price": "close"}, {"price": "open"}]})
        conds.append(
            {
                "ge": [
                    {"price": "close"},
                    {"mul": [0.5, {"add": [{"price": "high"}, {"price": "low"}]}]},
                ]
            }
        )
    min_tr = config.get("min_turnover_rate")
    max_tr = config.get("max_turnover_rate")
    if min_tr is not None and float(min_tr) > 0:
        conds.append({"ge": [{"turnover_rate": 0}, float(min_tr)]})
    if max_tr is not None and float(max_tr) > 0:
        conds.append({"le": [{"turnover_rate": 0}, float(max_tr)]})
    min_vr = config.get("min_vol_ratio")
    max_vr = config.get("max_vol_ratio")
    if min_vr is not None and float(min_vr) > 0:
        conds.append({"ge": [{"vol_ratio": 5}, float(min_vr)]})
    if max_vr is not None and float(max_vr) > 0:
        conds.append({"le": [{"vol_ratio": 5}, float(max_vr)]})
    min_chg = config.get("min_change_pct")
    max_chg = config.get("max_change_pct")
    if min_chg is not None and str(min_chg) != "":
        conds.append({"ge": [{"pct_change": [{"price": "close"}, 1]}, float(min_chg)]})
    if max_chg is not None and str(max_chg) != "":
        conds.append({"le": [{"pct_change": [{"price": "close"}, 1]}, float(max_chg)]})
    pzone = str(config.get("position_zone") or "any")
    if pzone == "low":
        conds.append({"le": [{"price_pos": 60}, 38]})
    elif pzone == "high":
        conds.append({"ge": [{"price_pos": 60}, 68]})
    elif pzone == "mid":
        conds.append({"and": [{"gt": [{"price_pos": 60}, 38]}, {"lt": [{"price_pos": 60}, 68]}]})
    if not conds:
        return None
    acc = conds[0]
    for nxt in conds[1:]:
        acc = {"and": [acc, nxt]}
    return acc


async def _prefetch_quote_meta_batch(tickers: list[str]) -> dict[str, dict[str, Any]]:
    """Batch-fetch Tencent quote metrics (75 tickers/request) for fast turnover/vol_ratio evaluation."""
    if not tickers:
        return {}
    try:
        from ..market.tencent_provider import _fetch_tencent_quotes, parse_tencent_quote_metrics
    except Exception:
        return {}

    out: dict[str, dict[str, Any]] = {}
    chunks = [tickers[i : i + 75] for i in range(0, len(tickers), 75)]
    sem = asyncio.Semaphore(4)

    async def fetch_chunk(chunk: list[str]) -> None:
        async with sem:
            try:
                raw = await get_manager().run_blocking("market", _fetch_tencent_quotes, chunk, 6)
            except Exception:
                return
            for tk, fields in (raw or {}).items():
                try:
                    out[tk] = parse_tencent_quote_metrics(fields)
                    if len(fields) > 1 and fields[1]:
                        out[tk]["name"] = fields[1][:80]
                except Exception:
                    continue

    await asyncio.gather(*(fetch_chunk(c) for c in chunks), return_exceptions=True)
    return out


def _accepts_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(p.kind == inspect.Parameter.VAR_KEYWORD or p.name == name for p in sig.parameters.values())


def _quadrant_and_formula_tags(
    tr: float | None,
    vr: float | None,
    pos_pct60: float | None,
    vol_above_ma5: bool,
) -> tuple[str, str]:
    """Classify (turnover_rate, volume_ratio, 60d_percentile) into 4-quadrant &口诀 labels."""
    pct = 50.0 if pos_pct60 is None else float(pos_pct60)
    zone = "low" if pct <= 38 else ("high" if pct >= 68 else "mid")
    zone_cn = "低位" if zone == "low" else ("高位" if zone == "high" else "中位")
    if tr is None or vr is None:
        return f"{zone_cn}{pct:.0f}%分位", ""

    hi_tr = tr >= 5.0
    hi_vr = vr >= 2.0
    if hi_tr and hi_vr:
        act = "主力吸筹" if zone == "low" else ("分歧出货" if zone == "high" else "放量换挡")
    elif hi_tr and not hi_vr:
        act = "低调洗盘" if zone == "low" else ("对倒诱多" if zone == "high" else "量比滞后")
    elif not hi_tr and hi_vr:
        act = "资金试盘" if zone == "low" else ("承接不足" if zone == "high" else "脉冲试盘")
    else:
        act = "缩量筑底" if zone == "low" else ("主力控盘" if zone == "high" else "缩量休整")
    quad_tag = f"{zone_cn}·{act}"

    fml_tag = ""
    if vol_above_ma5 and tr > 6.0 and 2.8 <= vr <= 3.8:
        fml_tag = "严选启动"
    elif tr > 10.0 and vr > 5.0:
        fml_tag = "高位离场预警" if zone == "high" else "巨量吸筹"
    elif 5.0 <= tr <= 10.0 and 3.0 <= vr <= 5.0:
        fml_tag = "行情加速"
    elif tr > 5.0 and 2.0 <= vr <= 3.0:
        fml_tag = "启动信号"
    elif tr > 5.0 and vr < 2.0:
        fml_tag = "虚涨诱多"
    return quad_tag, fml_tag


def _coerce_param_values(indicator: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    params = indicator.get("params") or {}
    for item in params.get("items", []) if isinstance(params, dict) else []:
        if isinstance(item, dict) and item.get("key"):
            values[str(item["key"])] = item.get("value")
    values.update(override or {})
    return values


def _ownership_dividend_filters(config: dict[str, Any]) -> tuple[str, float]:
    return str(config.get("ownership_filter") or "any"), float(config.get("min_dividend_yield") or 0)


def _passes_ownership_dividends(observation: dict, ownership_filter: str, min_yield: float) -> bool:
    if ownership_filter != "any":
        tier = observation.get("ownership_tier")
        if not tier or tier == "unverified":
            raise MissingData("缺少股权披露，无法核对实控人属性")
        if not matches_ownership_scope(tier, ownership_filter):
            return False
    if min_yield > 0:
        dividend_yield = observation.get("dividend_yield_ttm")
        if dividend_yield is None or not math.isfinite(dividend_yield):
            raise MissingData("缺少现金分红或报价，无法计算股息率")
        return dividend_yield >= min_yield
    return True


def _add_ownership_dividends(match: dict[str, Any], observation: dict) -> None:
    label = observation.get("ownership_label")
    dividend_yield = observation.get("dividend_yield_ttm")
    years = observation.get("consecutive_dividend_years")
    match.update(
        ownership_tier=observation.get("ownership_tier"),
        ownership_label=label,
        actual_controller=observation.get("actual_controller"),
        ownership_report_date=observation.get("report_date"),
        ownership_source_url=observation.get("source_url"),
        ownership_stale=observation.get("ownership_stale"),
        dividend_yield_ttm=dividend_yield,
        consecutive_dividend_years=years,
        dividend_window=observation.get("dividend_window"),
        dividend_status=observation.get("dividend_status"),
        dividend_ex_date=observation.get("dividend_ex_date"),
        dividend_source_url=observation.get("dividend_source_url"),
        quote_data_as_of=observation.get("quote_data_as_of"),
        quote_source_url=observation.get("quote_source_url"),
        quote_status=observation.get("quote_status"),
    )
    parts = [match["reason"]]
    if label:
        parts.append(f"{label}（披露缓存）" if match["ownership_stale"] else label)
    if dividend_yield is not None:
        parts.append(f"股息率 {dividend_yield:.2f}%")
    if years is not None:
        parts.append(f"连续分红 {years}年")
    match["reason"] = " · ".join(parts)


def _sort_matches(matches: list[dict[str, Any]], config: dict[str, Any], signal: bool) -> None:
    ownership_filter, min_yield = _ownership_dividend_filters(config)
    if signal and (ownership_filter != "any" or min_yield > 0):
        matches.sort(
            key=lambda row: (
                row.get("days_ago", math.inf),
                -(row.get("dividend_yield_ttm") or 0),
                -(row.get("turnover") or 0),
            )
        )
        return
    sort_key = config.get("sort") or ("recent_signal" if signal else "latest_value")
    direction = config.get("direction", "desc")
    matches.sort(
        key=lambda row: (
            float(row.get("value") if row.get("value") is not None else -math.inf)
            if sort_key == "latest_value"
            else -float(row.get("days_ago", math.inf)),
            float(row.get("turnover") or 0),
        ),
        reverse=direction != "asc",
    )


def _evaluate_indicator_group(group, df, fund, extra_dsl, params):
    """Conjoin signals on the same bar and use the first plot to rank a plot-only scan."""
    signal = None
    plots = []
    values = {}
    for indicator, arguments in group:
        result = evaluate(indicator["dsl"], df, fund, arguments)
        if result.empty or result.iloc[-1:].isna().any():
            raise MissingData("指标预热或输入资料不足")
        if is_signal(result):
            signal = result if signal is None else signal & result
        else:
            value = float(result.iloc[-1])
            if not math.isfinite(value):
                raise MissingData("指标结果不可用")
            values[indicator["id"]] = value
            plots.append(result)
    if extra_dsl is not None:
        filters = evaluate(extra_dsl, df, fund, params)
        if signal is not None:
            signal = signal & filters
        elif filters.empty or not bool(filters.fillna(False).iloc[-1]):
            return None, values
    return (signal if signal is not None else plots[0]), values


def _price_observation(df) -> dict[str, Any]:
    provenance = df.attrs.get("price_observation") or {}
    close = float(df["close"].iloc[-1])
    timestamp = int(df["t"].iloc[-1])
    return {
        "price": close if math.isfinite(close) else None,
        "data_as_of": datetime.fromtimestamp(timestamp, MARKET_TZ).date().isoformat()
        if timestamp > 0
        else None,
        "source": provenance.get("source", "unknown"),
        "source_url": provenance.get("source_url"),
        "adjustment": provenance.get("adjustment", "unknown"),
        "stale": provenance.get("stale"),
    }


async def _run_job(
    job: dict[str, Any],
    indicator: dict[str, Any],
    build_df: Callable[..., Awaitable[tuple[Any, dict[str, Any]]]],
    additional_indicators: tuple[dict[str, Any], ...] = (),
) -> None:
    config = job["config"]
    try:
        if job["id"] in _CANCEL_REQUESTED:
            _persist_job(job, status="cancelled", error="用户已取消扫描", completed=True)
            return
        loop_id = id(asyncio.get_running_loop())
        gate = _GATES.setdefault(loop_id, asyncio.Semaphore(1))
        async with gate:
            if job["id"] in _CANCEL_REQUESTED:
                _persist_job(job, status="cancelled", error="用户已取消扫描", completed=True)
                return
            job["status"] = "running"
            rows = await _scan_rows(config)
            job["total"] = len(rows)
            if job["id"] in _CANCEL_REQUESTED:
                _persist_job(job, status="cancelled", error="用户已取消扫描", completed=True)
                return
            _persist_job(job, status="running")
            if not rows:
                raise RuntimeError("股票池为空，请检查市场、板块或自选配置")

            queue: asyncio.Queue = asyncio.Queue()
            signal_kind = any(item.get("kind") == "signal" for item in (indicator, *additional_indicators))
            params = _coerce_param_values(indicator, config.get("params") or {})
            group = [
                (indicator, params),
                *((item, _coerce_param_values(item, {})) for item in additional_indicators),
            ]
            extra_dsl = _build_extra_filter_dsl(config)
            ownership_filter, min_yield = _ownership_dividend_filters(config)
            has_dividend_filters = ownership_filter != "any" or min_yield > 0
            effective_dsl = (
                {"and": [indicator.get("dsl"), extra_dsl]}
                if (signal_kind and extra_dsl is not None)
                else indicator.get("dsl")
            )
            all_formulas = [effective_dsl, *(item["dsl"] for item in additional_indicators)]
            needs_fund = uses_fundamentals(all_formulas)
            needs_name = uses_security_name(all_formulas)
            min_fcap = config.get("min_float_mcap")
            max_fcap = config.get("max_float_mcap")
            needs_fcap = (min_fcap is not None and float(min_fcap) > 0) or (
                max_fcap is not None and float(max_fcap) > 0
            )
            min_chg_cfg = config.get("min_change_pct")
            max_chg_cfg = config.get("max_change_pct")
            needs_tr = uses_turnover_rate(all_formulas) or (
                extra_dsl is not None and uses_turnover_rate(extra_dsl)
            )
            needs_vr = uses_vol_ratio(all_formulas) or (extra_dsl is not None and uses_vol_ratio(extra_dsl))
            trigger_window = int(config.get("trigger_window") or 5)
            period_cfg = config.get("period", "1d")
            min_turnover = float(config.get("min_turnover") or 0)
            fundamental_only = (
                has_dividend_filters
                and signal_kind
                and not additional_indicators
                and extra_dsl is None
                and not needs_fcap
                and not min_turnover
                and indicator.get("source") == "builtin"
                and indicator.get("name") == FREE_SCAN_INDICATOR_NAME
                and indicator.get("dsl") == FREE_SCAN_INDICATOR_DSL
            )
            amount_requirement = "all" if uses_amount(all_formulas) else bool(min_turnover)
            max_keep = max(int(config.get("max_results") or 100) * 4, 400)
            progress_lock = asyncio.Lock()
            supports_quote_kwarg = _accepts_kwarg(build_df, "include_quote_meta")

            prefetched_quotes: dict[str, dict[str, Any]] = {}
            is_candidate_pool = bool(config.get("tickers") and config.get("scope") != "watchlist")
            exclude_candidate_st = is_candidate_pool and config.get("exclude_st", True)
            if (
                needs_tr or needs_vr or needs_fcap or min_chg_cfg is not None or max_chg_cfg is not None
            ) and supports_quote_kwarg:
                prefetched_quotes = await _prefetch_quote_meta_batch([r["ticker"] for r in rows])
            elif exclude_candidate_st or needs_name:
                prefetched_quotes = await _prefetch_quote_meta_batch(
                    [row["ticker"] for row in rows if row["name"] == row["ticker"]]
                )

            tr_lo_bound, tr_hi_bound = (None, None)
            vr_lo_bound, vr_hi_bound = (None, None)
            if not additional_indicators and trigger_window == 1 and period_cfg == "1d" and prefetched_quotes:
                src_for_bounds = effective_dsl if signal_kind else extra_dsl
                if src_for_bounds is not None:
                    tr_lo_bound, tr_hi_bound = _extract_turnover_prefilter(src_for_bounds, params)
                    vr_lo_bound, vr_hi_bound = _extract_vol_ratio_prefilter(src_for_bounds, params)

            has_fast_bounds = any(
                b is not None
                for b in (
                    tr_lo_bound,
                    tr_hi_bound,
                    vr_lo_bound,
                    vr_hi_bound,
                    min_fcap,
                    max_fcap,
                    min_chg_cfg,
                    max_chg_cfg,
                )
            )
            worker_count = 8 if has_fast_bounds else _MAX_SCAN_WORKERS

            async def record_match(match: dict[str, Any], observation: dict) -> None:
                if has_dividend_filters:
                    _add_ownership_dividends(match, observation)
                async with progress_lock:
                    job["matches"].append(match)
                    job["matched"] += 1
                    _sort_matches(job["matches"], config, signal_kind)
                    if len(job["matches"]) > max_keep:
                        del job["matches"][max_keep:]

            async def worker(observations: dict[str, dict]) -> None:
                while True:
                    if job["id"] in _CANCEL_REQUESTED:
                        return
                    try:
                        row = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        observation = observations.get(row["ticker"], {})
                        if not _passes_ownership_dividends(observation, ownership_filter, min_yield):
                            job["excluded"] = job.get("excluded", 0) + 1
                            continue
                        q_snap = prefetched_quotes.get(row["ticker"])
                        if row["name"] == row["ticker"]:
                            row["name"] = (q_snap or {}).get("name") or observation.get("name") or row["name"]
                        if exclude_candidate_st:
                            if row["name"] == row["ticker"]:
                                raise MissingData("缺少证券名称，无法核对 ST 状态")
                            if _is_st_name(row["name"]):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                        if fundamental_only:
                            job["evaluated"] = job.get("evaluated", 0) + 1
                            await record_match(
                                {
                                    **row,
                                    "fundamental_only": True,
                                    "price": observation.get("price"),
                                    "data_as_of": observation.get("quote_data_as_of"),
                                    "source_url": observation.get("quote_source_url"),
                                    "stale": observation.get("quote_stale"),
                                    "reason": "符合筛选",
                                },
                                observation,
                            )
                            continue
                        if q_snap is not None:
                            live_fcap = q_snap.get("float_market_cap")
                            if (
                                min_fcap is not None
                                and float(min_fcap) > 0
                                and live_fcap is not None
                                and float(live_fcap) < float(min_fcap)
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                max_fcap is not None
                                and float(max_fcap) > 0
                                and live_fcap is not None
                                and float(live_fcap) > float(max_fcap)
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                        if q_snap is not None and trigger_window == 1 and period_cfg == "1d":
                            live_tr = q_snap.get("turnover_rate")
                            live_vr = q_snap.get("volume_ratio")
                            live_amt = q_snap.get("turnover")
                            live_chg = q_snap.get("change_pct")
                            if (
                                min_turnover
                                and live_amt is not None
                                and float(live_amt) > 0
                                and float(live_amt) < min_turnover * 0.85
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                tr_lo_bound is not None
                                and live_tr is not None
                                and float(live_tr) < tr_lo_bound * 0.88
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                tr_hi_bound is not None
                                and live_tr is not None
                                and float(live_tr) > tr_hi_bound * 1.12
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                vr_lo_bound is not None
                                and live_vr is not None
                                and float(live_vr) < vr_lo_bound * 0.78
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                vr_hi_bound is not None
                                and live_vr is not None
                                and float(live_vr) > vr_hi_bound * 1.25
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                min_chg_cfg is not None
                                and live_chg is not None
                                and float(live_chg) < float(min_chg_cfg) - 1.2
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                max_chg_cfg is not None
                                and live_chg is not None
                                and float(live_chg) > float(max_chg_cfg) + 1.2
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue

                        extra_kwargs: dict[str, Any] = {}
                        if amount_requirement:
                            extra_kwargs["require_amount"] = amount_requirement
                        if (
                            (needs_tr or needs_fcap)
                            and supports_quote_kwarg
                            and not (q_snap and q_snap.get("float_shares"))
                        ):
                            extra_kwargs["include_quote_meta"] = True

                        # Charts and scans share adjustment, cache and failover contracts.
                        df, fund = await asyncio.wait_for(
                            build_df(
                                row["ticker"],
                                period_cfg,
                                int(config.get("lookback") or 120),
                                include_fundamentals=needs_fund,
                                **extra_kwargs,
                            ),
                            timeout=24,
                        )
                        if df is None or len(df) == 0:
                            raise RuntimeError("no kline")
                        fund = dict(fund or {})
                        fund.setdefault("ticker", row["ticker"])
                        if row["name"] and row["name"] != row["ticker"]:
                            fund.setdefault("name", row["name"])
                        if q_snap:
                            if q_snap.get("float_shares") and not fund.get("float_shares"):
                                fund["float_shares"] = q_snap["float_shares"]
                            if q_snap.get("float_market_cap") and not fund.get("float_market_cap"):
                                fund["float_market_cap"] = q_snap["float_market_cap"]
                            if q_snap.get("turnover_rate") is not None and "live_turnover_rate" not in fund:
                                fund["live_turnover_rate"] = q_snap["turnover_rate"]
                            if q_snap.get("volume_ratio") is not None and "live_volume_ratio" not in fund:
                                fund["live_volume_ratio"] = q_snap["volume_ratio"]
                            if period_cfg == "1d" and (
                                fund.get("live_turnover_rate") is not None
                                or fund.get("live_volume_ratio") is not None
                            ):
                                fund["apply_live_last_bar"] = True

                        if needs_fcap:
                            fcap_val = fund.get("float_market_cap")
                            if fcap_val is None and fund.get("float_shares") and len(df):
                                fcap_val = float(fund["float_shares"]) * float(df["close"].iloc[-1]) / 1e8
                            if fcap_val is None or not math.isfinite(float(fcap_val)):
                                raise MissingData("缺少流通市值数据")
                            if (
                                min_fcap is not None
                                and float(min_fcap) > 0
                                and float(fcap_val) < float(min_fcap)
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                            if (
                                max_fcap is not None
                                and float(max_fcap) > 0
                                and float(fcap_val) > float(max_fcap)
                            ):
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue

                        turnover = float(df["amount"].iloc[-1]) if "amount" in df.columns else float("nan")
                        if not math.isfinite(turnover) and q_snap and q_snap.get("turnover"):
                            turnover = float(q_snap["turnover"])
                        if min_turnover and not math.isfinite(turnover):
                            raise MissingData("缺少成交额，无法执行成交额门槛")
                        if min_turnover and turnover < min_turnover:
                            job["excluded"] = job.get("excluded", 0) + 1
                            continue
                        values = {}
                        if additional_indicators:
                            result, values = _evaluate_indicator_group(group, df, fund, extra_dsl, params)
                            if result is None:
                                job["excluded"] = job.get("excluded", 0) + 1
                                continue
                        else:
                            result = evaluate(effective_dsl, df, fund, params)
                            if not signal_kind and extra_dsl is not None:
                                extra_res = evaluate(extra_dsl, df, fund, params)
                                if extra_res.empty or not bool(extra_res.fillna(False).iloc[-1]):
                                    job["excluded"] = job.get("excluded", 0) + 1
                                    continue
                        if is_signal(result) and len(df) >= 30 and uses_barslast(all_formulas):
                            result = result.fillna(False)
                        if result.empty or result.iloc[-1:].isna().any():
                            raise MissingData("指标预热或输入资料不足")
                        job["evaluated"] = job.get("evaluated", 0) + 1
                        match = None
                        if is_signal(result):
                            window = (
                                result.iloc[-trigger_window:] if len(result) >= trigger_window else result
                            )
                            if bool(window.fillna(False).any()):
                                indexes = [
                                    idx for idx in range(len(result)) if bool(result.fillna(False).iloc[idx])
                                ]
                                idx = indexes[-1]
                                days_ago = max(0, len(df) - 1 - idx)
                                bar_vol = float(df["volume"].iloc[idx])
                                mav5_slice = df["volume"].iloc[max(0, idx - 4) : idx + 1].astype(float)
                                mav5_at = float(mav5_slice.mean()) if len(mav5_slice) else 0.0
                                vol_above_ma5 = mav5_at > 0 and bar_vol > mav5_at
                                look60_lo = float(
                                    df["low"].iloc[max(0, idx - 59) : idx + 1].astype(float).min()
                                )
                                look60_hi = float(
                                    df["high"].iloc[max(0, idx - 59) : idx + 1].astype(float).max()
                                )
                                bar_close = float(df["close"].iloc[idx])
                                pos_pct60 = (
                                    round((bar_close - look60_lo) / (look60_hi - look60_lo) * 100.0, 1)
                                    if look60_hi > look60_lo
                                    else 50.0
                                )
                                fs_val = fund.get("float_shares")
                                tr_at = None
                                if days_ago == 0 and fund.get("live_turnover_rate") is not None:
                                    tr_at = round(float(fund["live_turnover_rate"]), 2)
                                elif fs_val and float(fs_val) > 0:
                                    tr_at = round(bar_vol / float(fs_val) * 100.0, 2)
                                vr_at = None
                                if days_ago == 0 and fund.get("live_volume_ratio") is not None:
                                    vr_at = round(float(fund["live_volume_ratio"]), 2)
                                elif idx >= 1:
                                    prior_slice = df["volume"].iloc[max(0, idx - 5) : idx].astype(float)
                                    p_mean = float(prior_slice.mean()) if len(prior_slice) else 0.0
                                    if p_mean > 0:
                                        vr_at = round(bar_vol / p_mean, 2)
                                quad_tag, fml_tag = _quadrant_and_formula_tags(
                                    tr_at, vr_at, pos_pct60, vol_above_ma5
                                )
                                metric_bits = []
                                if tr_at is not None:
                                    metric_bits.append(f"换手 {tr_at:.2f}%")
                                if vr_at is not None:
                                    metric_bits.append(f"量比 {vr_at:.2f}")
                                if vol_above_ma5:
                                    metric_bits.append("量上5日线")
                                if quad_tag:
                                    metric_bits.append(quad_tag)
                                if fml_tag:
                                    metric_bits.append(fml_tag)
                                trig_txt = "最新触发" if days_ago == 0 else f"{days_ago} 根 K 线前触发"
                                base_label = indicator.get("name", "指标")
                                if base_label.startswith("量价换手自由筛选"):
                                    base_label = fml_tag or "量价换手命中"
                                reason_txt = f"{base_label}：{trig_txt}" + (
                                    f" · {' · '.join(metric_bits)}" if metric_bits else ""
                                )
                                fcap_at = fund.get("float_market_cap")
                                if fcap_at is None and fs_val and float(fs_val) > 0:
                                    fcap_at = round(float(fs_val) * float(df["close"].iloc[-1]) / 1e8, 1)
                                elif fcap_at is not None:
                                    fcap_at = round(float(fcap_at), 1)
                                match = {
                                    **row,
                                    "triggered_at": int(df["t"].iloc[idx]),
                                    "turnover": turnover if math.isfinite(turnover) else None,
                                    "turnover_rate": tr_at,
                                    "volume_ratio": vr_at,
                                    "float_market_cap": fcap_at,
                                    "vol_above_ma5": vol_above_ma5,
                                    "pos_pct60": pos_pct60,
                                    "quadrant_tag": quad_tag,
                                    "formula_tag": fml_tag,
                                    "days_ago": days_ago,
                                    "reason": reason_txt,
                                }
                        else:
                            clean = result.dropna()
                            if len(clean):
                                value = float(clean.iloc[-1])
                                match = {
                                    **row,
                                    "triggered_at": int(df["t"].iloc[-1]),
                                    "turnover": turnover if math.isfinite(turnover) else None,
                                    "value": value,
                                    "reason": f"{indicator.get('name', '指标')} 最新值 {value:.4g}",
                                }
                        if match:
                            match.update(_price_observation(df))
                            if values:
                                match["indicator_values"] = values
                            await record_match(match, observation)
                    except asyncio.CancelledError:
                        raise
                    except MissingData:
                        job["insufficient"] = job.get("insufficient", 0) + 1
                    except (TimeoutError, DSLError, RuntimeError):
                        job["failed"] += 1
                    except Exception as exc:
                        job["failed"] += 1
                        log.debug("scan failed for %s: %s", row.get("ticker"), exc)
                    finally:
                        job["processed"] += 1
                        queue.task_done()
                        if job["processed"] % 10 == 0 or job["processed"] == job["total"]:
                            _persist_job(job)

            async def run_workers(_lease):
                # Refresh disclosures in bounded batches so a large pool can report progress and stop.
                batch_size = _DIVIDEND_BATCH_SIZE if has_dividend_filters else len(rows)
                for offset in range(0, len(rows), batch_size):
                    if job["id"] in _CANCEL_REQUESTED:
                        return
                    batch_rows = rows[offset : offset + batch_size]
                    observations = (
                        await enrich_ownership_and_dividends(
                            [row["ticker"] for row in batch_rows], ownership_scope=ownership_filter
                        )
                        if has_dividend_filters
                        else {}
                    )
                    for row in batch_rows:
                        queue.put_nowait(row)
                    workers = [
                        asyncio.create_task(worker(observations))
                        for _ in range(min(worker_count, len(batch_rows)))
                    ]
                    for outcome in await asyncio.gather(*workers, return_exceptions=True):
                        if isinstance(outcome, BaseException):
                            raise outcome

            batch = get_manager().start("request", run_workers)
            await batch.wait_result()
            _sort_matches(job["matches"], config, signal_kind)
            job["matches"] = job["matches"][: int(config.get("max_results") or 100)]
            if job["id"] in _CANCEL_REQUESTED:
                _persist_job(job, status="cancelled", error="用户已取消扫描，已有结果已保存", completed=True)
                return
            incomplete = int(job.get("failed") or 0) + int(job.get("insufficient") or 0)
            status = "completed"
            message = ""
            if incomplete:
                status = "partial" if job.get("evaluated") or job.get("excluded") else "failed"
                message = "部分股票缺少资料或读取失败，请按实际覆盖范围解读结果"
            _persist_job(job, status=status, error=message, completed=True)
    except asyncio.CancelledError:
        _persist_job(job, status="cancelled", error="用户已取消扫描", completed=True)
        # Only cancel_job's cooperative flag is an authorized normal stop. An
        # unknown owner cancellation remains blocked in the lifecycle manager.
        raise
    except Exception as exc:
        log.exception("indicator scan job %s failed", job.get("id"))
        _persist_job(job, status="failed", error=str(exc), completed=True)
        try:
            record_diagnostic(
                username=str(job.get("username") or ""),
                kind="server_scan_job_failed",
                severity="error",
                component="indicator_scanner",
                page="/api/indicators/scan-jobs",
                message=f"{type(exc).__name__}: {exc}",
                context={"route": "/api/indicators/scan-jobs", "repair_scope": "indicators"},
            )
        except Exception:
            log.warning("could not record scan job diagnostic", exc_info=True)
    finally:
        _CANCEL_REQUESTED.discard(job["id"])


def start_job(
    job: dict[str, Any],
    indicator: dict[str, Any],
    build_df: Callable[..., Awaitable[tuple[Any, dict[str, Any]]]],
    additional_indicators: tuple[dict[str, Any], ...] = (),
) -> None:
    async def execute(_lease):
        await _run_job(job, indicator, build_df, additional_indicators)

    def persist_terminal(_result):
        stored = get_job(job["id"], job["username"])
        if not stored or stored["status"] not in {"completed", "partial", "failed", "cancelled"}:
            raise RuntimeError("scan_terminal_state_missing")

    try:
        handle = get_manager().start("scan", execute, persist=persist_terminal, independent=True)
    except LifecycleError:
        _persist_job(job, status="failed", error="扫描暂时无法启动", completed=True)
        raise
    _TASKS[job["id"]] = handle

    def completed(done):
        if _TASKS.get(job["id"]) is done:
            _TASKS.pop(job["id"], None)

    handle.add_done_callback(completed)


def start_scan(
    username: str,
    indicators: list[dict[str, Any]],
    config: dict[str, Any],
    build_df: Callable[..., Awaitable[tuple[Any, dict[str, Any]]]],
) -> dict[str, Any]:
    indicator, *additional = indicators
    job_indicator = {**indicator, "name": " / ".join(item.get("name", "") for item in indicators)}
    job = create_job(username, job_indicator, config)
    if additional:
        start_job(job, indicator, build_df, tuple(additional))
    else:
        start_job(job, indicator, build_df)
    return job


def cancel_job(job_id: str, username: str) -> bool:
    job = get_job(job_id, username)
    if not job:
        return False
    if job.get("status") not in {"queued", "running", "cancelling"}:
        return True
    task = _TASKS.get(job_id)
    if task and not task.done():
        _persist_job(job, status="cancelling", error="正在停止扫描，等待当前读取完成")
        _CANCEL_REQUESTED.add(job_id)
    elif job.get("status") in {"queued", "running", "cancelling"}:
        _persist_job(job, status="cancelled", error="用户已取消扫描", completed=True)
    return True


def delete_job(job_id: str, username: str) -> bool:
    if get_job(job_id, username) is None:
        return False
    cancel_job(job_id, username)
    handle = _TASKS.get(job_id)
    if handle is not None and not handle.done():
        from fastapi import HTTPException

        raise HTTPException(409, "扫描尚未确认停止，请等待结束后再删除")
    with get_db() as db:
        cur = db.execute(
            "DELETE FROM indicator_scan_jobs WHERE id=? AND username=?",
            [job_id, username],
        )
    return bool(cur.rowcount)
