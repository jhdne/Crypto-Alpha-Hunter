# job2_project_hunter.py - V10.0 真双轨狙击引擎（Lane A: m5/h1极速热点轨 + Lane B: 真基本面深度评估与候选池状态机）
from concurrent.futures import ThreadPoolExecutor
import argparse
import datetime
import json
import os
import re
import time
import requests
import config
from config import (
    COINGECKO_API_KEY,
    FEISHU_WEBHOOK_URL,
    TAVILY_API_KEY,
    GITHUB_TOKEN,
)
from feishu_db import FeishuDB
import llm_engine
from logger import get_logger
import memory_store
from models import migrate_db_to_v10, normalize_project, project_unique_key
from notifier import build_dashboard
import watchlist_engine
import x_signal_engine

log = get_logger("job2_project_hunter")
_SESSION = requests.Session()
LOCAL_DB_PATH = config.LOCAL_DB_PATH

GOPLUS_CHAIN_IDS = {
    "eth": "1",
    "ethereum": "1",
    "bsc": "56",
    "polygon": "137",
    "arbitrum": "42161",
    "base": "8453",
    "optimism": "10",
    "avax": "43114",
}

MEGA_CAP_BLACKLIST = {
    "btc", "eth", "sol", "bnb", "xrp", "ada", "doge", "trx", "ton", "link",
    "avax", "shib", "sui", "dot", "bch", "near", "ltc", "uni", "pepe", "apt",
    "icp", "etc", "tao", "fet", "render", "kas", "wif", "bonk", "floki", "arb",
    "op", "inj", "sei", "tia", "stx", "fil", "atom", "imx", "mkr", "ldo",
    "usdt", "usdc", "dai", "fdusd", "usde", "wbtc", "weth", "wsol", "wbnb",
    "cbbtc", "steth", "wsteth", "reth", "jitosol", "msol", "usds", "pyusd",
}


def load_local_db() -> dict:
    if os.path.exists(LOCAL_DB_PATH):
        try:
            with open(LOCAL_DB_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return migrate_db_to_v10(data)
        except Exception as e:
            log.warning("读取 %s 异常: %s", LOCAL_DB_PATH, e)
    return migrate_db_to_v10({})


def _calc_pool_age_hours(created_at_val) -> float:
    if not created_at_val:
        return 72.0
    now_ts = time.time()
    try:
        if isinstance(created_at_val, (int, float)):
            ts = float(created_at_val)
            if ts > 1e11:
                ts /= 1000.0
            return max(0.2, (now_ts - ts) / 3600.0)
        if isinstance(created_at_val, str):
            dt = datetime.datetime.fromisoformat(created_at_val.replace("Z", "+00:00"))
            return max(0.2, (now_ts - dt.timestamp()) / 3600.0)
    except Exception:
        pass
    return 72.0


def _format_age_label(hours: float) -> str:
    if hours < 1.0:
        return f"{int(hours * 60)}分钟(极早期)"
    if hours < 24.0:
        return f"{hours:.1f}小时(首日新盘)"
    if hours < 72.0:
        return f"{hours / 24.0:.1f}天(早期发酵)"
    if hours < 240.0:
        return f"{hours / 24.0:.1f}天(次新协议)"
    return f"{int(hours / 24.0)}天(成熟池)"


def _parse_dexscreener_pair(pair: dict, matched_kw: str = "", source: str = "DexScreener") -> dict:
    try:
        base = pair.get("baseToken", {}) or {}
        symbol = str(base.get("symbol", "")).strip().upper()
        name = str(base.get("name", "")).strip() or symbol
        contract = str(base.get("address", "")).strip()
        if not symbol or not contract:
            return None

        chain = str(pair.get("chainId", "solana")).lower()
        if chain not in config.ALLOWED_CHAINS:
            return None

        price = float(pair.get("priceUsd") or 0.0)
        mc_usd = float(pair.get("marketCap") or pair.get("fdv") or 0.0)
        fdv_usd = float(pair.get("fdv") or mc_usd or 0.0)
        liq_usd = float((pair.get("liquidity", {}) or {}).get("usd") or 0.0)

        vol_map = pair.get("volume", {}) or {}
        vol_5m = float(vol_map.get("m5") or 0.0)
        vol_1h = float(vol_map.get("h1") or 0.0)
        vol_24h = float(vol_map.get("h24") or 0.0)
        vol_accel_5m = round(vol_5m / max(vol_1h / 12.0, 1.0), 2) if vol_5m > 0 and vol_1h > 0 else 0.0

        chg_map = pair.get("priceChange", {}) or {}
        chg_5m = float(chg_map.get("m5") or 0.0)
        chg_1h = float(chg_map.get("h1") or 0.0)
        chg_6h = float(chg_map.get("h6") or 0.0)
        chg_24h = float(chg_map.get("h24") or 0.0)

        tx_all = pair.get("txns", {}) or {}
        tx_5m = tx_all.get("m5") or {}
        tx_1h = tx_all.get("h1") or {}
        tx_24h = tx_all.get("h24") or {}

        buys_5m, sells_5m = int(tx_5m.get("buys") or 0), int(tx_5m.get("sells") or 0)
        buys_1h, sells_1h = int(tx_1h.get("buys") or 0), int(tx_1h.get("sells") or 0)
        buys_24h, sells_24h = int(tx_24h.get("buys") or 0), int(tx_24h.get("sells") or 0)

        tot_1h = buys_1h + sells_1h
        tot_24h = buys_24h + sells_24h
        buy_ratio_1h = round((buys_1h / tot_1h) * 100.0, 1) if tot_1h > 0 else 50.0
        buy_ratio = round((buys_24h / tot_24h) * 100.0, 1) if tot_24h > 0 else buy_ratio_1h
        avg_tx_usd_1h = round(vol_1h / tot_1h, 1) if tot_1h > 0 and vol_1h > 0 else 0.0

        pool_age_h = _calc_pool_age_hours(pair.get("pairCreatedAt"))
        pool_addr = str(pair.get("pairAddress") or "").strip()
        dex_url = str(pair.get("url") or f"https://dexscreener.com/{chain}/{contract}")
        mc_fdv_ratio = round((mc_usd / fdv_usd) * 100.0, 1) if fdv_usd > 0 and mc_usd > 0 else 0.0

        return {
            "name": name,
            "symbol": symbol,
            "chain": chain,
            "contract": contract,
            "pool_address": pool_addr,
            "price": price,
            "mc_usd": mc_usd,
            "mc_wan": round(mc_usd / 10000.0, 2),
            "mc_fdv_ratio": mc_fdv_ratio,
            "liq_usd": liq_usd,
            "liq_wan": round(liq_usd / 10000.0, 2),
            "vol_5m": vol_5m,
            "vol_1h": vol_1h,
            "vol_24h": vol_24h,
            "vol_wan": round(vol_24h / 10000.0, 2),
            "vol_accel_5m": vol_accel_5m,
            "chg_5m": chg_5m,
            "chg_1h": chg_1h,
            "chg_6h": chg_6h,
            "chg_24h": chg_24h,
            "buys_5m": buys_5m,
            "sells_5m": sells_5m,
            "buys_1h": buys_1h,
            "sells_1h": sells_1h,
            "buys_24h": buys_24h,
            "sells_24h": sells_24h,
            "buy_ratio_1h": buy_ratio_1h,
            "buy_ratio": buy_ratio,
            "avg_tx_usd_1h": avg_tx_usd_1h,
            "pool_age_hours": pool_age_h,
            "age_label": _format_age_label(pool_age_h),
            "matched_kw": matched_kw,
            "source": source,
            "dex_url": dex_url,
        }
    except Exception:
        return None


def scan_gecko_pools(endpoint_type: str = "new_pools", pages: int = 3) -> list:
    results = []
    headers = {"Accept": "application/json;version=20230302"}

    for page in range(1, pages + 1):
        url = f"https://api.geckoterminal.com/api/v2/networks/{endpoint_type}?include=base_token&page={page}"
        try:
            resp = _SESSION.get(url, headers=headers, timeout=12)
            if resp.status_code != 200:
                continue
            payload = resp.json()
            data = payload.get("data", []) or []
            included = payload.get("included", []) or []

            token_meta = {}
            for inc in included:
                if inc.get("type") == "token":
                    attrs = inc.get("attributes", {}) or {}
                    token_meta[inc.get("id", "")] = {
                        "symbol": str(attrs.get("symbol", "")).strip(),
                        "name": str(attrs.get("name", "")).strip(),
                        "address": str(attrs.get("address", "")).strip(),
                    }

            for item in data:
                attrs = item.get("attributes", {}) or {}
                rels = item.get("relationships", {}) or {}
                base_id = rels.get("base_token", {}).get("data", {}).get("id", "")
                net_id = rels.get("network", {}).get("data", {}).get("id", "")
                if not net_id and "_" in base_id:
                    net_id = base_id.split("_")[0]

                chain_clean = (net_id or "solana").lower()
                if chain_clean == "polygon_pos":
                    chain_clean = "polygon"
                if chain_clean not in config.ALLOWED_CHAINS:
                    continue

                meta = token_meta.get(base_id, {})
                pool_name = str(attrs.get("name", ""))
                symbol = meta.get("symbol") or (pool_name.split("/")[0].strip() if "/" in pool_name else pool_name)
                name = meta.get("name") or symbol
                contract = meta.get("address") or (base_id.split("_", 1)[1] if "_" in base_id else "")

                price_usd = float(attrs.get("base_token_price_usd") or 0.0)
                mc_usd = float(attrs.get("market_cap_usd") or attrs.get("fdv_usd") or 0.0)
                fdv_usd = float(attrs.get("fdv_usd") or mc_usd or 0.0)
                liq_usd = float(attrs.get("reserve_in_usd") or 0.0)

                vol_map = attrs.get("volume_usd", {}) or {}
                vol_5m = float(vol_map.get("m5") or 0.0)
                vol_1h = float(vol_map.get("h1") or 0.0)
                vol_24h = float(vol_map.get("h24") or 0.0)
                vol_accel_5m = round(vol_5m / max(vol_1h / 12.0, 1.0), 2) if vol_5m > 0 and vol_1h > 0 else 0.0

                chg_map = attrs.get("price_change_percentage", {}) or {}
                chg_5m = float(chg_map.get("m5") or 0.0)
                chg_1h = float(chg_map.get("h1") or 0.0)
                chg_6h = float(chg_map.get("h6") or 0.0)
                chg_24h = float(chg_map.get("h24") or 0.0)

                tx_map = attrs.get("transactions", {}) or {}
                t5 = tx_map.get("m5") or {}
                t1 = tx_map.get("h1") or {}
                t24 = tx_map.get("h24") or {}
                b5, s5 = int(t5.get("buys") or 0), int(t5.get("sells") or 0)
                b1, s1 = int(t1.get("buys") or 0), int(t1.get("sells") or 0)
                b24, s24 = int(t24.get("buys") or 0), int(t24.get("sells") or 0)

                tot_1h = b1 + s1
                tot_24h = b24 + s24
                buy_ratio_1h = round((b1 / tot_1h) * 100.0, 1) if tot_1h > 0 else 50.0
                buy_ratio = round((b24 / tot_24h) * 100.0, 1) if tot_24h > 0 else buy_ratio_1h
                avg_tx_usd_1h = round(vol_1h / tot_1h, 1) if tot_1h > 0 and vol_1h > 0 else 0.0

                pool_age_h = _calc_pool_age_hours(attrs.get("pool_created_at"))
                pool_addr = str(attrs.get("address", ""))
                mc_fdv_ratio = round((mc_usd / fdv_usd) * 100.0, 1) if fdv_usd > 0 and mc_usd > 0 else 0.0

                results.append({
                    "name": name,
                    "symbol": symbol.upper(),
                    "chain": chain_clean,
                    "contract": contract,
                    "pool_address": pool_addr,
                    "price": price_usd,
                    "mc_usd": mc_usd,
                    "mc_wan": round(mc_usd / 10000.0, 2),
                    "mc_fdv_ratio": mc_fdv_ratio,
                    "liq_usd": liq_usd,
                    "liq_wan": round(liq_usd / 10000.0, 2),
                    "vol_5m": vol_5m,
                    "vol_1h": vol_1h,
                    "vol_24h": vol_24h,
                    "vol_wan": round(vol_24h / 10000.0, 2),
                    "vol_accel_5m": vol_accel_5m,
                    "chg_5m": chg_5m,
                    "chg_1h": chg_1h,
                    "chg_6h": chg_6h,
                    "chg_24h": chg_24h,
                    "buys_5m": b5,
                    "sells_5m": s5,
                    "buys_1h": b1,
                    "sells_1h": s1,
                    "buys_24h": b24,
                    "sells_24h": s24,
                    "buy_ratio_1h": buy_ratio_1h,
                    "buy_ratio": buy_ratio,
                    "avg_tx_usd_1h": avg_tx_usd_1h,
                    "pool_age_hours": pool_age_h,
                    "age_label": _format_age_label(pool_age_h),
                    "source": f"Gecko_{endpoint_type}",
                    "dex_url": f"https://www.geckoterminal.com/{net_id}/pools/{pool_addr}" if net_id and pool_addr else f"https://dexscreener.com/search?q={contract}",
                })
        except Exception as e:
            log.warning("GeckoTerminal (%s p%d) 扫描异常: %s", endpoint_type, page, e)
    return results


def scan_dexscreener_early_gems(keywords: list, trending_symbols: list = None) -> list:
    results = []
    seen_pairs = set()

    clean_kws = [str(k).lstrip("#").strip() for k in (keywords or [])[:5] if k]
    search_terms = list(dict.fromkeys(clean_kws + (trending_symbols or [])[:5] + ["ai agent", "defai", "rwa"]))

    def _search_kw(kw):
        found = []
        try:
            url = f"https://api.dexscreener.com/latest/dex/search?q={requests.utils.quote(str(kw))}"
            resp = _SESSION.get(url, timeout=10)
            if resp.status_code == 200:
                for pair in (resp.json().get("pairs") or [])[:12]:
                    parsed = _parse_dexscreener_pair(pair, matched_kw=str(kw), source="Dex_Narrative_Search")
                    if parsed:
                        found.append(parsed)
        except Exception:
            pass
        return found

    with ThreadPoolExecutor(max_workers=4) as pool:
        for batch in pool.map(_search_kw, search_terms[:8]):
            for parsed in batch:
                k = project_unique_key(parsed)
                if k not in seen_pairs:
                    seen_pairs.add(k)
                    results.append(parsed)
    return results


def scan_x_triggered_gems(x_hot_tokens: list) -> list:
    results = []
    if not x_hot_tokens:
        return results
    seen = set()
    ca_items = [t for t in x_hot_tokens if t.get("contract")]
    ca_lookup = {str(t["contract"]).lower(): t for t in ca_items}
    addrs = [t["contract"] for t in ca_items[:20]]
    for idx in range(0, len(addrs), 10):
        chunk = ",".join(addrs[idx : idx + 10])
        try:
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/tokens/{chunk}", timeout=10)
            if resp.status_code == 200:
                for pair in (resp.json().get("pairs") or [])[:30]:
                    parsed = _parse_dexscreener_pair(pair, source="Social_Direct_CA")
                    if not parsed:
                        continue
                    xm = ca_lookup.get(parsed["contract"].lower(), {})
                    parsed["x_mindshare_score"] = float(xm.get("mindshare_score") or 35.0)
                    parsed["x_authors_count"] = int(xm.get("unique_authors") or 1)
                    parsed["x_signal_summary"] = str(xm.get("summary") or "社交直连CA")
                    k = project_unique_key(parsed)
                    if k not in seen:
                        seen.add(k)
                        results.append(parsed)
        except Exception:
            pass

    for t in [x for x in x_hot_tokens if not x.get("contract") and x.get("symbol")][:6]:
        sym = str(t["symbol"]).upper()
        try:
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/search?q={requests.utils.quote(sym)}", timeout=8)
            if resp.status_code != 200:
                continue
            exact = [
                p for p in (resp.json().get("pairs") or [])
                if str((p.get("baseToken") or {}).get("symbol") or "").upper() == sym
            ]
            exact.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), reverse=True)
            for pair in exact[:1]:
                parsed = _parse_dexscreener_pair(pair, matched_kw=sym, source="Social_Ticker")
                if parsed:
                    parsed["x_mindshare_score"] = float(t.get("mindshare_score") or 30.0)
                    parsed["x_authors_count"] = int(t.get("unique_authors") or 1)
                    parsed["x_signal_summary"] = str(t.get("summary") or "社交热议Ticker")
                    k = project_unique_key(parsed)
                    if k not in seen:
                        seen.add(k)
                        results.append(parsed)
        except Exception:
            continue
    return results


def scan_value_protocol_candidates(value_leads: list) -> list:
    results = []
    if not value_leads:
        return results
    seen = set()

    ca_leads = [ld for ld in value_leads if ld.get("contract")]
    ca_map = {str(ld["contract"]).lower(): ld for ld in ca_leads}
    addrs = [ld["contract"] for ld in ca_leads[:20]]
    for idx in range(0, len(addrs), 10):
        chunk = ",".join(addrs[idx : idx + 10])
        try:
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/tokens/{chunk}", timeout=10)
            if resp.status_code != 200:
                continue
            by_ca = {}
            for pair in (resp.json().get("pairs") or []):
                parsed = _parse_dexscreener_pair(pair, source="DeFiLlama_ExactCA")
                if not parsed or parsed["liq_usd"] < 40_000.0:
                    continue
                ca_l = parsed["contract"].lower()
                if ca_l not in by_ca or parsed["liq_usd"] > by_ca[ca_l]["liq_usd"]:
                    by_ca[ca_l] = parsed
            for ca_l, parsed in by_ca.items():
                ld = ca_map.get(ca_l, {})
                parsed["tvl_usd"] = float(ld.get("tvl_usd") or 0.0)
                parsed["tvl_change_7d"] = float(ld.get("tvl_change_7d") or 0.0)
                parsed["protocol_fees_24h"] = float(ld.get("protocol_fees_24h") or 0.0)
                parsed["coingecko_id"] = str(ld.get("gecko_id") or "")
                parsed["matched_kw"] = str(ld.get("category") or "DeFi")
                k = project_unique_key(parsed)
                if k not in seen:
                    seen.add(k)
                    results.append(parsed)
        except Exception as e:
            log.debug("价值协议精确CA反查异常: %s", e)

    sym_leads = [ld for ld in value_leads if not ld.get("contract") and ld.get("symbol")]
    for ld in sym_leads[:12]:
        sym = str(ld["symbol"]).upper().strip()
        if not sym or sym.lower() in MEGA_CAP_BLACKLIST or " " in sym:
            continue
        allowed_chains = set(ld.get("chains") or [])
        try:
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/search?q={requests.utils.quote(sym)}", timeout=8)
            if resp.status_code != 200:
                continue
            matches = []
            for p in (resp.json().get("pairs") or []):
                b_sym = str((p.get("baseToken") or {}).get("symbol") or "").upper()
                p_chain = str(p.get("chainId") or "").lower()
                p_liq = float((p.get("liquidity") or {}).get("usd") or 0.0)
                p_mc = float(p.get("marketCap") or p.get("fdv") or 0.0)
                if b_sym == sym and p_liq >= 50_000.0 and 500_000.0 <= p_mc <= 85_000_000.0:
                    if not allowed_chains or p_chain in allowed_chains:
                        matches.append(p)
            matches.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0.0), reverse=True)
            if matches:
                parsed = _parse_dexscreener_pair(matches[0], matched_kw=ld.get("category", "DeFi"), source="DeFiLlama_VerifiedSym")
                if parsed:
                    parsed["tvl_usd"] = float(ld.get("tvl_usd") or 0.0)
                    parsed["tvl_change_7d"] = float(ld.get("tvl_change_7d") or 0.0)
                    parsed["protocol_fees_24h"] = float(ld.get("protocol_fees_24h") or 0.0)
                    parsed["coingecko_id"] = str(ld.get("gecko_id") or "")
                    k = project_unique_key(parsed)
                    if k not in seen:
                        seen.add(k)
                        results.append(parsed)
        except Exception:
            continue

    return results


def _kw_match(text: str, kw: str) -> bool:
    kw_l = kw.strip().lstrip("#").lower()
    if not kw_l:
        return False
    if len(kw_l) <= 4 and kw_l.isascii():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(kw_l)}(?![a-z0-9])", text))
    return kw_l in text


def classify_project_and_track(item: dict, approved_tracks: list, hot_keywords: list) -> tuple:
    text = f"{item.get('name', '')} {item.get('symbol', '')} {item.get('matched_kw', '')}".lower()
    liq_usd = float(item.get("liq_usd", 0.0) or 0.0)
    tvl_usd = float(item.get("tvl_usd", 0.0) or 0.0)
    fees_24h = float(item.get("protocol_fees_24h", 0.0) or 0.0)
    commits_4w = int(item.get("commits_4w", 0) or 0)
    vc_hits = item.get("vc_hits") or []

    if (tvl_usd >= 1_000_000.0 or fees_24h >= 1_000.0 or commits_4w >= 5 or len(vc_hits) > 0) and liq_usd >= 50_000.0:
        cat = str(item.get("matched_kw") or "价值协议")[:20]
        return "🏛️ 价值协议", cat

    for hk in hot_keywords:
        if _kw_match(text, hk):
            return "⚡ 热点脉冲", f"{str(hk).lstrip('#').upper()}热点"
    return "⚡ 热点脉冲", f"{str(item.get('chain', 'Solana')).capitalize()} 链上热点"


def assess_hot_pulse_entry(item: dict, hot_guardrails: dict, exempt_deadcat: bool = False) -> tuple:
    vol_1h = float(item.get("vol_1h") or 0.0)
    vol_24h = float(item.get("vol_24h") or 0.0)
    vol_accel_5m = float(item.get("vol_accel_5m") or 0.0)
    buy_1h = float(item.get("buy_ratio_1h") or item.get("buy_ratio") or 50.0)
    avg_tx_1h = float(item.get("avg_tx_usd_1h") or 0.0)
    tx_1h = int(item.get("buys_1h") or 0) + int(item.get("sells_1h") or 0)
    chg_5m = float(item.get("chg_5m") or 0.0)
    chg_1h = float(item.get("chg_1h") or 0.0)
    chg_6h = float(item.get("chg_6h") or 0.0)
    chg_24h = float(item.get("chg_24h") or 0.0)
    liq_usd = float(item.get("liq_usd") or 0.0)
    pool_age_h = float(item.get("pool_age_hours") or 48.0)

    min_vol_1h = float(hot_guardrails.get("min_vol_1h_wan", 1.2)) * 10000.0
    min_accel = float(hot_guardrails.get("min_vol_accel_5m", 1.4))
    min_buy_1h = float(hot_guardrails.get("min_buy_ratio_1h", 54.0))
    min_avg_tx = float(hot_guardrails.get("min_avg_tx_usd_1h", 25.0))
    max_1h_pump = float(hot_guardrails.get("max_1h_pump_limit", 45.0))
    max_24h_pump = float(hot_guardrails.get("max_24h_pump_limit", 180.0))

    if vol_1h < min_vol_1h and vol_24h < min_vol_1h * 6.0:
        return False, "", 0.0, f"1h量能不足(${vol_1h/10000:.2f}W < ${min_vol_1h/10000:.2f}W)"

    if tx_1h >= 20 and 0 < avg_tx_1h < min_avg_tx:
        return False, "", 0.0, f"疑似微额机器人刷单(1h均笔${avg_tx_1h:.1f} < ${min_avg_tx:.0f})"

    if buy_1h < min_buy_1h:
        return False, "", 0.0, f"1h真实买盘占比偏弱({buy_1h:.1f}% < {min_buy_1h:.1f}%)"

    if exempt_deadcat and pool_age_h > 24.0 and liq_usd >= 30_000.0 and buy_1h >= 56.0 and chg_1h > 1.0 and -25.0 <= chg_6h < -8.0:
        return True, "🚀 二波洗盘放量反包", 86.0, ""

    if chg_6h < -18.0:
        return False, "", 0.0, f"6h深跌崩盘({chg_6h:+.1f}%)，拒绝接飞刀"
    if chg_1h > max_1h_pump:
        return False, "", 0.0, f"1h垂直爆拉过猛({chg_1h:+.1f}% > +{max_1h_pump:.0f}%)"
    if chg_24h > max_24h_pump and (chg_1h < 1.0 or vol_accel_5m < 1.5):
        return False, "", 0.0, f"24h高热且短线衰减(24h {chg_24h:+.1f}%, 5m加速 {vol_accel_5m:.1f}x)"
    if chg_5m < -8.0:
        return False, "", 0.0, f"5m突发大阴砸盘({chg_5m:+.1f}%)"

    if vol_accel_5m >= max(min_accel, 2.0) and chg_5m >= 0.5 and 1.0 <= chg_1h <= 28.0 and buy_1h >= 56.0:
        return True, f"⚡ 5m资金爆量点火({vol_accel_5m:.1f}x)", 93.0, ""

    if vol_accel_5m >= min_accel and chg_1h >= 0.5 and chg_6h >= -6.0:
        return True, f"🟢 早期放量加速({vol_accel_5m:.1f}x)", 87.0, ""

    if vol_accel_5m == 0.0 and chg_1h >= 1.5 and chg_6h >= -5.0 and buy_1h >= 56.0 and vol_1h >= min_vol_1h * 1.5:
        return True, "🟢 1h放量右侧启动", 82.0, ""

    return False, "", 0.0, f"缺乏5m/1h资金加速度(5m加速={vol_accel_5m:.2f}x < {min_accel:.2f}x)"


def assess_entry_position(item: dict, guardrails: dict, is_meme: bool = True, exempt_deadcat: bool = False) -> tuple:
    hot_g = {
        "min_vol_1h_wan": 1.0,
        "min_vol_accel_5m": 1.2,
        "min_buy_ratio_1h": float(guardrails.get("min_buy_ratio_pct", 53.0)),
        "min_avg_tx_usd_1h": 15.0,
        "max_1h_pump_limit": 35.0,
        "max_24h_pump_limit": float(guardrails.get("max_24h_pump_limit", 120.0)),
    }
    return assess_hot_pulse_entry(item, hot_g, exempt_deadcat=exempt_deadcat)


def calculate_hot_quant_score(item: dict, timing_score: float, weights: dict, approved_tracks: list, hot_keywords: list, memory_adj: float = 0.0) -> float:
    w_mom = float(weights.get("momentum_5m_1h", 0.34))
    w_buy = float(weights.get("buy_pressure", 0.24))
    w_mc = float(weights.get("mc_odds", 0.16))
    w_narr = float(weights.get("narrative_buzz", 0.16))
    w_liq = float(weights.get("liquidity_safety", 0.10))

    accel = float(item.get("vol_accel_5m") or 0.0)
    s_mom = min(100.0, timing_score + min(10.0, max(0.0, (accel - 1.4) * 5.0)))

    buy_1h = float(item.get("buy_ratio_1h") or item.get("buy_ratio") or 50.0)
    avg_tx = float(item.get("avg_tx_usd_1h") or 0.0)
    s_buy = min(100.0, 52.0 + (buy_1h - 50.0) * 3.0 + (10.0 if avg_tx >= 120.0 else (5.0 if avg_tx >= 50.0 else 0.0)))

    mc_wan = float(item.get("mc_wan") or 0.0)
    if 12.0 <= mc_wan <= 150.0:
        s_mc = 94.0
    elif (8.0 <= mc_wan < 12.0) or (150.0 < mc_wan <= 350.0):
        s_mc = 84.0
    else:
        s_mc = 72.0

    text = f"{item.get('name', '')} {item.get('symbol', '')} {item.get('track', '')}".lower()
    x_ms = float(item.get("x_mindshare_score") or 0.0)
    s_narr = 60.0 + min(24.0, x_ms * 0.35)
    if any(_kw_match(text, t) for t in approved_tracks):
        s_narr += 10.0
    if any(_kw_match(text, k) for k in hot_keywords):
        s_narr += 8.0
    s_narr = min(100.0, s_narr)

    liq_usd = float(item.get("liq_usd") or 0.0)
    mc_usd = max(float(item.get("mc_usd") or 1.0), 1.0)
    liq_ratio = liq_usd / mc_usd
    s_liq = 60.0 + (18.0 if 0.08 <= liq_ratio <= 0.60 else 0.0) + (16.0 if liq_usd >= 80_000 else (8.0 if liq_usd >= 30_000 else 0.0))
    s_liq = min(100.0, s_liq)

    total = s_mom * w_mom + s_buy * w_buy + s_mc * w_mc + s_narr * w_narr + s_liq * w_liq + memory_adj
    return round(min(max(total, 0.0), 100.0), 1)


def calculate_value_fundamental_score(item: dict, potential_tracks: list) -> float:
    score = 35.0
    tvl = float(item.get("tvl_usd") or 0.0)
    tvl_chg = float(item.get("tvl_change_7d") or 0.0)
    fees_24h = float(item.get("protocol_fees_24h") or 0.0)
    mc_usd = float(item.get("mc_usd") or 0.0)
    liq_usd = float(item.get("liq_usd") or 0.0)
    mc_fdv = float(item.get("mc_fdv_ratio") or 0.0)
    commits = int(item.get("commits_4w") or 0)
    vc_hits = item.get("vc_hits") or []

    if tvl >= 5_000_000.0:
        score += 12.0
    elif tvl >= 1_000_000.0:
        score += 7.0
    if tvl_chg >= 25.0:
        score += 12.0
    elif tvl_chg >= 10.0:
        score += 8.0
    elif tvl_chg <= -15.0:
        score -= 10.0

    if fees_24h >= 20_000.0:
        score += 14.0
    elif fees_24h >= 3_000.0:
        score += 9.0
    elif fees_24h >= 1_000.0:
        score += 5.0

    ps = round(mc_usd / (fees_24h * 365.0), 2) if fees_24h > 0 and mc_usd > 0 else 0.0
    item["ps_ratio"] = ps
    if 0 < ps <= 15.0:
        score += 8.0
    elif 15.0 < ps <= 35.0:
        score += 4.0

    mc_to_tvl = round(mc_usd / tvl, 2) if tvl > 0 and mc_usd > 0 else 0.0
    item["mc_to_tvl"] = mc_to_tvl
    if 0 < mc_to_tvl <= 1.2:
        score += 8.0
    elif 1.2 < mc_to_tvl <= 2.5:
        score += 4.0
    elif mc_to_tvl > 8.0:
        score -= 6.0

    if mc_fdv >= 55.0:
        score += 6.0
    elif 0 < mc_fdv < 20.0:
        score -= 8.0
    if commits >= 15:
        score += 8.0
    elif commits >= 5:
        score += 5.0
    if vc_hits:
        score += 6.0

    if liq_usd >= 300_000.0:
        score += 6.0
    elif liq_usd >= 100_000.0:
        score += 3.0

    text = f"{item.get('name', '')} {item.get('track', '')} {item.get('matched_kw', '')}".lower()
    if any(_kw_match(text, str(pt.get("name") or "")) for pt in (potential_tracks or []) if isinstance(pt, dict)):
        score += 6.0

    return round(min(100.0, max(0.0, score)), 1)


def check_token_security(chain: str, contract: str, mc_usd: float = 0.0, p_data: dict = None) -> tuple:
    if not contract:
        return False, "缺少合约地址"
    chain_lower = chain.lower().strip()
    is_micro = 0 < mc_usd < 1_000_000.0

    if chain_lower == "solana":
        try:
            resp = _SESSION.get(f"https://api.rugcheck.xyz/v1/tokens/{contract}/report/summary", timeout=6)
            if resp.status_code == 200:
                data = resp.json() or {}
                top_holders = data.get("topHolders") or []
                if top_holders and isinstance(p_data, dict):
                    top10 = sum(float(h.get("pct") or 0.0) for h in top_holders[:10])
                    p_data["holder_top10_pct"] = round(top10, 1)
                    if top10 > 60.0 and is_micro:
                        return False, f"Solana筹码过度集中(Top10={top10:.1f}%)"
                for r in (data.get("risks") or []):
                    if str(r.get("level", "")).lower() in ("danger", "critical") or "honeypot" in str(r.get("name", "")).lower():
                        return False, f"RugCheck高危: {r.get('name')}"
                return True, "RugCheck安全通过"
        except Exception:
            return (False, "微盘RugCheck审计超时拦截") if is_micro else (True, "RugCheck超时(中大盘放行)")

    chain_id = GOPLUS_CHAIN_IDS.get(chain_lower)
    if chain_id:
        try:
            resp = _SESSION.get(
                f"https://api.gopluslabs.io/api/v1/token_security/{chain_id}",
                params={"contract_addresses": contract.lower()},
                timeout=6,
            )
            if resp.status_code == 200:
                info = (resp.json().get("result") or {}).get(contract.lower()) or {}
                if info.get("is_honeypot") == "1":
                    return False, "GoPlus判定为貔貅盘"
                if info.get("cannot_sell_all") == "1":
                    return False, "GoPlus检测到限制卖出"
                if info.get("hidden_owner") == "1" and is_micro:
                    return False, "GoPlus检测到隐藏Owner权限"
                sell_tax = float(info.get("sell_tax") or 0)
                buy_tax = float(info.get("buy_tax") or 0)
                if sell_tax > 0.08 or buy_tax > 0.08:
                    return False, f"税率过高(买{buy_tax*100:.0f}%/卖{sell_tax*100:.0f}%)"
                holders = info.get("holders") or []
                if holders and isinstance(p_data, dict):
                    top10 = sum(float(h.get("percent") or 0.0) * 100.0 for h in holders[:10])
                    p_data["holder_top10_pct"] = round(top10, 1)
                    if top10 > 65.0 and is_micro:
                        return False, f"EVM筹码过度集中(Top10={top10:.1f}%)"
                return True, "GoPlus安全通过"
        except Exception:
            return (False, "微盘GoPlus审计超时拦截") if is_micro else (True, "GoPlus超时(中大盘放行)")

    return (True, "主流链基础通过") if chain_lower in config.ALLOWED_CHAINS else (False, f"非白名单链({chain_lower})")


def _fetch_github_commits_30d(repo_url: str) -> int:
    m = re.search(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", str(repo_url or ""))
    if not m:
        return 0
    repo = m.group(1).rstrip("/")
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).isoformat()
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Crypto-Alpha-Hunter"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    try:
        r = _SESSION.get(f"https://api.github.com/repos/{repo}/commits", params={"since": since, "per_page": 30}, headers=headers, timeout=5)
        if r.status_code == 200 and isinstance(r.json(), list):
            return len(r.json())
    except Exception:
        pass
    return 0


def enrich_value_fundamentals(p_data: dict, vc_entities: list, value_leads: list = None, deep_tavily: bool = False) -> dict:
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    if COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = COINGECKO_API_KEY

    name_lower = p_data.get("name", "").lower()
    sym_lower = p_data.get("symbol", "").lower()
    sym_upper = sym_lower.upper()
    p_data["vc_hits"] = [vc for vc in vc_entities if vc and (vc in name_lower or (len(name_lower) >= 3 and name_lower in vc))][:3]

    for ld in value_leads or []:
        if str(ld.get("symbol") or "").upper() == sym_upper:
            p_data["tvl_usd"] = max(float(p_data.get("tvl_usd") or 0.0), float(ld.get("tvl_usd") or 0.0))
            p_data["tvl_change_7d"] = float(ld.get("tvl_change_7d") or p_data.get("tvl_change_7d") or 0.0)
            p_data["protocol_fees_24h"] = max(float(p_data.get("protocol_fees_24h") or 0.0), float(ld.get("protocol_fees_24h") or 0.0))
            if not p_data.get("coingecko_id") and ld.get("gecko_id"):
                p_data["coingecko_id"] = ld["gecko_id"]
            break

    cid = str(p_data.get("coingecko_id") or "").strip()
    if not cid and p_data.get("mc_usd", 0) >= 400_000:
        try:
            s_resp = _SESSION.get("https://api.coingecko.com/api/v3/search", params={"query": p_data.get("symbol")}, headers=headers, timeout=6)
            if s_resp.status_code == 200:
                coins = s_resp.json().get("coins") or []
                match = next((c for c in coins if str(c.get("symbol", "")).lower() == sym_lower), None)
                if match and match.get("id"):
                    cid = str(match["id"])
                    p_data["coingecko_id"] = cid
        except Exception:
            pass

    if cid:
        try:
            c_resp = _SESSION.get(
                f"https://api.coingecko.com/api/v3/coins/{cid}",
                params={"localization": "false", "tickers": "false", "community_data": "false"},
                headers=headers,
                timeout=7,
            )
            if c_resp.status_code == 200:
                cdata = c_resp.json() or {}
                mdata = cdata.get("market_data") or {}
                mc = float((mdata.get("market_cap") or {}).get("usd") or 0)
                fdv = float((mdata.get("fully_diluted_valuation") or {}).get("usd") or 0)
                if mc > 0 and fdv > 0:
                    p_data["mc_fdv_ratio"] = round((mc / fdv) * 100.0, 1)
                ath_chg = (mdata.get("ath_change_percentage") or {}).get("usd")
                if ath_chg is not None:
                    p_data["ath_drop"] = round(float(ath_chg), 1)
                dev = cdata.get("developer_data") or {}
                commits = int(dev.get("commit_count_4_weeks") or 0)
                if commits == 0:
                    repos = ((cdata.get("links") or {}).get("repos_url") or {}).get("github") or []
                    if repos:
                        commits = _fetch_github_commits_30d(repos[0])
                p_data["commits_4w"] = commits
        except Exception:
            pass

    if deep_tavily and TAVILY_API_KEY:
        try:
            resp = _SESSION.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": TAVILY_API_KEY,
                    "query": f'"{p_data.get("name")}" "{sym_upper}" crypto protocol tokenomics unlock revenue audit',
                    "search_depth": "basic",
                    "max_results": 3,
                },
                timeout=9,
            )
            if resp.status_code == 200:
                items = resp.json().get("results") or []
                snippets = [f"{r.get('title', '')}: {str(r.get('content', ''))[:110]}" for r in items if r.get("title")]
                if snippets:
                    p_data["tavily_deep_research"] = " | ".join(snippets)[:420]
                    p_data["news_context"] = snippets[0][:120]
        except Exception:
            pass
    return p_data


def fetch_tavily_context(symbol: str, name: str, track: str) -> str:
    if not TAVILY_API_KEY:
        return f"所属赛道: {track}，链上短线资金异动"
    try:
        resp = _SESSION.post(
            "https://api.tavily.com/search",
            json={"api_key": TAVILY_API_KEY, "query": f"{name} {symbol} crypto token {track}", "search_depth": "basic", "max_results": 2},
            timeout=7,
        )
        if resp.status_code == 200:
            snippets = [r.get("title", "") for r in (resp.json().get("results") or []) if r.get("title")]
            if snippets:
                return " | ".join(snippets)[:120]
    except Exception:
        pass
    return f"所属赛道: {track}，链上资金共振"


def send_feishu_card(projects: list, watchlist_added: list, evo_state: dict):
    if not FEISHU_WEBHOOK_URL or (not projects and not watchlist_added):
        return

    lanes = evo_state.get("lanes") or {}
    hot_e = lanes.get("hot") or {}
    val_e = lanes.get("value") or {}
    lines = [
        f"🧬 **热点轨 Gen#{hot_e.get('generation', 1)}** (MFE:{hot_e.get('mfe_hit_rate_pct', 0)}% / 期望:{hot_e.get('expectancy_pct', 0):+.1f}%) | "
        f"**价值轨 Gen#{val_e.get('generation', 1)}** (MFE:{val_e.get('mfe_hit_rate_pct', 0)}% / 期望:{val_e.get('expectancy_pct', 0):+.1f}%)\n---"
    ]
    for idx, p in enumerate(projects, 1):
        lane_tag = "🏛️ 价值买点" if p.get("track_lane") == "value" else "⚡ 热点脉冲"
        lines.append(
            f"**{idx}. {p['name']} (${p['symbol']})** | `{lane_tag}` | 分数: **{p['score']}**\n"
            f"• **买点**: {p.get('entry_timing', '')} | **市值/LP**: `${p['mc_wan']:.1f}W / ${p['liq_wan']:.1f}W`\n"
            f"• **催化**: {p.get('catalyst', '')}\n"
            f"• **简评**: {p.get('report', '')}\n"
            f"• [DEX 实时行情]({p.get('dex_url', '#')})\n"
        )
    if watchlist_added:
        lines.append("---\n⏳ **新入候选池（基本面优秀，等待买点）**:")
        for w in watchlist_added[:4]:
            lines.append(f"• **${w['symbol']}** (基本面 {w['fundamental_score']:.0f}分) — {w.get('wait_reason', '')}")

    payload = {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": f"🎯 V10.0 双轨信号战报 ({len(projects)}买点 / {len(watchlist_added)}候选)"}, "template": "turquoise"},
            "elements": [{"tag": "markdown", "content": "\n".join(lines)}],
        },
    }
    try:
        _SESSION.post(FEISHU_WEBHOOK_URL, json=payload, timeout=10)
    except Exception as e:
        log.warning("飞书群卡片推送异常: %s", e)


def _run_hot_pulse_lane(
    raw_candidates: list,
    existing_keys: set,
    hot_evo: dict,
    mem: dict,
    approved_tracks: list,
    hot_keywords: list,
    merged_x_hot: list,
    now_str: str,
) -> tuple:
    g = hot_evo.get("guardrails") or config.HOT_LANE_DEFAULTS["guardrails"]
    w = hot_evo.get("weights") or config.HOT_LANE_DEFAULTS["weights"]
    exit_cfg = hot_evo.get("exit_params") or config.HOT_LANE_DEFAULTS["exit_params"]

    min_mc = float(g.get("min_mc_wan", 8.0)) * 10000.0
    max_mc = float(g.get("max_mc_wan", 500.0)) * 10000.0
    min_liq = float(g.get("min_liq_wan", 1.8)) * 10000.0
    min_score = float(g.get("min_score_threshold", 68.0))

    funnel = {"raw": len(raw_candidates), "blacklist_or_dup": 0, "mc_liq": 0, "timing": 0, "security": 0, "ai_veto": 0, "selected": 0}
    qualified = []
    rejected = []

    for item in raw_candidates:
        sym_l = item["symbol"].lower()
        clean_sym = re.sub(r"[^a-z0-9]", "", sym_l)
        if sym_l in MEGA_CAP_BLACKLIST or clean_sym in MEGA_CAP_BLACKLIST or project_unique_key(item) in existing_keys:
            funnel["blacklist_or_dup"] += 1
            continue

        if float(item.get("x_mindshare_score") or 0) <= 0:
            xh = x_signal_engine.match_token_x_signal(item["symbol"], item["contract"], merged_x_hot)
            if xh:
                item["x_mindshare_score"] = float(xh.get("mindshare_score") or 0.0)
                item["x_authors_count"] = int(xh.get("unique_authors") or 0)
                item["x_signal_summary"] = str(xh.get("summary") or "")

        item["track_lane"] = "hot"
        item["project_type"] = "⚡ 热点脉冲"
        _, trk = classify_project_and_track(item, approved_tracks, hot_keywords)
        item["track"] = trk

        mc_usd, liq_usd = float(item.get("mc_usd") or 0.0), float(item.get("liq_usd") or 0.0)
        if mc_usd < min_mc or mc_usd > max_mc or liq_usd < min_liq:
            funnel["mc_liq"] += 1
            continue

        mem_ctx = memory_store.retrieve_relevant_context(mem, item)
        ok, timing_label, t_score, rej_msg = assess_hot_pulse_entry(item, g, exempt_deadcat=mem_ctx.get("exempt_deadcat", False))
        if not ok:
            funnel["timing"] += 1
            rejected.append({**item, "reject_stage": "hot_timing", "reject_reason": rej_msg})
            continue

        item["entry_timing"] = timing_label
        item["timing_score"] = t_score
        item["memory_summary"] = mem_ctx.get("summary_text", "")
        item["memory_score_adj"] = mem_ctx.get("score_adjustment", 0.0)
        item["matched_playbook_ids"] = mem_ctx.get("matched_playbook_ids", [])
        item["quant_score"] = calculate_hot_quant_score(item, t_score, w, approved_tracks, hot_keywords, memory_adj=item["memory_score_adj"])
        qualified.append(item)

    qualified.sort(key=lambda x: x["quant_score"], reverse=True)
    shortlist = qualified[:6]

    def _eval_hot(p_data):
        sec_ok, sec_msg = check_token_security(p_data["chain"], p_data["contract"], p_data.get("mc_usd", 0.0), p_data)
        if not sec_ok:
            return p_data, False, sec_msg, None
        p_data["security_status"] = sec_msg
        p_data["news_context"] = fetch_tavily_context(p_data["symbol"], p_data["name"], p_data["track"])
        res = llm_engine.fast_hot_evaluate(p_data, hot_evo)
        return p_data, True, sec_msg, res

    picks = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_eval_hot, shortlist))

    for p_data, sec_ok, sec_msg, eval_res in results:
        if not sec_ok:
            funnel["security"] += 1
            rejected.append({**p_data, "reject_stage": "security", "reject_reason": sec_msg})
            continue
        ai_score, report, v_track, catalyst, ai_timing = eval_res
        final_score = round(p_data["quant_score"] * 0.55 + float(ai_score) * 0.45, 1)
        if float(ai_score) < 62.0 or final_score < min_score:
            funnel["ai_veto"] += 1
            rejected.append({**p_data, "reject_stage": "hot_ai_veto", "reject_reason": f"AI {ai_score} / 总分 {final_score} < {min_score}"})
            continue

        p_data.update({
            "track_lane": "hot",
            "cohort_version": 10,
            "score": final_score,
            "report": report,
            "project_type": "⚡ 热点脉冲",
            "track": v_track,
            "catalyst": catalyst,
            "entry_timing": ai_timing or p_data["entry_timing"],
            "found_at": now_str,
            "recommended_price": p_data["price"],
            "live_price": p_data["price"],
            "peak_price": p_data["price"],
            "peak_roi_pct": 0.0,
            "live_roi_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "roi_history": [0.0],
            "trend_status": "新入选",
            "status": "open",
            "stop_loss_pct": exit_cfg.get("hard_sl_pct", -18.0),
            "take_profit_pct": exit_cfg.get("partial_tp_trigger_pct", 40.0),
            "partial_tp_portion": exit_cfg.get("partial_tp_portion", 0.50),
            "position_tier": "轻仓狙击(1-2%)",
        })
        picks.append(normalize_project(p_data))
        funnel["selected"] += 1

    return picks, rejected, funnel


def _run_value_protocol_lane(
    value_raw: list,
    watchlist: list,
    existing_keys: set,
    value_evo: dict,
    vc_entities: list,
    value_leads: list,
    potential_tracks: list,
    now_str: str,
    ohlcv_fetcher=None,
    dex_fetcher=None,
) -> tuple:
    g = value_evo.get("guardrails") or config.VALUE_LANE_DEFAULTS["guardrails"]
    exit_cfg = value_evo.get("exit_params") or config.VALUE_LANE_DEFAULTS["exit_params"]
    min_mc = float(g.get("min_mc_wan", 50.0)) * 10000.0
    max_mc = float(g.get("max_mc_wan", 8000.0)) * 10000.0
    min_liq = float(g.get("min_liq_wan", 5.0)) * 10000.0
    min_fund = float(g.get("min_fundamental_score", 65.0))
    min_ai = float(g.get("min_ai_score", 68.0))
    fetch_kline = ohlcv_fetcher or watchlist_engine.fetch_dex_ohlcv_4h

    funnel = {
        "watchlist_checked": len([w for w in (watchlist or []) if w.get("state") == "WATCHING"]),
        "watchlist_promoted": 0,
        "raw": len(value_raw),
        "mc_liq_age": 0,
        "fundamental_fail": 0,
        "deep_ai_fail": 0,
        "added_to_watchlist": 0,
        "direct_entry_ready": 0,
    }

    leads_map = {str(ld.get("symbol") or "").upper(): ld for ld in (value_leads or []) if ld.get("symbol")}
    updated_watchlist, promoted_items = watchlist_engine.refresh_watchlist_and_promote(
        watchlist, existing_keys, value_leads_map=leads_map, ohlcv_fetcher=fetch_kline, dex_fetcher=dex_fetcher
    )

    value_picks = []
    newly_watchlisted = []
    seen_wl_keys = {w["key"] for w in updated_watchlist if w.get("state") == "WATCHING"}

    for pr in promoted_items:
        k = project_unique_key(pr)
        if k in existing_keys:
            continue
        final_s = round(pr.get("fundamental_score", 70.0) * 0.40 + pr.get("ai_score", 70.0) * 0.35 + pr.get("timing_score", 85.0) * 0.25, 1)
        proj = normalize_project({
            **pr,
            "track_lane": "value",
            "cohort_version": 10,
            "project_type": "🏛️ 价值协议",
            "score": final_s,
            "found_at": now_str,
            "recommended_price": pr["price"],
            "live_price": pr["price"],
            "peak_price": pr["price"],
            "roi_history": [0.0],
            "trend_status": "候选池触发买点",
            "status": "open",
            "stop_loss_pct": exit_cfg.get("hard_sl_pct", -25.0),
            "take_profit_pct": exit_cfg.get("partial_tp_trigger_pct", 50.0),
            "partial_tp_portion": exit_cfg.get("partial_tp_portion", 0.40),
            "position_tier": "标准建仓(3-5%)",
            "promoted_from_watchlist": True,
        })
        value_picks.append(proj)
        existing_keys.add(k)
        funnel["watchlist_promoted"] += 1

    pre_filtered = []
    for item in value_raw:
        k = project_unique_key(item)
        sym_l = item["symbol"].lower()
        if sym_l in MEGA_CAP_BLACKLIST or k in existing_keys or k in seen_wl_keys:
            continue
        mc_usd = float(item.get("mc_usd") or 0.0)
        liq_usd = float(item.get("liq_usd") or 0.0)
        age_h = float(item.get("pool_age_hours") or 0.0)
        if mc_usd < min_mc or mc_usd > max_mc or liq_usd < min_liq or age_h < float(g.get("min_pool_age_hours", 72.0)):
            funnel["mc_liq_age"] += 1
            continue
        pre_filtered.append(item)

    pre_filtered.sort(
        key=lambda x: (float(x.get("tvl_usd") or 0.0) > 0, float(x.get("protocol_fees_24h") or 0.0), float(x.get("liq_usd") or 0.0)),
        reverse=True,
    )

    def _enrich_and_score_value(item):
        sec_ok, sec_msg = check_token_security(item["chain"], item["contract"], item.get("mc_usd", 0.0), item)
        if not sec_ok:
            return item, False, sec_msg
        enrich_value_fundamentals(item, vc_entities, value_leads, deep_tavily=True)
        item["security_status"] = sec_msg
        item["fundamental_score"] = calculate_value_fundamental_score(item, potential_tracks)
        return item, True, sec_msg

    with ThreadPoolExecutor(max_workers=3) as pool:
        enriched_list = list(pool.map(_enrich_and_score_value, pre_filtered[:8]))

    deep_candidates = []
    for item, sec_ok, _ in enriched_list:
        if not sec_ok:
            continue
        has_real_anchor = (
            float(item.get("tvl_usd") or 0.0) >= 1_000_000.0
            or float(item.get("protocol_fees_24h") or 0.0) >= 1_000.0
            or int(item.get("commits_4w") or 0) >= 5
            or bool(item.get("vc_hits"))
        )
        if not has_real_anchor or float(item.get("fundamental_score") or 0.0) < min_fund:
            funnel["fundamental_fail"] += 1
            continue
        deep_candidates.append(item)

    deep_candidates.sort(key=lambda x: x["fundamental_score"], reverse=True)
    for item in deep_candidates[:4]:
        ai_score, report, v_track, catalyst, deep_eval = llm_engine.deep_value_evaluate(item, value_evo)
        item["ai_score"] = ai_score
        item["deep_eval"] = deep_eval
        item["track"] = v_track
        item["catalyst"] = catalyst
        item["report"] = report
        if ai_score < min_ai or deep_eval.get("verdict") == "淘汰":
            funnel["deep_ai_fail"] += 1
            continue

        candles = fetch_kline(item["chain"], item.get("pool_address", ""), item["contract"])
        timing = watchlist_engine.evaluate_value_entry_timing(item, candles)
        if timing["ready"]:
            final_s = round(item["fundamental_score"] * 0.40 + ai_score * 0.35 + timing["timing_score"] * 0.25, 1)
            proj = normalize_project({
                **item,
                "track_lane": "value",
                "cohort_version": 10,
                "project_type": "🏛️ 价值协议",
                "score": final_s,
                "entry_timing": timing["signal_label"],
                "found_at": now_str,
                "recommended_price": item["price"],
                "live_price": item["price"],
                "peak_price": item["price"],
                "roi_history": [0.0],
                "trend_status": "新入选(买点就绪)",
                "status": "open",
                "stop_loss_pct": exit_cfg.get("hard_sl_pct", -25.0),
                "take_profit_pct": exit_cfg.get("partial_tp_trigger_pct", 50.0),
                "partial_tp_portion": exit_cfg.get("partial_tp_portion", 0.40),
                "position_tier": "标准建仓(3-5%)",
            })
            value_picks.append(proj)
            existing_keys.add(project_unique_key(proj))
            funnel["direct_entry_ready"] += 1
        else:
            updated_watchlist = watchlist_engine.upsert_watchlist_candidate(updated_watchlist, item, timing)
            newly_watchlisted.append({
                "symbol": item["symbol"],
                "fundamental_score": item["fundamental_score"],
                "ai_score": ai_score,
                "wait_reason": timing["wait_reason"],
            })
            funnel["added_to_watchlist"] += 1
            log.info("⏳ [入价值候选池] $%s (基本面%.0f/AI%.0f) — %s", item["symbol"], item["fundamental_score"], ai_score, timing["wait_reason"])

    return value_picks, updated_watchlist, newly_watchlisted, funnel


def run_job2(lane: str = "all"):
    lane_mode = (lane or "all").strip().lower()
    if lane_mode not in ("all", "hot", "value"):
        lane_mode = "all"
    log.info("[Job 2 V10.0] 启动真双轨狙击引擎（极速热点轨 × 价值协议深挖与候选池）...")
    llm_engine.reset_circuit_breaker()
    db = FeishuDB()
    local_db = load_local_db()
    mem = memory_store.load_memory()
    evo_state = local_db["evolution_state"]
    hot_evo = evo_state["lanes"]["hot"]
    value_evo = evo_state["lanes"]["value"]

    approved_tracks = db.get_approved_tracks() or [t.get("name", "") for t in (local_db.get("tracks") or []) if isinstance(t, dict) and t.get("name")]
    hot_keywords = [k.get("keyword", "") for k in (local_db.get("hot_keywords") or []) if isinstance(k, dict) and k.get("keyword")]
    trending_symbols = [str(s).upper() for s in (local_db.get("trending_symbols") or [])]
    vc_entities = [str(v).lower() for v in (local_db.get("vc_entities") or [])]
    value_leads = local_db.get("value_protocol_leads") or []
    potential_tracks = local_db.get("potential_tracks") or []

    x_live = x_signal_engine.collect_x_signals(hot_keywords, fast_mode=True)
    merged_x_hot = list(x_live.get("x_hot_tokens") or []) + list(local_db.get("x_hot_tokens") or [])
    if x_live.get("x_hot_tokens"):
        local_db["x_hot_tokens"] = x_live["x_hot_tokens"]
        local_db["x_adapter_status"] = x_live.get("adapter_status") or []

    with ThreadPoolExecutor(max_workers=5) as pool:
        f_x = pool.submit(scan_x_triggered_gems, merged_x_hot)
        f_val = pool.submit(scan_value_protocol_candidates, value_leads)
        f_new = pool.submit(scan_gecko_pools, "new_pools", 3)
        f_trend = pool.submit(scan_gecko_pools, "trending_pools", 2)
        f_dex = pool.submit(scan_dexscreener_early_gems, hot_keywords, trending_symbols)

        x_direct = f_x.result()
        val_direct = f_val.result()
        gecko_new = f_new.result()
        gecko_trending = f_trend.result()
        dex_narr = f_dex.result()

    def _dedup(items):
        mp = {}
        for it in items:
            if not it.get("symbol") or not it.get("contract") or it.get("chain") not in config.ALLOWED_CHAINS:
                continue
            k = project_unique_key(it)
            if k not in mp or it.get("vol_1h", 0) > mp[k].get("vol_1h", 0):
                mp[k] = it
        return list(mp.values())

    hot_raw = _dedup(x_direct + gecko_new + gecko_trending + dex_narr)
    mature_pools = [p for p in gecko_trending if p.get("pool_age_hours", 0) >= 72.0 and p.get("mc_usd", 0) >= 500_000.0]
    value_raw = _dedup(val_direct + mature_pools)

    existing_projects = [normalize_project(p) for p in (local_db.get("projects") or [])]
    existing_keys = {project_unique_key(p) for p in existing_projects if p.get("status") == "open"}

    tz_bj = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M")

    prev_funnel = local_db.get("funnel_stats") or {}
    hot_picks, hot_rejected, hot_funnel = [], [], dict(prev_funnel.get("hot") or {})
    if lane_mode in ("all", "hot"):
        hot_picks, hot_rejected, hot_funnel = _run_hot_pulse_lane(
            hot_raw, set(existing_keys), hot_evo, mem, approved_tracks, hot_keywords, merged_x_hot, now_str
        )
        for p in hot_picks:
            existing_keys.add(project_unique_key(p))

    # hot 模式仍做轻量候选池巡检（不跑重型新协议3-Agent尽调），确保候选池回踩买点也能最短时间触发！
    value_input = value_raw if lane_mode in ("all", "value") else []
    value_picks, updated_watchlist, newly_watchlisted, value_funnel = _run_value_protocol_lane(
        value_input, local_db.get("watchlist_value") or [], set(existing_keys), value_evo,
        vc_entities, value_leads, potential_tracks, now_str,
    )
    if lane_mode == "hot":
        prev_val_f = dict(prev_funnel.get("value") or {})
        prev_val_f["watchlist_checked"] = value_funnel.get("watchlist_checked", 0)
        prev_val_f["watchlist_promoted"] = value_funnel.get("watchlist_promoted", 0)
        value_funnel = prev_val_f

    final_picks = value_picks + hot_picks
    for canonical in final_picks:
        db.save_alpha_project(canonical)
        log.info("✅ [入选 %s] %s ($%s) | %s | 市值:$%.1fW | 分数:%.1f", canonical["track_lane"].upper(), canonical["name"], canonical["symbol"], canonical["entry_timing"], canonical["mc_wan"], canonical["score"])

    memory_store.record_rejections(mem, hot_rejected)
    memory_store.save_memory(mem)

    merged_projects = final_picks + existing_projects
    dedup_projects, seen_keys = [], set()
    for p in merged_projects:
        k = project_unique_key(p)
        if p.get("symbol") and k not in seen_keys:
            seen_keys.add(k)
            dedup_projects.append(p)

    local_db["updated_at"] = now_str
    local_db["projects"] = dedup_projects[:80]
    local_db["watchlist_value"] = updated_watchlist
    local_db["funnel_stats"] = {"hot": hot_funnel, "value": value_funnel, "updated_at": now_str}
    local_db["evolution_state"] = evo_state

    llm_meta = llm_engine.get_last_llm_meta()
    if llm_meta.get("provider"):
        local_db.setdefault("api_status", {})["llm"] = {"ok": True, "msg": f"正常 ({llm_meta['provider']}/{llm_meta['model']})"}

    os.makedirs(os.path.dirname(LOCAL_DB_PATH) or ".", exist_ok=True)
    with open(LOCAL_DB_PATH, "w", encoding="utf-8") as f:
        json.dump(local_db, f, ensure_ascii=False, indent=2)

    log.info("[漏斗统计] 热点轨: %s | 价值轨: %s", hot_funnel, value_funnel)
    build_dashboard(
        f"🎯 V10.0 双轨更新 ({len(final_picks)}买点 / {len(newly_watchlisted)}入候选池)" if (final_picks or newly_watchlisted) else "",
        f"新买点: {', '.join(p['symbol'] for p in final_picks)} | 新候选: {', '.join(w['symbol'] for w in newly_watchlisted)}",
    )
    if final_picks or newly_watchlisted:
        send_feishu_card(final_picks, newly_watchlisted, evo_state)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crypto Alpha Hunter V10.0 双轨狙击引擎")
    parser.add_argument("--lane", choices=["all", "hot", "value"], default="all", help="运行轨道: all(双轨) / hot(极速热点+候选池巡检) / value(价值深挖)")
    args = parser.parse_args()
    run_job2(lane=args.lane)
