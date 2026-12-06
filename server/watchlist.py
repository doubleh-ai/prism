"""Account-scoped watchlists shared by the UI and research capabilities."""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .auth import require_active_account, require_auth
from .database import get_db

router = APIRouter(prefix="/api")
MAX_WATCHLIST_ITEMS = 200


class WatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticker: str = Field(pattern=r"^[A-Za-z0-9.\-]{1,16}$")
    name: str = Field(default="", max_length=80)


class WatchlistUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[WatchItem] = Field(max_length=MAX_WATCHLIST_ITEMS)


def get_watchlist(username: str) -> list[dict]:
    with get_db() as db:
        rows = db.execute(
            "SELECT ticker,name FROM user_watchlist WHERE username=? ORDER BY position,ticker", [username]
        ).fetchall()
    return [dict(row) for row in rows]


def set_watchlist(username: str, items: list[dict]) -> list[dict]:
    request = WatchlistUpdate(items=items)
    unique = {item.ticker: item for item in request.items}
    now = int(time.time())
    with get_db() as db:
        # One transaction prevents a failed replace from silently dropping items.
        db.execute("SAVEPOINT watchlist_replace")
        try:
            db.execute("DELETE FROM user_watchlist WHERE username=?", [username])
            db.executemany(
                "INSERT INTO user_watchlist(username,ticker,name,position,updated_at) VALUES(?,?,?,?,?)",
                [(username, item.ticker, item.name, i, now) for i, item in enumerate(unique.values())],
            )
            db.execute("RELEASE watchlist_replace")
        except BaseException:
            db.execute("ROLLBACK TO watchlist_replace")
            db.execute("RELEASE watchlist_replace")
            raise
    return get_watchlist(username)


def add_watchlist_items(username: str, items: list[dict]) -> list[dict]:
    """Append new items atomically and retain the order of the existing watchlist."""
    request = WatchlistUpdate(items=items)
    unique = {item.ticker: item for item in request.items}
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            require_active_account(db, username)
            current = db.execute(
                "SELECT ticker,position FROM user_watchlist WHERE username=?", [username]
            ).fetchall()
            existing = {row["ticker"] for row in current}
            added = [item for ticker, item in unique.items() if ticker not in existing]
            if len(existing) + len(added) > MAX_WATCHLIST_ITEMS:
                raise HTTPException(409, f"自选列表最多保存 {MAX_WATCHLIST_ITEMS} 只证券")
            first = max((row["position"] for row in current), default=-1) + 1
            now = int(time.time())
            db.executemany(
                "INSERT INTO user_watchlist(username,ticker,name,position,updated_at) VALUES(?,?,?,?,?)",
                [
                    (username, item.ticker, item.name, position, now)
                    for position, item in enumerate(added, first)
                ],
            )
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return [item.model_dump() for item in added]


@router.get("/watchlist")
async def api_watchlist(request: Request):
    return {"items": get_watchlist(require_auth(request))}


@router.put("/watchlist")
async def api_replace_watchlist(body: WatchlistUpdate, request: Request):
    return {"items": set_watchlist(require_auth(request), [item.model_dump() for item in body.items])}
