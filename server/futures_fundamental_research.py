"""Buy-side vs. Sell-side fundamental research synthesis for futures varieties.

Dual-mode design:
1. Instant 0-token deterministic baseline synthesized from verified physical deltas,
   spot-futures basis, term structure, cross-variety smelting/crush margins, global
   import parity, and 30-day sell-side institutional reports.
2. On-demand AI deep synthesis (`POST /api/futures/{symbol}/fundamental-research`)
   cached in SQLite for 7 days to preserve model quota while offering chief-analyst depth.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import futures_evidence, futures_ontology, model_routes
from .database import get_db
from .services.auxiliary_model import AuxiliaryModelUnavailable, run_text_async

SHANGHAI = ZoneInfo("Asia/Shanghai")
CACHE_TTL_SECONDS = 7 * 86400
_TABLE_READY = False


def _ensure_table() -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    with get_db() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS futures_fundamental_research_cache (
                symbol TEXT PRIMARY KEY,
                evidence_hash TEXT NOT NULL,
                model_id TEXT NOT NULL DEFAULT '',
                result_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            )"""
        )
    _TABLE_READY = True


def reset_table_flag() -> None:
    global _TABLE_READY
    _TABLE_READY = False


def get_cached_ai_research(symbol: str, evidence_hash: str) -> dict | None:
    _ensure_table()
    now_ts = time.time()
    try:
        with get_db() as db:
            row = db.execute(
                "SELECT result_json, model_id, updated_at FROM futures_fundamental_research_cache WHERE symbol=? AND evidence_hash=?",
                (symbol.upper(), evidence_hash),
            ).fetchone()
        if not row:
            return None
        if now_ts - float(row["updated_at"]) > CACHE_TTL_SECONDS:
            return None
        payload = json.loads(row["result_json"])
        if not isinstance(payload, dict):
            return None
        dt_str = datetime.fromtimestamp(float(row["updated_at"]), SHANGHAI).strftime("%Y-%m-%d %H:%M")
        return {**payload, "cached_at": dt_str, "model_id": row["model_id"]}
    except Exception:
        return None


def _store_ai_research(symbol: str, evidence_hash: str, model_id: str, payload: dict) -> dict:
    _ensure_table()
    now_ts = time.time()
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    with get_db() as db:
        db.execute(
            """INSERT OR REPLACE INTO futures_fundamental_research_cache
               (symbol, evidence_hash, model_id, result_json, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            (symbol.upper(), evidence_hash, model_id, raw, now_ts),
        )
    dt_str = datetime.fromtimestamp(now_ts, SHANGHAI).strftime("%Y-%m-%d %H:%M")
    return {**payload, "cached_at": dt_str, "model_id": model_id}


def _baseline(symbol: str, card: dict) -> dict:
    """Construct the instant 0-token Buy-side vs. Sell-side fundamental research view."""
    meta = futures_ontology.get(symbol)
    name = str(card.get("name") or symbol)
    brief = card.get("research_brief") or {}
    fund_rows = (brief.get("fundamentals") or {}).get("rows") or []
    inst = brief.get("institutions") or {}
    inst_items = inst.get("items") or []
    inst_hist = inst.get("history_items") or []

    basis_obs = card.get("basis") or {}
    basis_vals = basis_obs.get("values") or {} if basis_obs.get("status") == "collected" else {}
    inv_obs = card.get("inventory") or {}
    inv_vals = inv_obs.get("values") or {} if inv_obs.get("status") == "collected" else {}
    spread_obs = card.get("spread") or {}
    spread_vals = spread_obs.get("values") or {} if spread_obs.get("status") == "collected" else {}
    margins = [m for m in (card.get("margins") or []) if m.get("status") == "collected" and m.get("values")]
    pct_map = card.get("percentiles") or {}
    pct_5y = pct_map.get("close_pct_5y")
    oi_pct = pct_map.get("open_interest_pct_rank")
    global_link = card.get("global_linkage") or {}
    global_items = [
        item
        for item in global_link.get("items", [])
        if global_link.get("status") == "collected"
        and item.get("comparison_status") in {"comparable", "conversion_only"}
        and item.get("parity")
    ]

    # 1. Sell-side consensus bullets (supply-demand balance, inventory & margin valuation)
    sell_side: list[str] = []
    for it in inst_items[:3]:
        stance_cn = {
            "bullish": "偏多",
            "bearish": "偏空",
            "neutral": "震荡中性",
            "unclassified": "供需跟踪",
        }.get(it.get("stance", ""), "观点")
        sell_side.append(f"【{it['institution']} · {stance_cn}（{it['published_on']}）】{it['summary']}")

    if fund_rows:
        deltas = []
        for r in fund_rows[:3]:
            chg = r["change"]
            sign = "+" if isinstance(chg, (int, float)) and chg > 0 else ""
            deltas.append(f"{r['label']} {r['current']}{r['unit']}（较上期 {sign}{chg}{r['unit']}）")
        sell_side.append("高频产业周度台账：" + "；".join(deltas) + "。")
    elif inv_vals.get("quantity") is not None:
        chg = inv_vals.get("change")
        chg_txt = (
            f"，日变化 {'+' if chg and chg > 0 else ''}{chg} {inv_vals.get('unit', '')}"
            if chg is not None
            else ""
        )
        sell_side.append(
            f"显性交割库存：最新交易所仓单 {inv_vals['quantity']} {inv_vals.get('unit', '')}{chg_txt}。"
        )

    if margins:
        m0 = margins[0]
        mv = m0["values"]
        m_pct = mv.get("pct_5y") if mv.get("pct_5y") is not None else mv.get("pct_1y")
        pct_str = f"（处于{mv.get('span_label', '历史')} {m_pct}% 分位）" if m_pct is not None else ""
        hint_str = f"，{mv['hint']}" if mv.get("hint") else ""
        sell_side.append(
            f"产业链利润估值：{m0['name']}当前 {mv['current']} {m0['unit']}{pct_str}{hint_str}。"
        )

    if global_items:
        g0 = global_items[0]
        p_note = (g0.get("parity") or {}).get("note") or ""
        chg_g = g0.get("change_pct")
        chg_s = f"（{'+' if chg_g and chg_g > 0 else ''}{chg_g}%）" if chg_g is not None else ""
        sell_side.append(
            f"同日外盘参照（{g0['data_as_of']}）{g0['exchange']} {g0['name']} 报 {g0['price']} {g0['quote_unit']}{chg_s}"
            + (f"，{p_note}。" if p_note else "。")
        )

    if not sell_side and meta:
        sell_side.append(
            f"卖方平衡表核心跟踪维度：围绕 {'、'.join(meta.drivers)} 评估当期供需缺口与边际成本。"
        )

    # 2. Buy-side debate (Bull thesis vs Bear thesis vs Market pricing / expectation gap)
    bull_points: list[str] = []
    bear_points: list[str] = []

    b_rate = basis_vals.get("basis_rate_pct")
    if isinstance(b_rate, (int, float)):
        if b_rate >= 1.5:
            bull_points.append(
                f"现货升水保护（基差率 +{b_rate:.2f}%），盘面贴水限制单边深跌空间，临近交割易触发期现正套修复"
            )
        elif b_rate <= -1.5:
            bear_points.append(
                f"盘面升水现货（基差率 {b_rate:.2f}%），期现无风险套保盘与买现抛期资金在上方构成实盘压制"
            )

    for r in fund_rows:
        lbl = str(r.get("label") or "")
        chg = r.get("change")
        if not isinstance(chg, (int, float)) or chg == 0:
            continue
        if "库存" in lbl or "仓单" in lbl:
            if chg < 0:
                bull_points.append(f"{lbl}环比去化（{chg}{r.get('unit', '')}），现实端阶段性去库支撑近月弹性")
            else:
                bear_points.append(
                    f"{lbl}环比累积（+{chg}{r.get('unit', '')}），现货消化放缓压制盘面反弹高度"
                )
        elif "产量" in lbl or "开工" in lbl:
            if chg < 0:
                bull_points.append(f"供给端{lbl}收缩（{chg}{r.get('unit', '')}），边际供应收紧提供下方托底")
            else:
                bear_points.append(
                    f"供给端{lbl}回升（+{chg}{r.get('unit', '')}），供应增量兑现考验下游承接力"
                )

    if not fund_rows and isinstance(inv_vals.get("change"), (int, float)) and inv_vals["change"] != 0:
        ic = inv_vals["change"]
        if ic < 0:
            bull_points.append(f"交易所注册仓单减少（{ic} {inv_vals.get('unit', '')}），实盘交割抛压边际缓和")
        else:
            bear_points.append(
                f"交易所注册仓单增加（+{ic} {inv_vals.get('unit', '')}），仓单实盘压制近月估值"
            )

    for m in margins[:1]:
        mv = m["values"]
        mp = mv.get("pct_5y")
        if isinstance(mp, (int, float)):
            if mp <= 20:
                bull_points.append(f"{m['name']}处于近5年极低水位（{mp}%分位），亏损挤压易倒逼装置检修减产")
                bear_points.append("下游利润微薄抑制高价原料主动补库意愿，按需刚性采购为主")
            elif mp >= 80:
                bear_points.append(
                    f"{m['name']}处于近5年高利润区（{mp}%分位），高利润刺激开工复产增加远期供应"
                )
                bull_points.append("高景气利润印证即期需求紧俏或顺价能力较强")

    if isinstance(pct_5y, (int, float)):
        if pct_5y <= 20:
            bull_points.append(
                f"绝对价格处于近5年低位区间（{pct_5y}%分位），向下安全边际较厚，空头盈亏比收敛"
            )
        elif pct_5y >= 80:
            bear_points.append(
                f"绝对价格处于近5年高位区间（{pct_5y}%分位），多头获利盘丰厚，对利空证伪高度敏感"
            )

    if meta:
        if not bull_points:
            bull_points.append(f"多头博弈焦点：{meta.seasonal_anchor}窗口下的阶段性补库或供给扰动预期差")
        if not bear_points:
            bear_points.append(f"空头博弈焦点：围绕 {meta.drivers[-1]} 验证终端实际承接力能否匹配盘面预期")

    # Pricing & term-structure check
    pricing_parts: list[str] = []
    fmn = spread_vals.get("far_minus_near")
    if isinstance(fmn, (int, float)):
        if fmn < 0:
            pricing_parts.append(
                f"期限结构呈近强远弱 Back 结构（远减近 {fmn}），盘面交易即期现货偏紧与低库存"
            )
        elif fmn > 0:
            pricing_parts.append(
                f"期限结构呈近弱远强 Contango 结构（远减近 +{fmn}），现实供需偏松而远月计入修复预期"
            )
    if isinstance(pct_5y, (int, float)):
        pricing_parts.append(f"价格位于近5年 {pct_5y}% 分位")
    if isinstance(oi_pct, (int, float)):
        crowding = (
            "资金分歧高度拥挤" if oi_pct >= 80 else ("存量博弈温和" if oi_pct >= 30 else "持仓偏轻等待驱动")
        )
        pricing_parts.append(f"总持仓分位 {oi_pct}%（{crowding}）")
    pricing_check = (
        "；".join(pricing_parts) + "。" if pricing_parts else "待连续日线与跨期结构同步后评估盘面抢跑程度。"
    )

    # Regime badge & core contradiction summary
    if (
        isinstance(b_rate, (int, float))
        and b_rate >= 1.5
        and any("去" in x or "减少" in x for x in bull_points)
    ):
        regime_tag = "低库贴水 · 现实支撑"
    elif (
        isinstance(b_rate, (int, float))
        and b_rate <= -1.5
        and any("累" in x or "增加" in x for x in bear_points)
    ):
        regime_tag = "升水累库 · 现实承压"
    elif (
        margins
        and isinstance(margins[0]["values"].get("pct_5y"), (int, float))
        and margins[0]["values"]["pct_5y"] <= 20
    ):
        regime_tag = "低利润挤压 · 成本与负反馈博弈"
    elif global_items:
        regime_tag = "内外盘联动 · 宏观与供需双驱"
    else:
        regime_tag = "强弱预期差 · 多空均衡拉锯"

    if meta:
        core_contradiction = (
            f"{name}（{meta.role}）当前核心矛盾在于「{meta.drivers[0]}」的供给弹性与"
            f"「{meta.drivers[-1]}」的需求兑现速度赛跑；{meta.seasonal_anchor}。"
        )
        signposts = [*meta.drivers, f"{name}期现基差收敛方向与主力持仓增减配合"][:4]
    else:
        core_contradiction = f"{name}当前围绕现货基差修复、显性库存去化斜率与产业链利润重分配展开多空博弈。"
        signposts = ["现货基差与盘面升贴水变化", "交易所注册仓单增减", "主力合约持仓与成交放量方向"]

    return {
        "symbol": symbol,
        "regime_tag": regime_tag,
        "core_contradiction": core_contradiction,
        "sell_side_consensus": sell_side[:4],
        "buy_side_focus": {
            "bull_thesis": "；".join(bull_points[:2]) + "。",
            "bear_thesis": "；".join(bear_points[:2]) + "。",
            "pricing_check": pricing_check,
        },
        "signposts": signposts,
        "inst_report_count_30d": len(inst_items) + len(inst_hist),
    }


def _strip_json_fence(raw: str) -> str:
    s = raw.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    return s[start : end + 1] if (start >= 0 and end > start) else s


def _research_packet(symbol: str, card: dict) -> tuple[dict, str, str]:
    card = futures_evidence.research_inputs(card)
    baseline = _baseline(symbol, card)
    evidence_blob = json.dumps(
        {
            "symbol": symbol,
            "name": card.get("name"),
            "baseline": baseline,
            "fundamentals": (card.get("research_brief") or {}).get("fundamentals"),
            "institutions": (card.get("research_brief") or {}).get("institutions"),
            "observations": {
                name: {k: (card.get(name) or {}).get(k) for k in ("data_as_of", "source", "values")}
                for name in ("basis", "inventory", "spread")
            },
            "market_day": (card.get("market") or {}).get("data_as_of"),
            "margins": [
                {k: m.get(k) for k in ("name", "unit", "values", "source", "data_as_of")}
                for m in (card.get("margins") or [])
                if m.get("status") == "collected"
            ],
            "global_linkage": card.get("global_linkage"),
            "percentiles": card.get("percentiles"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    ev_hash = hashlib.sha256(evidence_blob.encode("utf-8")).hexdigest()[:24]
    return baseline, evidence_blob, ev_hash


def build_fundamental_research(symbol: str, card: dict) -> dict:
    baseline, _, ev_hash = _research_packet(symbol, card)
    return {**baseline, "ai_deep": get_cached_ai_research(symbol, ev_hash)}


async def generate_ai_fundamental_research(symbol: str, card: dict, *, force: bool = False) -> dict:
    _, evidence_blob, ev_hash = _research_packet(symbol, card)
    if not force:
        cached = get_cached_ai_research(symbol, ev_hash)
        if cached:
            return cached

    model_id: str | None = None
    try:
        resolved_id, _, _ = model_routes.resolve("research")
        model_id = resolved_id
    except Exception:
        model_id = None

    prompt = (
        f"你是顶级商品期货研究所首席分析师兼买方宏观对冲基金商品PM。请基于以下已核验的 {card.get('name')}({symbol}) "
        "期现库存、盘面利润、跨期结构、内外盘比价与近30日机构研报实证数据，撰写一份一针见血的《买方 vs 卖方基本面博弈深度研判》。\n\n"
        "严格纪律：\n"
        "1. 只能引用下方实证数据中的真实数值，缺失维度直说待验证，严禁编造库存或价格数字；\n"
        "2. 严禁使用任何表情符号(emoji)或星号装饰；\n"
        "3. 必须清晰区分「卖方主流共识（重供需平衡表、静态库存与成本支撑）」与「买方交易预期差（重边际斜率、期限结构定价程度、多空赔率与止损证伪条件）」；\n"
        "4. 仅输出单个合法 JSON 对象（不要用 ```json 包裹），字段严格为：\n"
        "{\n"
        '  "core_contradiction": "一句话点透当前最核心的多空定价矛盾（50-90字）",\n'
        '  "sell_side_consensus": ["卖方共识要点1（含关键数据支撑）", "卖方共识要点2"],\n'
        '  "buy_side_bull": "买方多头核心抓手与赔率逻辑（60-110字）",\n'
        '  "buy_side_bear": "买方空头核心抓手与压制逻辑（60-110字）",\n'
        '  "expectation_gap": "预期差与盘面计价诊断：当前价格分位、基差与远近月结构是否已提前抢跑计价（50-90字）",\n'
        '  "key_signposts": ["未来1-4周关键证伪观测路标1", "路标2", "路标3"]\n'
        "}\n\n"
        f"【实证数据包】：\n{evidence_blob}"
    )

    raw_text = await run_text_async(prompt, timeout=45, output_format="text", model_id=model_id)
    parsed = json.loads(_strip_json_fence(raw_text))
    if not isinstance(parsed, dict) or not parsed.get("core_contradiction"):
        raise AuxiliaryModelUnavailable("深度基本面研判返回格式异常")

    clean_payload = {
        "core_contradiction": str(parsed.get("core_contradiction") or "").strip()[:300],
        "sell_side_consensus": [
            str(x).strip()[:220] for x in (parsed.get("sell_side_consensus") or []) if str(x).strip()
        ][:4],
        "buy_side_bull": str(parsed.get("buy_side_bull") or "").strip()[:300],
        "buy_side_bear": str(parsed.get("buy_side_bear") or "").strip()[:300],
        "expectation_gap": str(parsed.get("expectation_gap") or "").strip()[:300],
        "key_signposts": [
            str(x).strip()[:120] for x in (parsed.get("key_signposts") or []) if str(x).strip()
        ][:4],
    }
    return _store_ai_research(symbol, ev_hash, model_id or "default", clean_payload)
