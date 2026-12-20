from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import job1_track_finder as job1
import memory_store
import models
import notifier
import watchlist_engine


def _verify_js_balanced_structure(code: str) -> tuple:
    """
    Pure-Python JS structural scanner (handles quotes, template literals, comments, regexes)
    to guarantee CI catches truncated/unbalanced JS even when Node.js is absent.
    """
    stack = []
    i = 0
    n = len(code)
    line = 1
    pairs = {"(": ")", "[": "]", "{": "}"}
    closing = {")", "]", "}"}

    while i < n:
        ch = code[i]
        nxt = code[i + 1] if i + 1 < n else ""

        if ch == "\n":
            line += 1
            i += 1
            continue

        if ch == "/" and nxt == "/":
            i += 2
            while i < n and code[i] != "\n":
                i += 1
            continue

        if ch == "/" and nxt == "*":
            start_line = line
            i += 2
            closed = False
            while i + 1 < n:
                if code[i] == "\n":
                    line += 1
                if code[i] == "*" and code[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                i += 1
            if not closed:
                return False, f"Unclosed block comment at line {start_line}"
            continue

        if ch in ("'", '"'):
            quote = ch
            start_line = line
            i += 1
            closed = False
            while i < n:
                c = code[i]
                if c == "\\":
                    i += 2
                    continue
                if c == "\n":
                    return False, f"Unclosed string literal at line {start_line}"
                if c == quote:
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                return False, f"Unclosed string literal at line {start_line}"
            continue

        if ch == "`":
            start_line = line
            i += 1
            in_tpl = True
            while i < n and in_tpl:
                c = code[i]
                if c == "\\":
                    if i + 1 < n and code[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if c == "\n":
                    line += 1
                    i += 1
                    continue
                if c == "`":
                    i += 1
                    in_tpl = False
                    break
                if c == "$" and i + 1 < n and code[i + 1] == "{":
                    stack.append(("{", line, "tpl"))
                    i += 2
                    break
                i += 1
            if in_tpl and (not stack or stack[-1][2] != "tpl"):
                return False, f"Unclosed template literal at line {start_line}"
            continue

        if ch == "/":
            j = i - 1
            while j >= 0 and code[j] in " \t\r\n":
                j -= 1
            prev_non_ws = code[j] if j >= 0 else ""
            if prev_non_ws in ("(", "=", ":", ",", "[", "!", "?", "&", "|", ";", "{", "}", ""):
                i += 1
                in_class = False
                while i < n and code[i] != "\n":
                    if code[i] == "\\":
                        i += 2
                        continue
                    if code[i] == "[":
                        in_class = True
                    elif code[i] == "]":
                        in_class = False
                    elif code[i] == "/" and not in_class:
                        i += 1
                        while i < n and code[i].isalpha():
                            i += 1
                        break
                    i += 1
                continue

        if ch in pairs:
            stack.append((ch, line, "norm"))
            i += 1
            continue

        if ch in closing:
            if not stack:
                return False, f"Unexpected closing {ch!r} at line {line}"
            top_ch, top_line, kind = stack.pop()
            if pairs[top_ch] != ch:
                return False, f"Mismatched {top_ch!r} (line {top_line}) closed by {ch!r} (line {line})"
            i += 1
            if kind == "tpl":
                closed_tpl = False
                while i < n:
                    c = code[i]
                    if c == "\\":
                        if i + 1 < n and code[i + 1] == "\n":
                            line += 1
                        i += 2
                        continue
                    if c == "\n":
                        line += 1
                        i += 1
                        continue
                    if c == "`":
                        i += 1
                        closed_tpl = True
                        break
                    if c == "$" and i + 1 < n and code[i + 1] == "{":
                        stack.append(("{", line, "tpl"))
                        i += 2
                        closed_tpl = True
                        break
                    i += 1
                if not closed_tpl:
                    return False, f"Unclosed template literal after interpolation at line {line}"
            continue

        i += 1

    if stack:
        return False, f"Unclosed delimiter(s): {stack[-3:]}"
    return True, "OK"


class TestV101DecoupledUIAndDataHygiene(unittest.TestCase):
    def test_watchlist_kline_exports_compact_ohlcv_candles(self):
        candles = [
            {
                "ts": 1700000000 + i * 14400,
                "open": 1.0 + i * 0.02,
                "high": 1.03 + i * 0.02,
                "low": 0.98 + i * 0.02,
                "close": 1.01 + i * 0.02,
                "volume": 50000.0 + i * 1000.0,
            }
            for i in range(40)
        ]
        snap = watchlist_engine.analyze_kline_structure(candles)
        self.assertIn("candles", snap)
        self.assertEqual(len(snap["candles"]), 28)
        self.assertEqual(len(snap["candles"][0]), 6)
        self.assertGreater(snap["candles"][-1][4], snap["candles"][0][4])

    def test_job1_filters_cex_noise_and_caps_extreme_percentages(self):
        self.assertTrue(job1.is_cex_protocol("LBank (CEX)", "CEX"))
        self.assertTrue(job1.is_cex_protocol("Binance", "Exchange"))
        self.assertFalse(job1.is_cex_protocol("Aerodrome", "Dexs"))
        self.assertEqual(job1._fmt_pct_capped(108896.5), "+999%+")
        self.assertEqual(job1._fmt_pct_capped(24.36), "+24.4%")

    def test_legacy_playbooks_are_isolated_from_v10_scoring_and_summary(self):
        raw_legacy_mem = {
            "schema_version": 9,
            "playbooks": [
                {
                    "id": "pb_old_1",
                    "mode": "defense",
                    "title": "旧版高风险避坑",
                    "condition_desc": "市值超过100万且买盘超过55%",
                    "conditions": {"min_mc_wan": 100.0, "min_buy_ratio": 55.0},
                    "action": "penalize",
                    "score_delta": -8.0,
                    "hits": 24,
                    "wins": 19,
                    "active": True,
                },
                {
                    "id": "pb_v10_1",
                    "mode": "offense",
                    "title": "二波放量反包豁免",
                    "condition_desc": "热点轨币龄>24h",
                    "conditions": {"track_lane": "hot", "min_liq_wan": 3.0},
                    "action": "exempt_deadcat",
                    "score_delta": 5.0,
                    "hits": 6,
                    "wins": 4,
                    "active": True,
                },
            ],
        }
        cleaned = memory_store.sanitize_memory(raw_legacy_mem, source_schema_version=9)
        old_pb = next(p for p in cleaned["playbooks"] if p["id"] == "pb_old_1")
        v10_pb = next(p for p in cleaned["playbooks"] if p["id"] == "pb_v10_1")
        self.assertTrue(old_pb["legacy"])
        self.assertFalse(old_pb["active"])
        self.assertFalse(v10_pb["legacy"])
        self.assertTrue(v10_pb["active"])

        summary = memory_store.build_ui_memory_summary(cleaned)
        self.assertEqual(summary["stats"]["v10_active_playbooks"], 1)
        self.assertEqual(summary["stats"]["legacy_isolated_playbooks"], 1)

    def test_legacy_zero_hit_playbook_without_lane_is_isolated(self):
        raw_v10_mem = {
            "schema_version": 10,
            "playbooks": [
                {
                    "id": "pb_defense_26",
                    "mode": "defense",
                    "title": "市值门槛调整",
                    "condition_desc": "当交易对象市值低于25万时触发。",
                    "conditions": {"min_mc_wan": 25000.0},
                    "action": "penalize",
                    "score_delta": -1.5,
                    "hits": 0,
                    "wins": 0,
                    "active": True,
                }
            ],
        }
        cleaned = memory_store.sanitize_memory(raw_v10_mem, source_schema_version=10)
        pb = cleaned["playbooks"][0]
        self.assertTrue(pb["legacy"])
        self.assertFalse(pb["active"])

        summary = memory_store.build_ui_memory_summary(cleaned)
        self.assertEqual(summary["stats"]["v10_active_playbooks"], 0)
        self.assertEqual(summary["stats"]["legacy_isolated_playbooks"], 1)
        self.assertFalse(summary["playbooks"][0]["active"])

    def test_decoupled_notifier_publishes_summary_bundle_and_preserves_index_html(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                tz_bj = timezone(timedelta(hours=8))
                today_str = datetime.now(tz_bj).strftime("%Y-%m-%d")

                sentinel_html = "<!DOCTYPE html><html><body>CUSTOM_V10_TERMINAL_SENTINEL" + (" " * 600) + "</body></html>"
                with open("docs/index.html", "w", encoding="utf-8") as f:
                    f.write(sentinel_html)

                db = models.migrate_db_to_v10({})
                db["projects"] = [
                    models.normalize_project({
                        "name": "SafeToken</script><script>alert(1)</script>",
                        "symbol": "SAFE1",
                        "chain": "base",
                        "contract": "0x" + "1" * 40,
                        "track_lane": "value",
                        "price": 1.25,
                        "score": 85.0,
                        "found_at": f"{today_str} 11:00",
                    })
                ]
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(db, f, ensure_ascii=False)

                notifier.build_dashboard("V10.1 测试同步", "全部产物校验")

                with open("docs/index.html", "r", encoding="utf-8") as f:
                    self.assertIn("CUSTOM_V10_TERMINAL_SENTINEL", f.read())

                self.assertTrue(os.path.exists("docs/ui_memory_summary.json"))
                with open("docs/ui_memory_summary.json", "r", encoding="utf-8") as f:
                    mem_sum = json.load(f)
                self.assertEqual(mem_sum["schema_version"], 10)

                self.assertTrue(os.path.exists("docs/data_bundle.js"))
                with open("docs/data_bundle.js", "r", encoding="utf-8") as f:
                    bundle_js = f.read()
                self.assertIn("window.__ALPHA_BUNDLE__", bundle_js)
                self.assertNotIn("</script>", bundle_js)
                self.assertIn("<\\/script>", bundle_js)

                with open("docs/latest_alert.json", "r", encoding="utf-8") as f:
                    alert = json.load(f)
                self.assertEqual(alert["today_count"], 1)
            finally:
                os.chdir(orig_cwd)

    def test_real_index_html_has_no_truncation_placeholders_and_complete_shell(self):
        repo_root = Path(__file__).resolve().parent.parent
        index_path = repo_root / "docs" / "index.html"
        self.assertTrue(index_path.exists(), f"Missing real frontend file: {index_path}")
        html = index_path.read_text(encoding="utf-8")

        forbidden_markers = [
            "existing code",
            "... rest of",
            "TODO:",
            "FIXME:",
            "// ... ",
            "<!-- ... ",
        ]
        for marker in forbidden_markers:
            self.assertNotIn(marker, html, f"docs/index.html contains truncation/placeholder marker: {marker!r}")

        self.assertIn("const APP_STATE", html)
        self.assertIn("window.refreshLiveData", html)
        self.assertIn("DOMContentLoaded", html)
        self.assertIn("window.__ALPHA_BUNDLE__", html)

        # Ensure every DOM ID referenced by JS exists in static HTML
        html_before_script = html.split("<script>")[0]
        static_ids = set(re.findall(r'\bid="([^"]+)"', html_before_script))
        script_blocks = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html)
        inline_js = "\n".join(b for b in script_blocks if b.strip())
        self.assertGreater(len(inline_js), 2000, "Inline JS in docs/index.html looks unexpectedly short")

        js_ids = set(re.findall(r'getElementById\("([^"]+)"\)', inline_js)) | set(re.findall(r'setTxt\("([^"]+)"', inline_js))
        missing_ids = js_ids - static_ids
        self.assertEqual(missing_ids, set(), f"JS references missing DOM IDs: {missing_ids}")

        # Ensure every inline event handler (onclick/oninput/onchange) is defined in JS
        inline_calls = set()
        for attr in ("onclick", "oninput", "onchange"):
            for m in re.finditer(rf'{attr}="([^"]+)"', html):
                for fn in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(", m.group(1)):
                    if fn not in ("stopPropagation", "getAttribute"):
                        inline_calls.add(fn)
        defined_fns = {
            a or b
            for a, b in re.findall(r"(?:window\.([A-Za-z_][A-Za-z0-9_]*)\s*=|function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\()", inline_js)
        }
        missing_handlers = inline_calls - defined_fns
        self.assertEqual(missing_handlers, set(), f"HTML references undefined JS handlers: {missing_handlers}")

    def test_real_index_html_js_syntax_valid(self):
        repo_root = Path(__file__).resolve().parent.parent
        index_path = repo_root / "docs" / "index.html"
        html = index_path.read_text(encoding="utf-8")

        script_blocks = [
            b for b in re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html) if b.strip()
        ]
        self.assertTrue(len(script_blocks) >= 1, "No inline <script> block found in docs/index.html")

        for idx, block in enumerate(script_blocks):
            ok, msg = _verify_js_balanced_structure(block)
            self.assertTrue(ok, f"Inline script #{idx} failed structural JS check: {msg}")

            node_bin = shutil.which("node")
            if node_bin:
                with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
                    tf.write(block)
                    tmp_js = tf.name
                try:
                    proc = subprocess.run([node_bin, "--check", tmp_js], capture_output=True, text=True, timeout=15)
                    self.assertEqual(
                        proc.returncode,
                        0,
                        f"node --check syntax error in docs/index.html script #{idx}:\n{proc.stderr}",
                    )
                finally:
                    if os.path.exists(tmp_js):
                        os.remove(tmp_js)


if __name__ == "__main__":
    unittest.main()
