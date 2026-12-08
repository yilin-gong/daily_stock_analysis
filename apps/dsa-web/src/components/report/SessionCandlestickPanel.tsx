import { useEffect, useId, useMemo, useState } from 'react';
import { historyApi } from '../../api/history';
import { watchlistSessionChartApi, type WatchlistMarketSession, type WatchlistSessionChartData } from '../../api/watchlistSessionChart';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { StockTechnicalBar } from '../../types/stockTechnicalChart';
import { areStockCodesEquivalent } from '../../utils/stockCode';
import { easternSessionDate, hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button } from '../common';
import { StockTechnicalChart, type StockTechnicalChartLayers } from './StockTechnicalChart';
import { STOCK_TECHNICAL_TEXT } from './stockTechnicalText';
import { getUsQuoteKey } from '../watchlist/watchlistRowState';

type SessionCandlestickPanelProps = {
  stockCode: string;
  sessionDate: string | null;
  onDateChange?: (sessionDate: string) => void;
  report?: { id: number; cutoff: string | null };
  language?: 'zh' | 'en';
};

const FIVE_MINUTES = 5 * 60_000;
const PENDING_RECHECK_MS = [1_000, 2_500];
// The server gives a newly closed five-minute interval 15 seconds to settle.
const CURRENT_SESSION_FINAL_RECHECK_MS = 13_000;
const LAYERS: StockTechnicalChartLayers = {
  trend: false, ema: false, bollinger: false, volume: true, volumeAverage: false,
  squeeze: false, macd: false, strength: false,
};
const COPY = {
  zh: {
    date: '交易日期（美东）', segmentSources: '各时段行情来源',
    phases: { pre: '盘前', regular: '常规', post: '盘后' },
    caption: '5 分钟 · 盘前、常规和盘后已结束的 K 线',
    chart: '全天 5 分钟 K 线图', inspected: '该段行情',
    cutoff: '行情截止', reportCutoff: '报告观测时间', partial: '部分行情缺失，图中仅显示已取得的区间。',
    empty: '本交易日暂无可核实的 K 线。',
    delayedSip: 'Alpaca SIP（延迟）',
    mixedBasis: '各时段价格口径不同，时段交界处的价格可能跳变。',
    reasons: {
      non_trading_day: '所选日期不是美股交易日。',
      session_not_started: '本交易日的行情时段尚未开始。',
      session_not_applicable: '所选日期没有可用的交易时段。',
      calendar_unavailable: '暂无法核实交易日历。',
      history_out_of_range: '所选日期超出供应商的 5 分钟行情范围。',
      no_completed_bars: '本交易日尚无已结束的 5 分钟区间。',
      provider_pending: '正在读取当天的 5 分钟行情。',
      provider_unavailable: '行情供应商暂未返回数据。',
      no_session_bars: '行情供应商没有所选日期的 5 分钟数据。',
      missing_sessions: '部分 5 分钟区间缺少行情。',
      missing_volume: '部分区间未提供成交量。',
      missing_report_time: '这份报告未记录可核实的观测时间。',
      invalid_report_identity: '无法核实这份报告的标的。',
      report_failed: '该份分析报告产生失败。',
      unsupported_asset: '该标的暂不支持美股时段 K 线。',
      unsupported_symbol: '该标的暂不支持美股时段 K 线。',
    },
  },
  en: {
    date: 'Trading date (ET)', segmentSources: 'Price sources by session',
    phases: { pre: 'Pre-market', regular: 'Regular', post: 'After-hours' },
    caption: '5 minutes · Completed candles across pre-market, regular and after-hours',
    chart: 'Full-day 5-minute candlestick chart', inspected: 'Selected candle',
    cutoff: 'Data cutoff', reportCutoff: 'Report observation', partial: 'Price coverage is partial. The chart shows the available intervals.',
    empty: 'There are no verified candles for the selected trading day.',
    delayedSip: 'Alpaca SIP (delayed)',
    mixedBasis: 'A price change at a session boundary may reflect a different price basis.',
    reasons: {
      non_trading_day: 'The selected date is not a U.S. trading day.',
      session_not_started: 'Trading has not started on the selected date.',
      session_not_applicable: 'The selected date has no available trading session.',
      calendar_unavailable: 'The trading calendar could not be verified.',
      history_out_of_range: 'The selected date is outside the provider’s 5-minute history.',
      no_completed_bars: 'The selected day has no completed 5-minute intervals yet.',
      provider_pending: '5-minute prices for the selected day are being retrieved.',
      provider_unavailable: 'The price provider did not return data.',
      no_session_bars: 'The price provider has no 5-minute data for the selected date.',
      missing_sessions: 'Prices are missing for some 5-minute intervals.',
      missing_volume: 'Volume is unavailable for some intervals.',
      missing_report_time: 'This report has no verified observation time.',
      invalid_report_identity: 'The instrument for this report could not be verified.',
      report_failed: 'The analysis for this report failed.',
      unsupported_asset: 'Session candles are unavailable for this instrument.',
      unsupported_symbol: 'Session candles are unavailable for this instrument.',
    },
  },
} as const;

const RETRY_EXCLUDED_REASONS = new Set([
  'non_trading_day', 'session_not_applicable', 'history_out_of_range', 'unsupported_asset', 'unsupported_symbol',
  'report_failed', 'invalid_report_identity', 'missing_report_time',
]);

function matchesRequest(data: WatchlistSessionChartData, stockCode: string, sessionDate: string | null) {
  if (typeof data?.stockCode !== 'string' || data.interval !== '5m' || data.marketSession !== 'all' || !Array.isArray(data.bars)) return false;
  const key = getUsQuoteKey(stockCode);
  if (!areStockCodesEquivalent(stockCode, data.stockCode) && (!key || key !== getUsQuoteKey(data.stockCode))) return false;
  if (data.status === 'unavailable' && !data.sessionDate && data.bars.length === 0) return true;
  return data.market === 'us' && Boolean(data.sessionDate) && (!sessionDate || data.sessionDate === sessionDate)
    && (data.status === 'available' || data.status === 'partial' || data.status === 'unavailable');
}

function matchesReport(data: WatchlistSessionChartData, id: number, expectedCutoff: string | null) {
  if (!('reportId' in data) || data.reportId !== id) return false;
  if (data.status === 'unavailable' && data.bars.length === 0) return true;
  if (!('reportAt' in data) || typeof data.reportAt !== 'string') return false;
  const reportAt = hourTimestamp(data.reportAt);
  const expectedAt = hourTimestamp(expectedCutoff);
  const through = hourTimestamp(data.asOfAt);
  return Number.isFinite(reportAt) && through <= reportAt && easternSessionDate(reportAt) === data.sessionDate
    && (!Number.isFinite(expectedAt) || reportAt <= expectedAt);
}

function completedSessionBars(data: WatchlistSessionChartData): StockTechnicalBar[] {
  if (data.status === 'unavailable' || data.sessionTimezone !== NEW_YORK) return [];
  const start = hourTimestamp(data.sessionStartsAt);
  const end = hourTimestamp(data.sessionEndsAt);
  const cutoff = Math.min(end, hourTimestamp(data.asOfAt));
  if (!Number.isFinite(cutoff) || cutoff <= start || easternSessionDate(start) !== data.sessionDate
    || easternSessionDate(end) !== data.sessionDate) return [];
  const phases = new Map<WatchlistMarketSession, { start: number; cutoff: number }>();
  for (const segment of Array.isArray(data.segments) ? data.segments : []) {
    if (!segment || segment.status === 'unavailable' || !Object.hasOwn(COPY.en.phases, segment.marketSession)) continue;
    const segmentStart = hourTimestamp(segment.sessionStartsAt);
    const segmentEnd = hourTimestamp(segment.sessionEndsAt);
    const through = Math.min(cutoff, segmentEnd, hourTimestamp(segment.asOfAt));
    if (segmentStart >= start && segmentEnd <= end && through > segmentStart) {
      phases.set(segment.marketSession, { start: segmentStart, cutoff: through });
    }
  }
  const byStart = new Map<number, StockTechnicalBar>();
  for (const bar of data.bars) {
    const phase = bar?.marketSession ? phases.get(bar.marketSession) : null;
    if (!phase) continue;
    const stamp = hourTimestamp(bar.timestamp);
    const ended = hourTimestamp(bar.endedAt);
    if (bar.date !== data.sessionDate || stamp < phase.start || ended > phase.cutoff || ended - stamp !== FIVE_MINUTES
      || (stamp - phase.start) % FIVE_MINUTES !== 0
      || ![bar.open, bar.high, bar.low, bar.close].every((value) => Number.isFinite(value) && value > 0)
      || bar.high < Math.max(bar.open, bar.close) || bar.low > Math.min(bar.open, bar.close)) continue;
    byStart.set(stamp, {
      ...bar, volume: bar.volume !== null && Number.isFinite(bar.volume) && bar.volume >= 0 ? bar.volume : null,
      supertrend: null, direction: null, directionChange: null, aiScore: null, aiLabel: null, aiTrendStart: null, aiSignal: null,
    });
  }
  const ordered = [...byStart].sort(([left], [right]) => left - right);
  return ordered.map(([timestamp, bar], index) => ({
    ...bar, sessionBreak: bar.sessionBreak || (index > 0 && timestamp - ordered[index - 1][0] > FIVE_MINUTES),
  }));
}

export function SessionCandlestickPanel({
  stockCode, sessionDate, onDateChange, report, language: reportLanguage,
}: SessionCandlestickPanelProps) {
  const { language: uiLanguage } = useUiLanguage();
  const language = reportLanguage ?? uiLanguage;
  const copy = COPY[language];
  const text = STOCK_TECHNICAL_TEXT[language];
  const hintId = useId();
  const [attempt, setAttempt] = useState(0);
  const [maxDate, setMaxDate] = useState(() => easternSessionDate(Date.now()));
  const reportId = report?.id;
  const expectedCutoff = report?.cutoff ?? null;
  const scope = JSON.stringify([stockCode, sessionDate, reportId, expectedCutoff, attempt]);
  const [response, setResponse] = useState<{ scope: string; data: WatchlistSessionChartData | null } | null>(null);
  const [cursor, setCursor] = useState<{ scope: string; hover: number | null; pinned: number | null } | null>(null);
  const settled = response?.scope === scope;
  const data = settled ? response.data : null;

  useEffect(() => {
    const controller = new AbortController();
    let recheck = 0;
    let timer: number | undefined;
    const load = async (background = false) => {
      try {
        const chart = reportId === undefined
          ? await watchlistSessionChartApi.getChart(stockCode, sessionDate, 'all', controller.signal)
          : await historyApi.getSessionTechnicalChart(reportId, 'all', controller.signal);
        if (controller.signal.aborted) return;
        if (!matchesRequest(chart, stockCode, sessionDate)
          || (reportId !== undefined && !matchesReport(chart, reportId, expectedCutoff))) {
          if (!background) setResponse({ scope, data: null });
          return;
        }
        setResponse((current) => {
          const refreshingWithoutBars = background && chart.reason === 'provider_pending' && chart.bars.length === 0;
          if (refreshingWithoutBars && current?.scope === scope && current.data?.bars.length) return current;
          return { scope, data: chart };
        });
        if (chart.reason !== 'provider_pending') return;
        const currentSession = chart.sessionDate === easternSessionDate(Date.now());
        const delay = PENDING_RECHECK_MS[recheck]
          ?? (currentSession && recheck === PENDING_RECHECK_MS.length ? CURRENT_SESSION_FINAL_RECHECK_MS : undefined);
        if (delay !== undefined) {
          recheck += 1;
          timer = window.setTimeout(() => {
            if (document.visibilityState !== 'hidden') void load(true);
          }, delay);
        }
      } catch {
        if (!background && !controller.signal.aborted) setResponse({ scope, data: null });
      }
    };
    void load();
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [scope, stockCode, sessionDate, reportId, expectedCutoff]);

  const bars = useMemo(() => data ? completedSessionBars(data) : [], [data]);
  const inspection = cursor?.scope === scope ? cursor : null;
  const selectedIndex = Math.min(inspection?.hover ?? inspection?.pinned ?? (bars.length - 1), bars.length - 1);
  const selected = bars[selectedIndex];
  const reason = data?.reason && Object.hasOwn(copy.reasons, data.reason)
    ? copy.reasons[data.reason as keyof typeof copy.reasons] : null;
  const statusText = !settled ? text.loading : !data ? text.error : reason
    ?? (bars.length === 0 ? copy.empty : data.status === 'partial' || bars.length < data.bars.length ? copy.partial : null);
  const locale = language === 'zh' ? 'zh-CN' : 'en-US';
  const clock = new Intl.DateTimeFormat(locale, {
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: NEW_YORK,
  });
  const number = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  const shares = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const shownDate = data?.sessionDate ?? sessionDate;
  const formatTime = (value: string | null | undefined) => {
    const instant = hourTimestamp(value);
    return Number.isFinite(instant) && easternSessionDate(instant) === shownDate ? clock.format(instant) : null;
  };
  const starts = formatTime(data?.sessionStartsAt);
  const ends = formatTime(data?.sessionEndsAt);
  const asOf = formatTime(data?.asOfAt);
  const observedAt = data && 'reportAt' in data && typeof data.reportAt === 'string' ? data.reportAt : null;
  const observed = formatTime(observedAt);
  const sourceNames: Record<string, string> = {
    alpaca_sip: 'Alpaca SIP', alpaca_iex: 'Alpaca IEX', alpaca_sip_delayed: copy.delayedSip,
    'alpaca sip (delayed)': copy.delayedSip, yfinance: 'Yahoo Finance',
  };
  const priceOrigin = (source: string | null | undefined, basis: string | null | undefined) => {
    const name = source?.trim();
    if (!name) return null;
    const key = name.toLowerCase();
    const sourceLabel = Object.hasOwn(sourceNames, key) ? sourceNames[key] : name;
    const basisLabel = basis === 'unadjusted' ? text.raw : basis === 'provider_adjusted' ? text.adjusted : null;
    return basisLabel ? `${sourceLabel} · ${basisLabel}` : sourceLabel;
  };
  const origin = priceOrigin(data?.source, data?.priceBasis);
  const segments = (Array.isArray(data?.segments) ? data.segments : []).filter((segment) => (
    Boolean(segment && Object.hasOwn(copy.phases, segment.marketSession))
  ));
  const detailedOrigins = segments.flatMap((segment) => {
    const label = priceOrigin(segment.source, segment.priceBasis);
    return label && label !== origin && bars.some((bar) => bar.marketSession === segment.marketSession)
      ? [{ session: copy.phases[segment.marketSession], label }] : [];
  });
  return (
    <div className="min-w-0 space-y-4" data-testid={report ? 'report-session-chart' : 'watchlist-session-chart'} data-market-session="all">
      {onDateChange ? <label className="inline-grid gap-0.5 text-xs text-secondary-text">
        {copy.date}
        <input type="date" className="min-h-11 rounded-lg border border-border/70 bg-base/40 px-2 text-foreground"
          value={shownDate ?? ''} max={maxDate} onFocus={() => setMaxDate(easternSessionDate(Date.now()))} onChange={(event) => {
            const value = event.currentTarget.value;
            if (Number.isFinite(sessionTimestamp(value)) && value <= easternSessionDate(Date.now())) onDateChange(value);
          }} />
      </label> : null}
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary-text">
        <span>{copy.caption}</span>
        {shownDate ? <span><time dateTime={shownDate}>{shownDate}</time>{starts && ends ? ` · ${starts}–${ends}` : ''} {text.exchangeTime}</span> : null}
        {observed ? <span>{copy.reportCutoff} <time dateTime={observedAt ?? undefined}>{observed}</time> {text.exchangeTime}</span> : null}
        {asOf ? <span>{copy.cutoff} <time dateTime={data?.asOfAt ?? undefined}>{asOf}</time> {text.exchangeTime}</span> : null}
        {origin ? <span>{text.source} · {origin}</span> : null}
      </div>
      {detailedOrigins.length ? <ul aria-label={copy.segmentSources} className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-secondary-text">
        {detailedOrigins.map(({ session, label }) => <li key={session}>{session} · {label}</li>)}
      </ul> : null}
      {data?.mixedPriceBasis ? <p className="text-xs text-secondary-text">{copy.mixedBasis}</p> : null}
      {statusText ? <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/70 px-3 py-2 text-sm text-secondary-text">
        <span>{statusText}</span>
        {settled && !RETRY_EXCLUDED_REASONS.has(data?.reason ?? '') ? (
          <Button variant="ghost" size="sm" className="min-h-11" onClick={() => setAttempt((value) => value + 1)}>{text.retry}</Button>
        ) : null}
      </div> : null}
      {data && selected ? <>
        <StockTechnicalChart bars={bars} interval="5m" index={selectedIndex} inspectLabel={copy.chart} hintId={hintId} layers={LAYERS} momentum={[]}
          priceAxis={(value) => number.format(value)} dateAxis={(_, bar) => formatTime(bar?.timestamp) ?? ''}
          volumeProfile={{ language, formatPrice: (value) => number.format(value), mixedPriceBasis: data.mixedPriceBasis }}
          timeAxis={(timestamp) => formatTime(timestamp) ?? ''}
          timeScale={{
            startsAt: data.sessionStartsAt, endsAt: data.sessionEndsAt, asOfAt: data.asOfAt,
            segments: segments.map((segment) => ({ ...segment, label: copy.phases[segment.marketSession] })),
          }}
          labels={{ ...text, price: copy.chart }}
          inspect={(hover) => setCursor((current) => ({ scope, hover, pinned: current?.scope === scope ? current.pinned : null }))}
          pin={(pinned, toggle) => setCursor((current) => ({
            scope, hover: null, pinned: toggle && current?.scope === scope && current.pinned === pinned ? null : pinned,
          }))}
          clearInspection={() => {
            if (!inspection) return false;
            setCursor(null);
            return true;
          }} />
        <div className="space-y-2">
          <p id={hintId} className="text-xs text-secondary-text">{text.inspectHint}</p>
          <div role="group" aria-label={copy.inspected} className="rounded-xl border border-border/70 bg-base/40 p-3">
            <time className="text-sm font-medium text-foreground" dateTime={selected.timestamp ?? undefined}>
              {selected.marketSession ? `${copy.phases[selected.marketSession]} · ` : ''}{formatTime(selected.timestamp)}–{formatTime(selected.endedAt)} {text.exchangeTime}
            </time>
            <dl className="mt-2 grid grid-cols-3 gap-2 text-xs sm:grid-cols-5">
              {([
                [text.open, number.format(selected.open)], [text.high, number.format(selected.high)],
                [text.low, number.format(selected.low)], [text.close, number.format(selected.close)],
                [text.volume, selected.volume === null ? '—' : shares.format(selected.volume)],
              ]).map(([label, value]) => <div key={label} className="space-y-1">
                <dt className="text-secondary-text">{label}</dt><dd className="font-medium tabular-nums text-foreground">{value}</dd>
              </div>)}
            </dl>
          </div>
        </div>
      </> : null}
    </div>
  );
}
