"""Admin/Ops-only model rate card, durable token spend ledger, live provider balance & model discovery."""

from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import config, model_network
from .agent.provider import configuration_status
from .auth import require_account_context, require_admin, require_auth, verify_csrf
from .database import get_db
from .model_routes import init_model_routes_db

router = APIRouter(prefix="/api/admin/billing-ops", tags=["admin"])
user_router = APIRouter(prefix="/api/user", tags=["user"])
SHANGHAI = ZoneInfo("Asia/Shanghai")
USD_TO_CNY = 7.24

_SAFE_API_KEY_RE = re.compile(r"^[A-Za-z0-9_.:+/=-]{12,256}$")
_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\xa0]")
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]{2,80}$")

PROVIDER_SLOTS_META: tuple[dict[str, Any], ...] = (
    {
        "slot": "deepseek",
        "label": "DeepSeek 官方平台",
        "endpoint": "https://api.deepseek.com/anthropic",
        "config_attr": "DEEPSEEK_API_KEY",
        "env_var": "DEEPSEEK_API_KEY",
        "placeholder": "粘贴 sk-... (platform.deepseek.com)",
        "models": ("deepseek-v4", "deepseek-v4-flash", "deepseek-flash"),
        "hint": "支持实时余额探测 · 北京时间闲时享 5 折优惠",
    },
    {
        "slot": "minimax_cn",
        "label": "MiniMax 国内直连 (minimaxi.com)",
        "endpoint": "https://api.minimax.cn/anthropic/v1/",
        "config_attr": "MINIMAX_CN_API_KEY",
        "env_var": "MINIMAX_CN_API_KEY",
        "placeholder": "粘贴国内开放平台 API Key (eyJ... / sk-...)",
        "models": ("minimax-cn-m3", "minimax-cn-m3.1-flash"),
        "hint": "国内低延迟直连端点 · 推荐用于日常敏捷随行与深度研究",
    },
    {
        "slot": "minimax",
        "label": "MiniMax 国际站 (minimax.io)",
        "endpoint": "https://api.minimax.io/anthropic/v1/",
        "config_attr": "MINIMAX_API_KEY",
        "env_var": "MINIMAX_API_KEY",
        "placeholder": "粘贴国际站 API Key",
        "models": ("minimax-m3", "minimax-m3.1-flash", "minimax-m2.7", "minimax-m2.7-fast"),
        "hint": "与国内站密钥物理隔离，按账号区域选择填写其一即可",
    },
    {
        "slot": "kimi",
        "label": "Moonshot Kimi 官方 (moonshot.cn)",
        "endpoint": "https://api.moonshot.cn/anthropic",
        "config_attr": "KIMI_API_KEY",
        "env_var": "KIMI_API_KEY",
        "placeholder": "粘贴 sk-... (platform.moonshot.cn)",
        "models": ("kimi-k2.5", "kimi-k3"),
        "hint": "官方 Anthropic 协议端点 · 支持实时人民币余额探测与超长上下文",
    },
    {
        "slot": "glm",
        "label": "智谱 BigModel GLM (open.bigmodel.cn)",
        "endpoint": "https://open.bigmodel.cn/api/anthropic",
        "config_attr": "GLM_API_KEY",
        "env_var": "GLM_API_KEY",
        "placeholder": "粘贴智谱 API Key (open.bigmodel.cn)",
        "models": ("glm-5", "glm-4.7"),
        "hint": "官方 Anthropic 协议端点 · 兼容 GLM Coding Plan 包月套餐与按量余额",
    },
    {
        "slot": "gemini",
        "label": "Google Gemini 官方 (AI Studio / Ultra 赠金)",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta",
        "config_attr": "GEMINI_API_KEY",
        "env_var": "GEMINI_API_KEY",
        "placeholder": "粘贴 AQ... 或 AIza... (aistudio.google.com)",
        "models": ("gemini-3.8-flash", "gemini-3.5-pro", "gemini-3.5-flash-lite"),
        "hint": "支持 Google AI Ultra 每月 $40 赠金与免费层 Key · 直连主路由与随行 Agent",
    },
    {
        "slot": "claude",
        "label": "Anthropic Claude 官方 (anthropic.com)",
        "endpoint": "https://api.anthropic.com/v1",
        "config_attr": "ANTHROPIC_API_KEY",
        "env_var": "ANTHROPIC_API_KEY",
        "placeholder": "粘贴 sk-ant-... (console.anthropic.com)",
        "models": ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"),
        "hint": "原生 Anthropic Messages 流式与工具调用协议 · 1M 上下文旗舰推理",
    },
    {
        "slot": "openai",
        "label": "OpenAI 官方平台 (api.openai.com)",
        "endpoint": "https://api.openai.com/v1",
        "config_attr": "OPENAI_API_KEY",
        "env_var": "OPENAI_API_KEY",
        "placeholder": "粘贴 sk-proj-... (platform.openai.com)",
        "models": ("openai",),
        "needs_model_name": True,
        "default_model_name": "gpt-4.1",
        "hint": "支持按量 API Key 及 ChatGPT Pro 附赠月度 API 额度；ChatGPT Plus 网页订阅不开放服务端 API",
    },
)


class ProviderCredentialUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str | None = Field(default=None, max_length=1024)
    model_override: str | None = Field(default=None, max_length=80)
    clear: bool = False


class UserModelPreferenceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preferred_model: str = Field(default="", max_length=80)


USER_FEATURE_DEFS: tuple[dict[str, str], ...] = (
    {
        "key": "quant_screener",
        "group": "量化选股与指标",
        "label": "全市场量价口诀选股",
        "short": "量价选股",
        "desc": "解锁全市场选股舱、口诀快选宫格、个股换手×量比四象限诊断卡及后台扫描接口",
    },
    {
        "key": "indicator_lab",
        "group": "量化选股与指标",
        "label": "指标实验室与公式构建",
        "short": "指标实验室",
        "desc": "解锁指标实验室自定义公式管理、参数精调及高阶量价口诀自然语言翻译",
    },
    {
        "key": "team_advisory",
        "group": "多席位投研顾问",
        "label": "多席位投研顾问团",
        "short": "顾问团会诊",
        "desc": "解锁多席位协同会诊、智能分级分诊及大宗/量化专席研判卡片",
    },
)
USER_FEATURE_KEYS: tuple[str, ...] = tuple(item["key"] for item in USER_FEATURE_DEFS)
VALID_TEAM_TIERS: tuple[str, ...] = ("auto", "standard", "vip", "owner")


class AdminUserQuotaUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unlimited_quota: bool = False
    daily_calls_limit: int | None = Field(default=None, ge=1, le=100000)
    monthly_budget_usd: float | None = Field(default=None, gt=0.0, le=100000.0)
    preferred_model: str | None = Field(default=None, max_length=64)
    feature_flags: dict[str, bool] | None = None
    team_tier: Literal["auto", "standard", "vip", "owner"] | None = None


class AdminBatchUserQuotaUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    usernames: list[str] = Field(min_length=1, max_length=200)
    quota_mode: Literal["keep", "set"] = "set"
    unlimited_quota: bool = False
    daily_calls_limit: int | None = Field(default=None, ge=1, le=100000)
    monthly_budget_usd: float | None = Field(default=None, gt=0.0, le=100000.0)
    preferred_model_mode: Literal["keep", "set"] = "keep"
    preferred_model: str = Field(default="", max_length=64)
    feature_modes: dict[str, Literal["keep", "enable", "disable"]] | None = None
    team_tier_mode: Literal["keep", "set"] = "keep"
    team_tier: Literal["auto", "standard", "vip", "owner"] = "auto"


def init_billing_ops_db() -> None:
    with get_db() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS ops_provider_credentials (
                slot TEXT PRIMARY KEY,
                api_key TEXT NOT NULL DEFAULT '',
                model_override TEXT NOT NULL DEFAULT '',
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_model_settings (
                username TEXT PRIMARY KEY,
                preferred_model TEXT NOT NULL DEFAULT '',
                unlimited_quota INTEGER NOT NULL DEFAULT 0,
                daily_calls_limit INTEGER,
                monthly_budget_usd REAL,
                feature_flags TEXT NOT NULL DEFAULT '{}',
                team_tier TEXT NOT NULL DEFAULT 'auto',
                updated_at REAL NOT NULL
            );
            """
        )
        cols = {str(r["name"]) for r in db.execute("PRAGMA table_info(user_model_settings)").fetchall()}
        if "feature_flags" not in cols:
            db.execute("ALTER TABLE user_model_settings ADD COLUMN feature_flags TEXT NOT NULL DEFAULT '{}'")
        if "team_tier" not in cols:
            db.execute("ALTER TABLE user_model_settings ADD COLUMN team_tier TEXT NOT NULL DEFAULT 'auto'")


def _parse_stored_feature_flags(raw: Any) -> dict[str, bool]:
    if isinstance(raw, dict):
        parsed = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {}
    else:
        parsed = {}
    if not isinstance(parsed, dict):
        return {}
    return {key: parsed[key] for key in USER_FEATURE_KEYS if isinstance(parsed.get(key), bool)}


def _normalize_feature_flags_input(flags: dict[str, bool]) -> dict[str, bool]:
    unknown = set(flags.keys()) - set(USER_FEATURE_KEYS)
    if unknown:
        raise ValueError("unknown_feature_flag")
    return {k: bool(flags[k]) for k in USER_FEATURE_KEYS if k in flags}


def _resolve_user_features(username: str | None, raw_flags: Any) -> dict[str, bool]:
    uname = str(username or "").strip()
    default_on = bool(uname and uname in config.ADMIN_USERS)
    stored = _parse_stored_feature_flags(raw_flags)
    return {k: stored.get(k, default_on) for k in USER_FEATURE_KEYS}


def get_user_features(username: str | None) -> dict[str, bool]:
    uname = str(username or "").strip()
    if not uname:
        return {k: False for k in USER_FEATURE_KEYS}
    init_billing_ops_db()
    with get_db() as db:
        row = db.execute("SELECT feature_flags FROM user_model_settings WHERE username=?", [uname]).fetchone()
    return _resolve_user_features(uname, row["feature_flags"] if row else None)


def has_user_feature(username: str | None, feature_key: str) -> bool:
    if feature_key not in USER_FEATURE_KEYS:
        return False
    return bool(get_user_features(username).get(feature_key, False))


def require_user_feature(username: str | None, feature_key: str, *, request: Request | None = None) -> None:
    if not has_user_feature(username, feature_key):
        if request is not None:
            request.state.feature_access_denied = True
        label = next((d["label"] for d in USER_FEATURE_DEFS if d["key"] == feature_key), feature_key)
        raise HTTPException(
            status_code=403,
            detail=f"「{label}」仅对授权账号开放，请联系管理员在运维台开通权限",
        )


def set_user_feature_flags(username: str, feature_flags: dict[str, bool]) -> dict[str, bool]:
    uname = str(username or "").strip()
    if not uname:
        raise ValueError("invalid_username")
    clean_patch = _normalize_feature_flags_input(feature_flags)
    init_billing_ops_db()
    now = time.time()
    with get_db() as db:
        row = db.execute("SELECT feature_flags FROM user_model_settings WHERE username=?", [uname]).fetchone()
        merged = _parse_stored_feature_flags(row["feature_flags"] if row else None)
        merged.update(clean_patch)
        raw_json = json.dumps(merged, separators=(",", ":"), sort_keys=True)
        db.execute(
            """
            INSERT INTO user_model_settings(username, preferred_model, unlimited_quota, daily_calls_limit, monthly_budget_usd, feature_flags, updated_at)
            VALUES (?, '', 0, NULL, NULL, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                feature_flags=excluded.feature_flags,
                updated_at=excluded.updated_at
            """,
            [uname, raw_json, now],
        )
    return get_user_features(uname)


def _mask_key(key: str) -> str:
    val = (key or "").strip()
    if not val:
        return ""
    if len(val) <= 8:
        return "****"
    return f"{val[:4]}****{val[-4:]}"


def _clean_provider_api_key(raw: str) -> str:
    cleaned = _INVISIBLE_CHARS_RE.sub("", str(raw or "")).strip()
    if not cleaned:
        raise ValueError("key_empty")
    if "..." in cleaned or "…" in cleaned or "***" in cleaned or "•" in cleaned:
        raise ValueError("key_masked")
    if "=" in cleaned and ("API_KEY" in cleaned.upper() or cleaned.lower().startswith("export ")):
        cleaned = cleaned.split("=", 1)[1].strip()
    cleaned = cleaned.strip("\"'` \t\r\n")
    if cleaned.lower().startswith("bearer "):
        cleaned = cleaned[7:].strip("\"'` ")
    if "\n" in cleaned or "\r" in cleaned:
        cleaned = re.sub(r"[\r\n\t ]+", "", cleaned)
    if not _SAFE_API_KEY_RE.fullmatch(cleaned):
        raise ValueError("key_invalid_format")
    return cleaned


def _env_key_for_slot(slot_meta: dict[str, Any]) -> str:
    env_name = str(slot_meta["env_var"])
    val = os.environ.get(env_name, "")
    if not val and slot_meta["slot"] == "deepseek":
        val = os.environ.get("LLM_API_KEY", "")
    return val.strip()


_DYNAMIC_GEMINI_MODEL_IDS: set[str] = set()
_STATIC_GEMINI_MODEL_IDS: frozenset[str] = frozenset(
    next((m["models"] for m in PROVIDER_SLOTS_META if m["slot"] == "gemini"), ())
)


def _load_radar_gemini_state() -> tuple[str, dict[str, dict[str, Any]]]:
    """Read shared platform Gemini key and discovered Google models from Event Radar tables if present."""
    radar_key = ""
    discovered: dict[str, dict[str, Any]] = {}
    with get_db() as db:
        try:
            row = db.execute(
                "SELECT api_key, model FROM user_radar_ai_config WHERE username='__system__'"
            ).fetchone()
            if row:
                if row["api_key"]:
                    radar_key = str(row["api_key"]).strip()
                sel_m = str(row["model"] or "").strip()
                if sel_m and sel_m.startswith("gemini-") and sel_m not in _STATIC_GEMINI_MODEL_IDS:
                    discovered[sel_m] = {
                        "id": sel_m,
                        "display_name": sel_m,
                        "estimate_only": True,
                        "context_window": "1M",
                        "input_usd_per_1m": 0.30,
                        "output_usd_per_1m": 2.50,
                    }
        except Exception:
            pass
        try:
            for r in db.execute(
                "SELECT model_id, display_name, input_limit, output_limit, input_usd_per_1m, output_usd_per_1m "
                "FROM radar_discovered_models ORDER BY model_id"
            ).fetchall():
                mid = str(r["model_id"] or "").strip()
                if mid:
                    in_lim = int(r["input_limit"] or 0)
                    ctx = (
                        f"{round(in_lim / 1_000_000)}M"
                        if in_lim >= 1_000_000
                        else (f"{round(in_lim / 1000)}K" if in_lim > 0 else "1M")
                    )
                    discovered[mid] = {
                        "id": mid,
                        "display_name": str(r["display_name"] or mid),
                        "context_window": ctx,
                        # Discovery assigns heuristic prices from a model-name
                        # pattern. Only explicitly registered tariffs can gate spend.
                        "estimate_only": True,
                        "input_usd_per_1m": float(r["input_usd_per_1m"] or 0.30),
                        "output_usd_per_1m": float(r["output_usd_per_1m"] or 2.50),
                    }
        except Exception:
            pass
    return radar_key, discovered


def sync_ops_provider_credentials() -> list[dict[str, Any]]:
    """Apply Ops-saved provider credentials strictly per-slot without cross-provider inheritance."""
    init_billing_ops_db()
    with get_db() as db:
        rows = {
            str(r["slot"]): {
                "api_key": str(r["api_key"] or ""),
                "model_override": str(r["model_override"] or ""),
                "updated_at": float(r["updated_at"] or 0.0),
                "from_radar": False,
            }
            for r in db.execute(
                "SELECT slot, api_key, model_override, updated_at FROM ops_provider_credentials"
            ).fetchall()
        }

    radar_gemini_key, discovered_gemini = _load_radar_gemini_state()
    if "gemini" not in rows and radar_gemini_key:
        rows["gemini"] = {
            "api_key": radar_gemini_key,
            "model_override": "",
            "updated_at": 0.0,
            "from_radar": True,
        }

    # Reconcile dynamically discovered Gemini models with current database state (hermetic across test DBs)
    for stale_id in list(_DYNAMIC_GEMINI_MODEL_IDS):
        if stale_id not in discovered_gemini:
            config.MODELS.pop(stale_id, None)
            MODEL_RATE_CARD.pop(stale_id, None)
            _DYNAMIC_GEMINI_MODEL_IDS.discard(stale_id)

    for mid, dmeta in discovered_gemini.items():
        if mid not in config.MODELS:
            config.MODELS[mid] = {
                "name": dmeta["display_name"],
                "protocol": "gemini_generate_content",
                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                "api_key": config.GEMINI_API_KEY,
                "model": mid,
                "_dynamic_loaded": True,
            }
            _DYNAMIC_GEMINI_MODEL_IDS.add(mid)
        if mid not in MODEL_RATE_CARD or mid in _DYNAMIC_GEMINI_MODEL_IDS:
            MODEL_RATE_CARD[mid] = {
                "vendor": "Google Gemini",
                "estimate_only": dmeta.get("estimate_only", False),
                "upstream_model": mid,
                "input_usd_per_1m": dmeta["input_usd_per_1m"],
                "output_usd_per_1m": dmeta["output_usd_per_1m"],
                "context_window": dmeta["context_window"],
                "note": "Google 官方动态加载模型 · 可用 Ultra 赠金抵扣",
            }

    # Only mutate config.MODELS for slots explicitly managed in ops_provider_credentials
    # so synthetic test fixtures (when ops_provider_credentials is empty) remain untouched.
    for meta in PROVIDER_SLOTS_META:
        slot = str(meta["slot"])
        if slot not in rows:
            continue
        rec = rows[slot]
        effective_key = rec["api_key"] or _env_key_for_slot(meta)
        setattr(config, str(meta["config_attr"]), effective_key)
        expected_ep = str(meta["endpoint"]).rstrip("/")
        slot_model_ids = (
            [*meta["models"], *(m for m in discovered_gemini if m not in meta["models"])]
            if slot == "gemini"
            else list(meta["models"])
        )
        for mid in slot_model_ids:
            m_entry = config.MODELS.get(mid)
            if not m_entry or str(m_entry.get("base_url", "")).rstrip("/") != expected_ep:
                continue
            m_entry["api_key"] = effective_key
            if slot == "openai":
                eff_model = (
                    rec["model_override"]
                    or os.environ.get("OPENAI_MODEL", "").strip()
                    or (str(meta.get("default_model_name") or "gpt-4.1") if effective_key else "")
                )
                m_entry["model"] = eff_model

    if rows:
        preferred = os.environ.get("PRISM_DEFAULT_MODEL", "minimax-m3")
        config.DEFAULT_MODEL = next(
            (
                k
                for k in [preferred, *config.MODELS]
                if k in config.MODELS and configuration_status(config.MODELS[k])["configured"]
            ),
            "minimax-m3",
        )

    out: list[dict[str, Any]] = []
    for meta in PROVIDER_SLOTS_META:
        slot = str(meta["slot"])
        rec = rows.get(slot)
        sample_mid = meta["models"][0]
        live_entry = config.MODELS.get(sample_mid, {})
        live_key = str(live_entry.get("api_key") or "")
        is_synthetic_test = live_key == "synthetic-isolated-test"
        eff_key = "" if is_synthetic_test else live_key
        source = "none"
        if rec and rec["api_key"]:
            source = "radar" if rec.get("from_radar") else "ops"
        elif eff_key:
            source = "env"
        model_override = (
            (rec["model_override"] if rec else "") or str(live_entry.get("model") or "")
            if meta.get("needs_model_name")
            else ""
        )
        slot_models = (
            [*meta["models"], *(m for m in discovered_gemini if m not in meta["models"])]
            if slot == "gemini"
            else list(meta["models"])
        )
        out.append(
            {
                "slot": slot,
                "label": meta["label"],
                "endpoint": meta["endpoint"],
                "placeholder": meta["placeholder"],
                "models": slot_models,
                "configured": bool(eff_key) and (not meta.get("needs_model_name") or bool(model_override)),
                "source": source,
                "masked_key": _mask_key(eff_key),
                "needs_model_name": bool(meta.get("needs_model_name")),
                "model_override": model_override,
                "hint": str(meta.get("hint") or ""),
            }
        )
    return out


def save_ops_provider_credential(
    slot: str,
    *,
    api_key: str | None,
    model_override: str | None = None,
    clear: bool = False,
) -> list[dict[str, Any]]:
    meta = next((m for m in PROVIDER_SLOTS_META if m["slot"] == slot), None)
    if not meta:
        raise ValueError("unknown_provider_slot")
    init_billing_ops_db()
    now = time.time()
    if clear:
        with get_db() as db:
            db.execute(
                """INSERT INTO ops_provider_credentials(slot, api_key, model_override, updated_at)
                   VALUES (?, '', '', ?)
                   ON CONFLICT(slot) DO UPDATE SET api_key='', model_override='', updated_at=excluded.updated_at""",
                [slot, now],
            )
        return sync_ops_provider_credentials()

    with get_db() as db:
        existing = db.execute(
            "SELECT api_key, model_override FROM ops_provider_credentials WHERE slot=?",
            [slot],
        ).fetchone()
        if api_key is not None and api_key.strip():
            clean_key = _clean_provider_api_key(api_key)
        elif existing and existing["api_key"]:
            clean_key = str(existing["api_key"])
        else:
            raise ValueError("key_empty")

        clean_model = ""
        if meta.get("needs_model_name"):
            raw_m = (
                model_override.strip()
                if (model_override is not None and model_override.strip())
                else (
                    str(existing["model_override"]) if existing and existing["model_override"] else "gpt-4.1"
                )
            )
            if not _MODEL_NAME_RE.fullmatch(raw_m):
                raise ValueError("invalid_model_override")
            clean_model = raw_m

        db.execute(
            """INSERT INTO ops_provider_credentials(slot, api_key, model_override, updated_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(slot) DO UPDATE SET
                 api_key=excluded.api_key,
                 model_override=excluded.model_override,
                 updated_at=excluded.updated_at""",
            [slot, clean_key, clean_model, now],
        )
        if slot == "gemini" and clean_key:
            try:
                existing_radar = db.execute(
                    "SELECT api_key FROM user_radar_ai_config WHERE username='__system__'"
                ).fetchone()
                if existing_radar and not existing_radar["api_key"]:
                    db.execute(
                        "UPDATE user_radar_ai_config SET api_key=?, updated_at=? WHERE username='__system__'",
                        [clean_key, now],
                    )
            except Exception:
                pass
    return sync_ops_provider_credentials()


# Official published standard rates (USD per 1,000,000 tokens) & context limits
MODEL_RATE_CARD: dict[str, dict[str, Any]] = {
    "deepseek-v4": {
        "vendor": "DeepSeek",
        "upstream_model": "deepseek-v4-pro",
        "input_usd_per_1m": 1.32,
        "output_usd_per_1m": 3.96,
        "context_window": "1M",
        "note": "北京时间闲时享 5 折 ($0.66 / $1.98)；命中缓存输入 $0.044/1M",
    },
    "deepseek-v4-flash": {
        "vendor": "DeepSeek",
        "upstream_model": "deepseek-v4-flash",
        "input_usd_per_1m": 0.30,
        "output_usd_per_1m": 1.20,
        "context_window": "1M",
        "note": "北京时间闲时享 5 折 ($0.15 / $0.60)",
    },
    "deepseek-flash": {
        "vendor": "DeepSeek",
        "upstream_model": "deepseek-flash",
        "input_usd_per_1m": 0.30,
        "output_usd_per_1m": 1.20,
        "context_window": "1M",
        "note": "DeepSeek V4.1 Flash 最新主力极速版 · 闲时 5 折 ($0.15 / $0.60)",
    },
    "minimax-m3": {
        "vendor": "MiniMax (Global)",
        "upstream_model": "MiniMax-M3",
        "input_usd_per_1m": 0.30,
        "output_usd_per_1m": 1.20,
        "context_window": "1M",
        "note": "标准 <=512K 输入按 $0.30/$1.20 计费",
    },
    "minimax-m3.1-flash": {
        "vendor": "MiniMax (Global)",
        "upstream_model": "MiniMax-M3.1-Flash",
        "input_usd_per_1m": 0.15,
        "output_usd_per_1m": 0.60,
        "context_window": "1M",
        "note": "M3.1 极速高性价比版",
    },
    "minimax-m2.7": {
        "vendor": "MiniMax (Global)",
        "upstream_model": "MiniMax-M2.7",
        "input_usd_per_1m": 0.25,
        "output_usd_per_1m": 1.00,
        "context_window": "205K",
        "note": "兼容保留版本",
    },
    "minimax-m2.7-fast": {
        "vendor": "MiniMax (Global)",
        "upstream_model": "MiniMax-M2.7-highspeed",
        "input_usd_per_1m": 0.25,
        "output_usd_per_1m": 1.00,
        "context_window": "205K",
        "note": "高速低延迟兼容版",
    },
    "minimax-cn-m3": {
        "vendor": "MiniMax (国内)",
        "upstream_model": "MiniMax-M3",
        "input_usd_per_1m": 0.30,
        "output_usd_per_1m": 1.20,
        "context_window": "1M",
        "note": "国内直连端点 · 深度研究实测调优配额",
    },
    "minimax-cn-m3.1-flash": {
        "vendor": "MiniMax (国内)",
        "upstream_model": "MiniMax-M3.1-Flash",
        "input_usd_per_1m": 0.15,
        "output_usd_per_1m": 0.60,
        "context_window": "1M",
        "note": "国内直连端点 · 敏捷随行极速高性价比",
    },
    "kimi-k2.5": {
        "vendor": "Moonshot Kimi",
        "upstream_model": "kimi-k2.5",
        "input_usd_per_1m": 0.60,
        "output_usd_per_1m": 2.50,
        "context_window": "256K",
        "note": "Moonshot 主力长文与 Agent 工具调用版",
    },
    "kimi-k3": {
        "vendor": "Moonshot Kimi",
        "upstream_model": "kimi-k3",
        "input_usd_per_1m": 1.20,
        "output_usd_per_1m": 4.80,
        "context_window": "256K",
        "note": "Kimi 旗舰深度推理版",
    },
    "glm-5": {
        "vendor": "智谱 GLM",
        "upstream_model": "glm-5",
        "input_usd_per_1m": 0.80,
        "output_usd_per_1m": 3.20,
        "context_window": "200K",
        "note": "智谱旗舰 · 兼容 GLM Coding Plan 套餐",
    },
    "glm-4.7": {
        "vendor": "智谱 GLM",
        "upstream_model": "glm-4.7",
        "input_usd_per_1m": 0.30,
        "output_usd_per_1m": 1.20,
        "context_window": "200K",
        "note": "智谱高性价比主力 · 兼容 Coding Plan",
    },
    "claude-sonnet-5-5": {
        "vendor": "Anthropic Claude",
        "upstream_model": "claude-sonnet-5-5",
        "input_usd_per_1m": 3.00,
        "output_usd_per_1m": 15.00,
        "context_window": "1M",
        "note": "速度与深度推理均衡旗舰",
    },
    "claude-opus-5-5": {
        "vendor": "Anthropic Claude",
        "upstream_model": "claude-opus-5-5",
        "input_usd_per_1m": 15.00,
        "output_usd_per_1m": 75.00,
        "context_window": "1M",
        "note": "长程深度投研与复杂推演旗舰",
    },
    "claude-haiku-5-5": {
        "vendor": "Anthropic Claude",
        "upstream_model": "claude-haiku-5-5",
        "input_usd_per_1m": 0.80,
        "output_usd_per_1m": 4.00,
        "context_window": "1M",
        "note": "超低延迟轻量随行版",
    },
    "gemini-3.8-flash": {
        "vendor": "Google Gemini",
        "upstream_model": "gemini-3.8-flash",
        "input_usd_per_1m": 0.30,
        "output_usd_per_1m": 2.50,
        "context_window": "1M",
        "note": "Google 主力快模 · 可用 Ultra $40/月赠金抵扣",
    },
    "gemini-3.5-pro": {
        "vendor": "Google Gemini",
        "upstream_model": "gemini-3.5-pro",
        "input_usd_per_1m": 1.25,
        "output_usd_per_1m": 10.00,
        "context_window": "1M",
        "note": "Google 深度推理旗舰 · 可用 Ultra 赠金抵扣",
    },
    "gemini-3.5-flash-lite": {
        "vendor": "Google Gemini",
        "upstream_model": "gemini-3.5-flash-lite",
        "input_usd_per_1m": 0.10,
        "output_usd_per_1m": 0.40,
        "context_window": "1M",
        "note": "极速超低耗 · 兼容免费层与 Ultra 赠金",
    },
    "openai": {
        "vendor": "OpenAI",
        "upstream_model": "OPENAI_MODEL",
        "estimate_only": True,
        "input_usd_per_1m": 1.25,
        "output_usd_per_1m": 10.00,
        "context_window": "400K",
        "note": "上游型号可配置，此处仅供估算，不用于月预算核算",
    },
}

_provider_probe_cache: dict[str, Any] = {"checked_at": None, "providers": {}}


def _cost_at_rates(card, input_tokens: int, output_tokens: int) -> float:
    cost = (max(0, int(input_tokens)) / 1_000_000.0) * float(card["input_usd_per_1m"]) + (
        max(0, int(output_tokens)) / 1_000_000.0
    ) * float(card["output_usd_per_1m"])
    return round(cost, 6)


def _estimate_cost_usd(model_id: str, input_tokens: int, output_tokens: int) -> float:
    card = MODEL_RATE_CARD.get(model_id) or {"input_usd_per_1m": 0.30, "output_usd_per_1m": 1.20}
    return _cost_at_rates(card, input_tokens, output_tokens)


def _estimated_ledger_cost(row) -> float:
    # Use the reservation-time tariff in both admin reports. Older rows only
    # have today's estimate, which must never feed admission decisions.
    if row["input_rate"] is None:
        return _estimate_cost_usd(row["model_id"], row["in_tok"], row["out_tok"])
    rates = {"input_usd_per_1m": row["input_rate"], "output_usd_per_1m": row["output_rate"]}
    return _cost_at_rates(rates, row["in_tok"], row["out_tok"])


def _budget_rate_card(model_id: str) -> dict | None:
    """Personal budgets require a rate card, never a generic fallback."""
    card = MODEL_RATE_CARD.get(model_id)
    if not card or card.get("estimate_only"):
        return None
    rates = (card.get("input_usd_per_1m"), card.get("output_usd_per_1m"))
    if not all(type(rate) in (float, int) and math.isfinite(rate) and rate > 0 for rate in rates):
        return None
    return card


def compute_prism_spend_summary() -> dict[str, Any]:
    """Aggregate Prism Native model usage & estimated USD/CNY spend from durable reservations."""
    init_model_routes_db()
    provider_slots = sync_ops_provider_credentials()
    now_sh = datetime.now(SHANGHAI)
    today = now_sh.strftime("%Y-%m-%d")
    month_prefix = now_sh.strftime("%Y-%m")

    with get_db() as db:
        rows = db.execute(
            """
            SELECT model_id, day, status, input_rate, output_rate,
                   COUNT(*) AS calls,
                   COALESCE(SUM(input_tokens), 0) AS in_tok,
                   COALESCE(SUM(output_tokens), 0) AS out_tok
            FROM model_request_reservations LEFT JOIN model_request_budgets USING(request_id)
            GROUP BY model_id, day, status, input_rate, output_rate
            """
        ).fetchall()
        try:
            radar_rows = db.execute(
                """
                SELECT model, day, month,
                       COUNT(*) AS calls,
                       COALESCE(SUM(prompt_tokens), 0) AS in_tok,
                       COALESCE(SUM(output_tokens), 0) AS out_tok,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM radar_ai_call_ledger
                WHERE month=?
                GROUP BY model, day, month
                """,
                [month_prefix],
            ).fetchall()
        except Exception:
            radar_rows = []

    today_stats = {"calls": 0, "unknown_calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    month_stats = {"calls": 0, "unknown_calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    by_model_month: dict[str, dict[str, Any]] = {}

    for r in rows:
        mid = str(r["model_id"] or "unknown")
        day = str(r["day"] or "")
        calls = int(r["calls"] or 0)
        unk = calls if r["status"] == "unknown" else 0
        in_tok = int(r["in_tok"] or 0)
        out_tok = int(r["out_tok"] or 0)
        cost = _estimated_ledger_cost(r)

        if day == today:
            today_stats["calls"] += calls
            today_stats["unknown_calls"] += unk
            today_stats["input_tokens"] += in_tok
            today_stats["output_tokens"] += out_tok
            today_stats["cost_usd"] = round(today_stats["cost_usd"] + cost, 6)

        if day.startswith(month_prefix):
            month_stats["calls"] += calls
            month_stats["unknown_calls"] += unk
            month_stats["input_tokens"] += in_tok
            month_stats["output_tokens"] += out_tok
            month_stats["cost_usd"] = round(month_stats["cost_usd"] + cost, 6)
            m_acc = by_model_month.setdefault(
                mid, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
            )
            m_acc["calls"] += calls
            m_acc["input_tokens"] += in_tok
            m_acc["output_tokens"] += out_tok
            m_acc["cost_usd"] = round(m_acc["cost_usd"] + cost, 6)

    for rr in radar_rows:
        mid = str(rr["model"] or "gemini-3.8-flash")
        calls = int(rr["calls"] or 0)
        in_tok = int(rr["in_tok"] or 0)
        out_tok = int(rr["out_tok"] or 0)
        cost = round(float(rr["cost_usd"] or 0.0), 6)
        m_acc = by_model_month.setdefault(
            mid, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
        )
        m_acc["calls"] += calls
        m_acc["input_tokens"] += in_tok
        m_acc["output_tokens"] += out_tok
        m_acc["cost_usd"] = round(m_acc["cost_usd"] + cost, 6)

    today_stats["cost_cny"] = round(today_stats["cost_usd"] * USD_TO_CNY, 4)
    month_stats["cost_cny"] = round(month_stats["cost_usd"] * USD_TO_CNY, 4)

    slot_by_model: dict[str, dict[str, Any]] = {}
    slot_by_id: dict[str, dict[str, Any]] = {}
    for ps in provider_slots:
        slot_by_id[str(ps.get("slot") or "")] = ps
        for pm in ps.get("models") or []:
            slot_by_model[str(pm)] = ps

    probes_map = (
        (_provider_probe_cache.get("providers") or {}) if isinstance(_provider_probe_cache, dict) else {}
    )

    catalog = []
    for mid, mcfg in config.MODELS.items():
        st = configuration_status(mcfg)
        rc = MODEL_RATE_CARD.get(mid, {})
        m_use = by_model_month.get(mid, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
        ps = slot_by_model.get(mid) or (
            slot_by_id.get("gemini", {})
            if mid.startswith("gemini-") or mcfg.get("protocol") == "gemini_generate_content"
            else {}
        )
        slot_id = str(ps.get("slot") or "")
        probe_slot_key = "minimax_global" if slot_id == "minimax" else slot_id
        p_info = probes_map.get(probe_slot_key) or {}
        probed_models = p_info.get("models") if isinstance(p_info.get("models"), list) else []
        upstream_id = str(mcfg.get("model") or rc.get("upstream_model") or "")
        upstream_verified = bool(
            mcfg.get("_dynamic_loaded")
            or (probed_models and (upstream_id in probed_models or mid in probed_models))
        )
        catalog.append(
            {
                "id": mid,
                "name": mcfg.get("name", mid),
                "upstream_model": upstream_id,
                "vendor": rc.get("vendor") or st.get("endpoint_host"),
                "slot": slot_id,
                "slot_label": ps.get("label") or rc.get("vendor") or "",
                "configured": st["configured"],
                "credential_source": ps.get("source") or ("env" if st["configured"] else "none"),
                "masked_key": ps.get("masked_key") or "",
                "dynamic_loaded": bool(mcfg.get("_dynamic_loaded")),
                "upstream_verified": upstream_verified,
                "context_window": rc.get("context_window", "—"),
                "input_usd_per_1m": rc.get("input_usd_per_1m"),
                "output_usd_per_1m": rc.get("output_usd_per_1m"),
                "note": rc.get("note", ""),
                "month_calls": m_use["calls"],
                "month_input_tokens": m_use["input_tokens"],
                "month_output_tokens": m_use["output_tokens"],
                "month_cost_usd": m_use["cost_usd"],
                "month_cost_cny": round(m_use["cost_usd"] * USD_TO_CNY, 4),
            }
        )

    return {
        "today": today,
        "month": month_prefix,
        "usd_to_cny_ref": USD_TO_CNY,
        "prism_today": today_stats,
        "prism_month": month_stats,
        "catalog": catalog,
        "provider_slots": provider_slots,
        "provider_probes": _provider_probe_cache,
    }


def probe_upstream_providers() -> dict[str, Any]:
    """Query live upstream balance & available model endpoints for configured server keys.

    Never returns, logs, or echoes any API key material.
    """
    sync_ops_provider_credentials()
    providers: dict[str, Any] = {}

    # 1. DeepSeek (/user/balance + /models)
    ds_key = (config.DEEPSEEK_API_KEY or "").strip()
    if ds_key:
        ds_info: dict[str, Any] = {"configured": True, "balance": None, "models": [], "status": "ok"}
        headers = {"Authorization": f"Bearer {ds_key}", "Accept": "application/json"}
        try:
            with model_network.sync_client(
                endpoint="https://api.deepseek.com", model="deepseek-probe", timeout=6.0
            ) as client:
                b_resp = client.get("https://api.deepseek.com/user/balance", headers=headers)
                if b_resp.status_code == 200:
                    b_json = b_resp.json()
                    infos = b_json.get("balance_infos") or []
                    ds_info["is_available"] = bool(b_json.get("is_available", True))
                    ds_info["balances"] = [
                        {
                            "currency": str(item.get("currency") or "CNY"),
                            "total_balance": str(item.get("total_balance") or "0.00"),
                            "granted_balance": str(item.get("granted_balance") or "0.00"),
                            "topped_up_balance": str(item.get("topped_up_balance") or "0.00"),
                        }
                        for item in infos
                        if isinstance(item, dict)
                    ]
                else:
                    ds_info["status"] = f"balance_http_{b_resp.status_code}"

                m_resp = client.get("https://api.deepseek.com/models", headers=headers)
                if m_resp.status_code == 200:
                    m_data = (m_resp.json() or {}).get("data") or []
                    ds_info["models"] = [
                        str(m.get("id")) for m in m_data[:20] if isinstance(m, dict) and m.get("id")
                    ]
        except Exception as exc:
            ds_info["status"] = f"error:{type(exc).__name__}"
        providers["deepseek"] = ds_info
    else:
        providers["deepseek"] = {"configured": False}

    # 2. MiniMax CN & Global (/v1/token_plan/remains check)
    for slot, key_val, host_label, endpoint, probe_model in (
        (
            "minimax_cn",
            (config.MINIMAX_CN_API_KEY or "").strip(),
            "MiniMax 国内",
            "https://www.minimaxi.com/v1",
            "minimax-cn-probe",
        ),
        (
            "minimax_global",
            (config.MINIMAX_API_KEY or "").strip(),
            "MiniMax 国际",
            "https://www.minimax.io/v1",
            "minimax-global-probe",
        ),
    ):
        if not key_val:
            providers[slot] = {"configured": False, "label": host_label}
            continue
        mm_info: dict[str, Any] = {
            "configured": True,
            "label": host_label,
            "status": "pay_as_you_go_or_console",
            "note": "按量充值账户余额请见开放平台账单页；本面板实时统计 Prism 精确消耗",
        }
        try:
            with model_network.sync_client(endpoint=endpoint, model=probe_model, timeout=5.5) as client:
                r = client.get(
                    f"{endpoint}/token_plan/remains",
                    headers={"Authorization": f"Bearer {key_val}", "Content-Type": "application/json"},
                )
                if r.status_code == 200:
                    rj = r.json()
                    if isinstance(rj, dict) and rj.get("model_remains"):
                        mm_info["status"] = "token_plan_active"
                        mm_info["model_remains"] = rj["model_remains"][:6]
        except Exception:
            pass
        providers[slot] = mm_info

    # 3. OpenAI (/v1/models)
    oa_key = (config.OPENAI_API_KEY or "").strip()
    if oa_key:
        oa_info: dict[str, Any] = {"configured": True, "models": [], "status": "ok"}
        try:
            with model_network.sync_client(
                endpoint="https://api.openai.com/v1", model="openai-probe", timeout=6.0
            ) as client:
                r = client.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {oa_key}"},
                )
                if r.status_code == 200:
                    data = (r.json() or {}).get("data") or []
                    oa_info["models"] = sorted(
                        str(m.get("id"))
                        for m in data
                        if isinstance(m, dict) and str(m.get("id", "")).startswith(("gpt-", "o3", "o4"))
                    )[:25]
                else:
                    oa_info["status"] = f"http_{r.status_code}"
        except Exception as exc:
            oa_info["status"] = f"error:{type(exc).__name__}"
        providers["openai"] = oa_info
    else:
        providers["openai"] = {"configured": False}

    # 4. Moonshot Kimi (/v1/users/me/balance + /v1/models)
    kimi_key = (config.KIMI_API_KEY or "").strip()
    if kimi_key:
        km_info: dict[str, Any] = {"configured": True, "models": [], "status": "ok"}
        headers = {"Authorization": f"Bearer {kimi_key}", "Accept": "application/json"}
        try:
            with model_network.sync_client(
                endpoint="https://api.moonshot.cn/v1", model="kimi-probe", timeout=6.0
            ) as client:
                br = client.get("https://api.moonshot.cn/v1/users/me/balance", headers=headers)
                if br.status_code == 200:
                    bd = (br.json() or {}).get("data") or {}
                    km_info["available_balance_cny"] = bd.get("available_balance")
                    km_info["voucher_balance_cny"] = bd.get("voucher_balance")
                    km_info["cash_balance_cny"] = bd.get("cash_balance")
                else:
                    km_info["status"] = f"balance_http_{br.status_code}"
                mr = client.get("https://api.moonshot.cn/v1/models", headers=headers)
                if mr.status_code == 200:
                    km_info["models"] = [
                        str(m.get("id"))
                        for m in ((mr.json() or {}).get("data") or [])[:15]
                        if isinstance(m, dict) and m.get("id")
                    ]
        except Exception as exc:
            km_info["status"] = f"error:{type(exc).__name__}"
        providers["kimi"] = km_info
    else:
        providers["kimi"] = {"configured": False}

    # 5. Google Gemini (/v1beta/models + sync into radar_discovered_models)
    gm_key = (config.GEMINI_API_KEY or "").strip()
    if gm_key and gm_key != "synthetic-isolated-test":
        gm_info: dict[str, Any] = {"configured": True, "models": [], "status": "ok"}
        try:
            from . import event_radar

            disc = event_radar.discover_gemini_models(event_radar.SYSTEM_OWNER)
            gm_info["models"] = [str(m["id"]) for m in disc if m.get("discovered")][:25] or [
                str(m["id"]) for m in disc[:10]
            ]
        except Exception as exc:
            gm_info["status"] = f"error:{type(exc).__name__}"
        providers["gemini"] = gm_info
    else:
        providers["gemini"] = {"configured": False}

    # 6. Zhipu GLM & Anthropic Claude (configured flag)
    providers["glm"] = {"configured": bool((config.GLM_API_KEY or "").strip()), "status": "ready"}
    providers["claude"] = {"configured": bool((config.ANTHROPIC_API_KEY or "").strip()), "status": "ready"}

    _provider_probe_cache["checked_at"] = int(time.time())
    _provider_probe_cache["providers"] = providers
    return dict(_provider_probe_cache)


@router.get("/summary")
async def get_billing_summary(request: Request):
    require_admin(request)
    return await run_in_threadpool(compute_prism_spend_summary)


@router.post("/probe")
async def trigger_provider_probe(request: Request):
    require_admin(request)
    verify_csrf(request)
    await run_in_threadpool(probe_upstream_providers)
    return await run_in_threadpool(compute_prism_spend_summary)


@router.put("/providers/{slot}")
async def update_provider_credential(
    slot: Literal["deepseek", "minimax_cn", "minimax", "kimi", "glm", "gemini", "claude", "openai"],
    body: ProviderCredentialUpdateRequest,
    request: Request,
):
    require_admin(request)
    verify_csrf(request)
    try:
        await run_in_threadpool(
            save_ops_provider_credential,
            slot,
            api_key=body.api_key,
            model_override=body.model_override,
            clear=body.clear,
        )
    except ValueError as exc:
        err_map = {
            "key_empty": "请粘贴该服务商的完整 API Key",
            "key_masked": "检测到粘贴内容包含省略号（...）或掩码，请从服务商后台复制完整未脱敏 Key",
            "key_invalid_format": "API Key 格式无效（需为 12 位以上可见 ASCII 字符且不含空格）",
            "invalid_model_override": "OpenAI 模型名称格式无效（如 gpt-4.1 / gpt-5 / o4-mini）",
        }
        raise HTTPException(422, err_map.get(str(exc), "凭证参数无效")) from None
    return await run_in_threadpool(compute_prism_spend_summary)


def _normalize_team_tier(raw: str | None) -> str:
    clean = str(raw or "auto").strip().lower() or "auto"
    if clean not in VALID_TEAM_TIERS:
        raise ValueError("invalid_team_tier")
    return clean


def resolve_user_team_entitlement(
    username: str | None, quota_cfg: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Compute effective federated team entitlement and isolation tier for a user."""
    from .team_engine import team_engine_configured

    uname = str(username or "").strip()
    engine_ok = team_engine_configured()
    if not uname:
        return {
            "enabled": False,
            "authorized": False,
            "tier": "standard",
            "configured_tier": "auto",
            "engine_configured": engine_ok,
        }
    cfg = quota_cfg if quota_cfg is not None else get_user_quota_config(uname)
    features = cfg.get("features") if isinstance(cfg.get("features"), dict) else {}
    has_flag = bool(features.get("team_advisory", False))
    configured_tier = str(cfg.get("team_tier") or "auto").strip().lower()
    if configured_tier not in VALID_TEAM_TIERS:
        configured_tier = "auto"
    is_admin = uname in config.ADMIN_USERS
    if not has_flag or configured_tier == "standard":
        eff_tier = "standard"
    elif configured_tier == "owner":
        eff_tier = "studio_owner" if is_admin else "studio_vip"
    elif configured_tier == "vip":
        eff_tier = "studio_vip"
    else:
        eff_tier = "studio_owner" if is_admin else "studio_vip"
    authorized = eff_tier in {"studio_vip", "studio_owner"}
    return {
        "enabled": bool(authorized and engine_ok),
        "authorized": authorized,
        "tier": eff_tier,
        "configured_tier": configured_tier,
        "engine_configured": engine_ok,
    }


def get_user_quota_config(username: str) -> dict[str, Any]:
    init_billing_ops_db()
    with get_db() as db:
        row = db.execute(
            """
            SELECT preferred_model, unlimited_quota, daily_calls_limit, monthly_budget_usd, feature_flags, team_tier, updated_at
            FROM user_model_settings
            WHERE username=?
            """,
            [username],
        ).fetchone()
    if not row:
        return {
            "preferred_model": "",
            "unlimited_quota": False,
            "daily_calls_limit": None,
            "monthly_budget_usd": None,
            "features": _resolve_user_features(username, None),
            "team_tier": "auto",
            "updated_at": 0.0,
        }
    raw_tier = str(row["team_tier"] or "auto").strip().lower()
    return {
        "preferred_model": str(row["preferred_model"] or ""),
        "unlimited_quota": bool(row["unlimited_quota"]),
        "daily_calls_limit": int(row["daily_calls_limit"]) if row["daily_calls_limit"] is not None else None,
        "monthly_budget_usd": (
            round(float(row["monthly_budget_usd"]), 4) if row["monthly_budget_usd"] is not None else None
        ),
        "features": _resolve_user_features(username, row["feature_flags"]),
        "team_tier": raw_tier if raw_tier in VALID_TEAM_TIERS else "auto",
        "updated_at": float(row["updated_at"] or 0.0),
    }


def compute_user_usage_summary(username: str) -> dict[str, Any]:
    init_model_routes_db()
    with get_db() as db:
        return _account_usage_in_tx(db, username, datetime.now(SHANGHAI))


def _cost_micros(rates, input_tokens, output_tokens):
    return (
        Decimal(str(rates["input_usd_per_1m"])) * input_tokens
        + Decimal(str(rates["output_usd_per_1m"])) * output_tokens
    )


def _reserve_micros(rates, input_bytes, output_limit):
    # One input token per serialized byte is a conservative estimate, not
    # measured usage. Round up separately for each open request.
    return int(_cost_micros(rates, input_bytes, output_limit).to_integral_value(rounding=ROUND_CEILING))


def _account_usage_in_tx(db, username, now_sh, *, include_prior=True):
    # Admission reuses the exact same aggregation on its locked connection.
    # Running schema initialization here would implicitly commit that transaction.
    today = now_sh.strftime("%Y-%m-%d")
    month_prefix = now_sh.strftime("%Y-%m")
    rows = db.execute(
        """
        WITH entries AS (
            SELECT r.*, b.request_id IS NOT NULL AS tracked, b.in_flight,
                   b.input_bytes, b.output_limit, b.input_rate, b.output_rate,
                   (r.status!='complete' OR r.input_tokens IS NULL OR r.output_tokens IS NULL) AS pending
            FROM model_request_reservations r LEFT JOIN model_request_budgets b USING(request_id)
            WHERE r.actor=? AND r.day>=?
        )
        SELECT model_id, substr(day,1,7) AS period, day=? AS is_today, input_rate, output_rate,
               COUNT(*) AS calls, SUM(pending) AS unknown_calls,
               SUM(input_tokens IS NULL AND output_tokens IS NULL) AS unmetered_calls,
               COALESCE(SUM(input_tokens), 0) AS input_tokens,
               COALESCE(SUM(output_tokens), 0) AS output_tokens,
               SUM(pending AND NOT tracked) AS legacy_unknown_calls,
               SUM(pending AND NOT tracked AND input_tokens IS NULL AND output_tokens IS NULL) AS legacy_unmetered,
               SUM(pending AND tracked AND in_flight) AS in_flight_calls,
               SUM(pending AND tracked AND NOT in_flight) AS pending_calls,
               SUM(pending AND tracked AND input_bytes IS NULL) AS unsized_calls,
               MAX(CASE WHEN pending THEN input_bytes END) AS held_input,
               MAX(CASE WHEN pending THEN output_limit END) AS held_output
        FROM entries
        WHERE substr(day,1,7)=? OR (day<? AND pending)
        GROUP BY model_id, period, is_today, input_rate, output_rate,
                 CASE WHEN pending AND input_bytes IS NOT NULL THEN request_id END
        """,
        [username, "" if include_prior else month_prefix, today, month_prefix, month_prefix],
    ).fetchall()

    fields = (
        "calls",
        "unknown_calls",
        "unmetered_calls",
        "input_tokens",
        "output_tokens",
        "legacy_unknown_calls",
        "in_flight_calls",
        "pending_calls",
    )
    today_stats = dict.fromkeys(fields, 0)
    month_stats = dict.fromkeys(fields, 0)
    by_model: dict[str, dict[str, Any]] = {}
    prior: dict[str, int] = {}
    daily_cost = Decimal(0)
    monthly_cost = {}
    held_micros = 0
    unsized_calls = 0
    unpriced_calls = 0
    missing_rate = False
    for row in rows:
        period = row["period"]
        if period != month_prefix:
            prior[period] = prior.get(period, 0) + row["unknown_calls"]
            continue
        mid = row["model_id"]
        model = by_model.setdefault(
            mid, {"model_id": mid, **dict.fromkeys(fields, 0), "rate_available": True}
        )
        for key in fields:
            model[key] += row[key]
            month_stats[key] += row[key]
            if row["is_today"]:
                today_stats[key] += row[key]
        # Priced requests keep the tariff agreed at admission, even after a
        # catalog edit. No synthetic hold is backfilled onto old ledger rows.
        rates = (
            {"input_usd_per_1m": row["input_rate"], "output_usd_per_1m": row["output_rate"]}
            if row["input_rate"] is not None
            else _budget_rate_card(mid)
        )
        if rates is None:
            model["rate_available"] = False
            if row["legacy_unmetered"] == row["calls"]:
                # Historical requests with neither an estimate nor any observed
                # tokens remain unknown. A retired model must not block new calls.
                continue
            missing_rate = True
            unpriced_calls += (
                row["calls"] - row["legacy_unmetered"] - row["pending_calls"] - row["in_flight_calls"]
            )
            if row["is_today"]:
                daily_cost = None
            continue
        cost = _cost_micros(rates, row["input_tokens"], row["output_tokens"])
        monthly_cost[mid] = monthly_cost.get(mid, 0) + cost
        if row["is_today"] and daily_cost is not None:
            daily_cost += cost
        unsized_calls += row["unsized_calls"]
        if row["held_input"] is not None:
            # Partial counters are already in observed spend. Preserve the
            # remaining estimated exposure until the complete receipt arrives.
            held_micros += _reserve_micros(
                rates,
                max(0, row["held_input"] - row["input_tokens"]),
                max(0, row["held_output"] - row["output_tokens"]),
            )

    for mid, model in by_model.items():
        model["cost_usd"] = round(monthly_cost.get(mid, 0)) / 1_000_000 if model["rate_available"] else None
    today_stats["cost_usd"] = round(daily_cost) / 1_000_000 if daily_cost is not None else None
    month_stats["cost_usd"] = round(sum(monthly_cost.values())) / 1_000_000 if not missing_rate else None
    month_stats["unpriced_calls"] = unpriced_calls
    month_stats["estimated_hold_usd"] = None if missing_rate else held_micros / 1_000_000
    month_stats["unsized_calls"] = unsized_calls
    for stats in (today_stats, month_stats, *by_model.values()):
        if stats["calls"] and stats["calls"] == stats["unmetered_calls"]:
            stats.update(cost_usd=None, input_tokens=None, output_tokens=None)
        stats["cost_cny"] = (
            round(stats["cost_usd"] * USD_TO_CNY, 6) if stats["cost_usd"] is not None else None
        )
    return {
        "as_of": now_sh.isoformat(timespec="seconds"),
        "today": today_stats,
        "month": month_stats,
        "prior_unknown": [{"month": m, "unknown_calls": prior[m]} for m in sorted(prior, reverse=True)],
        "by_model_month": sorted(by_model.values(), key=lambda x: (-x["calls"], x["model_id"])),
    }


def _monthly_hold(usage, budget):
    month = usage["month"]
    held, calls, reason = 0.0, 0, None
    if budget is not None:
        calls = month["in_flight_calls"] + month["pending_calls"]
        if month["estimated_hold_usd"] is None:
            calls += month["unpriced_calls"]
            held, reason = None, "rate_unavailable"
        elif calls:
            held = month["estimated_hold_usd"]
            if month["unsized_calls"]:
                # Older direct callers cannot bound the request size.
                held = round(max(0.0, budget - (month["cost_usd"] or 0)), 6)
            reason = "usage_pending"
    return {
        "monthly_held_usd": held,
        "monthly_held_calls": calls,
        "monthly_hold_reason": reason,
        "monthly_in_flight_calls": month["in_flight_calls"],
        "monthly_pending_calls": month["pending_calls"],
        "monthly_legacy_unknown_calls": month["legacy_unknown_calls"],
    }


def get_user_model_settings_payload(username: str) -> dict[str, Any]:
    from .model_routes import _route, route_daily_limit

    sync_ops_provider_credentials()
    init_model_routes_db()
    qcfg = get_user_quota_config(username)
    usage = compute_user_usage_summary(username)
    with get_db() as db:
        route = _route(db, "research")
    platform_default = str(route.get("model_id") or config.DEFAULT_MODEL)
    platform_daily_cap = route_daily_limit(route)

    available = []
    for mid, mcfg in config.MODELS.items():
        st = configuration_status(mcfg)
        if not st["configured"]:
            continue
        rc = MODEL_RATE_CARD.get(mid, {})
        if _budget_rate_card(mid) is None:
            rc = {**rc, "input_usd_per_1m": None, "output_usd_per_1m": None}
        available.append(
            {
                "id": mid,
                "name": mcfg.get("name", mid),
                "vendor": rc.get("vendor") or st.get("endpoint_host"),
                "context_window": rc.get("context_window", "—"),
                "input_usd_per_1m": rc.get("input_usd_per_1m"),
                "output_usd_per_1m": rc.get("output_usd_per_1m"),
                "note": rc.get("note", ""),
                "is_platform_default": mid == platform_default,
            }
        )

    avail_ids = {m["id"] for m in available}
    pref = qcfg["preferred_model"] if qcfg["preferred_model"] in avail_ids else ""
    effective = pref or (
        platform_default if platform_default in avail_ids else (available[0]["id"] if available else "")
    )

    return {
        "username": username,
        "preferred_model": pref,
        "effective_model": effective,
        "platform_default_model": platform_default,
        "available_models": available,
        "quota": {
            "unlimited": qcfg["unlimited_quota"],
            "daily_calls_limit": None if qcfg["unlimited_quota"] else qcfg["daily_calls_limit"],
            "effective_daily_calls_limit": (None if qcfg["unlimited_quota"] else qcfg["daily_calls_limit"]),
            "platform_daily_calls_limit": platform_daily_cap,
            "daily_calls_used": usage["today"]["calls"],
            "monthly_budget_usd": None if qcfg["unlimited_quota"] else qcfg["monthly_budget_usd"],
            "monthly_spend_usd": usage["month"]["cost_usd"],
            **_monthly_hold(usage, None if qcfg["unlimited_quota"] else qcfg["monthly_budget_usd"]),
        },
        "usage": usage,
        "_entitlement": resolve_user_team_entitlement(username, qcfg),
    }


def save_user_preferred_model(username: str, preferred_model: str) -> dict[str, Any]:
    sync_ops_provider_credentials()
    init_billing_ops_db()
    clean = str(preferred_model or "").strip()
    if clean:
        mcfg = config.MODELS.get(clean)
        if not mcfg or not configuration_status(mcfg)["configured"]:
            raise ValueError("model_not_available")
    now = time.time()
    with get_db() as db:
        db.execute(
            """
            INSERT INTO user_model_settings(username, preferred_model, unlimited_quota, daily_calls_limit, monthly_budget_usd, updated_at)
            VALUES (?, ?, 0, NULL, NULL, ?)
            ON CONFLICT(username) DO UPDATE SET preferred_model=excluded.preferred_model, updated_at=excluded.updated_at
            """,
            [username, clean, now],
        )
    return get_user_model_settings_payload(username)


def save_admin_user_quota(
    username: str,
    *,
    unlimited_quota: bool,
    daily_calls_limit: int | None,
    monthly_budget_usd: float | None,
    preferred_model: str | None = None,
    feature_flags: dict[str, bool] | None = None,
    team_tier: str | None = None,
) -> dict[str, Any]:
    sync_ops_provider_credentials()
    init_billing_ops_db()
    clean_model: str | None = None
    if preferred_model is not None:
        clean_model = str(preferred_model).strip()
        if clean_model:
            mcfg = config.MODELS.get(clean_model)
            if not mcfg or not configuration_status(mcfg)["configured"]:
                raise ValueError("model_not_available")
    clean_flags: dict[str, bool] | None = None
    if feature_flags is not None:
        clean_flags = _normalize_feature_flags_input(feature_flags)
    clean_tier = _normalize_team_tier(team_tier) if team_tier is not None else None
    now = time.time()
    eff_daily = None if unlimited_quota else daily_calls_limit
    eff_budget = (
        None
        if unlimited_quota
        else (round(float(monthly_budget_usd), 4) if monthly_budget_usd is not None else None)
    )
    with get_db() as db:
        cur_row = db.execute(
            "SELECT preferred_model, feature_flags, team_tier FROM user_model_settings WHERE username=?",
            [username],
        ).fetchone()
        eff_model = (
            clean_model
            if clean_model is not None
            else (str(cur_row["preferred_model"] or "") if cur_row else "")
        )
        eff_tier = (
            clean_tier
            if clean_tier is not None
            else (str(cur_row["team_tier"] or "auto") if cur_row else "auto")
        )
        merged_flags = _parse_stored_feature_flags(cur_row["feature_flags"] if cur_row else None)
        if clean_flags is not None:
            merged_flags.update(clean_flags)
        flags_json = json.dumps(merged_flags, separators=(",", ":"), sort_keys=True)
        db.execute(
            """
            INSERT INTO user_model_settings(
                username, preferred_model, unlimited_quota, daily_calls_limit, monthly_budget_usd, feature_flags, team_tier, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                preferred_model=excluded.preferred_model,
                unlimited_quota=excluded.unlimited_quota,
                daily_calls_limit=excluded.daily_calls_limit,
                monthly_budget_usd=excluded.monthly_budget_usd,
                feature_flags=excluded.feature_flags,
                team_tier=excluded.team_tier,
                updated_at=excluded.updated_at
            """,
            [
                username,
                eff_model,
                1 if unlimited_quota else 0,
                eff_daily,
                eff_budget,
                flags_json,
                eff_tier,
                now,
            ],
        )
    return get_user_quota_config(username)


def save_admin_batch_user_quota(
    usernames: list[str],
    *,
    unlimited_quota: bool,
    daily_calls_limit: int | None,
    monthly_budget_usd: float | None,
    quota_mode: str = "set",
    preferred_model_mode: str = "keep",
    preferred_model: str = "",
    feature_modes: dict[str, str] | None = None,
    team_tier_mode: str = "keep",
    team_tier: str = "auto",
) -> dict[str, Any]:
    sync_ops_provider_credentials()
    init_billing_ops_db()
    clean_model: str | None = None
    if preferred_model_mode == "set":
        clean_model = str(preferred_model or "").strip()
        if clean_model:
            mcfg = config.MODELS.get(clean_model)
            if not mcfg or not configuration_status(mcfg)["configured"]:
                raise ValueError("model_not_available")
    clean_tier: str | None = None
    if team_tier_mode == "set":
        clean_tier = _normalize_team_tier(team_tier)
    elif team_tier_mode != "keep":
        raise ValueError("invalid_team_tier")

    clean_fmodes: dict[str, str] = {}
    if feature_modes:
        unknown = set(feature_modes.keys()) - set(USER_FEATURE_KEYS)
        if unknown:
            raise ValueError("unknown_feature_flag")
        for fk, mv in feature_modes.items():
            if mv not in {"keep", "enable", "disable"}:
                raise ValueError("invalid_feature_mode")
            if mv != "keep":
                clean_fmodes[fk] = mv

    deduped = []
    seen = set()
    for raw_u in usernames:
        u = str(raw_u or "").strip()
        if u and u not in seen:
            seen.add(u)
            deduped.append(u)
    if not deduped:
        raise ValueError("no_users_selected")

    now = time.time()
    eff_daily = None if unlimited_quota else daily_calls_limit
    eff_budget = (
        None
        if unlimited_quota
        else (round(float(monthly_budget_usd), 4) if monthly_budget_usd is not None else None)
    )
    updated_users: list[str] = []
    with get_db() as db:
        placeholders = ",".join("?" for _ in deduped)
        valid_rows = db.execute(
            f"SELECT username FROM users WHERE username IN ({placeholders})", deduped
        ).fetchall()
        valid_set = {str(r["username"]) for r in valid_rows}
        target_users = [u for u in deduped if u in valid_set]
        if not target_users:
            raise ValueError("no_valid_users")
        db.execute("BEGIN IMMEDIATE")
        try:
            t_placeholders = ",".join("?" for _ in target_users)
            existing_map = {
                str(r["username"]): r
                for r in db.execute(
                    f"SELECT username, preferred_model, unlimited_quota, daily_calls_limit, monthly_budget_usd, feature_flags, team_tier FROM user_model_settings WHERE username IN ({t_placeholders})",
                    target_users,
                ).fetchall()
            }
            for uname in target_users:
                cur_row = existing_map.get(uname)
                eff_model = (
                    clean_model
                    if clean_model is not None
                    else (str(cur_row["preferred_model"] or "") if cur_row else "")
                )
                eff_tier = (
                    clean_tier
                    if clean_tier is not None
                    else (str(cur_row["team_tier"] or "auto") if cur_row else "auto")
                )
                if quota_mode == "keep":
                    u_unl = int(cur_row["unlimited_quota"] or 0) if cur_row else 0
                    u_daily = cur_row["daily_calls_limit"] if cur_row else None
                    u_budget = cur_row["monthly_budget_usd"] if cur_row else None
                else:
                    u_unl = 1 if unlimited_quota else 0
                    u_daily = eff_daily
                    u_budget = eff_budget
                merged_flags = _parse_stored_feature_flags(cur_row["feature_flags"] if cur_row else None)
                for fk, mv in clean_fmodes.items():
                    merged_flags[fk] = mv == "enable"
                flags_json = json.dumps(merged_flags, separators=(",", ":"), sort_keys=True)
                db.execute(
                    """
                    INSERT INTO user_model_settings(
                        username, preferred_model, unlimited_quota, daily_calls_limit, monthly_budget_usd, feature_flags, team_tier, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        preferred_model=excluded.preferred_model,
                        unlimited_quota=excluded.unlimited_quota,
                        daily_calls_limit=excluded.daily_calls_limit,
                        monthly_budget_usd=excluded.monthly_budget_usd,
                        feature_flags=excluded.feature_flags,
                        team_tier=excluded.team_tier,
                        updated_at=excluded.updated_at
                    """,
                    [uname, eff_model, u_unl, u_daily, u_budget, flags_json, eff_tier, now],
                )
                updated_users.append(uname)
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
    return {"updated_count": len(updated_users), "updated_users": updated_users}


def all_users_quota_and_spend_map() -> dict[str, dict[str, Any]]:
    init_billing_ops_db()
    init_model_routes_db()
    now_sh = datetime.now(SHANGHAI)
    today = now_sh.strftime("%Y-%m-%d")
    month_prefix = now_sh.strftime("%Y-%m")
    out: dict[str, dict[str, Any]] = {}
    with get_db() as db:
        for row in db.execute(
            "SELECT username, preferred_model, unlimited_quota, daily_calls_limit, monthly_budget_usd, feature_flags, team_tier FROM user_model_settings"
        ).fetchall():
            out[str(row["username"])] = {
                "preferred_model": str(row["preferred_model"] or ""),
                "unlimited_quota": bool(row["unlimited_quota"]),
                "daily_calls_limit": int(row["daily_calls_limit"])
                if row["daily_calls_limit"] is not None
                else None,
                "monthly_budget_usd": (
                    round(float(row["monthly_budget_usd"]), 4)
                    if row["monthly_budget_usd"] is not None
                    else None
                ),
                "feature_flags_raw": row["feature_flags"],
                "team_tier": str(row["team_tier"] or "auto"),
                "today_calls": 0,
                "month_calls": 0,
                "month_cost_usd": 0.0,
            }
        rows = db.execute(
            """
            SELECT actor, model_id, day, input_rate, output_rate, COUNT(*) AS calls,
                   COALESCE(SUM(input_tokens), 0) AS in_tok,
                   COALESCE(SUM(output_tokens), 0) AS out_tok
            FROM model_request_reservations LEFT JOIN model_request_budgets USING(request_id)
            WHERE day LIKE ?
            GROUP BY actor, model_id, day, input_rate, output_rate
            """,
            [f"{month_prefix}%"],
        ).fetchall()
    for r in rows:
        actor = str(r["actor"] or "")
        if not actor:
            continue
        rec = out.setdefault(
            actor,
            {
                "preferred_model": "",
                "unlimited_quota": False,
                "daily_calls_limit": None,
                "monthly_budget_usd": None,
                "feature_flags_raw": None,
                "team_tier": "auto",
                "today_calls": 0,
                "month_calls": 0,
                "month_cost_usd": 0.0,
            },
        )
        calls = int(r["calls"] or 0)
        cost = _estimated_ledger_cost(r)
        rec["month_calls"] += calls
        rec["month_cost_usd"] = round(rec["month_cost_usd"] + cost, 6)
        if str(r["day"] or "") == today:
            rec["today_calls"] += calls
    return out


def _settings_user(request: Request) -> str:
    username = require_auth(request)
    require_account_context(request, username)
    if request.query_params:
        raise HTTPException(422, "仅可读取当前账号的用量")
    return username


async def _settings_response(payload):
    from .team_engine import fetch_client_usage

    payload["team_usage"] = await fetch_client_usage(
        payload["username"], payload.pop("_entitlement"), payload["quota"]
    )
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@user_router.get("/model-settings")
async def api_get_user_model_settings(request: Request):
    username = _settings_user(request)
    return await _settings_response(await run_in_threadpool(get_user_model_settings_payload, username))


@user_router.put("/model-settings")
async def api_update_user_model_settings(body: UserModelPreferenceUpdateRequest, request: Request):
    username = _settings_user(request)
    verify_csrf(request)
    try:
        payload = await run_in_threadpool(save_user_preferred_model, username, body.preferred_model)
    except ValueError:
        raise HTTPException(422, "所选模型当前不可用或未配置，请刷新重试") from None
    return await _settings_response(payload)
