import { useCallback, useEffect, useId, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, ExternalLink, FileChartColumn } from 'lucide-react';
import {
  EARNINGS_METRICS, stockEarningsApi, type EarningsComparison, type EarningsFiling, type EarningsMetric,
  type EarningsQuarter, type StockEarningsCall, type StockEarningsHistory, type StockEarningsScope,
} from '../../api/stockEarnings';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { ReportLanguage } from '../../types/analysis';
import { easternSessionDate, hourTimestamp, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button, Drawer } from '../common';
import { getUsQuoteKey } from '../watchlist/watchlistRowState';
import { QuarterlyEarningsTrend } from './QuarterlyEarningsTrend';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

type Copy = (typeof STOCK_EARNINGS_TEXT)[ReportLanguage];
type Scope = { stockCode: string; reportId?: number; reportCutoff?: string | null };
type LanguageProps = { language?: ReportLanguage };
const CALL_SECTIONS = ['management', 'guidance', 'qa'] as const;
const RECHECK_MS = [2_000, 8_000, 15_000];
const pendingHistory = (data: StockEarningsHistory) => data.status === 'pending' || data.reason === 'source_pending';
const pendingCall = (data: StockEarningsCall) => data.status === 'pending';

function safeSource(url: string | null | undefined, sec = false): string | null {
  try {
    const link = new URL(url ?? '');
    if (link.protocol !== 'https:' || link.username || link.password || link.port) return null;
    if (sec && link.hostname !== 'www.sec.gov' && link.hostname !== 'sec.gov') return null;
    return link.href;
  } catch {
    return null;
  }
}

function scopeMatches(data: StockEarningsScope, { stockCode, reportId, reportCutoff }: Scope): boolean {
  const requested = getUsQuoteKey(stockCode);
  if (!requested || typeof data?.symbol !== 'string' || getUsQuoteKey(data.symbol) !== requested
    || data.reportId !== (reportId ?? null)) return false;
  const actual = hourTimestamp(data.asOf);
  const expected = hourTimestamp(reportCutoff);
  return !Number.isFinite(expected) || !Number.isFinite(actual) || actual <= expected;
}

function validDate(day: string | null | undefined) {
  return Number.isFinite(sessionTimestamp(day));
}

function knownBy(filing: EarningsFiling | undefined, cutoff: string | null, report: boolean) {
  if (!filing) return false;
  const asOf = hourTimestamp(cutoff);
  const accepted = hourTimestamp(filing.acceptedAt);
  if (!Number.isFinite(asOf)) return !report && (Number.isFinite(accepted) || validDate(filing.filed));
  if (Number.isFinite(accepted)) return accepted <= asOf;
  return !report && validDate(filing.filed) && filing.filed! <= easternSessionDate(asOf);
}

function visibleQuarters(history: StockEarningsHistory, report: boolean) {
  if (history.status === 'unavailable' && history.reason !== 'stale_source' && history.sourceQuality !== 'stale') return [];
  const seen = new Set<string>();
  return [...history.quarters].sort((a, b) => b.periodEnd.localeCompare(a.periodEnd)).filter((quarter) => {
    const knownDate = easternSessionDate(hourTimestamp(quarter.filing?.acceptedAt)) || quarter.filing?.filed;
    if (seen.has(quarter.periodEnd) || !validDate(quarter.periodStart) || !validDate(quarter.periodEnd)
      || quarter.periodStart > quarter.periodEnd || !knownBy(quarter.filing, history.asOf, report)
      || !knownDate || quarter.periodEnd > knownDate) return false;
    seen.add(quarter.periodEnd);
    return true;
  });
}

function useEarningsResource<T>(load: (signal: AbortSignal) => Promise<T>, pending: (data: T) => boolean) {
  const [attempt, setAttempt] = useState(0);
  const [response, setResponse] = useState<{ attempt: number; data: T | null } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    const read = async (recheck: number) => {
      try {
        const data = await load(controller.signal);
        if (controller.signal.aborted) return;
        setResponse({ attempt, data });
        if (pending(data) && recheck < RECHECK_MS.length) {
          timer = window.setTimeout(() => {
            if (document.visibilityState !== 'hidden') void read(recheck + 1);
          }, RECHECK_MS[recheck]);
        }
      } catch {
        if (recheck === 0 && !controller.signal.aborted) setResponse({ attempt, data: null });
      }
    };
    void read(0);
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [attempt, load, pending]);
  return { response: response?.attempt === attempt ? response : null, retry: () => setAttempt((value) => value + 1) };
}

function DateValue({ day }: { day: string | null | undefined }) {
  return validDate(day) ? <time dateTime={day ?? undefined}>{day}</time> : null;
}

function ClockValue({ at, copy }: { at: string | null | undefined; copy: Copy }) {
  const instant = hourTimestamp(at);
  if (!Number.isFinite(instant)) return null;
  const format = new Intl.DateTimeFormat(copy.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/New_York' });
  return <time dateTime={at ?? undefined}>{format.format(instant)} {copy.et}</time>;
}

function FilingDate({ filing, copy }: { filing: EarningsFiling; copy: Copy }) {
  return validDate(filing.filed) ? <DateValue day={filing.filed} /> : <ClockValue at={filing.acceptedAt} copy={copy} />;
}

function SourceLink({ url, children }: { url: string; children: ReactNode }) {
  return <a href={url} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center gap-1.5 text-sm font-medium text-primary underline underline-offset-2">
    {children}<ExternalLink className="size-3.5 shrink-0" aria-hidden="true" />
  </a>;
}

function Notice({ children, retry, copy, error = false }: { children: ReactNode; retry?: () => void; copy: Copy; error?: boolean }) {
  return <div role={error ? 'alert' : 'status'} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-subtle px-3 py-2 text-sm text-secondary-text">
    <span>{children}</span>{retry ? <Button variant="ghost" size="sm" className="min-h-11" onClick={retry}>{copy.retry}</Button> : null}
  </div>;
}

function finite(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function amount(value: number, metric: EarningsMetric, currency: string | null, copy: Copy, signed = false) {
  if (metric === 'grossMarginPct') return `${new Intl.NumberFormat(copy.locale, {
    maximumFractionDigits: 2, signDisplay: signed ? 'exceptZero' : 'auto',
  }).format(value)}${signed ? ` ${copy.points}` : '%'}`;
  const code = currency && /^[A-Z]{3}$/.test(currency) ? currency : null;
  return new Intl.NumberFormat(copy.locale, {
    ...(code ? { style: 'currency', currency: code } : {}),
    notation: metric === 'dilutedEps' ? 'standard' : 'compact',
    maximumFractionDigits: metric === 'dilutedEps' ? 4 : 2,
    signDisplay: signed ? 'exceptZero' : 'auto',
  }).format(value);
}

function comparisonFor(quarter: EarningsQuarter, metric: EarningsMetric, period: 'qoq' | 'yoy') {
  const value = quarter.comparisons?.[period]?.[metric];
  return value && finite(value.previous) && finite(value.current) && finite(value.delta)
    && value.current === quarter.metrics[metric] && validDate(value.previousPeriodEnd) && value.previousPeriodEnd < quarter.periodEnd
    ? value : null;
}

function changeText(value: EarningsComparison, item: EarningsMetric, currency: string | null, copy: Copy) {
  const turn = value.previous < 0 && value.current > 0 ? copy.lossToProfit
    : value.previous > 0 && value.current < 0 ? copy.profitToLoss : null;
  const delta = amount(value.delta, item, currency, copy, true);
  if (turn) return `${turn} ${delta}`;
  if (item !== 'grossMarginPct' && value.previous > 0 && finite(value.changePct)) {
    return new Intl.NumberFormat(copy.locale, { style: 'percent', maximumFractionDigits: 1, signDisplay: 'exceptZero' }).format(value.changePct / 100);
  }
  return delta;
}

function MetricTable({ quarter, copy }: { quarter: EarningsQuarter; copy: Copy }) {
  return <section aria-label={copy.values}>
    <table aria-label={copy.values} className="w-full table-fixed border-collapse text-start text-xs tabular-nums sm:text-sm">
      <colgroup><col className="w-[32%]" /><col className="w-[26%]" /><col /><col /></colgroup>
      <thead><tr className="border-b border-subtle text-secondary-text">
        <th scope="col" className="py-2 text-left font-medium">{copy.metric}</th>
        <th scope="col" className="px-1 py-2 text-right font-medium">{copy.value}</th>
        <th scope="col" className="px-1 py-2 text-right font-medium">{copy.qoq}</th>
        <th scope="col" className="py-2 text-right font-medium">{copy.yoy}</th>
      </tr></thead>
      <tbody>{EARNINGS_METRICS.map((item) => {
        const value = quarter.metrics[item];
        const method = quarter.metricMethods?.[item];
        return <tr key={item} className="border-b border-subtle align-top">
          <th scope="row" className="py-2 pr-1 text-left font-medium text-secondary-text">{copy.metrics[item]}
            {item === 'dilutedEps' ? <small className="block">{copy.perShare}</small> : null}
            {method && method !== 'reported' && Object.hasOwn(copy.methods, method)
              ? <small className="block font-normal leading-snug">{copy.methods[method]}</small> : null}
          </th>
          <td className="px-1 py-2 text-right font-semibold text-foreground [overflow-wrap:anywhere]">
            {finite(value) ? amount(value, item, quarter.currency, copy) : <span aria-label={copy.missing}>—</span>}
          </td>
          {(['qoq', 'yoy'] as const).map((period) => {
            const point = comparisonFor(quarter, item, period);
            return <td key={period} className="px-1 py-2 text-right font-medium text-secondary-text [overflow-wrap:anywhere]">
              {point ? changeText(point, item, quarter.currency, copy) : <span aria-label={copy.missing}>—</span>}
            </td>;
          })}
        </tr>;
      })}</tbody>
    </table>
    <p className="mt-2 text-xs leading-relaxed text-secondary-text">{copy.comparisonNote}</p>
  </section>;
}

function FinancialHighlights({ quarter, copy }: { quarter: EarningsQuarter; copy: Copy }) {
  const choices = (item: EarningsMetric) => (['yoy', 'qoq'] as const).flatMap((period) => {
    const change = comparisonFor(quarter, item, period);
    return change && change.delta !== 0 ? [{ item, change, period: copy[period] }] : [];
  });
  const revenue = choices('revenue')[0];
  const earnings = [...choices('netIncome'), ...choices('dilutedEps')];
  const reversal = earnings.find(({ change }) => change.previous * change.current < 0);
  const operations = [...choices('grossMarginPct'), ...choices('operatingCashFlow'), ...choices('grossProfit')];
  const divergent = revenue ? operations.find(({ change }) => Math.sign(change.delta) !== Math.sign(revenue.change.delta)) : undefined;
  const points = (reversal ? [reversal, revenue, divergent ?? operations[0]]
    : [revenue, earnings[0], divergent ?? operations[0]]).filter(Boolean);
  if (!points.length) return null;
  return <section aria-label={copy.highlights} className="rounded-xl border border-subtle bg-secondary/40 px-3 py-2.5">
    <h3 className="text-sm font-semibold text-foreground">{copy.highlights}</h3>
    <ul className="mt-1.5 space-y-1 text-sm text-secondary-text">{points.map(({ item, change, period }) => (
      <li key={item}><strong className="font-semibold text-foreground">{copy.metrics[item]} </strong>
        {copy.comparison(period, amount(change.previous, item, quarter.currency, copy),
          amount(change.current, item, quarter.currency, copy), changeText(change, item, quarter.currency, copy))}</li>
    ))}</ul>
  </section>;
}

function RecentAnnouncements({ data, historical, copy }: { data: StockEarningsHistory; historical: boolean; copy: Copy }) {
  const links = (data.recentAnnouncements ?? []).flatMap((filing) => {
    const url = safeSource(filing.url, true);
    return url && knownBy(filing, data.asOf, historical) ? [{ filing, url }] : [];
  });
  if (!links.length) return null;
  return <section aria-label={copy.announcements} className="rounded-xl border border-subtle px-3 py-2 text-xs text-secondary-text">
    <h3 className="font-semibold text-foreground">{copy.announcements}</h3>
    <ul className="flex flex-wrap gap-x-4">{links.map(({ filing, url }) => (
      <li key={url}><SourceLink url={url}>{filing.form} · <FilingDate filing={filing} copy={copy} /></SourceLink></li>
    ))}</ul>
  </section>;
}

function CallContent({ scope, periodEnd, copy }: { scope: Scope; periodEnd: string; copy: Copy }) {
  const { stockCode, reportId, reportCutoff } = scope;
  const load = useCallback(async (signal: AbortSignal) => {
    const data = await stockEarningsApi.getCall(stockCode, periodEnd, reportId ?? null, signal);
    if (!scopeMatches(data, { stockCode, reportId, reportCutoff }) || data.periodEnd !== periodEnd || !Array.isArray(data.summary)) {
      throw new Error('Mismatched earnings call response');
    }
    return data;
  }, [stockCode, periodEnd, reportId, reportCutoff]);
  const { response, retry } = useEarningsResource(load, pendingCall);
  if (!response) return <Notice copy={copy}>{copy.callLoading}</Notice>;
  if (!response.data) return <Notice copy={copy} retry={retry} error>{copy.callError}</Notice>;
  const data = response.data;
  if (data.status === 'pending') return <Notice copy={copy} retry={retry}>{copy.callPending}</Notice>;
  const url = safeSource(data.sourceUrl);
  const kind = data.sourceKind && Object.hasOwn(copy.sourceKinds, data.sourceKind) ? copy.sourceKinds[data.sourceKind] : null;
  const cutoff = hourTimestamp(data.asOf);
  if (data.reason === 'missing_report_time' || (reportId !== undefined && !Number.isFinite(cutoff))) {
    return <Notice copy={copy}>{copy.historicalUnavailable}</Notice>;
  }
  if (data.reason === 'not_yet_available_as_of' || [data.callAt, data.publishedAt].some((date) => hourTimestamp(date) > cutoff)
    || (validDate(data.callDate) && Number.isFinite(cutoff) && data.callDate! > easternSessionDate(cutoff))) {
    return <Notice copy={copy}>{copy.callAfterReport}</Notice>;
  }
  if ((data.status !== 'available' && data.reason !== 'summary_unavailable') || !url || !kind) {
    const canRetry = ['', 'source_unavailable', 'transcript_unavailable', 'provider_unavailable'].includes(data.reason ?? '');
    return <Notice copy={copy} retry={canRetry ? retry : undefined}>{copy.callUnavailable}</Notice>;
  }
  const sections = CALL_SECTIONS.map((category) => ({ category, entries: data.summary.filter((entry) => (
    entry.category === category && typeof entry.text === 'string' && entry.text.trim()
    && (category !== 'qa' || data.sourceKind === 'full_transcript')
  )) })).filter(({ entries }) => entries.length);
  const callTime = hourTimestamp(data.callAt);
  const dateLink = safeSource(data.callDateSourceUrl);
  const sourceHost = new URL(url).hostname;
  const providerDoc = sourceHost === 'www.alphavantage.co' || sourceHost === 'alphavantage.co';
  return <div className="space-y-2.5">
    {data.sourceQuality === 'seed_snapshot' ? <Notice copy={copy} retry={retry}>{copy.callCached}
      {Number.isFinite(hourTimestamp(data.sourceObservedAt)) ? <span className="block text-xs">
        {copy.sourceChecked} <ClockValue at={data.sourceObservedAt} copy={copy} />
      </span> : null}
    </Notice> : null}
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-secondary-text">
      <span className="font-semibold text-foreground">{kind}</span>
      {data.sourceLabel ? <span>{data.sourceLabel}</span> : null}
      {Number.isFinite(callTime) || validDate(data.callDate) ? <span>{copy.callDate} {Number.isFinite(callTime)
        ? <ClockValue at={data.callAt} copy={copy} /> : <DateValue day={data.callDate} />}</span> : null}
      {Number.isFinite(hourTimestamp(data.publishedAt)) ? <span>{copy.publication} <ClockValue at={data.publishedAt} copy={copy} /></span> : null}
    </div>
    <div className="flex flex-wrap gap-x-4">
      <SourceLink url={url}>{providerDoc ? copy.providerDocs : copy.callSource}</SourceLink>
      {dateLink && dateLink !== url ? <SourceLink url={dateLink}>{copy.callDateSource}</SourceLink> : null}
    </div>
    {sections.length ? sections.map(({ category, entries }) => (
      <div key={category}>
        <h4 className="text-sm font-semibold text-foreground">{copy.sections[category]}</h4>
        <ul className="mt-1.5 list-disc space-y-1 pl-5 text-sm leading-relaxed text-secondary-text">{entries.map((entry, index) => {
          const localized = copy.locale === 'zh-CN' ? entry.textZh?.trim() : null;
          return <li key={`${category}:${index}`}>
            {entry.speaker ? <strong className="font-medium text-foreground">{entry.speaker} · </strong> : null}
            {entry.format === 'excerpt' && !localized ? <span className="mr-1 text-xs text-muted-text">{copy.excerpt}</span> : null}
            {localized || entry.text}
          </li>;
        })}</ul>
      </div>
    )) : <p className="text-sm text-secondary-text">{providerDoc ? copy.providerNoSummary : copy.callNoSummary}</p>}
  </div>;
}

function EarningsContent({ scope, copy, language }: { scope: Scope; copy: Copy; language: ReportLanguage }) {
  const { stockCode, reportId, reportCutoff } = scope;
  const [selected, setSelected] = useState('');
  const [callQuarter, setCallQuarter] = useState<string | null>(null);
  const callId = useId();
  const load = useCallback(async (signal: AbortSignal) => {
    const data = await stockEarningsApi.getHistory(stockCode, reportId ?? null, signal);
    if (!scopeMatches(data, { stockCode, reportId, reportCutoff }) || !Array.isArray(data.quarters)) {
      throw new Error('Mismatched earnings history response');
    }
    return data;
  }, [stockCode, reportId, reportCutoff]);
  const { response, retry } = useEarningsResource(load, pendingHistory);
  if (!response) return <Notice copy={copy}>{copy.loading}</Notice>;
  if (!response.data) return <Notice copy={copy} retry={retry} error>{copy.error}</Notice>;
  const data = response.data;
  const historical = reportId !== undefined;
  const stale = data.reason === 'stale_source' || data.sourceQuality === 'stale';
  const announcements = <RecentAnnouncements data={data} historical={historical} copy={copy} />;
  const quarters = visibleQuarters(data, historical);
  const quarter = quarters.find((entry) => entry.periodEnd === selected) ?? quarters[0];
  if (!quarter) {
    const message = pendingHistory(data) ? copy.pending : data.reason === 'source_unavailable' ? copy.sourceUnavailable
      : data.reason === 'invalid_symbol' ? copy.unsupported : historical && !Number.isFinite(hourTimestamp(data.asOf))
        ? copy.historicalUnavailable : copy.noQuarters;
    return <div className="space-y-3">{announcements}
      <Notice copy={copy} retry={pendingHistory(data) || data.reason === 'source_unavailable' ? retry : undefined}>{message}</Notice>
    </div>;
  }
  const quarterLabel = (item: EarningsQuarter) => Number.isInteger(item.fiscalYear) && item.fiscalQuarter >= 1 && item.fiscalQuarter <= 4
    ? `${copy.fiscal(item.fiscalYear, item.fiscalQuarter)} · ${item.periodEnd}` : item.periodEnd;
  const filingUrl = safeSource(quarter.filing.url, true);
  const metricSources = new Map<string, { url: string; filing: EarningsFiling; metrics: Set<EarningsMetric> }>();
  for (const metric of EARNINGS_METRICS) {
    for (const filing of quarter.metricFilings?.[metric] ?? []) {
      const url = safeSource(filing.url, true);
      if (!url || !knownBy(filing, data.asOf, historical)) continue;
      const key = filing.accession || url;
      const existing = metricSources.get(key);
      if (existing) existing.metrics.add(metric);
      else metricSources.set(key, { url, filing, metrics: new Set([metric]) });
    }
  }
  const filings = [...metricSources.values()];
  const showMetricSources = filings.some(({ filing }) => filing.accession !== quarter.filing.accession);
  const showCall = callQuarter === quarter.periodEnd;
  const changeQuarter = (periodEnd: string) => {
    if (periodEnd === quarter.periodEnd) return;
    setSelected(periodEnd);
    setCallQuarter(null);
  };
  return <div className="min-w-0 space-y-4">
    {announcements}
    <div className="flex flex-wrap items-end justify-between gap-2">
      <label className="grid min-w-0 gap-1 text-xs font-medium text-secondary-text">{copy.quarter}
        <select value={quarter.periodEnd} onChange={(event) => changeQuarter(event.currentTarget.value)}
          className="min-h-11 min-w-0 rounded-lg border border-subtle bg-base px-2 text-sm text-foreground">
          {quarters.map((item) => <option key={item.periodEnd} value={item.periodEnd}>{quarterLabel(item)}</option>)}
        </select>
      </label>
      {Number.isFinite(hourTimestamp(data.asOf)) ? <span className="text-xs text-secondary-text">
        {historical ? copy.reportCutoff : copy.observed} <ClockValue at={data.asOf} copy={copy} />
      </span> : null}
    </div>
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-secondary-text">
      <span>{copy.period} <DateValue day={quarter.periodStart} />–<DateValue day={quarter.periodEnd} /></span>
      <span>{validDate(quarter.filing.filed) ? copy.filed : copy.accepted} <FilingDate filing={quarter.filing} copy={copy} /></span>
      {quarter.currency ? <span>{copy.currency} {quarter.currency}</span> : null}
      {filingUrl ? <SourceLink url={filingUrl}>{copy.filingLink}{quarter.filing.form ? ` · ${quarter.filing.form}` : ''}</SourceLink> : null}
    </div>
    {stale ? <Notice copy={copy} retry={retry}>{historical ? copy.staleHistorical : copy.stale}
      {Number.isFinite(hourTimestamp(data.sourceFetchedAt)) ? <span className="block text-xs">{copy.sourceChecked} <ClockValue at={data.sourceFetchedAt} copy={copy} /></span> : null}
    </Notice>
      : pendingHistory(data) ? <Notice copy={copy} retry={retry}>{copy.pending}</Notice>
        : data.status === 'partial' ? <Notice copy={copy}>{copy.partial}</Notice> : null}
    <QuarterlyEarningsTrend quarters={quarters} selectedPeriodEnd={quarter.periodEnd} onSelectQuarter={changeQuarter} language={language} />
    <FinancialHighlights quarter={quarter} copy={copy} />
    <MetricTable quarter={quarter} copy={copy} />
    {showMetricSources ? <details className="text-sm text-secondary-text">
      <summary className="flex min-h-11 cursor-pointer items-center gap-2 font-medium text-primary focus-visible:outline-2 focus-visible:outline-primary">
        {copy.metricSources}<ChevronDown className="size-3.5" aria-hidden="true" />
      </summary>
      <ul>{filings.map(({ url, filing, metrics }) => <li key={url} className="flex flex-wrap items-center gap-x-3">
        <SourceLink url={url}>{filing.form} · <FilingDate filing={filing} copy={copy} /></SourceLink>
        <span>{[...metrics].map((metric) => copy.metrics[metric]).join(' / ')}</span>
      </li>)}</ul>
    </details> : null}
    <section aria-label={copy.call} data-testid="stock-earnings-call" className="rounded-xl border border-subtle px-3 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-x-2">
        <h3 className="text-sm font-semibold text-foreground">{copy.call}</h3>
        <Button size="sm" variant="secondary" className="min-h-11" aria-expanded={showCall} aria-controls={callId}
          onClick={() => setCallQuarter(showCall ? null : quarter.periodEnd)}>{showCall ? copy.closeCall : copy.openCall}</Button>
      </div>
      <div id={callId} hidden={!showCall}>{showCall ? <CallContent key={quarter.periodEnd} scope={scope} periodEnd={quarter.periodEnd} copy={copy} /> : null}</div>
    </section>
  </div>;
}

export function StockEarningsHistoryDrawer({ scope, stockName, onClose, language }: LanguageProps & {
  scope: Scope; stockName?: string | null; onClose: () => void;
}) {
  const { language: uiLanguage } = useUiLanguage();
  const contentLanguage = language ?? uiLanguage;
  const copy = STOCK_EARNINGS_TEXT[contentLanguage];
  const name = stockName?.trim();
  const symbol = scope.stockCode.trim();
  const instrument = name && name.toUpperCase() !== symbol.toUpperCase() ? `${name} (${symbol})` : symbol;
  return createPortal(<Drawer isOpen onClose={onClose} title={`${copy.title} · ${instrument}`} width="max-w-3xl" zIndex={100}>
    <div data-testid="stock-earnings-history"><EarningsContent key={`${symbol}:${scope.reportId ?? ''}`} scope={scope} copy={copy} language={contentLanguage} /></div>
  </Drawer>, document.body);
}

export function StockEarningsHistoryReportButton({ scope, stockName, language }: LanguageProps & { scope: Scope; stockName: string }) {
  const { language: uiLanguage } = useUiLanguage();
  const [open, setOpen] = useState(false);
  const copy = STOCK_EARNINGS_TEXT[language ?? uiLanguage];
  return <>
    <Button type="button" variant="ghost" size="sm" aria-haspopup="dialog" className="min-h-11 gap-1.5 px-2" onClick={() => setOpen(true)}>
      <FileChartColumn className="size-4" aria-hidden="true" />{copy.title}
    </Button>
    {open ? <StockEarningsHistoryDrawer scope={scope} stockName={stockName} language={language} onClose={() => setOpen(false)} /> : null}
  </>;
}
