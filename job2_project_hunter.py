# job2_project_hunter.py - V9.0 X热点优先 + 真价值深挖双轨狙击引擎（主链白名单 + 严格安全审计 + 探索槽位 + Playbook归因）
from concurrent.futures import ThreadPoolExecutor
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
    DEFAULT_EVOLUTION_STATE,
)
from feishu_db import FeishuDB
import llm_engine
from logger import get_logger
import memory_store
from models import normalize_project, project_unique_key
from notifier import build_dashboard
import x_signal_engine

log = get_logger("job2_project_hunter")
_SESSION = requests.Session()
LOCAL_DB_PATH = "docs/alpha_db.json"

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
    "op", "inj", "sei", "tia", "stx", "fil", "atom", "imx", "aa", "mkr", "ldo",
    "usdt", "usdc", "dai", "fdusd", "usde", "wbtc", "weth", "wsol", "wbnb",
    "gala", "sand", "mana", "axs", "ape", "chz", "eos", "xlm", "hbar", "vet",
    "algo", "flow", "theta", "egld", "xtz", "mina", "rose", "kava", "zil", "ens",
    "crv", "snx", "comp", "1inch", "sushi", "cake", "gmx", "dydx", "pendle",
    "ena", "ethfi", "eigen", "strk", "zk", "zro", "wormhole", "jup", "pyth",
    "ondo", "jasmy", "not", "dogs", "hmstr", "cat", "popcat", "mew", "brett",
    "mog", "neiro", "turbo", "bome", "sloth", "myro", "wen", "trump", "melania",
}


def load_local_db() -> dict:
    if os.path.exists(LOCAL_DB_PATH):
        try:
            with open(LOCAL_DB_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception as e:
            log.warning("读取 %s 异常: %s", LOCAL_DB_PATH, e)
    return {
        "updated_at": "",
        "hot_keywords": [],
        "vc_And_news": [],
        "tracks": [],
        "projects": [],
        "evolution_state": DEFAULT_EVOLUTION_STATE,
    }


def get_active_evolution_state(local_db: dict) -> dict:
    state = dict(DEFAULT_EVOLUTION_STATE)
    saved = local_db.get("evolution_state")
    if isinstance(saved, dict):
        state.update(saved)
        guardrails = dict(DEFAULT_EVOLUTION_STATE["guardrails"])
        if isinstance(saved.get("guardrails"), dict):
            guardrails.update(saved["guardrails"])
        state["guardrails"] = guardrails

        weights = dict(DEFAULT_EVOLUTION_STATE["weights"])
        if isinstance(saved.get("weights"), dict):
            weights.update(saved["weights"])
        state["weights"] = weights
    return state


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
            s = created_at_val.replace("Z", "+00:00")
            dt = datetime.datetime.fromisoformat(s)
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
        return f"{hours / 24.0:.1f}天(次新轮动)"
    return f"{int(hours / 24.0)}天"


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
                    tid = inc.get("id", "")
                    attrs = inc.get("attributes", {}) or {}
                    token_meta[tid] = {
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
                vol_24h = float(vol_map.get("h24") or 0.0)
                vol_1h = float(vol_map.get("h1") or 0.0)

                chg_map = attrs.get("price_change_percentage", {}) or {}
                chg_1h = float(chg_map.get("h1") or 0.0)
                chg_6h = float(chg_map.get("h6") or 0.0)
                chg_24h = float(chg_map.get("h24") or 0.0)

                txns_24h = (attrs.get("transactions", {}) or {}).get("h24", {}) or {}
                buys = int(txns_24h.get("buys") or 0)
                sells = int(txns_24h.get("sells") or 0)
                total_tx = buys + sells
                buy_ratio = round((buys / total_tx) * 100, 1) if total_tx > 0 else 50.0

                pool_age_h = _calc_pool_age_hours(attrs.get("pool_created_at"))
                pool_addr = str(attrs.get("address", ""))
                mc_fdv_ratio = round((mc_usd / fdv_usd) * 100.0, 1) if fdv_usd > 0 and mc_usd > 0 else 0.0

                results.append(
                    {
                        "name": name,
                        "symbol": symbol.upper(),
                        "chain": chain_clean,
                        "contract": contract,
                        "price": price_usd,
                        "mc_usd": mc_usd,
                        "mc_fdv_ratio": mc_fdv_ratio,
                        "liq_usd": liq_usd,
                        "vol_24h": vol_24h,
                        "vol_1h": vol_1h,
                        "chg_1h": chg_1h,
                        "chg_6h": chg_6h,
                        "chg_24h": chg_24h,
                        "buys_24h": buys,
                        "sells_24h": sells,
                        "buy_ratio": buy_ratio,
                        "pool_age_hours": pool_age_h,
                        "age_label": _format_age_label(pool_age_h),
                        "source": f"Gecko_{endpoint_type}",
                        "dex_url": f"https://www.geckoterminal.com/{net_id}/pools/{pool_addr}" if net_id and pool_addr else f"https://dexscreener.com/search?q={contract}",
                    }
                )
        except Exception as e:
            log.warning("GeckoTerminal (%s p%d) 扫描异常: %s", endpoint_type, page, e)
    return results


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
        vol_24h = float(vol_map.get("h24") or 0.0)
        vol_1h = float(vol_map.get("h1") or 0.0)

        chg_map = pair.get("priceChange", {}) or {}
        chg_1h = float(chg_map.get("h1") or 0.0)
        chg_6h = float(chg_map.get("h6") or 0.0)
        chg_24h = float(chg_map.get("h24") or 0.0)

        tx_24h = (pair.get("txns", {}) or {}).get("h24", {}) or {}
        buys = int(tx_24h.get("buys") or 0)
        sells = int(tx_24h.get("sells") or 0)
        total_tx = buys + sells
        buy_ratio = round((buys / total_tx) * 100, 1) if total_tx > 0 else 50.0

        pool_age_h = _calc_pool_age_hours(pair.get("pairCreatedAt"))
        dex_url = str(pair.get("url") or f"https://dexscreener.com/{chain}/{contract}")
        mc_fdv_ratio = round((mc_usd / fdv_usd) * 100.0, 1) if fdv_usd > 0 and mc_usd > 0 else 0.0

        return {
            "name": name,
            "symbol": symbol,
            "chain": chain,
            "contract": contract,
            "price": price,
            "mc_usd": mc_usd,
            "mc_fdv_ratio": mc_fdv_ratio,
            "liq_usd": liq_usd,
            "vol_24h": vol_24h,
            "vol_1h": vol_1h,
            "chg_1h": chg_1h,
            "chg_6h": chg_6h,
            "chg_24h": chg_24h,
            "buys_24h": buys,
            "sells_24h": sells,
            "buy_ratio": buy_ratio,
            "pool_age_hours": pool_age_h,
            "age_label": _format_age_label(pool_age_h),
            "matched_kw": matched_kw,
            "source": source,
            "dex_url": dex_url,
        }
    except Exception:
        return None


def scan_x_triggered_gems(x_hot_tokens: list) -> list:
    """
    V9.0 信号链反转：直接拿 X 热点引擎捕获的 CA / $TICKER 反向精准查询链上 DEX 池子
    """
    results = []
    if not x_hot_tokens:
        return results

    seen = set()
    # 1. 优先批量查询带有精确合约地址的 X 热点
    ca_items = [t for t in x_hot_tokens if t.get("contract")]
    ca_lookup = {str(t["contract"]).lower(): t for t in ca_items}
    addrs = [t["contract"] for t in ca_items[:20]]
    for idx in range(0, len(addrs), 10):
        chunk = ",".join(addrs[idx : idx + 10])
        try:
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/tokens/{chunk}", timeout=10)
            if resp.status_code == 200:
                for pair in (resp.json().get("pairs") or [])[:30]:
                    parsed = _parse_dexscreener_pair(pair, source="X_Signal_Direct")
                    if not parsed:
                        continue
                    x_meta = ca_lookup.get(parsed["contract"].lower(), {})
                    parsed["x_mindshare_score"] = float(x_meta.get("mindshare_score") or 35.0)
                    parsed["x_authors_count"] = int(x_meta.get("unique_authors") or 1)
                    parsed["x_signal_summary"] = str(x_meta.get("summary") or x_meta.get("velocity_tag") or "X直连CA信号")
                    k = project_unique_key(parsed)
                    if k not in seen or parsed["liq_usd"] > next((r["liq_usd"] for r in results if project_unique_key(r) == k), 0):
                        seen.add(k)
                        results.append(parsed)
        except Exception as e:
            log.debug("X CA 反查 DexScreener 异常: %s", e)

    # 2. 对仅有 $TICKER 的高心智 X 热点按 Symbol 反查最高流动性主池
    sym_items = [t for t in x_hot_tokens if not t.get("contract") and t.get("symbol")][:8]
    for t in sym_items:
        sym = str(t["symbol"]).upper()
        try:
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/search?q={requests.utils.quote(sym)}", timeout=8)
            if resp.status_code != 200:
                continue
            exact_pairs = [
                p for p in (resp.json().get("pairs") or [])
                if str((p.get("baseToken") or {}).get("symbol") or "").upper() == sym
            ]
            exact_pairs.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), reverse=True)
            for pair in exact_pairs[:2]:
                parsed = _parse_dexscreener_pair(pair, matched_kw=sym, source="X_Signal_Ticker")
                if not parsed:
                    continue
                parsed["x_mindshare_score"] = float(t.get("mindshare_score") or 35.0)
                parsed["x_authors_count"] = int(t.get("unique_authors") or 1)
                parsed["x_signal_summary"] = str(t.get("summary") or t.get("velocity_tag") or "X热议Ticker")
                k = project_unique_key(parsed)
                if k not in seen:
                    seen.add(k)
                    results.append(parsed)
        except Exception:
            continue

    return results


def scan_value_projects(value_leads: list) -> list:
    """
    V9.0 真价值项目深挖轨：从 DeFiLlama TVL/协议营收飙升线索反查链上流动性主池，并附加真实 TVL/收入指标
    """
    results = []
    if not value_leads:
        return results

    seen = set()
    for ld in value_leads[:12]:
        sym = str(ld.get("symbol") or "").upper().strip()
        if not sym or sym.lower() in MEGA_CAP_BLACKLIST:
            continue
        try:
            resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/search?q={requests.utils.quote(sym)}", timeout=8)
            if resp.status_code != 200:
                continue
            matches = [
                p for p in (resp.json().get("pairs") or [])
                if str((p.get("baseToken") or {}).get("symbol") or "").upper() == sym
                and float((p.get("liquidity") or {}).get("usd") or 0) >= 50_000.0
            ]
            matches.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), reverse=True)
            if matches:
                parsed = _parse_dexscreener_pair(matches[0], matched_kw=ld.get("category", "DeFi"), source="DeFiLlama_Value")
                if parsed:
                    parsed["tvl_usd"] = float(ld.get("tvl_usd") or 0.0)
                    parsed["tvl_change_7d"] = float(ld.get("tvl_change_7d") or 0.0)
                    parsed["protocol_fees_24h"] = float(ld.get("protocol_fees_24h") or 0.0)
                    k = project_unique_key(parsed)
                    if k not in seen:
                        seen.add(k)
                        results.append(parsed)
        except Exception:
            continue
    return results


def scan_dexscreener_early_gems(keywords: list) -> list:
    results = []
    seen_pairs = set()

    try:
        boost_resp = _SESSION.get("https://api.dexscreener.com/token-boosts/top/v1", timeout=10)
        if boost_resp.status_code == 200:
            boosts = boost_resp.json()
            if isinstance(boosts, list):
                addrs = [b.get("tokenAddress") for b in boosts[:20] if b.get("tokenAddress")]
                for idx in range(0, len(addrs), 10):
                    chunk = ",".join(addrs[idx : idx + 10])
                    p_resp = _SESSION.get(f"https://api.dexscreener.com/latest/dex/tokens/{chunk}", timeout=10)
                    if p_resp.status_code == 200:
                        for pair in (p_resp.json().get("pairs") or [])[:25]:
                            parsed = _parse_dexscreener_pair(pair)
                            if parsed:
                                k = project_unique_key(parsed)
                                if k not in seen_pairs:
                                    seen_pairs.add(k)
                                    results.append(parsed)
    except Exception as e:
        log.warning("DexScreener Boosts 扫描异常: %s", e)

    clean_kws = [str(k).lstrip("#").strip() for k in keywords[:5] if k]
    search_terms = clean_kws + ["ai agent", "defai", "rwa", "depin"]

    def _search_kw(kw):
        found = []
        try:
            url = f"https://api.dexscreener.com/latest/dex/search?q={requests.utils.quote(str(kw))}"
            resp = _SESSION.get(url, timeout=10)
            if resp.status_code == 200:
                for pair in (resp.json().get("pairs") or [])[:15]:
                    parsed = _parse_dexscreener_pair(pair, matched_kw=str(kw))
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


def _kw_match(text: str, kw: str) -> bool:
    kw_l = kw.strip().lstrip("#").lower()
    if not kw_l:
        return False
    if len(kw_l) <= 4 and kw_l.isascii():
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(kw_l)}(?![a-z0-9])", text))
    return kw_l in text


def classify_project_and_track(item: dict, approved_tracks: list, hot_keywords: list) -> tuple:
    """
    V9.0 真基本面分类器：
    只有具备真实 TVL/协议营收/GitHub开发/VC融资背书，或达到中高市值且流动性厚实的成熟叙事协议，才归类为叙事价值；
    杜绝普通土狗仅靠名字包含关键词被错判为价值币。
    """
    text = f"{item.get('name', '')} {item.get('symbol', '')} {item.get('matched_kw', '')}".lower()
    mc_usd = float(item.get("mc_usd", 0.0) or 0.0)
    liq_usd = float(item.get("liq_usd", 0.0) or 0.0)
    pool_age_h = float(item.get("pool_age_hours", 48.0) or 48.0)
    tvl_usd = float(item.get("tvl_usd", 0.0) or 0.0)
    fees_24h = float(item.get("protocol_fees_24h", 0.0) or 0.0)
    commits_4w = int(item.get("commits_4w", 0) or 0)
    vc_hits = item.get("vc_hits") or []

    has_hard_fundamentals = bool(tvl_usd >= 1_000_000.0 or fees_24h >= 1_000.0 or commits_4w >= 5 or len(vc_hits) > 0)
    if has_hard_fundamentals and liq_usd >= 50_000.0:
        cat = str(item.get("matched_kw") or "价值协议")[:20]
        return "🏛️ 叙事价值", cat

    narrative_rules = [
        ("AI Agent", ["ai agent", "autonomous", "neural", "eliza", "swarm", "agi", "llm", "defai"]),
        ("DePIN / 算力", ["depin", "gpu", "compute", "wireless", "iot", "node"]),
        ("RWA / PayFi", ["rwa", "real world", "treasury", "payfi", "credit", "bond"]),
        ("DeSci", ["desci", "longevity", "science", "molecule", "bio", "quantum"]),
        ("BTCFi / 模块化L2", ["btcfi", "rollup", "modular", "layer2", "restaking", "omni", "bridge"]),
        ("DeFi 协议", ["swap", "dex", "perp", "lend", "stake", "liquidity", "vault", "protocol"]),
    ]

    for track_name, kw_list in narrative_rules:
        if any(_kw_match(text, k) for k in kw_list):
            if mc_usd >= 8_000_000 and liq_usd >= 300_000 and pool_age_h >= 72.0:
                return "🏛️ 叙事价值", track_name
            return "🌪️ 高波Meme", f"{track_name}概念"

    for t in approved_tracks:
        if _kw_match(text, t) and mc_usd >= 8_000_000 and liq_usd >= 300_000 and pool_age_h >= 72.0:
            return "🏛️ 叙事价值", t

    for hk in hot_keywords:
        if _kw_match(text, hk):
            return "🌪️ 高波Meme", f"{str(hk).lstrip('#').upper()}热点"

    chain_label = str(item.get("chain", "Solana")).capitalize()
    return "🌪️ 高波Meme", f"{chain_label} 早期新盘"


def assess_entry_position(item: dict, guardrails: dict, is_meme: bool, exempt_deadcat: bool = False) -> tuple:
    """
    V9.0 趋势收敛、反死猫跳与二波 Playbook 豁免买点识别器
    """
    chg_1h = item.get("chg_1h", 0.0)
    chg_6h = item.get("chg_6h", 0.0)
    chg_24h = item.get("chg_24h", 0.0)
    buy_ratio = item.get("buy_ratio", 50.0)
    mc_usd = item.get("mc_usd", 0.0)
    liq_usd = item.get("liq_usd", 0.0)
    vol_24h = item.get("vol_24h", 0.0)
    vol_1h = item.get("vol_1h", 0.0)
    tx_count = int(item.get("buys_24h", 0)) + int(item.get("sells_24h", 0))
    pool_age_h = item.get("pool_age_hours", 72.0)

    max_24h_pump = float(guardrails.get("max_24h_pump_limit", 120.0))
    sweet_24h_max = float(guardrails.get("sweet_spot_24h_max", 48.0))
    min_buy_ratio = float(guardrails.get("min_buy_ratio_pct", 53.0))

    # 价值币允许略温和的买盘占比（机构慢吸筹），避免被 Meme 护栏一刀切
    if not is_meme:
        min_buy_ratio = min(min_buy_ratio, 51.0)

    # 0. 防刷单与停滞检查
    if tx_count >= 200 and vol_24h > 0 and (vol_24h / tx_count) < 15.0:
        return False, "", 0.0, f"疑似微额刷单(均笔${vol_24h / tx_count:.1f} < $15)"
    if pool_age_h > 2.0 and vol_1h <= 0 and vol_24h > 0:
        return False, "", 0.0, "近1h无有效成交量(流动性停滞)"

    # 1. 买盘占比不足
    if buy_ratio < min_buy_ratio:
        return False, "", 0.0, f"买盘占比偏弱({buy_ratio:.1f}% < {min_buy_ratio}%)"

    # 2. 二波洗盘豁免通道
    if exempt_deadcat and pool_age_h > 24.0 and liq_usd >= 30000.0 and buy_ratio >= 55.0 and chg_1h > 1.0:
        if -25.0 <= chg_6h < -8.0:
            return True, "🚀 二波洗盘豁免突破", 85.0, ""

    # 3. 铁律拦截：6h 深度暴跌（死猫跳诱多陷阱）
    if chg_6h < -15.0:
        return False, "", 0.0, f"6h暴跌崩盘走势({chg_6h:+.1f}%)，拒绝接飞刀/死猫跳"
    if chg_6h < -8.0 and chg_1h > 15.0:
        return False, "", 0.0, f"下跌中继急拉诱多(6h{chg_6h:+.1f}%, 1h{chg_1h:+.1f}%)"

    # 4. 高位派发结构
    if chg_24h > 30.0 and chg_1h < -4.0:
        return False, "", 0.0, f"高位放量派发迹象(24h+{chg_24h:.1f}%, 1h{chg_1h:.1f}%)"

    # 5. 弹性动量评估
    if chg_24h > max_24h_pump and (chg_1h < 0.0 or buy_ratio < 56.0):
        return False, "", 0.0, f"涨幅过热且买盘衰减(24h+{chg_24h:.1f}%, 1h{chg_1h:+.1f}%, 买盘{buy_ratio:.1f}%)"
    if chg_24h > (max_24h_pump * 2.0) and mc_usd > 2000000:
        return False, "", 0.0, f"24h极端暴涨(+{chg_24h:.1f}%)且市值偏大，防流动性退出"

    # 6. 1h 垂直插针过猛
    if chg_1h > 35.0 or (chg_1h > 22.0 and (liq_usd < 100000 or chg_6h < 0)):
        return False, "", 0.0, f"1h脉冲过猛({chg_1h:+.1f}%)，防冲高回落"

    # 7. 持续阴跌无承接
    if chg_24h < -22.0 or (chg_6h < -10.0 and chg_1h < 0):
        return False, "", 0.0, f"趋势走弱阴跌(24h {chg_24h:.1f}%)"

    # ========== 黄金买点分类与结构化打分 ==========
    if -5.0 <= chg_24h <= 18.0 and -4.0 <= chg_6h <= 10.0 and 0.0 <= chg_1h <= 10.0 and liq_usd >= 60000:
        return True, "💎 低波蓄势待发", 94.0, ""

    if pool_age_h <= 48.0 and -5.0 <= chg_24h <= sweet_24h_max and 0.8 <= chg_1h <= 18.0 and chg_6h >= -6.0 and buy_ratio >= 55.0:
        return True, "🟢 极早期点火窗口", 92.0, ""

    if -2.0 <= chg_24h <= 30.0 and -5.0 <= chg_6h <= 15.0 and 1.2 <= chg_1h <= 18.0 and buy_ratio >= 54.5:
        return True, "🟢 底部放量首阳", 90.0, ""

    if -12.0 <= chg_24h <= 35.0 and -12.0 <= chg_6h <= 2.0 and 0.5 <= chg_1h <= 12.0 and buy_ratio >= 55.0:
        return True, "💎 缩量回调企稳", 86.0, ""

    if 0.0 <= chg_24h <= sweet_24h_max and 0.5 <= chg_1h <= 20.0 and chg_6h >= -5.0:
        return True, "🚀 右侧温和突破", 84.0, ""

    if chg_24h > sweet_24h_max and chg_1h >= 0.5 and chg_6h >= 0.0 and buy_ratio >= 56.0:
        return True, "⚡ 强势接力加速", 77.0, ""

    if chg_1h >= 0.0:
        return True, "🟢 早期右侧跟进", 74.0, ""

    return False, "", 0.0, "未出现明确早期启动或企稳信号"


def check_token_security(chain: str, contract: str, mc_usd: float = 0.0, p_data: dict = None) -> tuple:
    """
    V9.0 严格合约与筹码安全审计（微盘 Fail-Closed 防貔貅与高集中度老鼠仓）
    """
    if not contract:
        return False, "缺少合约地址"

    chain_lower = chain.lower().strip()
    is_micro = 0 < mc_usd < 1_000_000.0

    if chain_lower == "solana":
        try:
            resp = _SESSION.get(
                f"https://api.rugcheck.xyz/v1/tokens/{contract}/report/summary",
                timeout=6,
            )
            if resp.status_code == 200:
                data = resp.json() or {}
                top_holders = data.get("topHolders") or []
                if top_holders and isinstance(p_data, dict):
                    top10_pct = sum(float(h.get("pct") or 0.0) for h in top_holders[:10])
                    p_data["holder_top10_pct"] = round(top10_pct, 1)
                    if top10_pct > 60.0 and is_micro:
                        return False, f"Solana筹码过度集中(Top10={top10_pct:.1f}%)"
                for r in (data.get("risks") or []):
                    level = str(r.get("level", "")).lower()
                    name = str(r.get("name", ""))
                    if level in ("danger", "critical") or "honeypot" in name.lower():
                        return False, f"RugCheck高危: {name}"
                return True, "RugCheck安全通过"
        except Exception:
            if is_micro:
                return False, "微盘RugCheck审计超时拦截"
            return True, "RugCheck超时(中大盘放行)"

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
                    return False, "GoPlus判定为貔貅盘(无法卖出)"
                if info.get("cannot_sell_all") == "1":
                    return False, "GoPlus检测到限制全部卖出"
                if info.get("hidden_owner") == "1" and is_micro:
                    return False, "GoPlus检测到隐藏Owner权限"
                sell_tax = float(info.get("sell_tax") or 0)
                buy_tax = float(info.get("buy_tax") or 0)
                if sell_tax > 0.08 or buy_tax > 0.08:
                    return False, f"买卖税率过高(买{buy_tax*100:.0f}%/卖{sell_tax*100:.0f}%)"
                holders = info.get("holders") or []
                if holders and isinstance(p_data, dict):
                    top10_pct = sum(float(h.get("percent") or 0.0) * 100.0 for h in holders[:10])
                    p_data["holder_top10_pct"] = round(top10_pct, 1)
                    if top10_pct > 65.0 and is_micro:
                        return False, f"EVM筹码过度集中(Top10={top10_pct:.1f}%)"
                return True, "GoPlus安全通过"
        except Exception:
            if is_micro:
                return False, "微盘GoPlus审计超时拦截"
            return True, "GoPlus超时(中大盘放行)"

    if chain_lower in config.ALLOWED_CHAINS:
        return True, "主流链基础通过"
    return False, f"非白名单链拦截({chain_lower})"


def _fetch_github_commits_30d(repo_url: str) -> int:
    """若 CoinGecko 提供 GitHub 仓库链接，补充查询近 30 天真实提交数"""
    m = re.search(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", str(repo_url or ""))
    if not m:
        return 0
    repo = m.group(1).rstrip("/")
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).isoformat()
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Crypto-Alpha-Hunter"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    try:
        r = _SESSION.get(
            f"https://api.github.com/repos/{repo}/commits",
            params={"since": since, "per_page": 30},
            headers=headers,
            timeout=5,
        )
        if r.status_code == 200 and isinstance(r.json(), list):
            return len(r.json())
    except Exception:
        pass
    return 0


def enrich_value_fundamentals(p_data: dict, vc_entities: list, value_leads: list = None) -> dict:
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    if COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = COINGECKO_API_KEY

    name_lower = p_data.get("name", "").lower()
    sym_lower = p_data.get("symbol", "").lower()
    sym_upper = sym_lower.upper()
    vc_hits = [vc for vc in vc_entities if vc and (vc in name_lower or (len(name_lower) >= 3 and name_lower in vc))]
    p_data["vc_hits"] = vc_hits[:3]

    # 匹配 DeFiLlama TVL/协议收入线索
    for ld in value_leads or []:
        if str(ld.get("symbol") or "").upper() == sym_upper:
            p_data["tvl_usd"] = max(float(p_data.get("tvl_usd") or 0.0), float(ld.get("tvl_usd") or 0.0))
            p_data["tvl_change_7d"] = float(ld.get("tvl_change_7d") or p_data.get("tvl_change_7d") or 0.0)
            p_data["protocol_fees_24h"] = max(
                float(p_data.get("protocol_fees_24h") or 0.0),
                float(ld.get("protocol_fees_24h") or 0.0),
            )
            break

    if p_data.get("mc_usd", 0) >= 500_000:
        try:
            s_resp = _SESSION.get(
                "https://api.coingecko.com/api/v3/search",
                params={"query": p_data.get("symbol")},
                headers=headers,
                timeout=6,
            )
            if s_resp.status_code == 200:
                coins = s_resp.json().get("coins") or []
                match = next((c for c in coins if str(c.get("symbol", "")).lower() == sym_lower), None)
                if match and match.get("id"):
                    cid = match["id"]
                    p_data["coingecko_id"] = cid
                    c_resp = _SESSION.get(
                        f"https://api.coingecko.com/api/v3/coins/{cid}",
                        params={"localization": "false", "tickers": "false", "community_data": "false"},
                        headers=headers,
                        timeout=6,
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
    return p_data


def cross_validate_signal(
    p_data: dict,
    approved_tracks: list,
    hot_keywords: list,
    trending_symbols: list,
    sec_ok: bool,
    news_ctx: str,
) -> tuple:
    signals = []
    score = 40.0

    # 1. X 心智共振（V9 核心高权信号）
    x_ms = float(p_data.get("x_mindshare_score") or 0.0)
    x_authors = int(p_data.get("x_authors_count") or 0)
    if x_ms >= 35.0 or x_authors >= 2:
        signals.append(f"X心智共振({x_authors}账号/{x_ms:.0f}分)")
        score += 18.0 if x_authors >= 2 else 12.0

    # 2. 链上真实买盘
    if p_data.get("buy_ratio", 50.0) >= 54.0 and p_data.get("vol_24h", 0) >= 35000:
        signals.append("链上真实放量买盘")
        score += 14.0

    # 3. 多平台热点共振
    sym = p_data.get("symbol", "").upper()
    if sym in trending_symbols or str(p_data.get("source") or "").startswith("X_Signal"):
        signals.append("多平台热点共振")
        score += 10.0

    # 4. 真基本面 / TVL / 协议收入 / VC 资金面
    if (
        float(p_data.get("tvl_usd") or 0) >= 1_000_000.0
        or float(p_data.get("protocol_fees_24h") or 0) >= 1_000.0
        or p_data.get("vc_hits")
        or int(p_data.get("commits_4w") or 0) >= 5
    ):
        signals.append("真实基本面/现金流验证")
        score += 14.0
    else:
        text = f"{p_data.get('name', '')} {sym} {p_data.get('track', '')}".lower()
        if any(t.lower() in text for t in approved_tracks) or any(str(k).lstrip("#").lower() in text for k in hot_keywords):
            signals.append("赛道叙事对齐")
            score += 8.0

    # 5. 安全审计通过
    if sec_ok and "通过" in str(p_data.get("security_status", "")):
        signals.append("合约安全审计通过")
        score += 10.0

    if news_ctx and "|" in news_ctx:
        signals.append("外部媒体催化")
        score += 6.0

    score = round(min(100.0, score), 1)
    if len(signals) >= 3:
        conf = f"高置信度({len(signals)}维交叉)"
    elif len(signals) == 2:
        conf = "中置信度(2维交叉)"
    else:
        conf = "单源观察"

    return score, signals, conf


def calculate_quant_score(
    item: dict,
    timing_score: float,
    weights: dict,
    is_meme: bool,
    approved_tracks: list,
    hot_keywords: list,
    memory_adj: float = 0.0,
) -> float:
    """
    V9.0 五维 + X心智加速度评分（区分 Meme 赔率区间与价值协议估值区间）
    """
    w_timing = float(weights.get("early_timing", 0.28))
    w_buy = float(weights.get("buy_pressure", 0.24))
    w_mc = float(weights.get("mc_odds", 0.18))
    w_track = float(weights.get("track_heat", 0.18))
    w_fund = float(weights.get("fundamentals", 0.12))

    pool_age_h = item.get("pool_age_hours", 72.0)
    chg_1h = float(item.get("chg_1h", 0.0))
    chg_6h = float(item.get("chg_6h", 0.0))
    liq_usd = max(item.get("liq_usd", 1.0), 1.0)

    if pool_age_h <= 24.0:
        age_bonus = 4.0
    elif pool_age_h <= 72.0:
        age_bonus = 3.0
    elif liq_usd >= 80_000 and chg_6h >= -5.0:
        age_bonus = 2.5
    else:
        age_bonus = 0.0

    stability_adj = 0.0
    if -4.0 <= chg_6h <= 12.0 and 0.0 <= chg_1h <= 10.0:
        stability_adj += 5.0
    if abs(chg_6h) > 18.0 or chg_1h > 20.0:
        stability_adj -= 10.0
    s_timing = min(100.0, max(0.0, timing_score + age_bonus + stability_adj))

    buy_ratio = item.get("buy_ratio", 50.0)
    mc_usd = max(item.get("mc_usd", 1.0), 1.0)
    vol_24h = item.get("vol_24h", 0.0)
    vol_mc_ratio = min(vol_24h / mc_usd, 3.0)
    s_buy = min(100.0, 50.0 + (buy_ratio - 50.0) * 3.0 + min(vol_mc_ratio * 10.0, 18.0))
    if (vol_24h / liq_usd) > 20.0 and liq_usd < 100000.0:
        s_buy = max(40.0, s_buy - 16.0)

    mc_wan = item.get("mc_usd", 0.0) / 10000.0
    if is_meme:
        if 10.0 <= mc_wan <= 150.0:
            s_mc = 94.0
        elif (5.0 <= mc_wan < 10.0) or (150.0 < mc_wan <= 350.0):
            s_mc = 86.0
        elif 350.0 < mc_wan <= 500.0:
            s_mc = 78.0
        else:
            s_mc = 64.0
    else:
        # 价值项目甜蜜点：$100万 ~ $2500万 价值洼地
        if 100.0 <= mc_wan <= 1500.0:
            s_mc = 92.0
        elif 1500.0 < mc_wan <= 3500.0:
            s_mc = 84.0
        else:
            s_mc = 74.0

    # 赛道 + X 心智热度
    text = f"{item.get('name', '')} {item.get('symbol', '')} {item.get('track', '')}".lower()
    x_ms = float(item.get("x_mindshare_score") or 0.0)
    s_track = 62.0 + min(26.0, x_ms * 0.35)
    if any(t.lower() in text for t in approved_tracks):
        s_track += 12.0
    if any(str(k).lstrip("#").lower() in text for k in hot_keywords):
        s_track += 8.0
    s_track = min(100.0, s_track)

    # 基本面与真实流动性
    liq_mc_ratio = liq_usd / mc_usd
    tx_count = item.get("buys_24h", 0) + item.get("sells_24h", 0)
    s_fund = 52.0
    if 0.08 <= liq_mc_ratio <= 0.65:
        s_fund += 16.0
    if liq_usd >= 300000.0:
        s_fund += 18.0
    elif liq_usd >= 100000.0:
        s_fund += 12.0
    elif liq_usd < 30000.0:
        s_fund -= 10.0
    if tx_count >= 300:
        s_fund += 8.0
    if float(item.get("tvl_usd") or 0) >= 2_000_000 or float(item.get("protocol_fees_24h") or 0) >= 5_000:
        s_fund += 14.0
    if int(item.get("commits_4w") or 0) >= 5:
        s_fund += 8.0
    s_fund = min(100.0, max(0.0, s_fund))

    total = (
        s_timing * w_timing
        + s_buy * w_buy
        + s_mc * w_mc
        + s_track * w_track
        + s_fund * w_fund
        + memory_adj
    )
    return round(min(max(total, 0.0), 100.0), 1)


def fetch_tavily_context(symbol: str, name: str, track: str) -> str:
    if not TAVILY_API_KEY:
        return f"所属赛道: {track}，链上早期买盘持续流入"
    try:
        resp = _SESSION.post(
            "https://api.tavily.com/search",
            json={
                "api_key": TAVILY_API_KEY,
                "query": f"{name} {symbol} crypto token {track}",
                "search_depth": "basic",
                "max_results": 2,
            },
            timeout=8,
        )
        if resp.status_code == 200:
            results = resp.json().get("results", []) or []
            snippets = [r.get("title", "") for r in results if r.get("title")]
            if snippets:
                return " | ".join(snippets)[:120]
    except Exception:
        pass
    return f"所属赛道: {track}，链上早期资金共振"


def send_feishu_card(projects: list, evo_state: dict):
    if not FEISHU_WEBHOOK_URL or not projects:
        return

    gen = evo_state.get("generation", 1)
    guard = evo_state.get("guardrails", {})
    lines = [
        f"🧬 **进化代数**: Gen #{gen} | **结算胜率/MFE命中**: {evo_state.get('win_rate_pct', 0)}% / {evo_state.get('mfe_win_rate_pct', 0)}% | **盈亏比**: {evo_state.get('payoff_ratio', 1.0)}\n---"
    ]
    for idx, p in enumerate(projects, 1):
        x_tag = f" | 𝕏热度:{p.get('x_mindshare_score', 0):.0f}" if float(p.get("x_mindshare_score") or 0) > 0 else ""
        lines.append(
            f"**{idx}. {p['name']} ({p['symbol']})** | `{p['project_type']}` | 评分: **{p['score']}**{x_tag} | `{p.get('cv_confidence', '')}`\n"
            f"• **买点阶段**: {p.get('entry_timing', '🟢 早期启动')} | **仓位建议**: {p.get('position_tier', '标准建仓')}\n"
            f"• **市值**: ${p['mc_wan']:.1f}万 | **24h量**: ${p['vol_wan']:.1f}万 | **流动性**: ${p['liq_wan']:.1f}万\n"
            f"• **动量**: 1h `{p['chg_1h']:+.1f}%` / 24h `{p['chg_24h']:+.1f}%` | **买盘占比**: `{p['buy_ratio']:.1f}%`\n"
            f"• **催化剂**: {p.get('catalyst', '')}\n"
            f"• **CIO简评**: {p.get('report', '')}\n"
            f"• [点击查看 DEX 实时K线与合约]({p.get('dex_url', '#')})\n"
        )

    payload = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"🎯 V9.0 X热点×价值深挖 Alpha 战报 ({len(projects)}个标的)",
                },
                "template": "turquoise",
            },
            "elements": [
                {"tag": "markdown", "content": "\n".join(lines)},
            ],
        },
    }
    try:
        _SESSION.post(FEISHU_WEBHOOK_URL, json=payload, timeout=10)
    except Exception as e:
        log.warning("飞书群卡片推送异常: %s", e)


def run_job2():
    log.info("[Job 2 V9.0] 启动 X热点直连 + 价值深挖双轨狙击引擎...")
    llm_engine.reset_circuit_breaker()
    db = FeishuDB()
    local_db = load_local_db()
    mem = memory_store.load_memory()
    evo_state = get_active_evolution_state(local_db)
    guardrails = evo_state.get("guardrails", DEFAULT_EVOLUTION_STATE["guardrails"])

    try:
        weights = db.get_strategy_weights(evo_state)
    except TypeError:
        weights = db.get_strategy_weights()
        if isinstance(evo_state.get("weights"), dict):
            weights = evo_state["weights"]

    approved_tracks = db.get_approved_tracks()
    if not approved_tracks:
        approved_tracks = [
            t.get("name", "")
            for t in local_db.get("tracks", [])
            if isinstance(t, dict) and t.get("name")
        ]

    hot_keywords = [
        k.get("keyword", "")
        for k in local_db.get("hot_keywords", [])
        if isinstance(k, dict) and k.get("keyword")
    ]
    trending_symbols = [str(s).upper() for s in (local_db.get("trending_symbols") or [])]
    vc_entities = [str(v).lower() for v in (local_db.get("vc_entities") or [])]
    value_leads = local_db.get("value_protocol_leads") or []

    # 1. 实时轻量采集 X 热点，并与 Job1 缓存合并
    x_live = x_signal_engine.collect_x_signals(hot_keywords, fast_mode=True)
    merged_x_hot = list(x_live.get("x_hot_tokens") or []) + list(local_db.get("x_hot_tokens") or [])
    if x_live.get("x_hot_tokens"):
        local_db["x_hot_tokens"] = x_live["x_hot_tokens"]
        local_db["x_adapter_status"] = x_live.get("adapter_status") or []
        local_db.setdefault("api_status", {})["x_radar"] = {
            "ok": True,
            "msg": f"活跃({', '.join(x_live.get('active_adapters') or ['降级待命'])}) | 捕获{len(x_live['x_hot_tokens'])}个X热点",
        }

    with ThreadPoolExecutor(max_workers=5) as pool:
        f_x = pool.submit(scan_x_triggered_gems, merged_x_hot)
        f_val = pool.submit(scan_value_projects, value_leads)
        f_new = pool.submit(scan_gecko_pools, "new_pools", 3)
        f_trend = pool.submit(scan_gecko_pools, "trending_pools", 2)
        f_dex = pool.submit(scan_dexscreener_early_gems, hot_keywords)

        x_direct = f_x.result()
        val_direct = f_val.result()
        gecko_new = f_new.result()
        gecko_trending = f_trend.result()
        dex_boosted = f_dex.result()

    raw_candidates = x_direct + val_direct + gecko_new + gecko_trending + dex_boosted
    log.info(
        "多源扫描完成: X直连 %d | 价值线索 %d | 新池 %d | 异动池 %d | Dex搜索 %d",
        len(x_direct), len(val_direct), len(gecko_new), len(gecko_trending), len(dex_boosted),
    )

    dedup_map = {}
    for item in raw_candidates:
        sym = item.get("symbol", "").upper().strip()
        contract = item.get("contract", "").strip()
        chain = str(item.get("chain") or "").lower()
        if not sym or len(sym) < 2 or not contract or chain not in config.ALLOWED_CHAINS:
            continue
        key = project_unique_key(item)
        if key not in dedup_map:
            dedup_map[key] = item
        else:
            prev = dedup_map[key]
            # 保留 X 热度与 TVL 元数据，优先流动性/成交量更大的主池
            merged_x_ms = max(float(prev.get("x_mindshare_score") or 0), float(item.get("x_mindshare_score") or 0))
            merged_x_au = max(int(prev.get("x_authors_count") or 0), int(item.get("x_authors_count") or 0))
            merged_x_sum = prev.get("x_signal_summary") or item.get("x_signal_summary") or ""
            merged_tvl = max(float(prev.get("tvl_usd") or 0), float(item.get("tvl_usd") or 0))
            merged_fees = max(float(prev.get("protocol_fees_24h") or 0), float(item.get("protocol_fees_24h") or 0))
            winner = item if item.get("vol_24h", 0) > prev.get("vol_24h", 0) else prev
            winner["x_mindshare_score"] = merged_x_ms
            winner["x_authors_count"] = merged_x_au
            winner["x_signal_summary"] = merged_x_sum
            winner["tvl_usd"] = merged_tvl
            winner["protocol_fees_24h"] = merged_fees
            dedup_map[key] = winner

    min_mc_usd = float(guardrails.get("min_mc_wan", 8.0)) * 10000.0
    max_meme_mc_usd = float(guardrails.get("max_meme_mc_wan", 500.0)) * 10000.0
    max_narr_mc_usd = float(guardrails.get("max_narrative_mc_wan", 5000.0)) * 10000.0
    min_score_threshold = float(guardrails.get("min_score_threshold", 68.0))

    existing_projects = [normalize_project(p) for p in (local_db.get("projects") or [])]
    existing_keys = {project_unique_key(p) for p in existing_projects[:30]}

    qualified = []
    exploration_pool = []
    rejected_snapshots = []
    reject_stats = {"blacklist": 0, "mc_liq": 0, "entry_timing": 0}

    for item in dedup_map.values():
        sym_lower = item["symbol"].lower()
        clean_sym = re.sub(r"[^a-z0-9]", "", sym_lower)
        if sym_lower in MEGA_CAP_BLACKLIST or clean_sym in MEGA_CAP_BLACKLIST:
            reject_stats["blacklist"] += 1
            continue
        if project_unique_key(item) in existing_keys:
            continue

        # 补充匹配 X 热点池（即使是从 Gecko/Dex 扫到的标的，只要 X 也在热议就打标加权）
        if float(item.get("x_mindshare_score") or 0) <= 0:
            x_hit = x_signal_engine.match_token_x_signal(item["symbol"], item["contract"], merged_x_hot)
            if x_hit:
                item["x_mindshare_score"] = float(x_hit.get("mindshare_score") or 0.0)
                item["x_authors_count"] = int(x_hit.get("unique_authors") or 0)
                item["x_signal_summary"] = str(x_hit.get("summary") or x_hit.get("velocity_tag") or "")

        p_type, track = classify_project_and_track(item, approved_tracks, hot_keywords)
        is_meme = "Meme" in p_type
        mc_usd = item.get("mc_usd", 0.0)
        liq_usd = item.get("liq_usd", 0.0)
        vol_24h = item.get("vol_24h", 0.0)

        item["project_type"] = p_type
        item["track"] = track
        item["mc_wan"] = round(mc_usd / 10000.0, 2)
        item["liq_wan"] = round(liq_usd / 10000.0, 2)
        item["vol_wan"] = round(vol_24h / 10000.0, 2)

        min_liq = 12000.0 if mc_usd < 200000.0 else (20000.0 if is_meme else 50000.0)
        max_mc = max_meme_mc_usd if is_meme else max_narr_mc_usd
        if mc_usd < min_mc_usd or mc_usd > max_mc or liq_usd < min_liq or vol_24h < 15000.0:
            reject_stats["mc_liq"] += 1
            if mc_usd >= 10000.0 and liq_usd >= 5000.0:
                rejected_snapshots.append({
                    **item,
                    "reject_stage": "mc_liq",
                    "reject_reason": f"市值(${item['mc_wan']}万)或流动性(${item['liq_wan']}万)超出当前闸门",
                })
            continue

        mem_ctx = memory_store.retrieve_relevant_context(mem, item)
        entry_ok, entry_timing, timing_score, reject_msg = assess_entry_position(
            item, guardrails, is_meme, exempt_deadcat=mem_ctx.get("exempt_deadcat", False)
        )
        if not entry_ok:
            # 防参数锁死探索槽位：高 X 心智共振标的若仅因严苛买盘阈值落选，允许进入探索候选池
            if (
                float(item.get("x_mindshare_score") or 0) >= 45.0
                and item.get("buy_ratio", 0) >= 51.0
                and item.get("chg_6h", 0) >= -10.0
                and item.get("chg_1h", 0) >= 0.0
            ):
                item["entry_timing"] = "🧪 X热度探索通道"
                item["timing_score"] = 76.0
                item["turnover_24h"] = round((vol_24h / max(mc_usd, 1.0)) * 100.0, 1)
                item["memory_summary"] = mem_ctx.get("summary_text", "")
                item["memory_score_adj"] = mem_ctx.get("score_adjustment", 0.0)
                item["matched_playbook_ids"] = mem_ctx.get("matched_playbook_ids", [])
                item["is_exploration"] = True
                item["quant_score"] = calculate_quant_score(
                    item, 76.0, weights, is_meme, approved_tracks, hot_keywords, memory_adj=item["memory_score_adj"]
                )
                exploration_pool.append(item)
            else:
                reject_stats["entry_timing"] += 1
                rejected_snapshots.append({
                    **item,
                    "reject_stage": "entry_timing",
                    "reject_reason": reject_msg,
                })
            continue

        item["entry_timing"] = entry_timing
        item["timing_score"] = timing_score
        item["turnover_24h"] = round((vol_24h / max(mc_usd, 1.0)) * 100.0, 1)
        item["memory_summary"] = mem_ctx.get("summary_text", "")
        item["memory_score_adj"] = mem_ctx.get("score_adjustment", 0.0)
        item["matched_playbook_ids"] = mem_ctx.get("matched_playbook_ids", [])
        item["is_exploration"] = False

        q_score = calculate_quant_score(
            item, timing_score, weights, is_meme, approved_tracks, hot_keywords,
            memory_adj=item["memory_score_adj"],
        )
        item["quant_score"] = q_score
        qualified.append(item)

    qualified.sort(key=lambda x: x["quant_score"], reverse=True)
    exploration_pool.sort(key=lambda x: (x.get("x_mindshare_score", 0), x["quant_score"]), reverse=True)

    shortlist = qualified[:9] + exploration_pool[: config.EXPLORATION_SLOT_COUNT]
    for dropped in qualified[9:40]:
        rejected_snapshots.append({
            **dropped,
            "reject_stage": "shortlist_cutoff",
            "reject_reason": f"量化初筛分 {dropped['quant_score']} 未进入前9",
        })

    final_picks = []
    tz_bj = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(tz_bj).strftime("%Y-%m-%d %H:%M")

    def _enrich_and_eval(p_data):
        sec_ok, sec_msg = check_token_security(p_data["chain"], p_data["contract"], p_data.get("mc_usd", 0.0), p_data)
        if not sec_ok:
            return p_data, False, sec_msg, None
        news_ctx = fetch_tavily_context(p_data["symbol"], p_data["name"], p_data["track"])
        enrich_value_fundamentals(p_data, vc_entities, value_leads)
        # 基本面补全后再校准一次分类（确保真价值协议不被埋没）
        p_type_re, track_re = classify_project_and_track(p_data, approved_tracks, hot_keywords)
        p_data["project_type"] = p_type_re
        p_data["track"] = track_re
        p_data["security_status"] = sec_msg
        p_data["news_context"] = news_ctx
        cv_score, cv_signals, cv_conf = cross_validate_signal(
            p_data, approved_tracks, hot_keywords, trending_symbols, sec_ok, news_ctx
        )
        p_data["cv_score"] = cv_score
        p_data["cv_signals"] = cv_signals
        p_data["cv_confidence"] = cv_conf
        eval_res = llm_engine.multi_agent_evaluate(p_data, evo_state)
        return p_data, True, sec_msg, eval_res

    with ThreadPoolExecutor(max_workers=4) as pool:
        evaluated_list = list(pool.map(_enrich_and_eval, shortlist))

    for p_data, sec_ok, sec_msg, eval_res in evaluated_list:
        if not sec_ok:
            log.info("❌ [合约审计拦截] %s: %s", p_data["symbol"], sec_msg)
            rejected_snapshots.append({
                **p_data,
                "reject_stage": "security",
                "reject_reason": sec_msg,
            })
            continue

        if not isinstance(eval_res, (tuple, list)) or len(eval_res) < 6:
            continue
        ai_score, report, verified_type, verified_track, catalyst, ai_timing = eval_res[:6]
        final_score = round(p_data["quant_score"] * 0.35 + p_data["cv_score"] * 0.15 + float(ai_score) * 0.50, 1)

        eff_threshold = min_score_threshold - (2.0 if p_data.get("is_exploration") else 0.0)
        if float(ai_score) < 62.0 or final_score < eff_threshold:
            log.info("❌ [CIO 否决] %s (总分:%s): %s...", p_data["symbol"], final_score, report[:45])
            rejected_snapshots.append({
                **p_data,
                "reject_stage": "cio_veto",
                "reject_reason": f"AI分 {ai_score} / 综合分 {final_score} 低于门槛({eff_threshold})",
            })
            continue

        p_data["score"] = final_score
        p_data["report"] = report
        p_data["project_type"] = verified_type
        p_data["track"] = verified_track
        p_data["catalyst"] = catalyst
        p_data["entry_timing"] = ai_timing or p_data["entry_timing"]
        p_data["found_at"] = now_str
        p_data["recommended_price"] = p_data["price"]
        p_data["live_price"] = p_data["price"]
        p_data["peak_price"] = p_data["price"]
        p_data["peak_roi_pct"] = 0.0
        p_data["live_roi_pct"] = 0.0
        p_data["max_drawdown_pct"] = 0.0
        p_data["roi_history"] = [0.0]
        p_data["trend_status"] = "新入选"
        p_data["status"] = "open"
        p_data["playbook_attributed"] = False

        canonical = normalize_project(p_data)
        final_picks.append(canonical)
        db.save_alpha_project(canonical)
        log.info(
            "✅ [入选 Alpha] %s (%s) | %s | X热度:%.0f | 市值:$%s万 | 综合分:%s",
            canonical["name"], canonical["symbol"], canonical["entry_timing"],
            canonical["x_mindshare_score"], canonical["mc_wan"], final_score,
        )

    memory_store.record_rejections(mem, rejected_snapshots)
    memory_store.save_memory(mem)

    merged_projects = final_picks + existing_projects
    dedup_projects = []
    seen_keys = set()
    for p in merged_projects:
        k = project_unique_key(p)
        if p.get("symbol") and k not in seen_keys:
            seen_keys.add(k)
            dedup_projects.append(p)

    local_db["updated_at"] = now_str
    local_db["projects"] = dedup_projects[:80]
    local_db["evolution_state"] = evo_state
    llm_meta = llm_engine.get_last_llm_meta()
    if llm_meta.get("provider"):
        local_db.setdefault("api_status", {})["llm"] = {
            "ok": True,
            "msg": f"正常 ({llm_meta['provider']}/{llm_meta['model']})",
        }

    os.makedirs(os.path.dirname(LOCAL_DB_PATH), exist_ok=True)
    with open(LOCAL_DB_PATH, "w", encoding="utf-8") as f:
        json.dump(local_db, f, ensure_ascii=False, indent=2)

    build_dashboard(
        f"🎯 V9.0 X热点×价值深挖更新 ({len(final_picks)} 个新标的)" if final_picks else "",
        f"本轮入选: {', '.join(p['symbol'] for p in final_picks)}" if final_picks else "",
    )
    if final_picks:
        send_feishu_card(final_picks, evo_state)
    else:
        log.info("本轮未发现满足稳健高赔率标准的新标的（拒绝快照已留痕 %d 条）。", len(rejected_snapshots))


if __name__ == "__main__":
    run_job2()