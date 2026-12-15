"""Daily Post-Close Dragon-Tiger List (盘后龙虎榜) — A-Share SSE/SZSE/BSE & Futures Member Positioning.

Aggregates public post-close exchange disclosures into executive daily summaries, institutional vs.
hot-money seat classification, Lhasa retail-concentration risk alerts, and multi-exchange futures
member holding rankings. Never fabricates missing data.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
import sqlite3
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import config, czce_futures, database, exchange_futures, futures, futures_workspace, public_network
from .auth import require_auth
from .database import check_rate_limit, get_db

SHANGHAI = ZoneInfo("Asia/Shanghai")
router = APIRouter(prefix="/api/lhb", tags=["dragon_tiger"])

EM_DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_SOURCE_URL = "https://data.eastmoney.com/stock/tradedetail.html"
EM_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://data.eastmoney.com/stock/tradedetail.html",
    "Accept": "application/json, text/plain, */*",
}

_ASHARE_CACHE: dict[str, tuple[float, dict]] = {}
_SEAT_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_FUTURES_LHB_CACHE: dict[str, tuple[float, dict]] = {}
CACHE_TTL = 300.0
FUTURES_LHB_SWR_TTL = 172800.0
EXCHANGE_RAW_TTL = 3600.0
_EXCHANGE_RAW_CACHE: dict[tuple[str, str], tuple[float, bytes, bytes]] = {}
_MISSING_EXCHANGE_DAY_CACHE: dict[tuple[str, str], float] = {}
_ACTIVE_DB_SCOPE: tuple[str, str] | None = None
_FUTURES_LHB_LOCK = asyncio.Lock()
_FUTURES_LHB_BG_TASK: asyncio.Task | None = None
_ASHARE_BG_TASK: asyncio.Task | None = None
_log = logging.getLogger(__name__)


def _ensure_cache_scope() -> tuple[str, str]:
    global _ACTIVE_DB_SCOPE, _FUTURES_LHB_BG_TASK, _ASHARE_BG_TASK, _FUTURES_LHB_LOCK
    scope = (str(database.DB_PATH), str(getattr(config, "DB_PATH", config.DATA_DIR)))
    if scope != _ACTIVE_DB_SCOPE:
        if _ACTIVE_DB_SCOPE is not None:
            _FUTURES_LHB_LOCK = asyncio.Lock()
        _ACTIVE_DB_SCOPE = scope
        for cache in (
            _FUTURES_LHB_CACHE,
            _ASHARE_CACHE,
            _SEAT_CACHE,
            _EXCHANGE_RAW_CACHE,
            _MISSING_EXCHANGE_DAY_CACHE,
        ):
            cache.clear()
        _FUTURES_LHB_BG_TASK = None
        _ASHARE_BG_TASK = None
    return scope


def init_dragon_tiger_db() -> None:
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS lhb_cache_snapshots (
                cache_key TEXT PRIMARY KEY,
                data_as_of TEXT NOT NULL DEFAULT '',
                updated_epoch REAL NOT NULL,
                payload_json TEXT NOT NULL
            )
        """)


def _read_snapshot(cache_key: str) -> tuple[float, dict] | None:
    try:
        init_dragon_tiger_db()
        with get_db() as conn:
            row = conn.execute(
                "SELECT updated_epoch, payload_json FROM lhb_cache_snapshots WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if row:
            payload = json.loads(row["payload_json"])
            if isinstance(payload, dict) and payload.get("items"):
                age = max(0.0, time.time() - row["updated_epoch"])
                return time.monotonic() - age, payload
    except (sqlite3.Error, ValueError):
        _log.debug("Could not read LHB snapshot %s", cache_key, exc_info=True)
    return None


def _write_snapshot(cache_key: str, data_as_of: str, payload: dict) -> None:
    try:
        init_dragon_tiger_db()
        with get_db() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO lhb_cache_snapshots VALUES (?, ?, ?, ?)",
                (cache_key, data_as_of, time.time(), json.dumps(payload, ensure_ascii=False)),
            )
    except sqlite3.Error:
        _log.debug("Could not write LHB snapshot %s", cache_key, exc_info=True)


# Well-known hot-money / retail / quant seat pattern dictionary (public market common knowledge)
_FAMOUS_HOT_MONEY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("拉萨", "散户/T0集中营"),
    ("萨迦", "散户/T0集中营"),
    ("山南", "散户/T0集中营"),
    ("宁波桑田路", "一线游资·桑田路"),
    ("上海溧阳路", "一线游资·溧阳路"),
    ("上海江苏路", "老牌游资·章盟主常用"),
    ("杭州上塘路", "短线游资·上塘路"),
    ("西安朱雀大街", "主线游资·方新侠常用"),
    ("福州六一中路", "接力游资·六一中路"),
    ("宁波和源路", "实力游资·和源路"),
    ("上海宛平南路", "活跃游资席位"),
    ("深圳益田路", "深圳游资席位"),
    ("南京太平南路", "作手新一常用"),
    ("湖州劳动路", "活跃游资席位"),
    ("无锡清扬路", "量化/短线活跃席位"),
    ("上海分公司", "机构/量化高频分部"),
    ("中金公司上海", "外资/量化席位"),
    ("瑞银证券上海花园石桥路", "QFII外资席位"),
    ("高盛", "QFII外资席位"),
    ("摩根大通", "QFII外资席位"),
)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _fmt_yi_wan(val: float | None, *, signed: bool = True) -> str:
    if val is None:
        return "—"
    sign = "+" if (signed and val > 0) else ""
    abs_v = abs(val)
    if abs_v >= 1e8:
        return f"{sign}{val / 1e8:.2f}亿"
    if abs_v >= 1e4:
        return f"{sign}{val / 1e4:.0f}万"
    return f"{sign}{val:.0f}元"


def _board_of(code6: str) -> tuple[str, str]:
    if code6.startswith("688") or code6.startswith("689"):
        return "star", "科创板"
    if code6.startswith(("300", "301")):
        return "gem", "创业板"
    if code6.startswith(("8", "4", "920")):
        return "bse", "北交所"
    return "main", "沪深主板"


def classify_seat_tag(dept_name: str) -> dict[str, str]:
    name = str(dept_name or "").strip()
    if "机构专用" in name:
        return {"tag": "机构专用", "tone": "inst"}
    if "沪股通" in name or "深股通" in name:
        return {"tag": "北向资金", "tone": "north"}
    for kw, label in _FAMOUS_HOT_MONEY_PATTERNS:
        if kw in name:
            tone = "retail" if "散户" in label else ("quant" if "量化" in label or "QFII" in label else "hot")
            return {"tag": label, "tone": tone}
    return {"tag": "券商营业部", "tone": "broker"}


async def _em_query(client, params: dict[str, str]) -> list[dict]:
    resp = await client.get(EM_DATACENTER_URL, params=params, headers=EM_HEADERS)
    if resp.status_code != 200:
        return []
    payload = resp.json()
    if not isinstance(payload, dict):
        return []
    result = payload.get("result")
    if not isinstance(result, dict):
        return []
    rows = result.get("data")
    return rows if isinstance(rows, list) else []


def synthesize_ashare_lhb(
    trade_date: str, raw_rows: list[dict], org_rows: list[dict], recent_dates: list[str]
) -> dict:
    """Aggregate raw Eastmoney Dragon-Tiger disclosures into a deduplicated, insightful daily report."""
    org_by_code: dict[str, dict[str, float]] = {}
    for orow in org_rows:
        code = str(orow.get("SECURITY_CODE") or "").strip()
        if not code:
            continue
        slot = org_by_code.setdefault(
            code, {"buy_times": 0.0, "sell_times": 0.0, "buy_amt": 0.0, "sell_amt": 0.0, "net_amt": 0.0}
        )
        slot["buy_times"] += _num(orow.get("BUY_TIMES")) or 0.0
        slot["sell_times"] += _num(orow.get("SELL_TIMES")) or 0.0
        slot["buy_amt"] += _num(orow.get("BUY_AMT")) or 0.0
        slot["sell_amt"] += _num(orow.get("SELL_AMT")) or 0.0
        slot["net_amt"] += _num(orow.get("NET_BUY_AMT")) or 0.0

    by_code: dict[str, dict[str, Any]] = {}
    reason_counts: dict[str, int] = {}

    for row in raw_rows:
        code = str(row.get("SECURITY_CODE") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            continue
        row_day = str(row.get("TRADE_DATE") or "")[:10]
        if trade_date and row_day and row_day != trade_date:
            continue
        explanation = str(row.get("EXPLANATION") or "").strip()
        if explanation:
            short_reason = re.sub(r"的前\d+只.*$", "", explanation)[:24]
            reason_counts[short_reason] = reason_counts.get(short_reason, 0) + 1

        buy_amt = _num(row.get("BILLBOARD_BUY_AMT")) or 0.0
        sell_amt = _num(row.get("BILLBOARD_SELL_AMT")) or 0.0
        net_amt = _num(row.get("BILLBOARD_NET_AMT"))
        if net_amt is None:
            net_amt = buy_amt - sell_amt
        deal_amt = _num(row.get("BILLBOARD_DEAL_AMT")) or (buy_amt + sell_amt)
        board_key, board_label = _board_of(code)
        org_info = org_by_code.get(code)

        existing = by_code.get(code)
        if existing is None or deal_amt > existing["deal_amt"]:
            reasons = list(existing["reasons"]) if existing else []
            if explanation and explanation not in reasons:
                reasons.append(explanation)
            by_code[code] = {
                "ticker": code,
                "secucode": str(row.get("SECUCODE") or code),
                "name": str(row.get("SECURITY_NAME_ABBR") or code).strip(),
                "board": board_key,
                "board_label": board_label,
                "close": _num(row.get("CLOSE_PRICE")),
                "change_pct": round(_num(row.get("CHANGE_RATE")) or 0.0, 2),
                "turnover_pct": round(_num(row.get("TURNOVERRATE")) or 0.0, 2),
                "free_cap_cny": _num(row.get("FREE_MARKET_CAP")),
                "buy_amt": round(buy_amt, 2),
                "sell_amt": round(sell_amt, 2),
                "net_amt": round(net_amt, 2),
                "deal_amt": round(deal_amt, 2),
                "deal_ratio_pct": round(_num(row.get("DEAL_AMOUNT_RATIO")) or 0.0, 2),
                "explain_tag": str(row.get("EXPLAIN") or "").strip(),
                "reasons": reasons,
                "inst_buy_times": int(org_info["buy_times"]) if org_info else 0,
                "inst_sell_times": int(org_info["sell_times"]) if org_info else 0,
                "inst_net_amt": round(org_info["net_amt"], 2) if org_info else 0.0,
            }
        elif explanation and explanation not in existing["reasons"]:
            existing["reasons"].append(explanation)

    items = sorted(by_code.values(), key=lambda x: x["net_amt"], reverse=True)
    total_stocks = len(items)
    total_deal = sum(x["deal_amt"] for x in items)
    total_net = sum(x["net_amt"] for x in items)
    inst_net_total = sum(x["inst_net_amt"] for x in items)
    inst_buy_stocks = sum(1 for x in items if x["inst_net_amt"] > 1e5)
    inst_sell_stocks = sum(1 for x in items if x["inst_net_amt"] < -1e5)
    limit_up_cnt = sum(1 for x in items if x["change_pct"] >= 9.7)
    limit_down_cnt = sum(1 for x in items if x["change_pct"] <= -9.7)

    top_net_buy = [x for x in items if x["net_amt"] > 0][:5]
    top_net_sell = sorted([x for x in items if x["net_amt"] < 0], key=lambda x: x["net_amt"])[:5]
    top_inst_buy = sorted(
        [x for x in items if x["inst_net_amt"] > 0], key=lambda x: x["inst_net_amt"], reverse=True
    )[:5]
    top_inst_sell = sorted([x for x in items if x["inst_net_amt"] < 0], key=lambda x: x["inst_net_amt"])[:3]

    # Executive Summary Synthesis
    tone = "bull" if total_net > 2e8 else ("bear" if total_net < -2e8 else "neutral")
    headline = (
        f"{trade_date} 沪深京共 {total_stocks} 只异动股登榜，龙虎榜总成交 {_fmt_yi_wan(total_deal, signed=False)}，"
        f"全榜资金净额 {_fmt_yi_wan(total_net)}，机构专用席位合计净额 {_fmt_yi_wan(inst_net_total)}。"
    )
    bullets: list[str] = [
        f"【情绪温度】上榜个股中大涨/涨停（≥9.7%）{limit_up_cnt} 家，大跌/跌停（≤-9.7%）{limit_down_cnt} 家；机构席位净买入 {inst_buy_stocks} 家 vs 净卖出 {inst_sell_stocks} 家。"
    ]
    if top_inst_buy:
        inst_str = "、".join(
            f"{x['name']}({x['ticker']} 机构净买 {_fmt_yi_wan(x['inst_net_amt'])})" for x in top_inst_buy[:3]
        )
        bullets.append(f"【机构抢筹焦点】机构专用席位净买入前排：{inst_str}。")
    if top_net_buy:
        hot_str = "、".join(
            f"{x['name']}({x['ticker']} {x['change_pct']:+.1f}% · 净买 {_fmt_yi_wan(x['net_amt'])})"
            for x in top_net_buy[:3]
        )
        bullets.append(f"【资金合力主攻】全榜席位净买入前三：{hot_str}。")
    if top_net_sell:
        sell_str = "、".join(
            f"{x['name']}({x['ticker']} {x['change_pct']:+.1f}% · 净卖 {_fmt_yi_wan(x['net_amt'])})"
            for x in top_net_sell[:3]
        )
        bullets.append(
            f"【大额出逃避雷】席位净流出前三：{sell_str}"
            + (f"（含机构大幅减持 {top_inst_sell[0]['name']}）" if top_inst_sell else "")
            + "。"
        )

    top_reasons = [
        {"reason": k, "count": c}
        for k, c in sorted(reason_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
    ]

    return {
        "ok": True,
        "trade_date": trade_date,
        "available_dates": recent_dates[:10],
        "source": {"name": "沪深京交易所公开异动信息（东方财富数据中心汇总）", "url": EM_SOURCE_URL},
        "summary": {
            "tone": tone,
            "headline": headline,
            "bullets": bullets,
            "total_stocks": total_stocks,
            "total_deal_cny": round(total_deal, 2),
            "total_net_cny": round(total_net, 2),
            "inst_net_cny": round(inst_net_total, 2),
            "inst_buy_stocks": inst_buy_stocks,
            "inst_sell_stocks": inst_sell_stocks,
            "limit_up_count": limit_up_cnt,
            "limit_down_count": limit_down_cnt,
            "top_reasons": top_reasons,
            "top_inst_buy": [
                {
                    "ticker": x["ticker"],
                    "name": x["name"],
                    "inst_net_amt": x["inst_net_amt"],
                    "change_pct": x["change_pct"],
                }
                for x in top_inst_buy
            ],
            "top_net_buy": [
                {
                    "ticker": x["ticker"],
                    "name": x["name"],
                    "net_amt": x["net_amt"],
                    "change_pct": x["change_pct"],
                }
                for x in top_net_buy
            ],
            "top_net_sell": [
                {
                    "ticker": x["ticker"],
                    "name": x["name"],
                    "net_amt": x["net_amt"],
                    "change_pct": x["change_pct"],
                }
                for x in top_net_sell
            ],
        },
        "items": items,
    }


async def fetch_ashare_lhb(target_date: str | None = None) -> dict:
    global _ASHARE_BG_TASK
    scope = _ensure_cache_scope()
    clean_date = ""
    if target_date:
        m = re.fullmatch(r"\d{4}-\d{2}-\d{2}", target_date.strip())
        if not m:
            raise HTTPException(400, "日期格式须为 YYYY-MM-DD")
        clean_date = target_date.strip()

    cache_key = clean_date or "latest"
    now_mono = time.monotonic()
    cached = _ASHARE_CACHE.get(cache_key)
    if cached and (now_mono - cached[0]) < CACHE_TTL:
        return cached[1]

    if cache_key == "latest":
        cached = cached or _read_snapshot("ashare:latest")
        if cached and now_mono - cached[0] < FUTURES_LHB_SWR_TTL:
            _ASHARE_CACHE[cache_key] = cached
            if now_mono - cached[0] >= CACHE_TTL and (_ASHARE_BG_TASK is None or _ASHARE_BG_TASK.done()):
                _ASHARE_BG_TASK = asyncio.create_task(
                    _warm_lhb("A-share refresh", _compute_ashare_lhb("", cache_key, scope))
                )
            return cached[1]

    return await _compute_ashare_lhb(clean_date, cache_key, scope)


async def _compute_ashare_lhb(clean_date: str, cache_key: str, scope: tuple[str, str]) -> dict:
    async with public_network.async_client(timeout=8.0) as client:
        # Discover recent trading dates first
        recent_probe = await _em_query(
            client,
            {
                "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
                "columns": "TRADE_DATE,SECURITY_CODE",
                "pageNumber": "1",
                "pageSize": "120",
                "sortTypes": "-1",
                "sortColumns": "TRADE_DATE",
            },
        )
        recent_dates: list[str] = []
        for r in recent_probe:
            d_str = str(r.get("TRADE_DATE") or "")[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str) and d_str not in recent_dates:
                recent_dates.append(d_str)

        eff_date = clean_date or (
            recent_dates[0] if recent_dates else datetime.now(SHANGHAI).strftime("%Y-%m-%d")
        )

        detail_task = _em_query(
            client,
            {
                "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
                "columns": "ALL",
                "pageNumber": "1",
                "pageSize": "300",
                "sortTypes": "-1",
                "sortColumns": "BILLBOARD_NET_AMT",
                "filter": f"(TRADE_DATE='{eff_date}')",
            },
        )
        org_task = _em_query(
            client,
            {
                "reportName": "RPT_ORGANIZATION_TRADE_DETAILS",
                "columns": "ALL",
                "pageNumber": "1",
                "pageSize": "200",
                "sortTypes": "-1",
                "sortColumns": "NET_BUY_AMT",
                "filter": f"(TRADE_DATE='{eff_date}')",
            },
        )
        raw_rows, org_rows = await asyncio.gather(detail_task, org_task)

    result = synthesize_ashare_lhb(eff_date, raw_rows, org_rows, recent_dates or [eff_date])
    if scope != _ensure_cache_scope():
        return result
    if cache_key == "latest":
        if not result["summary"]["total_stocks"]:
            last_good = _ASHARE_CACHE.get(cache_key) or _read_snapshot("ashare:latest")
            return last_good[1] if last_good else result
        _write_snapshot("ashare:latest", eff_date, result)
    cached = (time.monotonic(), result)
    _ASHARE_CACHE[cache_key] = cached
    if eff_date:
        _ASHARE_CACHE[eff_date] = cached
    return result


def normalize_stock_seats_ticker(raw: str) -> str:
    """Read a six-digit ticker from the forms accepted by the seat lookup tool."""
    ticker = raw.strip().upper()
    ticker = re.sub(r"^(SH|SZ|BJ)", "", ticker)
    ticker = re.sub(r"\.(SH|SZ|BJ)$", "", ticker)
    if re.fullmatch(r"\d{6}", ticker):
        return ticker
    match = re.search(r"(?<!\d)([0368]\d{5}|43\d{4}|92\d{4}|5[168]\d{4}|159\d{3})(?!\d)", ticker)
    return match.group(1) if match else ""


async def fetch_ashare_stock_seats(ticker: str, trade_date: str) -> dict:
    scope = _ensure_cache_scope()
    code6 = re.sub(r"\D", "", str(ticker or ""))[-6:]
    if not re.fullmatch(r"\d{6}", code6):
        raise HTTPException(400, "请输入 6 位股票代码")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(trade_date or "")):
        raise HTTPException(400, "日期格式须为 YYYY-MM-DD")

    cache_key = (code6, trade_date)
    now_mono = time.monotonic()
    cached = _SEAT_CACHE.get(cache_key)
    if cached and (now_mono - cached[0]) < CACHE_TTL:
        return cached[1]

    flt = f"(SECURITY_CODE=\"{code6}\")(TRADE_DATE='{trade_date}')"
    try:
        async with public_network.async_client(timeout=10.0) as client:
            buy_raw, sell_raw = await asyncio.gather(
                _em_query(
                    client,
                    {
                        "reportName": "RPT_BILLBOARD_DAILYDETAILSBUY",
                        "columns": "ALL",
                        "pageNumber": "1",
                        "pageSize": "30",
                        "sortTypes": "-1",
                        "sortColumns": "BUY",
                        "filter": flt,
                    },
                ),
                _em_query(
                    client,
                    {
                        "reportName": "RPT_BILLBOARD_DAILYDETAILSSELL",
                        "columns": "ALL",
                        "pageNumber": "1",
                        "pageSize": "30",
                        "sortTypes": "-1",
                        "sortColumns": "SELL",
                        "filter": flt,
                    },
                ),
            )
    except (httpx.HTTPError, TimeoutError) as exc:
        if cached:
            return {**cached[1], "stale": True, "degraded": True}
        _log.warning("Dragon-tiger stock seats upstream error for %s (%s)", code6, type(exc).__name__)
        return {
            "ok": False,
            "degraded": True,
            "ticker": code6,
            "trade_date": trade_date,
            "buy_seats": [],
            "sell_seats": [],
            "verdict": "上游龙虎榜席位接口暂忙，请稍后刷新重试。",
            "verdict_tone": "neutral",
            "source": {
                "name": "交易所盘后龙虎榜前五席位披露",
                "url": f"https://data.eastmoney.com/stock/lhb,{trade_date},{code6}.html",
            },
        }

    def _dedup_seats(rows: list[dict], primary_key: str) -> list[dict]:
        seen: dict[str, dict] = {}
        for idx, r in enumerate(rows):
            dept = str(r.get("OPERATEDEPT_NAME") or "").strip()
            if not dept:
                continue
            # Keep distinct机构专用 rows separate by index+amount if multiple institutions appeared
            uniq_key = f"{dept}#{r.get('BUY')}_{r.get('SELL')}" if "机构专用" in dept else dept
            buy_v = _num(r.get("BUY")) or 0.0
            sell_v = _num(r.get("SELL")) or 0.0
            net_v = _num(r.get("NET"))
            if net_v is None:
                net_v = buy_v - sell_v
            score_v = buy_v if primary_key == "buy" else sell_v
            if uniq_key not in seen or score_v > seen[uniq_key][primary_key]:
                tag_meta = classify_seat_tag(dept)
                seen[uniq_key] = {
                    "seat_name": dept,
                    "tag": tag_meta["tag"],
                    "tone": tag_meta["tone"],
                    "buy": round(buy_v, 2),
                    "sell": round(sell_v, 2),
                    "net": round(net_v, 2),
                    "win_prob_3d": _num(r.get("RISE_PROBABILITY_3DAY")),
                    "_order": idx,
                }
        sorted_list = sorted(seen.values(), key=lambda x: x[primary_key], reverse=True)[:5]
        for item in sorted_list:
            item.pop("_order", None)
        return sorted_list

    buy_seats = _dedup_seats(buy_raw, "buy")
    sell_seats = _dedup_seats(sell_raw, "sell")

    inst_buy_cnt = sum(1 for s in buy_seats if s["tone"] == "inst")
    inst_sell_cnt = sum(1 for s in sell_seats if s["tone"] == "inst")
    retail_buy_cnt = sum(1 for s in buy_seats if s["tone"] == "retail")
    hot_buy_cnt = sum(1 for s in buy_seats if s["tone"] == "hot")
    north_buy_cnt = sum(1 for s in buy_seats if s["tone"] == "north")

    if retail_buy_cnt >= 3 and inst_buy_cnt == 0:
        verdict = (
            "买榜出现 3 家及以上拉萨散户/T0 席位扎堆且无机构加持，筹码趋于分散，需警惕次日接力不足风险。"
        )
        verdict_tone = "warn"
    elif inst_buy_cnt >= 2 and inst_Buy_dom(buy_seats, sell_seats):
        verdict = f"买方前五出现 {inst_buy_cnt} 个机构专用席位净买入主导，机构配置共识较强。"
        verdict_tone = "bull"
    elif hot_buy_cnt >= 1 and inst_buy_cnt >= 1:
        verdict = "机构专用席位与活跃游资营业部同台净买入（机游共振），短中期关注度高。"
        verdict_tone = "bull"
    elif inst_sell_cnt >= 2 and inst_buy_cnt == 0:
        verdict = f"卖方前五出现 {inst_sell_cnt} 个机构专用席位集中兑现卖出，注意上方机构减仓压力。"
        verdict_tone = "bear"
    elif north_buy_cnt >= 1 or hot_buy_cnt >= 1:
        verdict = "北向/实力营业部席位现身买榜前五，建议结合封板质量与换手率观察次日溢价。"
        verdict_tone = "bull"
    else:
        verdict = "买卖前五以普通券商营业部博弈为主，建议结合日线量价位置与基本面综合判断。"
        verdict_tone = "neutral"

    payload = {
        "ok": True,
        "ticker": code6,
        "trade_date": trade_date,
        "buy_seats": buy_seats,
        "sell_seats": sell_seats,
        "verdict": verdict,
        "verdict_tone": verdict_tone,
        "source": {
            "name": "交易所盘后龙虎榜前五席位披露",
            "url": f"https://data.eastmoney.com/stock/lhb,{trade_date},{code6}.html",
        },
    }
    if scope == _ensure_cache_scope():
        _SEAT_CACHE[cache_key] = (now_mono, payload)
    return payload


def inst_Buy_dom(buy_seats: list[dict], sell_seats: list[dict]) -> bool:
    ib = sum(s["buy"] for s in buy_seats if s["tone"] == "inst")
    isell = sum(s["sell"] for s in sell_seats if s["tone"] == "inst")
    return ib > isell * 1.2


# Core liquid futures varieties scanned for the post-close Futures Dragon-Tiger board
FUTURES_LHB_UNIVERSE: tuple[str, ...] = (
    "AU",
    "AG",
    "CU",
    "AL",
    "ZN",
    "NI",
    "SN",
    "AO",
    "RB",
    "HC",
    "SS",
    "RU",
    "BU",
    "SP",
    "FU",
    "SC",
    "LU",
    "NR",
    "EC",
    "CF",
    "TA",
    "MA",
    "SA",
    "FG",
    "SR",
    "OI",
    "RM",
    "UR",
    "PK",
    "SF",
    "SM",
    "PX",
    "PF",
)


def _candidate_trading_days(now_dt: datetime) -> list[date]:
    today = now_dt.date()
    days = [today - timedelta(days=delta) for delta in range(10)]
    days = [day for day in days if day.weekday() < 5][:6]
    if today.weekday() < 5 and (now_dt.hour, now_dt.minute) < (15, 12) and len(days) >= 2:
        days[0], days[1] = days[1], days[0]
    return days


async def _fetch_exchange_rankings(host: str, days: list[date], today: date):
    loop = asyncio.get_running_loop()
    scope = _ensure_cache_scope()
    is_czce = host == "czce"
    raw_cache = czce_futures._HOLDING_CACHE if is_czce else _EXCHANGE_RAW_CACHE
    async with public_network.async_client(timeout=5.5) as client:
        for day in days:
            key = (host, day.isoformat())
            now = time.monotonic()
            raw_key = day.isoformat() if is_czce else key
            cached = raw_cache.get(raw_key)
            if cached and now - cached[0] < EXCHANGE_RAW_TTL:
                return (day, *cached[1:])
            ttl = 180.0 if day == today else 21600.0
            missed_at = _MISSING_EXCHANGE_DAY_CACHE.get(key)
            if missed_at is not None and now - missed_at < ttl:
                continue
            try:
                if is_czce:
                    hold_raw = await exchange_futures._fetch(
                        client, czce_futures.holding_url(day), loop.time() + 4.5
                    )
                    if day.isoformat().encode() not in hold_raw.split(b"\n", 1)[0]:
                        raise ValueError("CZCE holding report date")
                    report = (hold_raw,)
                else:
                    url = f"https://{host}/data/tradedata/future/dailydata"
                    pm_raw = await exchange_futures._fetch(
                        client, f"{url}/pm{day:%Y%m%d}.dat", loop.time() + 4.5
                    )
                    kx_raw = await exchange_futures._fetch(
                        client, f"{url}/kx{day:%Y%m%d}.dat", loop.time() + 4.5
                    )
                    report = (kx_raw, pm_raw)
            except Exception:
                if scope == _ensure_cache_scope():
                    _MISSING_EXCHANGE_DAY_CACHE[key] = time.monotonic()
                continue
            if scope == _ensure_cache_scope():
                _MISSING_EXCHANGE_DAY_CACHE.pop(key, None)
                raw_cache[raw_key] = (time.monotonic(), *report)
            return (day, *report)
    return None


async def _compute_futures_lhb() -> dict:
    now_dt = datetime.now(SHANGHAI)
    today = now_dt.date()
    days = _candidate_trading_days(now_dt)
    now = time.monotonic()
    for cache in (_EXCHANGE_RAW_CACHE, czce_futures._HOLDING_CACHE):
        for key, cached in list(cache.items()):
            if now - cached[0] >= EXCHANGE_RAW_TTL:
                del cache[key]
    for key, missed_at in list(_MISSING_EXCHANGE_DAY_CACHE.items()):
        if now - missed_at >= (180.0 if key[1] == today.isoformat() else 21600.0):
            del _MISSING_EXCHANGE_DAY_CACHE[key]
    hosts = ("www.shfe.com.cn", "www.ine.cn", "czce")
    results = await asyncio.gather(*(_fetch_exchange_rankings(host, days, today) for host in hosts))
    host_pm = {
        host: bundle for host, bundle in zip(hosts[:2], results[:2], strict=True) if bundle is not None
    }
    return await asyncio.to_thread(_parse_all_futures_lhb_sync, host_pm, results[2], today)


def _parse_all_futures_lhb_sync(
    host_pm: dict[str, tuple[date, bytes, bytes]], czce_day_raw: tuple[date, bytes] | None, today: date
) -> dict:
    host_index = {}
    for host, (day, kx_raw, pm_raw) in host_pm.items():
        kx_by_pid = defaultdict(list)
        pm_by_inst = defaultdict(list)
        try:
            for row in exchange_futures._report(kx_raw, day, "o_curinstrument"):
                kx_by_pid[str(row.get("PRODUCTID") or "")].append(row)
            for row in exchange_futures._report(pm_raw, day, "o_cursor"):
                pm_by_inst[str(row.get("INSTRUMENTID") or "")].append(row)
        except (ValueError, RecursionError):
            continue
        host_index[host] = (day, kx_by_pid, pm_by_inst)

    czce_blocks = {}
    if czce_day_raw:
        czce_day, hold_raw = czce_day_raw
        with contextlib.suppress(ValueError):
            czce_blocks = czce_futures._index_holding_blocks(hold_raw, czce_day)

    items: list[dict] = []
    broker_net_delta: dict[str, int] = {}
    observed_dates: list[str] = []
    for sym in FUTURES_LHB_UNIVERSE:
        if sym not in futures_workspace.UNIVERSE:
            continue
        exch = futures_workspace.UNIVERSE[sym]
        name = futures_workspace._product(sym)["name"]
        ranking: dict | None = None
        bundle = host_index.get(exchange_futures.HOSTS.get(sym, ""))
        try:
            if bundle and exch in {"SHFE", "INE"}:
                day, kx_by_pid, pm_by_inst = bundle
                product_id, _ = exchange_futures.PRODUCTS[sym]
                contracts = exchange_futures._parse_contract_rows(kx_by_pid[product_id], sym, day)
                active = exchange_futures._contract_summary(contracts)["active_contract"]
                ranking = exchange_futures._parse_ranking_rows(pm_by_inst[active], sym, day, active)
            elif exch == "CZCE" and sym in czce_blocks:
                ranking = czce_futures._parse_holding_blocks(czce_blocks[sym], sym, czce_day)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            continue

        if not ranking or ranking.get("status") != "collected":
            continue
        sides = ranking.get("sides") or {}
        long_s = sides.get("long") or {}
        short_s = sides.get("short") or {}
        long_sum = long_s.get("quantity_sum")
        short_sum = short_s.get("quantity_sum")
        if not isinstance(long_sum, int) or not isinstance(short_sum, int):
            continue
        long_chg = int(long_s.get("change_sum") or 0)
        short_chg = int(short_s.get("change_sum") or 0)
        net_pos = long_sum - short_sum
        net_chg = long_chg - short_chg
        ls_ratio = round(long_sum / short_sum, 2) if short_sum > 0 else 1.0
        d_str = str(ranking.get("data_as_of") or "")
        if d_str:
            observed_dates.append(d_str)

        for m in long_s.get("members") or []:
            bname = str(m["member"]).replace("（代客）", "").replace("(代客)", "").strip()
            broker_net_delta[bname] = broker_net_delta.get(bname, 0) + int(m.get("change") or 0)
        for m in short_s.get("members") or []:
            bname = str(m["member"]).replace("（代客）", "").replace("(代客)", "").strip()
            broker_net_delta[bname] = broker_net_delta.get(bname, 0) - int(m.get("change") or 0)

        items.append(
            {
                "symbol": sym,
                "name": name,
                "exchange": exch,
                "exchange_name": futures._exchange_source(exch),
                "contract": str(ranking.get("contract") or sym).upper(),
                "data_as_of": d_str,
                "long_sum": long_sum,
                "short_sum": short_sum,
                "long_chg": long_chg,
                "short_chg": short_chg,
                "net_pos": net_pos,
                "net_chg": net_chg,
                "ls_ratio": ls_ratio,
                "top_long": (long_s.get("members") or [])[:5],
                "top_short": (short_s.get("members") or [])[:5],
                "source_url": ranking.get("source_url"),
            }
        )

    items.sort(key=lambda x: abs(x["net_chg"]), reverse=True)
    latest_day = max(observed_dates) if observed_dates else today.isoformat()
    bull_adds = sorted([x for x in items if x["net_chg"] > 0], key=lambda x: x["net_chg"], reverse=True)[:4]
    bear_adds = sorted([x for x in items if x["net_chg"] < 0], key=lambda x: x["net_chg"])[:4]

    bullets: list[str] = []
    if bull_adds:
        bullets.append(
            "【前20席位净多增仓前排】"
            + "、".join(
                f"{x['name']}({x['symbol']} 净变动 {x['net_chg']:+,}手 · 多空比 {x['ls_ratio']})"
                for x in bull_adds[:3]
            )
            + "。"
        )
    if bear_adds:
        bullets.append(
            "【前20席位净空增仓前排】"
            + "、".join(
                f"{x['name']}({x['symbol']} 净变动 {x['net_chg']:+,}手 · 多空比 {x['ls_ratio']})"
                for x in bear_adds[:3]
            )
            + "。"
        )
    top_bull_brokers = sorted(broker_net_delta.items(), key=lambda kv: kv[1], reverse=True)[:3]
    top_bear_brokers = sorted(broker_net_delta.items(), key=lambda kv: kv[1])[:3]
    if top_bull_brokers and top_bear_brokers:
        bullets.append(
            "【头部期货席位全品种净增减向】偏多加仓席位："
            + "、".join(f"{k}({v:+,}手)" for k, v in top_bull_brokers if v > 0)
            + "；偏空加仓/套保席位："
            + "、".join(f"{k}({v:+,}手)" for k, v in top_bear_brokers if v < 0)
            + "。"
        )

    payload = {
        "ok": True,
        "data_as_of": latest_day,
        "count": len(items),
        "summary": {
            "headline": f"截至 {latest_day} 盘后，已汇总上期所 / 上期能源 / 郑商所共 {len(items)} 个主力期货品种前 20 名会员多空持仓龙虎榜。",
            "bullets": bullets,
            "bull_leader": bull_adds[0] if bull_adds else None,
            "bear_leader": bear_adds[0] if bear_adds else None,
        },
        "items": items,
        "notice": "期货交易所盘后持仓排名统计前20名期货公司会员代客持仓（含产业套期保值与量化对冲头寸），席位净空并不等同于单边投机看空，请结合各品种详情页现货基差综合研判。",
    }
    return payload


def _futures_lhb_fresh_ttl(payload: dict, now_dt: datetime) -> float:
    if payload.get("data_as_of") == now_dt.date().isoformat():
        return 3600.0
    if now_dt.weekday() < 5 and 15 <= now_dt.hour < 19:
        return 300.0
    return 1800.0


async def _warm_lhb(label, request) -> bool:
    try:
        await request
    except Exception:
        _log.debug("LHB warmup failed: %s", label, exc_info=True)
        return False
    return True


def _schedule_futures_lhb_revalidate() -> None:
    global _FUTURES_LHB_BG_TASK
    if _FUTURES_LHB_BG_TASK is None or _FUTURES_LHB_BG_TASK.done():
        _FUTURES_LHB_BG_TASK = asyncio.create_task(
            _warm_lhb("Futures refresh", fetch_futures_lhb(force_refresh=True))
        )


async def fetch_futures_lhb(*, force_refresh: bool = False) -> dict:
    scope = _ensure_cache_scope()
    cached = _FUTURES_LHB_CACHE.get("latest")
    if not force_refresh:
        cached = cached or _read_snapshot("futures:latest")
        if cached:
            age = time.monotonic() - cached[0]
            if age < FUTURES_LHB_SWR_TTL:
                _FUTURES_LHB_CACHE["latest"] = cached
                if age >= _futures_lhb_fresh_ttl(cached[1], datetime.now(SHANGHAI)):
                    _schedule_futures_lhb_revalidate()
                return cached[1]

    async with _FUTURES_LHB_LOCK:
        cached = _FUTURES_LHB_CACHE.get("latest")
        if not force_refresh and cached:
            age = time.monotonic() - cached[0]
            if age < _futures_lhb_fresh_ttl(cached[1], datetime.now(SHANGHAI)):
                return cached[1]
        payload = await _compute_futures_lhb()
        if scope != _ensure_cache_scope():
            return payload
        if payload.get("count", 0) > 0:
            _FUTURES_LHB_CACHE["latest"] = (time.monotonic(), payload)
            _write_snapshot("futures:latest", payload["data_as_of"], payload)
            return payload
        last_good = cached or _read_snapshot("futures:latest")
        return last_good[1] if last_good else payload


async def warm_lhb_caches() -> bool:
    results = await asyncio.gather(
        _warm_lhb("Futures", fetch_futures_lhb()),
        _warm_lhb("A-share", fetch_ashare_lhb()),
    )
    return all(results)


@router.get("/ashare")
async def api_ashare_lhb(request: Request, date: str | None = Query(default=None)):
    owner = require_auth(request)
    if not check_rate_limit("lhb_ashare:" + owner, max_req=30, window=60):
        raise HTTPException(429, "查询过于频繁，请稍后再试")
    data = await fetch_ashare_lhb(date)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.get("/ashare/{ticker}/seats")
async def api_ashare_lhb_seats(
    ticker: str,
    request: Request,
    date: str = Query(..., description="交易日 YYYY-MM-DD"),
):
    owner = require_auth(request)
    if not check_rate_limit("lhb_seats:" + owner, max_req=45, window=60):
        raise HTTPException(429, "查询过于频繁，请稍后再试")
    data = await fetch_ashare_stock_seats(ticker, date)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.get("/futures")
async def api_futures_lhb(request: Request, force: int = Query(default=0)):
    owner = require_auth(request)
    if not check_rate_limit("lhb_futures:" + owner, max_req=25, window=60):
        raise HTTPException(429, "查询过于频繁，请稍后再试")
    data = await (fetch_futures_lhb(force_refresh=True) if force == 1 else fetch_futures_lhb())
    return JSONResponse(data, headers={"Cache-Control": "no-store"})
