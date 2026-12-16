"""Bearer-authenticated MCP access to Prism's standalone read-only sensors."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import sqlite3
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, Field, ValidationError, model_validator

from . import (
    config,
    database,
    dragon_tiger,
    futures,
    futures_equity_bridge,
    futures_global,
    futures_inventory,
    futures_spot_history,
    futures_term_structure,
    futures_workspace,
    market_breadth,
    market_thermometer,
    public_network,
)
from .capabilities import FuturesSymbol, FuturesTermStructureArgs, safe_result
from .database import get_db
from .event_radar import extract_macro_transmission_tags, extract_policy_authority_tags
from .internal_tokens import load_tokens
from .market.clock import MARKET_TZ, adaptive_swr_ttls, in_market_hours
from .market.factory import get_chain
from .market.industry_constituents import IndustryArgs, constituents
from .market.kline_reads import ashare_kline, ashare_kline_batch
from .market.margin_flows import fetch_margin_and_capital_flows
from .market.models import Fundamentals, PriceAdjustment
from .market.pit_disclosure import dated_quarters, fetch_pit_fundamentals, is_report_visible_as_of
from .market.provider import NoProviderAvailable, ProviderError
from .market.sensor_args import (
    AShareCalendarArgs,
    AShareCode,
    BreadthSentimentArgs,
    CalendarDate,
    EquityValuationArgs,
    EtfShareFlowArgs,
    KlineBatchArgs,
    MarginCapitalFlowsArgs,
    QuoteCode,
    SasacDividendScreenArgs,
)
from .market.swr_cache import AsyncSWRCache, clear_all_swr_caches
from .market.tencent_provider import _sina_symbol
from .private_agent import _has_table, _jload
from .release import APP_VERSION, _read_deployed_revision
from .request_validation import ClosedModel, read_model_body
from .sensor_registry import SENSOR_METADATA
from .source_urls import public_source_url, source_display_payload
from .work_adapters import async_work
from .work_lifecycle import get_manager

_HEADERS = {"Cache-Control": "no-store", "Vary": "Authorization"}
_PRISM_MCP_VERSIONS = frozenset({"2024-11-05", "2025-03-26", "2025-06-18"})
_LATEST_PROTOCOL_VERSION = "2025-06-18"
_CALL_TIMEOUT = 30
_LATENCY_WARNING_MS = 800.0
_DIAGNOSTIC_COUNT_TTL = 2.0
_MAX_RPC_BODY = 32768
_CALLS_PER_MINUTE = 360
_RATE_WINDOW_SECONDS = 60
_SPOT_HISTORY_MAX = 600
_CASH_SETTLED_NO_WARRANT = frozenset({"IF", "IC", "IH", "IM", "EC"})
_BOND_DELIVERY_NO_WARRANT = frozenset({"T", "TF", "TS", "TL"})
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_recent_calls: deque[float] = deque()
_rate_lock = Lock()
_rate_limited_since_boot: int = 0
_DRAGON_TIGER_SWR = AsyncSWRCache()
_GLOBAL_MACRO_SWR = AsyncSWRCache()
_FUTURES_SNAPSHOT_SWR = AsyncSWRCache()
_SPOT_HISTORY_SWR = AsyncSWRCache()
_SASAC_DIVIDEND_SWR = AsyncSWRCache()


def _authorize(request: Request) -> None:
    expected = load_tokens()["mcp_read"]
    values = request.headers.getlist("authorization")
    scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
    if (
        not expected
        or scheme.lower() != "bearer"
        or not 32 <= len(token) <= 512
        or not hmac.compare_digest(token.encode(), expected.encode())
    ):
        raise HTTPException(401, "MCP 授权不可用", headers={**_HEADERS, "WWW-Authenticate": "Bearer"})

    origins = request.headers.getlist("origin")
    if origins:
        allowed = {origin.rstrip("/") for origin in config.ALLOWED_ORIGINS}
        url = request.url
        if url.hostname in {"localhost", "127.0.0.1", "::1"}:
            allowed.add(f"{url.scheme}://{url.netloc}")
        if len(origins) != 1 or origins[0] not in allowed:
            raise HTTPException(403, "MCP 来源不可用", headers=_HEADERS)

    request.state.mcp_tool_name = ""
    request.state.mcp_authenticated = True


router = APIRouter(prefix="/api/internal/mcp", dependencies=[Depends(_authorize)])


class ObservationArgs(ClosedModel):
    symbols: list[AShareCode] = Field(min_length=1, max_length=30)


class QuoteArgs(ClosedModel):
    symbols: list[QuoteCode] = Field(min_length=1, max_length=50)


class KlineArgs(ClosedModel):
    symbol: QuoteCode
    period: Literal["daily", "weekly", "monthly"] = "daily"
    limit: int = Field(default=60, ge=5, le=500)
    adjustment: PriceAdjustment = "none"


class FundamentalsArgs(ClosedModel):
    symbols: list[AShareCode] = Field(min_length=1, max_length=20)
    as_of: CalendarDate | None = None


class DragonTigerArgs(ClosedModel):
    kind: Literal["ashare", "futures", "both"] = "both"
    date: CalendarDate | None = None
    limit: int = Field(default=15, ge=1, le=40)


class GlobalMacroArgs(ClosedModel):
    symbol: FuturesSymbol | None = None


class SpotHistoryMcpArgs(ClosedModel):
    symbol: FuturesSymbol
    start_date: CalendarDate | None = None
    end_date: CalendarDate | None = None
    limit: int = Field(default=260, ge=5, le=_SPOT_HISTORY_MAX)

    @model_validator(mode="after")
    def chronological_range(self) -> Self:
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must not follow end_date")
        return self


class WindVaneArgs(ClosedModel):
    limit: int = Field(default=12, ge=1, le=96)


class SnapshotArgs(ClosedModel):
    symbol: FuturesSymbol
    history_limit: int = Field(default=0, ge=0, le=320)


def _supply_equity_code(symbol: str) -> str:
    instrument = market_thermometer.classify_ashare_instrument(symbol)
    code = instrument["symbol"]
    # A Shanghai index such as sh000001 may share its digits with a Shenzhen stock.
    if (
        instrument["asset_kind"] != "stock"
        or code.startswith("899")
        or (symbol != code and symbol != _sina_symbol(code))
    ):
        raise ValueError("supply chain symbol must be an A-share stock")
    return code


SupplyEquityCode = Annotated[
    str, Field(pattern=r"^(?:sh|sz|bj)?[0-9]{6}$"), AfterValidator(_supply_equity_code)
]


class SupplyChainArgs(ClosedModel):
    chain_id: str | None = Field(default=None, max_length=32)
    symbol: FuturesSymbol | SupplyEquityCode | None = None


class RadarArgs(ClosedModel):
    limit: int = Field(default=25, ge=1, le=50)
    min_tier: Literal["T0", "T1", "T2"] | None = None


class CircleArgs(ClosedModel):
    limit: int = Field(default=20, ge=1, le=50)


class ToolCall(ClosedModel):
    name: str = Field(min_length=1, max_length=128)
    arguments: dict = Field(default_factory=dict)


class CallRequest(ToolCall):
    request_id: str = Field(default="", max_length=128)


def _fundamentals_cutoff(fund: Fundamentals, anchor: date) -> tuple[bool, str | None]:
    reporting_period = fund.reporting_period if fund.reporting_period != "实时滚动估值" else None
    period = fund.report_period or reporting_period
    if not is_report_visible_as_of(period, anchor, notice_date=fund.notice_date):
        return False, period
    if fund.revision_date and not is_report_visible_as_of(period, anchor, notice_date=fund.revision_date):
        return False, period
    # A provider may combine statement fields from two different reporting periods.
    if (
        reporting_period
        and reporting_period != period
        and not is_report_visible_as_of(reporting_period, anchor)
    ):
        return False, reporting_period
    return True, None


async def ashare_fundamentals(symbols: list[str], as_of: str | None = None) -> dict:
    chain = get_chain()
    codes = list(dict.fromkeys(symbols))

    read_batch = getattr(chain, "get_fundamentals_batch", None)
    if callable(read_batch):
        funds = await read_batch(codes)
    else:
        slots = asyncio.Semaphore(6)

        async def read(code: str) -> tuple[Fundamentals, bool] | None:
            async with slots:
                try:
                    return await chain.get_fundamentals(code)
                except (NoProviderAvailable, ProviderError):
                    return None

        results = await asyncio.gather(*(read(code) for code in codes))
        funds = {code: fund for code, fund in zip(codes, results, strict=True) if fund is not None}

    funds = {code: pair for code, pair in funds.items() if code in codes and pair[0].ticker == code}
    anchor = date.fromisoformat(as_of) if as_of is not None else None
    excluded = {}
    historical = {}
    if anchor is not None:
        for code, (fund, _) in funds.items():
            visible, period = _fundamentals_cutoff(fund, anchor)
            if not visible:
                excluded[code] = period
        historical = await fetch_pit_fundamentals(
            [code for code in codes if code not in funds or code in excluded], anchor
        )

    items, unavailable = [], []
    reference_day = anchor or datetime.now(MARKET_TZ).date()
    for code in codes:
        summary = historical.get(code)
        if summary is not None:
            fund, chain_stale = summary, False
        elif code in funds:
            fund, chain_stale = funds[code]
        else:
            unavailable.append(code)
            continue
        period = (fund.reporting_period or "").strip()
        reporting_period = period if period and period != "实时滚动估值" else None
        reporting_period_expired = None
        if reporting_period is not None:
            try:
                reported_on = date.fromisoformat(reporting_period)
            except ValueError:
                pass
            else:
                if reported_on.isoformat() == reporting_period:
                    reporting_period_expired = (reference_day - reported_on).days > 210
        fields = {
            "pe_ttm": fund.pe_ttm,
            "pe_static": fund.pe_static,
            "pb": fund.pb,
            "ps_ttm": fund.ps_ttm,
            "roe": fund.roe,
            "revenue": fund.revenue,
            "net_profit": fund.net_profit,
            "market_cap": fund.market_cap,
            "reporting_period": reporting_period,
            "latest_quarter": fund.latest_quarter,
            "report_period": fund.report_period or reporting_period,
            "accounting_scope": fund.accounting_scope,
            "deducted_net_profit_yoy_pct": fund.deducted_net_profit_yoy_pct,
            "profit_turnaround": fund.profit_turnaround,
            "roe_ttm": fund.roe_ttm,
        }
        status = "available"
        data_timestamp = fund.data_timestamp or fund.timestamp
        proofs = []
        proof = None
        if anchor is not None:
            proofs, gaps, mixed = dated_quarters(funds.get(code), summary, code, anchor)
            # The realtime bundle may start with a future or superseded revision.
            # Never mix its amounts/valuation with a separately dated quarter.
            proof = next((p for p in proofs if p["period"] == fund.report_period), None)
            if (
                code in excluded
                and proofs
                and (not summary or proofs[0]["period"] > (summary.report_period or ""))
            ):
                proof = proofs[0]
            fields["deducted_net_profit_yoy_pct"] = proof["value"] if proof else None
            if mixed:
                fields.update(dict.fromkeys(("roe_ttm", "profit_turnaround", "ps_ttm")))
                if (
                    not summary
                    and sum(r.get("period") == fund.report_period for r in fund.quarterly_filings or []) > 1
                ):
                    fields.update(dict.fromkeys(("net_profit", "revenue", "roe")))
            if proof and (fund.revision_date or fund.notice_date) != proof["inputs"][0]["revision"]:
                fields.update(dict.fromkeys(("net_profit", "revenue", "roe")))
            if (code in excluded and summary is None) or (
                proof and (proof["period"] != fund.report_period or reporting_period_expired)
            ):
                fields = dict.fromkeys(fields)
                data_timestamp = reporting_period_expired = None
                if proof:
                    target = date.fromisoformat(proof["period"])
                    fields.update(
                        reporting_period=proof["period"],
                        report_period=proof["period"],
                        latest_quarter=f"{target.year}Q{target.month // 3}",
                        accounting_scope="东方财富季度财报指标",
                        deducted_net_profit_yoy_pct=proof["value"],
                    )
                else:
                    status = "pit_filtered_unavailable"
                    unavailable.append(code)
            elif summary is not None:
                data_timestamp = summary.data_timestamp
            elif datetime.fromtimestamp(data_timestamp, MARKET_TZ).date() > anchor:
                # Statement visibility alone cannot date current-market multiples.
                fields.update(dict.fromkeys(("pe_ttm", "pe_static", "pb", "ps_ttm", "market_cap")))
                data_timestamp = None
        row = {
            "symbol": code,
            "status": status,
            "name": fund.name,
            **fields,
            "reporting_period_expired": reporting_period_expired,
            "unavailable_fields": [name for name, value in fields.items() if value is None],
            "currency": fund.currency,
            "source": fund.source,
            "source_url": public_source_url(fund.original_source_url),
            "stale": bool(fund.stale or chain_stale or reporting_period_expired),
            "data_timestamp": data_timestamp,
        }
        if fund.monetary_unit:
            row["monetary_unit"] = fund.monetary_unit
        if anchor is not None:
            row.update(as_of=as_of, pit_verified=status == "available")
            if proofs or gaps:
                row["quarterly_evidence"] = proofs
            if gaps:
                row["quarterly_unavailable_periods"] = gaps
            if status == "available" and fund.notice_date:
                row["notice_date"] = fund.notice_date
            if status == "available" and fund.revision_date:
                row["revision_date"] = fund.revision_date
            if proof:
                row["notice_date"] = proof["inputs"][0]["notice"]
                row["revision_date"] = proof["inputs"][0]["revision"]
            if status == "available" and fund.quarterly_source_url:
                row["quarterly_source_url"] = public_source_url(fund.quarterly_source_url)
            if excluded.get(code) and (summary is None or summary.report_period != excluded[code]):
                row["pit_excluded_report_period"] = excluded[code]
        items.append(row)
    result = {"items": items, "unavailable_symbols": unavailable}
    if anchor is not None:
        result["as_of"] = as_of
    return result


async def ashare_calendar_read(**arguments) -> dict:
    from .ashare_calendar import fetch_ashare_calendar

    return await fetch_ashare_calendar(**arguments)


async def ashare_sasac_dividend_screen_read(**arguments) -> dict:
    from .market.state_ownership import screen_state_owned_dividend_stocks

    now = datetime.now(MARKET_TZ)
    key = (
        database.DB_PATH,
        now.date(),
        screen_state_owned_dividend_stocks,
        arguments["ownership_scope"],
        tuple(arguments["symbols"] or ()),
        arguments["min_dividend_yield_pct"],
        arguments["min_consecutive_years"],
        arguments["exclude_st"],
        arguments["limit"],
    )
    fresh_ttl, swr_ttl = adaptive_swr_ttls(45.0, 300.0, now=now)
    return await _SASAC_DIVIDEND_SWR.get_or_fetch(
        key,
        fresh_ttl=fresh_ttl,
        swr_ttl=swr_ttl,
        loader=partial(screen_state_owned_dividend_stocks, **arguments),
        can_cache=lambda result: not result.get("stale"),
    )


async def etf_share_flows_read(**arguments) -> dict:
    from .etf_flows import fetch_etf_share_flows

    return await fetch_etf_share_flows(**arguments)


async def equity_valuation_percentiles_read(**arguments) -> dict:
    from .market.valuation_percentiles import fetch_equity_valuation_percentiles

    return await fetch_equity_valuation_percentiles(**arguments)


def _public_urls(value):
    if isinstance(value, dict):
        return {
            key: public_source_url(item) if key == "url" or key.endswith("_url") else _public_urls(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_public_urls(item) for item in value]
    return value


async def _read_dragon_tiger(kind: str, date: str | None, limit: int) -> dict:
    tasks = {}
    async with asyncio.TaskGroup() as group:
        if kind in {"ashare", "both"}:
            tasks["ashare"] = group.create_task(dragon_tiger.fetch_ashare_lhb(date))
        if kind in {"futures", "both"}:
            tasks["futures"] = group.create_task(dragon_tiger.fetch_futures_lhb())
    result = {}
    for key, task in tasks.items():
        section = task.result()
        result[key] = {**section, "items": section.get("items", [])[:limit]}
    return _public_urls(result)


async def dragon_tiger_overview(kind: str, date: str | None, limit: int) -> dict:
    key = (
        database.DB_PATH,
        kind,
        date,
        limit,
        id(dragon_tiger.fetch_ashare_lhb),
        id(dragon_tiger.fetch_futures_lhb),
    )
    return await _DRAGON_TIGER_SWR.get_or_fetch(
        key,
        fresh_ttl=300.0,
        swr_ttl=3600.0,
        loader=partial(_read_dragon_tiger, kind, date, limit),
        mark_cached=False,
        can_cache=lambda result: all(section.get("items") for section in result.values()),
    )


async def _read_global_macro(symbol: str | None) -> dict:
    if symbol is not None:
        return _public_urls(await futures_global.read_global_linkage(symbol))

    quotes, _ = await futures_global.refresh_global_quotes()
    return _public_urls(futures_global.macro_snapshot(quotes))


async def global_macro_parity(symbol: str | None) -> dict:
    # Coalesce only in-flight calls. The quote layer owns freshness, including outside A-share hours.
    return await _GLOBAL_MACRO_SWR.get_or_fetch(
        symbol,
        fresh_ttl=0,
        swr_ttl=0,
        loader=partial(_read_global_macro, symbol),
        can_cache=lambda _: False,
    )


async def _read_futures_snapshot(symbol: str) -> dict:
    deadline = asyncio.get_running_loop().time() + _CALL_TIMEOUT - 1
    snapshot = await futures.snapshot(symbol)
    receipt = snapshot.get("warehouse_receipt")
    if isinstance(receipt, dict) and receipt.get("status") == "collected":
        return {**snapshot, "warehouse_receipt": {**receipt, "report_date": receipt.get("data_as_of")}}
    cash_settled = symbol in _CASH_SETTLED_NO_WARRANT
    if cash_settled or symbol in _BOND_DELIVERY_NO_WARRANT:
        base_receipt = receipt if isinstance(receipt, dict) else {"status": "not_covered"}
        return {
            **snapshot,
            "warehouse_receipt": {
                **base_receipt,
                "applicable": False,
                "settlement_type": "cash_settled" if cash_settled else "physical_delivery",
                "reason_code": "cash_settled_no_warrant" if cash_settled else "bond_delivery_no_warrant",
                "reason": futures_inventory.UNCOVERED_REASONS.get(symbol),
            },
        }

    # The overview also contains apple warrant forecasts, which are a separate measure.
    if symbol not in futures_inventory.COVERED:
        return snapshot
    overview = futures_workspace.peek_cached_universe() or {}
    receipt = next(
        (row.get("warehouse_receipt") for row in overview.get("products", []) if row["symbol"] == symbol),
        None,
    )
    if not _is_collected_receipt(receipt):
        try:
            # Preserve the primary snapshot if the supplementary read exhausts the remaining time.
            async with asyncio.timeout_at(deadline):
                inventory = await futures_inventory.snapshot(symbol)
        except TimeoutError:
            return snapshot
        if not _is_collected_receipt(inventory):
            return snapshot
        if snapshot.get("cached") and not inventory.get("cached"):
            snapshot = {**snapshot, "cached": False}
        source = inventory["source"]
        receipt = {
            **{
                key: inventory[key]
                for key in (
                    "status",
                    "quantity",
                    "change",
                    "unit",
                    "data_as_of",
                    "change_basis",
                    "date_provenance",
                )
                if key in inventory
            },
            "source_url": source["url"],
            "source_name": source.get("name"),
        }

    report_date = receipt["data_as_of"]
    receipt = {**receipt, "report_date": report_date}
    if symbol in futures_inventory.GFEX_SEGMENTS:
        receipt.setdefault("date_provenance", "request_parameter")
    result = {**snapshot, "warehouse_receipt": receipt}
    if coverage := snapshot.get("coverage"):
        result["coverage"] = {**coverage, "warehouse_receipt": "collected"}
        if snapshot.get("status") == "partial" and all(
            status == "collected" for status in result["coverage"].values()
        ):
            result["status"] = "collected"
    if "observation_dates" in snapshot:
        dates = snapshot["observation_dates"]
        gaps = snapshot.get("observation_date_gaps", [])
        if receipt.get("date_provenance") == "request_parameter":
            result["observation_date_gaps"] = gaps = [*gaps, "warehouse_receipt"]
        else:
            result["observation_dates"] = sorted({*dates, report_date})
        if len(result["observation_dates"]) > 1:
            result["date_alignment"] = "mixed"
        elif gaps:
            result["date_alignment"] = "unverified"
        elif dates:
            result["date_alignment"] = "same_day"
    return result


def _is_collected_receipt(receipt) -> bool:
    return (
        isinstance(receipt, dict)
        and receipt.get("status") == "collected"
        and receipt.get("quantity") is not None
        and bool(receipt.get("data_as_of"))
    )


async def futures_snapshot_read(symbol: str, history_limit: int = 0) -> dict:
    key = (
        database.DB_PATH,
        symbol,
        id(futures.snapshot),
        id(futures._cache),
        id(futures._continuous),
        id(futures._reports),
        id(public_network.async_client),
    )
    fresh_ttl, swr_ttl = adaptive_swr_ttls(45.0, 300.0, now=datetime.now(MARKET_TZ))
    snapshot = await _FUTURES_SNAPSHOT_SWR.get_or_fetch(
        key, fresh_ttl=fresh_ttl, swr_ttl=swr_ttl, loader=partial(_read_futures_snapshot, symbol)
    )
    if not history_limit or not snapshot.get("bars"):
        return snapshot
    bars = snapshot["bars"]
    history = futures.series_history(symbol)
    # Extend only an identical tail. Never join different observations or alter the SWR entry.
    if history and len(history) > len(bars) and history[-len(bars) :] == bars:
        bars = history
    return {**snapshot, "bars": bars[-history_limit:], "price_unit": futures._QUOTE_UNITS.get(symbol)}


@async_work("market")
async def futures_spot_history_read(
    symbol: str, start_date: str | None, end_date: str | None, limit: int
) -> dict:
    key = (
        database.DB_PATH,
        symbol,
        start_date,
        end_date,
        limit,
        id(futures_spot_history.history),
        id(futures_spot_history._read_day),
        id(public_network.async_client),
    )
    return await _SPOT_HISTORY_SWR.get_or_fetch(
        key,
        fresh_ttl=600.0,
        swr_ttl=7200.0,
        loader=partial(_read_futures_spot_history, symbol, start_date, end_date, limit),
        mark_cached=False,
        can_cache=lambda result: result.get("status") == "collected",
    )


async def _read_futures_spot_history(
    symbol: str, start_date: str | None, end_date: str | None, limit: int
) -> dict:
    series = await futures_spot_history.history(symbol, start_date, end_date)
    result = dict(series)
    if "items" not in result and isinstance(result.get("observations"), list):
        result["items"] = list(result["observations"])
    for key in ("items", "observations", "points", "rows", "aligned_basis", "missing_dates"):
        if isinstance(result.get(key), list):
            result[key] = result[key][-limit:]
    source = series.get("source") or {}
    source_name = source.get("name") if isinstance(source, dict) else source
    if isinstance(result.get("items"), list):
        if not isinstance(source_name, str) or not source_name:
            source_name = futures_spot_history.SOURCE_NAME
        result["items"] = [
            {
                **row,
                "date": row.get("date"),
                "price": row.get("price"),
                "unit": row.get("unit") or series.get("unit"),
                "source": row["source"]
                if isinstance(row.get("source"), str) and row["source"]
                else source_name,
            }
            for row in result["items"]
        ]
    result["data_as_of"] = series.get("data_as_of") or series.get("last_date")
    result["source_url"] = series.get("source_url") or (
        source.get("url") if isinstance(source, dict) else None
    )
    return _public_urls(result)


async def futures_wind_vane(limit: int) -> list[dict]:
    overview = futures_workspace.peek_cached_universe()
    if (
        overview is None
        and futures_workspace.universe is futures_workspace._ORIGINAL_UNIVERSE
        and futures_workspace._overview_fundamentals is None
        and futures_workspace._refreshing
    ):
        deadline = time.monotonic() + 5.0
        while (
            futures_workspace._refreshing
            and futures_workspace._overview_fundamentals is None
            and time.monotonic() < deadline
        ):
            await asyncio.sleep(0.05)
        overview = futures_workspace.peek_cached_universe()
    if overview is None:
        if futures_workspace._refreshing:
            overview = await get_manager().run_blocking(
                "market", futures_workspace.cached_universe_with_basis
            )
        else:
            overview = await asyncio.to_thread(futures_workspace.cached_universe_with_basis)
    linked = {row["symbol"]: row for row in overview["products"]}
    return market_thermometer.extract_futures_wind_vane(linked, limit=limit)


async def _warm_sensor(manager, read):
    try:
        with manager.admit("market", persist_required=False):
            return await read()
    except Exception:
        return None


async def _warm_sensor_stage(manager, *readers, timeout=12):
    results: list[object | None] = []
    chunk_size = 6
    deadline = time.monotonic() + timeout
    for offset in range(0, len(readers), chunk_size):
        if manager.observe()["state"] != "running":
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        batch = readers[offset : offset + chunk_size]
        tasks = []
        try:
            async with asyncio.timeout(remaining), asyncio.TaskGroup() as group:
                for read in batch:
                    if manager.observe()["state"] != "running":
                        break
                    tasks.append(group.create_task(_warm_sensor(manager, read)))
                    await asyncio.sleep(0.1)
                pending = {task for task in tasks if not task.done()}
                while pending and manager.observe()["state"] == "running":
                    _, pending = await asyncio.wait(pending, timeout=0.15)
                for task in pending:
                    task.cancel()
        except TimeoutError:
            pass
        results.extend(task.result() if task.done() and not task.cancelled() else None for task in tasks)
        if offset + chunk_size < len(readers) and (deadline - time.monotonic()) > 0.25:
            await asyncio.sleep(0.25)
    return results


async def run_mcp_sensor_warmer_loop(manager) -> None:
    if os.environ.get("PRISM_DISABLE_MCP_WARMER") == "1" or not load_tokens()["mcp_read"]:
        return
    await asyncio.sleep(1.5)
    etfs = [symbol for symbol, _, _ in market_thermometer.ETF_POOL][:12]
    while os.environ.get("PRISM_DISABLE_MCP_WARMER") != "1" and load_tokens()["mcp_read"]:
        if manager.observe()["state"] != "running":
            await asyncio.sleep(1)
            continue
        cycle_start = time.monotonic()
        core = await _warm_sensor_stage(
            manager,
            market_thermometer.fetch_market_thermometer,
            market_thermometer.fetch_curated_etf_pool,
            futures_equity_bridge.fetch_supply_chain_bridge,
            market_breadth.fetch_market_breadth_sentiment,
            partial(global_macro_parity, symbol=None),
        )
        bridge = core[2] if len(core) > 2 else None
        probe_stock = "600000"
        bridge_symbols = (
            equity["symbol"]
            for chain in (bridge or {}).get("chains", [])
            for equity in chain["equities"]
            if equity["symbol"] not in etfs
        )
        stocks = list(dict.fromkeys((probe_stock, *bridge_symbols)))
        sample_stock_count = 25 - len(etfs)
        symbols = stocks[:sample_stock_count] + etfs
        equity_reads = [
            partial(market_thermometer.fetch_symbol_observations, symbols=symbols),
            partial(ashare_fundamentals, symbols=symbols[:20]),
            partial(ashare_calendar_read, symbols=symbols),
            partial(equity_valuation_percentiles_read, symbols=symbols),
            partial(fetch_margin_and_capital_flows, symbols=[probe_stock]),
            partial(etf_share_flows_read, symbols=etfs),
            partial(fetch_margin_and_capital_flows, symbols=symbols),
        ]
        kline_reads = [
            partial(
                ashare_kline_batch,
                symbols=["sh000300", *symbols],
                period="daily",
                limit=120,
                adjustment="qfq",
            ),
        ]
        batch_size = 20
        extra_stocks = stocks[sample_stock_count : sample_stock_count + 2 * batch_size]
        for offset in range(0, len(extra_stocks), batch_size):
            batch = extra_stocks[offset : offset + batch_size]
            equity_reads.extend(
                (
                    partial(market_thermometer.fetch_symbol_observations, symbols=batch),
                    partial(ashare_fundamentals, symbols=batch),
                    partial(ashare_calendar_read, symbols=batch),
                    partial(equity_valuation_percentiles_read, symbols=batch),
                    partial(fetch_margin_and_capital_flows, symbols=batch),
                )
            )
            kline_reads.append(
                partial(ashare_kline_batch, symbols=batch, period="daily", limit=120, adjustment="qfq")
            )
        await _warm_sensor_stage(manager, *equity_reads)

        base_snapshots = ("CU", "AL", "AU", "AG", "RB", "JM", "TA", "SA", "FG", "SP", "M", "LC", "SC")
        extra_linked_futures = list(
            dict.fromkeys(
                code
                for chain in (bridge or {}).get("chains", [])
                for equity in chain.get("equities", [])
                if isinstance(code := equity.get("linked_future"), str)
                and code in futures.PRODUCTS
                and code not in base_snapshots
            )
        )
        term_structure_batches = [["CU"], ["RB"], ["AU"]]
        if extra_linked_futures:
            linked_symbols = ("CU", "RB", "AU", *base_snapshots, *extra_linked_futures)
            term_structure_batches = [list(dict.fromkeys(linked_symbols))]
        futures_reads = [
            partial(futures_snapshot_read, "CU"),
            partial(
                ashare_kline_batch,
                symbols=[probe_stock, "sh000300"],
                period="daily",
                limit=30,
                adjustment="qfq",
            ),
            partial(futures_spot_history_read, "CU", None, None, 30),
            *kline_reads,
            *(partial(futures_term_structure.snapshot, batch) for batch in term_structure_batches),
            *(
                partial(futures_snapshot_read, symbol)
                for symbol in (*base_snapshots[1:], *extra_linked_futures)
            ),
        ]
        await _warm_sensor_stage(manager, *futures_reads, timeout=_CALL_TIMEOUT)
        cadence = 75 if in_market_hours(datetime.now(MARKET_TZ)) else 900
        await asyncio.sleep(max(0, cadence - (time.monotonic() - cycle_start)))


def _stored_labels(raw: str) -> list[str]:
    return [value for value in _jload(raw, []) if isinstance(value, str) and not _SURROGATE.search(value)]


def radar_recent_events(limit: int, min_tier: str | None = None) -> list[dict]:
    with get_db() as db:
        if not _has_table(db, "radar_events"):
            return []
        columns = {row[1] for row in db.execute("PRAGMA table_info(radar_events)")}
        fields = ["title", "tickers_json", "futures_json", "url", "source", "created_at"]
        extra = [
            field
            for field in ("tier", "score", "theme", "echo_count", "window_tag", "body", "playbook_json")
            if field in columns
        ]
        fields.extend(extra)
        tiers = {"T0": ("T0",), "T1": ("T0", "T1")}.get(min_tier, ()) if "tier" in columns else ()
        where = f"WHERE tier IN ({', '.join('?' for _ in tiers)})" if tiers else ""
        rows = db.execute(
            f"SELECT {', '.join(fields)} FROM radar_events {where} ORDER BY created_at DESC, id DESC LIMIT ?",
            (*tiers, limit),
        ).fetchall()
    events = []
    for row in rows:
        event = dict(row)
        event["tickers"] = _stored_labels(event.pop("tickers_json"))
        event["futures"] = _stored_labels(event.pop("futures_json"))
        event["url"] = public_source_url(event["url"])
        playbook = _jload(event.pop("playbook_json", None), {})
        tape_verdict = playbook.get("tape_verdict")
        if isinstance(tape_verdict, str) and not _SURROGATE.search(tape_verdict):
            event["tape_verdict"] = tape_verdict
        raw_direction = playbook.get("direction")
        title = event["title"] or ""
        body = event.pop("body", None) or ""
        theme = event.get("theme") or ""
        event.update(
            extract_macro_transmission_tags(
                title,
                body,
                theme=theme,
                raw_direction=raw_direction if isinstance(raw_direction, str) else "",
            )
        )
        event.update(
            extract_policy_authority_tags(
                title, body, source=event["source"] or "", url=event["url"] or "", theme=theme
            )
        )
        events.append(event)
    return events


def circle_public_intel(limit: int) -> list[dict]:
    with get_db() as db:
        if not _has_table(db, "circle_intel_items"):
            return []
        rows = db.execute(
            """SELECT id, CASE WHEN anonymous=0 THEN author END AS author, visibility, anonymous,
                      category, raw_text, headline, scope_type, tickers_json, sectors_json,
                      direction, created_at, expires_at
               FROM circle_intel_items WHERE visibility='circle' AND expires_at>?
               ORDER BY created_at DESC, id DESC LIMIT ?""",
            [int(time.time()), limit],
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["anonymous"] = bool(item["anonymous"])
        if item["anonymous"]:
            item.pop("author")
        item["tickers"] = _stored_labels(item.pop("tickers_json"))
        item["sectors"] = _stored_labels(item.pop("sectors_json"))
        items.append(item)
    return items


_RECOVERABLE_STATES = frozenset({"timeout", "error", "no_data", "degraded"})
_RETRYABLE_ERROR_CODES = frozenset(
    {
        "timeout",
        "unavailable",
        "upstream_error",
        "rate_limited",
        "stale_data",
        "source_timeout",
        "network_error",
        "http_error",
    }
)
_PUBLIC_ERROR_CODES = _RETRYABLE_ERROR_CODES | frozenset(
    {
        "unauthorized",
        "forbidden",
        "invalid_request",
        "invalid_arguments",
        "unknown_tool",
        "no_data",
        "empty_result",
        "partial_unavailable",
        "not_found",
        "report_not_found",
        "symbol_not_covered",
        "contract_not_supported",
        "product_not_listed",
        "invalid_range",
        "range_too_large",
        "range_before_source_history",
        "unit_incompatible",
        "unit_unverified",
        "automated_access_restricted",
        "access_denied",
        "challenge_unsolved",
        "insufficient_settled_contracts",
        "invalid_source_data",
    }
)


def _is_retryable(code: str | None) -> bool | None:
    return None if code is None else code in _RETRYABLE_ERROR_CODES


@dataclass
class _ToolTelemetry:
    status: str = "idle"
    calls: int = 0
    last_call_at: int | None = None
    last_success_at: int | None = None
    total_latency_ms: float = 0.0
    last_latency_ms: float | None = None
    cold_latency_ms: float | None = None
    warm_latency_ms: float | None = None
    error_code: str | None = None
    last_cache_hit: bool | None = None

    def snapshot(self, name: str) -> dict:
        return {
            "name": name,
            "status": self.status,
            "calls": self.calls,
            "last_success_at": self.last_success_at,
            "latency_ms": self.last_latency_ms,
            "avg_latency_ms": round(self.total_latency_ms / self.calls, 3) if self.calls else None,
            "last_latency_ms": self.last_latency_ms,
            "cold_latency_ms": self.cold_latency_ms,
            "warm_latency_ms": self.warm_latency_ms,
            "last_cache_hit": self.last_cache_hit,
            "latency_warning": self.last_latency_ms is not None
            and self.last_latency_ms > _LATENCY_WARNING_MS,
            "error_code": self.error_code,
            "retryable": _is_retryable(self.error_code),
        }


_telemetry: dict[str, _ToolTelemetry] = {}
_telemetry_lock = Lock()
_diagnostic_count_cache: tuple[Path, float, int] | None = None
_diagnostic_revision = ""
_diagnostic_count_lock = Lock()


def reset_tool_telemetry_for_tests() -> None:
    global _diagnostic_count_cache, _rate_limited_since_boot
    with _telemetry_lock:
        _telemetry.clear()
    with _rate_lock:
        _recent_calls.clear()
        _rate_limited_since_boot = 0
    with _diagnostic_count_lock:
        _diagnostic_count_cache = None
    clear_all_swr_caches()
    market_thermometer.reset_thermometer_caches_for_tests()
    futures_spot_history.reset_spot_cache_for_tests()
    futures_workspace.reset_universe_cache_for_tests()


def _has_partial_payload(data: dict) -> bool:
    for field in (
        "items",
        "bars",
        "observations",
        "quotes",
        "equities",
        "chains",
        "securities",
        "futures_wind_vane",
        "cross_spreads",
        "leading_sectors",
        "lagging_sectors",
    ):
        value = data.get(field)
        if isinstance(value, (list, dict)) and value:
            return True

    latest = data.get("latest")
    # Futures snapshots can carry an all-null quote object when the series fails.
    if isinstance(latest, dict) and any(value is not None for value in latest.values()):
        return True

    for field in (
        "warehouse_receipt",
        "exchange_daily",
        "contract_dates",
        "exchange_parameters",
        "fundamental_supply",
    ):
        report = data.get(field)
        if isinstance(report, dict) and report.get("status") == "collected":
            return True

    margin = data.get("market_margin")
    if isinstance(margin, dict) and margin and margin.get("status") != "unavailable":
        return True
    return any(
        data.get(field) is not None
        for field in (
            "advance_count",
            "advancers",
            "decliners",
            "up_count",
            "down_count",
            "sentiment_score",
            "total_turnover_cny",
            "turnover_yi",
        )
    )


def _is_normal_etf_flow_lag(data: dict) -> bool:
    if data.get("status") == "stale":
        return False
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return False
    lagged = [row for row in items if isinstance(row, dict) and row.get("stale") is True]
    if not lagged:
        return False
    for row in lagged:
        if row.get("flow_status") != "update_lag":
            return False
        obs_day = row.get("date")
        quote_day = row.get("latest_quote_date")
        if not (isinstance(obs_day, str) and isinstance(quote_day, str)):
            return False
        try:
            gap_days = (date.fromisoformat(quote_day[:10]) - date.fromisoformat(obs_day[:10])).days
        except ValueError:
            return False
        if not 0 <= gap_days <= 4:
            return False
    return True


def _is_cache_hit(data) -> bool:
    return isinstance(data, dict) and (
        data.get("cached") is True
        or data.get("cache_hit") is True
        or (bool(data.get("symbol_count")) and data.get("cache_hit_count") == data["symbol_count"])
    )


def _equity_coverage(tool: str, value) -> str | None:
    """Count usable observations, not the non-empty containers that carry them."""
    if tool not in {"ashare_quotes", "ashare_observations", "ashare_fundamentals"}:
        return None
    rows = value
    if isinstance(value, dict):
        for key in ("quotes", "items", "observations", "rows"):
            if key in value:
                rows = value[key]
                break
    if isinstance(rows, dict):
        # Flat quote maps may carry envelope metadata next to the actual symbols.
        if rows is value:
            rows = [row for key, row in rows.items() if str(key)[-6:].isdigit() and len(str(key)) >= 6]
            if not rows and value.get("status"):
                return None  # Status-only response, handled by the envelope validator.
        else:
            rows = list(rows.values())
    if not isinstance(rows, list) or not rows:
        return "no_data"
    usable = stale = 0
    for row in rows:
        if not isinstance(row, dict) or row.get("status") in (
            "unavailable",
            "pit_filtered_unavailable",
            "error",
            "empty",
            "no_data",
        ):
            continue
        if row.get("stale") is True or row.get("status") == "stale":
            stale += 1
            continue
        if not row or row.get("pit_verified") is False:
            continue
        usable += 1
    if not usable:
        return "stale_data" if stale else "no_data"
    if usable < len(rows) or (isinstance(value, dict) and value.get("unavailable_symbols")):
        return "partial_unavailable"
    return "available"


def _observe_result(data, tool_name: str = "") -> tuple[str, str | None]:
    coverage = _equity_coverage(tool_name, data)
    if coverage == "no_data":
        return "no_data", "no_data"
    if coverage in {"stale_data", "partial_unavailable"}:
        return "degraded", coverage
    if isinstance(data, list) and not data:
        if tool_name == "circle_public_intel":
            return "healthy", None
        return "no_data", "no_data"
    if isinstance(data, dict):
        status = data.get("status")
        if status == "stale" or (
            data.get("stale") is True
            and not (tool_name == "etf_share_flows" and _is_normal_etf_flow_lag(data))
        ):
            return "degraded", "stale_data"
        cache_hit = _is_cache_hit(data)
        if (
            tool_name == "ashare_sasac_dividend_screen"
            and status in ("ok", "partial")
            and type(data.get("checked_count")) is int
            and data["checked_count"] > 0
        ):
            return ("cache_hit" if cache_hit else "healthy"), None
        if status == "partial":
            if cache_hit:
                return "cache_hit", None
            if _has_partial_payload(data):
                return "healthy", None
            return "no_data", "partial_unavailable"
        if status in ("unavailable", "spot_history_unavailable", "not_found") or (
            data.get("items") == [] and data.get("unavailable_symbols")
        ):
            code = data.get("error_code")
            return "no_data", code if isinstance(code, str) and code in _PUBLIC_ERROR_CODES else "no_data"
        if isinstance(data.get("provenance"), dict) and data["provenance"].get("stale") is True:
            return "degraded", "stale_data"
        if tool_name != "platform_health_probe" and (
            not data
            or (
                data.get("items") == []
                and not data.get("checked_symbols")
                and not data.get("unavailable_symbols")
                and not _has_partial_payload(data)
            )
        ):
            return "no_data", "no_data"
        if cache_hit:
            return "cache_hit", None
    return "healthy", None


def _record_telemetry(
    name: str, started: float, status: str, error_code: str | None, *, cache_hit: bool = False
) -> None:
    latency = (time.monotonic() - started) * 1000
    rounded = round(latency, 3)
    with _telemetry_lock:
        record = _telemetry.setdefault(name, _ToolTelemetry())
        record.last_call_at = int(time.time())
        record.last_cache_hit = cache_hit if error_code != "rate_limited" else None
        if record.status in _RECOVERABLE_STATES and (
            status == "healthy" or (status == "cache_hit" and record.error_code == "rate_limited")
        ):
            status = "recovered"
        # A rejected request has latency and a status but no sensor read.
        if error_code != "rate_limited":
            if status in {"healthy", "recovered", "cache_hit", "degraded"}:
                record.last_success_at = record.last_call_at
            if not cache_hit and record.cold_latency_ms is None:
                record.cold_latency_ms = rounded
            if cache_hit and status in {"healthy", "recovered", "cache_hit", "degraded"}:
                record.warm_latency_ms = rounded
        record.calls += 1
        record.total_latency_ms += latency
        record.last_latency_ms = rounded
        record.status = status
        record.error_code = error_code


def _peek_cached_diagnostics_24h_errors() -> int | None:
    cached = _diagnostic_count_cache
    if cached is not None:
        path, expires_at, count = cached
        if path == database.DB_PATH and time.monotonic() < expires_at:
            return count
    return None


def _diagnostics_24h_errors(now: int) -> int:
    global _diagnostic_count_cache, _diagnostic_revision
    path = database.DB_PATH
    with _diagnostic_count_lock:
        if (count := _peek_cached_diagnostics_24h_errors()) is not None:
            return count
        with get_db() as db:
            errors = (
                db.execute(
                    """SELECT COUNT(*) FROM diagnostic_events
                       WHERE severity IN ('error', 'critical') AND last_seen BETWEEN ? AND ?""",
                    [now - 86400, now],
                ).fetchone()[0]
                if _has_table(db, "diagnostic_events")
                else 0
            )
        _diagnostic_revision = _read_deployed_revision()
        _diagnostic_count_cache = (path, time.monotonic() + _DIAGNOSTIC_COUNT_TTL, errors)
        return errors


def _build_platform_health_probe(now: int, errors: int) -> dict:
    revision = _diagnostic_revision
    with _telemetry_lock:
        tools = [_telemetry.get(name, _ToolTelemetry()).snapshot(name) for name in _TOOLS]
    return {
        "status": "ready",
        "version": APP_VERSION,
        "deployed_revision": revision if re.fullmatch(r"[0-9a-fA-F]{40}", revision) else "",
        "diagnostics_24h_errors": errors,
        "latency_warning_ms": int(_LATENCY_WARNING_MS),
        "timestamp": now,
        "tools": tools,
    }


def platform_health_probe() -> dict:
    now = int(time.time())
    return _build_platform_health_probe(now, _diagnostics_24h_errors(now))


async def _read_database(reader, **kwargs):
    return await get_manager().run_blocking("request", reader, **kwargs)


async def _platform_health_probe_read() -> dict:
    errors = _peek_cached_diagnostics_24h_errors()
    if errors is None:
        return await _read_database(platform_health_probe)
    return _build_platform_health_probe(int(time.time()), errors)


@dataclass(frozen=True)
class Tool:
    description: str
    arguments: type[ClosedModel]
    read: Callable[..., Awaitable]
    timeout: int | None = None
    list_limit: int | None = None


def _registered_tool(
    name: str,
    arguments: type[ClosedModel],
    read: Callable[..., Awaitable],
    *,
    timeout: int | None = None,
    list_limit: int | None = None,
) -> Tool:
    spec = SENSOR_METADATA[name]
    return Tool(
        spec.description,
        arguments,
        read,
        timeout=timeout if timeout is not None else spec.timeout,
        list_limit=list_limit if list_limit is not None else spec.list_limit,
    )


_TOOLS = {
    "market_thermometer": _registered_tool(
        "market_thermometer", ClosedModel, market_thermometer.fetch_market_thermometer
    ),
    "etf_opportunity_pool": _registered_tool(
        "etf_opportunity_pool", ClosedModel, market_thermometer.fetch_curated_etf_pool
    ),
    "ashare_observations": _registered_tool(
        "ashare_observations", ObservationArgs, market_thermometer.fetch_symbol_observations
    ),
    "ashare_quotes": _registered_tool("ashare_quotes", QuoteArgs, market_thermometer.fetch_autopilot_quotes),
    "ashare_kline": _registered_tool("ashare_kline", KlineArgs, ashare_kline),
    "ashare_kline_batch": _registered_tool("ashare_kline_batch", KlineBatchArgs, ashare_kline_batch),
    "market_breadth_sentiment": _registered_tool(
        "market_breadth_sentiment",
        BreadthSentimentArgs,
        market_breadth.fetch_market_breadth_sentiment,
    ),
    "margin_and_capital_flows": _registered_tool(
        "margin_and_capital_flows", MarginCapitalFlowsArgs, fetch_margin_and_capital_flows
    ),
    "futures_term_structure": _registered_tool(
        "futures_term_structure", FuturesTermStructureArgs, futures_term_structure.snapshot
    ),
    "ashare_industry_constituents": _registered_tool(
        "ashare_industry_constituents", IndustryArgs, constituents
    ),
    "ashare_fundamentals": _registered_tool("ashare_fundamentals", FundamentalsArgs, ashare_fundamentals),
    "ashare_calendar": _registered_tool("ashare_calendar", AShareCalendarArgs, ashare_calendar_read),
    "ashare_sasac_dividend_screen": _registered_tool(
        "ashare_sasac_dividend_screen", SasacDividendScreenArgs, ashare_sasac_dividend_screen_read
    ),
    "etf_share_flows": _registered_tool("etf_share_flows", EtfShareFlowArgs, etf_share_flows_read),
    "equity_valuation_percentiles": _registered_tool(
        "equity_valuation_percentiles", EquityValuationArgs, equity_valuation_percentiles_read
    ),
    "futures_wind_vane": _registered_tool("futures_wind_vane", WindVaneArgs, futures_wind_vane),
    "futures_snapshot": _registered_tool("futures_snapshot", SnapshotArgs, futures_snapshot_read),
    "supply_chain_bridge": _registered_tool(
        "supply_chain_bridge", SupplyChainArgs, futures_equity_bridge.fetch_supply_chain_bridge
    ),
    "dragon_tiger_overview": _registered_tool(
        "dragon_tiger_overview", DragonTigerArgs, dragon_tiger_overview
    ),
    "global_macro_parity": _registered_tool("global_macro_parity", GlobalMacroArgs, global_macro_parity),
    "futures_spot_history": _registered_tool(
        "futures_spot_history",
        SpotHistoryMcpArgs,
        futures_spot_history_read,
        timeout=futures_spot_history.TOTAL_SECONDS + 5,
        list_limit=_SPOT_HISTORY_MAX,
    ),
    "radar_recent_events": _registered_tool(
        "radar_recent_events", RadarArgs, partial(_read_database, radar_recent_events)
    ),
    "circle_public_intel": _registered_tool(
        "circle_public_intel", CircleArgs, partial(_read_database, circle_public_intel)
    ),
    "platform_health_probe": _registered_tool(
        "platform_health_probe", ClosedModel, _platform_health_probe_read
    ),
}

_TOOL_CATEGORIES = {name: spec.category for name, spec in SENSOR_METADATA.items()}


def get_mcp_ops_summary() -> dict:
    now = int(time.time())
    token_configured = bool(load_tokens()["mcp_read"])
    with _rate_lock:
        _prune_recent_calls(time.monotonic())
        recent_1m_calls = len(_recent_calls)
        utilization_pct = round(recent_1m_calls * 100.0 / _CALLS_PER_MINUTE, 1)
        rate_limited_since_boot = _rate_limited_since_boot

    failed_24h = slow_24h = 0
    try:
        with get_db() as db:
            if _has_table(db, "activity_events"):
                failed_24h, slow_24h = db.execute(
                    """SELECT
                           COUNT(CASE WHEN status = 'failed' THEN 1 END),
                           COUNT(CASE WHEN status != 'failed' AND
                                           (status = 'slow' OR duration_ms >= 3000) THEN 1 END)
                       FROM activity_events
                       WHERE created_at >= ? AND feature = 'mcp'""",
                    [now - 86400],
                ).fetchone()
    except sqlite3.Error:
        # Keep in-memory telemetry available if the activity database cannot be read.
        pass

    sensors = []
    with _telemetry_lock:
        for name, tool in _TOOLS.items():
            record = _telemetry.get(name, _ToolTelemetry())
            sensors.append(
                {
                    **record.snapshot(name),
                    "category": _TOOL_CATEGORIES.get(name, "other"),
                    "description": tool.description,
                    "last_call_at": record.last_call_at,
                    "timeout_seconds": tool.timeout or _CALL_TIMEOUT,
                }
            )

    healthy_statuses = {"healthy", "recovered", "cache_hit"}
    non_failure_statuses = healthy_statuses | {"idle", "degraded"}
    healthy_sensors = sum(1 for sensor in sensors if sensor["status"] in healthy_statuses)
    degraded_sensors = sum(1 for sensor in sensors if sensor["status"] == "degraded")
    failed_sensors = sum(1 for sensor in sensors if sensor["status"] not in non_failure_statuses)
    idle_sensors = sum(1 for sensor in sensors if sensor["status"] == "idle")
    sensor_count = len(sensors)
    last_call_at = max(
        (sensor["last_call_at"] for sensor in sensors if sensor["last_call_at"] is not None),
        default=None,
    )

    if not token_configured:
        status = "unconfigured"
    elif failed_sensors or degraded_sensors or failed_24h or rate_limited_since_boot:
        status = "degraded"
    else:
        status = "ok"

    return {
        "status": status,
        "checked_at": now,
        "token_configured": token_configured,
        "latest_protocol_version": _LATEST_PROTOCOL_VERSION,
        "protocol_versions": sorted(_PRISM_MCP_VERSIONS),
        "rate_limit": {
            "window_seconds": _RATE_WINDOW_SECONDS,
            "limit_per_minute": _CALLS_PER_MINUTE,
            "recent_1m_calls": recent_1m_calls,
            "utilization_pct": utilization_pct,
            "rate_limited_since_boot": rate_limited_since_boot,
        },
        "totals": {
            "sensor_count": sensor_count,
            "active_sensors": sensor_count - idle_sensors,
            "healthy_sensors": healthy_sensors,
            "degraded_sensors": degraded_sensors,
            "failed_sensors": failed_sensors,
            "idle_sensors": idle_sensors,
            "total_calls_since_boot": sum(int(sensor["calls"]) for sensor in sensors),
            "last_call_at": last_call_at,
            "anomalies_24h": {"failed_requests": int(failed_24h), "slow_requests": int(slow_24h)},
        },
        "sensors": sensors,
    }


def _tool_list() -> dict:
    return {
        "tools": [
            {
                "name": name,
                "title": SENSOR_METADATA[name].title_cn,
                "description": tool.description,
                "inputSchema": tool.arguments.model_json_schema(),
                "annotations": {"readOnlyHint": True, "destructiveHint": False},
                "_meta": SENSOR_METADATA[name].mcp_meta(_CALL_TIMEOUT),
            }
            for name, tool in _TOOLS.items()
        ]
    }


def _prune_recent_calls(now: float) -> None:
    # The caller holds _rate_lock.
    cutoff = now - _RATE_WINDOW_SECONDS
    while _recent_calls and _recent_calls[0] <= cutoff:
        _recent_calls.popleft()


def _admit_call() -> bool:
    global _rate_limited_since_boot
    # All consumers share the one read token. Keep the budget in memory so no
    # request writes a row to the site's rate-limit or user tables.
    with _rate_lock:
        now = time.monotonic()
        _prune_recent_calls(now)
        if len(_recent_calls) >= _CALLS_PER_MINUTE:
            _rate_limited_since_boot += 1
            return False
        _recent_calls.append(now)
        return True


def _tool_error(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "retryable": bool(_is_retryable(code))}}


def _set_request_tool(request: Request, name: object) -> None:
    # Unknown names can contain arbitrary request data. Keep only registered identifiers.
    request.state.mcp_tool_name = name if isinstance(name, str) and name in _TOOLS else ""


def _tool_json(result: dict) -> tuple[dict, bytes]:
    try:
        content = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        result = _tool_error("unavailable", "MCP 工具数据暂不可用")
        content = json.dumps(result, ensure_ascii=False).encode("utf-8")
    return result, content


async def _execute(call: ToolCall) -> dict:
    tool = _TOOLS.get(call.name)
    if tool is None:
        return _tool_error("unknown_tool", "MCP 工具不存在")
    try:
        arguments = tool.arguments.model_validate(call.arguments).model_dump()
    except ValidationError:
        return _tool_error("invalid_arguments", "MCP 工具参数无效")
    started = time.monotonic()
    if call.name != "platform_health_probe" and not _admit_call():
        _record_telemetry(call.name, started, "degraded", "rate_limited")
        return _tool_error("rate_limited", "MCP 工具请求过于频繁")
    try:
        async with asyncio.timeout(tool.timeout if tool.timeout is not None else _CALL_TIMEOUT):
            result = await tool.read(**arguments)
        safe_data = (
            safe_result(result, list_limit=tool.list_limit)
            if tool.list_limit is not None
            else safe_result(result)
        )
        data = source_display_payload(safe_data)
    except TimeoutError:
        _record_telemetry(call.name, started, "timeout", "timeout")
        return _tool_error("timeout", "MCP 工具调用超时")
    except Exception:
        _record_telemetry(call.name, started, "error", "unavailable")
        return _tool_error("unavailable", "MCP 工具数据暂不可用")
    status, error_code = _observe_result(data, call.name)
    _record_telemetry(call.name, started, status, error_code, cache_hit=_is_cache_hit(data))
    return {"ok": True, "tool": call.name, "data": data}


@router.get("/tools")
async def list_tools():
    return JSONResponse(_tool_list(), headers=_HEADERS)


def _symbol_directory():
    from .market.akshare_provider import _stock_list_cache

    frame = _stock_list_cache()
    if frame is None or frame.empty:
        return []
    names = {}
    for code, name in frame[["code", "name"]].itertuples(index=False, name=None):
        if not isinstance(code, str) or not isinstance(name, str):
            continue
        try:
            instrument = market_thermometer.classify_ashare_instrument(code.strip())
        except ValueError:
            continue
        name = name.strip()
        if instrument["asset_kind"] == "stock" and re.fullmatch(r"[^<>\x00-\x1f]{1,80}", name):
            names[instrument["symbol"]] = name
    return [{"symbol": code, "name": name} for code, name in sorted(names.items())]


@router.get("/symbols")
@async_work("market")
async def list_symbols(request: Request):
    """Read-only lookup metadata. Clients resolve names locally without sending questions."""
    if request.query_params:
        raise HTTPException(400, "证券目录不接受查询参数", headers=_HEADERS)
    if not _admit_call():
        raise HTTPException(429, "证券目录请求过于频繁", headers=_HEADERS)
    try:
        async with asyncio.timeout(_CALL_TIMEOUT):
            items = await get_manager().run_blocking("market", _symbol_directory)
    except (TimeoutError, ValueError, KeyError, OSError):
        items = []
    if not items:
        raise HTTPException(503, "证券目录暂不可用", headers=_HEADERS)
    return JSONResponse({"items": items}, headers=_HEADERS)


@router.post("/call")
async def call_tool(request: Request):
    try:
        call = await read_model_body(request, CallRequest)
    except HTTPException as exc:
        request.state.mcp_error_code = "invalid_request"
        return JSONResponse(
            _tool_error("invalid_request", "MCP 请求格式无效"), status_code=exc.status_code, headers=_HEADERS
        )
    _set_request_tool(request, call.name)
    response, content = _tool_json(await _execute(call))
    if response["ok"] is False:
        request.state.mcp_error_code = str(response["error"]["code"])
    return Response(content, media_type="application/json", headers=_HEADERS)


class RPCMessage(ClosedModel):
    jsonrpc: Literal["2.0"]
    id: str | int | None = None
    method: str = Field(min_length=1, max_length=128)
    params: object = Field(default_factory=dict)


class RPCParams(ClosedModel):
    meta: dict = Field(default_factory=dict, alias="_meta")


class RPCInitialize(RPCParams):
    protocolVersion: str
    capabilities: dict = Field(default_factory=dict)
    clientInfo: dict = Field(default_factory=dict)


class RPCToolList(RPCParams):
    cursor: str | None = None


class RPCToolCall(ToolCall, RPCParams):
    pass


def _rpc_error(request: Request, request_id, code: int, message: str, *, status: int = 200) -> JSONResponse:
    request.state.mcp_error_code = str(code)
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}},
        status_code=status,
        headers=_HEADERS,
    )


def _unique_fields(pairs) -> dict:
    fields = dict(pairs)
    if len(pairs) != len(fields):
        raise ValueError("duplicate JSON key")
    return fields


def _invalid_constant(_value):
    raise ValueError("non-finite JSON number")


@router.get("/rpc", include_in_schema=False)
async def rpc_stream():
    # Streamable HTTP permits a server that only answers POST with JSON.
    return Response(status_code=405, headers={**_HEADERS, "Allow": "POST"})


@router.post("/rpc")
async def rpc(request: Request):
    protocol_version = request.headers.get("mcp-protocol-version")
    if protocol_version is not None and protocol_version not in _PRISM_MCP_VERSIONS:
        return _rpc_error(request, None, -32600, "Unsupported MCP protocol version", status=400)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > _MAX_RPC_BODY:
            return _rpc_error(request, None, -32600, "Request too large", status=413)
        body.extend(chunk)

    try:
        payload = json.loads(
            body.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_invalid_constant
        )
    except (ValueError, RecursionError):
        return _rpc_error(request, None, -32700, "Parse error", status=400)
    try:
        message = RPCMessage.model_validate(payload)
        request_id = message.id
        if isinstance(request_id, str):
            request_id.encode("utf-8")
    except (ValidationError, UnicodeError):
        return _rpc_error(request, None, -32600, "Invalid request", status=400)

    if "id" not in message.model_fields_set:
        # Notifications cannot trigger reads and never receive a JSON-RPC reply.
        return Response(status_code=202, headers=_HEADERS)
    if request_id is None:
        return _rpc_error(request, None, -32600, "Invalid request", status=400)

    try:
        match message.method:
            case "initialize":
                requested = RPCInitialize.model_validate(message.params).protocolVersion
                result = {
                    "protocolVersion": requested
                    if requested in _PRISM_MCP_VERSIONS
                    else _LATEST_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "prism-data", "version": APP_VERSION},
                }
            case "ping":
                RPCParams.model_validate(message.params)
                result = {}
            case "tools/list":
                if RPCToolList.model_validate(message.params).cursor is not None:
                    return _rpc_error(request, request_id, -32602, "Invalid cursor")
                result = _tool_list()
            case "tools/call":
                if isinstance(message.params, dict):
                    _set_request_tool(request, message.params.get("name"))
                call = RPCToolCall.model_validate(message.params)
                response, content = _tool_json(await _execute(call))
                if response["ok"] is False:
                    error = response["error"]
                    if error["code"] in {"unknown_tool", "invalid_arguments"}:
                        return _rpc_error(request, request_id, -32602, error["message"])
                    request.state.mcp_error_code = str(error["code"])
                content_text = content.decode("utf-8")
                id_json = json.dumps(request_id, ensure_ascii=False)
                text_json = json.dumps(content_text, ensure_ascii=False)
                is_error = "false" if response["ok"] else "true"
                rpc_bytes = (
                    f'{{"jsonrpc":"2.0","id":{id_json},"result":{{"content":[{{"type":"text","text":{text_json}}}],'
                    f'"structuredContent":{content_text},"isError":{is_error}}}}}'
                ).encode()
                return Response(rpc_bytes, media_type="application/json", headers=_HEADERS)
            case _:
                return _rpc_error(request, request_id, -32601, "Method not found")
    except ValidationError:
        return _rpc_error(request, request_id, -32602, "Invalid params")

    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result}, headers=_HEADERS)
