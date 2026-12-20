# notifier.py - V10.0 专业深色金融终端（双轨独立进化 · 价值候选池状态机 · 实时漏斗透视 · 历史隔离归档）
import html
import json
import os
from datetime import datetime, timezone, timedelta

import config
from config import (
    FEISHU_APP_ID,
    FEISHU_DASHBOARD_URL,
    LLM_API_KEYS,
    TAVILY_API_KEY,
    COINGECKO_API_KEY,
    DEFAULT_EVOLUTION_STATE,
)
from feishu_db import FeishuDB
from logger import get_logger
import memory_store
from models import migrate_db_to_v10, normalize_project, normalize_watchlist_item

log = get_logger("notifier")
LOCAL_DB_PATH = config.LOCAL_DB_PATH
LATEST_ALERT_PATH = "docs/latest_alert.json"
TZ_BJ = timezone(timedelta(hours=8))


def _esc(val) -> str:
    return html.escape(str(val or ""), quote=True)


def _safe_url(url: str, fallback: str = "#") -> str:
    u = str(url or "").strip()
    if u.startswith(("https://", "http://")):
        return html.escape(u, quote=True)
    return fallback


def _fmt_price(val: float) -> str:
    try:
        v = float(val or 0.0)
    except Exception:
        return "$0.00"
    if v <= 0:
        return "$0.00"
    if v < 0.0001:
        return f"${v:.8f}"
    if v < 0.01:
        return f"${v:.6f}"
    if v < 10.0:
        return f"${v:.4f}"
    return f"${v:,.2f}"


def _fmt_usd_compact(val: float) -> str:
    try:
        v = float(val or 0.0)
    except Exception:
        return "$0"
    if v >= 1_000_000_000:
        return f"${v / 1e9:.2f}B"
    if v >= 1_000_000:
        return f"${v / 1e6:.2f}M"
    if v >= 1_000:
        return f"${v / 1e3:.1f}K"
    return f"${v:.0f}"


def _build_sparkline_svg(roi_history: list, current_roi: float) -> str:
    pts = [float(x) for x in (roi_history or []) if isinstance(x, (int, float))]
    if not pts:
        pts = [0.0, float(current_roi)]
    elif pts[0] != 0.0:
        pts = [0.0] + pts

    w, h = 86, 24
    mn, mx = min(pts), max(pts)
    span = max(mx - mn, 1.0)
    coords = []
    for idx, val in enumerate(pts):
        x = round(idx * (w / max(len(pts) - 1, 1)), 1)
        y = round(h - 3 - ((val - mn) / span) * (h - 6), 1)
        coords.append(f"{x},{y}")

    stroke = "#34d399" if pts[-1] >= 0 else "#fb7185"
    return (
        f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" class="inline-block align-middle shrink-0" aria-hidden="true">'
        f'<polyline fill="none" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" points="{" ".join(coords)}" />'
        f"</svg>"
    )


def load_local_db():
    if os.path.exists(LOCAL_DB_PATH):
        try:
            with open(LOCAL_DB_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return migrate_db_to_v10(data)
        except Exception as e:
            log.warning("读取本地数据库失败: %s", e)
    return migrate_db_to_v10({})


def save_local_db(data):
    os.makedirs("docs", exist_ok=True)
    data["updated_at"] = datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    with open(LOCAL_DB_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _normalize_news_items(local_data):
    raw_news = local_data.get("vc_And_news") or local_data.get("vc_news") or []
    normalized = []
    for item in raw_news:
        if isinstance(item, dict):
            normalized.append({
                "type": str(item.get("type", "情报")),
                "title": str(item.get("title", "")),
            })
        elif isinstance(item, str):
            if "TVL" in item or "营收" in item:
                tag = "💎 基本面"
            elif "融资" in item or "VC" in item:
                tag = "💰 VC融资"
            elif "热搜" in item:
                tag = "🔥 热搜"
            elif "社交" in item or "热点" in item:
                tag = "📡 社交"
            else:
                tag = "📰 快讯"
            normalized.append({"type": tag, "title": item})
    return normalized


def _render_funnel_steps(funnel: dict, lane: str) -> str:
    if not funnel:
        return '<div class="text-xs text-slate-400 py-2">本轮尚未生成筛选漏斗记录，等待定时任务运行。</div>'
    if lane == "hot":
        steps = [
            ("原始扫描", funnel.get("raw", 0), "text-slate-200"),
            ("黑名单/去重", funnel.get("blacklist_or_dup", 0), "text-slate-400"),
            ("市值/LP拦截", funnel.get("mc_liq", 0), "text-slate-400"),
            ("5m/1h买点拦", funnel.get("timing", 0), "text-amber-300"),
            ("合约审计拦", funnel.get("security", 0), "text-rose-300"),
            ("AI快审否决", funnel.get("ai_veto", 0), "text-rose-300"),
            ("最终入选", funnel.get("selected", 0), "text-emerald-300 font-bold"),
        ]
    else:
        steps = [
            ("候选池巡检", funnel.get("watchlist_checked", 0), "text-sky-300"),
            ("候选池晋级", funnel.get("watchlist_promoted", 0), "text-emerald-300 font-bold"),
            ("新协议扫描", funnel.get("raw", 0), "text-slate-200"),
            ("市值/池龄拦", funnel.get("mc_liq_age", 0), "text-slate-400"),
            ("基本面未过", funnel.get("fundamental_fail", 0), "text-amber-300"),
            ("3-Agent淘汰", funnel.get("deep_ai_fail", 0), "text-rose-300"),
            ("新入候选池", funnel.get("added_to_watchlist", 0), "text-amber-300 font-bold"),
            ("直推买点", funnel.get("direct_entry_ready", 0), "text-emerald-300 font-bold"),
        ]
    cells = "".join(
        f'<div class="px-2.5 py-2 rounded bg-[#070a0f] border border-slate-800/90 text-center">'
        f'<div class="text-[11px] text-slate-400">{_esc(lbl)}</div>'
        f'<div class="font-mono text-sm mt-0.5 {cls}">{int(val or 0)}</div></div>'
        for lbl, val, cls in steps
    )
    return f'<div class="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-2">{cells}</div>'


def _render_lane_evolution_card(lane_key: str, lane_data: dict, funnel: dict) -> str:
    is_hot = lane_key == "hot"
    title = "⚡ 极速热点轨 (Hot Pulse)" if is_hot else "🏛️ 价值协议轨 (Value Protocol)"
    sub = "m5/h1 放量加速度 · 真实买盘 · 分批移动止盈" if is_hot else "链上中小市值协议 · 3-Agent深评 · 候选池4H择时"
    accent_border = "border-t-2 border-t-amber-500/80" if is_hot else "border-t-2 border-t-sky-500/80"
    badge_cls = "bg-amber-500/15 text-amber-300 border-amber-500/40" if is_hot else "bg-sky-500/15 text-sky-300 border-sky-500/40"

    gen = int(lane_data.get("generation") or 1)
    closed_ever = int(lane_data.get("total_closed_ever") or 0)
    last_ev_closed = int(lane_data.get("last_evolved_total_closed") or 0)
    gate = config.MIN_NEW_CLOSED_FOR_EVOLVE if is_hot else config.MIN_NEW_CLOSED_VALUE_EVOLVE
    pending_for_next = max(0, closed_ever - last_ev_closed)

    wr = float(lane_data.get("win_rate_pct") or 0.0)
    mfe = float(lane_data.get("mfe_hit_rate_pct") or 0.0)
    cap = float(lane_data.get("profit_capture_ratio") or 0.0)
    exp = float(lane_data.get("expectancy_pct") or 0.0)
    payoff = float(lane_data.get("payoff_ratio") or 1.0)
    imm_sl = float(lane_data.get("immediate_sl_rate_pct") or 0.0)
    exp_cls = "text-emerald-400" if exp >= 0 else "text-rose-400"

    g = lane_data.get("guardrails") or {}
    ex = lane_data.get("exit_params") or {}
    if is_hot:
        param_pills = [
            f"市值 ${g.get('min_mc_wan', 8):.0f}W~${g.get('max_mc_wan', 500):.0f}W",
            f"5m加速 >= {g.get('min_vol_accel_5m', 1.4):.2f}x",
            f"1h买盘 >= {g.get('min_buy_ratio_1h', 54):.1f}%",
            f"均笔 >= ${g.get('min_avg_tx_usd_1h', 25):.0f}",
            f"分批 +{ex.get('partial_tp_trigger_pct', 40):.0f}% / 回撤 {ex.get('trailing_retrace_pct', 15):.0f}%",
            f"止损 {ex.get('hard_sl_pct', -18):.0f}% · {ex.get('max_hold_hours', 36):.0f}h",
        ]
    else:
        param_pills = [
            f"DEX协议 ${g.get('min_mc_wan', 50):.0f}W~${g.get('max_mc_wan', 8000):.0f}W",
            f"基本面 >= {g.get('min_fundamental_score', 65):.0f}",
            f"深评 >= {g.get('min_ai_score', 68):.0f}",
            f"分批 +{ex.get('partial_tp_trigger_pct', 50):.0f}% / 回撤 {ex.get('trailing_retrace_pct', 18):.0f}%",
            f"宽止损 {ex.get('hard_sl_pct', -25):.0f}% · {int(float(ex.get('max_hold_hours', 720))/24)}天",
        ]

    pills_html = "".join(
        f'<span class="font-mono text-[11px] px-2 py-0.5 rounded bg-[#090d14] border border-slate-800 text-slate-300">{_esc(t)}</span>'
        for t in param_pills
    )
    funnel_html = _render_funnel_steps(funnel, lane_key)
    reason = str(lane_data.get("evolution_reason") or "等待样本积累")
    last_at = str(lane_data.get("last_evolved_at") or "尚未触发")

    return f"""
    <div class="term-panel {accent_border} rounded-xl p-5 flex flex-col justify-between gap-4">
        <div>
            <div class="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-slate-800/80">
                <div>
                    <div class="flex items-center gap-2 flex-wrap">
                        <h3 class="text-sm font-bold text-slate-100">{_esc(title)}</h3>
                        <span class="font-mono text-[11px] px-2 py-0.5 rounded border font-semibold {badge_cls}">GEN #{gen}</span>
                    </div>
                    <p class="text-xs text-slate-400 mt-0.5">{_esc(sub)}</p>
                </div>
                <div class="text-right font-mono text-[11px] text-slate-400">
                    <div>账本累计 <strong class="text-slate-100">{closed_ever}</strong> 笔</div>
                    <div>距下代进化 <span class="text-slate-200">{pending_for_next}/{gate}</span></div>
                </div>
            </div>

            <div class="grid grid-cols-3 sm:grid-cols-6 gap-2 mt-3.5 font-mono">
                <div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90">
                    <div class="text-[11px] text-slate-400 font-sans">实盘胜率</div>
                    <div class="text-sm font-bold text-slate-100 mt-0.5">{wr:.1f}%</div>
                </div>
                <div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90">
                    <div class="text-[11px] text-slate-400 font-sans">选币MFE</div>
                    <div class="text-sm font-bold text-sky-300 mt-0.5">{mfe:.1f}%</div>
                </div>
                <div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90">
                    <div class="text-[11px] text-slate-400 font-sans">利润捕获</div>
                    <div class="text-sm font-bold text-emerald-300 mt-0.5">{cap:.1f}%</div>
                </div>
                <div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90">
                    <div class="text-[11px] text-slate-400 font-sans">单笔期望</div>
                    <div class="text-sm font-bold {exp_cls} mt-0.5">{exp:+.1f}%</div>
                </div>
                <div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90">
                    <div class="text-[11px] text-slate-400 font-sans">盈亏比</div>
                    <div class="text-sm font-bold text-amber-300 mt-0.5">{payoff:.2f}</div>
                </div>
                <div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90">
                    <div class="text-[11px] text-slate-400 font-sans">即刻打损</div>
                    <div class="text-sm font-bold {"text-rose-400" if imm_sl >= 35 else "text-slate-200"} mt-0.5">{imm_sl:.0f}%</div>
                </div>
            </div>

            <div class="flex flex-wrap gap-1.5 mt-3">{pills_html}</div>

            <div class="mt-3 p-3 rounded-lg bg-[#090d14] border border-slate-800/80 text-xs leading-relaxed">
                <div class="flex items-center justify-between text-[11px] text-slate-400 mb-1">
                    <span class="font-semibold text-slate-300">最新进化归因</span>
                    <span class="font-mono">{_esc(last_at)}</span>
                </div>
                <p class="text-slate-300">{_esc(reason)}</p>
            </div>
        </div>

        <details class="rounded-lg bg-[#090d14] border border-slate-800/90 px-3 py-2">
            <summary class="cursor-pointer text-xs text-slate-300 hover:text-slate-100 font-medium flex items-center justify-between select-none">
                <span>🔍 查看本轮筛选漏斗诊断（透明排障）</span>
                <span class="font-mono text-[11px] text-slate-400">展开 ▾</span>
            </summary>
            {funnel_html}
        </details>
    </div>
    """


def _render_watchlist_card(w: dict) -> str:
    state = w["state"]
    if state == "WATCHING":
        st_badge = '<span class="font-mono text-[11px] px-2 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/40">⏳ 观察等待买点</span>'
        border_cls = "border-l-2 border-l-amber-400/80"
    elif state == "ENTRY_READY":
        st_badge = '<span class="font-mono text-[11px] px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/40">🎯 买点已触发</span>'
        border_cls = "border-l-2 border-l-emerald-400/80"
    else:
        st_badge = f'<span class="font-mono text-[11px] px-2 py-0.5 rounded bg-rose-500/15 text-rose-300 border border-rose-500/40">✕ {_esc(state)}</span>'
        border_cls = "border-l-2 border-l-rose-500/60 opacity-80"

    zone = w.get("target_entry_zone") or {}
    pb_lo = float(zone.get("pullback_low") or 0.0)
    pb_hi = float(zone.get("pullback_high") or 0.0)
    brk = float(zone.get("breakout_above") or 0.0)
    inv = float(zone.get("invalidation_below") or 0.0)
    cur_p = float(w.get("price") or 0.0)

    kline = w.get("kline_snapshot") or {}
    rsi_txt = f"RSI {float(kline['rsi14']):.0f}" if "rsi14" in kline else "DEX结构监控"
    ema_txt = f"距EMA20 {float(kline['dist_ema20_pct']):+.1f}%" if "dist_ema20_pct" in kline else f"24h {float(w.get('chg_24h', 0)):+.1f}%"

    dist_pb_txt = ""
    if cur_p > 0 and pb_hi > 0:
        pct_to_zone = round(((pb_hi - cur_p) / cur_p) * 100.0, 1)
        dist_pb_txt = f"({pct_to_zone:+.1f}%)"

    de = w.get("deep_eval") or {}
    verdict = str(de.get("verdict") or "潜力价值协议")
    moat = str(de.get("moat_summary") or w.get("report") or "")
    val_comment = str(de.get("valuation_comment") or "")
    risks = de.get("risk_flags") or []
    risk_pills = "".join(
        f'<span class="text-[11px] px-2 py-0.5 rounded bg-rose-500/10 text-rose-300 border border-rose-500/30">⚠ {_esc(r)}</span>'
        for r in risks[:3]
    )

    status_banner = ""
    if state == "WATCHING":
        status_banner = f'<div class="text-xs text-amber-200 bg-amber-500/10 border border-amber-500/30 rounded-lg px-3 py-2"><strong>等待信号：</strong>{_esc(w.get("wait_reason"))}</div>'
    elif state == "ENTRY_READY":
        status_banner = f'<div class="text-xs text-emerald-200 bg-emerald-500/10 border border-emerald-500/30 rounded-lg px-3 py-2"><strong>触发买点：</strong>{_esc(w.get("entry_signal_label") or "已满足4H买点条件并推入今日买点池")}</div>'
    else:
        status_banner = f'<div class="text-xs text-rose-200 bg-rose-500/10 border border-rose-500/30 rounded-lg px-3 py-2"><strong>移出原因：</strong>{_esc(w.get("invalidate_reason") or "已失效/到期")}</div>'

    dex_url = _safe_url(w.get("dex_url"))
    contract = w.get("contract") or ""
    short_ca = f"{contract[:6]}...{contract[-4:]}" if len(contract) > 12 else contract
    copy_btn_html = (
        f'<button type="button" data-ca="{_esc(contract)}" onclick="copyCA(this.dataset.ca, this)" '
        'class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition '
        'focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400" '
        f'title="{_esc(contract)}">复制CA</button>'
        if contract else ""
    )

    return f"""
    <article class="wl-card term-panel {border_cls} rounded-xl p-4 flex flex-col justify-between gap-3" data-wl-state="{_esc(state)}">
        <div class="space-y-3">
            <div class="flex items-start justify-between gap-3">
                <div class="min-w-0">
                    <div class="flex items-center gap-2 flex-wrap">
                        <span class="font-mono text-base font-bold text-slate-100">${_esc(w['symbol'])}</span>
                        <span class="font-mono text-[11px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-200 border border-slate-700">{_esc(w['chain'].upper())}</span>
                        {st_badge}
                        <span class="text-[11px] px-2 py-0.5 rounded bg-sky-500/10 text-sky-300 border border-sky-500/30">{_esc(verdict)}</span>
                    </div>
                    <div class="text-xs text-slate-400 mt-1 flex items-center gap-2 flex-wrap">
                        <span class="text-slate-200 font-medium">{_esc(w['name'])}</span>
                        <span>·</span>
                        <span>{_esc(w['track'])}</span>
                        <span>·</span>
                        <span class="font-mono text-slate-300">{_esc(rsi_txt)} | {_esc(ema_txt)}</span>
                    </div>
                </div>
                <div class="text-right shrink-0 font-mono">
                    <div class="text-xs text-sky-300 font-bold">基本面 {w['fundamental_score']:.0f}</div>
                    <div class="text-[11px] text-emerald-300">深评 {w['ai_score']:.0f}</div>
                </div>
            </div>

            <!-- 买点目标价位坐标 -->
            <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90 font-mono text-xs">
                <div>
                    <span class="block font-sans text-[11px] text-slate-400">当前现价</span>
                    <span class="text-slate-100 font-bold">{_fmt_price(cur_p)}</span>
                </div>
                <div>
                    <span class="block font-sans text-[11px] text-emerald-400">目标回踩击球区</span>
                    <span class="text-emerald-300 font-semibold">{_fmt_price(pb_lo)}~{_fmt_price(pb_hi)} <span class="text-[10px] text-slate-400">{_esc(dist_pb_txt)}</span></span>
                </div>
                <div>
                    <span class="block font-sans text-[11px] text-sky-400">右侧放量突破位</span>
                    <span class="text-sky-300 font-semibold">{_fmt_price(brk)}</span>
                </div>
                <div>
                    <span class="block font-sans text-[11px] text-rose-400">结构失效位</span>
                    <span class="text-rose-300">{_fmt_price(inv)}</span>
                </div>
            </div>

            <!-- 基本面硬数据 -->
            <div class="grid grid-cols-4 gap-2 text-xs font-mono text-slate-300 px-1">
                <div><span class="text-[11px] text-slate-400 font-sans block">市值 / LP</span>${w['mc_wan']:.0f}W / ${w['liq_wan']:.0f}W</div>
                <div><span class="text-[11px] text-slate-400 font-sans block">TVL (7d)</span>{_fmt_usd_compact(w['tvl_usd'])} <span class="{"text-emerald-400" if w['tvl_change_7d'] >= 0 else "text-rose-400"}">({w['tvl_change_7d']:+.0f}%)</span></div>
                <div><span class="text-[11px] text-slate-400 font-sans block">24h协议营收</span>{_fmt_usd_compact(w['protocol_fees_24h'])}</div>
                <div><span class="text-[11px] text-slate-400 font-sans block">MC/TVL · P/S</span>{w['mc_to_tvl']:.2f} · {w['ps_ratio']:.1f}x</div>
            </div>

            {status_banner}

            <details class="rounded-lg bg-[#090d14] border border-slate-800/80 px-3 py-2 text-xs">
                <summary class="cursor-pointer text-slate-300 hover:text-slate-100 font-medium select-none">展开 3-Agent 深度基本面评估与排雷 ▾</summary>
                <div class="mt-2 space-y-1.5 text-slate-300 leading-relaxed">
                    <div><span class="text-sky-300 font-semibold">护城河：</span>{_esc(moat)}</div>
                    {f'<div><span class="text-emerald-300 font-semibold">估值判断：</span>{_esc(val_comment)}</div>' if val_comment else ''}
                    {f'<div><span class="text-slate-400 font-semibold">投研结论：</span>{_esc(w.get("report"))}</div>' if w.get("report") else ''}
                    {f'<div class="flex flex-wrap gap-1.5 pt-1">{risk_pills}</div>' if risk_pills else ''}
                </div>
            </details>
        </div>

        <div class="pt-2.5 border-t border-slate-800/80 flex items-center justify-between gap-2 text-[11px] text-slate-400 font-mono">
            <span>入池 {_esc(w['added_at'])} · 巡检 {w['check_count']}次 · 过期 {_esc(w['expires_at'][:10])}</span>
            <div class="flex items-center gap-1.5">
                {copy_btn_html}
                <a href="{dex_url}" target="_blank" rel="noopener noreferrer" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-emerald-300 border border-slate-700 transition">DEX ↗</a>
            </div>
        </div>
    </article>
    """


def _render_project_card(p: dict, now_str: str) -> str:
    lane = p["track_lane"]
    is_value = lane == "value"
    promoted = bool(p.get("promoted_from_watchlist"))

    score = p["score"]
    score_cls = (
        "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
        if score >= 80
        else "bg-sky-500/15 text-sky-300 border-sky-500/40"
    )
    lane_border = "border-l-2 border-l-sky-400" if is_value else "border-l-2 border-l-amber-400"
    lane_badge = (
        '<span class="text-[11px] px-2 py-0.5 rounded border bg-sky-500/15 text-sky-300 border-sky-500/40 font-medium">🏛️ 价值买点</span>'
        if is_value
        else '<span class="text-[11px] px-2 py-0.5 rounded border bg-amber-500/15 text-amber-300 border-amber-500/40 font-medium">⚡ 热点脉冲</span>'
    )
    promo_badge = (
        '<span class="text-[11px] px-2 py-0.5 rounded border bg-emerald-500/15 text-emerald-300 border-emerald-500/40 font-medium">🎯 候选池晋级</span>'
        if promoted
        else ""
    )
    partial_badge = (
        '<span class="text-[11px] px-2 py-0.5 rounded border bg-emerald-500/10 text-emerald-300 border-emerald-500/30">已止盈半仓</span>'
        if p.get("partial_tp_taken")
        else ""
    )

    eff_roi = float(p.get("effective_roi_pct") or 0.0)
    roi_cls = "text-emerald-400" if eff_roi >= 0 else "text-rose-400"
    roi_chip = (
        f'<span class="font-mono text-[11px] px-2 py-0.5 rounded border border-slate-700 bg-[#090d14] {roi_cls}">综合 {eff_roi:+.1f}%</span>'
        if eff_roi != 0
        else ""
    )

    chain = p["chain"].upper()
    contract = p["contract"]
    short_ca = f"{contract[:6]}...{contract[-4:]}" if len(contract) > 12 else contract
    symbol_clean = p["symbol"]

    dex_url = _safe_url(p["dex_url"], f"https://dexscreener.com/search?q={_esc(symbol_clean)}")
    cg_id = p.get("coingecko_id") or p.get("id") or ""
    cg_url = _safe_url(
        f"https://www.coingecko.com/en/coins/{cg_id}"
        if cg_id and not str(cg_id).startswith("dex_")
        else f"https://www.coingecko.com/en/search?query={symbol_clean}"
    )
    x_url = _safe_url(f"https://x.com/search?q=%24{symbol_clean}&src=typed_query&f=live")

    if is_value:
        metrics_grid = f"""
        <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5 py-2.5 px-3 rounded-lg bg-[#090d14] border border-slate-800/90 text-xs font-mono mb-3">
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">触发买点价</span>
                <span class="text-slate-100 font-semibold">{_fmt_price(p['price'])}</span>
            </div>
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">TVL (7d)</span>
                <span class="text-slate-100 font-semibold">{_fmt_usd_compact(p['tvl_usd'])} <span class="{"text-emerald-400" if p['tvl_change_7d'] >= 0 else "text-rose-400"}">{p['tvl_change_7d']:+.0f}%</span></span>
            </div>
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">24h营收 / P/S</span>
                <span class="text-sky-300 font-semibold">{_fmt_usd_compact(p['protocol_fees_24h'])} <span class="text-slate-400">({p['ps_ratio']:.1f}x)</span></span>
            </div>
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">市值 / LP</span>
                <span class="text-slate-200 font-semibold">${p['mc_wan']:.0f}W <span class="text-slate-400">/ ${p['liq_wan']:.0f}W</span></span>
            </div>
        </div>
        """
    else:
        c5_cls = "text-emerald-400" if p["chg_5m"] >= 0 else "text-rose-400"
        c1_cls = "text-emerald-400" if p["chg_1h"] >= 0 else "text-rose-400"
        metrics_grid = f"""
        <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5 py-2.5 px-3 rounded-lg bg-[#090d14] border border-slate-800/90 text-xs font-mono mb-3">
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">信号参考价</span>
                <span class="text-slate-100 font-semibold">{_fmt_price(p['price'])}</span>
            </div>
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">5m放量加速</span>
                <span class="text-amber-300 font-bold">{p['vol_accel_5m']:.2f}x <span class="text-slate-400 font-normal">({_fmt_usd_compact(p['vol_1h'])}/h)</span></span>
            </div>
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">1h买盘 / 均笔</span>
                <span class="text-emerald-300 font-semibold">{p['buy_ratio_1h']:.1f}% <span class="text-slate-400">/ ${p['avg_tx_usd_1h']:.0f}</span></span>
            </div>
            <div>
                <span class="text-[11px] text-slate-400 font-sans block">5m / 1h · 市值</span>
                <span><span class="{c5_cls}">{p['chg_5m']:+.1f}%</span>/<span class="{c1_cls}">{p['chg_1h']:+.1f}%</span> · ${p['mc_wan']:.0f}W</span>
            </div>
        </div>
        """

    de = p.get("deep_eval") or {}
    deep_block = ""
    if is_value and (de.get("moat_summary") or de.get("valuation_comment")):
        deep_block = (
            f'<div class="text-[11px] text-slate-300 mt-2 pt-2 border-t border-slate-800/80 space-y-1">'
            f'<div><span class="text-sky-300 font-semibold">护城河：</span>{_esc(de.get("moat_summary"))}</div>'
            f'<div><span class="text-emerald-300 font-semibold">估值：</span>{_esc(de.get("valuation_comment"))}</div>'
            f'</div>'
        )

    search_blob = f"{symbol_clean} {p['name']} {p['track']} {chain}".lower()
    copy_btn_html = (
        f'<button type="button" data-ca="{_esc(contract)}" onclick="copyCA(this.dataset.ca, this)" '
        'class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition '
        'focus-visible:outline focus-visible:outline-2 focus-visible:outline-emerald-400" '
        f'title="{_esc(contract)}">复制CA</button>'
        if contract else ""
    )
    return f"""
    <article class="project-card term-panel {lane_border} rounded-xl p-5 flex flex-col justify-between transition hover:border-slate-600"
             data-lane="{_esc(lane)}" data-promoted="{'1' if promoted else '0'}" data-search="{_esc(search_blob)}">
        <div>
            <div class="flex items-start justify-between gap-3 mb-3">
                <div class="min-w-0">
                    <div class="flex items-center gap-2 flex-wrap">
                        <span class="text-lg font-bold text-slate-100 tracking-tight font-mono">${_esc(symbol_clean)}</span>
                        <span class="text-[11px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-200 border border-slate-700">{_esc(chain)}</span>
                        {lane_badge}
                        {promo_badge}
                        {partial_badge}
                        {roi_chip}
                    </div>
                    <div class="flex items-center gap-2 mt-1.5 text-xs text-slate-400 flex-wrap">
                        <span class="text-slate-200 font-medium">{_esc(p['name'])}</span>
                        <span>·</span>
                        <span>{_esc(p['track'])}</span>
                        <span>·</span>
                        <span class="text-emerald-400 font-medium">{_esc(p['entry_timing'])}</span>
                        <span>·</span>
                        <span>{_esc(p['age_label'])}</span>
                    </div>
                </div>
                <div class="text-right shrink-0">
                    <div class="font-mono text-sm font-bold px-2.5 py-1 rounded-lg border {score_cls}">{score:.1f}</div>
                    <div class="text-[11px] text-slate-400 mt-1">{_esc(p['position_tier'])}</div>
                </div>
            </div>

            {metrics_grid}

            <div class="text-xs text-slate-200 bg-[#090d14] rounded-lg p-3 border border-slate-800/80 leading-relaxed mb-2">
                <div class="text-[11px] text-amber-300 font-medium mb-1">催化逻辑：{_esc(p['catalyst'] or '链上资金与买点共振')}</div>
                <div class="text-slate-300">{_esc(p['report'])}</div>
                {deep_block}
            </div>
        </div>

        <div class="pt-2.5 border-t border-slate-800/80 flex items-center justify-between gap-2 text-[11px] text-slate-400">
            <div class="flex items-center gap-2 font-mono min-w-0 truncate">
                <span>{_esc(p['found_at'] or now_str[:16])}</span>
                {f'<span class="text-slate-600">|</span><span title="{_esc(contract)}">{_esc(short_ca)}</span>' if short_ca else ''}
            </div>
            <div class="flex items-center gap-1.5 shrink-0">
                {copy_btn_html}
                <a href="{dex_url}" target="_blank" rel="noopener noreferrer" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-emerald-300 border border-slate-700 transition">DEX ↗</a>
                <a href="{x_url}" target="_blank" rel="noopener noreferrer" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-sky-300 border border-slate-700 transition">𝕏 ↗</a>
                <a href="{cg_url}" target="_blank" rel="noopener noreferrer" class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700 transition">CG ↗</a>
            </div>
        </div>
    </article>
    """


def _render_history_archive(history_by_date: dict, empty_msg: str, table_prefix: str = "v10") -> str:
    if not history_by_date:
        return f'<div class="term-panel rounded-xl p-6 text-center text-xs text-slate-400">{_esc(empty_msg)}</div>'

    blocks = []
    for date_str in sorted(history_by_date.keys(), reverse=True):
        items = history_by_date[date_str]
        rois = [p["effective_roi_pct"] for p in items]
        avg_roi = round(sum(rois) / len(rois), 1) if rois else 0.0
        wins = sum(1 for r in rois if r >= 5.0)
        win_rate = round((wins / len(rois)) * 100.0, 1) if rois else 0.0
        avg_cls = "text-emerald-400" if avg_roi >= 0 else "text-rose-400"

        rows_html = ""
        for p in items:
            roi = p["effective_roi_pct"]
            peak_roi = p["peak_roi_pct"]
            dd = p["max_drawdown_pct"]
            roi_cls = "text-emerald-400" if roi >= 0 else "text-rose-400"
            spark_svg = _build_sparkline_svg(p.get("roi_history", []), roi)
            trend_st = p.get("trend_status", "待跟踪")
            if any(k in trend_st for k in ("主升", "走强", "反弹", "止盈")):
                st_cls = "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
            elif any(k in trend_st for k in ("回撤", "止损")):
                st_cls = "bg-rose-500/15 text-rose-300 border-rose-500/40"
            else:
                st_cls = "bg-slate-800 text-slate-300 border-slate-700"

            lane = p["track_lane"]
            lane_pill = (
                '<span class="text-[10px] px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300 border border-sky-500/30">价值</span>'
                if lane == "value"
                else '<span class="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 border border-amber-500/30">热点</span>'
            )
            dex_url = _safe_url(p["dex_url"])
            rows_html += f"""
            <tr class="hist-row-{_esc(table_prefix)} border-t border-slate-800/80 hover:bg-slate-800/30 transition" data-lane="{_esc(lane)}">
                <td class="py-2.5 px-3">
                    <div class="flex items-center gap-1.5 flex-wrap">
                        <span class="font-mono font-bold text-slate-100">${_esc(p['symbol'])}</span>
                        {lane_pill}
                        <span class="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">{_esc(p['chain'].upper())}</span>
                    </div>
                    <div class="text-[11px] text-slate-400 truncate max-w-[190px]">{_esc(p['track'])} · ${_esc(round(p['mc_wan'], 1))}W</div>
                </td>
                <td class="py-2.5 px-3 font-mono font-bold text-sky-300">{p['score']:.1f}</td>
                <td class="py-2.5 px-3 font-mono text-xs">
                    <div class="text-slate-400">{_fmt_price(p['recommended_price'] or p['price'])}</div>
                    <div class="text-slate-200">→ {_fmt_price(p['live_price'])}</div>
                </td>
                <td class="py-2.5 px-3">
                    <div class="flex items-center gap-2">
                        {spark_svg}
                        <span class="text-[11px] px-2 py-0.5 rounded border {st_cls}">{_esc(trend_st)}</span>
                    </div>
                </td>
                <td class="py-2.5 px-3 font-mono text-xs">
                    <div class="font-bold {roi_cls}">{roi:+.1f}%</div>
                    <div class="text-[11px] text-slate-400">峰 {peak_roi:+.1f}% / 撤 {dd:+.1f}%</div>
                </td>
                <td class="py-2.5 px-3 text-right">
                    <a href="{dex_url}" target="_blank" rel="noopener noreferrer" class="text-xs px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-emerald-300 border border-slate-700 transition">K线 ↗</a>
                </td>
            </tr>
            """

        blocks.append(f"""
        <details class="history-day term-panel rounded-xl overflow-hidden group">
            <summary class="cursor-pointer list-none px-4 py-3 flex flex-wrap items-center justify-between gap-3 hover:bg-slate-800/30 transition select-none">
                <div class="flex items-center gap-3">
                    <span class="font-mono text-sm font-bold text-slate-100">{_esc(date_str)}</span>
                    <span class="text-xs px-2 py-0.5 rounded bg-slate-800 text-slate-200 border border-slate-700">{len(items)} 笔</span>
                </div>
                <div class="flex items-center gap-4 text-xs font-mono">
                    <span class="text-slate-400">胜率 <strong class="text-slate-100">{win_rate:.1f}%</strong></span>
                    <span class="text-slate-400">均益 <strong class="{avg_cls}">{avg_roi:+.1f}%</strong></span>
                    <span class="text-slate-400 group-open:rotate-180 transition-transform">▾</span>
                </div>
            </summary>
            <div class="border-t border-slate-800/80 overflow-x-auto bg-[#090d14]">
                <table class="w-full text-left text-xs">
                    <thead class="text-[11px] text-slate-400 uppercase bg-[#0b1019]">
                        <tr>
                            <th class="py-2 px-3 font-medium">标的 / 轨道 / 市值</th>
                            <th class="py-2 px-3 font-medium">评分</th>
                            <th class="py-2 px-3 font-medium">推荐价 → 现价</th>
                            <th class="py-2 px-3 font-medium">走势与状态</th>
                            <th class="py-2 px-3 font-medium">综合盈亏 / 极值</th>
                            <th class="py-2 px-3 font-medium text-right">详情</th>
                        </tr>
                    </thead>
                    <tbody>{rows_html}</tbody>
                </table>
            </div>
        </details>
        """)
    return "\n".join(blocks)


def _group_by_date(items: list) -> dict:
    grouped = {}
    for p in items:
        d_str = (p.get("found_at") or "")[:10]
        bucket = d_str if len(d_str) == 10 else "早期归档"
        grouped.setdefault(bucket, []).append(p)
    return grouped


def build_dashboard(latest_alert_title="", latest_alert_md=""):
    log.info("正在构建 V10.0 专业深色金融投研终端 (docs/index.html)...")
    local_data = load_local_db()
    mem = memory_store.load_memory()
    feishu_ok = False

    if FEISHU_APP_ID:
        try:
            db = FeishuDB()
            if db.token:
                feishu_ok = True
        except Exception as e:
            log.warning("飞书状态检查异常: %s", e)

    now_bj = datetime.now(TZ_BJ)
    today_str = now_bj.strftime("%Y-%m-%d")
    now_str = local_data.get("updated_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S (UTC+8)")

    evo = local_data.get("evolution_state") or DEFAULT_EVOLUTION_STATE
    lanes = evo.get("lanes") or DEFAULT_EVOLUTION_STATE["lanes"]
    hot_lane = lanes.get("hot") or DEFAULT_EVOLUTION_STATE["lanes"]["hot"]
    value_lane = lanes.get("value") or DEFAULT_EVOLUTION_STATE["lanes"]["value"]
    funnel_all = local_data.get("funnel_stats") or {}
    tactical_rules = evo.get("tactical_rules") or DEFAULT_EVOLUTION_STATE["tactical_rules"]

    hot_keywords = local_data.get("hot_keywords") or local_data.get("keywords") or []
    hot_tracks = local_data.get("hot_tracks") or local_data.get("tracks") or []
    potential_tracks = local_data.get("potential_tracks") or []
    allocation_matrix = local_data.get("allocation_matrix") or []
    vc_and_news = _normalize_news_items(local_data)

    all_projects = [normalize_project(p) for p in (local_data.get("projects") or [])]
    archived_legacy = [normalize_project(p) for p in (local_data.get("archived_projects") or [])]
    watchlist_items = [normalize_watchlist_item(w) for w in (local_data.get("watchlist_value") or [])]

    today_projects = []
    v10_history_items = []
    for p in all_projects:
        if (p.get("found_at") or "")[:10] == today_str:
            today_projects.append(p)
        else:
            v10_history_items.append(p)

    v10_history_by_date = _group_by_date(v10_history_items)
    legacy_history_by_date = _group_by_date(archived_legacy)

    wl_watching_cnt = sum(1 for w in watchlist_items if w["state"] == "WATCHING")
    wl_ready_cnt = sum(1 for w in watchlist_items if w["state"] == "ENTRY_READY")
    wl_inv_cnt = sum(1 for w in watchlist_items if w["state"] in ("INVALIDATED", "EXPIRED"))

    today_hot_cnt = sum(1 for p in today_projects if p["track_lane"] == "hot")
    today_val_cnt = sum(1 for p in today_projects if p["track_lane"] == "value")
    today_promo_cnt = sum(1 for p in today_projects if p.get("promoted_from_watchlist"))

    alert_payload = local_data.get("alert") or {}
    if latest_alert_title or latest_alert_md:
        alert_payload = {
            "title": latest_alert_title or alert_payload.get("title", "V10状态同步"),
            "content": latest_alert_md or alert_payload.get("content", ""),
            "time": now_str,
            "today_count": len(today_projects),
            "watchlist_watching": wl_watching_cnt,
            "history_count": len(v10_history_items),
            "legacy_archived_count": len(archived_legacy),
        }
    os.makedirs("docs", exist_ok=True)
    with open(LATEST_ALERT_PATH, "w", encoding="utf-8") as f:
        json.dump(alert_payload, f, ensure_ascii=False, indent=2)

    any_llm = any(bool(v) for v in LLM_API_KEYS.values())
    engine_pills = [
        ("多模型AI", any_llm),
        ("Tavily/CG", bool(TAVILY_API_KEY or COINGECKO_API_KEY)),
        ("单调账本V10", True),
        ("飞书同步" if feishu_ok else "GitHub闭环", True),
    ]
    pills_html = "".join(
        f'<span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[11px] bg-[#0d131d] border border-slate-800 text-slate-200">'
        f'<span class="w-1.5 h-1.5 rounded-full {"bg-emerald-400" if ok else "bg-amber-400"}"></span>{_esc(name)}</span>'
        for name, ok in engine_pills
    )

    hot_evo_card = _render_lane_evolution_card("hot", hot_lane, funnel_all.get("hot") or {})
    val_evo_card = _render_lane_evolution_card("value", value_lane, funnel_all.get("value") or {})

    rules_html = "".join(
        f'<li class="text-xs text-slate-200 flex items-start gap-2 leading-relaxed"><span class="text-emerald-400 font-mono shrink-0">›</span><span>{_esc(r)}</span></li>'
        for r in tactical_rules[:4]
    )

    active_pbs = [pb for pb in (mem.get("playbooks") or []) if pb.get("active", True)]
    if active_pbs:
        pb_html = "".join(
            f'<div class="flex items-center justify-between gap-2 py-1.5 border-b border-slate-800/70 last:border-0 text-xs">'
            f'<div class="min-w-0 truncate"><span class="font-mono text-[10px] px-1.5 py-0.5 rounded mr-1.5 {"bg-emerald-500/15 text-emerald-300" if pb.get("mode") == "offense" else "bg-rose-500/15 text-rose-300"}">{_esc(pb.get("mode"))}</span>'
            f'<span class="text-slate-200 font-medium">{_esc(pb.get("title"))}</span></div>'
            f'<span class="font-mono text-[11px] text-slate-400 shrink-0">{int(pb.get("hits", 0))}命中 · {int(float(pb.get("win_rate", 0.5))*100)}%胜率</span></div>'
            for pb in active_pbs[:5]
        )
    else:
        pb_html = '<div class="text-xs text-slate-400">暂无已激活的 Playbook，通过反事实影子回测的规则将自动展示于此。</div>'

    if watchlist_items:
        wl_cards_html = "\n".join(_render_watchlist_card(w) for w in watchlist_items)
    else:
        wl_cards_html = """
        <div class="col-span-full term-panel rounded-xl p-8 text-center">
            <div class="text-sm font-semibold text-slate-200 mb-1">价值协议候选池当前为空</div>
            <div class="text-xs text-slate-400 max-w-xl mx-auto leading-relaxed">
                当 <span class="font-mono text-sky-300">value</span> 或 <span class="font-mono text-sky-300">project</span> 任务发掘出通过 DeFiLlama/CoinGecko 基本面硬门槛与 3-Agent 深度评估的链上中小市值协议，且当前 4H 结构尚处于过热/整理期时，标的会自动进入此候选池持续盯盘等待回踩或突破买点。
            </div>
        </div>
        """

    if today_projects:
        today_cards_html = "\n".join(_render_project_card(p, now_str) for p in today_projects)
    else:
        today_cards_html = f"""
        <div class="col-span-full term-panel rounded-xl p-8 text-center">
            <div class="text-sm font-semibold text-slate-200 mb-1">今日 ({_esc(today_str)}) 暂未触发满足 V10.0 双轨买点的标的</div>
            <div class="text-xs text-slate-400">系统宁缺毋滥，可通过上方「本轮筛选漏斗诊断」查看各闸门拦截明细；优质价值协议若买点未到将优先进入上方候选池等待。</div>
        </div>
        """

    hot_tracks_html = "".join(
        f'<div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90 flex items-center justify-between gap-2 text-xs">'
        f'<div class="min-w-0"><div class="text-slate-100 font-medium truncate">{_esc(t.get("name") or t.get("赛道名称"))}</div>'
        f'<div class="text-[11px] text-slate-400 truncate">{_esc(t.get("reason") or t.get("AI赛道简评") or "")}</div></div>'
        f'<span class="font-mono font-semibold shrink-0 {"text-emerald-400" if float(t.get("change_24h") or 0) >= 0 else "text-rose-400"}">{float(t.get("change_24h") or 0):+.1f}%</span></div>'
        for t in hot_tracks[:5]
    ) or '<div class="text-xs text-slate-400">等待赛道雷达扫描...</div>'

    pot_tracks_html = "".join(
        f'<div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90 text-xs">'
        f'<div class="flex items-center justify-between gap-2">'
        f'<span class="text-slate-100 font-medium truncate">{_esc(pt.get("name"))}</span>'
        f'<span class="font-mono text-[11px] px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-300 border border-sky-500/30 shrink-0">TVL 7d {float(pt.get("tvl_change_7d") or 0):+.1f}%</span></div>'
        f'<div class="text-[11px] text-slate-400 mt-1 leading-snug">{_esc(pt.get("reason") or "")}</div></div>'
        for pt in potential_tracks[:5]
    ) or '<div class="text-xs text-slate-400">等待 DeFiLlama TVL 净流入与 VC 聚集扫描...</div>'

    kw_html = "".join(
        f'<span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs bg-[#090d14] border border-slate-800 text-slate-200">'
        f'<span class="font-mono text-[11px] text-amber-300 font-semibold">{int(kw.get("heat", 85) or 85)}</span>{_esc(kw.get("keyword") or kw.get("word") or "")}</span>'
        for kw in hot_keywords[:8]
    ) or '<span class="text-xs text-slate-400">等待热点词提炼...</span>'

    alloc_html = "".join(
        f'<div class="p-2.5 rounded-lg bg-[#090d14] border border-slate-800/90 text-xs">'
        f'<div class="flex items-center justify-between gap-2 mb-1">'
        f'<span class="font-semibold text-slate-100">{_esc(a.get("track"))}</span>'
        f'<span class="font-mono text-[10px] px-1.5 py-0.5 rounded bg-slate-800 text-sky-300">{_esc(a.get("ratio_hint", ""))}</span></div>'
        f'<div class="text-[11px] text-slate-400 mb-1">{_esc(a.get("trend_thesis"))}</div>'
        f'<div class="text-[11px] text-emerald-300">龙头：{_esc(a.get("leader"))}</div>'
        f'<div class="text-[11px] text-amber-300">黑马：{_esc(a.get("dark_horse"))}</div></div>'
        for a in allocation_matrix[:4]
    ) or '<div class="text-xs text-slate-400">等待配置矩阵更新...</div>'

    news_html = "".join(
        f'<div class="flex items-start gap-2 py-1.5 border-b border-slate-800/70 last:border-0 text-xs">'
        f'<span class="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-800 text-slate-200 shrink-0">{_esc(n.get("type"))}</span>'
        f'<span class="text-slate-300 leading-snug">{_esc(n.get("title"))}</span></div>'
        for n in vc_and_news[:8]
    ) or '<div class="text-xs text-slate-400">暂无最新快讯</div>'

    v10_hist_html = _render_history_archive(
        v10_history_by_date,
        "V10 双轨现役历史按日归档暂为空，次日起将自动按交易日折叠归档并跟踪分批移动止盈走势。",
        table_prefix="v10",
    )
    legacy_hist_html = _render_history_archive(
        legacy_history_by_date,
        "无历史 V8/V9 归档记录。",
        table_prefix="legacy",
    )

    feishu_btn = (
        f'<a href="{_safe_url(FEISHU_DASHBOARD_URL)}" target="_blank" rel="noopener noreferrer" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-100 text-xs font-medium border border-slate-700 transition">飞书控制台 ↗</a>'
        if FEISHU_DASHBOARD_URL
        else ""
    )

    default_wl_tab = "WATCHING" if wl_watching_cnt > 0 else "ALL"

    html_content = f"""<!DOCTYPE html>
<html lang="zh-CN" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Crypto Alpha Hunter V10.0 | 双轨量化与价值候选池金融终端</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <style>
        :root {{
            color-scheme: dark;
            --bg-canvas: #070a0f;
            --bg-panel: #0d131d;
            --bg-inset: #090d14;
            --border-subtle: rgba(148, 163, 184, 0.16);
        }}
        html {{ scroll-behavior: smooth; }}
        body {{
            background-color: var(--bg-canvas);
            color: #f1f5f9;
            font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
            -webkit-font-smoothing: antialiased;
        }}
        .term-panel {{
            background-color: var(--bg-panel);
            border: 1px solid var(--border-subtle);
        }}
        .font-mono {{
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-variant-numeric: tabular-nums;
        }}
        .tab-active {{
            background-color: #f1f5f9 !important;
            color: #090d14 !important;
            border-color: #f1f5f9 !important;
            font-weight: 600;
        }}
        .tab-idle {{
            background-color: #0d131d;
            color: #cbd5e1;
            border: 1px solid rgba(148, 163, 184, 0.22);
        }}
        .tab-idle:hover {{ background-color: #162032; color: #f8fafc; }}
        ::-webkit-scrollbar {{ width: 6px; height: 6px; }}
        ::-webkit-scrollbar-thumb {{ background: #334155; border-radius: 3px; }}
    </style>
</head>
<body class="min-h-screen pb-20">
    <!-- Sticky Top Command Bar -->
    <header class="border-b border-slate-800/90 bg-[#070a0f]/95 sticky top-0 z-50 backdrop-blur-md">
        <div class="max-w-7xl mx-auto px-4 sm:px-6 py-3 flex flex-wrap items-center justify-between gap-3">
            <div class="flex items-center gap-3">
                <div class="w-8 h-8 rounded-lg bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-300 font-mono font-bold text-sm">α</div>
                <div>
                    <div class="flex items-center gap-2">
                        <h1 class="text-sm sm:text-base font-bold text-slate-100 tracking-tight">Crypto Alpha Hunter</h1>
                        <span class="font-mono text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 font-semibold">V10.0 DUAL-LANE</span>
                    </div>
                    <nav class="flex items-center gap-3 mt-0.5 text-[11px] text-slate-400">
                        <a href="#sec-evolution" class="hover:text-slate-100 transition">双轨进化</a>
                        <a href="#sec-watchlist" class="hover:text-amber-300 transition">候选池({wl_watching_cnt})</a>
                        <a href="#sec-today" class="hover:text-emerald-300 transition">今日买点({len(today_projects)})</a>
                        <a href="#sec-tracks" class="hover:text-sky-300 transition">双赛道雷达</a>
                        <a href="#sec-history" class="hover:text-slate-100 transition">历史归档</a>
                    </nav>
                </div>
            </div>
            <div class="flex items-center gap-2 flex-wrap">
                {pills_html}
                <span class="font-mono text-[11px] text-slate-300 bg-[#0d131d] px-2.5 py-1 rounded-md border border-slate-800">{_esc(now_str)}</span>
                {feishu_btn}
            </div>
        </div>
    </header>

    <main class="max-w-7xl mx-auto px-4 sm:px-6 mt-6 space-y-8">
        <!-- Section 1: Dual-Lane Evolution & Funnel Telemetry -->
        <section id="sec-evolution" class="space-y-4">
            <div class="flex flex-wrap items-end justify-between gap-2">
                <div>
                    <h2 class="text-base font-bold text-slate-100">双轨自主进化与透明漏斗中枢</h2>
                    <p class="text-xs text-slate-400">持久化单调账本彻底解除 80 条死锁 · 选币 MFE 与退出利润捕获解耦优化 · 历史 V8/V9 样本已隔离归档</p>
                </div>
                <div class="font-mono text-xs text-slate-300 bg-[#0d131d] px-3 py-1.5 rounded-lg border border-slate-800">
                    V10 总平仓 <strong class="text-emerald-300">{int(evo.get('total_closed_ever') or 0)}</strong> 笔 · 最佳 <span class="text-amber-300">{_esc(evo.get('best_pick', '暂无'))}</span>
                </div>
            </div>

            <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
                {hot_evo_card}
                {val_evo_card}
            </div>

            <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
                <div class="lg:col-span-7 term-panel rounded-xl p-4">
                    <div class="text-xs font-semibold text-slate-200 mb-2 flex items-center justify-between">
                        <span>🛡️ 当前代码校验生效铁律（零 LLM 幻觉污染）</span>
                        <span class="font-mono text-[11px] text-emerald-400">VERIFIED BY CODE</span>
                    </div>
                    <ul class="space-y-1.5">{rules_html}</ul>
                </div>
                <div class="lg:col-span-5 term-panel rounded-xl p-4">
                    <div class="text-xs font-semibold text-slate-200 mb-2 flex items-center justify-between">
                        <span>📖 活跃 Playbook 实盘胜率账本</span>
                        <span class="font-mono text-[11px] text-slate-400">{len(active_pbs)} 条生效</span>
                    </div>
                    <div>{pb_html}</div>
                </div>
            </div>
        </section>

        <!-- Section 2: Value Protocol Watchlist State Machine -->
        <section id="sec-watchlist" class="space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h2 class="text-base font-bold text-slate-100">⏳ 价值协议候选观察池 (Watchlist)</h2>
                    <p class="text-xs text-slate-400">已通过 DeFiLlama/CoinGecko 基本面与 3-Agent 深度评估的链上中小市值协议，实时巡检 4H K 线等待回踩击球区或放量突破</p>
                </div>
                <div class="flex flex-wrap gap-1.5" role="tablist" aria-label="候选池状态筛选">
                    <button type="button" onclick="filterWatchlist('WATCHING', this)" class="wl-tab px-3 py-1.5 rounded-lg text-xs transition {'tab-active' if default_wl_tab == 'WATCHING' else 'tab-idle'}">观察等待 ({wl_watching_cnt})</button>
                    <button type="button" onclick="filterWatchlist('ENTRY_READY', this)" class="wl-tab px-3 py-1.5 rounded-lg text-xs transition tab-idle">已触发买点 ({wl_ready_cnt})</button>
                    <button type="button" onclick="filterWatchlist('INACTIVE', this)" class="wl-tab px-3 py-1.5 rounded-lg text-xs transition tab-idle">失效/过期 ({wl_inv_cnt})</button>
                    <button type="button" onclick="filterWatchlist('ALL', this)" class="wl-tab px-3 py-1.5 rounded-lg text-xs transition {'tab-active' if default_wl_tab == 'ALL' else 'tab-idle'}">全部 ({len(watchlist_items)})</button>
                </div>
            </div>
            <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
                {wl_cards_html}
            </div>
        </section>

        <!-- Section 3: Today's Dual-Lane Actionable Signals -->
        <section id="sec-today" class="space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h2 class="text-base font-bold text-slate-100">🎯 今日双轨买点信号池 <span class="font-mono text-xs text-emerald-400 ml-1">{_esc(today_str)}</span></h2>
                    <p class="text-xs text-slate-400">极速热点脉冲与价值协议买点（含候选池触发晋级）统一实时展示</p>
                </div>
                <div class="flex flex-wrap items-center gap-2">
                    <input id="signalSearch" type="search" oninput="applySignalFilters()" placeholder="搜索代币 / 赛道 / 链..."
                           class="px-3 py-1.5 rounded-lg text-xs bg-[#0d131d] text-slate-100 placeholder-slate-400 border border-slate-700 focus:border-emerald-400 focus:outline-none w-44" />
                    <button type="button" onclick="setSignalLane('all', this)" class="sig-tab px-3 py-1.5 rounded-lg text-xs transition tab-active">全部 ({len(today_projects)})</button>
                    <button type="button" onclick="setSignalLane('hot', this)" class="sig-tab px-3 py-1.5 rounded-lg text-xs transition tab-idle">⚡ 热点 ({today_hot_cnt})</button>
                    <button type="button" onclick="setSignalLane('value', this)" class="sig-tab px-3 py-1.5 rounded-lg text-xs transition tab-idle">🏛️ 价值 ({today_val_cnt})</button>
                    <button type="button" onclick="setSignalLane('promoted', this)" class="sig-tab px-3 py-1.5 rounded-lg text-xs transition tab-idle">🎯 候选晋级 ({today_promo_cnt})</button>
                </div>
            </div>
            <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
                {today_cards_html}
            </div>
        </section>

        <!-- Section 4: Hot Tracks vs Potential Tracks Radar -->
        <section id="sec-tracks" class="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <div class="lg:col-span-4 term-panel rounded-xl p-4 space-y-3">
                <div class="flex items-center justify-between">
                    <h2 class="text-sm font-bold text-slate-100">🔥 已爆发热点赛道</h2>
                    <span class="font-mono text-[11px] text-amber-300">短线主攻</span>
                </div>
                <div class="space-y-2">{hot_tracks_html}</div>
                <div class="pt-2 border-t border-slate-800/80">
                    <div class="text-[11px] text-slate-400 mb-2">链上叙事热词</div>
                    <div class="flex flex-wrap gap-1.5">{kw_html}</div>
                </div>
            </div>

            <div class="lg:col-span-4 term-panel rounded-xl p-4 space-y-3">
                <div class="flex items-center justify-between">
                    <h2 class="text-sm font-bold text-slate-100">💎 资金潜伏潜力赛道</h2>
                    <span class="font-mono text-[11px] text-sky-300">TVL净流入 + VC</span>
                </div>
                <div class="space-y-2">{pot_tracks_html}</div>
            </div>

            <div class="lg:col-span-4 term-panel rounded-xl p-4 flex flex-col justify-between gap-4">
                <div class="space-y-2">
                    <div class="flex items-center justify-between">
                        <h2 class="text-sm font-bold text-slate-100">前瞻配置矩阵与情报</h2>
                        <span class="font-mono text-[11px] text-slate-400">龙头 × 黑马</span>
                    </div>
                    <div class="space-y-2">{alloc_html}</div>
                </div>
                <div class="pt-2 border-t border-slate-800/80">
                    <div class="text-[11px] font-semibold text-slate-300 mb-1.5">实时 TVL / 协议营收 / VC 快讯</div>
                    <div class="max-h-40 overflow-y-auto pr-1">{news_html}</div>
                </div>
            </div>
        </section>

        <!-- Section 5: Isolated History Archives (V10 Active vs V8/V9 Read-Only Legacy) -->
        <section id="sec-history" class="space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h2 class="text-base font-bold text-slate-100">📚 历史战绩与走势归档</h2>
                    <p class="text-xs text-slate-400">V10 双轨现役账本与历史 V8/V9 归档基准库严格隔离，防止旧样本污染策略视野</p>
                </div>
                <div class="flex flex-wrap items-center gap-2">
                    <button type="button" onclick="switchHistoryTab('v10', this)" class="hist-tab px-3 py-1.5 rounded-lg text-xs transition tab-active">V10 现役归档 ({len(v10_history_items)})</button>
                    <button type="button" onclick="switchHistoryTab('legacy', this)" class="hist-tab px-3 py-1.5 rounded-lg text-xs transition tab-idle">V8/V9 历史基准库 ({len(archived_legacy)})</button>
                </div>
            </div>

            <div id="hist-panel-v10" class="space-y-3">
                <div class="flex items-center gap-2 text-xs">
                    <span class="text-slate-400">轨道过滤：</span>
                    <button type="button" onclick="filterV10HistoryLane('all', this)" class="h-lane-btn px-2.5 py-1 rounded text-xs tab-active">全部</button>
                    <button type="button" onclick="filterV10HistoryLane('hot', this)" class="h-lane-btn px-2.5 py-1 rounded text-xs tab-idle">⚡ 热点轨</button>
                    <button type="button" onclick="filterV10HistoryLane('value', this)" class="h-lane-btn px-2.5 py-1 rounded text-xs tab-idle">🏛️ 价值轨</button>
                </div>
                <div class="space-y-2.5">{v10_hist_html}</div>
            </div>

            <div id="hist-panel-legacy" class="hidden space-y-3">
                <div class="p-3 rounded-lg bg-amber-500/10 border border-amber-500/30 text-xs text-amber-200">
                    🔒 此区域为历史 V8/V9 迁移归档的 <strong>{len(archived_legacy)}</strong> 笔只读基准记录，仅供回溯复盘对照，已与 V10 双轨进化账本彻底解耦。
                </div>
                <div class="space-y-2.5">{legacy_hist_html}</div>
            </div>
        </section>
    </main>

    <!-- Copy Toast -->
    <div id="copyToast" class="fixed bottom-5 right-5 z-50 hidden px-3.5 py-2 rounded-lg bg-emerald-500 text-slate-950 font-semibold text-xs shadow-lg">已复制合约地址</div>

    <script>
        let currentSignalLane = 'all';

        function setTabGroup(selector, activeBtn) {{
            document.querySelectorAll(selector).forEach(b => {{
                b.classList.remove('tab-active');
                b.classList.add('tab-idle');
            }});
            if (activeBtn) {{
                activeBtn.classList.remove('tab-idle');
                activeBtn.classList.add('tab-active');
            }}
        }}

        function filterWatchlist(state, btn) {{
            if (btn) setTabGroup('.wl-tab', btn);
            document.querySelectorAll('.wl-card').forEach(card => {{
                const st = card.dataset.wlState || '';
                let show = false;
                if (state === 'ALL') show = true;
                else if (state === 'INACTIVE') show = (st === 'INVALIDATED' || st === 'EXPIRED');
                else show = (st === state);
                card.style.display = show ? 'flex' : 'none';
            }});
        }}

        function setSignalLane(lane, btn) {{
            currentSignalLane = lane;
            setTabGroup('.sig-tab', btn);
            applySignalFilters();
        }}

        function applySignalFilters() {{
            const q = (document.getElementById('signalSearch')?.value || '').trim().toLowerCase();
            document.querySelectorAll('.project-card').forEach(card => {{
                const lane = card.dataset.lane || 'hot';
                const promo = card.dataset.promoted === '1';
                const blob = card.dataset.search || '';
                let laneOk = true;
                if (currentSignalLane === 'hot') laneOk = (lane === 'hot');
                else if (currentSignalLane === 'value') laneOk = (lane === 'value');
                else if (currentSignalLane === 'promoted') laneOk = promo;
                const qOk = !q || blob.includes(q);
                card.style.display = (laneOk && qOk) ? 'flex' : 'none';
            }});
        }}

        function switchHistoryTab(tab, btn) {{
            setTabGroup('.hist-tab', btn);
            const p10 = document.getElementById('hist-panel-v10');
            const pLeg = document.getElementById('hist-panel-legacy');
            if (tab === 'v10') {{
                p10.classList.remove('hidden');
                pLeg.classList.add('hidden');
            }} else {{
                p10.classList.add('hidden');
                pLeg.classList.remove('hidden');
            }}
        }}

        function filterV10HistoryLane(lane, btn) {{
            setTabGroup('.h-lane-btn', btn);
            document.querySelectorAll('.hist-row-v10').forEach(tr => {{
                tr.style.display = (lane === 'all' || tr.dataset.lane === lane) ? '' : 'none';
            }});
        }}

        function copyCA(ca, btn) {{
            if (!ca) return;
            const showToast = () => {{
                const t = document.getElementById('copyToast');
                t.textContent = '已复制合约: ' + ca.slice(0, 6) + '...' + ca.slice(-4);
                t.classList.remove('hidden');
                setTimeout(() => t.classList.add('hidden'), 1800);
            }};
            if (navigator.clipboard && navigator.clipboard.writeText) {{
                navigator.clipboard.writeText(ca).then(showToast).catch(showToast);
            }} else {{
                const ta = document.createElement('textarea');
                ta.value = ca;
                document.body.appendChild(ta);
                ta.select();
                document.execCommand('copy');
                document.body.removeChild(ta);
                showToast();
            }}
        }}

        // 初始化候选池默认状态过滤
        document.addEventListener('DOMContentLoaded', () => {{
            filterWatchlist('{default_wl_tab}', null);
        }});
    </script>
</body>
</html>
"""
    with open("docs/index.html", "w", encoding="utf-8") as f:
        f.write(html_content)
    log.info("V10.0 专业深色金融终端已生成: docs/index.html")


def send_wechat(title, md_content):
    log.info("更新投研看板: %s", title)
    build_dashboard(title, md_content)


def send_email(title, md_content):
    build_dashboard(title, md_content)


if __name__ == "__main__":
    build_dashboard("V10.0 系统状态同步", "已完成双轨终端与候选池页面构建。")
