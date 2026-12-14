from datetime import datetime, timezone, timedelta
import json
import os
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import config
import daemon_runner
import job2_project_hunter as job2
import job3_self_evolver as job3
import llm_engine
import memory_store
import missed_alpha_retro
import models
import notifier
import x_signal_engine


class TestCorePipelineV72(unittest.TestCase):
    def test_extract_json_handles_think_and_fences(self):
        raw = '<think>reasoning...</think>\n```json\n{"ai_score": 85, "ok": true}\n```'
        parsed = llm_engine.extract_json(raw)
        self.assertEqual(parsed, {"ai_score": 85, "ok": True})

    def test_ask_ai_accepts_role_and_json_mode(self):
        with patch.object(llm_engine, "call_llm", return_value='{"ok": true}') as mock_call:
            res = llm_engine.ask_ai("test prompt", role="evolver_agent", json_mode=True)
            self.assertEqual(res, '{"ok": true}')
            mock_call.assert_called_once()
            _, kwargs = mock_call.call_args
            self.assertEqual(kwargs["agent_role"], "evolver_agent")
            self.assertTrue(kwargs["json_mode"])

    def test_v71_flexible_momentum_allows_healthy_high_pump_runner(self):
        guard = config.DEFAULT_EVOLUTION_STATE["guardrails"]
        healthy_runner = {
            "chg_1h": 8.0,
            "chg_6h": 25.0,
            "chg_24h": 85.0,
            "buy_ratio": 60.0,
            "mc_usd": 1200000.0,
            "vol_24h": 400000.0,
            "vol_1h": 35000.0,
            "buys_24h": 500,
            "sells_24h": 300,
            "pool_age_hours": 36.0,
        }
        ok, label, score, _ = job2.assess_entry_position(healthy_runner, guard, True)
        self.assertTrue(ok)
        self.assertIn("加速", label)
        self.assertGreater(score, 70.0)

    def test_price_cross_verification_blocks_single_source_90_dollar_outlier(self):
        resolved = job3.verify_and_resolve_price(
            symbol="CLAUDIA",
            chain="solana",
            contract="2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM",
            coin_id="",
            ref_price=0.006882,
            dex_quote=(90.5, 50000.0),
            gecko_quote=None,
        )
        self.assertIsNone(resolved)

        resolved_ok = job3.verify_and_resolve_price(
            symbol="CLAUDIA",
            chain="solana",
            contract="2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM",
            coin_id="",
            ref_price=0.006882,
            dex_quote=(0.0092, 380000.0),
            gecko_quote=(0.0091, 350000.0),
        )
        self.assertEqual(resolved_ok, 0.0092)

    def test_job3_cleans_corrupted_peak_and_records_verified_roi(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                sample_db = {
                    "evolution_state": dict(config.DEFAULT_EVOLUTION_STATE, generation=1),
                    "projects": [
                        {
                            "name": "Claudia",
                            "symbol": "CLAUDIA",
                            "chain": "solana",
                            "contract": "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM",
                            "price": 0.006882,
                            "recommended_price": 0.006882,
                            "peak_price": 90.5,
                            "peak_roi_pct": 1315007.4,
                            "mc_wan": 50.0,
                            "chg_24h": 15.0,
                            "buy_ratio": 58.0,
                            "roi_history": [0.0, 1315007.4],
                        }
                    ],
                }
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(sample_db, f)

                key = ("solana", "2j5sas7xy776qcbpypqbzjyqsatkifgrwjferthnw2zm")
                with patch.object(job3, "_batch_fetch_dexscreener_prices", return_value={key: (0.0092, 370000.0)}), \
                     patch.object(llm_engine, "ask_ai", return_value=""), \
                     patch.object(config, "TABLE_ID_ALPHA", ""), \
                     patch.object(config, "TABLE_ID_CONFIG", ""):
                    job3.run()

                with open("docs/alpha_db.json", "r", encoding="utf-8") as f:
                    updated = json.load(f)
                p0 = updated["projects"][0]
                self.assertEqual(p0["live_price"], 0.0092)
                self.assertAlmostEqual(p0["live_roi_pct"], 33.68, places=1)
                self.assertEqual(p0["peak_price"], 0.0092)
                self.assertEqual(p0["trend_status"], "主升浪")
            finally:
                os.chdir(orig_cwd)

    def test_notifier_splits_today_and_collapsible_history_with_sparkline(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                tz_bj = timezone(timedelta(hours=8))
                today_str = datetime.now(tz_bj).strftime("%Y-%m-%d")

                sample_db = {
                    "updated_at": f"{today_str} 12:00:00",
                    "evolution_state": config.DEFAULT_EVOLUTION_STATE,
                    "allocation_matrix": [],
                    "hot_keywords": [],
                    "vc_And_news": [],
                    "tracks": [],
                    "projects": [
                        {
                            "name": "TodayGem",
                            "symbol": "TDY",
                            "chain": "solana",
                            "contract": "0xtoday",
                            "price": 0.01,
                            "mc_wan": 80.0,
                            "liq_wan": 15.0,
                            "vol_wan": 40.0,
                            "score": 88.0,
                            "found_at": f"{today_str} 11:05",
                        },
                        {
                            "name": "HistGem",
                            "symbol": "HST",
                            "chain": "bsc",
                            "contract": "0xhist",
                            "price": 0.02,
                            "recommended_price": 0.02,
                            "live_price": 0.03,
                            "live_roi_pct": 50.0,
                            "roi_history": [0.0, 20.0, 50.0],
                            "trend_status": "主升浪",
                            "mc_wan": 120.0,
                            "liq_wan": 25.0,
                            "vol_wan": 60.0,
                            "score": 84.5,
                            "found_at": "2026-11-20 09:05",
                        },
                    ],
                }
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(sample_db, f)

                notifier.build_dashboard()
                with open("docs/index.html", "r", encoding="utf-8") as f:
                    html_out = f.read()

                self.assertIn("TDY", html_out)
                self.assertIn("2026-11-20", html_out)
                self.assertIn("<details class=\"history-day", html_out)
                self.assertIn("<polyline", html_out)
                self.assertIn("主升浪", html_out)
            finally:
                os.chdir(orig_cwd)


class TestV8UpgradePipeline(unittest.TestCase):
    def test_multi_model_routing_and_gemini_native_protocol(self):
        spec = config._parse_model_spec("openrouter:anthropic/claude-3.5-sonnet", "glm", "glm-4-flash")
        self.assertEqual(spec, {"provider": "openrouter", "model": "anthropic/claude-3.5-sonnet"})
        self.assertTrue(llm_engine._is_reasoning_model("deepseek-reasoner"))

        llm_engine.reset_circuit_breaker()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"ok": "gemini"}'}]}}]
        }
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
            self.assertEqual(llm_engine.get_last_llm_meta()["provider"], "gemini")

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
            res1 = llm_engine.call_llm("cio_judge", "sys", "usr")
            self.assertEqual(res1, "ok-fallback")
            self.assertEqual(mock_post.call_count, 2)

            mock_post.reset_mock()
            mock_post.side_effect = [ok_resp]
            res2 = llm_engine.call_llm("cio_judge", "sys", "usr")
            self.assertEqual(res2, "ok-fallback")
            # deepseek 已熔断，第二次调用直接命中 openai（仅1次请求）
            self.assertEqual(mock_post.call_count, 1)

    def test_word_boundary_classifier_prevents_meme_misclassification(self):
        fake_ai_meme = {
            "name": "BRAINROT",
            "symbol": "BROT",
            "mc_usd": 300_000.0,
            "liq_usd": 25_000.0,
            "pool_age_hours": 5.0,
        }
        p_type, _ = job2.classify_project_and_track(fake_ai_meme, ["AI Agent"], ["ai"])
        self.assertEqual(p_type, "🌪️ 高波Meme")

    def test_memory_store_playbook_and_deadcat_exemption(self):
        mem = memory_store._default_memory()
        memory_store.upsert_playbooks(mem, [{
            "title": "二波洗盘突破豁免",
            "condition_desc": "币龄>24h、买盘>=55%且流动性>=3万时豁免6h深洗盘",
            "conditions": {"min_pool_age_hours": 24.0, "min_liq_wan": 3.0, "min_buy_ratio": 55.0},
            "action": "exempt_deadcat",
            "score_delta": 5.0,
        }], mode="offense")

        candidate = {
            "symbol": "WAVE2",
            "chain": "solana",
            "contract": "0xwave2",
            "mc_wan": 120.0,
            "liq_wan": 6.0,
            "liq_usd": 60_000.0,
            "mc_usd": 1_200_000.0,
            "vol_24h": 300_000.0,
            "vol_1h": 25_000.0,
            "buys_24h": 400,
            "sells_24h": 250,
            "buy_ratio": 58.0,
            "chg_1h": 4.5,
            "chg_6h": -16.0,
            "chg_24h": 12.0,
            "pool_age_hours": 40.0,
        }
        ctx = memory_store.retrieve_relevant_context(mem, candidate)
        self.assertTrue(ctx["exempt_deadcat"])

        guard = config.DEFAULT_EVOLUTION_STATE["guardrails"]
        ok_default, _, _, _ = job2.assess_entry_position(candidate, guard, True, exempt_deadcat=False)
        self.assertFalse(ok_default)

        ok_exempt, label, _, _ = job2.assess_entry_position(candidate, guard, True, exempt_deadcat=True)
        self.assertTrue(ok_exempt)
        self.assertIn("二波", label)

    def test_job3_virtual_settlement_and_deterministic_rollback(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                sample_db = {
                    "evolution_state": {
                        **config.DEFAULT_EVOLUTION_STATE,
                        "generation": 5,
                        "best_generation": 2,
                        "best_expectancy_pct": 25.0,
                        "consecutive_degradations": 2,
                        "best_guardrails": {**config.DEFAULT_EVOLUTION_STATE["guardrails"], "max_meme_mc_wan": 350.0},
                        "best_weights": dict(config.DEFAULT_EVOLUTION_STATE["weights"]),
                    },
                    "projects": [
                        # 触发止盈 (+70% >= 60%)
                        {
                            "symbol": "WIN1", "chain": "solana", "contract": "0xwin1",
                            "price": 1.0, "recommended_price": 1.0, "take_profit_pct": 60.0,
                            "stop_loss_pct": -18.0, "mc_wan": 80.0, "buy_ratio": 58.0, "chg_24h": 20.0,
                            "found_at": "2026-11-30 10:00",
                        },
                        # 4个止损样本拉低期望触发第3次恶化 -> 自动回滚到 best_guardrails (350.0)
                        *[
                            {
                                "symbol": f"LOSS{i}", "chain": "solana", "contract": f"0xloss{i}",
                                "price": 1.0, "recommended_price": 1.0, "take_profit_pct": 60.0,
                                "stop_loss_pct": -18.0, "mc_wan": 450.0, "buy_ratio": 54.0, "chg_24h": 70.0,
                                "found_at": "2026-11-30 10:00",
                            }
                            for i in range(4)
                        ],
                    ],
                }
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(sample_db, f)

                quotes = {("solana", "0xwin1"): (1.70, 100000.0)}
                for i in range(4):
                    quotes[("solana", f"0xloss{i}")] = (0.75, 100000.0)

                with patch.object(job3, "_batch_fetch_dexscreener_prices", return_value=quotes), \
                     patch.object(config, "TABLE_ID_ALPHA", ""), \
                     patch.object(config, "TABLE_ID_CONFIG", ""):
                    job3.run(skip_llm=True)

                with open("docs/alpha_db.json", "r", encoding="utf-8") as f:
                    out = json.load(f)

                p_win = next(p for p in out["projects"] if p["symbol"] == "WIN1")
                self.assertEqual(p_win["status"], "closed")
                self.assertEqual(p_win["close_reason"], "take_profit")
                self.assertAlmostEqual(p_win["closed_roi_pct"], 70.0, places=1)
                # 验证已自动回滚至最优代 Gen #2 的 max_meme_mc_wan=350.0
                self.assertEqual(out["evolution_state"]["guardrails"]["max_meme_mc_wan"], 350.0)
                self.assertEqual(out["evolution_state"]["closed_count"], 5)
            finally:
                os.chdir(orig_cwd)

    def test_missed_alpha_excludes_24h_new_launches_and_diagnoses_snapshot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump({"evolution_state": config.DEFAULT_EVOLUTION_STATE, "projects": [], "hot_keywords": []}, f)

                mem = memory_store._default_memory()
                memory_store.record_rejections(mem, [{
                    "symbol": "OLD2X",
                    "chain": "solana",
                    "contract": "0xold2x",
                    "mc_wan": 150.0,
                    "liq_wan": 8.0,
                    "chg_6h": -18.0,
                    "reject_stage": "entry_timing",
                    "reject_reason": "6h暴跌崩盘走势(-18.0%)",
                }])
                memory_store.save_memory(mem)

                fake_market = [
                    # 24h 内新币，即使涨 300% 也必须排除！
                    {"symbol": "NEW24H", "chain": "solana", "contract": "0xnew24", "pool_age_hours": 12.0, "chg_24h": 300.0, "chg_7d": 300.0, "liq_usd": 50000.0, "mc_usd": 500000.0},
                    # >24h 币龄且 7d 涨幅 140% -> 必须纳入并命中 entry_timing 快照！
                    {"symbol": "OLD2X", "chain": "solana", "contract": "0xold2x", "pool_age_hours": 60.0, "chg_24h": 45.0, "chg_7d": 140.0, "liq_usd": 80000.0, "mc_usd": 1500000.0},
                ]
                with patch.object(job2, "scan_gecko_pools", return_value=fake_market), \
                     patch.object(job2, "scan_dexscreener_early_gems", return_value=[]), \
                     patch.object(missed_alpha_retro, "_fetch_coingecko_7d_double_ups", return_value=[]):
                    missed_alpha_retro.run(skip_llm=True)

                updated_mem = memory_store.load_memory()
                self.assertEqual(len(updated_mem["missed_alpha"]), 1)
                self.assertEqual(updated_mem["missed_alpha"][0]["symbol"], "OLD2X")
                self.assertEqual(updated_mem["missed_alpha"][0]["stage"], "entry_timing")
                self.assertTrue(any(pb["mode"] == "offense" for pb in updated_mem["playbooks"]))
            finally:
                os.chdir(orig_cwd)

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




class TestV9UpgradePipeline(unittest.TestCase):
    def test_x_signal_entity_extraction_and_mindshare_aggregation(self):
        sol_ca = "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM"
        evm_ca = "0x1234567890abcdef1234567890abcdef12345678"
        text = f"Smart money rotating into $ALPHA and $AIXBT! CA: {sol_ca} and {evm_ca} #Solana"
        ent = x_signal_engine.extract_entities_from_text(text)
        self.assertIn("ALPHA", ent["tickers"])
        self.assertIn("AIXBT", ent["tickers"])
        found_cas = [c["contract"].lower() for c in ent["contracts"]]
        self.assertIn(sol_ca.lower(), found_cas)
        self.assertIn(evm_ca.lower(), found_cas)

        posts = [
            {"author": "ansem", "text": f"Bullish $ALPHA {sol_ca}", "likes": 120, "retweets": 40, "tier": "tier1"},
            {"author": "blknoiz06", "text": f"$ALPHA breaking out {sol_ca}", "likes": 85, "retweets": 25, "tier": "tier1"},
            {"author": "ansem", "text": f"$ALPHA duplicate author post", "likes": 10, "retweets": 2, "tier": "tier1"},
        ]
        hot = x_signal_engine.aggregate_mindshare(posts)
        self.assertTrue(len(hot) >= 1)
        top = next(t for t in hot if t["symbol"] == "ALPHA")
        self.assertEqual(top["unique_authors"], 2)
        self.assertGreater(top["mindshare_score"], 0)

        matched = x_signal_engine.match_token_x_signal("ALPHA", sol_ca, hot)
        self.assertGreater(matched["mindshare_score"], 0)
        self.assertEqual(matched["unique_authors"], 2)

    def test_x_signal_zero_key_degrades_gracefully(self):
        fake_rss = [{"author": "lookonchain", "text": "$TESTGEM whale buy", "likes": 20, "retweets": 5, "source": "public_rss"}]
        with patch.object(config, "TWITTERAPI_IO_KEY", ""), \
             patch.object(config, "X_BEARER_TOKEN", ""), \
             patch.dict(config.LLM_API_KEYS, {"xai": ""}), \
             patch.object(config, "TAVILY_API_KEY", ""), \
             patch.object(x_signal_engine, "_fetch_public_rss_and_social_bridge", return_value=(fake_rss, {"name": "public_rss", "ok": True, "count": 1})):
            res = x_signal_engine.collect_x_signals(["AI"], fast_mode=True)
            self.assertIn("public_rss", res["active_adapters"])
            self.assertTrue(any(t["symbol"] == "TESTGEM" for t in res["x_hot_tokens"]))

    def test_memory_playbook_sanitize_shadow_backtest_and_auto_disable(self):
        broken = {
            "title": "LLM幻觉字段与反转规则",
            "condition_desc": "买盘超过55%且24h暴涨时触发",
            "conditions": {
                "max_24h_gain": 80.0,
                "max_meme_mc_wan": 300.0,
                "max_buy_ratio": 55.0,
                "unknown_hallucinated_key": 999,
            },
            "action": "penalize",
            "score_delta": -8.0,
        }
        cleaned = memory_store.sanitize_playbook(broken, mode="defense")
        self.assertIsNotNone(cleaned)
        conds = cleaned["conditions"]
        self.assertIn("min_chg_24h", conds)
        self.assertIn("min_mc_wan", conds)
        self.assertNotIn("unknown_hallucinated_key", conds)
        # 描述说“买盘超过55%”但误写了 max_buy_ratio -> 自动纠偏为 min_buy_ratio
        self.assertIn("min_buy_ratio", conds)
        self.assertNotIn("max_buy_ratio", conds)

        # 影子回测：如果一条 defense 规则命中了过多历史赢家而几乎没拦住输家，应被拦截
        mem = memory_store._default_memory()
        for i in range(4):
            mem["cases"].append({
                "symbol": f"W{i}", "outcome": "win", "roi_pct": 80.0,
                "mc_wan": 100.0, "buy_ratio": 60.0, "chg_24h": 20.0,
            })
        bad_rule = {
            "id": "pb_bad", "title": "误杀赢家规则", "mode": "defense",
            "conditions": {"min_mc_wan": 50.0, "max_mc_wan": 200.0},
            "action": "penalize", "score_delta": -10.0, "active": True,
        }
        ok, _ = memory_store.shadow_backtest_playbook(mem, bad_rule)
        self.assertFalse(ok)

        # 真实记账与自动停用：命中 5 次且胜率 < 30% 自动 active=False
        mem["playbooks"].append({
            "id": "pb_track", "title": "测试追踪规则", "mode": "offense",
            "conditions": {"min_mc_wan": 50.0}, "action": "boost", "score_delta": 5.0,
            "hits": 4, "wins": 1, "active": True,
        })
        proj = {"symbol": "L5", "matched_playbook_ids": ["pb_track"]}
        updated = memory_store.update_playbook_performance(mem, proj, roi_pct=-20.0)
        self.assertEqual(updated, 1)
        pb = next(p for p in mem["playbooks"] if p["id"] == "pb_track")
        self.assertEqual(pb["hits"], 5)
        self.assertEqual(pb["wins"], 1)
        self.assertFalse(pb["active"])

    def test_job2_fail_closed_security_and_strict_value_classification(self):
        # 1. 微盘 (<100万刀) 安全接口异常应 fail-closed 拦截
        with patch.object(job2._SESSION, "get", side_effect=RuntimeError("timeout")):
            ok, msg = job2.check_token_security("solana", "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM", mc_usd=500_000.0)
            self.assertFalse(ok)
            self.assertIn("微盘", msg)

        # 2. 无真实基本面 (无TVL/无Fees/无GitHub/无VC) 的代币不得被误标为 🏛️ 叙事价值
        fake_value = {
            "name": "AI Protocol Agent",
            "symbol": "AIPA",
            "mc_usd": 4_000_000.0,
            "liq_usd": 300_000.0,
            "pool_age_hours": 200.0,
            "commits_4w": 0,
            "tvl_usd": 0.0,
            "protocol_fees_24h": 0.0,
            "vc_hits": [],
        }
        p_type, _ = job2.classify_project_and_track(fake_value, ["AI Agent"], ["ai"])
        self.assertEqual(p_type, "🌪️ 高波Meme")

        # 有真实 DeFiLlama TVL/Fees 的协议才可归类为 🏛️ 叙事价值
        real_value = dict(fake_value, tvl_usd=15_000_000.0, protocol_fees_24h=45_000.0)
        p_type2, _ = job2.classify_project_and_track(real_value, ["AI Agent"], ["ai"])
        self.assertEqual(p_type2, "🏛️ 叙事价值")

    def test_job3_trailing_take_profit_breakeven_and_v8_unsticking(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                sample_db = {
                    "evolution_state": {
                        **config.DEFAULT_EVOLUTION_STATE,
                        "schema_version": 8,
                        "generation": 1500,
                        "last_evolved_closed_count": 0,
                        "guardrails": {
                            **config.DEFAULT_EVOLUTION_STATE["guardrails"],
                            "max_meme_mc_wan": 200.0,
                            "min_score_threshold": 75.0,
                            "max_24h_pump_limit": 50.0,
                        },
                    },
                    "projects": [
                        # 峰值 +80%，回落至 +55% (回撤 25% >= 15%) -> 触发移动止盈 trailing_take_profit
                        {
                            "symbol": "TRAIL1", "chain": "solana", "contract": "0xtrail1",
                            "price": 1.0, "recommended_price": 1.0, "peak_price": 1.80, "peak_roi_pct": 80.0,
                            "take_profit_pct": 120.0, "stop_loss_pct": -18.0, "mc_wan": 80.0,
                            "found_at": "2026-12-01 10:00",
                        },
                        # 峰值 +40% (>= 35%)，回落至 +2% (<= +3%) -> 触发保本平仓 breakeven_stop
                        {
                            "symbol": "BE1", "chain": "solana", "contract": "0xbe1",
                            "price": 1.0, "recommended_price": 1.0, "peak_price": 1.40, "peak_roi_pct": 40.0,
                            "take_profit_pct": 120.0, "stop_loss_pct": -18.0, "mc_wan": 80.0,
                            "found_at": "2026-12-01 10:00",
                        },
                    ],
                }
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(sample_db, f)

                quotes = {
                    ("solana", "0xtrail1"): (1.55, 100000.0),
                    ("solana", "0xbe1"): (1.02, 100000.0),
                }
                with patch.object(job3, "_batch_fetch_dexscreener_prices", return_value=quotes),                      patch.object(config, "TABLE_ID_ALPHA", ""),                      patch.object(config, "TABLE_ID_CONFIG", ""):
                    job3.run(skip_llm=True)

                with open("docs/alpha_db.json", "r", encoding="utf-8") as f:
                    out = json.load(f)

                p_trail = next(p for p in out["projects"] if p["symbol"] == "TRAIL1")
                p_be = next(p for p in out["projects"] if p["symbol"] == "BE1")
                self.assertEqual(p_trail["status"], "closed")
                self.assertEqual(p_trail["close_reason"], "trailing_take_profit")
                self.assertEqual(p_be["status"], "closed")
                self.assertEqual(p_be["close_reason"], "breakeven_stop")
                # 验证 V8 贴墙护栏已自动解冻并升级至 schema_version=9
                self.assertEqual(out["evolution_state"]["schema_version"], 9)
                self.assertGreater(out["evolution_state"]["guardrails"]["max_meme_mc_wan"], 200.0)
            finally:
                os.chdir(orig_cwd)


if __name__ == "__main__":
    unittest.main()
