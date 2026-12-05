import { useEffect, useId, useState } from 'react';
import { CalendarDays, ChevronDown } from 'lucide-react';
import { earningsCalendarApi, type EarningsCalendarSnapshot, type EarningsReleaseTime, type EarningsSource } from '../../api/earningsCalendar';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiTextKey } from '../../i18n/uiText';
import { Button } from '../common';

const MAX_STOCK_CODES = 250;
const MAX_STOCK_CODE_LENGTH = 24;
const PUBLIC_RETRY_DELAYS_MS = [2500, 5000, 9000];
const RELEASE_TIME_LABELS: Partial<Record<EarningsReleaseTime, UiTextKey>> = {
  before_open: 'earnings.beforeOpen',
  after_close: 'earnings.afterClose',
  during_session: 'earnings.duringSession',
};
const PROVIDERS: Record<EarningsSource, string> = {
  yfinance: 'Yahoo Finance',
  nasdaq: 'Nasdaq',
  finnhub: 'Finnhub',
  alpha_vantage: 'Alpha Vantage',
};

interface EarningsCalendarProps {
  stockCodes: string[];
  compact?: boolean;
  scopeKey?: string;
}

type CalendarState = EarningsCalendarSnapshot | { status: 'loading' | 'error' };

export function EarningsCalendar({ stockCodes, compact = false, scopeKey }: EarningsCalendarProps) {
  const uniqueCodes = Array.from(new Set(stockCodes.map((code) => code.trim().toUpperCase())
    .filter((code) => code.length > 0 && code.length <= MAX_STOCK_CODE_LENGTH)));
  if (uniqueCodes.length === 0) return null;

  const codeKey = JSON.stringify(uniqueCodes.slice(0, MAX_STOCK_CODES).sort());
  return (
    <EarningsCalendarContent
      key={`${scopeKey ?? ''}:${codeKey}`}
      codeKey={codeKey}
      compact={compact}
      limited={uniqueCodes.length > MAX_STOCK_CODES}
    />
  );
}

function EarningsCalendarContent({ codeKey, compact, limited }: { codeKey: string; compact: boolean; limited: boolean }) {
  const { language, t } = useUiLanguage();
  const listId = useId();
  const [calendar, setCalendar] = useState<CalendarState>({ status: 'loading' });
  const [reload, setReload] = useState(0);
  const [showAll, setShowAll] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let retryTimer: number | undefined;
    const load = async (attempt: number) => {
      try {
        const snapshot = await earningsCalendarApi.getSnapshot(JSON.parse(codeKey) as string[], controller.signal);
        if (controller.signal.aborted) return;
        setCalendar(snapshot);
        if (attempt < PUBLIC_RETRY_DELAYS_MS.length && (snapshot.refreshPending ?? snapshot.reason === 'public_pending')) {
          retryTimer = window.setTimeout(() => void load(attempt + 1), PUBLIC_RETRY_DELAYS_MS[attempt]);
        }
      } catch {
        if (!controller.signal.aborted) {
          setCalendar((previous) => attempt > 0 && 'events' in previous ? previous : { status: 'error' });
        }
      }
    };
    void load(0);
    return () => {
      controller.abort();
      window.clearTimeout(retryTimer);
    };
  }, [codeKey, reload]);

  const { status } = calendar;
  const hasCalendar = status === 'ready' || status === 'partial' || status === 'stale';
  const events = hasCalendar ? calendar.events ?? [] : [];
  const reason = 'reason' in calendar ? calendar.reason : null;
  const pending = 'refreshPending' in calendar ? calendar.refreshPending ?? reason === 'public_pending' : reason === 'public_pending';
  const fetchTime = 'fetchedAt' in calendar && calendar.fetchedAt ? Date.parse(calendar.fetchedAt) : NaN;
  const source = 'source' in calendar ? calendar.source : null;
  const provider = source && source !== 'mixed' ? PROVIDERS[source] : null;
  const matchedSymbols = 'matchedSymbolCount' in calendar ? calendar.matchedSymbolCount : undefined;
  const requestedSymbols = 'requestedSymbolCount' in calendar ? calendar.requestedSymbolCount : undefined;
  const locale = language === 'zh' ? 'zh-CN' : 'en-US';
  const releaseDateFormat = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' });
  const updateFormat = new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/New_York',
  });
  const initialCount = compact ? 3 : 6;

  let summary = t('earnings.unavailable');
  if (status === 'loading') summary = t('earnings.loading');
  if (status === 'unconfigured') summary = t('earnings.unconfigured');
  if (status === 'stale') summary = t('earnings.stale');
  if (status === 'partial') summary = t('earnings.partial');
  if (status === 'ready') summary = events.length ? t('earnings.count', { count: events.length }) : t('earnings.empty');
  if (status === 'unavailable' && pending) summary = t('earnings.pending');

  const providerReason = reason === 'quota' ? t('earnings.quota')
    : reason === 'authorization' ? t('earnings.authorization')
    : pending ? t('earnings.publicPending') : null;

  return (
    <section aria-label={t('earnings.title')} className="home-subpanel min-w-0 text-left">
      <details open={!compact} className="group">
        <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 rounded-xl px-3 py-2 focus-visible:outline-2 focus-visible:outline-primary [&::-webkit-details-marker]:hidden">
          <CalendarDays className="h-4 w-4 shrink-0 text-cyan" aria-hidden="true" />
          <span className="mr-auto text-sm font-semibold text-foreground">{t('earnings.title')}</span>
          <span role="status" className={`text-right text-xs ${status === 'stale' || status === 'partial' ? 'text-warning' : 'text-secondary-text'}`}>{summary}</span>
          <ChevronDown className="h-4 w-4 shrink-0 text-secondary-text group-open:rotate-180" aria-hidden="true" />
        </summary>
        <div className="home-divider space-y-2 border-t px-3 py-3 text-xs leading-5 text-secondary-text">
          {hasCalendar && (
            <>
              {status === 'stale' && <p>{t('earnings.staleDetail')} {providerReason}</p>}
              {status === 'partial' && (
                <p>
                  {typeof matchedSymbols === 'number' && typeof requestedSymbols === 'number'
                    ? t('earnings.coverage', { matched: matchedSymbols, requested: requestedSymbols })
                    : t('earnings.partialDetail')} {providerReason}
                </p>
              )}
              {events.length === 0 && status !== 'partial' && <p>{t(status === 'stale' ? 'earnings.emptyStale' : 'earnings.emptyDetail')}</p>}
              {events.length > 0 && (
                <ul id={listId} role="list" className={compact ? '' : 'grid gap-x-4 md:grid-cols-2'}>
                  {(showAll ? events : events.slice(0, initialCount)).map((event) => {
                    const releaseDate = Date.parse(event.reportDate);
                    const releaseDateEnd = event.reportDateEnd ? Date.parse(event.reportDateEnd) : NaN;
                    const hasDateRange = Number.isFinite(releaseDateEnd) && releaseDateEnd > releaseDate;
                    const releaseTimeLabel = RELEASE_TIME_LABELS[event.timeOfDay];
                    const eventProvider = PROVIDERS[event.source];
                    const exactSource = event.source === 'nasdaq' &&
                      event.sourceUrl === `https://www.nasdaq.com/market-activity/earnings?date=${event.reportDate}`
                      ? event.sourceUrl : null;
                    const estimate = typeof event.estimate === 'number' && Number.isFinite(event.estimate)
                      ? new Intl.NumberFormat(locale, {
                        maximumFractionDigits: 4,
                        ...(event.currency && /^[A-Z]{3}$/.test(event.currency)
                          ? { style: 'currency', currency: event.currency, currencyDisplay: 'code' }
                          : {}),
                      }).format(event.estimate)
                      : null;
                    return (
                      <li key={`${event.symbol}-${event.reportDate}`} className="home-divider grid grid-cols-[minmax(0,1fr)_minmax(0,58%)] gap-x-2 border-b py-1.5">
                        <div className="flex flex-wrap items-baseline gap-x-2">
                          <span className="break-words font-semibold text-foreground">{event.symbol}</span>
                          {exactSource ? <a className="home-accent-link" href={exactSource} target="_blank" rel="noreferrer">{eventProvider}</a>
                            : eventProvider && event.source !== source ? <span>{eventProvider}</span> : null}
                          {event.dateCertainty && <span>{t(event.dateCertainty === 'confirmed' ? 'earnings.dateConfirmed' : 'earnings.dateEstimated')}</span>}
                          {event.stale && <span>{t('earnings.stale')}</span>}
                        </div>
                        <div className="min-w-0 text-right tabular-nums">
                          <time dateTime={event.reportDate} className="whitespace-nowrap">
                            {Number.isFinite(releaseDate) ? releaseDateFormat.format(releaseDate) : event.reportDate}
                          </time>
                          {hasDateRange && <> {t('earnings.dateRangeSeparator')} <time dateTime={event.reportDateEnd ?? undefined} className="whitespace-nowrap">{releaseDateFormat.format(releaseDateEnd)}</time></>}
                        </div>
                        {estimate && <span className="tabular-nums">{t('earnings.estimate', { amount: estimate })}</span>}
                        {releaseTimeLabel && <span className="col-start-2 text-right">{t(releaseTimeLabel)}</span>}
                      </li>
                    );
                  })}
                </ul>
              )}
              {events.length > initialCount && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="min-h-9 text-xs"
                  aria-expanded={showAll}
                  aria-controls={listId}
                  onClick={() => setShowAll(!showAll)}
                >
                  {showAll ? t('earnings.showLess') : t('earnings.showAll', { count: events.length })}
                </Button>
              )}
            </>
          )}
          {status === 'unconfigured' && <p>{t('earnings.unconfiguredDetail')}</p>}
          {(status === 'unavailable' || status === 'error') && (
            <div className="flex flex-wrap items-center gap-2">
              <p>{providerReason ?? t('earnings.unavailableDetail')}</p>
              {status === 'error' && (
                <Button
                  variant="ghost"
                  size="sm"
                  className="text-xs"
                  onClick={() => {
                    setCalendar({ status: 'loading' });
                    setReload((version) => version + 1);
                  }}
                >
                  {t('common.retry')}
                </Button>
              )}
            </div>
          )}
          {limited && <p>{t('earnings.limited', { count: MAX_STOCK_CODES })}</p>}
          {hasCalendar && (
            <p>
              {provider && <>{provider}{' · '}</>}
              {source === 'mixed' && <>{t('earnings.multiSource')}{' · '}</>}
              {t('earnings.providerHint')}
            </p>
          )}
          {Number.isFinite(fetchTime) && <p>{t('earnings.updated', { time: updateFormat.format(fetchTime) })}</p>}
        </div>
      </details>
    </section>
  );
}
