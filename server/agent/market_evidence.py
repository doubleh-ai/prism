"""Page-addressable evidence from observed platform market data."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from ..market.clock import MARKET_TZ
from ..research_context import build_research_context, source_timestamp
from ..source_urls import public_source_url

_TENCENT = ("腾讯公开行情", "https://qt.gtimg.cn/")
_SINA = ("新浪财经", "https://vip.stock.finance.sina.com.cn/")
_EASTMONEY = ("东方财富数据中心", "https://data.eastmoney.com/")
_F10_SHAREHOLDERS = ("东方财富 F10 股东披露", "https://emweb.securities.eastmoney.com/")
_SSE = ("交易所公开 ETF 份额", "https://www.sse.com.cn/")
_LHB = ("沪深京龙虎榜（东方财富汇总）", "https://data.eastmoney.com/stock/tradedetail.html")
_FUTURES_LHB = ("期货交易所持仓排名（链接为上期所查询入口）", "https://www.shfe.com.cn/")
_UNKNOWN_KLINE = ("平台 K 线（原始来源未保留，链接为公开行情入口）", _SINA[1])
_SOURCES = {
    "tencent": _TENCENT,
    "sina": _SINA,
    "akshare": ("新浪财经（AKShare 适配）", _SINA[1]),
    "baostock": ("BaoStock", "https://www.baostock.com/"),
    "eastmoney": _EASTMONEY,
    "sse": _SSE,
    "szse": ("深圳证券交易所", "https://www.szse.cn/"),
    "shfe": ("上海期货交易所", _FUTURES_LHB[1]),
    "ine": ("上海国际能源交易中心", "https://www.ine.cn/"),
    "czce": ("郑州商品交易所", "https://www.czce.com.cn/"),
}
_UNAVAILABLE = {"unavailable", "missing", "error", "not_margin_eligible"}
_DATE_FIELDS = (
    "data_as_of",
    "trade_date",
    "date",
    "data_period",
    "nav_date",
    "share_date",
    "data_timestamp",
    "timestamp",
    "quote_time",
    "as_of",
)
_PRICE_FIELDS = {
    "price": ("现价", "元"),
    "open": ("开盘价", "元"),
    "high": ("最高价", "元"),
    "low": ("最低价", "元"),
    "close": ("收盘价", "元"),
    "prev_close": ("昨收", "元"),
    "change": ("涨跌额", "元"),
    "change_pct": ("涨跌幅", "%"),
    "volume": ("成交量", "股"),
    "turnover": ("成交额", "元"),
    "turnover_yi": ("成交额", "亿元"),
    "turnover_rate": ("换手率", "%"),
    "volume_ratio": ("量比", "倍"),
    "float_market_cap": ("流通市值", "亿元"),
}
_OBSERVATION_FIELDS = {
    **_PRICE_FIELDS,
    "ma5": ("MA5", "元"),
    "ma20": ("MA20", "元"),
    "ma20_dist_pct": ("MA20 乖离", "%"),
    "return_5d": ("5日涨跌幅", "%"),
    "return_20d": ("20日涨跌幅", "%"),
    "return_5d_pct": ("5日涨跌幅", "%"),
    "return_20d_pct": ("20日涨跌幅", "%"),
    "close_high_20d": ("20日高点", "元"),
    "drawdown_20d_pct": ("20日高点回撤", "%"),
    "vol_ratio_5d": ("5日量比", "倍"),
    "range_pct_5y": ("五年价格分位", "%"),
}
_INDEX_FIELDS = {
    key: (label, "点" if unit == "元" and key != "turnover" else unit)
    for key, (label, unit) in _OBSERVATION_FIELDS.items()
}
_VALUATION_FIELDS = {
    "pe_ttm": ("滚动市盈率", "倍"),
    "pe_static": ("静态市盈率", "倍"),
    "pb": ("市净率", "倍"),
    "market_cap": ("总市值", "元"),
    "float_market_cap": ("流通市值", "亿元"),
    "turnover_rate": ("换手率", "%"),
    "volume_ratio": ("量比", "倍"),
    "pe_pct_5y": ("市盈率五年分位", "%"),
    "pb_pct_5y": ("市净率五年分位", "%"),
    "dividend_yield": ("股息率", "%"),
    "dividend_yield_pct_5y": ("股息率五年分位", "%"),
}
_SASAC_DIVIDEND_FIELDS = {
    "top_holder_ratio": ("第一大股东持股比例", "%"),
    "price": _PRICE_FIELDS["price"],
    "dividend_per_share_ttm": ("每股现金分红", "元/股"),
    "dividend_yield_ttm": ("滚动股息率", "%"),
    "consecutive_dividend_years": ("连续分红", "年"),
    "pe_ttm": _VALUATION_FIELDS["pe_ttm"],
    "pb": _VALUATION_FIELDS["pb"],
}
_FLOW_FIELDS = {
    "shares_outstanding": ("ETF 份额", "份"),
    "net_creation_shares": ("ETF 净申赎份额", "份"),
    "nav_per_share": ("单位净值", "元"),
    "net_creation_cny": ("ETF 净申赎金额", "元"),
    "price_change_pct": ("涨跌幅", "%"),
    "price_change_5d_pct": ("5日涨跌幅", "%"),
    "vol_ratio_5d": ("5日量比", "倍"),
}
_MARGIN_FIELDS = {
    "margin_balance_cny": ("融资余额", "元"),
    "margin_balance_yi": ("融资余额", "亿元"),
    "margin_and_short_balance_cny": ("融资融券余额", "元"),
    "net_change_5d_yi": ("5日融资余额变动", "亿元"),
    "net_change_20d_yi": ("20日融资余额变动", "亿元"),
    "net_change_5d_pct": ("5日融资余额变动", "%"),
    "net_change_20d_pct": ("20日融资余额变动", "%"),
    "net_margin_buy_5d_cny": ("5日融资净买入", "元"),
    "net_margin_buy_20d_cny": ("20日融资净买入", "元"),
    "margin_buy_turnover_pct": ("融资买入占成交比", "%"),
    "main_net_inflow_cny": ("主力净额", "元"),
}
_BREADTH_FIELDS = {
    "advancers": ("上涨", "家"),
    "decliners": ("下跌", "家"),
    "advance_decline_ratio": ("涨跌比", "倍"),
    "limit_up_count": ("涨停", "家"),
    "limit_down_count": ("跌停", "家"),
    "broken_limit_rate_pct": ("炸板率", "%"),
    "sentiment_score": ("情绪评分", ""),
    "total_turnover_cny": ("两市成交额", "元"),
    "total_turnover_yi": ("两市成交额", "亿元"),
    "turnover_20d_avg_yi": ("20日平均成交额", "亿元"),
    "turnover_vs_20d_ratio": ("相对20日量能", "倍"),
}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    if isinstance(value, dict):
        return [value]
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _available(row):
    return str(row.get("status")) not in _UNAVAILABLE and row.get("ok") is not False


def _symbol(row):
    return next(
        (
            row[key]
            for key in ("symbol", "ticker", "code")
            if isinstance(row.get(key), str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", row[key])
        ),
        None,
    )


def _symbols(rows):
    return sorted({symbol for row in rows if (symbol := _symbol(row))})


def _label(row, fallback):
    symbol = _symbol(row)
    name = row.get("name")
    return (
        " ".join(dict.fromkeys(part for part in (symbol, name) if isinstance(part, str) and part)) or fallback
    )


def _number(value):
    if type(value) is int:
        return str(value)
    if type(value) is float and math.isfinite(value):
        return format(Decimal(str(value)), "f")
    return None


def _metrics(row, fields):
    return [
        f"{label} {number} {unit}".rstrip()
        for key, (label, unit) in fields.items()
        if (number := _number(row.get(key))) is not None
    ]


def _day(value):
    try:
        if isinstance(value, str) and re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(?:$|[ T])", value):
            return date.fromisoformat((source_timestamp(value) or value)[:10]).isoformat()
        if type(value) in (int, float) and value > 0:
            return datetime.fromtimestamp(value, MARKET_TZ).date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _data_day(row):
    for key in _DATE_FIELDS:
        if key == "timestamp" and row.get("timestamp_kind") == "retrieved":
            continue
        if (day := _day(row.get(key))) is not None:
            return day
    return None


def _source(row, fallback):
    metadata = row.get("source")
    source = _mapping(metadata)
    name = source.get("name", metadata)
    if not isinstance(name, str) or not name or name == "unknown":
        name = None
    provider = _SOURCES.get((name or "").casefold()) or _SOURCES.get(str(row.get("exchange")).lower())
    for candidate in (row.get("source_url"), row.get("original_source_url"), source.get("url")):
        if isinstance(candidate, str) and candidate.startswith("https://") and public_source_url(candidate):
            return name or (provider or fallback)[0], candidate
    if provider is not None:
        return provider
    if name is not None:
        return f"{name[:150]}（链接为公开行情入口）", fallback[1]
    return fallback


@dataclass(frozen=True)
class _Page:
    section: str
    label: str
    row: dict
    lines: list[str]


def _page(section, label, row, lines):
    if _available(row) and lines:
        return _Page(section, _label(row, label), row, lines)
    return None


def _metric_page(section, label, row, fields):
    return _page(section, label, row, _metrics(row, fields))


def _document(title, prefix, pages, fallback, *, identity=()):
    pages = [page for page in pages if page is not None]
    if not pages:
        return None
    symbols = _symbols(page.row for page in pages)
    keys = tuple(identity) or tuple(symbols)
    if len(keys) == 1 and not identity and len(keys[0]) <= 12:
        symbol = keys[0]
    elif keys:
        digest = hashlib.sha1(",".join(keys).encode()).hexdigest()[:8].upper()
        symbol = f"{prefix[:4]}{digest}"
    else:
        symbol = prefix
    dates = [_data_day(page.row) for page in pages]
    data_period = max((day for day in dates if day), default=None) or build_research_context()["date"]
    contents, sections = [], []
    for index, (page, day) in enumerate(zip(pages, dates, strict=True), start=1):
        source_name, url = _source(page.row, fallback)
        date_label = f"数据日期 {day}" if day else f"快照日期 {data_period}，观测日期未单列"
        age = "｜过期缓存" if page.row.get("stale") or page.row.get("status") == "stale" else ""
        header = f"{title}｜{page.label}｜{date_label}｜来源 {source_name}{age}"
        contents.append({"page": index, "text": "\n".join([header, *page.lines])})
        sections.append(
            {
                "page": index,
                "section": page.section,
                "label": page.label,
                "source": source_name,
                "url": url,
                "data_period": day,
                "symbol": _symbol(page.row),
                "name": page.row.get("name"),
            }
        )
    first = sections[0]
    return {
        "symbol": symbol,
        "name": pages[0].row.get("name") if symbol in symbols and len(symbols) == 1 else None,
        "title": f"{title} {symbol} {data_period}",
        "data_period": data_period,
        "url": first["url"],
        "source": {"name": first["source"], "url": first["url"], "kind": "market_data"},
        "pages": contents,
        "sections": sections,
    }


def _stock_observations(observation, arguments):
    items = _rows(_mapping(observation).get("items"))
    pages = []
    for row in items:
        lines = _metrics(row, _OBSERVATION_FIELDS)
        if lines and (kline_day := _day(row.get("kline_data_as_of"))):
            lines.append(f"历史K线观测日 {kline_day}")
        pages.append(_page("quote", "个股", row, lines))
    codes = _symbols(items)
    return _document("A股及ETF量价观察", "OBS", pages, _TENCENT, identity=codes if len(codes) > 1 else ())


def _sasac_dividend_screen(observation, arguments):
    pages = []
    for row in _rows(observation.get("items")):
        lines = []
        for key, label in (
            ("ownership_label", "所有权分类"),
            ("actual_controller", "实际控制人"),
            ("top_holder_name", "第一大股东"),
            ("dividend_window", "分红统计窗口"),
        ):
            if isinstance(value := row.get(key), str) and value.strip():
                lines.append(f"{label} {' '.join(value.split())[:500]}")
        basis = row.get("classification_basis")
        if basis == "actual_controller":
            lines.append("分类依据 实际控制人披露")
        elif basis == "controlling_shareholder":
            lines.append("分类依据 主要股东披露")
        lines.extend(_metrics(row, _SASAC_DIVIDEND_FIELDS))
        for key, label in (
            ("report_date", "股东报告期"),
            ("quote_data_as_of", "行情日期"),
            ("dividend_ex_date", "最近除息日"),
        ):
            if day := _day(row.get(key)):
                lines.append(f"{label} {day}")
        for key, label in (("dividend_source_url", "分红来源"), ("quote_source_url", "行情来源")):
            if url := public_source_url(row.get(key)):
                lines.append(f"{label} {url}")
        dated_row = {**row, "data_as_of": row.get("data_as_of") or observation.get("data_as_of")}
        pages.append(_page("ownership_dividend", "国资高股息标的", dated_row, lines))
    return _document("国资控股高股息筛选", "SOE", pages, _F10_SHAREHOLDERS)


def _quote_time(row):
    stamp = row.get("data_as_of") or row.get("data_timestamp") or row.get("timestamp")
    if isinstance(stamp, str):
        return source_timestamp(stamp) or stamp[:60]
    if type(stamp) in (int, float) and _day(stamp) is not None:
        return datetime.fromtimestamp(stamp, MARKET_TZ).isoformat(timespec="seconds")
    return None


def _quote(observation, arguments):
    row = _mapping(observation.get("value"))
    if _number(row.get("price")) is None or row["price"] <= 0:
        return None
    row = {**row, "stale": observation.get("stale") or row.get("stale")}
    if row.get("source") == "tencent":
        # The adapter substitutes zeros when these quote payload fields are absent.
        for key in ("prev_close", "volume", "turnover"):
            if row.get(key) == 0:
                row.pop(key)
        if not row.get("prev_close"):
            row.pop("change", None)
            row.pop("change_pct", None)
    lines = _metrics(row, _PRICE_FIELDS)
    if observed := _quote_time(row):
        qualifier = "检索时间" if row.get("timestamp_kind") == "retrieved" else "观察时间"
        lines.append(f"{qualifier} {observed}")
    page = _page("quote", "个股", row, lines)
    return _document("行情报价", "QUOTE", [page], _TENCENT)


def _fundamentals(observation, arguments):
    row = _mapping(observation.get("value"))
    row = {**row, "stale": observation.get("stale") or row.get("stale")}
    page = _metric_page("valuation", "基本面估值", row, _VALUATION_FIELDS)
    return _document("行情基本面估值", "FUND", [page], _TENCENT)


def _kline_page(row):
    provenance = _mapping(row.get("provenance"))
    bars = _rows(row.get("bars"))
    fields = {key: _PRICE_FIELDS[key] for key in ("open", "high", "low", "close", "volume", "turnover")}
    if row.get("series_type") == "continuous":
        fields["volume"] = ("成交量", "手")
        for key in ("open", "high", "low", "close"):
            fields[key] = (fields[key][0], "")
    recent = []
    for bar in bars[-20:]:
        numbers = _metrics(bar, fields)
        if numbers:
            recent.append(f"{_data_day(bar) or '日期未单列'}｜" + "；".join(numbers))
    if not recent:
        return None
    period = row.get("period") or "周期未单列"
    adjustment = row.get("effective_adjustment") or row.get("adjustment") or "复权口径未单列"
    lines = [f"K线周期 {period}｜复权 {adjustment}｜返回 {len(bars)} 根", *recent]
    return _page("kline", "K线", {**bars[-1], **provenance, **row}, lines)


def _kline(observation, arguments):
    identity = ()
    if arguments.get("period", "1d") != "1d":
        identity = (str(arguments.get("ticker") or _symbol(observation)), arguments["period"])
    return _document("行情K线", "KL", [_kline_page(observation)], _UNKNOWN_KLINE, identity=identity)


def _batch_kline(observation, arguments):
    rows = _rows(observation.get("items"))
    pages = [_kline_page(row) for row in rows]
    identity = (*_symbols(rows), arguments.get("period", "daily"), arguments.get("adjustment", "none"))
    return _document("A股批量K线", "KLB", pages, _UNKNOWN_KLINE, identity=identity)


def _valuation(observation, arguments):
    rows = _rows(observation.get("items"))
    pages = []
    for row in rows:
        metrics = {**row, **_mapping(row.get("metrics"))}
        pages.append(_metric_page("valuation", "五年估值分位", metrics, _VALUATION_FIELDS))
    return _document("股票及ETF估值分位", "VAL", pages, _EASTMONEY)


def _etf_flows(observation, arguments):
    rows = _rows(observation.get("items"))
    pages = [_metric_page("etf_flow", "ETF份额", row, _FLOW_FIELDS) for row in rows]
    identity = tuple(str(arguments.get(key) or "") for key in ("start_date", "end_date", "limit"))
    return _document(
        "ETF份额净申赎", "ETF", pages, _SSE, identity=(*_symbols(rows), *identity) if any(identity) else ()
    )


def _breadth(observation, arguments):
    if all(_number(observation.get(key)) is None for key in ("sentiment_score", "advancers")):
        return None
    pages = [_metric_page("breadth", "市场广度", observation, _BREADTH_FIELDS)]
    for section, label in (("leading_sectors", "领先行业"), ("lagging_sectors", "落后行业")):
        pages.extend(
            _metric_page(section, label, row, {"change_pct": ("涨跌幅", "%")})
            for row in _rows(observation.get(section))
        )
    return _document("A股市场广度与情绪", "BREADTH", pages, _EASTMONEY)


def _margin(observation, arguments):
    market = _mapping(observation.get("market_margin"))
    pages = [_metric_page("market_margin", "沪深融资", market, _MARGIN_FIELDS)]
    rows = [*_rows(observation.get("items")), *_rows(observation.get("symbol_margin"))]
    pages.extend(_metric_page("symbol_margin", "标的融资", row, _MARGIN_FIELDS) for row in rows)
    pages.extend(
        _metric_page("etf_flow", "ETF份额", row, _FLOW_FIELDS) for row in _rows(observation.get("etf_flows"))
    )
    codes = _symbols(rows)
    identity = (*codes, str(arguments["days"])) if "days" in arguments else codes
    return _document("融资与资金流", "MARGIN", pages, _EASTMONEY, identity=identity)


def _terms(observation, arguments):
    pages = []
    for row in _rows(observation.get("items")):
        if not _available(row):
            continue
        unit = row.get("quote_unit") or ""
        lines = _metrics(
            row,
            {
                "spread_pct": ("期限价差", "%"),
                "annualized_roll_yield_pct": ("年化展期收益", "%"),
                "dominant_open_interest_lots": ("主力持仓量", "手"),
                "dominant_open_interest_tonnage": ("主力持仓量", "吨"),
                "receipt_to_dominant_oi_ratio": ("仓单与主力持仓比", ""),
            },
        )
        for key, label in (
            ("near_contract", "近月"),
            ("dominant_contract", "主力"),
            ("deferred_contract", "远月"),
        ):
            contract = _mapping(row.get(key))
            fields = {
                "price": ("合约价", unit),
                "settlement": ("结算价", unit),
                "open_interest": ("持仓", "手"),
            }
            numbers = _metrics(contract, fields)
            if numbers:
                lines.append(f"{label} {contract.get('contract') or ''}｜" + "；".join(numbers))
        receipts = _mapping(row.get("warehouse_receipts"))
        if _available(receipts):
            lines.extend(_metrics(receipts, {"quantity": ("仓单", receipts.get("unit") or "")}))
        pages.append(_page("term_structure", "期限结构", row, lines))
    return _document("期货期限结构与仓单", "TERM", pages, _SINA)


def _dragon_tiger(observation, arguments):
    if observation.get("ok") is False:
        return None
    scope = arguments.get("scope") or observation.get("scope") or "ashare"
    futures = scope == "futures"
    if scope == "stock_seats":
        lines = []
        for key, label in (("buy_seats", "买入席位"), ("sell_seats", "卖出席位")):
            for seat in _rows(observation.get(key)):
                fields = {"buy": ("买入", "元"), "sell": ("卖出", "元"), "net": ("净额", "元")}
                if numbers := _metrics(seat, fields):
                    name = seat.get("seat_name") or seat.get("name") or seat.get("member") or ""
                    lines.append(f"{label} {name}｜" + "；".join(numbers))
        pages = [_page("stock_seats", "龙虎榜席位", observation, lines)]
    else:
        rows = _rows(observation.get("top_items") if "top_items" in observation else observation.get("items"))
        fields = (
            {
                key: (key, "手")
                for key in ("long_sum", "short_sum", "long_chg", "short_chg", "net_pos", "net_chg")
            }
            if futures
            else {
                **_PRICE_FIELDS,
                "deal_amt": ("龙虎榜成交", "元"),
                "buy_amt": ("买入额", "元"),
                "sell_amt": ("卖出额", "元"),
                "net_amt": ("龙虎榜净额", "元"),
                "inst_net_amt": ("机构净额", "元"),
                "free_cap_cny": ("流通市值", "元"),
            }
        )
        pages = [_metric_page("ranking", "龙虎榜", {**observation, **row}, fields) for row in rows]
        summary = _mapping(observation.get("summary"))
        count = summary.get("total_stocks")
        if not futures and (any(pages) or (_number(count) is not None and count > 0)):
            pages.insert(
                0,
                _metric_page(
                    "summary",
                    "龙虎榜汇总",
                    {**observation, **summary},
                    {
                        "total_stocks": ("上榜股票", "只"),
                        "total_deal_cny": ("龙虎榜总成交额", "元"),
                        "total_net_cny": ("龙虎榜净额", "元"),
                        "inst_net_cny": ("机构净额", "元"),
                    },
                ),
            )
    fallback = _FUTURES_LHB if futures else _LHB
    if scope == "stock_seats":
        return _document("交易所龙虎榜", "SEAT", pages, fallback)
    return _document("交易所龙虎榜", "LHB", pages, fallback, identity=(scope,))


def _futures_intelligence(observation, arguments):
    market = _mapping(observation.get("market"))
    unit = market.get("quote_unit") or observation.get("quote_unit") or ""
    fields = {
        **{key: (_PRICE_FIELDS[key][0], unit) for key in ("open", "high", "low", "close")},
        "prev_settle": ("前结算价", unit),
        "change_pct": ("涨跌幅", "%"),
        "volume": ("成交量", "手"),
        "open_interest": ("持仓量", "手"),
    }
    row = {**observation, **market}
    page = _metric_page("market", "期货行情", row, fields)
    return _document("期货研究行情", "FUT", [page], _SINA)


def _thermometer(observation, arguments):
    breadth = _mapping(observation.get("breadth_summary"))
    pages = [_metric_page("breadth", "市场广度", breadth, _BREADTH_FIELDS)]
    indexes = _rows(observation.get("indexes"))
    pages.extend(_metric_page("index", "指数行情", row, _INDEX_FIELDS) for row in indexes)
    summary = {
        "data_as_of": breadth.get("data_as_of") or max(filter(None, map(_data_day, indexes)), default=None),
        **{
            key: observation.get(key)
            for key in ("turnover_yi", "up_count", "down_count", "vol_vs_mavol5_ratio")
        },
    }
    fields = {
        "turnover_yi": ("两市成交额", "亿元"),
        "up_count": ("上涨", "家"),
        "down_count": ("下跌", "家"),
        "vol_vs_mavol5_ratio": ("上证量比", "倍"),
    }
    pages.append(_metric_page("thermometer", "市场水温", summary, fields))
    for row in _rows(observation.get("futures_wind_vane")):
        basis = _mapping(row.get("basis_preview"))
        unit = basis.get("quote_unit") or basis.get("unit") or ""
        fields = {"price": ("连续行情", unit), "change_pct": ("涨跌幅", "%"), "pct_5y": ("五年分位", "%")}
        pages.append(_metric_page("futures", "期货风向标", row, fields))
    return _document("市场水温观测", "TEMP", pages, _TENCENT, identity=("market",))


def _etf_pool(observation, arguments):
    rows = _rows(observation.get("items")) if isinstance(observation, dict) else _rows(observation)
    pages = []
    for row in rows:
        pages.append(_metric_page("etf_quote", "ETF行情", row, _OBSERVATION_FIELDS))
        flow = _mapping(row.get("share_flow"))
        pages.append(_metric_page("etf_flow", "ETF份额", {**flow, "symbol": _symbol(row)}, _FLOW_FIELDS))
    return _document("场内ETF机会池", "POOL", pages, _TENCENT)


def _scan_matches(observation, arguments):
    job = _mapping(observation.get("job"))
    rows = _rows(
        job.get("matches") if job else observation.get("results") or observation.get("results_preview")
    )
    pages = []
    includes_quotes = False
    for row in rows[:30]:
        if not _data_day(row) or _number(row.get("price")) is None or row["price"] <= 0:
            continue
        if row.get("fundamental_only") is True:
            source_url = public_source_url(row.get("source_url"))
            if not source_url or not source_url.startswith("https://"):
                continue
            includes_quotes = True
            quote = {**row, "source": row.get("source") or "公开行情"}
            pages.append(_metric_page("scan_quote", "命中标的", quote, {"price": _PRICE_FIELDS["price"]}))
        else:
            pages.append(_metric_page("scan_match", "命中标的", row, {"price": ("最近一根 K 线末值", "元")}))
    # Subsequent status reads may add matches to a running job's earlier preview.
    job_id = str(job.get("id") or observation.get("job_id") or "")
    return _document(
        "选股扫描价格观测" if includes_quotes else "选股扫描 K 线观测",
        "SCAN",
        pages,
        _UNKNOWN_KLINE,
        identity=(job_id, *(page.label for page in pages if page is not None)),
    )


def _workbench_action(observation, arguments):
    renderer = _WORKBENCH_SNAPSHOT_RENDERERS.get(arguments.get("action_id"))
    return renderer(observation, arguments.get("params") or {}) if renderer else None


_WORKBENCH_SNAPSHOT_RENDERERS = {"screener.scan": _scan_matches}


PLATFORM_SNAPSHOT_RENDERERS = {
    "ashare_observations": _stock_observations,
    "ashare_sasac_dividend_screen": _sasac_dividend_screen,
    "market_quote": _quote,
    "market_fundamentals": _fundamentals,
    "market_kline": _kline,
    "ashare_kline_batch": _batch_kline,
    "equity_valuation_percentiles": _valuation,
    "etf_share_flows": _etf_flows,
    "market_breadth_sentiment": _breadth,
    "margin_and_capital_flows": _margin,
    "futures_term_structure": _terms,
    "dragon_tiger_summary": _dragon_tiger,
    "futures_intelligence": _futures_intelligence,
    "market_thermometer": _thermometer,
    "etf_opportunity_pool": _etf_pool,
    "scan_status": _scan_matches,
    "workbench_action": _workbench_action,
}


def ingest_platform_snapshot(username, run_id, call, observation):
    from ..research.ledger import ingest_market_snapshot

    name = call["name"]
    arguments = call["input"]
    document = PLATFORM_SNAPSHOT_RENDERERS[name](observation, arguments)
    if document is None:
        return None
    return ingest_market_snapshot(username, run_id, call, document, access_method=name, request=arguments)
