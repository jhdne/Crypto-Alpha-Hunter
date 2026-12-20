# job1_track_finder.py - V10.1 真热点赛道 × 潜力潜伏赛道雷达 + DeFiLlama 精确协议线索（过滤 CEX 噪音与极值毛刺）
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
from models import migrate_db_to_v10

log = get_logger("job1_track_finder")
_SESSION = requests.Session()

GARBAGE_KEYWORDS = [
    "stablecoin", "backed", "wrapped", "bridged", "peg", "tokenized",
    "rstock", "cookie", "index", "portfolio", "alleged-sec", "wormhole",
    "multichain", "staked", "restaked", "liquid-staking", "fork", "launchpad",
    "cex", "centralized", "bridge",
]

CEX_ENTITIES = [
    "lbank", "binance", "okx", "bybit", "bitget", "kucoin", "gate.io", "gate",
    "mexc", "htx", "huobi", "kraken", "coinbase", "crypto.com", "bitfinex",
    "upbit", "bithumb", "deribit", "(cex)",
]

FALLBACK_CORE_SECTORS = [
    {"id": "artificial-intelligence", "name": "AI & Agent 智能体协议", "market_cap_change_24h": 6.8, "volume_24h": 1850000000},
    {"id": "decentralized-finance-defi", "name": "DeFi 真实营收与衍生品", "market_cap_change_24h": 4.5, "volume_24h": 2400000000},
    {"id": "real-world-assets-rwa", "name": "RWA / PayFi 资产协议", "market_cap_change_24h": 5.2, "volume_24h": 920000000},
    {"id": "depin", "name": "DePIN 去中心化硬件网络", "market_cap_change_24h": 4.9, "volume_24h": 680000000},
    {"id": "solana-ecosystem", "name": "Solana 高弹性链上生态", "market_cap_change_24h": 5.6, "volume_24h": 4100000000},
    {"id": "base-ecosystem", "name": "Base 链上原生协议生态", "market_cap_change_24h": 4.2, "volume_24h": 1200000000},
]


def is_garbage_track(cat_id, cat_name=""):
    text = f"{cat_id} {cat_name}".lower()
    return any(k in text for k in GARBAGE_KEYWORDS)


def is_cex_protocol(name: str, category: str = "") -> bool:
    """剔除中心化交易所（如 LBank (CEX)）混入链上协议 TVL/营收快讯"""
    cat_l = str(category or "").strip().lower()
    if cat_l == "cex" or "centralized" in cat_l:
        return True
    text = f"{name} {category}".lower()
    return any(k in text for k in CEX_ENTITIES)


def _fmt_pct_capped(val: float) -> str:
    """对低基数产生的极端百分比毛刺（如 +108896.5%）做前端展示截断"""
    v = float(val or 0.0)
    if v > 999.0:
        return "+999%+"
    if v < -99.9:
        return "-99.9%"
    return f"{v:+.1f}%"


def _clean_protocol_address(raw_addr: str) -> tuple:
    s = str(raw_addr or "").strip()
    if not s or s == "-":
        return "", ""
    if ":" in s:
        ch, addr = s.split(":", 1)
        ch = ch.strip().lower()
        addr = addr.strip()
        if ch == "ethereum":
            ch = "eth"
        return ch, addr
    if s.startswith("0x") and len(s) == 42:
        return "eth", s
    if len(s) >= 32:
        return "solana", s
    return "", ""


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
            db["api_status"]["coingecko"] = {"ok": False, "msg": "接口限流，已启用核心赛道池"}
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
            if mc > 80_000_000 and vol > 20_000_000 and chg is not None and -5.0 <= float(chg) <= 35.0:
                valid.append(c)

        top_cats = sorted(
            valid, key=lambda x: float(x.get("market_cap_change_24h") or 0), reverse=True
        )[:14] or FALLBACK_CORE_SECTORS
        db["api_status"]["coingecko"] = {"ok": True, "msg": f"正常 (捕获 {len(top_cats)} 个活跃赛道)"}
        return top_cats
    except Exception as e:
        log.warning("CoinGecko 赛道获取异常: %s", e)
        db["api_status"]["coingecko"] = {"ok": False, "msg": f"降级核心赛道池: {str(e)[:25]}"}
        return FALLBACK_CORE_SECTORS


def _fetch_cg_trending(headers):
    buzz, structured, symbols = [], [], []
    try:
        tr = _SESSION.get("https://api.coingecko.com/api/v3/search/trending", headers=headers, timeout=12).json()
        hot_names = []
        for c in (tr.get("coins") or [])[:10]:
            item = c.get("item")
            if item:
                sym = str(item.get("symbol", "")).upper()
                if sym:
                    symbols.append(sym)
                    hot_names.append(f"{item.get('name')}(${sym})")
        if hot_names:
            line = f"全网热搜飙升: {', '.join(hot_names[:8])}"
            buzz.append(f"[全网热搜飙升] {', '.join(hot_names[:8])}")
            structured.append({"type": "热搜飙升", "title": line})
    except Exception as e:
        log.debug("CoinGecko trending 获取异常: %s", e)
    return buzz, structured, symbols


def _fetch_llama_raises(headers):
    buzz, structured, vc_entities, vc_sector_counts = [], [], [], {}
    try:
        res = _SESSION.get("https://api.llama.fi/raises", headers=headers, timeout=15).json()
        raises = sorted(res.get("raises", []), key=lambda x: x.get("date", 0), reverse=True)[:35]
        for idx, r in enumerate(raises):
            name = str(r.get("name", "")).strip()
            sec = str(r.get("category") or r.get("sector") or "Web3").strip()
            if is_cex_protocol(name, sec):
                continue
            if name:
                vc_entities.append(name.lower())
            if sec and not is_garbage_track(sec, sec):
                vc_sector_counts[sec] = vc_sector_counts.get(sec, 0) + 1
            if idx < 8:
                amt = f"${r.get('amount')}M" if r.get("amount") else "数百万美元"
                lead = ", ".join(r.get("leadInvestors", [])[:2]) or "知名机构"
                title_text = f"{name} ({sec}) 获 {amt} 融资，领投: {lead}"
                buzz.append(f"[一级VC融资] {title_text}")
                structured.append({"type": "VC融资", "title": title_text})
    except Exception as e:
        log.debug("DeFiLlama raises 获取异常: %s", e)
    return buzz, structured, vc_entities, vc_sector_counts


def _fetch_llama_protocols_and_categories(headers):
    buzz, structured, leads, cat_stats = [], [], [], {}
    try:
        protocols = _SESSION.get("https://api.llama.fi/protocols", headers=headers, timeout=18).json()
        if not isinstance(protocols, list):
            return buzz, structured, leads, cat_stats

        for p in protocols:
            if not isinstance(p, dict):
                continue
            name = str(p.get("name") or "").strip()
            cat = str(p.get("category") or "").strip()
            if is_cex_protocol(name, cat):
                continue
            tvl = float(p.get("tvl") or 0.0)
            chg7 = float(p.get("change_7d") or 0.0)
            mcap = float(p.get("mcap") or 0.0)

            if cat and tvl >= 1_000_000.0 and not is_garbage_track(cat, cat):
                st = cat_stats.setdefault(cat, {"tvl": 0.0, "weighted_chg7": 0.0, "rising_cnt": 0, "total_cnt": 0})
                st["tvl"] += tvl
                st["weighted_chg7"] += tvl * max(-50.0, min(200.0, chg7))
                st["total_cnt"] += 1
                if chg7 >= 10.0:
                    st["rising_cnt"] += 1

            sym = str(p.get("symbol") or "").upper().strip()
            gecko_id = str(p.get("gecko_id") or "").strip()
            ch_hint, contract = _clean_protocol_address(p.get("address"))
            chains = [str(c).lower() for c in (p.get("chains") or []) if str(c).lower() in config.ALLOWED_CHAINS]
            if (
                sym and sym != "-" and len(sym) <= 12
                and not is_garbage_track(cat, name)
                and 1_000_000.0 <= tvl <= 500_000_000.0
                and chg7 >= 10.0
                and (mcap == 0.0 or 500_000.0 <= mcap <= 85_000_000.0)
                and (contract or gecko_id or chains)
            ):
                leads.append({
                    "name": name or sym,
                    "symbol": sym,
                    "gecko_id": gecko_id,
                    "category": cat or "DeFi",
                    "tvl_usd": round(tvl, 2),
                    "tvl_change_7d": round(chg7, 2),
                    "mcap_usd": round(mcap, 2),
                    "protocol_fees_24h": 0.0,
                    "chain_hint": ch_hint or (chains[0] if chains else ""),
                    "contract": contract,
                    "chains": chains[:4],
                })

        leads.sort(key=lambda x: (min(x["tvl_change_7d"], 500.0), x["tvl_usd"]), reverse=True)
        for ld in leads[:4]:
            title_text = f"{ld['name']} (${ld['symbol']}, {ld['category']}) TVL 7日 {_fmt_pct_capped(ld['tvl_change_7d'])} 至 ${ld['tvl_usd']/1e6:.1f}M"
            buzz.append(f"[链上TVL异动] {title_text}")
            structured.append({"type": "TVL异动", "title": title_text})
    except Exception as e:
        log.debug("DeFiLlama protocols 获取异常: %s", e)
    return buzz, structured, leads[:25], cat_stats


def _fetch_llama_fees_leaders(headers):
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
            if not is_cex_protocol(str(p.get("name") or ""), str(p.get("category") or ""))
            and float(p.get("total24h") or 0) >= 8_000.0
            and float(p.get("change_7d") or 0) >= 10.0
        ]
        valid.sort(key=lambda x: (min(float(x.get("change_7d") or 0), 500.0), float(x.get("total24h") or 0)), reverse=True)
        for idx, p in enumerate(valid[:20]):
            fees_24h = float(p.get("total24h") or 0)
            chg7 = float(p.get("change_7d") or 0)
            name = str(p.get("name") or "").strip()
            sym = str(p.get("symbol") or "").upper().strip()
            if sym and sym != "-" and " " not in sym and len(sym) <= 12:
                chains = [str(c).lower() for c in (p.get("chains") or []) if str(c).lower() in config.ALLOWED_CHAINS]
                leads.append({
                    "name": name or sym,
                    "symbol": sym,
                    "gecko_id": str(p.get("gecko_id") or "").strip(),
                    "category": str(p.get("category") or "DeFi"),
                    "tvl_usd": 0.0,
                    "tvl_change_7d": round(chg7, 2),
                    "mcap_usd": 0.0,
                    "protocol_fees_24h": round(fees_24h, 2),
                    "chain_hint": chains[0] if chains else "",
                    "contract": "",
                    "chains": chains[:4],
                })
            if idx < 4:
                title_text = f"{name} 24h协议营收 ${fees_24h:,.0f} (7日增长 {_fmt_pct_capped(chg7)})"
                buzz.append(f"[协议营收飙升] {title_text}")
                structured.append({"type": "协议营收", "title": title_text})
    except Exception as e:
        log.debug("DeFiLlama fees 获取异常: %s", e)
    return buzz, structured, leads


def _fetch_rss(rss_url, headers):
    buzz, structured = [], []
    keywords = ["meme", "ai", "agent", "rwa", "depin", "sol", "base", "融资", "领投", "暴涨", "launch", "defi", "tvl"]
    try:
        resp = _SESSION.get(rss_url, headers=headers, timeout=10)
        if feedparser is None:
            return buzz, structured
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:10]:
            title = entry.get("title", "").strip()
            if any(k in title.lower() for k in keywords) and not is_cex_protocol(title):
                buzz.append(f"[媒体快讯] {title[:80]}")
                structured.append({"type": "媒体快讯", "title": title[:80]})
    except Exception as e:
        log.debug("RSS (%s) 获取异常: %s", rss_url, e)
    return buzz, structured


def build_potential_sectors_quant(cat_stats: dict, vc_sector_counts: dict) -> list:
    ranked = []
    for cat, st in (cat_stats or {}).items():
        if is_cex_protocol(cat, cat) or is_garbage_track(cat, cat):
            continue
        if st["tvl"] < 15_000_000.0 or st["total_cnt"] < 2:
            continue
        avg_chg7 = st["weighted_chg7"] / max(st["tvl"], 1.0)
        vc_cnt = vc_sector_counts.get(cat, 0)
        score = round(min(100.0, 50.0 + avg_chg7 * 1.4 + st["rising_cnt"] * 2.5 + vc_cnt * 6.0), 1)
        if avg_chg7 >= 3.0 or vc_cnt >= 2:
            ranked.append({
                "id": cat.lower().replace(" ", "-"),
                "name": cat,
                "stage": "潜伏蓄势" if avg_chg7 < 15.0 else "资金加速",
                "tvl_m": round(st["tvl"] / 1e6, 1),
                "tvl_change_7d": round(avg_chg7, 2),
                "rising_protocols": st["rising_cnt"],
                "vc_deals_recent": vc_cnt,
                "potential_score": score,
                "reason": f"TVL ${st['tvl']/1e6:.0f}M (7d {avg_chg7:+.1f}%) | {st['rising_cnt']}个协议资金净流入 | 近期VC融资{vc_cnt}笔",
            })
    ranked.sort(key=lambda x: x["potential_score"], reverse=True)
    return ranked[:8]


def get_market_buzz_and_vc(db):
    buzz_strings = []
    structured_news = []
    trending_symbols = []
    vc_entities = []
    value_leads_map = {}
    cat_stats = {}
    vc_sector_counts = {}

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if config.COINGECKO_API_KEY:
        headers["x-cg-demo-api-key"] = config.COINGECKO_API_KEY

    rss_urls = ["https://rss.panewslab.com/zh/tvsq/rss", "https://cointelegraph.com/rss"]
    existing_kws = [k.get("keyword", "") for k in (db.get("hot_keywords") or []) if isinstance(k, dict) and k.get("keyword")]

    with ThreadPoolExecutor(max_workers=7) as pool:
        f_x = pool.submit(x_signal_engine.collect_x_signals, existing_kws, False)
        f_trend = pool.submit(_fetch_cg_trending, headers)
        f_raises = pool.submit(_fetch_llama_raises, headers)
        f_tvl = pool.submit(_fetch_llama_protocols_and_categories, headers)
        f_fees = pool.submit(_fetch_llama_fees_leaders, headers)
        f_rss = [pool.submit(_fetch_rss, url, headers) for url in rss_urls]

        x_pack = f_x.result()
        x_hot = x_pack.get("x_hot_tokens") or []
        x_narrs = x_pack.get("x_narratives") or []
        if x_hot:
            top_x = [f"${t['symbol'] or t['contract'][:6]}({t['unique_authors']}源)" for t in x_hot[:6]]
            line = f"社交/全网热议飙升: {', '.join(top_x)}"
            buzz_strings.append(f"[全网热点共振] {line}")
            structured_news.append({"type": "社交热点", "title": line})
        for n in x_narrs[:3]:
            buzz_strings.append(f"[热点叙事] {n}")
            structured_news.append({"type": "热点叙事", "title": n})

        db["x_hot_tokens"] = x_hot
        db["x_narratives"] = x_narrs
        db["x_adapter_status"] = x_pack.get("adapter_status") or []
        db.setdefault("api_status", {})["x_radar"] = {
            "ok": len(x_hot) > 0,
            "msg": f"活跃({', '.join(x_pack.get('active_adapters') or ['纯链上模式'])}) | 捕获{len(x_hot)}个线索",
        }

        b, s, syms = f_trend.result()
        buzz_strings.extend(b)
        structured_news.extend(s)
        trending_symbols.extend(syms)

        b, s, vcs, vc_sec = f_raises.result()
        buzz_strings.extend(b)
        structured_news.extend(s)
        vc_entities.extend(vcs)
        vc_sector_counts = vc_sec

        b, s, tvl_leads, cat_stats = f_tvl.result()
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
            b, s = fut.result()
            buzz_strings.extend(b)
            structured_news.extend(s)

    potential_sectors = build_potential_sectors_quant(cat_stats, vc_sector_counts)
    db["vc_news"] = buzz_strings[:16]
    db["vc_And_news"] = structured_news[:16]
    db["trending_symbols"] = list(dict.fromkeys(trending_symbols))
    db["vc_entities"] = list(dict.fromkeys(vc_entities))
    db["value_protocol_leads"] = list(value_leads_map.values())[:28]
    db["potential_tracks"] = potential_sectors
    db.setdefault("api_status", {})["vc_media"] = {
        "ok": len(structured_news) > 0,
        "msg": f"正常 (捕获 {len(structured_news)} 条情报 / {len(value_leads_map)} 个真协议线索)",
    }
    return buzz_strings, potential_sectors


def run():
    log.info("执行 V10.1 Job1：真热点赛道 + 资金潜伏潜力赛道 + DeFiLlama 精确协议线索雷达...")
    db = migrate_db_to_v10(notifier.load_local_db())
    db.setdefault("api_status", {})

    cg_cats = get_active_sectors(db)
    buzz_list, potential_sectors = get_market_buzz_and_vc(db)

    cats_str = "\n".join([
        f"- ID: {c['id']} | 名称: {c['name']} | 24h涨幅: {float(c.get('market_cap_change_24h') or 0):.2f}% | 24h成交额: ${float(c.get('volume_24h') or 0)/1e6:.0f}M"
        for c in cg_cats[:10]
    ])
    pot_str = "\n".join([
        f"- 赛道: {p['name']} ({p['stage']}) | {p['reason']}"
        for p in potential_sectors[:6]
    ]) or "暂无显著 TVL 聚集赛道"
    buzz_str = "\n".join(buzz_list[:12])

    prompt = f"""你是专注链上中小市值协议的加密宏观与赛道猎手。
请基于【当前已爆发赛道(CoinGecko)】、【资金潜伏赛道(DeFiLlama TVL净流入+VC聚集)】与【实时情报】，输出严格 JSON：

【已爆发热点赛道候选】
{cats_str}

【链上资金潜伏的潜力赛道（TVL 7日净流入 + 一级VC融资）】
{pot_str}

【全网热搜、协议营收与融资快讯】
{buzz_str}

请严格返回 JSON：
{{
  "keywords": [
    {{"keyword": "ai agent", "heat": 95, "reason": "具体链上热词与催化方向"}}
  ],
  "hot_tracks": [
    {{"id": "真实赛道ID", "name": "热点赛道名", "source": "热点爆发", "change_24h": 6.5, "reason": "为什么是当前最强热点赛道"}}
  ],
  "potential_tracks": [
    {{"id": "潜力赛道ID", "name": "潜力赛道名", "source": "资金潜伏", "tvl_change_7d": 12.0, "reason": "为什么具备中周期价值埋伏潜力"}}
  ],
  "allocation_matrix": [
    {{
      "track": "赛道名",
      "trend_thesis": "一句话趋势推演",
      "leader": "链上中盘龙头协议方向",
      "dark_horse": "低估值高增长链上黑马协议方向",
      "ratio_hint": "价值协议 60% / 热点弹性 40%"
    }}
  ]
}}"""

    ai_keywords, ai_hot_tracks, ai_pot_tracks, allocation_matrix = [], [], [], []
    try:
        raw = llm_engine.ask_ai(prompt, role="macro_analyst", json_mode=True)
        parsed = llm_engine.extract_json(raw)
        if isinstance(parsed, dict):
            ai_keywords = parsed.get("keywords") or []
            ai_hot_tracks = parsed.get("hot_tracks") or parsed.get("tracks") or []
            ai_pot_tracks = parsed.get("potential_tracks") or []
            allocation_matrix = parsed.get("allocation_matrix") or []
            db["api_status"]["llm"] = {"ok": True, "msg": "正常 (多模型在线)"}
    except Exception as e:
        log.warning("Job1 LLM 推理异常: %s", e)

    if not ai_keywords:
        ai_keywords = [
            {"keyword": c["name"][:18], "word": c["name"][:18], "heat": 92 - i * 2, "reason": "板块量能放大，资金净流入"}
            for i, c in enumerate(cg_cats[:6])
        ]
    else:
        ai_keywords = [
            {
                "keyword": str(k.get("keyword") or k.get("word") or "defi"),
                "word": str(k.get("keyword") or k.get("word") or "defi"),
                "heat": int(k.get("heat") or 90),
                "reason": str(k.get("reason") or "链上资金升温"),
            }
            for k in ai_keywords if isinstance(k, dict)
        ]

    if not ai_hot_tracks:
        ai_hot_tracks = [
            {
                "id": c["id"],
                "name": c["name"],
                "source": "热点爆发",
                "change_24h": round(float(c.get("market_cap_change_24h") or 0), 2),
                "reason": "板块量价强势轮动",
            }
            for c in cg_cats[:5]
        ]

    if ai_pot_tracks:
        merged_pot = []
        for pt in ai_pot_tracks[:5]:
            if isinstance(pt, dict) and pt.get("name") and not is_cex_protocol(str(pt["name"])):
                merged_pot.append({
                    "id": str(pt.get("id") or pt["name"]).lower().replace(" ", "-"),
                    "name": str(pt["name"]),
                    "source": str(pt.get("source") or "资金潜伏"),
                    "stage": "资金潜伏",
                    "tvl_change_7d": round(float(pt.get("tvl_change_7d") or 0.0), 2),
                    "reason": str(pt.get("reason") or "TVL与VC资金持续流入"),
                })
        db["potential_tracks"] = merged_pot or potential_sectors

    if not allocation_matrix:
        allocation_matrix = [
            {
                "track": str(t.get("name") or t.get("id")),
                "trend_thesis": str(t.get("reason") or "资金面与链上活跃度共振"),
                "leader": f"{t.get('name', '该赛道')} 真实营收协议",
                "dark_horse": "低估值高TVL增速链上DEX中小市值协议",
                "ratio_hint": "价值协议 60% / 热点弹性 40%",
            }
            for t in (ai_hot_tracks[:2] + (db.get("potential_tracks") or [])[:2])
            if isinstance(t, dict)
        ]

    db["hot_keywords"] = ai_keywords
    db["keywords"] = ai_keywords
    db["hot_tracks"] = [t for t in ai_hot_tracks[:5] if isinstance(t, dict) and not is_cex_protocol(str(t.get("name") or ""))]
    db["allocation_matrix"] = allocation_matrix[:6]

    unified_tracks = []
    for pick in (db["hot_tracks"][:4] + (db.get("potential_tracks") or [])[:4]):
        if not isinstance(pick, dict):
            continue
        tid = str(pick.get("id") or pick.get("name") or "").strip()
        tname = str(pick.get("name") or tid).strip()
        if not tid or is_garbage_track(tid, tname) or is_cex_protocol(tname):
            continue
        tsource = str(pick.get("source") or "热点爆发")
        tchg = round(float(pick.get("change_24h") or pick.get("tvl_change_7d") or 0.0), 2)
        treason = str(pick.get("reason") or "资金持续流入")
        unified_tracks.append({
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
        })
        feishu_db.add_record(config.TABLE_ID_RADAR, {
            "赛道ID": tid,
            "赛道名称": tname,
            "发现来源": tsource,
            "24h涨幅(%)": tchg,
            "AI赛道简评": treason,
            "人工状态": "允许深挖",
        })

    db["tracks"] = unified_tracks[:8]
    bj_time = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    db["alert"] = {
        "title": "V10.1 双轨赛道与真协议线索雷达已更新",
        "content": f"热点赛道 {len(db['hot_tracks'])} 个 | 潜力赛道 {len(db['potential_tracks'])} 个 | 价值协议线索 {len(db.get('value_protocol_leads') or [])} 个",
        "time": bj_time,
    }
    notifier.save_local_db(db)
    notifier.build_dashboard(db["alert"]["title"], db["alert"]["content"])


if __name__ == "__main__":
    run()