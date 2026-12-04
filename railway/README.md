# Railway 美股部署

此目录的 Dockerfile 基于固定摘要的 Daily Stock Analysis v3.35.0 镜像构建。发布包同时包含本分支编译的前端和需要覆盖的后端模块。源代码分支保留打包步骤，生成的前端文件只进入发布包。

从仓库根目录构建并打包。

```sh
npm --prefix apps/dsa-web ci
VITE_DSA_DEFAULT_MARKET=us npm --prefix apps/dsa-web run build
python3 railway/package_release.py /tmp/dsa-railway-release
```

使用 Railway CLI 从发布目录部署，指定既有项目、环境和服务。

```sh
railway up /tmp/dsa-railway-release --path-as-root \
  --project "$DSA_RAILWAY_PROJECT_ID" \
  --environment "$DSA_RAILWAY_ENVIRONMENT" \
  --service "$DSA_RAILWAY_SERVICE" \
  --detach --message "Publish DSA US update"
```

服务的持久数据挂载到 `/app/data`。应用设置、Codex 登录和 SQLite 数据保存在持久卷。Finnhub、Alpha Vantage 和 Alpaca 凭据从 Railway 环境变量读取。美股报告使用 Alpaca Basic 的延迟 SIP 分钟行情时，需配置 `APCA_API_KEY_ID` 和 `APCA_API_SECRET_KEY`。发布包只包含应用文件及构建产物。

Railway 构建启用美股复盘的数据补查。在 AI 建议页运行复盘后，系统使用已收盘的美股交易日计算结果，并按条目区分等待交易日、缺少行情和已完成。持仓估值显示行情覆盖率和币种。选股详情展示用于筛选的 Yahoo Finance 已收盘日线。

发布前应使用部署包中的前端和由固定基础镜像补丁生成的后端做兼容检查。打包器显式列出允许进入镜像的 Python 文件，生成的补丁覆盖同名基础文件。源码中的测试数据库和凭据不会随包上传。

本版保留历史回测，默认查询与新计算使用更新后的引擎。新用量记录同时保存 UTC 时间，旧记录沿用原服务器时间。升级后排查行情提供方错误时使用 HTTP 状态和供应商名称。若历史版本曾将带密钥的 Finnhub 请求地址写入平台日志，请在 Finnhub 更换密钥，再更新 Railway 的 `FINNHUB_API_KEY`。
