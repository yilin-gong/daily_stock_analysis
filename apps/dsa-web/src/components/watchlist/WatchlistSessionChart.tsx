import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { watchlistTechnicalChartApi, type WatchlistTechnicalChartData } from '../../api/watchlistTechnicalChart';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { StockTechnicalInterval, StockTechnicalViewInterval } from '../../types/stockTechnicalChart';
import { easternSessionDate, hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Drawer } from '../common';
import { SessionCandlestickPanel } from '../report/SessionCandlestickPanel';
import { StockTechnicalIntervalSelector, StockTechnicalPanel } from '../report/StockTechnicalPanel';
import { getUsQuoteKey } from './watchlistRowState';

export interface WatchlistSessionChartProps {
  stockCode: string;
  stockName?: string | null;
  onClose: () => void;
}

const PENDING_RECHECK_MS = [1_000, 2_500];

function matchesChart(data: WatchlistTechnicalChartData, stockCode: string, interval: StockTechnicalInterval) {
  if (typeof data?.stockCode !== 'string' || data.interval !== interval || !Array.isArray(data.bars) || !data.indicators) return false;
  const identity = getUsQuoteKey(stockCode);
  if (!identity || identity !== getUsQuoteKey(data.stockCode)) return false;
  if (data.status === 'unavailable') return !data.bars.length && (data.market === 'us' || data.market === null);
  if (data.status !== 'available' && data.status !== 'partial') return false;
  const { asOfSession } = data;
  const now = Date.now();
  if (data.market !== 'us' || !asOfSession || !Number.isFinite(sessionTimestamp(asOfSession))
    || asOfSession > easternSessionDate(now) || !data.bars.length) return false;
  if (interval === '1d') return data.bars.every((bar) => Number.isFinite(sessionTimestamp(bar.date)) && bar.date <= asOfSession);

  const asOf = hourTimestamp(data.asOfAt);
  if (data.sessionTimezone !== NEW_YORK || !Number.isFinite(asOf) || asOf > now || easternSessionDate(asOf) !== asOfSession) return false;
  return data.bars.every((bar) => {
    const start = hourTimestamp(bar.timestamp);
    const end = hourTimestamp(bar.endedAt);
    return start < end && end <= asOf && end - start <= 3_600_000
      && easternSessionDate(start) === bar.date && easternSessionDate(end) === bar.date;
  });
}

function WatchlistRegularChart({ stockCode, interval }: { stockCode: string; interval: StockTechnicalInterval }) {
  const { language } = useUiLanguage();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ attempt: number; data: WatchlistTechnicalChartData | null } | null>(null);
  const current = result?.attempt === attempt ? result : null;

  useEffect(() => {
    const controller = new AbortController();
    let recheck = 0;
    let timer: number | undefined;
    const load = async (background = false) => {
      try {
        const data = await watchlistTechnicalChartApi.getChart(stockCode, interval, controller.signal);
        if (controller.signal.aborted) return;
        if (!matchesChart(data, stockCode, interval)) {
          if (!background) setResult({ attempt, data: null });
          return;
        }
        setResult({ attempt, data });
        if (data.reason === 'provider_pending' && recheck < PENDING_RECHECK_MS.length) {
          timer = window.setTimeout(() => {
            if (document.visibilityState !== 'hidden') void load(true);
          }, PENDING_RECHECK_MS[recheck++]);
        }
      } catch {
        if (!background && !controller.signal.aborted) setResult({ attempt, data: null });
      }
    };
    void load();
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [attempt, stockCode, interval]);

  return <StockTechnicalPanel stockCode={stockCode} data={current?.data ?? null} interval={interval}
    language={language} phase={!current ? 'loading' : current.data ? 'ready' : 'error'}
    playbackScope={attempt} onRetry={() => setAttempt((value) => value + 1)} />;
}

export function WatchlistSessionChart({ stockCode, stockName, onClose }: WatchlistSessionChartProps) {
  const { language } = useUiLanguage();
  const [interval, setInterval] = useState<StockTechnicalViewInterval>('1d');
  const [sessionDate, setSessionDate] = useState<string | null>(null);
  const title = language === 'zh' ? 'K 线' : 'Candlestick chart';
  const name = stockName?.trim();
  const instrument = name && name.toUpperCase() !== stockCode.toUpperCase() ? `${name} (${stockCode})` : stockCode;
  return createPortal(
    <Drawer isOpen onClose={onClose} title={`${title} · ${instrument}`} width="max-w-6xl" zIndex={100}>
      <StockTechnicalIntervalSelector interval={interval} language={language} onIntervalChange={setInterval} />
      {interval === '5m' ? (
        <SessionCandlestickPanel stockCode={stockCode} sessionDate={sessionDate} onDateChange={setSessionDate} />
      ) : <WatchlistRegularChart key={`${stockCode}:${interval}`} stockCode={stockCode} interval={interval} />}
    </Drawer>, document.body,
  );
}
