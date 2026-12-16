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

from . import futures, futures_signals, public_network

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
        "全球制造业与电网投资需求的铜价参照",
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
_quote_cache: dict[str, object] = {"ts": 0.0, "quotes": {}, "fx": None}
_quote_lock = asyncio.Lock()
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
    _quote_cache["fx"] = None
    _history_cache.clear()


def _finite_float(val: object) -> float | None:
    if isinstance(val, bool):
        return None
    try:
        num = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _iso_day(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return value if date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


def observation_state(row: dict | None, now: datetime) -> dict:
    """Check the source day separately from the age of this leg in our cache."""
    row = row or {}
    day = _iso_day(row.get("data_as_of"))
    today = now.date().isoformat()
    status = "unavailable"
    reason = None
    if row.get("status") == "unavailable":
        reason = row.get("reason") or "来源不可用"
    elif not day or day > today:
        reason = "来源日期缺失、无效或在未来"
    elif day < today or row.get("status") == "stale":
        status, reason = "stale", "历史行情，仅供参照"
    else:
        try:
            collected = datetime.fromisoformat(row["collected_at"])
            stamp = datetime.strptime(row["quote_time"], "%H:%M:%S").time()
            observed = datetime.combine(date.fromisoformat(day), stamp, SHANGHAI)
            age = (now - collected).total_seconds()
        except (KeyError, TypeError, ValueError):
            reason = "报价或采集时间待核"
        else:
            if observed > collected or age < 0 or not row.get("source"):
                reason = "来源或时点待核"
            elif age >= QUOTE_TTL_SECONDS or row.get("stale"):
                status, reason = "stale", "缓存已过期"
            elif (now - observed).total_seconds() >= QUOTE_TTL_SECONDS:
                status, reason = "stale", "上游报价已过期"
            else:
                status = "collected"
    return {"status": status, "stale": status == "stale", "reason": reason}


def fx_observation(now: datetime) -> dict:
    fx = _quote_cache.get("fx")
    if not isinstance(fx, dict):
        return {"status": "unavailable", "reason": "缺少离岸汇率", "rate": None}
    return {**fx, **observation_state(fx, now)}


def _rate(fx: dict) -> float | None:
    return _finite_float(fx.get("rate")) if fx.get("status") == "collected" else None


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
            "data_as_of": _iso_day(q_date),
            "quote_unit": GLOBAL_BENCHMARKS[code].quote_unit,
            "source": {
                "name": "新浪财经全球期货",
                "url": f"https://finance.sina.com.cn/futures/quotes/{code}.shtml",
            },
        }
    return out


def _parse_fx(text: str) -> dict | None:
    for line in text.splitlines():
        if "hq_str_fx_susdcnh" in line and "=" in line:
            parts = line.split("=", 1)[-1].strip().strip('";').split(",")
            if len(parts) >= 9:
                fx = _finite_float(parts[8]) or _finite_float(parts[1])
                if fx and 5.0 <= fx <= 10.0:
                    return {
                        "rate": round(fx, 4),
                        "data_as_of": _iso_day(parts[17].strip()) if len(parts) > 17 else None,
                        "quote_time": parts[0].strip(),
                        "source": {
                            "name": "新浪财经 USD/CNH",
                            "url": "https://finance.sina.com.cn/money/forex/",
                        },
                    }
        if "whUSDCNH" in line and "~" in line:
            parts = line.split("=", 1)[-1].strip().strip('";').split("~")
            if len(parts) >= 4:
                fx = _finite_float(parts[3])
                if fx and 5.0 <= fx <= 10.0:
                    return {"rate": round(fx, 4), "source": {"name": "腾讯财经 USD/CNH"}}
    return None


def parse_usdcnh(text: str) -> float | None:
    return (_parse_fx(text) or {}).get("rate")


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
        if not _iso_day(d_str):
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
    async with _quote_lock:
        return await _load_global_quotes(force, raise_http_errors)


async def _load_global_quotes(force: bool, raise_http_errors: bool) -> tuple[dict[str, dict], float | None]:
    now_mono = time.monotonic()
    cached_quotes = _quote_cache.get("quotes")
    if (
        not force
        and isinstance(cached_quotes, dict)
        and cached_quotes
        and now_mono - float(_quote_cache.get("ts") or 0.0) < QUOTE_TTL_SECONDS
    ):
        return cached_quotes, _rate(fx_observation(datetime.now(SHANGHAI)))

    url_hf = SINA_HF_QUOTE_URL + "fx_susdcnh," + ",".join("hf_" + c for c in GLOBAL_BENCHMARKS)
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
    async with public_network.async_client(timeout=5.0) as client:
        hf_resp = await client.get(url_hf, headers=headers)
    if raise_http_errors:
        hf_resp.raise_for_status()

    observed = datetime.now(SHANGHAI)
    collected_at = observed.isoformat()
    quotes = cached_quotes if isinstance(cached_quotes, dict) else {}
    if hf_resp.status_code == 200:
        decoded = hf_resp.content[:131072].decode("gbk", errors="replace")
        parsed = parse_sina_hf_quotes(decoded)
        parsed_fx = _parse_fx(decoded)
        # A new response cannot renew the other leg's receipt or overwrite it with a missing value.
        if parsed:
            quotes = {key: {**row, "collected_at": collected_at} for key, row in parsed.items()}
            _quote_cache.update(ts=now_mono, quotes=quotes)
        if parsed_fx:
            _quote_cache["fx"] = {**parsed_fx, "collected_at": collected_at}
    return quotes, _rate(fx_observation(observed))


def _visible_history(bars: list[dict], now: datetime) -> list[dict]:
    """Use the same Shanghai cutoff on ingestion, warm reads and the daily fallback."""
    cutoff = now.date().isoformat()
    return [b for b in bars if _iso_day(b.get("date")) and b["date"] <= cutoff]


def _cached_history(code: str, now: datetime) -> list[dict]:
    entry = _history_cache.get(code)
    return _visible_history(entry[1], now) if entry else []


async def get_global_history(code: str) -> list[dict]:
    norm = normalize_global_code(code)
    if not norm:
        return []
    now_mono = time.monotonic()
    existing = _history_cache.get(norm)
    if existing and now_mono - existing[0] < HISTORY_TTL_SECONDS:
        return _visible_history(existing[1], datetime.now(SHANGHAI))
    async with _kline_locks[norm]:
        existing = _history_cache.get(norm)
        if existing and time.monotonic() - existing[0] < HISTORY_TTL_SECONDS:
            return _visible_history(existing[1], datetime.now(SHANGHAI))
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
        async with public_network.async_client(timeout=7.0) as client:
            resp = await client.get(f"{SINA_HF_KLINE_URL}?symbol={norm}", headers=headers)
            resp.raise_for_status()
            bars = parse_global_kline_jsonp(resp.content[: 2 * 1024 * 1024].decode("utf-8", errors="replace"))
        bars = _visible_history(bars, datetime.now(SHANGHAI))
        if bars:
            _history_cache[norm] = (time.monotonic(), bars)
        return bars


# Industry links are deliberately wider than the same-commodity comparison set.
# Each conversion must match the source instrument's published denomination.
_PARITY_UNITS = {
    "oil_barrel": "美元/桶",
    "gold_oz": "美元/盎司",
    "silver_oz": "美元/盎司",
    "lme_ton": "美元/吨",
    "comex_cent_lb": "美分/磅",
    "cbot_cent_lb": "美分/磅",
    "cbot_soybean": "美分/蒲式耳",
    "cbot_corn": "美分/蒲式耳",
    "cbot_meal": "美元/短吨",
}
_COMPARABLE = {
    "CAD": ("CU",),
    "AHD": ("AL",),
    "NID": ("NI",),
    "SND": ("SN",),
    "CL": ("SC",),
    "OIL": ("SC",),
    "GC": ("AU",),
    "SI": ("AG",),
    "SM": ("M",),
    "HG": ("CU",),
    "BO": ("Y",),
    "S": ("A", "B"),
    "C": ("C",),
    "CT": ("CF",),
}


def _matches(spec: GlobalBenchmarkSpec, quote: dict) -> bool:
    return (
        quote.get("code") == spec.code
        and quote.get("quote_unit") == spec.quote_unit
        and spec.quote_unit == _PARITY_UNITS.get(spec.parity_kind)
    )


def _compute_parity_item(
    spec: GlobalBenchmarkSpec,
    quote: dict,
    domestic_symbol: str | None,
    domestic_close: float | None,
    usdcnh: float | None,
) -> dict | None:
    px = _finite_float(quote.get("price"))
    if not _matches(spec, quote) or px is None or px <= 0 or not usdcnh or not 5 <= usdcnh <= 10:
        return None
    if domestic_symbol and domestic_symbol not in _COMPARABLE.get(spec.code, ()):
        return None
    kind = spec.parity_kind
    rmb_equiv: float | None = None
    rmb_unit = ""
    ratio: float | None = None
    spread: float | None = None
    rmb_taxed: float | None = None
    note = ""

    if kind == "oil_barrel":
        rmb_equiv = round(px * usdcnh, 2)
        rmb_unit = "元/桶"
        if domestic_symbol == "SC" and domestic_close and domestic_close > 0:
            spread = round(domestic_close - rmb_equiv, 2)
            direction = "升水" if spread > 0 else "贴水" if spread < 0 else "持平"
            note = (
                f"按离岸汇率 {usdcnh} 折算裸桶价约 {rmb_equiv} 元/桶，"
                f"国内 SC 较外盘{direction} {abs(spread):.2f} 元/桶（未计海运费与交割品质差）"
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
            note = f"同日沪伦比 {ratio}（按13%税率简化折算的参考比值 {parity_ratio}，未计运费、升贴水与港杂）"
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
        "spread_anchor": (rmb_taxed if kind == "silver_oz" else rmb_equiv) if spread is not None else None,
        "usdcnh": usdcnh,
        "note": note,
    }


def _comparison(spec, quote, fx, now, symbol=None, market=None):
    """One gate for forward and reverse cards. A conversion alone is not a domestic spread."""
    state = observation_state(quote, now)
    day = market.get("data_as_of") if isinstance(market, dict) else None
    result = {"comparison_status": "unavailable", "domestic_as_of": day, "parity": None, "reason": None}
    if not spec.parity_kind or (symbol and symbol not in _COMPARABLE.get(spec.code, ())):
        return {**result, "comparison_status": "reference_only", "reason": "关联参照，不计算内外盘比价"}
    if state["status"] != "collected":
        return {**result, "reason": state["reason"]}
    if not _matches(spec, quote):
        return {**result, "reason": "外盘品种或报价单位待核"}
    if fx.get("status") != "collected":
        return {**result, "reason": "离岸汇率日期或时效待核"}
    close = None
    if market is not None:
        if not isinstance(market, dict):
            return {**result, "reason": "国内日线来源与日期待核"}
        values = market.get("values") or {}
        close = _finite_float(values.get("close"))
        if (
            market.get("status") != "collected"
            or market.get("stale")
            or values.get("series_symbol", symbol + "0") != symbol + "0"
            or not market.get("source")
            or close is None
            or close <= 0
            or day != quote["data_as_of"]
        ):
            return {**result, "reason": "国内日线缺失或与外盘日期不一致"}
        expected = {"oil_barrel": "元/桶", "gold_oz": "元/克", "silver_oz": "元/千克"}.get(
            spec.parity_kind, "元/吨"
        )
        if values.get("quote_unit") != expected:
            return {**result, "reason": "国内计价单位不匹配"}
    parity = _compute_parity_item(spec, quote, symbol, close, _rate(fx))
    if not parity:
        return {**result, "reason": "缺少有效报价或汇率"}
    comparable = parity["spread"] is not None or parity["shfe_lme_ratio"] is not None
    return {
        **result,
        "comparison_status": "comparable" if comparable else "conversion_only",
        "parity": parity,
    }


def cached_universe_benchmarks() -> list[dict]:
    """Return global benchmark tiles synchronously from memory cache (0 network calls)."""
    quotes = _quote_cache.get("quotes") if isinstance(_quote_cache.get("quotes"), dict) else {}
    now = datetime.now(SHANGHAI)
    fx = fx_observation(now)
    out: list[dict] = []
    for code, spec in GLOBAL_BENCHMARKS.items():
        q = quotes.get(code)
        bars = _cached_history(code, now)
        pct_map = futures_signals.percentiles(bars)
        preview = None
        if q:
            comparison = _comparison(spec, q, fx, now)
            parity = comparison["parity"]
            preview = {
                **observation_state(q, now),
                "collected_at": q.get("collected_at"),
                "comparison_status": comparison["comparison_status"],
                "reason": comparison["reason"],
                "fx": fx,
                "close": q["price"],
                "change_pct": q["change_pct"],
                "pct_5y": pct_map.get("close_pct_5y"),
                "pct_1y": pct_map.get("close_pct_1y"),
                "percentiles_as_of": pct_map.get("data_as_of"),
                "span_label": pct_map.get("span_label"),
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
                "status": "stale",
                "stale": True,
                "reason": "仅有历史日线",
                "comparison_status": "unavailable",
                "close": bars[-1]["close"],
                "change_pct": chg,
                "pct_5y": pct_map.get("close_pct_5y"),
                "pct_1y": pct_map.get("close_pct_1y"),
                "percentiles_as_of": pct_map.get("data_as_of"),
                "span_label": pct_map.get("span_label"),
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


_LEG_FIELDS = ("code", "price", "quote_unit", "data_as_of", "quote_time", "collected_at", "source")


def _coverage(rows):
    statuses = {row.get("status") for row in rows if row.get("price") is not None}
    if "collected" in statuses:
        return "collected" if len(statuses) == 1 else "partial"
    if any(row.get("stale") for row in rows):
        return "stale"
    return "unavailable"


def macro_snapshot(quotes):
    now = datetime.now(SHANGHAI)
    fx = fx_observation(now)
    items = []
    for code, spec in GLOBAL_BENCHMARKS.items():
        q = quotes.get(code) or {}
        items.append(
            {
                "code": code,
                "name": spec.name,
                "exchange": spec.exchange,
                "quote_unit": spec.quote_unit,
                "domestic_symbols": list(spec.domestic_symbols),
                "role_note": spec.role_note,
                **{
                    k: q.get(k)
                    for k in ("price", "change_pct", "data_as_of", "quote_time", "collected_at", "source")
                },
                **observation_state(q, now),
            }
        )
    return {
        "status": _coverage(items),
        "items": items,
        "fx": fx,
        "usdcnh": _rate(fx),
        "cross_spreads": cross_market_spreads(quotes, now=now),
    }


async def read_global_linkage(symbol: str) -> dict:
    """Build reference rows first. Domestic comparisons require a sourced daily bar."""
    codes = DOMESTIC_TO_GLOBAL.get(symbol, ())
    if not codes:
        return {"status": "not_applicable", "items": [], "cross_spreads": [], "usdcnh": None}
    quotes, _ = await refresh_global_quotes()
    return cached_linkage(symbol, quotes)


def cached_linkage(symbol: str, quotes=None) -> dict:
    if quotes is None:
        quotes = _quote_cache.get("quotes") or {}
    codes = DOMESTIC_TO_GLOBAL.get(symbol, ())
    now = datetime.now(SHANGHAI)
    fx = fx_observation(now)
    items = []
    for code in codes:
        spec = GLOBAL_BENCHMARKS[code]
        q = quotes.get(code)
        if not q:
            continue
        pct_map = futures_signals.percentiles(_cached_history(code, now))
        items.append(
            {
                "name": spec.name,
                "exchange": spec.exchange,
                "role_note": spec.role_note,
                **{k: q.get(k) for k in _LEG_FIELDS},
                "change_pct": q.get("change_pct"),
                "pct_5y": pct_map.get("close_pct_5y"),
                "percentiles_as_of": pct_map.get("data_as_of"),
                "span_label": pct_map.get("span_label"),
                **observation_state(q, now),
                **_comparison(spec, q, fx, now, symbol),
            }
        )
    return {
        "status": _coverage(items),
        "usdcnh": _rate(fx),
        "fx": fx,
        "items": items,
        "cross_spreads": cross_market_spreads(quotes, symbol=symbol, now=now),
    }


_CROSSES = (
    ("OIL", "CL", "Brent − WTI 跨大西洋原油价差", "布伦特原油减去 WTI 原油，同日报价。"),
    ("GC", "SI", "COMEX 外盘金银比 (GC / SI)", "纽约黄金与白银同日每盎司报价之比。"),
    ("HG", "CAD", "COMEX 美铜 − LME 伦铜溢价", "美铜先从美分/磅折为美元/吨，再减去伦铜报价。"),
)


def cross_market_spreads(
    quotes: dict[str, dict], *, symbol: str | None = None, global_code: str | None = None, now=None
) -> list[dict]:
    """Only the two observed legs are needed. A bad pair cannot disable its peers."""
    now = now or datetime.now(SHANGHAI)
    spreads = []
    for a, b, label, hint in _CROSSES:
        if global_code and global_code not in (a, b):
            continue
        if symbol and not any(symbol in _COMPARABLE.get(code, ()) for code in (a, b)):
            continue
        if a not in quotes or b not in quotes:
            continue
        legs = [{k: quotes[code].get(k) for k in (*_LEG_FIELDS, "stale")} for code in (a, b)]
        value = None
        if all(
            _matches(GLOBAL_BENCHMARKS[code], leg)
            and observation_state(leg, now)["status"] == "collected"
            and (_finite_float(leg["price"]) or 0) > 0
            for code, leg in zip((a, b), legs, strict=True)
        ):
            x, y = (float(leg["price"]) for leg in legs)
            if a == "OIL":
                value = f"{x - y:+.2f} 美元/桶"
            elif a == "GC":
                value = f"{x / y:.1f} 倍"
            else:
                value = f"{round(x / 100 / POUND_METRIC_TONS, 1) - y:+.1f} 美元/吨"
        spreads.append(
            {
                "label": label,
                "value": value,
                "legs": legs,
                "hint": hint,
                "status": "collected" if value else "unavailable",
                "reason": None if value else "两端报价、单位或时点待核",
            }
        )
    return spreads


def enrich_linkage_with_domestic_close(linkage: dict | None, symbol: str, market: dict) -> dict | None:
    """Revalidate derived values even when the enclosing workspace card is still cached."""
    if not linkage or linkage.get("status") == "not_applicable":
        return linkage
    now = datetime.now(SHANGHAI)
    old_fx = linkage.get("fx") or {}
    fx = {**old_fx, **observation_state(old_fx, now)}
    items = []
    for row in linkage.get("items") or []:
        code = row.get("code")
        if code not in DOMESTIC_TO_GLOBAL.get(symbol, ()):
            continue
        spec = GLOBAL_BENCHMARKS[code]
        as_of = _iso_day(row.get("percentiles_as_of"))
        if not as_of or as_of > now.date().isoformat():
            row = {**row, "pct_5y": None, "percentiles_as_of": None, "span_label": None}
        items.append(
            {**row, **observation_state(row, now), **_comparison(spec, row, fx, now, symbol, market or {})}
        )
    legs = {
        leg["code"]: leg
        for spread in linkage.get("cross_spreads", [])
        for leg in spread.get("legs", [])
        if leg.get("code")
    }
    return {
        **linkage,
        "status": _coverage(items),
        "items": items,
        "fx": fx,
        "usdcnh": _rate(fx),
        "cross_spreads": cross_market_spreads(legs, symbol=symbol, now=now),
    }


def research_linkage(card: dict) -> dict | None:
    """Do not trust a cached parity note or a hand-picked first industry reference."""
    raw = card.get("global_linkage") or {}
    if raw.get("status") not in {"collected", "partial"} or raw.get("stale"):
        return None
    link = enrich_linkage_with_domestic_close(raw, card.get("symbol"), card.get("market") or {})
    cutoff = _iso_day(str(card.get("generated_at", ""))[:10])
    items = [
        row
        for row in link["items"]
        if row.get("parity")
        and (not cutoff or (row["data_as_of"] <= cutoff and (row.get("percentiles_as_of") or "") <= cutoff))
    ]
    if not items:
        return None
    items.sort(key=lambda row: row["comparison_status"] != "comparable")
    return {
        **link,
        "status": "collected",
        "items": items,
        "cross_spreads": [s for s in link["cross_spreads"] if s["value"] is not None],
    }


async def build_global_card(
    code: str, domestic_names: dict[str, str], domestic_histories: dict[str, list[dict] | None]
) -> dict:
    """Build a standalone research card for an overseas futures benchmark (`/futures?global=CL`)."""
    norm = normalize_global_code(code)
    if not norm:
        raise KeyError("unknown_global_symbol")
    spec = GLOBAL_BENCHMARKS[norm]
    bars = await get_global_history(norm)
    quotes, _ = await refresh_global_quotes()
    now = datetime.now(SHANGHAI)
    bars = _visible_history(bars, now)
    fx = fx_observation(now)
    q = quotes.get(norm)
    now_iso = now.isoformat(timespec="seconds")

    pct_map = futures_signals.percentiles(bars) if bars and len(bars) >= 2 else {}
    tech_vals = futures_signals.technicals(bars) if bars and len(bars) >= 20 else {}

    latest_close = q["price"] if q else (bars[-1]["close"] if bars else None)
    latest_date = q.get("data_as_of") if q else (bars[-1]["date"] if bars else None)
    state = (
        observation_state(q, now)
        if q
        else {
            "status": "stale" if bars else "unavailable",
            "reason": "仅有历史日线" if bars else "未取得行情",
            "stale": bool(bars),
        }
    )
    change_pct = q.get("change_pct") if q else None
    if not q and bars and len(bars) >= 2 and bars[-2]["close"] > 0:
        change_pct = round((bars[-1]["close"] / bars[-2]["close"] - 1.0) * 100.0, 2)

    comparison = _comparison(spec, q, fx, now)

    domestic_peers = []
    for dsym in spec.domestic_symbols:
        dbars = domestic_histories.get(dsym)
        dclose = dbars[-1]["close"] if dbars else None
        dchg = (
            round((dbars[-1]["close"] / dbars[-2]["close"] - 1.0) * 100.0, 2)
            if dbars and len(dbars) >= 2 and dbars[-2]["close"] > 0
            else None
        )
        domestic = {
            "status": "collected" if dbars else "unavailable",
            "source": {"name": "国内连续日线"},
            "data_as_of": dbars[-1].get("date") if dbars else None,
            "values": {"close": dclose, "quote_unit": futures._QUOTE_UNITS.get(dsym)},
        }
        peer = _comparison(spec, q, fx, now, dsym, domestic)
        domestic_peers.append(
            {
                "symbol": dsym,
                "name": domestic_names.get(dsym, dsym),
                "close": dclose,
                "change_pct": dchg,
                **peer,
                "quote_unit": domestic["values"]["quote_unit"],
                "parity_note": (peer["parity"] or {}).get("note", ""),
            }
        )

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
        "usdcnh": _rate(fx),
        "fx": fx,
        "live_quote": {**q, **state} if q else None,
        **comparison,
        "percentiles": pct_map,
        "market": {
            **state,
            "status": "partial" if state["status"] == "collected" and not bars else state["status"],
            "collected_at": q.get("collected_at") if q else None,
            "data_as_of": latest_date,
            "source": {
                "name": "新浪财经全球期货",
                "url": f"https://finance.sina.com.cn/futures/quotes/{norm}.shtml",
            },
            "values": {
                "close": latest_close,
                "open": q.get("open") if q else (bars[-1].get("open") if bars else None),
                "high": q.get("high") if q else (bars[-1].get("high") if bars else None),
                "low": q.get("low") if q else (bars[-1].get("low") if bars else None),
                "prev_settle": q.get("prev_settle") if q else None,
                "change_pct": change_pct,
                "volume": q.get("volume") if q else (bars[-1].get("volume") if bars else None),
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
            "data_as_of": bars[-1]["date"] if bars else None,
            "source": {
                "name": "新浪全球期货连续日线",
                "url": f"https://finance.sina.com.cn/futures/quotes/{norm}.shtml",
            },
            "values": tech_vals if tech_vals else None,
        },
        "cross_spreads": cross_market_spreads(quotes, global_code=norm, now=now),
        "domestic_peers": domestic_peers,
    }
    futures_card_insights.attach_card_insights(card_payload)
    if card_payload["technicals"]["data_as_of"] != latest_date:
        card_payload["card_insights"]["technicals"] = []
    return card_payload
