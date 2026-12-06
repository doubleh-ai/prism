"""Declarative action schemas and account-scoped workbench execution."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .auth import require_active_account
from .billing_ops import require_user_feature
from .database import get_db
from .indicators import router as indicators
from .indicators import scanner, translator
from .indicators.dsl import uses_quant_pro_dsl, validate
from .indicators.metadata import enrich_indicator
from .indicators.models import (
    SCAN_BOARDS,
    SCAN_MARKETS,
    CandidateLabel,
    CandidateTickers,
    IndicatorCreate,
    ScanRequest,
    TickerCode,
)
from .watchlist import add_watchlist_items, get_watchlist
from .work_lifecycle import LifecycleError, get_manager

UI_INTENT_PROTOCOL = "prism.ui_intent.v1"
IntentEmitter = Callable[[dict[str, Any]], None]
Period = Literal["1d", "1w", "1m"]
IndicatorId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
View = Literal["market", "futures", "lhb", "radar", "intel", "screener", "indicators", "reports"]
ViewToken = Annotated[str, Field(max_length=40, pattern=r"^[A-Za-z0-9_.-]*$")]
_VIEW_FEATURES = {"screener": "quant_screener", "indicators": "indicator_lab"}


@dataclass(frozen=True)
class WorkbenchActionSpec:
    action_id: str
    topic: str
    label: str
    summary: str
    schema: type[BaseModel]
    example_params: dict[str, Any]
    handler: Callable[..., Awaitable[dict[str, Any]]]

    def describe(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "label": self.label,
            "summary": self.summary,
            "params_schema": self.schema.model_json_schema(),
            "example_params": self.example_params.copy(),
        }


class WorkbenchActionError(Exception):
    def __init__(self, code: str, message: str, details: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or []


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class CreateIndicatorParams(_Params):
    input_text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=4000)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)] | None = None
    universe: Literal["market", "watchlist"] = "market"


class ScanParams(_Params):
    indicator_ids: list[IndicatorId] = Field(min_length=1, max_length=5)
    universe: Literal["market", "watchlist", "custom"] = "market"
    tickers: CandidateTickers | None = None
    candidate_label: CandidateLabel = ""
    period: Period = "1d"
    trigger_window: int = Field(default=3, ge=1, le=30)
    exclude_st: bool = True
    min_turnover: float = Field(default=0, ge=0, le=100000000000)
    wait_seconds: float = Field(default=8.0, ge=0, le=15)

    @model_validator(mode="after")
    def _custom_pool_required(self):
        if self.universe == "custom" and not self.tickers:
            raise ValueError("自定义股票池需要至少一个六位证券代码")
        return self


class FocusTickerParams(_Params):
    ticker: TickerCode
    period: Period = "1d"
    indicator_id: IndicatorId | None = None


class AddWatchlistParams(_Params):
    tickers: list[TickerCode] = Field(min_length=1, max_length=20)


class NavigateParams(_Params):
    view: View
    tab: ViewToken = ""
    symbol: ViewToken = ""


def _intent(
    action_id: str,
    label: str,
    view: View,
    params: dict[str, Any],
    *,
    focus_id: str | None = None,
    emit_intent: IntentEmitter | None = None,
) -> dict[str, Any]:
    envelope = {
        "protocol": UI_INTENT_PROTOCOL,
        "action_id": action_id,
        "label": label,
        "view": view,
        "params": params,
    }
    if focus_id is not None:
        envelope["focus_id"] = focus_id
    if emit_intent is not None:
        emit_intent(envelope)
    return envelope


async def _create_indicator(context, params: CreateIndicatorParams, *, emit_intent=None) -> dict:
    username = context["username"]
    require_user_feature(username, "indicator_lab")
    draft = await get_manager().run_blocking("auxiliary", translator.translate, params.input_text)
    if draft is None:
        raise WorkbenchActionError("invalid_arguments", "公式无法编译，请核对表达式或明确描述信号条件")
    require_user_feature(username, "indicator_lab")
    description = str(draft.get("description") or "")[:300]
    enriched = enrich_indicator(
        {
            **draft,
            "name": params.name or str(draft.get("name") or params.input_text)[:64],
            "description": description,
            "plan": {**draft.get("plan", {}), "universe": params.universe},
        }
    )
    name = enriched["name"]
    kind = enriched["kind"]
    description = enriched["description"]
    saved = indicators.create_owned_indicator(
        username,
        IndicatorCreate(
            name=name,
            kind=kind,
            description=description,
            dsl=enriched["dsl"],
            params=enriched["params"],
            plan=enriched["plan"],
            visual=enriched.get("visual", {}),
            source="agent",
        ),
    )
    indicator_id = saved["id"]
    return {
        "indicator_id": indicator_id,
        "name": name,
        "kind": kind,
        "description": description,
        "params": enriched["params"],
        "dsl_summary": description or enriched["params"]["ui"]["logic_template"],
        "ui_intent": _intent(
            "indicator.create",
            f"已创建指标「{name}」",
            "indicators",
            {"indicator_id": indicator_id},
            focus_id=indicator_id,
            emit_intent=emit_intent,
        ),
    }


def _scan_plan_scope(selected: list[dict], field: str, defaults: tuple[str, ...]) -> list[str]:
    valid = set(defaults)
    combined = valid.copy()
    for indicator in selected:
        values = indicator["plan"].get(field)
        if isinstance(values, list):
            specified = {value for value in values if isinstance(value, str)} & valid
            if specified:
                combined &= specified
    return [value for value in defaults if value in combined] or list(defaults)


async def _scan(context, params: ScanParams, *, emit_intent=None) -> dict:
    username = context["username"]
    require_user_feature(username, "quant_screener")
    indicator_ids = list(dict.fromkeys(params.indicator_ids))
    selected = indicators.load_owned_indicators(username, indicator_ids)
    for indicator in selected:
        if not validate(indicator["dsl"], indicators._param_values(indicator.get("params"))):
            raise WorkbenchActionError("invalid_arguments", "指标公式或参数无效")

    active = scanner.active_job(username)
    if active:
        raise WorkbenchActionError("conflict", f"已有选股任务 {active['id']} 正在运行，可用 scan_status 查询")

    scope = "custom" if params.tickers else params.universe
    pool = scanner.watchlist_pool(username) if scope == "watchlist" else {"tickers": params.tickers}
    if scope == "watchlist" and not pool["tickers"]:
        raise WorkbenchActionError("invalid_arguments", "自选列表中没有可扫描的六位证券代码")
    candidate_label = params.candidate_label.strip()
    lookbacks = [item["plan"].get("lookback") for item in selected]
    request = ScanRequest(
        scope=scope,
        **pool,
        candidate_label=candidate_label,
        period=params.period,
        lookback=max(120, *(n if type(n) is int and 30 <= n <= 500 else 120 for n in lookbacks)),
        trigger_window=params.trigger_window,
        boards=_scan_plan_scope(selected, "boards", SCAN_BOARDS),
        markets=_scan_plan_scope(selected, "markets", SCAN_MARKETS),
        exclude_st=params.exclude_st,
        min_turnover=params.min_turnover,
        sort="recent_signal" if any(item["kind"] == "signal" for item in selected) else "latest_value",
    )
    config = {**request.model_dump(), "indicator_ids": indicator_ids}
    job = scanner.start_scan(username, selected, config, indicators._build_df)
    job_id = job["id"]
    scope_label = {
        "market": "全市场",
        "watchlist": "自选股",
        "custom": candidate_label or "候选股池",
    }[scope]
    intent = _intent(
        "screener.scan",
        f"已启动{scope_label}扫描",
        "screener",
        {"job_id": job_id, "indicator_ids": indicator_ids, "candidate_label": candidate_label},
        focus_id=job_id,
        emit_intent=emit_intent,
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + params.wait_seconds
    active_statuses = {"queued", "running", "cancelling"}
    while job["status"] in active_statuses and (remaining := deadline - loop.time()) > 0:
        await asyncio.sleep(min(0.25, remaining))
        job = scanner.get_job(job_id, username) or job
    result = {
        "job_id": job_id,
        "scanned": job["processed"],
        "total": job["total"],
        "ui_intent": intent,
    }
    if job["status"] in active_statuses:
        return {
            **result,
            "status": "running",
            "matched_so_far": job["matched"],
            "results_preview": job["matches"][:30],
            "note": f"{scope_label}后台扫描仍在推进，选股器可实时刷新进度，也可稍后用 scan_status 查看完整结果",
        }
    return {
        **result,
        "status": job["status"],
        "matched_count": job["matched"],
        "results": job["matches"][:30],
        **({"note": job["error"]} if job.get("error") else {}),
    }


async def _focus_ticker(context, params: FocusTickerParams, *, emit_intent=None) -> dict:
    if params.indicator_id:
        (indicator,) = indicators.load_owned_indicators(context["username"], [params.indicator_id])
        if uses_quant_pro_dsl(indicator["dsl"]):
            indicators._require_quant_formula_access(context["username"])
    values = params.model_dump()
    return {
        **values,
        "ui_intent": _intent(
            "market.focus_ticker",
            f"已定位 {params.ticker} K 线" + ("并应用指标" if params.indicator_id else ""),
            "market",
            values,
            focus_id=params.ticker,
            emit_intent=emit_intent,
        ),
    }


async def _add_watchlist(context, params: AddWatchlistParams, *, emit_intent=None) -> dict:
    from .market.provider import ProviderError
    from .market.router import get_chain

    username = context["username"]
    existing = {item["ticker"] for item in get_watchlist(username)}
    tickers = [ticker for ticker in dict.fromkeys(params.tickers) if ticker not in existing]
    names = scanner.reference_names(tickers)

    async def resolve(ticker):
        name = names.get(ticker)
        if not name or name == ticker:
            try:
                quote, _ = await asyncio.wait_for(get_chain().get_quote(ticker), timeout=4)
                name = quote.name
            except (ProviderError, TimeoutError):
                pass
        return {"ticker": ticker, "name": (name or ticker)[:80]}

    items = await asyncio.gather(*(resolve(ticker) for ticker in tickers))
    added = add_watchlist_items(username, items)
    return {
        "added": added,
        "ui_intent": _intent(
            "watchlist.add",
            f"已将 {len(added)} 只证券加入自选" if added else "这些证券已在自选列表中",
            "market",
            {"reload_watchlist": True, "added_tickers": [item["ticker"] for item in added]},
            emit_intent=emit_intent,
        ),
    }


async def _navigate(context, params: NavigateParams, *, emit_intent=None) -> dict:
    if feature := _VIEW_FEATURES.get(params.view):
        require_user_feature(context["username"], feature)
    return {
        "ui_intent": _intent(
            "workspace.navigate",
            "已打开"
            + {
                "market": "行情工作区",
                "futures": "期货工作区",
                "lhb": "盘后龙虎榜",
                "radar": "市场雷达",
                "intel": "圈内情报",
                "screener": "全市场选股",
                "indicators": "指标实验室",
                "reports": "研究与复盘",
            }[params.view],
            params.view,
            {"tab": params.tab, "symbol": params.symbol},
            emit_intent=emit_intent,
        )
    }


WORKBENCH_ACTIONS: dict[str, WorkbenchActionSpec] = {
    spec.action_id: spec
    for spec in (
        WorkbenchActionSpec(
            "indicator.create",
            "screener_indicators",
            "创建并打开指标",
            "用户明确要求创建指标时，将自然语言或通达信、同花顺公式编译并保存到自己的指标实验室。",
            CreateIndicatorParams,
            {"input_text": "放量突破20日线", "name": "放量突破20日线"},
            _create_indicator,
        ),
        WorkbenchActionSpec(
            "screener.scan",
            "screener_indicators",
            "运行后台选股",
            "使用实际的账号指标 ID 扫描全市场、自选或给出的候选代码。多个信号在同一根 K 线上同时成立才命中。",
            ScanParams,
            {
                "indicator_ids": ["0123456789abcdef"],
                "universe": "custom",
                "tickers": ["002747", "300024"],
                "candidate_label": "机器人候选股",
            },
            _scan,
        ),
        WorkbenchActionSpec(
            "market.focus_ticker",
            "market_kline",
            "查看证券 K 线",
            "定位 A 股或 ETF，切换 K 线周期，按需应用本账号指标。",
            FocusTickerParams,
            {"ticker": "600519", "period": "1d"},
            _focus_ticker,
        ),
        WorkbenchActionSpec(
            "watchlist.add",
            "market_kline",
            "加入自选股",
            "按用户请求将一个或多个六位证券代码加入当前账号的自选列表。",
            AddWatchlistParams,
            {"tickers": ["600519", "510300"]},
            _add_watchlist,
        ),
        WorkbenchActionSpec(
            "workspace.navigate",
            "overview",
            "打开工作区",
            "按用户请求打开行情、期货、龙虎榜、雷达、圈内情报、选股、指标或研究归档。",
            NavigateParams,
            {"view": "lhb"},
            _navigate,
        ),
    )
}

_HTTP_ERRORS = {
    400: "invalid_arguments",
    401: "unavailable_context",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
}


async def execute_workbench_action(
    context: dict,
    action_id: str,
    params: dict,
    *,
    emit_intent: IntentEmitter | None = None,
) -> dict:
    """Validate one registry entry and forward each action's single intent."""
    if not context.get("username"):
        raise WorkbenchActionError("unavailable_context", "当前账号上下文不可用")
    spec = WORKBENCH_ACTIONS.get(action_id)
    if spec is None:
        raise WorkbenchActionError("unknown_action", "工作台动作不存在，请用 platform_guide 查询动作手册")
    try:
        validated = spec.schema.model_validate(params, strict=True, extra="forbid")
    except ValidationError as exc:
        raise WorkbenchActionError(
            "invalid_arguments",
            "动作参数不符合动作手册",
            exc.errors(include_url=False, include_context=False, include_input=False),
        ) from None
    sent = False

    def emit(intent):
        nonlocal sent
        if (
            not sent
            and emit_intent is not None
            and intent.get("protocol") == UI_INTENT_PROTOCOL
            and intent.get("action_id") == action_id
        ):
            sent = True
            emit_intent(intent)

    try:
        with get_db() as db:
            require_active_account(db, context["username"])
        result = await spec.handler(context, validated, emit_intent=emit)
    except HTTPException as exc:
        raise WorkbenchActionError(
            _HTTP_ERRORS.get(exc.status_code, "unavailable"),
            exc.detail if isinstance(exc.detail, str) else "工作台操作暂不可用",
        ) from None
    except LifecycleError:
        raise WorkbenchActionError("unavailable_context", "工作台暂时无法启动后台任务") from None
    if intent := result.get("ui_intent"):
        emit(intent)
    return result
