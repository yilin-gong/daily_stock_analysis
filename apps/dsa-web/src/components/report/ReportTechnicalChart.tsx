import { CandlestickChart } from 'lucide-react';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { historyApi } from '../../api/history';
import type { ReportMeta } from '../../types/analysis';
import type { StockTechnicalChartData, StockTechnicalChartLoadPhase } from '../../types/stockTechnicalChart';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';
import { areStockCodesEquivalent } from '../../utils/stockCode';
import { Button, Drawer } from '../common';
import { StockTechnicalPanel } from './StockTechnicalPanel';

interface ChartIdentity {
  recordId: number;
  stockCode: string;
  market: string | null;
  reportSession: string | null;
  limit: number;
}

const ISO_SESSION = /^\d{4}-\d{2}-\d{2}$/;
// historyApi.getTechnicalChart requests this fixed display window.
const TECHNICAL_CHART_LIMIT = 60;

function matchesReport(data: StockTechnicalChartData, identity: ChartIdentity): boolean {
  if (data.reportId !== identity.recordId || !areStockCodesEquivalent(data.stockCode, identity.stockCode)) return false;

  const market = data.market?.toLowerCase();
  const unidentified = data.status === 'unavailable' && (!market || market === 'unknown');
  if (identity.market && market !== identity.market && !unidentified) return false;
  if (data.status === 'unavailable') return data.bars.length === 0;
  if (data.bars.length === 0) return false;

  const asOfSession = data.asOfSession;
  return Boolean(asOfSession && ISO_SESSION.test(asOfSession)
    && (!identity.reportSession || asOfSession <= identity.reportSession)
    && data.bars.every((bar) => ISO_SESSION.test(bar.date) && bar.date <= asOfSession)
    && (data.momentumIndicators?.points.every((point) => ISO_SESSION.test(point.date) && point.date <= asOfSession) ?? true));
}

function isSessionDate(value: string): boolean {
  if (!ISO_SESSION.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

function isReusableChart(data: StockTechnicalChartData, identity: ChartIdentity): boolean {
  const { asOfSession, bars, momentumIndicators } = data;
  if (data.status !== 'available' || data.reason !== null || !data.market || data.market.toLowerCase() === 'unknown'
    || !asOfSession || (identity.reportSession && asOfSession !== identity.reportSession)
    || bars.length !== identity.limit || bars.at(-1)?.date !== asOfSession) return false;

  return bars.every((bar, index) => (
    isSessionDate(bar.date)
    && (index === 0 || bars[index - 1].date < bar.date)
    && [bar.open, bar.high, bar.low, bar.close].every((price) => Number.isFinite(price) && price > 0)
    && bar.low <= Math.min(bar.open, bar.close) && bar.high >= Math.max(bar.open, bar.close)
  )) && (!momentumIndicators || (
    momentumIndicators.points.length === bars.length
    && momentumIndicators.points.every((point, index) => point.date === bars[index].date)
  ));
}

function ReportTechnicalDrawer({ recordId, stockCode, market, reportSession, limit, meta, cachedChart, onCache, onClose }: ChartIdentity & {
  meta: ReportMeta;
  cachedChart: StockTechnicalChartData | null;
  onCache: (data: StockTechnicalChartData) => void;
  onClose: () => void;
}) {
  const [request, setRequest] = useState(0);
  const [phase, setPhase] = useState<StockTechnicalChartLoadPhase>(cachedChart ? 'ready' : 'loading');
  const [data, setData] = useState<StockTechnicalChartData | null>(cachedChart);
  const language = normalizeReportLanguage(meta.reportLanguage);
  const text = getReportText(language);

  useEffect(() => {
    if (cachedChart) return;

    const controller = new AbortController();
    const identity = { recordId, stockCode, market, reportSession, limit };
    const load = async () => {
      try {
        const response = await historyApi.getTechnicalChart(recordId, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!matchesReport(response, identity)) {
          setPhase('error');
          return;
        }
        setData(response);
        setPhase('ready');
        if (isReusableChart(response, identity)) onCache(response);
      } catch {
        if (!controller.signal.aborted) setPhase('error');
      }
    };
    void load();
    return () => controller.abort();
  }, [cachedChart, recordId, stockCode, market, reportSession, limit, request, onCache]);

  const retry = () => {
    setPhase('loading');
    setData(null);
    setRequest((value) => value + 1);
  };

  return createPortal(
    <Drawer isOpen onClose={onClose} title={`${text.technicalChart} · ${stockCode}`} width="max-w-6xl" zIndex={100}>
      <StockTechnicalPanel stockCode={stockCode} data={data} phase={phase} onRetry={retry} language={language} />
    </Drawer>,
    document.body,
  );
}

function ReportTechnicalChartAccess({ identity, meta }: { identity: ChartIdentity; meta: ReportMeta }) {
  const [open, setOpen] = useState(false);
  // The report/authenticated application owns this mount. Closing the chart
  // keeps its successful response; leaving the report releases it.
  const [cachedChart, setCachedChart] = useState<StockTechnicalChartData | null>(null);
  const text = getReportText(meta.reportLanguage);

  return (
    <>
      <Button variant="ghost" size="sm" aria-haspopup="dialog" className="min-h-9 gap-1.5 px-2" onClick={() => setOpen(true)}>
        <CandlestickChart className="size-4" aria-hidden="true" />
        {text.technicalChart}
      </Button>
      {open ? (
        <ReportTechnicalDrawer {...identity} meta={meta} cachedChart={cachedChart} onCache={setCachedChart} onClose={() => setOpen(false)} />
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
  const reportSession = effectiveDate && ISO_SESSION.test(effectiveDate) ? effectiveDate : null;
  const key = JSON.stringify([id, stockCode, market, reportSession, meta.createdAt, TECHNICAL_CHART_LIMIT]);
  const identity = { recordId: id, stockCode, market, reportSession, limit: TECHNICAL_CHART_LIMIT };
  return <ReportTechnicalChartAccess key={key} meta={meta} identity={identity} />;
}
