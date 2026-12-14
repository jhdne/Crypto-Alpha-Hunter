# job3_self_evolver.py - V9.0 移动止盈结算 + 门控防空转进化 + 自动解冻锁死参数 + Reflexion错因反思 + Playbook真实记账
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone, timedelta
import statistics
import requests
import config
import feishu_db
import llm_engine
import memory_store
import notifier
from logger import get_logger
from models import normalize_project

log = get_logger("job3_self_evolver")
_SESSION = requests.Session()
TZ_BJ = timezone(timedelta(hours=8))

GECKO_NETWORK_MAP = {
    "solana": "solana",
    "bsc": "bsc",
    "ethereum": "eth",
    "eth": "eth",
    "base": "base",
    "arbitrum": "arbitrum",
    "polygon": "polygon_pos",
    "optimism": "optimism",
    "avalanche": "avax",
    "avax": "avax",
}


def _safe_float(val, default=0.0):
    if val is None or val == "":
        return default
    if isinstance(val, list):
        val = val[0].get("text", "") if (val and isinstance(val[0], dict)) else (val[0] if val else "")
    try:
        return float(str(val).replace("$", "").replace("%", "").replace(",", "").strip())
    except Exception:
        return default


def _safe_str(val, default=""):
    if val is None:
        return default
    if isinstance(val, list):
        return ", ".join(str(x.get("text", x)) if isinstance(x, dict) else str(x) for x in val)
    return str(val).strip()


def _batch_fetch_dexscreener_prices(items: list) -> dict:
    price_map = {}
    targets = {}
    for it in items:
        chain = str(it.get("chain") or "").strip().lower()
        addr = str(it.get("contract") or "").strip()
        if chain and addr:
            targets[(chain, addr.lower())] = addr

    if not targets:
        return price_map

    unique_addrs = list(dict.fromkeys(targets.values()))
    for i in range(0, len(unique_addrs), 30):
        chunk = ",".join(unique_addrs[i : i + 30])
        try:
            resp = _SESSION.get(
                f"https://api.dexscreener.com/latest/dex/tokens/{chunk}",
                timeout=12,
            )
            if resp.status_code != 200:
                continue
            pairs = resp.json().get("pairs") or []
            for p in pairs:
                p_chain = str(p.get("chainId") or "").strip().lower()
                base_addr = str((p.get("baseToken") or {}).get("address") or "").strip().lower()
                p_usd = p.get("priceUsd")
                liq = float((p.get("liquidity") or {}).get("usd") or 0)
                if not p_chain or not base_addr or not p_usd or liq < 1000.0:
                    continue
                key = (p_chain, base_addr)
                if key in targets:
                    p_val = float(p_usd)
                    if p_val > 0 and (key not in price_map or liq > price_map[key][1]):
                        price_map[key] = (p_val, liq)
        except Exception as e:
            log.warning("DexScreener 批量查价异常: %s", e)

    return price_map


def _fetch_geckoterminal_token_price(chain: str, contract: str):
    net = GECKO_NETWORK_MAP.get(chain.lower().strip())
    if not net or not contract:
        return None
    try:
        resp = _SESSION.get(
            f"https://api.geckoterminal.com/api/v2/networks/{net}/tokens/{contract}",
            headers={"Accept": "application/json;version=20230302"},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        attrs = (resp.json().get("data") or {}).get("attributes") or {}
        p_usd = attrs.get("price_usd")
        reserve = float(attrs.get("total_reserve_in_usd") or 0.0)
        if p_usd and float(p_usd) > 0:
            return (float(p_usd), reserve)
    except Exception:
        pass
    return None


def _fetch_coingecko_price(coin_id: str):
    if not coin_id or str(coin_id).startswith("dex_"):
        return None
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    if config.COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = config.COINGECKO_API_KEY
    try:
        res = _SESSION.get(
            f"https://api.coingecko.com/api/v3/simple/price?ids={coin_id}&vs_currencies=usd",
            headers=headers,
            timeout=10,
        ).json()
        price = res.get(coin_id, {}).get("usd")
        if price and float(price) > 0:
            return float(price)
    except Exception:
        pass
    return None


def verify_and_resolve_price(
    symbol: str,
    chain: str,
    contract: str,
    coin_id: str,
    ref_price: float,
    dex_quote: tuple = None,
    gecko_quote: tuple = None,
) -> float:
    candidates = []
    if dex_quote and dex_quote[0] > 0:
        candidates.append(("DexScreener", dex_quote[0], dex_quote[1]))
    if gecko_quote and gecko_quote[0] > 0:
        candidates.append(("GeckoTerminal", gecko_quote[0], gecko_quote[1]))

    if len(candidates) == 2:
        (_, p1, l1), (_, p2, l2) = candidates[0], candidates[1]
        diff_ratio = abs(p1 - p2) / max(min(p1, p2), 1e-12)
        if diff_ratio <= 0.25:
            return p1 if l1 >= l2 else p2
        if ref_price > 0:
            d1 = abs(p1 - ref_price) / ref_price
            d2 = abs(p2 - ref_price) / ref_price
            log.warning("[%s] 双源报价分歧 (Dex:$%.6f vs Gecko:$%.6f)，择优采用更稳健报价", symbol, p1, p2)
            return p1 if (l1 >= l2 and d1 <= 20.0) or d2 > 50.0 else p2
        return p1 if l1 >= l2 else p2

    if len(candidates) == 1:
        src_name, p_val, _ = candidates[0]
        if ref_price > 0:
            ratio = p_val / ref_price
            if ratio > 50.0 or ratio < 0.01:
                log.warning(
                    "[%s] 单源(%s)报价 $%.6f 相对参考价 $%.6f 偏离过大(%.1fx)，缺乏第二源交叉确认，已熔断拒收！",
                    symbol, src_name, p_val, ref_price, ratio,
                )
                return None
        return p_val

    if not contract and coin_id:
        cg_p = _fetch_coingecko_price(coin_id)
        if cg_p and ref_price > 0 and 0.01 <= (cg_p / ref_price) <= 50.0:
            return cg_p
        return cg_p

    return None


def _clamp(val, low, high):
    return round(max(low, min(high, float(val))), 2)


def _hours_since_found(found_at_str: str) -> float:
    if not found_at_str:
        return 24.0
    try:
        dt = datetime.strptime(found_at_str[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TZ_BJ)
        return max(0.0, (datetime.now(TZ_BJ) - dt).total_seconds() / 3600.0)
    except Exception:
        return 24.0


def _classify_trend_status(roi: float, roi_history: list, status: str = "open", close_reason: str = "") -> str:
    if status == "closed":
        if close_reason in ("take_profit", "trailing_take_profit"):
            return "✅ 止盈落袋"
        if close_reason == "breakeven_stop":
            return "🛡️ 保本出局"
        if close_reason == "stop_loss":
            return "🛑 触发止损"
        return "⏱️ 到期结算"
    if roi >= 25.0:
        return "主升浪"
    if roi >= 5.0:
        return "稳步走强"
    if len(roi_history) >= 2 and roi > roi_history[-2] and roi > -6.0:
        return "企稳反弹"
    if roi <= -8.0:
        return "破位回撤"
    return "窄幅震荡"


def diagnose_trade_root_cause(p: dict, eff_roi: float) -> tuple:
    """
    V9.0 结构化 Reflexion 错因/盈利根因诊断：区分“选币对但卖晚了”与“选币逻辑错误”
    """
    peak_roi = float(p.get("peak_roi_pct") or 0.0)
    chain = str(p.get("chain") or "").lower()
    x_ms = float(p.get("x_mindshare_score") or 0.0)
    chg_24h = float(p.get("chg_24h") or 0.0)
    liq_wan = float(p.get("liq_wan") or 0.0)

    if eff_roi >= 5.0:
        if x_ms >= 35.0:
            return "x_resonance_winner", f"X心智({x_ms:.0f}分)与链上买盘共振走强，实现{eff_roi:+.1f}%"
        return "healthy_runner", f"早期买点切入成功(峰值{peak_roi:+.1f}%)，落袋{eff_roi:+.1f}%"

    if peak_roi >= 30.0 and eff_roi < 0.0:
        return "exit_too_late_mfe", f"选币正确(最高涨+{peak_roi:.1f}%)但未及时移动止盈导致回吐至{eff_roi:+.1f}%"
    if chain not in config.ALLOWED_CHAINS:
        return "junk_chain", f"非主流链({chain})流动性枯竭导致亏损{eff_roi:+.1f}%"
    if eff_roi <= -70.0 or liq_wan < 2.0:
        return "rug_or_liq_drain", f"疑似Dev砸盘或抽池子(LP=${liq_wan:.1f}万)，深亏{eff_roi:+.1f}%"
    if chg_24h >= 80.0:
        return "chasing_top", f"入场前24h已大涨+{chg_24h:.1f}%，高位接盘回撤{eff_roi:+.1f}%"
    if x_ms <= 0.0:
        return "no_x_narrative", f"缺乏X社交叙事接力，纯链上短期脉冲后阴跌{eff_roi:+.1f}%"
    return "false_breakout", f"买盘未能持续承接，假突破止损{eff_roi:+.1f}%"


def compute_portfolio_metrics(rois: list, peaks: list = None) -> dict:
    if not rois:
        return {
            "win_rate_pct": 0.0,
            "mfe_win_rate_pct": 0.0,
            "avg_roi_pct": 0.0,
            "median_roi_pct": 0.0,
            "payoff_ratio": 1.0,
            "expectancy_pct": 0.0,
        }
    clean_rois = [max(-99.0, min(500.0, float(r))) for r in rois]
    wins = [r for r in clean_rois if r >= 5.0]
    losses = [r for r in clean_rois if r < 0.0]
    win_rate = len(wins) / len(clean_rois)
    loss_rate = len(losses) / len(clean_rois)

    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss_abs = (abs(sum(losses)) / len(losses)) if losses else 10.0
    payoff_ratio = round(min(10.0, avg_win / max(avg_loss_abs, 1.0)), 2) if wins else 0.5
    expectancy = round(win_rate * avg_win - loss_rate * avg_loss_abs, 2)

    mfe_hits = [pk for pk in (peaks or []) if float(pk) >= 25.0]
    mfe_win_rate = round((len(mfe_hits) / len(peaks)) * 100.0, 1) if peaks else round(win_rate * 100.0, 1)

    return {
        "win_rate_pct": round(win_rate * 100, 1),
        "mfe_win_rate_pct": mfe_win_rate,
        "avg_roi_pct": round(sum(clean_rois) / len(clean_rois), 2),
        "median_roi_pct": round(statistics.median(clean_rois), 2),
        "payoff_ratio": payoff_ratio,
        "expectancy_pct": expectancy,
    }


def _unstick_saturated_guardrails(guardrails: dict, weights: dict, evo_state: dict) -> tuple:
    """
    V9.0 自动解冻机制：检测从 V8 遗留的参数“撞墙锁死”（如 min_buy_ratio=58, min_score=75, max_24h=50），
    将其温和重置回健康探索区间，避免系统永久卡死。
    """
    g = dict(guardrails)
    w = dict(weights)
    notes = []
    is_pinned = (
        float(g.get("min_buy_ratio_pct", 53.0)) >= 57.5
        and float(g.get("min_score_threshold", 68.0)) >= 74.5
        and float(g.get("max_24h_pump_limit", 120.0)) <= 55.0
    )
    if evo_state.get("schema_version", 8) < 9 or is_pinned:
        g["min_mc_wan"] = 8.0
        g["max_meme_mc_wan"] = 500.0
        g["max_narrative_mc_wan"] = 5000.0
        g["max_24h_pump_limit"] = 120.0
        g["sweet_spot_24h_max"] = 48.0
        g["min_buy_ratio_pct"] = 53.0
        g["min_score_threshold"] = 68.0
        w = dict(config.DEFAULT_EVOLUTION_STATE["weights"])
        notes.append("检测到V8历史参数撞墙锁死，已自动解冻并重置至V9双轨探索基线")
    return g, w, notes


def optimize_parameters_deterministic(
    mature_samples: list,
    curr_guardrails: dict,
    curr_weights: dict,
    metrics: dict,
) -> tuple:
    """
    V9.0 确定性统计参数优化器（滚动窗口 + MFE/实盘解耦归因 + 信任域步长）
    """
    g = dict(curr_guardrails)
    w = dict(curr_weights)
    window = mature_samples[: config.EVOLVE_ROLLING_WINDOW]
    if len(window) < 3:
        return g, w, ["样本不足3条，保持参数稳定"]

    expectancy = metrics.get("expectancy_pct", 0.0)
    win_rate = metrics.get("win_rate_pct", 0.0)
    mfe_wr = metrics.get("mfe_win_rate_pct", 0.0)
    notes = []

    # 1. 分类型市值上限微调（Meme vs 叙事价值）
    for p_key, g_key, lo, hi in [
        ("Meme", "max_meme_mc_wan", 200.0, 1500.0),
        ("叙事价值", "max_narrative_mc_wan", 1000.0, 8000.0),
    ]:
        sub = [s for s in window if p_key in s.get("project_type", "")]
        if len(sub) >= 3:
            large_sub = [s["roi"] for s in sub if s["mc_wan"] >= g[g_key] * 0.65]
            small_sub = [s["roi"] for s in sub if s["mc_wan"] < g[g_key] * 0.65]
            if large_sub and (sum(large_sub) / len(large_sub)) < -10.0:
                g[g_key] = _clamp(g[g_key] * 0.90, lo, hi)
                notes.append(f"{p_key}高市值段均值亏损，收紧{g_key}至{g[g_key]}")
            elif expectancy > 10.0 and small_sub and large_sub and (sum(large_sub) / len(large_sub)) > 15.0:
                g[g_key] = _clamp(g[g_key] * 1.08, lo, hi)
                notes.append(f"{p_key}大市值段正期望，适度放宽{g_key}至{g[g_key]}")

    # 2. 底部市值微调
    ultra_micro = [s["roi"] for s in window if s["mc_wan"] < 15.0]
    if len(ultra_micro) >= 3 and (sum(ultra_micro) / len(ultra_micro)) < -15.0:
        g["min_mc_wan"] = _clamp(g["min_mc_wan"] + 2.0, 5.0, 20.0)
        notes.append(f"极微盘(<15W)表现不佳，提高min_mc_wan至{g['min_mc_wan']}")

    # 3. 解耦“选币”与“退出”：若 MFE 命中率高(>=40%)但实盘亏损，说明是退出问题而非入场门槛过松，禁止过度收紧护栏
    if expectancy < 0.0 and mfe_wr >= 40.0:
        notes.append(f"选币MFE命中率达{mfe_wr:.1f}%（多笔曾大涨后回吐），由移动止盈优化退出，保持入场护栏不盲目收紧")
    elif expectancy < 0.0 or win_rate < 35.0:
        g["min_buy_ratio_pct"] = _clamp(g["min_buy_ratio_pct"] + 0.4, 51.0, 56.5)
        g["min_score_threshold"] = _clamp(g["min_score_threshold"] + 0.6, 65.0, 73.5)
        high_pump = [s["roi"] for s in window if s["chg_24h"] > g["sweet_spot_24h_max"]]
        if high_pump and (sum(high_pump) / len(high_pump)) < -8.0:
            g["max_24h_pump_limit"] = _clamp(g["max_24h_pump_limit"] * 0.93, 60.0, 250.0)
            g["sweet_spot_24h_max"] = _clamp(g["sweet_spot_24h_max"] - 2.0, 30.0, 65.0)
            notes.append("高追样本亏损，温和收紧24h涨幅上限")
    elif expectancy > 12.0 and win_rate >= 50.0:
        g["min_score_threshold"] = _clamp(g["min_score_threshold"] - 0.5, 65.0, 73.5)
        notes.append("整体正期望健康，微降门槛扩大捕获")

    # 4. 5维权重基于赢家/输家特征差异做小步长更新（增加 X 心智与赛道热度验证）
    winners = [s for s in window if s["roi"] >= 5.0]
    losers = [s for s in window if s["roi"] < 0.0]
    if winners and losers:
        avg_buy_w = sum(s["buy_ratio"] for s in winners) / len(winners)
        avg_buy_l = sum(s["buy_ratio"] for s in losers) / len(losers)
        if avg_buy_w - avg_buy_l >= 2.0:
            w["buy_pressure"] = w.get("buy_pressure", 0.24) + 0.015

        avg_mc_w = sum(s["mc_wan"] for s in winners) / len(winners)
        avg_mc_l = sum(s["mc_wan"] for s in losers) / len(losers)
        if avg_mc_w < avg_mc_l * 0.8:
            w["mc_odds"] = w.get("mc_odds", 0.18) + 0.015

        avg_x_w = sum(s.get("x_mindshare_score", 0.0) for s in winners) / len(winners)
        avg_x_l = sum(s.get("x_mindshare_score", 0.0) for s in losers) / len(losers)
        if avg_x_w - avg_x_l >= 8.0:
            w["track_heat"] = w.get("track_heat", 0.18) + 0.02

        keys = ["early_timing", "buy_pressure", "mc_odds", "track_heat", "fundamentals"]
        clamped = {k: max(0.10, min(0.38, float(w.get(k, 0.2)))) for k in keys}
        total = sum(clamped.values())
        w = {k: round(clamped[k] / total, 3) for k in keys}

    if not notes:
        notes.append("滚动窗口绩效平稳，仅做小幅权重校准")
    return g, w, notes


def run(skip_llm: bool = False, force_evolve: bool = False):
    log.info("[Job3 V9.0] 启动多源验真、移动止盈结算、Playbook记账与门控自进化引擎...")
    local_data = notifier.load_local_db()
    mem = memory_store.load_memory()
    evo_state = copy.deepcopy(config.DEFAULT_EVOLUTION_STATE)
    if isinstance(local_data.get("evolution_state"), dict):
        evo_state.update(local_data["evolution_state"])
    projects = [normalize_project(p) for p in (local_data.get("projects") or [])]

    alpha_records = feishu_db.get_records(config.TABLE_ID_ALPHA) if config.TABLE_ID_ALPHA else []

    # 1. 仅对 status == "open" 的标的批量拉取 DexScreener 实时报价
    open_projects = [p for p in projects if p.get("status", "open") == "open" and p["contract"]]
    batch_items = [{"chain": p["chain"], "contract": p["contract"]} for p in open_projects]
    for r in alpha_records[:15]:
        f = r.get("fields") or {}
        c_addr = _safe_str(f.get("合约地址"))
        c_chain = _safe_str(f.get("所在公链"), "solana").lower()
        if c_addr:
            batch_items.append({"chain": c_chain, "contract": c_addr})

    dex_quotes = _batch_fetch_dexscreener_prices(batch_items)

    # 2. 对未命中 DexScreener 或偏离 > 3倍的 open 标的并发拉取 GeckoTerminal 交叉验真
    gecko_targets = []
    for p in open_projects:
        key = (p["chain"].lower(), p["contract"].lower())
        entry_p = p["recommended_price"] or p["price"]
        if entry_p <= 0:
            continue
        dq = dex_quotes.get(key)
        if (dq is None) or (dq[0] / entry_p > 3.0) or (dq[0] / entry_p < 0.33):
            gecko_targets.append((key, p["chain"], p["contract"]))

    gecko_quotes = {}
    if gecko_targets:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda t: _fetch_geckoterminal_token_price(t[1], t[2]), gecko_targets))
            for (key, _, _), gq in zip(gecko_targets, results):
                if gq:
                    gecko_quotes[key] = gq

    now_str = datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M")
    mature_samples = []
    mature_rois = []
    mature_peaks = []
    type_buckets = {}
    root_cause_counts = {}
    closed_count = 0
    best_pick = ("暂无", -999.0)
    worst_pick = ("暂无", 999.0)

    for p in projects:
        sym = p["symbol"]
        entry_price = p["recommended_price"] or p["price"]
        if entry_price <= 0 or not sym:
            continue

        # 清理历史异常脏极值
        if p.get("peak_roi_pct", 0.0) > 5000.0 or (p["peak_price"] / entry_price) > 50.0:
            p["peak_price"] = entry_price
            p["peak_roi_pct"] = 0.0
            p["roi_history"] = [0.0]

        hold_hours = _hours_since_found(p.get("found_at", ""))
        key = (p["chain"].lower(), p["contract"].lower())
        cid = _safe_str(p.get("coingecko_id") or p.get("id"))

        if p.get("status", "open") == "open":
            ref_p = p["live_price"] if (p["live_price"] > 0 and p["live_price"] / entry_price <= 50.0) else entry_price
            live_price = verify_and_resolve_price(
                symbol=sym,
                chain=p["chain"],
                contract=p["contract"],
                coin_id=cid,
                ref_price=ref_p,
                dex_quote=dex_quotes.get(key),
                gecko_quote=gecko_quotes.get(key),
            )

            if live_price and live_price > 0:
                roi = round((live_price - entry_price) / entry_price * 100, 2)
                p["live_price"] = live_price
                p["live_roi_pct"] = roi

                peak_price = max(p["peak_price"], live_price, entry_price)
                p["peak_price"] = peak_price
                peak_roi = round((peak_price - entry_price) / entry_price * 100, 2)
                p["peak_roi_pct"] = peak_roi
                p["max_drawdown_pct"] = round(min(p["max_drawdown_pct"], min(0.0, roi)), 2)

                hist = [x for x in (p.get("roi_history") or []) if isinstance(x, (int, float)) and abs(x) <= 5000.0]
                hist.append(roi)
                p["roi_history"] = hist[-12:]

                # V9.0 止盈 / 移动止盈 / 保本止损 / 硬止损 / 超期结算
                tp = float(p.get("take_profit_pct") or 60.0)
                sl = float(p.get("stop_loss_pct") or -18.0)
                if roi >= tp:
                    p["status"] = "closed"
                    p["close_reason"] = "take_profit"
                elif peak_roi >= config.TRAILING_STOP_TRIGGER_PCT and roi <= (peak_roi - config.TRAILING_STOP_RETRACE_PCT):
                    p["status"] = "closed"
                    p["close_reason"] = "trailing_take_profit"
                elif peak_roi >= config.TRAILING_BREAKEVEN_TRIGGER_PCT and roi <= 2.0:
                    p["status"] = "closed"
                    p["close_reason"] = "breakeven_stop"
                elif roi <= sl:
                    p["status"] = "closed"
                    p["close_reason"] = "stop_loss"
                elif hold_hours >= config.MAX_HOLD_HOURS:
                    p["status"] = "closed"
                    p["close_reason"] = "time_expiry"

                if p["status"] == "closed":
                    p["closed_at"] = now_str
                    p["closed_price"] = live_price
                    p["closed_roi_pct"] = roi

                p["trend_status"] = _classify_trend_status(
                    roi, p["roi_history"], p.get("status", "open"), p.get("close_reason", "")
                )

        if p.get("status") == "closed":
            closed_count += 1
            eff_roi = float(p.get("closed_roi_pct", p.get("live_roi_pct", 0.0)))
            # V9.0 真实闭环回写 Playbook hits/wins（每笔已平仓仅记账一次）
            if not p.get("playbook_attributed"):
                memory_store.update_playbook_performance(mem, p, eff_roi)
                p["playbook_attributed"] = True
        else:
            eff_roi = float(p.get("live_roi_pct", 0.0))
        p["effective_roi_pct"] = eff_roi

        is_priced = p.get("status") == "closed" or (len(p.get("roi_history") or []) >= 1 and p.get("live_price", 0) > 0)
        if is_priced and (p.get("status") == "closed" or hold_hours >= config.MIN_MATURITY_HOURS):
            mature_rois.append(eff_roi)
            mature_peaks.append(float(p.get("peak_roi_pct") or 0.0))
            type_buckets.setdefault(p["project_type"], []).append(eff_roi)
            rc, rc_lesson = diagnose_trade_root_cause(p, eff_roi)
            p["failure_root_cause"] = rc
            root_cause_counts[rc] = root_cause_counts.get(rc, 0) + 1

            mature_samples.append({
                "symbol": sym,
                "project_type": p["project_type"],
                "mc_wan": p["mc_wan"],
                "buy_ratio": p["buy_ratio"],
                "chg_24h": p["chg_24h"],
                "x_mindshare_score": p.get("x_mindshare_score", 0.0),
                "peak_roi_pct": p.get("peak_roi_pct", 0.0),
                "root_cause": rc,
                "roi": eff_roi,
                "status": p.get("status", "open"),
            })

            if eff_roi > best_pick[1]:
                best_pick = (f"${sym} ({eff_roi:+.1f}%)", eff_roi)
            if eff_roi < worst_pick[1]:
                worst_pick = (f"${sym} ({eff_roi:+.1f}%)", eff_roi)

            if p.get("status") == "closed" or hold_hours >= 12.0:
                outcome = "止盈/盈利" if eff_roi >= 5.0 else ("止损/亏损" if eff_roi < 0.0 else "震荡平盘")
                memory_store.record_case(mem, p, eff_roi, outcome, lesson=rc_lesson, root_cause=rc)

    # 同步飞书表价格
    for r in alpha_records[:15]:
        fields = r.get("fields", {})
        coin_id = _safe_str(fields.get("项目ID"))
        symbol = _safe_str(fields.get("代币符号"))
        c_chain = _safe_str(fields.get("所在公链"), "solana").lower()
        contract_addr = _safe_str(fields.get("合约地址")).lower()
        old_price = _safe_float(fields.get("推荐时价格($)") or fields.get("推荐时价格"), 0.0)
        if old_price <= 0 or (not contract_addr and not coin_id):
            continue
        key = (c_chain, contract_addr)
        new_price = verify_and_resolve_price(
            symbol=symbol,
            chain=c_chain,
            contract=contract_addr,
            coin_id=coin_id,
            ref_price=old_price,
            dex_quote=dex_quotes.get(key),
            gecko_quote=gecko_quotes.get(key),
        )
        if new_price and new_price > 0:
            roi = round((new_price - old_price) / old_price * 100, 2)
            prev_peak = _safe_float(fields.get("最高涨幅(%)"), 0.0)
            if prev_peak > 5000.0:
                prev_peak = roi
            feishu_db.update_record(
                config.TABLE_ID_ALPHA,
                r["record_id"],
                {
                    "实时价格($)": new_price,
                    "当前盈亏(%)": roi,
                    "最高涨幅(%)": max(prev_peak, roi),
                },
            )

    if not mature_rois:
        log.info("尚无成熟回测样本，仅保存最新价格与状态。")
        local_data["projects"] = projects
        local_data["evolution_state"] = evo_state
        notifier.save_local_db(local_data)
        memory_store.save_memory(mem)
        return

    metrics = compute_portfolio_metrics(mature_rois, mature_peaks)
    attribution_lines = []
    for p_type, vals in type_buckets.items():
        m = compute_portfolio_metrics(vals)
        attribution_lines.append(
            f"{p_type}: {len(vals)}笔, 胜率{m['win_rate_pct']}%, 中位{m['median_roi_pct']:+.1f}%, 盈亏比{m['payoff_ratio']}"
        )
    attribution_summary = " | ".join(attribution_lines)

    # 始终刷新看板实时统计指标
    evo_state["win_rate_pct"] = metrics["win_rate_pct"]
    evo_state["mfe_win_rate_pct"] = metrics["mfe_win_rate_pct"]
    evo_state["avg_roi_pct"] = metrics["avg_roi_pct"]
    evo_state["payoff_ratio"] = metrics["payoff_ratio"]
    evo_state["expectancy_pct"] = metrics["expectancy_pct"]
    evo_state["attribution_summary"] = attribution_summary
    evo_state["total_tested"] = len(mature_rois)
    evo_state["closed_count"] = closed_count
    evo_state["best_pick"] = best_pick[0]
    evo_state["worst_pick"] = worst_pick[0]

    # V9.0 门控防空转检查：只有新增已平仓样本达到门槛（或首次 V9 迁移解冻 / 强制进化）才触发新一代参数与规则进化
    last_evolved_closed = int(evo_state.get("last_evolved_closed_count") or 0)
    new_closed_delta = closed_count - last_evolved_closed
    needs_v9_migration = int(evo_state.get("schema_version") or 8) < 9
    should_evolve = (
        force_evolve
        or needs_v9_migration
        or (new_closed_delta >= config.MIN_NEW_CLOSED_FOR_EVOLVE)
        or (last_evolved_closed == 0 and closed_count >= 3)
    )

    if not should_evolve:
        log.info(
            "[Job3 门控跳过进化] 本轮已完成价格与移动止盈更新，新增平仓 %d 笔 < 门槛 %d 笔，跳过空转进化。",
            max(0, new_closed_delta),
            config.MIN_NEW_CLOSED_FOR_EVOLVE,
        )
        local_data["projects"] = projects
        local_data["evolution_state"] = evo_state
        notifier.save_local_db(local_data)
        memory_store.save_memory(mem)
        return

    curr_guardrails = evo_state.get("guardrails") or config.DEFAULT_EVOLUTION_STATE["guardrails"]
    curr_weights = evo_state.get("weights") or config.DEFAULT_EVOLUTION_STATE["weights"]

    # 先检查是否需要解冻历史锁死参数
    curr_guardrails, curr_weights, unstick_notes = _unstick_saturated_guardrails(curr_guardrails, curr_weights, evo_state)
    evo_state["schema_version"] = 9

    # 确定性统计优化器 + 精英保留与回滚检查
    new_guardrails, new_weights, opt_notes = optimize_parameters_deterministic(
        mature_samples, curr_guardrails, curr_weights, metrics
    )
    opt_notes = unstick_notes + opt_notes

    best_exp = float(evo_state.get("best_expectancy_pct", -999.0) or -999.0)
    rolled_back = False
    if len(mature_rois) >= 5 and not unstick_notes:
        if metrics["expectancy_pct"] >= best_exp:
            evo_state["best_expectancy_pct"] = metrics["expectancy_pct"]
            evo_state["best_generation"] = evo_state.get("generation", 1)
            evo_state["best_guardrails"] = copy.deepcopy(curr_guardrails)
            evo_state["best_weights"] = copy.deepcopy(curr_weights)
            evo_state["consecutive_degradations"] = 0
        elif metrics["expectancy_pct"] < best_exp - 5.0:
            degradations = int(evo_state.get("consecutive_degradations", 0)) + 1
            evo_state["consecutive_degradations"] = degradations
            if degradations >= 3 and isinstance(evo_state.get("best_guardrails"), dict):
                new_guardrails = copy.deepcopy(evo_state["best_guardrails"])
                new_weights = copy.deepcopy(evo_state["best_weights"])
                evo_state["consecutive_degradations"] = 0
                rolled_back = True
                opt_notes.append(f"连续3代绩效恶化，已自动回滚至最优代 Gen #{evo_state.get('best_generation', 1)}")

    evo_state["guardrails"] = new_guardrails
    evo_state["weights"] = new_weights

    # 2. LLM 仅负责基于全量真实统计与结构化错因分布提炼归因与可执行 Defense Playbook
    if not skip_llm:
        history_tail = evo_state.get("history", [])[-5:]
        history_str = "\n".join(
            f"- Gen #{h.get('generation')}: 胜率{h.get('win_rate_pct')}%, 期望{h.get('expectancy_pct'):+.1f}%"
            for h in history_tail
        ) or "暂无历史轨迹"
        rc_str = ", ".join(f"{k}:{v}笔" for k, v in sorted(root_cause_counts.items(), key=lambda x: -x[1])[:6])
        sample_digest = "\n".join(
            f"- ${s['symbol']} ({s['project_type']}, 根因={s['root_cause']}): 市值${s['mc_wan']:.1f}万, 买盘{s['buy_ratio']:.1f}%, X热度{s['x_mindshare_score']:.0f}, 峰值{s['peak_roi_pct']:+.1f}% -> 结算{s['roi']:+.1f}%"
            for s in sorted(mature_samples[: config.EVOLVE_ROLLING_WINDOW], key=lambda x: x["roi"])[:12]
        )
        valid_keys_str = ", ".join(sorted(memory_store.VALID_CONDITION_KEYS))

        prompt = f"""你是加密量化基金的首席 Reflexion 复盘与规则架构师。
系统数值参数已由确定性优化器完成调整（摘要：{'; '.join(opt_notes)}）。
你的任务是基于**真实结算数据与错因分布**，提炼客观归因与可执行的防御 Playbook。

【全量成熟样本统计（共 {len(mature_rois)} 笔，已结算 {closed_count} 笔）】
- 结算胜率：{metrics['win_rate_pct']}% | 选币MFE命中率(峰>=25%)：{metrics['mfe_win_rate_pct']}% | 中位数：{metrics['median_roi_pct']:+.2f}%
- 盈亏比：{metrics['payoff_ratio']} | 单笔期望收益：{metrics['expectancy_pct']:+.2f}%
- 分类型归因：{attribution_summary}
- 错因标签分布：{rc_str}
- 最佳：{best_pick[0]} | 最差：{worst_pick[0]}

【历代绩效趋势】
{history_str}

【近期主要亏损与根因明细】
{sample_digest}

严格约束：defense_playbooks 中 conditions 的键名**只能**从以下白名单中选择：{valid_keys_str}（严禁编造其他键名！）。

请严格输出 JSON：
{{
  "evolution_reason": "90字以内客观归因（必须准确引用胜率、MFE命中率与主要错因）",
  "tactical_rules": [
    "铁律1（含明确量化条件）：...",
    "铁律2（含明确量化条件）：...",
    "铁律3（含明确量化条件）：..."
  ],
  "defense_playbooks": [
    {{
      "title": "短规则名",
      "condition_desc": "何时触发降权/避坑",
      "conditions": {{"min_mc_wan": 200.0, "max_buy_ratio": 55.0}},
      "action": "penalize",
      "score_delta": -6.0
    }}
  ]
}}"""
        raw_resp = llm_engine.ask_ai(prompt, role="evolver_agent", temperature=0.2, json_mode=True)
        parsed = llm_engine.extract_json(raw_resp)
        if isinstance(parsed, dict):
            if parsed.get("evolution_reason"):
                evo_state["evolution_reason"] = str(parsed["evolution_reason"]).strip()
            if isinstance(parsed.get("tactical_rules"), list) and parsed["tactical_rules"]:
                evo_state["tactical_rules"] = [str(r) for r in parsed["tactical_rules"][:4]]
            if isinstance(parsed.get("defense_playbooks"), list):
                memory_store.upsert_playbooks(mem, parsed["defense_playbooks"], mode="defense", run_shadow_test=True)
            evo_state["generation"] = int(evo_state.get("generation", 1)) + 1
        else:
            evo_state["evolution_reason"] = f"[统计优化] {'; '.join(opt_notes)}"
            evo_state["generation"] = int(evo_state.get("generation", 1)) + 1
            log.warning("LLM 规则提炼未返回有效 JSON，已完成确定性参数进化。")
    else:
        evo_state["evolution_reason"] = f"[统计优化] {'; '.join(opt_notes)}"
        evo_state["generation"] = int(evo_state.get("generation", 1)) + 1

    evo_state["last_evolved_at"] = now_str
    evo_state["last_evolved_closed_count"] = closed_count

    hist_list = evo_state.get("history") if isinstance(evo_state.get("history"), list) else []
    hist_list.append({
        "generation": evo_state["generation"],
        "at": now_str,
        "win_rate_pct": metrics["win_rate_pct"],
        "mfe_win_rate_pct": metrics["mfe_win_rate_pct"],
        "expectancy_pct": metrics["expectancy_pct"],
        "payoff_ratio": metrics["payoff_ratio"],
        "rolled_back": rolled_back,
    })
    evo_state["history"] = hist_list[-15:]

    if config.TABLE_ID_CONFIG:
        cfg_records = feishu_db.get_records(config.TABLE_ID_CONFIG)
        if cfg_records:
            w_now = evo_state["weights"]
            feishu_w = {
                "价格安全权重": round(w_now.get("early_timing", 0.28) * 100),
                "营销背书权重": round(w_now.get("buy_pressure", 0.24) * 100),
                "市值赔率权重": round(w_now.get("mc_odds", 0.18) * 100),
                "赛道热度权重": round(w_now.get("track_heat", 0.18) * 100),
                "技术实力权重": round(w_now.get("fundamentals", 0.12) * 100),
            }
            feishu_db.update_record(config.TABLE_ID_CONFIG, cfg_records[0]["record_id"], feishu_w)

    local_data["projects"] = projects
    local_data["evolution_state"] = evo_state
    notifier.save_local_db(local_data)
    memory_store.save_memory(mem)
    log.info(
        "[进化完成 -> Gen #%s] 成熟样本:%d (已结算:%d) | 胜率:%s%% | MFE命中:%s%% | 盈亏比:%s | 期望:%+.1f%%",
        evo_state["generation"], len(mature_rois), closed_count,
        metrics["win_rate_pct"], metrics["mfe_win_rate_pct"], metrics["payoff_ratio"], metrics["expectancy_pct"],
    )


if __name__ == "__main__":
    run()