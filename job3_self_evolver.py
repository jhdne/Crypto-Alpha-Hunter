# job3_self_evolver.py - V10.0 持久化单调账本 + 真分批移动止盈 + 双轨解耦真进化引擎（彻底消灭80条死锁与幻觉铁律）
from concurrent.futures import ThreadPoolExecutor
import argparse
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
from models import migrate_db_to_v10, normalize_project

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
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/tokens/{chunk}", timeout=12)
            if resp.status_code != 200:
                continue
            for p in (resp.json().get("pairs") or []):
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
        if resp.status_code == 200:
            attrs = (resp.json().get("data") or {}).get("attributes") or {}
            p_usd = attrs.get("price_usd")
            if p_usd and float(p_usd) > 0:
                return (float(p_usd), float(attrs.get("total_reserve_in_usd") or 0.0))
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
        res = _SESSION.get(f"https://api.coingecko.com/api/v3/simple/price?ids={coin_id}&vs_currencies=usd", headers=headers, timeout=10).json()
        price = res.get(coin_id, {}).get("usd")
        if price and float(price) > 0:
            return float(price)
    except Exception:
        pass
    return None


def verify_and_resolve_price(symbol: str, chain: str, contract: str, coin_id: str, ref_price: float, dex_quote: tuple = None, gecko_quote: tuple = None):
    candidates = []
    if dex_quote and dex_quote[0] > 0:
        candidates.append(("DexScreener", dex_quote[0], dex_quote[1]))
    if gecko_quote and gecko_quote[0] > 0:
        candidates.append(("GeckoTerminal", gecko_quote[0], gecko_quote[1]))

    if len(candidates) == 2:
        (_, p1, l1), (_, p2, l2) = candidates
        if abs(p1 - p2) / max(min(p1, p2), 1e-12) <= 0.25:
            return p1 if l1 >= l2 else p2
        if ref_price > 0:
            d1, d2 = abs(p1 - ref_price) / ref_price, abs(p2 - ref_price) / ref_price
            return p1 if (l1 >= l2 and d1 <= 20.0) or d2 > 50.0 else p2
        return p1 if l1 >= l2 else p2

    if len(candidates) == 1:
        _, p_val, _ = candidates[0]
        if ref_price > 0 and ((p_val / ref_price) > 50.0 or (p_val / ref_price) < 0.01):
            return None
        return p_val

    if not contract and coin_id:
        cg_p = _fetch_coingecko_price(coin_id)
        if cg_p and ref_price > 0 and 0.01 <= (cg_p / ref_price) <= 50.0:
            return cg_p
        return cg_p
    return None


def _classify_trend_status(roi: float, roi_history: list, status: str = "open", close_reason: str = "", partial_tp: bool = False) -> str:
    if status == "closed":
        if close_reason in ("trailing_take_profit", "take_profit"):
            return "✅ 移动止盈落袋"
        if close_reason == "breakeven_stop":
            return "🛡️ 保本出局"
        if close_reason == "stop_loss":
            return "🛑 触发止损"
        return "⏱️ 到期结算"
    if partial_tp:
        return "🚀 已止盈半仓·追踪中"
    if roi >= 25.0:
        return "主升浪"
    if roi >= 5.0:
        return "稳步走强"
    if len(roi_history) >= 2 and roi > roi_history[-2] and roi > -6.0:
        return "企稳反弹"
    if roi <= -8.0:
        return "破位回撤"
    return "窄幅震荡"


def apply_dual_track_exit_engine(p: dict, live_price: float, hold_hours: float, exit_cfg: dict, now_str: str) -> None:
    entry_price = p["recommended_price"] or p["price"]
    roi = round((live_price - entry_price) / entry_price * 100.0, 2)
    p["live_price"] = live_price
    p["live_roi_pct"] = roi

    peak_price = max(p["peak_price"], live_price, entry_price)
    p["peak_price"] = peak_price
    peak_roi = round((peak_price - entry_price) / entry_price * 100.0, 2)
    p["peak_roi_pct"] = peak_roi
    p["max_drawdown_pct"] = round(min(p["max_drawdown_pct"], min(0.0, roi)), 2)

    hist = [x for x in (p.get("roi_history") or []) if isinstance(x, (int, float)) and abs(x) <= 5000.0]
    hist.append(roi)
    p["roi_history"] = hist[-12:]

    hard_sl = float(exit_cfg.get("hard_sl_pct", p.get("stop_loss_pct") or -18.0))
    partial_trig = float(exit_cfg.get("partial_tp_trigger_pct", 40.0))
    partial_portion = float(exit_cfg.get("partial_tp_portion", 0.50))
    be_floor = float(exit_cfg.get("breakeven_floor_pct", 3.0))
    trail_act = float(exit_cfg.get("trailing_activate_pct", 50.0))
    trail_retrace = float(exit_cfg.get("trailing_retrace_pct", 15.0))
    max_hold = float(exit_cfg.get("max_hold_hours", 36.0))

    if not p.get("partial_tp_taken") and peak_roi >= partial_trig:
        p["partial_tp_taken"] = True
        p["partial_tp_roi_pct"] = max(partial_trig, roi)
        p["partial_tp_portion"] = partial_portion

    close_reason = ""
    if peak_roi >= trail_act and roi <= (peak_roi - trail_retrace):
        close_reason = "trailing_take_profit"
    elif p.get("partial_tp_taken") and roi <= be_floor:
        close_reason = "breakeven_stop"
    elif not p.get("partial_tp_taken") and roi <= hard_sl:
        close_reason = "stop_loss"
    elif hold_hours >= max_hold:
        close_reason = "time_expiry"

    if close_reason:
        p["status"] = "closed"
        p["close_reason"] = close_reason
        p["closed_at"] = now_str
        p["closed_price"] = live_price
        if p.get("partial_tp_taken"):
            realized = round(partial_portion * float(p["partial_tp_roi_pct"]) + (1.0 - partial_portion) * roi, 2)
        else:
            realized = roi
        p["closed_roi_pct"] = realized
        p["effective_roi_pct"] = realized
    else:
        if p.get("partial_tp_taken"):
            p["effective_roi_pct"] = round(partial_portion * float(p["partial_tp_roi_pct"]) + (1.0 - partial_portion) * roi, 2)
        else:
            p["effective_roi_pct"] = roi

    p["trend_status"] = _classify_trend_status(roi, p["roi_history"], p["status"], p.get("close_reason", ""), p.get("partial_tp_taken", False))


def diagnose_trade_root_cause(p: dict, eff_roi: float) -> tuple:
    peak_roi = float(p.get("peak_roi_pct") or 0.0)
    lane = p.get("track_lane", "hot")
    vol_accel = float(p.get("vol_accel_5m") or 0.0)
    chg_24h = float(p.get("chg_24h") or 0.0)
    liq_wan = float(p.get("liq_wan") or 0.0)

    if eff_roi >= 5.0:
        if p.get("partial_tp_taken"):
            return "partial_and_trail_win", f"分批移动止盈成功(峰{peak_roi:+.1f}% -> 综合落袋{eff_roi:+.1f}%)"
        return "healthy_runner", f"买点切入有效(峰{peak_roi:+.1f}% -> {eff_roi:+.1f}%)"

    if peak_roi >= 25.0 and eff_roi < 0.0:
        return "exit_too_late_mfe", f"选币有效(峰+{peak_roi:.1f}%)但退出过晚回吐至{eff_roi:+.1f}%"
    if eff_roi <= -70.0 or liq_wan < 1.5:
        return "rug_or_liq_drain", f"疑似抽池/深度砸盘(LP=${liq_wan:.1f}W)，深亏{eff_roi:+.1f}%"
    if lane == "hot" and chg_24h >= 120.0:
        return "chasing_top", f"入场前24h已高涨+{chg_24h:.1f}%，接盘回撤{eff_roi:+.1f}%"
    if lane == "hot" and vol_accel < 1.3:
        return "weak_momentum", f"入场时5m量能加速不足({vol_accel:.1f}x)，缺乏接力"
    if lane == "value":
        return "value_timing_or_thesis_miss", f"价值协议买点偏早或基本面催化未兑现({eff_roi:+.1f}%)"
    return "false_breakout", f"短线假突破打损({eff_roi:+.1f}%)"


def compute_lane_metrics(trades: list, mfe_threshold: float = 25.0) -> dict:
    if not trades:
        return {
            "count": 0,
            "win_rate_pct": 0.0,
            "mfe_hit_rate_pct": 0.0,
            "immediate_sl_rate_pct": 0.0,
            "profit_capture_ratio": 0.0,
            "avg_roi_pct": 0.0,
            "median_roi_pct": 0.0,
            "payoff_ratio": 1.0,
            "expectancy_pct": 0.0,
        }

    rois = [max(-99.0, min(500.0, float(t.get("realized_roi_pct") or 0.0))) for t in trades]
    peaks = [max(0.0, min(500.0, float(t.get("peak_roi_pct") or 0.0))) for t in trades]

    wins = [r for r in rois if r >= 5.0]
    losses = [r for r in rois if r < 0.0]
    win_rate = len(wins) / len(rois)
    loss_rate = len(losses) / len(rois)

    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss_abs = (abs(sum(losses)) / len(losses)) if losses else 10.0
    payoff_ratio = round(min(10.0, avg_win / max(avg_loss_abs, 1.0)), 2) if wins else 0.5
    expectancy = round(win_rate * avg_win - loss_rate * avg_loss_abs, 2)

    mfe_hits = [i for i, pk in enumerate(peaks) if pk >= mfe_threshold]
    mfe_hit_rate = round((len(mfe_hits) / len(trades)) * 100.0, 1)

    imm_sl = [i for i in range(len(trades)) if rois[i] <= -10.0 and peaks[i] < 8.0]
    immediate_sl_rate = round((len(imm_sl) / len(trades)) * 100.0, 1)

    if mfe_hits:
        ratios = [max(0.0, min(1.2, rois[i] / max(peaks[i], 1.0))) for i in mfe_hits]
        profit_capture = round((sum(ratios) / len(ratios)) * 100.0, 1)
    else:
        profit_capture = 0.0

    return {
        "count": len(trades),
        "win_rate_pct": round(win_rate * 100.0, 1),
        "mfe_hit_rate_pct": mfe_hit_rate,
        "immediate_sl_rate_pct": immediate_sl_rate,
        "profit_capture_ratio": profit_capture,
        "avg_roi_pct": round(sum(rois) / len(rois), 2),
        "median_roi_pct": round(statistics.median(rois), 2),
        "payoff_ratio": payoff_ratio,
        "expectancy_pct": expectancy,
    }


def optimize_lane_decoupled(lane_name: str, lane_trades: list, lane_evo: dict, metrics: dict) -> tuple:
    g = copy.deepcopy(lane_evo["guardrails"])
    ex = copy.deepcopy(lane_evo["exit_params"])
    w = copy.deepcopy(lane_evo["weights"])
    window = lane_trades[-config.EVOLVE_ROLLING_WINDOW :]
    notes = []

    exp = metrics["expectancy_pct"]
    mfe_hr = metrics["mfe_hit_rate_pct"]
    imm_sl = metrics["immediate_sl_rate_pct"]
    cap_ratio = metrics["profit_capture_ratio"]
    wr = metrics["win_rate_pct"]

    if len(window) < 3:
        return g, ex, w, [f"{lane_name}轨样本不足3笔，保持基线观察"]

    if mfe_hr >= 40.0 and (exp < 5.0 or cap_ratio < 45.0):
        old_tp, old_tr = ex["partial_tp_trigger_pct"], ex["trailing_retrace_pct"]
        ex["partial_tp_trigger_pct"] = _clamp(old_tp - 4.0, 25.0, 60.0)
        ex["trailing_retrace_pct"] = _clamp(old_tr - 1.5, 10.0, 22.0)
        notes.append(
            f"[{lane_name}退出优化] 选币MFE命中率达{mfe_hr:.1f}%但利润捕获率仅{cap_ratio:.1f}%，"
            f"保持入场护栏不变，仅优化分批止盈({old_tp}%->{ex['partial_tp_trigger_pct']}%)与移动回撤({old_tr}%->{ex['trailing_retrace_pct']}%)"
        )
    elif exp < 0.0 or imm_sl >= 40.0 or mfe_hr < 30.0:
        if lane_name == "hot":
            if imm_sl >= 35.0:
                g["min_vol_accel_5m"] = _clamp(g["min_vol_accel_5m"] + 0.15, 1.2, 2.8)
                g["min_buy_ratio_1h"] = _clamp(g["min_buy_ratio_1h"] + 0.8, 52.0, 60.0)
                notes.append(f"[hot入场收紧] 即刻打损率{imm_sl:.1f}%偏高，提升5m加速至{g['min_vol_accel_5m']}x、1h买盘至{g['min_buy_ratio_1h']}%")
            high_pump_l = [t["realized_roi_pct"] for t in window if float(t.get("chg_24h") or 0) > 100.0]
            if len(high_pump_l) >= 2 and (sum(high_pump_l) / len(high_pump_l)) < -8.0:
                g["max_24h_pump_limit"] = _clamp(g["max_24h_pump_limit"] * 0.90, 80.0, 220.0)
                notes.append(f"[hot防追高] 24h高涨标的均值亏损，收紧max_24h_pump_limit至+{g['max_24h_pump_limit']}%")
            if not notes:
                g["min_score_threshold"] = _clamp(g["min_score_threshold"] + 1.0, 65.0, 76.0)
                notes.append(f"[hot期望修复] 当前期望{exp:+.1f}%/胜率{wr:.1f}%，温和提高入场门槛至{g['min_score_threshold']}")
        else:
            g["min_fundamental_score"] = _clamp(g["min_fundamental_score"] + 2.0, 62.0, 80.0)
            g["min_ai_score"] = _clamp(g["min_ai_score"] + 1.5, 65.0, 80.0)
            notes.append(f"[value深挖收紧] 期望{exp:+.1f}%/MFE{mfe_hr:.1f}%，抬高基本面门槛至{g['min_fundamental_score']}、深评门槛至{g['min_ai_score']}")
    elif exp >= 12.0 and wr >= 48.0:
        if lane_name == "hot":
            g["min_score_threshold"] = _clamp(g["min_score_threshold"] - 0.8, 65.0, 76.0)
            notes.append(f"[hot正期望扩容] 期望+{exp:.1f}%健康，温和下调门槛至{g['min_score_threshold']}扩大捕获")
        else:
            g["min_fundamental_score"] = _clamp(g["min_fundamental_score"] - 1.0, 62.0, 80.0)
            notes.append(f"[value正期望扩容] 期望+{exp:.1f}%健康，微调基本面门槛至{g['min_fundamental_score']}")
    else:
        notes.append(f"[{lane_name}稳健校准] 期望{exp:+.1f}%、MFE命中{mfe_hr:.1f}%，维持当前护栏并微调因子权重")

    winners = [t for t in window if float(t.get("realized_roi_pct") or 0) >= 5.0]
    losers = [t for t in window if float(t.get("realized_roi_pct") or 0) < 0.0]
    if lane_name == "hot" and winners and losers:
        avg_acc_w = sum(float(t.get("vol_accel_5m") or 0) for t in winners) / len(winners)
        avg_acc_l = sum(float(t.get("vol_accel_5m") or 0) for t in losers) / len(losers)
        if avg_acc_w - avg_acc_l >= 0.4:
            w["momentum_5m_1h"] = w.get("momentum_5m_1h", 0.34) + 0.02
        avg_b_w = sum(float(t.get("buy_ratio_1h") or 50) for t in winners) / len(winners)
        avg_b_l = sum(float(t.get("buy_ratio_1h") or 50) for t in losers) / len(losers)
        if avg_b_w - avg_b_l >= 2.5:
            w["buy_pressure"] = w.get("buy_pressure", 0.24) + 0.02
        clamped = {k: max(0.08, min(0.42, float(v))) for k, v in w.items()}
        tot = sum(clamped.values())
        w = {k: round(v / tot, 3) for k, v in clamped.items()}

    return g, ex, w, notes


def synthesize_verified_rules(evo_state: dict, mem: dict) -> list:
    hot_g = evo_state["lanes"]["hot"]["guardrails"]
    hot_ex = evo_state["lanes"]["hot"]["exit_params"]
    val_g = evo_state["lanes"]["value"]["guardrails"]
    val_ex = evo_state["lanes"]["value"]["exit_params"]

    rules = [
        f"【热点轨硬闸门】市值${hot_g['min_mc_wan']:.0f}W~${hot_g['max_mc_wan']:.0f}W，5m放量>={hot_g['min_vol_accel_5m']:.2f}x，1h买盘>={hot_g['min_buy_ratio_1h']:.1f}%，均笔>=${hot_g['min_avg_tx_usd_1h']:.0f}；+{hot_ex['partial_tp_trigger_pct']:.0f}%止盈半仓并保本，+{hot_ex['trailing_activate_pct']:.0f}%起{hot_ex['trailing_retrace_pct']:.0f}%移动回撤。",
        f"【价值轨+候选池】仅链上DEX协议(${val_g['min_mc_wan']:.0f}W~${val_g['max_mc_wan']:.0f}W)，基本面>={val_g['min_fundamental_score']:.0f}且深评>={val_g['min_ai_score']:.0f}；未到买点入候选池等4H回踩/突破；+{val_ex['partial_tp_trigger_pct']:.0f}%止盈4成，止损{val_ex['hard_sl_pct']:.0f}%。",
    ]
    active_pbs = [pb for pb in (mem.get("playbooks") or []) if pb.get("active", True)]
    if active_pbs:
        pb = active_pbs[0]
        rules.append(f"【影子验证Playbook】{pb.get('title')}（{pb.get('condition_desc')}，动作={pb.get('action')}，历史胜率{int(pb.get('win_rate', 0.5)*100)}%）。")
    return rules


def run(skip_llm: bool = False, force_evolve: bool = False):
    log.info("[Job3 V10.0] 启动多源验真、分批移动止盈、持久化单调账本与双轨解耦真进化...")
    local_data = migrate_db_to_v10(notifier.load_local_db())
    mem = memory_store.load_memory()
    ledger = memory_store.load_ledger()
    evo_state = local_data["evolution_state"]
    projects = [normalize_project(p) for p in (local_data.get("projects") or [])]

    open_projects = [p for p in projects if p.get("status", "open") == "open" and p["contract"]]
    batch_items = [{"chain": p["chain"], "contract": p["contract"]} for p in open_projects]
    dex_quotes = _batch_fetch_dexscreener_prices(batch_items)

    gecko_targets = []
    for p in open_projects:
        key = (p["chain"].lower(), p["contract"].lower())
        entry_p = p["recommended_price"] or p["price"]
        if entry_p <= 0:
            continue
        dq = dex_quotes.get(key)
        if dq is None or (dq[0] / entry_p > 3.0) or (dq[0] / entry_p < 0.33):
            gecko_targets.append((key, p["chain"], p["contract"]))

    gecko_quotes = {}
    if gecko_targets:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda t: _fetch_geckoterminal_token_price(t[1], t[2]), gecko_targets))
            for (key, _, _), gq in zip(gecko_targets, results):
                if gq:
                    gecko_quotes[key] = gq

    now_str = datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M")

    for p in projects:
        entry_price = p["recommended_price"] or p["price"]
        if entry_price <= 0 or not p["symbol"]:
            continue

        if p.get("peak_roi_pct", 0.0) > 5000.0 or (p["peak_price"] / entry_price) > 50.0:
            p["peak_price"] = entry_price
            p["peak_roi_pct"] = 0.0
            p["roi_history"] = [0.0]

        lane = p["track_lane"]
        exit_cfg = evo_state["lanes"][lane]["exit_params"]
        hold_hours = _hours_since_found(p.get("found_at", ""))
        key = (p["chain"].lower(), p["contract"].lower())
        cid = _safe_str(p.get("coingecko_id") or p.get("id"))

        if p.get("status", "open") == "open":
            ref_p = p["live_price"] if (p["live_price"] > 0 and p["live_price"] / entry_price <= 50.0) else entry_price
            live_price = verify_and_resolve_price(
                p["symbol"], p["chain"], p["contract"], cid, ref_p,
                dex_quote=dex_quotes.get(key), gecko_quote=gecko_quotes.get(key),
            )
            if live_price and live_price > 0:
                apply_dual_track_exit_engine(p, live_price, hold_hours, exit_cfg, now_str)

        if p.get("status") == "closed":
            eff_roi = float(p.get("closed_roi_pct", p.get("effective_roi_pct", 0.0)))
            rc, rc_lesson = diagnose_trade_root_cause(p, eff_roi)
            p["failure_root_cause"] = rc
            if not p.get("playbook_attributed"):
                memory_store.update_playbook_performance(mem, p, eff_roi)
                p["playbook_attributed"] = True
            if not p.get("ledger_recorded"):
                memory_store.append_closed_trade(ledger, p)
                p["ledger_recorded"] = True
            outcome = "止盈/盈利" if eff_roi >= 5.0 else ("止损/亏损" if eff_roi < 0.0 else "震荡平盘")
            memory_store.record_case(mem, p, eff_roi, outcome, lesson=rc_lesson, root_cause=rc)

    all_ledger_trades = ledger.get("trades") or []
    any_evolved = False
    combined_reasons = []

    for lane_name, min_new_gate, mfe_thresh in [
        ("hot", config.MIN_NEW_CLOSED_FOR_EVOLVE, 25.0),
        ("value", config.MIN_NEW_CLOSED_VALUE_EVOLVE, 20.0),
    ]:
        lane_evo = evo_state["lanes"][lane_name]
        lane_trades = [t for t in all_ledger_trades if t.get("track_lane") == lane_name]
        total_closed_lane = int((ledger.get("lane_counts") or {}).get(lane_name) or len(lane_trades))
        metrics = compute_lane_metrics(lane_trades[-config.EVOLVE_ROLLING_WINDOW :], mfe_threshold=mfe_thresh)

        lane_evo["total_closed_ever"] = total_closed_lane
        lane_evo["win_rate_pct"] = metrics["win_rate_pct"]
        lane_evo["mfe_hit_rate_pct"] = metrics["mfe_hit_rate_pct"]
        lane_evo["immediate_sl_rate_pct"] = metrics["immediate_sl_rate_pct"]
        lane_evo["profit_capture_ratio"] = metrics["profit_capture_ratio"]
        lane_evo["avg_roi_pct"] = metrics["avg_roi_pct"]
        lane_evo["median_roi_pct"] = metrics["median_roi_pct"]
        lane_evo["payoff_ratio"] = metrics["payoff_ratio"]
        lane_evo["expectancy_pct"] = metrics["expectancy_pct"]

        last_ev_cnt = int(lane_evo.get("last_evolved_total_closed") or 0)
        delta_closed = total_closed_lane - last_ev_cnt
        should_evolve = force_evolve or (delta_closed >= min_new_gate)

        if not should_evolve or len(lane_trades) < 3:
            continue

        new_g, new_ex, new_w, opt_notes = optimize_lane_decoupled(lane_name, lane_trades, lane_evo, metrics)

        best_exp = float(lane_evo.get("best_expectancy_pct", -999.0))
        rolled_back = False
        if len(lane_trades) >= 5:
            if metrics["expectancy_pct"] >= best_exp:
                lane_evo["best_expectancy_pct"] = metrics["expectancy_pct"]
                lane_evo["best_generation"] = lane_evo["generation"]
                lane_evo["best_guardrails"] = copy.deepcopy(lane_evo["guardrails"])
                lane_evo["best_exit_params"] = copy.deepcopy(lane_evo["exit_params"])
                lane_evo["best_weights"] = copy.deepcopy(lane_evo["weights"])
                lane_evo["consecutive_degradations"] = 0
            elif metrics["expectancy_pct"] < best_exp - 5.0:
                lane_evo["consecutive_degradations"] = int(lane_evo.get("consecutive_degradations") or 0) + 1
                if lane_evo["consecutive_degradations"] >= 3 and lane_evo.get("best_guardrails"):
                    new_g = copy.deepcopy(lane_evo["best_guardrails"])
                    new_ex = copy.deepcopy(lane_evo.get("best_exit_params") or new_ex)
                    new_w = copy.deepcopy(lane_evo.get("best_weights") or new_w)
                    lane_evo["consecutive_degradations"] = 0
                    rolled_back = True
                    opt_notes.append(f"{lane_name}轨连续3代恶化，自动回滚至最优 Gen #{lane_evo['best_generation']}")

        lane_evo["guardrails"] = new_g
        lane_evo["exit_params"] = new_ex
        lane_evo["weights"] = new_w

        reason_text = "; ".join(opt_notes)
        if not skip_llm and llm_engine.has_any_llm_key():
            valid_keys_str = ", ".join(sorted(memory_store.VALID_CONDITION_KEYS))
            digest = "\n".join(
                f"- ${t['symbol']} (根因={t.get('root_cause')}): 市值${t.get('mc_wan')}W, 5m加速{t.get('vol_accel_5m')}x, 1h买盘{t.get('buy_ratio_1h')}%, 峰{t.get('peak_roi_pct'):+.1f}% -> 实盘{t.get('realized_roi_pct'):+.1f}%"
                for t in sorted(lane_trades[-20:], key=lambda x: x.get("realized_roi_pct", 0.0))[:10]
            )
            prompt = f"""你是加密量化基金的 Reflexion 规则工程师。当前正在复盘【{lane_name}轨】。
确定性优化摘要：{reason_text}
统计：平仓{total_closed_lane}笔 | 胜率{metrics['win_rate_pct']}% | MFE命中{metrics['mfe_hit_rate_pct']}% | 利润捕获{metrics['profit_capture_ratio']}% | 期望{metrics['expectancy_pct']:+.1f}%
明细：
{digest}

仅允许从以下白名单键名构造 defense_playbooks：{valid_keys_str}（请务必包含 "track_lane": "{lane_name}"）。
严格返回 JSON：
{{
  "evolution_reason": "80字内客观归因",
  "defense_playbooks": [
    {{"title": "短规则名", "condition_desc": "触发条件说明", "conditions": {{"track_lane": "{lane_name}", "min_mc_wan": 250.0}}, "action": "penalize", "score_delta": -6.0}}
  ]
}}"""
            parsed = llm_engine.extract_json(llm_engine.ask_ai(prompt, role="evolver_agent", temperature=0.2, json_mode=True))
            if isinstance(parsed, dict):
                if parsed.get("evolution_reason"):
                    reason_text = f"{str(parsed['evolution_reason']).strip()} ({reason_text})"
                if isinstance(parsed.get("defense_playbooks"), list):
                    memory_store.upsert_playbooks(mem, parsed["defense_playbooks"], mode="defense", run_shadow_test=True)

        lane_evo["generation"] = int(lane_evo.get("generation") or 1) + 1
        lane_evo["last_evolved_at"] = now_str
        lane_evo["last_evolved_total_closed"] = total_closed_lane
        lane_evo["evolution_reason"] = reason_text
        lane_evo.setdefault("history", []).append({
            "generation": lane_evo["generation"],
            "at": now_str,
            "total_closed": total_closed_lane,
            "win_rate_pct": metrics["win_rate_pct"],
            "mfe_hit_rate_pct": metrics["mfe_hit_rate_pct"],
            "profit_capture_ratio": metrics["profit_capture_ratio"],
            "expectancy_pct": metrics["expectancy_pct"],
            "rolled_back": rolled_back,
        })
        lane_evo["history"] = lane_evo["history"][-20:]
        any_evolved = True
        combined_reasons.append(f"[{lane_name.upper()} Gen#{lane_evo['generation']}] {reason_text}")

    all_metrics = compute_lane_metrics(all_ledger_trades[-config.EVOLVE_ROLLING_WINDOW :])
    hot_m = evo_state["lanes"]["hot"]
    val_m = evo_state["lanes"]["value"]

    evo_state["total_closed_ever"] = int(ledger.get("total_closed_ever") or 0)
    evo_state["closed_count"] = evo_state["total_closed_ever"]
    evo_state["total_tested"] = len(all_ledger_trades)
    evo_state["win_rate_pct"] = all_metrics["win_rate_pct"]
    evo_state["mfe_win_rate_pct"] = all_metrics["mfe_hit_rate_pct"]
    evo_state["avg_roi_pct"] = all_metrics["avg_roi_pct"]
    evo_state["payoff_ratio"] = all_metrics["payoff_ratio"]
    evo_state["expectancy_pct"] = all_metrics["expectancy_pct"]
    evo_state["attribution_summary"] = (
        f"⚡ 热点轨: {hot_m['total_closed_ever']}笔, 胜率{hot_m['win_rate_pct']}%, MFE{hot_m['mfe_hit_rate_pct']}%, 期望{hot_m['expectancy_pct']:+.1f}% | "
        f"🏛️ 价值轨: {val_m['total_closed_ever']}笔, 胜率{val_m['win_rate_pct']}%, MFE{val_m['mfe_hit_rate_pct']}%, 期望{val_m['expectancy_pct']:+.1f}%"
    )
    evo_state["guardrails"]["min_mc_wan"] = hot_m["guardrails"]["min_mc_wan"]
    evo_state["guardrails"]["max_meme_mc_wan"] = hot_m["guardrails"]["max_mc_wan"]
    evo_state["guardrails"]["max_narrative_mc_wan"] = val_m["guardrails"]["max_mc_wan"]
    evo_state["guardrails"]["max_24h_pump_limit"] = hot_m["guardrails"]["max_24h_pump_limit"]
    evo_state["tactical_rules"] = synthesize_verified_rules(evo_state, mem)

    if all_ledger_trades:
        best_t = max(all_ledger_trades, key=lambda x: x.get("realized_roi_pct", -999))
        worst_t = min(all_ledger_trades, key=lambda x: x.get("realized_roi_pct", 999))
        evo_state["best_pick"] = f"${best_t['symbol']} ({best_t['realized_roi_pct']:+.1f}%)"
        evo_state["worst_pick"] = f"${worst_t['symbol']} ({worst_t['realized_roi_pct']:+.1f}%)"

    if any_evolved:
        evo_state["generation"] = max(hot_m["generation"], val_m["generation"])
        evo_state["last_evolved_at"] = now_str
        evo_state["last_evolved_closed_count"] = evo_state["total_closed_ever"]
        evo_state["evolution_reason"] = " | ".join(combined_reasons)
        log.info("[V10 进化触发成功] %s", evo_state["evolution_reason"])
    else:
        log.info(
            "[V10 门控待命] 价格与移动止盈已同步 | 持久化累计平仓: hot=%d, value=%d",
            hot_m["total_closed_ever"], val_m["total_closed_ever"],
        )

    # 同步飞书多维表格（仅在配置了 TABLE_ID_ALPHA 时触发）
    if config.TABLE_ID_ALPHA:
        alpha_records = feishu_db.get_records(config.TABLE_ID_ALPHA)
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
                symbol=symbol, chain=c_chain, contract=contract_addr, coin_id=coin_id,
                ref_price=old_price, dex_quote=dex_quotes.get(key), gecko_quote=gecko_quotes.get(key),
            )
            if new_price and new_price > 0:
                roi = round((new_price - old_price) / old_price * 100.0, 2)
                prev_peak = _safe_float(fields.get("最高涨幅(%)"), 0.0)
                if prev_peak > 5000.0:
                    prev_peak = roi
                feishu_db.update_record(
                    config.TABLE_ID_ALPHA,
                    r["record_id"],
                    {"实时价格($)": new_price, "当前盈亏(%)": roi, "最高涨幅(%)": max(prev_peak, roi)},
                )

    local_data["projects"] = projects
    local_data["evolution_state"] = evo_state
    notifier.save_local_db(local_data)
    memory_store.save_memory(mem)
    memory_store.save_ledger(ledger)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crypto Alpha Hunter V10.0 分批移动止盈与双轨进化引擎")
    parser.add_argument("--force", action="store_true", help="忽略新增平仓门控，强制触发双轨进化检查")
    parser.add_argument("--skip-llm", action="store_true", help="跳过 LLM Playbook 提炼，仅运行确定性统计优化")
    args = parser.parse_args()
    run(skip_llm=args.skip_llm, force_evolve=args.force)
