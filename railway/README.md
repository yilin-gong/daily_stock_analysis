# Railway 美股部署

此目录的 Dockerfile 基于固定摘要的 Daily Stock Analysis v3.35.0 镜像构建。发布包同时包含本分支编译的前端和需要覆盖的后端模块。源代码分支保留打包步骤，生成的前端文件只进入发布包。

从仓库根目录构建并打包。

```sh
npm --prefix apps/dsa-web ci
VITE_DSA_DEFAULT_MARKET=us npm --prefix apps/dsa-web run build
python3 railway/package_release.py /tmp/dsa-railway-release
```

升级已上线的服务时，可在打包命令后添加 `--previous-release /path/to/previous-release`，让已打开的标签页在更新后仍能加载之前版本的页面组件。参数可重复，每个目录只保留该版本自身带哈希的资源。新页面始终使用本次构建的入口和版本信息。

使用 Railway CLI 从发布目录部署，指定既有项目、环境和服务。

```sh
railway up /tmp/dsa-railway-release --path-as-root \
  --project "$DSA_RAILWAY_PROJECT_ID" \
  --environment "$DSA_RAILWAY_ENVIRONMENT" \
  --service "$DSA_RAILWAY_SERVICE" \
  --detach --message "Publish DSA US update"
```

服务的持久数据挂载到 `/app/data`。应用设置、Codex 登录和 SQLite 数据保存在持久卷。Finnhub、Alpha Vantage 和 Alpaca 凭据从 Railway 环境变量读取。美股报告使用 Alpaca Basic 的延迟 SIP 分钟行情时，需配置 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY`。发布包只包含应用文件及构建产物。

Railway 构建启用美股复盘的数据补查。在 AI 建议页运行复盘后，系统使用已收盘的美股交易日计算结果，并按条目区分等待交易日、缺少行情和已完成。持仓估值显示行情覆盖率和币种。选股详情展示用于筛选的 Yahoo Finance 已收盘日线。美股首页的近期变化复用已保存的建议和日线，本周持仓财报复用公开批量日历及已有缓存。开盘行情工作进程也会定期检查持仓和自选的收盘数据缺口，优先复用本地可比行情，缺口再批量补齐并写入持久卷。选股成绩单把完整批次与 SPY 同窗比较，复权价缓存在持久卷的应用数据库内，服务重启后可继续复用。

美股关键日期优先使用公开的官方日历。非农、CPI、GDP、PCE、FOMC 与已核实的公司听证会都保留原始来源。财报与目标价查询使用持久缓存，数据源暂时不可用时可单独查看相应来源状态。

发布前应使用部署包中的前端和由固定基础镜像补丁生成的后端做兼容检查。打包器显式列出允许进入镜像的 Python 文件，生成的补丁覆盖同名基础文件。源码中的测试数据库和凭据不会随包上传。

本版保留历史回测，默认查询与新计算使用更新后的引擎。新用量记录同时保存 UTC 时间，旧记录沿用原服务器时间。升级后排查行情提供方错误时使用 HTTP 状态和供应商名称。若历史版本曾将带密钥的 Finnhub 请求地址写入平台日志，请在 Finnhub 更换密钥，再更新 Railway 的 `FINNHUB_API_KEY`。

美股版在已有个股证据不足时使用 Codex CLI 原生网页搜索。市场复盘和研究也优先使用已配置的公开搜索和 Codex。新闻链接会核对原网页的标题和发布日期，只有可核验的文章事实进入分析。Tavily 的基本搜索仅在检索不足时作为后备，每项研究最多调用一次。

服务按纽约日期合计 Tavily 请求，默认最多 3 次。可在 Railway 用 `DSA_TAVILY_DAILY_REQUEST_LIMIT` 调整。设为 `0` 会停用自动 Tavily 搜索。次数保存在服务的 SQLite 持久卷，跨进程与重启共享。计数表示实际发起的请求，包括随后失败的请求。以供应商账单为准核对 credits。

美股首页与新生成的大盘复盘共用行业 ETF 收盘快照。Alpaca 使用已有凭据批量读取已结束交易日的行情，缺少的 ETF 再尝试 Yahoo Finance（批量偶发缺口时会对缺失标的补查一次）。当前快照缓存保存在数据库旁的持久卷。板块报道优先复用媒体原文与持久卷缓存的免费 RSS；免费报道缺少明确归因且 Codex 已配置时，后台对同一个已收盘交易日发起一次分组网页搜索（若首次失败或零命中，冷却 45 分钟后最多补查一次）。已尝试的日期、公共 RSS 与核实的元数据均保存在数据库旁的持久卷；板块新闻不使用 Tavily。

个股历史报告按报告时已经收盘的交易日展示技术图。补查到的日线保存在既有持久卷上的应用数据库，更新部署后可继续复用。量能 SuperTrend 使用附件的 2.5 倍参数，改编模块遵循 CC BY-NC-SA 4.0，署名与来源见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。美股成交量按价分布另外标注分钟数据来源、样本和是否已提供给本次分析。
