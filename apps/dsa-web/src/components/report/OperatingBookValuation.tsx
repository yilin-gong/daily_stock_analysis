import { useEffect, useId, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import { operatingBookValuationApi, type BookPercentile, type OperatingBookOverrides, type OperatingBookValuationData } from '../../api/operatingBookValuation';
import type { ReportLanguage } from '../../types/analysis';
import { hourTimestamp, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button } from '../common';
import { formatEarningsSurprisePercent } from '../earnings/quarterlyExpectationFormat';
import { safeSource } from '../earnings/stockEarningsSources';
import { getUsQuoteKey } from '../watchlist/watchlistRowState';
import { OPERATING_BOOK_TEXT } from './operatingBookText';
import { finite, valueFormat } from './stockValuationModel';
import { EvidenceTime, Readout, Value } from './ValuationReadouts';

const PERCENTILES = [25, 50, 75] as const;
const INITIAL_ASSUMPTIONS = { reserveMonths: 1, cashRealization: 1, percentile: 50, manualMultiple: null } as const;
const RETRYABLE_HISTORY = new Set(['provider_pending', 'price_provider_pending', 'price_provider_unavailable', 'history_provider_unavailable']);
const CONTROL = 'input-surface input-focus-glow h-11 min-w-0 w-full rounded-lg border bg-card px-2.5 text-sm text-foreground';
const DETAILS = 'min-h-11 cursor-pointer rounded-md py-3 text-sm font-semibold text-foreground focus-visible:outline-2 focus-visible:outline-primary';
const LINK = 'inline-flex min-h-9 items-center gap-1 rounded text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary';
type Copy = (typeof OPERATING_BOOK_TEXT)[ReportLanguage];
type Assumptions = OperatingBookValuationData['assumptions'];
type Target = `${BookPercentile}` | 'manual';
type Draft = { reserveMonths: string; cashRealization: string; target: Target; manualMultiple: string };

function toDraft(assumptions: Assumptions): Draft {
  return {
    reserveMonths: String(assumptions.reserveMonths),
    cashRealization: String(Number((assumptions.cashRealization * 100).toPrecision(12))),
    target: assumptions.manualMultiple != null ? 'manual' : `${assumptions.percentile}`,
    manualMultiple: assumptions.manualMultiple == null ? '' : String(assumptions.manualMultiple),
  };
}

function editableNumber(raw: string, min: number, max: number, excludeMin = false) {
  const number = raw.trim() ? Number(raw) : NaN;
  return finite(number) && (excludeMin ? number > min : number >= min) && number <= max ? number : null;
}

function defaultsApplied(assumptions: Assumptions) {
  return (Object.keys(INITIAL_ASSUMPTIONS) as Array<keyof Assumptions>).every((key) => assumptions[key] === INITIAL_ASSUMPTIONS[key]);
}

function AssumptionForm({ applied, draft, onEdit, onSubmit, onReset, busy, copy }: {
  applied: Assumptions; draft: Draft; onEdit: (draft: Draft) => void; onSubmit: (overrides: OperatingBookOverrides) => void;
  onReset: () => void; busy: boolean; copy: Copy;
}) {
  const heading = useId();
  const reserveMonths = editableNumber(draft.reserveMonths, 0, 12);
  const cashPercentage = editableNumber(draft.cashRealization, 0, 100);
  const manual = draft.target === 'manual';
  const manualMultiple = manual ? editableNumber(draft.manualMultiple, 0, 100, true) : null;
  const invalid = reserveMonths === null || cashPercentage === null || (manual && manualMultiple === null);
  const percentile = manual ? applied.percentile : Number(draft.target) as BookPercentile;
  const edited = reserveMonths !== applied.reserveMonths || cashPercentage !== Number((applied.cashRealization * 100).toPrecision(12))
    || percentile !== applied.percentile || manualMultiple !== applied.manualMultiple || manual !== (applied.manualMultiple != null);

  return <section aria-labelledby={heading} className="rounded-xl border border-subtle p-3">
    <h3 id={heading} className="text-sm font-semibold text-foreground">{copy.inputs}</h3>
    <form className="mt-2 space-y-3" noValidate onSubmit={(event) => {
      event.preventDefault();
      if (busy || invalid || !edited) return;
      onSubmit({ reserveMonths, cashRealization: cashPercentage / 100, percentile, manualMultiple });
    }}>
      <fieldset disabled={busy} aria-labelledby={heading} className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <div className="min-w-0 space-y-1">
          <label htmlFor={`${heading}-reserve`} className="block text-xs font-medium text-secondary-text">{copy.reserve}</label>
          <input id={`${heading}-reserve`} type="number" inputMode="decimal" min={0} max={12} step="any" value={draft.reserveMonths}
            aria-invalid={reserveMonths === null} aria-describedby={`${heading}-reserve-hint`} className={CONTROL}
            onChange={(event) => onEdit({ ...draft, reserveMonths: event.target.value })} />
          <p id={`${heading}-reserve-hint`} className="text-xs leading-5 text-secondary-text">0–12. {copy.reserveHint}</p>
        </div>
        <div className="min-w-0 space-y-1">
          <label htmlFor={`${heading}-cash`} className="block text-xs font-medium text-secondary-text">{copy.realization}</label>
          <input id={`${heading}-cash`} type="number" inputMode="decimal" min={0} max={100} step="any" value={draft.cashRealization}
            aria-invalid={cashPercentage === null} aria-describedby={`${heading}-cash-hint`} className={CONTROL}
            onChange={(event) => onEdit({ ...draft, cashRealization: event.target.value })} />
          <p id={`${heading}-cash-hint`} className="text-xs leading-5 text-secondary-text">0–100%. {copy.realizationHint}</p>
        </div>
        <label className="min-w-0 space-y-1 text-xs font-medium text-secondary-text">
          <span className="block">{copy.target}</span>
          <select value={draft.target} className={CONTROL} onChange={(event) => onEdit({ ...draft, target: event.target.value as Target })}>
            {PERCENTILES.map((value) => <option key={value} value={value}>{copy.historyMultiple(value)}</option>)}
            <option value="manual">{copy.manualMultiple}</option>
          </select>
        </label>
        {manual ? <div className="min-w-0 space-y-1">
          <label htmlFor={`${heading}-multiple`} className="block text-xs font-medium text-secondary-text">{copy.manualMultiple} (×)</label>
          <input id={`${heading}-multiple`} type="number" inputMode="decimal" min={0} max={100} step="any" value={draft.manualMultiple}
            aria-invalid={manualMultiple === null} aria-describedby={`${heading}-manual-hint`} className={CONTROL}
            onChange={(event) => onEdit({ ...draft, manualMultiple: event.target.value })} />
          <p id={`${heading}-manual-hint`} className="text-xs leading-5 text-secondary-text">{copy.manualHint}</p>
        </div> : null}
      </fieldset>
      {invalid && edited ? <p role="alert" className="text-sm text-danger">{copy.invalid}</p> : null}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="sm" className="min-h-11" disabled={busy || invalid || !edited}>{copy.apply}</Button>
        <Button type="button" variant="secondary" size="sm" className="min-h-11" disabled={busy || (!edited && defaultsApplied(applied))} onClick={onReset}>{copy.reset}</Button>
      </div>
    </form>
  </section>;
}

function MultipleEvidenceLink({ url, text }: { url: string | null; text: string }) {
  return url ? <a href={url} target="_blank" rel="noopener noreferrer" className={LINK}>{text}<ExternalLink className="size-3" aria-hidden="true" /></a> : null;
}

function formatMultiple(value: number | null | undefined, copy: Copy) {
  return finite(value) && value > 0 ? `${new Intl.NumberFormat(copy.locale, { maximumFractionDigits: 2 }).format(value)}×` : null;
}

function HistoricalSamples({ data, copy }: { data: OperatingBookValuationData; copy: Copy }) {
  const { count, minimum, samples, percentiles } = data.history;
  const dates = samples.map((sample) => sample.fiscalEnd).filter((date) => Number.isFinite(sessionTimestamp(date))).sort();
  const first = dates[0];
  const last = dates.at(-1);
  const { low, high } = data.valuation;
  const money = valueFormat(copy, data.currency);
  const lower = money(low);
  const upper = money(high);
  const enough = Number.isSafeInteger(count) && Number.isSafeInteger(minimum) && minimum > 0 && count >= minimum;
  const rangeAvailable = enough && finite(low) && finite(high) && low <= high && lower && upper;
  const p25 = formatMultiple(percentiles.p25, copy);
  const p50 = formatMultiple(percentiles.p50, copy);
  const p75 = formatMultiple(percentiles.p75, copy);
  const multiplesAvailable = enough && p25 && p50 && p75;
  const heading = useId();
  const historicalReason = data.history.reason ? (copy.reasons as Record<string, string>)[data.history.reason] : null;

  return <section aria-labelledby={heading} className="space-y-2 rounded-xl border border-subtle p-3" data-testid="stock-operating-book-range">
    <h3 id={heading} className="text-sm font-semibold text-foreground">{copy.range}</h3>
    <p className="text-xs leading-5 text-secondary-text" data-testid="stock-operating-book-sample-count">
      {copy.sampleCount(count, minimum)}{first && last ? <> <EvidenceTime value={first} copy={copy} />{first !== last ? <> – <EvidenceTime value={last} copy={copy} /></> : null}</> : null}
    </p>
    {multiplesAvailable ? <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
      <Readout label={rangeAvailable ? copy.lower : copy.historyMultiple(25)} value={rangeAvailable ? lower : p25} note={rangeAvailable ? p25 : undefined} testId="stock-operating-book-low" copy={copy} />
      <Readout label={copy.middle} value={p50} testId="stock-operating-book-median" copy={copy} />
      <Readout label={rangeAvailable ? copy.upper : copy.historyMultiple(75)} value={rangeAvailable ? upper : p75} note={rangeAvailable ? p75 : undefined} testId="stock-operating-book-high" fullMobile copy={copy} />
    </dl> : null}
    {rangeAvailable ? <p className="text-xs leading-5 text-secondary-text">{copy.rangeMethod}</p> : null}
    {!rangeAvailable ? <p className="text-sm text-secondary-text">
      {historicalReason ?? copy.noRange}{!enough && data.valuation.multipleSource !== 'manual' ? ` ${copy.manualKeepsRange}` : null}
    </p> : null}
    {samples.length ? <details>
      <summary className={DETAILS}>{copy.sampleEvidence}</summary>
      <ul className="divide-y divide-subtle rounded-lg border border-subtle px-3">
        {samples.map((sample) => <li key={`${sample.fiscalEnd}:${sample.quoteDate ?? ''}`} className="flex flex-wrap items-start justify-between gap-x-3 py-2 text-xs text-secondary-text">
          <div className="min-w-0 space-y-1">
            <div className="font-medium text-foreground">{copy.period} <EvidenceTime value={sample.fiscalEnd} copy={copy} /></div>
            {sample.filedAt ? <div>{copy.filed} <EvidenceTime value={sample.filedAt} copy={copy} /></div> : null}
            {sample.quoteDate ? <div>{copy.quoteSession} <EvidenceTime value={sample.quoteDate} copy={copy} /></div> : null}
          </div>
          <div className="min-w-0">
            <div className="font-medium tabular-nums text-foreground">{copy.adjusted} <Value value={formatMultiple(sample.adjustedPb, copy)} copy={copy} /></div>
            <div className="flex flex-wrap gap-x-3">
              <MultipleEvidenceLink url={safeSource(sample.secUrl, true)} text={copy.sec} />
              <MultipleEvidenceLink url={safeSource(sample.priceUrl)} text={copy.priceSource} />
            </div>
          </div>
        </li>)}
      </ul>
    </details> : null}
  </section>;
}

function CashBridge({ data, copy }: { data: OperatingBookValuationData; copy: Copy }) {
  const { valuation, metrics } = data;
  const amount = valueFormat(copy, data.currency, true);
  const heading = useId();
  const entries = [
    ['operating-book', copy.operatingBook, valuation.operatingBook], ['operating-reserve', copy.operatingReserve, valuation.operatingCashReserve],
    ['excess-cash', copy.excessCash, valuation.excessCash], ['recognized-cash', copy.recognizedCash, valuation.recognizedCash],
    ['balance-book', copy.balanceBook, metrics.bookValue?.value, metrics.bookValue?.periodEnd], ['balance-cash', copy.cash, metrics.cash?.value, metrics.cash?.periodEnd],
    ['operating-value', copy.operatingValue, valuation.operatingValue], ['equity-value', copy.equityValue, valuation.equityValue],
  ] as const;
  const evidence = [metrics.bookValue, metrics.cash, metrics.revenue, metrics.sharesOutstanding, metrics.price];
  const sources = new Map<string, string>();
  for (const metric of evidence) {
    if (!metric || !finite(metric.value)) continue;
    for (const candidate of [metric.url, ...(metric.sourceUrls ?? [])]) {
      const url = safeSource(candidate);
      if (url && !sources.has(url)) sources.set(url, metric.source || copy.source);
    }
  }
  return <section aria-labelledby={heading} className="space-y-2 rounded-xl border border-subtle p-3">
    <h3 id={heading} className="text-sm font-semibold text-foreground">{copy.operating}</h3>
    <dl className="grid grid-cols-2 gap-2 lg:grid-cols-4">
      {entries.map(([key, label, value, period]) => <div key={key} data-testid={`stock-operating-book-${key}`} className="min-w-0 rounded-lg border border-subtle px-2.5 py-2">
        <dt className="text-xs text-secondary-text">{label}</dt>
        <dd className="overflow-x-auto whitespace-nowrap text-sm font-semibold tabular-nums text-foreground"><Value value={amount(value)} copy={copy} /></dd>
        {period ? <dd className="text-xs text-secondary-text"><EvidenceTime value={period} copy={copy} /></dd> : null}
      </div>)}
    </dl>
    <p className="text-xs leading-5 text-secondary-text">{copy.method} {copy.cashNote}</p>
    {sources.size ? <details>
      <summary className={DETAILS}>{copy.evidence}</summary>
      <ul className="flex flex-wrap gap-x-3 text-sm">
        {[...sources].map(([url, source]) => <li key={url}><MultipleEvidenceLink url={url} text={source} /></li>)}
      </ul>
    </details> : null}
  </section>;
}

export function OperatingBookValuation({ symbol, language }: { symbol: string; language: ReportLanguage }) {
  const copy = OPERATING_BOOK_TEXT[language];
  const [request, setRequest] = useState<OperatingBookOverrides>({});
  const [settled, setSettled] = useState<OperatingBookOverrides | null>(null);
  const [data, setData] = useState<OperatingBookValuationData | null>(null);
  const [failed, setFailed] = useState(false);
  const [draft, setDraft] = useState(() => toDraft(INITIAL_ASSUMPTIONS));
  const busy = request !== settled;

  useEffect(() => {
    const controller = new AbortController();
    void operatingBookValuationApi.get(symbol, request, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      if (typeof result?.symbol !== 'string' || getUsQuoteKey(result.symbol) !== getUsQuoteKey(symbol)
        || !result.assumptions || !result.metrics || !result.valuation || !result.history?.percentiles || !Array.isArray(result.history.samples)) {
        throw new Error('Mismatched operating book valuation response');
      }
      setData(result);
      setDraft(toDraft(result.assumptions));
      setFailed(false);
      setSettled(request);
    }).catch(() => {
      if (!controller.signal.aborted) {
        setFailed(true);
        setSettled(request);
      }
    });
    return () => controller.abort();
  }, [request, symbol]);

  const retry = () => setRequest({ ...request });
  const retryButton = <Button type="button" variant="secondary" size="sm" className="min-h-11" onClick={retry}>{copy.retry}</Button>;
  if (!data) return <div data-testid="stock-operating-book-valuation">
    {busy ? <p role="status" className="text-sm text-secondary-text">{copy.fetching}</p> : <div role="alert" className="space-y-2 text-sm text-secondary-text"><p>{copy.failed}</p>{retryButton}</div>}
  </div>;

  const { valuation, status, assumptions } = data;
  const amount = valueFormat(copy, data.currency);
  const observedPrice = data.metrics.price?.value;
  const quote = finite(observedPrice) && observedPrice > 0 ? amount(observedPrice) : null;
  const fair = amount(valuation.fairValue);
  const multiple = formatMultiple(valuation.selectedMultiple, copy);
  const upside = quote && fair && finite(valuation.upsidePct) ? formatEarningsSurprisePercent(valuation.upsidePct, copy.locale) : null;
  const reason = data.reason ? (copy.reasons as Record<string, string>)[data.reason] : null;
  const warnings = [...new Set(data.warnings)].flatMap((key) => {
    const label = (copy.reasons as Record<string, string>)[key];
    return label && label !== reason ? [label] : [];
  });
  const statusText = status === 'available' ? null : copy[status];
  const canRetry = status === 'pending' || RETRYABLE_HISTORY.has(data.history.reason ?? '');

  return <div data-testid="stock-operating-book-valuation" className="min-w-0 space-y-4">
    <div className="space-y-1 text-sm leading-5 text-secondary-text">
      <p>{copy.scope}</p>
      {Number.isFinite(hourTimestamp(data.asOf)) ? <p>{copy.asOf} <EvidenceTime value={data.asOf} copy={copy} /></p> : null}
      {statusText || reason ? <p role="status">{statusText} {reason}</p> : null}
      {warnings.length ? <ul className="list-disc space-y-1 pl-4 text-xs">{warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul> : null}
      {busy ? <p role="status">{copy.recalculating}</p> : failed ? <div role="alert" className="flex flex-wrap items-center gap-2"><p>{copy.previous}</p>{retryButton}</div> : canRetry ? retryButton : null}
    </div>
    {status === 'unsupported' ? null : <>
      <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Readout label={copy.quote} value={quote} note={quote && data.priceDate ? <EvidenceTime value={data.priceDate} copy={copy} /> : undefined}
          testId="stock-operating-book-quote" copy={copy} />
        <Readout label={copy.fair} value={fair} note={upside ? `${copy.difference} ${upside}` : undefined}
          testId="stock-operating-book-fair" emphasized copy={copy} />
        <Readout label={copy.multiple} value={multiple} note={multiple && valuation.multipleSource === 'manual' ? copy.manualMultiple
          : multiple && valuation.multipleSource === 'historical' ? copy.historyMultiple(assumptions.percentile) : undefined}
          testId="stock-operating-book-multiple" fullMobile copy={copy} />
      </dl>
      <HistoricalSamples data={data} copy={copy} />
      <AssumptionForm applied={assumptions} draft={draft} onEdit={setDraft} onSubmit={setRequest} busy={busy} copy={copy}
        onReset={() => {
          setDraft(toDraft(assumptions));
          if (!defaultsApplied(assumptions)) setRequest({});
        }} />
      <CashBridge data={data} copy={copy} />
    </>}
  </div>;
}
