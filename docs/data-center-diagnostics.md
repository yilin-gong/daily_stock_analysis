# 数据中心

Web 数据中心位于 `/data`，用于只读查看数据源能力、数据集质量与运行时优先级。页面只消费 `GET /api/v1/data/overview`，不读取系统配置原始值，也不自行拼接 screening、provider 或配置探针。

## 页面内容

- 数据源能力展示运行状态、各市场的最近成功时间，以及 `dataset_markets` 给出的数据集和市场支持关系。页面顶部汇总已配置的数据源数量。
- 数据集质量展示路由状态、实际取数来源、最近成功时间和脱敏诊断。页面按所选市场分别统计当前已知就绪的数据集和有成功记录的数据集。
- 路由优先级：每个运行场景的 provider 顺序及其配置来源。
- Overview warnings：接口认为需要关注、但不应阻断其他块展示的警告代码。

## 状态边界

- 后端 `status` 描述当前路由。运行状态为 `unknown` 且有适用于当前市场的成功记录时，页面标记「已记录成功」。降级、过期和不可用等状态优先展示。
- 最近成功时间来自保存的个股报告和美股自选刷新记录。报告诊断取近 14 天的最新 64 份，使用返回了有效数据的直接取数记录。美股量价分布从已保存报告识别 Alpaca SIP 或东方财富，时间采用保存报告的时间。自选行情从新版刷新记录读取实际来源和取数时间。页面刷新时读取这些已保存的数据。
- 页面不会把 Provider 的 `markets` 与 `datasets` 计算笛卡尔积；精确支持范围以 `dataset_markets` 为准。
- 多市场数据集使用不同 provider 时，顶层 `source` 合法地为空；页面会读取 `coverage.markets`，按市场展示实际来源，而不是显示成 `--`。
- Overview 请求失败时整页显示可重试错误；接口成功但 provider/dataset 均为空时显示 empty 状态。
- 单个 provider 或 dataset 的 `partial`、`unknown`、`stale`、`unavailable` 只影响对应条目，其余条目继续展示。

## 安全边界

该页面不调用 `/api/v1/system/config`，不展示 API Key、Token、Cookie 或原始环境变量。需要修改配置时仅跳转到 Settings，由现有配置脱敏和权限边界负责处理。

## 验证与回滚

前端测试使用与 `DataCapabilityOverviewResponse` 同形的 payload，覆盖成功记录、冷启动、警告、空状态、错误和重试。

## 浏览器验收

`cd apps/dsa-web && npx playwright test --config playwright.fixture.config.ts` 使用固定 API fixture 渲染真实页面，不依赖后端服务或密钥。CI 的 `web-gate` 安装 Chromium、执行验收，并将截图上传为 `web-ui-evidence-<head SHA>` artifact（保留 30 天）；截图不提交到仓库。该验收验证页面交互和展示，不代表实时 provider/LLM 可用性。

桌面导航在短窗口中仅滚动链接列表，主题、语言与退出控件保留在可见区域；主题菜单不进入滚动裁剪容器。浏览器验收包括 1280×720、认证与选股均开启时的设置/退出可达性、主题菜单及取消退出。
