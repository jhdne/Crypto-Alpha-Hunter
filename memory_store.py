# memory_store.py - V10.1 情景记忆库、Schema校验Playbook、旧版规则隔离与持久化单调递增账本
from datetime import datetime, timedelta, timezone
import json
import math
import os
import config
from logger import get_logger
from models import project_unique_key

log = get_logger("memory_store")
MEMORY_PATH = config.MEMORY_PATH
LEDGER_PATH = config.LEDGER_PATH
TZ_BJ = timezone(timedelta(hours=8))

VALID_CONDITION_KEYS = {
    "min_mc_wan",
    "max_mc_wan",
    "min_liq_wan",
    "max_liq_wan",
    "min_buy_ratio",
    "max_buy_ratio",
    "min_buy_ratio_1h",
    "max_buy_ratio_1h",
    "min_vol_accel_5m",
    "max_vol_accel_5m",
    "min_chg_1h",
    "max_chg_1h",
    "min_chg_6h",
    "max_chg_6h",
    "min_chg_24h",
    "max_chg_24h",
    "min_pool_age_hours",
    "max_pool_age_hours",
    "min_x_mindshare",
    "min_tvl_wan",
    "min_fundamental_score",
    "track_lane",
    "project_type_contains",
}

_LEGACY_KEY_ALIASES = {
    "max_24h_gain": "min_chg_24h",
    "max_24h_growth": "min_chg_24h",
    "max_24h_increase": "min_chg_24h",
    "max_meme_mc_wan": "min_mc_wan",
}

_VALID_ACTIONS = {"penalize", "avoid", "boost", "exempt_deadcat"}


def _now_str() -> str:
    return datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M")


def _default_memory() -> dict:
    return {
        "schema_version": 10,
        "updated_at": "",
        "cases": [],
        "playbooks": [],
        "rejections": [],
        "missed_alpha": [],
    }


def _default_ledger() -> dict:
    return {
        "schema_version": 10,
        "updated_at": "",
        "total_closed_ever": 0,
        "lane_counts": {"hot": 0, "value": 0},
        "trades": [],
    }


def load_ledger(path: str = None) -> dict:
    target = path or LEDGER_PATH
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("trades"), list):
                    data.setdefault("schema_version", 10)
                    data.setdefault("lane_counts", {"hot": 0, "value": 0})
                    data["total_closed_ever"] = max(
                        int(data.get("total_closed_ever") or 0),
                        len(data["trades"]),
                    )
                    return data
        except Exception as e:
            log.warning("读取持久化账本 %s 失败: %s", target, e)
    return _default_ledger()


def save_ledger(ledger: dict, path: str = None) -> None:
    target = path or LEDGER_PATH
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    ledger["schema_version"] = 10
    ledger["updated_at"] = _now_str()
    if len(ledger.get("trades") or []) > 1000:
        ledger["trades"] = ledger["trades"][-1000:]
    with open(target, "w", encoding="utf-8") as f:
        json.dump(ledger, f, ensure_ascii=False, indent=2)


def append_closed_trade(ledger: dict, project: dict) -> bool:
    """将已平仓标的永久记入单调递增账本（按 trade_id 幂等去重，彻底消除80条截断死锁）"""
    trade_id = str(project.get("trade_id") or f"{project_unique_key(project)}@{project.get('found_at', '')[:16]}")
    trades = ledger.setdefault("trades", [])
    if any(t.get("trade_id") == trade_id for t in trades):
        return False

    lane = str(project.get("track_lane") or "hot").lower()
    if lane not in ("hot", "value"):
        lane = "hot"

    rec = {
        "trade_id": trade_id,
        "key": project_unique_key(project),
        "symbol": project.get("symbol", ""),
        "chain": project.get("chain", ""),
        "track_lane": lane,
        "cohort_version": int(project.get("cohort_version") or 10),
        "project_type": project.get("project_type", ""),
        "track": project.get("track", ""),
        "entry_timing": project.get("entry_timing", ""),
        "mc_wan": round(float(project.get("mc_wan") or 0.0), 2),
        "liq_wan": round(float(project.get("liq_wan") or 0.0), 2),
        "buy_ratio": round(float(project.get("buy_ratio") or 50.0), 1),
        "buy_ratio_1h": round(float(project.get("buy_ratio_1h") or 50.0), 1),
        "vol_accel_5m": round(float(project.get("vol_accel_5m") or 0.0), 2),
        "chg_1h": round(float(project.get("chg_1h") or 0.0), 2),
        "chg_24h": round(float(project.get("chg_24h") or 0.0), 2),
        "x_mindshare_score": round(float(project.get("x_mindshare_score") or 0.0), 1),
        "fundamental_score": round(float(project.get("fundamental_score") or 0.0), 1),
        "score": round(float(project.get("score") or 0.0), 1),
        "peak_roi_pct": round(float(project.get("peak_roi_pct") or 0.0), 2),
        "max_drawdown_pct": round(float(project.get("max_drawdown_pct") or 0.0), 2),
        "realized_roi_pct": round(float(project.get("closed_roi_pct", project.get("effective_roi_pct", 0.0)) or 0.0), 2),
        "partial_tp_taken": bool(project.get("partial_tp_taken", False)),
        "close_reason": str(project.get("close_reason") or ""),
        "root_cause": str(project.get("failure_root_cause") or ""),
        "found_at": str(project.get("found_at") or ""),
        "closed_at": str(project.get("closed_at") or _now_str()),
    }
    trades.append(rec)
    ledger["total_closed_ever"] = int(ledger.get("total_closed_ever") or 0) + 1
    lc = ledger.setdefault("lane_counts", {"hot": 0, "value": 0})
    lc[lane] = int(lc.get(lane) or 0) + 1
    return True


def sanitize_playbook(raw: dict, mode: str = "defense") -> dict:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()[:60]
    if not title:
        return None
    desc = str(raw.get("condition_desc") or "").strip()[:160]
    raw_conds = raw.get("conditions") if isinstance(raw.get("conditions"), dict) else {}

    clean_conds = {}
    for k, v in raw_conds.items():
        if v is None:
            continue
        mapped_k = k if k in VALID_CONDITION_KEYS else _LEGACY_KEY_ALIASES.get(k)
        if not mapped_k:
            continue
        if mapped_k in ("project_type_contains", "track_lane"):
            s_val = str(v).strip()
            if s_val:
                clean_conds[mapped_k] = s_val
        else:
            try:
                clean_conds[mapped_k] = round(float(v), 3)
            except (TypeError, ValueError):
                continue

    if not clean_conds:
        return None

    if ("超过" in desc or "高于" in desc or "大于" in desc) and "买盘" in desc:
        if "max_buy_ratio" in clean_conds and "min_buy_ratio" not in clean_conds:
            clean_conds["min_buy_ratio"] = clean_conds.pop("max_buy_ratio")

    for base in ("mc_wan", "liq_wan", "buy_ratio", "buy_ratio_1h", "vol_accel_5m", "chg_1h", "chg_6h", "chg_24h", "pool_age_hours"):
        lo_k, hi_k = f"min_{base}", f"max_{base}"
        if lo_k in clean_conds and hi_k in clean_conds and clean_conds[lo_k] > clean_conds[hi_k]:
            return None

    action = str(raw.get("action") or ("exempt_deadcat" if mode == "offense" else "penalize")).strip()
    if action not in _VALID_ACTIONS:
        action = "exempt_deadcat" if mode == "offense" else "penalize"

    try:
        score_delta = float(raw.get("score_delta") if raw.get("score_delta") is not None else (4.0 if mode == "offense" else -5.0))
    except (TypeError, ValueError):
        score_delta = 4.0 if mode == "offense" else -5.0
    if mode == "defense" and score_delta > 0:
        score_delta = -abs(score_delta)
    if mode == "offense" and score_delta < 0:
        score_delta = abs(score_delta)
    score_delta = round(max(-12.0, min(12.0, score_delta)), 1)

    return {
        "mode": mode,
        "title": title,
        "condition_desc": desc,
        "conditions": clean_conds,
        "action": action,
        "score_delta": score_delta,
    }


def sanitize_memory(mem: dict, source_schema_version: int = 10) -> dict:
    """
    清洗记忆库，并将所有未绑定 track_lane 的旧版遗留 Playbook 彻底隔离（active=False, legacy=True），
    防止旧策略规则（含零命中旧规则）在 V10 双轨阶段造成跨轨污染或前端状态矛盾。
    """
    cleaned_pbs = []
    seen_titles = set()
    for pb in mem.get("playbooks") or []:
        if not isinstance(pb, dict):
            continue
        mode = pb.get("mode") or ("offense" if pb.get("action") in ("exempt_deadcat", "boost") else "defense")
        san = sanitize_playbook(pb, mode=mode)
        if not san or san["title"] in seen_titles:
            continue
        seen_titles.add(san["title"])
        merged = dict(pb)
        merged.update(san)
        merged.setdefault("id", f"pb_{mode}_{len(cleaned_pbs) + 1}")
        merged["hits"] = int(merged.get("hits") or 0)
        merged["wins"] = int(merged.get("wins") or 0)
        merged["win_rate"] = float(merged.get("win_rate") or 0.5)

        has_lane = bool((merged.get("conditions") or {}).get("track_lane"))
        is_legacy_pb = bool(merged.get("legacy")) or (not has_lane) or (source_schema_version < 10 and not has_lane)
        if is_legacy_pb:
            merged["legacy"] = True
            merged["active"] = False
        else:
            merged["legacy"] = False
            merged["active"] = bool(merged.get("active", True))

        cleaned_pbs.append(merged)
    mem["playbooks"] = cleaned_pbs[:30]
    mem["schema_version"] = 10
    return mem


def build_ui_memory_summary(mem: dict) -> dict:
    """为前端生成 <15KB 轻量级记忆摘要，避免浏览器每次下载 1MB 全量 alpha_memory.json"""
    pbs = mem.get("playbooks") or []
    compact_pbs = []
    for pb in pbs[:30]:
        has_lane = bool((pb.get("conditions") or {}).get("track_lane"))
        is_legacy = bool(pb.get("legacy", False)) or (not has_lane)
        compact_pbs.append({
            "id": pb.get("id", ""),
            "mode": pb.get("mode", "defense"),
            "title": pb.get("title", ""),
            "condition_desc": pb.get("condition_desc", ""),
            "conditions": pb.get("conditions") or {},
            "action": pb.get("action", "penalize"),
            "score_delta": float(pb.get("score_delta") or 0.0),
            "hits": int(pb.get("hits") or 0),
            "wins": int(pb.get("wins") or 0),
            "win_rate": float(pb.get("win_rate") or 0.5),
            "active": False if is_legacy else bool(pb.get("active", False)),
            "legacy": is_legacy,
        })
    v10_active = [p for p in compact_pbs if p["active"] and not p["legacy"]]
    legacy_isolated = [p for p in compact_pbs if p["legacy"] or not p["active"]]
    return {
        "schema_version": 10,
        "updated_at": str(mem.get("updated_at") or _now_str()),
        "stats": {
            "cases_count": len(mem.get("cases") or []),
            "rejections_count": len(mem.get("rejections") or []),
            "missed_alpha_count": len(mem.get("missed_alpha") or []),
            "v10_active_playbooks": len(v10_active),
            "legacy_isolated_playbooks": len(legacy_isolated),
        },
        "playbooks": compact_pbs,
        "recent_missed_alpha": (mem.get("missed_alpha") or [])[-12:],
    }


def load_memory(path: str = None) -> dict:
    target = path or MEMORY_PATH
    if os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    src_ver = int(data.get("schema_version") or 9)
                    base = _default_memory()
                    for k in ("cases", "playbooks", "rejections", "missed_alpha"):
                        if isinstance(data.get(k), list):
                            base[k] = data[k]
                    base["updated_at"] = str(data.get("updated_at") or "")
                    return sanitize_memory(base, source_schema_version=src_ver)
        except Exception as e:
            log.warning("读取记忆库 %s 失败: %s", target, e)
    return _default_memory()


def save_memory(mem: dict, path: str = None) -> None:
    target = path or MEMORY_PATH
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    mem["schema_version"] = 10
    mem["updated_at"] = _now_str()
    mem["cases"] = (mem.get("cases") or [])[-300:]
    mem["playbooks"] = (mem.get("playbooks") or [])[:30]
    mem["rejections"] = prune_rejections(mem.get("rejections") or [])
    mem["missed_alpha"] = (mem.get("missed_alpha") or [])[-120:]
    with open(target, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)


def _feature_vector(item: dict) -> list:
    mc_wan = max(float(item.get("mc_wan") or 0.0), 0.1)
    liq_wan = max(float(item.get("liq_wan") or 0.0), 0.1)
    buy_ratio = float(item.get("buy_ratio_1h") or item.get("buy_ratio") or 50.0)
    chg_1h = float(item.get("chg_1h") or 0.0)
    chg_6h = float(item.get("chg_6h") or 0.0)
    chg_24h = float(item.get("chg_24h") or 0.0)
    pool_age_h = max(float(item.get("pool_age_hours") or 48.0), 0.1)
    x_ms = max(0.0, min(100.0, float(item.get("x_mindshare_score") or 0.0)))
    return [
        math.log10(mc_wan + 1.0) / 3.0,
        math.log10(liq_wan + 1.0) / 3.0,
        (buy_ratio - 50.0) / 25.0,
        max(-1.0, min(1.0, chg_1h / 30.0)),
        max(-1.0, min(1.0, chg_6h / 50.0)),
        max(-1.0, min(1.0, chg_24h / 120.0)),
        math.log1p(pool_age_h) / 5.5,
        x_ms / 100.0,
    ]


def _cosine_sim(v1: list, v2: list) -> float:
    n = min(len(v1), len(v2))
    if n == 0:
        return 0.0
    dot = sum(v1[i] * v2[i] for i in range(n))
    n1 = math.sqrt(sum(v1[i] * v1[i] for i in range(n)))
    n2 = math.sqrt(sum(v2[i] * v2[i] for i in range(n)))
    if n1 <= 1e-9 or n2 <= 1e-9:
        return 0.0
    return dot / (n1 * n2)


def record_case(
    mem: dict,
    project: dict,
    roi_pct: float,
    outcome: str,
    lesson: str = "",
    root_cause: str = "",
) -> None:
    key = project_unique_key(project)
    cases = mem.setdefault("cases", [])
    rc = root_cause or str(project.get("failure_root_cause") or "").strip()
    entry = {
        "key": key,
        "symbol": project.get("symbol", ""),
        "chain": project.get("chain", ""),
        "track_lane": project.get("track_lane", "hot"),
        "project_type": project.get("project_type", ""),
        "track": project.get("track", ""),
        "mc_wan": round(float(project.get("mc_wan") or 0.0), 2),
        "liq_wan": round(float(project.get("liq_wan") or 0.0), 2),
        "buy_ratio": round(float(project.get("buy_ratio") or 50.0), 1),
        "buy_ratio_1h": round(float(project.get("buy_ratio_1h") or project.get("buy_ratio") or 50.0), 1),
        "vol_accel_5m": round(float(project.get("vol_accel_5m") or 0.0), 2),
        "chg_1h": round(float(project.get("chg_1h") or 0.0), 2),
        "chg_6h": round(float(project.get("chg_6h") or 0.0), 2),
        "chg_24h": round(float(project.get("chg_24h") or 0.0), 2),
        "pool_age_hours": round(float(project.get("pool_age_hours") or 48.0), 1),
        "x_mindshare_score": round(float(project.get("x_mindshare_score") or 0.0), 1),
        "tvl_wan": round(float(project.get("tvl_usd") or 0.0) / 10000.0, 2),
        "fundamental_score": round(float(project.get("fundamental_score") or 0.0), 1),
        "peak_roi_pct": round(float(project.get("peak_roi_pct") or 0.0), 2),
        "roi_pct": round(float(roi_pct), 2),
        "outcome": outcome,
        "root_cause": rc,
        "lesson": lesson or f"[{rc or outcome}] {project.get('entry_timing', '')} -> {outcome} ({roi_pct:+.1f}%)",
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
    tvl_wan = float(item.get("tvl_wan") or (float(item.get("tvl_usd") or 0.0) / 10000.0))
    enriched = dict(item)
    enriched["tvl_wan"] = tvl_wan
    if "buy_ratio_1h" not in enriched:
        enriched["buy_ratio_1h"] = float(item.get("buy_ratio") or 50.0)

    checks = [
        ("min_mc_wan", "mc_wan", lambda a, b: a >= b),
        ("max_mc_wan", "mc_wan", lambda a, b: a <= b),
        ("min_liq_wan", "liq_wan", lambda a, b: a >= b),
        ("max_liq_wan", "liq_wan", lambda a, b: a <= b),
        ("min_buy_ratio", "buy_ratio", lambda a, b: a >= b),
        ("max_buy_ratio", "buy_ratio", lambda a, b: a <= b),
        ("min_buy_ratio_1h", "buy_ratio_1h", lambda a, b: a >= b),
        ("max_buy_ratio_1h", "buy_ratio_1h", lambda a, b: a <= b),
        ("min_vol_accel_5m", "vol_accel_5m", lambda a, b: a >= b),
        ("max_vol_accel_5m", "vol_accel_5m", lambda a, b: a <= b),
        ("min_chg_1h", "chg_1h", lambda a, b: a >= b),
        ("max_chg_1h", "chg_1h", lambda a, b: a <= b),
        ("min_chg_6h", "chg_6h", lambda a, b: a >= b),
        ("max_chg_6h", "chg_6h", lambda a, b: a <= b),
        ("min_chg_24h", "chg_24h", lambda a, b: a >= b),
        ("max_chg_24h", "chg_24h", lambda a, b: a <= b),
        ("min_pool_age_hours", "pool_age_hours", lambda a, b: a >= b),
        ("max_pool_age_hours", "pool_age_hours", lambda a, b: a <= b),
        ("min_x_mindshare", "x_mindshare_score", lambda a, b: a >= b),
        ("min_tvl_wan", "tvl_wan", lambda a, b: a >= b),
        ("min_fundamental_score", "fundamental_score", lambda a, b: a >= b),
    ]
    matched_any = False
    for cond_k, item_k, op in checks:
        if cond_k in conds and conds[cond_k] is not None:
            matched_any = True
            val = float(enriched.get(item_k) or 0.0)
            if not op(val, float(conds[cond_k])):
                return False
    if "project_type_contains" in conds and conds["project_type_contains"]:
        matched_any = True
        if str(conds["project_type_contains"]) not in str(enriched.get("project_type") or ""):
            return False
    if "track_lane" in conds and conds["track_lane"]:
        matched_any = True
        if str(conds["track_lane"]).lower() != str(enriched.get("track_lane") or "hot").lower():
            return False
    return matched_any


def shadow_backtest_playbook(mem: dict, playbook: dict) -> tuple:
    """
    V10.0 反事实影子回测：
    - defense 规则不得误杀历史大赢家；
    - offense 规则不得放大历史大输家。
    """
    cases = mem.get("cases") or []
    conds = playbook.get("conditions") or {}
    mode = playbook.get("mode", "defense")
    matched = [c for c in cases if _match_conditions(c, conds)]

    if mode == "defense" and len(matched) >= 2:
        rois = [float(c.get("roi_pct") or 0.0) for c in matched]
        avg_roi = sum(rois) / len(rois)
        win_cnt = sum(1 for r in rois if r >= 10.0)
        if avg_roi > 5.0 or (win_cnt / len(rois)) >= 0.5:
            return False, f"影子回测拦截：防御规则会误杀赢家(命中{len(matched)}笔, 均益{avg_roi:+.1f}%)"
    elif mode == "offense" and len(matched) >= 3:
        avg_roi = sum(float(c.get("roi_pct") or 0.0) for c in matched) / len(matched)
        if avg_roi < -10.0:
            return False, f"影子回测拦截：进攻规则历史表现不佳(命中{len(matched)}笔, 均益{avg_roi:+.1f}%)"

    return True, f"影子回测通过(历史对照{len(matched)}笔)"


def upsert_playbooks(mem: dict, new_playbooks: list, mode: str = "defense", run_shadow_test: bool = True) -> list:
    existing = mem.setdefault("playbooks", [])
    by_title = {pb.get("title"): pb for pb in existing if pb.get("title")}
    accepted = []

    for raw in new_playbooks or []:
        san = sanitize_playbook(raw, mode=mode)
        if not san:
            log.info("丢弃无效/幻觉 Playbook: %s", raw.get("title") if isinstance(raw, dict) else raw)
            continue
        if run_shadow_test:
            ok_bt, bt_msg = shadow_backtest_playbook(mem, san)
            if not ok_bt:
                log.info("Playbook [%s] 未通过影子回测: %s", san["title"], bt_msg)
                continue

        title = san["title"]
        if title in by_title:
            pb = by_title[title]
            pb["condition_desc"] = san["condition_desc"] or pb.get("condition_desc", "")
            pb["conditions"] = san["conditions"]
            pb["action"] = san["action"]
            pb["score_delta"] = san["score_delta"]
            pb["legacy"] = False
            pb["active"] = True
            pb["updated_at"] = _now_str()
            accepted.append(pb)
        else:
            pb = {
                "id": f"pb_{mode}_{len(existing) + 1}",
                "mode": mode,
                "title": title,
                "condition_desc": san["condition_desc"],
                "conditions": san["conditions"],
                "action": san["action"],
                "score_delta": san["score_delta"],
                "hits": int(raw.get("hits") or 0) if isinstance(raw, dict) else 0,
                "wins": int(raw.get("wins") or 0) if isinstance(raw, dict) else 0,
                "win_rate": float(raw.get("win_rate") or 0.5) if isinstance(raw, dict) else 0.5,
                "active": True,
                "legacy": False,
                "updated_at": _now_str(),
            }
            existing.append(pb)
            by_title[title] = pb
            accepted.append(pb)

    for pb in existing:
        hits = int(pb.get("hits") or 0)
        wins = int(pb.get("wins") or 0)
        if hits > 0:
            pb["win_rate"] = round(wins / hits, 3)
        if hits >= 5 and pb.get("win_rate", 0.5) < 0.30:
            pb["active"] = False

    return accepted


def update_playbook_performance(mem: dict, project: dict, roi_pct: float) -> int:
    pb_ids = list(project.get("matched_playbook_ids") or [])
    playbooks = mem.get("playbooks") or []
    updated = 0

    for pb in playbooks:
        if pb.get("legacy"):
            continue
        matched = False
        if pb_ids:
            matched = pb.get("id") in pb_ids
        elif pb.get("active", True):
            matched = _match_conditions(project, pb.get("conditions") or {})
        if not matched:
            continue

        pb["hits"] = int(pb.get("hits") or 0) + 1
        mode = pb.get("mode", "defense")
        if (mode == "offense" and roi_pct >= 5.0) or (mode == "defense" and roi_pct < 0.0):
            pb["wins"] = int(pb.get("wins") or 0) + 1
        pb["win_rate"] = round(pb["wins"] / max(pb["hits"], 1), 3)
        if pb["hits"] >= 5 and pb["win_rate"] < 0.30:
            pb["active"] = False
            log.info("自动停用低胜率 Playbook: %s (hits=%d, win_rate=%.1f%%)", pb.get("title"), pb["hits"], pb["win_rate"] * 100)
        updated += 1
    return updated


def retrieve_relevant_context(mem: dict, item: dict, top_k_cases: int = 3) -> dict:
    vec = _feature_vector(item)
    lane = str(item.get("track_lane") or "hot").lower()
    scored_cases = []
    for c in mem.get("cases") or []:
        c_lane = str(c.get("track_lane") or "hot").lower()
        if c_lane != lane:
            continue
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
            "root_cause": c.get("root_cause", ""),
            "lesson": c.get("lesson"),
        }
        for sim, c in scored_cases[:top_k_cases]
    ]

    matched_playbooks = []
    matched_playbook_ids = []
    score_adjustment = 0.0
    exempt_deadcat = False
    for pb in mem.get("playbooks") or []:
        if not pb.get("active", True) or pb.get("legacy"):
            continue
        if _match_conditions(item, pb.get("conditions") or {}):
            matched_playbook_ids.append(pb.get("id"))
            matched_playbooks.append({
                "id": pb.get("id"),
                "mode": pb.get("mode"),
                "title": pb.get("title"),
                "condition_desc": pb.get("condition_desc"),
                "action": pb.get("action"),
                "score_delta": pb.get("score_delta", 0.0),
                "win_rate": pb.get("win_rate", 0.5),
            })
            score_adjustment += float(pb.get("score_delta") or 0.0)
            if pb.get("action") == "exempt_deadcat":
                exempt_deadcat = True

    score_adjustment = round(max(-12.0, min(12.0, score_adjustment)), 1)
    lines = []
    if similar_cases:
        case_str = "; ".join(
            f"${x['symbol']}(相似度{x['similarity']}, 市值${x['mc_wan']}万, 收益{x['roi_pct']:+.1f}%, {x['root_cause'] or x['outcome']}: {str(x['lesson'] or '')[:40]})"
            for x in similar_cases
        )
        lines.append(f"相似历史案例与教训：{case_str}")
    if matched_playbooks:
        pb_str = "; ".join(f"[{p['mode']}] {p['title']}({p['action']}, 胜率{int(p['win_rate']*100)}%)" for p in matched_playbooks[:4])
        lines.append(f"命中Playbook：{pb_str}")

    return {
        "similar_cases": similar_cases,
        "matched_playbooks": matched_playbooks,
        "matched_playbook_ids": matched_playbook_ids,
        "score_adjustment": score_adjustment,
        "exempt_deadcat": exempt_deadcat,
        "summary_text": " | ".join(lines),
    }


def record_rejections(mem: dict, rejected_items: list) -> None:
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
            "track_lane": it.get("track_lane", "hot"),
            "price": float(it.get("price") or 0.0),
            "mc_wan": round(float(it.get("mc_wan") or (float(it.get("mc_usd") or 0.0) / 10000.0)), 2),
            "liq_wan": round(float(it.get("liq_wan") or (float(it.get("liq_usd") or 0.0) / 10000.0)), 2),
            "chg_1h": round(float(it.get("chg_1h") or 0.0), 2),
            "chg_6h": round(float(it.get("chg_6h") or 0.0), 2),
            "chg_24h": round(float(it.get("chg_24h") or 0.0), 2),
            "vol_accel_5m": round(float(it.get("vol_accel_5m") or 0.0), 2),
            "buy_ratio_1h": round(float(it.get("buy_ratio_1h") or it.get("buy_ratio") or 50.0), 1),
            "pool_age_hours": round(float(it.get("pool_age_hours") or 0.0), 1),
            "x_mindshare_score": round(float(it.get("x_mindshare_score") or 0.0), 1),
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
