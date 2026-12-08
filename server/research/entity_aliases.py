"""Deterministic aliases from the local stock directory and futures catalog."""

import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from .. import config
from ..database import sqlite_file_signature
from ..futures import PRODUCTS

_STOCK_CODE = re.compile(r"(?:sh|sz|bj)?([0-9]{6})(?:\.(?:sh|sz|bj))?\Z", re.I)
_LOCATIONS = ("中国", "贵州", "上海", "深圳", "北京", "广东", "江苏", "浙江", "山东", "四川", "重庆")
_SHFE_ALIASES = {
    "CU": "沪铜",
    "AL": "沪铝",
    "ZN": "沪锌",
    "NI": "沪镍",
    "PB": "沪铅",
    "SN": "沪锡",
    "AU": "沪金",
    "AG": "沪银",
}


@lru_cache(maxsize=4)
def _alias_index(path: Path, signature: tuple) -> dict[str, tuple[str, ...]]:
    stocks = {"600519": "贵州茅台"}
    if signature[0]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        rows = payload.get("rows") if isinstance(payload, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                code, name = row.get("code"), row.get("name")
                if type(code) is int:
                    code = f"{code:06d}"
                match = _STOCK_CODE.fullmatch(code) if isinstance(code, str) else None
                if match is not None and isinstance(name, str) and 1 <= len(name.strip()) <= 60:
                    stocks[match[1]] = name.strip()

    groups = defaultdict(set)
    for code, name in stocks.items():
        short = next((name[len(prefix) :] for prefix in _LOCATIONS if name.startswith(prefix)), "")
        group = (code, name, short) if len(short) >= 2 else (code, name)
        for alias in group:
            groups[alias.casefold()].add(group)
    for code, (name, *_rest) in PRODUCTS.items():
        group = (code + "0", code, name)
        if code in _SHFE_ALIASES:
            group += (_SHFE_ALIASES[code],)
        for alias in group:
            groups[alias.casefold()].add(group)
    return {alias: next(iter(matches)) for alias, matches in groups.items() if len(matches) == 1}


def _aliases() -> dict[str, tuple[str, ...]]:
    path = Path(config.DATA_DIR) / "stock_list_cache.json"
    return _alias_index(path, sqlite_file_signature(path))


def expand_query_terms(query: str, *, max_terms: int = 6) -> list[str]:
    """Keep the literal query, then add bounded, unambiguous entity aliases."""
    query = query.strip()
    limit = min(max_terms, 6)
    if not query or limit < 1:
        return []
    normalized = query.casefold()
    codes = set()
    for token in re.findall(r"[a-z0-9]+(?:\.[a-z]+)?", normalized):
        if match := _STOCK_CODE.fullmatch(token):
            codes.add(match[1])
        elif len(token) > 1:
            codes.add(token)

    index = _aliases()
    matched = {
        alias
        for alias in index
        if alias == normalized or (not alias.isascii() and len(alias) >= 2 and alias in normalized)
    }
    matched.update(codes & index.keys())
    terms = {normalized: query}
    for alias in sorted(matched, key=lambda alias: (alias != normalized, -len(alias), alias)):
        for value in index[alias]:
            terms.setdefault(value.casefold(), value)
        if len(terms) >= limit:
            break
    return list(terms.values())[:limit]


def resolve_entity_symbol(entity: str) -> str | None:
    """Resolve an exact code or unambiguous name to one market symbol."""
    name = entity.strip()
    if match := _STOCK_CODE.fullmatch(name):
        return match[1]
    group = _aliases().get(name.casefold())
    return group[0] if group else None
