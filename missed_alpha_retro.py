# missed_alpha_retro.py - V10.0 漏网翻倍热点反思进化引擎（候选池去重 + 双轨隔离 + 5m/1h断点溯源）
from datetime import datetime, timezone, timedelta
import requests
import config
import job2_project_hunter as job2
import llm_engine
import memory_store
import notifier
import x_signal_engine
from logger import get_logger
from models import migrate_db_to_v10, normalize_project, project_unique_key

log = get_logger("missed_alpha_retro")
_SESSION = requests.Session()
TZ_BJ = timezone(timedelta(hours=8))


def _fetch_coingecko_7d_double_ups() -> list:
    """从 CoinGecko 市场行情抓取 24h 或 7d 涨幅 >= 100% 的中小市值活跃标的"""
    results = []
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    if config.COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = config.COINGECKO_API_KEY
    try:
        resp = _SESSION.get(
            "https://api.coingecko.com/api/v3/coins/markets",
            params={
                "vs_currency": "usd",
                "order": "volume_desc",
                "per_page": 100,
                "page": 1,
                "sparkline": "false",
                "price_change_percentage": "24h,7d",
            },
            headers=headers,
            timeout=12,
        )
        if resp.status_code != 200:
            return results
        for c in resp.json() or []:
            chg_24h = float(c.get("price_change_percentage_24h") or 0.0)
            chg_7d = float(c.get("price_change_percentage_7d_in_currency") or 0.0)
            mc = float(c.get("market_cap") or 0.0)
            vol = float(c.get("total_volume") or 0.0)
            sym = str(c.get("symbol") or "").upper()
            if not sym or sym.lower() in job2.MEGA_CAP_BLACKLIST:
                continue
            if (chg_24h >= 100.0 or chg_7d >= 100.0) and 50_000.0 <= mc <= 80_000_000.0 and vol >= 20_000.0:
                results.append({
                    "name": c.get("name") or sym,
                    "symbol": sym,
                    "chain": "coingecko",
                    "contract": str(c.get("id") or sym.lower()),
                    "price": float(c.get("current_price") or 0.0),
                    "mc_usd": mc,
                    "mc_wan": round(mc / 10000.0, 2),
                    "liq_usd": vol * 0.25,
                    "liq_wan": round((vol * 0.25) / 10000.0, 2),
                    "vol_24h": vol,
                    "chg_1h": 0.0,
                    "chg_6h": 0.0,
                    "chg_24h": round(chg_24h, 2),
                    "chg_7d": round(chg_7d, 2),
                    "buy_ratio": 55.0,
                    "buy_ratio_1h": 55.0,
                    "pool_age_hours": 48.0,
                    "source": "CoinGecko_7d_Gainer",
                })
    except Exception as e:
        log.debug("CoinGecko 7d 翻倍榜抓取异常: %s", e)
    return results


def filter_missed_double_ups(candidates: list, existing_projects: list, watchlist: list = None) -> list:
    """
    V10.0 严格过滤漏网翻倍热点：
    1. 仅保留主流白名单链（或 coingecko），剔除野鸡链噪音；
    2. 排除 24 小时内发币（pool_age_hours > 24.0）；
    3. 排除已在现役池 projects 或已在价值候选池 watchlist_value（WATCHING/ENTRY_READY）跟踪的标的；
    4. 24h 或 7d 涨幅 >= 100%，排除流动性 < $15,000 的假池。
    """
    existing_keys = {project_unique_key(normalize_project(p)) for p in (existing_projects or []) if isinstance(p, dict)}
    existing_syms = {str(p.get("symbol") or "").upper() for p in (existing_projects or []) if isinstance(p, dict)}

    for w in watchlist or []:
        if not isinstance(w, dict):
            continue
        if str(w.get("state") or "WATCHING").upper() in ("WATCHING", "ENTRY_READY"):
            existing_keys.add(w.get("key") or project_unique_key(w))
            sym_w = str(w.get("symbol") or "").upper()
            if sym_w:
                existing_syms.add(sym_w)

    missed = []
    seen = set()
    for it in candidates or []:
        sym = str(it.get("symbol") or "").upper().strip()
        chain = str(it.get("chain") or "").lower().strip()
        if not sym or sym.lower() in job2.MEGA_CAP_BLACKLIST:
            continue
        if chain and chain != "coingecko" and chain not in config.ALLOWED_CHAINS:
            continue
        k = project_unique_key(it)
        if k in seen or k in existing_keys or sym in existing_syms:
            continue

        pool_age_h = float(it.get("pool_age_hours") or 0.0)
        chg_24h = float(it.get("chg_24h") or 0.0)
        chg_7d = float(it.get("chg_7d") or 0.0)
        liq_usd = float(it.get("liq_usd") or 0.0)
        mc_usd = float(it.get("mc_usd") or 0.0)

        if pool_age_h <= 24.0:
            continue
        if chg_24h < 100.0 and chg_7d < 100.0:
            continue
        if liq_usd < 10_000.0 or mc_usd < 50_000.0 or mc_usd > 80_000_000.0:
            continue

        seen.add(k)
        missed.append(it)

    missed.sort(key=lambda x: max(float(x.get("chg_24h") or 0.0), float(x.get("chg_7d") or 0.0)), reverse=True)
    return missed[:15]


def diagnose_missed_reason(item: dict, mem: dict, evo_or_guardrails: dict) -> dict:
    """结合 7 天 V10 拒绝快照做断点溯源（含 5m 加速与 1h 买盘特征）"""
    snap = memory_store.find_rejection_snapshot(mem, item)
    if snap:
        return {
            "stage": snap.get("reject_stage", "filtered"),
            "detail": snap.get("reject_reason", "被规则过滤"),
            "had_snapshot": True,
            "track_lane": snap.get("track_lane", "hot"),
            "snap_mc_wan": snap.get("mc_wan", 0.0),
            "snap_chg_6h": snap.get("chg_6h", 0.0),
            "snap_vol_accel_5m": snap.get("vol_accel_5m", 0.0),
            "snap_buy_ratio_1h": snap.get("buy_ratio_1h", 50.0),
            "snap_quant_score": snap.get("quant_score", 0.0),
        }

    # 兼容传入整个 evolution_state 或仅传入 guardrails dict
    if isinstance(evo_or_guardrails, dict) and "lanes" in evo_or_guardrails:
        hot_max = float(((evo_or_guardrails.get("lanes") or {}).get("hot") or {}).get("guardrails", {}).get("max_mc_wan", 500.0))
        val_max = float(((evo_or_guardrails.get("lanes") or {}).get("value") or {}).get("guardrails", {}).get("max_mc_wan", 8000.0))
        max_mc = max(hot_max, val_max)
    else:
        g = evo_or_guardrails or {}
        max_mc = max(float(g.get("max_meme_mc_wan", 500.0)), float(g.get("max_narrative_mc_wan", 8000.0)))

    mc_wan = float(item.get("mc_wan") or (float(item.get("mc_usd") or 0.0) / 10000.0))
    if mc_wan > max_mc:
        return {
            "stage": "mc_above_guardrail",
            "detail": f"市值 ${mc_wan:.1f}W 超出双轨上限 ${max_mc:.0f}W",
            "had_snapshot": False,
            "track_lane": "value",
        }
    return {
        "stage": "discovery_gap",
        "detail": "未出现在当前链上扫描浅层分页、社交检索或DeFiLlama线索中",
        "had_snapshot": False,
        "track_lane": "hot" if mc_wan <= 500.0 else "value",
    }


def _enforce_hot_lane_playbooks(playbooks: list) -> list:
    """强制为漏网热点提炼的进攻型 Playbook 锁定 track_lane='hot'，杜绝跨轨污染价值轨"""
    scoped = []
    for pb in playbooks or []:
        if not isinstance(pb, dict):
            continue
        item = dict(pb)
        conds = dict(item.get("conditions") or {}) if isinstance(item.get("conditions"), dict) else {}
        conds["track_lane"] = "hot"
        item["conditions"] = conds
        scoped.append(item)
    return scoped


def run(skip_llm: bool = False):
    log.info("[Missed Alpha Retro V10.0] 启动 >24h 币龄翻倍热点双轨断点反思引擎...")
    local_db = migrate_db_to_v10(notifier.load_local_db())
    mem = memory_store.load_memory()
    evo_state = local_db["evolution_state"]
    existing_projects = local_db.get("projects") or []
    watchlist = local_db.get("watchlist_value") or []
    x_hot_tokens = local_db.get("x_hot_tokens") or []

    hot_keywords = [
        k.get("keyword", "")
        for k in (local_db.get("hot_keywords") or [])
        if isinstance(k, dict) and k.get("keyword")
    ]
    trending_symbols = [str(s).upper() for s in (local_db.get("trending_symbols") or [])]

    gecko_trend = job2.scan_gecko_pools("trending_pools", pages=2)
    dex_hot = job2.scan_dexscreener_early_gems(hot_keywords, trending_symbols)
    cg_7d = _fetch_coingecko_7d_double_ups()

    missed = filter_missed_double_ups(gecko_trend + dex_hot + cg_7d, existing_projects, watchlist=watchlist)
    if not missed:
        summary = "本轮主流链未发现满足（币龄>24h 且 24h/7d涨幅>=100% 且未在现役/候选池）的漏网翻倍标的。"
        evo_state["missed_alpha_summary"] = summary
        local_db["evolution_state"] = evo_state
        notifier.save_local_db(local_db)
        log.info(summary)
        return

    stage_counts = {}
    diagnosed_rows = []
    now_str = datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M")

    for m in missed:
        diag = diagnose_missed_reason(m, mem, evo_state)
        st = diag["stage"]
        stage_counts[st] = stage_counts.get(st, 0) + 1
        mc_wan = float(m.get("mc_wan") or (float(m.get("mc_usd") or 0.0) / 10000.0))
        x_hit = x_signal_engine.match_token_x_signal(m["symbol"], m.get("contract", ""), x_hot_tokens)
        x_note = f" | 社交热度:{x_hit['mindshare_score']:.0f}" if x_hit else ""
        snap_note = (
            f" (快照5m加速={diag.get('snap_vol_accel_5m', 0):.1f}x, 1h买盘={diag.get('snap_buy_ratio_1h', 50):.0f}%)"
            if diag.get("had_snapshot")
            else ""
        )
        diagnosed_rows.append(
            f"- ${m['symbol']} ({m.get('chain')}, {diag.get('track_lane', 'hot')}轨, 币龄{m.get('pool_age_hours', 48):.0f}h | 24h {m.get('chg_24h', 0):+.1f}% / 7d {m.get('chg_7d', 0):+.1f}% | 市值${mc_wan:.1f}W{x_note}): 断点=[{st}] {diag['detail']}{snap_note}"
        )
        mem.setdefault("missed_alpha", []).append({
            "symbol": m["symbol"],
            "chain": m.get("chain", ""),
            "track_lane": diag.get("track_lane", "hot"),
            "chg_24h": m.get("chg_24h", 0.0),
            "chg_7d": m.get("chg_7d", 0.0),
            "pool_age_hours": m.get("pool_age_hours", 48.0),
            "stage": st,
            "detail": diag["detail"],
            "had_x_signal": bool(x_hit),
            "recorded_at": now_str,
        })

    stage_stat_str = ", ".join(f"{k}:{v}个" for k, v in stage_counts.items())
    offense_note = f"捕获 {len(missed)} 个>24h币龄翻倍漏网热点（断点分布: {stage_stat_str}）"

    timing_missed = stage_counts.get("hot_timing", 0) + stage_counts.get("entry_timing", 0)
    if not skip_llm and llm_engine.has_any_llm_key():
        valid_keys_str = ", ".join(sorted(memory_store.VALID_CONDITION_KEYS))
        prompt = f"""你是加密量化基金的“进攻与召回率复盘专家”。
以下标的均满足【上线超过24小时（排除首日土狗）】且【24小时或7天内涨幅 >= 100%】，且不在现役池与价值候选池中：

【断点统计】{stage_stat_str}
【漏网翻倍标的明细】
{chr(10).join(diagnosed_rows[:12])}

严格约束：offense_playbooks 中 conditions 的键名**只能**从白名单中选择：{valid_keys_str}（请务必包含 "track_lane": "hot"）。

请独立分析为什么错失这些标的，并输出 1~2 条可执行的“热点轨进攻型 Playbook”，严格返回 JSON：
{{
  "missed_alpha_summary": "80字以内总结主要漏网断点与改进方向",
  "offense_playbooks": [
    {{
      "title": "二波洗盘放量反包豁免",
      "condition_desc": "热点轨币龄>24h、1h买盘>=56%且流动性>=3万时，豁免6h深洗盘拦截",
      "conditions": {{"track_lane": "hot", "min_pool_age_hours": 24.0, "min_liq_wan": 3.0, "min_buy_ratio_1h": 56.0, "min_chg_1h": 1.0}},
      "action": "exempt_deadcat",
      "score_delta": 5.0
    }}
  ]
}}"""
        raw = llm_engine.ask_ai(prompt, role="missed_alpha_agent", temperature=0.2, json_mode=True)
        parsed = llm_engine.extract_json(raw)
        if isinstance(parsed, dict):
            if parsed.get("missed_alpha_summary"):
                offense_note = f"{offense_note} | {str(parsed['missed_alpha_summary']).strip()}"
            if isinstance(parsed.get("offense_playbooks"), list):
                scoped_pbs = _enforce_hot_lane_playbooks(parsed["offense_playbooks"])
                memory_store.upsert_playbooks(mem, scoped_pbs, mode="offense", run_shadow_test=True)
    elif timing_missed > 0:
        default_offense = _enforce_hot_lane_playbooks([{
            "title": "二波洗盘放量反包豁免",
            "condition_desc": "热点轨币龄>24h、1h买盘>=56%且流动性>=3万时，豁免6h深洗盘拦截",
            "conditions": {"track_lane": "hot", "min_pool_age_hours": 24.0, "min_liq_wan": 3.0, "min_buy_ratio_1h": 56.0, "min_chg_1h": 1.0},
            "action": "exempt_deadcat",
            "score_delta": 5.0,
        }])
        memory_store.upsert_playbooks(mem, default_offense, mode="offense", run_shadow_test=True)

    evo_state["missed_alpha_summary"] = offense_note
    local_db["evolution_state"] = evo_state
    notifier.save_local_db(local_db)
    memory_store.save_memory(mem)
    log.info("[Missed Alpha Retro V10 完成] %s", offense_note)


if __name__ == "__main__":
    run()
