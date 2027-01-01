# 上游仓库每日巡检简报（ZhuLinsen/daily_stock_analysis）

- **巡检时间**：2027-01-01 07:44 UTC
- **对比区间**：`f697714e94` → `beab92d382`（最新提交日期 `2027-01-01`）
- **区间新增提交**：10（已过滤已知/已合入 PR：0）
- **结论统计**：🔴 建议引入 **5** ｜ 🟡 按需评估 **0** ｜ ⚪ 可跳过 **5** ｜ 🏷️ 新 Release **0**

## 🔴 强烈建议引入（美股 / 核心修复）

- [ ] **2027-01-01** [`beab92d3`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/beab92d382ed545e04ca67110c50dc8254154546) PR `#2972` — fix(chat): validate catalog tickers before matching English name and code pairs (#2972)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/agent/chat_object_decision.py
- [ ] **2027-01-01** [`2a797f90`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/2a797f90dd1335eee88a6750f7cd22f6b40f9974) PR `#2956` — fix(config): reject non-finite environment float values (#2956)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/config.py
- [ ] **2027-01-01** [`a59485f3`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/a59485f3f44385d4983c48066b3438846b375108) PR `#2919` — fix(agent): use full 20-day history for volume baseline (#2919)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：✅ 低冲突
- [ ] **2027-01-01** [`24aeb02c`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/24aeb02cb9a3dbf7495b6513761ade595d26d053) PR `#2960` — fix(chat): match unique full stock aliases before shorter names (#2960)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/agent/chat_object_decision.py
- [ ] **2027-01-01** [`cf0a1bce`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/cf0a1bceefc16cb67c2aa33bb269011147d3e145) PR `#2958` — fix(chat): preserve catalog tickers that resemble market-prefixed inputs (#2958)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/agent/chat_object_decision.py

<details>
<summary>⚪ 大概率无需引入（共 5 条：A股/澳股/中文渠道/桌面端/文档CI）</summary>

- `2027-01-01` [`9ebac93b`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/9ebac93b9bd1d085e468f42d58c24002d8ca7242) test(tushare): exercise the fallback beyond the XSHG calendar boundary (#2971) — *文档 / CI / 测试 / 维护性变更*
- `2027-01-01` [`4147cfc9`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/4147cfc9834d7d76d4091251d827bc757ce4e852) fix: treat Anthropic model_context_window_exceeded as a truncated response (#2952) — *未命中美股核心路径或 Railway overlay 范围*
- `2027-01-01` [`c57fa30c`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/c57fa30c52bfa2acd18ee665c4be31af64c6986b) fix(chat): recognize complete .TWO stock codes (#2962) — *未命中美股核心路径或 Railway overlay 范围*
- `2027-01-01` [`a177df4d`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/a177df4db9a9142e4d096d1c88219b042d3ec1d5) fix: require exchange-calendars 4.13.5 or later for 2027 XSHG holidays (#2970) — *未命中美股核心路径或 Railway overlay 范围*
- `2027-01-01` [`b8a0e85e`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/b8a0e85e3621d2f84731df39586a8ec1e4bb1584) ci: close PRs missing human review after a live recheck (#2969) — *文档 / CI / 测试 / 维护性变更*

</details>

---
提示：吸收或决定忽略某个上游 PR 后，可将其编号加入 `railway/upstream_watch_state.json` 的 `ported_prs` 或 `ignored_prs` 以免重复提醒。
