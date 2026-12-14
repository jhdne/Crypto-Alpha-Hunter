# llm_engine.py - V9.0 多协议大模型引擎（多厂商/网关/自定义接口 + X心智与Reflexion投委会）
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time
import requests
from config import (
    LLM_API_KEYS,
    LLM_ENDPOINTS,
    LLM_DEFAULT_MODELS,
    AGENT_MODEL_ROUTING,
    DEFAULT_EVOLUTION_STATE,
)
from logger import get_logger

log = get_logger("llm_engine")
_SESSION = requests.Session()

# 节点级健康度熔断（单轮连续失败 >= 2 次则本轮跳过，避免重复卡死超时）
_FAILED_NODE_COUNTS = {}
_LAST_LLM_META = {"provider": "", "model": ""}


def reset_circuit_breaker():
    _FAILED_NODE_COUNTS.clear()


def get_last_llm_meta() -> dict:
    return dict(_LAST_LLM_META)


def has_any_llm_key() -> bool:
    if any(bool(v) for v in LLM_API_KEYS.values()):
        return True
    if LLM_ENDPOINTS.get("custom"):
        return True
    return False


def _is_reasoning_model(model_name: str) -> bool:
    m = (model_name or "").lower()
    return any(tok in m for tok in ("reasoner", "o1", "o3", "o4", "r1", "thinking"))


def _build_candidate_chain(agent_role: str) -> list:
    route = AGENT_MODEL_ROUTING.get(
        agent_role,
        AGENT_MODEL_ROUTING.get("default", {"provider": "glm", "model": "glm-4-flash"}),
    )
    fallback_route = AGENT_MODEL_ROUTING.get(
        "fallback", {"provider": "groq", "model": "llama-3.3-70b-versatile"}
    )

    raw_candidates = [
        (route.get("provider"), route.get("model")),
        (
            route.get("fallback_provider", fallback_route.get("provider", "groq")),
            route.get("fallback_model", fallback_route.get("model", "llama-3.3-70b-versatile")),
        ),
        ("deepseek", LLM_DEFAULT_MODELS.get("deepseek", "deepseek-chat")),
        ("openrouter", LLM_DEFAULT_MODELS.get("openrouter", "deepseek/deepseek-chat")),
        ("gemini", LLM_DEFAULT_MODELS.get("gemini", "gemini-2.5-flash")),
        ("anthropic", LLM_DEFAULT_MODELS.get("anthropic", "claude-3-5-sonnet-latest")),
        ("openai", LLM_DEFAULT_MODELS.get("openai", "gpt-4o-mini")),
        ("glm", LLM_DEFAULT_MODELS.get("glm", "glm-4-flash")),
        ("groq", LLM_DEFAULT_MODELS.get("groq", "llama-3.3-70b-versatile")),
        ("siliconflow", LLM_DEFAULT_MODELS.get("siliconflow", "deepseek-ai/DeepSeek-V3")),
        ("qwen", LLM_DEFAULT_MODELS.get("qwen", "qwen-plus")),
        ("xai", LLM_DEFAULT_MODELS.get("xai", "grok-2-latest")),
        ("custom", LLM_DEFAULT_MODELS.get("custom", "gpt-4o-mini")),
    ]

    seen = set()
    ordered = []
    for prov, mod in raw_candidates:
        if not prov or not mod or (prov, mod) in seen:
            continue
        seen.add((prov, mod))
        endpoint = LLM_ENDPOINTS.get(prov)
        api_key = LLM_API_KEYS.get(prov)
        if prov == "custom":
            if endpoint:
                ordered.append((prov, mod))
        elif api_key and endpoint:
            ordered.append((prov, mod))
    return ordered


def _invoke_openai_compatible(
    provider: str,
    endpoint: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    json_mode: bool,
    timeout_s: int,
):
    url = endpoint.rstrip("/")
    if provider == "custom" and not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/Crypto-Alpha-Hunter"
        headers["X-Title"] = "Crypto-Alpha-Hunter"

    reasoning = _is_reasoning_model(model)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 4096 if reasoning else 1500,
    }
    if not reasoning:
        payload["temperature"] = temperature
    if json_mode and not reasoning:
        payload["response_format"] = {"type": "json_object"}

    resp = _SESSION.post(url, headers=headers, json=payload, timeout=timeout_s)
    if resp.status_code == 400 and "response_format" in payload:
        payload.pop("response_format", None)
        resp = _SESSION.post(url, headers=headers, json=payload, timeout=timeout_s)
    return resp


def _invoke_gemini_native(
    endpoint: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    json_mode: bool,
    timeout_s: int,
):
    base = endpoint.rstrip("/")
    url = f"{base}/models/{model}:generateContent?key={api_key}"
    gen_cfg = {
        "temperature": temperature,
        "maxOutputTokens": 4096 if _is_reasoning_model(model) else 1500,
    }
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"

    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": gen_cfg,
    }
    resp = _SESSION.post(url, headers={"Content-Type": "application/json"}, json=payload, timeout=timeout_s)
    return resp


def _invoke_anthropic_native(
    endpoint: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    timeout_s: int,
):
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
        "max_tokens": 2048,
        "temperature": temperature,
    }
    return _SESSION.post(endpoint, headers=headers, json=payload, timeout=timeout_s)


def _extract_response_text(provider: str, resp_json: dict) -> str:
    if provider == "gemini":
        cands = resp_json.get("candidates") or []
        if cands:
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            texts = [str(p.get("text") or "") for p in parts if isinstance(p, dict)]
            return "\n".join(t for t in texts if t).strip()
        return ""
    if provider == "anthropic":
        blocks = resp_json.get("content") or []
        texts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(t for t in texts if t).strip()
    return str(resp_json.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()


def call_llm(
    agent_role: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.3,
    max_retries: int = 2,
    json_mode: bool = False,
) -> str:
    """
    通用多模型调用与自动故障转移引擎（支持 OpenAI 兼容协议 + Gemini/Anthropic 原生协议 + 节点熔断）。
    """
    ordered_candidates = _build_candidate_chain(agent_role)
    if not ordered_candidates:
        log.warning("[%s] 未检测到任何已配置的 LLM API Key，启用本地量化兜底。", agent_role)
        return ""

    for provider, model in ordered_candidates:
        node_key = (provider, model)
        if _FAILED_NODE_COUNTS.get(node_key, 0) >= 2:
            continue

        api_key = LLM_API_KEYS.get(provider, "")
        endpoint = LLM_ENDPOINTS.get(provider, "")
        if not endpoint:
            continue

        timeout_s = 40 if _is_reasoning_model(model) else 25
        for attempt in range(max_retries):
            try:
                if provider == "gemini":
                    resp = _invoke_gemini_native(endpoint, api_key, model, system_prompt, user_prompt, temperature, json_mode, timeout_s)
                elif provider == "anthropic":
                    resp = _invoke_anthropic_native(endpoint, api_key, model, system_prompt, user_prompt, temperature, timeout_s)
                else:
                    resp = _invoke_openai_compatible(provider, endpoint, api_key, model, system_prompt, user_prompt, temperature, json_mode, timeout_s)

                if resp.status_code == 200:
                    content = _extract_response_text(provider, resp.json())
                    if content:
                        _FAILED_NODE_COUNTS[node_key] = 0
                        _LAST_LLM_META["provider"] = provider
                        _LAST_LLM_META["model"] = model
                        return content
                elif resp.status_code == 429:
                    wait_s = 1.5 * (attempt + 1)
                    log.warning("[%s] %s/%s 触发限流(429)，%.1fs 后重试", agent_role, provider, model, wait_s)
                    time.sleep(wait_s)
                elif resp.status_code in (401, 403):
                    log.warning("[%s] %s/%s 鉴权失败(%s)，已熔断", agent_role, provider, model, resp.status_code)
                    _FAILED_NODE_COUNTS[node_key] = 99
                    break
                else:
                    log.warning("[%s] %s/%s 返回状态码 %s", agent_role, provider, model, resp.status_code)
                    _FAILED_NODE_COUNTS[node_key] = _FAILED_NODE_COUNTS.get(node_key, 0) + 1
                    break
            except Exception as e:
                log.warning("[%s] 调用 %s/%s 异常 (第%d次): %s", agent_role, provider, model, attempt + 1, e)
                _FAILED_NODE_COUNTS[node_key] = _FAILED_NODE_COUNTS.get(node_key, 0) + 1
                time.sleep(1)

    return ""


def ask_ai(
    prompt: str,
    system_prompt: str = "你是一个专业的Web3加密投研分析师，请严格按要求格式输出。",
    agent_role: str = "macro_analyst",
    temperature: float = 0.3,
    role: str = None,
    json_mode: bool = False,
) -> str:
    """兼容新版与旧版参数的 AI 调用接口"""
    resolved_role = role or agent_role
    return call_llm(
        agent_role=resolved_role,
        system_prompt=system_prompt,
        user_prompt=prompt,
        temperature=temperature,
        json_mode=json_mode,
    )


def extract_json(text: str):
    """从大模型返回文本中鲁棒提取 JSON 对象或数组"""
    if not text:
        return None
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    cleaned = re.sub(r"```json\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"```\s*", "", cleaned).strip()

    try:
        return json.loads(cleaned)
    except Exception:
        pass

    for pattern in (r"(\{.*\})", r"(\[.*\])"):
        match = re.search(pattern, cleaned, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except Exception:
                continue
    return None


def _run_bull_bear_debate(project_summary: str) -> tuple:
    """
    V9.0 多智能体并行辩论：Bull Agent（进攻视角）与 Bear Agent（结合历史翻车教训的空头排雷视角）
    """
    if not has_any_llm_key():
        return "", ""

    bull_sys = "你是激进但严谨的链上 Alpha 多头猎手，重点挖掘该标的的 X 心智共振、基本面拐点与早期高赔率爆发理由（60字以内）。"
    bear_sys = "你是冷酷的机构级风控审计官，必须重点对照历史翻车案例教训，挑刺无X叙事、假量刷单、筹码集中或高位派发风险（60字以内）。"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_bull = pool.submit(call_llm, "bull_agent", bull_sys, project_summary, 0.35, 1, False)
        f_bear = pool.submit(call_llm, "bear_agent", bear_sys, project_summary, 0.25, 1, False)
        return f_bull.result(), f_bear.result()


def multi_agent_evaluate(project_data: dict, evolution_state: dict = None, *args, **kwargs) -> tuple:
    """
    V9.0 类脑多智能体投研委员会（X心智 + 真基本面 + Reflexion历史教训召回 + Bull/Bear 辩论 -> CIO 终审）：
    返回: (ai_score, report, verified_type, verified_track, catalyst, entry_timing)
    """
    evo = evolution_state or DEFAULT_EVOLUTION_STATE
    guardrails = evo.get("guardrails", DEFAULT_EVOLUTION_STATE["guardrails"])
    evo_reason = evo.get("evolution_reason", DEFAULT_EVOLUTION_STATE["evolution_reason"])
    tactical_rules = evo.get("tactical_rules", DEFAULT_EVOLUTION_STATE["tactical_rules"])
    rules_text = "\n".join([f"- {r}" for r in tactical_rules])

    symbol = project_data.get("symbol", "UNKNOWN")
    name = project_data.get("name", symbol)
    chain = project_data.get("chain", "solana")
    mc_wan = float(project_data.get("mc_wan", 0.0) or 0.0)
    liq_wan = float(project_data.get("liq_wan", 0.0) or 0.0)
    vol_wan = float(project_data.get("vol_wan", 0.0) or 0.0)
    chg_1h = float(project_data.get("chg_1h", 0.0) or 0.0)
    chg_6h = float(project_data.get("chg_6h", 0.0) or 0.0)
    chg_24h = float(project_data.get("chg_24h", 0.0) or 0.0)
    buy_ratio = float(project_data.get("buy_ratio", 50.0) or 50.0)
    pool_age_h = float(project_data.get("pool_age_hours", 48.0) or 48.0)
    age_label = project_data.get("age_label", "未知")
    quant_timing = project_data.get("entry_timing", "🟢 早期启动")
    track = project_data.get("track", "Meme")
    news_context = project_data.get("news_context", "链上资金异动，无外部新闻")
    cv_score = float(project_data.get("cv_score", 65.0) or 65.0)
    cv_signals = ", ".join(project_data.get("cv_signals") or ["链上量价信号"])
    mc_fdv = float(project_data.get("mc_fdv_ratio", 0.0) or 0.0)
    commits_4w = int(project_data.get("commits_4w", 0) or 0)
    vc_hits = ", ".join(project_data.get("vc_hits") or []) or "暂无"
    x_ms = float(project_data.get("x_mindshare_score", 0.0) or 0.0)
    x_authors = int(project_data.get("x_authors_count", 0) or 0)
    x_summary = str(project_data.get("x_signal_summary") or "暂无X共振").strip()
    tvl_m = float(project_data.get("tvl_usd", 0.0) or 0.0) / 1e6
    tvl_chg = float(project_data.get("tvl_change_7d", 0.0) or 0.0)
    fees_24h = float(project_data.get("protocol_fees_24h", 0.0) or 0.0)
    top10_pct = float(project_data.get("holder_top10_pct", 0.0) or 0.0)
    memory_summary = str(project_data.get("memory_summary") or "").strip()

    project_summary = f"""标的：{name} ({symbol}) | 公链：{chain} | 初判类型：{project_data.get('project_type', '🌪️ 高波Meme')} | 赛道：{track}
上线时长：{pool_age_h:.1f}h ({age_label}) | 买点阶段：{quant_timing}
市值：${mc_wan:.2f}万 | 流动性：${liq_wan:.2f}万 | 24h量：${vol_wan:.2f}万 (量/市值比: {(vol_wan / max(mc_wan, 1.0)):.2f})
动量：1h {chg_1h:+.2f}% | 6h {chg_6h:+.2f}% | 24h {chg_24h:+.2f}% | 24h买盘占比：{buy_ratio:.1f}%
X(Twitter)心智：热度{x_ms:.0f}分 | 独立提及账号{x_authors}个 | 摘要：{x_summary}
多维交叉验证：{cv_score:.0f}分 ({cv_signals}) | Top10筹码：{top10_pct:.1f}%
基本面穿透：MC/FDV={mc_fdv:.1f}% | TVL=${tvl_m:.2f}M (7d {tvl_chg:+.1f}%) | 24h协议收入=${fees_24h:,.0f} | GitHub月提交={commits_4w}次 | VC背书={vc_hits}
外部情报：{news_context}"""

    if memory_summary:
        project_summary += f"\n历史相似翻车/盈利教训与Playbook召回：{memory_summary}"

    bull_view, bear_view = _run_bull_bear_debate(project_summary)

    system_prompt = f"""你是顶级 Web3 全周期 Alpha 基金的投资总监（CIO）。
你的核心目标是：**结合 X 热点心智、真实基本面、多空辩论与历史翻车教训，精准筛选高胜率升值标的，宁缺毋滥！**

【系统第 #{evo.get('generation', 1)} 代实盘进化记忆与强制纪律】
当前实盘统计：结算胜率 {evo.get('win_rate_pct', 0)}% | 选币MFE命中率 {evo.get('mfe_win_rate_pct', 0)}% | 盈亏比 {evo.get('payoff_ratio', 1.0)} | 期望收益 {evo.get('expectancy_pct', 0):+.1f}% | 进化复盘：{evo_reason}
强制铁律（违反任意一条必须将 ai_score 打到 55 分以下直接否决）：
{rules_text}
- 分类铁律：只有具备真实 TVL/协议收入/GitHub开发/VC融资背书的标的才可标为 "🏛️ 叙事价值"，无基本面证据的代币一律标为 "🌪️ 高波Meme"。
- 风控阈值：Meme市值上限 ${guardrails.get('max_meme_mc_wan', 500)}万，价值币市值上限 ${guardrails.get('max_narrative_mc_wan', 5000)}万，24h最大允许涨幅 +{guardrails.get('max_24h_pump_limit', 120)}%。

请严格输出 JSON 格式：
{{
  "ai_score": 0到100之间的数字,
  "verified_type": "🏛️ 叙事价值" 或 "🌪️ 高波Meme",
  "verified_track": "精准细分赛道名称",
  "entry_timing": "精准买点定性（如：🟢 刚开盘极早期点火 / 💎 价值击球区 / 💎 缩量回调企稳 / 🚀 二波洗盘突破 / ⚠️ 高位追涨风险）",
  "catalyst": "核心上涨催化剂（28字以内）",
  "position_tier": "建议仓位（如：重仓狙击(3-5%) / 标准建仓(2-3%) / 轻仓试错(1%)）",
  "stop_loss_pct": -18.0,
  "take_profit_pct": 80.0,
  "report": "综合X热度、基本面、多空辩论与历史教训的投研简评：明确买点逻辑与风险点（100字以内）"
}}"""

    debate_block = ""
    if bull_view or bear_view:
        debate_block = f"\n\n【投委会多空辩论纪要】\n- 多头观点：{bull_view or '早期量价启动'}\n- 空头质疑：{bear_view or '注意高波回撤风险'}"

    raw = call_llm("cio_judge", system_prompt, project_summary + debate_block, temperature=0.2, json_mode=True)
    parsed = extract_json(raw)

    if isinstance(parsed, dict):
        try:
            ai_score = float(parsed.get("ai_score", 70.0))
        except Exception:
            ai_score = 70.0
        verified_type = str(parsed.get("verified_type") or project_data.get("project_type", "🌪️ 高波Meme"))
        has_real_fund = bool(tvl_m >= 1.0 or fees_24h >= 1000.0 or commits_4w >= 5 or project_data.get("vc_hits") or (mc_wan >= 200.0 and mc_fdv > 0 and liq_wan >= 10.0))
        if ("叙事" in verified_type or "价值" in verified_type) and has_real_fund:
            verified_type = "🏛️ 叙事价值"
        else:
            verified_type = "🌪️ 高波Meme"

        verified_track = str(parsed.get("verified_track") or track)[:24]
        entry_timing = str(parsed.get("entry_timing") or quant_timing)[:28]
        catalyst = str(parsed.get("catalyst") or f"X热度{x_ms:.0f}分，交叉验证{cv_score:.0f}分")[:45]
        report = str(
            parsed.get("report")
            or f"上线{age_label}，市值${mc_wan:.1f}万，买盘占比{buy_ratio:.0f}%，处于{quant_timing}。"
        )
        project_data["position_tier"] = str(parsed.get("position_tier") or "标准建仓(2-3%)")[:20]
        try:
            project_data["stop_loss_pct"] = float(parsed.get("stop_loss_pct", -18.0))
            project_data["take_profit_pct"] = float(parsed.get("take_profit_pct", 80.0))
        except Exception:
            pass
        return (
            round(min(max(ai_score, 0.0), 100.0), 1),
            report,
            verified_type,
            verified_track,
            catalyst,
            entry_timing,
        )

    # 本地量化兜底评分（当所有 LLM API 不可用时保证流水线正常产出）
    mem_adj = float(project_data.get("memory_score_adj") or 0.0)
    x_bonus = min(10.0, x_ms * 0.12)
    fallback_score = 68.0 + (cv_score - 65.0) * 0.22 + mem_adj * 0.5 + x_bonus
    if pool_age_h <= 48 and mc_wan <= 500 and buy_ratio >= 56:
        fallback_score += 6.0
    if chg_24h > guardrails.get("max_24h_pump_limit", 120.0):
        fallback_score -= 20.0
    fallback_score = min(max(fallback_score, 0.0), 96.0)
    fallback_type = project_data.get("project_type", "🌪️ 高波Meme")
    project_data["position_tier"] = "标准建仓(2-3%)" if fallback_score >= 78 else "轻仓试错(1%)"
    project_data["stop_loss_pct"] = -15.0 if "价值" in fallback_type else -20.0
    project_data["take_profit_pct"] = 60.0 if "价值" in fallback_type else 100.0
    fallback_catalyst = f"X热度{x_ms:.0f}分，买盘{buy_ratio:.1f}%，交叉验证{cv_score:.0f}分"
    fallback_report = (
        f"[量化引擎直评] 市值${mc_wan:.1f}万，上线{age_label}，"
        f"1h({chg_1h:+.1f}%)/24h({chg_24h:+.1f}%)处于{quant_timing}，{cv_signals}，建议{project_data['position_tier']}。"
    )
    return (
        round(fallback_score, 1),
        fallback_report,
        fallback_type,
        track,
        fallback_catalyst,
        quant_timing,
    )
