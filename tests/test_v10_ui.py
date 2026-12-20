from datetime import datetime, timezone, timedelta
import json
import os
import tempfile
import unittest

import config
import memory_store
import models
import notifier


class TestV10DashboardUI(unittest.TestCase):
    def test_v10_dark_terminal_renders_dual_lane_watchlist_funnel_and_isolated_history(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                tz_bj = timezone(timedelta(hours=8))
                today_str = datetime.now(tz_bj).strftime("%Y-%m-%d")

                db = models.migrate_db_to_v10({
                    "evolution_state": {"schema_version": 9, "generation": 1500, "tactical_rules": ["涨1000%止损"]},
                    "projects": [
                        {"symbol": f"LEG{i}", "chain": "solana", "contract": f"0x{i:040x}", "price": 1.0, "status": "closed", "closed_roi_pct": -18.0, "found_at": "2026-11-10 10:00"}
                        for i in range(5)
                    ],
                })
                db["funnel_stats"] = {
                    "hot": {"raw": 120, "blacklist_or_dup": 20, "mc_liq": 60, "timing": 30, "security": 5, "ai_veto": 3, "selected": 2},
                    "value": {"watchlist_checked": 4, "watchlist_promoted": 1, "raw": 18, "mc_liq_age": 6, "fundamental_fail": 7, "deep_ai_fail": 2, "added_to_watchlist": 2, "direct_entry_ready": 1},
                }
                db["hot_tracks"] = [{"id": "ai-agent", "name": "AI Agent 协议", "change_24h": 11.2, "reason": "链上成交额激增"}]
                db["potential_tracks"] = [{"id": "defai", "name": "DeFAI 收益协议", "tvl_change_7d": 24.5, "reason": "TVL净流入+3笔VC融资"}]
                db["watchlist_value"] = [
                    models.normalize_watchlist_item({
                        "name": "PendleMini<script>alert(1)</script>",
                        "symbol": "PMINI",
                        "chain": "arbitrum",
                        "contract": "0x" + "1" * 40,
                        "price": 2.40,
                        "mc_usd": 18_000_000.0,
                        "liq_usd": 900_000.0,
                        "tvl_usd": 65_000_000.0,
                        "tvl_change_7d": 26.0,
                        "protocol_fees_24h": 35_000.0,
                        "mc_to_tvl": 0.28,
                        "ps_ratio": 1.4,
                        "fundamental_score": 89.0,
                        "ai_score": 85.0,
                        "state": "WATCHING",
                        "wait_reason": "短线过热(RSI=76)，等待回踩 $1.85~$2.05",
                        "target_entry_zone": {"pullback_low": 1.85, "pullback_high": 2.05, "breakout_above": 2.60, "invalidation_below": 1.55},
                        "kline_snapshot": {"rsi14": 76.0, "dist_ema20_pct": 14.5},
                        "deep_eval": {"verdict": "核心价值标的", "moat_summary": "利率衍生品细分龙头", "valuation_comment": "P/S 仅 1.4x 明显低估", "risk_flags": ["合约复杂度风险"]},
                    }),
                ]
                db["projects"] = [
                    models.normalize_project({
                        "name": "HotRocket", "symbol": "HROCK", "chain": "solana", "contract": "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM",
                        "track_lane": "hot", "price": 0.02, "mc_wan": 85.0, "liq_wan": 18.0, "vol_1h": 95000.0,
                        "vol_accel_5m": 3.2, "buy_ratio_1h": 64.5, "avg_tx_usd_1h": 210.0, "chg_5m": 4.2, "chg_1h": 12.5,
                        "score": 88.5, "entry_timing": "⚡ 5m资金爆量点火(3.2x)", "found_at": f"{today_str} 11:00",
                    }),
                    models.normalize_project({
                        "name": "AeroProto", "symbol": "AEROX", "chain": "base", "contract": "0x" + "2" * 40,
                        "track_lane": "value", "promoted_from_watchlist": True, "price": 1.79, "mc_wan": 1200.0, "liq_wan": 80.0,
                        "tvl_usd": 50_000_000.0, "tvl_change_7d": 18.0, "protocol_fees_24h": 42_000.0, "ps_ratio": 0.78,
                        "score": 86.0, "entry_timing": "💎 4H回调企稳击球区", "found_at": f"{today_str} 11:30",
                        "deep_eval": {"moat_summary": "Base 核心流动性枢纽", "valuation_comment": "现金流强劲"},
                    }),
                    models.normalize_project({
                        "name": "V10Past", "symbol": "PAST10", "chain": "base", "contract": "0x" + "3" * 40,
                        "track_lane": "value", "price": 1.0, "recommended_price": 1.0, "live_price": 1.45,
                        "effective_roi_pct": 45.0, "peak_roi_pct": 55.0, "roi_history": [0.0, 20.0, 45.0],
                        "trend_status": "✅ 移动止盈落袋", "score": 84.0, "found_at": "2026-12-18 09:00",
                    }),
                ]
                with open("docs/alpha_db.json", "w", encoding="utf-8") as f:
                    json.dump(db, f, ensure_ascii=False)

                mem = memory_store._default_memory()
                mem["playbooks"].append({
                    "id": "pb_1", "mode": "offense", "title": "二波放量反包豁免",
                    "conditions": {"track_lane": "hot", "min_liq_wan": 3.0}, "hits": 6, "wins": 4, "win_rate": 0.667, "active": True,
                })
                memory_store.save_memory(mem)

                notifier.build_dashboard("V10全量UI测试", "渲染成功")
                with open("docs/index.html", "r", encoding="utf-8") as f:
                    html_out = f.read()

                # 1. 深色金融终端标识与双轨进化中枢
                self.assertIn("V10.0 DUAL-LANE", html_out)
                self.assertIn("极速热点轨 (Hot Pulse)", html_out)
                self.assertIn("价值协议轨 (Value Protocol)", html_out)
                self.assertIn("查看本轮筛选漏斗诊断", html_out)
                self.assertIn("二波放量反包豁免", html_out)
                self.assertNotIn("涨1000%止损", html_out)

                # 2. 价值候选池 + XSS 转义防护
                self.assertIn("PMINI", html_out)
                self.assertNotIn("<script>alert(1)</script>", html_out)
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
                self.assertIn("目标回踩击球区", html_out)
                self.assertIn("RSI 76", html_out)

                # 3. 今日双轨信号（热点 m5 加速 + 价值候选池晋级 + 复制CA）
                self.assertIn("HROCK", html_out)
                self.assertIn("3.20x", html_out)
                self.assertIn("AEROX", html_out)
                self.assertIn("候选池晋级", html_out)
                self.assertIn("copyCA(", html_out)

                # 4. 双赛道雷达与历史隔离 Tab（V10 现役 vs V8/V9 历史基准库）
                self.assertIn("DeFAI 收益协议", html_out)
                self.assertIn("PAST10", html_out)
                self.assertIn("V8/V9 历史基准库 (5)", html_out)
                self.assertIn("LEG0", html_out)
                self.assertIn("<polyline", html_out)
            finally:
                os.chdir(orig_cwd)

    def test_empty_state_renders_cleanly_without_crash(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                os.makedirs("docs", exist_ok=True)
                notifier.build_dashboard()
                with open("docs/index.html", "r", encoding="utf-8") as f:
                    html_out = f.read()
                self.assertIn("价值协议候选池当前为空", html_out)
                self.assertIn("暂未触发满足 V10.0 双轨买点的标的", html_out)
            finally:
                os.chdir(orig_cwd)


if __name__ == "__main__":
    unittest.main()
