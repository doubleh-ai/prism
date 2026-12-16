"""Declarative single source of truth for Prism's read-only sensor metadata.

Centralizes sensor titles, descriptions, categories, expected payload fields,
lightweight health-probe arguments, source areas, and native agent capability
mappings so `server/mcp_provider.py` projects a coherent `tools/list` catalog
with zero cross-file drift.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal

SensorCategory = Literal["equity", "futures", "cross_market", "intel_radar", "system"]

CATEGORY_LABELS_CN: dict[str, str] = {
    "equity": "A 股与 ETF",
    "futures": "期货与跨市场",
    "cross_market": "期货与跨市场",
    "intel_radar": "事件与资金",
    "system": "平台运行",
}


@dataclass(frozen=True)
class SensorMeta:
    """Declarative metadata for one standalone read-only MCP sensor."""

    name: str
    title_cn: str
    description: str
    category: SensorCategory
    payload_fields: tuple[str, ...]
    probe_arguments: dict[str, Any]
    target_area: str
    native_capability_ids: tuple[str, ...] = ()
    timeout: int | None = None
    list_limit: int | None = None

    @property
    def category_label_cn(self) -> str:
        return CATEGORY_LABELS_CN[self.category]

    def mcp_meta(self, default_timeout: int = 30) -> dict[str, Any]:
        """Return read-only discovery metadata attached to MCP `tools/list` entries."""
        return {
            "category": self.category,
            "category_label_cn": self.category_label_cn,
            "payload_fields": list(self.payload_fields),
            "probe_arguments": deepcopy(self.probe_arguments),
            "target_area": self.target_area,
            "timeout_seconds": self.timeout if self.timeout is not None else default_timeout,
            "native_capability_ids": list(self.native_capability_ids),
        }


_SPECS: tuple[SensorMeta, ...] = (
    SensorMeta(
        name="market_thermometer",
        title_cn="市场温度计",
        description="读取公开市场温度和期货风向标。",
        category="equity",
        payload_fields=("indexes", "indices", "items"),
        probe_arguments={},
        target_area="server/market_thermometer.py + server/mcp_provider.py",
        native_capability_ids=("market_thermometer",),
    ),
    SensorMeta(
        name="etf_opportunity_pool",
        title_cn="ETF 机会池",
        description="读取精选 ETF 的公开行情和统计。",
        category="equity",
        payload_fields=("opportunities", "rows", "etfs", "items", "pool"),
        probe_arguments={},
        target_area="server/market_thermometer.py + server/mcp_provider.py",
        native_capability_ids=("etf_opportunity_pool",),
    ),
    SensorMeta(
        name="ashare_observations",
        title_cn="A 股技术观测",
        description="读取 A 股及 ETF 的报价、近期指标与交易所开闭市依据（session_evidence）。",
        category="equity",
        payload_fields=("observations", "rows", "items"),
        probe_arguments={"symbols": ["600000"]},
        target_area="server/market/ + server/mcp_provider.py",
        native_capability_ids=("ashare_observations",),
    ),
    SensorMeta(
        name="ashare_quotes",
        title_cn="A 股行情",
        description="读取 A 股及 ETF 的公开报价。",
        category="equity",
        payload_fields=("quotes",),
        probe_arguments={"symbols": ["512890"]},
        target_area="server/market/ + server/mcp_provider.py",
        native_capability_ids=("market_quote",),
    ),
    SensorMeta(
        name="ashare_kline",
        title_cn="A 股历史 K 线",
        description="读取 A 股及 ETF 的 OHLCV、复权方式和数据来源。",
        category="equity",
        payload_fields=("bars", "klines", "rows"),
        probe_arguments={
            "symbol": "600000",
            "period": "daily",
            "limit": 5,
            "adjustment": "qfq",
        },
        target_area="server/market/kline_reads.py + server/mcp_provider.py",
        native_capability_ids=("market_kline",),
    ),
    SensorMeta(
        name="ashare_kline_batch",
        title_cn="A 股批量历史 K 线",
        description="并发读取最多 30 个 A 股、ETF 或指数的 OHLCV，附实际复权方式与缓存状态。",
        category="equity",
        payload_fields=("items",),
        probe_arguments={
            "symbols": ["600000", "sh000300"],
            "period": "daily",
            "limit": 5,
            "adjustment": "qfq",
        },
        target_area="server/market/kline_reads.py + server/mcp_provider.py",
        native_capability_ids=("ashare_kline_batch",),
    ),
    SensorMeta(
        name="market_breadth_sentiment",
        title_cn="市场广度与情绪",
        description="读取 A 股涨跌广度、涨跌停、炸板率、相对成交额与情绪温度。",
        category="equity",
        payload_fields=("advancers", "decliners", "sentiment_score", "sentiment_regime"),
        probe_arguments={"include_sectors": False},
        target_area="server/market_breadth.py + server/mcp_provider.py",
        native_capability_ids=("market_breadth_sentiment",),
    ),
    SensorMeta(
        name="margin_and_capital_flows",
        title_cn="两融与资金拥挤度",
        description="读取沪深融资余额及标的融资净买入、买入占成交比与主力资金观测。",
        category="equity",
        payload_fields=("market_margin", "items"),
        probe_arguments={"symbols": ["600000"], "days": 20},
        target_area="server/market/margin_flows.py + server/mcp_provider.py",
        native_capability_ids=("margin_and_capital_flows",),
    ),
    SensorMeta(
        name="futures_term_structure",
        title_cn="期货期限结构与仓单",
        description="读取近月、主力、远月期限结构、年化展期收益及仓单覆盖。交易所数据缺失时可使用新浪同日合约行情。",
        category="futures",
        payload_fields=("items",),
        probe_arguments={"symbols": ["CU"]},
        target_area="server/futures_term_structure.py + server/mcp_provider.py",
        native_capability_ids=("futures_term_structure",),
    ),
    SensorMeta(
        name="ashare_industry_constituents",
        title_cn="A 股行业成分",
        description="按六位申万行业代码读取煤炭、钢铁及下属三级行业的当前成分和来源日期。行业归属不代表公司实际敞口。",
        category="equity",
        payload_fields=("items",),
        probe_arguments={"industry_code": "801040"},
        target_area="server/market/industry_constituents.py + server/mcp_provider.py",
        timeout=10,
    ),
    SensorMeta(
        name="ashare_fundamentals",
        title_cn="A 股财务与估值",
        description="批量读取 A 股估值及财务指标。指定 as_of 时限定为该日已可见的数据。",
        category="equity",
        payload_fields=("items",),
        probe_arguments={"symbols": ["600000"]},
        target_area="server/market/ + server/mcp_provider.py",
        native_capability_ids=("market_fundamentals",),
    ),
    SensorMeta(
        name="ashare_calendar",
        title_cn="A 股防雷日历",
        description="读取财报预约、限售解禁及除权除息披露。",
        category="equity",
        payload_fields=("items",),
        probe_arguments={"symbols": ["600000"]},
        target_area="server/ashare_calendar.py + server/mcp_provider.py",
        native_capability_ids=("ashare_calendar",),
    ),
    SensorMeta(
        name="ashare_sasac_dividend_screen",
        title_cn="国资高股息筛选",
        description="依据实际控制人和股东披露筛选国资控股高股息 A 股，区分国务院国资委、其他中央国有和地方国资委。",
        category="equity",
        payload_fields=("items", "excluded_by_ownership_examples"),
        probe_arguments={
            "symbols": ["601088", "601398"],
            "min_dividend_yield_pct": 2.0,
            "limit": 5,
        },
        target_area="server/market/state_ownership.py + server/mcp_provider.py",
        native_capability_ids=("ashare_sasac_dividend_screen",),
        timeout=25,
    ),
    SensorMeta(
        name="etf_share_flows",
        title_cn="ETF 份额申赎流向",
        description="读取 ETF 份额净申赎、单位净值与背离信号。",
        category="equity",
        payload_fields=("items", "summary_signals"),
        probe_arguments={"symbols": ["512890"], "limit": 5},
        target_area="server/etf_flows.py + server/mcp_provider.py",
        native_capability_ids=("etf_share_flows",),
    ),
    SensorMeta(
        name="equity_valuation_percentiles",
        title_cn="五年估值与股息分位",
        description="读取 A 股与 ETF 的五年估值和股息率分位，可附近期逐日时点分位。",
        category="equity",
        payload_fields=("items",),
        probe_arguments={"symbols": ["600000"]},
        target_area="server/market/valuation_percentiles.py + server/mcp_provider.py",
        native_capability_ids=("equity_valuation_percentiles",),
    ),
    SensorMeta(
        name="futures_wind_vane",
        title_cn="期货风向标",
        description="读取代表性期货行情、现货基差和仓单预览。",
        category="futures",
        payload_fields=("products", "items", "rows"),
        probe_arguments={"limit": 3},
        target_area="server/futures.py + server/mcp_provider.py",
        native_capability_ids=("futures_intelligence",),
    ),
    SensorMeta(
        name="futures_snapshot",
        title_cn="期货品种快照",
        description="读取单个期货品种的研究快照。",
        category="futures",
        payload_fields=("symbol", "product", "price", "warrant"),
        probe_arguments={"symbol": "CU"},
        target_area="server/futures_workspace.py + server/warehouse_receipts.py",
        native_capability_ids=("futures_snapshot",),
    ),
    SensorMeta(
        name="supply_chain_bridge",
        title_cn="期股产业链桥",
        description="读取期股产业链、利润和联动预览。",
        category="cross_market",
        payload_fields=("chains",),
        probe_arguments={"chain_id": "copper"},
        target_area="server/futures_equity_bridge.py",
        native_capability_ids=("industry_chain",),
    ),
    SensorMeta(
        name="dragon_tiger_overview",
        title_cn="龙虎榜与期货席位",
        description="读取 A 股龙虎榜和期货会员持仓排名。",
        category="cross_market",
        payload_fields=("ashare", "futures"),
        probe_arguments={"kind": "both", "limit": 3},
        target_area="server/dragon_tiger.py + server/mcp_provider.py",
        native_capability_ids=("dragon_tiger_summary",),
    ),
    SensorMeta(
        name="global_macro_parity",
        title_cn="全球宏观平价",
        description="读取海外基准、汇率和跨市场价差。",
        category="cross_market",
        payload_fields=("usdcnh", "fx", "items", "benchmarks", "cross_spreads"),
        probe_arguments={"symbol": "CU"},
        target_area="server/futures_global.py + server/mcp_provider.py",
        native_capability_ids=("futures_intelligence",),
    ),
    SensorMeta(
        name="futures_spot_history",
        title_cn="期货现货历史",
        description="读取期货品种对应的现货历史观测。",
        category="futures",
        payload_fields=(
            "observations",
            "series",
            "history",
            "spot_prices",
            "prices",
            "points",
            "items",
            "rows",
            "aligned_basis",
        ),
        probe_arguments={"symbol": "CU", "limit": 5},
        target_area="server/futures_spot_history.py + server/mcp_provider.py",
        native_capability_ids=("futures_spot_history",),
        timeout=50,
        list_limit=600,
    ),
    SensorMeta(
        name="radar_recent_events",
        title_cn="市场事件雷达",
        description="按重要性分级读取最近的公开雷达事件。",
        category="intel_radar",
        payload_fields=("events", "items"),
        probe_arguments={"limit": 5},
        target_area="server/event_radar.py + server/mcp_provider.py",
    ),
    SensorMeta(
        name="circle_public_intel",
        title_cn="公开圈子情报",
        description="读取尚未过期的圈内公开情报。",
        category="intel_radar",
        payload_fields=("items", "posts"),
        probe_arguments={"limit": 3},
        target_area="server/private_agent.py + server/mcp_provider.py",
        native_capability_ids=("circle_intel_search",),
    ),
    SensorMeta(
        name="platform_health_probe",
        title_cn="平台健康探针",
        description="读取服务版本、过去 24 小时错误数量和各只读工具的运行状态。",
        category="system",
        payload_fields=("status", "tools"),
        probe_arguments={},
        target_area="server/mcp_provider.py",
        timeout=3,
    ),
)

SENSOR_METADATA: dict[str, SensorMeta] = {spec.name: spec for spec in _SPECS}


def verify_sensor_registry_alignment() -> dict[str, Any]:
    """Validate 1:1 alignment across SENSOR_METADATA, MCP tools, and native capabilities."""
    from . import mcp_provider
    from .agent import tools as agent_tools

    registry_names = set(SENSOR_METADATA)
    mcp_names = set(mcp_provider._TOOLS)
    missing_from_mcp = sorted(registry_names - mcp_names)
    missing_from_registry = sorted(mcp_names - registry_names)
    if missing_from_mcp or missing_from_registry:
        raise AssertionError(f"Sensor registry / MCP mismatch: {missing_from_mcp=} {missing_from_registry=}")

    known_native = set(agent_tools.PLATFORM_TOOLS) | set(agent_tools._CUSTOM)
    unknown_native: dict[str, list[str]] = {}
    for name, spec in SENSOR_METADATA.items():
        bad = [cap for cap in spec.native_capability_ids if cap not in known_native]
        if bad:
            unknown_native[name] = bad
        tool = mcp_provider._TOOLS[name]
        tool.arguments.model_validate(spec.probe_arguments)
    if unknown_native:
        raise AssertionError(f"Unknown native capability ids in SENSOR_METADATA: {unknown_native}")

    return {
        "ok": True,
        "sensor_count": len(SENSOR_METADATA),
        "categories": {spec.category for spec in SENSOR_METADATA.values()},
    }
