# job1_track_finder.py - V9.0 X热点优先叙事雷达 + DeFiLlama TVL/协议收入 + 龙头/黑马配置清单
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
try:
    import feedparser
except ImportError:
    feedparser = None
import requests
import config
import feishu_db
import llm_engine
import notifier
import x_signal_engine
from logger import get_logger

log = get_logger("job1_track_finder")
_SESSION = requests.Session()

GARBAGE_KEYWORDS = [
    "stablecoin", "backed", "wrapped", "bridged", "peg", "tokenized",
    "rstock", "cookie", "index", "portfolio", "alleged-sec", "wormhole",
    "multichain", "staked", "restaked", "liquid-staking", "fork", "launchpad",
]

FALLBACK_CORE_SECTORS = [
    {"id": "artificial-intelligence", "name": "AI & Agent 智能体协议", "market_cap_change_24h": 6.8, "volume_24h": 1850000000},
    {"id": "meme-token", "name": "链上早期 Meme 文化叙事", "market_cap_change_24h": 8.4, "volume_24h": 3200000000},
    {"id": "real-world-assets-rwa", "name": "RWA 真实世界资产协议", "market_cap_change_24h": 5.2, "volume_24h": 920000000},
    {"id": "depin", "name": "DePIN 去中心化硬件网络", "market_cap_change_24h": 4.9, "volume_24h": 680000000},
    {"id": "solana-ecosystem", "name": "Solana 链上高弹性生态", "market_cap_change_24h": 5.6, "volume_24h": 4100000000},
    {"id": "decentralized-finance-defi", "name": "DeFi 新一代收益与衍生品", "market_cap_change_24h": 4.1, "volume_24h": 2400000000},
]


def is_garbage_track(cat_id, cat_name=""):
    text = f"{cat_id} {cat_name}".lower()
    return any(k in text for k in GARBAGE_KEYWORDS)


def get_active_sectors(db):
    url = "https://api.coingecko.com/api/v3/coins/categories"
    headers = {"accept": "application/json", "User-Agent": "Mozilla/5.0"}
    if config.COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = config.COINGECKO_API_KEY

    db.setdefault("api_status", {})
    try:
        resp = _SESSION.get(url, headers=headers, timeout=20)
        res = resp.json() if resp.status_code == 200 else None
        if not isinstance(res, list):
            db["api_status"]["coingecko"] = {"ok": False, "msg": "接口限流，已启用核心高弹性赛道池"}
            return FALLBACK_CORE_SECTORS

        valid = []
        for c in res:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id", ""))
            cname = str(c.get("name", ""))
            if is_garbage_track(cid, cname):
                continue
            mc = float(c.get("market_cap") or 0)
            vol = float(c.get("volume_24h") or 0)
            chg = c.get("market_cap_change_24h")
            if mc > 80_000_000 and vol > 25_000_000 and chg is not None and -3.0 <= float(chg) <= 35.0:
                valid.append(c)

        top_cats = sorted(
            valid, key=lambda x: float(x.get("market_cap_change_24h") or 0), reverse=True
        )[:12]
        if not top_cats:
            top_cats = FALLBACK_CORE_SECTORS
        db["api_status"]["coingecko"] = {
            "ok": True,
            "msg": f"正常 (已捕获 {len(top_cats)} 个早期轮动升温赛道)",
        }
        return top_cats
    except Exception as e:
        log.warning("CoinGecko 赛道获取异常: %s", e)
        db["api_status"]["coingecko"] = {"ok": False, "msg": f"网络波动，使用核心赛道池: {str(e)[:25]}"}
        return FALLBACK_CORE_SECTORS


def _fetch_cg_trending(headers):
    buzz, structured, symbols = [], [], []
    try:
        tr = _SESSION.get(
            "https://api.coingecko.com/api/v3/search/trending",
            headers=headers,
            timeout=12,
        ).json()
        coins = tr.get("coins", [])[:8]
        hot_names = []
        for c in coins:
            item = c.get("item")
            if item:
                sym = str(item.get("symbol", "")).upper()
                symbols.append(sym)
                hot_names.append(f"{item.get('name')}(${sym})")
        if hot_names:
            line = f"全网热搜飙升: {', '.join(hot_names)}"
            buzz.append(f"🔥 [全网热搜飙升] {', '.join(hot_names)}")
            structured.append({"type": "🔥 热搜飙升", "title": line})
    except Exception as e:
        log.debug("CoinGecko trending 获取异常: %s", e)
    return buzz, structured, symbols


def _fetch_llama_raises(headers):
    buzz, structured, vc_entities = [], [], []
    try:
        res = _SESSION.get("https://api.llama.fi/raises", headers=headers, timeout=15).json()
        raises = sorted(
            res.get("raises", []), key=lambda x: x.get("date", 0), reverse=True
        )[:15]
        for idx, r in enumerate(raises):
            name = str(r.get("name", "")).strip()
            if name:
                vc_entities.append(name.lower())
            if idx < 8:
                amt = f"${r.get('amount')}M" if r.get("amount") else "数百万美元"
                sec = r.get("category") or r.get("sector") or "Web3"
                lead = ", ".join(r.get("leadInvestors", [])[:2]) or "知名机构"
                title_text = f"{name} ({sec}) 获 {amt} 融资，领投: {lead}"
                buzz.append(f"💰 [一级VC融资] {title_text}")
                structured.append({"type": "💰 VC融资", "title": title_text})
    except Exception as e:
        log.debug("DeFiLlama raises 获取异常: %s", e)
    return buzz, structured, vc_entities


def _fetch_llama_tvl_growth(headers):
    """V9.0 升级：捕获 DeFiLlama 7日 TVL 净流入最快的新锐协议，并提取可交易代币线索供 Job2 价值深挖"""
    buzz, structured, leads = [], [], []
    try:
        protocols = _SESSION.get("https://api.llama.fi/protocols", headers=headers, timeout=15).json()
        if isinstance(protocols, list):
            rising = [
                p for p in protocols
                if 2_000_000 <= float(p.get("tvl") or 0) <= 300_000_000
                and float(p.get("change_7d") or 0) >= 15.0
            ]
            rising.sort(key=lambda x: float(x.get("change_7d") or 0), reverse=True)
            for idx, p in enumerate(rising[:12]):
                chg7 = float(p.get("change_7d") or 0)
                tvl = float(p.get("tvl") or 0)
                tvl_m = tvl / 1e6
                sym = str(p.get("symbol") or "").upper().strip()
                if sym and sym != "-":
                    leads.append({
                        "name": str(p.get("name") or sym),
                        "symbol": sym,
                        "category": str(p.get("category") or "DeFi"),
                        "tvl_usd": round(tvl, 2),
                        "tvl_change_7d": round(chg7, 2),
                        "protocol_fees_24h": 0.0,
                        "address": str(p.get("address") or ""),
                        "chains": [str(c).lower() for c in (p.get("chains") or [])[:4]],
                    })
                if idx < 4:
                    title_text = f"{p.get('name')} ({p.get('category', 'DeFi')}) TVL 7日激增 +{chg7:.1f}% 至 ${tvl_m:.1f}M"
                    buzz.append(f"🌊 [链上TVL异动] {title_text}")
                    structured.append({"type": "🌊 TVL异动", "title": title_text})
    except Exception as e:
        log.debug("DeFiLlama protocols 获取异常: %s", e)
    return buzz, structured, leads


def _fetch_llama_fees_leaders(headers):
    """V9.0 新增：捕获 DeFiLlama 真实协议费用收入高增长标的（真价值现金流协议）"""
    buzz, structured, leads = [], [], []
    try:
        res = _SESSION.get(
            "https://api.llama.fi/overview/fees?excludeTotalDataChart=true&excludeTotalDataChartBreakdown=true",
            headers=headers,
            timeout=15,
        ).json()
        protos = res.get("protocols") or []
        valid = [
            p for p in protos
            if float(p.get("total24h") or 0) >= 10_000.0
            and float(p.get("change_7d") or 0) >= 15.0
        ]
        valid.sort(key=lambda x: float(x.get("change_7d") or 0), reverse=True)
        for idx, p in enumerate(valid[:10]):
            fees_24h = float(p.get("total24h") or 0)
            chg7 = float(p.get("change_7d") or 0)
            name = str(p.get("name") or "").strip()
            sym = str(p.get("symbol") or p.get("displayName") or "").upper().strip()
            if sym and sym != "-" and len(sym) <= 12:
                leads.append({
                    "name": name or sym,
                    "symbol": sym,
                    "category": str(p.get("category") or "DeFi"),
                    "tvl_usd": 0.0,
                    "tvl_change_7d": round(chg7, 2),
                    "protocol_fees_24h": round(fees_24h, 2),
                    "address": "",
                    "chains": [str(c).lower() for c in (p.get("chains") or [])[:4]],
                })
            if idx < 3:
                title_text = f"{name} 24h协议营收 ${fees_24h:,.0f} (7日增长 +{chg7:.1f}%)"
                buzz.append(f"💎 [协议营收飙升] {title_text}")
                structured.append({"type": "💎 协议营收", "title": title_text})
    except Exception as e:
        log.debug("DeFiLlama fees 获取异常: %s", e)
    return buzz, structured, leads


def _fetch_rss(rss_url, headers):
    buzz, structured = [], []
    keywords = [
        "meme", "ai", "agent", "rwa", "depin", "sol",
        "融资", "领投", "暴涨", "反弹", "launch", "etf", "defi",
    ]
    try:
        resp = _SESSION.get(rss_url, headers=headers, timeout=10)
        if feedparser is None:
            return buzz, structured, []
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:10]:
            title = entry.get("title", "").strip()
            if any(k in title.lower() for k in keywords):
                buzz.append(f"📰 [媒体快讯] {title[:80]}")
                structured.append({"type": "📰 媒体快讯", "title": title[:80]})
    except Exception as e:
        log.debug("RSS (%s) 获取异常: %s", rss_url, e)
    return buzz, structured, []


def get_market_buzz_and_vc(db):
    buzz_strings = []
    structured_news = []
    trending_symbols = []
    vc_entities = []
    value_leads_map = {}

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if config.COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = config.COINGECKO_API_KEY

    rss_urls = [
        "https://rss.panewslab.com/zh/tvsq/rss",
        "https://cointelegraph.com/rss",
    ]
    existing_kws = [
        k.get("keyword", "")
        for k in (db.get("hot_keywords") or [])
        if isinstance(k, dict) and k.get("keyword")
    ]

    with ThreadPoolExecutor(max_workers=7) as pool:
        f_x = pool.submit(x_signal_engine.collect_x_signals, existing_kws, False)
        f_trend = pool.submit(_fetch_cg_trending, headers)
        f_raises = pool.submit(_fetch_llama_raises, headers)
        f_tvl = pool.submit(_fetch_llama_tvl_growth, headers)
        f_fees = pool.submit(_fetch_llama_fees_leaders, headers)
        f_rss = [pool.submit(_fetch_rss, url, headers) for url in rss_urls]

        x_pack = f_x.result()
        x_hot = x_pack.get("x_hot_tokens") or []
        x_narrs = x_pack.get("x_narratives") or []
        if x_hot:
            top_x_names = [f"${t['symbol'] or t['contract'][:6]}({t['unique_authors']}KOL)" for t in x_hot[:6]]
            line = f"X实时心智飙升: {', '.join(top_x_names)}"
            buzz_strings.append(f"𝕏 [X热点共振] {line}")
            structured_news.append({"type": "𝕏 X热点", "title": line})
        for n in x_narrs[:3]:
            buzz_strings.append(f"𝕏 [X突发叙事] {n}")
            structured_news.append({"type": "𝕏 X叙事", "title": n})

        db["x_hot_tokens"] = x_hot
        db["x_narratives"] = x_narrs
        db["x_adapter_status"] = x_pack.get("adapter_status") or []
        db.setdefault("api_status", {})["x_radar"] = {
            "ok": len(x_hot) > 0,
            "msg": f"活跃({', '.join(x_pack.get('active_adapters') or ['降级待命'])}) | 捕获{len(x_hot)}个X热点",
        }

        b, s, syms = f_trend.result()
        buzz_strings.extend(b)
        structured_news.extend(s)
        trending_symbols.extend(syms)

        b, s, vcs = f_raises.result()
        buzz_strings.extend(b)
        structured_news.extend(s)
        vc_entities.extend(vcs)

        b, s, tvl_leads = f_tvl.result()
        buzz_strings.extend(b)
        structured_news.extend(s)
        for ld in tvl_leads:
            value_leads_map[ld["symbol"]] = ld

        b, s, fee_leads = f_fees.result()
        buzz_strings.extend(b)
        structured_news.extend(s)
        for ld in fee_leads:
            if ld["symbol"] in value_leads_map:
                value_leads_map[ld["symbol"]]["protocol_fees_24h"] = max(
                    value_leads_map[ld["symbol"]].get("protocol_fees_24h", 0.0),
                    ld.get("protocol_fees_24h", 0.0),
                )
            else:
                value_leads_map[ld["symbol"]] = ld

        for fut in f_rss:
            b, s, _ = fut.result()
            buzz_strings.extend(b)
            structured_news.extend(s)

    db["vc_news"] = buzz_strings[:16]
    db["vc_And_news"] = structured_news[:16]
    db["trending_symbols"] = list(dict.fromkeys(trending_symbols))
    db["vc_entities"] = list(dict.fromkeys(vc_entities))
    db["value_protocol_leads"] = list(value_leads_map.values())[:20]
    db.setdefault("api_status", {})["vc_media"] = {
        "ok": len(structured_news) > 0,
        "msg": f"正常 (实时捕获 {len(structured_news)} 条X/TVL/营收与融资情报)",
    }
    return buzz_strings


def run():
    log.info("执行 V9.0 Job1：X热点优先叙事雷达、TVL/营收资金面嗅探与龙头/黑马配置清单...")
    db = notifier.load_local_db()
    db.setdefault("api_status", {})

    cg_cats = get_active_sectors(db)
    buzz_list = get_market_buzz_and_vc(db)

    existing_tracks = db.get("tracks", [])
    clean_existing = []
    for t in existing_tracks:
        tid = t.get("id") or t.get("赛道ID") or ""
        tname = t.get("name") or t.get("赛道名称") or ""
        if tid and not is_garbage_track(tid, tname):
            clean_existing.append(t)
    db["tracks"] = clean_existing

    cats_str = "\n".join([
        f"- ID: {c['id']} | 名称: {c['name']} | 24h涨幅: {float(c.get('market_cap_change_24h') or 0):.2f}% | 24h成交额: ${float(c.get('volume_24h') or 0)/1e6:.0f}M"
        for c in cg_cats
    ])
    buzz_str = "\n".join(buzz_list)

    prompt = f"""
【今日资金刚启动/轮动升温的主流赛道（已剔除稳定币与包装币）】：
{cats_str}

【X实时热点心智、协议营收/TVL异动、一级VC融资与媒体快讯】：
{buzz_str}

请作为全周期加密宏观猎手，完成趋势推演与前瞻配置输出，严格返回 JSON：
1. keywords: 提炼 6 个可直接用于链上 DEX 搜索的精准英文/双语叙事热词（避免空泛大词，优先具体赛道/热点梗词，附热度 85-99 与介入逻辑）。
2. tracks: 从上述赛道列表中挑选 4 个最值得布局的赛道（id 严格照抄真实 ID）。
3. allocation_matrix: 为上述挑选的 4 个核心赛道，分别给出前瞻配置清单：高确定性「龙头标的 (leader)」与高弹性「黑马标的 (dark_horse)」方向及配置比例建议。

严格按以下 JSON 输出：
{{
  "keywords": [
    {{"keyword": "ai agent", "heat": 96, "reason": "X核心KOL密集讨论且一级VC注资，链上小市值Agent代币放量点火"}}
  ],
  "tracks": [
    {{"id": "板块真实ID", "name": "赛道中文名", "source": "𝕏 X热点共振 或 💰一二级共振", "change_24h": 6.5, "reason": "主力资金与X注意力刚开始流入该板块，具备早期埋伏价值"}}
  ],
  "allocation_matrix": [
    {{
      "track": "赛道中文名",
      "trend_thesis": "一句话趋势推演逻辑",
      "leader": "龙头代表方向/代币",
      "dark_horse": "高弹性黑马方向（如 Solana/Base 链上X热议早期协议）",
      "ratio_hint": "龙头 60% / 黑马 40%"
    }}
  ]
}}
"""
    ai_keywords = []
    ai_tracks = []
    allocation_matrix = []
    try:
        raw = llm_engine.ask_ai(prompt, role="macro_analyst", json_mode=True)
        parsed = llm_engine.extract_json(raw)
        if isinstance(parsed, dict):
            ai_keywords = parsed.get("keywords", [])
            ai_tracks = parsed.get("tracks", [])
            allocation_matrix = parsed.get("allocation_matrix", [])
            db["api_status"]["llm"] = {"ok": True, "msg": "正常 (多模型实时推理在线)"}
        else:
            db["api_status"]["llm"] = {"ok": False, "msg": "LLM 返回为空，使用量化推演保底"}
    except Exception as e:
        log.warning("Job1 LLM 推理异常: %s", e)
        db["api_status"]["llm"] = {"ok": False, "msg": f"使用量化保底: {str(e)[:30]}"}

    if not ai_keywords:
        ai_keywords = [
            {
                "keyword": f"#{c['name'][:18]}",
                "word": f"#{c['name'][:18]}",
                "heat": 92 - idx * 2,
                "reason": "板块量能温和放大，早期资金净流入居前",
            }
            for idx, c in enumerate(cg_cats[:6])
        ]
    else:
        normalized_kw = []
        for kw in ai_keywords:
            if isinstance(kw, dict):
                w = kw.get("keyword") or kw.get("word") or "ai agent"
                normalized_kw.append({
                    "keyword": w,
                    "word": w,
                    "heat": int(kw.get("heat") or 90),
                    "reason": str(kw.get("reason") or "早期资金与X关注度升温"),
                })
        ai_keywords = normalized_kw

    if not ai_tracks:
        ai_tracks = [
            {
                "id": c["id"],
                "name": c["name"],
                "source": "🔥早期资金点火",
                "change_24h": round(float(c.get("market_cap_change_24h") or 0), 2),
                "reason": "板块成交放量启动，中小市值标的弹性极佳",
            }
            for c in cg_cats[:4]
        ]

    if not allocation_matrix:
        allocation_matrix = [
            {
                "track": str(t.get("name") or t.get("id")),
                "trend_thesis": str(t.get("reason") or "板块量价温和启动，一二级资金共振"),
                "leader": f"{t.get('name', '该赛道')} 头部高流动性核心协议",
                "dark_horse": "X多KOL热议且安全审计通过的早期链上协议",
                "ratio_hint": "龙头 55% / 黑马 45%",
            }
            for t in ai_tracks[:4]
            if isinstance(t, dict)
        ]

    db["hot_keywords"] = ai_keywords
    db["keywords"] = ai_keywords
    db["allocation_matrix"] = allocation_matrix[:6]

    for pick in reversed(ai_tracks):
        if not isinstance(pick, dict) or not pick.get("id"):
            continue
        tid = str(pick["id"]).strip()
        tname = str(pick.get("name") or tid).strip()
        if is_garbage_track(tid, tname):
            continue
        tsource = str(pick.get("source") or "🔥早期资金点火")
        tchg = round(float(pick.get("change_24h") or 0), 2)
        treason = str(pick.get("reason") or pick.get("comment") or "具备早期叙事催化与资金关注度")

        unified_track = {
            "id": tid,
            "name": tname,
            "source": tsource,
            "change_24h": tchg,
            "reason": treason,
            "status": "已批准",
            "赛道ID": tid,
            "赛道名称": tname,
            "发现来源": tsource,
            "24h涨幅(%)": tchg,
            "AI赛道简评": treason,
            "人工状态": "允许深挖",
        }
        db["tracks"] = [
            t for t in db["tracks"] if (t.get("id") or t.get("赛道ID")) != tid
        ]
        db["tracks"].insert(0, unified_track)

        feishu_item = {
            "赛道ID": tid,
            "赛道名称": tname,
            "发现来源": tsource,
            "24h涨幅(%)": tchg,
            "AI赛道简评": treason,
            "人工状态": "允许深挖",
        }
        feishu_ok = feishu_db.add_record(config.TABLE_ID_RADAR, feishu_item)
        db["api_status"]["feishu"] = {
            "ok": bool(feishu_ok),
            "msg": "正常 (飞书已同步)" if feishu_ok else "本地双保险库已接管",
        }

    db["tracks"] = db["tracks"][:8]
    bj_time = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    track_names = [t.get("name") or t.get("赛道名称") or "" for t in db["tracks"][:3]]
    db["alert"] = {
        "title": "📡 V9.0 X热点与价值资金面雷达已更新",
        "content": f"最新捕获赛道：{', '.join(track_names)} | X热点标的：{len(db.get('x_hot_tokens') or [])}个",
        "time": bj_time,
    }
    notifier.save_local_db(db)
    notifier.build_dashboard(db["alert"]["title"], db["alert"]["content"])


if __name__ == "__main__":
    run()
