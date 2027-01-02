# 上游仓库每日巡检简报（ZhuLinsen/daily_stock_analysis）

- **巡检时间**：2027-01-02 07:17 UTC
- **对比区间**：`beab92d382` → `14460e7e53`（最新提交日期 `2027-01-01`）
- **区间新增提交**：4（已过滤已知/已合入 PR：0）
- **结论统计**：🔴 建议引入 **3** ｜ 🟡 按需评估 **0** ｜ ⚪ 可跳过 **1** ｜ 🏷️ 新 Release **0**

## 🔴 强烈建议引入（美股 / 核心修复）

- [ ] **2027-01-01** [`090e638f`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/090e638fc3ebf7ac319f499a71722793d5a02c72) PR `#2755` — fix(backtest): reject non-finite prices and exclude invalid results from summaries (#2755)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/core/backtest_engine.py, src/repositories/backtest_repo.py, src/services/backtest_service.py
- [ ] **2027-01-01** [`66ca47f5`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/66ca47f5231299e9ab12a2013447a48cb2172720) PR `#2916` — fix(portfolio): preserve actual FX quote dates during rate refresh (#2916)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/repositories/portfolio_repo.py, src/services/portfolio_risk_service.py, src/services/portfolio_service.py
- [ ] **2027-01-01** [`2390c5f8`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/2390c5f87a3d6f4dbeb9a548babac60e9c3594d7) PR `#2752` — fix(portfolio): validate ledger edits and handle missing stop-loss prices (#2752)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: api/v1/endpoints/portfolio.py, src/agent/tools/data_tools.py, src/repositories/portfolio_repo.py, src/services/portfolio_alerts.py

<details>
<summary>⚪ 大概率无需引入（共 1 条：A股/澳股/中文渠道/桌面端/文档CI）</summary>

- `2027-01-01` [`14460e7e`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/14460e7e53dbca3cdc86df8db60395c15b8fb775) feat(desktop): streamline native menus and expose version and update actions (#2948) — *仅涉及文档、桌面端、官网或测试文件*

</details>

---
提示：吸收或决定忽略某个上游 PR 后，可将其编号加入 `railway/upstream_watch_state.json` 的 `ported_prs` 或 `ignored_prs` 以免重复提醒。
