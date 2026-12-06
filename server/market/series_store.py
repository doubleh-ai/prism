"""Persist dated public market observations separately from short-lived quote snapshots."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta
from pathlib import Path

from pydantic import TypeAdapter

from .. import config
from .clock import MARKET_TZ
from .models import KLine, PriceAdjustment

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
)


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
    """Short SQLite transactions, with no connection or path shared between calls."""

    def __init__(self):
        self.path = Path(config.DATA_DIR) / "market_series_cache.db"

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.025)) as db:
            for statement in _SCHEMA:
                db.execute(statement)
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
        with self._connection() as db:
            db.execute("BEGIN")
            revision = self._revision(db, key)
            rows = db.execute(
                """SELECT bar FROM kline_bars WHERE symbol=? AND period=? AND adjustment=?
                   ORDER BY trade_date DESC LIMIT ?""",
                (*key, limit),
            ).fetchall()
        if not rows:
            return [], revision
        payload = "[" + ",".join(row[0] for row in reversed(rows)) + "]"
        return _KLINE_LIST.validate_json(payload), revision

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

    def read_spot_days(self, symbol: str, start: date, end: date) -> list[dict]:
        with self._connection() as db:
            rows = db.execute(
                """SELECT observation FROM spot_days WHERE symbol=? AND trade_date BETWEEN ? AND ?
                   ORDER BY trade_date""",
                (symbol, start.isoformat(), end.isoformat()),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def write_spot_days(self, symbol: str, observations: list[dict]) -> None:
        with self._connection() as db:
            db.executemany(
                """INSERT INTO spot_days VALUES (?, ?, ?)
                   ON CONFLICT(symbol, trade_date) DO NOTHING""",
                ((symbol, row["date"], json.dumps(row, ensure_ascii=False)) for row in observations),
            )
