# 上游仓库每日巡检简报（ZhuLinsen/daily_stock_analysis）

- **巡检时间**：2026-12-26 06:50 UTC
- **对比区间**：`16cccf0afc` → `f601825828`（最新提交日期 `2026-12-26`）
- **区间新增提交**：14（已过滤已知/已合入 PR：0）
- **结论统计**：🔴 建议引入 **9** ｜ 🟡 按需评估 **2** ｜ ⚪ 可跳过 **3** ｜ 🏷️ 新 Release **0**

## 🔴 强烈建议引入（美股 / 核心修复）

- [ ] **2026-12-26** [`c7552e35`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/c7552e3560cf99959450fe74b41059ea4fba5841) PR `#2908` — fix(agent): 补齐 MA250 与自定义均线历史，排除缺值窗口 (#2908)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: data_provider/alphavantage_fetcher.py, data_provider/base.py, data_provider/yfinance_fetcher.py, src/storage.py
- [ ] **2026-12-25** [`15ad11bb`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/15ad11bbaab5f3b19747601bcfe8d7ece75f85aa) PR `#2926` — fix(agent): distinguish tool handler KeyError from unknown tools (#2926)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：✅ 低冲突
- [ ] **2026-12-25** [`471754d1`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/471754d1023b96f7cb08e6146c7b7f04355fd820) PR `#2920` — fix(backtest): resolve same-bar exit order using opening price (#2920)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/core/backtest_engine.py
- [ ] **2026-12-25** [`4be44995`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/4be44995fb6d8c5f780153acdb9d2d5997d1c693) PR `#2929` — fix(data): align TickFlow prefetch dates with daily data requests (#2929)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/core/pipeline.py
- [ ] **2026-12-25** [`63310577`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/63310577a76b83fbbeebfae4a0946dc1a46cd855) PR `#2928` — fix(alert): isolate per-rule cooldown failures in alert worker (#2928)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/services/alert_worker.py
- [ ] **2026-12-25** [`300ef7c1`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/300ef7c1096f0a87bc1a0be02fc2e3555390d38c) PR `#2927` — fix(alert): reject non-finite and boolean numeric thresholds (#2927)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/agent/events.py, src/services/alert_indicators.py, src/services/alert_service.py
- [ ] **2026-12-25** [`5cdd35ac`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/5cdd35ac4f76d55845d2a74c7abea53600b6d594) PR `#2923` — fix: keep index analysis targets aligned after skipping empty codes (#2923)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/services/task_queue.py
- [ ] **2026-12-25** [`e9996ee3`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/e9996ee37a152e075e4c9efaff1aad24cff3efeb) PR `#2896` — fix(web): separate crowded price-level chart labels (#2896)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：✅ 低冲突
- [ ] **2026-12-25** [`0d3c28f0`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/0d3c28f009bff311d77cb1ae92329cd34879d462) PR `#2909` — fix: handle floating-point precision at portfolio stop-loss thresholds (#2909)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/services/portfolio_alerts.py, src/services/portfolio_risk_service.py, src/services/portfolio_service.py

## 🟡 按需评估（通用新功能 / 性能 / 架构变更）

- [ ] **2026-12-26** [`bc3230f5`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/bc3230f5ea821b8868cb9fe93debc22a9fe9437c) PR `#2869` — feat(web): show latest-vs-previous delta in history trend drawer (#2869)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/services/history_service.py
- [ ] **2026-12-26** [`27bf058d`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/27bf058d42dd42eb69e1937645ead96fd58538d9) PR `#2934` — feat: add deterministic valuation metrics (#2934)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/agent/tools/data_tools.py, src/analyzer.py

<details>
<summary>⚪ 大概率无需引入（共 3 条：A股/澳股/中文渠道/桌面端/文档CI）</summary>

- `2026-12-26` [`f6018258`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/f601825828c7b0b86213c0ffe1c2695659b4b3e0) fix(ci): restore automatic human review checks under GitHub's default event policy (#2940) — *仅涉及文档、桌面端、官网或测试文件*
- `2026-12-26` [`15b18a28`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/15b18a2839149031e4b7aaad8d3f6b76fa643144) ci: require human review declarations on contributor pull requests (#2930) — *文档 / CI / 测试 / 维护性变更*
- `2026-12-25` [`5c1671db`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/5c1671db5c57be4a26f801468235897330555ef4) fix: include base_threshold in strong-trend bias relief band (#2922) — *未命中美股核心路径或 Railway overlay 范围*

</details>

---
提示：吸收或决定忽略某个上游 PR 后，可将其编号加入 `railway/upstream_watch_state.json` 的 `ported_prs` 或 `ignored_prs` 以免重复提醒。
