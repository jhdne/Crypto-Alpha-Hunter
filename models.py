# models.py - V10.0 统一数据模型、候选池模型与 V8/V9 -> V10 无损历史归档迁移
import copy
from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import config

TZ_BJ = timezone(timedelta(hours=8))


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _to_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def project_unique_key(item: Dict[str, Any]) -> str:
    """Global unique identifier using chain + contract address (fallback to symbol)."""
    chain = str(item.get("chain") or "unknown").strip().lower()
    contract = str(item.get("contract") or item.get("contract_address") or "").strip().lower()
    if contract:
        return f"{chain}:{contract}"
    symbol = str(item.get("symbol") or "").strip().lower()
    return f"{chain}:{symbol}"


def infer_track_lane(raw: Dict[str, Any]) -> str:
    """确定标的所属策略轨：hot（极速热点轨）或 value（价值深挖轨）"""
    explicit = str(raw.get("track_lane") or "").strip().lower()
    if explicit in ("hot", "value"):
        return explicit
    p_type = str(raw.get("project_type") or raw.get("opp_type") or "")
    if "价值" in p_type or "叙事" in p_type or "协议" in p_type:
        return "value"
    return "hot"


def normalize_project(raw: Dict[str, Any]) -> Dict[str, Any]:
    """
    将 V5–V10 任意结构规范化为 V10 标准标的记录，100% 兼容历史归档与现役看板。
    """
    p = dict(raw or {})

    symbol = str(p.get("symbol") or "").strip().upper()
    name = str(p.get("name") or symbol).strip()
    chain = str(p.get("chain") or "solana").strip().lower()
    contract = str(p.get("contract") or p.get("contract_address") or "").strip()
    pool_address = str(p.get("pool_address") or "").strip()

    track_lane = infer_track_lane(p)
    cohort_version = _to_int(p.get("cohort_version"), 10)

    price = _to_float(p.get("price"), 0.0)
    recommended_price = _to_float(p.get("recommended_price"), price)
    live_price = _to_float(p.get("live_price"), price)

    mc_usd = _to_float(p.get("mc_usd"), 0.0)
    mc_wan = _to_float(p.get("mc_wan"), 0.0)
    if mc_wan <= 0 and p.get("market_cap") is not None:
        mc_wan = _to_float(p.get("market_cap"), 0.0)
    if mc_wan <= 0 and mc_usd > 0:
        mc_wan = round(mc_usd / 10000.0, 2)
    if mc_usd <= 0 and mc_wan > 0:
        mc_usd = round(mc_wan * 10000.0, 2)

    liq_usd = _to_float(p.get("liq_usd"), 0.0)
    liq_wan = _to_float(p.get("liq_wan"), 0.0)
    if liq_wan <= 0 and p.get("liquidity_wan") is not None:
        liq_wan = _to_float(p.get("liquidity_wan"), 0.0)
    if liq_wan <= 0 and liq_usd > 0:
        liq_wan = round(liq_usd / 10000.0, 2)
    if liq_usd <= 0 and liq_wan > 0:
        liq_usd = round(liq_wan * 10000.0, 2)

    vol_24h = _to_float(p.get("vol_24h"), 0.0)
    vol_wan = _to_float(p.get("vol_wan"), 0.0)
    if vol_wan <= 0 and vol_24h > 0:
        vol_wan = round(vol_24h / 10000.0, 2)
    vol_1h = _to_float(p.get("vol_1h"), 0.0)
    vol_5m = _to_float(p.get("vol_5m"), 0.0)
    vol_accel_5m = _to_float(p.get("vol_accel_5m"), 0.0)
    if vol_accel_5m <= 0 and vol_5m > 0 and vol_1h > 0:
        vol_accel_5m = round(vol_5m / max(vol_1h / 12.0, 1.0), 2)

    turnover_24h = _to_float(p.get("turnover_24h"), 0.0)
    if turnover_24h <= 0 and mc_usd > 0 and vol_24h > 0:
        turnover_24h = round((vol_24h / mc_usd) * 100.0, 1)

    chg_5m = _to_float(p.get("chg_5m"), 0.0)
    chg_1h = _to_float(p.get("chg_1h"), _to_float(p.get("change_1h"), 0.0))
    chg_6h = _to_float(p.get("chg_6h"), _to_float(p.get("change_6h"), 0.0))
    chg_24h = _to_float(p.get("chg_24h"), _to_float(p.get("change_24h"), 0.0))
    chg_7d = _to_float(p.get("chg_7d"), _to_float(p.get("change_7d"), 0.0))

    buys_5m = _to_int(p.get("buys_5m"), 0)
    sells_5m = _to_int(p.get("sells_5m"), 0)
    buys_1h = _to_int(p.get("buys_1h"), 0)
    sells_1h = _to_int(p.get("sells_1h"), 0)
    buys_24h = _to_int(p.get("buys_24h"), 0)
    sells_24h = _to_int(p.get("sells_24h"), 0)

    buy_ratio = _to_float(p.get("buy_ratio"), 50.0)
    buy_ratio_1h = _to_float(p.get("buy_ratio_1h"), 0.0)
    if buy_ratio_1h <= 0:
        tot_1h = buys_1h + sells_1h
        buy_ratio_1h = round((buys_1h / tot_1h) * 100.0, 1) if tot_1h > 0 else buy_ratio

    avg_tx_usd_1h = _to_float(p.get("avg_tx_usd_1h"), 0.0)
    if avg_tx_usd_1h <= 0 and (buys_1h + sells_1h) > 0 and vol_1h > 0:
        avg_tx_usd_1h = round(vol_1h / (buys_1h + sells_1h), 1)

    score = _to_float(p.get("score"), _to_float(p.get("final_score"), 0.0))
    default_type = "🏛️ 价值协议" if track_lane == "value" else "⚡ 热点脉冲"
    project_type = str(p.get("project_type") or p.get("opp_type") or default_type)
    report = str(p.get("report") or p.get("ai_report") or "")
    found_at = str(p.get("found_at") or p.get("discovered_at") or "")
    catalyst = str(p.get("catalyst") or "")
    track = str(p.get("track") or ("价值协议" if track_lane == "value" else "链上热点"))
    entry_timing = str(p.get("entry_timing") or ("💎 价值击球区" if track_lane == "value" else "⚡ 早期脉冲"))
    age_label = str(p.get("age_label") or "⚡ 早期标的")
    pool_age_hours = _to_float(p.get("pool_age_hours"), 48.0)

    live_roi_pct = _to_float(p.get("live_roi_pct"), 0.0)
    peak_price = _to_float(p.get("peak_price"), max(recommended_price, live_price))
    peak_roi_pct = _to_float(p.get("peak_roi_pct"), 0.0)
    if peak_roi_pct == 0.0 and recommended_price > 0 and peak_price > 0:
        peak_roi_pct = round((peak_price - recommended_price) / recommended_price * 100.0, 2)
    max_drawdown_pct = _to_float(p.get("max_drawdown_pct"), 0.0)
    roi_history = p.get("roi_history") if isinstance(p.get("roi_history"), list) else []
    trend_status = str(p.get("trend_status") or ("待跟踪" if live_roi_pct == 0 else ("走强" if live_roi_pct > 0 else "回撤")))

    # V10 分批移动止盈与结算状态
    status = str(p.get("status") or "open").strip().lower()
    if status not in ("open", "closed"):
        status = "open"
    closed_at = str(p.get("closed_at") or "")
    closed_price = _to_float(p.get("closed_price"), 0.0)
    closed_roi_pct = _to_float(p.get("closed_roi_pct"), 0.0)
    close_reason = str(p.get("close_reason") or "")
    partial_tp_taken = bool(p.get("partial_tp_taken", False))
    partial_tp_roi_pct = _to_float(p.get("partial_tp_roi_pct"), 0.0)
    partial_tp_portion = _to_float(p.get("partial_tp_portion"), 0.5 if track_lane == "hot" else 0.4)
    if status == "closed":
        effective_roi_pct = closed_roi_pct
    elif partial_tp_taken:
        effective_roi_pct = round(partial_tp_portion * partial_tp_roi_pct + (1.0 - partial_tp_portion) * live_roi_pct, 2)
    else:
        effective_roi_pct = live_roi_pct

    lane_exit = config.VALUE_LANE_DEFAULTS["exit_params"] if track_lane == "value" else config.HOT_LANE_DEFAULTS["exit_params"]
    stop_loss_pct = _to_float(p.get("stop_loss_pct"), lane_exit["hard_sl_pct"])
    take_profit_pct = _to_float(p.get("take_profit_pct"), lane_exit["partial_tp_trigger_pct"])

    cv_score = _to_float(p.get("cv_score"), 65.0)
    cv_signals = p.get("cv_signals") if isinstance(p.get("cv_signals"), list) else []
    cv_confidence = str(p.get("cv_confidence") or "中置信度")
    mc_fdv_ratio = _to_float(p.get("mc_fdv_ratio"), 0.0)
    ath_drop = _to_float(p.get("ath_drop"), 0.0)
    commits_4w = _to_int(p.get("commits_4w"), 0)
    vc_hits = p.get("vc_hits") if isinstance(p.get("vc_hits"), list) else []
    position_tier = str(p.get("position_tier") or ("标准建仓(3%)" if track_lane == "value" else "轻仓狙击(1-2%)"))

    x_mindshare_score = _to_float(p.get("x_mindshare_score"), 0.0)
    x_authors_count = _to_int(p.get("x_authors_count"), 0)
    x_signal_summary = str(p.get("x_signal_summary") or "")
    tvl_usd = _to_float(p.get("tvl_usd"), 0.0)
    tvl_change_7d = _to_float(p.get("tvl_change_7d"), 0.0)
    protocol_fees_24h = _to_float(p.get("protocol_fees_24h"), 0.0)
    mc_to_tvl = _to_float(p.get("mc_to_tvl"), round(mc_usd / tvl_usd, 2) if tvl_usd > 0 and mc_usd > 0 else 0.0)
    ps_ratio = _to_float(
        p.get("ps_ratio"),
        round(mc_usd / (protocol_fees_24h * 365.0), 2) if protocol_fees_24h > 0 and mc_usd > 0 else 0.0,
    )
    fundamental_score = _to_float(p.get("fundamental_score"), 0.0)
    holder_top10_pct = _to_float(p.get("holder_top10_pct"), 0.0)
    matched_playbook_ids = p.get("matched_playbook_ids") if isinstance(p.get("matched_playbook_ids"), list) else []
    failure_root_cause = str(p.get("failure_root_cause") or "")
    is_exploration = bool(p.get("is_exploration", False))
    playbook_attributed = bool(p.get("playbook_attributed", False))
    ledger_recorded = bool(p.get("ledger_recorded", False))
    promoted_from_watchlist = bool(p.get("promoted_from_watchlist", False))
    deep_eval = p.get("deep_eval") if isinstance(p.get("deep_eval"), dict) else {}

    dex_url = str(p.get("dex_url") or "")
    if not dex_url:
        dex_url = (
            f"https://dexscreener.com/{chain}/{contract}"
            if contract
            else f"https://dexscreener.com/search?q={symbol}"
        )

    trade_id = str(p.get("trade_id") or f"{project_unique_key(p)}@{found_at[:16]}")

    p.update({
        "trade_id": trade_id,
        "track_lane": track_lane,
        "cohort_version": cohort_version,
        "name": name,
        "symbol": symbol,
        "chain": chain,
        "contract": contract,
        "pool_address": pool_address,
        "price": price,
        "recommended_price": recommended_price,
        "live_price": live_price,
        "peak_price": peak_price,
        "peak_roi_pct": peak_roi_pct,
        "live_roi_pct": live_roi_pct,
        "max_drawdown_pct": max_drawdown_pct,
        "roi_history": roi_history,
        "trend_status": trend_status,
        "status": status,
        "closed_at": closed_at,
        "closed_price": closed_price,
        "closed_roi_pct": closed_roi_pct,
        "close_reason": close_reason,
        "partial_tp_taken": partial_tp_taken,
        "partial_tp_roi_pct": partial_tp_roi_pct,
        "partial_tp_portion": partial_tp_portion,
        "effective_roi_pct": effective_roi_pct,
        "mc_usd": mc_usd,
        "mc_wan": mc_wan,
        "liq_usd": liq_usd,
        "liq_wan": liq_wan,
        "vol_24h": vol_24h,
        "vol_wan": vol_wan,
        "vol_1h": vol_1h,
        "vol_5m": vol_5m,
        "vol_accel_5m": vol_accel_5m,
        "turnover_24h": turnover_24h,
        "chg_5m": chg_5m,
        "chg_1h": chg_1h,
        "chg_6h": chg_6h,
        "chg_24h": chg_24h,
        "chg_7d": chg_7d,
        "buys_5m": buys_5m,
        "sells_5m": sells_5m,
        "buys_1h": buys_1h,
        "sells_1h": sells_1h,
        "buys_24h": buys_24h,
        "sells_24h": sells_24h,
        "buy_ratio": buy_ratio,
        "buy_ratio_1h": buy_ratio_1h,
        "avg_tx_usd_1h": avg_tx_usd_1h,
        "pool_age_hours": pool_age_hours,
        "age_label": age_label,
        "score": score,
        "project_type": project_type,
        "track": track,
        "entry_timing": entry_timing,
        "catalyst": catalyst,
        "report": report,
        "found_at": found_at,
        "dex_url": dex_url,
        "cv_score": cv_score,
        "cv_signals": cv_signals,
        "cv_confidence": cv_confidence,
        "mc_fdv_ratio": mc_fdv_ratio,
        "ath_drop": ath_drop,
        "commits_4w": commits_4w,
        "vc_hits": vc_hits,
        "position_tier": position_tier,
        "stop_loss_pct": stop_loss_pct,
        "take_profit_pct": take_profit_pct,
        "x_mindshare_score": x_mindshare_score,
        "x_authors_count": x_authors_count,
        "x_signal_summary": x_signal_summary,
        "tvl_usd": tvl_usd,
        "tvl_change_7d": tvl_change_7d,
        "protocol_fees_24h": protocol_fees_24h,
        "mc_to_tvl": mc_to_tvl,
        "ps_ratio": ps_ratio,
        "fundamental_score": fundamental_score,
        "holder_top10_pct": holder_top10_pct,
        "matched_playbook_ids": matched_playbook_ids,
        "failure_root_cause": failure_root_cause,
        "is_exploration": is_exploration,
        "playbook_attributed": playbook_attributed,
        "ledger_recorded": ledger_recorded,
        "promoted_from_watchlist": promoted_from_watchlist,
        "deep_eval": deep_eval,
    })
    return p


def normalize_watchlist_item(raw: Dict[str, Any]) -> Dict[str, Any]:
    """规范化价值项目候选池条目（状态机：WATCHING -> ENTRY_READY / INVALIDATED / EXPIRED）"""
    now_dt = datetime.now(TZ_BJ)
    now_str = now_dt.strftime("%Y-%m-%d %H:%M")
    exp_str = (now_dt + timedelta(days=config.WATCHLIST_CONFIG["default_ttl_days"])).strftime("%Y-%m-%d %H:%M")

    item = dict(raw or {})
    chain = str(item.get("chain") or "solana").strip().lower()
    contract = str(item.get("contract") or "").strip()
    symbol = str(item.get("symbol") or "").strip().upper()
    state = str(item.get("state") or "WATCHING").strip().upper()
    if state not in ("WATCHING", "ENTRY_READY", "INVALIDATED", "EXPIRED"):
        state = "WATCHING"

    price = _to_float(item.get("price"), 0.0)
    mc_usd = _to_float(item.get("mc_usd"), 0.0)
    mc_wan = _to_float(item.get("mc_wan"), round(mc_usd / 10000.0, 2) if mc_usd > 0 else 0.0)
    liq_usd = _to_float(item.get("liq_usd"), 0.0)
    liq_wan = _to_float(item.get("liq_wan"), round(liq_usd / 10000.0, 2) if liq_usd > 0 else 0.0)

    return {
        "key": item.get("key") or project_unique_key({"chain": chain, "contract": contract, "symbol": symbol}),
        "name": str(item.get("name") or symbol).strip(),
        "symbol": symbol,
        "chain": chain,
        "contract": contract,
        "pool_address": str(item.get("pool_address") or "").strip(),
        "coingecko_id": str(item.get("coingecko_id") or "").strip(),
        "track": str(item.get("track") or "价值协议").strip(),
        "dex_url": str(item.get("dex_url") or (f"https://dexscreener.com/{chain}/{contract}" if contract else "")),
        "state": state,
        "price": price,
        "added_price": _to_float(item.get("added_price"), price),
        "mc_usd": mc_usd,
        "mc_wan": mc_wan,
        "liq_usd": liq_usd,
        "liq_wan": liq_wan,
        "vol_24h": _to_float(item.get("vol_24h"), 0.0),
        "vol_wan": _to_float(item.get("vol_wan"), round(_to_float(item.get("vol_24h"), 0.0) / 10000.0, 2)),
        "pool_age_hours": _to_float(item.get("pool_age_hours"), 72.0),
        "tvl_usd": _to_float(item.get("tvl_usd"), 0.0),
        "tvl_change_7d": _to_float(item.get("tvl_change_7d"), 0.0),
        "protocol_fees_24h": _to_float(item.get("protocol_fees_24h"), 0.0),
        "mc_to_tvl": _to_float(item.get("mc_to_tvl"), 0.0),
        "ps_ratio": _to_float(item.get("ps_ratio"), 0.0),
        "mc_fdv_ratio": _to_float(item.get("mc_fdv_ratio"), 0.0),
        "ath_drop": _to_float(item.get("ath_drop"), 0.0),
        "commits_4w": _to_int(item.get("commits_4w"), 0),
        "vc_hits": item.get("vc_hits") if isinstance(item.get("vc_hits"), list) else [],
        "fundamental_score": _to_float(item.get("fundamental_score"), 0.0),
        "ai_score": _to_float(item.get("ai_score"), 0.0),
        "deep_eval": item.get("deep_eval") if isinstance(item.get("deep_eval"), dict) else {},
        "catalyst": str(item.get("catalyst") or ""),
        "report": str(item.get("report") or ""),
        "target_entry_zone": item.get("target_entry_zone") if isinstance(item.get("target_entry_zone"), dict) else {},
        "kline_snapshot": item.get("kline_snapshot") if isinstance(item.get("kline_snapshot"), dict) else {},
        "wait_reason": str(item.get("wait_reason") or "等待4H技术结构回踩或放量突破"),
        "entry_signal_label": str(item.get("entry_signal_label") or ""),
        "invalidate_reason": str(item.get("invalidate_reason") or ""),
        "added_at": str(item.get("added_at") or now_str),
        "last_checked_at": str(item.get("last_checked_at") or now_str),
        "expires_at": str(item.get("expires_at") or exp_str),
        "check_count": _to_int(item.get("check_count"), 1),
    }


def migrate_db_to_v10(db: Dict[str, Any]) -> Dict[str, Any]:
    """
    一次性无损迁移：
    1. 将历史 V8/V9 的 projects 完整归档到 archived_projects（保留给看板查阅，不丢失任何数据）；
    2. 开启干净的 V10 双轨现役池（projects = []）、价值候选池（watchlist_value = []）与双轨进化状态；
    3. 幂等：若已是 schema_version >= 10，仅补全缺失字段不重复迁移。
    """
    if not isinstance(db, dict):
        db = {}

    evo = db.get("evolution_state")
    cur_ver = _to_int((evo or {}).get("schema_version") if isinstance(evo, dict) else 0, 0)

    if cur_ver < 10:
        legacy_projects = [normalize_project({**p, "cohort_version": min(cur_ver or 9, 9)}) for p in (db.get("projects") or []) if isinstance(p, dict)]
        existing_archived = db.get("archived_projects") if isinstance(db.get("archived_projects"), list) else []
        seen_keys = {project_unique_key(x) for x in existing_archived if isinstance(x, dict)}
        for lp in legacy_projects:
            k = project_unique_key(lp)
            if k not in seen_keys:
                seen_keys.add(k)
                existing_archived.append(lp)

        db["archived_projects"] = existing_archived
        db["legacy_evolution_snapshot"] = copy.deepcopy(evo) if isinstance(evo, dict) else {}
        db["projects"] = []
        db["watchlist_value"] = []
        db["evolution_state"] = config.build_default_evolution_state()
        db["funnel_stats"] = {"hot": {}, "value": {}, "updated_at": ""}
        db["schema_version"] = 10
        return db

    # 已是 V10：确保所有子结构完整
    default_evo = config.build_default_evolution_state()
    if not isinstance(db.get("evolution_state"), dict):
        db["evolution_state"] = default_evo
    else:
        lanes = db["evolution_state"].setdefault("lanes", {})
        for lane_key, default_lane in default_evo["lanes"].items():
            if not isinstance(lanes.get(lane_key), dict):
                lanes[lane_key] = copy.deepcopy(default_lane)
            else:
                for sub_k in ("guardrails", "exit_params", "weights"):
                    merged_sub = copy.deepcopy(default_lane[sub_k])
                    if isinstance(lanes[lane_key].get(sub_k), dict):
                        merged_sub.update(lanes[lane_key][sub_k])
                    lanes[lane_key][sub_k] = merged_sub
                for k, v in default_lane.items():
                    lanes[lane_key].setdefault(k, copy.deepcopy(v))

    db.setdefault("archived_projects", [])
    db.setdefault("watchlist_value", [])
    db.setdefault("projects", [])
    db.setdefault("funnel_stats", {"hot": {}, "value": {}, "updated_at": ""})
    db.setdefault("hot_tracks", [])
    db.setdefault("potential_tracks", [])
    db["schema_version"] = 10
    return db
