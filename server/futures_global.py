"""Global overseas futures benchmarks (NYMEX / ICE / COMEX / LME / CBOT) and domestic parity linkage.

Provides credential-free 24h live quotes, multi-year daily OHLCV history, 5-year percentile
coordinates, cross-market spreads (e.g. Brent-WTI, COMEX Gold/Silver ratio), and RMB-converted
import parity / SHFE-LME ratios for linked domestic futures varieties.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import futures_signals, public_network

SHANGHAI = ZoneInfo("Asia/Shanghai")
TROY_OUNCE_GRAMS = 31.1034768
SHORT_TON_METRIC_TONS = 0.90718474
POUND_METRIC_TONS = 0.00045359237
SOYBEAN_BUSHEL_METRIC_TONS = 0.0272155
CORN_BUSHEL_METRIC_TONS = 0.0254012

SINA_HF_QUOTE_URL = "https://hq.sinajs.cn/list="
SINA_HF_KLINE_URL = "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/=/GlobalFuturesService.getGlobalFuturesDailyKLine"
TENCENT_FX_URL = "https://qt.gtimg.cn/q=whUSDCNH"


@dataclass(frozen=True)
class GlobalBenchmarkSpec:
    code: str
    name: str
    exchange: str
    exchange_name: str
    archetype: str
    archetype_label: str
    quote_unit: str
    domestic_symbols: tuple[str, ...]
    parity_kind: str | None = None
    role_note: str = ""


GLOBAL_BENCHMARKS: dict[str, GlobalBenchmarkSpec] = {
    "CL": GlobalBenchmarkSpec(
        "CL",
        "WTI 纽约原油",
        "NYMEX",
        "纽约商业交易所 (NYMEX)",
        "energy_chem_material",
        "能源化工与建材",
        "美元/桶",
        ("SC", "BU", "PG", "TA", "PP"),
        "oil_barrel",
        "北美轻质低硫原油定价锚，直接锚定全球油气与芳烃聚烯烃成本中枢",
    ),
    "OIL": GlobalBenchmarkSpec(
        "OIL",
        "布伦特原油",
        "ICE",
        "洲际交易所 (ICE)",
        "energy_chem_material",
        "能源化工与建材",
        "美元/桶",
        ("SC", "BU", "MA", "TA"),
        "oil_barrel",
        "欧亚海运原油与中东现货计价基准，与国内 SC 原油到岸成本直接联动",
    ),
    "NG": GlobalBenchmarkSpec(
        "NG",
        "美国天然气",
        "NYMEX",
        "纽约商业交易所 (NYMEX)",
        "energy_chem_material",
        "能源化工与建材",
        "美元/百万英热",
        ("PG", "UR", "MA"),
        None,
        "海外气头化工（甲醇/合成氨尿素）与冬季能源取暖弹性风向标",
    ),
    "GC": GlobalBenchmarkSpec(
        "GC",
        "COMEX 纽约黄金",
        "COMEX",
        "纽约商品交易所 (COMEX)",
        "precious_macro",
        "贵金属宏观锚",
        "美元/盎司",
        ("AU",),
        "gold_oz",
        "全球美元信用与美债实际利率核心定价锚，24小时引领沪金夜盘与早盘跳空",
    ),
    "SI": GlobalBenchmarkSpec(
        "SI",
        "COMEX 纽约白银",
        "COMEX",
        "纽约商品交易所 (COMEX)",
        "precious_macro",
        "贵金属宏观锚",
        "美元/盎司",
        ("AG",),
        "silver_oz",
        "兼具贵金属金融属性与光伏电子工业弹性，金银比衡量宏观风险偏好",
    ),
    "CAD": GlobalBenchmarkSpec(
        "CAD",
        "LME 伦敦期铜",
        "LME",
        "伦敦金属交易所 (LME)",
        "nonferrous_new_energy",
        "有色与新能源材料",
        "美元/吨",
        ("CU",),
        "lme_ton",
        "全球制造业景气度与电网算力资本开支“铜博士”定价核心，决定沪铜进口比价窗口",
    ),
    "HG": GlobalBenchmarkSpec(
        "HG",
        "COMEX 美铜",
        "COMEX",
        "纽约商品交易所 (COMEX)",
        "nonferrous_new_energy",
        "有色与新能源材料",
        "美分/磅",
        ("CU",),
        "comex_cent_lb",
        "北美精铜交割基准，与 LME 伦铜价差反映关税预期与跨洋显性库存搬运",
    ),
    "AHD": GlobalBenchmarkSpec(
        "AHD",
        "LME 伦敦期铝",
        "LME",
        "伦敦金属交易所 (LME)",
        "nonferrous_new_energy",
        "有色与新能源材料",
        "美元/吨",
        ("AL", "AO"),
        "lme_ton",
        "海外高耗能电解铝边际定价锚，沪伦铝比影响国内铝材出口退税与内外套利",
    ),
    "NID": GlobalBenchmarkSpec(
        "NID",
        "LME 伦敦期镍",
        "LME",
        "伦敦金属交易所 (LME)",
        "nonferrous_new_energy",
        "有色与新能源材料",
        "美元/吨",
        ("NI", "SS"),
        "lme_ton",
        "全球纯镍交割与印尼镍矿政策博弈中枢，直接传导沪镍与不锈钢成本",
    ),
    "SND": GlobalBenchmarkSpec(
        "SND",
        "LME 伦敦期锡",
        "LME",
        "伦敦金属交易所 (LME)",
        "nonferrous_new_energy",
        "有色与新能源材料",
        "美元/吨",
        ("SN",),
        "lme_ton",
        "全球半导体焊料用锡定价基准，对缅甸/印尼锡矿供给扰动高度敏感",
    ),
    "ZSD": GlobalBenchmarkSpec(
        "ZSD",
        "LME 伦敦期锌",
        "LME",
        "伦敦金属交易所 (LME)",
        "nonferrous_new_energy",
        "有色与新能源材料",
        "美元/吨",
        ("CU", "AL"),
        "lme_ton",
        "海外锌矿TC与欧洲冶炼电力成本风向标",
    ),
    "S": GlobalBenchmarkSpec(
        "S",
        "CBOT 美豆",
        "CBOT",
        "芝加哥期货交易所 (CBOT)",
        "agri_crush_livestock",
        "农牧油脂与软商品",
        "美分/蒲式耳",
        ("M", "B", "A", "Y", "OI"),
        "cbot_soybean",
        "全球油籽贸易定价总锚，南美/北美产区天气与 USDA 月报直接决定国内进口大豆到港成本",
    ),
    "SM": GlobalBenchmarkSpec(
        "SM",
        "CBOT 美豆粕",
        "CBOT",
        "芝加哥期货交易所 (CBOT)",
        "agri_crush_livestock",
        "农牧油脂与软商品",
        "美元/短吨",
        ("M", "RM"),
        "cbot_meal",
        "北美压榨蛋白粕基准，与连粕 M 及菜粕 RM 形成直接饲用蛋白联动",
    ),
    "BO": GlobalBenchmarkSpec(
        "BO",
        "CBOT 美豆油",
        "CBOT",
        "芝加哥期货交易所 (CBOT)",
        "agri_crush_livestock",
        "农牧油脂与软商品",
        "美分/磅",
        ("Y", "P", "OI"),
        "cbot_cent_lb",
        "北美生物柴油政策（RVO）与全球食用植物油比价锚，联动豆油/棕榈油/菜油",
    ),
    "C": GlobalBenchmarkSpec(
        "C",
        "CBOT 美玉米",
        "CBOT",
        "芝加哥期货交易所 (CBOT)",
        "agri_crush_livestock",
        "农牧油脂与软商品",
        "美分/蒲式耳",
        ("C", "CS", "LH", "JD"),
        "cbot_corn",
        "全球能量饲料谷物基准，决定进口玉米完税成本下沿与养殖饲料比价",
    ),
    "CT": GlobalBenchmarkSpec(
        "CT",
        "ICE 美棉",
        "ICE",
        "洲际交易所 (ICE)",
        "agri_crush_livestock",
        "农牧油脂与软商品",
        "美分/磅",
        ("CF",),
        "cbot_cent_lb",
        "全球纺织服贸外需与进口棉配额内外棉价差锚",
    ),
}

DOMESTIC_TO_GLOBAL: dict[str, tuple[str, ...]] = {}
for _gcode, _spec in GLOBAL_BENCHMARKS.items():
    for _dsym in _spec.domestic_symbols:
        DOMESTIC_TO_GLOBAL[_dsym] = (*DOMESTIC_TO_GLOBAL.get(_dsym, ()), _gcode)

QUOTE_TTL_SECONDS = 60.0
HISTORY_TTL_SECONDS = 1800.0
_quote_cache: dict[str, object] = {"ts": 0.0, "quotes": {}, "usdcnh": None}
_history_cache: dict[str, tuple[float, list[dict]]] = {}
_kline_locks: dict[str, asyncio.Lock] = {code: asyncio.Lock() for code in GLOBAL_BENCHMARKS}


def normalize_global_code(value: str) -> str | None:
    raw = str(value or "").strip().upper()
    if raw.startswith("HF_"):
        raw = raw[3:]
    return raw if raw in GLOBAL_BENCHMARKS else None


def reset_caches() -> None:
    _quote_cache["ts"] = 0.0
    _quote_cache["quotes"] = {}
    _quote_cache["usdcnh"] = None
    _history_cache.clear()


def _finite_float(val: object) -> float | None:
    try:
        num = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def parse_sina_hf_quotes(text: str) -> dict[str, dict]:
    """Parse Sina ``hq_str_hf_<code>`` lines into structured live quote dicts."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        if "hq_str_hf_" not in line or "=" not in line:
            continue
        lhs, rhs = line.split("=", 1)
        code = lhs.split("hq_str_hf_", 1)[-1].strip().upper()
        if code not in GLOBAL_BENCHMARKS:
            continue
        body = rhs.strip().strip('";')
        if not body:
            continue
        parts = body.split(",")
        if len(parts) < 13:
            continue
        price = _finite_float(parts[0])
        high = _finite_float(parts[4])
        low = _finite_float(parts[5])
        quote_time = parts[6].strip() if len(parts) > 6 else ""
        prev_settle = _finite_float(parts[7])
        open_px = _finite_float(parts[8])
        q_date = parts[12].strip() if len(parts) > 12 else ""
        vol = _finite_float(parts[14]) if len(parts) > 14 else None
        if price is None or price <= 0:
            continue
        try:
            date.fromisoformat(q_date)
        except ValueError:
            q_date = datetime.now(SHANGHAI).date().isoformat()
        chg_pct = (
            round((price - prev_settle) / prev_settle * 100.0, 2)
            if prev_settle is not None and prev_settle > 0
            else None
        )
        out[code] = {
            "code": code,
            "price": round(price, 4 if price < 10 else 3 if price < 200 else 2),
            "open": open_px,
            "high": high,
            "low": low,
            "prev_settle": prev_settle,
            "change_pct": chg_pct,
            "volume": int(vol) if vol is not None and vol >= 0 else None,
            "quote_time": quote_time,
            "data_as_of": q_date,
            "source": {
                "name": "新浪财经全球期货",
                "url": f"https://finance.sina.com.cn/futures/quotes/{code}.shtml",
            },
        }
    return out


def parse_usdcnh(text: str) -> float | None:
    for line in text.splitlines():
        if "hq_str_fx_susdcnh" in line and "=" in line:
            parts = line.split("=", 1)[-1].strip().strip('";').split(",")
            if len(parts) >= 9:
                fx = _finite_float(parts[8]) or _finite_float(parts[1])
                if fx and 5.0 <= fx <= 10.0:
                    return round(fx, 4)
        if "whUSDCNH" in line and "~" in line:
            parts = line.split("=", 1)[-1].strip().strip('";').split("~")
            if len(parts) >= 4:
                fx = _finite_float(parts[3])
                if fx and 5.0 <= fx <= 10.0:
                    return round(fx, 4)
    return None


def parse_global_kline_jsonp(text: str) -> list[dict]:
    start = text.find("[")
    end = text.rfind("]")
    if start < 0 or end <= start:
        return []
    raw_list = json.loads(text[start : end + 1])
    if not isinstance(raw_list, list):
        return []
    bars: list[dict] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        d_str = str(item.get("date") or "").strip()
        try:
            date.fromisoformat(d_str)
        except ValueError:
            continue
        c = _finite_float(item.get("close"))
        o = _finite_float(item.get("open"))
        h = _finite_float(item.get("high"))
        low = _finite_float(item.get("low"))
        v = _finite_float(item.get("volume"))
        oi = _finite_float(item.get("position"))
        if c is None or c <= 0:
            continue
        bars.append(
            {
                "date": d_str,
                "open": o if o and o > 0 else c,
                "high": h if h and h > 0 else c,
                "low": low if low and low > 0 else c,
                "close": c,
                "volume": v if v is not None and v >= 0 else None,
                "open_interest": oi if oi is not None and oi >= 0 else None,
            }
        )
    bars.sort(key=lambda b: b["date"])
    return bars


async def refresh_global_quotes(
    *, force: bool = False, raise_http_errors: bool = False
) -> tuple[dict[str, dict], float | None]:
    now_mono = time.monotonic()
    cached_quotes = _quote_cache.get("quotes")
    if (
        not force
        and isinstance(cached_quotes, dict)
        and cached_quotes
        and now_mono - float(_quote_cache.get("ts") or 0.0) < QUOTE_TTL_SECONDS
    ):
        return cached_quotes, _quote_cache.get("usdcnh")  # type: ignore[return-value]

    url_hf = SINA_HF_QUOTE_URL + "fx_susdcnh," + ",".join("hf_" + c for c in GLOBAL_BENCHMARKS)
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
    async with public_network.async_client(timeout=5.0) as client:
        hf_resp = await client.get(url_hf, headers=headers)
    if raise_http_errors:
        hf_resp.raise_for_status()

    quotes: dict[str, dict] = {}
    fx = _quote_cache.get("usdcnh")
    if hf_resp.status_code == 200:
        decoded = hf_resp.content[:131072].decode("gbk", errors="replace")
        quotes = parse_sina_hf_quotes(decoded)
        parsed_fx = parse_usdcnh(decoded)
        if parsed_fx is not None:
            fx = parsed_fx
    if quotes:
        _quote_cache["ts"] = now_mono
        _quote_cache["quotes"] = quotes
        _quote_cache["usdcnh"] = fx
        return quotes, fx  # type: ignore[return-value]
    return (cached_quotes if isinstance(cached_quotes, dict) else {}), fx  # type: ignore[return-value]


async def get_global_history(code: str) -> list[dict]:
    norm = normalize_global_code(code)
    if not norm:
        return []
    now_mono = time.monotonic()
    existing = _history_cache.get(norm)
    if existing and now_mono - existing[0] < HISTORY_TTL_SECONDS:
        return existing[1]
    async with _kline_locks[norm]:
        existing = _history_cache.get(norm)
        if existing and time.monotonic() - existing[0] < HISTORY_TTL_SECONDS:
            return existing[1]
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
        async with public_network.async_client(timeout=7.0) as client:
            resp = await client.get(f"{SINA_HF_KLINE_URL}?symbol={norm}", headers=headers)
            resp.raise_for_status()
            bars = parse_global_kline_jsonp(resp.content[: 2 * 1024 * 1024].decode("utf-8", errors="replace"))
        if bars:
            _history_cache[norm] = (time.monotonic(), bars)
        return bars


def _compute_parity_item(
    spec: GlobalBenchmarkSpec,
    quote: dict,
    domestic_symbol: str | None,
    domestic_close: float | None,
    usdcnh: float | None,
) -> dict | None:
    px = _finite_float(quote.get("price"))
    if px is None or px <= 0 or usdcnh is None or usdcnh <= 0:
        return None
    kind = spec.parity_kind
    rmb_equiv: float | None = None
    rmb_unit = ""
    ratio: float | None = None
    spread: float | None = None
    note = ""

    if kind == "oil_barrel":
        rmb_equiv = round(px * usdcnh, 2)
        rmb_unit = "元/桶"
        if domestic_symbol == "SC" and domestic_close and domestic_close > 0:
            spread = round(domestic_close - rmb_equiv, 2)
            note = (
                f"按离岸汇率 {usdcnh} 折算裸桶价约 {rmb_equiv} 元/桶；"
                f"国内 SC 较外盘{'升水' if spread >= 0 else '贴水'} {abs(spread):.2f} 元/桶（含中东海运费与交割品质差）"
            )
        else:
            note = f"按离岸汇率 {usdcnh} 折算约 {rmb_equiv} 元/桶（未含海运保费与增值税）"
    elif kind == "gold_oz":
        rmb_equiv = round(px * usdcnh / TROY_OUNCE_GRAMS, 2)
        rmb_unit = "元/克"
        if domestic_symbol == "AU" and domestic_close and domestic_close > 0:
            spread = round(domestic_close - rmb_equiv, 2)
            note = (
                f"折合人民币克价约 {rmb_equiv} 元/克；"
                f"沪金境内外价差 {'+' if spread >= 0 else ''}{spread:.2f} 元/克"
            )
        else:
            note = f"按 {usdcnh} 汇率折算理论金价约 {rmb_equiv} 元/克"
    elif kind == "silver_oz":
        rmb_equiv = round(px * usdcnh * 1000.0 / TROY_OUNCE_GRAMS, 1)
        rmb_taxed = round(rmb_equiv * 1.13, 1)
        rmb_unit = "元/千克"
        if domestic_symbol == "AG" and domestic_close and domestic_close > 0:
            spread = round(domestic_close - rmb_taxed, 1)
            note = f"折合不含税 {rmb_equiv} 元/kg（含13%增值税约 {rmb_taxed} 元/kg），沪银较含税锚{'+' if spread >= 0 else ''}{spread} 元/kg"
        else:
            note = f"折合不含税 {rmb_equiv} 元/kg（含13%增值税约 {rmb_taxed} 元/kg）"
    elif kind == "lme_ton":
        rmb_equiv = round(px * usdcnh * 1.13, 0)
        rmb_unit = "元/吨(含税)"
        if domestic_close and domestic_close > 0 and domestic_symbol in {"CU", "AL", "NI", "SN"}:
            ratio = round(domestic_close / px, 2)
            parity_ratio = round(usdcnh * 1.13, 2)
            window_state = "进口比价窗口偏开" if ratio >= parity_ratio else "进口窗口偏关/出口占优"
            note = f"实时沪伦比 {ratio}（含13%增值税理论比值锚 {parity_ratio} · {window_state}）"
        else:
            note = f"含13%增值税折算约 {int(rmb_equiv)} 元/吨"
    elif kind == "comex_cent_lb":
        usd_ton = (px / 100.0) / POUND_METRIC_TONS
        rmb_equiv = round(usd_ton * usdcnh * 1.13, 0)
        rmb_unit = "元/吨(含税)"
        note = f"约合 {round(usd_ton, 1)} 美元/吨 · 含税折算约 {int(rmb_equiv)} 元/吨"
    elif kind == "cbot_soybean":
        usd_ton = (px / 100.0) / SOYBEAN_BUSHEL_METRIC_TONS
        rmb_equiv = round(usd_ton * usdcnh * 1.03 * 1.09, 0)
        rmb_unit = "元/吨(估算完税)"
        note = f"美盘盘面折算约 {round(usd_ton, 1)} 美元/吨（未计产地升贴水与海运费）"
    elif kind == "cbot_meal":
        usd_ton = px / SHORT_TON_METRIC_TONS
        rmb_equiv = round(usd_ton * usdcnh, 0)
        rmb_unit = "元/吨(裸价)"
        if domestic_symbol == "M" and domestic_close and domestic_close > 0:
            spread = round(domestic_close - rmb_equiv, 0)
            note = f"折合公吨裸价约 {int(rmb_equiv)} 元/吨，连粕较美盘裸价{'+' if spread >= 0 else ''}{int(spread)} 元/吨"
        else:
            note = f"折合公吨裸价约 {int(rmb_equiv)} 元/吨"
    elif kind == "cbot_cent_lb":
        usd_ton = (px / 100.0) / POUND_METRIC_TONS
        rmb_equiv = round(usd_ton * usdcnh, 0)
        rmb_unit = "元/吨(裸价)"
        note = f"外盘折合公吨裸价约 {int(rmb_equiv)} 元/吨"
    elif kind == "cbot_corn":
        usd_ton = (px / 100.0) / CORN_BUSHEL_METRIC_TONS
        rmb_equiv = round(usd_ton * usdcnh, 0)
        rmb_unit = "元/吨(裸价)"
        note = f"美玉米盘面折合裸价约 {int(rmb_equiv)} 元/吨"
    else:
        return None

    return {
        "rmb_equiv": rmb_equiv,
        "rmb_unit": rmb_unit,
        "shfe_lme_ratio": ratio,
        "spread": spread,
        "usdcnh": usdcnh,
        "note": note,
    }


def cached_universe_benchmarks() -> list[dict]:
    """Return global benchmark tiles synchronously from memory cache (0 network calls)."""
    quotes = _quote_cache.get("quotes") if isinstance(_quote_cache.get("quotes"), dict) else {}
    usdcnh = _finite_float(_quote_cache.get("usdcnh"))
    out: list[dict] = []
    for code, spec in GLOBAL_BENCHMARKS.items():
        q = quotes.get(code)
        hist_entry = _history_cache.get(code)
        bars = hist_entry[1] if hist_entry else None
        pct_map = futures_signals.percentiles(bars) if bars and len(bars) >= 2 else {}
        preview = None
        if q:
            parity = _compute_parity_item(spec, q, None, None, usdcnh)
            preview = {
                "close": q["price"],
                "change_pct": q["change_pct"],
                "pct_5y": pct_map.get("close_pct_5y"),
                "pct_1y": pct_map.get("close_pct_1y"),
                "quote_unit": spec.quote_unit,
                "quote_time": q.get("quote_time"),
                "data_as_of": q.get("data_as_of"),
                "rmb_equiv": parity["rmb_equiv"] if parity else None,
                "rmb_unit": parity["rmb_unit"] if parity else "",
            }
        elif bars and len(bars) >= 2:
            prev_c = bars[-2]["close"]
            chg = round((bars[-1]["close"] / prev_c - 1.0) * 100.0, 2) if prev_c else None
            preview = {
                "close": bars[-1]["close"],
                "change_pct": chg,
                "pct_5y": pct_map.get("close_pct_5y"),
                "pct_1y": pct_map.get("close_pct_1y"),
                "quote_unit": spec.quote_unit,
                "quote_time": "",
                "data_as_of": bars[-1]["date"],
                "rmb_equiv": None,
                "rmb_unit": "",
            }
        out.append(
            {
                "code": code,
                "symbol": f"HF_{code}",
                "name": spec.name,
                "exchange": spec.exchange,
                "exchange_name": spec.exchange_name,
                "archetype": spec.archetype,
                "archetype_label": spec.archetype_label,
                "quote_unit": spec.quote_unit,
                "domestic_symbols": list(spec.domestic_symbols),
                "role_note": spec.role_note,
                "quote_preview": preview,
            }
        )
    return out


async def read_global_linkage(symbol: str, domestic_close: float | None = None) -> dict:
    """Build the overseas benchmark & import-parity card for a domestic futures symbol."""
    codes = DOMESTIC_TO_GLOBAL.get(symbol, ())
    if not codes:
        return {
            "status": "not_applicable",
            "items": [],
            "cross_spreads": [],
            "usdcnh": None,
        }
    quotes, usdcnh = await refresh_global_quotes()
    items: list[dict] = []
    for code in codes:
        spec = GLOBAL_BENCHMARKS[code]
        q = quotes.get(code)
        if not q:
            continue
        hist_entry = _history_cache.get(code)
        bars = hist_entry[1] if hist_entry else None
        pct_5y = futures_signals.percentiles(bars).get("close_pct_5y") if bars and len(bars) >= 2 else None
        parity = _compute_parity_item(spec, q, symbol, domestic_close, usdcnh)
        items.append(
            {
                "code": code,
                "name": spec.name,
                "exchange": spec.exchange,
                "price": q["price"],
                "change_pct": q["change_pct"],
                "quote_unit": spec.quote_unit,
                "quote_time": q.get("quote_time") or "",
                "data_as_of": q.get("data_as_of") or "",
                "pct_5y": pct_5y,
                "role_note": spec.role_note,
                "parity": parity,
                "source": q["source"],
            }
        )

    return {
        "status": "collected" if items else "unavailable",
        "usdcnh": usdcnh,
        "items": items,
        "cross_spreads": cross_market_spreads(quotes, symbol=symbol),
    }


def cross_market_spreads(quotes: dict[str, dict], *, symbol: str | None = None) -> list[dict]:
    """Build the observed cross-market spreads, optionally for one domestic symbol."""
    codes = DOMESTIC_TO_GLOBAL.get(symbol, ()) if symbol is not None else GLOBAL_BENCHMARKS
    cross_spreads: list[dict] = []
    if "CL" in quotes and "OIL" in quotes and ("CL" in codes or "OIL" in codes):
        brent = quotes["OIL"]["price"]
        wti = quotes["CL"]["price"]
        diff = round(brent - wti, 2)
        cross_spreads.append(
            {
                "label": "Brent − WTI 跨大西洋原油价差",
                "value": f"{'+' if diff >= 0 else ''}{diff:.2f} 美元/桶",
                "hint": "价差走阔通常反映中东/欧洲海运地缘风险溢价上升或北美库欣累库",
            }
        )
    if "GC" in quotes and "SI" in quotes and ("GC" in codes or "SI" in codes):
        gsr = round(quotes["GC"]["price"] / quotes["SI"]["price"], 1) if quotes["SI"]["price"] > 0 else None
        if gsr is not None:
            cross_spreads.append(
                {
                    "label": "COMEX 外盘金银比 (GC / SI)",
                    "value": f"{gsr} 倍",
                    "hint": "85倍以上多对应衰退避险定价，70倍以下多对应再通胀与光伏工业顺周期弹性",
                }
            )
    if "CAD" in quotes and "HG" in quotes and symbol in {None, "CU"}:
        hg_ton = round((quotes["HG"]["price"] / 100.0) / POUND_METRIC_TONS, 1)
        diff_cu = round(hg_ton - quotes["CAD"]["price"], 1)
        cross_spreads.append(
            {
                "label": "COMEX 美铜 − LME 伦铜溢价",
                "value": f"{'+' if diff_cu >= 0 else ''}{diff_cu} 美元/吨",
                "hint": "高溢价驱动全球显性精铜库存向北美交割库虹吸搬运",
            }
        )

    return cross_spreads


def enrich_linkage_with_domestic_close(
    linkage: dict | None, symbol: str, domestic_close: float | None
) -> dict | None:
    """Recompute parity spreads once the domestic card's latest close is resolved."""
    if not linkage or linkage.get("status") != "collected" or not domestic_close or domestic_close <= 0:
        return linkage
    usdcnh = _finite_float(linkage.get("usdcnh"))
    updated_items = []
    for item in linkage.get("items") or []:
        spec = GLOBAL_BENCHMARKS.get(item["code"])
        if spec:
            parity = _compute_parity_item(spec, item, symbol, domestic_close, usdcnh)
            updated_items.append({**item, "parity": parity})
        else:
            updated_items.append(item)
    return {**linkage, "items": updated_items}


async def build_global_card(
    code: str, domestic_names: dict[str, str], domestic_histories: dict[str, list[dict] | None]
) -> dict:
    """Build a standalone research card for an overseas futures benchmark (`/futures?global=CL`)."""
    norm = normalize_global_code(code)
    if not norm:
        raise KeyError("unknown_global_symbol")
    spec = GLOBAL_BENCHMARKS[norm]
    quotes, usdcnh = await refresh_global_quotes()
    bars = await get_global_history(norm)
    q = quotes.get(norm)
    now_iso = datetime.now(SHANGHAI).isoformat(timespec="seconds")

    pct_map = futures_signals.percentiles(bars) if bars and len(bars) >= 2 else {}
    tech_vals = futures_signals.technicals(bars) if bars and len(bars) >= 20 else {}

    latest_close = q["price"] if q else (bars[-1]["close"] if bars else None)
    latest_date = (q.get("data_as_of") if q else None) or (bars[-1]["date"] if bars else None)
    change_pct = q.get("change_pct") if q else None
    if change_pct is None and bars and len(bars) >= 2 and bars[-2]["close"] > 0:
        change_pct = round((bars[-1]["close"] / bars[-2]["close"] - 1.0) * 100.0, 2)

    parity = (
        _compute_parity_item(spec, q or {"price": latest_close}, None, None, usdcnh) if latest_close else None
    )

    domestic_peers = []
    for dsym in spec.domestic_symbols:
        dbars = domestic_histories.get(dsym)
        dclose = dbars[-1]["close"] if dbars else None
        dchg = (
            round((dbars[-1]["close"] / dbars[-2]["close"] - 1.0) * 100.0, 2)
            if dbars and len(dbars) >= 2 and dbars[-2]["close"] > 0
            else None
        )
        dp = (
            _compute_parity_item(spec, {"price": latest_close}, dsym, dclose, usdcnh)
            if latest_close
            else None
        )
        domestic_peers.append(
            {
                "symbol": dsym,
                "name": domestic_names.get(dsym, dsym),
                "close": dclose,
                "change_pct": dchg,
                "parity_note": dp["note"] if dp else "",
            }
        )

    cross_linkage = await read_global_linkage(spec.domestic_symbols[0] if spec.domestic_symbols else "")
    from . import futures_card_insights

    card_payload = {
        "is_global": True,
        "code": norm,
        "symbol": f"HF_{norm}",
        "name": spec.name,
        "exchange": spec.exchange,
        "exchange_name": spec.exchange_name,
        "archetype": spec.archetype,
        "archetype_label": spec.archetype_label,
        "quote_unit": spec.quote_unit,
        "role_note": spec.role_note,
        "generated_at": now_iso,
        "usdcnh": usdcnh,
        "live_quote": q,
        "parity": parity,
        "percentiles": pct_map,
        "market": {
            "status": "collected"
            if (latest_close is not None and bars)
            else ("partial" if latest_close else "unavailable"),
            "data_as_of": latest_date,
            "source": {
                "name": "新浪财经全球期货",
                "url": f"https://finance.sina.com.cn/futures/quotes/{norm}.shtml",
            },
            "values": {
                "close": latest_close,
                "open": (q.get("open") if q else None) or (bars[-1]["open"] if bars else None),
                "high": (q.get("high") if q else None) or (bars[-1]["high"] if bars else None),
                "low": (q.get("low") if q else None) or (bars[-1]["low"] if bars else None),
                "prev_settle": q.get("prev_settle") if q else (bars[-2]["close"] if len(bars) >= 2 else None),
                "change_pct": change_pct,
                "volume": (q.get("volume") if q else None) or (bars[-1].get("volume") if bars else None),
                "quote_time": q.get("quote_time") if q else "",
                "quote_unit": spec.quote_unit,
                "series_symbol": f"{spec.exchange}:{norm}",
                "bars": bars[-90:] if bars else [],
            }
            if latest_close is not None
            else None,
        },
        "technicals": {
            "status": "collected" if tech_vals else "unavailable",
            "data_as_of": bars[-1]["date"] if bars else latest_date,
            "source": {
                "name": "新浪全球期货连续日线",
                "url": f"https://finance.sina.com.cn/futures/quotes/{norm}.shtml",
            },
            "values": tech_vals if tech_vals else None,
        },
        "cross_spreads": cross_linkage.get("cross_spreads") or [],
        "domestic_peers": domestic_peers,
    }
    return futures_card_insights.attach_card_insights(card_payload)
