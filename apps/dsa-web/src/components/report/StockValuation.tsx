import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { Calculator, ExternalLink } from 'lucide-react';
import {
  stockValuationApi, VALUATION_DRIVERS, VALUATION_MULTIPLES, VALUATION_TERMINALS, VALUATION_YEARS,
  type StockValuation as ValuationData, type ValuationMetric, type ValuationOverrides,
} from '../../api/stockValuation';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { ReportLanguage } from '../../types/analysis';
import { hourTimestamp, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button, Drawer } from '../common';
import { formatEarningsSurprisePercent } from '../earnings/quarterlyExpectationFormat';
import { safeSource } from '../earnings/stockEarningsSources';
import { getUsQuoteKey } from '../watchlist/watchlistRowState';
import { OperatingBookValuation } from './OperatingBookValuation';
import { OPERATING_BOOK_TEXT } from './operatingBookText';
import { EvidenceTime, Readout, Value } from './ValuationReadouts';
import {
  defaultValuationSelection, displayAssumption, finite, matchingValuationModel, parseOverrides, VALUATION_FIELDS, valueFormat,
  type ValuationDraft, type ValuationSelection,
} from './stockValuationModel';
import { STOCK_VALUATION_TEXT } from './stockValuationText';

type Copy = (typeof STOCK_VALUATION_TEXT)[ReportLanguage];
type Request = { overrides: ValuationOverrides };
const SELECT_CLASS = 'input-surface input-focus-glow min-h-11 w-full min-w-0 rounded-lg border bg-card px-2.5 text-sm text-foreground';

function Multiples({ data, copy }: { data: ValuationData; copy: Copy }) {
  const decimal = new Intl.NumberFormat(copy.locale, { maximumFractionDigits: 2 });
  const id = useId();
  return <section aria-labelledby={id}>
    <h3 id={id} className="mb-2 text-sm font-semibold text-foreground">{copy.multiples}</h3>
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
      {VALUATION_MULTIPLES.map((key) => {
        const value = data.multiples[key];
        return <div key={key} className="min-w-0 rounded-lg border border-subtle px-2.5 py-2">
          <dt className="text-xs text-secondary-text">{copy.multipleLabels[key]}</dt>
          <dd className="mt-0.5 text-sm font-semibold tabular-nums text-foreground"><Value value={finite(value) && value > 0 ? `${decimal.format(value)}×` : null} copy={copy} /></dd>
        </div>;
      })}
    </dl>
  </section>;
}

function ModelSelectors({ selected, onSelect, copy }: { selected: ValuationSelection; onSelect: (choice: ValuationSelection) => void; copy: Copy }) {
  return <div className="grid gap-2 sm:grid-cols-3">
    <label className="grid gap-1 text-xs font-medium text-secondary-text">{copy.driver}
      <select className={SELECT_CLASS} value={selected.driver} onChange={(event) => onSelect({ ...selected, driver: event.target.value as ValuationSelection['driver'] })}>
        {VALUATION_DRIVERS.map((key) => <option key={key} value={key}>{copy.drivers[key]}</option>)}
      </select>
    </label>
    <label className="grid gap-1 text-xs font-medium text-secondary-text">{copy.horizon}
      <select className={SELECT_CLASS} value={selected.years} onChange={(event) => onSelect({ ...selected, years: Number(event.target.value) as ValuationSelection['years'] })}>
        {VALUATION_YEARS.map((years) => <option key={years} value={years}>{copy.year(years)}</option>)}
      </select>
    </label>
    <label className="grid gap-1 text-xs font-medium text-secondary-text">{copy.terminal}
      <select className={SELECT_CLASS} value={selected.terminalMethod} onChange={(event) => onSelect({ ...selected, terminalMethod: event.target.value as ValuationSelection['terminalMethod'] })}>
        {VALUATION_TERMINALS.map((key) => <option key={key} value={key}>{copy.terminals[key]}</option>)}
      </select>
    </label>
  </div>;
}

function ValuationAssumptions({ data, draft, onDraft, applied, onApply, onReset, busy, copy }: {
  data: ValuationData; draft: ValuationDraft; onDraft: (next: ValuationDraft) => void;
  applied: ValuationOverrides; onApply: (overrides: ValuationOverrides) => void; onReset: () => void; busy: boolean; copy: Copy;
}) {
  const { invalid, overrides } = parseOverrides(draft, applied, data.defaultAssumptions);
  const id = useId();
  const changed = VALUATION_FIELDS.some(({ key }) => overrides[key] !== applied[key]);
  return <details className="rounded-xl border border-subtle px-3 py-1">
    <summary id={`${id}-title`} className="min-h-11 cursor-pointer rounded-md py-3 text-sm font-semibold text-foreground focus-visible:outline-2 focus-visible:outline-primary">{copy.assumptions}</summary>
    <form noValidate className="space-y-3 pb-3" onSubmit={(event) => {
      event.preventDefault();
      if (changed && !busy && !invalid.length) onApply(overrides);
    }}>
      <fieldset disabled={busy} aria-labelledby={`${id}-title`} className="grid gap-x-3 gap-y-3 sm:grid-cols-2 lg:grid-cols-3">
        {VALUATION_FIELDS.map((field) => {
          const { key, unit, min, max, greaterThanMin } = field;
          const inputId = `${id}-${key}`;
          const defaultValue = displayAssumption(field, data.defaultAssumptions[key]);
          const source = data.assumptionSources?.[key];
          const sourceLabel = source ? copy.sources[source] : null;
          return <div key={key} className="min-w-0 space-y-1">
            <label htmlFor={inputId} className="block text-xs font-medium text-secondary-text">{copy.fields[key]} ({unit})</label>
            <input type="number" inputMode="decimal" step="any" min={min} max={max} id={inputId} className={SELECT_CLASS}
              aria-invalid={invalid.includes(key)} aria-describedby={`${inputId}-info`}
              placeholder={key === 'exitNetDebt' ? copy.currentNetDebt : undefined}
              value={draft[key] ?? displayAssumption(field, data.assumptions[key])}
              onChange={(event) => onDraft({ ...draft, [key]: event.target.value })} />
            <p id={`${inputId}-info`} className="break-words text-xs leading-5 text-secondary-text">
              {copy.defaults} {defaultValue ? `${defaultValue}${unit === 'USD' ? ' USD' : unit}` : key === 'exitNetDebt' ? copy.currentNetDebt : '—'}
              {sourceLabel ? ` · ${sourceLabel}` : ''} · {greaterThanMin ? '>' : ''}{min}–{max}
            </p>
          </div>;
        })}
      </fieldset>
      {invalid.length ? <p role="alert" className="text-sm text-danger">{copy.invalid}</p> : null}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="sm" className="min-h-11" disabled={busy || !changed || Boolean(invalid.length)}>{copy.apply}</Button>
        <Button type="button" size="sm" variant="secondary" className="min-h-11" onClick={onReset}
          disabled={busy || (!Object.keys(applied).length && !Object.keys(draft).length)}>{copy.reset}</Button>
      </div>
    </form>
  </details>;
}

const SOURCE_LABELS: Record<string, string> = { sec_edgar: 'SEC EDGAR', yahoo_finance: 'Yahoo Finance', yfinance: 'Yahoo Finance', alpaca: 'Alpaca', alpaca_sip: 'Alpaca SIP' };
const QUOTE_METRICS = new Set(['price', 'marketCap', 'sharesOutstanding']);

function InputEvidence({ data, copy }: { data: ValuationData; copy: Copy }) {
  const currency = valueFormat(copy, data.currency, true);
  const price = valueFormat(copy, data.currency);
  const number = new Intl.NumberFormat(copy.locale, { notation: 'compact', maximumFractionDigits: 3 });
  const labels = copy.metricLabels as Record<string, string>;
  const keys = [...Object.keys(labels), ...Object.keys(data.metrics).filter((key) => !(key in labels))];
  const basisLabels = copy.bases as Record<string, string>;
  return <details className="rounded-xl border border-subtle px-3 py-1">
    <summary className="min-h-11 cursor-pointer rounded-md py-3 text-sm font-semibold text-foreground focus-visible:outline-2 focus-visible:outline-primary">{copy.inputs}</summary>
    <p className="mb-2 text-xs leading-5 text-secondary-text">{copy.modelNote}</p>
    <dl className="grid min-w-0 gap-2 pb-3 sm:grid-cols-2">
      {keys.map((key) => {
        const metric: ValuationMetric | undefined = data.metrics[key];
        const urls = [...new Set([metric?.url, ...(metric?.sourceUrls ?? [])].map((value) => safeSource(value)).filter((value) => value !== null))];
        const source = metric?.source ? SOURCE_LABELS[metric.source] ?? metric.source : null;
        const amount = metric?.value;
        let formatted = currency(amount);
        if (key === 'price' || key === 'dilutedEps') formatted = price(amount);
        if (key === 'sharesOutstanding' && finite(amount)) formatted = number.format(amount);
        if (key === 'revenueGrowthYoy' || key === 'ebitdaGrowthYoy') formatted = finite(amount)
          ? formatEarningsSurprisePercent(amount * 100, copy.locale) : null;
        return <div key={key} className="min-w-0 rounded-lg border border-subtle px-2.5 py-2">
          <dt className="text-xs font-medium text-secondary-text">{labels[key] ?? key}</dt>
          <dd className="text-sm font-semibold tabular-nums text-foreground"><Value value={formatted} copy={copy} /></dd>
          {metric && finite(metric.value) ? <dd className="mt-1 flex flex-wrap items-center gap-x-2 text-xs leading-5 text-secondary-text">
            {urls.length ? urls.map((url, index) => <a key={url} href={url} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-8 items-center gap-1 rounded text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary">
              {urls.length === 1 ? source ?? copy.source : `${copy.source} ${index + 1}`}<ExternalLink className="size-3" aria-hidden="true" />
            </a>) : source ? <span>{source}</span> : null}
            {urls.length > 1 && source ? <span>{source}</span> : null}
            {metric.basis ? <span>{basisLabels[metric.basis] ?? metric.basis}</span> : null}
            {metric.periodEnd ? <span>{QUOTE_METRICS.has(key) ? copy.quoteAsOf : copy.fiscalPeriod} <EvidenceTime value={metric.periodEnd} copy={copy} /></span> : null}
            {metric.knownBy ? <span>{copy.knownBy} <EvidenceTime value={metric.knownBy} copy={copy} /></span> : null}
          </dd> : null}
        </div>;
      })}
    </dl>
  </details>;
}

function ValuationContent({ symbol, copy }: { symbol: string; copy: Copy }) {
  const [request, setRequest] = useState<Request>({ overrides: {} });
  const [settled, setSettled] = useState<Request | null>(null);
  const [data, setData] = useState<ValuationData | null>(null);
  const [error, setError] = useState(false);
  const [selection, setSelection] = useState<ValuationSelection | null>(null);
  const [draft, setDraft] = useState<ValuationDraft>({});
  const heading = useId();
  const busy = request !== settled;

  useEffect(() => {
    const controller = new AbortController();
    void stockValuationApi.get(symbol, request.overrides, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      if (typeof result?.symbol !== 'string' || getUsQuoteKey(result.symbol) !== getUsQuoteKey(symbol)
        || !result.metrics || !result.multiples || !result.assumptions || !result.defaultAssumptions || !Array.isArray(result.models)) {
        throw new Error('Mismatched valuation response');
      }
      setError(false);
      setData(result);
      setSelection((previous) => previous ?? defaultValuationSelection(result));
      setDraft({});
      setSettled(request);
    }).catch(() => {
      if (!controller.signal.aborted) {
        setError(true);
        setSettled(request);
      }
    });
    return () => controller.abort();
  }, [request, symbol]);

  function retry() { setRequest({ ...request }); }

  if (!data || !selection) return <div data-testid="stock-valuation">
    {error && !busy ? <div role="alert" className="space-y-2 text-sm text-secondary-text"><p>{copy.failed}</p>
      <Button variant="secondary" size="sm" className="min-h-11" onClick={retry}>{copy.retry}</Button>
    </div> : <p role="status" className="text-sm text-secondary-text">{copy.loading}</p>}
  </div>;

  const model = matchingValuationModel(data, selection);
  const available = model?.status === 'available';
  const amount = valueFormat(copy, data.currency);
  const rawQuote = data.metrics.price?.value;
  const quote = finite(rawQuote) && rawQuote > 0 ? amount(rawQuote) : null;
  const fair = available ? amount(model.fairValue) : null;
  const upside = fair && quote && finite(model?.impliedUpsidePct) ? formatEarningsSurprisePercent(model.impliedUpsidePct, copy.locale) : null;
  const low = available ? amount(model.sensitivityLow) : null;
  const high = available ? amount(model.sensitivityHigh) : null;
  const reasonLabels = copy.reasons as Record<string, string>;
  const warningLabels = copy.warnings as Record<string, string>;
  const statusReason = data.reason ? reasonLabels[data.reason] : null;
  const modelReason = model?.reason ? reasonLabels[model.reason] : null;
  const warnings = [...new Set([...(data.warnings ?? []), ...(model?.warnings ?? [])])].flatMap((key) => warningLabels[key] ? [warningLabels[key]] : []);
  const statusMessage = data.status === 'partial' ? copy.partial : data.status === 'pending' ? copy.pending
    : data.status === 'unsupported' ? copy.unsupported : data.status === 'unavailable' ? copy.unavailable : null;
  const gordonInvalid = model?.reason === 'invalid_terminal_spread';

  return <div data-testid="stock-valuation" className="min-w-0 space-y-4">
    <div className="space-y-1 text-sm leading-5 text-secondary-text">
      <p>{copy.currentScope}</p>
      {Number.isFinite(hourTimestamp(data.asOf)) || Number.isFinite(sessionTimestamp(data.asOf)) ? <p>{copy.reportAsOf} <EvidenceTime value={data.asOf} copy={copy} /></p> : null}
      {statusMessage ? <p role="status">{statusMessage} {statusReason}</p> : null}
      {data.status === 'pending' && !busy && !error ? <Button variant="secondary" size="sm" className="min-h-11" onClick={retry}>{copy.retry}</Button> : null}
      {busy ? <p role="status">{copy.recalculating}</p> : error ? <div role="alert" className="flex flex-wrap items-center gap-2">
        <p>{copy.failedWithPrevious}</p><Button variant="secondary" size="sm" className="min-h-11" onClick={retry}>{copy.retry}</Button>
      </div> : null}
    </div>
    {data.status === 'unsupported' ? null : <>
      <dl aria-label={copy.scenarios} className="grid grid-cols-2 gap-2 sm:grid-cols-3">
        <Readout testId="stock-valuation-quote" label={copy.quote} value={quote} copy={copy}
          note={quote && data.priceDate ? <>{copy.metricLabels.price} <EvidenceTime value={data.priceDate} copy={copy} /></> : undefined} />
        <Readout testId="stock-valuation-fair" label={copy.fair} value={fair} copy={copy} emphasized
          note={upside ? <>{copy.difference} {upside}</> : undefined} />
        <Readout testId="stock-valuation-exit" label={copy.exitAt(selection.years)} value={available ? amount(model.exitPrice) : null} copy={copy} fullMobile />
      </dl>
      <p className="text-xs leading-5 text-secondary-text">{copy.methodNote}</p>
      <Multiples data={data} copy={copy} />
      {data.models.length ? <section aria-labelledby={heading} className="space-y-3 rounded-xl border border-subtle p-3">
        <h3 id={heading} className="text-sm font-semibold text-foreground">{copy.fairModel}</h3>
        <ModelSelectors selected={selection} onSelect={setSelection} copy={copy} />
        {!available ? <p role="status" className="text-sm text-secondary-text">{gordonInvalid ? copy.invalidGordon : modelReason ?? copy.noScenario}</p> : null}
        <div data-testid="stock-valuation-sensitivity" className="border-t border-subtle pt-3">
          <h4 className="mb-2 text-sm font-semibold text-foreground">{copy.sensitivity}</h4>
          {low && high && model && finite(model.sensitivityLow) && finite(model.sensitivityHigh) && model.sensitivityLow <= model.sensitivityHigh ? <>
            <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              <Readout testId="stock-valuation-low" label={copy.low} value={low} copy={copy} />
              <Readout testId="stock-valuation-base" label={copy.base} value={fair} copy={copy} emphasized />
              <Readout testId="stock-valuation-high" label={copy.high} value={high} copy={copy} fullMobile />
            </dl>
            <p className="mt-2 text-xs leading-5 text-secondary-text">{selection.terminalMethod === 'perpetual_growth' ? copy.sensitivityPerpetual : copy.sensitivityMultiple}</p>
          </> : <p className="text-sm text-secondary-text">{copy.noSensitivity}</p>}
        </div>
      </section> : null}
      {data.models.length ? <ValuationAssumptions data={data} draft={draft} onDraft={setDraft} applied={request.overrides} busy={busy} copy={copy}
        onApply={(overrides) => setRequest({ overrides })}
        onReset={() => { setDraft({}); if (Object.keys(request.overrides).length) setRequest({ overrides: {} }); }} /> : null}
      {warnings.length ? <details className="rounded-xl border border-subtle px-3 py-1">
        <summary className="min-h-11 cursor-pointer rounded-md py-3 text-sm font-semibold text-foreground focus-visible:outline-2 focus-visible:outline-primary">{copy.notes} ({warnings.length})</summary>
        <ul className="list-disc space-y-1 pb-3 pl-5 text-sm leading-5 text-secondary-text">{warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
      </details> : null}
      <InputEvidence data={data} copy={copy} />
    </>}
  </div>;
}

const VALUATION_TABS = ['dcf', 'book'] as const;
type ValuationTab = typeof VALUATION_TABS[number];

function ValuationModels({ stockCode, language }: { stockCode: string; language: ReportLanguage }) {
  const copy = OPERATING_BOOK_TEXT[language];
  const anchor = useId();
  const buttons = useRef<Array<HTMLButtonElement | null>>([]);
  const [selected, setSelected] = useState<ValuationTab>('dcf');
  const [bookOpened, setBookOpened] = useState(false);

  function focusTab(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? VALUATION_TABS.length - 1
      : event.key === 'ArrowRight' ? (index + 1) % VALUATION_TABS.length
        : event.key === 'ArrowLeft' ? (index + VALUATION_TABS.length - 1) % VALUATION_TABS.length : null;
    if (next === null) return;
    event.preventDefault();
    buttons.current[next]?.focus();
  }

  return <div className="min-w-0 space-y-4">
    <div role="tablist" aria-label={copy.models} className="flex flex-wrap gap-2 border-b border-subtle pb-3">
      {VALUATION_TABS.map((tab, index) => <button key={tab} ref={(node) => { buttons.current[index] = node; }}
        id={`${anchor}-${tab}-tab`} type="button" role="tab" aria-controls={`${anchor}-${tab}-panel`}
        aria-selected={selected === tab} tabIndex={selected === tab ? 0 : -1} onKeyDown={(event) => focusTab(event, index)}
        onClick={() => { setSelected(tab); if (tab === 'book') setBookOpened(true); }}
        className="min-h-11 rounded-lg border border-subtle px-3 text-left text-sm font-medium text-secondary-text hover:bg-hover focus-visible:outline-2 focus-visible:outline-primary aria-selected:border-primary/60 aria-selected:bg-primary/10 aria-selected:text-foreground">
        {copy[tab]}
      </button>)}
    </div>
    <div id={`${anchor}-dcf-panel`} role="tabpanel" aria-labelledby={`${anchor}-dcf-tab`} hidden={selected !== 'dcf'} tabIndex={0}>
      <ValuationContent symbol={stockCode} copy={STOCK_VALUATION_TEXT[language]} />
    </div>
    <div id={`${anchor}-book-panel`} role="tabpanel" aria-labelledby={`${anchor}-book-tab`} hidden={selected !== 'book'} tabIndex={0}>
      {bookOpened ? <OperatingBookValuation symbol={stockCode} language={language} /> : null}
    </div>
  </div>;
}

export function StockValuationButton({ stockCode, stockName, language }: { stockCode: string; stockName?: string; language?: ReportLanguage }) {
  const { language: uiLanguage } = useUiLanguage();
  const contentLanguage = language ?? uiLanguage;
  const copy = STOCK_VALUATION_TEXT[contentLanguage];
  const [open, setOpen] = useState(false);
  const instrument = stockName?.trim() && stockName.trim().toUpperCase() !== stockCode.toUpperCase() ? `${stockName.trim()} (${stockCode})` : stockCode;
  return <>
    <Button type="button" variant="ghost" size="sm" aria-haspopup="dialog" aria-expanded={open} className="min-h-11 gap-1.5 px-2"
      onClick={(event) => { event.currentTarget.focus(); setOpen(true); }}>
      <Calculator className="size-4" aria-hidden="true" />{copy.title}
    </Button>
    {open ? createPortal(<Drawer isOpen onClose={() => setOpen(false)} title={`${copy.title} · ${instrument}`} width="max-w-5xl" zIndex={100}>
      <ValuationModels key={stockCode} stockCode={stockCode} language={contentLanguage} />
    </Drawer>, document.body) : null}
  </>;
}
