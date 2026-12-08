import { CandlestickChart } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { historyApi } from '../../api/history';
import type { ReportMeta } from '../../types/analysis';
import type { StockTechnicalChartData, StockTechnicalChartLoadPhase, StockTechnicalInterval, StockTechnicalViewInterval } from '../../types/stockTechnicalChart';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';
import { areStockCodesEquivalent } from '../../utils/stockCode';
import { chartBarKey, easternSessionDate, hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button, Drawer } from '../common';
import { SessionCandlestickPanel } from './SessionCandlestickPanel';
import { StockTechnicalIntervalSelector, StockTechnicalPanel } from './StockTechnicalPanel';

interface ChartIdentity {
  recordId: number;
  stockCode: string;
  market: string | null;
  reportSession: string | null;
  reportAt: string | null;
  limit: number;
}

interface IntervalSelection {
  interval: StockTechnicalViewInterval;
  revision: number;
}

interface ChartRequest {
  scope: string;
  phase: 'ready' | 'error';
  data: StockTechnicalChartData | null;
}

const TECHNICAL_CHART_LIMIT = 60;
const HOURLY_RECHECK_MS = [1_000, 2_500];
const US_TICKER = /^[A-Z]{1,5}(?:[.-][A-Z])?(?:\.US)?$/i;

function matchesHourlyReport(data: StockTechnicalChartData, identity: ChartIdentity): boolean {
  const reportAt = hourTimestamp(data.reportAt);
  const expectedAt = hourTimestamp(identity.reportAt);
  const asOf = hourTimestamp(data.asOfAt);
  const asOfSession = data.asOfSession;
  if (data.sessionTimezone !== NEW_YORK || !asOfSession
    || !Number.isFinite(asOf) || !Number.isFinite(reportAt) || asOf > reportAt
    || (Number.isFinite(expectedAt) && reportAt > expectedAt)
    || easternSessionDate(asOf) !== asOfSession || data.bars.length > identity.limit) return false;

  const keys = new Set<string>();
  let priorEnd = -Infinity;
  const ordered = data.bars.every((bar) => {
    const start = hourTimestamp(bar.timestamp);
    const end = hourTimestamp(bar.endedAt);
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < priorEnd || end <= start
      || end - start > 60 * 60 * 1000 || end > asOf || bar.date !== easternSessionDate(start)
      || bar.date !== easternSessionDate(end)) return false;
    keys.add(chartBarKey(bar));
    priorEnd = end;
    return true;
  });
  return ordered && (data.momentumIndicators?.points.every((point) => (
    Boolean(point.timestamp) && point.date === easternSessionDate(hourTimestamp(point.timestamp)) && keys.delete(chartBarKey(point))
  )) ?? true);
}

function matchesReport(data: StockTechnicalChartData, identity: ChartIdentity, interval: StockTechnicalInterval): boolean {
  if (data.reportId !== identity.recordId || !areStockCodesEquivalent(data.stockCode, identity.stockCode)
    || (data.interval ?? '1d') !== interval) return false;

  const market = data.market?.toLowerCase();
  const unidentified = data.status === 'unavailable' && (!market || market === 'unknown');
  if (identity.market && market !== identity.market && !unidentified) return false;
  if (data.status === 'unavailable') return data.bars.length === 0;
  if (data.bars.length === 0) return false;
  if (interval === '1h') return market === 'us' && matchesHourlyReport(data, identity);

  const asOfSession = data.asOfSession;
  return Boolean(asOfSession && Number.isFinite(sessionTimestamp(asOfSession))
    && (!identity.reportSession || asOfSession <= identity.reportSession)
    && data.bars.every((bar) => Number.isFinite(sessionTimestamp(bar.date)) && bar.date <= asOfSession)
    && (data.momentumIndicators?.points.every((point) => Number.isFinite(sessionTimestamp(point.date)) && point.date <= asOfSession) ?? true));
}

function isReusableChart(data: StockTechnicalChartData, identity: ChartIdentity, interval: StockTechnicalInterval): boolean {
  const { asOfSession, bars, momentumIndicators } = data;
  const hourlyPartial = interval === '1h' && data.status === 'partial'
    && ['indicator_warmup', 'insufficient_history', 'missing_volume'].includes(data.reason ?? '');
  if ((!hourlyPartial && (data.status !== 'available' || data.reason !== null))
    || !data.market || data.market.toLowerCase() === 'unknown') return false;
  if (interval === '1d' && (!asOfSession || (identity.reportSession && asOfSession !== identity.reportSession)
    || bars.length !== identity.limit || bars.at(-1)?.date !== asOfSession)) return false;

  return bars.every((bar, index) => (
    (interval === '1h' || index === 0 || bars[index - 1].date < bar.date)
    && [bar.open, bar.high, bar.low, bar.close].every((price) => Number.isFinite(price) && price > 0)
    && bar.low <= Math.min(bar.open, bar.close) && bar.high >= Math.max(bar.open, bar.close)
  )) && (!momentumIndicators || (
    momentumIndicators.points.length === bars.length
    && momentumIndicators.points.every((point, index) => chartBarKey(point) === chartBarKey(bars[index]))
  ));
}

function ReportTechnicalDrawer({
  identity, selection, meta, cachedChart, onCache, onIntervalChange, onClose,
}: {
  identity: ChartIdentity;
  selection: IntervalSelection;
  meta: ReportMeta;
  cachedChart: StockTechnicalChartData | undefined;
  onCache: (interval: StockTechnicalInterval, data: StockTechnicalChartData) => void;
  onIntervalChange?: (interval: StockTechnicalViewInterval) => void;
  onClose: () => void;
}) {
  const { interval, revision } = selection;
  const { recordId, stockCode, market, reportSession, reportAt, limit } = identity;
  const [request, setRequest] = useState(0);
  const [result, setResult] = useState<ChartRequest | null>(null);
  const scope = `${revision}:${request}`;
  const response = result?.scope === scope ? result : null;
  const phase: StockTechnicalChartLoadPhase = cachedChart ? 'ready' : response?.phase ?? 'loading';
  const language = normalizeReportLanguage(meta.reportLanguage);
  const text = getReportText(language);

  useEffect(() => {
    if (cachedChart || interval === '5m') return;

    const controller = new AbortController();
    const requestIdentity = { recordId, stockCode, market, reportSession, reportAt, limit };
    let recheck = 0;
    let timer: number | undefined;
    const load = async (background = false) => {
      try {
        const options = { signal: controller.signal, ...(interval === '1h' ? { interval } : {}) };
        const data = await historyApi.getTechnicalChart(recordId, options);
        if (controller.signal.aborted) return;
        if (!matchesReport(data, requestIdentity, interval)) {
          if (!background) setResult({ scope, phase: 'error', data: null });
          return;
        }
        setResult({ scope, phase: 'ready', data });
        if (isReusableChart(data, requestIdentity, interval)) onCache(interval, data);
        if (interval === '1h' && data.reason === 'provider_pending' && recheck < HOURLY_RECHECK_MS.length) {
          timer = window.setTimeout(() => {
            if (document.visibilityState !== 'hidden') void load(true);
          }, HOURLY_RECHECK_MS[recheck++]);
        }
      } catch {
        if (!background && !controller.signal.aborted) setResult({ scope, phase: 'error', data: null });
      }
    };
    void load();
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [cachedChart, recordId, stockCode, market, reportSession, reportAt, limit, interval, scope, onCache]);

  return createPortal(
    <Drawer isOpen onClose={onClose} title={`${text.technicalChart} · ${stockCode}`} width="max-w-6xl" zIndex={100}>
      {onIntervalChange ? <StockTechnicalIntervalSelector interval={interval} language={language} onIntervalChange={onIntervalChange} /> : null}
      {interval === '5m' ? <SessionCandlestickPanel
        stockCode={stockCode} sessionDate={easternSessionDate(hourTimestamp(reportAt)) || null}
        report={{ id: recordId, cutoff: reportAt }} language={language === 'ko' ? undefined : language} /> : (
        <StockTechnicalPanel
          stockCode={stockCode}
          data={cachedChart ?? response?.data ?? null}
          phase={phase}
          interval={interval}
          playbackScope={revision}
          onRetry={() => setRequest((value) => value + 1)}
          language={language}
        />
      )}
    </Drawer>,
    document.body,
  );
}

function ReportTechnicalChartAccess({ identity, meta }: { identity: ChartIdentity; meta: ReportMeta }) {
  const [open, setOpen] = useState(false);
  const [selection, setSelection] = useState<IntervalSelection>({ interval: '1d', revision: 0 });
  // Both observations belong to this one mounted report and authenticated view.
  const [cache, setCache] = useState<Partial<Record<StockTechnicalInterval, StockTechnicalChartData>>>({});
  const remember = useCallback((interval: StockTechnicalInterval, data: StockTechnicalChartData) => {
    setCache((previous) => ({ ...previous, [interval]: data }));
  }, []);
  const switchInterval = (interval: StockTechnicalViewInterval) => setSelection((previous) => (
    previous.interval === interval ? previous : { interval, revision: previous.revision + 1 }
  ));
  const allowHourly = identity.market === 'us' || (!identity.market && US_TICKER.test(identity.stockCode));
  const text = getReportText(meta.reportLanguage);

  return (
    <>
      <Button variant="ghost" size="sm" aria-haspopup="dialog" aria-expanded={open} className="min-h-11 gap-1.5 px-2"
        onClick={(event) => { event.currentTarget.focus({ preventScroll: true }); setOpen(true); }}>
        <CandlestickChart className="size-4" aria-hidden="true" />
        {text.technicalChart}
      </Button>
      {open ? (
        <ReportTechnicalDrawer identity={identity} selection={selection} meta={meta}
          cachedChart={selection.interval === '5m' ? undefined : cache[selection.interval]}
          onCache={remember} onIntervalChange={allowHourly ? switchInterval : undefined} onClose={() => setOpen(false)} />
      ) : null}
    </>
  );
}

export function ReportTechnicalChart({ meta }: { meta: ReportMeta }) {
  const { id, marketPhaseSummary } = meta;
  const stockCode = meta.stockCode.trim();
  if (id == null || !Number.isSafeInteger(id) || id < 1 || !stockCode || stockCode.toUpperCase() === 'MARKET'
    || meta.assetType === 'index' || meta.reportType === 'market_review') return null;

  const reportedMarket = marketPhaseSummary?.market?.trim().toLowerCase();
  const market = reportedMarket && reportedMarket !== 'unknown' ? reportedMarket : null;
  const effectiveDate = marketPhaseSummary?.effectiveDailyBarDate;
  const reportSession = effectiveDate && Number.isFinite(sessionTimestamp(effectiveDate)) ? effectiveDate : null;
  const phaseTime = hourTimestamp(marketPhaseSummary?.marketLocalTime);
  const savedTime = hourTimestamp(meta.createdAt);
  const cutoff = Math.min(...[phaseTime, savedTime].filter(Number.isFinite));
  const reportAt = Number.isFinite(cutoff) ? new Date(cutoff).toISOString() : null;
  const key = JSON.stringify([id, stockCode, market, reportSession, reportAt, meta.createdAt, TECHNICAL_CHART_LIMIT]);
  const identity = { recordId: id, stockCode, market, reportSession, reportAt, limit: TECHNICAL_CHART_LIMIT };
  return <ReportTechnicalChartAccess key={key} meta={meta} identity={identity} />;
}
