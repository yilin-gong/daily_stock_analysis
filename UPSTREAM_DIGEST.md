# 上游仓库每日巡检简报（ZhuLinsen/daily_stock_analysis）

- **巡检时间**：2026-12-21 06:33 UTC
- **对比区间**：`bc82188b02` → `793ab637ea`（最新提交日期 `2026-12-20`）
- **区间新增提交**：13（已过滤已知/已合入 PR：0）
- **结论统计**：🔴 建议引入 **1** ｜ 🟡 按需评估 **5** ｜ ⚪ 可跳过 **7** ｜ 🏷️ 新 Release **1**

## 🏷️ 上游新版本 Release

- **[v3.37.0](https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v3.37.0)**（2026-12-20）：v3.37.0

## 🔴 强烈建议引入（美股 / 核心修复）

- [ ] **2026-12-20** [`435be247`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/435be247a75fc9336f97f292ef82a87268884b43) PR `#2838` — fix(web): persist selected portfolio account and cost method across navigation (#2838)  
  原因：美股/核心链路 Bug 修复或性能优化 ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: api/v1/endpoints/portfolio.py, api/v1/schemas/portfolio.py, src/repositories/portfolio_repo.py, src/services/portfolio_service.py

## 🟡 按需评估（通用新功能 / 性能 / 架构变更）

- [ ] **2026-12-20** [`c70cd39b`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/c70cd39b5a5bba2960996da701f71ac6690888c1) PR `#2743` — feat: A 股收盘情绪快照 LLM 叙述层（opt-in，Refs #1939） (#2743)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/config.py, src/core/config_registry.py, src/storage.py
- [ ] **2026-12-20** [`11959360`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/1195936029e594b34dcc93beb320da2f8672971c) PR `#2882` — refactor(config): group HiThink credentials with provider tokens (#2882)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: src/config.py
- [ ] **2026-12-20** [`a25c477b`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/a25c477b425e094b17fc90448a386b1a45b02d8e) PR `#2871` — chore(web): remove unused @remixicon/react and single-page motion dependency (#2871)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：✅ 低冲突
- [ ] **2026-12-20** [`4d45a61d`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/4d45a61dfb5ce21a504afca23e9a2caff5dc63bc) PR `#2804` — Feat/add optional Tonghuashun daily bars for A-shares (#2804)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：📦 触碰 Railway Overlay
  - 触碰 Railway overlay 文件: data_provider/base.py, src/config.py, src/core/config_registry.py, src/services/data_capability_service.py
- [ ] **2026-12-20** [`1944ff24`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/1944ff24dcb9371a8ac22c3f4bdf8c50d4be90ba) PR `#2857` — feat: inject prior analysis memory into stock analysis prompt (#2857)  
  原因：通用新功能或重构（需结合本 fork 定制评估是否引入） ｜ 冲突评估：⚠️ 触碰补丁锚点
  - 触碰 Dockerfile/patch 锚点文件: src/core/pipeline.py, src/services/history_service.py

<details>
<summary>⚪ 大概率无需引入（共 7 条：A股/澳股/中文渠道/桌面端/文档CI）</summary>

- `2026-12-20` [`793ab637`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/793ab637ea63d504260c4c7beae4385996dcc7c3) docs: prepare v3.37.0 release notes (#2885) — *文档 / CI / 测试 / 维护性变更*
- `2026-12-20` [`b03713cf`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/b03713cf4ab625e236b6dea39e9370bd4c7b0a01) ci: harden stale issue exemptions, add PR auto-labeler, and slim docs/assets (#2861) — *未命中美股核心路径或 Railway overlay 范围*
- `2026-12-20` [`ae0c1853`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/ae0c18533f1c45a8f1ccdc7ad96cc3f9fd82d4ae) fix(feishu): escape summary-only and footer markdown in Card 2.0 (#2870) — *A股/澳股/中文机器人/桌面端专属改动*
- `2026-12-20` [`c61c7e51`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/c61c7e51fb88c50071ffbaadfd593d56f0f5d4c7) docs: document a persistent Railway deployment using the published image (#2862) — *文档 / CI / 测试 / 维护性变更*
- `2026-12-20` [`2bb7c1d5`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/2bb7c1d5e26211bc2abbdeeb5b3765f036ad1ac4) test: keep commodity permission checks offline on a cold cache (#2864) — *文档 / CI / 测试 / 维护性变更*
- `2026-12-20` [`f1df6cb9`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/f1df6cb942cd59b81d7b56d47ce1761a2e391717) ci: slim push triggers, narrow desktop packaging filters, refresh test durations, and share setup-backend action (#2868) — *文档 / CI / 测试 / 维护性变更*
- `2026-12-20` [`a3bc7492`](https://github.com/ZhuLinsen/daily_stock_analysis/commit/a3bc7492657b6980cb8e1ecd2b8e5d439ef49d7b) feat(mcp): expose built-in strategies as read-only MCP resources (#2877) — *未命中美股核心路径或 Railway overlay 范围*

</details>

---
提示：吸收或决定忽略某个上游 PR 后，可将其编号加入 `railway/upstream_watch_state.json` 的 `ported_prs` 或 `ignored_prs` 以免重复提醒。
