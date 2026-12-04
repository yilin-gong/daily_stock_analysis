FROM node:22-alpine AS codex-cli

RUN npm install --prefix /opt/codex-install --ignore-scripts --no-audit --no-fund @openai/codex@0.174.0 \
    && mv /opt/codex-install/node_modules/@openai/codex-linux-*/vendor/* /opt/codex-runtime \
    && /opt/codex-runtime/bin/codex --version

FROM ghcr.io/zhulinsen/daily_stock_analysis:v3.35.0@sha256:0a62ca6e930a9c8fdac447d4306a9210166ca4b3eb8896b3a31f457361cf0d95 AS dsa-base

FROM dsa-base AS runtime-patches

# Treat a missing tool channel as optional for an explicitly CLI-only setup.
RUN python - <<'PY'
from pathlib import Path

source = Path('/app/src/services/system_config_service.py').read_text(encoding='utf-8')
original = '        agent_check = self._build_setup_agent_llm_check(effective_map, llm_check)\n'
if source.count(original) != 1:
    raise SystemExit('The pinned DSA setup check has changed')
updated = original + '''\
        if (
            agent_check["status"] == "needs_action"
            and llm_check["status"] == "configured"
            and normalize_backend_id(
                effective_map.get("GENERATION_BACKEND"), default=LITELLM_BACKEND_ID
            ) == CODEX_CLI_BACKEND_ID
            and (effective_map.get("AGENT_MODE") or "").strip().lower() == "false"
            and not self._update_activates_agent_path(effective_map, {"AGENT_SKILLS"})
        ):
            agent_check = {
                **agent_check,
                "required": False,
                "status": "optional",
                "message": "普通分析使用 Codex CLI。问股等 Agent 工具调用需要单独配置 LiteLLM 渠道。",
            }
'''
patched = source.replace(original, updated, 1)
original_status = '''\
        return AgentBackendStatusService(
            config=Config.get_instance(),
        ).get_status()
'''
updated_status = '''\
        from src.services import codex_ask

        config = Config.get_instance()
        if codex_ask.enabled(config):
            return codex_ask.status(config)
        return AgentBackendStatusService(config=config).get_status()
'''
if patched.count(original_status) != 1:
    raise SystemExit('The pinned DSA chat settings status has changed')
patched = patched.replace(original_status, updated_status, 1)
compile(patched, 'system_config_service.py', 'exec')
Path('/tmp/system_config_service.py').write_text(patched, encoding='utf-8')
PY

# Refresh the explicitly enabled US feeds and leave the default templates opt-in.
RUN python - <<'PY'
from pathlib import Path

source = Path('/app/src/services/intelligence_service.py').read_text(encoding='utf-8')
replacements = (
    ('def fetch_enabled_sources(self)', 'def fetch_enabled_sources(self, *, market: Optional[str] = None)'),
    ('self.repo.list_sources(enabled=True, page=', 'self.repo.list_sources(enabled=True, market=market, page='),
    (
        '            bootstrap = self.ensure_default_sources_enabled()\n'
        '            fetch = self.fetch_enabled_sources()\n',
        '            bootstrap = {"created_count": 0, "enabled_count": 0, "error_count": 0, "errors": [], "total": 0}\n'
        '            fetch = self.fetch_enabled_sources(market="us")\n',
    ),
)
for (original, updated), expected_count in zip(replacements, (1, 2, 1), strict=True):
    if source.count(original) != expected_count:
        raise SystemExit('The pinned DSA intelligence refresh has changed')
    source = source.replace(original, updated)

compile(source, 'intelligence_service.py', 'exec')
Path('/tmp/intelligence_service.py').write_text(source, encoding='utf-8')
PY

# Give each configured US ticker feed a recent item before filling by recency.
COPY --chmod=0444 repairs/src/core/pipeline.py /tmp/pipeline_source.py
RUN python - <<'PY'
from pathlib import Path

source = Path('/tmp/pipeline_source.py').read_text(encoding='utf-8')
original = '''\
                payload = service.list_items(published_days=days, page=1, page_size=limit, **filters)
                for item in payload.get("items", []):
                    if not isinstance(item, dict):
                        continue
'''
updated = '''\
                by_source = market == "us" and filters["scope_type"] == "symbol"
                payload = service.list_items(
                    published_days=days, page=1, page_size=100 if by_source else limit, **filters
                )
                items = [item for item in payload.get("items", []) if isinstance(item, dict)]
                if by_source:
                    first_by_source = {}
                    remaining = []
                    for item in items:
                        source_id = item.get("source_id")
                        if source_id in first_by_source:
                            remaining.append(item)
                        else:
                            first_by_source[source_id] = item
                    items = [*first_by_source.values(), *remaining]
                for item in items:
'''
if source.count(original) != 1:
    raise SystemExit('The pinned DSA ticker evidence query has changed')
patched = source.replace(original, updated, 1)
compile(patched, 'pipeline.py', 'exec')
Path('/tmp/pipeline.py').write_text(patched, encoding='utf-8')
PY

COPY --chmod=0444 patch_report_news.py report_news.py patch_codex_usage.py patch_codex_ask.py codex_ask.py patch_codex_news.py codex_news.py patch_codex_model.py /tmp/
COPY --chmod=0444 repairs/src/services/history_service.py /tmp/history_service_source.py
RUN python /tmp/patch_report_news.py /tmp/history_service_source.py /tmp/history_service.py \
    && python /tmp/patch_codex_usage.py /app/src/llm/local_cli_backend.py /tmp/local_cli_backend.py \
    && python /tmp/patch_codex_news.py /tmp/pipeline.py /tmp/pipeline_with_codex_news.py \
        /tmp/local_cli_backend.py /tmp/local_cli_backend_with_codex_news.py \
    && python /tmp/patch_codex_model.py /tmp/local_cli_backend_with_codex_news.py /tmp/local_cli_backend_with_model.py \
    && python /tmp/patch_codex_ask.py /app/api/v1/endpoints/agent.py /tmp/agent.py \
        /app/src/agent/chat_object_decision.py /tmp/chat_object_decision.py

COPY --chmod=0444 patch_us_screening.py /tmp/
RUN python /tmp/patch_us_screening.py /app /tmp/us_screening

RUN python - <<'PY'
from pathlib import Path

source = Path('/app/src/services/generation_backend_status_service.py').read_text(encoding='utf-8')
import_line = 'from src.llm.backend_registry import (\n'
original = '            "usage_available": backend_id == LITELLM_BACKEND_ID,\n'
if source.count(original) != 1 or source.count(import_line) != 1:
    raise SystemExit('The pinned DSA usage capability has changed')
source = source.replace(import_line, import_line + '    CODEX_CLI_BACKEND_ID,\n', 1)
source = source.replace(original, '            "usage_available": backend_id in {LITELLM_BACKEND_ID, CODEX_CLI_BACKEND_ID},\n', 1)
replacements = (
    ('            self._run_smoke(request)\n', '            usage_available = self._run_smoke(request)\n'),
    (
        '        return {\n            "success": True,\n            "mode": request.mode,\n',
        '        if request.backend_id == CODEX_CLI_BACKEND_ID:\n'
        '            status["usage_available"] = usage_available\n'
        '        return {\n            "success": True,\n            "mode": request.mode,\n',
    ),
    ('    def _run_smoke(self, request: _SmokeRequest) -> None:',
     '    def _run_smoke(self, request: _SmokeRequest) -> bool:'),
    ('            self._text_smoke_validator(result.text)\n',
     '            self._text_smoke_validator(result.text)\n'
     '        return bool((getattr(result, "usage", None) or {}).get("usage_available"))\n'),
)
for original, updated in replacements:
    if source.count(original) != 1:
        raise SystemExit('The pinned DSA usage smoke test has changed')
    source = source.replace(original, updated, 1)
compile(source, 'generation_backend_status_service.py', 'exec')
Path('/tmp/generation_backend_status_service.py').write_text(source, encoding='utf-8')

# SQLite usage rows use the runtime's naive local datetime. Query the same clock.
source = Path('/app/api/v1/endpoints/usage.py').read_text(encoding='utf-8')
replacements = (
    ('from datetime import datetime, timedelta, timezone', 'from datetime import datetime'),
    ('_CST = timezone(timedelta(hours=8))  # Beijing time (UTC+8)\n\n', ''),
    ('Return (from_dt, to_dt) as naive datetimes in Beijing time (UTC+8).',
     'Return bounds in the same runtime local time used by stored usage rows.'),
    ('    now = datetime.now(tz=_CST).replace(tzinfo=None)  # naive, Beijing local',
     '    now = datetime.now()'),
    ('called_at_value = called_at.isoformat()',
     'called_at_value = (called_at.astimezone() if called_at.tzinfo is None else called_at).isoformat()'),
)
for original, updated in replacements:
    if source.count(original) != 1:
        raise SystemExit('The pinned DSA usage endpoint has changed')
    source = source.replace(original, updated, 1)
compile(source, 'usage.py', 'exec')
Path('/tmp/usage.py').write_text(source, encoding='utf-8')
PY

FROM dsa-base

ENV ENV_FILE=/app/data/runtime.env \
    DATABASE_PATH=/app/data/stock_analysis.db \
    TZ=America/New_York \
    NEWS_INTEL_AUTO_FETCH_ENABLED=true \
    DSA_CODEX_ASK_ENABLED=true \
    DSA_CODEX_NEWS_ENABLED=true \
    DSA_US_SIGNAL_OUTCOME_REFILL_ENABLED=true \
    DSA_WATCHLIST_AUTO_QUOTES_ENABLED=true \
    PATH="/opt/dsa-codex/bin:/opt/dsa-codex/codex-path:${PATH}"

COPY --from=codex-cli /opt/codex-runtime/ /opt/dsa-codex/
COPY --from=runtime-patches --chmod=0444 /tmp/system_config_service.py /app/src/services/system_config_service.py
COPY --from=runtime-patches --chmod=0444 /tmp/intelligence_service.py /app/src/services/intelligence_service.py
COPY --from=runtime-patches --chmod=0444 /tmp/pipeline_with_codex_news.py /app/src/core/pipeline.py
COPY --from=runtime-patches --chmod=0444 /tmp/history_service.py /app/src/services/history_service.py
COPY --from=runtime-patches --chmod=0444 /tmp/report_news.py /app/src/services/report_news.py
COPY --from=runtime-patches --chmod=0444 /tmp/local_cli_backend_with_model.py /app/src/llm/local_cli_backend.py
COPY --from=runtime-patches --chmod=0444 /tmp/generation_backend_status_service.py /app/src/services/generation_backend_status_service.py
COPY --from=runtime-patches --chmod=0444 /tmp/usage.py /app/api/v1/endpoints/usage.py
COPY --from=runtime-patches --chmod=0444 /tmp/codex_ask.py /app/src/services/codex_ask.py
COPY --from=runtime-patches --chmod=0444 /tmp/codex_news.py /app/src/services/codex_news.py
COPY --from=runtime-patches --chmod=0444 /tmp/agent.py /app/api/v1/endpoints/agent.py
COPY --from=runtime-patches --chmod=0444 /tmp/chat_object_decision.py /app/src/agent/chat_object_decision.py
COPY --from=runtime-patches --chmod=0444 /tmp/us_screening/snapshot.py /app/src/services/screening/snapshot.py
COPY --from=runtime-patches --chmod=0444 /tmp/us_screening/pipeline.py /app/src/services/screening/pipeline.py
COPY --from=runtime-patches --chmod=0444 /tmp/us_screening/models.py /app/src/services/screening/models.py
COPY --from=runtime-patches --chmod=0444 /tmp/us_screening/screening_service.py /app/src/services/screening_service.py
COPY --chmod=0444 screening_us_snapshot.py /app/src/services/screening/snapshot_us_watchlist.py
COPY --chmod=0444 us_momentum_liquidity.yaml /app/src/services/screening/strategies/us_momentum_liquidity.yaml
COPY --chmod=0444 watchlist_quotes.py /app/src/services/watchlist_quotes.py
COPY --chmod=0444 watchlist_app.py /app/api/app.py
COPY --chmod=0444 watchlist_stocks.py /app/api/v1/endpoints/stocks.py
COPY --chmod=0444 repairs/api/v1/endpoints/analysis.py /app/api/v1/endpoints/analysis.py
COPY --chmod=0444 repairs/api/v1/endpoints/history.py /app/api/v1/endpoints/history.py
COPY --chmod=0444 repairs/api/v1/schemas/data_capability.py /app/api/v1/schemas/data_capability.py
COPY --chmod=0444 repairs/api/v1/schemas/history.py /app/api/v1/schemas/history.py
COPY --chmod=0444 repairs/api/v1/schemas/stocks.py /app/api/v1/schemas/stocks.py
COPY --chmod=0444 repairs/data_provider/alphavantage_fetcher.py /app/data_provider/alphavantage_fetcher.py
COPY --chmod=0444 repairs/data_provider/base.py /app/data_provider/base.py
COPY --chmod=0444 repairs/data_provider/finnhub_fetcher.py /app/data_provider/finnhub_fetcher.py
COPY --chmod=0444 repairs/data_provider/realtime_types.py /app/data_provider/realtime_types.py
COPY --chmod=0444 repairs/data_provider/us_index_mapping.py /app/data_provider/us_index_mapping.py
COPY --chmod=0444 repairs/data_provider/yfinance_fetcher.py /app/data_provider/yfinance_fetcher.py
COPY --chmod=0444 repairs/src/analysis_context_pack_overview.py /app/src/analysis_context_pack_overview.py
COPY --chmod=0444 repairs/src/services/alpaca_volume_data.py /app/src/services/alpaca_volume_data.py
COPY --chmod=0444 repairs/src/services/analysis_context_builder.py /app/src/services/analysis_context_builder.py
COPY --chmod=0444 repairs/src/services/data_capability_service.py /app/src/services/data_capability_service.py
COPY --chmod=0444 repairs/src/services/data_center_observations.py /app/src/services/data_center_observations.py
COPY --chmod=0444 repairs/src/services/finnhub_news.py /app/src/services/finnhub_news.py
COPY --chmod=0444 repairs/src/services/report_news_evidence.py /app/src/services/report_news_evidence.py
COPY --chmod=0444 repairs/src/repositories/portfolio_repo.py /app/src/repositories/portfolio_repo.py
COPY --chmod=0444 repairs/src/services/portfolio_market_quotes.py /app/src/services/portfolio_market_quotes.py
COPY --chmod=0444 repairs/src/services/portfolio_sectors.py /app/src/services/portfolio_sectors.py
COPY --chmod=0444 repairs/src/services/portfolio_service.py /app/src/services/portfolio_service.py
COPY --chmod=0444 repairs/src/services/portfolio_risk_service.py /app/src/services/portfolio_risk_service.py
COPY --chmod=0444 repairs/api/v1/schemas/portfolio.py /app/api/v1/schemas/portfolio.py
COPY --chmod=0444 repairs/src/services/decision_signal_outcome_service.py /app/src/services/decision_signal_outcome_service.py
COPY --chmod=0444 repairs/src/services/decision_signal_us_prices.py /app/src/services/decision_signal_us_prices.py
COPY --chmod=0444 repairs/src/services/run_diagnostics.py /app/src/services/run_diagnostics.py
COPY --chmod=0444 repairs/src/services/run_flow.py /app/src/services/run_flow.py
COPY --chmod=0444 repairs/src/services/us_earnings_calendar.py /app/src/services/us_earnings_calendar.py
COPY --chmod=0444 repairs/src/services/us_public_earnings.py /app/src/services/us_public_earnings.py
COPY --chmod=0444 repairs/src/services/us_volume_profile.py /app/src/services/us_volume_profile.py
COPY --chown=dsa:dsa web-static/ /app/static/
RUN ln -s /app/data/codex /home/dsa/.codex
COPY --chmod=0444 railway_start.py /app/railway_start.py

CMD ["python", "/app/railway_start.py"]
