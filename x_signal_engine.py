# x_signal_engine.py - V10.0 高信噪比社交与叙事信号引擎（优先 Tavily 实时检索，移除付费广告毒源）
from concurrent.futures import ThreadPoolExecutor
import re
import time
try:
    import feedparser
except ImportError:
    feedparser = None
import requests
import config
import llm_engine
from logger import get_logger

log = get_logger("x_signal_engine")
_SESSION = requests.Session()
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

NOISE_TICKERS = {
    "USD", "USDT", "USDC", "DAI", "BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE",
    "TRX", "TON", "AVAX", "LINK", "SUI", "ARB", "OP", "PEPE", "SHIB", "WIF", "BONK",
    "AI", "DEFI", "NFT", "DAO", "DEX", "CEX", "APY", "APR", "TVL", "FDV", "ATH", "ATL",
    "ETF", "SEC", "FED", "CPI", "GDP", "IPO", "CEO", "CTO", "KOL", "FOMO", "FUD", "GM",
    "WAGMI", "NFA", "DYOR", "CA", "LP", "MC", "MCAP", "VOL", "BUY", "SELL", "LONG", "SHORT",
}

TIER1_HANDLES = {
    "aixbt_agent", "defi0xjeff", "0xprismatic", "highcoinviction",
    "shawmakesmagic", "aeyakovenko", "vitalikbuterin", "s4mmyeth",
}
TIER2_HANDLES = {
    "lookonchain", "embercn", "ai_9684xtpa", "spotonchain", "cookiedotfun", "_kaitoai",
}

_RE_TICKER = re.compile(r"(?<![A-Za-z0-9_])\$([A-Za-z][A-Za-z0-9]{1,11})(?![A-Za-z0-9_])")
_RE_EVM_CA = re.compile(r"\b(0x[a-fA-F0-9]{40})\b")
_RE_SOL_CA = re.compile(r"\b([1-9A-HJ-NP-Za-km-z]{32,44})\b")


def _handle_weight(handle: str) -> float:
    h = (handle or "").lstrip("@").strip().lower()
    if h in TIER1_HANDLES:
        return 3.0
    if h in TIER2_HANDLES:
        return 2.2
    return 1.2


def extract_entities_from_text(text: str) -> dict:
    if not text:
        return {"tickers": [], "contracts": []}

    tickers = []
    for m in _RE_TICKER.findall(text):
        sym = m.upper().strip()
        if 2 <= len(sym) <= 12 and sym not in NOISE_TICKERS and sym not in tickers:
            tickers.append(sym)

    contracts = []
    for m in _RE_EVM_CA.findall(text):
        contracts.append({"contract": m, "chain_hint": "eth"})

    cleaned_no_urls = re.sub(r"https?://\S+", " ", text)
    for m in _RE_SOL_CA.findall(cleaned_no_urls):
        if m.startswith("0x"):
            continue
        has_upper = any(c.isupper() for c in m)
        has_lower = any(c.islower() for c in m)
        has_digit = any(c.isdigit() for c in m)
        if (has_upper and has_lower and has_digit) or m.lower().endswith("pump"):
            contracts.append({"contract": m, "chain_hint": "solana"})

    return {"tickers": tickers, "contracts": contracts}


def _fetch_twitterapi_io(handles: list, keywords: list) -> tuple:
    if not config.TWITTERAPI_IO_KEY:
        return [], {"name": "twitterapi.io", "ok": False, "skipped": True, "msg": "未配置 TWITTERAPI_IO_KEY"}

    posts = []
    headers = {"X-API-Key": config.TWITTERAPI_IO_KEY, "Accept": "application/json"}
    queries = []
    # V10 修复：不再截断 handles[:8]，拆为两组完整覆盖 Tier1 叙事 + Tier2 链上聪明钱
    for chunk in (handles[:7], handles[7:14]):
        if chunk:
            h_part = " OR ".join(f"from:{h.lstrip('@')}" for h in chunk)
            queries.append(f"({h_part}) ($ OR CA OR launch OR protocol OR whale)")
    if keywords:
        kw_part = " OR ".join(f'"{k.lstrip("#")}"' for k in keywords[:3])
        queries.append(f"({kw_part}) (dexscreener OR 0x OR $)")

    for q in queries[:3]:
        try:
            resp = _SESSION.get(
                "https://api.twitterapi.io/twitter/tweet/advanced_search",
                params={"query": q, "queryType": "Latest"},
                headers=headers,
                timeout=10,
            )
            if resp.status_code == 200:
                for tw in (resp.json().get("tweets") or [])[:25]:
                    author = ((tw.get("author") or {}).get("userName")) or "x_user"
                    posts.append({
                        "author": author,
                        "text": str(tw.get("text") or ""),
                        "engagement": int(tw.get("likeCount") or 0) + int(tw.get("retweetCount") or 0) * 2,
                        "source": "twitterapi.io",
                    })
        except Exception as e:
            log.debug("TwitterAPI.io 查询异常: %s", e)

    return posts, {"name": "twitterapi.io", "ok": len(posts) > 0, "count": len(posts)}


def _fetch_x_official_v2(handles: list) -> tuple:
    if not config.X_BEARER_TOKEN:
        return [], {"name": "x_api_v2", "ok": False, "skipped": True, "msg": "未配置 X_BEARER_TOKEN"}

    posts = []
    headers = {"Authorization": f"Bearer {config.X_BEARER_TOKEN}"}
    for chunk in (handles[:7], handles[7:14]):
        if not chunk:
            continue
        top_h = " OR ".join(f"from:{h.lstrip('@')}" for h in chunk)
        query = f"({top_h}) -is:retweet"
        try:
            resp = _SESSION.get(
                "https://api.twitter.com/2/tweets/search/recent",
                params={
                    "query": query,
                    "max_results": 25,
                    "tweet.fields": "created_at,public_metrics,author_id",
                    "expansions": "author_id",
                    "user.fields": "username",
                },
                headers=headers,
                timeout=10,
            )
            if resp.status_code == 200:
                payload = resp.json() or {}
                users = {u["id"]: u.get("username", "x_user") for u in ((payload.get("includes") or {}).get("users") or [])}
                for tw in payload.get("data") or []:
                    m = tw.get("public_metrics") or {}
                    posts.append({
                        "author": users.get(tw.get("author_id"), "x_user"),
                        "text": str(tw.get("text") or ""),
                        "engagement": int(m.get("like_count") or 0) + int(m.get("retweet_count") or 0) * 2,
                        "source": "x_api_v2",
                    })
        except Exception as e:
            log.debug("X API v2 查询异常: %s", e)

    return posts, {"name": "x_api_v2", "ok": len(posts) > 0, "count": len(posts)}


def _fetch_tavily_x_search(keywords: list, fast_mode: bool = False) -> tuple:
    """V10 核心免费/低成本社交引擎：充分利用 TAVILY_API_KEY 检索 X 与链上 Alpha 媒体热点"""
    if not config.TAVILY_API_KEY:
        return [], [], {"name": "tavily_x", "ok": False, "skipped": True, "msg": "未配置 TAVILY_API_KEY"}

    posts = []
    narratives = []
    kw_clean = [str(k).lstrip("#").strip() for k in (keywords or []) if k][:2]
    kw_expr = " OR ".join(f'"{k}"' for k in kw_clean) if kw_clean else '"AI agent" OR "DeFi"'

    queries = [
        'site:x.com ("smart money" OR "whale" OR "trending") crypto token "$"',
        f'site:x.com (solana OR base OR arbitrum) ({kw_expr}) "$"',
    ]
    if not fast_mode:
        queries.append(f'crypto narrative breakout token TVL fees {kw_expr}')

    for idx, q in enumerate(queries):
        try:
            resp = _SESSION.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": config.TAVILY_API_KEY,
                    "query": q,
                    "search_depth": "basic",
                    "max_results": 6,
                    "days": 2,
                },
                timeout=10,
            )
            if resp.status_code == 200:
                for item in (resp.json().get("results") or []):
                    url = str(item.get("url") or "")
                    m_author = re.search(r"x\.com/([A-Za-z0-9_]+)/status", url)
                    author = m_author.group(1) if m_author else f"tavily_src_{idx}"
                    title = str(item.get("title") or "").strip()
                    content = str(item.get("content") or "").strip()
                    text = f"{title} {content}"
                    posts.append({
                        "author": author,
                        "text": text[:360],
                        "engagement": 25 if m_author else 16,
                        "source": "tavily_x" if m_author else "tavily_alpha",
                    })
                    if title and len(narratives) < 6:
                        narratives.append(title[:75])
        except Exception as e:
            log.debug("Tavily 检索异常: %s", e)

    return posts, narratives, {"name": "tavily_x", "ok": len(posts) > 0, "count": len(posts)}


def _fetch_public_rss_bridge(handles: list) -> tuple:
    """
    V10 修复：仅尝试真实 KOL 公开 RSS，彻底移除 DexScreener 付费 token-profiles 广告毒源！
    """
    posts = []
    if feedparser is not None and config.NITTER_RSS_BASES:
        def _fetch_one_kol(handle):
            h = handle.lstrip("@").strip()
            for base in config.NITTER_RSS_BASES[:2]:
                url = f"{base.rstrip('/')}/{h}" if "rsshub" in base else f"{base.rstrip('/')}/{h}/rss"
                try:
                    r = _SESSION.get(url, headers=_HEADERS, timeout=4)
                    if r.status_code == 200 and b"<item" in r.content:
                        feed = feedparser.parse(r.content)
                        found = []
                        for entry in feed.entries[:4]:
                            txt = re.sub(r"<[^>]+>", " ", f"{entry.get('title', '')} {entry.get('summary', '')}")
                            found.append({
                                "author": h,
                                "text": txt[:280],
                                "engagement": 25,
                                "source": "public_x_rss",
                            })
                        if found:
                            return found
                except Exception:
                    continue
            return []

        with ThreadPoolExecutor(max_workers=4) as pool:
            for batch in pool.map(_fetch_one_kol, handles[:6]):
                posts.extend(batch)

    return posts, {"name": "public_x_rss", "ok": len(posts) > 0, "count": len(posts)}


# 保持向后兼容的函数别名（供旧测试调用）
def _fetch_public_rss_and_social_bridge(handles: list) -> tuple:
    return _fetch_public_rss_bridge(handles)


def aggregate_mindshare(posts: list) -> list:
    token_buckets = {}
    for p in posts or []:
        author = str(p.get("author") or "anon").lower().strip()
        text = str(p.get("text") or "")
        src = str(p.get("source") or "x")
        eng = float(p.get("engagement") or 0.0)
        chain_hint = str(p.get("chain_hint") or "").lower()
        w = _handle_weight(author)
        entities = extract_entities_from_text(text)

        keys_to_credit = []
        for c in entities["contracts"]:
            keys_to_credit.append((f"ca:{c['contract'].lower()}", "", c["contract"], chain_hint or c["chain_hint"]))
        for sym in entities["tickers"]:
            keys_to_credit.append((f"sym:{sym}", sym, "", chain_hint or "solana"))

        for b_key, sym, ca, ch in keys_to_credit:
            bucket = token_buckets.setdefault(
                b_key,
                {
                    "symbol": sym,
                    "contract": ca,
                    "chain_hint": ch,
                    "authors": set(),
                    "sources": set(),
                    "raw_score": 0.0,
                    "mentions": 0,
                    "samples": [],
                },
            )
            if sym and not bucket["symbol"]:
                bucket["symbol"] = sym
            if ca and not bucket["contract"]:
                bucket["contract"] = ca
            if ch and not bucket["chain_hint"]:
                bucket["chain_hint"] = ch

            if author not in bucket["authors"]:
                bucket["authors"].add(author)
                bucket["raw_score"] += w * 18.0 + min(eng * 0.15, 15.0)
            else:
                bucket["raw_score"] += 2.0

            bucket["sources"].add(src)
            bucket["mentions"] += 1
            if len(bucket["samples"]) < 2:
                snippet = re.sub(r"\s+", " ", text).strip()[:90]
                if snippet:
                    bucket["samples"].append(f"@{author}: {snippet}")

    ranked = []
    for b in token_buckets.values():
        unique_authors = len(b["authors"])
        multi_source_bonus = 10.0 if len(b["sources"]) >= 2 else 0.0
        score = round(min(100.0, b["raw_score"] + multi_source_bonus), 1)
        velocity_tag = (
            "🔥 多KOL共振"
            if unique_authors >= 3
            else ("⚡ 早期社交提及" if unique_authors >= 2 else "📡 单源社交线索")
        )
        ranked.append({
            "symbol": b["symbol"],
            "contract": b["contract"],
            "chain_hint": b["chain_hint"],
            "mindshare_score": score,
            "unique_authors": unique_authors,
            "mentions": b["mentions"],
            "velocity_tag": velocity_tag,
            "sources": sorted(b["sources"]),
            "summary": " | ".join(b["samples"])[:140],
        })

    ranked.sort(key=lambda x: (x["unique_authors"], x["mindshare_score"]), reverse=True)
    return ranked[:25]


def collect_x_signals(keywords: list = None, fast_mode: bool = False) -> dict:
    handles = config.X_KOL_HANDLES
    kw_list = keywords or []
    all_posts = []
    narratives = []
    adapter_status = []

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_tapi = pool.submit(_fetch_twitterapi_io, handles, kw_list)
        f_x2 = pool.submit(_fetch_x_official_v2, handles)
        f_tav = pool.submit(_fetch_tavily_x_search, kw_list, fast_mode)
        f_pub = pool.submit(_fetch_public_rss_and_social_bridge, handles)

        p1, st1 = f_tapi.result()
        all_posts.extend(p1)
        adapter_status.append(st1)

        p2, st2 = f_x2.result()
        all_posts.extend(p2)
        adapter_status.append(st2)

        p3, n3, st3 = f_tav.result()
        all_posts.extend(p3)
        narratives.extend(n3)
        adapter_status.append(st3)

        p4, st4 = f_pub.result()
        all_posts.extend(p4)
        adapter_status.append(st4)

    hot_tokens = aggregate_mindshare(all_posts)
    active_names = [s["name"] for s in adapter_status if s.get("ok")]
    log.info(
        "[Social Radar V10] 活跃源: %s | 原始线索: %d | 提炼标的: %d",
        ", ".join(active_names) or "无(纯链上加速度模式)",
        len(all_posts),
        len(hot_tokens),
    )
    return {
        "x_hot_tokens": hot_tokens,
        "x_narratives": list(dict.fromkeys(narratives))[:6],
        "adapter_status": adapter_status,
        "active_adapters": active_names,
        "collected_at": int(time.time()),
    }


def match_token_x_signal(symbol: str, contract: str, x_hot_tokens: list) -> dict:
    sym_u = (symbol or "").upper().strip()
    ca_l = (contract or "").lower().strip()
    for t in x_hot_tokens or []:
        if ca_l and str(t.get("contract") or "").lower().strip() == ca_l:
            return t
        if sym_u and str(t.get("symbol") or "").upper().strip() == sym_u:
            return t
    return {}
