"""Authenticated FastAPI routes for quotes, fundamentals and public market sensors.

Every endpoint requires a session before any provider call. The endpoints
are GET-only, so no CSRF header is required.
"""

import asyncio
import inspect
import logging
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..auth import require_auth
from ..source_urls import source_display_payload
from ..work_adapters import MAINTENANCE_HOLD_DETAIL
from ..work_lifecycle import LifecycleError
from .factory import get_chain
from .models import PriceAdjustment, SearchHit
from .provider import NoProviderAvailable, ProviderNotFound
from .sensor_args import AShareCalendarArgs, AShareCode, CalendarDate, EquityValuationArgs, EtfShareFlowArgs

log = logging.getLogger("stock-app")


def _require_market_session(request: Request) -> str:
    # Keep optional=False fixed rather than exposing it as an injectable query.
    return require_auth(request)


router = APIRouter(prefix="/api", dependencies=[Depends(_require_market_session)])

# Tickers: 6 digits (A-share) or HK 5-digit / US alpha-numeric.
# Loose pattern — providers will reject truly bogus ones with NotFound.
_TICKER_RE = re.compile(r"^[A-Za-z0-9.\-]{1,16}$")
_A_SHARE_CODE_RE = re.compile(r"^(?:sh|sz|bj)?(\d{6})(?:\.(?:sh|sz|bj))?$", re.I)


def _validate_ticker(ticker: str) -> str:
    ticker = ticker.strip()
    if not _TICKER_RE.match(ticker):
        raise HTTPException(status_code=400, detail="invalid ticker")
    return ticker


def _market_for_code(code: str) -> str | None:
    if code.startswith("6"):
        return "SH"
    if code.startswith(("0", "3")):
        return "SZ"
    if code.startswith(("4", "8", "92")):
        return "BJ"
    return None


def _direct_code_hit(query: str) -> SearchHit | None:
    match = _A_SHARE_CODE_RE.match(query.strip())
    if not match:
        return None
    code = match.group(1)
    return SearchHit(ticker=code, name=code, market=_market_for_code(code))


@router.get("/quote/{ticker}")
async def api_quote(ticker: str, request: Request):
    ticker = _validate_ticker(ticker)
    try:
        quote, stale = await get_chain().get_quote(ticker)
    except NoProviderAvailable as e:
        return JSONResponse(
            status_code=503,
            content={"error": "no_provider_available", "detail": str(e)},
        )
    except ProviderNotFound:
        raise HTTPException(404, "ticker not found")
    return quote.model_dump()


@router.get("/quotes")
async def api_quotes_batch(request: Request, tickers: str = ""):
    """Fetch quotes for up to twenty comma-separated tickers."""
    ticker_list = [t.strip() for t in tickers.split(",") if t.strip()][:20]
    if not ticker_list:
        return JSONResponse(status_code=400, content={"error": "no tickers"})
    valid_tickers = [ticker for ticker in ticker_list if _TICKER_RE.fullmatch(ticker)]
    chain = get_chain()
    get_quotes_batch = getattr(chain, "get_quotes_batch", None)
    has_batch = callable(get_quotes_batch) and (
        inspect.getattr_static(chain, "get_quotes_batch", None) is not None
        or inspect.iscoroutinefunction(get_quotes_batch)
    )

    async def _one(sym: str):
        try:
            quote, _ = await chain.get_quote(sym)
            return sym, quote.model_dump()
        except Exception:
            return sym, {"error": "unavailable"}

    if valid_tickers and has_batch:
        quotes = await get_quotes_batch(valid_tickers)
    else:
        quotes = dict(await asyncio.gather(*(_one(ticker) for ticker in valid_tickers)))
    return {"quotes": {ticker: quotes.get(ticker, {"error": "unavailable"}) for ticker in ticker_list}}


@router.get("/quote/{ticker}/kline")
async def api_kline(
    ticker: str,
    request: Request,
    period: str = "1d",
    limit: int = 120,
    adjustment: PriceAdjustment = "none",
):
    from .kline_reads import _serialize_bar
    from .models import describe_kline

    ticker = _validate_ticker(ticker)
    if period not in ("1d", "1w", "1m", "5m", "15m", "30m", "60m"):
        raise HTTPException(400, "invalid period")
    if limit < 1 or limit > 500:
        raise HTTPException(400, "limit must be 1..500")
    try:
        kls, stale = await get_chain().get_kline(ticker, period=period, limit=limit, adjustment=adjustment)
    except NoProviderAvailable as e:
        return JSONResponse(
            status_code=503,
            content={"error": "no_provider_available", "detail": str(e)},
        )
    return {
        "ticker": ticker,
        "period": period,
        "kline": [_serialize_bar(k, include_provenance=False) for k in kls],
        **describe_kline(kls, stale=stale),
    }


@router.get("/fundamentals/{ticker}")
async def api_fundamentals(ticker: str, request: Request):
    ticker = _validate_ticker(ticker)
    try:
        fund, stale = await get_chain().get_fundamentals(ticker)
    except NoProviderAvailable as e:
        return JSONResponse(
            status_code=503,
            content={"error": "no_provider_available", "detail": str(e)},
        )
    except ProviderNotFound:
        raise HTTPException(404, "ticker not found")
    return fund.model_dump(exclude={"quarterly_filings"})


_CsvCodes = Annotated[str, Field(pattern=r"^[0-9]{6}(,[0-9]{6}){0,29}$", max_length=209)]


class _ValuationDateQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: CalendarDate | None = None


class _ValuationBatchQuery(_ValuationDateQuery):
    symbols: _CsvCodes


class _CalendarQuery(_ValuationBatchQuery):
    start_date: CalendarDate | None = None
    end_date: CalendarDate | None = None


class _EtfFlowQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbols: _CsvCodes | None = None
    start_date: CalendarDate | None = None
    end_date: CalendarDate | None = None
    limit: int = Field(default=30, ge=1, le=250)
    bg: Literal["1", "true"] | None = Field(default=None, exclude=True)


class _MarketThermometerQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bg: Literal["1", "true"] | None = None


async def _read_sensor(read, contract, query, ticker=None):
    values = query.model_dump()
    symbols = values.pop("symbols", None)
    values["symbols"] = [ticker] if ticker is not None else symbols.split(",") if symbols else None
    try:
        arguments = contract.model_validate(values)
        result = await read(**arguments.model_dump())
    except LifecycleError:
        raise HTTPException(503, MAINTENANCE_HOLD_DETAIL) from None
    except ValueError:
        raise HTTPException(422, "市场数据参数无效") from None
    return source_display_payload(result)


@router.get("/market/calendar")
async def api_ashare_calendar(query: Annotated[_CalendarQuery, Query()]):
    from ..ashare_calendar import fetch_ashare_calendar

    return await _read_sensor(fetch_ashare_calendar, AShareCalendarArgs, query)


@router.get("/market/etf-flows")
async def api_etf_share_flows(query: Annotated[_EtfFlowQuery, Query()]):
    from ..etf_flows import fetch_etf_share_flows

    return await _read_sensor(fetch_etf_share_flows, EtfShareFlowArgs, query)


@router.get("/market/thermometer")
async def api_market_thermometer(query: Annotated[_MarketThermometerQuery, Query()]):
    from ..market_breadth import fetch_breadth_summary

    try:
        summary = await fetch_breadth_summary()
    except LifecycleError:
        raise HTTPException(503, MAINTENANCE_HOLD_DETAIL) from None
    return source_display_payload({"breadth_summary": summary})


@router.get("/valuation-percentiles")
async def api_valuation_percentiles(query: Annotated[_ValuationBatchQuery, Query()]):
    from .valuation_percentiles import fetch_equity_valuation_percentiles

    return await _read_sensor(fetch_equity_valuation_percentiles, EquityValuationArgs, query)


@router.get("/valuation-percentiles/{ticker}")
async def api_single_valuation_percentiles(
    ticker: AShareCode, query: Annotated[_ValuationDateQuery, Query()]
):
    from .valuation_percentiles import fetch_equity_valuation_percentiles

    return await _read_sensor(fetch_equity_valuation_percentiles, EquityValuationArgs, query, ticker)


@router.get("/search")
async def api_search(request: Request, q: str = "", limit: int = 10):
    q = q.strip()
    if not q or len(q) > 32:
        return {"hits": []}
    if limit < 1 or limit > 50:
        limit = 10
    hits = await get_chain().search(q, limit=limit)
    direct = _direct_code_hit(q)
    if direct and not any(h.ticker == direct.ticker for h in hits):
        hits = [direct] + hits[: max(0, limit - 1)]
    return {"hits": [h.model_dump() for h in hits]}


@router.get("/data-providers")
async def api_data_providers(request: Request):
    health = await get_chain().health()
    providers = [{"name": name, "healthy": ok} for name, ok in health.items()]
    return {"providers": providers}
