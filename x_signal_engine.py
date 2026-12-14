# x_signal_engine.py - V9.0 可插拔 X (Twitter) 热点与心智加速度混合引擎
# 适配优先级：
#   1. 付费低成本/官方实时 API（TwitterAPI.io / X API v2）— 有 Key 自动启用
#   2. Grok (xAI) 实时 X 检索 — 有 XAI_API_KEY 自动启用
#   3. Tavily site:x.com 检索 — 有 TAVILY_API_KEY 自动启用
#   4. 零密钥公开桥接（RSSHub/Nitter KOL RSS + DexScreener 最新社交档案/X链接池）— 始终可用兜底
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

# 常见非代币大词与主流币噪音，避免把 $USD / $BTC 当成新 Alpha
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
    """从推文或摘要文本中提取 $TICKER、EVM/Solana 合约地址（CA）"""
    if not text:
        return {"tickers": [], "contracts": []}

    tickers = []
    for m in _RE_TICKER.findall(text):
        sym = m.upper().strip()
        if 2 <= len(sym) <= 12 and sym not in NOISE_TICKERS:
            if sym not in tickers:
                tickers.append(sym)

    contracts = []
    for m in _RE_EVM_CA.findall(text):
        contracts.append({"contract": m, "chain_hint": "eth"})

    # 过滤掉 URL 路径片段，只保留符合 Solana Base58 特征的 CA（含大小写混合或以 pump 结尾）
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


# ================= Adapter 1: TwitterAPI.io (低成本实时 X API) =================
def _fetch_twitterapi_io(handles: list, keywords: list) -> tuple:
    if not config.TWITTERAPI_IO_KEY:
        return [], {"name": "twitterapi.io", "ok": False, "skipped": True, "msg": "未配置 TWITTERAPI_IO_KEY"}

    posts = []
    headers = {"X-API-Key": config.TWITTERAPI_IO_KEY, "Accept": "application/json"}
    queries = []
    if handles:
        top_h = " OR ".join(f"from:{h.lstrip('@')}" for h in handles[:8])
        queries.append(f"({top_h}) ($ OR CA OR pump OR launch OR token)")
    kw_part = " OR ".join(f'"{k.lstrip("#")}"' for k in (keywords or ["AI Agent", "DeSci", "DeFAI"])[:3])
    queries.append(f"({kw_part}) (dexscreener OR pump.fun OR 0x OR $)")

    for q in queries[:2]:
        try:
            resp = _SESSION.get(
                "https://api.twitterapi.io/twitter/tweet/advanced_search",
                params={"query": q, "queryType": "Latest"},
                headers=headers,
                timeout=10,
            )
            if resp.status_code == 200:
                tweets = resp.json().get("tweets") or []
                for tw in tweets[:25]:
                    author = ((tw.get("author") or {}).get("userName")) or "x_user"
                    text = str(tw.get("text") or "")
                    likes = int(tw.get("likeCount") or 0)
                    rts = int(tw.get("retweetCount") or 0)
                    posts.append({
                        "author": author,
                        "text": text,
                        "engagement": likes + rts * 2,
                        "source": "twitterapi.io",
                    })
        except Exception as e:
            log.debug("TwitterAPI.io 查询异常: %s", e)

    return posts, {"name": "twitterapi.io", "ok": len(posts) > 0, "count": len(posts)}


# ================= Adapter 2: Official X API v2 =================
def _fetch_x_official_v2(handles: list) -> tuple:
    if not config.X_BEARER_TOKEN:
        return [], {"name": "x_api_v2", "ok": False, "skipped": True, "msg": "未配置 X_BEARER_TOKEN"}

    posts = []
    headers = {"Authorization": f"Bearer {config.X_BEARER_TOKEN}"}
    top_h = " OR ".join(f"from:{h.lstrip('@')}" for h in handles[:8])
    query = f"({top_h}) -is:retweet"
    try:
        resp = _SESSION.get(
            "https://api.twitter.com/2/tweets/search/recent",
            params={
                "query": query,
                "max_results": 30,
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


# ================= Adapter 3: xAI Grok 实时 X 检索 =================
def _fetch_grok_x_pulse(keywords: list) -> tuple:
    xai_key = config.LLM_API_KEYS.get("xai")
    if not xai_key:
        return [], [], {"name": "grok_x", "ok": False, "skipped": True, "msg": "未配置 XAI_API_KEY"}

    kw_hint = ", ".join((keywords or ["AI Agent", "DeFAI", "Solana Meme", "DeFi"])[:5])
    prompt = f"""请检索 X (Twitter) 上过去 6 小时内 Crypto Twitter (CT) 讨论增速最快的新兴早期代币、链上热点项目与突发叙事（参考方向：{kw_hint}）。
严禁编造合约地址，若不确定合约地址请留空字符串 ""。严格返回 JSON：
{{
  "narratives": ["突发叙事1", "突发叙事2"],
  "tokens": [
    {{"symbol": "TOKEN", "contract": "", "chain": "solana", "kol_mentions": 4, "reason": "具体X催化与KOL讨论点(35字内)"}}
  ]
}}"""
    posts = []
    narratives = []
    try:
        headers = {"Authorization": f"Bearer {xai_key}", "Content-Type": "application/json"}
        payload = {
            "model": config.LLM_DEFAULT_MODELS.get("xai", "grok-2-latest"),
            "messages": [
                {"role": "system", "content": "你是实时监控 Crypto Twitter (X) 的链上情报员，只输出严格 JSON。"},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.2,
            "max_tokens": 1200,
        }
        resp = _SESSION.post(config.LLM_ENDPOINTS["xai"], headers=headers, json=payload, timeout=18)
        if resp.status_code == 200:
            raw = str((resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or "")
            parsed = llm_engine.extract_json(raw)
            if isinstance(parsed, dict):
                narratives = [str(n).strip() for n in (parsed.get("narratives") or []) if str(n).strip()][:6]
                for t in (parsed.get("tokens") or [])[:12]:
                    if not isinstance(t, dict):
                        continue
                    sym = str(t.get("symbol") or "").upper().lstrip("$").strip()
                    ca = str(t.get("contract") or "").strip()
                    reason = str(t.get("reason") or "Grok X 实时热度飙升")
                    kol_cnt = max(1, int(t.get("kol_mentions") or 2))
                    if sym and sym not in NOISE_TICKERS:
                        for idx in range(min(kol_cnt, 4)):
                            posts.append({
                                "author": f"grok_ct_{idx + 1}",
                                "text": f"${sym} {ca} {reason}",
                                "engagement": kol_cnt * 20,
                                "source": "grok_x",
                                "chain_hint": str(t.get("chain") or "solana").lower(),
                            })
    except Exception as e:
        log.debug("Grok X 实时检索异常: %s", e)

    return posts, narratives, {"name": "grok_x", "ok": len(posts) > 0, "count": len(posts)}


# ================= Adapter 4: Tavily site:x.com 公开检索 =================
def _fetch_tavily_x_search(keywords: list) -> tuple:
    if not config.TAVILY_API_KEY:
        return [], {"name": "tavily_x", "ok": False, "skipped": True, "msg": "未配置 TAVILY_API_KEY"}

    posts = []
    queries = [
        'site:x.com crypto alpha new token "$"',
        f'site:x.com solana OR base memecoin OR "ai agent" {" ".join(k.lstrip("#") for k in (keywords or [])[:2])}',
    ]
    for q in queries[:2]:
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
                    author = m_author.group(1) if m_author else "x_search"
                    text = f"{item.get('title', '')} {item.get('content', '')}"
                    posts.append({
                        "author": author,
                        "text": text[:300],
                        "engagement": 15,
                        "source": "tavily_x",
                    })
        except Exception as e:
            log.debug("Tavily X 检索异常: %s", e)

    return posts, {"name": "tavily_x", "ok": len(posts) > 0, "count": len(posts)}


# ================= Adapter 5: 零密钥公开桥接 (RSSHub/Nitter + DexScreener 最新 X 认证档案) =================
def _fetch_public_rss_and_social_bridge(handles: list) -> tuple:
    posts = []

    # 5A. 尝试从公开 RSSHub / Nitter 镜像拉取头部 KOL 最新推文（单源超时短，失败无缝跳过）
    if feedparser is not None and config.NITTER_RSS_BASES:
        def _fetch_one_kol(handle):
            h = handle.lstrip("@").strip()
            for base in config.NITTER_RSS_BASES[:2]:
                url = f"{base.rstrip('/')}/{h}" if "rsshub" in base else f"{base.rstrip('/')}/{h}/rss"
                try:
                    r = _SESSION.get(url, headers=_HEADERS, timeout=5)
                    if r.status_code == 200 and b"<item" in r.content:
                        feed = feedparser.parse(r.content)
                        found = []
                        for entry in feed.entries[:4]:
                            txt = f"{entry.get('title', '')} {entry.get('summary', '')}"
                            txt = re.sub(r"<[^>]+>", " ", txt)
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

    # 5B. DexScreener Latest Token Profiles（筛选带有真实 X/Twitter 官方链接的最新启动项目）
    try:
        resp = _SESSION.get("https://api.dexscreener.com/token-profiles/latest/v1", headers=_HEADERS, timeout=8)
        if resp.status_code == 200 and isinstance(resp.json(), list):
            for prof in resp.json()[:30]:
                chain = str(prof.get("chainId") or "").lower()
                if chain and chain not in config.ALLOWED_CHAINS:
                    continue
                links = prof.get("links") or []
                x_links = [
                    str(lk.get("url") or "")
                    for lk in links
                    if isinstance(lk, dict) and ("twitter.com" in str(lk.get("url") or "").lower() or "x.com" in str(lk.get("url") or "").lower() or lk.get("type") == "twitter")
                ]
                if not x_links:
                    continue
                ca = str(prof.get("tokenAddress") or "").strip()
                desc = str(prof.get("description") or "")[:160]
                if ca:
                    posts.append({
                        "author": f"dex_x_profile_{ca[:6]}",
                        "text": f"{ca} {desc}",
                        "engagement": 12,
                        "source": "dex_x_profile",
                        "chain_hint": chain,
                        "x_url": x_links[0],
                    })
    except Exception as e:
        log.debug("DexScreener Token Profiles X 桥接异常: %s", e)

    return posts, {"name": "public_x_bridge", "ok": len(posts) > 0, "count": len(posts)}


def aggregate_mindshare(posts: list) -> list:
    """
    借鉴 Kaito/Cookie.fun 思路：按独立作者数 + KOL 分级权重 + 互动量聚合计算 Mindshare 热度分
    """
    token_buckets = {}

    for p in posts or []:
        author = str(p.get("author") or "anon").lower().strip()
        text = str(p.get("text") or "")
        src = str(p.get("source") or "x")
        eng = float(p.get("engagement") or 0.0)
        chain_hint = str(p.get("chain_hint") or "").lower()
        w = _handle_weight(author)
        entities = extract_entities_from_text(text)

        # 优先按合约地址聚合，其次按 $TICKER 聚合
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

            # 防单个水军刷屏：同一作者最多贡献一次主要权重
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
            "🔥 X多KOL共振"
            if unique_authors >= 3
            else ("⚡ X早期提及" if unique_authors >= 2 else "📡 X社交信号")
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
    """
    统一可插拔混合入口：
    - 有实时 API Key 时优先并发调用 TwitterAPI.io / X API v2 / Grok / Tavily；
    - 无 Key 或配额耗尽时无缝降级到公开 RSS 桥接 + DexScreener X 认证池。
    """
    handles = config.X_KOL_HANDLES
    kw_list = keywords or []
    all_posts = []
    narratives = []
    adapter_status = []

    with ThreadPoolExecutor(max_workers=5) as pool:
        f_tapi = pool.submit(_fetch_twitterapi_io, handles, kw_list)
        f_x2 = pool.submit(_fetch_x_official_v2, handles)
        f_grok = pool.submit(_fetch_grok_x_pulse, kw_list) if not fast_mode or config.LLM_API_KEYS.get("xai") else None
        f_tav = pool.submit(_fetch_tavily_x_search, kw_list)
        f_pub = pool.submit(_fetch_public_rss_and_social_bridge, handles)

        p1, st1 = f_tapi.result()
        all_posts.extend(p1)
        adapter_status.append(st1)

        p2, st2 = f_x2.result()
        all_posts.extend(p2)
        adapter_status.append(st2)

        if f_grok is not None:
            p3, n3, st3 = f_grok.result()
            all_posts.extend(p3)
            narratives.extend(n3)
            adapter_status.append(st3)

        p4, st4 = f_tav.result()
        all_posts.extend(p4)
        adapter_status.append(st4)

        p5, st5 = f_pub.result()
        all_posts.extend(p5)
        adapter_status.append(st5)

    hot_tokens = aggregate_mindshare(all_posts)
    active_names = [s["name"] for s in adapter_status if s.get("ok")]
    log.info(
        "[X Signal Engine] 活跃适配器: %s | 原始帖子: %d | 提炼 X 热点标的: %d",
        ", ".join(active_names) or "无(降级模式)",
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
    """在已采集的 X 热点池中快速匹配目标代币的心智热度"""
    sym_u = (symbol or "").upper().strip()
    ca_l = (contract or "").lower().strip()
    for t in x_hot_tokens or []:
        if ca_l and str(t.get("contract") or "").lower().strip() == ca_l:
            return t
        if sym_u and str(t.get("symbol") or "").upper().strip() == sym_u:
            return t
    return {}
