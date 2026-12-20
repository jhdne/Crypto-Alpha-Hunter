# config.py - V10.0 双轨独立配置中心（极速热点轨 × 真价值深挖与候选池轨 × 解耦真进化）
import copy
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
    "hot_fast_agent": _parse_model_spec(_env("HOT_FAST_MODEL"), _FAST_DEFAULT["provider"], _FAST_DEFAULT["model"]),
    "bull_agent": _parse_model_spec(_env("BULL_AGENT_MODEL"), _FAST_DEFAULT["provider"], _FAST_DEFAULT["model"]),
    "bear_agent": _parse_model_spec(_env("BEAR_AGENT_MODEL"), _FAST_DEFAULT["provider"], _FAST_DEFAULT["model"]),
    "cio_agent": _parse_model_spec(_env("CIO_AGENT_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "cio_judge": _parse_model_spec(_env("CIO_JUDGE_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "evolver_agent": _parse_model_spec(_env("EVOLVER_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "missed_alpha_agent": _parse_model_spec(_env("MISSED_ALPHA_MODEL"), _STRONG_DEFAULT["provider"], _STRONG_DEFAULT["model"]),
    "fallback": _parse_model_spec(_env("FALLBACK_LLM_MODEL"), "groq", "llama-3.3-70b-versatile"),
}

# ================= 2. 主流链白名单与存储路径 =================
ALLOWED_CHAINS = set(
    c.lower()
    for c in _env_list(
        "ALLOWED_CHAINS",
        ["solana", "base", "ethereum", "eth", "bsc", "arbitrum", "optimism", "polygon", "avax", "avalanche", "sui", "ton"],
    )
)

LOCAL_DB_PATH = "docs/alpha_db.json"
MEMORY_PATH = "docs/alpha_memory.json"
LEDGER_PATH = "docs/trade_ledger.json"

# ================= 3. V10 双轨独立参数基线（热点轨 vs 价值轨） =================
HOT_LANE_DEFAULTS = {
    "generation": 1,
    "last_evolved_at": "尚未触发回测",
    "last_evolved_total_closed": 0,
    "total_closed_ever": 0,
    "win_rate_pct": 0.0,
    "mfe_hit_rate_pct": 0.0,
    "immediate_sl_rate_pct": 0.0,
    "profit_capture_ratio": 0.0,
    "avg_roi_pct": 0.0,
    "median_roi_pct": 0.0,
    "payoff_ratio": 1.0,
    "expectancy_pct": 0.0,
    "best_generation": 1,
    "best_expectancy_pct": -999.0,
    "consecutive_degradations": 0,
    "guardrails": {
        "min_mc_wan": 8.0,
        "max_mc_wan": 500.0,
        "min_liq_wan": 1.8,
        "min_vol_1h_wan": 1.2,
        "min_vol_accel_5m": 1.4,
        "min_buy_ratio_1h": 54.0,
        "min_avg_tx_usd_1h": 25.0,
        "max_1h_pump_limit": 45.0,
        "max_24h_pump_limit": 180.0,
        "min_score_threshold": 68.0,
    },
    "exit_params": {
        "hard_sl_pct": -18.0,
        "partial_tp_trigger_pct": 40.0,
        "partial_tp_portion": 0.50,
        "breakeven_floor_pct": 3.0,
        "trailing_activate_pct": 50.0,
        "trailing_retrace_pct": 15.0,
        "max_hold_hours": 36.0,
    },
    "weights": {
        "momentum_5m_1h": 0.34,
        "buy_pressure": 0.24,
        "mc_odds": 0.16,
        "narrative_buzz": 0.16,
        "liquidity_safety": 0.10,
    },
    "best_guardrails": {},
    "best_exit_params": {},
    "best_weights": {},
    "evolution_reason": "V10.0 极速热点轨初始基线：m5/h1量价加速度 + 真实大单买盘 + 分批移动止盈。",
    "history": [],
}

VALUE_LANE_DEFAULTS = {
    "generation": 1,
    "last_evolved_at": "尚未触发回测",
    "last_evolved_total_closed": 0,
    "total_closed_ever": 0,
    "win_rate_pct": 0.0,
    "mfe_hit_rate_pct": 0.0,
    "immediate_sl_rate_pct": 0.0,
    "profit_capture_ratio": 0.0,
    "avg_roi_pct": 0.0,
    "median_roi_pct": 0.0,
    "payoff_ratio": 1.0,
    "expectancy_pct": 0.0,
    "best_generation": 1,
    "best_expectancy_pct": -999.0,
    "consecutive_degradations": 0,
    "guardrails": {
        "min_mc_wan": 50.0,
        "max_mc_wan": 8000.0,
        "min_liq_wan": 5.0,
        "min_pool_age_hours": 72.0,
        "min_fundamental_score": 65.0,
        "min_ai_score": 68.0,
        "min_score_threshold": 70.0,
    },
    "exit_params": {
        "hard_sl_pct": -25.0,
        "partial_tp_trigger_pct": 50.0,
        "partial_tp_portion": 0.40,
        "breakeven_floor_pct": 2.0,
        "trailing_activate_pct": 70.0,
        "trailing_retrace_pct": 18.0,
        "max_hold_hours": 720.0,
    },
    "weights": {
        "fundamentals": 0.38,
        "valuation_safety": 0.24,
        "track_catalyst": 0.18,
        "technical_entry": 0.20,
    },
    "best_guardrails": {},
    "best_exit_params": {},
    "best_weights": {},
    "evolution_reason": "V10.0 价值协议轨初始基线：先基本面深度评估入候选池，等4H回踩/缩量突破买点再触发。",
    "history": [],
}

WATCHLIST_CONFIG = {
    "max_items": _env_int("WATCHLIST_MAX_ITEMS", 30),
    "default_ttl_days": _env_int("WATCHLIST_TTL_DAYS", 14),
    "min_liq_usd_keep": _env_float("WATCHLIST_MIN_LIQ_USD", 35000.0),
    "tvl_drop_invalidate_pct": _env_float("WATCHLIST_TVL_DROP_PCT", -25.0),
    "pullback_min_pct": 10.0,
    "pullback_max_pct": 38.0,
    "rsi_low": 30.0,
    "rsi_high": 54.0,
    "breakout_vol_mult": 1.5,
    "max_ema20_ext_pct": 12.0,
}


def build_default_evolution_state() -> dict:
    """构造完整 V10 双轨进化状态（同时保留顶层向后兼容摘要字段，确保旧看板无缝读取）"""
    hot = copy.deepcopy(HOT_LANE_DEFAULTS)
    val = copy.deepcopy(VALUE_LANE_DEFAULTS)
    hot["best_guardrails"] = copy.deepcopy(hot["guardrails"])
    hot["best_exit_params"] = copy.deepcopy(hot["exit_params"])
    hot["best_weights"] = copy.deepcopy(hot["weights"])
    val["best_guardrails"] = copy.deepcopy(val["guardrails"])
    val["best_exit_params"] = copy.deepcopy(val["exit_params"])
    val["best_weights"] = copy.deepcopy(val["weights"])

    return {
        "schema_version": 10,
        "cohort_version": 10,
        "generation": 1,
        "last_evolved_at": "尚未触发回测",
        "last_evolved_closed_count": 0,
        "total_closed_ever": 0,
        "win_rate_pct": 0.0,
        "mfe_win_rate_pct": 0.0,
        "avg_roi_pct": 0.0,
        "payoff_ratio": 1.0,
        "expectancy_pct": 0.0,
        "total_tested": 0,
        "closed_count": 0,
        "best_pick": "暂无",
        "worst_pick": "暂无",
        "attribution_summary": "V10双轨账本已就绪（历史V8/V9样本已安全归档），等待首轮新样本结算。",
        "missed_alpha_summary": "尚未触发漏网翻倍热点(>24h币龄)复盘。",
        "best_generation": 1,
        "best_expectancy_pct": 0.0,
        "consecutive_degradations": 0,
        "guardrails": {
            "min_mc_wan": hot["guardrails"]["min_mc_wan"],
            "max_meme_mc_wan": hot["guardrails"]["max_mc_wan"],
            "max_narrative_mc_wan": val["guardrails"]["max_mc_wan"],
            "max_24h_pump_limit": hot["guardrails"]["max_24h_pump_limit"],
            "sweet_spot_24h_max": 55.0,
            "min_buy_ratio_pct": hot["guardrails"]["min_buy_ratio_1h"],
            "min_score_threshold": hot["guardrails"]["min_score_threshold"],
        },
        "weights": {
            "early_timing": 0.28,
            "buy_pressure": 0.24,
            "mc_odds": 0.18,
            "track_heat": 0.18,
            "fundamentals": 0.12,
        },
        "best_guardrails": {},
        "best_weights": {},
        "history": [],
        "evolution_reason": "V10.0 双轨独立引擎已启用：极速热点(m5/h1加速度) + 价值深挖候选池(4H结构买点) + 持久化账本真进化。",
        "tactical_rules": [
            "【热点轨护栏】市值$8W~$500W，5m成交额加速>=1.4x，1h买盘>=54%，单笔均额>=$25防刷单。",
            "【价值轨+候选池】仅链上DEX中小市值真协议($50W~$8000W)，先深评基本面，买点未到入候选池等4H回踩/突破。",
            "【分批移动止盈】热点轨+40%止盈半仓并保本，+50%起15%回撤追踪；价值轨+50%止盈4成，+70%起18%回撤追踪。",
        ],
        "lanes": {
            "hot": hot,
            "value": val,
        },
    }


DEFAULT_EVOLUTION_STATE = build_default_evolution_state()

# ================= 4. 调度、移动止盈与门控进化参数 =================
SCAN_INTERVAL_MINUTES = _env_int("SCAN_INTERVAL_MINUTES", 10)
TRACK_INTERVAL_MINUTES = _env_int("TRACK_INTERVAL_MINUTES", 180)
EVOLVE_INTERVAL_MINUTES = _env_int("EVOLVE_INTERVAL_MINUTES", 60)
MISSED_ALPHA_INTERVAL_MINUTES = _env_int("MISSED_ALPHA_INTERVAL_MINUTES", 360)
MAX_HOLD_HOURS = _env_float("MAX_HOLD_HOURS", 36.0)
MIN_MATURITY_HOURS = _env_float("MIN_MATURITY_HOURS", 2.0)

MIN_NEW_CLOSED_FOR_EVOLVE = _env_int("MIN_NEW_CLOSED_FOR_EVOLVE", 5)
MIN_NEW_CLOSED_VALUE_EVOLVE = _env_int("MIN_NEW_CLOSED_VALUE_EVOLVE", 3)
EVOLVE_ROLLING_WINDOW = _env_int("EVOLVE_ROLLING_WINDOW", 40)
TRAILING_BREAKEVEN_TRIGGER_PCT = _env_float("TRAILING_BREAKEVEN_TRIGGER_PCT", 40.0)
TRAILING_STOP_TRIGGER_PCT = _env_float("TRAILING_STOP_TRIGGER_PCT", 50.0)
TRAILING_STOP_RETRACE_PCT = _env_float("TRAILING_STOP_RETRACE_PCT", 15.0)
EXPLORATION_SLOT_COUNT = _env_int("EXPLORATION_SLOT_COUNT", 1)

# ================= 5. 可插拔 X / 社交检索配置（优先 Tavily，兼容可选 X Key） =================
TWITTERAPI_IO_KEY = _env("TWITTERAPI_IO_KEY")
X_BEARER_TOKEN = _env("X_BEARER_TOKEN")
GITHUB_TOKEN = _env("GITHUB_TOKEN")

DEFAULT_X_KOL_HANDLES = [
    "aixbt_agent",
    "Defi0xJeff",
    "0xPrismatic",
    "HighCoinviction",
    "shawmakesmagic",
    "aeyakovenko",
    "VitalikButerin",
    "S4mmyEth",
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
