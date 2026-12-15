"""Pydantic models for the indicator API."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TickerCode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
CandidateTickers = Annotated[list[TickerCode], Field(min_length=1, max_length=200)]
CandidateLabel = Annotated[str, Field(max_length=80)]
ScanOwnership = Literal["any", "central_sasac", "all_central", "local_sasac", "all_state"]
SCAN_MARKETS = ("SH", "SZ", "BJ")
SCAN_BOARDS = ("main", "gem", "star", "bse")


class TranslateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(..., min_length=1, max_length=4000)


class IndicatorCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    description: str = Field(default="", max_length=300)
    dsl: dict
    kind: str = Field(..., pattern="^(plot|signal)$")
    params: dict[str, Any] = Field(default_factory=dict)
    plan: dict[str, Any] = Field(default_factory=dict)
    visual: dict[str, Any] = Field(default_factory=dict)
    source: str = Field(default="", max_length=40)


class IndicatorUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=300)
    dsl: dict | None = None
    kind: str | None = Field(default=None, pattern="^(plot|signal)$")
    params: dict[str, Any] | None = None
    plan: dict[str, Any] | None = None
    visual: dict[str, Any] | None = None
    source: str | None = Field(default=None, max_length=40)


class EvalRequest(BaseModel):
    ticker: str = Field(..., min_length=1, max_length=32)
    period: str = Field(default="1d", max_length=8)
    kline: list[dict[str, Any]] | None = Field(default=None, max_length=500)
    params: dict[str, Any] = Field(default_factory=dict)
    float_shares: float | None = Field(default=None, ge=0)
    turnover_rate: float | None = Field(default=None, ge=0)
    volume_ratio: float | None = Field(default=None, ge=0)


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["watchlist", "market", "custom"] = "watchlist"
    tickers: CandidateTickers | None = None
    candidate_label: CandidateLabel = ""
    ticker_names: dict[str, str] = Field(default_factory=dict)
    period: str = Field(default="1d", pattern="^(1d|1w|1m)$")
    lookback: int = Field(default=120, ge=30, le=500)
    trigger_window: int = Field(default=5, ge=1, le=30)
    params: dict[str, Any] = Field(default_factory=dict)
    markets: list[str] = Field(default_factory=lambda: list(SCAN_MARKETS), max_length=3)
    boards: list[str] = Field(default_factory=lambda: list(SCAN_BOARDS), max_length=4)
    exclude_st: bool = True
    ownership_filter: ScanOwnership = "any"
    min_dividend_yield: float | None = Field(default=None, ge=0, le=30)
    min_turnover: float = Field(default=0, ge=0, le=100000000000)
    require_vol_above_mavol: bool = False
    mavol_window: int = Field(default=5, ge=2, le=120)
    min_turnover_rate: float | None = Field(default=None, ge=0, le=100)
    max_turnover_rate: float | None = Field(default=None, ge=0, le=100)
    min_vol_ratio: float | None = Field(default=None, ge=0, le=100)
    max_vol_ratio: float | None = Field(default=None, ge=0, le=100)
    min_change_pct: float | None = Field(default=None, ge=-35, le=35)
    max_change_pct: float | None = Field(default=None, ge=-35, le=35)
    min_float_mcap: float | None = Field(default=None, ge=0, le=100000)
    max_float_mcap: float | None = Field(default=None, ge=0, le=100000)
    require_yang_candle: bool = False
    require_above_ma20: bool = False
    position_zone: str = Field(default="any", pattern="^(any|low|mid|high)$")
    max_universe: int = Field(default=0, ge=0, le=6000)
    max_results: int = Field(default=100, ge=10, le=300)
    sort: str = Field(default="recent_signal", pattern="^(recent_signal|latest_value)$")
    direction: str = Field(default="desc", pattern="^(asc|desc)$")

    @field_validator("tickers", mode="before")
    @classmethod
    def _legacy_empty_pool(cls, value):
        return None if value == [] else value

    @model_validator(mode="after")
    def _custom_pool_required(self):
        if self.scope == "custom" and not self.tickers:
            raise ValueError("自定义股票池需要至少一个六位证券代码")
        return self
