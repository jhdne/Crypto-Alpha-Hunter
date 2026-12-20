import json
import os
import tempfile
import unittest
from unittest.mock import patch

import config
import job1_track_finder as job1
import job2_project_hunter as job2
import job3_self_evolver as job3
import llm_engine
import memory_store
import models
import watchlist_engine
import x_signal_engine


def _make_candles(prices: list, volumes: list = None):
    vols = volumes or [10000.0] * len(prices)
    out = []
    for i, p in enumerate(prices):
        prev = prices[i - 1] if i > 0 else p
        out.append({
            "ts": 1700000000 + i * 14400,
            "open": prev,
            "high": max(prev, p) * 1.01,
            "low": min(prev, p) * 0.99,
            "close": p,
            "volume": vols[i],
        })
    return out


class TestV10CoreEngine(unittest.TestCase):
    def test_v9_to_v10_migration_archives_80_legacy_projects_cleanly(self):
        legacy_db = {
            "evolution_state": {"schema_version": 9, "generation": 1520, "tactical_rules": ["涨1000%止损"]},
            "projects": [
                {"symbol": f"OLD{i}", "chain": "solana", "contract": f"0xold{i}", "price": 1.0, "status": "closed", "closed_roi_pct": -18.0}
                for i in range(80)
            ],
        }
        migrated = models.migrate_db_to_v10(legacy_db)
        self.assertEqual(migrated["schema_version"], 10)
        self.assertEqual(len(migrated["archived_projects"]), 80)
        self.assertEqual(len(migrated["projects"]), 0)
        self.assertEqual(len(migrated["watchlist_value"]), 0)
        self.assertIn("hot", migrated["evolution_state"]["lanes"])
        self.assertIn("value", migrated["evolution_state"]["lanes"])
        # 幂等校验：再次迁移不清空现役池
        migrated["projects"].append(models.normalize_project({"symbol": "NEW1", "chain": "base", "contract": "0xnew1"}))
        migrated2 = models.migrate_db_to_v10(migrated)
        self.assertEqual(len(migrated2["projects"]), 1)
        self.assertEqual(len(migrated2["archived_projects"]), 80)

    def test_x_signal_entity_extraction_and_no_paid_ad_source(self):
        sol_ca = "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM"
        evm_ca = "0x1234567890abcdef1234567890abcdef12345678"
        ent = x_signal_engine.extract_entities_from_text(f"Whales accumulating $AERO {evm_ca} and $SOLX {sol_ca}")
        self.assertIn("AERO", ent["tickers"])
        self.assertIn("SOLX", ent["tickers"])
        found_cas = {c["contract"].lower() for c in ent["contracts"]}
        self.assertIn(evm_ca.lower(), found_cas)
        self.assertIn(sol_ca.lower(), found_cas)

    def test_job1_potential_sector_quant_discovery(self):
        cat_stats = {
            "DeFAI": {"tvl": 80_000_000.0, "weighted_chg7": 80_000_000.0 * 18.5, "rising_cnt": 5, "total_cnt": 6},
            "SmallJunk": {"tvl": 2_000_000.0, "weighted_chg7": 2_000_000.0 * 50.0, "rising_cnt": 1, "total_cnt": 1},
        }
        res = job1.build_potential_sectors_quant(cat_stats, {"DeFAI": 3})
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["name"], "DeFAI")
        self.assertEqual(res[0]["vc_deals_recent"], 3)
        self.assertGreater(res[0]["potential_score"], 85.0)

    def test_hot_pulse_m5_acceleration_and_anti_wash_trading(self):
        g = config.HOT_LANE_DEFAULTS["guardrails"]
        wash_bot = {
            "vol_1h": 15000.0, "vol_24h": 100000.0, "vol_accel_5m": 3.0,
            "buy_ratio_1h": 72.0, "buys_1h": 900, "sells_1h": 300, "avg_tx_usd_1h": 12.5,
            "chg_5m": 4.0, "chg_1h": 12.0, "chg_6h": 15.0, "chg_24h": 30.0, "liq_usd": 50000.0, "pool_age_hours": 4.0,
        }
        ok_bot, _, _, reason = job2.assess_hot_pulse_entry(wash_bot, g)
        self.assertFalse(ok_bot)
        self.assertIn("刷单", reason)

        real_hot = {
            "vol_1h": 85000.0, "vol_24h": 250000.0, "vol_accel_5m": 2.8,
            "buy_ratio_1h": 62.0, "buys_1h": 180, "sells_1h": 110, "avg_tx_usd_1h": 293.0,
            "chg_5m": 3.2, "chg_1h": 14.0, "chg_6h": 18.0, "chg_24h": 40.0, "liq_usd": 120000.0, "pool_age_hours": 6.0,
        }
        ok_hot, label, score, _ = job2.assess_hot_pulse_entry(real_hot, g)
        self.assertTrue(ok_hot)
        self.assertIn("爆量点火", label)
        self.assertGreaterEqual(score, 90.0)

    def test_value_watchlist_state_machine_overheated_then_promoted_on_pullback(self):
        overheated = _make_candles([1.0 + i * 0.03 for i in range(40)])
        timing_hot = watchlist_engine.evaluate_value_entry_timing({"price": overheated[-1]["close"]}, overheated)
        self.assertFalse(timing_hot["ready"])
        self.assertIn("过热", timing_hot["wait_reason"])
        self.assertGreater(timing_hot["target_entry_zone"]["pullback_high"], 0)

        wl = watchlist_engine.upsert_watchlist_candidate([], {
            "name": "AeroProto", "symbol": "AEROX", "chain": "base", "contract": "0xaerox",
            "pool_address": "0xpool", "price": 2.17, "mc_usd": 15_000_000.0, "liq_usd": 800_000.0,
            "tvl_usd": 60_000_000.0, "tvl_change_7d": 22.0, "fundamental_score": 84.0, "ai_score": 82.0,
        }, timing_hot)
        self.assertEqual(len(wl), 1)
        self.assertEqual(wl[0]["state"], "WATCHING")

        pullback_prices = [1.0 + i * 0.04 for i in range(30)] + [2.16 - i * 0.045 for i in range(10)] + [1.79]
        pullback_candles = _make_candles(pullback_prices)
        updated_wl, promoted = watchlist_engine.refresh_watchlist_and_promote(
            wl,
            active_keys=set(),
            ohlcv_fetcher=lambda c, p, ca: pullback_candles,
            dex_fetcher=lambda c, ca: {"price": 1.79, "liq_usd": 800_000.0, "mc_usd": 12_000_000.0},
        )
        self.assertEqual(len(promoted), 1)
        self.assertEqual(promoted[0]["symbol"], "AEROX")
        self.assertEqual(updated_wl[0]["state"], "ENTRY_READY")

        wl_bad = watchlist_engine.upsert_watchlist_candidate([], {
            "name": "BadTVL", "symbol": "BADT", "chain": "base", "contract": "0xbadt",
            "price": 1.0, "mc_usd": 5_000_000.0, "liq_usd": 200_000.0, "tvl_usd": 10_000_000.0, "tvl_change_7d": 15.0,
        }, timing_hot)
        updated_bad, promoted_bad = watchlist_engine.refresh_watchlist_and_promote(
            wl_bad,
            active_keys=set(),
            value_leads_map={"BADT": {"tvl_usd": 6_000_000.0, "tvl_change_7d": -32.0}},
            ohlcv_fetcher=lambda c, p, ca: overheated,
            dex_fetcher=lambda c, ca: {"price": 1.0, "liq_usd": 200_000.0},
        )
        self.assertEqual(len(promoted_bad), 0)
        self.assertEqual(updated_bad[0]["state"], "INVALIDATED")

    def test_partial_take_profit_and_real_trailing_stop_not_shadowed(self):
        p = models.normalize_project({
            "symbol": "RUN1", "chain": "solana", "contract": "0xrun1", "track_lane": "hot",
            "price": 1.0, "recommended_price": 1.0, "found_at": "2026-12-20 10:00",
        })
        exit_cfg = config.HOT_LANE_DEFAULTS["exit_params"]
        job3.apply_dual_track_exit_engine(p, 1.45, 3.0, exit_cfg, "2026-12-20 13:00")
        self.assertEqual(p["status"], "open")
        self.assertTrue(p["partial_tp_taken"])
        self.assertAlmostEqual(p["partial_tp_roi_pct"], 45.0, places=1)

        job3.apply_dual_track_exit_engine(p, 2.20, 6.0, exit_cfg, "2026-12-20 16:00")
        self.assertEqual(p["status"], "open")
        self.assertAlmostEqual(p["peak_roi_pct"], 120.0, places=1)

        job3.apply_dual_track_exit_engine(p, 2.02, 8.0, exit_cfg, "2026-12-20 18:00")
        self.assertEqual(p["status"], "closed")
        self.assertEqual(p["close_reason"], "trailing_take_profit")
        self.assertAlmostEqual(p["closed_roi_pct"], 73.5, places=1)

    def test_monotonic_ledger_breaks_80_item_deadlock_and_decouples_mfe_vs_exit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                ledger = memory_store._default_ledger()
                for i in range(80):
                    ledger["trades"].append({
                        "trade_id": f"hist_{i}", "symbol": f"H{i}", "track_lane": "hot",
                        "peak_roi_pct": 10.0, "realized_roi_pct": -15.0, "chg_24h": 50.0, "vol_accel_5m": 1.2, "buy_ratio_1h": 54.0,
                    })
                ledger["total_closed_ever"] = 80
                ledger["lane_counts"] = {"hot": 80, "value": 0}
                memory_store.save_ledger(ledger)

                db = models.migrate_db_to_v10({})
                db["evolution_state"]["lanes"]["hot"]["last_evolved_total_closed"] = 80
                db["evolution_state"]["lanes"]["hot"]["total_closed_ever"] = 80
                for i in range(5):
                    db["projects"].append(models.normalize_project({
                        "trade_id": f"new_hot_{i}", "symbol": f"NH{i}", "chain": "solana", "contract": f"0xnh{i}",
                        "track_lane": "hot", "price": 1.0, "recommended_price": 1.0, "peak_price": 1.60, "peak_roi_pct": 60.0,
                        "status": "open", "found_at": "2026-12-19 00:00",
                    }))
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(db, f)

                quotes = {("solana", f"0xnh{i}"): (0.95, 100000.0) for i in range(5)}
                with patch.object(job3, "_batch_fetch_dexscreener_prices", return_value=quotes), \
                     patch.object(config, "TABLE_ID_ALPHA", ""):
                    job3.run(skip_llm=True)

                with open("docs/alpha_db.json", "r", encoding="utf-8") as f:
                    out = json.load(f)
                hot_evo = out["evolution_state"]["lanes"]["hot"]
                self.assertEqual(hot_evo["total_closed_ever"], 85)
                self.assertEqual(hot_evo["generation"], 2)
                rules_joined = " ".join(out["evolution_state"]["tactical_rules"])
                self.assertNotIn("1000%", rules_joined)
                self.assertIn("热点轨硬闸门", rules_joined)
                self.assertNotIn("绩效平稳", hot_evo["evolution_reason"])
            finally:
                os.chdir(orig_cwd)


    def test_decoupled_evolution_optimizes_exit_only_when_mfe_is_high(self):
        lane_evo = config.build_default_evolution_state()["lanes"]["hot"]
        orig_guardrails = dict(lane_evo["guardrails"])
        orig_partial_tp = lane_evo["exit_params"]["partial_tp_trigger_pct"]
        orig_retrace = lane_evo["exit_params"]["trailing_retrace_pct"]

        # 6 笔高 MFE(峰值+50%) 但因退出过晚最终只赚+2%或微亏-5% -> 选币没错，退出漏水
        trades = [
            {"realized_roi_pct": -4.0, "peak_roi_pct": 52.0, "chg_24h": 30.0, "vol_accel_5m": 2.2, "buy_ratio_1h": 58.0},
            {"realized_roi_pct": 2.0, "peak_roi_pct": 48.0, "chg_24h": 25.0, "vol_accel_5m": 2.1, "buy_ratio_1h": 57.0},
            {"realized_roi_pct": -6.0, "peak_roi_pct": 45.0, "chg_24h": 35.0, "vol_accel_5m": 2.3, "buy_ratio_1h": 59.0},
            {"realized_roi_pct": 3.0, "peak_roi_pct": 60.0, "chg_24h": 28.0, "vol_accel_5m": 2.5, "buy_ratio_1h": 60.0},
            {"realized_roi_pct": -3.0, "peak_roi_pct": 42.0, "chg_24h": 20.0, "vol_accel_5m": 2.0, "buy_ratio_1h": 56.0},
            {"realized_roi_pct": 1.0, "peak_roi_pct": 55.0, "chg_24h": 22.0, "vol_accel_5m": 2.4, "buy_ratio_1h": 58.0},
        ]
        metrics = job3.compute_lane_metrics(trades, mfe_threshold=25.0)
        self.assertGreaterEqual(metrics["mfe_hit_rate_pct"], 90.0)
        self.assertLess(metrics["profit_capture_ratio"], 20.0)

        new_g, new_ex, _, notes = job3.optimize_lane_decoupled("hot", trades, lane_evo, metrics)
        # 入场护栏必须原封不动！
        self.assertEqual(new_g, orig_guardrails)
        # 仅收紧分批止盈触发线与移动回撤比例
        self.assertLess(new_ex["partial_tp_trigger_pct"], orig_partial_tp)
        self.assertLess(new_ex["trailing_retrace_pct"], orig_retrace)
        self.assertTrue(any("退出优化" in n for n in notes))


if __name__ == "__main__":
    unittest.main()
