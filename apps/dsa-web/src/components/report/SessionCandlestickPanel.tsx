import { useEffect, useId, useState } from 'react';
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

export type SessionSelection = {
  stockCode: string;
  session: WatchlistMarketSession;
  onSessionChange: (session: WatchlistMarketSession) => void;
};

type SessionCandlestickPanelProps = SessionSelection & {
  sessionDate: string | null;
  onDateChange?: (sessionDate: string) => void;
  report?: { id: number; cutoff: string | null };
};

const SESSIONS = ['pre', 'regular', 'post'] as const;
const FIVE_MINUTES = 5 * 60_000;
const PENDING_RECHECK_MS = [1_000, 2_500];
const LAYERS: StockTechnicalChartLayers = {
  trend: false, ema: false, bollinger: false, volume: true, volumeAverage: false,
  squeeze: false, macd: false, strength: false,
};
const COPY = {
  zh: {
    session: '交易时段', date: '交易日期（美东）',
    phases: { pre: '盘前', regular: '常规', post: '盘后' },
    caption: '5 分钟 · 仅显示所选时段内已结束的 K 线',
    chart: '5 分钟 K 线图', inspected: '该段行情', pick: '选择 5 分钟区间',
    cutoff: '行情截止', reportCutoff: '报告观测时间', partial: '部分行情缺失，图中仅显示已取得的区间。',
    empty: '所选时段暂无可核实的 K 线。',
    delayedSip: 'Alpaca SIP（延迟）',
    reasons: {
      non_trading_day: '所选日期不是美股交易日。',
      session_not_started: '所选时段尚未开始。',
      session_not_applicable: '所选日期没有这个交易时段。',
      calendar_unavailable: '暂无法核实交易日历。',
      history_out_of_range: '所选日期超出供应商的 5 分钟行情范围。',
      no_completed_bars: '所选时段尚无已结束的 5 分钟区间。',
      provider_pending: '正在读取所选时段的行情，请稍后重试。',
      provider_unavailable: '行情供应商暂未返回数据。',
      no_session_bars: '行情供应商没有所选时段的数据。',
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
    session: 'Trading session', date: 'Trading date (ET)',
    phases: { pre: 'Pre-market', regular: 'Regular', post: 'After-hours' },
    caption: '5 minutes · Completed candles in the selected session',
    chart: '5-minute candlestick chart', inspected: 'Selected candle', pick: 'Choose a 5-minute interval',
    cutoff: 'Data cutoff', reportCutoff: 'Report observation', partial: 'Price coverage is partial. The chart shows the available intervals.',
    empty: 'There are no verified candles for the selected session.',
    delayedSip: 'Alpaca SIP (delayed)',
    reasons: {
      non_trading_day: 'The selected date is not a U.S. trading day.',
      session_not_started: 'The selected session has not started.',
      session_not_applicable: 'The selected date has no such trading session.',
      calendar_unavailable: 'The trading calendar could not be verified.',
      history_out_of_range: 'The selected date is outside the provider’s 5-minute history.',
      no_completed_bars: 'The selected session has no completed 5-minute intervals yet.',
      provider_pending: 'The selected session’s prices are being retrieved. Try again shortly.',
      provider_unavailable: 'The price provider did not return data.',
      no_session_bars: 'The price provider has no data for the selected session.',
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

function matchesRequest(data: WatchlistSessionChartData, stockCode: string, sessionDate: string | null, session: WatchlistMarketSession) {
  if (typeof data?.stockCode !== 'string' || data.interval !== '5m' || data.marketSession !== session || !Array.isArray(data.bars)) return false;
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
  const byStart = new Map<number, StockTechnicalBar>();
  for (const bar of data.bars) {
    if (!bar) continue;
    const stamp = hourTimestamp(bar.timestamp);
    const ended = hourTimestamp(bar.endedAt);
    if (bar.date !== data.sessionDate || stamp < start || ended > cutoff || ended - stamp !== FIVE_MINUTES
      || (stamp - start) % FIVE_MINUTES !== 0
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
  stockCode, session, sessionDate, onSessionChange, onDateChange, report,
}: SessionCandlestickPanelProps) {
  const { language } = useUiLanguage();
  const copy = COPY[language];
  const text = STOCK_TECHNICAL_TEXT[language];
  const hintId = useId();
  const [attempt, setAttempt] = useState(0);
  const reportId = report?.id;
  const expectedCutoff = report?.cutoff ?? null;
  const scope = JSON.stringify([stockCode, sessionDate, session, reportId, expectedCutoff, attempt]);
  const [response, setResponse] = useState<{ scope: string; data: WatchlistSessionChartData | null } | null>(null);
  const [cursor, setCursor] = useState<{ scope: string; hover: number | null; pinned: number | null } | null>(null);
  const settled = response?.scope === scope;
  const data = settled ? response.data : null;

  useEffect(() => {
    const controller = new AbortController();
    let recheck = 0;
    let timer: number | undefined;
    const load = async () => {
      try {
        const chart = reportId === undefined
          ? await watchlistSessionChartApi.getChart(stockCode, sessionDate ?? '', session, controller.signal)
          : await historyApi.getSessionTechnicalChart(reportId, session, controller.signal);
        if (controller.signal.aborted) return;
        if (!matchesRequest(chart, stockCode, sessionDate, session)
          || (reportId !== undefined && !matchesReport(chart, reportId, expectedCutoff))) {
          setResponse({ scope, data: null });
          return;
        }
        setResponse({ scope, data: chart });
        if (chart.reason === 'provider_pending' && recheck < PENDING_RECHECK_MS.length) {
          timer = window.setTimeout(() => {
            if (document.visibilityState !== 'hidden') void load();
          }, PENDING_RECHECK_MS[recheck++]);
        }
      } catch {
        if (!controller.signal.aborted) setResponse({ scope, data: null });
      }
    };
    void load();
    return () => {
      controller.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [scope, stockCode, sessionDate, session, reportId, expectedCutoff]);

  const bars = data ? completedSessionBars(data) : [];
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
  const source = data?.source?.trim();
  const sourceNames: Record<string, string> = {
    alpaca_sip: 'Alpaca SIP', alpaca_iex: 'Alpaca IEX', alpaca_sip_delayed: copy.delayedSip,
    'alpaca sip (delayed)': copy.delayedSip, yfinance: 'Yahoo Finance',
  };
  const sourceName = source ? sourceNames[source.toLowerCase()] ?? source : null;
  const basis = data?.priceBasis === 'unadjusted' ? text.raw : data?.priceBasis === 'provider_adjusted' ? text.adjusted : null;
  const maxDate = easternSessionDate(Date.now());

  return (
    <div className="min-w-0 space-y-4" data-testid={report ? 'report-session-chart' : 'watchlist-session-chart'} data-watchlist-session={session}>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div role="group" aria-label={copy.session} className="grid w-full grid-cols-3 gap-1 rounded-xl border border-border/70 bg-base/40 p-1 sm:w-auto">
          {SESSIONS.map((phase) => (
            <button key={phase} type="button" aria-pressed={phase === session}
              className={`min-h-11 rounded-lg px-2 text-xs font-medium sm:px-4 ${phase === session ? 'bg-primary/15 text-primary' : 'text-secondary-text hover:bg-hover'}`}
              onClick={() => onSessionChange(phase)}>
              {copy.phases[phase]}
            </button>
          ))}
        </div>
        {onDateChange ? <label className="grid shrink-0 gap-0.5 text-xs text-secondary-text">
          {copy.date}
          <input type="date" className="min-h-11 rounded-lg border border-border/70 bg-base/40 px-2 text-foreground"
            value={sessionDate ?? ''} max={maxDate} onChange={(event) => {
              const value = event.currentTarget.value;
              if (Number.isFinite(sessionTimestamp(value)) && value <= maxDate) onDateChange(value);
            }} />
        </label> : null}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary-text">
        <span>{copy.caption}</span>
        {shownDate ? <span><time dateTime={shownDate}>{shownDate}</time>{starts && ends ? ` · ${starts}–${ends}` : ''} {text.exchangeTime}</span> : null}
        {observed ? <span>{copy.reportCutoff} <time dateTime={observedAt ?? undefined}>{observed}</time> {text.exchangeTime}</span> : null}
        {asOf ? <span>{copy.cutoff} <time dateTime={data?.asOfAt ?? undefined}>{asOf}</time> {text.exchangeTime}</span> : null}
        {sourceName ? <span>{text.source} · {sourceName}{basis ? ` · ${basis}` : ''}</span> : null}
      </div>
      {statusText ? <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/70 px-3 py-2 text-sm text-secondary-text">
        <span>{statusText}</span>
        {settled && !RETRY_EXCLUDED_REASONS.has(data?.reason ?? '') ? (
          <Button variant="ghost" size="sm" className="min-h-11" onClick={() => setAttempt((value) => value + 1)}>{text.retry}</Button>
        ) : null}
      </div> : null}
      {selected ? <>
        <StockTechnicalChart bars={bars} interval="5m" index={selectedIndex} inspectLabel={copy.chart} hintId={hintId} layers={LAYERS} momentum={[]}
          priceAxis={(value) => number.format(value)} dateAxis={(_, bar) => formatTime(bar?.timestamp) ?? ''}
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
          <label className="flex flex-wrap items-center gap-2 text-xs text-secondary-text">
            {copy.pick}
            <select className="min-h-11 rounded-lg border border-border/70 bg-base/40 px-2 text-foreground" value={selectedIndex}
              onChange={(event) => setCursor({ scope, hover: null, pinned: Number(event.currentTarget.value) })}>
              {bars.map((bar, index) => <option key={bar.timestamp} value={index}>{formatTime(bar.timestamp)}–{formatTime(bar.endedAt)} {text.exchangeTime}</option>)}
            </select>
          </label>
          <p id={hintId} className="text-xs text-secondary-text">{text.inspectHint}</p>
          <div role="group" aria-label={copy.inspected} className="rounded-xl border border-border/70 bg-base/40 p-3">
            <time className="text-sm font-medium text-foreground" dateTime={selected.timestamp ?? undefined}>
              {formatTime(selected.timestamp)}–{formatTime(selected.endedAt)} {text.exchangeTime}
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
