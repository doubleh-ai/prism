"""Translate free-form indicator descriptions into the Prism indicator DSL."""

import json
import logging
import re

from fastapi import HTTPException

from .dsl import validate
from .formula import compile_formula, formula_history, looks_like_formula
from .models import SCAN_BOARDS, SCAN_MARKETS

log = logging.getLogger("prism.indicators")

_CODELIKE_BOARDS = {
    "688": "star",
    "689": "star",
    "30": "gem",
    "300": "gem",
    "301": "gem",
    "83": "bse",
    "8": "bse",
    "4": "bse",
    "92": "bse",
}

_SCHEMA = """
你是量化指标翻译器。把用户的自然语言、通达信/同花顺风格公式、或简单口语描述
翻译成 Prism 指标 DSL。只输出 JSON，不要解释。

输出 schema:
{
  "name": "指标名",
  "kind": "plot|signal",
  "description": "一句话说明",
  "dsl": <表达式节点>,
  "params": {"items":[{"key":"window","label":"周期","value":20,"min":2,"max":250,"step":1,"unit":"日"}]},
  "plan": {"universe":"watchlist","period":"1d","lookback":120,"trigger_window":5,"combine":"all","score":"recent_signal","direction":"desc","markets":["SH","SZ","BJ"],"boards":["main","gem","star","bse"],"exclude_st":true,"min_turnover":0,"max_results":100,"steps":[],"risk_controls":[]},
  "visual": {"style":"signal_track|overlay|zone","color":"#60a5fa","marker":"▲","track":true,"zone":false}
}

DSL 节点必须是只含一个 key 的 dict:
基础指标: {"ma":N}, {"ema":N}, {"vol":0}, {"amount":0}, {"ma_vol":N},
{"vol_ratio":N}, {"turnover_rate":0}, {"price_pos":N},
{"price":"close|open|high|low"}, {"rsi":N}, {"kdj_k":N},
{"boll_upper":[N,K]}, {"boll_mid":N}, {"boll_lower":[N,K]},
{"macd_dif":[F,S]}, {"macd_dea":[F,S,SIG]}
基本面: {"fund":"pe|pb|roe|revenue_growth|market_cap|dividend_yield"}
常量: {"const":2}; 参数: {"param":["key", 默认值]}
算术: {"add":[a,b]}, {"sub":[a,b]}, {"mul":[a,b]}, {"div":[a,b]}
比较: {"gt":[a,b]}, {"lt":[a,b]}, {"ge":[a,b]}, {"le":[a,b]}, {"eq":[a,b]}
逻辑: {"and":[a,b]}, {"or":[a,b]}, {"not":[a]}
时序: {"cross_up":[a,b]}, {"cross_down":[a,b]}, {"highest":[a,N]},
{"lowest":[a,N]}, {"ref":[a,N]}, {"pct_change":[a,N]}, {"slope":[a,N]},
{"count":[cond,N]}, {"within":[cond,N]}, {"range_pct":[a,N]}

kind=plot 表示画线；kind=signal 表示触发条件。优先使用 param 节点，让用户可调。
“前 N 日均量”必须排除触发当日，使用 {"ref":[{"ma_vol":N},1]}；多个条件必须用嵌套 {"and":[a,b]} 合成一个 signal。
"""

_EXAMPLES = """
输入「MACD金叉」:
{"name":"MACD金叉","kind":"signal","description":"DIF 上穿 DEA","dsl":{"cross_up":[{"macd_dif":[{"param":["fast",12]},{"param":["slow",26]}]},{"macd_dea":[{"param":["fast",12]},{"param":["slow",26]},{"param":["signal",9]}]}]},"params":{"items":[{"key":"fast","label":"快线 EMA","value":12,"min":3,"max":30,"step":1},{"key":"slow","label":"慢线 EMA","value":26,"min":5,"max":80,"step":1},{"key":"signal","label":"信号线","value":9,"min":3,"max":30,"step":1}]},"plan":{},"visual":{"style":"signal_track","color":"#60a5fa","marker":"▲","track":true,"zone":false}}

输入「5日线上穿20日线且放量2倍」:
{"name":"放量均线金叉","kind":"signal","description":"短均线上穿长均线且成交量放大","dsl":{"and":[{"cross_up":[{"ma":{"param":["fast",5]}},{"ma":{"param":["slow",20]}}]},{"gt":[{"vol":0},{"mul":[{"param":["multiplier",2]},{"ref":[{"ma_vol":{"param":["vol_window",5]}},1]}]}]}]},"params":{"items":[{"key":"fast","label":"短均线","value":5,"min":2,"max":60,"step":1},{"key":"slow","label":"长均线","value":20,"min":5,"max":250,"step":1},{"key":"vol_window","label":"前序均量窗口","value":5,"min":2,"max":60,"step":1},{"key":"multiplier","label":"放量倍数","value":2,"min":1,"max":10,"step":0.1,"unit":"x"}]},"plan":{},"visual":{"style":"signal_track","color":"#22c55e","marker":"▲","track":true,"zone":false}}

输入「5日线上穿10日线，10日线上穿20日线，成交量大于前五日均量3倍」:
{"name":"多级均线放量共振(5/10/20)","kind":"signal","description":"两次均线上穿与前序量能同时确认","dsl":{"and":[{"and":[{"within":[{"cross_up":[{"ma":{"param":["fast",5]}},{"ma":{"param":["mid",10]}}]},{"param":["sync_window",1]}]},{"within":[{"cross_up":[{"ma":{"param":["mid",10]}},{"ma":{"param":["slow",20]}}]},{"param":["sync_window",1]}]}]},{"gt":[{"vol":0},{"mul":[{"param":["multiplier",3]},{"ref":[{"ma_vol":{"param":["baseline_window",5]}},1]}]}]}]},"params":{"items":[{"key":"fast","label":"短期均线","value":5,"min":2,"max":30,"step":1},{"key":"mid","label":"中期均线","value":10,"min":3,"max":120,"step":1},{"key":"slow","label":"长期均线","value":20,"min":5,"max":250,"step":1},{"key":"sync_window","label":"交叉共振窗口","value":1,"min":1,"max":10,"step":1},{"key":"baseline_window","label":"前序均量窗口","value":5,"min":2,"max":60,"step":1},{"key":"multiplier","label":"放量倍数","value":3,"min":1,"max":10,"step":0.1,"unit":"x"}]},"plan":{},"visual":{"style":"signal_track","color":"#d6332f","marker":"▲","track":true,"zone":false}}

输入「换手率大于6，量比2.8到3.8，成交量在5日线之上」:
{"name":"量价启动严选(换手>6%·量比2.8-3.8·量上5日线)","kind":"signal","description":"当日成交量站上5日均量线，且换手率>6%、量比介于2.8~3.8","dsl":{"and":[{"and":[{"gt":[{"vol":0},{"ma_vol":{"param":["mavol_window",5]}}]},{"gt":[{"turnover_rate":0},{"param":["turnover_min",6]}]}]},{"and":[{"ge":[{"vol_ratio":5},{"param":["vol_ratio_min",2.8]}]},{"le":[{"vol_ratio":5},{"param":["vol_ratio_max",3.8]}]}]}]},"params":{"items":[{"key":"mavol_window","label":"均量周期","value":5,"min":2,"max":60,"step":1,"unit":"日"},{"key":"turnover_min","label":"换手率下限","value":6,"min":0.5,"max":50,"step":0.5,"unit":"%"},{"key":"vol_ratio_min","label":"量比下限","value":2.8,"min":0.5,"max":15,"step":0.1,"unit":"x"},{"key":"vol_ratio_max","label":"量比上限","value":3.8,"min":1,"max":20,"step":0.1,"unit":"x"}]},"plan":{},"visual":{"style":"signal_track","color":"#d6332f","marker":"▲","track":true,"zone":false}}
"""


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


def _base_plan(kind="signal", **extra):
    plan = {
        "universe": "watchlist",
        "period": "1d",
        "lookback": 120,
        "trigger_window": 5,
        "combine": "all",
        "score": "recent_signal" if kind == "signal" else "latest_value",
        "direction": "desc",
        "markets": list(SCAN_MARKETS),
        "boards": list(SCAN_BOARDS),
        "exclude_st": True,
        "min_turnover": 0,
        "max_results": 100,
        "steps": [
            "先在当前 K 线验证触发点",
            "再用自选股扫描最近 5 根 K 线",
            "最后结合成交额、基本面和题材位置复核",
        ],
        "risk_controls": [
            "技术信号只作为筛选线索，不直接替代交易决策",
            "对流动性不足、财报异常和停牌数据保持谨慎",
        ],
    }
    plan.update(extra)
    return plan


def _visual(style="signal_track", color="#60a5fa", marker="▲"):
    return {
        "style": style,
        "color": color,
        "marker": marker,
        "track": style in {"signal_track", "zone"},
        "zone": style == "zone",
    }


def _param_values(params):
    if not isinstance(params, dict):
        return {}
    out = {}
    for item in params.get("items", []):
        if isinstance(item, dict) and item.get("key"):
            out[item["key"]] = item.get("value")
    return out


def _out(name, kind, description, dsl, params=None, plan=None, visual=None, source="rule"):
    params = params or {}
    if not validate(dsl, _param_values(params)):
        return None
    return {
        "name": name,
        "kind": kind,
        "description": description,
        "dsl": dsl,
        "params": params,
        "plan": plan or _base_plan(kind),
        "visual": visual or _visual("signal_track" if kind == "signal" else "overlay"),
        "source": source,
    }


def _ma_numbers(raw, compact):
    scrubbed = re.sub(r"\d+\s*(?:日|天)?均量线?", "", raw)
    nums = [int(x) for x in re.findall(r"MA\s*\(\s*(?:CLOSE|C)\s*,\s*(\d+)\s*\)", compact)]
    nums += [int(x) for x in re.findall(r"(?<![A-Z])MA\s*(\d+)\b", compact)]
    nums += [int(x) for x in re.findall(r"(\d+)\s*(?:日|天)?(?:均线|线)", scrubbed)]
    seen = []
    for n in nums:
        if 1 < n <= 300 and n not in seen:
            seen.append(n)
    return seen


_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _small_number(token, default=None):
    text = str(token or "").strip()
    try:
        return float(text)
    except ValueError:
        pass
    if text == "十":
        return 10
    if "十" in text:
        left, right = text.split("十", 1)
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(text, default)


def _volume_terms(raw):
    upper = raw.upper()
    present = any(word in raw for word in ("成交量", "放量", "量能", "倍量")) or "VOL" in upper
    if not present:
        return False, 5, 2.0

    number_token = r"[0-9]+(?:\.[0-9]+)?|[零一二两三四五六七八九十]+"
    multiplier = 2.0
    multiples = re.findall(rf"({number_token})\s*倍", raw, re.I)
    if multiples:
        multiplier = float(_small_number(multiples[-1], 2.0))

    baseline_window = 5
    patterns = [
        rf"(?:前|近|最近|过去)\s*({number_token})\s*(?:日|天)",
        rf"({number_token})\s*(?:日|天)(?:均量|平均(?:成交)?量)",
    ]
    for pattern in patterns:
        match = re.search(pattern, raw, re.I)
        if match:
            baseline_window = int(_small_number(match.group(1), 5))
            break
    return True, max(2, min(60, baseline_window)), max(1.0, min(10.0, multiplier))


def _ma_cross(left_key, left, right_key, right, sync_window=1):
    return {
        "within": [
            {
                "cross_up": [
                    {"ma": {"param": [left_key, left]}},
                    {"ma": {"param": [right_key, right]}},
                ]
            },
            {"param": ["sync_window", sync_window]},
        ]
    }


def _prior_volume_condition(window, multiplier):
    return {
        "gt": [
            {"vol": 0},
            {
                "mul": [
                    {"param": ["multiplier", multiplier]},
                    {
                        "ref": [
                            {"ma_vol": {"param": ["baseline_window", window]}},
                            1,
                        ]
                    },
                ]
            },
        ]
    }


def _fmt_num(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{val:g}"


def _and_chain(nodes: list[dict]) -> dict:
    acc = nodes[0]
    for nxt in nodes[1:]:
        acc = {"and": [acc, nxt]}
    return acc


def _translate_turnover_vol_mavol(raw: str, compact: str) -> dict | None:
    norm = (
        raw.replace("换收率", "换手率")
        .replace("换收", "换手")
        .replace("～", "~")
        .replace("—", "-")
        .replace("－", "-")
        .replace("＞", ">")
        .replace("＜", "<")
        .replace("％", "%")
    )
    has_explicit_multiple = bool(re.search(r"([0-9]+(?:\.[0-9]+)?|[一二两三四五六七八九十]+)\s*倍", norm))

    mavol_win: int | None = None
    number_tok = r"[0-9]+|[零一二两三四五六七八九十]+"
    mavol_patterns = [
        rf"成交量[^，。,;；]{{0,8}}?({number_tok})\s*(?:日|天)?(?:均量线?|均线|线)\s*(?:之上|以上|上方)",
        rf"(?:成交量|量能)\s*(?:站上|高于|大于|突破|>=|>)\s*({number_tok})\s*(?:日|天)?(?:均量线?|均线|线)",
        rf"(?:量上|站上)\s*({number_tok})\s*(?:日|天)?均量线?",
        rf"量上\s*({number_tok})\s*(?:日|天)?线",
        rf"({number_tok})\s*(?:日|天)?均量线\s*(?:之上|以上|上方)",
    ]
    if not has_explicit_multiple or any(k in norm for k in ("之上", "以上", "量上", "换手", "量比")):
        for pat in mavol_patterns:
            m = re.search(pat, norm)
            if m:
                parsed = _small_number(m.group(1), 5)
                if parsed:
                    mavol_win = max(2, min(120, int(parsed)))
                    break
        if mavol_win is None:
            m_fml = re.search(r"VOL(?:UME)?\s*>=?\s*(?:MAVOL|MA_VOL|MA\(VOL,)\s*(\d+)", compact)
            if m_fml:
                mavol_win = max(2, min(120, int(m_fml.group(1))))

    price_ma_win: int | None = None
    if any(k in norm for k in ("价量齐上", "量价齐上", "价量双上", "量价双上")):
        m_both = re.search(rf"({number_tok})\s*(?:日|天)?(?:均线|线)", norm)
        w = int(_small_number(m_both.group(1), 5)) if m_both else (mavol_win or 5)
        price_ma_win = max(2, min(250, w))
        mavol_win = mavol_win or price_ma_win
    else:
        m_px = re.search(
            rf"(?:收盘价?|股价|价格)[^，。,;；]{{0,6}}?(?:站上|高于|大于|突破|在)\s*({number_tok})\s*(?:日|天)?(?:均线|线)",
            norm,
        )
        if m_px:
            price_ma_win = max(2, min(250, int(_small_number(m_px.group(1), 5))))

    tr_min: float | None = None
    tr_max: float | None = None
    m_tr_rng = re.search(
        r"换手(?:率)?\s*(?:在|介于|大于|高于|为|是|:|：)?\s*(\d+(?:\.\d+)?)\s*%?\s*(?:[-~至到]|与|和)\s*(\d+(?:\.\d+)?)\s*%?",
        norm,
    )
    if m_tr_rng:
        tr_min, tr_max = sorted((float(m_tr_rng.group(1)), float(m_tr_rng.group(2))))
    else:
        m_tr_gt = re.search(
            r"换手(?:率)?\s*(?:>=|≥|>|大于|高于|超过|不低于|不少于)\s*(\d+(?:\.\d+)?)\s*%?",
            norm,
        ) or re.search(r"换手(?:率)?\s*(\d+(?:\.\d+)?)\s*%?\s*(?:以上|之上)", norm)
        if m_tr_gt:
            tr_min = float(m_tr_gt.group(1))
        m_tr_lt = re.search(
            r"换手(?:率)?\s*(?:<=|≤|<|小于|低于|不足|不超过)\s*(\d+(?:\.\d+)?)\s*%?",
            norm,
        ) or re.search(r"换手(?:率)?\s*(\d+(?:\.\d+)?)\s*%?\s*(?:以下|之下)", norm)
        if m_tr_lt:
            tr_max = float(m_tr_lt.group(1))
        if tr_min is None and tr_max is None:
            if "高换手" in norm:
                tr_min = 5.0
            elif "低换手" in norm:
                tr_max = 3.0

    vr_min: float | None = None
    vr_max: float | None = None
    m_vr_rng = re.search(
        r"量比\s*(?:在|介于|大于|高于|为|是|:|：)?\s*(\d+(?:\.\d+)?)\s*(?:倍|x|X)?\s*(?:[-~至到]|与|和)\s*(\d+(?:\.\d+)?)",
        norm,
    )
    if m_vr_rng:
        vr_min, vr_max = sorted((float(m_vr_rng.group(1)), float(m_vr_rng.group(2))))
    else:
        m_vr_gt = re.search(
            r"量比\s*(?:>=|≥|>|大于|高于|超过|不低于|不少于)\s*(\d+(?:\.\d+)?)",
            norm,
        ) or re.search(r"量比\s*(\d+(?:\.\d+)?)\s*(?:倍|x|X)?\s*(?:以上|之上)", norm)
        if m_vr_gt:
            vr_min = float(m_vr_gt.group(1))
        m_vr_lt = re.search(
            r"量比\s*(?:<=|≤|<|小于|低于|不足|不超过)\s*(\d+(?:\.\d+)?)",
            norm,
        ) or re.search(r"量比\s*(\d+(?:\.\d+)?)\s*(?:倍|x|X)?\s*(?:以下|之下)", norm)
        if m_vr_lt:
            vr_max = float(m_vr_lt.group(1))
        if vr_min is None and vr_max is None:
            if "高量比" in norm:
                vr_min = 2.0
            elif "低量比" in norm:
                vr_max = 1.2

    named_tag = ""
    if "启动信号" in norm or "严选启动" in norm:
        named_tag = "启动信号"
        if tr_min is None:
            tr_min = 6.0 if "严选" in norm else 5.0
        if vr_min is None and vr_max is None:
            vr_min, vr_max = (2.8, 3.8) if "严选" in norm else (2.0, 3.0)
    elif "行情加速" in norm:
        named_tag = "行情加速"
        if tr_min is None and tr_max is None:
            tr_min, tr_max = 5.0, 10.0
        if vr_min is None and vr_max is None:
            vr_min, vr_max = 3.0, 5.0
    elif "巨量异动" in norm:
        named_tag = "巨量异动"
        if tr_min is None:
            tr_min = 10.0
        if vr_min is None:
            vr_min = 5.0
    elif "虚涨诱多" in norm or "对倒诱多" in norm:
        named_tag = "虚涨诱多预警"
        if tr_min is None:
            tr_min = 5.0
        if vr_max is None:
            vr_max = 2.0
    elif "主力控盘" in norm or "锁仓持有" in norm:
        named_tag = "高位缩量控盘"
        if tr_max is None:
            tr_max = 3.0
        if vr_max is None:
            vr_max = 1.2

    pos_mode: str | None = None
    if any(k in norm for k in ("低位", "筑底")) or ("吸筹" in norm and "高位" not in norm):
        pos_mode = "low"
        if tr_min is None and vr_min is None and mavol_win is None and "吸筹" in norm:
            tr_min, vr_min = 5.0, 2.0
    elif any(k in norm for k in ("高位", "离场", "出货")):
        pos_mode = "high"
        if tr_min is None and vr_min is None and vr_max is None and mavol_win is None:
            tr_min, vr_min = 8.0, 3.0

    has_any = any(x is not None for x in (mavol_win, tr_min, tr_max, vr_min, vr_max, pos_mode))
    if not has_any:
        return None
    if pos_mode is not None and all(x is None for x in (mavol_win, tr_min, tr_max, vr_min, vr_max)):
        return None

    # Standalone "成交量在N日均量之上" (matches BUILTIN exactly when N=5)
    if (
        mavol_win is not None
        and price_ma_win is None
        and all(x is None for x in (tr_min, tr_max, vr_min, vr_max, pos_mode))
    ):
        params = {
            "items": [
                _param("mavol_window", "均量周期", mavol_win, 2, 120, 1, "日"),
                _param("vol_mult", "均量倍数", 1, 0.5, 5, 0.1, "x"),
            ]
        }
        dsl = {
            "gt": [
                {"vol": 0},
                {"mul": [{"param": ["vol_mult", 1]}, {"ma_vol": {"param": ["mavol_window", mavol_win]}}]},
            ]
        }
        return _out(
            f"成交量在{mavol_win}日均量之上",
            "signal",
            f"当日成交量站上 {mavol_win} 日均量线（VOL > MAVOL{mavol_win}）",
            dsl,
            params,
            _base_plan("signal", universe="market"),
            _visual("signal_track", "#f59e0b"),
        )

    conds: list[dict] = []
    items: list[dict] = []
    desc_parts: list[str] = []

    if price_ma_win is not None:
        items.append(_param("fast", "价格均线", price_ma_win, 2, 250, 1, "日"))
        conds.append({"gt": [{"price": "close"}, {"ma": {"param": ["fast", price_ma_win]}}]})
        desc_parts.append(f"收盘价站上 {price_ma_win} 日均线")

    if mavol_win is not None:
        items.append(_param("mavol_window", "均量周期", mavol_win, 2, 120, 1, "日"))
        conds.append({"gt": [{"vol": 0}, {"ma_vol": {"param": ["mavol_window", mavol_win]}}]})
        desc_parts.append(f"成交量在 {mavol_win} 日均量线之上")

    if tr_min is not None and tr_max is not None:
        items.append(_param("turnover_min", "换手率下限", tr_min, 0.2, 50, 0.5, "%"))
        items.append(_param("turnover_max", "换手率上限", tr_max, 0.5, 70, 0.5, "%"))
        conds.append({"ge": [{"turnover_rate": 0}, {"param": ["turnover_min", tr_min]}]})
        conds.append({"le": [{"turnover_rate": 0}, {"param": ["turnover_max", tr_max]}]})
        desc_parts.append(f"换手率 {_fmt_num(tr_min)}%-{_fmt_num(tr_max)}%")
    elif tr_min is not None:
        items.append(_param("turnover_min", "换手率下限", tr_min, 0.2, 50, 0.5, "%"))
        conds.append({"gt": [{"turnover_rate": 0}, {"param": ["turnover_min", tr_min]}]})
        desc_parts.append(f"换手率>{_fmt_num(tr_min)}%")
    elif tr_max is not None:
        items.append(_param("turnover_max", "换手率上限", tr_max, 0.2, 50, 0.5, "%"))
        conds.append({"lt": [{"turnover_rate": 0}, {"param": ["turnover_max", tr_max]}]})
        desc_parts.append(f"换手率<{_fmt_num(tr_max)}%")

    vr_ref: dict | int = (
        {"param": ["mavol_window", mavol_win]} if mavol_win is not None else {"param": ["vol_window", 5]}
    )
    if (vr_min is not None or vr_max is not None) and mavol_win is None:
        items.append(_param("vol_window", "量比均量窗口", 5, 2, 30, 1, "日"))
    if vr_min is not None and vr_max is not None:
        items.append(_param("vol_ratio_min", "量比下限", vr_min, 0.2, 20, 0.1, "x"))
        items.append(_param("vol_ratio_max", "量比上限", vr_max, 0.5, 30, 0.1, "x"))
        conds.append({"ge": [{"vol_ratio": vr_ref}, {"param": ["vol_ratio_min", vr_min]}]})
        conds.append({"le": [{"vol_ratio": vr_ref}, {"param": ["vol_ratio_max", vr_max]}]})
        desc_parts.append(f"量比 {_fmt_num(vr_min)}-{_fmt_num(vr_max)}")
    elif vr_min is not None:
        items.append(_param("vol_ratio_min", "量比下限", vr_min, 0.2, 20, 0.1, "x"))
        conds.append({"gt": [{"vol_ratio": vr_ref}, {"param": ["vol_ratio_min", vr_min]}]})
        desc_parts.append(f"量比>{_fmt_num(vr_min)}")
    elif vr_max is not None:
        items.append(_param("vol_ratio_max", "量比上限", vr_max, 0.2, 20, 0.1, "x"))
        conds.append({"lt": [{"vol_ratio": vr_ref}, {"param": ["vol_ratio_max", vr_max]}]})
        desc_parts.append(f"量比<{_fmt_num(vr_max)}")

    if pos_mode == "low":
        items.append(_param("pos_window", "分位回看窗口", 60, 20, 250, 5, "日"))
        items.append(_param("pos_max", "低位分位上限", 38, 10, 60, 2, "%"))
        conds.append({"le": [{"price_pos": {"param": ["pos_window", 60]}}, {"param": ["pos_max", 38]}]})
        desc_parts.append("60日低位区间")
    elif pos_mode == "high":
        items.append(_param("pos_window", "分位回看窗口", 60, 20, 250, 5, "日"))
        items.append(_param("pos_min", "高位分位下限", 68, 50, 95, 2, "%"))
        conds.append({"ge": [{"price_pos": {"param": ["pos_window", 60]}}, {"param": ["pos_min", 68]}]})
        desc_parts.append("60日高位区间")

    if not conds:
        return None

    is_bear = any(k in norm for k in ("诱多", "撤退", "离场", "出货", "减仓", "回落")) or (
        tr_min is not None and tr_min >= 5 and vr_max is not None and vr_max <= 2 and vr_min is None
    )

    if (
        mavol_win == 5
        and price_ma_win is None
        and tr_min == 6
        and tr_max is None
        and vr_min == 2.8
        and vr_max == 3.8
        and pos_mode is None
    ):
        name = "量价启动严选(换手>6%·量比2.8-3.8·量上5日线)"
    elif (
        mavol_win is None
        and price_ma_win is None
        and tr_min == 5
        and tr_max == 10
        and vr_min == 3
        and vr_max == 5
        and pos_mode is None
    ):
        name = "行情加速(换手5-10%·量比3-5)"
    elif (
        mavol_win is None
        and price_ma_win is None
        and tr_min == 5
        and tr_max is None
        and vr_min is None
        and vr_max == 2
        and pos_mode is None
    ):
        name = "虚涨诱多预警(换手>5%·量比<2)"
    elif price_ma_win is not None and mavol_win is not None and tr_min is None and vr_min is None:
        name = f"价量齐上{price_ma_win}日线"
    elif named_tag:
        name = f"{named_tag}({'·'.join(desc_parts[:2])})"
    else:
        short_bits = []
        if tr_min is not None and tr_max is not None:
            short_bits.append(f"换手{_fmt_num(tr_min)}-{_fmt_num(tr_max)}%")
        elif tr_min is not None:
            short_bits.append(f"换手>{_fmt_num(tr_min)}%")
        elif tr_max is not None:
            short_bits.append(f"换手<{_fmt_num(tr_max)}%")
        if vr_min is not None and vr_max is not None:
            short_bits.append(f"量比{_fmt_num(vr_min)}-{_fmt_num(vr_max)}")
        elif vr_min is not None:
            short_bits.append(f"量比>{_fmt_num(vr_min)}")
        elif vr_max is not None:
            short_bits.append(f"量比<{_fmt_num(vr_max)}")
        if mavol_win is not None:
            short_bits.append(f"量上{mavol_win}日线")
        if pos_mode == "low":
            short_bits.append("低位")
        elif pos_mode == "high":
            short_bits.append("高位")
        name = (
            ("量价共振(" + "·".join(short_bits) + ")")
            if len(short_bits) > 1
            else (short_bits[0] if short_bits else "量价换手筛选")
        )

    trig_win = (
        1 if (tr_min is not None or tr_max is not None or vr_min is not None or vr_max is not None) else 5
    )
    visual = (
        _visual("signal_track", "#26a69a", "▼")
        if is_bear
        else _visual("signal_track", "#d6332f" if (tr_min and vr_min) else "#22c55e", "▲")
    )
    return _out(
        name[:60],
        "signal",
        "且".join(desc_parts),
        _and_chain(conds),
        {"items": items},
        _base_plan("signal", universe="market", trigger_window=trig_win),
        visual,
    )


def _rule_translate(user_input: str) -> dict | None:
    raw = (user_input or "").strip()
    upper = raw.upper()
    compact = re.sub(r"\s+", "", upper)

    if kdj_cross := re.fullmatch(r"KDJ(?:出现|形成)?(金叉|死叉)[。！？]?", compact):
        rising = kdj_cross[1] == "金叉"
        op = "cross_up" if rising else "cross_down"
        k_line = {"kdj_k": {"param": ["window", 9]}}
        # The standard D-line smoothing weight is 1/3, equivalent to EMA span 5.
        d_line = {"series_ema": [k_line, 5]}
        return _out(
            f"KDJ{kdj_cross[1]}",
            "signal",
            "K 上穿 D" if rising else "K 下穿 D",
            {op: [k_line, d_line]},
            {"items": [_param("window", "KDJ周期", 9, 2, 60, 1, "日")]},
        )

    if re.fullmatch(r"均线多头排列[。！？]?", compact):
        windows = (("fast", "短期均线", 5), ("mid", "中期均线", 10), ("slow", "长期均线", 20))
        fast, mid, slow = ({"ma": {"param": [key, n]}} for key, _, n in windows)
        return _out(
            "均线多头排列",
            "signal",
            "短期均线高于中期均线，中期均线高于长期均线",
            {"and": [{"gt": [fast, mid]}, {"gt": [mid, slow]}]},
            {"items": [_param(key, label, n, 2, 250, 1, "日") for key, label, n in windows]},
        )

    if (
        "MACD" in compact
        and any(x in raw for x in ("金叉", "上穿", "上叉"))
        or "MACD" in compact
        and "CROSS" in compact
    ):
        params = {
            "items": [
                _param("fast", "快线 EMA", 12, 3, 30, 1, "日"),
                _param("slow", "慢线 EMA", 26, 5, 80, 1, "日"),
                _param("signal", "信号线", 9, 3, 30, 1, "日"),
            ]
        }
        dsl = {
            "cross_up": [
                {"macd_dif": [{"param": ["fast", 12]}, {"param": ["slow", 26]}]},
                {"macd_dea": [{"param": ["fast", 12]}, {"param": ["slow", 26]}, {"param": ["signal", 9]}]},
            ]
        }
        return _out(
            "MACD金叉",
            "signal",
            "DIF 上穿 DEA",
            dsl,
            params,
            _base_plan("signal"),
            _visual("signal_track", "#60a5fa"),
        )

    ma_nums = _ma_numbers(raw, compact)
    wants_cross = (
        any(x in raw for x in ("金叉", "上穿", "上叉")) or "CROSS" in compact or "CROSSOVER" in compact
    )
    has_volume, baseline_window, volume_multiplier = _volume_terms(raw)
    if len(ma_nums) >= 3 and wants_cross:
        fast, mid, slow = sorted(ma_nums[:3])
        params = {
            "items": [
                _param("fast", "短期均线", fast, 2, 30, 1, "日"),
                _param("mid", "中期均线", mid, 3, 120, 1, "日"),
                _param("slow", "长期均线", slow, 5, 250, 1, "日"),
                _param("sync_window", "交叉共振窗口", 1, 1, 10, 1, "日"),
            ]
        }
        cross_pair = {
            "and": [
                _ma_cross("fast", fast, "mid", mid),
                _ma_cross("mid", mid, "slow", slow),
            ]
        }
        if has_volume:
            params["items"].extend(
                [
                    _param("baseline_window", "前序均量窗口", baseline_window, 2, 60, 1, "日"),
                    _param("multiplier", "放量倍数", volume_multiplier, 1, 10, 0.1, "x"),
                ]
            )
            dsl = {"and": [cross_pair, _prior_volume_condition(baseline_window, volume_multiplier)]}
            return _out(
                f"多级均线放量共振({fast}/{mid}/{slow})",
                "signal",
                "两次均线上穿与前序量能同时确认",
                dsl,
                params,
                _base_plan("signal", universe="market", lookback=180),
                _visual("signal_track", "#d6332f"),
            )
        return _out(
            f"多级均线共振({fast}/{mid}/{slow})",
            "signal",
            "短中长期均线依次上穿",
            cross_pair,
            params,
            _base_plan("signal", universe="market", lookback=180),
            _visual("signal_track", "#d6332f"),
        )

    if len(ma_nums) >= 2 and wants_cross:
        fast, slow = sorted(ma_nums[:2])
        params = {
            "items": [
                _param("fast", "短均线", fast, 2, 60, 1, "日"),
                _param("slow", "长均线", slow, 5, 250, 1, "日"),
            ]
        }
        dsl = {"cross_up": [{"ma": {"param": ["fast", fast]}}, {"ma": {"param": ["slow", slow]}}]}
        if has_volume:
            mult = volume_multiplier
            params["items"].extend(
                [
                    _param("vol_window", "均量窗口", baseline_window, 2, 60, 1, "日"),
                    _param("multiplier", "放量倍数", mult, 1, 10, 0.1, "x"),
                ]
            )
            dsl = {
                "and": [
                    dsl,
                    {
                        "gt": [
                            {"vol": 0},
                            {
                                "mul": [
                                    {"param": ["multiplier", mult]},
                                    {"ref": [{"ma_vol": {"param": ["vol_window", baseline_window]}}, 1]},
                                ]
                            },
                        ]
                    },
                ]
            }
            return _out(
                "放量均线金叉",
                "signal",
                "短均线上穿长均线且成交量放大",
                dsl,
                params,
                _base_plan("signal"),
                _visual("signal_track", "#22c55e"),
            )
        return _out(
            f"均线金叉({fast}/{slow})",
            "signal",
            "短均线上穿长均线",
            dsl,
            params,
            _base_plan("signal"),
            _visual("signal_track", "#22c55e"),
        )

    price_move = re.search(
        r"(?:^|收盘价?|股价|价格|放量)\s*(站上|高于|突破|上穿)\s*(?:MA\s*)?(\d+)\s*(?:日|天)?(?:均线|线)?",
        raw,
        re.I,
    )
    if (
        price_move
        and has_volume
        and not any(term in raw for term in ("换手", "换收", "量比", "低位", "高位"))
    ):
        relation, number = price_move.groups()
        window = int(number)
        if window in ma_nums:
            items = [
                _param("window", "价格均线周期", window, 2, 300, 1, "日"),
                _param("baseline_window", "前序均量周期", baseline_window, 2, 60, 1, "日"),
                _param("multiplier", "放量倍数", volume_multiplier, 1, 10, 0.1, "x"),
            ]
            op = "cross_up" if relation in ("突破", "上穿") else "gt"
            price_condition = {op: [{"price": "close"}, {"ma": {"param": ["window", window]}}]}
            return _out(
                f"放量{relation}{window}日线",
                "signal",
                f"收盘价{relation}{window}日均线，成交量超过前{baseline_window}日均量的{volume_multiplier:g}倍",
                {"and": [price_condition, _prior_volume_condition(baseline_window, volume_multiplier)]},
                {"items": items},
                _base_plan("signal", lookback=max(120, window + 5)),
            )

    tv_combo = _translate_turnover_vol_mavol(raw, compact)
    if tv_combo:
        return tv_combo

    price_drop = re.fullmatch(r"(?:收盘价?|股价|价格)?跌破\d+日(?:均线|线)[。！？]?", compact)
    if ma_nums and (price_drop or any(x in raw for x in ("站上", "突破", "高于")) or ">" in compact):
        n = ma_nums[0]
        params = {"items": [_param("window", "均线周期", n, 2, 300, 1, "日")]}
        op = "cross_down" if price_drop else "gt"
        dsl = {op: [{"price": "close"}, {"ma": {"param": ["window", n]}}]}
        return _out(
            f"收盘跌破MA{n}" if price_drop else f"收盘站上MA{n}",
            "signal",
            "收盘价下穿指定均线" if price_drop else "收盘价高于指定均线",
            dsl,
            params,
            _base_plan("signal", lookback=max(120, n + 5)),
            _visual("signal_track", "#ef4444" if price_drop else "#34d399"),
        )

    rsi = re.search(r"RSI\s*\(?\s*(\d+)?\s*\)?", compact)
    if rsi:
        n = int(rsi.group(1) or 14)
        threshold = 30 if any(x in raw for x in ("超卖", "低于", "小于")) or "<" in compact else 50
        params = {
            "items": [
                _param("window", "RSI周期", n, 2, 60, 1, "日"),
                _param("threshold", "阈值", threshold, 5, 95, 1),
            ]
        }
        if any(x in raw for x in ("上穿", "反弹", "金叉")) or "CROSS" in compact:
            dsl = {"cross_up": [{"rsi": {"param": ["window", n]}}, {"param": ["threshold", threshold]}]}
            name, desc = "RSI反弹", "RSI 上穿阈值"
        else:
            dsl = {"lt": [{"rsi": {"param": ["window", n]}}, {"param": ["threshold", threshold]}]}
            name, desc = "RSI低位", "RSI 低于阈值"
        return _out(
            name, "signal", desc, dsl, params, _base_plan("signal"), _visual("signal_track", "#f59e0b")
        )

    if has_volume or "MA(VOL" in compact:
        mult = volume_multiplier
        params = {
            "items": [
                _param("vol_window", "均量窗口", baseline_window, 2, 60, 1, "日"),
                _param("multiplier", "放量倍数", mult, 1, 10, 0.1, "x"),
            ]
        }
        dsl = {
            "gt": [
                {"vol": 0},
                {
                    "mul": [
                        {"param": ["multiplier", mult]},
                        {"ref": [{"ma_vol": {"param": ["vol_window", baseline_window]}}, 1]},
                    ]
                },
            ]
        }
        return _out(
            "放量突破",
            "signal",
            "成交量大于指定均量倍数",
            dsl,
            params,
            _base_plan("signal"),
            _visual("signal_track", "#ef4444"),
        )

    high = re.search(r"(?:突破|新高|最高).{0,8}?(\d+)", raw)
    if high:
        n = int(high.group(1))
        params = {"items": [_param("window", "突破窗口", n, 5, 250, 1, "日")]}
        dsl = {"ge": [{"price": "close"}, {"highest": [{"price": "close"}, {"param": ["window", n]}]}]}
        return _out(
            f"{n}日收盘新高",
            "signal",
            "收盘价接近或突破窗口新高",
            dsl,
            params,
            _base_plan("signal"),
            _visual("signal_track", "#8b5cf6"),
        )

    pct = re.search(r"(?:涨幅|收益|PCT).{0,8}?(\d+(?:\.\d+)?)\s*%", raw, re.I)
    if pct:
        threshold = float(pct.group(1))
        params = {
            "items": [
                _param("window", "回看窗口", 20, 2, 120, 1, "日"),
                _param("threshold", "涨幅阈值", threshold, 1, 80, 0.5, "%"),
            ]
        }
        dsl = {
            "gt": [
                {"pct_change": [{"price": "close"}, {"param": ["window", 20]}]},
                {"param": ["threshold", threshold]},
            ]
        }
        return _out(
            "阶段涨幅突破",
            "signal",
            "指定窗口涨幅超过阈值",
            dsl,
            params,
            _base_plan("signal"),
            _visual("signal_track", "#0ea5e9"),
        )

    if "BOLL" in compact or "布林" in raw:
        params = {
            "items": [
                _param("window", "布林周期", 20, 5, 120, 1, "日"),
                _param("std", "标准差倍数", 2, 1, 4, 0.1),
            ]
        }
        dsl = {"boll_upper": [{"param": ["window", 20]}, {"param": ["std", 2]}]}
        return _out(
            "BOLL上轨",
            "plot",
            "布林带上轨",
            dsl,
            params,
            _base_plan("plot"),
            _visual("overlay", "#f59e0b", ""),
        )

    return None


def _formula_plan(kind: str, dsl: dict) -> dict:
    plan = _base_plan(kind, lookback=min(500, max(120, formula_history(dsl) + 5)))
    excluded = set()
    pending = [dsl]
    while pending:
        match pending.pop():
            case {"and": terms}:
                pending.extend(terms)
            case (
                {"not": [{"codelike": prefix}]}
                | {"if_else": [{"codelike": prefix}, {"const": 0}, {"const": 1}]}
                | {"eq": [{"codelike": prefix}, {"const": 0}]}
                | {"eq": [{"const": 0}, {"codelike": prefix}]}
            ):
                if board := _CODELIKE_BOARDS.get(prefix):
                    excluded.add(board)
    plan["boards"] = [board for board in plan["boards"] if board not in excluded] or plan["boards"]
    if "bse" not in plan["boards"]:
        plan["markets"].remove("BJ")
    return plan


def translate(user_input: str, *, owner=None) -> dict | None:
    """Translate free text into a validated indicator definition."""
    if looks_like_formula(user_input):
        compiled = compile_formula(user_input)
        if compiled:
            name, kind, dsl = compiled
            try:
                return _out(
                    name[:64],
                    kind,
                    user_input.strip()[:300],
                    dsl,
                    plan=_formula_plan(kind, dsl),
                    source="formula",
                )
            except (TypeError, ValueError, ArithmeticError, RecursionError):
                return None
        return None

    rule = _rule_translate(user_input)
    if rule:
        return rule

    from server.services.auxiliary_model import run_text

    prompt = f"{_SCHEMA}\n{_EXAMPLES}\n输入「{user_input}」:"
    try:
        output = run_text(prompt, timeout=40, output_format="json", owner=owner)
    except HTTPException:
        raise
    except Exception as exc:
        log.warning("indicator translation unavailable (%s)", type(exc).__name__)
        return None

    try:
        data = json.loads(output)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    dsl = data.get("dsl")
    kind = data.get("kind")
    if not isinstance(dsl, dict) or kind not in ("plot", "signal"):
        return None
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    if not validate(dsl, _param_values(params)):
        log.warning("translated DSL failed validation: %r", dsl)
        return None
    return {
        "name": (data.get("name") or user_input[:24]).strip(),
        "kind": kind,
        "description": (data.get("description") or "").strip(),
        "dsl": dsl,
        "params": params,
        "plan": data.get("plan") if isinstance(data.get("plan"), dict) else _base_plan(kind),
        "visual": data.get("visual")
        if isinstance(data.get("visual"), dict)
        else _visual("signal_track" if kind == "signal" else "overlay"),
        "source": "llm",
    }
