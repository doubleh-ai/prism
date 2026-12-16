"""Indicator API: translate, per-user library CRUD, evaluate, scan."""

import asyncio
import json
import logging
import math
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from ..auth import require_active_account, require_auth
from ..billing_ops import get_user_features, require_user_feature
from ..config import RATE_EXPLAIN_PER_MIN
from ..database import check_rate_limit, get_db
from ..work_lifecycle import get_manager
from . import scanner
from .dsl import (
    DSLError,
    MissingData,
    evaluate,
    is_signal,
    uses_barslast,
    uses_quant_pro_dsl,
    uses_turnover_rate,
    validate,
)
from .metadata import enrich_indicator
from .models import (
    EvalRequest,
    IndicatorCreate,
    IndicatorUpdate,
    ScanOwnership,
    ScanRequest,
    TranslateRequest,
)
from .translator import translate

log = logging.getLogger("prism.indicators")
router = APIRouter(prefix="/api/indicators")


def _param(key, label, value, min_v, max_v, step=1, unit=""):
    return {
        "key": key,
        "label": label,
        "value": value,
        "min": min_v,
        "max": max_v,
        "step": step,
        "unit": unit,
    }


def _default_plan(kind="signal"):
    return {
        "universe": "watchlist",
        "period": "1d",
        "lookback": 120,
        "trigger_window": 5,
        "combine": "all",
        "score": "recent_signal" if kind == "signal" else "latest_value",
        "direction": "desc",
        "markets": ["SH", "SZ", "BJ"],
        "boards": ["main", "gem", "star", "bse"],
        "exclude_st": True,
        "min_turnover": 0,
        "max_results": 100,
        "steps": ["当前 K 线验证", "自选股最近 5 根 K 线扫描", "结合流动性和基本面复核"],
        "risk_controls": ["避免只看单一技术信号", "异常停牌或无量数据需要人工复核"],
    }


def _default_visual(kind="signal", color=None):
    return {
        "style": "signal_track" if kind == "signal" else "overlay",
        "color": color or ("#22c55e" if kind == "signal" else "#60a5fa"),
        "marker": "▲" if kind == "signal" else "",
        "track": kind == "signal",
        "zone": False,
    }


INDICATOR_SEED_VERSION = 2
MAX_INDICATORS_PER_USER = 100


BUILTIN = [
    {
        "name": scanner.FREE_SCAN_INDICATOR_NAME,
        "kind": "signal",
        "description": "不预设均线交叉门槛，直接按选股面板勾选的「成交量在5日线之上 / 换手率区间 / 量比区间 / 高低位」筛选全市场",
        "dsl": scanner.FREE_SCAN_INDICATOR_DSL,
        "params": {"items": []},
        "plan": dict(
            _default_plan("signal"),
            universe="market",
            lookback=120,
            trigger_window=1,
        ),
        "visual": _default_visual("signal", "#d6332f"),
        "seed_version": 2,
    },
    {
        "name": "量价启动严选(换手>6%·量比2.8-3.8·量上5日线)",
        "kind": "signal",
        "description": "成交量在 5 日均量线之上，且换手率 > 6%、量比介于 2.8~3.8（启动共振择机信号）",
        "dsl": {
            "and": [
                {
                    "and": [
                        {"gt": [{"vol": 0}, {"ma_vol": {"param": ["mavol_window", 5]}}]},
                        {"gt": [{"turnover_rate": 0}, {"param": ["turnover_min", 6]}]},
                    ]
                },
                {
                    "and": [
                        {
                            "ge": [
                                {"vol_ratio": {"param": ["mavol_window", 5]}},
                                {"param": ["vol_ratio_min", 2.8]},
                            ]
                        },
                        {
                            "le": [
                                {"vol_ratio": {"param": ["mavol_window", 5]}},
                                {"param": ["vol_ratio_max", 3.8]},
                            ]
                        },
                    ]
                },
            ]
        },
        "params": {
            "items": [
                _param("mavol_window", "均量周期", 5, 2, 60, 1, "日"),
                _param("turnover_min", "换手率下限", 6, 0.5, 50, 0.5, "%"),
                _param("vol_ratio_min", "量比下限", 2.8, 0.5, 15, 0.1, "x"),
                _param("vol_ratio_max", "量比上限", 3.8, 0.8, 25, 0.1, "x"),
            ]
        },
        "plan": dict(
            _default_plan("signal"),
            universe="market",
            lookback=120,
            trigger_window=1,
            steps=[
                "检验当日成交量是否站上 5 日均量线 (VOL > MAVOL5)",
                "筛选换手率大于 6% 的活跃筹码标的",
                "限定量比在 2.8~3.8 温和启动黄金带，剔除过冷与脉冲天量",
                "结合 60 日股价高低分位辨别低位吸筹或高位分歧",
            ],
            risk_controls=[
                "高位巨量滞涨时需防范分歧出货，优先关注低中位首次放量启动标的",
                "次新股筹码基数小、天然换手偏高，需结合流通市值复核",
            ],
        ),
        "visual": _default_visual("signal", "#d6332f"),
        "seed_version": 2,
    },
    {
        "name": "成交量在5日均量之上",
        "kind": "signal",
        "description": "当日成交量站上 5 日均量线（VOL > MAVOL5），量能高于近 5 日平均水平",
        "dsl": {
            "gt": [
                {"vol": 0},
                {"mul": [{"param": ["vol_mult", 1]}, {"ma_vol": {"param": ["mavol_window", 5]}}]},
            ]
        },
        "params": {
            "items": [
                _param("mavol_window", "均量周期", 5, 2, 120, 1, "日"),
                _param("vol_mult", "均量倍数", 1, 0.5, 5, 0.1, "x"),
            ]
        },
        "plan": dict(
            _default_plan("signal"),
            universe="market",
            lookback=120,
            trigger_window=1,
        ),
        "visual": _default_visual("signal", "#f59e0b"),
        "seed_version": 2,
    },
    {
        "name": "行情加速(换手5-10%·量比3-5)",
        "kind": "signal",
        "description": "实战口诀：换手率 5%~10% 且量比 3~5，主升段量价加速换挡信号",
        "dsl": {
            "and": [
                {
                    "and": [
                        {"ge": [{"turnover_rate": 0}, {"param": ["turnover_min", 5]}]},
                        {"le": [{"turnover_rate": 0}, {"param": ["turnover_max", 10]}]},
                    ]
                },
                {
                    "and": [
                        {
                            "ge": [
                                {"vol_ratio": {"param": ["vol_window", 5]}},
                                {"param": ["vol_ratio_min", 3]},
                            ]
                        },
                        {
                            "le": [
                                {"vol_ratio": {"param": ["vol_window", 5]}},
                                {"param": ["vol_ratio_max", 5]},
                            ]
                        },
                    ]
                },
            ]
        },
        "params": {
            "items": [
                _param("vol_window", "量比均量窗口", 5, 2, 30, 1, "日"),
                _param("turnover_min", "换手率下限", 5, 0.5, 40, 0.5, "%"),
                _param("turnover_max", "换手率上限", 10, 1, 60, 0.5, "%"),
                _param("vol_ratio_min", "量比下限", 3, 0.5, 15, 0.1, "x"),
                _param("vol_ratio_max", "量比上限", 5, 1, 25, 0.1, "x"),
            ]
        },
        "plan": dict(
            _default_plan("signal"),
            universe="market",
            lookback=120,
            trigger_window=1,
        ),
        "visual": _default_visual("signal", "#22c55e"),
        "seed_version": 2,
    },
    {
        "name": "虚涨诱多预警(换手>5%·量比<2)",
        "kind": "signal",
        "description": "实战口诀：换手率 > 5% 但量比 < 2，高换手缺乏真实增量支撑，警惕对倒虚涨诱多",
        "dsl": {
            "and": [
                {"gt": [{"turnover_rate": 0}, {"param": ["turnover_min", 5]}]},
                {"lt": [{"vol_ratio": {"param": ["vol_window", 5]}}, {"param": ["vol_ratio_max", 2]}]},
            ]
        },
        "params": {
            "items": [
                _param("vol_window", "量比均量窗口", 5, 2, 30, 1, "日"),
                _param("turnover_min", "换手率下限", 5, 1, 40, 0.5, "%"),
                _param("vol_ratio_max", "量比上限", 2, 0.3, 5, 0.1, "x"),
            ]
        },
        "plan": dict(_default_plan("signal"), universe="watchlist", lookback=120, trigger_window=5),
        "visual": dict(_default_visual("signal", "#26a69a"), marker="▼"),
        "seed_version": 2,
    },
    {
        "name": "多级均线放量共振(5/10/20)",
        "kind": "signal",
        "description": "MA5 上穿 MA10、MA10 上穿 MA20，且当日成交量大于前 5 日均量 3 倍",
        "dsl": {
            "and": [
                {
                    "and": [
                        {
                            "within": [
                                {
                                    "cross_up": [
                                        {"ma": {"param": ["fast", 5]}},
                                        {"ma": {"param": ["mid", 10]}},
                                    ]
                                },
                                {"param": ["sync_window", 1]},
                            ]
                        },
                        {
                            "within": [
                                {
                                    "cross_up": [
                                        {"ma": {"param": ["mid", 10]}},
                                        {"ma": {"param": ["slow", 20]}},
                                    ]
                                },
                                {"param": ["sync_window", 1]},
                            ]
                        },
                    ]
                },
                {
                    "gt": [
                        {"vol": 0},
                        {
                            "mul": [
                                {"param": ["multiplier", 3]},
                                {
                                    "ref": [
                                        {"ma_vol": {"param": ["baseline_window", 5]}},
                                        1,
                                    ]
                                },
                            ]
                        },
                    ]
                },
            ]
        },
        "params": {
            "items": [
                _param("fast", "短期均线", 5, 2, 30, 1, "日"),
                _param("mid", "中期均线", 10, 3, 120, 1, "日"),
                _param("slow", "长期均线", 20, 5, 250, 1, "日"),
                _param("sync_window", "交叉共振窗口", 1, 1, 10, 1, "日"),
                _param("baseline_window", "前序均量窗口", 5, 2, 60, 1, "日"),
                _param("multiplier", "放量倍数", 3, 1, 10, 0.1, "x"),
            ]
        },
        "plan": dict(
            _default_plan("signal"),
            universe="market",
            lookback=180,
            trigger_window=5,
            steps=[
                "计算三条均线",
                "检查两次上穿是否在共振窗口内",
                "用前序均量验证当日放量",
                "扫描全市场并按最近信号排序",
            ],
            risk_controls=[
                "三条均线参数建议保持短期 < 中期 < 长期",
                "成交量基准不包含触发当日",
                "停牌、复牌首日和除权数据需要人工复核",
            ],
        ),
        "visual": _default_visual("signal", "#d6332f"),
        "seed_version": 1,
    },
    {
        "name": "均线金叉(5/20)",
        "kind": "signal",
        "description": "5 日均线上穿 20 日均线",
        "dsl": {"cross_up": [{"ma": {"param": ["fast", 5]}}, {"ma": {"param": ["slow", 20]}}]},
        "params": {
            "items": [
                _param("fast", "短均线", 5, 2, 60, 1, "日"),
                _param("slow", "长均线", 20, 5, 250, 1, "日"),
            ]
        },
        "visual": _default_visual("signal", "#22c55e"),
    },
    {
        "name": "均线死叉(5/20)",
        "kind": "signal",
        "description": "5 日均线下穿 20 日均线",
        "dsl": {"cross_down": [{"ma": {"param": ["fast", 5]}}, {"ma": {"param": ["slow", 20]}}]},
        "params": {
            "items": [
                _param("fast", "短均线", 5, 2, 60, 1, "日"),
                _param("slow", "长均线", 20, 5, 250, 1, "日"),
            ]
        },
        "visual": _default_visual("signal", "#ef4444"),
    },
    {
        "name": "RSI超卖反弹",
        "kind": "signal",
        "description": "RSI 上穿低位阈值",
        "dsl": {"cross_up": [{"rsi": {"param": ["window", 14]}}, {"param": ["threshold", 30]}]},
        "params": {
            "items": [
                _param("window", "RSI周期", 14, 2, 60, 1, "日"),
                _param("threshold", "阈值", 30, 5, 50, 1),
            ]
        },
        "visual": _default_visual("signal", "#f59e0b"),
    },
    {
        "name": "放量突破",
        "kind": "signal",
        "description": "成交量超过 5 日均量 2 倍",
        "dsl": {
            "gt": [
                {"vol": 0},
                {"mul": [{"param": ["multiplier", 2]}, {"ma_vol": {"param": ["vol_window", 5]}}]},
            ]
        },
        "params": {
            "items": [
                _param("vol_window", "均量窗口", 5, 2, 60, 1, "日"),
                _param("multiplier", "放量倍数", 2, 1, 5, 0.1, "x"),
            ]
        },
        "visual": _default_visual("signal", "#ef4444"),
    },
    {
        "name": "MACD-DIF",
        "kind": "plot",
        "description": "MACD DIF 线",
        "dsl": {"macd_dif": [{"param": ["fast", 12]}, {"param": ["slow", 26]}]},
        "params": {
            "items": [
                _param("fast", "快线 EMA", 12, 3, 30, 1, "日"),
                _param("slow", "慢线 EMA", 26, 5, 80, 1, "日"),
            ]
        },
        "visual": _default_visual("plot", "#60a5fa"),
    },
    {
        "name": "BOLL上轨",
        "kind": "plot",
        "description": "20 日布林带上轨",
        "dsl": {"boll_upper": [{"param": ["window", 20]}, {"param": ["std", 2]}]},
        "params": {
            "items": [
                _param("window", "布林周期", 20, 5, 120, 1, "日"),
                _param("std", "标准差倍数", 2, 1, 4, 0.1),
            ]
        },
        "visual": _default_visual("plot", "#f59e0b"),
    },
]


def _json_load(raw, default):
    try:
        data = json.loads(raw or "")
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def _json_dump(value):
    return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"))


def _insert_builtin(db, username, definition, now):
    db.execute(
        """
        INSERT INTO indicators(
            id,username,name,description,dsl_json,params_json,plan_json,visual_json,source,kind,created_at,updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        [
            uuid.uuid4().hex[:16],
            username,
            definition["name"],
            definition["description"],
            _json_dump(definition["dsl"]),
            _json_dump(definition.get("params")),
            _json_dump(definition.get("plan") or _default_plan(definition["kind"])),
            _json_dump(definition.get("visual") or _default_visual(definition["kind"])),
            "builtin",
            definition["kind"],
            now,
            now,
        ],
    )


_QUANT_PRO_BUILTIN_NAMES = frozenset(d["name"] for d in BUILTIN if int(d.get("seed_version") or 0) >= 2)


def _has_quant_formula_access(username: str) -> bool:
    features = get_user_features(username)
    return features["quant_screener"] or features["indicator_lab"]


def _require_quant_formula_access(username: str) -> None:
    if not _has_quant_formula_access(username):
        require_user_feature(username, "indicator_lab")


def _ensure_builtin_library(db, username, *, allow_pro=None):
    """Read-only for current libraries. Publish all missing templates and their version atomically."""
    if allow_pro is None:
        allow_pro = _has_quant_formula_access(username)
    max_ver = INDICATOR_SEED_VERSION if allow_pro else 1
    version_sql = "SELECT version FROM indicator_seed_versions WHERE username=?"
    seed = db.execute(version_sql, [username]).fetchone()
    if seed and seed["version"] >= max_ver:
        return

    now = int(time.time())
    db.execute("SAVEPOINT seed_indicators")
    try:
        # Take the writer lock before rechecking: another request may have finished the upgrade.
        inserted = db.execute(
            "INSERT OR IGNORE INTO indicator_seed_versions(username,version,updated_at) VALUES (?,0,?)",
            [username, now],
        ).rowcount
        current = db.execute(version_sql, [username]).fetchone()["version"]
        if current < max_ver:
            existing = {
                r["name"] for r in db.execute("SELECT name FROM indicators WHERE username=?", [username])
            }
            fresh = inserted and not existing
            for definition in BUILTIN:
                version = int(definition.get("seed_version") or 0)
                if version <= max_ver and (fresh or version > current) and definition["name"] not in existing:
                    _insert_builtin(db, username, definition, now)
                    existing.add(definition["name"])
            db.execute(
                "UPDATE indicator_seed_versions SET version=?,updated_at=? WHERE username=?",
                [max_ver, now, username],
            )
    except BaseException:
        db.execute("ROLLBACK TO seed_indicators")
        raise
    finally:
        db.execute("RELEASE seed_indicators")


def _coerce_num(value):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        s = value.strip()
        try:
            n = float(s)
            return int(n) if n.is_integer() else n
        except Exception:
            return value
    return value


def _param_values(params, override=None):
    out = {}
    if isinstance(params, dict):
        items = params.get("items")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and item.get("key"):
                    out[str(item["key"])] = _coerce_num(item.get("value"))
        else:
            for k, v in params.items():
                out[str(k)] = _coerce_num(v)
    if isinstance(override, dict):
        if isinstance(override.get("items"), list):
            for item in override["items"]:
                if isinstance(item, dict) and item.get("key"):
                    out[str(item["key"])] = _coerce_num(item.get("value"))
        else:
            for k, v in override.items():
                out[str(k)] = _coerce_num(v)
    return out


def _row_to_dict(row):
    d = dict(row)
    try:
        d["dsl"] = json.loads(d.pop("dsl_json", "{}") or "{}")
    except Exception:
        d["dsl"] = {}
        d.pop("dsl_json", None)
    d["params"] = _json_load(d.pop("params_json", "{}"), {})
    d["plan"] = _json_load(d.pop("plan_json", "{}"), {}) or _default_plan(d.get("kind", "signal"))
    d["visual"] = _json_load(d.pop("visual_json", "{}"), {}) or _default_visual(d.get("kind", "signal"))
    d["source"] = d.get("source") or ""
    return enrich_indicator(d)


def _load_owned(ind_id, username):
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM indicators WHERE id=? AND username=?",
            [ind_id, username],
        ).fetchone()
    if not row:
        raise HTTPException(404, "指标不存在")
    return _row_to_dict(row)


def load_owned_indicators(username: str, ids: list[str]) -> list[dict]:
    """Resolve account-owned IDs after seeding the same library shown in the workbench."""
    with get_db() as db:
        _ensure_builtin_library(db, username)
    return [_load_owned(indicator_id, username) for indicator_id in ids]


_PERIOD_MAP = {
    "daily": "1d",
    "weekly": "1w",
    "monthly": "1m",
    "1d": "1d",
    "1w": "1w",
    "1m": "1m",
}


def _df_from_kline_rows(kline_rows, limit=500):
    """Build an OHLCV DataFrame from already-rendered chart data."""
    if not kline_rows:
        return None
    import pandas as pd

    rows = []
    for k in kline_rows[-limit:]:
        if not isinstance(k, dict):
            continue
        close = k.get("close")
        volume = k.get("volume")
        amount = k.get("amount", k.get("turnover"))
        rows.append(
            {
                "t": k.get("timestamp") or k.get("ts") or k.get("t"),
                "open": k.get("open"),
                "high": k.get("high"),
                "low": k.get("low"),
                "close": close,
                "volume": volume,
                "amount": amount if amount is not None else None,
            }
        )
    if not rows:
        return None
    df = pd.DataFrame(rows)
    for c in ("t", "open", "high", "low", "close", "volume", "amount"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["t", "open", "high", "low", "close", "volume"])
    if df.empty:
        return None
    df = df.sort_values("t").tail(limit).reset_index(drop=True)
    df["t"] = df["t"].astype(int)
    return df


async def _fund_for_ticker(chain, ticker):
    try:
        f, _ = await chain.get_fundamentals(ticker)
        fd = f.model_dump()
        return {
            "pe": fd.get("pe_ttm"),
            "pb": fd.get("pb"),
            "roe": fd.get("roe"),
            "market_cap": fd.get("market_cap"),
            "revenue_growth": None,
            "dividend_yield": None,
        }
    except Exception:
        return {}


async def _quote_meta_for_ticker(chain, ticker):
    try:
        q, _ = await chain.get_quote(ticker)
        qd = q.model_dump()
        return {
            "name": qd.get("name"),
            "float_shares": qd.get("float_shares"),
            "float_market_cap": qd.get("float_market_cap"),
            "live_turnover_rate": qd.get("turnover_rate"),
            "live_volume_ratio": qd.get("volume_ratio"),
        }
    except Exception:
        return {}


async def _build_df(
    ticker,
    period="1d",
    limit=150,
    include_fundamentals=True,
    *,
    require_amount=False,
    include_quote_meta=False,
):
    """Fetch OHLCV + fundamentals for a ticker -> (df, fund_dict)."""
    from ..market.router import get_chain

    period = _PERIOD_MAP.get(period, "1d")
    chain = get_chain()
    fallback_limits = []
    for n in (limit, 120):
        if n and n not in fallback_limits:
            fallback_limits.append(n)

    kls = []
    stale = False
    for fetch_limit in fallback_limits:
        try:
            kls, stale = await chain.get_kline(
                ticker,
                period=period,
                limit=fetch_limit,
                **({"require_amount": require_amount} if require_amount else {}),
            )
        except Exception as exc:
            log.warning("kline fetch failed for %s period=%s limit=%s: %s", ticker, period, fetch_limit, exc)
            continue
        if kls:
            break
        log.warning("kline empty for ticker=%r period=%s limit=%s", ticker, period, fetch_limit)

    if not kls:
        return None, {}

    rows = []
    for k in kls:
        d = k.model_dump()
        rows.append(
            {
                "t": d.get("timestamp"),
                "open": d.get("open"),
                "high": d.get("high"),
                "low": d.get("low"),
                "close": d.get("close"),
                "volume": d.get("volume"),
                "amount": d.get("turnover"),
            }
        )
    df = _df_from_kline_rows(rows, limit=max(fallback_limits))
    if df is None:
        return None, {}
    from ..market.models import describe_kline

    last_timestamp = int(df["t"].iloc[-1])
    last_bar = next(bar for bar in reversed(kls) if bar.timestamp == last_timestamp)
    df.attrs["price_observation"] = describe_kline([last_bar], stale=stale)

    fund = await _fund_for_ticker(chain, ticker) if include_fundamentals else {}
    fund.setdefault("ticker", scanner.normalize_ticker(ticker))
    if include_quote_meta:
        qmeta = await _quote_meta_for_ticker(chain, ticker)
        for k, v in qmeta.items():
            if v is not None:
                fund[k] = v
        if period == "1d" and (
            qmeta.get("live_turnover_rate") is not None or qmeta.get("live_volume_ratio") is not None
        ):
            fund["apply_live_last_bar"] = True
    return df, fund


def _event_reason(ind, idx, df, res):
    days_ago = max(0, len(df) - 1 - idx)
    if days_ago == 0:
        when = "最新 K 线触发"
    elif days_ago == 1:
        when = "上一根 K 线触发"
    else:
        when = f"{days_ago} 根 K 线前触发"
    price = float(df["close"].iloc[idx])
    return f"{ind['name']}：{when}，收盘价 {price:.2f}"


def _signal_events(ind, df, res, limit=60):
    res = res.fillna(False)
    visual = ind.get("visual") or {}
    color = visual.get("color") or "#22c55e"
    marker = visual.get("marker") or "▲"
    idxs = [i for i in range(len(res)) if bool(res.iloc[i])]
    events = []
    for idx in idxs[-limit:]:
        days_ago = max(0, len(df) - 1 - idx)
        events.append(
            {
                "t": int(df["t"].iloc[idx]),
                "label": marker,
                "name": ind["name"],
                "reason": _event_reason(ind, idx, df, res),
                "days_ago": days_ago,
                "price": float(df["close"].iloc[idx]),
                "color": color,
            }
        )
    return events


def _signal_zones(ind, df, res, limit=10):
    res = res.fillna(False)
    visual = ind.get("visual") or {}
    color = visual.get("color") or "#22c55e"
    zones = []
    start = None
    for i in range(len(res)):
        hit = bool(res.iloc[i])
        if hit and start is None:
            start = i
        if start is not None and (not hit or i == len(res) - 1):
            end = i if hit and i == len(res) - 1 else i - 1
            zones.append(
                {
                    "start": int(df["t"].iloc[start]),
                    "end": int(df["t"].iloc[end]),
                    "name": ind["name"],
                    "color": color,
                }
            )
            start = None
    return zones[-limit:]


@router.post("/translate")
async def translate_endpoint(req: TranslateRequest, request: Request):
    u = require_auth(request)
    if not check_rate_limit(f"indtr:{u}", 8, RATE_EXPLAIN_PER_MIN):
        return JSONResponse(
            {"error": "请求太频繁，请稍后再试"}, status_code=429, headers={"Retry-After": "60"}
        )
    out = await get_manager().run_blocking("auxiliary", translate, req.input, owner=u)
    if not out:
        return JSONResponse({"error": "翻译失败，请换种说法或在 DSL 里手动编辑"}, status_code=422)
    if uses_quant_pro_dsl(out.get("dsl")):
        _require_quant_formula_access(u)
    return enrich_indicator(out)


@router.get("")
def list_indicators(request: Request):
    u = require_auth(request)
    allow_pro = _has_quant_formula_access(u)
    with get_db() as db:
        _ensure_builtin_library(db, u, allow_pro=allow_pro)
        rows = db.execute(
            "SELECT * FROM indicators WHERE username=? ORDER BY updated_at DESC", [u]
        ).fetchall()
    if not allow_pro:
        rows = [r for r in rows if not (r["source"] == "builtin" and r["name"] in _QUANT_PRO_BUILTIN_NAMES)]
    return {"indicators": [_row_to_dict(r) for r in rows]}


@router.post("")
async def create_indicator(req: IndicatorCreate, request: Request):
    u = require_auth(request)
    if uses_quant_pro_dsl(req.dsl):
        _require_quant_formula_access(u)
    return create_owned_indicator(u, req)


def create_owned_indicator(u: str, req: IndicatorCreate) -> dict:
    """Shared creation contract for the page and scoped platform tools."""
    if not validate(req.dsl, _param_values(req.params)):
        raise HTTPException(400, "DSL 无效（含未知指标/操作符或参数）")
    iid = uuid.uuid4().hex[:16]
    now = int(time.time())
    with get_db() as db:
        inserted = db.execute(
            """
            INSERT INTO indicators(
                id,username,name,description,dsl_json,params_json,plan_json,visual_json,source,kind,created_at,updated_at
            ) SELECT ?,?,?,?,?,?,?,?,?,?,?,?
            WHERE EXISTS (SELECT 1 FROM users WHERE username=? AND disabled_at IS NULL)
                AND (SELECT COUNT(*) FROM indicators WHERE username=?) < ?
            """,
            [
                iid,
                u,
                req.name,
                req.description,
                _json_dump(req.dsl),
                _json_dump(req.params),
                _json_dump(req.plan or _default_plan(req.kind)),
                _json_dump(req.visual or _default_visual(req.kind)),
                req.source or "custom",
                req.kind,
                now,
                now,
                u,
                u,
                MAX_INDICATORS_PER_USER,
            ],
        )
        if not inserted.rowcount:
            require_active_account(db, u)
            raise HTTPException(409, f"已达到每个账号 {MAX_INDICATORS_PER_USER} 个指标的上限")
    return {"id": iid, "ok": True}


@router.put("/{ind_id}")
async def update_indicator(ind_id: str, req: IndicatorUpdate, request: Request):
    u = require_auth(request)
    current = _load_owned(ind_id, u)
    sets, params = [], []
    for fld in ("name", "description", "kind", "source"):
        v = getattr(req, fld)
        if v is not None:
            sets.append(f"{fld}=?")
            params.append(v)
    new_dsl = req.dsl if req.dsl is not None else current["dsl"]
    if uses_quant_pro_dsl(new_dsl):
        _require_quant_formula_access(u)
    new_params = req.params if req.params is not None else current.get("params", {})
    if (req.dsl is not None or req.params is not None) and not validate(new_dsl, _param_values(new_params)):
        raise HTTPException(400, "DSL 无效")
    if req.dsl is not None:
        sets.append("dsl_json=?")
        params.append(_json_dump(req.dsl))
    if req.params is not None:
        sets.append("params_json=?")
        params.append(_json_dump(req.params))
    if req.plan is not None:
        sets.append("plan_json=?")
        params.append(_json_dump(req.plan))
    if req.visual is not None:
        sets.append("visual_json=?")
        params.append(_json_dump(req.visual))
    if not sets:
        return {"ok": True}
    sets.append("updated_at=?")
    params.append(int(time.time()))
    params.append(ind_id)
    params.append(u)
    with get_db() as db:
        db.execute(f"UPDATE indicators SET {','.join(sets)} WHERE id=? AND username=?", params)
    return {"ok": True}


@router.get("/universe/summary")
async def indicator_universe_summary(
    request: Request,
    markets: str = "SH,SZ,BJ",
    boards: str = "main,gem,star,bse",
    exclude_st: bool = True,
    max_universe: int = 0,
    ownership_filter: ScanOwnership = "any",
):
    u = require_auth(request)
    require_user_feature(u, "quant_screener")
    config = {
        "markets": [x.strip().upper() for x in markets.split(",") if x.strip()],
        "boards": [x.strip().lower() for x in boards.split(",") if x.strip()],
        "exclude_st": exclude_st,
        "max_universe": max(0, min(6000, max_universe)),
        "ownership_filter": ownership_filter,
    }
    return await scanner.universe_summary(config)


@router.get("/scan-jobs")
async def indicator_scan_jobs(request: Request, limit: int = 10):
    u = require_auth(request)
    require_user_feature(u, "quant_screener", request=request)
    return {"jobs": scanner.list_jobs(u, limit)}


@router.get("/scan-jobs/{job_id}")
async def indicator_scan_job(job_id: str, request: Request):
    u = require_auth(request)
    require_user_feature(u, "quant_screener")
    scanner.reconcile_jobs(u)
    job = scanner.get_job(job_id, u)
    if not job:
        raise HTTPException(404, "扫描任务不存在")
    return {"job": job}


@router.delete("/scan-jobs/{job_id}")
async def delete_indicator_scan_job(job_id: str, request: Request):
    u = require_auth(request)
    require_user_feature(u, "quant_screener")
    if not scanner.cancel_job(job_id, u):
        raise HTTPException(404, "扫描任务不存在")
    for _ in range(30):
        task = scanner._TASKS.get(job_id)
        if task is None or task.done():
            break
        await asyncio.sleep(0.05)
    if not scanner.delete_job(job_id, u):
        raise HTTPException(404, "扫描任务不存在")
    return {"ok": True}


@router.post("/{ind_id}/scan-jobs")
async def start_indicator_scan_job(ind_id: str, req: ScanRequest, request: Request):
    u = require_auth(request)
    require_user_feature(u, "quant_screener")
    ind = _load_owned(ind_id, u)
    config = req.model_dump()
    if req.scope == "watchlist" and not req.tickers:
        config.update(scanner.watchlist_pool(u))
    if req.scope == "watchlist" and not config["tickers"]:
        raise HTTPException(400, "自选股票池为空")
    markets = {x.upper() for x in req.markets}
    boards = {x.lower() for x in req.boards}
    if not markets or not markets.issubset({"SH", "SZ", "BJ"}):
        raise HTTPException(400, "市场配置无效")
    if not boards or not boards.issubset({"main", "gem", "star", "bse"}):
        raise HTTPException(400, "板块配置无效")
    pvals = _param_values(ind.get("params"), req.params)
    if not validate(ind["dsl"], pvals):
        raise HTTPException(400, "指标参数无效")
    active = scanner.active_job(u)
    if active:
        return JSONResponse(
            status_code=409,
            content={"error": "已有选股任务运行中", "job": active},
        )
    job = scanner.start_scan(u, [ind], config, _build_df)
    return JSONResponse(status_code=202, content={"job": job})


@router.post("/scan-jobs/{job_id}/cancel")
async def cancel_indicator_scan_job(job_id: str, request: Request):
    u = require_auth(request)
    require_user_feature(u, "quant_screener")
    if not scanner.cancel_job(job_id, u):
        raise HTTPException(404, "扫描任务不存在")
    return {"ok": True}


@router.delete("/{ind_id}")
async def delete_indicator(ind_id: str, request: Request):
    u = require_auth(request)
    with get_db() as db:
        db.execute("DELETE FROM indicators WHERE id=? AND username=?", [ind_id, u])
    return {"ok": True}


@router.post("/{ind_id}/eval")
async def eval_indicator(ind_id: str, req: EvalRequest, request: Request):
    u = require_auth(request)
    ind = _load_owned(ind_id, u)
    df = _df_from_kline_rows(req.kline or [], limit=500)
    needs_tr = uses_turnover_rate(ind["dsl"])
    needs_fund = scanner.uses_fundamentals(ind["dsl"])
    ticker = scanner.normalize_ticker(req.ticker)
    needs_name = scanner.uses_security_name(ind["dsl"])
    name = scanner.reference_names([ticker]).get(ticker) if needs_name else None
    fund = {}
    if req.float_shares is not None and req.float_shares > 0:
        fund["float_shares"] = req.float_shares
    if req.turnover_rate is not None:
        fund["live_turnover_rate"] = req.turnover_rate
    if req.volume_ratio is not None:
        fund["live_volume_ratio"] = req.volume_ratio
    if _PERIOD_MAP.get(req.period, "1d") == "1d" and (
        req.turnover_rate is not None or req.volume_ratio is not None
    ):
        fund["apply_live_last_bar"] = True

    include_quote_meta = (needs_name and (not name or name == ticker)) or (
        needs_tr and not fund.get("float_shares")
    )
    if df is None:
        df, fetched_fund = await _build_df(
            req.ticker,
            req.period,
            include_fundamentals=needs_fund,
            include_quote_meta=include_quote_meta,
            **({"require_amount": "all"} if scanner.uses_amount(ind["dsl"]) else {}),
        )
        fetched_fund.update(fund)
        fund = fetched_fund
    elif needs_fund or include_quote_meta:
        from ..market.router import get_chain

        chain = get_chain()
        if needs_fund:
            fund.update(await _fund_for_ticker(chain, req.ticker))
        if include_quote_meta:
            qmeta = await _quote_meta_for_ticker(chain, req.ticker)
            for k, v in qmeta.items():
                if v is not None and k not in fund:
                    fund[k] = v
            if _PERIOD_MAP.get(req.period, "1d") == "1d" and (
                fund.get("live_turnover_rate") is not None or fund.get("live_volume_ratio") is not None
            ):
                fund["apply_live_last_bar"] = True
    if df is None or len(df) == 0:
        log.warning("eval %s kline: empty/failed (ticker=%r, period=%s)", ind_id, req.ticker, req.period)
        return JSONResponse({"error": "无法获取K线数据（行情源不可达或代码无效）"}, status_code=404)
    fund.setdefault("ticker", ticker)
    if name and name != ticker:
        fund.setdefault("name", name)
    pvals = _param_values(ind.get("params"), req.params)
    try:
        res = evaluate(ind["dsl"], df, fund, pvals)
    except MissingData as exc:
        return JSONResponse({"error": str(exc), "status": "data_insufficient"}, status_code=422)
    except DSLError as exc:
        return JSONResponse({"error": f"指标计算错误: {exc!s}"}, status_code=400)
    if is_signal(res) and len(df) >= 30 and uses_barslast(ind["dsl"]):
        res = res.fillna(False)
    if res.empty or bool(res.iloc[-1:].isna().any()):
        return JSONResponse(
            {"error": "最新指标预热或输入资料不足", "status": "data_insufficient"}, status_code=422
        )
    ts = df["t"].tolist()
    if is_signal(res):
        events = _signal_events(ind, df, res)
        triggers = [ev["t"] for ev in events]
        latest = bool(res.iloc[-1]) if len(res) else False
        return {
            "kind": "signal",
            "triggers": triggers,
            "events": events,
            "tracks": [
                {
                    "name": ind["name"],
                    "color": (ind.get("visual") or {}).get("color") or "#22c55e",
                    "events": events,
                }
            ],
            "zones": _signal_zones(ind, df, res),
            "latest": latest,
            "reason": events[-1]["reason"] if events else "最近没有触发",
            "days_ago": events[-1]["days_ago"] if events else None,
            "visual": ind.get("visual") or _default_visual("signal"),
            "params": pvals,
        }
    vals = res.tolist()
    pts = [{"t": int(ts[i]), "v": float(vals[i])} for i in range(len(vals)) if vals[i] == vals[i]]
    latest = pts[-1]["v"] if pts else None
    return {
        "kind": "plot",
        "points": pts[-180:],
        "latest_value": latest,
        "visual": ind.get("visual") or _default_visual("plot"),
        "params": pvals,
    }


@router.post("/{ind_id}/scan")
async def scan_indicator(ind_id: str, req: ScanRequest, request: Request):
    u = require_auth(request)
    require_user_feature(u, "quant_screener")
    ind = _load_owned(ind_id, u)
    if req.scope == "market" and not req.tickers:
        return JSONResponse(
            {"error": "全市场扫描请使用后台 scan-jobs 接口"},
            status_code=409,
        )
    if ind["kind"] != "signal":
        return JSONResponse({"error": "只能扫描 signal 类指标"}, status_code=400)
    pool = (
        {"tickers": req.tickers, "ticker_names": req.ticker_names}
        if req.tickers
        else scanner.watchlist_pool(u)
    )
    tickers = pool["tickers"]
    if req.scope == "watchlist":
        tickers = tickers[:100]
    config = req.model_dump()
    ownership_filter, min_yield = scanner._ownership_dividend_filters(config)
    filter_dividends = ownership_filter != "any" or min_yield > 0
    observations = (
        await scanner.enrich_ownership_and_dividends(tickers, ownership_scope=ownership_filter)
        if filter_dividends
        else {}
    )
    pvals = _param_values(ind.get("params"), req.params)
    extra_dsl = scanner._build_extra_filter_dsl(config)
    eff_dsl = {"and": [ind["dsl"], extra_dsl]} if extra_dsl is not None else ind["dsl"]
    matches = []
    amount_requirement = "all" if scanner.uses_amount(eff_dsl) else bool(req.min_turnover)
    needs_fund = scanner.uses_fundamentals(eff_dsl)
    needs_tr = uses_turnover_rate(eff_dsl)
    needs_name = scanner.uses_security_name(eff_dsl)
    names = {**scanner.reference_names(tickers), **pool["ticker_names"]} if needs_name else {}
    for tk in tickers:
        observation = observations.get(tk, {})
        try:
            if not scanner._passes_ownership_dividends(observation, ownership_filter, min_yield):
                continue
        except MissingData:
            continue
        name = names.get(tk)
        df, fund = await _build_df(
            tk,
            req.period,
            req.lookback,
            include_fundamentals=needs_fund,
            include_quote_meta=needs_tr or (needs_name and (not name or name == tk)),
            **({"require_amount": amount_requirement} if amount_requirement else {}),
        )
        if df is None or len(df) == 0:
            continue
        fund.setdefault("ticker", tk)
        if name and name != tk:
            fund.setdefault("name", name)
        turnover = float(df["amount"].iloc[-1]) if "amount" in df.columns else float("nan")
        if req.min_turnover and (not math.isfinite(turnover) or turnover < req.min_turnover):
            continue
        try:
            res = evaluate(eff_dsl, df, fund, pvals)
        except DSLError:
            continue
        window = res.iloc[-req.trigger_window :] if len(res) >= req.trigger_window else res
        if bool(window.fillna(False).any()):
            idxs = [i for i in range(len(res)) if bool(res.fillna(False).iloc[i])]
            idx = idxs[-1] if idxs else len(res) - 1
            days_ago = max(0, len(df) - 1 - idx)
            match = {
                "ticker": tk,
                "triggered_at": int(df["t"].iloc[idx]),
                "price": float(df["close"].iloc[-1]),
                "turnover": turnover if math.isfinite(turnover) else None,
                "days_ago": days_ago,
                "reason": _event_reason(ind, idx, df, res),
            }
            if filter_dividends:
                scanner._add_ownership_dividends(match, observation)
            matches.append(match)
    if filter_dividends:
        scanner._sort_matches(matches, config, signal=True)
    else:
        matches.sort(key=lambda x: x["days_ago"])
    return {"matches": matches, "scanned": len(tickers)}
