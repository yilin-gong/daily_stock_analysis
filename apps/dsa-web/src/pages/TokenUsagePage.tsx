import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Activity, Clock3, Cpu, Database, Gauge, RefreshCw } from 'lucide-react';
import { usageApi, type UsageDashboard, type UsageModelBreakdown, type UsagePeriod } from '../api/usage';
import type { ParsedApiError } from '../api/error';
import { ApiErrorAlert, AppPage, Card, EmptyState, PageHeader, StatCard } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { UiLanguage, UiTextKey, UiTextParams } from '../i18n/uiText';
import { cn } from '../utils/cn';

type Translate = (key: UiTextKey, params?: UiTextParams) => string;

const PERIOD_OPTIONS: UsagePeriod[] = ['today', 'month', 'all'];

const PERIOD_LABEL_KEYS: Record<UsagePeriod, UiTextKey> = {
  today: 'usage.period.today',
  month: 'usage.period.month',
  all: 'usage.period.all',
};

const CALL_TYPE_LABEL_KEYS: Record<string, UiTextKey> = {
  analysis: 'usage.callType.analysis',
  agent: 'usage.callType.agent',
  market_review: 'usage.callType.marketReview',
  report_news: 'usage.callType.reportNews',
  web_search: 'usage.callType.webSearch',
  backend_smoke: 'usage.callType.backendSmoke',
};

function getLocale(language: UiLanguage): string {
  return language === 'en' ? 'en-US' : 'zh-CN';
}

function formatNumber(value: number | null | undefined, language: UiLanguage): string {
  return new Intl.NumberFormat(getLocale(language)).format(value ?? 0);
}

function formatMeasuredTokens(value: number, language: UiLanguage, measured: boolean): string {
  return measured ? formatNumber(value, language) : '—';
}

function formatDateTime(value: string, language: UiLanguage, t: Translate, timeZone?: string | null): string {
  if (!value) {
    return '-';
  }
  // Legacy rows carry the server clock but no offset. Preserve that wall time
  // instead of treating it as the browser's clock.
  const withoutOffset = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(value) && !/(Z|[+-]\d{2}:?\d{2})$/i.test(value);
  const date = new Date(withoutOffset ? `${value}Z` : value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  const options: Intl.DateTimeFormatOptions = {
    ...(withoutOffset ? { timeZone: 'UTC' } : { timeZoneName: 'short' }),
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  };
  let formatted: string;
  try {
    formatted = new Intl.DateTimeFormat(getLocale(language), {
      ...options, ...(!withoutOffset && timeZone ? { timeZone } : {}),
    }).format(date);
  } catch (error) {
    if (!(error instanceof RangeError)) throw error;
    formatted = new Intl.DateTimeFormat(getLocale(language), options).format(date);
  }
  return withoutOffset ? t('usage.serverTime', { time: formatted }) : formatted;
}

function getCallTypeLabel(callType: string, t: Translate): string {
  const key = CALL_TYPE_LABEL_KEYS[callType];
  return key ? t(key) : t('usage.callType.unknown', { type: callType || '-' });
}

function buildParsedError(error: unknown, t: Translate): ParsedApiError {
  if (error && typeof error === 'object' && 'parsedError' in error) {
    const parsedError = (error as { parsedError?: ParsedApiError }).parsedError;
    if (parsedError) {
      return parsedError;
    }
  }

  const message = error instanceof Error ? error.message : t('usage.error.message');
  return {
    title: t('usage.error.title'),
    message,
    rawMessage: message,
    category: 'http_error',
  };
}

const ModelUsageCard: React.FC<{ model: UsageModelBreakdown; language: UiLanguage; t: Translate }> = ({ model, language, t }) => {
  const measured = model.calls > (model.missingReceiptCalls ?? 0) + (model.unknownReceiptCalls ?? 0);
  return (
    <Card padding="sm" className="rounded-lg">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="text-base font-semibold text-foreground [overflow-wrap:anywhere]">{model.model}</h3>
          <p className="mt-1 text-xs text-secondary-text">{t('usage.calls', { count: formatNumber(model.calls, language) })}</p>
        </div>
        <span className="rounded-full border border-cyan/20 bg-cyan/10 px-2 py-1 text-xs text-cyan">
          {measured ? t('usage.tokenCount', { count: formatNumber(model.totalTokens, language) }) : t('usage.tokensUnavailable')}
        </span>
      </div>
      <div className="mt-4 grid grid-cols-3 gap-3 text-sm">
        <div>
          <p className="text-xs text-secondary-text">{t('usage.table.prompt')}</p>
          <p className="mt-1 font-medium text-foreground">{formatMeasuredTokens(model.promptTokens, language, measured)}</p>
        </div>
        <div>
          <p className="text-xs text-secondary-text">{t('usage.table.completion')}</p>
          <p className="mt-1 font-medium text-foreground">{formatMeasuredTokens(model.completionTokens, language, measured)}</p>
        </div>
        <div>
          <p className="text-xs text-secondary-text">{t('usage.maxSingleCall')}</p>
          <p className="mt-1 font-medium text-foreground">{formatMeasuredTokens(model.maxTotalTokens, language, measured)}</p>
        </div>
      </div>
    </Card>
  );
};

const TokenUsagePage: React.FC = () => {
  const { language, t } = useUiLanguage();
  const [period, setPeriod] = useState<UsagePeriod>('month');
  const [loadedDashboard, setDashboard] = useState<UsageDashboard | null>(null);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const requestSeqRef = useRef(0);
  const dashboard = loadedDashboard?.period === period ? loadedDashboard : null;
  const missingReceipts = dashboard?.missingReceiptCalls ?? 0;
  const unknownReceipts = dashboard?.unknownReceiptCalls ?? 0;
  const integrityRetries = dashboard?.integrityRetryCalls ?? 0;
  const measured = !dashboard?.totalCalls || dashboard.totalCalls > missingReceipts + unknownReceipts;

  const loadDashboard = useCallback(async () => {
    const requestSeq = requestSeqRef.current + 1;
    requestSeqRef.current = requestSeq;
    setLoading(true);
    setError(null);
    try {
      const data = await usageApi.getDashboard({ period, limit: 50 });
      if (requestSeq !== requestSeqRef.current) {
        return;
      }
      setDashboard(data);
    } catch (err) {
      if (requestSeq !== requestSeqRef.current) {
        return;
      }
      setError(buildParsedError(err, t));
    } finally {
      if (requestSeq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, [period, t]);

  useEffect(() => {
    void loadDashboard();
    return () => {
      requestSeqRef.current += 1;
    };
  }, [loadDashboard]);

  const largestCallTypeTotal = useMemo(() => {
    return Math.max(...(dashboard?.byCallType.map((item) => item.totalTokens) ?? [0]), 1);
  }, [dashboard]);

  return (
    <AppPage>
      <div className="space-y-5">
        <PageHeader
          eyebrow={t('usage.eyebrow')}
          title={t('usage.title')}
          description={t('usage.description')}
          actions={(
            <div className="flex flex-wrap items-center gap-2">
              <div role="group" aria-label={t('usage.reportingPeriod')} className="inline-flex max-w-full flex-wrap gap-2 rounded-xl border border-border/70 bg-card/70 p-1">
                {PERIOD_OPTIONS.map((option) => (
                  <button
                    key={option}
                    type="button"
                    aria-pressed={period === option}
                    onClick={() => {
                      if (option === period) return;
                      setLoading(true);
                      setError(null);
                      setPeriod(option);
                    }}
                    className={cn(
                      'min-h-10 min-w-10 cursor-pointer rounded-lg px-3 py-1.5 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-primary',
                      period === option
                        ? 'bg-primary text-primary-foreground shadow-xs'
                        : 'text-secondary-text hover:bg-hover hover:text-foreground'
                    )}
                  >
                    {t(PERIOD_LABEL_KEYS[option])}
                  </button>
                ))}
              </div>
              <button
                type="button"
                className="btn-secondary inline-flex min-h-11 items-center gap-2 focus-visible:outline-2 focus-visible:outline-primary"
                onClick={() => void loadDashboard()}
                disabled={loading}
              >
                <RefreshCw aria-hidden="true" className={cn('h-4 w-4', loading ? 'motion-safe:animate-spin' : '')} />
                {t('usage.refresh')}
              </button>
            </div>
          )}
        />

        {error ? <ApiErrorAlert error={error} actionLabel={t('common.retry')} onAction={() => void loadDashboard()} /> : null}
        {error && dashboard ? <p role="status" className="text-sm text-warning">{t('usage.previousSnapshot')}</p> : null}
        <p role="status" className="sr-only">{loading ? t('usage.loading') : ''}</p>

        {loading && !dashboard ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
            {Array.from({ length: 4 }).map((_, index) => (
              <div key={index} className="h-28 motion-safe:animate-pulse rounded-2xl border border-border/70 bg-card/60" />
            ))}
          </div>
        ) : null}

        {dashboard ? (
          <>
            <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
              <StatCard
                label={t('usage.totalTokens')}
                value={formatMeasuredTokens(dashboard.totalTokens, language, measured)}
                hint={[
                  dashboard.period === 'all' ? t('usage.allRecorded') : t('usage.dateRange', {
                    from: dashboard.fromDate, to: dashboard.toDate,
                  }),
                  dashboard.timeZone ? t('usage.reportingTimeZone', { zone: dashboard.timeZone }) : null,
                ].filter(Boolean).join(' · ')}
                icon={<Database className="h-5 w-5" />}
                tone="primary"
              />
              <StatCard label={t('usage.totalCalls')} value={formatNumber(dashboard.totalCalls, language)} hint={t('usage.totalCallsHint')} icon={<Activity className="h-5 w-5" />} />
              <StatCard label={t('usage.promptTokens')} value={formatMeasuredTokens(dashboard.totalPromptTokens, language, measured)} hint={t('usage.promptTokensHint')} icon={<Cpu className="h-5 w-5" />} />
              <StatCard label={t('usage.completionTokens')} value={formatMeasuredTokens(dashboard.totalCompletionTokens, language, measured)} hint={t('usage.completionTokensHint')} icon={<Gauge className="h-5 w-5" />} />
            </div>
            {missingReceipts || unknownReceipts || integrityRetries ? (
              <p className="text-sm text-secondary-text">{t('usage.attemptCounts', {
                missing: formatNumber(missingReceipts, language),
                unknown: formatNumber(unknownReceipts, language),
                retried: formatNumber(integrityRetries, language),
              })}</p>
            ) : null}

            {dashboard.totalCalls === 0 ? (
              <EmptyState title={t('usage.emptyTitle')} description={t('usage.emptyDescription')} />
            ) : (
              <div className="grid gap-5 xl:grid-cols-[minmax(0,1.25fr)_minmax(360px,0.75fr)]">
                <section className="space-y-4">
                  <div>
                    <h2 className="text-lg font-semibold text-foreground">{t('usage.modelUsage')}</h2>
                    <p className="mt-1 text-sm text-secondary-text">{t('usage.modelUsageDescription')}</p>
                  </div>
                  <div className="grid gap-4">
                    {dashboard.byModel.map((model) => (
                      <ModelUsageCard key={model.model} model={model} language={language} t={t} />
                    ))}
                  </div>
                </section>

                <section className="space-y-4">
                  <Card title={t('usage.callTypeTitle')} subtitle={t('usage.breakdown')} className="rounded-lg">
                    <div className="space-y-4">
                      {dashboard.byCallType.map((item) => {
                        const groupMeasured = item.calls > (item.missingReceiptCalls ?? 0) + (item.unknownReceiptCalls ?? 0);
                        return (
                          <div key={item.callType}>
                            <div className="flex items-center justify-between gap-3 text-sm">
                              <span className="font-medium text-foreground">{getCallTypeLabel(item.callType, t)}</span>
                              <span className="text-secondary-text">
                                {groupMeasured ? t('usage.tokenCount', { count: formatNumber(item.totalTokens, language) }) : t('usage.tokensUnavailable')}
                              </span>
                            </div>
                            {groupMeasured ? <div aria-hidden="true" className="mt-2 h-2 overflow-hidden rounded-full bg-border/70">
                              <div
                                className="h-full rounded-full bg-cyan"
                                style={{ width: `${(item.totalTokens / largestCallTypeTotal) * 100}%` }}
                              />
                            </div> : null}
                            <p className="mt-1 text-xs text-secondary-text">
                              {t('usage.callTypeDetail', {
                                calls: formatNumber(item.calls, language),
                                prompt: formatMeasuredTokens(item.promptTokens, language, groupMeasured),
                                completion: formatMeasuredTokens(item.completionTokens, language, groupMeasured),
                              })}
                            </p>
                          </div>
                        );
                      })}
                    </div>
                  </Card>
                </section>
              </div>
            )}

            <section className="space-y-3">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <h2 className="text-lg font-semibold text-foreground">{t('usage.recentCalls')}</h2>
                  <p className="mt-1 text-sm text-secondary-text">{t('usage.recentCallsDescription')}</p>
                </div>
                <Clock3 className="h-5 w-5 text-secondary-text" />
              </div>
              <div className="overflow-hidden rounded-2xl border border-border/70 bg-card/75 shadow-soft-card">
                <div className="overflow-x-auto focus-visible:outline-2 focus-visible:outline-cyan" role="region" aria-label={t('usage.recentCalls')} tabIndex={0}>
                  <table className="min-w-full divide-y divide-border/70 text-sm">
                    <thead className="bg-surface-2/70 text-left text-xs uppercase tracking-[0.16em] text-secondary-text">
                      <tr>
                        <th scope="col" className="px-4 py-3 font-medium">{t('usage.table.time')}</th>
                        <th scope="col" className="px-4 py-3 font-medium">{t('usage.table.type')}</th>
                        <th scope="col" className="px-4 py-3 font-medium">{t('usage.table.model')}</th>
                        <th scope="col" className="px-4 py-3 text-right font-medium">{t('usage.table.prompt')}</th>
                        <th scope="col" className="px-4 py-3 text-right font-medium">{t('usage.table.completion')}</th>
                        <th scope="col" className="px-4 py-3 text-right font-medium">{t('usage.table.total')}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {dashboard.recentCalls.length ? dashboard.recentCalls.map((item) => {
                        const unknown = item.receiptStatus === 'unknown' || item.receiptStatus === 'missing';
                        return (
                          <tr key={item.id} className="hover:bg-hover/60">
                            <td className="whitespace-nowrap px-4 py-3 text-secondary-text">{formatDateTime(item.calledAt, language, t, dashboard.timeZone)}</td>
                            <td className="whitespace-nowrap px-4 py-3 text-foreground">{getCallTypeLabel(item.callType, t)}</td>
                            <td className="min-w-56 px-4 py-3">
                              <div className="max-w-[18rem] font-medium text-foreground [overflow-wrap:anywhere]">{item.model}</div>
                              {item.stockCode ? <div className="text-xs text-secondary-text">{item.stockCode}</div> : null}
                              {item.backend || item.attemptKind === 'integrity_retry' || unknown ? (
                                <div className="text-xs text-secondary-text">{[
                                  item.backend === 'codex_cli' ? 'Codex CLI' : item.backend === 'litellm' ? 'LiteLLM' : item.backend,
                                  item.attemptKind === 'integrity_retry' ? t('usage.retryAttempt') : null,
                                  unknown ? t(item.receiptStatus === 'missing' ? 'usage.receiptMissing' : 'usage.receiptUnknown') : null,
                                ].filter(Boolean).join(' · ')}</div>
                              ) : null}
                            </td>
                            <td className="whitespace-nowrap px-4 py-3 text-right text-secondary-text">{formatMeasuredTokens(item.promptTokens, language, !unknown)}</td>
                            <td className="whitespace-nowrap px-4 py-3 text-right text-secondary-text">{formatMeasuredTokens(item.completionTokens, language, !unknown)}</td>
                            <td className="whitespace-nowrap px-4 py-3 text-right font-medium text-foreground">{formatMeasuredTokens(item.totalTokens, language, !unknown)}</td>
                          </tr>
                        );
                      }) : (
                        <tr>
                          <td colSpan={6} className="px-4 py-8 text-center text-secondary-text">{t('usage.noRecentCalls')}</td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          </>
        ) : null}
      </div>
    </AppPage>
  );
};

export default TokenUsagePage;
