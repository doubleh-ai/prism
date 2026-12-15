"""Shared input contracts for the read-only A-share sensors."""

from datetime import date, datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from ..request_validation import ClosedModel
from .clock import MARKET_TZ
from .models import PriceAdjustment


def ashare_code(symbol: str) -> str:
    from ..market_thermometer import classify_ashare_instrument

    return classify_ashare_instrument(symbol)["symbol"]


def calendar_date(value: str) -> str:
    date.fromisoformat(value)
    return value


AShareCode = Annotated[str, Field(pattern=r"^[0-9]{6}$"), AfterValidator(ashare_code)]
CalendarDate = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(calendar_date)]
AShareSymbols = Annotated[list[AShareCode], Field(min_length=1, max_length=30)]
OwnershipScope = Literal["central_sasac", "all_central", "local_sasac", "all_state"]


def _quote_code(symbol: str) -> str:
    from .series_store import is_index_symbol

    lowered = symbol.lower()
    return lowered if is_index_symbol(lowered) else ashare_code(lowered)


QuoteCode = Annotated[str, Field(pattern=r"^(?:[sS][hHzZ]|[bB][jJ])?[0-9]{6}$"), AfterValidator(_quote_code)]


class KlineBatchArgs(ClosedModel):
    symbols: list[QuoteCode] = Field(min_length=1, max_length=30)
    period: Literal["daily", "weekly", "monthly"] = "daily"
    limit: int = Field(default=250, ge=5, le=500)
    adjustment: PriceAdjustment = "none"


class BreadthSentimentArgs(ClosedModel):
    include_sectors: bool = True


class MarginCapitalFlowsArgs(ClosedModel):
    symbols: AShareSymbols | None = None
    days: int = Field(default=20, ge=5, le=60)


class AShareObservationArgs(ClosedModel):
    symbols: AShareSymbols


class SasacDividendScreenArgs(ClosedModel):
    ownership_scope: OwnershipScope = "central_sasac"
    symbols: list[AShareCode] | None = Field(default=None, min_length=1, max_length=50)
    min_dividend_yield_pct: float = Field(default=3.5, ge=0.0, le=30.0)
    min_consecutive_years: int = Field(default=1, ge=0, le=20)
    exclude_st: bool = True
    limit: int = Field(default=20, ge=1, le=50)


class SensorDateRange(ClosedModel):
    start_date: CalendarDate | None = None
    end_date: CalendarDate | None = None

    @model_validator(mode="after")
    def chronological_range(self) -> Self:
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must not follow end_date")
        return self


class AShareCalendarArgs(SensorDateRange):
    symbols: AShareSymbols
    as_of: CalendarDate | None = None

    @model_validator(mode="after")
    def effective_range(self) -> Self:
        anchor = date.fromisoformat(self.as_of) if self.as_of else datetime.now(MARKET_TZ).date()
        try:
            start = self.start_date or (anchor - timedelta(days=7)).isoformat()
            end = self.end_date or (anchor + timedelta(days=90)).isoformat()
        except OverflowError as exc:
            raise ValueError("calendar window exceeds date bounds") from exc
        if start > end:
            raise ValueError("start_date must not follow end_date")
        return self


class EtfShareFlowArgs(SensorDateRange):
    symbols: AShareSymbols | None = None
    limit: int = Field(default=30, ge=1, le=250)

    @model_validator(mode="after")
    def effective_range(self) -> Self:
        if (
            self.end_date is None
            and self.start_date
            and self.start_date > datetime.now(MARKET_TZ).date().isoformat()
        ):
            raise ValueError("start_date must not follow end_date")
        return self


class EquityValuationArgs(ClosedModel):
    symbols: AShareSymbols
    as_of: CalendarDate | None = None
    history_days: int = Field(default=0, ge=0, le=120)
