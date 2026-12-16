"""Explicit in-process Agent tools; no CLI, MCP bridge or self-HTTP dispatch.

Platform work retains the original dispatcher/audit/owner checks. Additional
source/knowledge work stays under the real Agent lease's owned blocking pool.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import time
from collections.abc import Callable
from datetime import date
from urllib.parse import urlsplit

import httpx

from ..research_context import EvidenceTracker
from ..source_urls import public_source_url, redact_source_text
from ..work_lifecycle import Lease
from .market_evidence import PLATFORM_SNAPSHOT_RENDERERS, ingest_platform_snapshot

PLATFORM_TOOLS = (
    "futures_snapshot",
    "futures_inventory",
    "futures_spread",
    "futures_basis",
    "futures_spot_history",
    "futures_term_structure",
    "market_quote",
    "market_fundamentals",
    "ashare_observations",
    "ashare_calendar",
    "ashare_sasac_dividend_screen",
    "etf_share_flows",
    "equity_valuation_percentiles",
    "market_kline",
    "ashare_kline_batch",
    "market_breadth_sentiment",
    "margin_and_capital_flows",
    "market_search",
    "indicator_list",
    "indicator_eval",
    "scan_status",
    "industry_overview",
    "industry_chain",
    "industry_context",
    "report_list",
    "report_get",
    "analysis_status",
    "watchlist_get",
    "research_read",
    "research_record_claims",
    "research_record_relations",
    "research_scope",
)
MAX_ARGUMENT_BYTES = 32768
# One claim batch carries the report's numbers with verbatim quotes, so it is far
# larger than a search or read call. Production run 8c746a5a submitted a
# legitimate thirteen-claim batch above the general cap; the argument-shape
# checks rejected it before pydantic saw it and no claim could be retried. The
# claim tool therefore gets its own allowance while every other tool keeps the
# general cap.
MAX_CLAIM_ARGUMENT_BYTES = 131072
_ARGUMENT_BYTES = {"research_record_claims": MAX_CLAIM_ARGUMENT_BYTES}
MAX_OUTPUT_BYTES = 120000
_CUSTOM = {
    "market_thermometer": ("读取A股指数均线量能与期货风向标", "platform_data"),
    "etf_opportunity_pool": ("读取场内核心ETF池与期股映射信号", "platform_data"),
    "platform_guide": ("查阅Prism平台功能指南", "platform_data"),
    "workbench_action": ("执行工作台操作", "platform_data"),
    "portfolio_risk": ("核对我的持仓风险", "portfolio_snapshot"),
    "futures_intelligence": ("读取期货V2分位与产业利润", "platform_data"),
    "dragon_tiger_summary": ("读取盘后龙虎榜与主力席位", "platform_data"),
    "persona_propose_trait": ("提议写入投研画像", "historical_research"),
    "circle_intel_search": ("检索圈内鲜活情报池", "platform_data"),
    "circle_intel_submit": ("收录圈内情报或私密笔记", "historical_research"),
    "watchman_create": ("创建私人盯盘守望规则", "platform_data"),
    "knowledge_search": ("检索我的历史研究", "historical_research"),
    "knowledge_get": ("读取我的历史研究", "historical_research"),
    "source_read": ("读取公开资料节选", "external_web"),
    "source_find": ("查找公开资料", "external_web"),
    "source_original": ("获取巨潮公告原文", "external_web"),
}
_CUSTOM_META = {
    "workbench_action": ("market", False),
    "futures_intelligence": ("futures", True),
    "dragon_tiger_summary": ("lhb", True),
    "circle_intel_submit": ("intel", False),
    "watchman_create": ("reports", False),
    "persona_propose_trait": ("preferences", False),
}
_ERRORS = {
    "risk_permission_required": "请先在持仓与风险检查中允许公开行情对价及新研究风险摘要，再新建研究；本次未查询行情",
    "risk_snapshot_changed": "持仓、授权或研究状态已变化，请核对后新建研究；本次结果未返回",
    "unknown_tool": "该工具不可用",
    "unknown_action": "该工作台动作不存在，请查阅平台动作手册",
    "forbidden": "当前账号未开通这项工作台功能",
    "invalid_arguments": "工具参数无效",
    "unavailable_context": "当前研究授权不可用",
    "not_found": "记录不存在或不可访问",
    "conflict": "调用标识已被使用",
    "rate_limited": "本轮工具调用已达上限",
    "source_unavailable": "原始页面资料暂不可用，未形成有效节选",
    "data_insufficient": "所需资料不足，未形成有效计算结果",
    "original_required": "本次研究尚未取得任何原文文档，标 verified_source 的登记已被拒绝：请先调用 source_original 取得公告PDF原文并记录 document_id 和命中页码，或把该结论改标 secondhand 后重新登记。",
    "unavailable": "本次工具未能完成，请保留研究缺口",
}


# "arguments_too_large" is a retryable shape failure: the model can submit the
# same claims in a smaller batch, so the runtime treats it like a pydantic
# rejection instead of an opaque "other" error.
_ERROR_KINDS = ("pydantic", "provider", "timeout", "arguments_too_large", "other")
_MAX_ERROR_DETAILS = 3


class NativeToolError(RuntimeError):
    """Tool failure carrying a stable code plus privacy-safe failure details.

    ``details`` only ever contains pydantic field paths and error types: tool
    arguments may contain research content, so submitted values never leave the
    model call. ``kind`` classifies the origin for observability events.
    """

    def __init__(self, code="unavailable", *, details=(), kind="other"):
        self.code = code if code in _ERRORS else "unavailable"
        self.details = _clean_details(details)
        self.kind = kind if kind in _ERROR_KINDS else "other"
        super().__init__(self.code)


def _invalid_tool_arguments(loc: str, error_type: str) -> NativeToolError:
    return NativeToolError("invalid_arguments", details=[{"loc": loc, "type": error_type}], kind="pydantic")


def _clean_details(details):
    cleaned = []
    for item in details or ():
        if not isinstance(item, dict):
            continue
        path, kind = item.get("loc"), item.get("type")
        if type(path) is not str or type(kind) is not str or not path or not kind:
            continue
        cleaned.append({"loc": path[:200], "type": kind[:80]})
        if len(cleaned) >= _MAX_ERROR_DETAILS:
            break
    return tuple(cleaned)


def _pydantic_details(error):
    """Keep the first failing field paths and error types from a validation error.

    Values are deliberately dropped: a rejected claim carries report text and
    source references, so only ``loc``/``type`` may leave the tool.
    """
    collect = getattr(error, "errors", None)
    if not callable(collect):
        return []
    return _field_errors(collect())


def _field_errors(errors, *, prefix=""):
    details = []
    for item in errors:
        if not isinstance(item, dict):
            continue
        location = item.get("loc") or ()
        parts = [str(part) for part in location if type(part) in {str, int}]
        if prefix:
            parts.insert(0, prefix)
        path = ".".join(parts)
        kind = item.get("type")
        if path and type(kind) is str:
            details.append({"loc": path, "type": kind})
        if len(details) >= _MAX_ERROR_DETAILS:
            break
    return details


def _failure_kind(error):
    if isinstance(error, (asyncio.TimeoutError, TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(error, httpx.HTTPError) or getattr(error, "status_code", None) is not None:
        return "provider"
    return "other"


def _platform():
    from .. import capabilities

    return capabilities


def _custom_definitions():
    from ..platform_guide import TOPIC_IDS
    from ..workbench_actions import WORKBENCH_ACTIONS
    from .discovery import SCHEMA

    return [
        *[
            {
                "name": name,
                "description": _CUSTOM[name][0] + "。仅返回公开观测，缺项保留，供研究参考。",
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            }
            for name in ("market_thermometer", "etf_opportunity_pool")
        ],
        {
            "name": "platform_guide",
            "description": "查阅 Prism 投研工作台的功能说明与操作指南。用户询问工作区用法、按钮位置、期货比价、雷达提醒、识图或反馈入口时，先查阅本指南。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "enum": ["all", *TOPIC_IDS],
                        "description": "all 返回主题目录。copilot_actions 返回可执行动作及参数示例。",
                    },
                    "query": {
                        "type": "string",
                        "maxLength": 120,
                        "description": "用户关于平台用法的问题或关键词，如‘防雷日历’、‘指标实验室’、‘作战午报’。",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "workbench_action",
            "description": "按用户请求执行工作台动作，并向客户端发送联动操作回执。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "action_id": {
                        "type": "string",
                        "description": (
                            "已注册动作："
                            + "、".join(WORKBENCH_ACTIONS)
                            + "。不确定某模块最新动作或参数结构时，可先调 "
                            "platform_guide(topic='copilot_actions') 查阅实时动作手册。"
                        ),
                    },
                    "params": {
                        "type": "object",
                        "description": "按平台动作手册中该动作对应的 params_schema 填写。",
                    },
                },
                "additionalProperties": False,
                "required": ["action_id"],
            },
        },
        {
            "name": "portfolio_risk",
            "description": "在本人已允许行情对价及风险摘要分享时，按本轮固定持仓版本核对风险。只返回汇总金额、规则和行情日期，不返回代码、数量或持仓明细；保留缺项与假设，不连接券商、不下单。一轮只采集一次；变更或撤销授权需新建研究。",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "futures_intelligence",
            "description": "读取期货研究数据。覆盖国内期货（历史分位、季节性分位、现货基差成因与仓单折算解读、MA/MACD/KDJ/BOLL/RSI五维技术面、前20会员多空持仓、跨品种利润、内外盘比价、买卖方基本面博弈及期股映射）及全球外盘基准（CL=WTI原油、OIL=布伦特原油、NG=美天然气、GC=美黄金、HF_SI=美白银、HG=美精铜、CAD=伦铜、AHD=伦铝、NID=伦镍、SND=伦锡、ZSD=伦锌、S=美豆、HF_SM=美豆粕、BO=美豆油、HF_C=美玉米、CT=美棉）。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "pattern": "^(?:[Hh][Ff]_)?[A-Za-z]{1,4}$",
                        "description": "国内如 AU、CF、RB、SC，外盘如 CL、OIL、GC、CAD。重名时 SI=工业硅、SM=锰硅、C=玉米。外盘用 HF_SI（纽约白银）、HF_SM（美豆粕）、HF_C（美玉米）。",
                    }
                },
                "required": ["symbol"],
                "additionalProperties": False,
            },
        },
        {
            "name": "dragon_tiger_summary",
            "description": "读取『盘后龙虎榜』公开披露汇总：支持查询（1）scope='ashare'：沪深北当日龙虎榜总览简报、机构专用席位合计净买额、知名游资动向、拉萨散户集中营预警及上榜个股排行；（2）scope='stock_seats'：单只上榜 A 股的买方前五 vs 卖方前五营业部/机构席位明细（需传6位 ticker）；（3）scope='futures'：上期所/上期能源/郑商所主力期货品种前20名会员多空持仓龙虎榜与头部期货席位净增减。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["ashare", "stock_seats", "futures"],
                        "description": "查询范围：ashare=A股盘后龙虎榜全市场汇总；stock_seats=单只股票买五卖五席位明细；futures=期货主力会员持仓龙虎榜。",
                    },
                    "ticker": {
                        "type": "string",
                        "maxLength": 16,
                        "description": "当 scope='stock_seats' 时必填 6 位股票代码（如 000977、300308）。",
                    },
                    "date": {
                        "type": "string",
                        "pattern": "^\\d{4}-\\d{2}-\\d{2}$",
                        "description": "可选交易日期 YYYY-MM-DD（留空默认取最新已披露交易日）。",
                    },
                },
                "required": ["scope"],
                "additionalProperties": False,
            },
        },
        {
            "name": "persona_propose_trait",
            "description": "当用户在对话中明确表达希望长期遵循的个人研究习惯、投资纪律、负面回避准则或输出格式偏好时，生成一张待用户人工点击确认的画像记忆提议卡（不会未经确认静默改写用户画像）。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "trait_text": {
                        "type": "string",
                        "minLength": 2,
                        "maxLength": 200,
                        "description": "简练清晰的个人投研准则描述，如‘分析消费股优先核对经营现金流与合同负债变化’。",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["discipline", "focus", "format", "avoid"],
                        "default": "focus",
                    },
                    "reason": {
                        "type": "string",
                        "maxLength": 240,
                        "description": "简短说明提议依据。",
                    },
                },
                "required": ["trait_text"],
                "additionalProperties": False,
            },
        },
        {
            "name": "circle_intel_search",
            "description": "检索平台『圈内情报池』中尚未过期的圈友共享情报与本人私密笔记（含策略应对剧本、产业传闻、宏观预期、盘口交叉体检与信源历史印证率）。注意：返回内容为圈内主观策略或未证实线索，引用时须严格与官方公告事实分层说明。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "maxLength": 80,
                        "description": "可选关键词、股票代码、板块名或期货品种（留空则返回最新鲜活情报）。",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["", "strategy", "rumor", "macro", "channel"],
                        "default": "",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "circle_intel_submit",
            "description": "当用户在对话中明确要求『把这段小道消息/策略记下来』时调用，自动完成分支拆解、盘口温度计核验与保鲜期设置。为严防隐私外泄，Agent 代记条目强制存入当前用户本人的『私密笔记（仅自己可见）』；若用户希望公开共享给全圈友，请提示其在『圈内情报』页面手动发布。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "raw_text": {"type": "string", "minLength": 4, "maxLength": 4000},
                    "visibility": {"type": "string", "enum": ["circle", "private"], "default": "private"},
                    "anonymous": {"type": "boolean", "default": False},
                },
                "required": ["raw_text"],
                "additionalProperties": False,
            },
        },
        {
            "name": "watchman_create",
            "description": "当用户在对话中明确要求『帮我盯着某个价格/涨跌幅/关键词并在触发时提醒我』时，创建一条后台 0-Token 自动轮询的私人盯盘守望规则（如‘600519 跌破 1480 提醒我’或‘风向命中 光模块 提醒我’）。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "instruction": {
                        "type": "string",
                        "minLength": 3,
                        "maxLength": 240,
                        "description": "简明中文盯盘指令，如‘沪深300 跌破 4000 提醒我’或‘601138 涨幅超过 5% 提醒我’。",
                    }
                },
                "required": ["instruction"],
                "additionalProperties": False,
            },
        },
        {
            "name": "source_find",
            "description": "用短的公开关键词或沪深六位证券代码查找公告与新闻线索，不需猜测URL或提供搜索密钥。覆盖上交所和深交所公告、新浪滚动索引及财联社最新电报首页；新浪和财联社仅在有界列表内匹配，非全文历史搜索。每次最多两个来源，保留日期、分页、来源和缺口。搜索结果和摘要只是线索，不能直接登记为 claim 来源；涉及财务数字时必须先用 source_original 取得原文。不要发送用户持仓、个人信息或凭证。",
            "input_schema": copy.deepcopy(SCHEMA),
        },
        {
            "name": "source_original",
            "description": "取得 verified_source 的唯一路径：按公开关键词在巨潮资讯网检索首个匹配公告，下载完整PDF原文并把每个物理页登记为本轮证据。凡涉及财报、公告或交易披露中的财务数字，必须先调用本工具定位原文页码，再用返回的 document_id 和 page 填写 source_locator；本轮没有本工具返回的原文文档时，服务端会拒绝 verified_source 登记并返回 original_required。返回 document_id、页数、文件sha256及目标数字命中页；原文按页保存但内容仍待语义核验。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 160},
                    "start_date": {
                        "type": "string",
                        "pattern": "^\\d{4}-\\d{2}-\\d{2}$",
                        "description": "公告日期范围起点，可与end_date一起限定。",
                    },
                    "end_date": {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"},
                    "contains": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 100,
                        "description": "需要在原文中核对的数字，如170,899,152,276.34；返回命中页和上下文。",
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "name": "knowledge_search",
            "description": "检索当前账号的历史研究；排除本轮，历史观点不等于最新事实。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 160},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "name": "knowledge_get",
            "description": "读取当前账号的一份历史研究；不可读取本轮或其他账号资料。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "pattern": "^(research|report):[A-Za-z0-9_-]{1,128}$"}
                },
                "required": ["id"],
                "additionalProperties": False,
            },
        },
        {
            "name": "source_read",
            "description": "读取获准公开来源的实际节选。PDF 默认前10页；可先查目录，再指定物理页 first_page 和 page_count 读取相关章节，勿要求用户提供页码。节选不代表全文已读或事实已核验，也不会登记原文文档；涉及财务数字须先用 source_original 取得原文页。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "maxLength": 2048, "format": "uri"},
                    "first_page": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 2000,
                        "description": "仅用于 PDF，从1开始的物理页码，不是文中印刷页码。",
                    },
                    "page_count": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
    ]


def native_catalog() -> list[dict]:
    """Static public catalogue; no fake lease, transport or execution authority."""
    rows = [copy.deepcopy(row) for row in _platform().capability_catalog() if row["id"] in PLATFORM_TOOLS]
    for spec in _custom_definitions():
        label, kind = _CUSTOM[spec["name"]]
        target_view, is_read_only = _CUSTOM_META.get(spec["name"], ("reports", True))
        rows.append(
            {
                "id": spec["name"],
                "label": label,
                "description": spec["description"],
                "input_schema": copy.deepcopy(spec["input_schema"]),
                "source_kind": kind,
                "view": target_view,
                "target_view": target_view,
                "read_only": is_read_only,
            }
        )
    return rows


def _fetch_source(url, *, allowed_hosts, **page_selection):
    from .sources import fetch_public_source

    return fetch_public_source(url, allowed_hosts=allowed_hosts, **page_selection)


def _find_sources(arguments):
    from .discovery import find

    return find(arguments)


def _knowledge_call(name, username, arguments, run_id):
    from . import knowledge

    if name == "knowledge_search":
        value = knowledge.search(
            username, arguments["query"], limit=arguments.get("limit", 8), exclude_run_id=run_id
        )
        if value.get("reviewed_claims"):
            from ..research.knowledge import record_usage

            record_usage(username, run_id, value["reviewed_claims"])
        return value
    value = knowledge.get(username, arguments["id"])
    if (
        isinstance(value, dict)
        and isinstance(value.get("document"), dict)
        and value["document"].get("run_id") == run_id
    ):
        raise NativeToolError("not_found")
    return value


def _ingest(username, run_id, call, block, refs):
    from ..research.ledger import ingest_tool_result

    return ingest_tool_result(username, run_id, call, block, refs)


def _original_fetch(arguments):
    from .origin_source import fetch_original

    return fetch_original(arguments)


def _ingest_original(username, run_id, call, payload):
    from ..research.ledger import ingest_original_document

    return ingest_original_document(username, run_id, call, payload)


def _snapshot_evidence(username, run_id, call, observation):
    """Render one futures snapshot as evidence pages and record it for this run.

    Runs in the auxiliary worker: rendering and the SQLite write never belong on
    the event loop. ``None`` means the observation is too incomplete to register;
    the tool result itself is left untouched either way.
    """
    from ..futures import snapshot_document
    from ..research.ledger import ingest_market_snapshot

    document = snapshot_document(observation)
    if document is None:
        return None
    return ingest_market_snapshot(username, run_id, call, document)


def _inventory_evidence(username, run_id, call, observation):
    """Render one collected inventory observation as evidence pages for this run.

    Mirrors ``_snapshot_evidence``; ``futures_inventory.snapshot_document``
    returns ``None`` for an unavailable product, so a missing warrant report
    never becomes a document.
    """
    from ..futures_inventory import snapshot_document
    from ..research.ledger import ingest_market_snapshot

    document = snapshot_document(observation)
    if document is None:
        return None
    return ingest_market_snapshot(
        username,
        run_id,
        call,
        document,
        access_method="futures_inventory",
    )


def _spread_evidence(username, run_id, call, observation):
    """Render one collected spread as evidence pages and record it for this run.

    Mirrors ``_snapshot_evidence``; ``spread_document`` returns ``None`` for an
    unavailable spread, so a missing month or price never becomes a document.
    """
    from ..futures_spread import spread_document
    from ..research.ledger import ingest_market_snapshot

    document = spread_document(observation)
    if document is None:
        return None
    return ingest_market_snapshot(
        username,
        run_id,
        call,
        document,
        access_method="futures_spread",
        request={
            "symbol": document.get("symbol"),
            "trading_day": document.get("data_period"),
        },
    )


def _basis_evidence(username, run_id, call, observation):
    """Render one collected spot-futures basis as evidence pages for this run.

    Mirrors ``_snapshot_evidence``; ``futures_basis.snapshot_document`` returns
    ``None`` for an unavailable basis, so an unsolved check page, a missing
    quote or an inconsistent unit never becomes a document.
    """
    from ..futures_basis import snapshot_document
    from ..research.ledger import ingest_market_snapshot

    document = snapshot_document(observation)
    if document is None:
        return None
    return ingest_market_snapshot(
        username,
        run_id,
        call,
        document,
        access_method="futures_basis",
        request={
            "symbol": document.get("symbol"),
            "date": document.get("data_period"),
        },
    )


def _spot_history_evidence(username, run_id, call, observation):
    """Render one collected spot-price series as evidence pages for this run.

    Mirrors ``_snapshot_evidence``; ``futures_spot_history.history_document``
    returns ``None`` for an unavailable or incomplete series, so missing dates
    never become numbers and only an observed, unit-checked series is stored as
    this run's original document.
    """
    from ..futures_spot_history import history_document
    from ..research.ledger import ingest_market_snapshot

    document = history_document(observation)
    if document is None:
        return None
    return ingest_market_snapshot(
        username,
        run_id,
        call,
        document,
        access_method="futures_spot_history",
        request={
            "symbol": document.get("symbol"),
            "start_date": observation.get("requested_start"),
            "end_date": observation.get("requested_end"),
        },
    )


_MARKET_EVIDENCE = {
    "futures_snapshot": _snapshot_evidence,
    "futures_inventory": _inventory_evidence,
    "futures_spread": _spread_evidence,
    "futures_basis": _basis_evidence,
    "futures_spot_history": _spot_history_evidence,
    **dict.fromkeys(PLATFORM_SNAPSHOT_RENDERERS, ingest_platform_snapshot),
}


def _encoded(value):
    try:
        return json.dumps(
            value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise NativeToolError("invalid_arguments") from None


def _valid_url(value):
    if type(value) is not str or not 1 <= len(value) <= 2048 or public_source_url(value) is None:
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme == "https" and parsed.port in (None, 443)
    except ValueError:
        return False


def _iso_date(value):
    if type(value) is not str or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


class NativeTools:
    def __init__(
        self,
        context: dict,
        lease: Lease,
        evidence: EvidenceTracker,
        *,
        allowed_source_hosts: tuple[str, ...] = (),
        emit_intent: Callable[[dict], None] | None = None,
    ):
        if (
            type(context) is not dict
            or set(context) != {"username", "conv_id", "run_id"}
            or not all(type(v) is str and 0 < len(v) <= 200 for v in context.values())
            or type(lease) is not Lease
            or lease.kind != "agent"
            or type(evidence) is not EvidenceTracker
            or evidence.run_id != context["run_id"]
        ):
            raise NativeToolError("unavailable_context")
        if (
            type(allowed_source_hosts) is not tuple
            or len(allowed_source_hosts) > 32
            or not all(
                type(h) is str and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", h)
                for h in allowed_source_hosts
            )
        ):
            raise NativeToolError("invalid_arguments")
        self.context = dict(context)
        self.lease, self.evidence = lease, evidence
        self.allowed_source_hosts = tuple(h.lower() for h in allowed_source_hosts)
        self.emit_intent = emit_intent
        self._cache = {}
        self._source_dates = {}
        self._risk_result = None
        self._lock = asyncio.Lock()
        self._authorize()

    def _authorize(self):
        try:
            platform = _platform()
            if platform._run_parent(self.context) is not self.lease:
                raise NativeToolError("unavailable_context")
            platform._owned_conversation(self.context["username"], self.context["conv_id"])
            probe = self.lease.manager.admit("request", parent=self.lease, persist_required=False)
            probe.release()
        except Exception:
            raise NativeToolError("unavailable_context") from None

    def definitions(self) -> list[dict]:
        self._authorize()
        return [
            {"name": row["id"], "description": row["description"], "input_schema": row["input_schema"]}
            for row in native_catalog()
        ]

    def _validate(self, name, arguments, call_id):
        if type(name) is not str or name not in {*PLATFORM_TOOLS, *_CUSTOM}:
            raise NativeToolError("unknown_tool")
        has_field_details = name in {"workbench_action", "source_find", "source_original", "source_read"}
        if type(arguments) is not dict:
            # The provider substitutes None when a streamed tool_use input JSON
            # cannot be parsed; keep that distinguishable from schema failures.
            if has_field_details and arguments is not None:
                raise _invalid_tool_arguments("arguments", "dict_type")
            raise NativeToolError(
                "invalid_arguments",
                details=[{"loc": "arguments", "type": "invalid_json"}],
            )
        if type(call_id) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,200}", call_id) is None:
            raise NativeToolError("invalid_arguments")
        if len(arguments) > 30 or not all(type(key) is str for key in arguments):
            if has_field_details:
                raise _invalid_tool_arguments("arguments", "extra_forbidden")
            raise NativeToolError("invalid_arguments")
        if len(_encoded(arguments)) > _ARGUMENT_BYTES.get(name, MAX_ARGUMENT_BYTES):
            # Distinguishable from an opaque rejection: the same claims in a
            # smaller batch are a valid retry, so the runtime may buy one more
            # claim call instead of losing the whole batch.
            raise NativeToolError(
                "invalid_arguments",
                details=[{"loc": "arguments", "type": "arguments_too_large"}],
                kind="arguments_too_large",
            )
        if name in PLATFORM_TOOLS:
            spec = _platform().REGISTRY.get(name)
            if spec is None:
                raise NativeToolError("unknown_tool")
            try:
                spec.schema.model_validate(arguments)
            except Exception as error:
                raise NativeToolError(
                    "invalid_arguments",
                    details=_pydantic_details(error),
                    kind="pydantic",
                ) from None
        elif name == "platform_guide":
            from ..platform_guide import TOPIC_IDS

            topic = arguments.get("topic", "")
            if (
                not set(arguments) <= {"topic", "query"}
                or type(topic) is not str
                or topic not in {"", "all", *TOPIC_IDS}
                or (
                    "query" in arguments
                    and (type(arguments["query"]) is not str or len(arguments["query"]) > 120)
                )
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "workbench_action":
            if not set(arguments) <= {"action_id", "params"}:
                raise _invalid_tool_arguments("arguments", "extra_forbidden")
            action_id = arguments.get("action_id")
            if not isinstance(action_id, str) or not action_id.strip():
                raise _invalid_tool_arguments("action_id", "string_type")
            params = arguments.get("params")
            if params is not None and type(params) is not dict:
                raise _invalid_tool_arguments("params", "dict_type")
        elif name in ("portfolio_risk", "market_thermometer", "etf_opportunity_pool"):
            if arguments:
                raise NativeToolError("invalid_arguments")
        elif name == "futures_intelligence":
            from .. import futures_global, futures_workspace

            raw_sym = arguments.get("symbol")
            is_hf_prefixed = type(raw_sym) is str and raw_sym.strip().upper().startswith("HF_")
            dom_sym = (
                None
                if is_hf_prefixed
                else (futures_workspace.normalize_symbol(raw_sym) if type(raw_sym) is str else None)
            )
            glb_sym = futures_global.normalize_global_code(raw_sym) if type(raw_sym) is str else None
            if set(arguments) != {"symbol"} or (dom_sym is None and glb_sym is None):
                raise NativeToolError("invalid_arguments")
        elif name == "dragon_tiger_summary":
            from ..dragon_tiger import normalize_stock_seats_ticker

            allowed_keys = {"scope", "ticker", "date"}
            scope = arguments.get("scope")
            ticker = arguments.get("ticker", "")
            if (
                not {"scope"} <= set(arguments) <= allowed_keys
                or scope not in {"ashare", "stock_seats", "futures"}
                or (
                    "date" in arguments
                    and (
                        type(arguments["date"]) is not str
                        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", arguments["date"])
                    )
                )
                or type(ticker) is not str
                or len(ticker) > 16
                or (scope == "stock_seats" and not normalize_stock_seats_ticker(ticker))
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "persona_propose_trait":
            if (
                not {"trait_text"} <= set(arguments) <= {"trait_text", "category", "reason"}
                or type(arguments["trait_text"]) is not str
                or not 2 <= len(arguments["trait_text"].strip()) <= 200
                or (
                    "category" in arguments
                    and arguments["category"] not in {"discipline", "focus", "format", "avoid"}
                )
                or (
                    "reason" in arguments
                    and (type(arguments["reason"]) is not str or len(arguments["reason"]) > 240)
                )
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "circle_intel_search":
            if (
                not set(arguments) <= {"query", "category"}
                or (
                    "query" in arguments
                    and (type(arguments["query"]) is not str or len(arguments["query"]) > 80)
                )
                or (
                    "category" in arguments
                    and arguments["category"] not in {"", "strategy", "rumor", "macro", "channel"}
                )
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "circle_intel_submit":
            if (
                not {"raw_text"} <= set(arguments) <= {"raw_text", "visibility", "anonymous"}
                or type(arguments["raw_text"]) is not str
                or not 4 <= len(arguments["raw_text"].strip()) <= 4000
                or ("visibility" in arguments and arguments["visibility"] not in {"circle", "private"})
                or ("anonymous" in arguments and type(arguments["anonymous"]) is not bool)
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "watchman_create":
            if (
                set(arguments) != {"instruction"}
                or type(arguments["instruction"]) is not str
                or not 3 <= len(arguments["instruction"].strip()) <= 240
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "knowledge_search":
            if (
                not {"query"} <= set(arguments) <= {"query", "limit"}
                or type(arguments["query"]) is not str
                or not arguments["query"].strip()
                or len(arguments["query"]) > 160
                or type(arguments.get("limit", 8)) is not int
                or not 1 <= arguments.get("limit", 8) <= 20
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "knowledge_get":
            if (
                set(arguments) != {"id"}
                or type(arguments["id"]) is not str
                or re.fullmatch(r"(?:research|report):[A-Za-z0-9_-]{1,128}", arguments["id"]) is None
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "source_find":
            from .discovery import DiscoveryArgumentError, validate

            try:
                validate(arguments)
            except DiscoveryArgumentError as error:
                raise _invalid_tool_arguments(error.loc, error.error_type) from None
            except (ValueError, TypeError, OverflowError):
                raise _invalid_tool_arguments("arguments", "value_error") from None
        elif name == "source_original":
            if not set(arguments) <= {"query", "start_date", "end_date", "contains"}:
                raise _invalid_tool_arguments("arguments", "extra_forbidden")
            if "query" not in arguments:
                raise _invalid_tool_arguments("query", "missing")
            for key, maximum in (("query", 160), ("contains", 100)):
                if key in arguments:
                    value = arguments[key]
                    if type(value) is not str or not value.strip() or len(value) > maximum:
                        raise _invalid_tool_arguments(key, "value_error")
            if ("start_date" in arguments) != ("end_date" in arguments):
                missing = "end_date" if "start_date" in arguments else "start_date"
                raise _invalid_tool_arguments(missing, "missing")
            for key in ("start_date", "end_date"):
                if key in arguments and not _iso_date(arguments[key]):
                    raise _invalid_tool_arguments(key, "date_format")
            if "start_date" in arguments and arguments["start_date"] > arguments["end_date"]:
                raise _invalid_tool_arguments("start_date", "date_range_invalid")
        elif name == "source_read":
            if not set(arguments) <= {"url", "first_page", "page_count"}:
                raise _invalid_tool_arguments("arguments", "extra_forbidden")
            if "url" not in arguments:
                raise _invalid_tool_arguments("url", "missing")
            if not _valid_url(arguments["url"]):
                raise _invalid_tool_arguments("url", "url_format")
            for key, maximum in (("first_page", 2000), ("page_count", 20)):
                if key in arguments and (
                    type(arguments[key]) is not int or not 1 <= arguments[key] <= maximum
                ):
                    raise _invalid_tool_arguments(key, "int_range")

    def _error(self, code, *, source_kind="unknown", call=None, details=(), kind="other"):
        code = code if code in _ERRORS else "unavailable"
        error = {
            "code": code,
            "kind": kind if kind in _ERROR_KINDS else "other",
            "message": _ERRORS[code],
        }
        safe_details = _clean_details(details)
        if safe_details:
            error["details"] = [dict(item) for item in safe_details]
        result = {
            "ok": False,
            "data": {},
            "refs": [],
            "source_kind": source_kind,
            "error": error,
        }
        if call is not None:
            result["call"] = call
        return result

    def _safe(self, value):
        value = _platform().safe_result(value)
        if len(_encoded(value)) > MAX_OUTPUT_BYTES:
            return {"truncated": True, "notice": "结果过大，完整资料请查看平台记录。"}
        return value

    def _final(self, value, name):
        # Manual chapters carry JSON Schema, including nested choices and arrays.
        value = _platform().safe_result(value, depth_limit=16 if name == "platform_guide" else 8)
        if len(_encoded(value)) > MAX_OUTPUT_BYTES:
            value["data"] = {"truncated": True, "notice": "结果过大，完整资料请查看平台记录。"}
            value["refs"] = []
        if len(_encoded(value)) > MAX_OUTPUT_BYTES:
            return self._error("unavailable")
        return value

    def _custom_call(self, name, call_id, started, *, ok, arguments=None):
        label, kind = _CUSTOM[name]
        target = {"view": "reports", "run_id": self.context["run_id"]}
        if name == "futures_intelligence" and isinstance(arguments, dict):
            from .. import futures_global, futures_workspace

            raw_s = str(arguments.get("symbol") or "").strip().upper()
            dom_s = None if raw_s.startswith("HF_") else futures_workspace.normalize_symbol(raw_s)
            glb_s = futures_global.normalize_global_code(raw_s)
            if dom_s:
                target = {"view": "futures", "symbol": dom_s, "href": f"/futures?symbol={dom_s}"}
            elif glb_s:
                target = {"view": "futures", "global": glb_s, "href": f"/futures?global={glb_s}"}
        elif name == "dragon_tiger_summary":
            sc = str((arguments or {}).get("scope") or "ashare")
            tk = str((arguments or {}).get("ticker") or "").strip()
            target = {
                "view": "lhb",
                "tab": "futures" if sc == "futures" else "ashare",
                "ticker": tk,
                "href": "/prism?mode=lhb",
            }
        summary_map = {
            "platform_guide": "已查阅平台官方功能指南",
            "workbench_action": "已执行工作台操作",
            "dragon_tiger_summary": "已读取交易所盘后龙虎榜与主力席位公开披露",
            "portfolio_risk": "已返回风险估算摘要，缺项仍保留；不是实际账户认证",
            "source_original": "已取得公告原文并按页登记，内容仍待语义核验",
        }
        return {
            "call_id": hashlib.sha256((self.context["run_id"] + "\0" + call_id).encode()).hexdigest(),
            "run_id": self.context["run_id"],
            "conv_id": self.context["conv_id"],
            "capability_id": name,
            "label": label,
            "source_kind": kind,
            "status": "completed" if ok else "failed",
            "target": target,
            "created_at": started,
            "completed_at": int(time.time()),
            "input_summary": label,
            "result_summary": summary_map.get(name, "已读取资料，内容仍待语义核验")
            if ok
            else "未形成可用资料，保留研究缺口",
        }

    def _persist_custom_call(self, call, fingerprint):
        """Indexed shared history keeps metadata, not query text or documents.

        Evidence stays in the owned research. A persistence failure propagates
        rather than presenting an unrecorded operation as recorded success.
        """
        from ..database import get_db

        self._authorize()
        context = self.context
        receipt = {
            "ok": call["status"] == "completed",
            "call": call,
            "data": {"research_run_id": context["run_id"]},
            "source_kind": call["source_kind"],
        }
        with get_db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not db.execute(
                    "SELECT c.id FROM conversations c JOIN users u ON u.username=c.username "
                    "WHERE c.id=? AND c.username=? AND c.deleted_at IS NULL AND u.disabled_at IS NULL",
                    [context["conv_id"], context["username"]],
                ).fetchone():
                    raise NativeToolError("unavailable_context")
                db.execute(
                    "INSERT INTO capability_calls(call_id,run_id,username,conv_id,request_id,capability_id,"
                    "arguments_hash,status,input_summary,result_summary,target_json,response_json,created_at,"
                    "completed_at,arguments_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        call["call_id"],
                        context["run_id"],
                        context["username"],
                        context["conv_id"],
                        "native-" + call["call_id"],
                        call["capability_id"],
                        fingerprint,
                        call["status"],
                        call["input_summary"],
                        call["result_summary"],
                        json.dumps(call["target"]),
                        json.dumps(receipt, ensure_ascii=False),
                        call["created_at"],
                        call["completed_at"],
                        "{}",
                    ],
                )
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    async def _read_source(self, arguments, call_id):
        existing = self.evidence.calls.get(call_id)
        if call_id in self.evidence.completed or existing and existing.get("name") != "source_read":
            raise NativeToolError("conflict")
        value = await self.lease.manager.run_blocking(
            "auxiliary",
            _fetch_source,
            arguments["url"],
            parent=self.lease,
            allowed_hosts=self.allowed_source_hosts,
            **{key: arguments[key] for key in ("first_page", "page_count") if key in arguments},
        )
        if type(value) is not dict:
            raise NativeToolError("source_unavailable")
        data = self._safe(value)
        if data.get("published_at") and not data.get("published_at_basis"):
            data["published_at_basis"] = "tool_metadata"
        index = self._source_dates.get(value.get("url"))
        if index and not data.get("published_at"):
            data["published_at"] = index["published_at"]
            data["published_at_basis"] = "source_index_metadata"
            data["publication_index"] = {"url": index["index_url"], "body_sha256": index["index_body_sha256"]}
        data["semantic_status"], data["original_verified"] = "unreviewed", False
        if isinstance(value.get("text"), str) and isinstance(data.get("text"), str):
            data["text_truncated"] = bool(value.get("text_truncated")) or len(data["text"]) < len(
                value["text"]
            )
        if (
            value.get("status") != "ok"
            or not _valid_url(value.get("url"))
            or type(data.get("text")) is not str
            or not data["text"].strip()
        ):
            return {
                "ok": False,
                "data": data,
                "refs": [],
                "source_kind": "external_web",
                "error": {"code": "source_unavailable", "message": _ERRORS["source_unavailable"]},
            }
        call = {"type": "tool_use", "id": call_id, "name": "WebFetch", "input": {"url": value["url"]}}
        block = {"type": "tool_result", "tool_use_id": call_id, "content": data["text"]}
        self.evidence.record_call(call)
        refs = self.evidence.record_result(block, retrieved_at=value.get("retrieved_at"))
        refs = [
            {
                **ref,
                "title": data.get("title") or ref["url"],
                "published_at": data.get("published_at"),
                "published_at_basis": data.get("published_at_basis"),
                "index_source_url": index.get("index_url") if index else None,
                "index_body_sha256": index.get("index_body_sha256") if index else None,
                "semantic_status": "unreviewed",
                "original_obtained": False,
                "original_verified": False,
                "original_preserved": False,
                "content_scope": "server_extracted_excerpt",
                "body_sha256": value.get("body_sha256"),
                "page_range": value.get("page_range"),
                "total_pages": value.get("total_pages"),
            }
            for ref in refs
        ]
        refs = await self.lease.manager.run_blocking(
            "auxiliary",
            _ingest,
            self.context["username"],
            self.context["run_id"],
            call,
            block,
            refs,
            parent=self.lease,
        )
        return {"ok": True, "data": data, "refs": self._safe(refs), "source_kind": "external_web"}

    async def _read_original(self, arguments, call_id):
        existing = self.evidence.calls.get(call_id)
        if call_id in self.evidence.completed or existing and existing.get("name") != "source_original":
            raise NativeToolError("conflict")
        value = await self.lease.manager.run_blocking(
            "auxiliary", _original_fetch, arguments, parent=self.lease
        )
        if type(value) is not dict:
            raise NativeToolError("source_unavailable")
        if value.get("status") != "ok":
            return {
                "ok": False,
                "data": self._safe({"status": value.get("status"), "detail": value.get("detail")}),
                "refs": [],
                "source_kind": "external_web",
                "error": {"code": "source_unavailable", "message": _ERRORS["source_unavailable"]},
            }
        call = {
            "type": "tool_use",
            "id": call_id,
            "name": "source_original",
            "input": {
                key: arguments[key]
                for key in ("query", "start_date", "end_date", "contains")
                if key in arguments
            },
        }
        try:
            stored = await self.lease.manager.run_blocking(
                "auxiliary",
                _ingest_original,
                self.context["username"],
                self.context["run_id"],
                call,
                value,
                parent=self.lease,
            )
        except NativeToolError:
            raise
        except Exception:
            return self._error("source_unavailable", source_kind="external_web")
        document = stored.get("document") if isinstance(stored, dict) else None
        passages = stored.get("passages") if isinstance(stored, dict) else None
        if not isinstance(document, dict) or not isinstance(passages, list):
            raise NativeToolError("source_unavailable")
        page_meta = [
            {
                "page": row["page"],
                "passage_id": row["passage_id"],
                "chars": row["chars"],
                "sha256": row["sha256"],
            }
            for row in passages
            if isinstance(row, dict) and isinstance(row.get("page"), int)
        ]
        matches = []
        for match in value.get("matches") or []:
            if not isinstance(match, dict):
                continue
            snippet = match.get("snippet")
            matches.append(
                {
                    "page": match.get("page"),
                    "char_offset": match.get("char_offset"),
                    "snippet": redact_source_text(snippet)[:600] if isinstance(snippet, str) else "",
                }
            )
        data = {
            "document_id": document["document_id"],
            "title": document.get("title"),
            "publisher": document.get("publisher"),
            "published_at": document.get("published_at"),
            "retrieved_at": document.get("retrieved_at"),
            "page_count": document.get("page_count"),
            "file_sha256": document.get("file_sha256"),
            "pdf_url": document.get("url"),
            "query": value.get("query"),
            "contains": value.get("contains"),
            "matches": matches,
            "pages": page_meta,
            "notice": "原文已按物理页登记；内容仍待语义核验，标 verified_source 时须填写 source_locator{document_id,page}。",
        }
        refs = [
            {
                "url": document["url"],
                "title": document.get("title"),
                "snippet": "",
                "snippet_truncated": False,
                "run_id": self.context["run_id"],
                "tool_call_id": call_id,
                "source_kind": "external_web",
                "content_scope": "original_pdf",
                "original_obtained": True,
                "original_verified": False,
                "semantic_status": "unreviewed",
                "document_id": document["document_id"],
                "passage_ids": list(document.get("passage_ids") or []),
                "body_sha256": document.get("file_sha256"),
                "page_range": [1, document.get("page_count")],
                "total_pages": document.get("page_count"),
                "retrieved_at": document.get("retrieved_at"),
                "published_at": document.get("published_at"),
            }
        ]
        return {
            "ok": True,
            "data": self._safe(data),
            "refs": self._safe(refs),
            "source_kind": "external_web",
        }

    async def _discover(self, arguments, call_id):
        value = await self.lease.manager.run_blocking(
            "auxiliary", _find_sources, arguments, parent=self.lease
        )
        if type(value) is not dict or type(value.get("items")) is not list or len(value["items"]) > 20:
            raise NativeToolError("source_unavailable")
        data = self._safe(value)
        if value.get("status") != "ok":
            return {
                "ok": False,
                "data": data,
                "refs": [],
                "source_kind": "external_web",
                "error": {"code": "source_unavailable", "message": _ERRORS["source_unavailable"]},
            }
        items = data.get("items", [])
        if any(
            type(i) is not dict or not _valid_url(i.get("url")) or type(i.get("title")) is not str
            for i in items
        ):
            raise NativeToolError("source_unavailable")
        if not items:
            return {"ok": True, "data": data, "refs": [], "source_kind": "external_web"}
        call = {
            "type": "tool_use",
            "id": call_id,
            "name": "WebSearch",
            "input": {"query": arguments.get("query") or arguments.get("stock_code")},
        }
        block = {
            "type": "tool_result",
            "tool_use_id": call_id,
            "content": json.dumps({"results": items}, ensure_ascii=False),
        }
        self.evidence.record_call(call)
        refs = self.evidence.record_result(block, retrieved_at=value.get("as_of"))
        indexed = {i["url"]: i for i in items}
        enriched = []
        for ref in refs:
            item = indexed.get(ref["url"])
            if not item:
                continue
            self._source_dates[item["url"]] = item
            enriched.append(
                {
                    **ref,
                    "published_at": item.get("published_at"),
                    "published_at_basis": "source_index_metadata",
                    "index_source_url": item.get("index_url"),
                    "index_body_sha256": item.get("index_body_sha256"),
                    "retrieved_at": item.get("retrieved_at") or ref.get("retrieved_at"),
                    "original_obtained": False,
                    "original_verified": False,
                    "content_scope": "search_snippet",
                }
            )
        refs = await self.lease.manager.run_blocking(
            "auxiliary",
            _ingest,
            self.context["username"],
            self.context["run_id"],
            call,
            block,
            enriched,
            parent=self.lease,
        )
        return {"ok": True, "data": data, "refs": self._safe(refs), "source_kind": "external_web"}

    async def _register_market_evidence(self, output, arguments, call_id, name, renderer):
        """Record a successful market-data observation as source evidence for this run.

        The report writer still receives the same tool result: this only adds the
        document reference that lets the ledger match report figures to pages.
        Evidence bookkeeping must never fail the market-data tool itself.
        """
        observation = output.get("data")
        if not isinstance(observation, (dict, list)):
            return
        call = {"type": "tool_use", "id": call_id, "name": name, "input": arguments}
        try:
            stored = await self.lease.manager.run_blocking(
                "auxiliary",
                renderer,
                self.context["username"],
                self.context["run_id"],
                call,
                observation,
                parent=self.lease,
            )
        except Exception:  # noqa: BLE001 - ignored so data availability is unaffected
            return
        if type(stored) is not dict or type(stored.get("document")) is not dict:
            return
        document = stored["document"]
        output["data_snapshot"] = self._safe(
            {
                "document_id": document.get("document_id"),
                "data_period": document.get("data_period"),
                "title": document.get("title"),
                "page_count": document.get("page_count"),
                "original_obtained": document.get("original_obtained") is True,
            }
        )

    async def _custom_market_output(self, name, arguments, call_id, data):
        output = {"ok": True, "data": self._safe(data), "refs": [], "source_kind": "platform_data"}
        await self._register_market_evidence(output, arguments, call_id, name, _MARKET_EVIDENCE[name])
        return output

    async def _perform(self, name, arguments, call_id):
        if name in PLATFORM_TOOLS:
            platform = _platform()
            request_id = hashlib.sha256((self.context["run_id"] + "\0" + call_id).encode()).hexdigest()
            result = await platform.dispatch_call(
                self.context,
                platform.CallRequest(
                    name=name,
                    arguments=arguments,
                    request_id=request_id,
                ),
            )
            if type(result) is not dict or type(result.get("ok")) is not bool:
                raise NativeToolError("unavailable")
            output = {
                "ok": result["ok"],
                "data": self._safe(result.get("data", {})),
                "refs": [],
                "source_kind": platform.REGISTRY[name].source_kind,
            }
            if type(result.get("call")) is dict:
                output["call"] = self._safe(result["call"])
            if result["ok"] is False:
                code = (
                    result.get("error", {}).get("code")
                    if type(result.get("error")) is dict
                    else "unavailable"
                )
                output["error"] = self._error(code)["error"]
            output["evidence_status"] = "platform_result_not_external_verification"
            renderer = _MARKET_EVIDENCE.get(name)
            if renderer is not None and output["ok"]:
                await self._register_market_evidence(output, arguments, call_id, name, renderer)
            return output
        if name in ("market_thermometer", "etf_opportunity_pool"):
            from ..market_thermometer import fetch_curated_etf_pool, fetch_market_thermometer

            data = await (
                fetch_market_thermometer() if name == "market_thermometer" else fetch_curated_etf_pool()
            )
            return await self._custom_market_output(name, arguments, call_id, data)
        if name == "platform_guide":
            from ..platform_guide import lookup_platform_guide

            guide = await self.lease.manager.run_blocking(
                "auxiliary",
                lookup_platform_guide,
                str(arguments.get("topic") or ""),
                str(arguments.get("query") or ""),
                parent=self.lease,
            )
            return {
                "ok": True,
                "data": guide,
                "refs": [],
                "source_kind": "platform_data",
            }
        if name == "workbench_action":
            from ..workbench_actions import WorkbenchActionError, execute_workbench_action

            action_id = arguments["action_id"].strip()
            params = arguments.get("params") or {}
            try:
                data = await execute_workbench_action(
                    self.context, action_id, params, emit_intent=self.emit_intent
                )
            except WorkbenchActionError as error:
                details = _field_errors(error.details, prefix="params")
                raise NativeToolError(
                    error.code,
                    details=details,
                    kind="pydantic" if details else "other",
                ) from None
            return await self._custom_market_output(
                name, {"action_id": action_id, "params": params}, call_id, data
            )
        if name == "portfolio_risk":
            from ..portfolio_valuation import agent_inputs, reprice

            try:
                version, frozen = agent_inputs(self.context["username"], self.context["run_id"])
            except Exception as error:
                from fastapi import HTTPException

                if isinstance(error, HTTPException) and error.status_code in {403, 409}:
                    raise NativeToolError(
                        "risk_permission_required" if error.status_code == 403 else "risk_snapshot_changed"
                    ) from None
                raise
            if self._risk_result is not None:
                cached = copy.deepcopy(self._risk_result)
                if cached.get("ok"):
                    cached["data"]["cached_for_this_run"] = True
                return cached
            # A failed/unknown read cannot restart with a new model call ID.
            self._risk_result = self._error("unavailable", source_kind="portfolio_snapshot")
            value = await reprice(
                self.context["username"], version, frozen_profile=frozen, authorize=self._authorize
            )
            self._risk_result = {
                "ok": True,
                "data": self._safe(
                    {
                        "risk": value["risk"],
                        "portfolio_version": value["portfolio_version"],
                        "profile_version": value["profile_version"],
                        "observed_at": value["observed_at"],
                        "snapshot_as_of": value["snapshot_as_of"],
                        "market_basis": value["market_basis"],
                        "notice": "仅为原持仓不变的对价估算，非券商账户或下单依据。",
                        "fixed_for_this_run": True,
                    }
                ),
                "refs": [],
                "source_kind": "portfolio_snapshot",
            }
            return copy.deepcopy(self._risk_result)
        if name == "futures_intelligence":
            from .. import futures, futures_global, futures_interpretation, futures_workspace

            raw_sym = str(arguments["symbol"]).strip().upper()
            code = None if raw_sym.startswith("HF_") else futures_workspace.normalize_symbol(raw_sym)
            if code is None:
                g_code = futures_global.normalize_global_code(raw_sym)
                if g_code is None:
                    raise NativeToolError("invalid_arguments")
                names = {s: futures_workspace._product(s)["name"] for s in futures_workspace.UNIVERSE}
                histories = {s: futures.series_history(s) for s in futures_workspace.UNIVERSE}
                gcard = await futures_global.build_global_card(g_code, names, histories)
                gmkt = dict((gcard.get("market") or {}).get("values") or {})
                gmkt.pop("bars", None)
                return await self._custom_market_output(
                    name,
                    arguments,
                    call_id,
                    {
                        "is_global": True,
                        "code": gcard.get("code"),
                        "name": gcard.get("name"),
                        "exchange": gcard.get("exchange"),
                        "exchange_name": gcard.get("exchange_name"),
                        "quote_unit": gcard.get("quote_unit"),
                        "role_note": gcard.get("role_note"),
                        "usdcnh": gcard.get("usdcnh"),
                        "fx": gcard.get("fx"),
                        "comparison_status": gcard.get("comparison_status"),
                        "reason": gcard.get("reason"),
                        "market": {
                            "status": (gcard.get("market") or {}).get("status"),
                            "stale": (gcard.get("market") or {}).get("stale"),
                            "collected_at": (gcard.get("market") or {}).get("collected_at"),
                            "data_as_of": (gcard.get("market") or {}).get("data_as_of"),
                            "source": (gcard.get("market") or {}).get("source"),
                            **gmkt,
                        },
                        "percentiles": gcard.get("percentiles"),
                        "technicals": (gcard.get("technicals") or {}).get("values"),
                        "technicals_data_as_of": (gcard.get("technicals") or {}).get("data_as_of"),
                        "card_insights": gcard.get("card_insights"),
                        "parity": gcard.get("parity"),
                        "cross_spreads": gcard.get("cross_spreads"),
                        "domestic_peers": gcard.get("domestic_peers"),
                        "entry_path": f"/futures?global={g_code}",
                    },
                )
            enriched = futures_interpretation.enrich(await futures_workspace.card(code))
            mkt = (enriched.get("market") or {}).get("values") or {}
            compact = {
                "symbol": enriched.get("symbol") or code,
                "name": enriched.get("name"),
                "exchange": enriched.get("exchange"),
                "archetype_label": enriched.get("archetype_label"),
                "market": {
                    "status": (enriched.get("market") or {}).get("status"),
                    "data_as_of": (enriched.get("market") or {}).get("data_as_of"),
                    "source": (enriched.get("market") or {}).get("source"),
                    "close": mkt.get("close"),
                    "open": mkt.get("open"),
                    "high": mkt.get("high"),
                    "low": mkt.get("low"),
                    "volume": mkt.get("volume"),
                    "open_interest": mkt.get("open_interest"),
                    "quote_unit": mkt.get("quote_unit"),
                },
                "technicals": (enriched.get("technicals") or {}).get("values"),
                "basis": (enriched.get("basis") or {}).get("values"),
                "inventory": (enriched.get("inventory") or {}).get("values"),
                "spread": (enriched.get("spread") or {}).get("values"),
                "card_insights": enriched.get("card_insights"),
                "margins": enriched.get("margins"),
                "global_linkage": futures_global.research_linkage(enriched),
                "fundamental_research": enriched.get("fundamental_research"),
                "causal_view": enriched.get("causal_view"),
                "chain_canvas": enriched.get("chain_canvas"),
                "roll_guard": enriched.get("roll_guard"),
                "pre_interpretation": (enriched.get("research_brief") or {}).get("pre_interpretation"),
                "notice": "期货研究V2.5平台核验快照；连续序列非可交易月份合约，具体期现与跨期可配合 futures_basis / futures_spread / futures_inventory 交叉核对。",
            }
            return await self._custom_market_output(name, arguments, call_id, compact)
        if name == "dragon_tiger_summary":
            from .. import dragon_tiger

            scope = arguments["scope"]
            req_date = str(arguments.get("date") or "").strip()
            if scope == "futures":
                fut_lhb = await dragon_tiger.fetch_futures_lhb()
                return await self._custom_market_output(
                    name,
                    arguments,
                    call_id,
                    {
                        "scope": "futures",
                        "trade_date": fut_lhb.get("trade_date") or fut_lhb.get("data_as_of"),
                        "summary": fut_lhb.get("summary"),
                        "items": (fut_lhb.get("items") or [])[:20],
                        "entry_path": "/prism?mode=lhb",
                    },
                )
            if scope == "stock_seats":
                code6 = dragon_tiger.normalize_stock_seats_ticker(arguments["ticker"])
                eff_date = req_date
                if not eff_date:
                    board = await dragon_tiger.fetch_ashare_lhb("")
                    eff_date = str(board.get("trade_date") or "")
                seats = await dragon_tiger.fetch_ashare_stock_seats(code6, eff_date)
                return await self._custom_market_output(name, arguments, call_id, seats)
            board = await dragon_tiger.fetch_ashare_lhb(req_date)
            return await self._custom_market_output(
                name,
                arguments,
                call_id,
                {
                    "scope": "ashare",
                    "trade_date": board.get("trade_date"),
                    "summary": board.get("summary"),
                    "top_items": (board.get("items") or [])[:20],
                    "source": board.get("source"),
                    "entry_path": "/prism?mode=lhb",
                },
            )
        if name == "persona_propose_trait":
            from ..preferences import propose_persona_trait

            proposal = await self.lease.manager.run_blocking(
                "auxiliary",
                propose_persona_trait,
                self.context["username"],
                self.context["run_id"],
                self.context["conv_id"],
                arguments["trait_text"],
                arguments.get("category", "focus"),
                arguments.get("reason", ""),
                parent=self.lease,
            )
            return {
                "ok": True,
                "data": self._safe(proposal),
                "refs": [],
                "source_kind": "historical_research",
            }
        if name == "circle_intel_search":
            from ..private_agent import list_visible_intel

            feed = await self.lease.manager.run_blocking(
                "auxiliary",
                lambda: list_visible_intel(
                    self.context["username"],
                    scope="active",
                    query=str(arguments.get("query") or ""),
                    category=str(arguments.get("category") or ""),
                    limit=12,
                ),
                parent=self.lease,
            )
            return {
                "ok": True,
                "data": self._safe(
                    {
                        "items": feed["items"],
                        "counts": feed["counts"],
                        "epistemic_notice": "圈内情报属于圈友主观研判或未证实线索，非交易所原始公告；引用时须单独标明信源与剩余有效期。",
                    }
                ),
                "refs": [],
                "source_kind": "platform_data",
            }
        if name == "circle_intel_submit":
            from ..private_agent import submit_circle_intel

            # Hard anti-exfiltration boundary: Agent tool writes strictly to the owner's
            # private vault (`visibility='private'`), never broadcasting to other users!
            saved_intel = await self.lease.manager.run_blocking(
                "auxiliary",
                lambda: submit_circle_intel(
                    self.context["username"],
                    raw_text=arguments["raw_text"],
                    visibility="private",
                    anonymous=False,
                ),
                parent=self.lease,
            )
            saved_intel = dict(saved_intel)
            saved_intel["privacy_guard"] = (
                "已安全存入本人私密笔记（仅自己可见）；如需向圈内公开共享，请在『圈内情报』工作台手动发布。"
            )
            return {
                "ok": True,
                "data": self._safe(saved_intel),
                "refs": [],
                "source_kind": "historical_research",
            }
        if name == "watchman_create":
            from ..private_agent import create_watchman_rule

            try:
                rule = await self.lease.manager.run_blocking(
                    "auxiliary",
                    create_watchman_rule,
                    self.context["username"],
                    arguments["instruction"],
                    parent=self.lease,
                )
            except ValueError:
                raise NativeToolError("invalid_arguments") from None
            return {
                "ok": True,
                "data": self._safe(rule),
                "refs": [],
                "source_kind": "platform_data",
            }
        if name == "source_read":
            return await self._read_source(arguments, call_id)
        if name == "source_original":
            return await self._read_original(arguments, call_id)
        if name == "source_find":
            return await self._discover(arguments, call_id)
        value = await self.lease.manager.run_blocking(
            "auxiliary",
            _knowledge_call,
            name,
            self.context["username"],
            arguments,
            self.context["run_id"],
            parent=self.lease,
        )
        return {"ok": True, "data": self._safe(value), "refs": [], "source_kind": "historical_research"}

    async def execute(self, name, args, call_id) -> dict:
        try:
            self._authorize()
            self._validate(name, args, call_id)
        except NativeToolError as error:
            return self._error(error.code, details=error.details, kind=error.kind)
        arguments = json.loads(_encoded(args))
        fingerprint = hashlib.sha256(_encoded({"name": name, "arguments": arguments})).hexdigest()
        async with self._lock:
            try:
                self._authorize()
            except NativeToolError as error:
                return self._error(error.code, details=error.details, kind=error.kind)
            cached = self._cache.get(call_id)
            if cached is not None:
                return copy.deepcopy(cached[1]) if cached[0] == fingerprint else self._error("conflict")
            if len(self._cache) >= 100:
                return self._error("rate_limited")
            # Reserve before awaiting work: cancellation cannot prove that an
            # owned blocking call stopped. The same ID must never refetch or
            # start another operation while completion is unknown.
            unknown = self._error("unavailable", source_kind=_CUSTOM.get(name, (None, "unknown"))[1])
            unknown.update({"execution_status": "unknown", "automatic_retry": False})
            self._cache[call_id] = (fingerprint, unknown)
            started = int(time.time())
            try:
                result = await self._perform(name, arguments, call_id)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                details, kind = (), _failure_kind(error)
                if isinstance(error, NativeToolError):
                    code, details, kind = error.code, error.details, error.kind
                else:
                    code = {
                        400: "invalid_arguments",
                        422: "invalid_arguments",
                        413: "invalid_arguments",
                        401: "unavailable_context",
                        403: "unavailable_context",
                        404: "not_found",
                        409: "conflict",
                        429: "rate_limited",
                    }.get(getattr(error, "status_code", None), "unavailable")
                result = self._error(
                    code,
                    source_kind=_CUSTOM.get(name, (None, "unknown"))[1],
                    details=details,
                    kind=kind,
                )
            if name in _CUSTOM:
                result["call"] = self._custom_call(
                    name, call_id, started, ok=result.get("ok") is True, arguments=arguments
                )
                self._persist_custom_call(result["call"], fingerprint)
            result = self._final(result, name)
            self._cache[call_id] = (fingerprint, copy.deepcopy(result))
            return result
