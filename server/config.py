"""Prism — 应用配置"""

import contextlib
import os
import secrets
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ── 目录 ──
DATA_DIR = Path(os.environ.get("STOCK_DATA_DIR", PROJECT_ROOT / "data"))
with contextlib.suppress(OSError):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATE_DIR = PROJECT_ROOT / "templates"
STATIC_DIR = PROJECT_ROOT / "static"

# ── 密钥（持久化到 data/，不会进 git） ──
SECRET_KEY_FILE = DATA_DIR / "secret_key"
SECRET_KEY = None
with contextlib.suppress(OSError):
    if SECRET_KEY_FILE.exists():
        SECRET_KEY = SECRET_KEY_FILE.read_text().strip()
    else:
        SECRET_KEY = secrets.token_hex(32)
        SECRET_KEY_FILE.write_text(SECRET_KEY)
        # Restrict permissions: only the owner can read the secret. This
        # is best-effort on POSIX; ignored on Windows. In containers,
        # run as a non-root user so the file isn't world-readable.
        os.chmod(SECRET_KEY_FILE, 0o600)
if SECRET_KEY is None:
    SECRET_KEY = secrets.token_hex(32)

# ── LLM API Keys（每个平台独立配置）──
# 旧 LLM_API_KEY 仅兼容原有 DeepSeek 配置，不跨提供方继承凭证。
_LEGACY_KEY = os.environ.get("LLM_API_KEY", "")
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", _LEGACY_KEY)
MINIMAX_API_KEY = os.environ.get("MINIMAX_API_KEY", "")
MINIMAX_CN_API_KEY = os.environ.get("MINIMAX_CN_API_KEY", "")
KIMI_API_KEY = os.environ.get("KIMI_API_KEY", "")
GLM_API_KEY = os.environ.get("GLM_API_KEY", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")

# ── 模型列表 ──
# 每个模型需配置：明确的 HTTP 协议、提供方端点和 model ID
# name 是前端显示的标签
# api_key 按提供方独立配置；仅 DeepSeek 保留旧通用变量兼容。
MODELS = {
    # ── DeepSeek ──
    "deepseek-v4": {
        "name": "DeepSeek V4 Pro",
        "base_url": "https://api.deepseek.com/anthropic",
        "api_key": DEEPSEEK_API_KEY,
        "model": "deepseek-v4-pro",
    },
    "deepseek-v4-flash": {
        "name": "DeepSeek V4 Flash",
        "base_url": "https://api.deepseek.com/anthropic",
        "api_key": DEEPSEEK_API_KEY,
        "model": "deepseek-v4-flash",
    },
    "deepseek-flash": {
        "name": "DeepSeek V4.1 Flash（极速低耗）",
        "base_url": "https://api.deepseek.com/anthropic",
        "api_key": DEEPSEEK_API_KEY,
        "model": "deepseek-flash",
    },
    # ── MiniMax (Anthropic 兼容端点) ──
    "minimax-m3": {
        "name": "MiniMax M3",
        "base_url": "https://api.minimax.io/anthropic/v1/",
        "api_key": MINIMAX_API_KEY,
        "model": "MiniMax-M3",
    },
    "minimax-m3.1-flash": {
        "name": "MiniMax M3.1 Flash",
        "base_url": "https://api.minimax.io/anthropic/v1/",
        "api_key": MINIMAX_API_KEY,
        "model": "MiniMax-M3.1-Flash",
    },
    "minimax-m2.7": {
        "name": "MiniMax M2.7",
        "base_url": "https://api.minimax.io/anthropic/v1/",
        "api_key": MINIMAX_API_KEY,
        "model": "MiniMax-M2.7",
    },
    "minimax-m2.7-fast": {
        "name": "MiniMax M2.7 Fast",
        "base_url": "https://api.minimax.io/anthropic/v1/",
        "api_key": MINIMAX_API_KEY,
        "model": "MiniMax-M2.7-highspeed",
    },
    # Explicit opt-in: no guessed model, inherited key or provider fallback.
    "minimax-cn-m3": {
        "name": "MiniMax M3（国内）",
        "base_url": "https://api.minimax.cn/anthropic/v1/",
        "api_key": MINIMAX_CN_API_KEY,
        "model": "MiniMax-M3",
        # Per-model agent budgets measured on 2026-11-23 against MiniMax-M3 on the
        # CN Anthropic-compatible endpoint (not guessed):
        # - The model accepts up to 524288 output tokens per request (1M is
        #   rejected with error 2013); Prism's provider layer already caps
        #   max_tokens at 65536, so 8192/16384 stay far inside both limits.
        # - Measured throughput is ~90 output tokens/second with clean
        #   stop_reason=max_tokens truncation, so a 16384-token wrap-up report is
        #   ~180 s worst case, inside the 600 s wall clock.
        # - Model calls 12: production baseline run 769bf43f spent all 10 calls
        #   and needed the forced final calls for report + source upgrade, so the
        #   claim pass and semantic review had no room. DeepSeek runs use <= 11.
        # - Tool calls 24: the same baseline used 16 of 20; concluding starts at
        #   tool_calls - 2, so 24 removes that early wrap-up trigger.
        # - 8192 output per call: MiniMax wrote a ~4900-token claim-registration
        #   turn, and a non-wrap-up claim pass is bounded by this budget.
        # Anything not named here keeps the global Limits default (DeepSeek and
        # every other catalog entry are untouched).
        "limits": {
            "model_calls": 12,
            "tool_calls": 24,
            "output_tokens_per_call": 8192,
            "wall_seconds": 600,
            "wrap_up_output_tokens": 16384,
        },
    },
    "minimax-cn-m3.1-flash": {
        "name": "MiniMax M3.1 Flash（国内极速）",
        "base_url": "https://api.minimax.cn/anthropic/v1/",
        "api_key": MINIMAX_CN_API_KEY,
        "model": "MiniMax-M3.1-Flash",
    },
    # ── Moonshot Kimi (Anthropic 兼容端点) ──
    "kimi-k2.5": {
        "name": "Kimi K2.5",
        "base_url": "https://api.moonshot.cn/anthropic",
        "api_key": KIMI_API_KEY,
        "model": "kimi-k2.5",
    },
    "kimi-k3": {
        "name": "Kimi K3 旗舰",
        "base_url": "https://api.moonshot.cn/anthropic",
        "api_key": KIMI_API_KEY,
        "model": "kimi-k3",
    },
    # ── 智谱 BigModel GLM (Anthropic 兼容端点) ──
    "glm-5": {
        "name": "智谱 GLM-5 旗舰",
        "base_url": "https://open.bigmodel.cn/api/anthropic",
        "api_key": GLM_API_KEY,
        "model": "glm-5",
    },
    "glm-4.7": {
        "name": "智谱 GLM-4.7",
        "base_url": "https://open.bigmodel.cn/api/anthropic",
        "api_key": GLM_API_KEY,
        "model": "glm-4.7",
    },
    # ── Anthropic Claude 官方 ──
    "claude-sonnet-5-5": {
        "name": "Claude Sonnet 5.5",
        "base_url": "https://api.anthropic.com/v1",
        "api_key": ANTHROPIC_API_KEY,
        "model": "claude-sonnet-5-5",
    },
    "claude-opus-5-5": {
        "name": "Claude Opus 5.5",
        "base_url": "https://api.anthropic.com/v1",
        "api_key": ANTHROPIC_API_KEY,
        "model": "claude-opus-5-5",
    },
    "claude-haiku-5-5": {
        "name": "Claude Haiku 5.5",
        "base_url": "https://api.anthropic.com/v1",
        "api_key": ANTHROPIC_API_KEY,
        "model": "claude-haiku-5-5",
    },
    # ── Google Gemini 官方 (兼容 AI Studio / Ultra 赠金 Key) ──
    "gemini-3.8-flash": {
        "name": "Gemini 3.8 Flash",
        "protocol": "gemini_generate_content",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key": GEMINI_API_KEY,
        "model": "gemini-3.8-flash",
    },
    "gemini-3.5-pro": {
        "name": "Gemini 3.5 Pro",
        "protocol": "gemini_generate_content",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key": GEMINI_API_KEY,
        "model": "gemini-3.5-pro",
    },
    "gemini-3.5-flash-lite": {
        "name": "Gemini 3.5 Flash-Lite",
        "protocol": "gemini_generate_content",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "api_key": GEMINI_API_KEY,
        "model": "gemini-3.5-flash-lite",
    },
    # ── OpenAI 官方 ──
    "openai": {
        "name": "OpenAI GPT",
        "protocol": "openai_responses",
        "base_url": "https://api.openai.com/v1",
        "api_key": OPENAI_API_KEY,
        "model": os.environ.get("OPENAI_MODEL", ""),
    },
}
_PREFERRED_MODEL = os.environ.get("PRISM_DEFAULT_MODEL", "minimax-m3")
DEFAULT_MODEL = next(
    (
        key
        for key in [_PREFERRED_MODEL, *MODELS]
        if key in MODELS and MODELS[key].get("api_key") and MODELS[key].get("model")
    ),
    "minimax-m3",
)

# ── 速率限制 ──
RATE_CHAT_PER_MIN = int(os.environ.get("RATE_CHAT_PER_MIN", "20"))
RATE_LOGIN_PER_MIN = int(os.environ.get("RATE_LOGIN_PER_MIN", "10"))
RATE_EXPLAIN_PER_MIN = int(os.environ.get("RATE_EXPLAIN_PER_MIN", "10"))
CHAT_STREAM_HEARTBEAT_SECONDS = int(os.environ.get("PRISM_CHAT_STREAM_HEARTBEAT", "20"))
CHAT_STREAM_IDLE_TIMEOUT_SECONDS = int(os.environ.get("PRISM_CHAT_STREAM_IDLE_TIMEOUT", "300"))

RESEARCH_SOURCE_HOSTS = tuple(
    h.strip().lower() for h in os.environ.get("PRISM_RESEARCH_SOURCE_HOSTS", "").split(",") if h.strip()
)

# ── Admin ──
# Comma-separated list of admin usernames (e.g. "admin,alice").
# Default is strict: only ADMIN_USER (or "admin" when unset) can access
# the management console unless ADMIN_USERS explicitly overrides it.
_DEFAULT_ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
_ADMIN_RAW = os.environ.get("ADMIN_USERS", _DEFAULT_ADMIN_USER)
ADMIN_USERS = {u.strip() for u in _ADMIN_RAW.split(",") if u.strip()}

# ── SQLite ──
SQLITE_MMAP_SIZE = int(os.environ.get("PRISM_SQLITE_MMAP_SIZE", "268435456"))  # 256 MiB

# ── Cookie 安全 ──
# secure=True 要求 HTTPS 才会发送 cookie。生产环境必须开启。
# COOKIE_SAMESITE 默认为 "strict"（最强 CSRF 防护）。开发环境可设 "lax"。
COOKIE_SECURE = os.environ.get("PRISM_COOKIE_SECURE", "0").lower() in ("1", "true", "yes")
COOKIE_SAMESITE = os.environ.get("PRISM_COOKIE_SAMESITE", "strict").lower()
# CSRF 防护 — 状态变更请求必须带 X-Requested-With: XMLHttpRequest 头。
# 浏览器跨站请求不会自动加这个头，所以可以有效阻断 CSRF。
CSRF_REQUIRED_HEADER = "X-Requested-With"
CSRF_HEADER_VALUE = "XMLHttpRequest"

# ── 允许的源（CSRF Origin 校验）──
# 留空表示不做 Origin 校验（仅靠 samesite + X-Requested-With）。
# 部署时建议填具体域名，如 "https://prism.example.com,https://www.example.com"
ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("PRISM_ALLOWED_ORIGINS", "").split(",") if o.strip()]

# ── CORS ──
# Same-origin deployments don't need CORS, but enable it here for
# reverse-proxy frontends and development with a separate origin.
# PRISM_CORS_ORIGINS is a comma-separated list of allowed origins;
# empty disables CORS (the browser will block cross-origin requests).
CORS_ORIGINS = [o.strip() for o in os.environ.get("PRISM_CORS_ORIGINS", "").split(",") if o.strip()]
CORS_ALLOW_CREDENTIALS = os.environ.get("PRISM_CORS_CREDENTIALS", "0").lower() in ("1", "true", "yes")

# ── 日志 ──
LOG_FILE = os.environ.get("STOCK_LOG_FILE", str(PROJECT_ROOT / "app.log"))

# ── 行情数据源 ──
# 逗号分隔的 provider 优先级队列，缺包的 provider 自动跳过。
# akshare 在前：实测它在当前部署网络里最稳（走 sina，hq/finance.sina
# 均可达，且能穿透本地代理）；baostock 的自有 TCP 端口 baostock.com:10087
# 在本机被拦，作为兜底，待其可达时自动顶上。
# 链路对单个 provider 的任意异常都做 failover，故顺序只影响首试延迟。
MARKET_PROVIDERS = [
    p.strip()
    for p in os.environ.get("PRISM_MARKET_PROVIDERS", "tencent,akshare,baostock").split(",")
    if p.strip()
]
# 各数据类型的 TTL（秒）。QUOTE 短、KLINE 中、FUNDAMENTALS 长。
QUOTE_TTL = int(os.environ.get("PRISM_QUOTE_TTL", "60"))
KLINE_TTL = int(os.environ.get("PRISM_KLINE_TTL", "300"))
FUNDAMENTALS_TTL = int(os.environ.get("PRISM_FUNDAMENTALS_TTL", "86400"))
# Provider 失败后的失败缓存窗口（秒），避免反复重试死掉的源。
PROVIDER_FAIL_CACHE_SECONDS = int(os.environ.get("PRISM_PROVIDER_FAIL_CACHE", "30"))
# Provider 单次调用超时（秒）。
AKSHARE_TIMEOUT = int(os.environ.get("PRISM_AKSHARE_TIMEOUT", "10"))
BAOSTOCK_TIMEOUT = int(os.environ.get("PRISM_BAOSTOCK_TIMEOUT", "10"))

# The stdio bridge may only call this same Prism server over numeric loopback.
CAPABILITY_INTERNAL_URL = os.environ.get("PRISM_INTERNAL_API_URL", "http://127.0.0.1:8088").rstrip("/")
CAPABILITY_TOKEN_TTL = max(60, min(3600, int(os.environ.get("PRISM_CAPABILITY_TOKEN_TTL", "1800"))))

# Optional external multi-seat advisory engine (disabled unless configured).
TEAM_ENGINE_URL = os.environ.get("PRISM_TEAM_ENGINE_URL", "").strip().rstrip("/")
TEAM_ENGINE_SECRET = os.environ.get("PRISM_TEAM_ENGINE_SECRET", "").strip()
TEAM_ENGINE_TIMEOUT_SECONDS = float(os.environ.get("PRISM_TEAM_ENGINE_TIMEOUT", "45"))

# Operator-supplied label only; never treated as proof of production deployment.
_OPERATIONS_ENVIRONMENT = os.environ.get("PRISM_ENVIRONMENT", "unknown").lower()
OPERATIONS_ENVIRONMENT = (
    _OPERATIONS_ENVIRONMENT if _OPERATIONS_ENVIRONMENT in {"local", "staging", "production"} else "unknown"
)
