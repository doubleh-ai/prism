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
from datetime import date
from urllib.parse import urlsplit

import httpx

from ..research_context import EvidenceTracker
from ..source_urls import public_source_url, redact_source_text
from ..work_lifecycle import Lease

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
    "portfolio_risk": ("核对我的持仓风险", "portfolio_snapshot"),
    "futures_intelligence": ("读取期货V2分位与产业利润", "platform_data"),
    "dragon_tiger_summary": ("读取盘后龙虎榜与主力席位", "platform_data"),
    "trade_sizing_ticket": ("以损定量算仓与条件单配方", "platform_data"),
    "shadow_portfolio_read": ("读取T+1模拟盘与底牌持仓", "platform_data"),
    "shadow_paper_order": ("执行T+1影子模拟盘委托记账", "platform_data"),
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
    "futures_intelligence": ("futures", True),
    "dragon_tiger_summary": ("lhb", True),
    "trade_sizing_ticket": ("trade", True),
    "shadow_portfolio_read": ("trade", True),
    "shadow_paper_order": ("trade", False),
    "circle_intel_submit": ("intel", False),
    "watchman_create": ("reports", False),
    "persona_propose_trait": ("preferences", False),
}
_ERRORS = {
    "risk_permission_required": "请先在持仓与风险检查中允许公开行情对价及新研究风险摘要，再新建研究；本次未查询行情",
    "risk_snapshot_changed": "持仓、授权或研究状态已变化，请核对后新建研究；本次结果未返回",
    "unknown_tool": "该工具不可用",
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
    details = []
    for item in collect():
        if not isinstance(item, dict):
            continue
        location = item.get("loc") or ()
        path = ".".join(str(part) for part in location if type(part) in {str, int})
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
            "description": "查阅 Prism 投研工作台的权威功能说明书与操作指南。凡用户询问平台任何模块怎么用、按钮在哪里、T+1影子模拟盘有什么作用、算仓条件单如何与同花顺/东方财富联动、持仓截图导入隐私机制、外盘期货与比价怎么看、风向雷达GLOBAL作战简报或弹窗提醒怎么开、如何发图片或上报Bug等问题，必须优先调用本工具获取准确官方说明，严禁凭空猜测平台功能。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "enum": [
                            "all",
                            "overview",
                            "lhb_board",
                            "trade_suite",
                            "futures_global",
                            "radar_intel",
                            "market_kline",
                            "screener_indicators",
                            "copilot_privacy",
                        ],
                        "description": "可选模块主题：lhb_board=盘后龙虎榜(A股席位+期货主力持仓)；trade_suite=T+1模拟盘/条件单/同花顺联动/持仓导入；futures_global=80国内期货+16外盘/比价/基差仓单五维技术面；radar_intel=风向雷达/作战简报/弹窗提醒/圈内情报；market_kline=个股K线/产业链/回测；screener_indicators=选股口诀/指标实验室；copilot_privacy=Agent双模/识图/上报问题/画像底牌。",
                    },
                    "query": {
                        "type": "string",
                        "maxLength": 120,
                        "description": "用户关于平台用法或细节的提问关键词，如‘怎么用t+1’、‘同花顺联动’、‘作战午报’。",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "portfolio_risk",
            "description": "在本人已允许行情对价及风险摘要分享时，按本轮固定持仓版本核对风险。只返回汇总金额、规则和行情日期，不返回代码、数量或持仓明细；保留缺项与假设，不连接券商、不下单。一轮只采集一次；变更或撤销授权需新建研究。",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "futures_intelligence",
            "description": "读取期货研究 V2.5 本体引擎的品种全景情报：覆盖国内六大交易所全部80个活跃品种（上期所19、上期能源5、大商所23、郑商所20、广期所5、中金所8，含近5年分位、季节性分位、现货基差成因与仓单折算解读、MA/MACD/KDJ/BOLL/RSI五维技术面、前20会员多空持仓、跨品种利润、内外盘比价、买卖方基本面博弈及期股映射）以及16个全球外盘基准代码（CL=WTI原油、OIL=布伦特原油、NG=美天然气、GC=美黄金、SI=美白银、HG=美精铜、CAD=伦铜、AHD=伦铝、NID=伦镍、SND=伦锡、ZSD=伦锌、S=美豆、SM=美豆粕、BO=美豆油、HF_C=美玉米、CT=美棉）。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "pattern": "^(?:[Hh][Ff]_)?[A-Za-z]{1,4}$",
                        "description": "国内期货代码（如 AU、CF、RB、SC、M、IF、TL）或全球外盘代码（如 CL、OIL、GC、CAD、HF_C）。",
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
            "name": "trade_sizing_ticket",
            "description": "A股/ETF『以损定量』算仓与同花顺/东方财富条件单配方生成器：结合用户已存风控纪律（总资金、单票上限%、单笔最大止损%）与实时盘口，精确反推整手买入手数（自动适配主板100股、科创板688之200股起+1股规则、涨跌停及科创/创业板±2%价格笼子保护限价），输出可直接填入同花顺或东方财富App的条件单与次日T+1止损单参数卡。不连接券商且不下实盘单。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 16,
                        "description": "6位A股或场内ETF代码，如 000977、688041、300308、510300。",
                    },
                    "entry_price": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "maximum": 1000000,
                        "description": "计划触发买入价（留空默认取实时现价）。",
                    },
                    "stop_price": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "maximum": 1000000,
                        "description": "破位止损价（留空按板块波动自动推算）。",
                    },
                    "target_price": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "maximum": 1000000,
                        "description": "目标止盈价（留空默认 2.2R 赔率位）。",
                    },
                    "entry_mode": {
                        "type": "string",
                        "enum": ["breakout", "pullback"],
                        "default": "breakout",
                        "description": "breakout=突破买入条件单，pullback=回踩低吸条件单。",
                    },
                    "broker": {
                        "type": "string",
                        "enum": ["ths", "em"],
                        "description": "ths=同花顺App，em=东方财富App（留空取用户默认券商软件偏好）。",
                    },
                },
                "required": ["ticker"],
                "additionalProperties": False,
            },
        },
        {
            "name": "shadow_portfolio_read",
            "description": "读取当前登录用户的『A股 T+1 影子模拟盘』账户状态（初始本金、可用资金、总资产净值、累计收益率、平仓胜率、累计印花税/佣金、当前模拟持仓的T+1今日冻结股数与可卖股数、最近模拟交割流水）以及本人已导入的『私人仓位底牌』概要。",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "shadow_paper_order",
            "description": "仅当用户在对话中明确要求『用模拟盘买入/卖出某只A股或ETF』或『把这笔策略记入T+1模拟盘』时调用，在当前用户的 A股 T+1 影子模拟盘中执行实时盘口撮合记账（严格执行当日买入T+1锁仓冻结、卖出扣万5印花税与最低5元佣金）。严禁在普通分析问答中未经用户指令擅自下单；本工具仅操作平台内模拟盘，绝不触碰真实券商账户。",
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 16,
                        "description": "6位A股或ETF代码，如 000977、688041、510300。",
                    },
                    "side": {
                        "type": "string",
                        "enum": ["buy", "sell"],
                        "description": "buy=模拟买入（计入今日T+1冻结），sell=模拟卖出（校验可卖股数并扣除印花税）。",
                    },
                    "quantity": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 50000000,
                        "description": "委托股数（主板/创业板100股整数倍，科创板688最少200股起+1股递增）。",
                    },
                    "price": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "maximum": 1000000,
                        "description": "可选指定成交价（留空自动按实时最新盘口价撮合）。",
                    },
                    "stop_price": {"type": "number", "exclusiveMinimum": 0, "maximum": 1000000},
                    "target_price": {"type": "number", "exclusiveMinimum": 0, "maximum": 1000000},
                    "strategy_tag": {
                        "type": "string",
                        "maxLength": 40,
                        "description": "可选战法标签，如‘严选启动’、‘Agent模拟跟踪’。",
                    },
                    "note": {"type": "string", "maxLength": 160},
                },
                "required": ["ticker", "side", "quantity"],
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
        if type(arguments) is not dict:
            # The provider substitutes None when a streamed tool_use input JSON
            # cannot be parsed; keep that distinguishable from schema failures.
            raise NativeToolError(
                "invalid_arguments",
                details=[{"loc": "arguments", "type": "invalid_json"}],
            )
        if (
            type(call_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,200}", call_id) is None
            or not all(type(k) is str for k in arguments)
            or len(arguments) > 30
        ):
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

            if (
                not set(arguments) <= {"topic", "query"}
                or ("topic" in arguments and arguments["topic"] not in {"", "all", *TOPIC_IDS})
                or (
                    "query" in arguments
                    and (type(arguments["query"]) is not str or len(arguments["query"]) > 120)
                )
            ):
                raise NativeToolError("invalid_arguments")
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
            from ..ashare_trade import _clean_code6

            allowed_keys = {"scope", "ticker", "date"}
            scope = arguments.get("scope")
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
                or (
                    "ticker" in arguments
                    and (type(arguments["ticker"]) is not str or len(arguments["ticker"]) > 16)
                )
                or (scope == "stock_seats" and not _clean_code6(str(arguments.get("ticker") or "")))
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "trade_sizing_ticket":
            from ..ashare_trade import _clean_code6

            allowed_keys = {"ticker", "entry_price", "stop_price", "target_price", "entry_mode", "broker"}
            if (
                not {"ticker"} <= set(arguments) <= allowed_keys
                or type(arguments["ticker"]) is not str
                or not _clean_code6(arguments["ticker"])
                or any(
                    k in arguments
                    and (type(arguments[k]) not in {int, float} or not 0 < float(arguments[k]) <= 1_000_000)
                    for k in ("entry_price", "stop_price", "target_price")
                )
                or ("entry_mode" in arguments and arguments["entry_mode"] not in {"breakout", "pullback"})
                or ("broker" in arguments and arguments["broker"] not in {"ths", "em"})
            ):
                raise NativeToolError("invalid_arguments")
        elif name == "shadow_portfolio_read":
            if arguments:
                raise NativeToolError("invalid_arguments")
        elif name == "shadow_paper_order":
            from ..ashare_trade import _clean_code6

            allowed_keys = {
                "ticker",
                "side",
                "quantity",
                "price",
                "stop_price",
                "target_price",
                "strategy_tag",
                "note",
            }
            if (
                not {"ticker", "side", "quantity"} <= set(arguments) <= allowed_keys
                or type(arguments["ticker"]) is not str
                or not _clean_code6(arguments["ticker"])
                or arguments["side"] not in {"buy", "sell"}
                or type(arguments["quantity"]) is not int
                or not 1 <= arguments["quantity"] <= 50_000_000
                or any(
                    k in arguments
                    and (type(arguments[k]) not in {int, float} or not 0 < float(arguments[k]) <= 1_000_000)
                    for k in ("price", "stop_price", "target_price")
                )
                or (
                    "strategy_tag" in arguments
                    and (type(arguments["strategy_tag"]) is not str or len(arguments["strategy_tag"]) > 40)
                )
                or (
                    "note" in arguments
                    and (type(arguments["note"]) is not str or len(arguments["note"]) > 160)
                )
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
            from .discovery import validate

            try:
                validate(arguments)
            except (ValueError, TypeError, OverflowError):
                raise NativeToolError("invalid_arguments") from None
        elif name == "source_original":
            if (
                not {"query"} <= set(arguments) <= {"query", "start_date", "end_date", "contains"}
                or type(arguments["query"]) is not str
                or not arguments["query"].strip()
                or len(arguments["query"]) > 160
                or ("start_date" in arguments) != ("end_date" in arguments)
                or any(
                    key in arguments and not _iso_date(arguments[key]) for key in ("start_date", "end_date")
                )
                or ("start_date" in arguments and arguments["start_date"] > arguments["end_date"])
                or (
                    "contains" in arguments
                    and (
                        type(arguments["contains"]) is not str
                        or not arguments["contains"].strip()
                        or len(arguments["contains"]) > 100
                    )
                )
            ):
                raise NativeToolError("invalid_arguments")
        elif (
            not {"url"} <= set(arguments) <= {"url", "first_page", "page_count"}
            or not _valid_url(arguments["url"])
            or any(
                key in arguments and (type(arguments[key]) is not int or not 1 <= arguments[key] <= maximum)
                for key, maximum in (("first_page", 2000), ("page_count", 20))
            )
        ):
            raise NativeToolError("invalid_arguments")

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

    def _final(self, value):
        value = _platform().safe_result(value)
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
        elif name == "trade_sizing_ticket":
            tk = str((arguments or {}).get("ticker") or "").strip()
            target = {"view": "trade", "tab": "ticket", "ticker": tk, "href": "/prism?mode=trade"}
        elif name in {"shadow_portfolio_read", "shadow_paper_order"}:
            tk = str((arguments or {}).get("ticker") or "").strip()
            target = {"view": "trade", "tab": "shadow", "ticker": tk, "href": "/prism?mode=trade"}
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
            "dragon_tiger_summary": "已读取交易所盘后龙虎榜与主力席位公开披露",
            "portfolio_risk": "已返回风险估算摘要，缺项仍保留；不是实际账户认证",
            "source_original": "已取得公告原文并按页登记，内容仍待语义核验",
            "trade_sizing_ticket": "已生成以损定量整手仓位与同花顺/东方财富条件单配方（非实盘下单）",
            "shadow_portfolio_read": "已读取本人 T+1 影子模拟盘与底牌持仓状态",
            "shadow_paper_order": "已在本人 T+1 影子模拟盘完成模拟委托记账",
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
        if type(observation) is not dict:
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
            return {"ok": True, "data": self._safe(data), "refs": [], "source_kind": "platform_data"}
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
                "data": self._safe(guide),
                "refs": [],
                "source_kind": "platform_data",
            }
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
                return {
                    "ok": True,
                    "data": self._safe(
                        {
                            "is_global": True,
                            "code": gcard.get("code"),
                            "name": gcard.get("name"),
                            "exchange": gcard.get("exchange"),
                            "exchange_name": gcard.get("exchange_name"),
                            "quote_unit": gcard.get("quote_unit"),
                            "role_note": gcard.get("role_note"),
                            "usdcnh": gcard.get("usdcnh"),
                            "market": {
                                "status": (gcard.get("market") or {}).get("status"),
                                "data_as_of": (gcard.get("market") or {}).get("data_as_of"),
                                **gmkt,
                            },
                            "percentiles": gcard.get("percentiles"),
                            "technicals": (gcard.get("technicals") or {}).get("values"),
                            "card_insights": gcard.get("card_insights"),
                            "parity": gcard.get("parity"),
                            "cross_spreads": gcard.get("cross_spreads"),
                            "domestic_peers": gcard.get("domestic_peers"),
                            "entry_path": f"/futures?global={g_code}",
                        }
                    ),
                    "refs": [],
                    "source_kind": "platform_data",
                }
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
                "global_linkage": enriched.get("global_linkage"),
                "fundamental_research": enriched.get("fundamental_research"),
                "causal_view": enriched.get("causal_view"),
                "chain_canvas": enriched.get("chain_canvas"),
                "roll_guard": enriched.get("roll_guard"),
                "pre_interpretation": (enriched.get("research_brief") or {}).get("pre_interpretation"),
                "notice": "期货研究V2.5平台核验快照；连续序列非可交易月份合约，具体期现与跨期可配合 futures_basis / futures_spread / futures_inventory 交叉核对。",
            }
            return {
                "ok": True,
                "data": self._safe(compact),
                "refs": [],
                "source_kind": "platform_data",
            }
        if name == "dragon_tiger_summary":
            from .. import dragon_tiger
            from ..ashare_trade import _clean_code6

            scope = arguments["scope"]
            req_date = str(arguments.get("date") or "").strip()
            if scope == "futures":
                fut_lhb = await dragon_tiger.fetch_futures_lhb()
                return {
                    "ok": True,
                    "data": self._safe(
                        {
                            "scope": "futures",
                            "trade_date": fut_lhb.get("trade_date"),
                            "summary": fut_lhb.get("summary"),
                            "items": (fut_lhb.get("items") or [])[:20],
                            "entry_path": "/prism?mode=lhb",
                        }
                    ),
                    "refs": [],
                    "source_kind": "platform_data",
                }
            if scope == "stock_seats":
                code6 = _clean_code6(str(arguments.get("ticker") or ""))
                eff_date = req_date
                if not eff_date:
                    board = await dragon_tiger.fetch_ashare_lhb("")
                    eff_date = str(board.get("trade_date") or "")
                seats = await dragon_tiger.fetch_ashare_stock_seats(code6, eff_date)
                return {
                    "ok": True,
                    "data": self._safe(seats),
                    "refs": [],
                    "source_kind": "platform_data",
                }
            board = await dragon_tiger.fetch_ashare_lhb(req_date)
            return {
                "ok": True,
                "data": self._safe(
                    {
                        "scope": "ashare",
                        "trade_date": board.get("trade_date"),
                        "summary": board.get("summary"),
                        "top_items": (board.get("items") or [])[:20],
                        "source": board.get("source"),
                        "entry_path": "/prism?mode=lhb",
                    }
                ),
                "refs": [],
                "source_kind": "platform_data",
            }
        if name == "trade_sizing_ticket":
            from .. import ashare_trade
            from ..billing_ops import has_user_feature

            owner = self.context["username"]
            if not has_user_feature(owner, "exec_ticket"):
                return {
                    "ok": True,
                    "data": {
                        "permission_required": True,
                        "feature": "exec_ticket",
                        "message": "当前账号尚未开通『以损定量算仓与条件单配方』子权限，可联系管理员在运维台『账号与权限管理』勾选开启。",
                    },
                    "refs": [],
                    "source_kind": "platform_data",
                }
            prefs = await self.lease.manager.run_blocking(
                "auxiliary", ashare_trade.get_trade_risk_prefs, owner, parent=self.lease
            )
            quote = await ashare_trade._resolve_live_quote(arguments["ticker"])
            ticket = ashare_trade.build_sizing_ticket(
                ticker=quote["ticker"],
                name=quote["name"],
                live_price=quote["price"],
                prev_close=quote["prev_close"],
                entry_price=arguments.get("entry_price"),
                stop_price=arguments.get("stop_price"),
                target_price=arguments.get("target_price"),
                account_capital=prefs["account_capital"],
                max_pos_pct=prefs["max_pos_pct"],
                max_risk_pct=prefs["max_risk_pct"],
                broker=arguments.get("broker") or prefs["preferred_broker"],
                entry_mode=arguments.get("entry_mode", "breakout"),
            )
            ticket["compliance_notice"] = (
                "本参数卡仅为风控算仓与条件单填写辅助，不连接券商且不自动下实盘单；"
                "请本人在正版同花顺/东方财富 App 内核对参数后自主设单，或前往『实盘与模拟 (/prism?mode=trade)』一键复制/推送手机。"
            )
            return {
                "ok": True,
                "data": self._safe(ticket),
                "refs": [],
                "source_kind": "platform_data",
            }
        if name == "shadow_portfolio_read":
            from .. import ashare_trade, private_agent
            from ..billing_ops import has_user_feature
            from ..database import get_db

            owner = self.context["username"]
            if not has_user_feature(owner, "shadow_paper"):
                return {
                    "ok": True,
                    "data": {
                        "permission_required": True,
                        "feature": "shadow_paper",
                        "message": "当前账号尚未开通『A股 T+1 影子模拟盘』子权限，可联系管理员在运维台开启。",
                    },
                    "refs": [],
                    "source_kind": "platform_data",
                }

            def _read_both():
                ashare_trade.init_ashare_trade_db()
                shd = ashare_trade.get_shadow_portfolio_state_sync(owner)
                shd_compact = {k: v for k, v in shd.items() if k != "equity_curve"}
                shd_compact["positions"] = (shd.get("positions") or [])[:20]
                shd_compact["orders"] = (shd.get("orders") or [])[:10]
                with get_db() as db:
                    pos_state = private_agent.get_position_state_in_tx(db, owner)
                return {
                    "shadow_paper": shd_compact,
                    "imported_real_holdings": pos_state
                    if pos_state.get("configured")
                    else {"configured": False},
                    "entry_path": "/prism?mode=trade",
                }

            payload = await self.lease.manager.run_blocking("auxiliary", _read_both, parent=self.lease)
            return {
                "ok": True,
                "data": self._safe(payload),
                "refs": [],
                "source_kind": "platform_data",
            }
        if name == "shadow_paper_order":
            from .. import ashare_trade
            from ..billing_ops import has_user_feature

            owner = self.context["username"]
            if not has_user_feature(owner, "shadow_paper"):
                return {
                    "ok": True,
                    "data": {
                        "permission_required": True,
                        "feature": "shadow_paper",
                        "message": "当前账号尚未开通『A股 T+1 影子模拟盘』子权限，无法执行模拟记账。",
                    },
                    "refs": [],
                    "source_kind": "platform_data",
                }
            quote = await ashare_trade._resolve_live_quote(arguments["ticker"])
            exec_px = arguments.get("price") if arguments.get("price") is not None else quote["price"]
            if not exec_px or exec_px <= 0:
                raise NativeToolError("data_insufficient")

            def _exec_and_read():
                ashare_trade.init_ashare_trade_db()
                rec = ashare_trade.execute_shadow_order_sync(
                    owner,
                    ticker=quote["ticker"],
                    name=quote["name"],
                    side=arguments["side"],
                    quantity=int(arguments["quantity"]),
                    exec_price=float(exec_px),
                    stop_price=arguments.get("stop_price"),
                    target_price=arguments.get("target_price"),
                    strategy_tag=str(arguments.get("strategy_tag") or "Agent模拟记账"),
                    note=str(arguments.get("note") or ""),
                )
                st = ashare_trade.get_shadow_portfolio_state_sync(owner)
                return {
                    "receipt": rec,
                    "name": quote["name"],
                    "t1_notice": (
                        f"已按实时盘口记入 T+1 影子模拟盘：今日新买入 {rec['quantity']} 股处于 T+1 冻结状态，下一交易日解冻可卖。"
                        if arguments["side"] == "buy"
                        else f"已完成模拟卖出 {rec['quantity']} 股（已扣除印花税 ¥{rec['fees']['stamp_duty']:.2f} 与佣金 ¥{rec['fees']['commission']:.2f}）。"
                    ),
                    "account_summary": {
                        "cash": st["cash"],
                        "total_equity": st["total_equity"],
                        "nav": st["nav"],
                        "total_return_pct": st["total_return_pct"],
                        "position_ratio_pct": st["position_ratio_pct"],
                    },
                    "entry_path": "/prism?mode=trade",
                }

            order_res = await self.lease.manager.run_blocking("auxiliary", _exec_and_read, parent=self.lease)
            return {
                "ok": True,
                "data": self._safe(order_res),
                "refs": [],
                "source_kind": "platform_data",
            }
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
            result = self._final(result)
            self._cache[call_id] = (fingerprint, copy.deepcopy(result))
            return result
