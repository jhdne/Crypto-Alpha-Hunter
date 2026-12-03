# memory_store.py - V8.0 轻量情景记忆库、Playbook 规则库与 7 天拒绝快照
from datetime import datetime, timedelta, timezone
import json
import math
import os
from logger import get_logger
from models import project_unique_key

log = get_logger("memory_store")
MEMORY_PATH = "docs/alpha_memory.json"
TZ_BJ = timezone(timedelta(hours=8))


def _now_str() -> str:
    return datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M")


def _default_memory() -> dict:
    return {
        "updated_at": "",
        "cases": [],       # 已结算交易案例（特征 + 结果 + 教训）
        "playbooks": [],   # 结构化规则（defense: 避坑/加严, offense: 漏网二波/召回）
        "rejections": [],  # 近7天落选标的快照（用于漏网翻倍热点断点溯源）
        "missed_alpha": [],  # 已复盘的 >24h 币龄翻倍漏网标的记录
    }


def load_memory(path: str = MEMORY_PATH) -> dict:
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    base = _default_memory()
                    for k in base:
                        if isinstance(data.get(k), list):
                            base[k] = data[k]
                    base["updated_at"] = str(data.get("updated_at") or "")
                    return base
        except Exception as e:
            log.warning("读取记忆库 %s 失败: %s", path, e)
    return _default_memory()


def save_memory(mem: dict, path: str = MEMORY_PATH) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    mem["updated_at"] = _now_str()
    mem["cases"] = (mem.get("cases") or [])[-300:]
    mem["playbooks"] = (mem.get("playbooks") or [])[:40]
    mem["rejections"] = prune_rejections(mem.get("rejections") or [])
    mem["missed_alpha"] = (mem.get("missed_alpha") or [])[-120:]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)


def _feature_vector(item: dict) -> list:
    mc_wan = max(float(item.get("mc_wan") or 0.0), 0.1)
    liq_wan = max(float(item.get("liq_wan") or 0.0), 0.1)
    buy_ratio = float(item.get("buy_ratio") or 50.0)
    chg_1h = float(item.get("chg_1h") or 0.0)
    chg_6h = float(item.get("chg_6h") or 0.0)
    chg_24h = float(item.get("chg_24h") or 0.0)
    pool_age_h = max(float(item.get("pool_age_hours") or 48.0), 0.1)
    return [
        math.log10(mc_wan + 1.0) / 3.0,
        math.log10(liq_wan + 1.0) / 3.0,
        (buy_ratio - 50.0) / 25.0,
        max(-1.0, min(1.0, chg_1h / 30.0)),
        max(-1.0, min(1.0, chg_6h / 50.0)),
        max(-1.0, min(1.0, chg_24h / 120.0)),
        math.log1p(pool_age_h) / 5.5,
    ]


def _cosine_sim(v1: list, v2: list) -> float:
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1))
    n2 = math.sqrt(sum(b * b for b in v2))
    if n1 <= 1e-9 or n2 <= 1e-9:
        return 0.0
    return dot / (n1 * n2)


def record_case(mem: dict, project: dict, roi_pct: float, outcome: str, lesson: str = "") -> None:
    """记录或更新一条已结算/成熟标的的情景案例"""
    key = project_unique_key(project)
    cases = mem.setdefault("cases", [])
    entry = {
        "key": key,
        "symbol": project.get("symbol", ""),
        "project_type": project.get("project_type", ""),
        "track": project.get("track", ""),
        "mc_wan": round(float(project.get("mc_wan") or 0.0), 2),
        "liq_wan": round(float(project.get("liq_wan") or 0.0), 2),
        "buy_ratio": round(float(project.get("buy_ratio") or 50.0), 1),
        "chg_1h": round(float(project.get("chg_1h") or 0.0), 2),
        "chg_6h": round(float(project.get("chg_6h") or 0.0), 2),
        "chg_24h": round(float(project.get("chg_24h") or 0.0), 2),
        "pool_age_hours": round(float(project.get("pool_age_hours") or 48.0), 1),
        "roi_pct": round(float(roi_pct), 2),
        "outcome": outcome,
        "lesson": lesson or f"{project.get('entry_timing', '')} -> {outcome} ({roi_pct:+.1f}%)",
        "recorded_at": _now_str(),
        "vec": _feature_vector(project),
    }
    for idx, existing in enumerate(cases):
        if existing.get("key") == key:
            cases[idx] = entry
            return
    cases.append(entry)


def _match_conditions(item: dict, conds: dict) -> bool:
    if not isinstance(conds, dict) or not conds:
        return False
    checks = [
        ("min_mc_wan", "mc_wan", lambda a, b: a >= b),
        ("max_mc_wan", "mc_wan", lambda a, b: a <= b),
        ("min_liq_wan", "liq_wan", lambda a, b: a >= b),
        ("min_buy_ratio", "buy_ratio", lambda a, b: a >= b),
        ("max_buy_ratio", "buy_ratio", lambda a, b: a <= b),
        ("min_chg_1h", "chg_1h", lambda a, b: a >= b),
        ("max_chg_1h", "chg_1h", lambda a, b: a <= b),
        ("min_chg_6h", "chg_6h", lambda a, b: a >= b),
        ("max_chg_6h", "chg_6h", lambda a, b: a <= b),
        ("min_chg_24h", "chg_24h", lambda a, b: a >= b),
        ("max_chg_24h", "chg_24h", lambda a, b: a <= b),
        ("min_pool_age_hours", "pool_age_hours", lambda a, b: a >= b),
        ("max_pool_age_hours", "pool_age_hours", lambda a, b: a <= b),
    ]
    matched_any = False
    for cond_k, item_k, op in checks:
        if cond_k in conds and conds[cond_k] is not None:
            matched_any = True
            val = float(item.get(item_k) or 0.0)
            if not op(val, float(conds[cond_k])):
                return False
    if "project_type_contains" in conds and conds["project_type_contains"]:
        matched_any = True
        if str(conds["project_type_contains"]) not in str(item.get("project_type") or ""):
            return False
    return matched_any


def upsert_playbooks(mem: dict, new_playbooks: list, mode: str = "defense") -> None:
    """合并新提炼的 Playbook 规则，并自动停用低胜率失效规则"""
    existing = mem.setdefault("playbooks", [])
    by_title = {pb.get("title"): pb for pb in existing if pb.get("title")}

    for raw in new_playbooks or []:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        conds = raw.get("conditions") if isinstance(raw.get("conditions"), dict) else {}
        action = str(raw.get("action") or ("exempt_deadcat" if mode == "offense" else "penalize")).strip()
        score_delta = float(raw.get("score_delta") or (4.0 if mode == "offense" else -5.0))
        score_delta = max(-15.0, min(15.0, score_delta))

        if title in by_title:
            pb = by_title[title]
            pb["condition_desc"] = str(raw.get("condition_desc") or pb.get("condition_desc", ""))
            if conds:
                pb["conditions"] = conds
            pb["action"] = action
            pb["score_delta"] = score_delta
            pb["updated_at"] = _now_str()
        else:
            pb = {
                "id": f"pb_{mode}_{len(existing) + 1}",
                "mode": mode,
                "title": title[:60],
                "condition_desc": str(raw.get("condition_desc") or "")[:160],
                "conditions": conds,
                "action": action,
                "score_delta": score_delta,
                "hits": int(raw.get("hits") or 0),
                "wins": int(raw.get("wins") or 0),
                "win_rate": float(raw.get("win_rate") or 0.5),
                "active": True,
                "updated_at": _now_str(),
            }
            existing.append(pb)
            by_title[title] = pb

    for pb in existing:
        hits = int(pb.get("hits") or 0)
        wins = int(pb.get("wins") or 0)
        if hits > 0:
            pb["win_rate"] = round(wins / hits, 3)
        if hits >= 5 and pb.get("win_rate", 0.5) < 0.25 and pb.get("mode") == "offense":
            pb["active"] = False


def retrieve_relevant_context(mem: dict, item: dict, top_k_cases: int = 3) -> dict:
    """检索与当前候选标的相似的历史案例与命中的 Playbook"""
    vec = _feature_vector(item)
    scored_cases = []
    for c in mem.get("cases") or []:
        c_vec = c.get("vec") or _feature_vector(c)
        sim = _cosine_sim(vec, c_vec)
        if sim >= 0.55:
            scored_cases.append((sim, c))
    scored_cases.sort(key=lambda x: x[0], reverse=True)
    similar_cases = [
        {
            "symbol": c.get("symbol"),
            "similarity": round(sim, 2),
            "mc_wan": c.get("mc_wan"),
            "roi_pct": c.get("roi_pct"),
            "outcome": c.get("outcome"),
            "lesson": c.get("lesson"),
        }
        for sim, c in scored_cases[:top_k_cases]
    ]

    matched_playbooks = []
    score_adjustment = 0.0
    exempt_deadcat = False
    for pb in mem.get("playbooks") or []:
        if not pb.get("active", True):
            continue
        if _match_conditions(item, pb.get("conditions") or {}):
            matched_playbooks.append(
                {
                    "id": pb.get("id"),
                    "mode": pb.get("mode"),
                    "title": pb.get("title"),
                    "condition_desc": pb.get("condition_desc"),
                    "action": pb.get("action"),
                    "score_delta": pb.get("score_delta", 0.0),
                }
            )
            score_adjustment += float(pb.get("score_delta") or 0.0)
            if pb.get("action") == "exempt_deadcat":
                exempt_deadcat = True

    score_adjustment = round(max(-12.0, min(12.0, score_adjustment)), 1)
    lines = []
    if similar_cases:
        case_str = "; ".join(
            f"${x['symbol']}(相似度{x['similarity']}, 市值${x['mc_wan']}万, 收益{x['roi_pct']:+.1f}%, {x['outcome']})"
            for x in similar_cases
        )
        lines.append(f"相似历史案例：{case_str}")
    if matched_playbooks:
        pb_str = "; ".join(f"[{p['mode']}] {p['title']}({p['action']})" for p in matched_playbooks[:4])
        lines.append(f"命中Playbook：{pb_str}")

    return {
        "similar_cases": similar_cases,
        "matched_playbooks": matched_playbooks,
        "score_adjustment": score_adjustment,
        "exempt_deadcat": exempt_deadcat,
        "summary_text": " | ".join(lines),
    }


def record_rejections(mem: dict, rejected_items: list) -> None:
    """记录落选标的快照（用于漏网翻倍热点断点溯源）"""
    if not rejected_items:
        return
    rejs = mem.setdefault("rejections", [])
    by_key = {r.get("key"): idx for idx, r in enumerate(rejs) if r.get("key")}
    now = _now_str()
    for it in rejected_items:
        key = it.get("key") or project_unique_key(it)
        snap = {
            "key": key,
            "symbol": it.get("symbol", ""),
            "chain": it.get("chain", ""),
            "contract": it.get("contract", ""),
            "price": float(it.get("price") or 0.0),
            "mc_wan": round(float(it.get("mc_wan") or (float(it.get("mc_usd") or 0.0) / 10000.0)), 2),
            "liq_wan": round(float(it.get("liq_wan") or (float(it.get("liq_usd") or 0.0) / 10000.0)), 2),
            "chg_1h": round(float(it.get("chg_1h") or 0.0), 2),
            "chg_6h": round(float(it.get("chg_6h") or 0.0), 2),
            "chg_24h": round(float(it.get("chg_24h") or 0.0), 2),
            "pool_age_hours": round(float(it.get("pool_age_hours") or 0.0), 1),
            "quant_score": round(float(it.get("quant_score") or 0.0), 1),
            "reject_stage": it.get("reject_stage", "unknown"),
            "reject_reason": it.get("reject_reason", ""),
            "rejected_at": it.get("rejected_at") or now,
        }
        if key in by_key:
            rejs[by_key[key]] = snap
        else:
            by_key[key] = len(rejs)
            rejs.append(snap)


def prune_rejections(rejections: list, keep_days: int = 7, max_items: int = 1500) -> list:
    cutoff = datetime.now(TZ_BJ) - timedelta(days=keep_days)
    kept = []
    for r in rejections:
        ts = str(r.get("rejected_at") or "")
        try:
            dt = datetime.strptime(ts[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TZ_BJ)
            if dt >= cutoff:
                kept.append(r)
        except Exception:
            kept.append(r)
    return kept[-max_items:]


def find_rejection_snapshot(mem: dict, item: dict):
    key = project_unique_key(item)
    for r in reversed(mem.get("rejections") or []):
        if r.get("key") == key:
            return r
    sym = str(item.get("symbol") or "").upper()
    for r in reversed(mem.get("rejections") or []):
        if str(r.get("symbol") or "").upper() == sym and sym:
            return r
    return None
