"""SQLite-backed TTL cache for market data.

Stored as JSON. ``get_or_fetch`` semantics are NOT here — providers
call ``get`` / ``set`` and the chain decides when to fall back to
stale. This keeps the cache free of provider-specific logic.
"""

import json
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from typing import Any

from .. import database
from ..database import get_cache_db, init_cache_db

_L1_MAX_ENTRIES = 4096
_L1_CACHE: OrderedDict[str, tuple[Any, float]] = OrderedDict()
_L1_LOCK = threading.Lock()
_L1_TOKEN: tuple[str, int, int, int, int, int, int] | None = None


def provider_cache_key(method: str, provider_name: str, *parts: str) -> str:
    # Keep caches populated using earlier units or incomplete bars isolated.
    if method == "quote" and provider_name == "tencent":
        method = "quote-shares-cny"
    if method == "kline-v3" and provider_name == "akshare":
        method = "kline-v4"
    if method == "fundamentals":
        method = "fundamentals-v2"
    return f"{method}:{provider_name}:" + ":".join(parts)


def _cohere_l1() -> tuple[str, int, int, int, int, int, int]:
    global _L1_TOKEN
    token = database.market_cache_coherence_token()
    if token != _L1_TOKEN:
        _L1_CACHE.clear()
        _L1_TOKEN = token
    return token


def _remember_l1(key: str, entry: tuple[Any, float]) -> None:
    _L1_CACHE[key] = entry
    _L1_CACHE.move_to_end(key)
    if len(_L1_CACHE) > _L1_MAX_ENTRIES:
        _L1_CACHE.popitem(last=False)


@contextmanager
def _write_through():
    global _L1_TOKEN
    with _L1_LOCK, get_cache_db() as db:
        # Keep unrelated entries on our own writes. An overlapping commit on
        # a different connection may also have changed them.
        try:
            version = db.execute("PRAGMA data_version").fetchone()[0]
        except Exception:
            init_cache_db()
            version = db.execute("PRAGMA data_version").fetchone()[0]
        _cohere_l1()
        yield db
        _L1_TOKEN = database.market_cache_coherence_token()
        if db.in_transaction or db.execute("PRAGMA data_version").fetchone()[0] != version:
            _L1_CACHE.clear()


class MarketCache:
    """TTL cache keyed by string. Values are JSON-serializable."""

    def __init__(self, max_stale_seconds: int = 86400):
        # Retention is separate from freshness. Never return unbounded old data.
        self.max_stale_seconds = max(0, int(max_stale_seconds))

    def get(self, key: str) -> tuple[Any | None, bool]:
        """Return (value, stale).

        ``stale`` is always False here — use :meth:`get_stale` for the
        fallback path that bypasses TTL.
        """
        return self._read(key, stale=False)

    def get_stale(self, key: str) -> tuple[Any | None, bool]:
        """Return retained data after a provider failure, with its stale flag."""
        return self._read(key, stale=True)

    def _read(self, key: str, *, stale: bool) -> tuple[Any | None, bool]:
        retention = self.max_stale_seconds if stale else 0
        with _L1_LOCK:
            _cohere_l1()
            entry = _L1_CACHE.get(key)
            if entry is not None:
                _L1_CACHE.move_to_end(key)
        if entry is None:
            with get_cache_db() as db:
                token = database.market_cache_coherence_token()
                row = db.execute(
                    "SELECT value_json, expires_at FROM market_cache WHERE cache_key=?",
                    [key],
                ).fetchone()
                cacheable = not db.in_transaction
            if row is None:
                return None, stale
            expires_at = row["expires_at"]
            try:
                entry = (json.loads(row["value_json"]), expires_at)
            except json.JSONDecodeError:
                if time.time() > expires_at + retention:
                    return None, stale
                raise
            with _L1_LOCK:
                if _cohere_l1() == token and cacheable:
                    _remember_l1(key, entry)
        value, expires_at = entry
        return (None if time.time() > expires_at + retention else deepcopy(value)), stale

    def set(self, key: str, value: Any, ttl: int) -> None:
        """Store ``value`` under ``key`` for ``ttl`` seconds.

        Prune only beyond stale retention. Writing another ticker must not
        erase a still usable fallback for this ticker.
        """
        now = time.time()
        expires_at = now + ttl
        prune_before = now - self.max_stale_seconds
        payload = json.dumps(value, ensure_ascii=False)
        with _write_through() as db:
            pruned = db.execute("DELETE FROM market_cache WHERE expires_at < ?", [prune_before]).rowcount
            db.execute(
                """
                INSERT INTO market_cache (cache_key, value_json, fetched_at, expires_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    value_json=excluded.value_json,
                    fetched_at=excluded.fetched_at,
                    expires_at=excluded.expires_at
                """,
                [key, payload, int(now), expires_at],
            )
            if pruned:
                for expired in [key for key, (_, expiry) in _L1_CACHE.items() if expiry < prune_before]:
                    _L1_CACHE.pop(expired)
            # Keep the same JSON representation returned after a SQLite read.
            _remember_l1(key, (json.loads(payload), expires_at))

    def invalidate(self, key: str) -> int:
        """Delete a single key. Returns rows affected (0 or 1)."""
        with _write_through() as db:
            cur = db.execute("DELETE FROM market_cache WHERE cache_key=?", [key])
            _L1_CACHE.pop(key, None)
        return cur.rowcount
