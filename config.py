# config.py - V9.0 统一配置中心（多模型分级路由 + 可插拔X引擎 + 门控进化护栏 + GitHub/cron-job兼容）
import os


def _env(key, default=""):
    val = os.getenv(key, default)
    return val.strip() if isinstance(val, str) else default


def _env_float(key, default):
    try:
        v = _env(key)
        return float(v) if v != "" else float(default)
    except Exception:
        return float(default)


def _env_int(key, default):
    try:
        v = _env(key)
        return int(float(v)) if v != "" else int(default)
    except Exception:
        return int(default)


def _env_list(key, default_list):
    raw = _env(key)
    if not raw:
        return list(default_list)
    return [x.strip() for x in raw.split(",") if x.strip()]


# ================= 1. 大模型配置中心（多厂商 / 聚合网关 / 自定义兼容接口） =================
LLM_API_KEYS = {
    "glm": _env("GLM_API_KEY") or _env("ZHIPU_API_KEY"),
    "groq": _env("GROQ_API_KEY"),
    "deepseek": _env("DEEPSEEK_API_KEY"),
    "openai": _env("OPENAI_API_KEY"),
    "openrouter": _env("OPENROUTER_API_KEY"),
    "gemini": _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY"),
    "anthropic": _env("ANTHROPIC_API_KEY"),
    "siliconflow": _env("SILICONFLOW_API_KEY"),
    "qwen": _env("QWEN_API_KEY") or _env("DASHSCOPE_API_KEY"),
    "xai": _env("XAI_API_KEY"),
    "custom": _env("CUSTOM_LLM_API_KEY"),
}

LLM_ENDPOINTS = {
    "glm": _env("GLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4/chat/completions"),
    "groq": _env("GROQ_BASE_URL", "https://api.groq.com/openai/v1/chat/completions"),
    "deepseek": _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com/chat/completions"),
    "openai": _env("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions"),
    "openrouter": _env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1/chat/completions"),
    "gemini": _env("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"),
    "anthropic": _env("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1/messages"),
    "siliconflow": _env("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1/chat/completions"),
    "qwen": _env("QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"),
    "xai": _env("XAI_BASE_URL", "https://api.x.ai/v1/chat/completions"),
    "custom": _env("CUSTOM_LLM_BASE_URL"),
}

LLM_DEFAULT_MODELS = {
    "glm": "glm-4-flash",
    "groq": "llama-3.3-70b-versatile",
    "deepseek": "deepseek-chat",
    "openai": "gpt-4o-mini",
    "openrouter": "deepseek/deepseek-chat",
    "gemini": "gemini-2.5-flash",
    "anthropic": "claude-3-5-sonnet-latest",
    "siliconflow": "deepseek-ai/DeepSeek-V3",
    "qwen": "qwen-plus",
    "xai": "grok-2-latest",
    "custom": _env("CUSTOM_LLM_MODEL", "gpt-4o-mini"),
}


def _parse_model_spec(env_val: str, default_provider: str, default_model: str) -> dict:
    """支持通过环境变量 `provider:model` 或纯 `model` 覆写角色路由"""
    raw = (env_val or "").strip()
    if not raw:
        return {"provider": default_provider, "model": default_model}
    if ":" in raw:
        prov, mod = raw.split(":", 1)
        prov = prov.strip().lower()
        mod = mod.strip()
        if prov and mod:
            return {"provider": prov, "model": mod}
    return {"provider": default_provider, "model": raw}


_FAST_DEFAULT = _parse_model_spec(_env("FAST_LLM_MODEL"), "glm", "glm-4-flash")
_STRONG_DEFAULT = _parse_model_spec(_env("STRONG_LLM_MODEL"), "deepseek", "deepseek-chat")

AGENT_MODEL_ROUTING = {
    "default": _FAST_DEFAULT,
    "macro_analyst": _parse_model_spec(_env("MACRO_ANALYST_MODEL"), _FAST_DEFAULT["provider"], _FAST_DEFAULT["model"]),
    "bull_agent": _parse_model_spec(_env("BULL_AGENT_MODEL"), _FAST_DEFAULT["provider"], _FAST_DEFAULT["model"]),
    "bear_agent": _parse_model_spec(_env("BEAR_AGENT_MODEL"), _FAST_DEFAULT["provider"], _FAST_DEFAULT["model"]),
    "cio_agent": _parse_model_spec(_env("CIO_AGENT_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "cio_judge": _parse_model_spec(_env("CIO_JUDGE_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "evolver_agent": _parse_model_spec(_env("EVOLVER_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "missed_alpha_agent": _parse_model_spec(_env("MISSED_ALPHA_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "fallback": _parse_model_spec(_env("FALLBACK_LLM_MODEL"), "groq", "llama-3.3-70b-versatile"),
}

# ================= 2. 链白名单与双轨风控参数 =================
ALLOWED_CHAINS = set(
    c.lower()
    for c in _env_list(
        "ALLOWED_CHAINS",
        ["solana", "base", "ethereum", "eth", "bsc", "arbitrum", "optimism", "polygon", "avax", "avalanche", "sui", "ton"],
    )
)

# ================= 3. 进化默认基因参数（V9.0: 门控进化 + 移动止盈 + 影子回测 + Reflexion） =================
DEFAULT_EVOLUTION_STATE = {
    "schema_version": 9,
    "generation": 1,
    "last_evolved_at": "尚未触发回测",
    "last_evolved_closed_count": 0,
    "win_rate_pct": 0.0,
    "mfe_win_rate_pct": 0.0,
    "avg_roi_pct": 0.0,
    "payoff_ratio": 1.0,
    "expectancy_pct": 0.0,
    "total_tested": 0,
    "closed_count": 0,
    "best_pick": "暂无",
    "worst_pick": "暂无",
    "attribution_summary": "等待首轮实盘样本积累后生成策略归因。",
    "missed_alpha_summary": "尚未触发漏网翻倍热点(>24h币龄)复盘。",
    "best_generation": 1,
    "best_expectancy_pct": 0.0,
    "consecutive_degradations": 0,
    "guardrails": {
        "min_mc_wan": 8.0,
        "max_meme_mc_wan": 500.0,
        "max_narrative_mc_wan": 5000.0,
        "max_24h_pump_limit": 120.0,
        "sweet_spot_24h_max": 48.0,
        "min_buy_ratio_pct": 53.0,
        "min_score_threshold": 68.0,
    },
    "weights": {
        "early_timing": 0.28,
        "buy_pressure": 0.24,
        "mc_odds": 0.18,
        "track_heat": 0.18,
        "fundamentals": 0.12,
    },
    "best_guardrails": {
        "min_mc_wan": 8.0,
        "max_meme_mc_wan": 500.0,
        "max_narrative_mc_wan": 5000.0,
        "max_24h_pump_limit": 120.0,
        "sweet_spot_24h_max": 48.0,
        "min_buy_ratio_pct": 53.0,
        "min_score_threshold": 68.0,
    },
    "best_weights": {
        "early_timing": 0.28,
        "buy_pressure": 0.24,
        "mc_odds": 0.18,
        "track_heat": 0.18,
        "fundamentals": 0.12,
    },
    "history": [],
    "evolution_reason": "V9.0 进化基因：X热点优先信号链 + 价值基本面深挖双轨 + 门控进化 + 移动止盈 + 影子回测Playbook。",
    "tactical_rules": [
        "【主流链双轨过滤】仅聚焦 Solana/Base/ETH/BSC/Sui 等高流动性主链；Meme聚焦$8万~$500万，真价值协议放宽至$100万~$5000万。",
        "【X心智与链上共振】优先放行 X 独立高质量账号热议且链上买盘放量、安全审计通过的早期标的；审计超时默认拦截微盘土狗。",
        "【移动止盈保护利润】浮盈达+35%抬升保本止损，达+60%启动15%回撤移动止盈，避免大幅利润回吐。",
    ],
}

# ================= 4. 调度、移动止盈与门控进化参数 =================
SCAN_INTERVAL_MINUTES = _env_int("SCAN_INTERVAL_MINUTES", 10)
TRACK_INTERVAL_MINUTES = _env_int("TRACK_INTERVAL_MINUTES", 180)
EVOLVE_INTERVAL_MINUTES = _env_int("EVOLVE_INTERVAL_MINUTES", 60)
MISSED_ALPHA_INTERVAL_MINUTES = _env_int("MISSED_ALPHA_INTERVAL_MINUTES", 360)
MAX_HOLD_HOURS = _env_float("MAX_HOLD_HOURS", 72.0)
MIN_MATURITY_HOURS = _env_float("MIN_MATURITY_HOURS", 2.0)

MIN_NEW_CLOSED_FOR_EVOLVE = _env_int("MIN_NEW_CLOSED_FOR_EVOLVE", 5)
EVOLVE_ROLLING_WINDOW = _env_int("EVOLVE_ROLLING_WINDOW", 40)
TRAILING_BREAKEVEN_TRIGGER_PCT = _env_float("TRAILING_BREAKEVEN_TRIGGER_PCT", 35.0)
TRAILING_STOP_TRIGGER_PCT = _env_float("TRAILING_STOP_TRIGGER_PCT", 60.0)
TRAILING_STOP_RETRACE_PCT = _env_float("TRAILING_STOP_RETRACE_PCT", 15.0)
EXPLORATION_SLOT_COUNT = _env_int("EXPLORATION_SLOT_COUNT", 1)

# ================= 5. 可插拔 X (Twitter) 混合接入配置（有 Key 用实时 API，无 Key 自动降级） =================
TWITTERAPI_IO_KEY = _env("TWITTERAPI_IO_KEY")
X_BEARER_TOKEN = _env("X_BEARER_TOKEN")
GITHUB_TOKEN = _env("GITHUB_TOKEN")

DEFAULT_X_KOL_HANDLES = [
    # Tier 1: 研究员 / AI Agent / 生态核心建设者
    "aixbt_agent",
    "Defi0xJeff",
    "0xPrismatic",
    "HighCoinviction",
    "shawmakesmagic",
    "aeyakovenko",
    "VitalikButerin",
    "S4mmyEth",
    # Tier 2: 链上 Alpha / 叙事与聪明钱雷达
    "lookonchain",
    "embercn",
    "ai_9684xtpa",
    "spotonchain",
    "cookiedotfun",
    "_kaitoai",
]
X_KOL_HANDLES = _env_list("X_KOL_HANDLES", DEFAULT_X_KOL_HANDLES)

DEFAULT_NITTER_RSS_BASES = [
    "https://rsshub.app/twitter/user",
    "https://nitter.poast.org",
    "https://xcancel.com",
]
NITTER_RSS_BASES = _env_list("NITTER_RSS_BASES", DEFAULT_NITTER_RSS_BASES)

# ================= 6. 飞书与外部数据源密钥 =================
FEISHU_APP_ID = _env("FEISHU_APP_ID")
FEISHU_APP_SECRET = _env("FEISHU_APP_SECRET")
FEISHU_APP_TOKEN = _env("FEISHU_APP_TOKEN")

TABLE_ID_CONFIG = _env("TABLE_ID_CONFIG")
TABLE_ID_RADAR = _env("TABLE_ID_RADAR")
TABLE_ID_ALPHA = _env("TABLE_ID_ALPHA")

FEISHU_URL = _env("FEISHU_URL", "https://feishu.cn")
FEISHU_DASHBOARD_URL = _env("FEISHU_DASHBOARD_URL") or FEISHU_URL
_raw_webhook = _env("FEISHU_WEBHOOK_URL")
if not _raw_webhook and "/open-apis/bot/v2/hook/" in FEISHU_URL:
    _raw_webhook = FEISHU_URL
FEISHU_WEBHOOK_URL = _raw_webhook

COINGECKO_API_KEY = _env("COINGECKO_API_KEY")
TAVILY_API_KEY = _env("TAVILY_API_KEY")
