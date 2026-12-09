"""Fixed public source discovery; query results are leads, never verified facts.

The providers' own disclosure and rolling-news clients are the protocol
references. Only fixed anonymous, read-only HTTPS indexes are queried. No paid
search, credential, JavaScript execution, crawling loop or provider fallback.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, date, datetime, timedelta
from html import unescape
from urllib.parse import urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

from ..source_urls import public_source_url, redact_source_text
from .sources import fetch_public_index

SHANGHAI = ZoneInfo("Asia/Shanghai")
SSE = "https://query.sse.com.cn/security/stock/queryCompanyBulletinNew.do"
SZSE = "https://www.szse.cn/api/disc/announcement/annList"
SINA = "https://feed.mix.sina.com.cn/api/roll/get"
CLS = "https://www.cls.cn/api/cache?name=telegraph"
PROVIDERS = ("sse", "szse", "sina", "cls")
DEFAULT_PROVIDERS = ("sse", "sina")
_STOCK_CODE_PATTERN = r"(?:[Ss][Hh]|[Ss][Zz]|[Bb][Jj])?([0-9]{6})(?:\.(?:[Ss][Hh]|[Ss][Zz]|[Bb][Jj]))?"
_DATE_DESCRIPTION = (
    "YYYY-MM-DD（不晚于今日且 start_date <= end_date）。"
    "未传 stock_code 时时间跨度不超过 30 天；传 stock_code 时不超过 1095 天。"
)
SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "minLength": 0,
            "maxLength": 80,
            "description": (
                "公开检索短关键词（1-80字符）。"
                "未传 stock_code，或 providers 含 sina/cls，或证券代码为北交所(4/8/92开头)时必填非空关键词。"
            ),
        },
        "providers": {
            "type": "array",
            "items": {"type": "string", "enum": list(PROVIDERS)},
            "minItems": 1,
            "maxItems": 2,
            "uniqueItems": True,
            "description": (
                "可选来源列表（最多2个不重复项：sse、szse、sina、cls）。"
                "查新闻(sina/cls)须同时提供非空 query；仅传沪深 stock_code 不传 query 时请留空自动匹配交易所公告源。"
            ),
        },
        "stock_code": {
            "type": "string",
            "pattern": rf"^{_STOCK_CODE_PATTERN}$",
            "description": "可选6位证券代码字符串（如 '600519'、'002195'，兼容 '002195.SZ'/'SZ002195' 自动归一化）。",
        },
        "start_date": {"type": "string", "format": "date", "description": _DATE_DESCRIPTION},
        "end_date": {"type": "string", "format": "date", "description": _DATE_DESCRIPTION},
        "page": {"type": "integer", "minimum": 1, "maximum": 5, "default": 1},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 12},
    },
    "anyOf": [
        {"required": ["stock_code"]},
        {"required": ["query"], "properties": {"query": {"minLength": 1}}},
    ],
    "additionalProperties": False,
}


class DiscoveryArgumentError(ValueError):
    def __init__(self, message: str, *, loc: str, error_type: str):
        super().__init__(message)
        self.loc = loc
        self.error_type = error_type


def validate(arguments, *, now=None):
    if not isinstance(arguments, dict) or not set(arguments) <= set(SCHEMA["properties"]):
        raise DiscoveryArgumentError(
            "invalid discovery arguments",
            loc="arguments",
            error_type="extra_forbidden" if isinstance(arguments, dict) else "dict_type",
        )
    cleaned = {key: value for key, value in arguments.items() if value is not None}
    query = cleaned.get("query", "")
    if (
        type(query) is not str
        or len(query) > 80
        or any(ord(c) < 32 for c in query)
        or redact_source_text(query) != query
        or re.search(r"(?i)\b(?:api[_-]?key|password|token|secret)\s*[:=]", query)
    ):
        raise DiscoveryArgumentError("invalid discovery query", loc="query", error_type="value_error")
    query = query.strip()
    code = cleaned.get("stock_code")
    if code is not None:
        if type(code) is not str:
            raise DiscoveryArgumentError("invalid stock code", loc="stock_code", error_type="string_type")
        code = code.strip() or None
        if code is not None:
            match = re.fullmatch(_STOCK_CODE_PATTERN, code)
            if match is None:
                raise DiscoveryArgumentError(
                    "invalid stock code", loc="stock_code", error_type="string_pattern"
                )
            code = match.group(1)
    if not query and not code:
        raise DiscoveryArgumentError(
            "missing discovery query", loc="query", error_type="missing_query_or_stock_code"
        )
    if "providers" in cleaned:
        providers = cleaned["providers"]
    elif code:
        if code.startswith(("0", "1", "2", "3")):
            providers = ["szse"]
        elif code.startswith(("5", "6", "9")) and not code.startswith("92"):
            providers = ["sse"]
        elif code.startswith(("4", "8", "92")):
            if not query:
                raise DiscoveryArgumentError(
                    "no default disclosure source for this security code",
                    loc="stock_code",
                    error_type="bse_requires_query",
                )
            providers = ["sina"]
        else:
            raise DiscoveryArgumentError(
                "no default disclosure source for this security code",
                loc="stock_code",
                error_type="unsupported_stock_code",
            )
        if query and "sina" not in providers:
            providers.append("sina")
    else:
        providers = list(DEFAULT_PROVIDERS)
    if (
        type(providers) is not list
        or not 1 <= len(providers) <= 2
        or any(type(p) is not str or p not in PROVIDERS for p in providers)
        or len(set(providers)) != len(providers)
    ):
        raise DiscoveryArgumentError("invalid discovery providers", loc="providers", error_type="value_error")
    if not query and any(p in {"sina", "cls"} for p in providers):
        raise DiscoveryArgumentError(
            "news discovery requires a public keyword", loc="query", error_type="news_requires_query"
        )
    page, limit = cleaned.get("page", 1), cleaned.get("limit", 12)
    if type(page) is not int or not 1 <= page <= 5:
        raise DiscoveryArgumentError("invalid discovery bounds", loc="page", error_type="int_range")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise DiscoveryArgumentError("invalid discovery bounds", loc="limit", error_type="int_range")
    now = now or datetime.now(SHANGHAI)
    today = now.astimezone(SHANGHAI).date()
    dates = []
    for key, default in [("start_date", today - timedelta(days=30)), ("end_date", today)]:
        value = cleaned.get(key, default.isoformat())
        if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise DiscoveryArgumentError("invalid discovery date", loc=key, error_type="date_format")
        try:
            dates.append(date.fromisoformat(value))
        except ValueError:
            raise DiscoveryArgumentError(
                "invalid discovery date", loc=key, error_type="date_format"
            ) from None
    start, end = dates
    days = (end - start).days
    if start > end or end > today or days > (1095 if code else 30):
        raise DiscoveryArgumentError(
            "invalid discovery date range",
            loc="start_date",
            error_type="date_range_exceeds_30d_without_stock_code"
            if days > 30 and not code
            else "date_range_invalid",
        )
    return {
        "query": query,
        "providers": providers,
        "stock_code": code,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "page": page,
        "limit": limit,
    }


def _clean(value, limit=500):
    if type(value) is not str or len(value) > 12000:
        return ""
    value = unescape(re.sub(r"<[^>]*>", " ", value))
    value = re.sub(r"\s+", " ", value).strip()
    return redact_source_text(value)[:limit]


def _article(url, provider):
    if type(url) is not str:
        return None
    if provider in {"sse", "szse"}:
        url = urljoin("https://www.sse.com.cn/" if provider == "sse" else "https://disc.static.szse.cn/", url)
    if not public_source_url(url):
        return None
    try:
        parsed = urlsplit(url)
        allowed = {"sse": "sse.com.cn", "szse": "szse.cn", "sina": "finance.sina.com.cn", "cls": "cls.cn"}[
            provider
        ]
        if (
            len(url) > 2048
            or parsed.scheme != "https"
            or parsed.port not in (None, 443)
            or not (parsed.hostname == allowed or parsed.hostname.endswith("." + allowed))
        ):
            return None
    except (ValueError, AttributeError):
        return None
    return url


def index_url(provider, args):
    if provider == "szse":
        return SZSE
    if provider == "cls":
        # The public web client uses one cached latest page. No historical
        # pagination or full-text query is inferred from this endpoint.
        return CLS
    if provider == "sse":
        fields = {
            "isPagination": "true",
            "pageHelp.pageSize": 25,
            "pageHelp.cacheSize": 1,
            "pageHelp.pageNo": args["page"],
            "START_DATE": args["start_date"],
            "END_DATE": args["end_date"],
            "SECURITY_CODE": args["stock_code"] or "",
            "TITLE": args["query"],
            "BULLETIN_TYPE": "",
            "stockType": "",
        }
        return SSE + "?" + urlencode(fields)
    # The current rolling feed does not reliably filter by keyword. Never claim
    # that its latest page is a full-text or full-period news search.
    lower = int(
        datetime.combine(date.fromisoformat(args["start_date"]), datetime.min.time(), SHANGHAI).timestamp()
    )
    upper = (
        int(
            datetime.combine(
                date.fromisoformat(args["end_date"]) + timedelta(days=1), datetime.min.time(), SHANGHAI
            ).timestamp()
        )
        - 1
    )
    return (
        SINA
        + "?"
        + urlencode(
            {
                "pageid": 384,
                "lid": 2519,
                "num": 50,
                "page": args["page"],
                "etime": lower,
                "stime": upper,
                "ctime": upper,
            }
        )
    )


def disclosure_query(args):
    return {
        "seDate": [args["start_date"], args["end_date"]],
        "channelCode": ["listedNotice_disc"],
        "pageSize": 25,
        "pageNum": args["page"],
        "stock": [args["stock_code"]] if args["stock_code"] else [],
        "searchKey": [args["query"]] if args["query"] else [],
    }


def _rows(payload, provider, page):
    if type(payload) is not dict:
        raise ValueError("invalid source index")
    if provider == "sse":
        groups, pagination = payload.get("result"), payload.get("pageHelp")
        if type(groups) is not list or len(groups) > 1000 or type(pagination) is not dict:
            raise ValueError("invalid disclosure index")
        if type(pagination.get("pageNo")) is not int or pagination["pageNo"] != page:
            raise ValueError("mismatched disclosure page")
        rows = []
        for group in groups:
            if type(group) is dict:
                rows.append(group)
            elif type(group) is list and len(group) <= 500 and all(type(r) is dict for r in group):
                rows.extend(group)
            else:
                raise ValueError("invalid disclosure group")
        count = pagination.get("pageCount")
        more = page < count if type(count) is int and count >= 0 else None
    elif provider == "szse":
        rows, total = payload.get("data"), payload.get("announceCount")
        if (
            type(total) is not int
            or not 0 <= total <= 100000000
            or type(rows) is not list
            or len(rows) > min(25, total)
            or any(type(r) is not dict for r in rows)
        ):
            raise ValueError("invalid Shenzhen disclosure index")
        more = page * 25 < total
    elif provider == "cls":
        data = payload.get("data")
        if type(payload.get("errno")) is not int or payload["errno"] != 0 or type(data) is not dict:
            raise ValueError("telegraph index refused")
        rows = data.get("roll_data")
        if type(rows) is not list or len(rows) > 1000 or any(type(r) is not dict for r in rows):
            raise ValueError("invalid telegraph index")
        more = None
    else:
        result = payload.get("result")
        if (
            type(result) is not dict
            or type(result.get("status")) is not dict
            or type(result["status"].get("code")) is not int
            or result["status"]["code"] != 0
        ):
            raise ValueError("news index refused")
        rows = result.get("data")
        if type(rows) is not list or len(rows) > 1000 or any(type(r) is not dict for r in rows):
            raise ValueError("invalid news index")
        total, end = result.get("total"), result.get("end")
        more = end < total if type(total) is int and type(end) is int and 0 <= end <= total else None
    if len(rows) > 2000:
        raise ValueError("index row limit")
    return rows, more


def parse_index(payload, provider, args, *, now):
    rows, more = _rows(payload, provider, args["page"])
    items, seen, rejected = [], set(), 0
    available_dates = []
    for row in rows:
        try:
            related_codes = None
            if provider == "sse":
                title = _clean(row.get("TITLE"))
                code, company = row.get("SECURITY_CODE"), _clean(row.get("SECURITY_NAME"), 100)
                if type(code) is not str or not re.fullmatch(r"[0-9]{6}", code):
                    raise ValueError("invalid security code")
                stamp = row.get("SSEDATE")
                if type(stamp) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", stamp):
                    raise ValueError("invalid disclosure date")
                publication = date.fromisoformat(stamp).isoformat()
                day, precision = publication, "day"
                url = _article(row.get("URL"), provider)
                snippet = f"{code} {company} · {title}"[:400]
                if args["stock_code"] and args["stock_code"] != code:
                    continue
            elif provider == "szse":
                codes, names = row.get("secCode"), row.get("secName")
                if (
                    type(codes) is not list
                    or not 1 <= len(codes) <= 8
                    or any(type(c) is not str or not re.fullmatch(r"[0-9]{6}", c) for c in codes)
                    or len(set(codes)) != len(codes)
                    or type(names) is not list
                    or len(names) != len(codes)
                    or any(not _clean(name, 100) for name in names)
                ):
                    raise ValueError("invalid Shenzhen security list")
                if args["stock_code"] and args["stock_code"] not in codes:
                    continue
                related_codes = codes
                code = args["stock_code"] or codes[0]
                company = " ".join(_clean(name, 100) for name in names)
                title = _clean(row.get("title"))
                stamp = row.get("publishTime")
                if type(stamp) is not str or not re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", stamp
                ):
                    raise ValueError("invalid Shenzhen disclosure time")
                instant = datetime.fromisoformat(stamp).replace(tzinfo=SHANGHAI)
                if not 1990 <= instant.year <= now.year or instant > now:
                    raise ValueError("future disclosure")
                publication, precision = instant.isoformat(timespec="seconds"), "second"
                day = instant.date().isoformat()
                url = _article(row.get("attachPath"), provider)
                snippet = f"{' / '.join(codes)} {company} · {title}"[:400]
            else:
                title = _clean(row.get("title"))
                if provider == "cls":
                    title = title or _clean(row.get("brief") or row.get("content"), 100)
                stamp = row.get("ctime")
                if type(stamp) not in (str, int) or not re.fullmatch(r"[0-9]{1,12}", str(stamp)):
                    raise ValueError("invalid news date")
                instant = datetime.fromtimestamp(int(stamp), UTC).astimezone(SHANGHAI)
                if not 1990 <= instant.year <= now.year or instant > now:
                    raise ValueError("future news")
                publication, precision = instant.isoformat(timespec="seconds"), "second"
                day = instant.date().isoformat()
                if provider == "cls":
                    entry_id = row.get("id")
                    if type(entry_id) is not int or not 1 <= entry_id <= 2**53 - 1:
                        raise ValueError("invalid telegraph id")
                    # Canonical route used by the provider's own renderer;
                    # ignore arbitrary associated links in an index row.
                    url = _article(f"https://www.cls.cn/detail/{entry_id}", provider)
                else:
                    url = _article(row.get("url"), provider)
                company, code = "", None
                snippet = (
                    _clean(row.get("brief") or row.get("content"), 280)
                    if provider == "cls"
                    else _clean(row.get("summary") or row.get("intro"), 280)
                ) or title
            if not title or not url:
                raise ValueError("invalid source entry")
            available_dates.append(day)
            if not args["start_date"] <= day <= args["end_date"]:
                continue
            terms = args["query"].casefold().split()
            searchable = " ".join([title, company, code or "", snippet]).casefold()
            if not all(term in searchable for term in terms) or url in seen:
                continue
            seen.add(url)
            items.append(
                {
                    "url": url,
                    "title": title,
                    "snippet": snippet,
                    "provider": provider,
                    "source_class": "official_disclosure"
                    if provider in {"sse", "szse"}
                    else "secondary_news",
                    "published_at": publication,
                    "publication_precision": precision,
                    "published_at_basis": "source_index_metadata",
                    "stock_code": code,
                    "original_obtained": False,
                    "original_verified": False,
                    "content_scope": "search_snippet",
                    **({"stock_codes": related_codes} if related_codes is not None else {}),
                }
            )
        except (ValueError, TypeError, OverflowError, OSError):
            rejected += 1
    return items, {
        "rows_received": len(rows),
        "rejected_entries": rejected,
        "matching_entries": len(items),
        "available_date_start": min(available_dates) if available_dates else None,
        "available_date_end": max(available_dates) if available_dates else None,
        "more_pages_available": more,
        "complete_search": False,
    }


def find(arguments):
    now = datetime.now(SHANGHAI)
    args = validate(arguments, now=now)
    deadline = time.monotonic() + 8
    items, coverage = [], []
    for provider in args["providers"]:
        url = index_url(provider, args)
        record = {
            "provider": provider,
            "index_url": url,
            "requested_start": args["start_date"],
            "requested_end": args["end_date"],
            "page": args["page"],
            "complete_search": False,
            "query_mode": "provider_title_query"
            if provider in {"sse", "szse"}
            else "recent_index_local_filter",
        }
        if provider == "cls" and args["page"] != 1:
            coverage.append({**record, "status": "unsupported_page"})
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            coverage.append({**record, "status": "timeout"})
            continue
        options = {"disclosure_query": disclosure_query(args)} if provider == "szse" else {}
        result = fetch_public_index(
            url,
            timeout_seconds=min(4, remaining),
            referer="https://www.sse.com.cn/" if provider == "sse" else None,
            **options,
        )
        if result.get("status") != "ok":
            coverage.append({**record, "status": result.get("status", "unavailable")})
            continue
        try:
            host = urlsplit(result["url"]).hostname or ""
            family = {"sse": "sse.com.cn", "szse": "szse.cn", "sina": "sina.com.cn", "cls": "cls.cn"}[
                provider
            ]
            if host != family and not host.endswith("." + family):
                raise ValueError("index origin mismatch")
            found, details = parse_index(result["data"], provider, args, now=now)
            if details["rows_received"] and details["rejected_entries"] == details["rows_received"]:
                raise ValueError("no valid index entries")
        except (ValueError, TypeError, KeyError, OverflowError):
            coverage.append({**record, "status": "invalid_index"})
            continue
        receipt = {
            "index_url": result["url"],
            "index_body_sha256": result["body_sha256"],
            "retrieved_at": result["retrieved_at"],
        }
        items.extend({**item, **receipt} for item in found)
        coverage.append({**record, **details, **receipt, "status": "collected"})
    items.sort(
        key=lambda v: (v["source_class"] == "official_disclosure", v["published_at"], v["url"]), reverse=True
    )
    unique = list({v["url"]: v for v in reversed(items)}.values())
    unique.sort(
        key=lambda v: (v["source_class"] == "official_disclosure", v["published_at"], v["url"]), reverse=True
    )
    return {
        "status": "ok" if any(c["status"] == "collected" for c in coverage) else "unavailable",
        "query": args["query"],
        "as_of": now.isoformat(timespec="seconds"),
        "items": unique[: args["limit"]],
        "coverage": coverage,
        "result_limit_reached": len(unique) > args["limit"],
        "complete_search": False,
        "automatic_retry": False,
        "notice": "只取得本页公开索引线索；新浪和财联社为有界近期列表内匹配，不是全文或全时段搜索。财联社仅支持首页。日期来自来源索引，不能代替原文落款、数据所属期间或独立事实核验。请用 source_read 读取相关原文，其他来源尚未完成匿名索引适配。",
    }
