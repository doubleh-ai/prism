"""Deep industrial chain intelligence: F10 margin anatomy, 60d lead-lag correlation & AI 2nd-order mining."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import config, public_network
from .database import get_db

_F10_TTL_SECONDS = 86400.0
_F10_CACHE_VERSION = 4
_DEEP_CHAIN_TTL_SECONDS = 7 * 86400.0
_CLOSE_SERIES_TTL_SECONDS = 1800.0
_daily_closes_cache: dict[str, tuple[float, dict[str, float]]] = {}

_NOISE_BOARD_RE = re.compile(
    r"融资融券|深股通|沪股通|富时|MSCI|标普|标准普尔|板块$|预增|预减|预亏|扭亏|高振幅|大盘股|中盘股|小盘股|"
    r"基金重仓|基金减仓|百元股|转债|增发|定增|HS300|上证|深证|深成\d*|中证|央视|证金|汇金|社保|养老金|"
    r"高股息精选|昨日|连板|涨停|跌停|破净|次新|股权激励|回购|分红|AB股|AH股|B股|ST|茅指数|宁组合|百强|"
    r"^其他|风格$|^计算机$|^计算机设备$|^电子$|^通信$|^机械设备$|^医药生物$|^基础化工$|^电力设备$|^汽车$|^有色金属$"
)

_EM_INDUSTRY_TO_CHAIN: tuple[tuple[str, int, re.Pattern[str]], ...] = (
    ("AI算力与服务器", 1, re.compile(r"服务器|通信设备|光通信|云服务|数据中心|算力|IT服务|软件开发")),
    ("半导体", 1, re.compile(r"半导体|集成电路|芯片|分立器件|电子化学品|半导体设备|封测")),
    ("消费电子与智能硬件", 1, re.compile(r"消费电子|光学光电子|面板|显示器件|印制电路板|被动元件")),
    ("锂电池", 1, re.compile(r"电池|锂电|能源金属|储能")),
    ("光伏", 1, re.compile(r"光伏|硅料|硅片|逆变器|太阳能")),
    ("电网设备与算力电力", 1, re.compile(r"电网设备|输变电|特高压|电机|电源设备")),
    ("人形机器人与精密制造", 1, re.compile(r"自动化设备|机器人|通用设备|机床|轴承|减速器|专用设备")),
    ("电动车", 1, re.compile(r"乘用车|商用车|汽车零部件|摩托车")),
    ("家电与出海智造", 1, re.compile(r"白色家电|黑色家电|小家电|照明设备|厨卫电器|家居用品")),
    ("创新药", 1, re.compile(r"化学制药|生物制品|医疗研发外包|创新药")),
    ("医药生物与创新器械", 1, re.compile(r"医疗器械|中药|医药商业|医疗服务")),
    ("贵金属", 0, re.compile(r"贵金属|黄金")),
    ("有色金属", 0, re.compile(r"工业金属|小金属|铜|铝|铅锌|稀土|磁性材料")),
    ("煤炭电力与高股息能源", 0, re.compile(r"煤炭|电力|水电|火电|核电|燃气")),
    ("能源化工", 1, re.compile(r"炼化|油服|油气|化学制品|化学原料|化学纤维|塑料|橡胶|农化")),
    ("黑色冶炼", 1, re.compile(r"普钢|特钢|冶钢原料|铁矿|焦炭")),
    ("建材氯碱", 1, re.compile(r"玻璃玻纤|水泥|装修建材|纯碱")),
    ("农牧饲渔", 1, re.compile(r"养殖业|饲料|种植业|农产品加工|动物保健|水产")),
    ("白酒", 1, re.compile(r"白酒|啤酒|非白酒|饮料乳品")),
    ("航运港口", 1, re.compile(r"航运港口|物流|航空机场|铁路公路")),
)


def init_industry_deep_db() -> None:
    with get_db() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS stock_f10_profile_cache (
                ticker TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS stock_deep_chain_cache (
                ticker TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                model_used TEXT NOT NULL DEFAULT '',
                grounded INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            );
            """
        )


def _em_secucode(clean_code: str) -> str:
    if clean_code.startswith(("6", "9", "5")):
        return f"SH{clean_code}"
    if clean_code.startswith(("4", "8")):
        return f"BJ{clean_code}"
    return f"SZ{clean_code}"


def _sina_symbol(clean_code: str) -> str:
    if clean_code.startswith(("6", "9", "5")):
        return f"sh{clean_code}"
    if clean_code.startswith(("4", "8")):
        return f"bj{clean_code}"
    return f"sz{clean_code}"


def _clean_em_industry(raw: str) -> str:
    levels: list[str] = []
    for part in raw.split("-"):
        level = part.strip()
        if level and (not levels or levels[-1] != level):
            levels.append(level)
    return "-".join(levels)


def infer_chain_from_em_industry(
    em_industry: str, themes: list[str], stock_name: str
) -> tuple[str, int] | None:
    blob = " ".join([em_industry or "", *themes[:5], stock_name or ""])
    for cat, tier, pat in _EM_INDUSTRY_TO_CHAIN:
        if pat.search(blob):
            return cat, tier
    return None


def fetch_f10_business_profile(clean_code: str) -> dict[str, Any]:
    """Fetch & 24h-cache real disclosed revenue/margin breakdown & industry themes from Eastmoney F10."""
    if not re.fullmatch(r"\d{6}", clean_code):
        return {}
    init_industry_deep_db()
    now = time.time()
    with get_db() as db:
        row = db.execute(
            "SELECT payload_json, updated_at FROM stock_f10_profile_cache WHERE ticker=?",
            [clean_code],
        ).fetchone()
    if row and (now - float(row["updated_at"] or 0)) < _F10_TTL_SECONDS:
        try:
            cached = json.loads(row["payload_json"])
            if isinstance(cached, dict) and cached.get("fetched_v") == _F10_CACHE_VERSION:
                cached["em_industry"] = _clean_em_industry(str(cached.get("em_industry") or ""))
                return cached
        except Exception:
            pass

    em_code = _em_secucode(clean_code)
    base = "https://emweb.securities.eastmoney.com/PC_HSF10"
    biz_json: dict[str, Any] = {}
    surv_json: dict[str, Any] = {}
    conc_json: dict[str, Any] = {}

    def _get_json(path: str) -> dict[str, Any]:
        try:
            with public_network.sync_client(
                timeout=3.0, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
            ) as client:
                r = client.get(f"{base}/{path}?code={em_code}")
                if r.status_code == 200:
                    data = r.json()
                    return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_biz = pool.submit(_get_json, "BusinessAnalysis/PageAjax")
        f_surv = pool.submit(_get_json, "CompanySurvey/PageAjax")
        f_conc = pool.submit(_get_json, "CoreConception/PageAjax")
        biz_json = f_biz.result()
        surv_json = f_surv.result()
        conc_json = f_conc.result()

    if not biz_json and not surv_json and not conc_json:
        return {}

    zygcfx = biz_json.get("zygcfx") if isinstance(biz_json.get("zygcfx"), list) else []
    dates = sorted(
        {str(x.get("REPORT_DATE") or "")[:10] for x in zygcfx if x.get("REPORT_DATE")}, reverse=True
    )
    latest_date = dates[0] if dates else ""
    prev_date = dates[1] if len(dates) > 1 else ""

    prev_prod_gm: dict[str, float] = {}
    prev_top_gm: float | None = None
    if prev_date:
        prev_rows = [
            x
            for x in zygcfx
            if str(x.get("REPORT_DATE") or "").startswith(prev_date) and str(x.get("MAINOP_TYPE")) == "2"
        ]
        prev_rows.sort(key=lambda r: float(r.get("MBI_RATIO") or 0), reverse=True)
        for pr in prev_rows:
            nm = str(pr.get("ITEM_NAME") or "").strip()
            gm_raw = pr.get("GROSS_RPOFIT_RATIO")
            if gm_raw is not None:
                gm_pct = round(float(gm_raw) * 100.0, 2)
                prev_prod_gm[nm] = gm_pct
                if prev_top_gm is None:
                    prev_top_gm = gm_pct

    products: list[dict[str, Any]] = []
    overseas_pct: float | None = None
    weighted_gm_num = 0.0
    weighted_gm_den = 0.0

    if latest_date:
        prod_rows = [
            x
            for x in zygcfx
            if str(x.get("REPORT_DATE") or "").startswith(latest_date) and str(x.get("MAINOP_TYPE")) == "2"
        ]
        if not prod_rows:
            prod_rows = [
                x
                for x in zygcfx
                if str(x.get("REPORT_DATE") or "").startswith(latest_date)
                and str(x.get("MAINOP_TYPE")) == "1"
            ]
        prod_rows.sort(key=lambda r: float(r.get("MBI_RATIO") or 0), reverse=True)
        for idx, pr in enumerate(prod_rows):
            nm = str(pr.get("ITEM_NAME") or "").strip()
            ratio = float(pr.get("MBI_RATIO") or 0.0)
            if not nm or ratio <= 0:
                continue
            if "补充" in nm and ratio < 0.04 and products:
                continue
            gm_raw = pr.get("GROSS_RPOFIT_RATIO")
            gm_pct = round(float(gm_raw) * 100.0, 1) if gm_raw is not None else None
            if gm_pct is not None and -50.0 <= gm_pct <= 99.9:
                weighted_gm_num += gm_pct * ratio
                weighted_gm_den += ratio
            delta = None
            if gm_pct is not None:
                ref_prev = prev_prod_gm.get(nm, prev_top_gm if idx == 0 else None)
                if ref_prev is not None:
                    delta = round(gm_pct - ref_prev, 1)
            if len(products) < 3:
                products.append(
                    {
                        "name": nm[:18],
                        "revenue_pct": round(ratio * 100.0, 1),
                        "gross_margin_pct": gm_pct,
                        "margin_delta_pct": delta,
                    }
                )

        reg_rows = [
            x
            for x in zygcfx
            if str(x.get("REPORT_DATE") or "").startswith(latest_date) and str(x.get("MAINOP_TYPE")) == "3"
        ]
        ov_sum = sum(
            float(r.get("MBI_RATIO") or 0.0)
            for r in reg_rows
            if re.search(r"境外|海外|国外|外销|出口|国际|北美|欧洲|亚太", str(r.get("ITEM_NAME") or ""))
        )
        if ov_sum > 0.01:
            overseas_pct = round(min(100.0, ov_sum * 100.0), 1)

    avg_gm = round(weighted_gm_num / weighted_gm_den, 1) if weighted_gm_den > 0.1 else None
    top_delta = products[0]["margin_delta_pct"] if products else None
    smile_verdict = ""
    smile_tone = "neutral"
    if avg_gm is not None:
        delta_str = (
            f" · 较上期 {top_delta:+.1f}pct" if top_delta is not None and abs(top_delta) >= 0.3 else ""
        )
        if avg_gm >= 45.0:
            smile_verdict = f"高壁垒卡位端（综合毛利 {avg_gm:.1f}%{delta_str} · 强定价权）"
            smile_tone = "high"
        elif avg_gm >= 24.0:
            smile_verdict = f"中高附加值环节（综合毛利 {avg_gm:.1f}%{delta_str} · 细分壁垒）"
            smile_tone = "mid_high"
        elif avg_gm >= 12.0:
            smile_verdict = f"规模制造交付端（综合毛利 {avg_gm:.1f}%{delta_str} · 看产能利用率）"
            smile_tone = "mid"
        else:
            smile_verdict = f"整机集成/高周转端（综合毛利 {avg_gm:.1f}%{delta_str} · 敏感于上游成本与顺价）"
            smile_tone = "favorable" if (top_delta is not None and top_delta >= 1.0) else "low"

    jb_list = surv_json.get("jbzl") if isinstance(surv_json.get("jbzl"), list) else []
    jb0 = jb_list[0] if jb_list and isinstance(jb_list[0], dict) else {}
    em_industry = _clean_em_industry(str(jb0.get("EM2016") or jb0.get("STR_INDUS") or ""))

    ssbk = conc_json.get("ssbk") if isinstance(conc_json.get("ssbk"), list) else []
    themes: list[str] = []
    for item in ssbk:
        if not isinstance(item, dict):
            continue
        bn = str(item.get("BOARD_NAME") or "").strip()
        if not bn or len(bn) > 12 or _NOISE_BOARD_RE.search(bn):
            continue
        if bn not in themes:
            themes.append(bn)
        if len(themes) >= 6:
            break

    jyps = biz_json.get("jyps") if isinstance(biz_json.get("jyps"), list) else []
    mda_excerpt = ""
    if jyps and isinstance(jyps[0], dict):
        mda_excerpt = str(jyps[0].get("BUSINESS_REVIEW") or "").strip()[:700]

    hxtc = conc_json.get("hxtc") if isinstance(conc_json.get("hxtc"), list) else []
    comp_parts: list[str] = []
    for hx in hxtc[:6]:
        if not isinstance(hx, dict):
            continue
        k = str(hx.get("KEY_CLASSIF") or "").strip()
        txt = str(hx.get("MAINPOINT_CONTENT") or "").strip()
        if k in {"主营业务", "核心竞争力", "行业背景"} and txt:
            comp_parts.append(f"[{k}] {txt[:220]}")
        elif txt and "概念" not in k and len(comp_parts) < 4:
            comp_parts.append(f"[{k}] {txt[:160]}")

    payload = {
        "fetched": True,
        "fetched_v": _F10_CACHE_VERSION,
        "report_date": latest_date,
        "em_industry": em_industry,
        "products": products,
        "avg_gross_margin_pct": avg_gm,
        "overseas_pct": overseas_pct,
        "smile_verdict": smile_verdict,
        "smile_tone": smile_tone,
        "chain_themes": themes,
        "mda_excerpt": mda_excerpt,
        "competitiveness_excerpt": "\n".join(comp_parts)[:900],
    }
    try:
        with get_db() as db:
            db.execute(
                """INSERT INTO stock_f10_profile_cache(ticker, payload_json, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(ticker) DO UPDATE SET payload_json=excluded.payload_json, updated_at=excluded.updated_at""",
                [clean_code, json.dumps(payload, ensure_ascii=False), now],
            )
    except Exception:
        pass
    return payload


def _fetch_equity_daily_returns_60d(clean_code: str) -> dict[str, float]:
    """Return {YYYY-MM-DD: daily_return_pct} for the latest ~60 trading days with 30m memory cache."""
    if not re.fullmatch(r"\d{6}", clean_code):
        return {}
    now = time.monotonic()
    cached = _daily_closes_cache.get(clean_code)
    if cached and (now - cached[0]) < _CLOSE_SERIES_TTL_SECONDS:
        return cached[1]

    sym = _sina_symbol(clean_code)
    url = (
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen=65"
    )
    rets: dict[str, float] = {}
    try:
        with public_network.sync_client(timeout=2.4, headers={"User-Agent": "Mozilla/5.0"}) as client:
            resp = client.get(url)
            if resp.status_code == 200:
                bars = resp.json()
                if isinstance(bars, list) and len(bars) >= 15:
                    prev_c: float | None = None
                    for b in bars:
                        if not isinstance(b, dict):
                            continue
                        day = str(b.get("day") or "")[:10]
                        c = float(b.get("close") or 0)
                        if c <= 0 or not day:
                            continue
                        if prev_c and prev_c > 0:
                            rets[day] = (c - prev_c) / prev_c * 100.0
                        prev_c = c
    except Exception:
        pass
    if rets:
        _daily_closes_cache[clean_code] = (now, rets)
    return rets


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 15 or len(ys) != n:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=False))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx <= 1e-9 or dy <= 1e-9:
        return None
    return round(num / (dx * dy), 2)


def compute_60d_chain_correlations(clean_code: str, candidate_tickers: list[str]) -> dict[str, Any]:
    """Compute 60-day synchronous correlation & T-1 lead-lag relationship across chain peers."""
    targets = [t for t in dict.fromkeys(candidate_tickers) if re.fullmatch(r"\d{6}", t) and t != clean_code][
        :6
    ]
    if not re.fullmatch(r"\d{6}", clean_code) or not targets:
        return {"by_ticker": {}, "summary": ""}

    all_codes = [clean_code, *targets]
    with ThreadPoolExecutor(max_workers=min(6, len(all_codes))) as pool:
        series_map = dict(zip(all_codes, pool.map(_fetch_equity_daily_returns_60d, all_codes), strict=False))

    self_rets = series_map.get(clean_code) or {}
    if len(self_rets) < 18:
        return {"by_ticker": {}, "summary": ""}

    self_days = sorted(self_rets.keys())
    by_tk: dict[str, dict[str, Any]] = {}
    best_sync: tuple[str, float] | None = None
    best_lead: tuple[str, float] | None = None

    for tk in targets:
        cand_rets = series_map.get(tk) or {}
        common = [d for d in self_days if d in cand_rets]
        if len(common) < 18:
            continue
        xs = [cand_rets[d] for d in common]
        ys = [self_rets[d] for d in common]
        r_sync = _pearson(xs, ys)
        # Check T-1 lead: cand[t-1] -> self[t]
        lead_x, lead_y = [], []
        for idx in range(1, len(common)):
            lead_x.append(cand_rets[common[idx - 1]])
            lead_y.append(self_rets[common[idx]])
        r_lead = _pearson(lead_x, lead_y)
        leads_self = bool(
            r_lead is not None and r_lead >= 0.24 and (r_sync is None or r_lead >= r_sync - 0.05)
        )
        by_tk[tk] = {
            "corr_60d": r_sync,
            "lead_r": r_lead,
            "leads_self": leads_self,
        }
        if r_sync is not None and (best_sync is None or r_sync > best_sync[1]):
            best_sync = (tk, r_sync)
        if leads_self and r_lead is not None and (best_lead is None or r_lead > best_lead[1]):
            best_lead = (tk, r_lead)

    return {
        "by_ticker": by_tk,
        "best_sync_ticker": best_sync[0] if best_sync else "",
        "best_sync_r": best_sync[1] if best_sync else None,
        "best_lead_ticker": best_lead[0] if best_lead else "",
        "best_lead_r": best_lead[1] if best_lead else None,
    }


def get_cached_deep_chain(clean_code: str) -> dict[str, Any] | None:
    init_industry_deep_db()
    with get_db() as db:
        row = db.execute(
            "SELECT payload_json, model_used, grounded, updated_at FROM stock_deep_chain_cache WHERE ticker=?",
            [clean_code],
        ).fetchone()
    if not row:
        return None
    if (time.time() - float(row["updated_at"] or 0)) > _DEEP_CHAIN_TTL_SECONDS:
        return None
    try:
        data = json.loads(row["payload_json"])
        if isinstance(data, dict) and data.get("bottleneck_verdict"):
            return _enrich_deep_chain_live_quotes(
                {
                    **data,
                    "model_used": str(row["model_used"] or ""),
                    "grounded": bool(row["grounded"]),
                    "updated_at": int(float(row["updated_at"] or 0)),
                },
                self_ticker=clean_code,
            )
    except Exception:
        pass
    return None


def _enrich_deep_chain_live_quotes(data: dict[str, Any], *, self_ticker: str = "") -> dict[str, Any]:
    from .private_agent import fetch_fast_quotes

    links = data.get("hidden_links") if isinstance(data.get("hidden_links"), list) else []
    codes: list[str] = []
    for lk in links:
        if not isinstance(lk, dict):
            continue
        tk = str(lk.get("ticker") or "").strip()
        fs = str(lk.get("futures_symbol") or "").strip().upper()
        if re.fullmatch(r"\d{6}", tk) and tk != self_ticker:
            codes.append(tk)
        if re.fullmatch(r"[A-Z]{1,3}", fs):
            codes.append(fs)
    quotes = fetch_fast_quotes(codes) if codes else {}
    enriched_links = []
    for lk in links[:4]:
        if not isinstance(lk, dict):
            continue
        raw_tk = str(lk.get("ticker") or "").strip()
        tk = raw_tk if (re.fullmatch(r"\d{6}", raw_tk) and raw_tk != self_ticker) else ""
        fs = str(lk.get("futures_symbol") or "").strip().upper()
        fs = fs if re.fullmatch(r"[A-Z]{1,3}", fs) else ""
        tk_q = quotes.get(tk) if tk else None
        fs_q = quotes.get(fs) if fs else None
        q = tk_q or fs_q or {}
        enriched_links.append(
            {
                "direction": str(lk.get("direction") or "隐性传导")[:10],
                "node_name": str(lk.get("node_name") or "")[:38],
                "ticker": tk,
                "ticker_name": str((tk_q or {}).get("name") or "") if tk else "",
                "futures_symbol": fs,
                "futures_name": str((fs_q or {}).get("name") or fs) if fs else "",
                "logic": str(lk.get("logic") or "")[:140],
                "change_pct": q.get("change_pct"),
            }
        )
    return {**data, "hidden_links": enriched_links}


def _extract_json_obj(raw_text: str) -> dict[str, Any]:
    cleaned = str(raw_text or "").strip()
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", cleaned, flags=re.I).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(cleaned[idx:])
            if isinstance(obj, dict) and ("bottleneck_verdict" in obj or "hidden_links" in obj):
                return obj
        except Exception:
            continue
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start >= 0 and end > start:
        obj = json.loads(cleaned[start : end + 1])
        if isinstance(obj, dict):
            return obj
    raise ValueError("deep_chain_json_parse_failed")


def _call_native_llm_sync(prompt: str, *, owner: str) -> tuple[str, str]:
    from . import model_routes
    from .agent import provider
    from .services.auxiliary_model import meter_request

    model_id, model_cfg, route = model_routes.resolve("research")
    system = "你是资深A股产业与供应链研究员。只输出合法JSON对象，不要任何Markdown代码块或多余解释。"
    tokens = min(route.get("output_tokens_max", 3200), 3200)

    async def _collect() -> str:
        parts: list[str] = []
        async for ev in provider.stream(
            [{"role": "user", "content": prompt}],
            system=system,
            tools=[],
            model_cfg=model_cfg,
            max_tokens=tokens,
            timeout_seconds=min(route.get("wall_seconds_max", 32), 32),
        ):
            if ev.get("type") == "usage":
                for key in ("input_tokens", "output_tokens"):
                    if type(ev.get(key)) is int and ev[key] >= 0:
                        usage[key] = ev[key]
            elif ev.get("type") == "done":
                usage["complete"] = ev.get("usage_complete") is True
            if ev.get("type") == "text_delta" and ev.get("text"):
                parts.append(str(ev["text"]))
        return "".join(parts)

    with meter_request(owner, model_id, route, prompt, system, tokens) as usage:
        return asyncio.run(_collect()), model_id


def deep_mine_stock_chain(
    clean_code: str,
    stock_name: str,
    category: str,
    f10_profile: dict[str, Any],
    *,
    owner: str,
    force: bool = False,
) -> dict[str, Any]:
    """Penetrate 2nd-order supply-chain bottlenecks, counterparties & leading indicators via F10 + Search/LLM."""
    if not force:
        cached = get_cached_deep_chain(clean_code)
        if cached:
            return cached

    prod_lines = []
    for p in (f10_profile.get("products") or [])[:3]:
        gm_txt = f"，毛利率 {p['gross_margin_pct']}%" if p.get("gross_margin_pct") is not None else ""
        prod_lines.append(f"- {p['name']}：营收占比 {p['revenue_pct']}%{gm_txt}")
    f10_ctx = "\n".join(
        filter(
            None,
            [
                f"细分行业：{f10_profile.get('em_industry') or category}",
                f"财报主营构成（{f10_profile.get('report_date') or '最新期'}）：\n" + "\n".join(prod_lines)
                if prod_lines
                else "",
                f"海外营收占比：{f10_profile['overseas_pct']}%" if f10_profile.get("overseas_pct") else "",
                f"财报经营评述节选：{f10_profile.get('mda_excerpt') or ''}"[:480],
                f"核心竞争力节选：{f10_profile.get('competitiveness_excerpt') or ''}"[:480],
            ],
        )
    )

    prompt = (
        f"请穿透分析 A 股上市公司「{stock_name}（{clean_code}）」的深层上下游产业链关系（严禁泛泛罗列表面概念，聚焦真正决定利润分配与景气传导的二阶隐性环节）。\n\n"
        f"【已提取的真实财报F10底座】\n{f10_ctx}\n\n"
        "请严格只返回一个 JSON 对象，字段结构如下：\n"
        "{\n"
        '  "bottleneck_verdict": "55字内一针见血指出：该股所处链条哪一环节卡脖子拿走最高毛利、本股对上下游议价权强弱及核心利润弹性来源",\n'
        '  "hidden_links": [\n'
        '    {"direction": "二阶上游|关键耗材|下游开支|替代博弈", "node_name": "具体隐性环节+代表公司简称(12字内)", "ticker": "对应6位A股代码(不确定则填\\"\\")", "futures_symbol": "对应国内商品期货字母代码如CU/AU/LC/SI/SC(无则填\\"\\")", "logic": "42字内讲清物理供需或成本传导机制"}\n'
        "  ],\n"
        '  "key_counterparties": [\n'
        '    {"role": "下游客户|上游供应", "entity": "具体客户群或关键部件供应商(14字内)", "source_tag": "财报披露|产业公开线索", "note": "28字内说明集中度、认证壁垒或绑定深度"}\n'
        "  ],\n"
        '  "leading_indicators": [\n'
        '    "领先于本股股价/业绩拐点的高频跟踪路标1（28字内，具体到可查指标）",\n'
        '    "高频跟踪路标2（28字内）"\n'
        "  ]\n"
        "}\n"
        "要求：hidden_links 给 3~4 条真正有穿透力的二阶暗线；key_counterparties 给 2~3 条（不确定具体实名时写清客户/供应商类型并标 产业公开线索，严禁编造虚假合同数字）；不要输出任何多余字符。"
    )

    raw_text = ""
    model_used = ""
    grounded = False
    sources: list[dict[str, str]] = []
    parsed: dict[str, Any] | None = None

    # 1. Prefer Google Gemini + Search Grounding when platform Gemini key is active & within cap
    try:
        from . import event_radar

        ai_row = None
        try:
            event_radar.init_radar_db()
            with get_db() as db:
                ai_row = db.execute(
                    "SELECT * FROM user_radar_ai_config WHERE username=?",
                    [event_radar.SYSTEM_OWNER],
                ).fetchone()
        except Exception:
            ai_row = None
        gem_key = (
            str(ai_row["api_key"]).strip()
            if (ai_row and ai_row["api_key"])
            else (config.GEMINI_API_KEY or "").strip()
        )
        if gem_key and gem_key != "synthetic-isolated-test":
            daily_lim = int(ai_row["daily_limit"]) if ai_row else 20
            gem_model = str(ai_row["model"] or "gemini-3.5-flash-lite") if ai_row else "gemini-3.5-flash-lite"
            use_gs = bool(ai_row["use_google_search"]) if ai_row else True
            if event_radar._reserve_daily_gemini_call(event_radar.SYSTEM_OWNER, daily_lim):
                ok_gem, gem_text, gem_sources = event_radar.call_gemini_grounded(
                    api_key=gem_key,
                    model=gem_model,
                    prompt=prompt,
                    use_google_search=use_gs,
                    timeout=24.0,
                    call_kind="deep_chain",
                )
                if ok_gem and gem_text:
                    parsed = _extract_json_obj(gem_text)
                    raw_text = gem_text
                    model_used = gem_model
                    grounded = bool(use_gs)
                    sources = list(gem_sources or [])[:3]
    except Exception:
        parsed = None
        raw_text = ""

    # 2. Automatic fallback to configured Prism Native research model
    if parsed is None:
        raw_text, model_used = _call_native_llm_sync(prompt, owner=owner)
        grounded = False
        sources = []
        parsed = _extract_json_obj(raw_text)

    normalized = {
        "bottleneck_verdict": str(parsed.get("bottleneck_verdict") or "").strip()[:220],
        "hidden_links": [
            {
                "direction": str(it.get("direction") or "二阶传导").strip()[:10],
                "node_name": str(it.get("node_name") or "").strip()[:38],
                "ticker": str(it.get("ticker") or "").strip()
                if (
                    re.fullmatch(r"\d{6}", str(it.get("ticker") or "").strip())
                    and str(it.get("ticker") or "").strip() != clean_code
                )
                else "",
                "futures_symbol": str(it.get("futures_symbol") or "").strip().upper()
                if re.fullmatch(r"[A-Z]{1,3}", str(it.get("futures_symbol") or "").strip().upper())
                else "",
                "logic": str(it.get("logic") or "").strip()[:140],
            }
            for it in (parsed.get("hidden_links") or [])[:4]
            if isinstance(it, dict) and it.get("node_name")
        ],
        "key_counterparties": [
            {
                "role": str(cp.get("role") or "上下游").strip()[:8],
                "entity": str(cp.get("entity") or "").strip()[:40],
                "source_tag": "财报披露" if "财报" in str(cp.get("source_tag") or "") else "产业公开线索",
                "note": str(cp.get("note") or "").strip()[:110],
            }
            for cp in (parsed.get("key_counterparties") or [])[:3]
            if isinstance(cp, dict) and cp.get("entity")
        ],
        "leading_indicators": [
            str(li).strip()[:120] for li in (parsed.get("leading_indicators") or [])[:3] if str(li).strip()
        ],
        "sources": [
            {"title": str(s.get("title") or "")[:40], "url": str(s.get("url") or "")}
            for s in sources
            if isinstance(s, dict) and str(s.get("url") or "").startswith("https://")
        ][:3],
    }
    if not normalized["bottleneck_verdict"]:
        raise ValueError("deep_chain_empty")

    now = time.time()
    init_industry_deep_db()
    with get_db() as db:
        db.execute(
            """INSERT INTO stock_deep_chain_cache(ticker, payload_json, model_used, grounded, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(ticker) DO UPDATE SET
                 payload_json=excluded.payload_json,
                 model_used=excluded.model_used,
                 grounded=excluded.grounded,
                 updated_at=excluded.updated_at""",
            [clean_code, json.dumps(normalized, ensure_ascii=False), model_used, int(grounded), now],
        )

    return _enrich_deep_chain_live_quotes(
        {
            **normalized,
            "model_used": model_used,
            "grounded": grounded,
            "updated_at": int(now),
        },
        self_ticker=clean_code,
    )
