# Crypto Alpha Hunter V10.0

全周期链上加密 Alpha 自动化捕获与真进化终端（**极速热点脉冲轨 × 链上中小市值价值协议深挖与候选池状态机 × 持久化单调账本解耦进化**），原生适配 **GitHub Actions + GitHub Pages + cron-job.org** 24/7 运行，100% 无损兼容并归档已有 V8/V9 `docs/alpha_db.json`。

## V10.0 核心重构亮点

1. **彻底根治策略停滞进化与幻觉污染 (`job3_self_evolver.py` + `memory_store.py`)**
   - **持久化单调递增账本 (`docs/trade_ledger.json`)：** 解除 `projects[:80]` 截断导致的 `80 - 80 = 0` 门控死锁，双轨独立追踪 `total_closed_ever` 并按门控（热点轨 5 笔 / 价值轨 3 笔）持续进化。
   - **真分批止盈 + 无上限移动止盈：** 移除遮蔽移动止盈的固定 60% 封顶止盈；热点轨 `+40%` 止盈 50% 并抬升保本止损，剩余仓位从 `+50%` 起按 `15%` 回撤追踪；价值轨 `+50%` 止盈 40%，宽止损 `-25%`，最长持仓 30 天。
   - **选币 MFE 与退出捕获解耦进化：** 高 MFE 但低利润捕获时**只优化退出参数，不收紧入场闸门**；全部生效铁律由代码从真实护栏与影子回测 Playbook 合成，消灭“涨 1000% 止损”等 LLM 幻觉污染。
   - **历史无损隔离归档：** 首次运行自动将原 V8/V9 的 80 笔记录完整迁入 `archived_projects` 供看板只读查阅，V10 双轨干净起跑。
2. **极速热点脉冲轨 (`job2_project_hunter.py --lane hot`)**
   - 彻底移除 DexScreener 付费广告源（`token-boosts` / `token-profiles`），优先使用 `TAVILY_API_KEY` + GeckoTerminal/DexScreener 原生 **`m5` 成交额增速（`vol_accel_5m`）、`h1` 买卖比与 1h 均笔成交额（反微额刷单）**。
   - 热点轨采用单次极速核验 LLM（`fast_hot_evaluate`），大幅降低延迟；同时每轮轻量巡检价值候选池买点。
3. **热点/潜力双赛道 + 链上中小市值价值协议深挖 + 候选池状态机 (`job1` + `job2` + `watchlist_engine.py`)**
   - `job1` 新增 DeFiLlama 分类 7 日 TVL 净流入 + 一级 VC 融资聚集定量挖掘，分离产出「已爆发热点赛道」与「资金潜伏潜力赛道」，并保留协议精确合约地址防同名假币。
   - `job2` 价值轨严格执行**“先补全基本面（DeFiLlama TVL/Fees + `COINGECKO_API_KEY` FDV/GitHub + `TAVILY_API_KEY` 尽调）→ 3-Agent 多空深度投委会评估 → 再用免费 GeckoTerminal 4H K 线择时”**。
   - 基本面优秀但短线过热/整理中的项目自动进入 **`watchlist_value` 候选池 (`WATCHING`)**，明确标注目标回踩击球区、右侧突破位与结构失效位；触发 4H 回调企稳或放量突破时自动晋级 **`ENTRY_READY`** 推送买入信号，TVL 暴跌或流动性枯竭自动移出 (`INVALIDATED`)。
4. **专业深色金融终端 (`notifier.py` → `docs/index.html`)**
   - 双轨独立进化中枢 + 可展开实时漏斗诊断（彻底消除 0 出单黑盒）+ 独立候选观察池面板 + 今日双轨信号筛选与一键复制 CA + V10/V8-V9 分 Tab 历史走势归档。

## GitHub Actions + cron-job.org 推荐配置

1. 将压缩包内文件直接覆盖到你的 GitHub 仓库根目录（**请删除根目录旧的冗余 `test_core.py`，保留 `tests/` 目录**；无需改动现有 `docs/alpha_db.json`，首次运行自动无损迁移）。
2. 在 **Settings → Secrets and variables → Actions** 中确保已配置：
   - 至少 1 个大模型 Key（如 `DEEPSEEK_API_KEY` / `GEMINI_API_KEY` / `GLM_API_KEY`）
   - `TAVILY_API_KEY` 与 `COINGECKO_API_KEY`
   - 飞书相关密钥（如使用飞书推送）
3. **cron-job.org 分轨触发建议**（兼容原有 `workflow_dispatch` 接口）：
   - `job_type: "hot"`：每 **10–15 分钟**（移动止盈更新 + 极速热点脉冲 + 候选池买点巡检）
   - `job_type: "value"`：每 **2–3 小时**（链上中小市值价值协议深度评估与候选池扩容）
   - `job_type: "track"`：每 **4–6 小时**（双赛道雷达 + DeFiLlama 协议线索 + 漏网翻倍复盘）

## 本地一键验证

```bash
pip install -r requirements.txt
python preflight_check.py
python -m unittest discover -s tests -t . -v
```
