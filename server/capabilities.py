"""Explicit, user-scoped platform tools for the conversational research agent.

The stdio subprocess has no database or engine access. It calls this router with
a short-lived run credential, so background work stays in the application process.
No tool accepts a URL, SQL, shell command, file path, username or session cookie.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import re
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .analysis_engine import ANALYSIS_EXECUTION_NOTICE, require_analysis_execution
from .auth import require_auth
from .config import CAPABILITY_TOKEN_TTL
from .database import check_rate_limit, get_db
from .indicators.models import ScanOwnership
from .market.sensor_args import (
    AShareCalendarArgs,
    AShareObservationArgs,
    BreadthSentimentArgs,
    EquityValuationArgs,
    EtfShareFlowArgs,
    KlineBatchArgs,
    MarginCapitalFlowsArgs,
    SasacDividendScreenArgs,
)
from .request_validation import ClosedModel
from .source_urls import source_display_payload
from .work_lifecycle import Lease, LifecycleError, current_lease, get_manager

router = APIRouter(prefix="/api")
Ticker = Annotated[str, Field(pattern=r"^[A-Za-z0-9.\-]{1,16}$")]
RecordId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_\-]{1,128}$")]
View = Literal["market", "futures", "industry", "indicators", "screener", "reports", "analysis"]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class DataInsufficient(ValueError):
    """The query is valid, but the required observations are unavailable."""


class KlineUnavailable(Exception):
    """A valid K-line query produced no usable bars from any market source."""

    error_code = "kline_unavailable"

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
        self.detail = reason


class EmptyArgs(Arguments):
    pass


FuturesSymbol = Literal[
    "RB",
    "CU",
    "AU",
    "AL",
    "ZN",
    "NI",
    "AG",
    "RU",
    "BU",
    "M",
    "C",
    "I",
    "P",
    "SC",
    "NR",
    "LU",
    "MA",
    "CF",
    "SR",
    "FG",
    "TA",
    "RM",
    "OI",
    "PF",
    "AP",
    "IF",
    "IC",
    "T",
    "TF",
    "TS",
    "SI",
    "LC",
    "PS",
    "SN",
    "AO",
    "HC",
    "SS",
    "SP",
    "EC",
    "JM",
    "CS",
    "LH",
    "JD",
    "PP",
    "V",
    "PG",
    "A",
    "B",
    "Y",
    "CJ",
    "PK",
    "SA",
    "SH",
    "UR",
    "PB",
    "WR",
    "FU",
    "BR",
    "AD",
    "BC",
    "J",
    "RR",
    "L",
    "EG",
    "EB",
    "BZ",
    "LG",
    "FB",
    "BB",
    "CY",
    "PX",
    "PR",
    "SF",
    "SM",
    "RS",
    "PT",
    "PD",
    "IH",
    "IM",
    "TL",
]


class FuturesArgs(Arguments):
    symbol: FuturesSymbol


class FuturesTermStructureArgs(ClosedModel):
    symbols: list[FuturesSymbol] | None = Field(default=None, min_length=1, max_length=80)


class InventoryArgs(Arguments):
    symbol: FuturesSymbol
    date: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="可选的仓单日报数据日期，格式 YYYY-MM-DD；留空取最近窗口内最新披露。",
    )


class FuturesSpreadArgs(Arguments):
    symbol: FuturesSymbol
    trading_day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class BasisArgs(Arguments):
    symbol: FuturesSymbol
    date: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="可选的现期表数据日期，格式 YYYY-MM-DD；留空取最近窗口内最新披露。",
    )


class SpotHistoryArgs(Arguments):
    symbol: str = Field(
        pattern=r"^[A-Za-z]{1,3}[0-9]{0,4}$",
        description="品种代码（如 CU、M、TA）或连续合约代码（如 CU0）；现货价按品种口径，不支持具体月份合约。",
    )
    start_date: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="起始日期，格式 YYYY-MM-DD；最早 2013-01-04。",
    )
    end_date: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="结束日期，格式 YYYY-MM-DD；单次跨度不超过 1000 天。",
    )


class QuoteArgs(Arguments):
    ticker: Ticker


class KlineArgs(QuoteArgs):
    period: Literal["1d", "1w", "1m"] = "1d"
    limit: int = Field(default=120, ge=1, le=500)


class SearchArgs(Arguments):
    query: str = Field(min_length=1, max_length=32)
    limit: int = Field(default=10, ge=1, le=30)


class ListArgs(Arguments):
    limit: int = Field(default=20, ge=1, le=50)


class IdArgs(Arguments):
    id: RecordId


class IndicatorArgs(QuoteArgs):
    indicator_id: RecordId
    period: Literal["1d", "1w", "1m"] = "1d"
    params: dict[str, float] = Field(default_factory=dict, max_length=30)


class ScanArgs(Arguments):
    indicator_id: RecordId
    scope: Literal["watchlist", "market"] = "watchlist"
    tickers: list[Ticker] = Field(default_factory=list, max_length=200)
    period: Literal["1d", "1w", "1m"] = "1d"
    lookback: int = Field(default=120, ge=30, le=500)
    trigger_window: int = Field(default=5, ge=1, le=30)
    params: dict[str, float] = Field(default_factory=dict, max_length=30)
    max_universe: int = Field(default=0, ge=0, le=6000)
    max_results: int = Field(default=100, ge=10, le=300)
    markets: list[Literal["SH", "SZ", "BJ"]] = Field(
        default_factory=lambda: ["SH", "SZ", "BJ"], min_length=1, max_length=3
    )
    boards: list[Literal["main", "gem", "star", "bse"]] = Field(
        default_factory=lambda: ["main", "gem", "star", "bse"], min_length=1, max_length=4
    )
    exclude_st: bool = True
    ownership_filter: ScanOwnership = "any"
    min_dividend_yield: float | None = Field(default=None, ge=0, le=30)
    min_turnover: float = Field(default=0, ge=0, le=100000000000)
    sort: Literal["recent_signal", "latest_value"] = "recent_signal"
    direction: Literal["asc", "desc"] = "desc"


class TranslateArgs(Arguments):
    input: str = Field(min_length=1, max_length=200)


class IndicatorCreateArgs(Arguments):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=300)
    dsl: dict[str, Any]
    kind: Literal["plot", "signal"]
    params: dict[str, Any] = Field(default_factory=dict, max_length=30)
    plan: dict[str, Any] = Field(default_factory=dict, max_length=20)
    visual: dict[str, Any] = Field(default_factory=dict, max_length=20)


class SaveArgs(IdArgs):
    source: Literal["analysis", "research"]
    title: str = Field(default="", max_length=160)


class WatchItemArgs(Arguments):
    ticker: Ticker
    name: str = Field(default="", max_length=80)


class WatchUpdateArgs(Arguments):
    operation: Literal["add", "remove"]
    items: list[WatchItemArgs] = Field(min_length=1, max_length=200)


class ClaimFormula(Arguments):
    operator: Literal["add", "subtract", "multiply", "divide"]
    input_claim_ids: list[RecordId] = Field(
        min_length=2, max_length=2, description="本轮已登记的两个不同输入结论ID，不接受表达式或代码。"
    )

    @field_validator("input_claim_ids", mode="before")
    @classmethod
    def _require_two_input_claims(cls, value):
        # The generic pydantic ``too_short`` message does not tell the model how to
        # retry, and production rounds repeated it (``input_claim_ids:too_short``)
        # before succeeding. Keep the length rule and name the fix instead.
        if isinstance(value, (list, tuple)) and len(value) != 2:
            raise ValueError(
                "计算必须恰好引用本轮已登记的两个不同结论ID（input_claim_ids 两项），不接受表达式或代码"
            )
        return value


class ClaimSourceLocator(Arguments):
    document_id: RecordId = Field(description="本轮 research_read 返回的 original_obtained 原文文档ID。")
    page: int = Field(ge=1, le=2000, description="原文物理页码，从1开始，对应 passage 的 locator.page。")
    section: str | None = Field(default=None, max_length=120)
    table: str | None = Field(default=None, max_length=120)


def _claim_scalar_text(value: Any, *, allow_bool: bool) -> Any:
    """Convert an unambiguously textual scalar to its string form.

    A model occasionally writes a text field as a bare number (production run
    0fc4038c wrote ``period=2024``) or a list of names as numbers. Only finite
    scalars are converted; dicts, lists and non-finite floats are left for
    pydantic to reject so the argument shape error still reaches the model.
    """
    if type(value) is bool:
        return str(value) if allow_bool else value
    if type(value) in {int, float} and math.isfinite(value):
        return str(value)
    return value


def _claim_scalar_items(value: Any, *, allow_bool: bool) -> Any:
    """Normalise a list field whose items a model wrote as scalars.

    Production run 4f4165a0 wrote a list field as one bare scalar
    (``supports: "passage_…"``), which the old schema rejected as ``list_type``
    and the whole claim batch was lost. A str/bool/finite-number scalar is
    therefore wrapped into a single-element list and every item goes through the
    same scalar-to-text rule as ``period``/``entities``. Dicts, nested lists and
    null are left untouched so pydantic still rejects the argument shape and the
    error path reaches the model; a list is never widened into more list levels.
    """
    if isinstance(value, list):
        items = value
    elif type(value) in {str, bool, int, float}:
        items = [value]
    else:
        return value
    return [_claim_scalar_text(item, allow_bool=allow_bool) for item in items]


class ResearchClaim(Arguments):
    kind: Literal["fact", "calculation", "inference", "hypothesis"]
    claim_key: list[str | int | None] | None = Field(
        default=None,
        max_length=3,
        description="可选：服务端已登记数字的定位键，原样取自 research_read 返回的 claim_key"
        "[维度, 币种, 数值]。提供时按该键定位并升级已登记 claim，不新建重复；"
        "服务端登记的数字只需补齐 source_locator 与 source。",
    )
    statement: str = Field(min_length=1, max_length=3000)
    supports: list[RecordId] = Field(
        default_factory=list, max_length=20, description="research_read 返回的本轮段落ID。"
    )
    opposes: list[RecordId] = Field(default_factory=list, max_length=20)
    background: list[RecordId] = Field(default_factory=list, max_length=20)
    # An empty quote is treated as "no quote supplied" by the ledger, not as a
    # malformed schema value: rejecting it here fails the whole claim batch
    # (production run a1310d01 was rejected for quotes.passage_<id>:string_too_short).
    quotes: dict[str, Annotated[str, Field(max_length=600)]] = Field(
        default_factory=dict, max_length=60, description="段落ID到逐字原文引句的映射；不能自行改写为引文。"
    )
    entities: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(
        default_factory=list, max_length=20
    )
    metric: str | None = Field(
        default=None,
        min_length=1,
        max_length=80,
        description="数字指标名称，如营业收入或设计年产能；不同指标不能混比。",
    )
    value: (
        Annotated[str, Field(max_length=100)]
        | Annotated[int, Field(strict=True)]
        | Annotated[float, Field(strict=True)]
        | None
    ) = Field(default=None, description="原始数值，优先使用普通十进制字符串；不可填未知数据。")
    unit: str | None = Field(default=None, max_length=80, description="原文数量单位；例如万元、万吨、片或%。")
    currency: str | None = Field(
        default=None, max_length=30, description="金额明确填写币种；不能默认人民币或自动折汇。"
    )
    period: str | None = Field(
        default=None, max_length=120, description="数据所属期间，优先YYYY、YYYYQ1、YYYYH1或完整ISO日期区间。"
    )
    accounting_basis: str | None = Field(
        default=None,
        max_length=300,
        description="数据口径，例如合并报表、设计产能或实际产量；缺失口径不可混比。",
    )
    formula: ClaimFormula | None = None
    limitations: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20, description="推断、假设的限制及失效条件。"
    )
    verification: Literal["verified_source", "secondhand", "inferred", "unverified"] = Field(
        default="unverified",
        description="结论核验状态：verified_source 原文已核验、secondhand 二手转述、"
        "inferred 模型推断、unverified 未核验；未实际核对原文时不得标为原文已核验。"
        "本轮没有任何 original_obtained 原文文档时，服务端会直接拒绝 verified_source 登记（original_required），"
        "须先调用 source_original 取得原文或改标 secondhand。",
    )
    source_locator: ClaimSourceLocator | None = Field(
        default=None,
        description="标 verified_source 时必填：指向本轮已取得原文(original_obtained)的 document_id 与物理页；"
        "本轮无原文文档时服务端直接拒绝登记（original_required），有原文但该页文本不含 claim 数值会自动降级为 secondhand。",
    )
    source: str | None = Field(
        default=None,
        max_length=500,
        description="数字来源，写明机构或资料名称；证据清单缺省显示未提供，不能编造来源。",
    )
    published_at: str | None = Field(
        default=None,
        max_length=40,
        description="来源发布日期，优先 ISO 日期；证据清单缺省显示未提供，不能猜测日期。",
    )
    scope: str | None = Field(
        default=None,
        max_length=300,
        description="数字口径（期间/范围），例如 2025 年合并报表；留空时证据清单用 period 与 accounting_basis 推导。",
    )

    @field_validator("period", mode="before")
    @classmethod
    def _coerce_period_scalar(cls, value):
        return _claim_scalar_text(value, allow_bool=False)

    @field_validator("supports", mode="before")
    @classmethod
    def _coerce_support_items(cls, value):
        # Passage ids are identifiers, so a bare boolean is not a textual id:
        # it stays rejected instead of becoming a fabricated "True" reference.
        return _claim_scalar_items(value, allow_bool=False)

    @field_validator("quotes", mode="before")
    @classmethod
    def _coerce_quote_values(cls, value):
        # A quote is verbatim source text; a model sometimes sends the number it
        # quoted instead of the string. Keys stay untouched (they are passage
        # ids) and objects stay rejected so a changed citation cannot pass.
        if not isinstance(value, dict):
            return value
        return {key: _claim_scalar_text(item, allow_bool=False) for key, item in value.items()}

    @field_validator("entities", mode="before")
    @classmethod
    def _coerce_entity_scalars(cls, value):
        return _claim_scalar_items(value, allow_bool=True)


class ClaimsArgs(Arguments):
    claims: list[ResearchClaim] = Field(min_length=1, max_length=20)


class ResearchRelation(Arguments):
    from_entity: str = Field(min_length=1, max_length=200)
    to_entity: str = Field(min_length=1, max_length=200)
    product: str = Field(min_length=1, max_length=200)
    dimension: Literal["supply", "certification", "substitution", "cost", "demand"]
    mechanism: str = Field(
        min_length=1,
        max_length=1200,
        description="解释供给、良率、成本、交期或终端需求怎样传导，说明成立条件。",
    )
    relation_type: str | None = Field(default=None, max_length=200)
    business_stage: str | None = Field(
        default=None, max_length=200, description="区分送样、验证、量产、订单和已披露供货；未知时不补造。"
    )
    valid_period: str | None = Field(
        default=None, max_length=200, description="关系证据有效期间，优先YYYY、YYYYQ1、YYYYH1或ISO日期区间。"
    )
    supporting_claims: list[RecordId] = Field(
        default_factory=list, max_length=20, description="本轮research_record_claims已返回的结论ID。"
    )
    opposing_claims: list[RecordId] = Field(default_factory=list, max_length=20)
    invalidators: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=20
    )


class RelationsArgs(Arguments):
    relations: list[ResearchRelation] = Field(min_length=1, max_length=20)


class ResearchScopeArgs(Arguments):
    information_cutoff: str = Field(min_length=10, max_length=40)
    requested_period: str | None = Field(default=None, max_length=120)


class IndustryArgs(Arguments):
    ticker: Ticker


class AnalysisArgs(QuoteArgs):
    name: str = Field(default="", max_length=80)
    mode: Literal["fast", "deep"] = "deep"


class CallRequest(Arguments):
    name: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any] = Field(default_factory=dict, max_length=30)
    request_id: RecordId


@dataclass(frozen=True)
class Capability:
    id: str
    label: str
    description: str
    schema: type[BaseModel]
    source_kind: str
    view: str
    read_only: bool = True


# Adding an endpoint elsewhere never makes it available to the agent implicitly.
_TOOLS = (
    Capability(
        "futures_snapshot",
        "期货研究数据",
        "读取连续日线、技术指标、成交持仓、已覆盖品种的同日交易所仓单、具体合约结算曲线和分别披露的会员排名。保留来源、日期和缺口。",
        FuturesArgs,
        "platform_market",
        "futures",
    ),
    Capability(
        "futures_inventory",
        "期货库存",
        "读取单个品种的交易所仓单数量与日增减，可指定数据日期；未覆盖品种明确返回不可用，不估算、不补零。",
        InventoryArgs,
        "platform_market",
        "futures",
    ),
    Capability(
        "futures_spread",
        "跨期价差",
        "读取一个品种指定交易日的近月与远月结算价及远月减近月价差，附挂牌合约月份清单和交易所快照来源。仅在有完整挂牌合约月份的品种可用；缺数据返回明确原因，不估算。",
        FuturesSpreadArgs,
        "platform_market",
        "futures",
    ),
    Capability(
        "futures_basis",
        "现货基差",
        "读取一个品种指定日期（或最近窗口）的生意社现货价、主力期货价与基差（现货减主力期货）；未覆盖品种或安全检查页未解时明确返回不可用，不估算、不换算单位。",
        BasisArgs,
        "platform_market",
        "futures",
    ),
    Capability(
        "futures_spot_history",
        "现货历史价格",
        "读取一个品种在指定区间的日频现货价序列（日期、价格、单位、来源、读取方式），只返回来源当日实际列出的日期，非交易日与缺失日期不插值、不补零；单位统一换算到该品种期货报价单位并披露换算依据，无法核对时返回不可用；附样本数、首末日期、回溯跨度与 backtest_ready 判定。",
        SpotHistoryArgs,
        "platform_market",
        "futures",
    ),
    Capability(
        "futures_term_structure",
        "期货期限结构与仓单",
        "读取近月、主力及远月合约价格，计算价差、年化展期收益和日期与单位可核对的仓单覆盖。交易所结算日报受限或未覆盖时可使用新浪同日合约行情。留空查询核心品种。",
        FuturesTermStructureArgs,
        "platform_market",
        "futures",
    ),
    Capability(
        "market_quote",
        "查询行情",
        "查询一个代码的报价，保留来源与时间。",
        QuoteArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "market_fundamentals",
        "查询基本面",
        "查询可用财务指标；空值代表未知。",
        QuoteArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "ashare_observations",
        "批量查询 A 股与 ETF 量价强弱",
        "单次批量读取最多 30 个 6 位 A 股或场内 ETF 代码的实时现价、涨跌幅、成交额、MA20 均线及乖离率、5 日量比与近 20 日高点回撤，适合板块/概念强势票横向筛选与多股对比。",
        AShareObservationArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "ashare_calendar",
        "A 股防雷日历",
        "读取财报预约及改期、限售解禁、除权除息披露。传入 as_of 按当时已知公告重建日历。",
        AShareCalendarArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "ashare_sasac_dividend_screen",
        "筛选国资控股高分红股票",
        "按披露的实际控制人与十大股东严格区分国务院国资委央企、其他中央国有（财政部/中央汇金）及地方国资委，结合近12个月现金分红披露筛选高股息A股。",
        SasacDividendScreenArgs,
        "platform_market",
        "screener",
    ),
    Capability(
        "etf_share_flows",
        "ETF 份额净申赎",
        "读取已披露份额、单位净值和净申赎金额，区分份额持平、披露滞后和缺数，并列出份额背离。",
        EtfShareFlowArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "equity_valuation_percentiles",
        "股票及 ETF 五年估值分位",
        "读取 PE(TTM)、PB 和过去十二个月股息率的五年历史分位，可指定 as_of，附样本及不可用原因。",
        EquityValuationArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "market_kline",
        "查询 K 线",
        "查询日、周或月 K 线，最多500根；支持 A 股代码与期货连续合约代码（如 RB0，连续序列非可交易合约）。",
        KlineArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "ashare_kline_batch",
        "批量查询 A 股、ETF 与指数 K 线",
        "并发读取最多 30 个标的的日、周、月 K 线，附实际复权方式、来源及缓存状态。Agent 对较大的结果保留每个标的的近期样本。",
        KlineBatchArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "market_breadth_sentiment",
        "全市场涨跌广度与情绪",
        "读取 A 股涨跌家数、涨跌停、炸板率、相对成交额、情绪温度和可选行业强弱，附数据口径和缺失字段。",
        BreadthSentimentArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "margin_and_capital_flows",
        "融资杠杆与资金拥挤度",
        "读取沪深融资余额和 5/20 日变化，可同时查询最多 30 个标的的融资净买入、融资买入占成交比及可用的主力净流入。",
        MarginCapitalFlowsArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "market_search", "搜索股票", "按名称或代码查询行情标的。", SearchArgs, "platform_market", "market"
    ),
    Capability(
        "indicator_list",
        "查看指标库",
        "列出当前用户的技术和基本面指标。",
        EmptyArgs,
        "platform_indicator",
        "indicators",
    ),
    Capability(
        "indicator_eval",
        "计算指标",
        "对指定股票执行已有指标，返回数据不足或计算结果。",
        IndicatorArgs,
        "platform_indicator",
        "indicators",
    ),
    Capability(
        "scan_start",
        "发起选股扫描",
        "发起当前用户的自选或全市场后台扫描，立即返回任务入口；仅在用户请求扫描时使用。",
        ScanArgs,
        "platform_indicator",
        "screener",
        False,
    ),
    Capability(
        "scan_status",
        "查看扫描结果",
        "读取当前用户的扫描进度和匹配股票。",
        IdArgs,
        "platform_indicator",
        "screener",
    ),
    Capability(
        "industry_overview",
        "查看产业总览",
        "读取已有图谱概况；种子图谱不是已核验商业供货证据。",
        EmptyArgs,
        "curated_unverified",
        "industry",
    ),
    Capability(
        "industry_chain",
        "查询产业链",
        "读取股票对应的现有节点和连线；不等同于已披露供货关系。",
        IndustryArgs,
        "curated_unverified",
        "industry",
    ),
    Capability(
        "industry_context",
        "查看产业研究动态",
        "读取当前用户已有研究在产业图谱上的关联。",
        EmptyArgs,
        "curated_unverified",
        "industry",
    ),
    Capability(
        "report_list", "查询报告历史", "查询当前用户已保存的报告历史。", ListArgs, "prior_research", "reports"
    ),
    Capability(
        "report_get",
        "读取历史报告",
        "读取当前用户的一份已保存报告；历史观点不作为最新原始事实。",
        IdArgs,
        "prior_research",
        "reports",
    ),
    Capability(
        "analysis_start",
        "发起个股研究",
        ANALYSIS_EXECUTION_NOTICE,
        AnalysisArgs,
        "platform_research",
        "analysis",
        False,
    ),
    Capability(
        "analysis_status",
        "查看个股研究",
        "读取当前用户的研究状态及已完成报告。",
        IdArgs,
        "platform_research",
        "analysis",
    ),
    Capability(
        "watchlist_get",
        "查看我的自选",
        "读取当前账号的自选，不读取其他用户或浏览器旧缓存。",
        EmptyArgs,
        "platform_market",
        "market",
    ),
    Capability(
        "watchlist_update",
        "更新我的自选",
        "按用户要求添加或移除指定自选，返回实际保存结果。",
        WatchUpdateArgs,
        "platform_market",
        "market",
        False,
    ),
    Capability(
        "indicator_translate",
        "设计指标草案",
        "将明确的自然语言条件翻译成受限指标DSL草案；不自动保存。",
        TranslateArgs,
        "platform_indicator",
        "indicators",
    ),
    Capability(
        "indicator_create",
        "保存指标",
        "将用户要求的有效指标DSL存入当前账号指标库。",
        IndicatorCreateArgs,
        "platform_indicator",
        "indicators",
        False,
    ),
    Capability(
        "scan_list",
        "查看已有扫描",
        "列出当前账号已有扫描和实际筛选条件，不新启动扫描。",
        ListArgs,
        "platform_indicator",
        "screener",
    ),
    Capability(
        "scan_cancel",
        "停止扫描",
        "请求取消指定的当前用户扫描；以返回状态为准。",
        IdArgs,
        "platform_indicator",
        "screener",
        False,
    ),
    Capability(
        "analysis_list",
        "查看已有个股研究",
        "列出当前用户已保存的分析任务，不重新执行。",
        ListArgs,
        "platform_research",
        "analysis",
    ),
    Capability(
        "report_save",
        "保存研究报告",
        "保存当前用户已有研究版本。",
        SaveArgs,
        "prior_research",
        "reports",
        False,
    ),
    Capability(
        "research_read",
        "查看本轮证据",
        "读取本轮研究真实工具结果生成的文档、段落、Claim及缺口。",
        EmptyArgs,
        "research_ledger",
        "reports",
    ),
    Capability(
        "research_record_claims",
        "登记本轮研究判断",
        "登记事实/计算/推断/假设候选及支持或反方证据ID；不能自行声明已核验。"
        "标 verified_source 前须先用 source_original 取得原文页；本轮无任何原文文档时服务端直接拒绝登记。",
        ClaimsArgs,
        "research_ledger",
        "reports",
        False,
    ),
    Capability(
        "research_record_relations",
        "登记本轮产业机制",
        "登记本轮关系候选、阶段、传导条件、反证与失效条件；不自动升级为已披露事实。",
        RelationsArgs,
        "research_ledger",
        "industry",
        False,
    ),
    Capability(
        "research_scope",
        "固定研究信息截止",
        "历史研究须在检索前固定信息截止与所属期间，保留真实观察时间；已有资料后不得改写范围。",
        ResearchScopeArgs,
        "research_ledger",
        "reports",
        False,
    ),
)
REGISTRY = {tool.id: tool for tool in _TOOLS}
_PAUSED_EXECUTION_TOOLS = frozenset({"analysis_start"})


def capability_catalog() -> list[dict]:
    return [
        {
            "id": t.id,
            "label": t.label,
            "description": t.description,
            "input_schema": t.schema.model_json_schema(),
            "source_kind": t.source_kind,
            "view": t.view,
            "target_view": t.view,
            "read_only": t.read_only,
            **(
                {
                    "available": False,
                    "unavailable_reason": ANALYSIS_EXECUTION_NOTICE,
                }
                if t.id in _PAUSED_EXECUTION_TOOLS
                else {}
            ),
        }
        for t in _TOOLS
    ]


def _owned_conversation(username: str, conv_id: str) -> None:
    with get_db() as db:
        row = db.execute(
            "SELECT c.id FROM conversations c JOIN users u ON u.username=c.username "
            "WHERE c.id=? AND c.username=? AND c.deleted_at IS NULL AND u.disabled_at IS NULL",
            [conv_id, username],
        ).fetchone()
    if not row:
        raise HTTPException(404, "会话不存在或不可访问")


@dataclass(frozen=True)
class _RunBinding:
    parent: Lease
    username: str
    conv_id: str
    expires_at: int


_run_bindings: dict[str, _RunBinding] = {}
_run_binding_lock = threading.RLock()
_call_finalizers: set[asyncio.Task] = set()


def _run_parent(context: dict) -> Lease:
    with _run_binding_lock:
        now = int(time.time())
        for run_id, binding in list(_run_bindings.items()):
            if binding.expires_at <= now:
                _run_bindings.pop(run_id, None)
        binding = _run_bindings.get(context.get("run_id"))
        if (
            binding is None
            or binding.username != context.get("username")
            or binding.conv_id != context.get("conv_id")
        ):
            raise HTTPException(401, "研究授权无效或已过期")
        return binding.parent


def issue_run_token(username: str, conv_id: str, run_id: str, *, parent_lease=None) -> str:
    _owned_conversation(username, conv_id)
    parent = parent_lease if parent_lease is not None else current_lease()
    if type(parent) is not Lease or parent.kind != "agent":
        raise HTTPException(503, "当前研究进程不可用")
    # A real child admission validates the opaque parent capability against its
    # manager, including a concurrent fence; serialized booleans cannot grant it.
    probe = parent.manager.admit("request", parent=parent, persist_required=False)
    probe.release()
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with get_db() as db:
        db.execute("DELETE FROM capability_runs WHERE expires_at < ?", [now - 86400])
        db.execute(
            "INSERT INTO capability_runs(run_id,username,conv_id,token_hash,expires_at,created_at) "
            "VALUES(?,?,?,?,?,?)",
            [
                run_id,
                username,
                conv_id,
                hashlib.sha256(token.encode()).hexdigest(),
                now + CAPABILITY_TOKEN_TTL,
                now,
            ],
        )
    with _run_binding_lock:
        for old_run, binding in list(_run_bindings.items()):
            if binding.expires_at <= now:
                _run_bindings.pop(old_run, None)
        _run_bindings[run_id] = _RunBinding(parent, username, conv_id, now + CAPABILITY_TOKEN_TTL)
    return token


def revoke_run_token(run_id: str) -> None:
    with _run_binding_lock:
        _run_bindings.pop(run_id, None)
    with get_db() as db:
        db.execute("UPDATE capability_runs SET revoked=1 WHERE run_id=?", [run_id])


@contextmanager
def native_run_context(username: str, conv_id: str, run_id: str, *, parent_lease):
    """Bind only a real in-process Agent owner; no bridge credential is issued.

    The ordinary dispatcher still enforces schemas, audit, idempotency and child
    ownership. A browser-supplied context or serialized parent cannot grant work.
    """
    _owned_conversation(username, conv_id)
    if type(parent_lease) is not Lease or parent_lease.kind != "agent":
        raise HTTPException(503, "当前研究任务不可用")
    probe = parent_lease.manager.admit("request", parent=parent_lease, persist_required=False)
    probe.release()
    now = int(time.time())
    with get_db() as db:
        if not db.execute(
            "SELECT 1 FROM research_runs WHERE run_id=? AND username=? AND conv_id=?",
            [run_id, username, conv_id],
        ).fetchone():
            raise HTTPException(404, "研究不存在或不可访问")
        db.execute(
            "INSERT INTO capability_runs(run_id,username,conv_id,token_hash,expires_at,created_at) "
            "VALUES(?,?,?,?,?,?)",
            [
                run_id,
                username,
                conv_id,
                hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                now + CAPABILITY_TOKEN_TTL,
                now,
            ],
        )
    with _run_binding_lock:
        if run_id in _run_bindings:
            raise HTTPException(409, "研究任务已经绑定")
        _run_bindings[run_id] = _RunBinding(parent_lease, username, conv_id, now + CAPABILITY_TOKEN_TTL)
    try:
        yield {"username": username, "conv_id": conv_id, "run_id": run_id}
    finally:
        revoke_run_token(run_id)


def recover_interrupted_calls() -> None:
    """Single-worker startup only: old subprocess grants never survive restart."""
    with _run_binding_lock:
        _run_bindings.clear()
    with get_db() as db:
        db.execute("UPDATE capability_runs SET revoked=1 WHERE revoked=0")
        db.execute(
            "UPDATE capability_calls SET status='interrupted',result_summary='原调用进程已结束；请查看已有任务，未自动重发',completed_at=? WHERE status='running'",
            [int(time.time())],
        )


def _authenticate_bridge(request: Request) -> dict:
    try:
        local = ipaddress.ip_address(request.client.host).is_loopback if request.client else False
    except ValueError:
        local = False
    if not local or request.url.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(403, "仅供本机研究桥访问")
    if any(request.headers.get(k) for k in ("origin", "forwarded", "x-forwarded-for", "x-real-ip")):
        raise HTTPException(403, "不接受代理或浏览器访问")
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Bearer ") or len(authorization) > 256:
        raise HTTPException(401, "研究授权无效或已过期")
    digest = hashlib.sha256(authorization[7:].encode()).hexdigest()
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM capability_runs WHERE token_hash=?",
            [digest],
        ).fetchone()
    if not row or row["revoked"] or row["expires_at"] <= int(time.time()):
        if row:
            with _run_binding_lock:
                _run_bindings.pop(row["run_id"], None)
        raise HTTPException(401, "研究授权无效或已过期")
    context = dict(row)
    _owned_conversation(context["username"], context["conv_id"])
    _run_parent(context)
    return context


_SECRET_KEYS = re.compile(
    r"(?i)(?:password|secret|api.?key|auth.?token|cookie|authorization|proxy|token_hash|(?:access|refresh|id)[_-]?token|^token$)"
)
_SECRET_TEXT = re.compile(r"(?:sk-(?:ant-|proj-)?[\w-]{16,}|gh[pousr]_[\w]{20,}|(?i:Bearer)\s+[\w.\-]{16,})")
_URL_AUTH = re.compile(r"(?i)(https?://)[^\s/@]+:[^\s/@]+@")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)([\"']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|token|password|secret|authorization|cookie)[\"']?\s*[=:]\s*[\"']?)[^\s&;\"'<>]+"
)
_PRIVATE_KEY = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)")


def safe_result(value: Any, depth: int = 0, *, list_limit: int = 500, depth_limit: int = 8) -> Any:
    """Bound output and remove credential-shaped fields; never serialize engine objects."""
    return _safe_result(value, depth, list_limit, depth_limit, lru_cache(maxsize=128)(_visible_result_key))


def _visible_result_key(key: str) -> bool:
    return not key.startswith("_") and not _SECRET_KEYS.search(key)


def _safe_result(value: Any, depth: int, list_limit: int, depth_limit: int, visible_key) -> Any:
    if depth > depth_limit:
        return None
    if isinstance(value, dict):
        return {
            key: _safe_result(item, depth + 1, list_limit, depth_limit, visible_key)
            for k, item in list(value.items())[:100]
            if visible_key(key := str(k))
        }
    if isinstance(value, (list, tuple)):
        return [
            _safe_result(item, depth + 1, list_limit, depth_limit, visible_key) for item in value[:list_limit]
        ]
    if isinstance(value, str):
        # Redact whole assignments and key blocks before applying the existing length limit.
        if "-----BEGIN " in value:
            value = _PRIVATE_KEY.sub("[redacted]", value)
        if "@" in value and "://" in value:
            value = _URL_AUTH.sub(r"\1[redacted]@", value)
        if "=" in value or ":" in value:
            value = _SECRET_ASSIGNMENT.sub(r"\1[redacted]", value)
        value = value[:16000]
        if "sk-" in value or "gh" in value or (len(value) >= 23 and "bearer" in value.lower()):
            return _SECRET_TEXT.sub("[redacted]", value)
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (int, bool)):
        return value
    return None


def _public_call(row) -> dict:
    result = dict(row)
    tool = REGISTRY.get(result["capability_id"])
    from .agent.tools import _CUSTOM

    native_label, native_kind = _CUSTOM.get(result["capability_id"], (result["capability_id"], "unknown"))
    return {
        k: result[k]
        for k in (
            "call_id",
            "run_id",
            "conv_id",
            "capability_id",
            "status",
            "input_summary",
            "result_summary",
            "created_at",
            "completed_at",
        )
    } | {
        "label": tool.label if tool else native_label,
        "source_kind": tool.source_kind if tool else native_kind,
        "target": json.loads(result["target_json"]),
    }


def list_calls(
    username: str, *, conv_id: str = "", run_id: str = "", view: str = "", limit: int = 100
) -> list[dict]:
    clauses = [
        "username=?",
        "EXISTS(SELECT 1 FROM conversations c WHERE c.id=capability_calls.conv_id AND c.username=capability_calls.username AND c.deleted_at IS NULL)",
    ]
    args: list[Any] = [username]
    if conv_id:
        clauses.append("conv_id=?")
        args.append(conv_id)
    if run_id:
        clauses.append("run_id=?")
        args.append(run_id)
    if view:
        ids = [t.id for t in _TOOLS if t.view == view]
        if view == "reports":
            from .agent.tools import _CUSTOM

            ids.extend(_CUSTOM)
        if not ids:
            return []
        clauses.append("capability_id IN (" + ",".join("?" for _ in ids) + ")")
        args.extend(ids)
    args.append(max(1, min(200, limit)))
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM capability_calls WHERE "
            + " AND ".join(clauses)
            + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            args,
        ).fetchall()
    return [_public_call(row) for row in reversed(rows)]


async def _execute(name: str, args: BaseModel, context: dict) -> tuple[dict, dict, str]:
    """Dispatch only explicitly named application functions, in this server process."""
    if name == "analysis_start":
        require_analysis_execution()
    user = context["username"]
    data = args.model_dump()
    target = {"view": REGISTRY[name].view}
    if "ticker" in data:
        target["ticker"] = data["ticker"]
    if "id" in data:
        target["id"] = data["id"]
    if "period" in data and name in {"market_kline", "indicator_eval"}:
        target["period"] = data["period"]
    if "limit" in data and name == "market_kline":
        target["limit"] = data["limit"]
    if name.startswith("research_"):
        from .research import read_research_run, record_claims, record_relations

        target["run_id"] = context["run_id"]
        if name == "research_scope":
            from .research import set_research_scope

            return (
                set_research_scope(
                    user, context["run_id"], data["information_cutoff"], data["requested_period"]
                ),
                target,
                "研究信息截止已固定，观察时间保留",
            )
        if name == "research_read":
            result = read_research_run(user, context["run_id"])
            return result, target, "已读取本轮证据账本；出处关联不等于语义已核验"
        if name == "research_record_relations":
            return (
                record_relations(user, context["run_id"], data["relations"]),
                target,
                "产业机制候选已登记，未自动宣称事实已核验",
            )
        result = record_claims(user, context["run_id"], data["claims"])
        return result, target, "本轮判断已登记，按实际引用检查结果显示缺口"
    if name.startswith("watchlist_"):
        from .watchlist import get_watchlist, set_watchlist

        items = get_watchlist(user)
        if name == "watchlist_update":
            indexed = {item["ticker"]: item for item in items}
            for item in data["items"]:
                if data["operation"] == "add":
                    indexed[item["ticker"]] = item
                else:
                    indexed.pop(item["ticker"], None)
            items = set_watchlist(user, list(indexed.values()))
        return {"items": items}, target, f"当前账号共有 {len(items)} 个自选标的"
    if name == "report_save":
        from .reports import save_completed_analysis, save_report_snapshot

        if data["source"] == "analysis":
            saved = save_completed_analysis(user, data["id"], title=data["title"], conv_id=context["conv_id"])
        else:
            from .research import read_research_run

            ledger = read_research_run(user, data["id"])
            revisions = ledger.get("report_revisions") or []
            if not revisions:
                raise HTTPException(409, "研究尚未产生报告版本")
            latest = revisions[-1]
            revision = latest.get("id") or latest.get("revision_id")
            saved = save_report_snapshot(
                user,
                {
                    "source": "research",
                    "source_id": str(revision),
                    "conv_id": context["conv_id"],
                    "title": data["title"] or "研究报告",
                    "report": {
                        "research_run_id": data["id"],
                        "research_revision_id": revision,
                        "research": ledger.get("run", {}),
                        "markdown": latest.get("narrative", ""),
                    },
                },
            )
        target["id"] = saved["id"]
        return {"report": saved}, target, "已保存该研究版本，后续追问不会覆盖"
    if name == "analysis_list":
        from .analysis_engine import get_analysis_record

        with get_db() as db:
            rows = db.execute(
                "SELECT id FROM analysis_runs WHERE username=? ORDER BY started_at DESC LIMIT ?",
                [user, data["limit"]],
            ).fetchall()
        fields = ("id", "ticker", "name", "status", "mode", "trade_date", "started_at", "research")
        records = [
            {key: record.get(key) for key in fields}
            for row in rows
            if (record := get_analysis_record(row["id"], user))
        ]
        return {"analyses": records}, target, f"找到 {len(records)} 条已有个股研究"
    if name == "futures_snapshot":
        from .futures import snapshot

        value = await snapshot(data["symbol"])
        target["href"] = "/prism?mode=futures&symbol=" + data["symbol"]
        target["symbol"] = data["symbol"]
        summary = (
            "已取得部分期货资料，缺失项见结果" if value.get("status") == "partial" else "已取得期货研究资料"
        )
        return value, target, summary
    if name == "futures_inventory":
        from .futures_inventory import snapshot as inventory_snapshot

        value = await inventory_snapshot(data["symbol"], data.get("date"))
        target["href"] = "/prism?mode=futures&symbol=" + data["symbol"]
        target["symbol"] = data["symbol"]
        if isinstance(value.get("data_as_of"), str):
            target["date"] = value["data_as_of"]
        if value.get("status") == "collected":
            summary = f"已取得{value.get('name')} {value.get('data_as_of')} 仓单日报"
        else:
            summary = "该品种或日期没有可用的交易所仓单日报"
        return value, target, summary
    if name == "futures_spread":
        from .futures_spread import spread

        value = await spread(data["symbol"], data["trading_day"])
        target["href"] = "/prism?mode=futures&symbol=" + data["symbol"]
        target["symbol"] = data["symbol"]
        if value.get("status") == "collected":
            summary = f"已取得 {data['trading_day']} 近月与远月结算价及价差"
        else:
            summary = "该品种或交易日没有可核对的完整合约月份与结算价，未计算价差"
        return value, target, summary
    if name == "futures_basis":
        from .futures_basis import snapshot as basis_snapshot

        value = await basis_snapshot(data["symbol"], data.get("date"))
        target["href"] = "/prism?mode=futures&symbol=" + data["symbol"]
        target["symbol"] = data["symbol"]
        if isinstance(value.get("data_as_of"), str):
            target["date"] = value["data_as_of"]
        if value.get("status") == "collected":
            summary = f"已取得{value.get('name')} {value.get('data_as_of')} 现货与主力期货基差"
        else:
            summary = "该品种或日期没有可用的生意社现货与期货价格对比数据"
        return value, target, summary
    if name == "futures_spot_history":
        from .futures_spot_history import history as spot_history

        value = await spot_history(data["symbol"], data["start_date"], data["end_date"])
        base = value.get("symbol") or data["symbol"]
        target["href"] = "/prism?mode=futures&symbol=" + str(base)
        target["symbol"] = base
        target["start_date"] = data["start_date"]
        target["end_date"] = data["end_date"]
        if value.get("status") == "collected":
            summary = (
                f"已取得{value.get('name')} {value.get('first_date')} 至 {value.get('last_date')} "
                f"现货价 {value.get('sample_count')} 个观测（单位 {value.get('unit')}）"
            )
        else:
            summary = "该品种或区间没有可用的生意社现货历史价格，未估算、未补零"
        return value, target, summary
    if name == "ashare_observations":
        from .market_thermometer import fetch_symbol_observations

        items = await fetch_symbol_observations(data["symbols"])
        value = source_display_payload({"items": items, "symbol_count": len(items)})
        return value, target, f"已批量读取 {len(items)} 个标的的实时量价与均线强弱"
    if name == "ashare_calendar":
        from .ashare_calendar import fetch_ashare_calendar

        value = source_display_payload(await fetch_ashare_calendar(**data))
        return value, target, f"防雷日历返回 {len(value['items'])} 条已知披露"
    if name == "ashare_sasac_dividend_screen":
        from .market.state_ownership import screen_state_owned_dividend_stocks

        value = source_display_payload(await screen_state_owned_dividend_stocks(**data))
        if value.get("status") == "unavailable":
            return value, target, "本次筛选缺少可用的股东披露或分红行情数据"
        return value, target, f"检查了 {value['checked_count']} 个标的，命中 {value['matched_count']} 个"
    if name == "etf_share_flows":
        from .etf_flows import fetch_etf_share_flows

        value = source_display_payload(await fetch_etf_share_flows(**data))
        return value, target, f"ETF 份额申赎返回 {len(value['items'])} 条观测"
    if name == "equity_valuation_percentiles":
        from .market.valuation_percentiles import fetch_equity_valuation_percentiles

        value = source_display_payload(await fetch_equity_valuation_percentiles(**data))
        return value, target, f"已查询 {len(data['symbols'])} 个标的的五年估值分位"
    if name == "ashare_kline_batch":
        from .agent.tools import MAX_OUTPUT_BYTES
        from .market.kline_reads import ashare_kline_batch, fit_batch_for_conversation

        value = await ashare_kline_batch(**data)
        count = sum(row["status"] == "available" for row in value["items"])
        return (
            fit_batch_for_conversation(value, MAX_OUTPUT_BYTES - 4000),
            target,
            f"取得 {count}/{value['symbol_count']} 个标的的 K 线",
        )
    if name == "market_breadth_sentiment":
        from .market_breadth import fetch_market_breadth_sentiment

        value = await fetch_market_breadth_sentiment(**data)
        regime = value.get("sentiment_regime")
        return value, target, f"市场情绪：{regime}" if regime else "市场情绪评分暂缺"
    if name == "margin_and_capital_flows":
        from .market.margin_flows import fetch_margin_and_capital_flows

        value = await fetch_margin_and_capital_flows(**data)
        return value, target, "沪深融资余额与标的融资资金观测"
    if name == "futures_term_structure":
        from .futures_term_structure import snapshot as term_structure

        value = await term_structure(**data)
        return value, target, f"期货期限结构检查了 {value['symbol_count']} 个品种"
    if name.startswith("market_"):
        from .market.factory import get_chain

        chain = get_chain()
        if name == "market_search":
            hits = await chain.search(data["query"], limit=data["limit"])
            return {"hits": [h.model_dump() for h in hits]}, target, f"找到 {len(hits)} 个匹配标的"
        if name == "market_quote":
            value, stale = await chain.get_quote(data["ticker"])
        elif name == "market_fundamentals":
            value, stale = await chain.get_fundamentals(data["ticker"])
        else:
            from .market.kline_reads import _serialize_bar
            from .market.models import describe_kline
            from .market.provider import NoProviderAvailable
            from .market.tencent_provider import is_futures_continuous_ticker

            try:
                bars, stale = await chain.get_kline(**data)
            except NoProviderAvailable as exc:
                cause = f"；最后失败原因：{exc.__cause__}" if exc.__cause__ else ""
                raise KlineUnavailable(
                    f"{data['ticker']} 的 K 线数据不可用：平台各行情源均未返回数据，"
                    f"请核对标的代码（A 股 6 位数字，或期货连续合约如 RB0）{cause}"
                ) from exc
            if not bars:
                # A successful call must never return an empty array as if it
                # were observed history.
                raise KlineUnavailable(
                    f"{data['ticker']} 的 K 线数据不可用：平台行情源返回空序列，未作为成功结果返回"
                )
            value = {
                "ticker": data["ticker"],
                "period": data["period"],
                "bars": [_serialize_bar(b, include_provenance=False) for b in bars],
                **describe_kline(bars, stale=stale),
            }
            if is_futures_continuous_ticker(data["ticker"]):
                # Continuous series are market observations, not tradable
                # contracts and not a contract with settlement or open interest.
                value["series_type"] = "continuous"
                value["tradable_contract"] = False
            return (
                value,
                target,
                f"取得 {len(bars)} 根 K 线" + ("（使用已过期缓存）" if stale else ""),
            )
        return (
            {"value": value.model_dump(exclude={"quarterly_filings"}), "stale": stale},
            target,
            "已取得平台数据" + ("（备用过期数据）" if stale else ""),
        )
    if name in {
        "indicator_list",
        "indicator_eval",
        "indicator_translate",
        "indicator_create",
        "scan_start",
        "scan_status",
        "scan_list",
        "scan_cancel",
    }:
        import pandas as pd

        from .billing_ops import has_user_feature, require_user_feature
        from .indicators import router as indicators
        from .indicators import scanner
        from .indicators.dsl import MissingData, evaluate, is_signal, uses_quant_pro_dsl, validate
        from .indicators.models import ScanRequest

        if name in {"scan_start", "scan_list", "scan_status", "scan_cancel"}:
            require_user_feature(user, "quant_screener")

        if name == "indicator_translate":
            from .indicators.translator import translate

            result = await get_manager().run_blocking("capability", translate, data["input"], owner=user)
            if not result:
                raise ValueError("indicator translation unavailable")
            if uses_quant_pro_dsl(result.get("dsl")) and not (
                has_user_feature(user, "quant_screener") or has_user_feature(user, "indicator_lab")
            ):
                require_user_feature(user, "indicator_lab")
            return {"draft": indicators.enrich_indicator(result)}, target, "已生成指标草案，尚未保存或扫描"
        if name == "indicator_create":
            from .indicators.models import IndicatorCreate

            create_req = IndicatorCreate(**data, source="agent")
            if uses_quant_pro_dsl(create_req.dsl) and not (
                has_user_feature(user, "quant_screener") or has_user_feature(user, "indicator_lab")
            ):
                require_user_feature(user, "indicator_lab")
            result = indicators.create_owned_indicator(user, create_req)
            target["id"] = result["id"]
            return result, target, "指标已保存到当前账号"
        if name == "scan_list":
            scanner.reconcile_jobs(user)
            records = scanner.list_jobs(user, data["limit"])
            return {"jobs": records}, target, f"找到 {len(records)} 个已有扫描"
        if name == "scan_cancel":
            if not scanner.cancel_job(data["id"], user):
                raise HTTPException(404)
            return {"job": scanner.get_job(data["id"], user)}, target, "已请求停止扫描，请核对任务状态"

        if name == "indicator_list":
            allow_pro = has_user_feature(user, "quant_screener") or has_user_feature(user, "indicator_lab")
            with get_db() as db:
                indicators._ensure_builtin_library(db, user)
                rows = db.execute(
                    "SELECT * FROM indicators WHERE username=? ORDER BY updated_at DESC LIMIT 100", [user]
                ).fetchall()
            if not allow_pro:
                rows = [
                    r
                    for r in rows
                    if not (r["source"] == "builtin" and r["name"] in indicators._QUANT_PRO_BUILTIN_NAMES)
                ]
            compact_items = []
            for r in rows:
                d = indicators._row_to_dict(r)
                plan = d.get("plan") if isinstance(d.get("plan"), dict) else {}
                compact_items.append(
                    {
                        "id": d["id"],
                        "username": d["username"],
                        "name": d["name"],
                        "description": d["description"],
                        "source": d["source"],
                        "kind": d["kind"],
                        "dsl": d["dsl"],
                        "params": indicators._param_values(d.get("params")),
                        "plan": {
                            k: plan[k]
                            for k in ("universe", "period", "lookback", "trigger_window")
                            if k in plan
                        },
                        "created_at": d["created_at"],
                        "updated_at": d["updated_at"],
                    }
                )
            return (
                {"indicators": compact_items},
                target,
                f"取得 {len(compact_items)} 个指标",
            )
        if name == "scan_status":
            scanner.reconcile_jobs(user)
            job = scanner.get_job(data["id"], user)
            if not job:
                raise HTTPException(404)
            return {"job": job}, target, f"扫描状态：{job['status']}"
        indicator = indicators._load_owned(data.pop("indicator_id"), user)
        params = indicators._param_values(indicator.get("params"), data.get("params"))
        if not validate(indicator["dsl"], params):
            raise ValueError("invalid indicator")
        if name == "scan_start":
            if data["scope"] == "watchlist" and not data["tickers"]:
                data.update(scanner.watchlist_pool(user))
            if data["scope"] == "market" and not data["tickers"]:
                data.pop("tickers")
            req = ScanRequest(**data)
            if req.scope == "watchlist" and not req.tickers:
                raise ValueError("empty watchlist")
            if scanner.active_job(user):
                raise HTTPException(409)
            job = scanner.start_scan(user, [indicator], req.model_dump(), indicators._build_df)
            target["id"] = job["id"]
            return (
                {"id": job["id"], "status": job["status"], "config": req.model_dump()},
                target,
                "扫描已启动，可在选股页面查看进度与实际条件",
            )
        df, fund = await indicators._build_df(
            data["ticker"], data["period"], include_fundamentals=scanner.uses_fundamentals(indicator["dsl"])
        )
        if df is None or df.empty:
            raise RuntimeError("data unavailable")

        try:
            values = evaluate(indicator["dsl"], df, fund, params)
        except MissingData:
            raise DataInsufficient("required fundamentals unavailable") from None
        if values.empty or bool(values.iloc[-1:].isna().any()):
            raise DataInsufficient("latest indicator is not available")
        target["id"] = indicator["id"]
        signal = is_signal(values)
        result = {
            "indicator_id": indicator["id"],
            "ticker": data["ticker"],
            "period": data["period"],
            "params": params,
            "kline": df.to_dict("records"),
            "kind": "signal" if signal else "plot",
            "points": [
                {"t": int(t), "value": None if pd.isna(v) else bool(v) if signal else float(v)}
                for t, v in zip(df["t"], values, strict=True)
            ],
        }
        return result, target, "指标已计算；结果仅对应本次取得的数据"
    if name.startswith("industry_"):
        from .industry_context import build_industry_context
        from .industry_research import evidence_graph
        from .industry_router import overview, ticker_chain

        if name == "industry_overview":
            value = await overview()
        elif name == "industry_chain":
            value = await ticker_chain(data["ticker"])
        else:
            value = build_industry_context(user)
        value["evidence_graph"] = evidence_graph(user, query=data.get("ticker", ""), limit=6, compact=True)
        value["evidence_notice"] = "现有种子连线未经商业关系核验；平台研究动态不是原始披露。"
        return value, target, "已读取现有产业图谱与研究动态"
    if name.startswith("report_"):
        from .reports import get_saved_report, list_saved_reports

        if name == "report_list":
            records = list_saved_reports(user, data["limit"])
            return {"reports": records}, target, f"找到 {len(records)} 份历史报告"
        report = get_saved_report(user, data["id"])
        if not report:
            raise HTTPException(404)
        return {"report": report}, target, "已读取历史报告，观点和数据日期以报告为准"
    if name == "analysis_status":
        from .analysis_engine import get_analysis_record

        entry = get_analysis_record(data["id"], user)
        if not entry:
            raise HTTPException(404)
        target["ticker"] = entry.get("ticker", "")
        status_label = {
            "starting": "准备中",
            "running": "进行中",
            "done": "已完成",
            "error": "失败",
            "interrupted": "已中断",
        }.get(entry.get("status"), "未知")
        return entry, target, f"研究状态：{status_label}"
    raise HTTPException(404)


@contextmanager
def _terminal_db():
    """The terminal status and replayable response commit together, without await."""
    with get_db() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


async def dispatch_call(context: dict, request: CallRequest) -> dict:
    parent = _run_parent(context)
    if request.name == "analysis_start":
        # Policy precedes both new audit writes and replay of a legacy success.
        require_analysis_execution()
    tool = REGISTRY.get(request.name)
    if not tool:
        raise HTTPException(404, "平台能力不存在")
    try:
        args = tool.schema.model_validate(request.arguments)
    except ValidationError:
        raise HTTPException(422, "平台能力参数无效") from None
    try:
        canonical = json.dumps(args.model_dump(), sort_keys=True, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError):
        raise HTTPException(422, "平台能力参数无效") from None
    # The claim batch is the one capability that legitimately sends many numbers
    # with verbatim quotes per call; the Agent tool layer already gives it the
    # same larger allowance, so the dispatcher must not reject it a second time.
    from .agent.tools import MAX_ARGUMENT_BYTES, MAX_CLAIM_ARGUMENT_BYTES

    argument_limit = (
        MAX_CLAIM_ARGUMENT_BYTES if request.name == "research_record_claims" else MAX_ARGUMENT_BYTES
    )
    if len(canonical.encode()) > argument_limit:
        raise HTTPException(413, "调用参数过大")
    args_hash = hashlib.sha256(canonical.encode()).hexdigest()
    with get_db() as db:
        existing = db.execute(
            "SELECT * FROM capability_calls WHERE run_id=? AND request_id=?",
            [context["run_id"], request.request_id],
        ).fetchone()
        if existing:
            if existing["capability_id"] != tool.id or existing["arguments_hash"] != args_hash:
                raise HTTPException(409, "调用标识已被使用")
            if existing["status"] == "running":
                return {"ok": True, "call": _public_call(existing), "data": {"status": "running"}}
            return json.loads(existing["response_json"])
        count = db.execute(
            "SELECT COUNT(*) FROM capability_calls WHERE run_id=?", [context["run_id"]]
        ).fetchone()[0]
        if count >= 100:
            raise HTTPException(429, "本轮平台调用已达上限")
    if not tool.read_only and not check_rate_limit(f"cap-start:{context['username']}:{tool.id}", 3, 60):
        raise HTTPException(429, "研究发起过于频繁")
    call_id = secrets.token_hex(12)
    try:
        with _run_binding_lock:
            parent = _run_parent(context)
            lease = parent.manager.admit("capability", parent=parent, persist_required=True)
    except LifecycleError:
        raise HTTPException(503, "当前研究进程不可用") from None
    expected_response = {}

    async def owned_call():
        target = {"view": tool.view}
        # Do not persist raw prompts or arbitrary user strings in the audit ledger.
        summary = tool.label + (f" · {args.ticker}" if hasattr(args, "ticker") else "")
        with get_db() as db:
            db.execute(
                "INSERT INTO capability_calls(call_id,run_id,username,conv_id,request_id,capability_id,arguments_hash,status,input_summary,target_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                [
                    call_id,
                    context["run_id"],
                    context["username"],
                    context["conv_id"],
                    request.request_id,
                    tool.id,
                    args_hash,
                    "running",
                    summary,
                    json.dumps(target),
                    int(time.time()),
                ],
            )
            # Snapshots retain reproducible market/indicator conditions, never raw
            # prompts, follow-up questions or model-authored claim prose in audit.
            replay_args = {
                key: value
                for key, value in args.model_dump().items()
                if key not in {"prompt", "question", "input", "claims", "relations"}
            }
            db.execute(
                "UPDATE capability_calls SET arguments_json=? WHERE call_id=?",
                [json.dumps(safe_result(replay_args), ensure_ascii=False, allow_nan=False), call_id],
            )
        error = None
        try:
            value, target, result_summary = await asyncio.wait_for(
                _execute(tool.id, args, context), timeout=50
            )
            value = safe_result(value)
            if len(json.dumps(value, ensure_ascii=False)) > 120000:
                value = {"truncated": True, "notice": "完整结果请打开平台记录查看。"}
            status = "completed"
            if tool.id == "analysis_start" and value.get("status") == "error":
                status = "failed"
                error = {"code": "unavailable", "message": result_summary}
        except asyncio.CancelledError:
            with _terminal_db() as db:
                db.execute(
                    "UPDATE capability_calls SET status='failed',result_summary='调用已中断',completed_at=? WHERE call_id=?",
                    [int(time.time()), call_id],
                )
                row = db.execute("SELECT * FROM capability_calls WHERE call_id=?", [call_id]).fetchone()
                response = {
                    "ok": False,
                    "call": _public_call(row),
                    "data": {},
                    "error": {"code": "unavailable", "message": "调用已中断，请查看已有任务记录"},
                }
                db.execute(
                    "UPDATE capability_calls SET response_json=? WHERE call_id=?",
                    [json.dumps(response, ensure_ascii=False), call_id],
                )
            expected_response["value"] = json.dumps(response, ensure_ascii=False, allow_nan=False)
            raise
        except Exception as exc:
            status = "failed"
            reason = None
            if isinstance(exc, HTTPException) and exc.status_code == 404:
                code, result_summary = "not_found", "记录不存在或不可访问"
            elif isinstance(exc, DataInsufficient):
                code, result_summary = "data_insufficient", "所需资料或最新指标预热不足，未生成有效计算结果"
            elif getattr(exc, "error_code", None) == "original_required":
                # The model must see that declaring first-hand evidence before
                # obtaining any original text is a rejected action, not a warning.
                code, result_summary = "original_required", str(exc.detail)
            elif getattr(exc, "error_code", None) == "kline_unavailable":
                # A missing K-line is a data availability fact, not an engine
                # bug: keep the reason so the model can choose another source.
                reason = str(exc.reason)
                code, result_summary = "kline_unavailable", reason
            elif (
                isinstance(exc, (ValidationError, ValueError, TypeError))
                or isinstance(exc, HTTPException)
                and exc.status_code in {400, 422}
            ):
                code, result_summary = "invalid_arguments", "参数或指标输入无效"
            elif isinstance(exc, HTTPException) and exc.status_code == 409:
                code, result_summary = "conflict", "已有研究任务运行，请先查看已有记录"
            else:
                code, result_summary = "unavailable", "本次平台数据或引擎不可用，请稍后重试"
            value, error = {}, {"code": code, "message": result_summary}
            if reason is not None:
                error["reason"] = reason
        with _terminal_db() as db:
            db.execute(
                "UPDATE capability_calls SET status=?,result_summary=?,target_json=?,completed_at=? WHERE call_id=?",
                [status, result_summary, json.dumps(target), int(time.time()), call_id],
            )
            row = db.execute("SELECT * FROM capability_calls WHERE call_id=?", [call_id]).fetchone()
            response = {
                "ok": status == "completed",
                "call": _public_call(row),
                "data": value,
                "source_kind": tool.source_kind,
                "evidence_status": "platform_result_not_external_verification",
            }
            if error:
                response["error"] = error
            db.execute(
                "UPDATE capability_calls SET response_json=? WHERE call_id=?",
                [json.dumps(response, ensure_ascii=False, allow_nan=False), call_id],
            )
        expected_response["value"] = json.dumps(response, ensure_ascii=False, allow_nan=False)
        return response

    def verify_terminal():
        with get_db() as db:
            row = db.execute(
                "SELECT status,response_json FROM capability_calls WHERE call_id=? AND run_id=?",
                [call_id, context["run_id"]],
            ).fetchone()
        expected = expected_response.get("value")
        if (
            not row
            or row["status"] not in {"completed", "failed"}
            or expected is None
            or json.loads(row["response_json"]) != json.loads(expected)
        ):
            raise RuntimeError("capability_terminal_persistence_unconfirmed")

    async def complete():
        try:
            await lease.wait_owned()
            await lease.finish(verify_terminal)
        finally:
            lease.release()

    failure, response = None, None
    with lease:
        try:
            response = await owned_call()
        except BaseException as exc:
            failure = exc
            if not expected_response:
                lease.block("persistence_failed")
    finalizer = asyncio.create_task(complete())
    _call_finalizers.add(finalizer)

    def completed(task):
        _call_finalizers.discard(task)
        if not task.cancelled():
            task.exception()

    finalizer.add_done_callback(completed)
    # With no retained descendants finish completes now. A start response remains
    # immediate while its real business child and this durable parent stay owned.
    await asyncio.sleep(0)
    if failure is not None:
        raise failure
    return response


@router.get("/capabilities")
async def api_capabilities(request: Request):
    require_auth(request)
    return {"capabilities": capability_catalog()}


@router.get("/convs/{conv_id}/capability-calls")
async def api_conversation_calls(conv_id: str, request: Request):
    user = require_auth(request)
    _owned_conversation(user, conv_id)
    return {"calls": list_calls(user, conv_id=conv_id)}


@router.get("/capability-calls")
async def api_capability_calls(request: Request, view: View | None = None, limit: int = 20):
    user = require_auth(request)
    return {"calls": list_calls(user, view=view or "", limit=limit)}


def get_call_snapshot(username: str, call_id: str) -> dict:
    with get_db() as db:
        row = db.execute(
            "SELECT * FROM capability_calls WHERE call_id=? AND username=?", [call_id, username]
        ).fetchone()
    if not row:
        raise HTTPException(404, "调用记录不存在或不可访问")
    _owned_conversation(username, row["conv_id"])
    response = json.loads(row["response_json"] or "{}")
    call = _public_call(row)
    return {
        "call": call,
        "params": json.loads(row["arguments_json"] or "{}"),
        "result": response.get("data", {}),
        "target": call["target"],
        "error": response.get("error"),
        "notice": "原调用快照，未重新请求行情或计算；私密自由文本不在调用参数账本中保存。",
    }


@router.get("/capabilities/calls/{call_id}")
@router.get("/capability-calls/{call_id}")
async def api_call_snapshot(call_id: str, request: Request):
    return get_call_snapshot(require_auth(request), call_id)


@router.get("/internal/capabilities/tools")
async def api_bridge_tools(request: Request):
    _authenticate_bridge(request)
    return {
        "tools": [
            {
                "name": t.id,
                "title": t.label,
                "description": t.description,
                "inputSchema": t.schema.model_json_schema(),
                "annotations": {"readOnlyHint": t.read_only, "destructiveHint": False},
            }
            for t in _TOOLS
            if t.id not in _PAUSED_EXECUTION_TOOLS
        ]
    }


@router.post("/internal/capabilities/call")
async def api_bridge_call(request: Request):
    context = _authenticate_bridge(request)
    body = await request.body()
    if len(body) > 32768:
        raise HTTPException(413, "调用参数过大")
    try:
        call = CallRequest.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "平台调用格式无效") from None
    return await dispatch_call(context, call)
