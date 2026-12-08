FROM node:22-alpine AS codex-cli

RUN npm install --prefix /opt/codex-install --ignore-scripts --no-audit --no-fund @openai/codex@0.174.0 \
    && mv /opt/codex-install/node_modules/@openai/codex-linux-*/vendor/* /opt/codex-runtime \
    && /opt/codex-runtime/bin/codex --version

FROM ghcr.io/zhulinsen/daily_stock_analysis:v3.35.0@sha256:0a62ca6e930a9c8fdac447d4306a9210166ca4b3eb8896b3a31f457361cf0d95 AS dsa-base

FROM dsa-base AS runtime-patches

# Stage the packaged Python sources once. Generated patches below take precedence.
COPY --chown=dsa:dsa repairs/ /tmp/dsa-source/
RUN chmod -R u=rwX,go=rX /tmp/dsa-source

# Treat a missing tool channel as optional for an explicitly CLI-only setup.
RUN python - <<'PY'
from pathlib import Path

source = Path('/tmp/dsa-source/src/services/system_config_service.py').read_text(encoding='utf-8')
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
                "message": "普通分析使用 Codex CLI。原生多 Agent 编排可另配 LiteLLM。",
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

source = Path('/tmp/dsa-source/src/services/intelligence_service.py').read_text(encoding='utf-8')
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
RUN python - <<'PY'
from pathlib import Path

source = Path('/tmp/dsa-source/src/core/pipeline.py').read_text(encoding='utf-8')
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
RUN python /tmp/patch_report_news.py /tmp/dsa-source/src/services/history_service.py /tmp/history_service.py \
    && python /tmp/patch_codex_usage.py /app/src/llm/local_cli_backend.py /tmp/local_cli_backend.py \
    && python /tmp/patch_codex_news.py /tmp/pipeline.py /tmp/pipeline_with_codex_news.py \
        /tmp/local_cli_backend.py /tmp/local_cli_backend_with_codex_news.py \
    && python /tmp/patch_codex_model.py /tmp/local_cli_backend_with_codex_news.py /tmp/local_cli_backend_with_model.py \
    && python /tmp/patch_codex_ask.py /tmp/dsa-source/api/v1/endpoints/agent.py /tmp/agent.py \
        /app/src/agent/chat_object_decision.py /tmp/chat_object_decision.py

COPY --chmod=0444 patch_us_screening.py /tmp/
RUN python /tmp/patch_us_screening.py /app /tmp/us_screening /tmp/dsa-source/src/services/screening_service.py

RUN python - <<'PY'
from pathlib import Path

source = Path('/tmp/dsa-source/src/services/generation_backend_status_service.py').read_text(encoding='utf-8')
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


PY

FROM dsa-base

# Reap orphaned descendants when scheduled analyses exit or are cancelled.
RUN apt-get update && apt-get install -y --no-install-recommends tini \
    && rm -rf /var/lib/apt/lists/*

# Read issuer-published PDF earnings call transcripts.
RUN python -m pip install --no-cache-dir --only-binary=:all: --no-deps pypdf==6.21.4

ENV ENV_FILE=/app/data/runtime.env \
    DATABASE_PATH=/app/data/stock_analysis.db \
    TZ=America/New_York \
    NEWS_INTEL_AUTO_FETCH_ENABLED=true \
    DSA_CODEX_ASK_ENABLED=true \
    DSA_TAVILY_DAILY_REQUEST_LIMIT=3 \
    DSA_CODEX_NEWS_ENABLED=true \
    DSA_US_SIGNAL_OUTCOME_REFILL_ENABLED=true \
    DSA_WATCHLIST_AUTO_QUOTES_ENABLED=true \
    DSA_US_SESSION_AUTOMATION_ENABLED=true \
    PATH="/opt/dsa-codex/bin:/opt/dsa-codex/codex-path:${PATH}"

COPY --from=runtime-patches --chown=root:root /tmp/dsa-source/ /app/
COPY --from=codex-cli /opt/codex-runtime/ /opt/dsa-codex/
COPY --from=runtime-patches --chmod=0444 /tmp/system_config_service.py /app/src/services/system_config_service.py
COPY --from=runtime-patches --chmod=0444 /tmp/intelligence_service.py /app/src/services/intelligence_service.py
COPY --from=runtime-patches --chmod=0444 /tmp/pipeline_with_codex_news.py /app/src/core/pipeline.py
COPY --from=runtime-patches --chmod=0444 /tmp/history_service.py /app/src/services/history_service.py
COPY --from=runtime-patches --chmod=0444 /tmp/report_news.py /app/src/services/report_news.py
COPY --from=runtime-patches --chmod=0444 /tmp/local_cli_backend_with_model.py /app/src/llm/local_cli_backend.py
COPY --from=runtime-patches --chmod=0444 /tmp/generation_backend_status_service.py /app/src/services/generation_backend_status_service.py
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
COPY --chmod=0444 us_momentum_6_1.yaml /app/src/services/screening/strategies/us_momentum_6_1.yaml
COPY --chmod=0444 us_near_52w_high.yaml /app/src/services/screening/strategies/us_near_52w_high.yaml
COPY --chmod=0444 us_volume_breakout_20d.yaml /app/src/services/screening/strategies/us_volume_breakout_20d.yaml
COPY --chmod=0444 us_low_volatility_63d.yaml /app/src/services/screening/strategies/us_low_volatility_63d.yaml
COPY --chmod=0444 watchlist_quotes.py /app/src/services/watchlist_quotes.py
COPY --chmod=0444 watchlist_app.py /app/api/app.py
COPY --chmod=0444 watchlist_stocks.py /app/api/v1/endpoints/stocks.py
COPY --chown=dsa:dsa web-static/ /app/static/
RUN ln -s /app/data/codex /home/dsa/.codex
COPY --chmod=0444 railway_start.py /app/railway_start.py

ENTRYPOINT ["/usr/bin/tini", "-s", "--", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["python", "/app/railway_start.py"]
