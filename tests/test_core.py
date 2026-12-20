from datetime import datetime, timezone, timedelta
import json
import os
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import config
import daemon_runner
import feishu_db
import job2_project_hunter as job2
import job3_self_evolver as job3
import llm_engine
import memory_store
import missed_alpha_retro
import models
import notifier
import x_signal_engine


class TestCoreRegressionV10(unittest.TestCase):
    def test_extract_json_handles_think_and_fences(self):
        raw = '<think>reasoning...</think>\n```json\n{"ai_score": 85, "ok": true}\n```'
        self.assertEqual(llm_engine.extract_json(raw), {"ai_score": 85, "ok": True})

    def test_ask_ai_accepts_role_and_json_mode(self):
        with patch.object(llm_engine, "call_llm", return_value='{"ok": true}') as mock_call:
            res = llm_engine.ask_ai("test prompt", role="evolver_agent", json_mode=True)
            self.assertEqual(res, '{"ok": true}')
            _, kwargs = mock_call.call_args
            self.assertEqual(kwargs["agent_role"], "evolver_agent")
            self.assertTrue(kwargs["json_mode"])

    def test_multi_model_routing_and_gemini_native_protocol(self):
        spec = config._parse_model_spec("openrouter:anthropic/claude-3.5-sonnet", "glm", "glm-4-flash")
        self.assertEqual(spec, {"provider": "openrouter", "model": "anthropic/claude-3.5-sonnet"})
        self.assertTrue(llm_engine._is_reasoning_model("deepseek-reasoner"))

        llm_engine.reset_circuit_breaker()
        mock_resp = MagicMock(status_code=200)
        mock_resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": '{"ok": "gemini"}'}]}}]}
        with patch.dict(config.LLM_API_KEYS, {"gemini": "fake-key"}, clear=True), \
             patch.dict(llm_engine.LLM_API_KEYS, {"gemini": "fake-key"}, clear=True), \
             patch.dict(llm_engine.AGENT_MODEL_ROUTING, {
                 "evolver_agent": {"provider": "gemini", "model": "gemini-2.5-flash"},
                 "fallback": {"provider": "gemini", "model": "gemini-2.5-flash"},
             }), \
             patch.object(llm_engine._SESSION, "post", return_value=mock_resp) as mock_post:
            out = llm_engine.call_llm("evolver_agent", "sys", "usr", json_mode=True)
            self.assertEqual(out, '{"ok": "gemini"}')
            self.assertIn("generateContent", mock_post.call_args[0][0])

    def test_circuit_breaker_skips_dead_provider(self):
        llm_engine.reset_circuit_breaker()
        auth_fail = MagicMock(status_code=401)
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"choices": [{"message": {"content": "ok-fallback"}}]}

        with patch.dict(llm_engine.LLM_API_KEYS, {"deepseek": "bad", "openai": "good"}, clear=True), \
             patch.dict(llm_engine.AGENT_MODEL_ROUTING, {
                 "cio_judge": {"provider": "deepseek", "model": "deepseek-chat"},
                 "fallback": {"provider": "openai", "model": "gpt-4o-mini"},
             }), \
             patch.object(llm_engine._SESSION, "post", side_effect=[auth_fail, ok_resp]) as mock_post:
            self.assertEqual(llm_engine.call_llm("cio_judge", "sys", "usr"), "ok-fallback")
            self.assertEqual(mock_post.call_count, 2)

            mock_post.reset_mock()
            mock_post.side_effect = [ok_resp]
            self.assertEqual(llm_engine.call_llm("cio_judge", "sys", "usr"), "ok-fallback")
            self.assertEqual(mock_post.call_count, 1)

    def test_price_cross_verification_blocks_single_source_outlier(self):
        resolved = job3.verify_and_resolve_price(
            symbol="CLAUDIA", chain="solana", contract="2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM",
            coin_id="", ref_price=0.006882, dex_quote=(90.5, 50000.0), gecko_quote=None,
        )
        self.assertIsNone(resolved)
        resolved_ok = job3.verify_and_resolve_price(
            symbol="CLAUDIA", chain="solana", contract="2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM",
            coin_id="", ref_price=0.006882, dex_quote=(0.0092, 380000.0), gecko_quote=(0.0091, 350000.0),
        )
        self.assertEqual(resolved_ok, 0.0092)

    def test_job3_cleans_corrupted_peak_and_records_verified_roi(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                sample_db = models.migrate_db_to_v10({})
                sample_db["projects"] = [
                    models.normalize_project({
                        "name": "Claudia", "symbol": "CLAUDIA", "chain": "solana", "track_lane": "hot",
                        "contract": "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM",
                        "price": 0.006882, "recommended_price": 0.006882,
                        "peak_price": 90.5, "peak_roi_pct": 1315007.4,
                        "mc_wan": 50.0, "chg_24h": 15.0, "buy_ratio": 58.0,
                        "roi_history": [0.0, 1315007.4],
                    })
                ]
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(sample_db, f)

                key = ("solana", "2j5sas7xy776qcbpypqbzjyqsatkifgrwjferthnw2zm")
                with patch.object(job3, "_batch_fetch_dexscreener_prices", return_value={key: (0.0092, 370000.0)}), \
                     patch.object(config, "TABLE_ID_ALPHA", ""):
                    job3.run(skip_llm=True)

                with open("docs/alpha_db.json", "r", encoding="utf-8") as f:
                    updated = json.load(f)
                p0 = updated["projects"][0]
                self.assertEqual(p0["live_price"], 0.0092)
                self.assertAlmostEqual(p0["live_roi_pct"], 33.68, places=1)
                self.assertEqual(p0["peak_price"], 0.0092)
                self.assertEqual(p0["trend_status"], "主升浪")
            finally:
                os.chdir(orig_cwd)

    def test_strict_value_classification_requires_hard_fundamentals(self):
        fake_value = {
            "name": "AI Protocol Agent", "symbol": "AIPA",
            "mc_usd": 4_000_000.0, "liq_usd": 300_000.0, "pool_age_hours": 200.0,
            "commits_4w": 0, "tvl_usd": 0.0, "protocol_fees_24h": 0.0, "vc_hits": [],
        }
        p_type, _ = job2.classify_project_and_track(fake_value, ["AI Agent"], ["ai"])
        self.assertEqual(p_type, "⚡ 热点脉冲")

        real_value = dict(fake_value, tvl_usd=15_000_000.0, protocol_fees_24h=45_000.0)
        p_type2, _ = job2.classify_project_and_track(real_value, ["AI Agent"], ["ai"])
        self.assertEqual(p_type2, "🏛️ 价值协议")

    def test_fail_closed_security_for_micro_cap(self):
        with patch.object(job2._SESSION, "get", side_effect=RuntimeError("timeout")):
            ok, msg = job2.check_token_security("solana", "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM", mc_usd=500_000.0)
            self.assertFalse(ok)
            self.assertIn("微盘", msg)

    def test_memory_playbook_sanitize_shadow_backtest_and_auto_disable(self):
        broken = {
            "title": "LLM幻觉字段与反转规则",
            "condition_desc": "买盘超过55%且24h暴涨时触发",
            "conditions": {"max_24h_gain": 80.0, "max_meme_mc_wan": 300.0, "max_buy_ratio": 55.0, "bad_key": 999},
            "action": "penalize", "score_delta": -8.0,
        }
        cleaned = memory_store.sanitize_playbook(broken, mode="defense")
        self.assertIsNotNone(cleaned)
        self.assertIn("min_chg_24h", cleaned["conditions"])
        self.assertIn("min_buy_ratio", cleaned["conditions"])
        self.assertNotIn("bad_key", cleaned["conditions"])

        mem = memory_store._default_memory()
        for i in range(4):
            mem["cases"].append({"symbol": f"W{i}", "track_lane": "hot", "roi_pct": 80.0, "mc_wan": 100.0})
        bad_rule = {"id": "pb_bad", "title": "误杀赢家", "mode": "defense", "conditions": {"min_mc_wan": 50.0, "max_mc_wan": 200.0}}
        ok, _ = memory_store.shadow_backtest_playbook(mem, bad_rule)
        self.assertFalse(ok)

        mem["playbooks"].append({
            "id": "pb_track", "title": "低胜率淘汰测试", "mode": "offense",
            "conditions": {"min_mc_wan": 50.0}, "action": "boost", "score_delta": 5.0,
            "hits": 4, "wins": 1, "active": True,
        })
        memory_store.update_playbook_performance(mem, {"symbol": "L5", "matched_playbook_ids": ["pb_track"]}, roi_pct=-20.0)
        self.assertFalse(mem["playbooks"][0]["active"])

    def test_x_signal_zero_key_degrades_gracefully(self):
        fake_rss = [{"author": "lookonchain", "text": "$TESTGEM whale buy", "engagement": 25, "source": "public_x_rss"}]
        with patch.object(config, "TWITTERAPI_IO_KEY", ""), \
             patch.object(config, "X_BEARER_TOKEN", ""), \
             patch.object(config, "TAVILY_API_KEY", ""), \
             patch.object(x_signal_engine, "_fetch_public_rss_and_social_bridge", return_value=(fake_rss, {"name": "public_x_rss", "ok": True, "count": 1})):
            res = x_signal_engine.collect_x_signals(["AI"], fast_mode=True)
            self.assertIn("public_x_rss", res["active_adapters"])
            self.assertTrue(any(t["symbol"] == "TESTGEM" for t in res["x_hot_tokens"]))


class TestRound2IntegrationAndWorkflow(unittest.TestCase):
    def test_missed_alpha_v10_skips_watchlist_and_scopes_offense_playbook_to_hot_lane(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                db = models.migrate_db_to_v10({})
                db["watchlist_value"] = [
                    models.normalize_watchlist_item({
                        "symbol": "INWL", "chain": "base", "contract": "0xinwl", "state": "WATCHING", "price": 1.0
                    })
                ]
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(db, f)

                mem = memory_store._default_memory()
                memory_store.record_rejections(mem, [{
                    "symbol": "OLD2X", "chain": "solana", "contract": "0xold2x", "track_lane": "hot",
                    "mc_wan": 150.0, "liq_wan": 8.0, "chg_6h": -18.0, "vol_accel_5m": 1.8, "buy_ratio_1h": 57.0,
                    "reject_stage": "hot_timing", "reject_reason": "6h深跌崩盘(-18.0%)",
                }])
                memory_store.save_memory(mem)

                fake_market = [
                    # 24h 内新币 -> 排除
                    {"symbol": "NEW24H", "chain": "solana", "contract": "0xnew24", "pool_age_hours": 12.0, "chg_24h": 300.0, "chg_7d": 300.0, "liq_usd": 50000.0, "mc_usd": 500000.0},
                    # 已在候选池 WATCHING -> 不应误判为漏网！
                    {"symbol": "INWL", "chain": "base", "contract": "0xinwl", "pool_age_hours": 80.0, "chg_24h": 150.0, "chg_7d": 150.0, "liq_usd": 200000.0, "mc_usd": 5000000.0},
                    # 真正漏网的 >24h 翻倍币 -> 命中 hot_timing 快照并生成限定 hot 轨的 offense Playbook
                    {"symbol": "OLD2X", "chain": "solana", "contract": "0xold2x", "pool_age_hours": 60.0, "chg_24h": 45.0, "chg_7d": 140.0, "liq_usd": 80000.0, "mc_usd": 1500000.0},
                ]
                with patch.object(job2, "scan_gecko_pools", return_value=fake_market), \
                     patch.object(job2, "scan_dexscreener_early_gems", return_value=[]), \
                     patch.object(missed_alpha_retro, "_fetch_coingecko_7d_double_ups", return_value=[]):
                    missed_alpha_retro.run(skip_llm=True)

                updated_mem = memory_store.load_memory()
                self.assertEqual(len(updated_mem["missed_alpha"]), 1)
                self.assertEqual(updated_mem["missed_alpha"][0]["symbol"], "OLD2X")
                self.assertEqual(updated_mem["missed_alpha"][0]["stage"], "hot_timing")
                off_pbs = [pb for pb in updated_mem["playbooks"] if pb["mode"] == "offense"]
                self.assertTrue(len(off_pbs) >= 1)
                self.assertEqual(off_pbs[0]["conditions"].get("track_lane"), "hot")
            finally:
                os.chdir(orig_cwd)

    def test_job2_lane_hot_mode_preserves_value_funnel_and_checks_watchlist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                db = models.migrate_db_to_v10({})
                db["funnel_stats"] = {"hot": {}, "value": {"raw": 12, "added_to_watchlist": 3}, "updated_at": "2026-12-20 10:00"}
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(db, f)

                with patch.object(job2.x_signal_engine, "collect_x_signals", return_value={"x_hot_tokens": [], "adapter_status": []}), \
                     patch.object(job2, "scan_x_triggered_gems", return_value=[]), \
                     patch.object(job2, "scan_value_protocol_candidates", return_value=[]), \
                     patch.object(job2, "scan_gecko_pools", return_value=[]), \
                     patch.object(job2, "scan_dexscreener_early_gems", return_value=[]), \
                     patch.object(job2, "build_dashboard") as mock_dash:
                    job2.run_job2(lane="hot")
                    mock_dash.assert_called_once()

                with open("docs/alpha_db.json", "r", encoding="utf-8") as f:
                    out = json.load(f)
                # hot 模式不得覆盖 value 轨历史漏斗统计
                self.assertEqual(out["funnel_stats"]["value"]["added_to_watchlist"], 3)
            finally:
                os.chdir(orig_cwd)

    def test_feishu_db_v10_weights_and_save_fields(self):
        evo = config.build_default_evolution_state()
        fdb = feishu_db.FeishuDB()
        hot_w = fdb.get_strategy_weights(evo, lane="hot")
        self.assertIn("momentum_5m_1h", hot_w)
        val_w = fdb.get_strategy_weights(evo, lane="value")
        self.assertIn("fundamentals", val_w)

        with patch.object(feishu_db, "TABLE_ID_ALPHA", "tbl_test"), \
             patch.object(feishu_db, "add_record", return_value=True) as mock_add:
            ok = fdb.save_alpha_project({
                "name": "Aero", "symbol": "AERO", "chain": "base", "contract": "0x1",
                "track_lane": "value", "promoted_from_watchlist": True, "fundamental_score": 88.0, "price": 1.2,
            })
            self.assertTrue(ok)
            sent_fields = mock_add.call_args[0][1]
            self.assertEqual(sent_fields["策略轨道"], "价值协议轨")
            self.assertEqual(sent_fields["来源候选池"], "是")
            self.assertEqual(sent_fields["基本面分"], 88.0)

    def test_daemon_runner_once_executes_all_jobs(self):
        with patch("job1_track_finder.run") as m1, \
             patch("job3_self_evolver.run") as m3, \
             patch("job2_project_hunter.run_job2") as m2, \
             patch("missed_alpha_retro.run") as m4:
            daemon_runner.run_forever(once=True)
            m1.assert_called_once()
            m3.assert_called_once()
            m2.assert_called_once()
            m4.assert_called_once()

    def test_github_workflow_yaml_contains_v10_modes_and_ledger_persistence(self):
        wf_path = os.path.join(".github", "workflows", "run_hunter.yml")
        self.assertTrue(os.path.exists(wf_path))
        with open(wf_path, "r", encoding="utf-8") as f:
            wf_text = f.read()
        for token in ("job2_project_hunter.py --lane hot", "job2_project_hunter.py --lane value", "job3_self_evolver.py --force", "preflight_check.py", "unittest discover -s tests", "git add -A docs"):
            self.assertIn(token, wf_text)


if __name__ == "__main__":
    unittest.main()
