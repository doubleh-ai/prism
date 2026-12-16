"""Declarative action schemas and account-scoped workbench execution."""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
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
    ScanOwnership,
    ScanRequest,
    TickerCode,
)
from .watchlist import add_watchlist_items, get_watchlist
from .work_lifecycle import LifecycleError, get_manager

UI_INTENT_PROTOCOL = "prism.ui_intent.v1"
IntentEmitter = Callable[[dict[str, Any]], None]
Period = Literal["1d", "1w", "1m"]
ChangeKind = Literal["write", "task", "navigate"]
IndicatorId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
View = Literal["market", "futures", "lhb", "radar", "intel", "screener", "indicators", "reports"]
ViewToken = Annotated[str, Field(max_length=40, pattern=r"^[A-Za-z0-9_.-]*$")]
_SUMMARY_LIMIT = 160
_PERIOD_LABELS = {"1d": "日线", "1w": "周线", "1m": "月线"}
_BOARD_LABELS = {"main": "主板", "gem": "创业板", "star": "科创板", "bse": "北交所"}
_MARKET_LABELS = {"SH": "沪市", "SZ": "深市", "BJ": "北交所"}
_VIEW_LABELS = {
    "market": "行情工作区",
    "futures": "期货工作区",
    "lhb": "盘后龙虎榜",
    "radar": "市场雷达",
    "intel": "圈内情报",
    "screener": "全市场选股",
    "indicators": "指标实验室",
    "reports": "研究与复盘",
}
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

    @model_validator(mode="before")
    @classmethod
    def _apply_defaults_to_null_fields(cls, data):
        if not isinstance(data, dict):
            return data
        return {
            key: value
            for key, value in data.items()
            if not (
                value is None
                and (field := cls.model_fields.get(key)) is not None
                and not field.is_required()
                and field.default_factory is None
                and field.default is not None
            )
        }


def _clean_ticker_token(val):
    if isinstance(val, str):
        match = re.fullmatch(
            r"^\s*(?:(?:SH|SZ|BJ)[._-]?)?(\d{6})(?:\s*[\(（][^\)）]*[\)）])?\s*$",
            val,
            flags=re.IGNORECASE,
        )
        if match:
            return match[1]
    return val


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
    boards: list[Literal["main", "gem", "star", "bse"]] | None = Field(default=None, max_length=4)
    markets: list[Literal["SH", "SZ", "BJ"]] | None = Field(default=None, max_length=3)
    exclude_st: bool = True
    ownership_filter: ScanOwnership = "any"
    min_dividend_yield: float | None = Field(default=None, ge=0, le=30)
    min_turnover: float = Field(default=0, ge=0, le=100000000000)
    wait_seconds: float = Field(default=8.0, ge=0, le=15)

    @model_validator(mode="before")
    @classmethod
    def _normalize_arguments(cls, data):
        if not isinstance(data, dict):
            return data
        data = data.copy()
        if "indicator_id" in data and "indicator_ids" not in data:
            value = data.pop("indicator_id")
            if isinstance(value, str):
                data["indicator_ids"] = [value]
        if isinstance(data.get("tickers"), list):
            data["tickers"] = [_clean_ticker_token(value) for value in data["tickers"]]
        window = data.get("trigger_window")
        if type(window) is float and math.isfinite(window) and window.is_integer():
            data["trigger_window"] = int(window)
        elif isinstance(window, str) and re.fullmatch(r"[+-]?\d+", window.strip()):
            # Keep oversized digit strings for strict field validation.
            with suppress(ValueError):
                data["trigger_window"] = int(window)
        for field in ("min_turnover", "min_dividend_yield", "wait_seconds"):
            value = data.get(field)
            if type(value) is int:
                # Let the field validator report numbers outside its range.
                with suppress(OverflowError):
                    data[field] = float(value)
            elif isinstance(value, str) and re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", value.strip()):
                number = float(value)
                if math.isfinite(number):
                    data[field] = number
        exclude_st = data.get("exclude_st")
        if isinstance(exclude_st, str):
            value = exclude_st.strip().lower()
            if value in {"true", "false"}:
                data["exclude_st"] = value == "true"
        return data

    @model_validator(mode="after")
    def _custom_pool_required(self):
        if self.universe == "custom" and not self.tickers:
            raise ValueError("自定义股票池需要至少一个六位证券代码")
        return self


class FocusTickerParams(_Params):
    ticker: TickerCode
    period: Period = "1d"
    indicator_id: IndicatorId | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_ticker(cls, data):
        if isinstance(data, dict) and "ticker" in data:
            return {**data, "ticker": _clean_ticker_token(data["ticker"])}
        return data


class AddWatchlistParams(_Params):
    tickers: list[TickerCode] = Field(min_length=1, max_length=20)

    @model_validator(mode="before")
    @classmethod
    def _normalize_tickers(cls, data):
        if not isinstance(data, dict):
            return data
        data = data.copy()
        if "ticker" in data and "tickers" not in data:
            value = data.pop("ticker")
            if isinstance(value, str):
                data["tickers"] = [value]
        if isinstance(data.get("tickers"), list):
            data["tickers"] = [_clean_ticker_token(value) for value in data["tickers"]]
        return data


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
    change_kind: ChangeKind | None = None,
    summary: str | None = None,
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
    if change_kind is not None:
        envelope["change_kind"] = change_kind
    if summary is not None:
        envelope["summary"] = _shorten(summary, _SUMMARY_LIMIT)
    if emit_intent is not None:
        emit_intent(envelope)
    return envelope


def _shorten(value: str, limit: int) -> str:
    return value if len(value) <= limit else f"{value[: limit - 1]}…"


def _scope_description(
    universe: str, boards: list[str], markets: list[str], candidate_label: str = ""
) -> str:
    if universe == "watchlist":
        return "自选股池"
    if universe == "custom":
        return candidate_label or "候选股池"
    if boards == ["main"] and {"SH", "SZ"}.issubset(markets):
        return "沪深主板"
    if boards == list(SCAN_BOARDS) and markets == list(SCAN_MARKETS):
        return "全市场 A 股"
    board_label = "/".join(_BOARD_LABELS[board] for board in boards)
    if markets == list(SCAN_MARKETS) or (markets == ["SH", "SZ"] and "bse" not in boards):
        return board_label
    return f"{board_label}（{'/'.join(_MARKET_LABELS[market] for market in markets)}）"


async def _create_indicator(context, params: CreateIndicatorParams, *, emit_intent=None) -> dict:
    username = context["username"]
    require_user_feature(username, "indicator_lab")
    draft = await get_manager().run_blocking(
        "auxiliary", translator.translate, params.input_text, owner=username
    )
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
    scope_desc = _scope_description(
        enriched["plan"]["universe"],
        _scan_plan_scope([enriched], "boards", SCAN_BOARDS),
        _scan_plan_scope([enriched], "markets", SCAN_MARKETS),
    )
    kind_cn = "信号选股" if kind == "signal" else "图表画线"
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
            {"indicator_id": indicator_id, "indicator_name": name},
            focus_id=indicator_id,
            change_kind="write",
            summary=f"写入指标库：{name} · 类型：{kind_cn} · 适用范围：{scope_desc}",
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
        boards=params.boards
        if params.boards is not None
        else _scan_plan_scope(selected, "boards", SCAN_BOARDS),
        markets=params.markets
        if params.markets is not None
        else _scan_plan_scope(selected, "markets", SCAN_MARKETS),
        exclude_st=params.exclude_st,
        ownership_filter=params.ownership_filter,
        min_dividend_yield=params.min_dividend_yield,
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
    scope_desc = _scope_description(scope, request.boards, request.markets, candidate_label)
    criteria = (
        f" · {_PERIOD_LABELS[params.period]} · 回溯 {params.trigger_window} 根 K 线 · 范围：{scope_desc}"
    )
    names = " + ".join(item["name"] for item in selected[:2])
    more = " 等" if len(selected) > 2 else ""
    names = _shorten(names, _SUMMARY_LIMIT - len("扫描指标：") - len(criteria) - len(more))
    intent = _intent(
        "screener.scan",
        f"已启动{scope_label}扫描",
        "screener",
        {"job_id": job_id, "indicator_ids": indicator_ids, "candidate_label": candidate_label},
        focus_id=job_id,
        change_kind="task",
        summary=f"扫描指标：{names}{more}{criteria}",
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
    summary = f"定位个股：{params.ticker} · 周期：{_PERIOD_LABELS[params.period]}"
    if params.indicator_id:
        (indicator,) = indicators.load_owned_indicators(context["username"], [params.indicator_id])
        if uses_quant_pro_dsl(indicator["dsl"]):
            indicators._require_quant_formula_access(context["username"])
        summary += f" · 叠加指标：{indicator['name']}"
    values = params.model_dump()
    return {
        **values,
        "ui_intent": _intent(
            "market.focus_ticker",
            f"已定位 {params.ticker} K 线" + ("并应用指标" if params.indicator_id else ""),
            "market",
            values,
            focus_id=params.ticker,
            change_kind="navigate",
            summary=summary,
            emit_intent=emit_intent,
        ),
    }


def _watchlist_summary(added: list[dict[str, str]]) -> str:
    if not added:
        return "标的已在自选池中，未重复写入"
    shown = added[:4]
    prefix = f"新增 {len(added)} 只自选："
    more = " 等" if len(added) > len(shown) else ""
    entries = "、".join(f"{item['name']}({item['ticker']})" for item in shown)
    if len(prefix) + len(entries) + len(more) > _SUMMARY_LIMIT:
        # Keep each six-digit code visible even when long names need shortening.
        name_limit = (_SUMMARY_LIMIT - len(prefix) - len(more) + 1) // len(shown) - 9
        entries = "、".join(f"{_shorten(item['name'], name_limit)}({item['ticker']})" for item in shown)
    return f"{prefix}{entries}{more}"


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
            change_kind="write",
            summary=_watchlist_summary(added),
            emit_intent=emit_intent,
        ),
    }


async def _navigate(context, params: NavigateParams, *, emit_intent=None) -> dict:
    if feature := _VIEW_FEATURES.get(params.view):
        require_user_feature(context["username"], feature)
    view_cn = _VIEW_LABELS[params.view]
    summary = f"切换工作区：{view_cn}"
    if params.tab:
        summary += f" · 子面板：{params.tab}"
    if params.symbol:
        summary += f" · 标的：{params.symbol}"
    return {
        "ui_intent": _intent(
            "workspace.navigate",
            f"已打开{view_cn}",
            params.view,
            {"tab": params.tab, "symbol": params.symbol},
            change_kind="navigate",
            summary=summary,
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
