# watchlist_engine.py - V10.1 价值项目候选池状态机 + GeckoTerminal 4H K线买点择时与蜡烛数据持久化引擎
from datetime import datetime, timedelta, timezone
import math
import requests
import config
from logger import get_logger
from models import normalize_watchlist_item, project_unique_key

log = get_logger("watchlist_engine")
_SESSION = requests.Session()
TZ_BJ = timezone(timedelta(hours=8))

GECKO_NET_MAP = {
    "solana": "solana",
    "eth": "eth",
    "ethereum": "eth",
    "base": "base",
    "bsc": "bsc",
    "arbitrum": "arbitrum",
    "optimism": "optimism",
    "polygon": "polygon_pos",
    "avax": "avax",
    "avalanche": "avax",
    "sui": "sui-network",
    "ton": "ton",
}


def _now_dt() -> datetime:
    return datetime.now(TZ_BJ)


def _now_str() -> str:
    return _now_dt().strftime("%Y-%m-%d %H:%M")


def _parse_dt(ts_str: str):
    if not ts_str:
        return None
    try:
        return datetime.strptime(ts_str[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TZ_BJ)
    except Exception:
        return None


def _round_price(val: float) -> float:
    """按价格量级智能保留有效精度，避免 JSON 体积膨胀"""
    v = float(val or 0.0)
    if v <= 0:
        return 0.0
    if v < 0.0001:
        return round(v, 10)
    if v < 0.01:
        return round(v, 8)
    if v < 10.0:
        return round(v, 6)
    return round(v, 4)


def calc_ema(values: list, period: int) -> float:
    if not values:
        return 0.0
    k = 2.0 / (period + 1.0)
    ema = float(values[0])
    for v in values[1:]:
        ema = float(v) * k + ema * (1.0 - k)
    return ema


def calc_rsi(closes: list, period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains = []
    losses = []
    for i in range(1, len(closes)):
        diff = float(closes[i]) - float(closes[i - 1])
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss <= 1e-12:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def calc_bb_width_pct(closes: list, period: int = 20) -> float:
    if len(closes) < period:
        return 20.0
    window = [float(x) for x in closes[-period:]]
    mean = sum(window) / period
    if mean <= 1e-12:
        return 20.0
    var = sum((x - mean) ** 2 for x in window) / period
    std = math.sqrt(var)
    return round((4.0 * std / mean) * 100.0, 2)


def resolve_pool_address(chain: str, contract: str) -> str:
    """若缺少 pool_address，从 GeckoTerminal 按合约查询流动性最大的主池地址"""
    net = GECKO_NET_MAP.get(chain.lower().strip())
    if not net or not contract:
        return ""
    try:
        resp = _SESSION.get(
            f"https://api.geckoterminal.com/api/v2/networks/{net}/tokens/{contract}/pools",
            params={"page": 1},
            headers={"Accept": "application/json;version=20230302"},
            timeout=8,
        )
        if resp.status_code == 200:
            data = resp.json().get("data") or []
            if data:
                return str((data[0].get("attributes") or {}).get("address") or "")
    except Exception as e:
        log.debug("解析 Gecko 主池失败 (%s/%s): %s", chain, contract[:8], e)
    return ""


def fetch_dex_ohlcv_4h(chain: str, pool_address: str, contract: str = "", limit: int = 90) -> list:
    """
    获取链上 DEX 池子 4H K线（免费 GeckoTerminal API），返回按时间升序排列的列表:
    [{"ts": int, "open": float, "high": float, "low": float, "close": float, "volume": float}, ...]
    """
    net = GECKO_NET_MAP.get(chain.lower().strip())
    if not net:
        return []
    addr = pool_address or resolve_pool_address(chain, contract)
    if not addr:
        return []
    try:
        resp = _SESSION.get(
            f"https://api.geckoterminal.com/api/v2/networks/{net}/pools/{addr}/ohlcv/hour",
            params={"aggregate": 4, "limit": limit, "currency": "usd"},
            headers={"Accept": "application/json;version=20230302"},
            timeout=10,
        )
        if resp.status_code != 200:
            return []
        raw_list = (((resp.json().get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
        candles = []
        for row in raw_list:
            if isinstance(row, list) and len(row) >= 6:
                candles.append({
                    "ts": int(row[0]),
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                })
        candles.sort(key=lambda c: c["ts"])
        return candles
    except Exception as e:
        log.debug("获取 4H OHLCV 失败 (%s/%s): %s", chain, addr[:8], e)
        return []


def analyze_kline_structure(candles: list) -> dict:
    """
    基于 4H K线计算 EMA20/EMA50/RSI14/布林宽度/14日高点回撤/量能比与支撑阻力位，
    并附带最近 28 根精简 OHLCV 蜡烛数组 ([ts, o, h, l, c, v]) 供前端直接渲染 K 线图。
    """
    if not candles or len(candles) < 15:
        return {}
    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    vols = [c["volume"] for c in candles]

    last = candles[-1]
    prev = candles[-2]
    cur_p = last["close"]
    if cur_p <= 0:
        return {}

    ema20 = calc_ema(closes[-40:], 20)
    ema50 = calc_ema(closes[-80:], 50) if len(closes) >= 35 else ema20
    rsi14 = calc_rsi(closes, 14)
    bb_width = calc_bb_width_pct(closes, 20)

    # 近 14 天 (84根 4H K线) 与 近 5 天 (30根 4H K线)
    h_14d = max(highs[-84:])
    l_14d = min(lows[-84:])
    h_5d = max(highs[-31:-1]) if len(highs) >= 31 else max(highs[:-1])
    l_5d = min(lows[-30:])

    drawdown_14d_pct = round(((cur_p - h_14d) / max(h_14d, 1e-12)) * 100.0, 2)
    dist_ema20_pct = round(((cur_p - ema20) / max(ema20, 1e-12)) * 100.0, 2)

    vol_ma20 = sum(vols[-21:-1]) / max(len(vols[-21:-1]), 1)
    vol_ratio = round(last["volume"] / max(vol_ma20, 1e-9), 2)
    is_bull_bar = last["close"] >= last["open"] and last["close"] >= prev["close"] * 0.995

    pullback_high = _round_price(min(ema20 * 1.02, h_14d * 0.88))
    pullback_low = _round_price(max(l_14d * 1.02, min(ema50 * 0.96, ema20 * 0.92)))
    if pullback_low > pullback_high:
        pullback_low, pullback_high = _round_price(pullback_high * 0.92), pullback_high

    compact_candles = [
        [
            int(c.get("ts") or 0),
            _round_price(c.get("open", 0.0)),
            _round_price(c.get("high", 0.0)),
            _round_price(c.get("low", 0.0)),
            _round_price(c.get("close", 0.0)),
            round(float(c.get("volume") or 0.0), 1),
        ]
        for c in candles[-28:]
    ]

    return {
        "bars": len(candles),
        "close": _round_price(cur_p),
        "ema20": _round_price(ema20),
        "ema50": _round_price(ema50),
        "rsi14": rsi14,
        "bb_width_pct": bb_width,
        "high_14d": _round_price(h_14d),
        "low_14d": _round_price(l_14d),
        "high_5d": _round_price(h_5d),
        "low_5d": _round_price(l_5d),
        "drawdown_14d_pct": drawdown_14d_pct,
        "dist_ema20_pct": dist_ema20_pct,
        "vol_ratio_4h": vol_ratio,
        "is_bull_bar": is_bull_bar,
        "candles": compact_candles,
        "target_entry_zone": {
            "pullback_low": pullback_low,
            "pullback_high": pullback_high,
            "breakout_above": _round_price(h_5d * 1.01),
            "invalidation_below": _round_price(l_14d * 0.92),
        },
    }


def evaluate_value_entry_timing(item: dict, candles: list = None) -> dict:
    """
    价值项目买点择时判定器：
    - 若满足【回踩企稳击球区】或【缩量收敛放量突破】 -> 返回 ready=True (ENTRY_READY)
    - 否则返回 ready=False (WATCHING) + 明确目标区间 target_entry_zone 与 wait_reason
    """
    cfg = config.WATCHLIST_CONFIG
    kline = analyze_kline_structure(candles or [])

    if kline:
        dd14 = kline["drawdown_14d_pct"]
        dist20 = kline["dist_ema20_pct"]
        rsi = kline["rsi14"]
        bb_w = kline["bb_width_pct"]
        vol_r = kline["vol_ratio_4h"]
        is_bull = kline["is_bull_bar"]
        cur_p = kline["close"]
        h_5d = kline["high_5d"]
        ema50 = kline["ema50"]
        zone = kline["target_entry_zone"]

        if dist20 > cfg["max_ema20_ext_pct"] or rsi >= 72.0:
            return {
                "ready": False,
                "signal_label": "",
                "timing_score": 55.0,
                "wait_reason": f"短线过热(偏离EMA20 {dist20:+.1f}%, RSI={rsi:.0f})，等待回踩 ${zone['pullback_low']:.4g}~${zone['pullback_high']:.4g}",
                "target_entry_zone": zone,
                "kline_snapshot": kline,
            }

        if dd14 < -45.0 and rsi < 30.0 and not is_bull:
            return {
                "ready": False,
                "signal_label": "",
                "timing_score": 45.0,
                "wait_reason": f"14日深跌({dd14:.1f}%)且未止跌，观察是否站稳 ${zone['invalidation_below']:.4g} 上方",
                "target_entry_zone": zone,
                "kline_snapshot": kline,
            }

        in_pullback = (-cfg["pullback_max_pct"] <= dd14 <= -cfg["pullback_min_pct"]) or (-6.0 <= dist20 <= 3.5)
        if in_pullback and cfg["rsi_low"] <= rsi <= cfg["rsi_high"] and is_bull and cur_p >= ema50 * 0.92:
            return {
                "ready": True,
                "signal_label": "4H回调企稳击球区",
                "timing_score": 90.0,
                "wait_reason": "",
                "target_entry_zone": zone,
                "kline_snapshot": kline,
            }

        if cur_p >= h_5d * 0.995 and vol_r >= cfg["breakout_vol_mult"] and dist20 <= cfg["max_ema20_ext_pct"] and rsi <= 68.0:
            return {
                "ready": True,
                "signal_label": "4H放量突破箱体",
                "timing_score": 88.0,
                "wait_reason": "",
                "target_entry_zone": zone,
                "kline_snapshot": kline,
            }

        if bb_w <= 16.0 and 0.0 <= dist20 <= 6.0 and 45.0 <= rsi <= 62.0 and is_bull and vol_r >= 1.1:
            return {
                "ready": True,
                "signal_label": "低波收口蓄势启动",
                "timing_score": 86.0,
                "wait_reason": "",
                "target_entry_zone": zone,
                "kline_snapshot": kline,
            }

        return {
            "ready": False,
            "signal_label": "",
            "timing_score": 66.0,
            "wait_reason": f"结构整理中(RSI={rsi:.0f}, 距EMA20 {dist20:+.1f}%)，等待回踩 ${zone['pullback_low']:.4g} 或放量突破 ${zone['breakout_above']:.4g}",
            "target_entry_zone": zone,
            "kline_snapshot": kline,
        }

    price = float(item.get("price") or 0.0)
    chg_1h = float(item.get("chg_1h") or 0.0)
    chg_6h = float(item.get("chg_6h") or 0.0)
    chg_24h = float(item.get("chg_24h") or 0.0)
    buy_1h = float(item.get("buy_ratio_1h") or item.get("buy_ratio") or 50.0)
    zone = {
        "pullback_low": _round_price(price * 0.88) if price > 0 else 0.0,
        "pullback_high": _round_price(price * 0.95) if price > 0 else 0.0,
        "breakout_above": _round_price(price * 1.06) if price > 0 else 0.0,
        "invalidation_below": _round_price(price * 0.78) if price > 0 else 0.0,
    }
    if -8.0 <= chg_24h <= 18.0 and -5.0 <= chg_6h <= 8.0 and 0.5 <= chg_1h <= 8.0 and buy_1h >= 53.0:
        return {
            "ready": True,
            "signal_label": "价值温和企稳启动(DEX)",
            "timing_score": 82.0,
            "wait_reason": "",
            "target_entry_zone": zone,
            "kline_snapshot": {},
        }
    if chg_24h > 22.0:
        reason = f"24h已涨+{chg_24h:.1f}%偏离安全边际，入候选池等待回踩至 ${zone['pullback_high']:.4g} 下方"
    elif chg_6h < -8.0 or chg_1h < 0.0:
        reason = f"短线回落未企稳(6h {chg_6h:+.1f}%, 1h {chg_1h:+.1f}%)，等待买盘回流(>53%)"
    else:
        reason = f"交投偏平(1h {chg_1h:+.1f}%, 1h买盘 {buy_1h:.1f}%)，继续观察突破或低吸窗口"
    return {
        "ready": False,
        "signal_label": "",
        "timing_score": 62.0,
        "wait_reason": reason,
        "target_entry_zone": zone,
        "kline_snapshot": {},
    }


def _fetch_live_dex_snapshot(chain: str, contract: str) -> dict:
    if not contract:
        return {}
    try:
        resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/tokens/{contract}", timeout=10)
        if resp.status_code != 200:
            return {}
        pairs = [
            p for p in (resp.json().get("pairs") or [])
            if str(p.get("chainId") or "").lower() == chain.lower()
        ]
        if not pairs:
            return {}
        pairs.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0.0), reverse=True)
        best = pairs[0]
        tx1 = ((best.get("txns") or {}).get("h1")) or {}
        b1, s1 = int(tx1.get("buys") or 0), int(tx1.get("sells") or 0)
        tx24 = ((best.get("txns") or {}).get("h24")) or {}
        b24, s24 = int(tx24.get("buys") or 0), int(tx24.get("sells") or 0)
        return {
            "price": float(best.get("priceUsd") or 0.0),
            "mc_usd": float(best.get("marketCap") or best.get("fdv") or 0.0),
            "liq_usd": float((best.get("liquidity") or {}).get("usd") or 0.0),
            "vol_24h": float((best.get("volume") or {}).get("h24") or 0.0),
            "vol_1h": float((best.get("volume") or {}).get("h1") or 0.0),
            "chg_1h": float((best.get("priceChange") or {}).get("h1") or 0.0),
            "chg_6h": float((best.get("priceChange") or {}).get("h6") or 0.0),
            "chg_24h": float((best.get("priceChange") or {}).get("h24") or 0.0),
            "buys_1h": b1,
            "sells_1h": s1,
            "buy_ratio_1h": round((b1 / (b1 + s1)) * 100.0, 1) if (b1 + s1) > 0 else 50.0,
            "buys_24h": b24,
            "sells_24h": s24,
            "buy_ratio": round((b24 / (b24 + s24)) * 100.0, 1) if (b24 + s24) > 0 else 50.0,
            "pool_address": str(best.get("pairAddress") or ""),
            "dex_url": str(best.get("url") or ""),
        }
    except Exception as e:
        log.debug("刷新候选池行情失败 (%s/%s): %s", chain, contract[:8], e)
        return {}


def refresh_watchlist_and_promote(
    watchlist: list,
    active_keys: set,
    value_leads_map: dict = None,
    ohlcv_fetcher=None,
    dex_fetcher=None,
) -> tuple:
    """
    巡检候选池中的所有 WATCHING 标的：
    1. 校验过期 (EXPIRED) 与基本面/流动性/结构破位失效 (INVALIDATED)；
    2. 校验 4H 买点是否触发 -> 晋级 ENTRY_READY 并保留最新 4H 蜡烛快照推送给前端展示。
    """
    cfg = config.WATCHLIST_CONFIG
    now = _now_dt()
    now_str = _now_str()
    fetch_kline = ohlcv_fetcher or fetch_dex_ohlcv_4h
    fetch_dex = dex_fetcher or _fetch_live_dex_snapshot
    leads_map = value_leads_map or {}

    updated = []
    promoted = []

    for raw in watchlist or []:
        w = normalize_watchlist_item(raw)
        if w["state"] != "WATCHING":
            exp_dt = _parse_dt(w.get("last_checked_at"))
            if exp_dt and (now - exp_dt).days <= 3:
                updated.append(w)
            continue

        if w["key"] in active_keys:
            w["state"] = "ENTRY_READY"
            w["last_checked_at"] = now_str
            updated.append(w)
            continue

        exp_dt = _parse_dt(w.get("expires_at"))
        if exp_dt and now > exp_dt:
            w["state"] = "EXPIRED"
            w["invalidate_reason"] = "超过候选池观察期未出现买点，自动归档"
            w["last_checked_at"] = now_str
            updated.append(w)
            continue

        snap = fetch_dex(w["chain"], w["contract"]) or {}
        if snap.get("price", 0) > 0:
            w["price"] = snap["price"]
            w["mc_usd"] = snap.get("mc_usd", w["mc_usd"])
            w["mc_wan"] = round(w["mc_usd"] / 10000.0, 2) if w["mc_usd"] > 0 else w["mc_wan"]
            w["liq_usd"] = snap.get("liq_usd", w["liq_usd"])
            w["liq_wan"] = round(w["liq_usd"] / 10000.0, 2) if w["liq_usd"] > 0 else w["liq_wan"]
            w["vol_24h"] = snap.get("vol_24h", w["vol_24h"])
            w["vol_wan"] = round(w["vol_24h"] / 10000.0, 2) if w["vol_24h"] > 0 else w["vol_wan"]
            w["chg_1h"] = snap.get("chg_1h", 0.0)
            w["chg_6h"] = snap.get("chg_6h", 0.0)
            w["chg_24h"] = snap.get("chg_24h", 0.0)
            w["buy_ratio_1h"] = snap.get("buy_ratio_1h", 50.0)
            w["buy_ratio"] = snap.get("buy_ratio", 50.0)
            w["buys_1h"] = snap.get("buys_1h", 0)
            w["sells_1h"] = snap.get("sells_1h", 0)
            w["buys_24h"] = snap.get("buys_24h", 0)
            w["sells_24h"] = snap.get("sells_24h", 0)
            if snap.get("pool_address"):
                w["pool_address"] = snap["pool_address"]

        lead = leads_map.get(w["symbol"])
        if lead:
            w["tvl_usd"] = float(lead.get("tvl_usd") or w["tvl_usd"])
            w["tvl_change_7d"] = float(lead.get("tvl_change_7d") or w["tvl_change_7d"])
            w["protocol_fees_24h"] = float(lead.get("protocol_fees_24h") or w["protocol_fees_24h"])

        w["last_checked_at"] = now_str
        w["check_count"] = int(w.get("check_count") or 0) + 1

        inv_below = float((w.get("target_entry_zone") or {}).get("invalidation_below") or 0.0)
        if w["liq_usd"] > 0 and w["liq_usd"] < cfg["min_liq_usd_keep"]:
            w["state"] = "INVALIDATED"
            w["invalidate_reason"] = f"流动性跌破安全线(${w['liq_wan']:.1f}W)"
            updated.append(w)
            continue
        if w["tvl_change_7d"] <= cfg["tvl_drop_invalidate_pct"]:
            w["state"] = "INVALIDATED"
            w["invalidate_reason"] = f"基本面恶化：7日TVL大跌 {w['tvl_change_7d']:.1f}%"
            updated.append(w)
            continue
        if inv_below > 0 and w["price"] > 0 and w["price"] < inv_below * 0.92:
            w["state"] = "INVALIDATED"
            w["invalidate_reason"] = f"价格(${w['price']:.4g})有效跌破结构失效位(${inv_below:.4g})"
            updated.append(w)
            continue

        candles = fetch_kline(w["chain"], w["pool_address"], w["contract"])
        timing = evaluate_value_entry_timing(w, candles)
        w["target_entry_zone"] = timing["target_entry_zone"]
        w["kline_snapshot"] = timing["kline_snapshot"]

        if timing["ready"]:
            w["state"] = "ENTRY_READY"
            w["entry_signal_label"] = timing["signal_label"]
            w["wait_reason"] = ""
            promoted.append({
                **w,
                "timing_score": timing["timing_score"],
                "entry_timing": timing["signal_label"],
                "promoted_from_watchlist": True,
            })
            log.info("[候选池晋级买点] $%s (%s) 触发 %s @ $%.6g", w["symbol"], w["chain"], timing["signal_label"], w["price"])
        else:
            w["wait_reason"] = timing["wait_reason"]

        updated.append(w)

    watching = [x for x in updated if x["state"] == "WATCHING"]
    others = [x for x in updated if x["state"] != "WATCHING"]
    watching.sort(key=lambda x: (x["fundamental_score"], x["ai_score"]), reverse=True)
    return watching[: cfg["max_items"]] + others[:20], promoted


def upsert_watchlist_candidate(watchlist: list, item: dict, timing: dict) -> list:
    """将通过深度基本面评估但买点未到的价值项目加入/更新到候选池"""
    key = project_unique_key(item)
    w_new = normalize_watchlist_item({
        **item,
        "key": key,
        "state": "WATCHING",
        "target_entry_zone": timing.get("target_entry_zone") or {},
        "kline_snapshot": timing.get("kline_snapshot") or {},
        "wait_reason": timing.get("wait_reason") or "等待合适买点",
    })
    out = [normalize_watchlist_item(x) for x in (watchlist or [])]
    for idx, existing in enumerate(out):
        if existing["key"] == key:
            w_new["added_at"] = existing["added_at"]
            w_new["added_price"] = existing["added_price"]
            w_new["expires_at"] = existing["expires_at"]
            w_new["check_count"] = existing["check_count"] + 1
            out[idx] = w_new
            return out
    out.insert(0, w_new)
    return out[: config.WATCHLIST_CONFIG["max_items"] + 20]