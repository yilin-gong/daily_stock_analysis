import type React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Database, RefreshCw, Settings2 } from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { dataCapabilityApi } from '../api/dataCapability';
import { AppPage, Badge, Button, Card, EmptyState, InlineAlert, Loading, PageHeader } from '../components/common';
import { MarketNewsSourceMonitor } from '../components/intelligence/MarketNews';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { UiTextKey } from '../i18n/uiText';
import type { DataCapabilityOverview, DataDatasetQuality, DataDatasetStatus, DataProviderCapability, DatasetQualityStatus } from '../types/dataCapability';

type Translate = ReturnType<typeof useUiLanguage>['t'];
const MARKETS = ['all', 'us', 'cn', 'hk', 'jp', 'kr', 'tw'] as const;
type Market = typeof MARKETS[number];
const DEFAULT_MARKET: Market = import.meta.env.VITE_DSA_DEFAULT_MARKET === 'us' ? 'us' : 'all';
const MARKET_NAMES: Record<Market, UiTextKey> = {
  all: 'dataCenter.allMarkets',
  us: 'home.marketRegionUs',
  cn: 'home.marketRegionCn',
  hk: 'home.marketRegionHk',
  jp: 'home.marketRegionJp',
  kr: 'home.marketRegionKr',
  tw: 'home.marketRegionTw',
};

const STATUS_NAMES: Record<DatasetQualityStatus | 'cooldown' | 'unsupported', UiTextKey> = {
  ok: 'dataCenter.statusReady',
  partial: 'dataCenter.statusPartial',
  degraded: 'dataCenter.statusDegraded',
  unconfigured: 'dataCenter.statusUnconfigured',
  unavailable: 'dataCenter.statusUnavailable',
  unknown: 'dataCenter.statusUnknown',
  stale: 'dataCenter.statusStale',
  cooldown: 'dataCenter.statusCooldown',
  unsupported: 'dataCenter.statusUnsupported',
};

const DATASET_NAMES: Record<string, UiTextKey> = {
  'quote.realtime': 'dataCenter.quoteRealtime',
  'quote.snapshot': 'dataCenter.quoteSnapshot',
  'kline.daily': 'dataCenter.dailyBars',
  'daily.quality': 'dataCenter.dailyBars',
  'daily.generic': 'dataCenter.dailyBars',
  'index.daily': 'dataCenter.indexDaily',
  'cn.index.daily': 'dataCenter.indexDaily',
  'market.overview': 'dataCenter.marketOverview',
  'financial.snapshot': 'dataCenter.financialSnapshot',
  'news.events': 'dataCenter.newsEvents',
  'volume.profile': 'dataCenter.volumeProfile',
  'strategy.screening': 'dataCenter.screeningSnapshot',
  'screening.snapshot': 'dataCenter.screeningSnapshot',
  'alert.monitor': 'dataCenter.alertMonitor',
  'portfolio.account': 'dataCenter.portfolioAccount',
};

const DIAGNOSTIC_NAMES: Record<string, UiTextKey> = {
  runtime_probe_not_performed: 'dataCenter.diagUnverified',
  runtime_probe_unknown: 'dataCenter.diagUnverified',
  screening_health_unknown: 'dataCenter.diagUnverified',
  news_sources_configured_unverified: 'dataCenter.diagNewsConfigured',
  news_sources_unconfigured: 'dataCenter.diagNewsUnconfigured',
  provider_not_initialized: 'dataCenter.diagProviderNotInitialized',
  provider_marked_unavailable: 'dataCenter.diagProviderUnavailable',
  screening_engine_unavailable: 'dataCenter.diagProviderUnavailable',
  priority_empty: 'dataCenter.diagPriorityEmpty',
  request_available_priority_empty: 'dataCenter.diagPriorityEmpty',
  unknown_source: 'dataCenter.diagUnknownSource',
  realtime_quote_disabled: 'dataCenter.diagQuoteDisabled',
  fundamental_pipeline_disabled: 'dataCenter.diagFundamentalsDisabled',
  screening_disabled: 'dataCenter.diagScreeningDisabled',
  agent_event_monitor_disabled: 'dataCenter.diagAlertInactive',
  agent_event_monitor_not_running: 'dataCenter.diagAlertInactive',
  tickflow_configured_but_not_in_realtime_priority: 'dataCenter.diagTickflowPriority',
};

const UNOBSERVED_DIAGNOSTICS = new Set([
  'runtime_probe_not_performed',
  'runtime_probe_unknown',
  'screening_health_unknown',
  'news_sources_configured_unverified',
]);

type Presentation = {
  t: Translate;
  sourceName: (token: string) => string;
  formatTimestamp: (value: string) => string | null;
};

type SuccessTime = { timestamp: string; label: string };

function successTime(value: string | null | undefined, presentation: Presentation): SuccessTime | null {
  if (!value) return null;
  const label = presentation.formatTimestamp(value);
  return label ? { timestamp: value, label } : null;
}

function providerSuccess(provider: DataProviderCapability, market: Market, presentation: Presentation): SuccessTime | null {
  if (market === 'all') {
    const globalSuccess = successTime(provider.lastSuccess, presentation);
    if (globalSuccess) return globalSuccess;
  }
  const timestamps = Object.entries(provider.observedMarkets ?? {})
    .filter(([scope]) => market === 'all' || marketOf(scope) === market)
    .map(([, value]) => value)
    .filter((value) => Number.isFinite(Date.parse(value)))
    .sort((left, right) => Date.parse(right) - Date.parse(left));
  return successTime(timestamps[0], presentation);
}

function marketOf(scope: string): Market | undefined {
  const key = scope.toLowerCase().split('.')[0];
  return MARKETS.find((market) => market === key);
}

function marketLabel(scope: string, t: Translate): string {
  const market = marketOf(scope);
  if (!market || market === 'all') return t('dataCenter.globalScope');
  const name = t(MARKET_NAMES[market]);
  if (scope.endsWith('.csi')) return `${name} · ${t('dataCenter.scopeCsiIndex')}`;
  if (scope.endsWith('.exchange')) return `${name} · ${t('dataCenter.scopeExchangeIndex')}`;
  if (scope.endsWith('.index')) return `${name} · ${t('dataCenter.scopeIndex')}`;
  return name;
}

function datasetLabel(dataset: string, t: Translate): string {
  return Object.hasOwn(DATASET_NAMES, dataset) ? t(DATASET_NAMES[dataset]) : dataset;
}

function priorityLabel(scenario: string, t: Translate): string {
  if (scenario === 'news.events') return t('dataCenter.newsChannels');
  const market = marketOf(scenario);
  if (market && (scenario.endsWith('.realtime') || scenario.endsWith('.quote'))) {
    return `${marketLabel(market, t)} · ${t('dataCenter.quoteRealtime')}`;
  }
  if (market && scenario.endsWith('.index.daily')) {
    return `${marketLabel(market, t)} · ${t('dataCenter.indexDaily')}`;
  }
  if (market && scenario.endsWith('.volume.profile')) {
    return `${marketLabel(market, t)} · ${t('dataCenter.volumeProfile')}`;
  }
  const name = datasetLabel(scenario, t);
  return market ? name : `${name} · ${t('dataCenter.globalScope')}`;
}

function formatDiagnostics(
  warnings: string[],
  presentation: Presentation,
  hasObservation = false,
  observedScopes?: ReadonlySet<string>,
): string[] {
  const { t, sourceName } = presentation;
  return [...new Set(warnings.flatMap((warning) => {
    let [code, provider, status] = warning.split(':');
    let scope = '';
    if (marketOf(code) && provider) {
      scope = code;
      [code, provider, status] = warning.slice(code.length + 1).split(':');
    }
    if ((scope ? observedScopes?.has(scope) : hasObservation) && UNOBSERVED_DIAGNOSTICS.has(code)) return [];
    const translated = code === 'source_status' && provider && status && Object.hasOwn(STATUS_NAMES, status)
      ? t('dataCenter.diagSourceStatus', {
        source: sourceName(provider),
        status: t(status === 'unknown' ? 'dataCenter.routeUnknown' : STATUS_NAMES[status as keyof typeof STATUS_NAMES]),
      })
      : t(Object.hasOwn(DIAGNOSTIC_NAMES, code) ? DIAGNOSTIC_NAMES[code] : 'dataCenter.diagOther');
    return [scope ? `${marketLabel(scope, t)} · ${translated}` : translated];
  }))];
}

function StatusBadge({ status, observed = false, t }: { status: DatasetQualityStatus; observed?: boolean; t: Translate }) {
  if (status === 'unknown' && observed) {
    return <Badge variant="info">{t('dataCenter.statusObserved')}</Badge>;
  }
  const variant = status === 'ok' ? 'success'
    : status === 'unavailable' ? 'danger'
      : status === 'unknown' || status === 'unconfigured' ? 'default' : 'warning';
  return <Badge variant={variant}>{t(STATUS_NAMES[status])}</Badge>;
}

function LastSuccess({ success, t }: { success: SuccessTime | null; t: Translate }) {
  return (
    <div>
      <dt className="inline font-medium">{t('dataCenter.lastSuccess')}: </dt>
      <dd className="inline">{success ? <time dateTime={success.timestamp}>{success.label}</time> : t('dataCenter.unobserved')}</dd>
    </div>
  );
}

function SummaryTile({ label, value, note }: { label: string; value: number; note: string }) {
  return (
    <div className="rounded-xl border border-border/75 bg-card/85 px-3 py-3 sm:px-4">
      <div className="text-xs text-secondary-text">{label}</div>
      <div className="mt-2 text-2xl font-semibold text-foreground">{value}</div>
      <div className="mt-1 text-xs text-secondary-text">{note}</div>
    </div>
  );
}

type ScopedDataset = {
  dataset: DataDatasetQuality;
  data: DataDatasetStatus;
  scope: string | null;
  markets: [string, DataDatasetStatus][];
};

function datasetViews(datasets: DataDatasetQuality[], market: Market): ScopedDataset[] {
  return datasets.flatMap<ScopedDataset>((dataset) => {
    const markets = Object.entries(dataset.coverage?.markets ?? {});
    if (market === 'all' || markets.length === 0) return [{ dataset, data: dataset, scope: null, markets }];
    const matching = markets.filter(([scope]) => marketOf(scope) === market);
    if (dataset.dataset === 'news.events' && matching.length === 0) {
      return [{ dataset, data: dataset, scope: null, markets: [] }];
    }
    return matching.map(([scope, data]) => ({ dataset, data, scope, markets: [] }));
  });
}

function ObservationDetails({
  data, success, observationMarket, observedScopes, presentation,
}: {
  data: DataDatasetStatus;
  success: SuccessTime | null;
  observationMarket?: string | null;
  observedScopes?: ReadonlySet<string>;
  presentation: Presentation;
}) {
  const { t, sourceName } = presentation;
  const diagnostics = formatDiagnostics(data.warnings, presentation, Boolean(success), observedScopes);
  return (
    <>
      <dl className="mt-2 space-y-1 break-words text-xs leading-5 text-secondary-text">
        <div><dt className="inline font-medium">{t('dataCenter.source')}: </dt><dd className="inline">{data.source ? sourceName(data.source) : '—'}</dd></div>
        <LastSuccess success={success} t={t} />
        {data.observedSource && success ? (
          <div><dt className="inline font-medium">{t('dataCenter.observedSource')}: </dt><dd className="inline">{sourceName(data.observedSource)}</dd></div>
        ) : null}
        {observationMarket && success ? (
          <div><dt className="inline font-medium">{t('dataCenter.observedMarket')}: </dt><dd className="inline">{marketLabel(observationMarket, t)}</dd></div>
        ) : null}
        {data.fallbackFrom.length ? (
          <div><dt className="inline font-medium">{t('dataCenter.fallbackFrom')}: </dt><dd className="inline">{data.fallbackFrom.map(sourceName).join(' · ')}</dd></div>
        ) : null}
      </dl>
      {diagnostics.length || data.lastError ? (
        <p className="mt-2 break-words text-xs leading-5 text-secondary-text">{[
          ...diagnostics, ...(data.lastError ? [t('dataCenter.recentError')] : []),
        ].join(' ')}</p>
      ) : null}
    </>
  );
}

function DatasetCard({ view, presentation }: { view: ScopedDataset; presentation: Presentation }) {
  const { data, dataset, scope, markets } = view;
  const { t, sourceName } = presentation;
  const title = datasetLabel(dataset.dataset, t);
  const success = successTime(data.lastSuccess, presentation);
  const observedScopes = new Set(markets.filter(([, item]) => successTime(item.lastSuccess, presentation)).map(([key]) => key));
  return (
    <article aria-label={scope ? `${title} · ${marketLabel(scope, t)}` : title} className="min-w-0 rounded-xl border border-border/70 bg-surface/60 p-3">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-foreground">{title}</h3>
        <StatusBadge status={data.status} observed={Boolean(success)} t={t} />
      </header>
      <p className="mt-1 text-xs text-secondary-text">
        {scope ? marketLabel(scope, t) : t(markets.length ? 'dataCenter.allMarkets' : 'dataCenter.globalScope')}
      </p>
      {dataset.coverage?.configuredSources?.length ? (
        <p className="mt-2 break-words text-xs text-secondary-text">{t('dataCenter.configuredSources')}: {dataset.coverage.configuredSources.map(sourceName).join(' · ')}</p>
      ) : null}
      <ObservationDetails
        data={data}
        success={success}
        observationMarket={scope ? null : dataset.coverage?.observedMarket}
        observedScopes={observedScopes}
        presentation={presentation}
      />
      {markets.length ? (
        <details className="mt-2 border-t border-border/60">
          <summary className="min-h-11 cursor-pointer rounded py-3 text-sm font-medium text-foreground focus-visible:outline-2 focus-visible:outline-primary">
            {t('dataCenter.byMarket')}
          </summary>
          <div className="space-y-2">
            {markets.map(([key, status]) => {
              const marketSuccess = successTime(status.lastSuccess, presentation);
              return (
                <div key={key} className="rounded-lg border border-border/60 p-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm font-medium text-foreground">{marketLabel(key, t)}</span>
                    <StatusBadge status={status.status} observed={Boolean(marketSuccess)} t={t} />
                  </div>
                  <ObservationDetails data={status} success={marketSuccess} presentation={presentation} />
                </div>
              );
            })}
          </div>
        </details>
      ) : null}
    </article>
  );
}

const DataCenterPage: React.FC = () => {
  const { language, t } = useUiLanguage();
  const [searchParams, setSearchParams] = useSearchParams();
  const marketParam = searchParams.get('market');
  const market = MARKETS.find((option) => option === marketParam) ?? DEFAULT_MARKET;
  const [overview, setOverview] = useState<DataCapabilityOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [newsRefresh, setNewsRefresh] = useState(0);
  const requestGeneration = useRef(0);
  const timestampFormatter = useMemo(() => new Intl.DateTimeFormat(language === 'zh' ? 'zh-CN' : 'en-US', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', timeZoneName: 'short',
  }), [language]);

  useEffect(() => {
    document.title = `${t('dataCenter.title')} - DSA`;
  }, [t]);

  const load = useCallback(async () => {
    const generation = ++requestGeneration.current;
    setLoading(true);
    setLoadFailed(false);
    try {
      const nextOverview = await dataCapabilityApi.getOverview();
      if (generation === requestGeneration.current) setOverview(nextOverview);
    } catch {
      if (generation === requestGeneration.current) setLoadFailed(true);
    } finally {
      if (generation === requestGeneration.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    return () => {
      requestGeneration.current += 1;
    };
  }, [load]);

  const providerLabels = new Map(overview?.providers.map((provider) => [provider.name, provider.label]) ?? []);
  providerLabels.set('yfinance', 'Yahoo Finance');
  providerLabels.set('alpaca', t('dataCenter.sourceAlpaca'));
  providerLabels.set('alpaca_sip', t('dataCenter.sourceAlpaca'));
  providerLabels.set('codex_web', 'Codex Web Search');
  providerLabels.set('intelligence', t('dataCenter.sourceIntelligence'));
  providerLabels.set('search', t('dataCenter.sourceSearch'));
  const presentation: Presentation = {
    t,
    sourceName: (token) => {
      const [prefix, provider] = token.split(':', 2);
      const scope = provider && marketOf(prefix) ? prefix : undefined;
      const source = scope ? provider : token;
      const label = providerLabels.get(source.toLowerCase()) || source;
      return scope ? `${marketLabel(scope, t)} · ${label}` : label;
    },
    formatTimestamp: (value) => {
      const time = Date.parse(value);
      return Number.isFinite(time) ? timestampFormatter.format(time) : null;
    },
  };

  const datasets = datasetViews(overview?.datasets ?? [], market);
  const priorities = (overview?.priorities ?? []).filter(
    ({ scenario }) => market === 'all' || !marketOf(scenario) || marketOf(scenario) === market,
  );
  const providers = (overview?.providers ?? []).filter(
    (provider) => market === 'all' || provider.markets.some((scope) => marketOf(scope) === market),
  );
  const warnings = formatDiagnostics((overview?.warnings ?? []).filter((warning) => {
    const scope = marketOf(warning.split(':')[0]);
    return market === 'all' || !scope || scope === market;
  }), presentation);
  const configured = providers.filter((item) => item.configured).length;
  const ready = datasets.filter(({ data }) => data.status === 'ok').length;
  const observed = datasets.filter(({ data, dataset, scope }) => {
    const observedMarket = scope || dataset.coverage?.observedMarket;
    return (market === 'all' || !observedMarket || marketOf(observedMarket) === market)
      && Boolean(successTime(data.lastSuccess, presentation));
  }).length;
  const snapshotTime = overview ? presentation.formatTimestamp(overview.asOf) : null;
  const isEmpty = overview && !overview.providers.length && !overview.datasets.length && !overview.priorities.length;

  return (
    <AppPage className="space-y-5">
      <PageHeader title={t('dataCenter.title')} description={t('dataCenter.description')} />

      <div className="flex flex-wrap items-end justify-between gap-3">
        <label className="grid gap-1 text-xs text-secondary-text">
          {t('dataCenter.viewMarket')}
          <select
            className="input-surface input-focus-glow h-11 min-w-36 rounded-xl border bg-transparent px-3 text-sm text-foreground"
            value={market}
            onChange={(event) => {
              const params = new URLSearchParams(searchParams);
              if (event.target.value === DEFAULT_MARKET) params.delete('market');
              else params.set('market', event.target.value);
              setSearchParams(params);
            }}
          >
            {MARKETS.map((item) => <option key={item} value={item}>{t(MARKET_NAMES[item])}</option>)}
          </select>
        </label>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            to="/settings?category=data_source"
            className="inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-2 text-sm font-medium text-secondary-text hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary"
          >
            <Settings2 className="h-4 w-4" aria-hidden="true" />{t('dataCenter.openSettings')}
          </Link>
          <Button size="sm" variant="secondary" className="min-h-11" isLoading={loading} loadingText={t('dataCenter.refreshing')} onClick={() => {
            setNewsRefresh((value) => value + 1);
            void load();
          }}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />{t('dataCenter.refresh')}
          </Button>
        </div>
      </div>

      <p role="status" className="sr-only">{overview && loading ? t('dataCenter.refreshing') : ''}</p>
      {market === 'all' || market === 'us' ? <MarketNewsSourceMonitor refresh={newsRefresh} /> : null}

      {loadFailed ? (
        <InlineAlert
          variant={overview ? 'warning' : 'danger'}
          title={t('dataCenter.loadErrorTitle')}
          message={t(overview ? 'dataCenter.showingLastSnapshot' : 'dataCenter.loadError')}
          action={<Button size="sm" variant="secondary" onClick={() => void load()}>{t('common.retry')}</Button>}
        />
      ) : null}
      {loading && !overview ? <Loading label={t('dataCenter.loading')} /> : null}
      {!loading && isEmpty ? (
        <EmptyState icon={<Database className="h-6 w-6" />} title={t('dataCenter.emptyTitle')} description={t('dataCenter.emptyDescription')} />
      ) : null}

      {overview && !isEmpty ? (
        <>
          {warnings.length ? <InlineAlert variant="warning" title={t('dataCenter.partialTitle')} message={warnings.join(' ')} /> : null}

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 sm:gap-3">
            <SummaryTile label={t('dataCenter.configuredProviders')} value={configured} note={`${providers.length} ${t('dataCenter.totalProviders')}`} />
            <SummaryTile label={t('dataCenter.healthyDatasets')} value={ready} note={`${datasets.length} ${t('dataCenter.totalDatasets')}`} />
            <SummaryTile label={t('dataCenter.observedDatasets')} value={observed} note={t('dataCenter.observedNote')} />
          </div>

          <Card title={t('dataCenter.datasetQuality')} variant="bordered" padding="md">
            <section aria-label={t('dataCenter.datasetQuality')} className="space-y-3">
              <p className="text-xs leading-5 text-secondary-text">
                {t('dataCenter.routeEvidence')}
                {snapshotTime ? <span className="block">{t('dataCenter.snapshotAsOf')}: <time dateTime={overview.asOf}>{snapshotTime}</time></span> : null}
              </p>
              {datasets.length ? (
                <div className="grid gap-3 lg:grid-cols-2">
                  {datasets.map((view) => <DatasetCard key={`${view.dataset.dataset}:${view.scope || 'all'}`} view={view} presentation={presentation} />)}
                </div>
              ) : <EmptyState title={t('dataCenter.noDatasetQuality')} />}
            </section>
          </Card>

          <Card title={t('dataCenter.providers')} variant="bordered" padding="md">
            {providers.length ? (
              <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                {providers.map((provider) => {
                  const providerMarkets = provider.markets.filter((scope) => market === 'all' || marketOf(scope) === market);
                  const capabilities = Object.entries(provider.datasetMarkets).flatMap(([dataset, markets]) => {
                    const relevant = markets.filter((scope) => market === 'all' || marketOf(scope) === market);
                    return relevant.length ? [`${datasetLabel(dataset, t)} · ${relevant.map((scope) => marketLabel(scope, t)).join(', ')}`] : [];
                  });
                  const success = providerSuccess(provider, market, presentation);
                  const details = formatDiagnostics(provider.warnings, presentation, Boolean(success));
                  if (provider.lastError) details.push(t('dataCenter.recentError'));
                  return (
                    <article key={provider.name} aria-label={presentation.sourceName(provider.name)} className="min-w-0 rounded-xl border border-border/70 bg-surface/60 p-3">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <span className="break-words font-semibold text-foreground">{presentation.sourceName(provider.name)}</span>
                        <StatusBadge status={provider.status} observed={Boolean(success)} t={t} />
                      </div>
                      <div className="mt-2 break-words text-xs leading-5 text-secondary-text">
                        <p>{t('dataCenter.markets')}: {providerMarkets.map((scope) => marketLabel(scope, t)).join(', ') || '—'}</p>
                        {capabilities.length ? <p>{t('dataCenter.datasets')}: {capabilities.join(' / ')}</p> : null}
                        <dl><LastSuccess success={success} t={t} /></dl>
                        {details.length ? <p>{details.join(' ')}</p> : null}
                      </div>
                    </article>
                  );
                })}
              </div>
            ) : <EmptyState title={t('dataCenter.noProviders')} />}
          </Card>

          <Card title={t('dataCenter.priorities')} variant="bordered" padding="md">
            {priorities.length ? (
              <div className="grid gap-3 md:grid-cols-2">
                {priorities.map((priority) => (
                  <div key={priority.scenario} className="min-w-0 rounded-xl border border-border/70 bg-surface/60 p-3">
                    <h3 className="text-sm font-semibold text-foreground">{priorityLabel(priority.scenario, t)}</h3>
                    <p className="mt-2 break-words text-sm text-secondary-text">
                      {priority.providers.map(presentation.sourceName).join(priority.scenario === 'news.events' ? ' · ' : ' → ') || '—'}
                    </p>
                    {priority.warnings.length ? (
                      <p className="mt-1 break-words text-xs text-secondary-text">{formatDiagnostics(priority.warnings, presentation).join(' ')}</p>
                    ) : null}
                  </div>
                ))}
              </div>
            ) : <EmptyState title={t('dataCenter.noPriorities')} />}
          </Card>
        </>
      ) : null}
    </AppPage>
  );
};

export default DataCenterPage;
