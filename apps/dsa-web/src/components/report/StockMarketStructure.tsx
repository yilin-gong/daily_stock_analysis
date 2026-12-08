import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { Activity, ExternalLink } from 'lucide-react';
import { marketStructureApi, type DarkPoolSection, type MarketStructureSection, type MarketStructureSource,
  type MarketStructureStatus, type StockMarketStructure } from '../../api/marketStructure';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { ReportLanguage } from '../../types/analysis';
import { easternSessionDate, hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button, Drawer, Tooltip } from '../common';
import { safeSource } from '../earnings/stockEarningsSources';
import { getUsQuoteKey } from '../watchlist/watchlistRowState';
import { MARKET_STRUCTURE_TEXT } from './marketStructureText';

const SECTIONS = ['options', 'gamma', 'darkpool'] as const;
const FIELDS = { options: 'optionsFlow', gamma: 'dealerGamma', darkpool: 'darkPool' } as const;
type Copy = (typeof MARKET_STRUCTURE_TEXT)[ReportLanguage];
type StructureScope = { stockCode: string; reportId?: number; reportCutoff?: string | null };
type Metric = { label: string; value: number | null | undefined; unit?: 'usd' | 'price' | 'ratio' | 'count' };

function hasValue(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function priceFormat(copy: Copy, compact = false) {
  return new Intl.NumberFormat(copy.locale, {
    style: 'currency', currency: 'USD', notation: compact ? 'compact' : 'standard', maximumFractionDigits: compact ? 2 : 4,
  });
}

function MetricGrid({ metrics, copy }: { metrics: Metric[]; copy: Copy }) {
  const price = priceFormat(copy);
  const dollars = priceFormat(copy, true);
  const count = new Intl.NumberFormat(copy.locale, { maximumFractionDigits: 0 });
  const ratio = new Intl.NumberFormat(copy.locale, { maximumFractionDigits: 2 });
  const format = (value: number, unit: Metric['unit']) => unit === 'price' ? price.format(value)
    : unit === 'count' ? count.format(value) : unit === 'ratio' ? `${ratio.format(value)}×` : dollars.format(value);
  return <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
    {metrics.map(({ label, value, unit }) => <div key={label} className="min-w-0 rounded-lg border border-subtle px-2.5 py-2">
      <dt className="text-xs text-secondary-text">{label}</dt>
      <dd className="break-words text-sm font-semibold tabular-nums text-foreground">{hasValue(value) ? format(value, unit) : <>
        <span aria-hidden="true">—</span><span className="sr-only">{copy.noValue}</span>
      </>}</dd>
    </div>)}
  </dl>;
}

function SessionDate({ date, copy }: { date?: string | null; copy: Copy }) {
  const stamp = sessionTimestamp(date);
  if (!Number.isFinite(stamp)) return null;
  const format = new Intl.DateTimeFormat(copy.locale, { dateStyle: 'medium', timeZone: 'UTC' });
  return <time dateTime={date ?? undefined}>{format.format(stamp)}</time>;
}

function ObservationTime({ value, label, copy }: { value?: string | null; label: string; copy: Copy }) {
  const stamp = hourTimestamp(value);
  if (!Number.isFinite(stamp)) return null;
  const format = new Intl.DateTimeFormat(copy.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: NEW_YORK });
  return <span>{label}{' '}<time dateTime={value ?? undefined}>{format.format(stamp)} {copy.et}</time></span>;
}

function DarkPoolLevels({ data, copy }: { data: DarkPoolSection; copy: Copy }) {
  const price = priceFormat(copy);
  const dollars = priceFormat(copy, true);
  const integer = new Intl.NumberFormat(copy.locale, { maximumFractionDigits: 0 });
  const percent = new Intl.NumberFormat(copy.locale, { style: 'percent', maximumFractionDigits: 1 });
  const levels = Array.isArray(data.levels) ? data.levels.filter((level) => level && hasValue(level.price) && level.price > 0
    && hasValue(level.notionalUsd) && level.notionalUsd >= 0).slice(0, 6) : [];
  const from = sessionTimestamp(data.fromDate);
  const to = sessionTimestamp(data.toDate);
  const hasWindow = Number.isFinite(from) && Number.isFinite(to) && from <= to;
  const windows = data.windowSessions;
  return <div className="space-y-2">
    {((windows && Number.isSafeInteger(windows) && windows > 0) || hasWindow) ? <p className="text-xs text-secondary-text">
      {windows && Number.isSafeInteger(windows) && windows > 0 ? copy.window(windows) : null}
      {hasWindow ? <>{' '}<SessionDate date={data.fromDate} copy={copy} /> – <SessionDate date={data.toDate} copy={copy} /></> : null}
    </p> : null}
    {levels.length ? <ul className="divide-y divide-subtle rounded-lg border border-subtle px-3">
      {levels.map((level, index) => <li key={`${level.price}-${index}`} data-market-structure-level={level.price} className="flex flex-wrap items-center justify-between gap-2 py-2">
        <div className="min-w-0 text-sm font-semibold tabular-nums text-foreground">
          {price.format(level.price)}
          {hasValue(level.low) && hasValue(level.high) && level.low > 0 && level.low < level.high ? <span className="ml-2 text-xs font-normal text-secondary-text">
            {copy.priceBand} {price.format(level.low)}–{price.format(level.high)}
          </span> : null}
        </div>
        <div className="min-w-0 text-right text-sm font-semibold tabular-nums text-foreground">
          {dollars.format(level.notionalUsd)}
          <div className="text-xs font-normal text-secondary-text">
            {Number.isSafeInteger(level.prints) && hasValue(level.prints) && level.prints >= 0 ? <span>{copy.prints} {integer.format(level.prints)}</span> : null}
            {hasValue(level.share) && level.share >= 0 && level.share <= 1 ? <span className="ml-2">{copy.share} {percent.format(level.share)}</span> : null}
          </div>
        </div>
      </li>)}
    </ul> : <p className="text-xs text-secondary-text">{copy.status.empty}</p>}
  </div>;
}

function MarketStructureValues({ section, data, copy }: { section: MarketStructureSection; data: StockMarketStructure; copy: Copy }) {
  if (section === 'darkpool' && data.darkPool) return <DarkPoolLevels data={data.darkPool} copy={copy} />;
  if (section === 'options' && data.optionsFlow) {
    const block = data.optionsFlow;
    return <MetricGrid copy={copy} metrics={[
      { label: copy.callPremium, value: block.callPremiumUsd }, { label: copy.putPremium, value: block.putPremiumUsd },
      { label: copy.netPremium, value: block.netPremiumUsd }, { label: copy.netDelta, value: block.netDeltaUsd },
      { label: copy.putCall, value: block.putCallRatio, unit: 'ratio' }, { label: copy.prints, value: block.prints, unit: 'count' },
    ]} />;
  }
  if (section === 'gamma' && data.dealerGamma) {
    const block = data.dealerGamma;
    return <MetricGrid copy={copy} metrics={[
      { label: copy.spot, value: block.spot, unit: 'price' }, { label: copy.netGamma, value: block.netGammaUsdPer1Pct },
      { label: copy.callWall, value: block.callWall, unit: 'price' }, { label: copy.putWall, value: block.putWall, unit: 'price' },
      { label: copy.flip, value: block.gammaFlip, unit: 'price' }, { label: copy.maxPain, value: block.maxPain, unit: 'price' },
    ]} />;
  }
  return null;
}

function marketStructureMessage(status: MarketStructureStatus, reason: string | null | undefined, copy: Copy) {
  if (reason === 'historical_snapshot_unavailable') return copy.reportUnavailable;
  if (reason === 'missing_report_time') return copy.missingCutoff;
  if (reason === 'report_failed') return copy.failedReport;
  if (reason === 'unsupported_symbol') return copy.unsupported;
  if (reason === 'session_unavailable') return copy.unknownSession;
  if (reason === 'provider_quota' && status !== 'quota') return status === 'stale' ? `${copy.status.stale} ${copy.status.quota}` : copy.status.quota;
  return copy.status[status];
}

function sectionHasEvidence(block?: MarketStructureSource | null) {
  return Boolean(block && ['ready', 'partial', 'stale'].includes(block.status));
}

function isScopedResult(data: StockMarketStructure, section: MarketStructureSection, scope: StructureScope) {
  if (typeof data?.symbol !== 'string' || data.market !== 'us' || getUsQuoteKey(data.symbol) !== getUsQuoteKey(scope.stockCode)
    || data.reportId !== (scope.reportId ?? null)) return false;
  if (scope.reportId === undefined) return true;
  const asOf = hourTimestamp(data.asOf);
  const reportCutoff = hourTimestamp(scope.reportCutoff);
  if (Number.isFinite(reportCutoff) && Number.isFinite(asOf) && asOf > reportCutoff) return false;
  const block = data[FIELDS[section]];
  if (!sectionHasEvidence(block)) return true;
  const observed = hourTimestamp(block?.observedAt);
  const sourceAt = hourTimestamp(block?.dataAsOf);
  const day = block?.sessionDate ?? data.sessionDate;
  return Number.isFinite(asOf) && observed <= asOf && sourceAt <= asOf
    && (!day || (Number.isFinite(sessionTimestamp(day)) && day <= easternSessionDate(asOf)));
}

function MarketStructureSectionContent({ scope, section, copy }: { scope: StructureScope; section: MarketStructureSection; copy: Copy }) {
  const { stockCode, reportId = null, reportCutoff } = scope;
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ attempt: number; data: StockMarketStructure | null } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let recheck: number | undefined;
    const requestScope = { stockCode, reportId: reportId ?? undefined, reportCutoff };
    const read = async (background: boolean) => {
      try {
        const data = await marketStructureApi.get(stockCode, section, reportId, controller.signal);
        if (controller.signal.aborted) return;
        if (!isScopedResult(data, section, requestScope)) throw new Error('Mismatched market structure response');
        setResult({ attempt, data });
        const block = data[FIELDS[section]];
        if (reportId === null && !background && block?.refreshPending && block.status !== 'quota' && block.status !== 'unconfigured') {
          recheck = window.setTimeout(() => { if (document.visibilityState !== 'hidden') void read(true); }, 3000);
        }
      } catch {
        if (!controller.signal.aborted && !background) setResult({ attempt, data: null });
      }
    };
    void read(false);
    return () => {
      controller.abort();
      if (recheck !== undefined) window.clearTimeout(recheck);
    };
  }, [attempt, reportCutoff, reportId, section, stockCode]);

  if (!result || result.attempt !== attempt) return <p role="status" className="text-sm text-secondary-text">{copy.loading}</p>;
  const data = result.data;
  const block = data?.[FIELDS[section]];
  const status = block?.status ?? (data?.status === 'ready' ? 'unavailable' : data?.status) ?? 'unavailable';
  const reason = block?.reason ?? data?.reason;
  const message = marketStructureMessage(status, reason, copy);
  const source = safeSource(block?.sourceUrl);
  const day = block?.sessionDate ?? data?.sessionDate;
  const retry = !data || (reportId === null && ['stale', 'pending', 'unavailable'].includes(status) && reason !== 'unsupported_symbol' && reason !== 'provider_quota');
  return <div data-testid="stock-market-structure-section" data-section={section} data-status={status} className="space-y-3">
    {message ? <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-subtle px-3 py-2 text-sm text-secondary-text">
      <p role={!data ? 'alert' : 'status'}>{message}</p>
      {retry ? <Button type="button" variant="ghost" size="sm" className="min-h-11" onClick={() => setAttempt(attempt + 1)}>
        {status === 'stale' || status === 'pending' ? copy.refresh : copy.retry}
      </Button> : null}
    </div> : null}
    {data ? <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-secondary-text">
      {reportId !== null ? <ObservationTime value={data.asOf} label={copy.cutoff} copy={copy} /> : null}
      {Number.isFinite(sessionTimestamp(day)) ? <span>{copy.session}{' '}<SessionDate date={day} copy={copy} /></span> : null}
      <ObservationTime value={block?.dataAsOf} label={copy.through} copy={copy} />
      <ObservationTime value={block?.observedAt} label={copy.observed} copy={copy} />
      <ObservationTime value={data.checkedAt} label={copy.checked} copy={copy} />
      {source ? <a href={source} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-9 items-center gap-1 text-primary underline underline-offset-2 focus-visible:outline-2">
        {copy.source}<ExternalLink size={12} aria-hidden="true" />
      </a> : null}
    </div> : null}
    {data && sectionHasEvidence(block) ? <>
      <MarketStructureValues section={section} data={data} copy={copy} />
      <p className="text-xs leading-relaxed text-secondary-text">{section === 'options' ? copy.optionsHelp : section === 'gamma' ? copy.gammaHelp : copy.darkHelp}</p>
    </> : null}
  </div>;
}

function MarketStructureDrawer({ scope, stockName, copy, onClose }: { scope: StructureScope; stockName?: string | null; copy: Copy; onClose: () => void }) {
  const [section, setSection] = useState<MarketStructureSection>('options');
  const [latest, setLatest] = useState(false);
  const stock = stockName?.trim();
  const instrument = stock && stock.toUpperCase() !== scope.stockCode.toUpperCase() ? `${stock} (${scope.stockCode})` : scope.stockCode;
  const activeScope = latest ? { stockCode: scope.stockCode } : scope;
  return createPortal(<Drawer isOpen onClose={onClose} title={`${copy.title} · ${instrument}`} width="max-w-2xl" zIndex={100}>
    <div data-testid="stock-market-structure" className="min-w-0 space-y-3">
      {scope.reportId !== undefined ? <>
        <div className="flex flex-wrap items-center gap-1">
          <Button type="button" size="sm" variant={!latest ? 'secondary' : 'ghost'} className="min-h-11" aria-pressed={!latest}
            onClick={() => setLatest(false)}>{copy.report}</Button>
          <Button type="button" size="sm" variant={latest ? 'secondary' : 'ghost'} className="min-h-11" aria-pressed={latest}
            onClick={() => setLatest(true)}>{copy.latest}</Button>
        </div>
        {latest ? <p className="text-xs text-secondary-text">{copy.latestScope}</p> : null}
      </> : null}
      <div role="group" aria-label={copy.section} className="grid grid-cols-3 gap-1">
        {SECTIONS.map((item) => <Button key={item} type="button" size="sm" variant={item === section ? 'secondary' : 'ghost'}
          className="h-auto min-h-11 min-w-0 px-1 py-1 text-center leading-tight whitespace-normal" aria-pressed={item === section}
          onClick={() => setSection(item)}>{copy[item]}</Button>)}
      </div>
      <MarketStructureSectionContent key={`${activeScope.reportId ?? 'latest'}:${section}`} scope={activeScope} section={section} copy={copy} />
    </div>
  </Drawer>, document.body);
}

export function StockMarketStructureButton({ scope, stockName, language, compact = false }: {
  scope: StructureScope; stockName?: string | null; language?: ReportLanguage; compact?: boolean;
}) {
  const { language: uiLanguage } = useUiLanguage();
  const [open, setOpen] = useState(false);
  const copy = MARKET_STRUCTURE_TEXT[language ?? uiLanguage];
  const openDrawer = (event: React.MouseEvent<HTMLButtonElement>) => {
    event.currentTarget.focus({ preventScroll: true });
    setOpen(true);
  };
  return <>
    {compact ? <Tooltip content={copy.title}>
      <button type="button" aria-label={`${copy.title} · ${scope.stockCode}`} aria-haspopup="dialog" aria-expanded={open}
        className="grid size-11 place-items-center rounded-md text-secondary hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-cyan"
        onClick={openDrawer}><Activity size={16} aria-hidden="true" /></button>
    </Tooltip> : <Button type="button" variant="ghost" size="sm" aria-haspopup="dialog" aria-expanded={open} className="min-h-11 gap-1.5 px-2"
      onClick={openDrawer}><Activity className="size-4" aria-hidden="true" />{copy.title}</Button>}
    {open ? <MarketStructureDrawer key={`${scope.stockCode}:${scope.reportId ?? 'latest'}:${scope.reportCutoff ?? ''}`}
      scope={scope} stockName={stockName} copy={copy} onClose={() => setOpen(false)} /> : null}
  </>;
}
