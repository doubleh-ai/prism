"""Circle Intelligence Pool & Private Personal Agent Engine.

Provides four strictly separated capabilities for small-circle high-trust research:
1. Circle Intelligence Pool (`/api/intel/*`):
   - Zero-friction paste of group/street notes with deterministic structuring into
     conditional If-Then branches, verification checkpoints, TTL auto-expiry, and
     instant Market Reality Cross-Check (CSI 300 / ticker price & 5d heat check).
   - Strict public-vs-private isolation (`visibility='circle'` vs `'private'`),
     optional anonymous sharing (`anonymous=1`), peer endorsements, contributor
     verified hit-rate tracking, and post-expiry market reconciliation.
2. Layer-1 Private Position State (`/api/private-agent/state`):
   - Owner-only 10-second position & core holdings snapshot (strictly invisible to
     other circle members and excluded from admin tables).
3. Proactive Personal Watchman (`/api/private-agent/watchman/*`):
   - Natural-language one-sentence rule compiler + 0-token background polling over
     equities, indices, futures, and Radar/Circle keywords.
4. Per-User Private Notification Channel (`/api/private-agent/push/*`):
   - Lets each user bind their own Bark / WeChat / ntfy / IM webhook to receive
     personal Watchman alerts independently of global Ops broadcasts.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import struct
import time
import xml.etree.ElementTree as ET
from collections import deque
from contextlib import suppress
from datetime import datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import background_monitor, database, event_radar, public_network
from .auth import is_admin_user, require_account_context, require_admin, require_auth, verify_csrf
from .database import check_rate_limit, get_db
from .event_radar import PushProviderLiteral
from .work_lifecycle import LifecycleError, Manager

log = logging.getLogger("stock-app")
SHANGHAI = ZoneInfo("Asia/Shanghai")

intel_router = APIRouter(prefix="/api/intel", tags=["intel"])
private_router = APIRouter(prefix="/api/private-agent", tags=["private-agent"])
private_admin_router = APIRouter(prefix="/api/admin", tags=["admin-wecom"])

_INITIALIZED_DBS: set[str] = set()

IntelCategory = Literal["strategy", "rumor", "macro", "channel"]
IntelVisibility = Literal["circle", "private"]
WatchRuleKind = Literal[
    "price_above",
    "price_below",
    "change_pct_above",
    "change_pct_below",
    "keyword_hit",
]

CATEGORY_LABELS: dict[str, str] = {
    "strategy": "策略与仓位剧本",
    "rumor": "产业与订单线索",
    "macro": "宏观与政策预期",
    "channel": "调研与路演纪要",
}

DEFAULT_TTL_DAYS: dict[str, int] = {
    "strategy": 5,
    "macro": 5,
    "rumor": 7,
    "channel": 30,
}

_SECTOR_KEYWORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AI算力与光模块", re.compile(r"光模块|算力|液冷|AI服务器|英伟达|NVDA|CPO|交换机|数据中心", re.I)),
    ("半导体与国产替代", re.compile(r"半导体|芯片|光刻|存储|HBM|晶圆|中芯|设备材料", re.I)),
    ("新能源与锂电", re.compile(r"锂电|碳酸锂|光伏|储能|固态电池|多晶硅|风电|宁王", re.I)),
    ("高股息与红利", re.compile(r"红利|高股息|银行|煤炭|电力|水电|央国企", re.I)),
    ("消费与医药", re.compile(r"白酒|消费|医药|创新药|食品|免税|猪周期", re.I)),
    ("地产与内需政策", re.compile(r"地产|楼市|化债|专项债|财政|消费补贴|降准|降息|平准", re.I)),
    ("有色与大宗商品", re.compile(r"黄金|铜|原油|铝|螺纹钢|铁矿|化工|焦煤|豆粕", re.I)),
    ("机器人与智驾", re.compile(r"机器人|人形|智驾|自动驾驶|低空经济|无人机", re.I)),
)

_FUTURES_NAME_MAP: dict[str, tuple[str, str]] = {
    "沪金": ("AU", "黄金"),
    "黄金": ("AU", "黄金"),
    "沪银": ("AG", "白银"),
    "白银": ("AG", "白银"),
    "沪铜": ("CU", "沪铜"),
    "螺纹钢": ("RB", "螺纹钢"),
    "螺纹": ("RB", "螺纹钢"),
    "铁矿石": ("I", "铁矿石"),
    "铁矿": ("I", "铁矿石"),
    "焦煤": ("JM", "焦煤"),
    "豆粕": ("M", "豆粕"),
    "原油": ("SC", "原油"),
    "碳酸锂": ("LC", "碳酸锂"),
    "多晶硅": ("PS", "多晶硅"),
    "纯碱": ("SA", "纯碱"),
    "玻璃": ("FG", "玻璃"),
    "欧线": ("EC", "集运欧线"),
}

_INDEX_ALIASES: dict[str, tuple[str, str]] = {
    "沪深300": ("sh000300", "沪深300"),
    "上证指数": ("sh000001", "上证指数"),
    "上证": ("sh000001", "上证指数"),
    "大盘": ("sh000001", "上证指数"),
    "创业板指": ("sz399006", "创业板指"),
    "科创50": ("sh000688", "科创50"),
    "恒生科指": ("hkHSTECH", "恒生科指"),
    "恒生科技": ("hkHSTECH", "恒生科指"),
    "纳斯达克": ("usIXIC", "纳斯达克"),
}


def init_private_agent_db(db=None) -> None:
    db_key = str(database.DB_PATH)
    if db is None and db_key in _INITIALIZED_DBS:
        return
    sql = """
    CREATE TABLE IF NOT EXISTS circle_intel_items (
        id TEXT PRIMARY KEY,
        author TEXT NOT NULL,
        visibility TEXT NOT NULL DEFAULT 'circle',
        anonymous INTEGER NOT NULL DEFAULT 0,
        category TEXT NOT NULL DEFAULT 'rumor',
        raw_text TEXT NOT NULL,
        headline TEXT NOT NULL,
        scope_type TEXT NOT NULL DEFAULT 'market',
        tickers_json TEXT NOT NULL DEFAULT '[]',
        sectors_json TEXT NOT NULL DEFAULT '[]',
        direction TEXT NOT NULL DEFAULT 'neutral',
        branches_json TEXT NOT NULL DEFAULT '[]',
        verify_signals_json TEXT NOT NULL DEFAULT '[]',
        market_check_json TEXT NOT NULL DEFAULT '{}',
        ttl_days INTEGER NOT NULL DEFAULT 5,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        upvotes_json TEXT NOT NULL DEFAULT '[]',
        reconcile_status TEXT NOT NULL DEFAULT 'pending',
        reconcile_summary TEXT NOT NULL DEFAULT '',
        reconciled_at INTEGER,
        source_channel TEXT NOT NULL DEFAULT 'web'
    );
    CREATE INDEX IF NOT EXISTS idx_circle_intel_vis_exp
        ON circle_intel_items(visibility, expires_at DESC, created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_circle_intel_author
        ON circle_intel_items(author, created_at DESC);

    CREATE TABLE IF NOT EXISTS user_position_state (
        username TEXT PRIMARY KEY,
        position_pct INTEGER NOT NULL DEFAULT 0,
        max_single_loss_pct REAL NOT NULL DEFAULT 8.0,
        cash_note TEXT NOT NULL DEFAULT '',
        holdings_json TEXT NOT NULL DEFAULT '[]',
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS user_watchman_rules (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        rule_kind TEXT NOT NULL,
        target_code TEXT NOT NULL,
        target_name TEXT NOT NULL,
        threshold REAL NOT NULL DEFAULT 0.0,
        keyword TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL,
        last_checked_at INTEGER,
        last_observed TEXT NOT NULL DEFAULT '',
        triggered_at INTEGER,
        trigger_summary TEXT NOT NULL DEFAULT '',
        push_delivered INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS idx_watchman_owner
        ON user_watchman_rules(username, enabled DESC, created_at DESC);

    CREATE TABLE IF NOT EXISTS user_wechat_ingest (
        username TEXT PRIMARY KEY,
        ingest_key TEXT NOT NULL UNIQUE,
        default_mode TEXT NOT NULL DEFAULT 'circle_anon',
        wecom_userid TEXT NOT NULL DEFAULT '',
        ingest_count INTEGER NOT NULL DEFAULT 0,
        last_ingest_at INTEGER,
        updated_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_wechat_ingest_wecom
        ON user_wechat_ingest(wecom_userid);

    CREATE TABLE IF NOT EXISTS wecom_callback_settings (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        enabled INTEGER NOT NULL DEFAULT 0,
        corp_id TEXT NOT NULL DEFAULT '',
        callback_secret TEXT NOT NULL DEFAULT '',
        encoding_aes_key TEXT NOT NULL DEFAULT '',
        updated_at INTEGER NOT NULL DEFAULT 0
    );

    DROP TRIGGER IF EXISTS private_agent_user_cleanup;
    CREATE TRIGGER IF NOT EXISTS private_agent_user_cleanup AFTER DELETE ON users BEGIN
        DELETE FROM circle_intel_items WHERE author=OLD.username;
        DELETE FROM user_position_state WHERE username=OLD.username;
        DELETE FROM user_watchman_rules WHERE username=OLD.username;
        DELETE FROM user_wechat_ingest WHERE username=OLD.username;
    END;
    """
    if db is not None:
        db.executescript(sql)
        with suppress(Exception):
            db.execute("ALTER TABLE circle_intel_items ADD COLUMN source_channel TEXT NOT NULL DEFAULT 'web'")
        return
    with get_db() as conn:
        conn.executescript(sql)
        with suppress(Exception):
            conn.execute(
                "ALTER TABLE circle_intel_items ADD COLUMN source_channel TEXT NOT NULL DEFAULT 'web'"
            )
    _INITIALIZED_DBS.add(db_key)


def _owner(request: Request, response: Response) -> str:
    response.headers["Cache-Control"] = "private, no-store"
    owner = require_auth(request)
    require_account_context(request, owner)
    return owner


Owner = Annotated[str, Depends(_owner)]


def _jload(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        val = json.loads(raw)
        return val if isinstance(val, type(fallback)) else fallback
    except Exception:
        return fallback


def _jdump(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, separators=(",", ":"))


# ── Live Quote Helper (0-Token Fast Quote for Market Reality Check & Watchman) ──


def _normalize_quote_code(code: str) -> str:
    c = str(code or "").strip()
    if not c:
        return ""
    low = c.lower()
    if low.startswith(("sh", "sz", "bj", "hk", "us", "wh")):
        return c
    if re.fullmatch(r"\d{6}", c):
        if c.startswith(("6", "5")):
            return "sh" + c
        if c.startswith(("4", "8", "92")):
            return "bj" + c
        return "sz" + c
    up = c.upper()
    if re.fullmatch(r"[A-Z]{1,3}0?", up):
        return up if up.endswith("0") else (up + "0")
    return c


def fetch_fast_quotes(codes: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch instant quotes for equities/indices (Tencent) and futures (Sina) with 1.8s timeout."""
    out: dict[str, dict[str, Any]] = {}
    eq_codes: list[str] = []
    fut_codes: list[str] = []
    alias_back: dict[str, list[str]] = {}
    for raw in codes:
        norm = _normalize_quote_code(raw)
        if not norm:
            continue
        alias_back.setdefault(norm, []).append(raw)
        if re.fullmatch(r"[A-Z]{1,3}0", norm):
            if norm not in fut_codes:
                fut_codes.append(norm)
        else:
            if norm not in eq_codes:
                eq_codes.append(norm)

    if eq_codes:
        try:
            url = "https://qt.gtimg.cn/q=" + ",".join(eq_codes[:25])
            with public_network.sync_client(timeout=1.8) as client:
                resp = client.get(url, headers={"User-Agent": "Mozilla/5.0"})
                if resp.status_code == 200:
                    txt = resp.content[:65536].decode("gbk", errors="replace")
                    for line in txt.splitlines():
                        if "=" not in line or "~" not in line:
                            continue
                        lhs, rhs = line.split("=", 1)
                        k = lhs.strip().removeprefix("v_")
                        parts = rhs.strip().strip('";').split("~")
                        if len(parts) < 5:
                            continue
                        try:
                            name = parts[1].strip()
                            price = float(parts[3])
                            prev = float(parts[4])
                            if price <= 0:
                                continue
                            chg_pct = round((price - prev) / prev * 100.0, 2) if prev > 0 else 0.0
                            qobj = {"code": k, "name": name, "price": price, "change_pct": chg_pct}
                            out[k] = qobj
                            for orig in alias_back.get(k, []):
                                out[orig] = qobj
                        except ValueError:
                            continue
        except Exception:
            pass

    if fut_codes:
        try:
            url = "https://hq.sinajs.cn/list=" + ",".join(fut_codes[:20])
            with public_network.sync_client(timeout=1.8) as client:
                resp = client.get(
                    url,
                    headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"},
                )
                if resp.status_code == 200:
                    txt = resp.content[:65536].decode("gbk", errors="replace")
                    for line in txt.splitlines():
                        if "hq_str_" not in line or "=" not in line:
                            continue
                        lhs, rhs = line.split("=", 1)
                        k = lhs.split("hq_str_")[-1].strip()
                        parts = rhs.strip().strip('";').split(",")
                        if len(parts) < 9:
                            continue
                        try:
                            name = parts[0].strip()
                            prev = float(parts[5] or parts[7] or 0)
                            price = float(parts[8] or parts[6] or 0)
                            if price <= 0:
                                continue
                            chg_pct = round((price - prev) / prev * 100.0, 2) if prev > 0 else 0.0
                            qobj = {"code": k, "name": name, "price": price, "change_pct": chg_pct}
                            out[k] = qobj
                            for orig in alias_back.get(k, []):
                                out[orig] = qobj
                        except ValueError:
                            continue
        except Exception:
            pass
    return out


# ── 1. Circle Intelligence Structuring & Reality Cross-Check ──


def parse_intel_text(raw_text: str) -> dict[str, Any]:
    """Deterministically structure raw WeChat/circle chatter into actionable fields (<2ms)."""
    cleaned = re.sub(r"\r\n?", "\n", str(raw_text or "")).strip()
    compact = re.sub(r"\s+", " ", cleaned)

    # 1. Category detection
    has_pos_words = bool(
        re.search(r"底仓|空仓|重仓|轻仓|半仓|满仓|分批加|减仓|追涨|止盈|止损|回调机会", cleaned)
    )
    has_channel_words = bool(re.search(r"调研|纪要|路演|专家访谈|渠道反馈|排产|加单|稼动率|出货量", cleaned))
    has_macro_words = bool(
        re.search(r"央行|降准|降息|政治局|国常会|美联储|财政|政策预期|细则落地|关税", cleaned)
    )
    if has_pos_words:
        category: IntelCategory = "strategy"
    elif has_channel_words:
        category = "channel"
    elif has_macro_words:
        category = "macro"
    else:
        category = "rumor"

    # 2. Extract tickers (6-digit A-share / ETF codes + known futures names)
    tickers: list[str] = []
    for m in re.finditer(r"(?<!\d)([036]\d{5}|5[168]\d{4}|159\d{3}|8\d{5}|688\d{3})(?!\d)", cleaned):
        code = m.group(1)
        if code not in tickers:
            tickers.append(code)
    # Match stock names from cached stock list if available (bounded, instant memory check)
    try:
        from .market import akshare_provider as akp

        df = getattr(akp, "_stock_list_cache_data", None)
        if df is not None and not getattr(df, "empty", True) and len(tickers) < 5:
            for row in df.itertuples(index=False):
                nm = str(getattr(row, "name", "") or "").strip()
                cd = str(getattr(row, "code", "") or "").strip()
                if len(nm) >= 3 and nm in cleaned and cd not in tickers:
                    tickers.append(cd)
                    if len(tickers) >= 5:
                        break
    except Exception:
        pass

    for kw, (fcode, _fname) in _FUTURES_NAME_MAP.items():
        if kw in cleaned and fcode not in tickers and len(tickers) < 6:
            tickers.append(fcode)

    # 3. Extract sectors
    sectors: list[str] = []
    for s_name, pat in _SECTOR_KEYWORDS:
        if pat.search(cleaned) and s_name not in sectors:
            sectors.append(s_name)

    scope_type = (
        "equity"
        if any(re.fullmatch(r"\d{6}", t) for t in tickers)
        else ("futures" if tickers else ("sector" if sectors else "market"))
    )

    # 4. Direction / stance
    if re.search(r"不适合.*追涨|冲高分化|适当降低仓位|减仓|谨防|见顶|利好兑现|看空|回避", cleaned):
        direction = "cautious" if re.search(r"底仓|分批加|回调机会", cleaned) else "bearish"
    elif re.search(r"加单|超预期|大涨|满产|提价|涨价|看多|突破|主线", cleaned):
        direction = "bullish"
    else:
        direction = "neutral"

    # 5. Extract If-Then conditional playbook branches (like the user's exact noon example!)
    branches: list[dict[str, str]] = []
    clauses = [c.strip(" ，。；;！!？?•-") for c in re.split(r"[\n。；;！!]+", cleaned) if c.strip()]
    branch_patterns = [
        (r"已有底仓|有底仓|持仓者", "已有底仓 / 高风偏"),
        (r"空仓|未入场|场外", "空仓 / 轻仓观望者"),
        (r"仓位已经很重|重仓|满仓", "重仓账户"),
        (r"如果|若|倘若|一旦", "条件触发应对"),
    ]
    for cl in clauses:
        if len(cl) < 6:
            continue
        for pat, role_lbl in branch_patterns:
            if re.search(pat, cl):
                branches.append({"audience": role_lbl, "action": cl[:140]})
                break
        if len(branches) >= 4:
            break

    # 6. Extract verification signals (how to verify whether this chatter comes true)
    verify_signals: list[str] = []
    for cl in clauses:
        if re.search(r"看量能|量能|成交额|细则|落地|公告|验证|回调|突破|跌破|库存|排产|订单", cl):
            short = cl[:72]
            if short not in verify_signals:
                verify_signals.append(short)
        if len(verify_signals) >= 3:
            break
    if not verify_signals:
        verify_signals.append("观察未来 3 个交易日盘面量价配合及是否有公开公告/数据印证")

    # 7. Concise 1-line headline
    first_clause = clauses[0] if clauses else compact
    headline = re.sub(r"^[【\[].*?[】\]]\s*", "", first_clause).strip()
    if len(headline) > 54:
        headline = headline[:52] + "…"
    if not headline:
        headline = compact[:50]

    return {
        "category": category,
        "headline": headline,
        "scope_type": scope_type,
        "tickers": tickers[:6],
        "sectors": sectors[:4],
        "direction": direction,
        "branches": branches,
        "verify_signals": verify_signals,
        "default_ttl_days": DEFAULT_TTL_DAYS[category],
    }


def build_market_reality_check(parsed: dict[str, Any], *, fetch_live: bool = True) -> dict[str, Any]:
    """Cross-check submitted street chatter against real-time index/ticker prices."""
    now_iso = datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M")
    tickers = parsed.get("tickers") or []
    primary_eq = next((t for t in tickers if re.fullmatch(r"\d{6}", t)), None)
    primary_fut = next((t for t in tickers if re.fullmatch(r"[A-Z]{1,3}", t)), None)

    if not fetch_live:
        return {
            "checked_at": now_iso,
            "verdict": "neutral",
            "badge": "◎ 已记录基准时点",
            "summary": "已登记情报时点，后续可随时按最新行情对账。",
            "benchmark_code": primary_eq or primary_fut or "sh000300",
            "benchmark_price": None,
        }

    targets = ["sh000300"]
    if primary_eq:
        targets.insert(0, primary_eq)
    elif primary_fut:
        targets.insert(0, primary_fut)

    quotes = fetch_fast_quotes(targets)
    focus_key = primary_eq or primary_fut or "sh000300"
    q = quotes.get(focus_key) or quotes.get("sh000300")
    if not q:
        return {
            "checked_at": now_iso,
            "verdict": "neutral",
            "badge": "◎ 待盘中行情核验",
            "summary": "暂未获取到实时盘口快照，保留原始线索待核验。",
            "benchmark_code": focus_key,
            "benchmark_price": None,
        }

    chg = float(q.get("change_pct") or 0.0)
    price = float(q.get("price") or 0.0)
    name = str(q.get("name") or focus_key)
    direction = parsed.get("direction")

    if direction == "bullish" and chg >= 4.5:
        verdict = "warn_heated"
        badge = f"▲ 盘口已大涨 ({chg:+.2f}%) · 防利好兑现"
        summary = f"提交时 {name} 报价 {price}（当日 {chg:+.2f}%），短线涨幅已较显著，切忌盲目追高接盘。"
    elif abs(chg) >= 1.8 or direction == "cautious":
        verdict = "volatile"
        badge = f"◎ 盘面波动放大 ({name} {chg:+.2f}%)"
        summary = f"提交时 {name} 报价 {price}（当日 {chg:+.2f}%），盘面处于情绪波动窗口，宜按预设仓位纪律分批应对。"
    else:
        verdict = "calm"
        badge = f"✓ 盘口未明显透支 ({name} {chg:+.2f}%)"
        summary = f"提交时 {name} 报价 {price}（当日 {chg:+.2f}%），盘口尚未出现极端抢跑，可持续跟踪后续量能与催化剂验证。"

    return {
        "checked_at": now_iso,
        "verdict": verdict,
        "badge": badge,
        "summary": summary,
        "benchmark_code": focus_key,
        "benchmark_name": name,
        "benchmark_price": price,
        "benchmark_change_pct": chg,
    }


def _author_credibility_map(db) -> dict[str, dict[str, Any]]:
    rows = db.execute(
        """
        SELECT author,
               COUNT(*) AS total,
               SUM(CASE WHEN reconcile_status='supported' THEN 1 ELSE 0 END) AS sup,
               SUM(CASE WHEN reconcile_status='contradicted' THEN 1 ELSE 0 END) AS con
        FROM circle_intel_items
        WHERE visibility='circle' AND anonymous=0
        GROUP BY author
        """
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        sup = int(r["sup"] or 0)
        con = int(r["con"] or 0)
        decided = sup + con
        hit_rate = round(sup * 100.0 / decided, 0) if decided > 0 else None
        out[str(r["author"])] = {
            "shared_count": int(r["total"] or 0),
            "verified_count": decided,
            "hit_rate_pct": hit_rate,
        }
    return out


def _serialize_intel_row(
    row, viewer: str, cred_map: dict[str, dict[str, Any]], now_ts: int
) -> dict[str, Any]:
    is_mine = str(row["author"]) == viewer
    anon = bool(row["anonymous"])
    display_author = (
        (f"{row['author']}（我·匿名）" if is_mine else "匿名圈友") if anon else str(row["author"])
    )
    upvotes: list[str] = _jload(row["upvotes_json"], [])
    cred = (
        None
        if anon or row["visibility"] != "circle"
        else (
            cred_map.get(str(row["author"])) or {"shared_count": 1, "verified_count": 0, "hit_rate_pct": None}
        )
    )
    rem_sec = int(row["expires_at"]) - now_ts
    is_expired = rem_sec <= 0
    rem_days = max(0, round(rem_sec / 86400.0, 1)) if not is_expired else 0
    return {
        "id": row["id"],
        "visibility": row["visibility"],
        "anonymous": anon,
        "display_author": display_author,
        "is_mine": is_mine,
        "can_delete": is_mine or (row["visibility"] == "circle" and is_admin_user(viewer)),
        "category": row["category"],
        "category_label": CATEGORY_LABELS.get(row["category"], "圈内线索"),
        "raw_text": row["raw_text"],
        "headline": row["headline"],
        "scope_type": row["scope_type"],
        "tickers": _jload(row["tickers_json"], []),
        "sectors": _jload(row["sectors_json"], []),
        "direction": row["direction"],
        "branches": _jload(row["branches_json"], []),
        "verify_signals": _jload(row["verify_signals_json"], []),
        "market_check": _jload(row["market_check_json"], {}),
        "ttl_days": int(row["ttl_days"]),
        "created_at": int(row["created_at"]),
        "expires_at": int(row["expires_at"]),
        "is_expired": is_expired,
        "remaining_days": rem_days,
        "endorse_count": len(upvotes),
        "endorsed_by_me": viewer in upvotes,
        "author_credibility": cred,
        "reconcile_status": row["reconcile_status"],
        "reconcile_summary": row["reconcile_summary"] or "",
        "reconciled_at": row["reconciled_at"],
        "source_channel": str(dict(row).get("source_channel") or "web"),
    }


def clean_wechat_chatter(raw: str) -> str:
    """Strip WeChat multi-select sender timestamps, quote wrappers, and media placeholders."""
    if not raw:
        return ""
    s = raw.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"\[(?:合并转发的聊天记录|聊天记录|图片|表情|语音|视频|动画表情)\]", "", s)
    s = re.sub(r"@所有人\s*", "", s)
    # Unwrap WeChat quote reply: 「老张：正文内容」 -> 正文内容
    s = re.sub(r"「[^\n：:「」]{1,16}[：:]\s*([^」]+)」", r"\1", s)
    out_lines: list[str] = []
    sender_hdr = re.compile(
        r"^[\u4e00-\u9fa5A-Za-z0-9_.\-()（）·]{1,20}\s+"
        r"(?:\d{4}[/-]\d{1,2}[/-]\d{1,2}\s+|\d{1,2}-\d{1,2}\s+)?\d{1,2}:\d{2}(?::\d{2})?\s*$"
    )
    divider_re = re.compile(r"^(?:-\s*){5,}$")
    for line in s.split("\n"):
        stripped = line.strip()
        if not stripped:
            if out_lines and out_lines[-1] != "":
                out_lines.append("")
            continue
        if sender_hdr.match(stripped) or divider_re.match(stripped):
            continue
        out_lines.append(stripped)
    cleaned = "\n".join(out_lines).strip()
    return re.sub(r"\n{3,}", "\n\n", cleaned)


WechatDefaultMode = Literal["circle_anon", "private", "circle_named"]

_INGEST_MODE_LABELS: dict[str, str] = {
    "circle_anon": "圈内共享·匿名",
    "private": "仅自己可见",
    "circle_named": "圈内共享·实名",
}


def parse_wechat_ingest_directives(
    raw_text: str, default_mode: WechatDefaultMode = "circle_anon"
) -> dict[str, Any]:
    """Parse hashtag visibility/TTL overrides (#私, #实名, #匿名, #30d) and clean WeChat noise."""
    text = str(raw_text or "").strip()
    mode: str = default_mode if default_mode in _INGEST_MODE_LABELS else "circle_anon"
    ttl_days: int | None = None

    if re.search(r"(?:^|\s)#(?:私密|私|仅自己|private)(?=\s|$|[，。；：,:])", text, re.I):
        mode = "private"
        text = re.sub(r"(?:^|\s)#(?:私密|私|仅自己|private)(?=\s|$|[，。；：,:])", " ", text, flags=re.I)
    elif re.search(r"(?:^|\s)#(?:实名|署名)(?=\s|$|[，。；：,:])", text):
        mode = "circle_named"
        text = re.sub(r"(?:^|\s)#(?:实名|署名)(?=\s|$|[，。；：,:])", " ", text)
    elif re.search(r"(?:^|\s)#(?:匿名|圈内|圈|公开)(?=\s|$|[，。；：,:])", text):
        mode = "circle_anon"
        text = re.sub(r"(?:^|\s)#(?:匿名|圈内|圈|公开)(?=\s|$|[，。；：,:])", " ", text)

    m_ttl = re.search(r"(?:^|\s)#(\d{1,2})\s*(?:天|d)(?=\s|$|[，。；：,:])", text, re.I)
    if m_ttl:
        ttl_days = max(1, min(90, int(m_ttl.group(1))))
        text = re.sub(r"(?:^|\s)#\d{1,2}\s*(?:天|d)(?=\s|$|[，。；：,:])", " ", text, flags=re.I)

    cleaned = clean_wechat_chatter(text)
    visibility: IntelVisibility = "private" if mode == "private" else "circle"
    anonymous = mode == "circle_anon"
    return {
        "text": cleaned,
        "mode": mode,
        "mode_label": _INGEST_MODE_LABELS[mode],
        "visibility": visibility,
        "anonymous": anonymous,
        "ttl_days": ttl_days,
    }


def submit_circle_intel(
    author: str,
    *,
    raw_text: str,
    visibility: IntelVisibility = "circle",
    anonymous: bool = False,
    ttl_days: int | None = None,
    fetch_live: bool = True,
    source_channel: str = "web",
) -> dict[str, Any]:
    init_private_agent_db()
    text = clean_wechat_chatter(str(raw_text or ""))
    if len(text) < 4:
        raise ValueError("内容太短，请至少粘贴一句完整信息")
    if len(text) > 4000:
        raise ValueError("单条情报请控制在 4000 字以内")

    parsed = parse_intel_text(text)
    eff_ttl = max(1, min(90, int(ttl_days or parsed["default_ttl_days"])))
    mcheck = build_market_reality_check(parsed, fetch_live=fetch_live)
    now_ts = int(time.time())
    exp_ts = now_ts + eff_ttl * 86400
    iid = secrets.token_hex(12)
    channel = source_channel if source_channel in {"web", "wechat_webhook", "wecom_bot"} else "web"

    with get_db() as db:
        db.execute(
            """
            INSERT INTO circle_intel_items(
                id, author, visibility, anonymous, category, raw_text, headline,
                scope_type, tickers_json, sectors_json, direction, branches_json,
                verify_signals_json, market_check_json, ttl_days, created_at, expires_at, source_channel
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            [
                iid,
                author,
                visibility,
                1 if anonymous else 0,
                parsed["category"],
                text,
                parsed["headline"],
                parsed["scope_type"],
                _jdump(parsed["tickers"]),
                _jdump(parsed["sectors"]),
                parsed["direction"],
                _jdump(parsed["branches"]),
                _jdump(parsed["verify_signals"]),
                _jdump(mcheck),
                eff_ttl,
                now_ts,
                exp_ts,
                channel,
            ],
        )
        row = db.execute("SELECT * FROM circle_intel_items WHERE id=?", [iid]).fetchone()
        cred_map = _author_credibility_map(db)
    return _serialize_intel_row(row, author, cred_map, now_ts)


def list_visible_intel(
    viewer: str,
    *,
    scope: str = "active",
    query: str = "",
    category: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    """List circle-shared items + viewer's own private items (strictly isolated)."""
    init_private_agent_db()
    now_ts = int(time.time())
    bounded = max(1, min(100, int(limit or 50)))
    q = str(query or "").strip().lower()

    with get_db() as db:
        # Strict SQL boundary: a user ONLY ever sees visibility='circle' OR author=viewer
        if scope == "mine":
            sql = "SELECT * FROM circle_intel_items WHERE author=? ORDER BY created_at DESC LIMIT 150"
            params: list[Any] = [viewer]
        elif scope == "private":
            sql = "SELECT * FROM circle_intel_items WHERE author=? AND visibility='private' ORDER BY created_at DESC LIMIT 150"
            params = [viewer]
        elif scope == "expired":
            sql = "SELECT * FROM circle_intel_items WHERE (visibility='circle' OR author=?) AND expires_at<=? ORDER BY created_at DESC LIMIT 150"
            params = [viewer, now_ts]
        elif scope == "all":
            sql = "SELECT * FROM circle_intel_items WHERE (visibility='circle' OR author=?) ORDER BY created_at DESC LIMIT 150"
            params = [viewer]
        else:
            # Default 'active': only unexpired items!
            sql = "SELECT * FROM circle_intel_items WHERE (visibility='circle' OR author=?) AND expires_at>? ORDER BY created_at DESC LIMIT 150"
            params = [viewer, now_ts]

        rows = db.execute(sql, params).fetchall()
        cred_map = _author_credibility_map(db)
        active_cnt = db.execute(
            "SELECT COUNT(*) FROM circle_intel_items WHERE (visibility='circle' OR author=?) AND expires_at>?",
            [viewer, now_ts],
        ).fetchone()[0]
        priv_cnt = db.execute(
            "SELECT COUNT(*) FROM circle_intel_items WHERE author=? AND visibility='private'",
            [viewer],
        ).fetchone()[0]

    items: list[dict[str, Any]] = []
    for r in rows:
        if category and r["category"] != category:
            continue
        item = _serialize_intel_row(r, viewer, cred_map, now_ts)
        if q:
            hay = " ".join(
                [
                    item["headline"],
                    item["raw_text"],
                    " ".join(item["tickers"]),
                    " ".join(item["sectors"]),
                ]
            ).lower()
            if q not in hay:
                continue
        items.append(item)
        if len(items) >= bounded:
            break

    # Sort active items by endorsement boost + recency
    if scope == "active":
        items.sort(key=lambda x: x["endorse_count"] * 7200 + x["created_at"], reverse=True)

    return {
        "items": items,
        "counts": {
            "active": int(active_cnt or 0),
            "private_mine": int(priv_cnt or 0),
            "returned": len(items),
        },
    }


def reconcile_intel_item(intel_id: str, viewer: str) -> dict[str, Any]:
    """Verify an intel item against latest market price vs benchmark price recorded at submission."""
    init_private_agent_db()
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM circle_intel_items WHERE id=? AND (visibility='circle' OR author=?)",
            [intel_id, viewer],
        ).fetchone()
    if not row:
        raise HTTPException(404, "情报不存在或无权访问")

    mcheck = _jload(row["market_check_json"], {})
    bcode = str(mcheck.get("benchmark_code") or "sh000300")
    ref_price = mcheck.get("benchmark_price")
    quotes = fetch_fast_quotes([bcode])
    q = quotes.get(bcode)
    if not q or not q.get("price"):
        raise HTTPException(503, "暂未获取到最新行情报价，稍后可重试对账")

    cur_price = float(q["price"])
    bname = str(q.get("name") or mcheck.get("benchmark_name") or bcode)
    now_ts = int(time.time())

    if ref_price and float(ref_price) > 0:
        move_pct = round((cur_price / float(ref_price) - 1.0) * 100.0, 2)
        direction = row["direction"]
        if direction == "bullish":
            status = (
                "supported"
                if move_pct >= 1.5
                else ("contradicted" if move_pct <= -2.5 else "expired_neutral")
            )
        elif direction in {"bearish", "cautious"}:
            status = (
                "supported" if move_pct <= 0.8 else ("contradicted" if move_pct >= 3.5 else "expired_neutral")
            )
        else:
            status = "expired_neutral"
        summary = f"对照基准 {bname}：入库价 {ref_price} → 现价 {cur_price}（区间变动 {move_pct:+.2f}%）。"
    else:
        status = "expired_neutral"
        summary = f"最新核验 {bname} 现价 {cur_price}（当日 {q.get('change_pct', 0):+.2f}%）。"

    with get_db() as db:
        db.execute(
            "UPDATE circle_intel_items SET reconcile_status=?, reconcile_summary=?, reconciled_at=? WHERE id=?",
            [status, summary, now_ts, intel_id],
        )
        updated = db.execute("SELECT * FROM circle_intel_items WHERE id=?", [intel_id]).fetchone()
        cred_map = _author_credibility_map(db)
    return _serialize_intel_row(updated, viewer, cred_map, now_ts)


def _has_table(db, name: str) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", [name]).fetchone())


def build_agent_intel_digest_in_tx(db, viewer: str, page_context: dict | None = None) -> list[dict[str, Any]]:
    """Select up to 5 fresh, relevant Circle + Personal Intel items for Agent run snapshot."""
    if not _has_table(db, "circle_intel_items"):
        return []
    now_ts = int(time.time())
    rows = db.execute(
        """
        SELECT * FROM circle_intel_items
        WHERE (visibility='circle' OR author=?) AND expires_at>?
        ORDER BY created_at DESC LIMIT 40
        """,
        [viewer, now_ts],
    ).fetchall()
    if not rows:
        return []
    cred_map = _author_credibility_map(db)
    focus_ticker = str((page_context or {}).get("ticker") or (page_context or {}).get("symbol") or "").upper()
    focus_name = str((page_context or {}).get("name") or "")

    scored: list[tuple[int, dict[str, Any]]] = []
    for r in rows:
        item = _serialize_intel_row(r, viewer, cred_map, now_ts)
        score = item["endorse_count"] * 3
        if focus_ticker and (
            focus_ticker in [t.upper() for t in item["tickers"]] or focus_ticker in item["raw_text"].upper()
        ):
            score += 50
        elif focus_name and len(focus_name) >= 2 and focus_name in item["raw_text"]:
            score += 40
        elif item["scope_type"] == "market" or item["category"] in {"strategy", "macro"}:
            score += 15
        scored.append((score, item))

    scored.sort(key=lambda pair: (pair[0], pair[1]["created_at"]), reverse=True)
    digest: list[dict[str, Any]] = []
    for _sc, it in scored[:5]:
        cred = it.get("author_credibility") or {}
        digest.append(
            {
                "id": it["id"],
                "source": "本人私密笔记"
                if it["visibility"] == "private"
                else f"圈内共享({it['display_author']})",
                "category": it["category_label"],
                "headline": it["headline"],
                "raw_text": it["raw_text"][:280],
                "branches": it["branches"],
                "verify_signals": it["verify_signals"],
                "market_check": it["market_check"].get("badge", ""),
                "endorse_count": it["endorse_count"],
                "author_hit_rate_pct": cred.get("hit_rate_pct"),
                "remaining_days": it["remaining_days"],
            }
        )
    return digest


# ── 2. Layer-1 Private Position State (Strictly Owner-Only) ──


class HoldingItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(min_length=1, max_length=16)
    name: str = Field(default="", max_length=32)
    cost_price: float | None = Field(default=None, gt=0, le=1_000_000)
    weight_note: str = Field(default="", max_length=32)


class PositionStateUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    position_pct: int = Field(ge=0, le=100)
    max_single_loss_pct: float = Field(default=8.0, ge=1.0, le=50.0)
    cash_note: str = Field(default="", max_length=160)
    holdings: list[HoldingItem] = Field(default_factory=list, max_length=15)


def get_position_state_in_tx(db, owner: str) -> dict[str, Any]:
    row = (
        db.execute("SELECT * FROM user_position_state WHERE username=?", [owner]).fetchone()
        if _has_table(db, "user_position_state")
        else None
    )
    if not row:
        return {
            "configured": False,
            "position_pct": 0,
            "tier_label": "未设置底牌",
            "max_single_loss_pct": 8.0,
            "cash_note": "",
            "holdings": [],
            "updated_at": None,
        }
    pct = int(row["position_pct"])
    tier = (
        "空仓观望 (0%)"
        if pct == 0
        else "轻仓试错 (≤30%)"
        if pct <= 30
        else "中等底仓 (31%~65%)"
        if pct <= 65
        else "重仓博弈 (66%~85%)"
        if pct <= 85
        else "极高满仓 (>85%)"
    )
    return {
        "configured": True,
        "position_pct": pct,
        "tier_label": tier,
        "max_single_loss_pct": float(row["max_single_loss_pct"]),
        "cash_note": str(row["cash_note"] or ""),
        "holdings": _jload(row["holdings_json"], []),
        "updated_at": int(row["updated_at"]),
    }


def save_position_state(owner: str, body: PositionStateUpdate) -> dict[str, Any]:
    init_private_agent_db()
    now_ts = int(time.time())
    holdings = [h.model_dump() for h in body.holdings]
    with get_db() as db:
        db.execute(
            """
            INSERT INTO user_position_state(username, position_pct, max_single_loss_pct, cash_note, holdings_json, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(username) DO UPDATE SET
                position_pct=excluded.position_pct,
                max_single_loss_pct=excluded.max_single_loss_pct,
                cash_note=excluded.cash_note,
                holdings_json=excluded.holdings_json,
                updated_at=excluded.updated_at
            """,
            [
                owner,
                body.position_pct,
                round(body.max_single_loss_pct, 1),
                body.cash_note,
                _jdump(holdings),
                now_ts,
            ],
        )
        return get_position_state_in_tx(db, owner)


# ── 3. Proactive Personal Watchman (0-Token Natural Language Sentinel + Personal Push) ──


def compile_watchman_sentence(raw_text: str) -> dict[str, Any]:
    """Compile a plain-Chinese watch instruction into a deterministic 0-token rule."""
    text = re.sub(r"\s+", " ", str(raw_text or "")).strip()
    if len(text) < 3 or len(text) > 240:
        raise ValueError("请输入清晰的盯盘条件，例如：600519 跌破 1480 提醒我")

    # Identify target instrument (Index -> 6-digit Equity/ETF -> Futures code/name)
    target_code = ""
    target_name = ""
    for alias, (icode, iname) in _INDEX_ALIASES.items():
        if alias in text:
            target_code, target_name = icode, iname
            break
    if not target_code:
        m_eq = re.search(r"(?<!\d)([036]\d{5}|5[168]\d{4}|159\d{3}|8\d{5}|688\d{3})(?!\d)", text)
        if m_eq:
            target_code = m_eq.group(1)
            target_name = target_code
    if not target_code:
        for kw, (fcode, fname) in _FUTURES_NAME_MAP.items():
            if kw in text:
                target_code, target_name = fcode, fname
                break
    if not target_code:
        m_fut = re.search(r"\b([A-Za-z]{1,2})\b", text)
        if m_fut and m_fut.group(1).upper() in {v[0] for v in _FUTURES_NAME_MAP.values()}:
            target_code = m_fut.group(1).upper()
            target_name = target_code

    # Check percentage change rule first (e.g., 涨幅超过 5% / 跌超 3%)
    m_pct = re.search(r"(涨|拉升|跌|回撤|下杀)[^0-9\-+]{0,6}([+-]?\d+(?:\.\d+)?)\s*%", text)
    if m_pct and target_code:
        is_up = m_pct.group(1) in {"涨", "拉升"}
        val = abs(float(m_pct.group(2)))
        return {
            "rule_kind": "change_pct_above" if is_up else "change_pct_below",
            "target_code": target_code,
            "target_name": target_name,
            "threshold": val if is_up else -val,
            "keyword": "",
        }

    # Check price level rule (e.g., 跌破 4000 / 站上 1500 / 高于 / 低于 / 到)
    m_px = re.search(
        r"(跌破|低于|下破|回踩到|回调到|不破|突破|站上|高于|上穿|涨到|触及)\s*([0-9]+(?:\.[0-9]+)?)",
        text,
    )
    if m_px and target_code:
        verb = m_px.group(1)
        px = float(m_px.group(2))
        if px <= 0:
            raise ValueError("目标价格须大于 0")
        is_below = verb in {"跌破", "低于", "下破", "回踩到", "回调到"}
        return {
            "rule_kind": "price_below" if is_below else "price_above",
            "target_code": target_code,
            "target_name": target_name,
            "threshold": px,
            "keyword": "",
        }

    # Otherwise treat as Radar / Circle Intel keyword watch!
    kw_clean = re.sub(
        r"^(帮我盯着|帮我关注|盯着|关注|当|如果|一旦|风向雷达|风向|圈内情报|消息|命中|出现|有关)\s*[：:]*",
        "",
        text,
    )
    kw_clean = re.sub(r"(的时候)?(请)?(发微信|推送|通知|提醒|叫)我.*$", "", kw_clean).strip(" ，。！？“”\"'")
    if len(kw_clean) < 2:
        kw_clean = target_name or text[:24]
    return {
        "rule_kind": "keyword_hit",
        "target_code": target_code or "RADAR",
        "target_name": f"关键词「{kw_clean[:20]}」",
        "threshold": 0.0,
        "keyword": kw_clean[:32],
    }


def _describe_watch_rule(r) -> str:
    kind = r["rule_kind"]
    name = r["target_name"] or r["target_code"]
    th = float(r["threshold"] or 0.0)
    if kind == "price_above":
        return f"{name} ({r['target_code']}) 价格 ≥ {th:g}"
    if kind == "price_below":
        return f"{name} ({r['target_code']}) 价格 ≤ {th:g}"
    if kind == "change_pct_above":
        return f"{name} ({r['target_code']}) 当日涨幅 ≥ +{abs(th):g}%"
    if kind == "change_pct_below":
        return f"{name} ({r['target_code']}) 当日跌幅 ≤ -{abs(th):g}%"
    return f"风向雷达 / 圈内情报命中「{r['keyword']}」"


def create_watchman_rule(owner: str, raw_text: str) -> dict[str, Any]:
    init_private_agent_db()
    spec = compile_watchman_sentence(raw_text)
    now_ts = int(time.time())
    rid = secrets.token_hex(10)
    with get_db() as db:
        cnt = db.execute(
            "SELECT COUNT(*) FROM user_watchman_rules WHERE username=? AND enabled=1", [owner]
        ).fetchone()[0]
        if int(cnt or 0) >= 25:
            raise ValueError("同时启用的盯盘守望规则最多 25 条，请先清理旧规则")
        db.execute(
            """
            INSERT INTO user_watchman_rules(
                id, username, raw_text, rule_kind, target_code, target_name, threshold, keyword, enabled, created_at
            ) VALUES (?,?,?,?,?,?,?,?,1,?)
            """,
            [
                rid,
                owner,
                str(raw_text).strip()[:240],
                spec["rule_kind"],
                spec["target_code"],
                spec["target_name"],
                spec["threshold"],
                spec["keyword"],
                now_ts,
            ],
        )
        row = db.execute("SELECT * FROM user_watchman_rules WHERE id=?", [rid]).fetchone()
    return _serialize_watch_row(row)


def _serialize_watch_row(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "raw_text": row["raw_text"],
        "rule_kind": row["rule_kind"],
        "description": _describe_watch_rule(row),
        "target_code": row["target_code"],
        "target_name": row["target_name"],
        "threshold": float(row["threshold"] or 0.0),
        "keyword": row["keyword"],
        "enabled": bool(row["enabled"]),
        "created_at": int(row["created_at"]),
        "last_checked_at": row["last_checked_at"],
        "last_observed": row["last_observed"] or "",
        "triggered_at": row["triggered_at"],
        "trigger_summary": row["trigger_summary"] or "",
        "push_delivered": bool(row["push_delivered"]),
    }


def list_watchman_rules(owner: str) -> list[dict[str, Any]]:
    init_private_agent_db()
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM user_watchman_rules WHERE username=? ORDER BY enabled DESC, created_at DESC LIMIT 50",
            [owner],
        ).fetchall()
    return [_serialize_watch_row(r) for r in rows]


def _deliver_private_watch_alert(owner: str, rule_desc: str, summary: str) -> bool | None:
    """Return the owner's delivery outcome, or None when no push was attempted."""
    attempted = False
    try:
        with get_db() as db:
            ch = db.execute(
                "SELECT provider, endpoint_secret, enabled, bark_level FROM user_radar_channels WHERE username=?",
                [owner],
            ).fetchone()
            pos = get_position_state_in_tx(db, owner)
        if not ch or not ch["enabled"] or not ch["endpoint_secret"]:
            return None
        pos_hint = (
            f"\n你的当前仓位底牌：{pos['position_pct']}%（{pos['tier_label']}）"
            if pos.get("configured")
            else ""
        )
        attempted = True
        ok, _status = event_radar.send_push_notification(
            str(ch["provider"]),
            str(ch["endpoint_secret"]),
            title=f"Prism 私人盯盘触发 · {rule_desc[:36]}",
            subtitle="个人守望条件已达成",
            body=f"{summary}{pos_hint}",
            bark_level=str(ch["bark_level"] or "timeSensitive"),
        )
        return bool(ok)
    except Exception as exc:
        log.warning("private_watchman_push_failed: %s", type(exc).__name__)
        return False if attempted else None


def evaluate_watchman_once(owner_filter: str | None = None) -> dict[str, int]:
    """0-token sweep across active watchman rules (owner-scoped when triggered by a user)."""
    init_private_agent_db()
    now_ts = int(time.time())
    with get_db() as db:
        if owner_filter:
            active_rows = db.execute(
                "SELECT * FROM user_watchman_rules WHERE username=? AND enabled=1 AND triggered_at IS NULL LIMIT 50",
                [owner_filter],
            ).fetchall()
        else:
            active_rows = db.execute(
                "SELECT * FROM user_watchman_rules WHERE enabled=1 AND triggered_at IS NULL LIMIT 200"
            ).fetchall()
    if not active_rows:
        return {"checked": 0, "triggered": 0}

    price_codes = list(
        {str(r["target_code"]) for r in active_rows if r["rule_kind"] != "keyword_hit" and r["target_code"]}
    )
    quotes = fetch_fast_quotes(price_codes) if price_codes else {}

    triggered_cnt = 0
    for r in active_rows:
        kind = r["rule_kind"]
        owner = str(r["username"])
        rid = str(r["id"])
        hit = False
        observed = ""
        summary = ""

        if kind in {"price_above", "price_below", "change_pct_above", "change_pct_below"}:
            q = quotes.get(str(r["target_code"]))
            if not q:
                continue
            px = float(q["price"])
            chg = float(q["change_pct"])
            nm = str(q.get("name") or r["target_name"] or r["target_code"])
            observed = f"{nm} 现价 {px} ({chg:+.2f}%)"
            th = float(r["threshold"])
            if kind == "price_above" and px >= th:
                hit = True
                summary = f"{nm} 最新价 {px}（当日 {chg:+.2f}%）已突破/站上设定阈值 {th:g}。"
            elif kind == "price_below" and px <= th:
                hit = True
                summary = f"{nm} 最新价 {px}（当日 {chg:+.2f}%）已触及/跌破设定阈值 {th:g}。"
            elif kind == "change_pct_above" and chg >= abs(th):
                hit = True
                summary = f"{nm} 当日涨幅达 {chg:+.2f}%（现价 {px}），超过设定阈值 +{abs(th):g}%。"
            elif kind == "change_pct_below" and chg <= -abs(th):
                hit = True
                summary = f"{nm} 当日跌幅达 {chg:+.2f}%（现价 {px}），触及设定阈值 -{abs(th):g}%。"
        elif kind == "keyword_hit":
            kw = str(r["keyword"] or "").strip()
            created_since = int(r["created_at"])
            if kw:
                with get_db() as db:
                    rad = db.execute(
                        "SELECT title, tier FROM radar_events WHERE created_at>=? AND (title LIKE ? OR body LIKE ?) ORDER BY created_at DESC LIMIT 1",
                        [created_since, f"%{kw}%", f"%{kw}%"],
                    ).fetchone()
                    intel = db.execute(
                        "SELECT headline FROM circle_intel_items WHERE created_at>=? AND (visibility='circle' OR author=?) AND raw_text LIKE ? ORDER BY created_at DESC LIMIT 1",
                        [created_since, owner, f"%{kw}%"],
                    ).fetchone()
                if rad:
                    hit = True
                    observed = f"风向[{rad['tier']}] {rad['title'][:32]}"
                    summary = f"风向雷达新快讯命中「{kw}」：[{rad['tier']}] {rad['title']}"
                elif intel:
                    hit = True
                    observed = f"圈内情报：{intel['headline'][:32]}"
                    summary = f"圈内新增情报命中「{kw}」：{intel['headline']}"
                else:
                    observed = "持续监听中"

        with get_db() as db:
            if hit:
                desc = _describe_watch_rule(r)
                pushed = _deliver_private_watch_alert(owner, desc, summary)
                if pushed is True:
                    background_monitor.record_streak_success(f"watchman_push:{owner}")
                elif pushed is False:
                    background_monitor.record_streak_failure(
                        f"watchman_push:{owner}",
                        threshold=3,
                        kind="server_push_delivery_failed",
                        component="push.watchman",
                        page="/api/private-agent/state",
                        message="Personal watchman push delivery failed",
                        context={"route": "/api/private-agent/state"},
                    )
                db.execute(
                    """
                    UPDATE user_watchman_rules
                    SET enabled=0, last_checked_at=?, last_observed=?, triggered_at=?, trigger_summary=?, push_delivered=?
                    WHERE id=?
                    """,
                    [now_ts, observed, now_ts, summary, 1 if pushed else 0, rid],
                )
                triggered_cnt += 1
            else:
                db.execute(
                    "UPDATE user_watchman_rules SET last_checked_at=?, last_observed=? WHERE id=?",
                    [now_ts, observed, rid],
                )
    return {"checked": len(active_rows), "triggered": triggered_cnt}


async def run_personal_watchman_loop(manager: Manager) -> None:
    """Cooperative 45-second 0-token personal sentinel loop."""
    cadence = 45
    init_private_agent_db()
    await asyncio.sleep(8)
    while True:
        try:
            lease = manager.admit("auxiliary", persist_required=False)
        except LifecycleError:
            await asyncio.sleep(5)
            continue
        try:
            with lease:
                result = await manager.run_blocking("auxiliary", evaluate_watchman_once)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("personal_watchman_loop_err: %s", type(exc).__name__)
            background_monitor.record_loop_failure(
                "personal_watchman",
                cadence_seconds=cadence,
                error=type(exc).__name__,
                page="/api/private-agent/state",
            )
        else:
            background_monitor.record_loop_success("personal_watchman", cadence_seconds=cadence, meta=result)
        await asyncio.sleep(cadence)


# ── HTTP Endpoints: Circle Intel (`/api/intel/*`) ──


class IntelCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    raw_text: str = Field(min_length=4, max_length=4000)
    visibility: IntelVisibility = "circle"
    anonymous: bool = False
    ttl_days: int | None = Field(default=None, ge=1, le=90)


@intel_router.get("/feed")
async def api_list_intel(
    owner: Owner,
    scope: str = "active",
    q: str = "",
    category: str = "",
    limit: int = 50,
):
    return await run_in_threadpool(
        list_visible_intel, owner, scope=scope, query=q, category=category, limit=limit
    )


@intel_router.post("")
async def api_create_intel(body: IntelCreateRequest, owner: Owner, request: Request):
    verify_csrf(request)
    if not check_rate_limit(f"intel_create:{owner}", max_req=20, window=60):
        raise HTTPException(429, "投喂过于频繁，请稍后再试")
    try:
        item = await run_in_threadpool(
            submit_circle_intel,
            owner,
            raw_text=body.raw_text,
            visibility=body.visibility,
            anonymous=body.anonymous,
            ttl_days=body.ttl_days,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"ok": True, "item": item}


# ── WeChat Dual-Track Inbound Engine (Pure-Stdlib FIPS-197 AES-256-CBC + Personal Webhook) ──

_INGEST_KEY_PATH_RE = re.compile(r"^/api/intel/ingest/[A-Za-z0-9_-]{20,64}$")
_WECOM_USERID_RE = re.compile(r"^[A-Za-z0-9._@-]{0,64}$")
_WECOM_SEEN_MSG_IDS: deque[str] = deque(maxlen=256)


def is_wechat_ingest_path(path: str) -> bool:
    """Exempt signed WeChat callbacks and URL-key webhooks from browser cookie CSRF."""
    return path in {"/api/intel/ingest/wecom", "/api/wechat/mp/callback"} or bool(
        _INGEST_KEY_PATH_RE.fullmatch(path or "")
    )


def _build_aes_tables() -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
    def xtime(a: int) -> int:
        return (((a << 1) ^ 0x1B) & 0xFF) if (a & 0x80) else (a << 1)

    def gf_mul(a: int, b: int) -> int:
        p = 0
        for _ in range(8):
            if b & 1:
                p ^= a
            a = xtime(a)
            b >>= 1
        return p

    sbox = [0] * 256
    inv_sbox = [0] * 256
    for x in range(256):
        inv = 0
        if x != 0:
            # x^254 in GF(2^8)
            acc = 1
            base = x
            exp = 254
            while exp:
                if exp & 1:
                    acc = gf_mul(acc, base)
                base = gf_mul(base, base)
                exp >>= 1
            inv = acc
        s = inv
        for shift in (1, 2, 3, 4):
            s ^= ((inv << shift) | (inv >> (8 - shift))) & 0xFF
        s ^= 0x63
        sbox[x] = s
        inv_sbox[s] = x
    xt = tuple(xtime(i) for i in range(256))
    return tuple(sbox), tuple(inv_sbox), xt


_AES_SBOX, _AES_INV_SBOX, _AES_XTIME = _build_aes_tables()
_AES_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40)


def _aes256_expand_key(key: bytes) -> list[bytes]:
    if len(key) != 32:
        raise ValueError("AES-256 key must be 32 bytes")
    w: list[list[int]] = [list(key[4 * i : 4 * i + 4]) for i in range(8)]
    for i in range(8, 60):
        temp = list(w[i - 1])
        if i % 8 == 0:
            temp = [
                _AES_SBOX[temp[1]] ^ _AES_RCON[i // 8 - 1],
                _AES_SBOX[temp[2]],
                _AES_SBOX[temp[3]],
                _AES_SBOX[temp[0]],
            ]
        elif i % 8 == 4:
            temp = [_AES_SBOX[b] for b in temp]
        w.append([w[i - 8][j] ^ temp[j] for j in range(4)])
    return [b"".join(bytes(w[4 * r + k]) for k in range(4)) for r in range(15)]


def _aes_mix_columns(s: list[int]) -> None:
    xt = _AES_XTIME
    for c in range(0, 16, 4):
        a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
        t = a0 ^ a1 ^ a2 ^ a3
        s[c] = a0 ^ t ^ xt[a0 ^ a1]
        s[c + 1] = a1 ^ t ^ xt[a1 ^ a2]
        s[c + 2] = a2 ^ t ^ xt[a2 ^ a3]
        s[c + 3] = a3 ^ t ^ xt[a3 ^ a0]


def _aes_inv_mix_columns(s: list[int]) -> None:
    xt = _AES_XTIME
    for c in range(0, 16, 4):
        u = xt[xt[s[c] ^ s[c + 2]]]
        v = xt[xt[s[c + 1] ^ s[c + 3]]]
        s[c] ^= u
        s[c + 1] ^= v
        s[c + 2] ^= u
        s[c + 3] ^= v
    _aes_mix_columns(s)


def _aes256_encrypt_block(blk: bytes, rks: list[bytes]) -> bytes:
    sb = _AES_SBOX
    rk0 = rks[0]
    s = [blk[i] ^ rk0[i] for i in range(16)]
    for r in range(1, 14):
        s = [sb[b] for b in s]
        s[1], s[5], s[9], s[13] = s[5], s[9], s[13], s[1]
        s[2], s[6], s[10], s[14] = s[10], s[14], s[2], s[6]
        s[3], s[7], s[11], s[15] = s[15], s[3], s[7], s[11]
        _aes_mix_columns(s)
        rk = rks[r]
        for i in range(16):
            s[i] ^= rk[i]
    s = [sb[b] for b in s]
    s[1], s[5], s[9], s[13] = s[5], s[9], s[13], s[1]
    s[2], s[6], s[10], s[14] = s[10], s[14], s[2], s[6]
    s[3], s[7], s[11], s[15] = s[15], s[3], s[7], s[11]
    rk14 = rks[14]
    return bytes(s[i] ^ rk14[i] for i in range(16))


def _aes256_decrypt_block(blk: bytes, rks: list[bytes]) -> bytes:
    isb = _AES_INV_SBOX
    rk14 = rks[14]
    s = [blk[i] ^ rk14[i] for i in range(16)]
    for r in range(13, 0, -1):
        s[1], s[5], s[9], s[13] = s[13], s[1], s[5], s[9]
        s[2], s[6], s[10], s[14] = s[10], s[14], s[2], s[6]
        s[3], s[7], s[11], s[15] = s[7], s[11], s[15], s[3]
        s = [isb[b] for b in s]
        rk = rks[r]
        for i in range(16):
            s[i] ^= rk[i]
        _aes_inv_mix_columns(s)
    s[1], s[5], s[9], s[13] = s[13], s[1], s[5], s[9]
    s[2], s[6], s[10], s[14] = s[10], s[14], s[2], s[6]
    s[3], s[7], s[11], s[15] = s[7], s[11], s[15], s[3]
    s = [isb[b] for b in s]
    rk0 = rks[0]
    return bytes(s[i] ^ rk0[i] for i in range(16))


def _aes256_cbc_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    if len(data) % 16 != 0:
        raise ValueError("plaintext must be 16-byte aligned")
    rks = _aes256_expand_key(key)
    prev = iv
    out = bytearray()
    for off in range(0, len(data), 16):
        xored = bytes(data[off + i] ^ prev[i] for i in range(16))
        enc = _aes256_encrypt_block(xored, rks)
        out.extend(enc)
        prev = enc
    return bytes(out)


def _aes256_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    if not ciphertext or len(ciphertext) % 16 != 0:
        raise ValueError("invalid ciphertext length")
    rks = _aes256_expand_key(key)
    prev = iv
    out = bytearray()
    for off in range(0, len(ciphertext), 16):
        blk = ciphertext[off : off + 16]
        dec = _aes256_decrypt_block(blk, rks)
        out.extend(dec[i] ^ prev[i] for i in range(16))
        prev = blk
    return bytes(out)


class WeComMsgCrypt:
    """Official Enterprise WeChat (WeCom) WXBizMsgCrypt protocol using stdlib AES-256-CBC."""

    def __init__(self, corp_id: str, callback_secret: str, encoding_aes_key: str) -> None:
        raw_aes = encoding_aes_key.strip()
        if len(raw_aes) != 43:
            raise ValueError("EncodingAESKey 必须为 43 位字符")
        try:
            aes_key = base64.b64decode(raw_aes + "=", validate=True)
        except Exception as exc:
            raise ValueError("EncodingAESKey Base64 格式无效") from exc
        if len(aes_key) != 32:
            raise ValueError("EncodingAESKey 解码长度异常")
        self.corp_id = corp_id.strip()
        self.callback_secret = callback_secret.strip()
        self.aes_key = aes_key
        self.iv = aes_key[:16]

    def signature(self, timestamp: str, nonce: str, encrypted: str) -> str:
        parts = sorted([self.callback_secret, str(timestamp), str(nonce), str(encrypted)])
        return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()

    def _decrypt_payload(self, encrypted_b64: str) -> bytes:
        cipher = base64.b64decode(encrypted_b64)
        padded = _aes256_cbc_decrypt(cipher, self.aes_key, self.iv)
        pad_len = padded[-1]
        if pad_len < 1 or pad_len > 32 or padded[-pad_len:] != bytes([pad_len]) * pad_len:
            raise ValueError("invalid_pkcs7_padding")
        plain = padded[:-pad_len]
        if len(plain) < 20:
            raise ValueError("payload_too_short")
        msg_len = struct.unpack("!I", plain[16:20])[0]
        if 20 + msg_len > len(plain):
            raise ValueError("invalid_msg_length")
        msg = plain[20 : 20 + msg_len]
        recv_id = plain[20 + msg_len :].decode("utf-8", errors="strict")
        if self.corp_id and recv_id != self.corp_id:
            raise ValueError("corp_id_mismatch")
        return msg

    def _encrypt_payload(self, msg_bytes: bytes) -> str:
        corp_bytes = self.corp_id.encode("utf-8")
        raw = secrets.token_bytes(16) + struct.pack("!I", len(msg_bytes)) + msg_bytes + corp_bytes
        pad_len = 32 - (len(raw) % 32)
        padded = raw + bytes([pad_len]) * pad_len
        cipher = _aes256_cbc_encrypt(padded, self.aes_key, self.iv)
        return base64.b64encode(cipher).decode("ascii")

    def verify_url(self, msg_signature: str, timestamp: str, nonce: str, echostr: str) -> str:
        expected = self.signature(timestamp, nonce, echostr)
        if not hmac.compare_digest(expected, str(msg_signature or "")):
            raise ValueError("signature_mismatch")
        return self._decrypt_payload(echostr).decode("utf-8")

    def decrypt_xml(self, msg_signature: str, timestamp: str, nonce: str, raw_xml: bytes) -> dict[str, str]:
        if len(raw_xml) > 65536:
            raise ValueError("xml_too_large")
        upper = raw_xml.upper()
        if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
            raise ValueError("xxe_rejected")
        outer = ET.fromstring(raw_xml.decode("utf-8"))
        enc_node = outer.find("Encrypt")
        if enc_node is None or not (enc_node.text or "").strip():
            raise ValueError("missing_encrypt_field")
        enc_text = enc_node.text.strip()
        expected = self.signature(timestamp, nonce, enc_text)
        if not hmac.compare_digest(expected, str(msg_signature or "")):
            raise ValueError("signature_mismatch")
        inner_bytes = self._decrypt_payload(enc_text)
        if b"<!DOCTYPE" in inner_bytes.upper() or b"<!ENTITY" in inner_bytes.upper():
            raise ValueError("xxe_rejected")
        inner = ET.fromstring(inner_bytes.decode("utf-8"))
        return {child.tag: (child.text or "").strip() for child in inner}

    def encrypt_reply_xml(
        self,
        to_user: str,
        from_user: str,
        content: str,
        *,
        nonce: str | None = None,
        timestamp: str | None = None,
    ) -> str:
        ts = str(timestamp or int(time.time()))
        nc = str(nonce or secrets.token_hex(8))

        def cdata(val: str) -> str:
            return str(val or "").replace("]]>", "]]]]><![CDATA[>")

        reply_plain = (
            "<xml>"
            f"<ToUserName><![CDATA[{cdata(to_user)}]]></ToUserName>"
            f"<FromUserName><![CDATA[{cdata(from_user)}]]></FromUserName>"
            f"<CreateTime>{ts}</CreateTime>"
            "<MsgType><![CDATA[text]]></MsgType>"
            f"<Content><![CDATA[{cdata(content)}]]></Content>"
            "</xml>"
        ).encode()
        enc = self._encrypt_payload(reply_plain)
        sig = self.signature(ts, nc, enc)
        return (
            "<xml>"
            f"<Encrypt><![CDATA[{enc}]]></Encrypt>"
            f"<MsgSignature><![CDATA[{sig}]]></MsgSignature>"
            f"<TimeStamp>{ts}</TimeStamp>"
            f"<Nonce><![CDATA[{nc}]]></Nonce>"
            "</xml>"
        )


def _load_wecom_callback_runtime() -> dict[str, Any]:
    init_private_agent_db()
    with get_db() as db:
        row = db.execute("SELECT * FROM wecom_callback_settings WHERE id=1").fetchone()
    if row and (row["corp_id"] or row["callback_secret"] or row["encoding_aes_key"]):
        corp_id = str(row["corp_id"] or "").strip()
        cb_sec = str(row["callback_secret"] or "").strip()
        aes_key = str(row["encoding_aes_key"] or "").strip()
        enabled = bool(row["enabled"])
        configured = bool(corp_id and cb_sec and len(aes_key) == 43)
        return {
            "enabled": enabled and configured,
            "configured": configured,
            "corp_id": corp_id,
            "callback_secret": cb_sec,
            "encoding_aes_key": aes_key,
            "source": "database",
            "updated_at": int(row["updated_at"] or 0),
        }
    corp_id = os.environ.get("PRISM_WECOM_CORP_ID", "").strip()
    cb_sec = os.environ.get("PRISM_WECOM_CALLBACK_TOKEN", "").strip()
    aes_key = os.environ.get("PRISM_WECOM_ENCODING_AES_KEY", "").strip()
    configured = bool(corp_id and cb_sec and len(aes_key) == 43)
    return {
        "enabled": configured,
        "configured": configured,
        "corp_id": corp_id,
        "callback_secret": cb_sec,
        "encoding_aes_key": aes_key,
        "source": "env" if configured else "unconfigured",
        "updated_at": 0,
    }


def _ensure_user_wechat_ingest(username: str) -> dict[str, Any]:
    init_private_agent_db()
    now_ts = int(time.time())
    with get_db() as db:
        row = db.execute("SELECT * FROM user_wechat_ingest WHERE username=?", [username]).fetchone()
        if not row:
            new_key = secrets.token_urlsafe(24)
            db.execute(
                """
                INSERT INTO user_wechat_ingest(username, ingest_key, default_mode, wecom_userid, ingest_count, updated_at)
                VALUES (?,?,?,?,0,?)
                """,
                [username, new_key, "circle_anon", "", now_ts],
            )
            row = db.execute("SELECT * FROM user_wechat_ingest WHERE username=?", [username]).fetchone()
    rt = _load_wecom_callback_runtime()
    return {
        "ingest_key": str(row["ingest_key"]),
        "ingest_path": f"/api/intel/ingest/{row['ingest_key']}",
        "default_mode": str(row["default_mode"] or "circle_anon"),
        "default_mode_label": _INGEST_MODE_LABELS.get(
            str(row["default_mode"] or "circle_anon"), "圈内共享·匿名"
        ),
        "wecom_userid": str(row["wecom_userid"] or ""),
        "ingest_count": int(row["ingest_count"] or 0),
        "last_ingest_at": row["last_ingest_at"],
        "wecom_gateway_ready": bool(rt["enabled"]),
    }


def _format_wechat_ingest_receipt(item: dict[str, Any], mode_label: str) -> str:
    mc = item.get("market_check") or {}
    badge = str(mc.get("badge") or "已登记时点")
    tks = "、".join((item.get("tickers") or [])[:4])
    lines = [
        f"✓ 已入库 [{mode_label}]",
        f"提炼：{item.get('headline') or ''}",
    ]
    if tks:
        lines.append(f"关联：{tks}")
    lines.append(f"体检：{badge}")
    lines.append(f"保鲜：{item.get('ttl_days')}天（开头加 #私 存私密，#实名 署名分享）")
    return "\n".join(lines)


class UserWechatConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    default_mode: WechatDefaultMode = "circle_anon"
    wecom_userid: str = Field(default="", max_length=64)


class AdminWeComCallbackUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: bool = True
    corp_id: str = Field(default="", max_length=64)
    callback_secret: str | None = Field(default=None, max_length=128)
    encoding_aes_key: str | None = Field(default=None, max_length=64)


@intel_router.get("/wechat-config")
async def api_get_wechat_config(owner: Owner):
    return await run_in_threadpool(_ensure_user_wechat_ingest, owner)


@intel_router.put("/wechat-config")
async def api_save_wechat_config(body: UserWechatConfigUpdate, owner: Owner, request: Request):
    verify_csrf(request)
    if not _WECOM_USERID_RE.fullmatch(body.wecom_userid):
        raise HTTPException(422, "企业微信 UserID 仅支持字母、数字、点、下划线、@ 或短横线")

    def _save():
        _ensure_user_wechat_ingest(owner)
        now_ts = int(time.time())
        with get_db() as db:
            if body.wecom_userid:
                conflict = db.execute(
                    "SELECT username FROM user_wechat_ingest WHERE lower(wecom_userid)=lower(?) AND username!=?",
                    [body.wecom_userid, owner],
                ).fetchone()
                if conflict:
                    raise HTTPException(409, "该企业微信 UserID 已被其他账号绑定")
            db.execute(
                "UPDATE user_wechat_ingest SET default_mode=?, wecom_userid=?, updated_at=? WHERE username=?",
                [body.default_mode, body.wecom_userid, now_ts, owner],
            )
        return _ensure_user_wechat_ingest(owner)

    cfg = await run_in_threadpool(_save)
    return {"ok": True, "config": cfg}


@intel_router.post("/wechat-config/rotate")
async def api_rotate_wechat_key(owner: Owner, request: Request):
    verify_csrf(request)

    def _rotate():
        _ensure_user_wechat_ingest(owner)
        new_key = secrets.token_urlsafe(24)
        now_ts = int(time.time())
        with get_db() as db:
            db.execute(
                "UPDATE user_wechat_ingest SET ingest_key=?, updated_at=? WHERE username=?",
                [new_key, now_ts, owner],
            )
        return _ensure_user_wechat_ingest(owner)

    cfg = await run_in_threadpool(_rotate)
    return {"ok": True, "config": cfg}


@intel_router.get("/ingest/wecom")
async def api_wecom_verify_url(
    msg_signature: str = "",
    timestamp: str = "",
    nonce: str = "",
    echostr: str = "",
):
    rt = await run_in_threadpool(_load_wecom_callback_runtime)
    if not rt["enabled"]:
        raise HTTPException(503, "企业微信回调尚未在后台启用")
    try:
        crypt = WeComMsgCrypt(rt["corp_id"], rt["callback_secret"], rt["encoding_aes_key"])
        plain_echo = crypt.verify_url(msg_signature, timestamp, nonce, echostr)
    except ValueError as exc:
        raise HTTPException(403, f"企微回调签名核验未通过 ({exc})") from None
    return Response(content=plain_echo, media_type="text/plain; charset=utf-8")


@intel_router.post("/ingest/wecom")
async def api_wecom_receive_msg(
    request: Request,
    msg_signature: str = "",
    timestamp: str = "",
    nonce: str = "",
):
    rt = await run_in_threadpool(_load_wecom_callback_runtime)
    if not rt["enabled"]:
        raise HTTPException(503, "企业微信回调尚未在后台启用")
    raw_body = await request.body()
    try:
        crypt = WeComMsgCrypt(rt["corp_id"], rt["callback_secret"], rt["encoding_aes_key"])
        fields = crypt.decrypt_xml(msg_signature, timestamp, nonce, raw_body)
    except ValueError as exc:
        raise HTTPException(403, f"企微消息解密未通过 ({exc})") from None

    msg_id = fields.get("MsgId") or ""
    if msg_id:
        if msg_id in _WECOM_SEEN_MSG_IDS:
            return Response(content="success", media_type="text/plain; charset=utf-8")
        _WECOM_SEEN_MSG_IDS.append(msg_id)

    from_wx = fields.get("FromUserName") or ""
    to_corp = fields.get("ToUserName") or rt["corp_id"]
    msg_type = (fields.get("MsgType") or "").lower()

    if msg_type == "event":
        return Response(content="success", media_type="text/plain; charset=utf-8")

    def _process_wecom() -> str:
        init_private_agent_db()
        with get_db() as db:
            urow = db.execute(
                """
                SELECT w.username, w.default_mode
                FROM user_wechat_ingest w
                JOIN users u ON u.username = w.username
                WHERE lower(w.wecom_userid) = lower(?) AND w.wecom_userid != '' AND u.disabled_at IS NULL
                """,
                [from_wx],
            ).fetchone()
        if not urow:
            return (
                "尚未绑定 Prism 账号。\n"
                f"请打开 Prism「圈内情报 → 微信传入」，在企业微信 UserID 栏填入：{from_wx} 保存后即可直接转发入库。"
            )
        owner_name = str(urow["username"])
        def_mode: WechatDefaultMode = (
            urow["default_mode"] if urow["default_mode"] in _INGEST_MODE_LABELS else "circle_anon"
        )
        if not check_rate_limit(f"intel_wecom:{owner_name}", max_req=25, window=60):
            return "投递过于频繁，请稍后再试。"

        if msg_type == "text":
            raw_content = fields.get("Content") or ""
        elif msg_type == "link":
            parts = [fields.get("Title") or "", fields.get("Description") or "", fields.get("Url") or ""]
            raw_content = "\n".join(p for p in parts if p)
        else:
            return "暂仅支持转发文字或图文链接消息；若是聊天记录，建议复制文字后直接发送。"

        spec = parse_wechat_ingest_directives(raw_content, default_mode=def_mode)
        if len(spec["text"]) < 4:
            return "消息有效文字不足 4 个字，未入库。"
        item = submit_circle_intel(
            owner_name,
            raw_text=spec["text"],
            visibility=spec["visibility"],
            anonymous=spec["anonymous"],
            ttl_days=spec["ttl_days"],
            fetch_live=True,
            source_channel="wecom_bot",
        )
        now_ts = int(time.time())
        with get_db() as db:
            db.execute(
                "UPDATE user_wechat_ingest SET ingest_count=ingest_count+1, last_ingest_at=?, updated_at=? WHERE username=?",
                [now_ts, now_ts, owner_name],
            )
        return _format_wechat_ingest_receipt(item, spec["mode_label"])

    reply_text = await run_in_threadpool(_process_wecom)
    reply_xml = crypt.encrypt_reply_xml(from_wx, to_corp, reply_text)
    return Response(content=reply_xml, media_type="application/xml; charset=utf-8")


@intel_router.post("/ingest/{ingest_key}")
async def api_webhook_ingest_intel(ingest_key: str, request: Request):
    """Cookie-free personal webhook for iOS Shortcuts / Android Share / IM relays."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", ingest_key or ""):
        raise HTTPException(404, "投递口令无效")

    ctype = (request.headers.get("content-type") or "").lower()
    raw_text = ""
    override_vis: str | None = None
    if "application/json" in ctype:
        payload = await request.json()
        if isinstance(payload, dict):
            raw_text = str(
                payload.get("text")
                or payload.get("raw_text")
                or payload.get("content")
                or payload.get("message")
                or ""
            )
            if payload.get("mode") in _INGEST_MODE_LABELS:
                override_vis = str(payload["mode"])
    elif "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
        form = await request.form()
        raw_text = str(form.get("text") or form.get("raw_text") or form.get("content") or "")
    else:
        body_bytes = await request.body()
        if len(body_bytes) > 65536:
            raise HTTPException(413, "请求体过大")
        decoded = body_bytes.decode("utf-8", errors="replace").strip()
        if decoded.startswith("{") and decoded.endswith("}"):
            with suppress(Exception):
                obj = json.loads(decoded)
                if isinstance(obj, dict):
                    raw_text = str(obj.get("text") or obj.get("raw_text") or obj.get("content") or "")
        if not raw_text:
            raw_text = decoded

    if not raw_text.strip():
        raw_text = str(request.query_params.get("text") or "")

    def _ingest():
        init_private_agent_db()
        with get_db() as db:
            urow = db.execute(
                """
                SELECT w.username, w.default_mode
                FROM user_wechat_ingest w
                JOIN users u ON u.username = w.username
                WHERE w.ingest_key = ? AND u.disabled_at IS NULL
                """,
                [ingest_key],
            ).fetchone()
        if not urow:
            raise HTTPException(401, "投递口令不存在或已失效，请在工作台重新复制")
        owner_name = str(urow["username"])
        if not check_rate_limit(f"intel_ingest:{owner_name}", max_req=25, window=60):
            raise HTTPException(429, "投递过于频繁，请稍后再试")
        base_mode: WechatDefaultMode = (
            override_vis  # type: ignore[assignment]
            if override_vis in _INGEST_MODE_LABELS
            else (urow["default_mode"] if urow["default_mode"] in _INGEST_MODE_LABELS else "circle_anon")
        )
        spec = parse_wechat_ingest_directives(raw_text, default_mode=base_mode)
        if len(spec["text"]) < 4:
            raise HTTPException(422, "请提供至少 4 个字的有效情报内容")
        item = submit_circle_intel(
            owner_name,
            raw_text=spec["text"],
            visibility=spec["visibility"],
            anonymous=spec["anonymous"],
            ttl_days=spec["ttl_days"],
            fetch_live=True,
            source_channel="wechat_webhook",
        )
        now_ts = int(time.time())
        with get_db() as db:
            db.execute(
                "UPDATE user_wechat_ingest SET ingest_count=ingest_count+1, last_ingest_at=?, updated_at=? WHERE username=?",
                [now_ts, now_ts, owner_name],
            )
        receipt = _format_wechat_ingest_receipt(item, spec["mode_label"])
        return {
            "ok": True,
            "mode": spec["mode"],
            "mode_label": spec["mode_label"],
            "reply_text": receipt,
            "item": item,
        }

    return await run_in_threadpool(_ingest)


def _mask_mid(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 6:
        return s[:2] + "***"
    return s[:3] + "••••" + s[-3:]


@private_admin_router.get("/wecom-callback")
async def api_admin_get_wecom_callback(_admin: Annotated[str, Depends(require_admin)]):
    rt = await run_in_threadpool(_load_wecom_callback_runtime)
    return {
        "enabled": rt["enabled"],
        "configured": rt["configured"],
        "corp_id": rt["corp_id"],
        "corp_id_masked": _mask_mid(rt["corp_id"]),
        "has_callback_secret": bool(rt["callback_secret"]),
        "has_encoding_aes_key": len(rt["encoding_aes_key"]) == 43,
        "source": rt["source"],
        "callback_path": "/api/intel/ingest/wecom",
        "updated_at": rt["updated_at"],
    }


@private_admin_router.put("/wecom-callback")
async def api_admin_save_wecom_callback(
    body: AdminWeComCallbackUpdate,
    _admin: Annotated[str, Depends(require_admin)],
    request: Request,
):
    verify_csrf(request)

    def _save_admin():
        init_private_agent_db()
        cur = _load_wecom_callback_runtime()
        corp_id = body.corp_id.strip() or cur["corp_id"]
        cb_sec = (body.callback_secret.strip() if body.callback_secret else "") or cur["callback_secret"]
        aes_key = (body.encoding_aes_key.strip() if body.encoding_aes_key else "") or cur["encoding_aes_key"]
        if body.enabled:
            if not corp_id or not cb_sec or not aes_key:
                raise HTTPException(422, "启用企业微信回调须完整填写 CorpID、Token 与 43 位 EncodingAESKey")
            try:
                WeComMsgCrypt(corp_id, cb_sec, aes_key)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        now_ts = int(time.time())
        with get_db() as db:
            db.execute(
                """
                INSERT INTO wecom_callback_settings(id, enabled, corp_id, callback_secret, encoding_aes_key, updated_at)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    enabled=excluded.enabled,
                    corp_id=excluded.corp_id,
                    callback_secret=excluded.callback_secret,
                    encoding_aes_key=excluded.encoding_aes_key,
                    updated_at=excluded.updated_at
                """,
                [1 if body.enabled else 0, corp_id, cb_sec, aes_key, now_ts],
            )
        return _load_wecom_callback_runtime()

    rt = await run_in_threadpool(_save_admin)
    return {
        "ok": True,
        "enabled": rt["enabled"],
        "configured": rt["configured"],
        "corp_id": rt["corp_id"],
        "has_callback_secret": bool(rt["callback_secret"]),
        "has_encoding_aes_key": len(rt["encoding_aes_key"]) == 43,
        "callback_path": "/api/intel/ingest/wecom",
        "updated_at": rt["updated_at"],
    }


@intel_router.post("/{intel_id}/endorse")
async def api_endorse_intel(intel_id: str, owner: Owner, request: Request):
    verify_csrf(request)
    init_private_agent_db()
    now_ts = int(time.time())
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM circle_intel_items WHERE id=? AND (visibility='circle' OR author=?)",
            [intel_id, owner],
        ).fetchone()
        if not row:
            raise HTTPException(404, "情报不存在或无权操作")
        upvotes: list[str] = _jload(row["upvotes_json"], [])
        if owner in upvotes:
            upvotes.remove(owner)
        else:
            upvotes.append(owner)
        db.execute(
            "UPDATE circle_intel_items SET upvotes_json=? WHERE id=?",
            [_jdump(upvotes), intel_id],
        )
        updated = db.execute("SELECT * FROM circle_intel_items WHERE id=?", [intel_id]).fetchone()
        cred_map = _author_credibility_map(db)
    return {"ok": True, "item": _serialize_intel_row(updated, owner, cred_map, now_ts)}


@intel_router.post("/{intel_id}/reconcile")
async def api_reconcile_intel(intel_id: str, owner: Owner, request: Request):
    verify_csrf(request)
    item = await run_in_threadpool(reconcile_intel_item, intel_id, owner)
    return {"ok": True, "item": item}


@intel_router.delete("/{intel_id}")
async def api_delete_intel(intel_id: str, owner: Owner, request: Request):
    verify_csrf(request)
    init_private_agent_db()
    with get_db() as db:
        row = db.execute(
            "SELECT author, visibility FROM circle_intel_items WHERE id=?", [intel_id]
        ).fetchone()
        if not row:
            raise HTTPException(404, "情报不存在")
        can_del = str(row["author"]) == owner or (row["visibility"] == "circle" and is_admin_user(owner))
        if not can_del:
            raise HTTPException(403, "只能删除本人发布的情报")
        db.execute("DELETE FROM circle_intel_items WHERE id=?", [intel_id])
    return {"ok": True}


# ── HTTP Endpoints: Private Personal Agent (`/api/private-agent/*`) ──


class WatchmanCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    raw_text: str = Field(min_length=3, max_length=240)


class UserPrivatePushRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: PushProviderLiteral
    secret: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    bark_level: str = Field(default="timeSensitive", max_length=32)


@private_router.get("/hub")
async def api_get_private_agent_hub(owner: Owner):
    """Return strictly owner-scoped position state, watchman rules, and personal push settings."""

    def _load():
        init_private_agent_db()
        with get_db() as db:
            pos = get_position_state_in_tx(db, owner)
        rules = list_watchman_rules(owner)
        push_cfg = event_radar.get_user_push_config(owner)
        providers = event_radar.list_push_providers()
        return {
            "position_state": pos,
            "watchman_rules": rules,
            "push": push_cfg,
            "push_providers": providers,
        }

    return await run_in_threadpool(_load)


@private_router.put("/state")
async def api_save_position_state(body: PositionStateUpdate, owner: Owner, request: Request):
    verify_csrf(request)
    state = await run_in_threadpool(save_position_state, owner, body)
    return {"ok": True, "position_state": state}


@private_router.post("/watchman")
async def api_create_watchman(body: WatchmanCreateRequest, owner: Owner, request: Request):
    verify_csrf(request)
    try:
        rule = await run_in_threadpool(create_watchman_rule, owner, body.raw_text)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"ok": True, "rule": rule, "rules": await run_in_threadpool(list_watchman_rules, owner)}


@private_router.post("/watchman/check-now")
async def api_check_watchman_now(owner: Owner, request: Request):
    verify_csrf(request)
    summary = await run_in_threadpool(evaluate_watchman_once, owner)
    return {"ok": True, "summary": summary, "rules": await run_in_threadpool(list_watchman_rules, owner)}


@private_router.delete("/watchman/{rule_id}")
async def api_delete_watchman(rule_id: str, owner: Owner, request: Request):
    verify_csrf(request)
    init_private_agent_db()
    with get_db() as db:
        cur = db.execute("DELETE FROM user_watchman_rules WHERE id=? AND username=?", [rule_id, owner])
    if not cur.rowcount:
        raise HTTPException(404, "盯盘规则不存在")
    return {"ok": True}


@private_router.put("/push")
async def api_save_private_push(body: UserPrivatePushRequest, owner: Owner, request: Request):
    verify_csrf(request)
    if body.provider == "wechat_mp" and body.secret:
        raise HTTPException(422, "请通过微信扫码或发送绑定码来绑定个人微信")
    try:
        cfg = await run_in_threadpool(
            event_radar.save_user_push_config,
            owner,
            provider=body.provider,
            secret=body.secret,
            enabled=body.enabled,
            min_tier="T0",
            bark_level=body.bark_level,
            notify_watchlist=True,
        )
    except ValueError as exc:
        code = str(exc)
        msg_map = {
            "empty_push_secret": "请填写完整的个人推送凭证或 Webhook 链接",
            "unsupported_push_provider": "不支持该推送通道",
            "invalid_bark_level": "推送模式参数无效",
        }
        raise HTTPException(422, msg_map.get(code, f"推送配置校验未通过（{code}）")) from None
    return {"ok": True, "push": cfg}


@private_router.post("/push/test")
async def api_test_private_push(owner: Owner, request: Request):
    verify_csrf(request)

    def _send():
        with get_db() as db:
            row = db.execute(
                "SELECT provider, endpoint_secret, bark_level FROM user_radar_channels WHERE username=?",
                [owner],
            ).fetchone()
        if not row or not row["endpoint_secret"]:
            raise ValueError("尚未保存个人推送凭证")
        ok, status = event_radar.send_push_notification(
            str(row["provider"]),
            str(row["endpoint_secret"]),
            title="Prism 私人助理 · 通道连通测试",
            subtitle=f"专属账号：{owner}",
            body="你的私人盯盘守望通道已连通！当设定的价格、涨跌幅或情报关键词触发时，将第一时间推送至本设备。",
            bark_level=str(row["bark_level"] or "timeSensitive"),
        )
        if not ok:
            raise ValueError(f"发送未成功：{status}")
        return status

    try:
        st = await run_in_threadpool(_send)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"ok": True, "status": st}
