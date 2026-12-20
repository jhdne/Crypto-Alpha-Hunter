from datetime import datetime, timezone, timedelta
import json
import os
import tempfile
import unittest

import job1_track_finder as job1
import memory_store
import models
import notifier
import watchlist_engine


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
        # Compact format: [ts, open, high, low, close, volume]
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

    def test_decoupled_notifier_publishes_summary_bundle_and_preserves_index_html(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                tz_bj = timezone(timedelta(hours=8))
                today_str = datetime.now(tz_bj).strftime("%Y-%m-%d")

                # Pre-existing custom index.html must NOT be overwritten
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

                # 1. index.html preserved untouched
                with open("docs/index.html", "r", encoding="utf-8") as f:
                    self.assertIn("CUSTOM_V10_TERMINAL_SENTINEL", f.read())

                # 2. ui_memory_summary.json generated
                self.assertTrue(os.path.exists("docs/ui_memory_summary.json"))
                with open("docs/ui_memory_summary.json", "r", encoding="utf-8") as f:
                    mem_sum = json.load(f)
                self.assertEqual(mem_sum["schema_version"], 10)

                # 3. data_bundle.js safely escapes </script>
                self.assertTrue(os.path.exists("docs/data_bundle.js"))
                with open("docs/data_bundle.js", "r", encoding="utf-8") as f:
                    bundle_js = f.read()
                self.assertIn("window.__ALPHA_BUNDLE__", bundle_js)
                self.assertNotIn("</script>", bundle_js)
                self.assertIn("<\\/script>", bundle_js)

                # 4. latest_alert.json updated accurately
                with open("docs/latest_alert.json", "r", encoding="utf-8") as f:
                    alert = json.load(f)
                self.assertEqual(alert["today_count"], 1)
            finally:
                os.chdir(orig_cwd)


if __name__ == "__main__":
    unittest.main()