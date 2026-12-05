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
}

const ISO_SESSION = /^\d{4}-\d{2}-\d{2}$/;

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

function ReportTechnicalDrawer({ recordId, stockCode, market, reportSession, meta, onClose }: ChartIdentity & {
  meta: ReportMeta;
  onClose: () => void;
}) {
  const [request, setRequest] = useState(0);
  const [phase, setPhase] = useState<StockTechnicalChartLoadPhase>('loading');
  const [data, setData] = useState<StockTechnicalChartData | null>(null);
  const language = normalizeReportLanguage(meta.reportLanguage);
  const text = getReportText(language);

  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      try {
        const response = await historyApi.getTechnicalChart(recordId, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!matchesReport(response, { recordId, stockCode, market, reportSession })) {
          setPhase('error');
          return;
        }
        setData(response);
        setPhase('ready');
      } catch {
        if (!controller.signal.aborted) setPhase('error');
      }
    };
    void load();
    return () => controller.abort();
  }, [recordId, stockCode, market, reportSession, request]);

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
  const text = getReportText(meta.reportLanguage);

  return (
    <>
      <Button variant="ghost" size="sm" aria-haspopup="dialog" className="min-h-9 gap-1.5 px-2" onClick={() => setOpen(true)}>
        <CandlestickChart className="size-4" aria-hidden="true" />
        {text.technicalChart}
      </Button>
      {open ? <ReportTechnicalDrawer {...identity} meta={meta} onClose={() => setOpen(false)} /> : null}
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
  const key = [id, stockCode, market, reportSession].join(':');
  return <ReportTechnicalChartAccess key={key} meta={meta} identity={{ recordId: id, stockCode, market, reportSession }} />;
}
