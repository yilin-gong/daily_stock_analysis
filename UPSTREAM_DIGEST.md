# 上游仓库每日巡检简报（ZhuLinsen/daily_stock_analysis）

- **巡检时间**：2026-12-13 13:57 UTC
- **对比区间**：`89c1c584c3` → `3b22370909`（最新提交日期 `2026-12-13`）
- **区间新增提交**：8（已过滤已知/已合入 PR：0）
- **结论统计**：🔴 建议引入 **4** ｜ 🟡 按需评估 **2** ｜ ⚪ 可跳过 **2** ｜ 🏷️ 新 Release **0**

## 🔴 强烈建议引入（美股 / 核心修复）

- [ ] **2026-12-13** [`dd09efa9`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/dd09efa9f0d3615eb4ea2cc8278614c14480f19a) PR `#2806` — fix: preserve zero metrics and reject invalid stock history values (#2806)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: data_provider/alphavantage_fetcher.py, data_provider/base.py, data_provider/finnhub_fetcher.py, data_provider/yfinance_fetcher.py
- [ ] **2026-12-13** [`997dd492`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/997dd49226248efe8fc2f15fa66e95ef9fa77a58) PR `#2807` — fix: keep chat actions accessible and show jump to bottom on scroll (#2807)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：✅ 低冲突
- [ ] **2026-12-13** [`f9d79e53`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/f9d79e53e680857596810230a82411e21b76670a) PR `#2819` — fix: require verified volume for 20-day breakout signals (#2819)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/core/pipeline.py
- [ ] **2026-12-13** [`19c6ae8a`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/19c6ae8aa248da13fa05b8831baa16bb62d7d75e) PR `#2820` — fix: distinguish empty news searches from failures and preserve fallback quote provenance (#2820)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/core/pipeline.py

## 🟡 按需评估（通用新功能 / 性能 / 架构变更）

- [ ] **2026-12-13** [`3b223709`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/3b223709098053c66e141f3aff04d565ef6b1986) PR `#2832` — feat: show confirmed candlestick patterns in stock analysis reports (#2832)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/core/pipeline.py, src/services/history_service.py
- [ ] **2026-12-13** [`5c51b16f`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/5c51b16f77669188150ce4770fb585b9add0e03d) PR `#2830` — feat: enable US stock screening with sector-aware strategies (#2830)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/services/screening_service.py

<details>
<summary>⚪ 大概率无需引入（共 2 条：A股/澳股/中文渠道/桌面端/文档CI）</summary>

- `2026-12-13` [`8f68f043`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/8f68f043c49f2505ece0441802124afe276c35b5) fix: retain complete ETF jump dates and moves in warnings (#2815) — *未命中美股核心路径或 Railway overlay 范围*
- `2026-12-13` [`ca0962d8`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/ca0962d8d6834221a09415e27f197e285d3bb4a1) docs: remove TickPlus promotion from README homepages (#2836) — *文档 / CI / 测试 / 维护性变更*

</details>

---
提示：吸收或决定忽略某个上游 PR 后，可将其编号加入 `railway/upstream_watch_state.json` 的 `ported_prs` 或 `ignored_prs` 以免重复提醒。
