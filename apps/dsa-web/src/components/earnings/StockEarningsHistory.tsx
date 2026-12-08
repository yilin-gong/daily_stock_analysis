import { useCallback, useEffect, useId, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, ExternalLink, FileChartColumn } from 'lucide-react';
import {
  EARNINGS_EXPECTATION_METRICS, EARNINGS_METRICS, EARNINGS_REVISION_WINDOWS, isPreliminaryEarningsFiling, isSecEarningsExhibit, stockEarningsApi,
  type EarningsComparison, type EarningsFiling, type EarningsForwardEstimate, type EarningsForwardQuarter, type EarningsMetric,
  type EarningsQuarter, type StockEarningsCall, type StockEarningsHistory, type StockEarningsScope,
} from '../../api/stockEarnings';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { ReportLanguage } from '../../types/analysis';
import { easternSessionDate, hourTimestamp, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button, Drawer } from '../common';
import { getUsQuoteKey } from '../watchlist/watchlistRowState';
import { ForwardEarningsEstimates } from './ForwardEarningsEstimates';
import { QuarterlyEarningsTrend } from './QuarterlyEarningsTrend';
import { EXPECTATION_TEXT } from './quarterlyExpectationText';
import { disclosureUrl, reportedMetricSources, safeSource } from './stockEarningsSources';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

type Copy = (typeof STOCK_EARNINGS_TEXT)[ReportLanguage];
type Scope = { stockCode: string; reportId?: number; reportCutoff?: string | null };
type LanguageProps = { language?: ReportLanguage };
const UNKNOWN_ISSUER_REASONS = new Set(['invalid_symbol', 'unsupported_symbol', 'issuer_not_found', 'issuer_not_verified']);
const CALL_SECTIONS = ['management', 'guidance', 'qa'] as const;
const RECHECK_MS = [2_000, 8_000, 15_000];
const pendingHistory = (data: StockEarningsHistory) => data.status === 'pending' || data.reason === 'source_pending';
const recheckHistory = (data: StockEarningsHistory) => pendingHistory(data) || (data.reportId === null && data.expectationsPending === true);
const pendingCall = (data: StockEarningsCall) => data.status === 'pending';
const pendingForward = (data: StockEarningsHistory) => data.forwardEstimatesPending === true;
const pendingAnalystEvidence = (data: StockEarningsHistory) => pendingForward(data) || data.expectationsPending === true;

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
  const issuer = filing.sourceKind === 'issuer_release';
  const asOf = hourTimestamp(cutoff);
  const publication = hourTimestamp(issuer ? filing.publishedAt : filing.acceptedAt);
  if (isSecEarningsExhibit(filing) && !Number.isFinite(publication)) return false;
  const observed = Math.max(...[hourTimestamp(filing.knownBy), publication].filter(Number.isFinite));
  if (!Number.isFinite(asOf)) return !report && (Number.isFinite(observed) || (!issuer && validDate(filing.filed)));
  if (Number.isFinite(observed)) return observed <= asOf;
  return !issuer && !report && validDate(filing.filed) && filing.filed! <= easternSessionDate(asOf);
}

function visibleQuarters(history: StockEarningsHistory, report: boolean) {
  if (history.status === 'unavailable' && history.reason !== 'stale_source' && history.sourceQuality !== 'stale') return [];
  const seen = new Set<string>();
  const asOf = hourTimestamp(history.asOf);
  const sorted = [...history.quarters].sort((a, b) => b.periodEnd.localeCompare(a.periodEnd)
    || Number(isPreliminaryEarningsFiling(a.filing)) - Number(isPreliminaryEarningsFiling(b.filing)));
  return sorted.flatMap((quarter) => {
    const { filing, periodStart, periodEnd } = quarter;
    if (seen.has(periodEnd) || !filing || !disclosureUrl(filing) || !validDate(periodStart) || !validDate(periodEnd)
      || periodStart > periodEnd || !knownBy(filing, history.asOf, report)) return [];
    const publication = filing.sourceKind === 'issuer_release' ? filing.publishedAt : filing.acceptedAt;
    const knownDate = easternSessionDate(hourTimestamp(publication)) || filing.filed;
    if (!knownDate || periodEnd > knownDate) return [];
    seen.add(periodEnd);

    const metrics = { ...quarter.metrics };
    for (const metric of EARNINGS_METRICS) {
      const inputs = quarter.metricFilings?.[metric];
      if (inputs?.some((source) => !disclosureUrl(source) || !knownBy(source, history.asOf, report))) metrics[metric] = null;
    }
    const expectations: EarningsQuarter['expectations'] = {};
    const analystEstimates: EarningsQuarter['analystEstimates'] = {};
    const issuerGuidance: EarningsQuarter['issuerGuidance'] = {};
    for (const metric of EARNINGS_EXPECTATION_METRICS) {
      const estimate = quarter.analystEstimates?.[metric];
      const estimateUrl = safeSource(estimate?.sourceUrl);
      if (estimate && estimateUrl && typeof estimate.sourceLabel === 'string' && estimate.sourceLabel.trim()
        && finite(estimate.estimate) && /^[A-Z]{3}$/.test(estimate.currency)
        && ['reported', 'adjusted', 'provider_comparable'].includes(estimate.basis)
        && hourTimestamp(estimate.knownBy) <= asOf) analystEstimates[metric] = { ...estimate, sourceUrl: estimateUrl };
      const point = quarter.expectations?.[metric];
      const sourceUrl = safeSource(point?.sourceUrl);
      if (point && sourceUrl && typeof point.sourceLabel === 'string' && point.sourceLabel.trim()
        && [point.actual, point.estimate, point.delta].every(finite) && /^[A-Z]{3}$/.test(point.currency)
        && ['beat', 'miss', 'met'].includes(point.outcome) && ['reported', 'adjusted', 'provider_comparable'].includes(point.basis)
        && hourTimestamp(point.knownBy) <= asOf) expectations[metric] = { ...point, sourceUrl, actualSourceUrl: safeSource(point.actualSourceUrl) };
      const guidance = quarter.issuerGuidance?.[metric];
      const guidanceUrl = safeSource(guidance?.sourceUrl);
      if (!guidance || !guidanceUrl || typeof guidance.sourceLabel !== 'string' || !guidance.sourceLabel.trim()
        || !finite(guidance.low) || !finite(guidance.high) || guidance.low > guidance.high || !/^[A-Z]{3}$/.test(guidance.currency)
        || !['reported', 'adjusted'].includes(guidance.basis) || !(hourTimestamp(guidance.knownBy) <= asOf)) continue;

      const actualUrl = safeSource(guidance.actualSourceUrl);
      const actualTime = hourTimestamp(guidance.actualKnownBy);
      const financialMetric = metric === 'eps' ? 'dilutedEps' : 'revenue';
      const matchesFiling = guidance.basis === 'reported' && guidance.currency === quarter.currency && guidance.actual === metrics[financialMetric];
      const filedActualUrl = matchesFiling ? disclosureUrl(quarter.metricFilings?.[financialMetric]?.[0] ?? filing) : null;
      const actualSourceUrl = actualUrl ?? filedActualUrl;
      const actualTimeAllowed = guidance.actualKnownBy == null ? !report || Boolean(filedActualUrl) : actualTime <= asOf;
      const actual = finite(guidance.actual) && actualSourceUrl && actualTimeAllowed ? guidance.actual : null;
      const classified = actual === null ? null : actual > guidance.high ? 'above' : actual < guidance.low ? 'below' : 'within';
      issuerGuidance[metric] = {
        ...guidance, sourceUrl: guidanceUrl, actual, actualSourceUrl: actual === null ? null : actualSourceUrl,
        actualKnownBy: actual === null ? null : guidance.actualKnownBy, outcome: classified === guidance.outcome ? classified : null,
      };
    }
    const issuerGuidanceNotes = (Array.isArray(quarter.issuerGuidanceNotes) ? quarter.issuerGuidanceNotes : []).flatMap((note) => {
      const sourceUrl = safeSource(note?.sourceUrl);
      if (!note || !sourceUrl || !['year_end_arr', 'fiscal_year_revenue'].includes(note.metric) || !Number.isInteger(note.targetYear)
        || note.targetYear < 1900 || note.targetYear > 2200 || !finite(note.low) || !finite(note.high)
        || note.low < 0 || note.low > note.high || !/^[A-Z]{3}$/.test(note.currency)
        || typeof note.sourceLabel !== 'string' || !note.sourceLabel.trim() || !(hourTimestamp(note.knownBy) <= asOf)) return [];
      return [{ ...note, sourceUrl }];
    });
    return [{ ...quarter, metrics, expectations, analystEstimates, issuerGuidance, issuerGuidanceNotes }];
  });
}

function visibleForwardQuarters(data: StockEarningsHistory, reportedPeriodEnd: string): EarningsForwardQuarter[] {
  const asOf = hourTimestamp(data.asOf);
  if (!Number.isFinite(asOf) || !Array.isArray(data.forwardEstimates)) return [];
  const latestReported = visibleQuarters(data, false)[0]?.periodEnd ?? '';
  const lastReported = reportedPeriodEnd > latestReported ? reportedPeriodEnd : latestReported;
  const sessionDate = easternSessionDate(asOf);
  const seen = new Set<string>();
  return data.forwardEstimates.filter((quarter) => quarter && validDate(quarter.periodEnd) && quarter.periodEnd > lastReported)
    .sort((left, right) => left.periodEnd.localeCompare(right.periodEnd)).flatMap((quarter) => {
      if (seen.has(quarter.periodEnd)) return [];
      // A provider can report a month-end for the issuer's week-ending fiscal quarter.
      if (quarter.periodEndBasis !== 'verified' && sessionTimestamp(quarter.periodEnd) - sessionTimestamp(lastReported) <= 7 * 86_400_000) return [];
      const estimates: EarningsForwardQuarter['estimates'] = {};
      for (const metric of EARNINGS_EXPECTATION_METRICS) {
        const estimate = quarter.estimates?.[metric];
        const sourceUrl = safeSource(estimate?.sourceUrl);
        if (!estimate || !sourceUrl || !finite(estimate.estimate) || typeof estimate.sourceLabel !== 'string' || !estimate.sourceLabel.trim()
          || !/^[A-Z]{3}$/.test(estimate.currency) || !['reported', 'adjusted', 'provider_comparable'].includes(estimate.basis)
          || !(hourTimestamp(estimate.knownBy) <= asOf)) continue;
        const { analystCount: count, estimateLow, estimateHigh } = estimate;
        const validRange = finite(estimateLow) && finite(estimateHigh) && estimateLow <= estimate.estimate && estimate.estimate <= estimateHigh;
        const revisionCounts: NonNullable<EarningsForwardEstimate['revisionCounts']> = {};
        if (metric === 'eps') for (const window of EARNINGS_REVISION_WINDOWS) {
          const values = estimate.revisionCounts?.[window];
          if (values && Number.isSafeInteger(values.up) && values.up >= 0 && Number.isSafeInteger(values.down) && values.down >= 0) {
            revisionCounts[window] = values;
          }
        }
        estimates[metric] = {
          ...estimate, sourceUrl, analystCount: finite(count) && Number.isSafeInteger(count) && count > 0 ? count : null,
          estimateLow: validRange ? estimateLow : null, estimateHigh: validRange ? estimateHigh : null, revisionCounts,
        };
      }
      if (!Object.keys(estimates).length) return [];
      seen.add(quarter.periodEnd);
      const { expectedReportDate, fiscalYear, fiscalQuarter } = quarter;
      return [{
        ...quarter, estimates,
        expectedReportDate: expectedReportDate && validDate(expectedReportDate) && expectedReportDate > quarter.periodEnd
          && expectedReportDate >= sessionDate ? expectedReportDate : null,
        fiscalYear: finite(fiscalYear) && Number.isInteger(fiscalYear) && fiscalYear >= 1900 && fiscalYear <= 2200 ? fiscalYear : null,
        fiscalQuarter: finite(fiscalQuarter) && Number.isInteger(fiscalQuarter) && fiscalQuarter >= 1 && fiscalQuarter <= 4 ? fiscalQuarter : null,
      }];
    }).slice(0, 2);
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
          const resume = () => {
            if (controller.signal.aborted || document.visibilityState === 'hidden') return;
            document.removeEventListener('visibilitychange', resume);
            void read(recheck + 1);
          };
          timer = window.setTimeout(() => {
            if (document.visibilityState === 'hidden') {
              document.addEventListener('visibilitychange', resume, { signal: controller.signal });
            } else resume();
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

function LiveForwardEarnings({ stockCode, reportedPeriodEnd, language, onHistory }: {
  stockCode: string; reportedPeriodEnd: string; language: ReportLanguage; onHistory: (quarters: EarningsQuarter[]) => void;
}) {
  const load = useCallback(async (signal: AbortSignal) => {
    const data = await stockEarningsApi.getHistory(stockCode, null, signal, { includeForward: true });
    if (!scopeMatches(data, { stockCode }) || !Array.isArray(data.quarters)) throw new Error('Mismatched forecast response');
    return data;
  }, [stockCode]);
  const { response, retry } = useEarningsResource(load, pendingAnalystEvidence);
  const data = response?.data;
  useEffect(() => {
    if (data) onHistory(visibleQuarters(data, false));
  }, [data, onHistory]);
  const error = Boolean(response && !data);
  const pending = !response || Boolean(data && pendingForward(data));
  return <ForwardEarningsEstimates language={language} quarters={data ? visibleForwardQuarters(data, reportedPeriodEnd) : []}
    pending={pending} error={error} retry={error || (response && pending) ? retry : undefined} />;
}

function DateValue({ day }: { day: string | null | undefined }) {
  return validDate(day) ? <time dateTime={day ?? undefined}>{day}</time> : null;
}

function ClockValue({ at, copy, precise = false }: { at: string | null | undefined; copy: Copy; precise?: boolean }) {
  const instant = hourTimestamp(at);
  if (!Number.isFinite(instant)) return null;
  const format = new Intl.DateTimeFormat(copy.locale, { dateStyle: 'medium', timeStyle: precise ? 'medium' : 'short', timeZone: 'America/New_York' });
  return <time dateTime={at ?? undefined}>{format.format(instant)} {copy.et}</time>;
}

function FilingDate({ filing, copy, exhibitTime = false }: { filing: EarningsFiling; copy: Copy; exhibitTime?: boolean }) {
  if (filing.form === '424B4' && Number.isFinite(hourTimestamp(filing.acceptedAt))) {
    return <ClockValue at={filing.acceptedAt} copy={copy} precise />;
  }
  if (exhibitTime && isSecEarningsExhibit(filing)) return <ClockValue at={filing.acceptedAt} copy={copy} precise />;
  if (filing.sourceKind === 'issuer_release' && Number.isFinite(hourTimestamp(filing.publishedAt))) {
    return <ClockValue at={filing.publishedAt} copy={copy} />;
  }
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

function missingMetrics(quarter: EarningsQuarter) {
  return EARNINGS_METRICS.filter((metric) => !finite(quarter.metrics[metric]));
}

function MissingValue({ label }: { label: string }) {
  return <><span aria-hidden="true">—</span><span className="sr-only">{label}</span></>;
}

function amount(value: number, metric: EarningsMetric, currency: string | null, copy: Copy, signed = false, precision = 2) {
  if (metric === 'grossMarginPct') return `${new Intl.NumberFormat(copy.locale, {
    maximumFractionDigits: precision, signDisplay: signed ? 'exceptZero' : 'auto',
  }).format(value)}${signed ? ` ${copy.points}` : '%'}`;
  const code = currency && /^[A-Z]{3}$/.test(currency) ? currency : null;
  return new Intl.NumberFormat(copy.locale, {
    ...(code ? { style: 'currency', currency: code } : {}),
    notation: metric === 'dilutedEps' ? 'standard' : 'compact',
    maximumFractionDigits: metric === 'dilutedEps' ? 4 : precision,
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

function ComparisonSourceNote({ change, metric, currency, copy }: {
  change: EarningsComparison; metric: EarningsMetric; currency: string | null; copy: Copy;
}) {
  const source = safeSource(change.comparisonSourceUrl);
  const original = change.originalPrevious;
  let label: string;
  if (finite(original) && original !== change.previous) label = copy.restatement(amount(original, metric, currency, copy, false, 3));
  else if ((original === null || original === undefined) && source) label = copy.comparatorDisclosed;
  else return null;
  return <span className="mt-0.5 block text-[11px] font-normal leading-tight text-secondary-text">
    {source ? <a href={source} target="_blank" rel="noopener noreferrer"
      className="inline-block min-h-6 min-w-6 text-primary underline underline-offset-2 focus-visible:outline-2">{label}</a> : label}
  </span>;
}

function metricLabel(quarter: EarningsQuarter, metric: EarningsMetric, copy: Copy) {
  return metric === 'netIncome' && quarter.metricScopes?.netIncome === 'issuer_attributable'
    ? copy.issuerAttributableNetIncome : copy.metrics[metric];
}

function calculationLabel(quarter: EarningsQuarter, metric: EarningsMetric, copy: Copy, isNebius: boolean) {
  const method = quarter.metricMethods?.[metric];
  if (!method || method === 'reported' || !Object.hasOwn(copy.methods, method)) return null;
  if (isNebius && method === 'revenue_less_cost') return copy.nebiusRevenueLessCost;
  if (isNebius && metric === 'grossMarginPct' && method === 'derived_ratio' && quarter.metricMethods?.grossProfit === 'revenue_less_cost') {
    return copy.nebiusGrossMargin;
  }
  return copy.methods[method];
}

function CompanyChartReadout({ id, quarter, previous, metric, language, isNebius }: {
  id: string; quarter: EarningsQuarter; previous?: EarningsQuarter; metric: EarningsMetric; language: ReportLanguage; isNebius: boolean;
}) {
  const copy = STOCK_EARNINGS_TEXT[language];
  const guidance = EXPECTATION_TEXT[language];
  const value = quarter.metrics[metric];
  const calculation = calculationLabel(quarter, metric, copy, isNebius);
  const label = metricLabel(quarter, metric, copy);
  const sourceUrls = reportedMetricSources(quarter, metric);
  const pastValue = previous?.metrics.dilutedEps;
  const priorEps = metric === 'dilutedEps' && finite(value) && previous && finite(pastValue) && quarter.currency
    && previous.currency === quarter.currency && quarter.accountingBasis && previous.accountingBasis === quarter.accountingBasis
    ? { quarter: previous, value: pastValue, sources: reportedMetricSources(previous, metric) } : null;
  return <section id={id} aria-labelledby={`${id}-heading`} data-testid="stock-earnings-company-comparison" data-inspected-quarter={quarter.periodEnd}
    className="mt-2 min-w-0 rounded-lg border border-subtle px-2.5 py-2 text-xs">
    <h4 id={`${id}-heading`} className="text-sm font-semibold text-foreground">
      {label} · {copy.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)}{' '}
      <time className="text-xs font-normal text-secondary-text" dateTime={quarter.periodEnd}>{quarter.periodEnd}</time>
    </h4>
    <dl className="mt-1 grid grid-cols-3 gap-2 text-secondary-text tabular-nums">
      <div className="min-w-0"><dt>{guidance.companyActual}</dt><dd className="font-semibold text-foreground [overflow-wrap:anywhere]">
        {finite(value) ? amount(value, metric, quarter.currency, copy) : guidance.companyActualMissing(label)}
        {finite(value) && calculation ? <small className="block font-normal text-secondary-text">{calculation}</small> : null}
      </dd></div>
      {(['qoq', 'yoy'] as const).map((period) => {
        const change = comparisonFor(quarter, metric, period);
        const previousEps = !change && period === 'qoq' ? priorEps : null;
        return <div key={period} className="min-w-0" data-company-period={period}><dt>{previousEps ? copy.priorReportedEps : copy[period]}</dt>
          <dd className="font-semibold text-foreground [overflow-wrap:anywhere]">
            {change ? <>{changeText(change, metric, quarter.currency, copy)}
              <ComparisonSourceNote change={change} metric={metric} currency={quarter.currency} copy={copy} />
            </> : previousEps ? <>
              {amount(previousEps.value, metric, quarter.currency, copy)}
              <time className="block text-[11px] font-normal text-secondary-text" dateTime={previousEps.quarter.periodEnd}>{previousEps.quarter.periodEnd}</time>
              {[...previousEps.sources].map(([url, label]) => <a key={url} href={url} target="_blank" rel="noopener noreferrer"
                className="inline-flex min-h-8 items-center gap-1 text-[11px] font-normal text-primary underline underline-offset-2 focus-visible:outline-2">
                {copy.priorDisclosures}{label ? ` · ${label}` : ''}<ExternalLink size={12} aria-hidden="true" />
              </a>)}
            </> : copy.missing}
          </dd>
        </div>;
      })}
    </dl>
    {finite(value) && sourceUrls.size ? <div className="flex flex-wrap gap-x-2 text-[11px] text-secondary-text">
      {quarter.accountingBasis ? <span className="self-center">{copy.accounting[quarter.accountingBasis]}</span> : null}
      {[...sourceUrls].map(([url, label]) => <a key={url} href={url} target="_blank" rel="noopener noreferrer"
        className="inline-flex min-h-8 items-center gap-1 break-words text-primary underline underline-offset-2 focus-visible:outline-2">
        {guidance.companySource}{label ? ` · ${label}` : ''}<ExternalLink size={12} aria-hidden="true" />
      </a>)}
    </div> : null}
  </section>;
}

function MetricTable({ quarter, copy, isNebius }: { quarter: EarningsQuarter; copy: Copy; isNebius: boolean }) {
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
        const calculation = calculationLabel(quarter, item, copy, isNebius);
        const supplemented = !isPreliminaryEarningsFiling(quarter.filing) && finite(value)
          && quarter.metricFilings?.[item]?.some(isPreliminaryEarningsFiling);
        return <tr key={item} className="border-b border-subtle align-top">
          <th scope="row" className="py-2 pr-1 text-left font-medium text-secondary-text">{metricLabel(quarter, item, copy)}
            {item === 'dilutedEps' ? <small className="block">{copy.perShare}</small> : null}
            {finite(value) && calculation ? <small className="block font-normal leading-snug">{calculation}</small> : null}
            {supplemented ? <small className="block font-normal leading-snug text-primary">{copy.supplemented}</small> : null}
          </th>
          <td className="px-1 py-2 text-right font-semibold text-foreground [overflow-wrap:anywhere]">
            {finite(value) ? amount(value, item, quarter.currency, copy) : <MissingValue label={copy.actualMissing} />}
          </td>
          {(['qoq', 'yoy'] as const).map((period) => {
            const point = comparisonFor(quarter, item, period);
            return <td key={period} className="px-1 py-2 text-right font-medium text-secondary-text [overflow-wrap:anywhere]">
              {point ? <>
                {changeText(point, item, quarter.currency, copy)}
                <ComparisonSourceNote change={point} metric={item} currency={quarter.currency} copy={copy} />
              </> : <MissingValue label={copy.missing} />}
            </td>;
          })}
        </tr>;
      })}</tbody>
    </table>
    <p className="mt-2 text-xs leading-relaxed text-secondary-text">{copy.comparisonNote}</p>
  </section>;
}

function QuarterCoverage({ quarter, quarters, limited, copy }: {
  quarter: EarningsQuarter; quarters: EarningsQuarter[]; limited: boolean; copy: Copy;
}) {
  const missing = missingMetrics(quarter);
  const other = quarters.filter((item) => item.periodEnd !== quarter.periodEnd)
    .map((item) => ({ item, missing: missingMetrics(item) })).filter((entry) => entry.missing.length > 0);
  return limited || missing.length > 0 || other.length > 0 ? <section className="space-y-1.5 text-xs leading-relaxed text-secondary-text">
    {limited ? <p>{copy.coverageLimited(quarters.length)}</p> : null}
    {missing.length ? <p><strong className="font-medium text-foreground">{copy.missingThisQuarter}</strong>
      {' · '}{missing.map((metric) => copy.metrics[metric]).join(' / ')}</p> : null}
    {other.length ? <details>
      <summary className="flex min-h-11 cursor-pointer items-center gap-2 font-medium text-primary focus-visible:outline-2 focus-visible:outline-primary">
        {copy.missingOtherQuarters} ({other.length})<ChevronDown size={14} aria-hidden="true" />
      </summary>
      <ul className="space-y-1 pl-2">{other.map(({ item, missing: metrics }) => <li key={item.periodEnd}>
        <span className="font-medium text-foreground">{copy.fiscal(item.fiscalYear, item.fiscalQuarter)}</span>
        {' · '}{metrics.map((metric) => copy.metrics[metric]).join(' / ')}
      </li>)}</ul>
    </details> : null}
  </section> : null;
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
          amount(change.current, item, quarter.currency, copy), changeText(change, item, quarter.currency, copy))}
        <ComparisonSourceNote change={change} metric={item} currency={quarter.currency} copy={copy} />
      </li>
    ))}</ul>
  </section>;
}

function RecentAnnouncements({ data, historical, copy }: { data: StockEarningsHistory; historical: boolean; copy: Copy }) {
  const links = (data.recentAnnouncements ?? []).flatMap((filing) => {
    const url = disclosureUrl(filing);
    return url && knownBy(filing, data.asOf, historical) ? [{ filing, url }] : [];
  });
  if (!links.length) return null;
  return <section aria-label={copy.announcements} className="rounded-xl border border-subtle px-3 py-2 text-xs text-secondary-text">
    <h3 className="font-semibold text-foreground">{copy.announcements}</h3>
    <ul className="flex flex-wrap gap-x-4">{links.map(({ filing, url }) => (
      <li key={url}><SourceLink url={url}>{filing.sourceKind === 'issuer_release' ? copy.issuerLink : filing.form}
        {' · '}<FilingDate filing={filing} copy={copy} /></SourceLink></li>
    ))}</ul>
  </section>;
}

function NewerPeriodicFiling({ data, historical, copy }: { data: StockEarningsHistory; historical: boolean; copy: Copy }) {
  const filing = data.newerPeriodicFiling;
  if (!filing || isPreliminaryEarningsFiling(filing) || !validDate(filing.periodEnd) || !knownBy(filing, data.asOf, historical)) return null;
  const url = disclosureUrl(filing);
  if (!url) return null;
  return <section aria-label={copy.newerFiling} className="rounded-xl border border-subtle px-3 py-2 text-xs text-secondary-text">
    <h3 className="font-semibold text-foreground">{copy.newerFiling} · <DateValue day={filing.periodEnd} /></h3>
    <p>{copy.newerFilingNote}</p>
    <SourceLink url={url}>{filing.form} · <FilingDate filing={filing} copy={copy} /></SourceLink>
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
  const [analystEvidence, setAnalystEvidence] = useState<EarningsQuarter[]>([]);
  const callId = useId();
  const load = useCallback(async (signal: AbortSignal) => {
    const data = await stockEarningsApi.getHistory(stockCode, reportId ?? null, signal);
    if (!scopeMatches(data, { stockCode, reportId, reportCutoff }) || !Array.isArray(data.quarters)) {
      throw new Error('Mismatched earnings history response');
    }
    return data;
  }, [stockCode, reportId, reportCutoff]);
  const { response, retry } = useEarningsResource(load, recheckHistory);
  if (!response) return <Notice copy={copy}>{copy.loading}</Notice>;
  if (!response.data) return <Notice copy={copy} retry={retry} error>{copy.error}</Notice>;
  const data = response.data;
  const isNebius = getUsQuoteKey(data.symbol) === 'NBIS';
  const historical = reportId !== undefined;
  const stale = data.reason === 'stale_source' || data.sourceQuality === 'stale';
  const secOnly = !data.source || data.source === 'sec_edgar';
  const announcements = <RecentAnnouncements data={data} historical={historical} copy={copy} />;
  const newerFiling = <NewerPeriodicFiling data={data} historical={historical} copy={copy} />;
  const quarters = visibleQuarters(data, historical);
  const evidenceByEnd = new Map(analystEvidence.map((item) => [item.periodEnd, item]));
  const chartQuarters = !historical && evidenceByEnd.size ? quarters.map((item) => {
    const evidence = evidenceByEnd.get(item.periodEnd);
    if (!evidence || evidence.periodStart !== item.periodStart || evidence.fiscalYear !== item.fiscalYear
      || evidence.fiscalQuarter !== item.fiscalQuarter) return item;
    return { ...item, analystEstimates: { ...evidence.analystEstimates, ...item.analystEstimates },
      expectations: { ...evidence.expectations, ...item.expectations } };
  }) : quarters;
  const quarter = quarters.find((entry) => entry.periodEnd === selected) ?? quarters[0];
  if (!quarter) {
    const issuerUrl = data.reason === 'no_standalone_issuer_quarters' ? safeSource(data.issuerUrl) : null;
    let message: string = historical ? copy.noHistoricalQuarters : copy.noQuarters;
    if (data.reason === 'fund_not_applicable') message = copy.fund;
    else if (data.reason === 'no_standalone_issuer_quarters') message = copy.noStandalone;
    else if (UNKNOWN_ISSUER_REASONS.has(data.reason ?? '')) message = copy.unsupported;
    else if (pendingHistory(data)) message = copy.pending;
    else if (data.reason === 'source_unavailable') message = secOnly ? copy.sourceUnavailable : copy.disclosureUnavailable;
    else if (historical && !Number.isFinite(hourTimestamp(data.asOf))) message = copy.historicalUnavailable;
    return <div className="space-y-3">{announcements}{newerFiling}
      <Notice copy={copy} retry={pendingHistory(data) || data.reason === 'source_unavailable' ? retry : undefined}>{message}</Notice>
      {issuerUrl ? <SourceLink url={issuerUrl}>{copy.issuerDisclosures}</SourceLink> : null}
    </div>;
  }
  const preliminary = isPreliminaryEarningsFiling(quarter.filing);
  const secExhibit = isSecEarningsExhibit(quarter.filing);
  const quarterLabel = (item: EarningsQuarter) => Number.isInteger(item.fiscalYear) && item.fiscalQuarter >= 1 && item.fiscalQuarter <= 4
    ? `${copy.fiscal(item.fiscalYear, item.fiscalQuarter)} · ${item.periodEnd}${isPreliminaryEarningsFiling(item.filing) ? ` · ${copy.preliminary}` : ''}`
    : item.periodEnd;
  const filingUrl = disclosureUrl(quarter.filing);
  const metricSources = new Map<string, { url: string; filing: EarningsFiling; metrics: Set<EarningsMetric> }>();
  for (const metric of EARNINGS_METRICS) {
    if (!finite(quarter.metrics[metric])) continue;
    for (const filing of quarter.metricFilings?.[metric] ?? []) {
      const url = disclosureUrl(filing);
      if (!url || !knownBy(filing, data.asOf, historical)) continue;
      const key = filing.accession || url;
      const existing = metricSources.get(key);
      if (existing) existing.metrics.add(metric);
      else metricSources.set(key, { url, filing, metrics: new Set([metric]) });
    }
  }
  const filings = [...metricSources.values()];
  const showMetricSources = filings.some(({ url }) => url !== filingUrl);
  const limited = (data.coverageReason ?? data.reason) === 'limited_quarter_coverage';
  const showCall = callQuarter === quarter.periodEnd;
  const changeQuarter = (periodEnd: string) => {
    if (periodEnd === quarter.periodEnd) return;
    setSelected(periodEnd);
    setCallQuarter(null);
  };
  return <div className="min-w-0 space-y-4">
    <div className="flex flex-wrap items-end justify-between gap-2">
      <label className="grid min-w-0 max-w-full gap-1 text-xs font-medium text-secondary-text">{copy.quarter}
        <select value={quarter.periodEnd} onChange={(event) => changeQuarter(event.currentTarget.value)}
          className="min-h-11 min-w-0 max-w-full truncate rounded-lg border border-subtle bg-base px-2 text-sm text-foreground">
          {quarters.map((item) => <option key={item.periodEnd} value={item.periodEnd}>{quarterLabel(item)}</option>)}
        </select>
      </label>
      {Number.isFinite(hourTimestamp(data.asOf)) ? <span className="text-xs text-secondary-text">
        {historical ? copy.reportCutoff : copy.observed} <ClockValue at={data.asOf} copy={copy} />
      </span> : null}
    </div>
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-secondary-text">
      <span data-testid="stock-earnings-disclosure-kind" className="rounded-md bg-secondary px-2 py-1 font-semibold text-foreground">
        {preliminary ? copy.preliminary : copy.formal}
      </span>
      <span>{copy.period} <DateValue day={quarter.periodStart} />–<DateValue day={quarter.periodEnd} /></span>
      <span>{secExhibit || quarter.filing.form === '424B4' ? copy.accepted : preliminary ? copy.issuerPublished : validDate(quarter.filing.filed) ? copy.filed : copy.accepted}{' '}
        <FilingDate filing={quarter.filing} copy={copy} exhibitTime={secExhibit} /></span>
      {quarter.currency ? <span>{copy.currency} {quarter.currency}</span> : null}
      {quarter.accountingBasis ? <span>{copy.accounting[quarter.accountingBasis]}</span> : null}
      {filingUrl ? <SourceLink url={filingUrl}>{secExhibit ? copy.secExhibitLink : preliminary ? copy.issuerLink : copy.filingLink}
        {preliminary ? (quarter.filing.sourceLabel ? ` · ${quarter.filing.sourceLabel}` : '') : (quarter.filing.form ? ` · ${quarter.filing.form}` : '')}
      </SourceLink> : null}
    </div>
    <QuarterlyEarningsTrend quarters={chartQuarters} selectedPeriodEnd={quarter.periodEnd} onSelectQuarter={changeQuarter} language={language}
      estimatesPending={!historical && data.expectationsPending === true}
      forwardEstimates={historical ? undefined : <LiveForwardEarnings stockCode={stockCode} reportedPeriodEnd={quarters[0].periodEnd}
        language={language} onHistory={setAnalystEvidence} />}
      renderCompanyReadout={(inspected, metric, id, previous) => <CompanyChartReadout id={id} quarter={inspected} previous={previous}
        metric={metric} language={language} isNebius={isNebius} />} />
    {announcements}
    {newerFiling}
    {preliminary ? <p className="text-xs leading-relaxed text-secondary-text">{copy.preliminaryNote}</p> : null}
    {stale ? <Notice copy={copy} retry={retry}>
      {secOnly ? (historical ? copy.staleHistorical : copy.stale) : (historical ? copy.staleMixedHistorical : copy.staleMixed)}
      {Number.isFinite(hourTimestamp(data.sourceFetchedAt)) ? <span className="block text-xs">{copy.sourceChecked} <ClockValue at={data.sourceFetchedAt} copy={copy} /></span> : null}
    </Notice> : pendingHistory(data) ? <Notice copy={copy} retry={retry}>{copy.pending}</Notice> : null}
    <QuarterCoverage quarter={quarter} quarters={quarters} limited={limited} copy={copy} />
    <FinancialHighlights quarter={quarter} copy={copy} />
    <MetricTable quarter={quarter} copy={copy} isNebius={isNebius} />
    {showMetricSources ? <details className="text-sm text-secondary-text">
      <summary className="flex min-h-11 cursor-pointer items-center gap-2 font-medium text-primary focus-visible:outline-2 focus-visible:outline-primary">
        {copy.metricSources}<ChevronDown className="size-3.5" aria-hidden="true" />
      </summary>
      <ul>{filings.map(({ url, filing, metrics }) => <li key={url} className="flex flex-wrap items-center gap-x-3">
        <SourceLink url={url}>{isSecEarningsExhibit(filing) ? copy.secExhibitLink : filing.sourceKind === 'issuer_release' ? copy.issuerLink : filing.form}
          {' · '}<FilingDate filing={filing} copy={copy} exhibitTime /></SourceLink>
        {isPreliminaryEarningsFiling(filing) && filing.sourceLabel ? <span>{filing.sourceLabel}</span> : null}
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

const EARNINGS_SCOPE_TEXT = {
  zh: {
    label: '财报数据范围', report: '截至报告时间', latest: '查看最新数据',
    latestHint: '显示该股票当前可用的资料，可能包含报告之后发布的信息。',
  },
  en: {
    label: 'Earnings data scope', report: 'As of the report', latest: 'View latest data',
    latestHint: 'Shows currently available data for this stock, including information that may have been published after the report.',
  },
  ko: {
    label: '실적 데이터 범위', report: '리포트 시점 기준', latest: '최신 데이터 보기',
    latestHint: '이 종목의 최신 공개 자료를 표시합니다. 리포트 이후 발표된 정보가 포함될 수 있습니다.',
  },
} as const;

function EarningsDrawerContent({ scope, copy, language }: { scope: Scope; copy: Copy; language: ReportLanguage }) {
  const [showLatest, setShowLatest] = useState(false);
  const fromReport = scope.reportId !== undefined;
  const latest = fromReport && showLatest;
  const languageText = EARNINGS_SCOPE_TEXT[language];
  const hintId = useId();

  return <div data-testid="stock-earnings-history" className="min-w-0 space-y-4">
    {fromReport ? <div className="space-y-1.5">
      <div role="group" aria-label={languageText.label} aria-describedby={latest ? hintId : undefined}
        className="flex flex-wrap gap-1">
        <Button type="button" variant={latest ? 'ghost' : 'secondary'} size="sm" className="min-h-11"
          aria-pressed={!latest} onClick={() => setShowLatest(false)}>{languageText.report}</Button>
        <Button type="button" variant={latest ? 'secondary' : 'ghost'} size="sm" className="min-h-11"
          aria-pressed={latest} onClick={() => setShowLatest(true)}>{languageText.latest}</Button>
      </div>
      {latest ? <p id={hintId} className="text-xs leading-relaxed text-secondary-text">{languageText.latestHint}</p> : null}
    </div> : null}
    <EarningsContent key={latest ? 'latest' : 'report'} scope={latest ? { stockCode: scope.stockCode } : scope}
      copy={copy} language={language} />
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
  return createPortal(<Drawer isOpen onClose={onClose} title={`${copy.title} · ${instrument}`} width="max-w-6xl" zIndex={100}>
    <EarningsDrawerContent key={`${symbol}:${scope.reportId ?? ''}:${scope.reportCutoff ?? ''}`} scope={scope}
      copy={copy} language={contentLanguage} />
  </Drawer>, document.body);
}

export function StockEarningsHistoryReportButton({ scope, stockName, language }: LanguageProps & { scope: Scope; stockName: string }) {
  const { language: uiLanguage } = useUiLanguage();
  const [open, setOpen] = useState(false);
  const copy = STOCK_EARNINGS_TEXT[language ?? uiLanguage];
  return <>
    <Button type="button" variant="ghost" size="sm" aria-haspopup="dialog" aria-expanded={open} className="min-h-11 gap-1.5 px-2"
      onClick={(event) => { event.currentTarget.focus({ preventScroll: true }); setOpen(true); }}>
      <FileChartColumn className="size-4" aria-hidden="true" />{copy.title}
    </Button>
    {open ? <StockEarningsHistoryDrawer scope={scope} stockName={stockName} language={language} onClose={() => setOpen(false)} /> : null}
  </>;
}
