# notifier.py - V10.1 前后端解耦数据发布器（输出轻量 JSON/离线包，保护独立前端 docs/index.html）
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil

import config
from config import FEISHU_APP_ID
from feishu_db import FeishuDB
from logger import get_logger
import memory_store
from models import migrate_db_to_v10, normalize_project, normalize_watchlist_item

log = get_logger("notifier")
LOCAL_DB_PATH = config.LOCAL_DB_PATH
LATEST_ALERT_PATH = "docs/latest_alert.json"
UI_MEMORY_SUMMARY_PATH = "docs/ui_memory_summary.json"
DATA_BUNDLE_JS_PATH = "docs/data_bundle.js"
DASHBOARD_HTML_PATH = "docs/index.html"
TZ_BJ = timezone(timedelta(hours=8))

# 仓库内主前端模板位置（用于在全新目录或临时测试目录自动同步独立前端外壳）
_REPO_INDEX_HTML = Path(__file__).resolve().parent / "docs" / "index.html"

_MINIMAL_FALLBACK_HTML = """<!DOCTYPE html>
<html lang="zh-CN" class="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Crypto Alpha Hunter V10.0 · 双轨量化投研终端</title>
</head>
<body style="background:#080a0f;color:#f8fafc;font-family:sans-serif;padding:32px;">
  <h1>Crypto Alpha Hunter V10.0</h1>
  <p>请将新版前端 <code>docs/index.html</code> 放置于 <code>docs/</code> 目录中。数据文件已就绪：<code>alpha_db.json</code> / <code>ui_memory_summary.json</code>。</p>
</body>
</html>
"""


def load_local_db() -> dict:
    if os.path.exists(LOCAL_DB_PATH):
        try:
            with open(LOCAL_DB_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return migrate_db_to_v10(data)
        except Exception as e:
            log.warning("读取本地数据库失败: %s", e)
    return migrate_db_to_v10({})


def save_local_db(data: dict) -> None:
    os.makedirs("docs", exist_ok=True)
    data["updated_at"] = datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    with open(LOCAL_DB_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _safe_json_for_js_script(payload: dict) -> str:
    """将 JSON 安全序列化到 JS 脚本中，转义 </script> 防止脚本闭合注入"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _ensure_frontend_shell_present() -> None:
    """
    保护静态前端 docs/index.html 不被覆盖：
    - 若当前目录 docs/index.html 已存在，直接保留；
    - 若不存在（如单元测试临时目录），尝试从仓库 docs/index.html 拷贝；
    - 两者皆无时写入兜底 HTML 壳。
    """
    target = Path(DASHBOARD_HTML_PATH)
    if target.exists() and target.stat().st_size > 512:
        return
    try:
        if _REPO_INDEX_HTML.exists() and _REPO_INDEX_HTML.resolve() != target.resolve():
            shutil.copyfile(_REPO_INDEX_HTML, target)
            return
    except Exception as e:
        log.debug("拷贝前端外壳异常: %s", e)
    target.write_text(_MINIMAL_FALLBACK_HTML, encoding="utf-8")


def build_dashboard(latest_alert_title: str = "", latest_alert_md: str = "") -> dict:
    """
    V10.1 解耦构建流程：
    1. 校验并规范化 alpha_db.json、trade_ledger.json 与 alpha_memory.json；
    2. 提炼 <15KB 轻量 docs/ui_memory_summary.json（隔离旧版 V8/V9 Playbook）；
    3. 生成 docs/data_bundle.js（支持本地双击 file:// 无 CORS 直接预览真实数据）；
    4. 更新 docs/latest_alert.json 并确保 docs/index.html 完整存在（零覆写）。
    """
    log.info("正在同步 V10.1 投研终端数据产物 (JSON + 离线 Bundle)...")
    os.makedirs("docs", exist_ok=True)

    local_data = load_local_db()
    mem = memory_store.load_memory()
    ledger = memory_store.load_ledger()

    if FEISHU_APP_ID:
        try:
            FeishuDB()
        except Exception as e:
            log.warning("飞书状态检查异常: %s", e)

    now_bj = datetime.now(TZ_BJ)
    today_str = now_bj.strftime("%Y-%m-%d")
    now_str = local_data.get("updated_at") or now_bj.strftime("%Y-%m-%d %H:%M:%S (UTC+8)")

    all_projects = [normalize_project(p) for p in (local_data.get("projects") or [])]
    archived_legacy = [normalize_project(p) for p in (local_data.get("archived_projects") or [])]
    watchlist_items = [normalize_watchlist_item(w) for w in (local_data.get("watchlist_value") or [])]

    today_projects = [p for p in all_projects if (p.get("found_at") or "")[:10] == today_str]
    history_projects = [p for p in all_projects if (p.get("found_at") or "")[:10] != today_str]
    wl_watching_cnt = sum(1 for w in watchlist_items if w["state"] == "WATCHING")

    # 1. 输出轻量级前端记忆摘要 (docs/ui_memory_summary.json)
    mem_summary = memory_store.build_ui_memory_summary(mem)
    with open(UI_MEMORY_SUMMARY_PATH, "w", encoding="utf-8") as f:
        json.dump(mem_summary, f, ensure_ascii=False, indent=2)

    # 2. 输出最新心跳与告警摘要 (docs/latest_alert.json)
    alert_payload = dict(local_data.get("alert") or {})
    alert_payload.update({
        "title": latest_alert_title or alert_payload.get("title") or "V10.1 系统状态同步",
        "content": latest_alert_md or alert_payload.get("content") or "已完成双轨数据与候选池同步。",
        "time": now_str,
        "today_count": len(today_projects),
        "watchlist_watching": wl_watching_cnt,
        "history_count": len(history_projects),
        "legacy_archived_count": len(archived_legacy),
        "v10_active_playbooks": mem_summary["stats"]["v10_active_playbooks"],
    })
    with open(LATEST_ALERT_PATH, "w", encoding="utf-8") as f:
        json.dump(alert_payload, f, ensure_ascii=False, indent=2)

    # 3. 生成离线/本地双击降级数据包 (docs/data_bundle.js)
    bundle_obj = {
        "generated_at": now_str,
        "db": {
            **local_data,
            "projects": all_projects,
            "watchlist_value": watchlist_items,
            "archived_projects": archived_legacy,
        },
        "ledger": ledger,
        "memory": mem_summary,
    }
    bundle_js = f"window.__ALPHA_BUNDLE__ = {_safe_json_for_js_script(bundle_obj)};\n"
    with open(DATA_BUNDLE_JS_PATH, "w", encoding="utf-8") as f:
        f.write(bundle_js)

    # 4. 确保静态前端存在且不被覆盖
    _ensure_frontend_shell_present()
    log.info(
        "V10.1 终端数据同步完成 | 今日:%d | 候选池:%d | V10规则:%d | 历史归档:%d",
        len(today_projects),
        wl_watching_cnt,
        mem_summary["stats"]["v10_active_playbooks"],
        len(archived_legacy),
    )
    return alert_payload


def send_wechat(title, md_content):
    log.info("更新投研看板: %s", title)
    build_dashboard(title, md_content)


def send_email(title, md_content):
    build_dashboard(title, md_content)


if __name__ == "__main__":
    build_dashboard("V10.1 系统状态同步", "已完成双轨终端数据、4H K线快照与候选池同步。")