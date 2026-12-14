# Crypto Alpha Hunter V9.0

全周期加密 Alpha 自动化捕获（**X 热点心智优先 × 真价值协议深挖 × Reflexion 门控自进化**），原生适配 **GitHub Actions + GitHub Pages + cron-job.org** 24/7 自动运行，100% 向后兼容已有 `docs/alpha_db.json`、`docs/alpha_memory.json` 与飞书多维表格。

## V9.0 核心升级

1. **可插拔 X (Twitter) 热点与心智加速度引擎 (`x_signal_engine.py`)**
   - 免高额订阅混合适配链：**TwitterAPI.io / X API v2**（有 Key 优先）→ **Grok (xAI) 实时 X 检索** → **Tavily `site:x.com`** → **零密钥公开 RSS/Nitter + DexScreener 最新 X 认证档案桥接**。
   - 反转信号链：提取 X 上刚冒头的 CA 与 `$TICKER`，按独立作者数与 KOL 分级权重计算心智热度，直接反查链上 DEX 主池。
2. **主链白名单与“热点狙击 × 真价值深挖”双轨分离 (`job1` + `job2`)**
   - 白名单聚焦 `Solana / Base / ETH / BSC / Arbitrum / Sui / TON` 等主流高流动性链，自动剔除低质野鸡链。
   - **价值轨**：直连 DeFiLlama 7 日 TVL 增速 + 协议 24h 营收（Fees）+ CoinGecko/GitHub 30 天真实提交量，市值上限放宽至 `$5000万`，杜绝纯土狗伪装价值币。
   - **安全排雷**：微盘（`< $100万`）审计超时改为默认拦截（Fail-Closed），增加 Top10 筹码集中度检测。
3. **真正能吸取教训的深度自进化闭环 (`job3` + `memory_store.py`)**
   - **移动止盈与保本保护**：浮盈达 `+35%` 抬升保本止损，达 `+60%` 启动 `15%` 回撤移动止盈，避免大幅利润回吐。
   - **门控防空转 + 自动解冻**：新增已平仓样本 $\ge 5$ 笔才触发新一代进化，并自动解冻 V8 撞墙锁死的参数。
   - **MFE 解耦归因 + Reflexion 错因反思**：区分“选币对但卖晚了”与“选币错误”，为每笔已平仓交易记录结构化根因标签并反馈给投委会。
   - **Playbook 严格校验 + 影子回测 + 真实记账淘汰**：自动清洗幻觉条件键与逻辑反转规则，上线前用历史样本影子回测，上线后真实回写 `hits/wins` 并淘汰低胜率规则。

## GitHub Actions + cron-job.org 部署说明

1. 将代码推送到你的 GitHub 仓库（覆盖更新即可，无需改动 `docs/alpha_db.json` 或飞书表结构，首次运行自动无损迁移并清洗旧 Playbook）。
2. 在 **Settings → Secrets and variables → Actions** 中按需配置密钥（参考 `.env.example`；不配任何 X 付费 Key 也可通过 Grok/Tavily/公开桥接运转）。
3. **cron-job.org 推荐配置**（完全沿用原有 `workflow_dispatch` 接口，无需改链接）：
   - `job_type: "project"`：每 10–15 分钟触发一次（自动运行价格追踪/移动止盈/门控进化 + X 热点直连扫盘）。
   - `job_type: "track"`：每 2–4 小时触发一次（更新 X 叙事雷达、DeFiLlama TVL/营收线索与漏网翻倍复盘）。
   - `job_type: "evolve"`：每周或手动按需触发全量复盘。

## 本地运行与测试

```bash
pip install -r requirements.txt
python preflight_check.py
python -m unittest discover -s tests -v
```
