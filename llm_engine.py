# llm_engine.py - V10.0 双轨大模型投研引擎（热点快审 + 价值深度3-Agent投委会 + 多协议故障转移）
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
    return _SESSION.post(url, headers={"Content-Type": "application/json"}, json=payload, timeout=timeout_s)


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
            return "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
        return ""
    if provider == "anthropic":
        blocks = resp_json.get("content") or []
        return "\n".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
    return str(resp_json.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()


def call_llm(
    agent_role: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.3,
    max_retries: int = 2,
    json_mode: bool = False,
) -> str:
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
                    time.sleep(1.5 * (attempt + 1))
                elif resp.status_code in (401, 403):
                    _FAILED_NODE_COUNTS[node_key] = 99
                    break
                else:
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
    return call_llm(
        agent_role=role or agent_role,
        system_prompt=system_prompt,
        user_prompt=prompt,
        temperature=temperature,
        json_mode=json_mode,
    )


def extract_json(text: str):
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


def fast_hot_evaluate(project_data: dict, hot_lane_evo: dict = None) -> tuple:
    """
    V10.0 热点轨极速单次核验（1次 LLM 调用，秒级返回，聚焦防山寨/防出货/确认短线叙事催化）
    返回: (ai_score, report, verified_track, catalyst, entry_timing)
    """
    lane = hot_lane_evo or DEFAULT_EVOLUTION_STATE["lanes"]["hot"]
    g = lane.get("guardrails") or {}
    sym = project_data.get("symbol", "UNKNOWN")
    name = project_data.get("name", sym)
    chain = project_data.get("chain", "solana")
    mc_wan = float(project_data.get("mc_wan") or 0.0)
    liq_wan = float(project_data.get("liq_wan") or 0.0)
    vol_1h_wan = float(project_data.get("vol_1h") or 0.0) / 10000.0
    vol_accel = float(project_data.get("vol_accel_5m") or 0.0)
    buy_1h = float(project_data.get("buy_ratio_1h") or project_data.get("buy_ratio") or 50.0)
    avg_tx = float(project_data.get("avg_tx_usd_1h") or 0.0)
    chg_5m = float(project_data.get("chg_5m") or 0.0)
    chg_1h = float(project_data.get("chg_1h") or 0.0)
    chg_24h = float(project_data.get("chg_24h") or 0.0)
    age_label = project_data.get("age_label", "早期")
    track = project_data.get("track", "链上热点")
    timing = project_data.get("entry_timing", "⚡ 早期脉冲")
    news_ctx = project_data.get("news_context", "无外部新闻")
    x_ms = float(project_data.get("x_mindshare_score") or 0.0)
    top10 = float(project_data.get("holder_top10_pct") or 0.0)
    mem_sum = str(project_data.get("memory_summary") or "").strip()

    user_prompt = f"""标的：{name} (${sym}) | 链：{chain} | 赛道：{track} | 池龄：{age_label}
市值：${mc_wan:.1f}万 | LP：${liq_wan:.1f}万 | 1h量：${vol_1h_wan:.2f}万 | 5m量能加速：{vol_accel:.2f}x | 均笔：${avg_tx:.0f}
动量：5m {chg_5m:+.1f}% / 1h {chg_1h:+.1f}% / 24h {chg_24h:+.1f}% | 1h买盘占比：{buy_1h:.1f}% | Top10筹码：{top10:.1f}%
社交热度：{x_ms:.0f}分 | 情报：{news_ctx}
{f"历史案例与Playbook：{mem_sum}" if mem_sum else ""}"""

    sys_prompt = f"""你是链上高频热点交易员。任务是对已通过量化加速度与安全审计的候选热点币做快速真伪排雷。
当前热点轨统计：Gen #{lane.get('generation', 1)} | MFE命中 {lane.get('mfe_hit_rate_pct', 0)}% | 期望 {lane.get('expectancy_pct', 0):+.1f}% | 市值闸门 ${g.get('min_mc_wan', 8)}W~${g.get('max_mc_wan', 500)}W。
重点拦截：明显蹭名假币、单边插针出货、无实际叙事且量能虚假的盘子。严格返回 JSON：
{{
  "ai_score": 0到100的数字,
  "verified_track": "精准热点细分题材(16字内)",
  "entry_timing": "买点定性(如：⚡ 5m放量起爆 / 🟢 首波回踩接力 / ⚠️ 追高风险)",
  "catalyst": "核心短线催化(28字内)",
  "report": "80字内极简快评：资金加速度亮点与核心止损风险"
}}"""

    raw = call_llm("hot_fast_agent", sys_prompt, user_prompt, temperature=0.2, max_retries=1, json_mode=True)
    parsed = extract_json(raw)
    if isinstance(parsed, dict):
        try:
            ai_score = float(parsed.get("ai_score", 70.0))
        except Exception:
            ai_score = 70.0
        return (
            round(min(max(ai_score, 0.0), 100.0), 1),
            str(parsed.get("report") or f"5m加速{vol_accel:.1f}x，1h买盘{buy_1h:.0f}%，处于{timing}。")[:140],
            str(parsed.get("verified_track") or track)[:24],
            str(parsed.get("catalyst") or f"5m量能加速{vol_accel:.1f}x + 1h买盘{buy_1h:.0f}%")[:45],
            str(parsed.get("entry_timing") or timing)[:28],
        )

    q_base = float(project_data.get("quant_score") or 70.0)
    fallback_score = round(min(94.0, max(50.0, q_base + (4.0 if vol_accel >= 2.2 else 0.0))), 1)
    report = f"[量化快审] 市值${mc_wan:.1f}W，5m放量{vol_accel:.1f}x，1h买盘{buy_1h:.1f}%，均笔${avg_tx:.0f}，处于{timing}。"
    return fallback_score, report, track, f"5m加速{vol_accel:.1f}x，1h量${vol_1h_wan:.1f}W", timing


def deep_value_evaluate(project_data: dict, value_lane_evo: dict = None) -> tuple:
    """
    V10.0 价值协议深度 3-Agent 投委会评估（Bull 价值 thesis + Bear 代币经济/估值排雷 -> CIO 终审）
    返回: (ai_score, report, verified_track, catalyst, deep_eval_dict)
    """
    lane = value_lane_evo or DEFAULT_EVOLUTION_STATE["lanes"]["value"]
    sym = project_data.get("symbol", "UNKNOWN")
    name = project_data.get("name", sym)
    chain = project_data.get("chain", "ethereum")
    track = project_data.get("track", "价值协议")
    mc_wan = float(project_data.get("mc_wan") or 0.0)
    liq_wan = float(project_data.get("liq_wan") or 0.0)
    tvl_m = float(project_data.get("tvl_usd") or 0.0) / 1e6
    tvl_chg = float(project_data.get("tvl_change_7d") or 0.0)
    fees_24h = float(project_data.get("protocol_fees_24h") or 0.0)
    mc_to_tvl = float(project_data.get("mc_to_tvl") or 0.0)
    ps_ratio = float(project_data.get("ps_ratio") or 0.0)
    mc_fdv = float(project_data.get("mc_fdv_ratio") or 0.0)
    ath_drop = float(project_data.get("ath_drop") or 0.0)
    commits_4w = int(project_data.get("commits_4w") or 0)
    vc_hits = ", ".join(project_data.get("vc_hits") or []) or "暂无披露"
    fund_score = float(project_data.get("fundamental_score") or 0.0)
    news_ctx = str(project_data.get("news_context") or "暂无额外舆情")
    deep_search = str(project_data.get("tavily_deep_research") or news_ctx)

    summary = f"""价值候选协议：{name} (${sym}) | 主链：{chain} | 赛道：{track} | 基本面量化分：{fund_score:.1f}/100
估值与流动性：市值 ${mc_wan:.1f}万 (${mc_wan/100.0:.2f}M) | DEX流动性 ${liq_wan:.1f}万 | MC/FDV={mc_fdv:.1f}% | 距ATH回撤={ath_drop:.1f}%
协议现金流与基本面：TVL=${tvl_m:.2f}M (7日变动 {tvl_chg:+.1f}%) | MC/TVL={mc_to_tvl:.2f} | 24h协议营收=${fees_24h:,.0f} | 年化P/S={ps_ratio:.1f}x
开发与机构：GitHub近30天提交={commits_4w}次 | 一级VC融资关联={vc_hits}
全网深度情报(Tavily)：{deep_search[:450]}"""

    bull_view, bear_view = "", ""
    if has_any_llm_key():
        bull_sys = "你是加密基本面多头研究员。基于真实TVL、协议收入、估值倍数与赛道成长性，提炼该协议最硬核的中周期投资逻辑（80字内）。"
        bear_sys = "你是严苛的机构风控与代币经济学审计官。重点揭露低流通高FDV解锁抛压、伪TVL补贴、竞品替代、安全漏洞或代币无价值捕获风险（80字内）。"
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_b = pool.submit(call_llm, "bull_agent", bull_sys, summary, 0.3, 1, False)
            f_r = pool.submit(call_llm, "bear_agent", bear_sys, summary, 0.25, 1, False)
            bull_view, bear_view = f_b.result(), f_r.result()

    cio_sys = f"""你是专注链上中小市值协议的加密价值基金 CIO。
请结合协议真实财务数据（TVL/Fees/P/S/MC-FDV）、Tavily 尽调情报与多空辩论，做出严谨的价值评级（宁缺毋滥）。
当前价值轨统计：Gen #{lane.get('generation', 1)} | MFE命中 {lane.get('mfe_hit_rate_pct', 0)}% | 期望 {lane.get('expectancy_pct', 0):+.1f}%。
要求：若缺乏真实产品护城河、代币无法捕获协议价值、或存在严重高FDV抛压/安全隐患，ai_score 必须给 60 分以下直接淘汰。
严格输出 JSON：
{{
  "ai_score": 0到100的数字,
  "verdict": "核心价值标的" 或 "潜力观察标的" 或 "淘汰",
  "verified_track": "精准细分赛道(20字内)",
  "moat_summary": "核心护城河与产品定位(40字内)",
  "valuation_comment": "估值性价比判断(MC/TVL、P/S、FDV解锁风险，45字内)",
  "risk_flags": ["风险点1", "风险点2"],
  "catalyst": "中短期价值重估催化剂(32字内)",
  "report": "110字内深度投研结论：为什么值得买或进候选池等待"
}}"""

    debate = f"\n\n【多空投委会辩论】\n- 多头核心逻辑：{bull_view or '协议资金面与营收改善'}\n- 空头核心排雷：{bear_view or '注意代币价值捕获与解锁节奏'}"
    raw = call_llm("cio_judge", cio_sys, summary + debate, temperature=0.2, json_mode=True)
    parsed = extract_json(raw)

    if isinstance(parsed, dict):
        try:
            ai_score = float(parsed.get("ai_score", fund_score))
        except Exception:
            ai_score = fund_score
        deep_eval = {
            "verdict": str(parsed.get("verdict") or ("核心价值标的" if ai_score >= 76 else "潜力观察标的")),
            "moat_summary": str(parsed.get("moat_summary") or "真实链上活跃协议")[:60],
            "valuation_comment": str(parsed.get("valuation_comment") or f"MC/TVL={mc_to_tvl:.2f}, P/S={ps_ratio:.1f}x")[:70],
            "risk_flags": [str(x)[:40] for x in (parsed.get("risk_flags") or [])[:3]],
            "bull_view": bull_view[:120],
            "bear_view": bear_view[:120],
        }
        return (
            round(min(max(ai_score, 0.0), 100.0), 1),
            str(parsed.get("report") or deep_eval["moat_summary"])[:180],
            str(parsed.get("verified_track") or track)[:24],
            str(parsed.get("catalyst") or f"TVL 7d {tvl_chg:+.1f}% | 24h营收 ${fees_24h:,.0f}")[:45],
            deep_eval,
        )

    val_bonus = 6.0 if (0 < mc_to_tvl <= 1.8 or 0 < ps_ratio <= 15.0) else 0.0
    fdv_pen = -8.0 if (0 < mc_fdv < 25.0) else 0.0
    fb_score = round(min(92.0, max(45.0, fund_score + val_bonus + fdv_pen)), 1)
    deep_eval = {
        "verdict": "核心价值标的" if fb_score >= 76 else ("潜力观察标的" if fb_score >= 66 else "淘汰"),
        "moat_summary": f"链上真实协议(TVL ${tvl_m:.1f}M, 24h营收 ${fees_24h:,.0f})",
        "valuation_comment": f"MC/TVL={mc_to_tvl:.2f}, P/S={ps_ratio:.1f}x, MC/FDV={mc_fdv:.0f}%",
        "risk_flags": ["低流通FDV解锁风险"] if (0 < mc_fdv < 30.0) else ["DEX流动性波动风险"],
        "bull_view": "",
        "bear_view": "",
    }
    report = f"[基本面量化深评] {deep_eval['moat_summary']}，{deep_eval['valuation_comment']}，基本面分{fund_score:.0f}。"
    return fb_score, report, track, f"TVL 7d {tvl_chg:+.1f}% / 营收 ${fees_24h:,.0f}", deep_eval


def multi_agent_evaluate(project_data: dict, evolution_state: dict = None, *args, **kwargs) -> tuple:
    """向后兼容 V8/V9 接口：按 track_lane 自动路由到 fast_hot_evaluate 或 deep_value_evaluate"""
    evo = evolution_state or DEFAULT_EVOLUTION_STATE
    lanes = evo.get("lanes") or {}
    lane = str(project_data.get("track_lane") or ("value" if "价值" in str(project_data.get("project_type") or "") else "hot"))
    if lane == "value":
        ai_s, rep, trk, cat, de = deep_value_evaluate(project_data, lanes.get("value"))
        project_data["deep_eval"] = de
        return ai_s, rep, "🏛️ 价值协议", trk, cat, project_data.get("entry_timing", "💎 价值击球区")
    ai_s, rep, trk, cat, tm = fast_hot_evaluate(project_data, lanes.get("hot"))
    return ai_s, rep, "⚡ 热点脉冲", trk, cat, tm
