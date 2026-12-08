"""Persist dated public market observations separately from short-lived quote snapshots."""

import json
import re
import sqlite3
import threading
from collections import OrderedDict
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

from pydantic import TypeAdapter

from .. import config
from ..database import sqlite_file_signature as _file_signature
from .clock import MARKET_TZ
from .models import Fundamentals, KLine, PriceAdjustment

_KLINE_LIST = TypeAdapter(list[KLine])

_DIRECT_INDEX_CODE = re.compile(r"(?:sh000|sz399)[0-9]{3}\Z")
_CLOSE_SETTLED = time(15, 35)
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS kline_bars (
        symbol TEXT, period TEXT, adjustment TEXT, trade_date TEXT, bar TEXT NOT NULL,
        PRIMARY KEY (symbol, period, adjustment, trade_date)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS kline_revision (
        symbol TEXT, period TEXT, adjustment TEXT, revision INTEGER NOT NULL,
        PRIMARY KEY (symbol, period, adjustment)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS spot_days (
        symbol TEXT, trade_date TEXT, observation TEXT NOT NULL,
        PRIMARY KEY (symbol, trade_date)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS pit_fundamentals (
        symbol TEXT, as_of TEXT, summary TEXT NOT NULL, fetched_at INTEGER NOT NULL,
        PRIMARY KEY (symbol, as_of)
    ) WITHOUT ROWID""",
)
_INITIALIZATION_LOCK = threading.Lock()
_INITIALIZED_PATHS: set[tuple[str, int]] = set()
_L1_LOCK = threading.Lock()
_FileSignature = tuple[int, int, int, int, int]
_BARS_L1: OrderedDict[tuple[str, str, str, str, int], tuple[_FileSignature, tuple[KLine, ...], int]] = (
    OrderedDict()
)
_SPOT_L1: OrderedDict[tuple[str, str, str, str], tuple[_FileSignature, list[dict]]] = OrderedDict()


def is_index_symbol(symbol: str) -> bool:
    return _DIRECT_INDEX_CODE.fullmatch(symbol.strip().lower()) is not None


def effective_kline_adjustment(symbol: str, adjustment: PriceAdjustment) -> PriceAdjustment:
    return "none" if is_index_symbol(symbol) else adjustment


def market_now() -> datetime:
    return datetime.now(MARKET_TZ)


def latest_settled_weekday(now: datetime) -> date:
    """Return a refresh boundary; an exchange holiday may have no bar for it."""
    day = now.date()
    if now.time() < _CLOSE_SETTLED:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def bar_date(bar: KLine) -> date:
    return datetime.fromtimestamp(bar.timestamp, MARKET_TZ).date()


class SeriesStore:
    """Short SQLite transactions and file-coherent reads of settled observations."""

    def __init__(self):
        self.path = Path(config.DATA_DIR) / "market_series_cache.db"

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.1)) as db:
            with _INITIALIZATION_LOCK:
                identity = (str(self.path), self.path.stat().st_ino)
                if identity not in _INITIALIZED_PATHS:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute("PRAGMA synchronous=NORMAL")
                    for statement in _SCHEMA:
                        db.execute(statement)
                    _INITIALIZED_PATHS.add(identity)
            with db:
                yield db

    @staticmethod
    def _revision(db, key) -> int:
        row = db.execute(
            "SELECT revision FROM kline_revision WHERE symbol=? AND period=? AND adjustment=?",
            key,
        ).fetchone()
        return row[0] if row else 0

    def read_bars(self, key: tuple[str, str, PriceAdjustment], limit: int) -> tuple[list[KLine], int]:
        cache_key = (str(self.path), *key, limit)
        signature = _file_signature(self.path)
        with _L1_LOCK:
            cached = _BARS_L1.get(cache_key)
            if cached is not None and signature == cached[0]:
                _BARS_L1.move_to_end(cache_key)
                return list(cached[1]), cached[2]
        with self._connection() as db:
            db.execute("BEGIN")
            revision = self._revision(db, key)
            rows = db.execute(
                """SELECT bar FROM kline_bars WHERE symbol=? AND period=? AND adjustment=?
                   ORDER BY trade_date DESC LIMIT ?""",
                (*key, limit),
            ).fetchall()
        bars = []
        if rows:
            payload = "[" + ",".join(row[0] for row in reversed(rows)) + "]"
            bars = _KLINE_LIST.validate_json(payload)
        if signature == _file_signature(self.path):
            with _L1_LOCK:
                _BARS_L1[cache_key] = (signature, tuple(bars), revision)
                _BARS_L1.move_to_end(cache_key)
                if len(_BARS_L1) > 512:
                    _BARS_L1.popitem(last=False)
        return bars, revision

    def write_bars(
        self,
        key: tuple[str, str, PriceAdjustment],
        bars: dict[date, KLine],
        revision: int,
        *,
        replace: bool,
    ) -> None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if self._revision(db, key) != revision:
                return  # A concurrent reader has already published its update.
            if replace:
                db.execute("DELETE FROM kline_bars WHERE symbol=? AND period=? AND adjustment=?", key)
            db.executemany(
                """INSERT INTO kline_bars VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(symbol, period, adjustment, trade_date)
                   DO UPDATE SET bar=excluded.bar""",
                ((*key, day.isoformat(), bar.model_dump_json()) for day, bar in bars.items()),
            )
            db.execute(
                """INSERT INTO kline_revision VALUES (?, ?, ?, ?)
                   ON CONFLICT(symbol, period, adjustment) DO UPDATE SET revision=excluded.revision""",
                (*key, revision + 1),
            )
        prefix = (str(self.path), *key)
        with _L1_LOCK:
            for cache_key in [entry for entry in _BARS_L1 if entry[:-1] == prefix]:
                _BARS_L1.pop(cache_key)

    def read_spot_days(self, symbol: str, start: date, end: date) -> list[dict]:
        cache_key = (str(self.path), symbol, start.isoformat(), end.isoformat())
        signature = _file_signature(self.path)
        with _L1_LOCK:
            cached = _SPOT_L1.get(cache_key)
            if cached is not None and signature == cached[0]:
                _SPOT_L1.move_to_end(cache_key)
                return [dict(row) for row in cached[1]]
        with self._connection() as db:
            rows = db.execute(
                """SELECT observation FROM spot_days WHERE symbol=? AND trade_date BETWEEN ? AND ?
                   ORDER BY trade_date""",
                cache_key[1:],
            ).fetchall()
        observations = [json.loads(row[0]) for row in rows]
        if signature == _file_signature(self.path):
            with _L1_LOCK:
                _SPOT_L1[cache_key] = (signature, [dict(row) for row in observations])
                _SPOT_L1.move_to_end(cache_key)
                if len(_SPOT_L1) > 256:
                    _SPOT_L1.popitem(last=False)
        return observations

    def write_spot_days(self, symbol: str, observations: list[dict]) -> None:
        with self._connection() as db:
            db.executemany(
                """INSERT INTO spot_days VALUES (?, ?, ?)
                   ON CONFLICT(symbol, trade_date) DO NOTHING""",
                ((symbol, row["date"], json.dumps(row, ensure_ascii=False)) for row in observations),
            )
        prefix = (str(self.path), symbol)
        with _L1_LOCK:
            for cache_key in [entry for entry in _SPOT_L1 if entry[:2] == prefix]:
                _SPOT_L1.pop(cache_key)

    def read_pit_fundamentals(self, symbol: str, as_of: date, saved_after: int) -> Fundamentals | None:
        with self._connection() as db:
            row = db.execute(
                """SELECT summary FROM pit_fundamentals WHERE symbol=? AND as_of=? AND fetched_at>=?""",
                (symbol, as_of.isoformat(), saved_after),
            ).fetchone()
        return Fundamentals.model_validate_json(row[0]) if row else None

    def write_pit_fundamentals(
        self, symbol: str, as_of: date, summary: Fundamentals, fetched_at: int
    ) -> None:
        with self._connection() as db:
            db.execute(
                """INSERT INTO pit_fundamentals VALUES (?, ?, ?, ?)
                   ON CONFLICT(symbol, as_of) DO UPDATE SET summary=excluded.summary, fetched_at=excluded.fetched_at
                   WHERE excluded.fetched_at>=pit_fundamentals.fetched_at""",
                (symbol, as_of.isoformat(), summary.model_dump_json(), fetched_at),
            )
