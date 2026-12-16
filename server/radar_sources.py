"""Event Radar wire parsers and overseas adaptive backoff isolation."""

from __future__ import annotations

import hashlib
import html
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("stock-app")
SHANGHAI = ZoneInfo("Asia/Shanghai")

OVERSEAS_SOURCES = frozenset({"fed", "cnbc", "sec8k"})
_OVERSEAS_BACKOFF_THRESHOLD = 3
_OVERSEAS_BACKOFF_BASE_SECONDS = 120.0
_OVERSEAS_BACKOFF_MAX_SECONDS = 1800.0

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SEC_WATCH_COMPANY_RE = re.compile(
    r"\b(NVIDIA|MICROSOFT|APPLE|ALPHABET|GOOGLE|META PLATFORMS|AMAZON|BROADCOM|"
    r"ADVANCED MICRO DEVICES|AMD|SUPER MICRO|MICRON|INTEL|TESLA|ORACLE|TAIWAN SEMICONDUCTOR)\b",
    re.IGNORECASE,
)

_backoff_lock = threading.Lock()
_backoff_state: dict[str, dict[str, float | int]] = {}


def reset_overseas_backoff() -> None:
    """Clear in-process overseas source backoff state (for tests and manual recovery)."""
    with _backoff_lock:
        _backoff_state.clear()


def should_skip_overseas_source(name: str, *, now_ts: float | None = None) -> tuple[bool, float]:
    """Return ``(skip, cooldown_until)`` when an overseas source is in adaptive cooldown."""
    if name not in OVERSEAS_SOURCES:
        return False, 0.0
    now = time.time() if now_ts is None else float(now_ts)
    with _backoff_lock:
        state = _backoff_state.get(name)
        if not state:
            return False, 0.0
        until = float(state.get("cooldown_until", 0.0))
        if until > now:
            return True, until
        return False, 0.0


def record_source_poll_outcome(name: str, *, ok: bool, now_ts: float | None = None) -> tuple[int, float]:
    """Update overseas failure streak & exponential cooldown; returns ``(streak, cooldown_until)``."""
    if name not in OVERSEAS_SOURCES:
        return 0, 0.0
    now = time.time() if now_ts is None else float(now_ts)
    with _backoff_lock:
        if ok:
            _backoff_state.pop(name, None)
            return 0, 0.0
        entry = _backoff_state.setdefault(name, {"streak": 0, "cooldown_until": 0.0})
        streak = int(entry.get("streak", 0)) + 1
        cooldown_until = 0.0
        if streak >= _OVERSEAS_BACKOFF_THRESHOLD:
            exp = min(4, streak - _OVERSEAS_BACKOFF_THRESHOLD)
            wait = min(_OVERSEAS_BACKOFF_MAX_SECONDS, _OVERSEAS_BACKOFF_BASE_SECONDS * (2**exp))
            cooldown_until = now + wait
        entry["streak"] = streak
        entry["cooldown_until"] = cooldown_until
        return streak, cooldown_until


def get_source_backoff_snapshot(*, now_ts: float | None = None) -> dict[str, dict[str, float | int | bool]]:
    """Inspect active overseas cooldown windows for diagnostics and tests."""
    now = time.time() if now_ts is None else float(now_ts)
    with _backoff_lock:
        out: dict[str, dict[str, float | int | bool]] = {}
        for name, state in _backoff_state.items():
            until = float(state.get("cooldown_until", 0.0))
            out[name] = {
                "streak": int(state.get("streak", 0)),
                "cooldown_until": until,
                "active": until > now,
                "remaining_seconds": max(0, int(until - now)),
            }
        return out


def _clean_html_text(text: str) -> str:
    if not text:
        return ""
    stripped = _HTML_TAG_RE.sub(" ", html.unescape(text))
    return re.sub(r"\s+", " ", stripped).strip()


def _parse_pubdate(raw_date: str) -> tuple[str, float] | None:
    """Only the wire can supply publication time. A poll is not a publication."""
    s = (raw_date or "").strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        sh = dt.astimezone(SHANGHAI)
        return sh.isoformat(timespec="seconds"), sh.timestamp()
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        sh = dt.astimezone(SHANGHAI)
        return sh.isoformat(timespec="seconds"), sh.timestamp()
    except Exception:
        return None


def _safe_parse_xml(raw_xml: bytes) -> ET.Element | None:
    if not raw_xml or b"<!ENTITY" in raw_xml[:4096].upper():
        return None
    try:
        return ET.fromstring(raw_xml)
    except Exception:
        return None


def _parse_cls_rows(payload: dict) -> list[dict[str, object]]:
    if not isinstance(payload, dict) or payload.get("errno") != 0:
        return []
    rows = (payload.get("data") or {}).get("roll_data")
    if not isinstance(rows, list):
        return []
    out: list[dict[str, object]] = []
    for row in rows[:35]:
        if not isinstance(row, dict):
            continue
        eid = row.get("id")
        ctime = row.get("ctime")
        if type(eid) is not int or type(ctime) not in {int, str}:
            continue
        try:
            ts = int(ctime)
            pub = datetime.fromtimestamp(ts, UTC).astimezone(SHANGHAI).isoformat(timespec="seconds")
        except (ValueError, OverflowError, OSError):
            continue
        title = str(row.get("title") or "").strip()
        body = str(row.get("brief") or row.get("content") or "").strip()
        if not title:
            title = body[:90]
        if not title:
            continue
        out.append(
            {
                "id": f"cls-{eid}",
                "source": "财联社电报",
                "region": "CN",
                "title": title[:220],
                "body": body[:1200],
                "url": f"https://www.cls.cn/detail/{eid}",
                "published_at": pub,
                "created_at": float(ts),
                "cls_level": str(row.get("level") or ""),
            }
        )
    return out


def _parse_sina_rows(payload: dict) -> list[dict[str, object]]:
    result = payload.get("result") if isinstance(payload, dict) else None
    rows = result.get("data") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, object]] = []
    for row in rows[:22]:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        url = str(row.get("url") or "").strip()
        ctime = row.get("ctime")
        if not title or not url.startswith("https://") or type(ctime) not in {int, str}:
            continue
        try:
            ts = int(ctime)
            pub = datetime.fromtimestamp(ts, UTC).astimezone(SHANGHAI).isoformat(timespec="seconds")
        except (ValueError, OverflowError, OSError):
            continue
        body = str(row.get("summary") or row.get("intro") or title).strip()
        doc_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
        out.append(
            {
                "id": f"sina-{doc_hash}",
                "source": "新浪快讯",
                "region": "CN",
                "title": title[:220],
                "body": body[:1200],
                "url": url,
                "published_at": pub,
                "created_at": float(ts),
                "cls_level": "",
            }
        )
    return out


def _parse_eastmoney_rows(payload: dict) -> list[dict[str, object]]:
    data = payload.get("data") if isinstance(payload, dict) else None
    rows = data.get("fastNewsList") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, object]] = []
    for row in rows[:22]:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        title = str(row.get("title") or "").strip()
        summary = str(row.get("summary") or title).strip()
        show_time = str(row.get("showTime") or "").strip()
        if not code or not title:
            continue
        published = _parse_pubdate(show_time.replace(" ", "T") + "+08:00" if " " in show_time else show_time)
        if published is None:
            continue
        pub, ts = published
        out.append(
            {
                "id": f"em-{code[:20]}",
                "source": "东财全球7×24",
                "region": "CN",
                "title": title[:220],
                "body": summary[:1200],
                "url": f"https://finance.eastmoney.com/a/{code}.html" if code.isdigit() else "",
                "published_at": pub,
                "created_at": ts,
                "cls_level": "",
            }
        )
    return out


def _parse_rss_feed(
    raw_xml: bytes, *, source_label: str, prefix: str, limit: int = 15
) -> list[dict[str, object]]:
    root = _safe_parse_xml(raw_xml)
    if root is None:
        return []
    out: list[dict[str, object]] = []
    for item in root.findall(".//item")[:limit]:
        title = _clean_html_text(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        desc = _clean_html_text(item.findtext("description") or title)
        pub_raw = item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date") or ""
        if not title:
            continue
        published = _parse_pubdate(pub_raw)
        if published is None:
            continue
        pub, ts = published
        uid = hashlib.sha256((link or title).encode("utf-8")).hexdigest()[:12]
        out.append(
            {
                "id": f"{prefix}-{uid}",
                "source": source_label,
                "region": "GLOBAL",
                "title": title[:220],
                "body": desc[:1200],
                "url": link if link.startswith("https://") else "",
                "published_at": pub,
                "created_at": ts,
                "cls_level": "A" if prefix == "fed" else "",
            }
        )
    return out


def _parse_sec_8k_atom(raw_xml: bytes, *, limit: int = 20) -> list[dict[str, object]]:
    root = _safe_parse_xml(raw_xml)
    if root is None:
        return []
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out: list[dict[str, object]] = []
    for entry in root.findall("a:entry", ns)[:limit]:
        title = _clean_html_text(entry.findtext("a:title", default="", namespaces=ns))
        if not title or not _SEC_WATCH_COMPANY_RE.search(title):
            continue
        summary = _clean_html_text(entry.findtext("a:summary", default=title, namespaces=ns))
        updated = entry.findtext("a:updated", default="", namespaces=ns)
        link_el = entry.find("a:link", ns)
        href = link_el.attrib.get("href", "").strip() if link_el is not None else ""
        published = _parse_pubdate(updated)
        if published is None:
            continue
        pub, ts = published
        uid = hashlib.sha256((href or title).encode("utf-8")).hexdigest()[:12]
        out.append(
            {
                "id": f"sec8k-{uid}",
                "source": "SEC 8-K 官方披露",
                "region": "GLOBAL",
                "title": title[:220],
                "body": summary[:1200],
                "url": href if href.startswith("https://") else "",
                "published_at": pub,
                "created_at": ts,
                "cls_level": "B",
            }
        )
    return out


def _parse_wire_payload(payload, parser, **kwargs) -> list[dict[str, object]]:
    if payload is None:
        return []
    try:
        return parser(payload, **kwargs)
    except Exception as exc:
        log.warning("Event radar wire parser %s failed: %s", parser.__name__, type(exc).__name__)
        return []
