import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { historyApi } from '../../../api/history';
import type { ReportSessionChartData } from '../../../api/watchlistSessionChart';
import type { ReportMeta } from '../../../types/analysis';
import type { StockTechnicalBar, StockTechnicalChartData } from '../../../types/stockTechnicalChart';
import { ReportTechnicalChart } from '../ReportTechnicalChart';

vi.mock('../../../api/history', () => ({ historyApi: { getTechnicalChart: vi.fn(), getSessionTechnicalChart: vi.fn() } }));

const request = vi.mocked(historyApi.getTechnicalChart);
const sessionRequest = vi.mocked(historyApi.getSessionTechnicalChart);
const day = '2026-11-27'; // U.S. exchange early close.
const time = (hour: string) => `${day}T${hour}:00-05:00`;
const meta: ReportMeta = {
  id: 71, queryId: 'synthetic-hourly', stockCode: 'AAPL', stockName: 'Synthetic AAPL', reportType: 'detailed',
  createdAt: time('13:20'), reportLanguage: 'zh',
  marketPhaseSummary: { market: 'us', phase: 'postmarket', marketLocalTime: time('13:15'), effectiveDailyBarDate: day, warnings: [] },
};

function candle(date: string, close: number): StockTechnicalBar {
  return {
    date, open: close - 1, high: close + 1, low: close - 2, close, volume: 1_000,
    supertrend: null, direction: null, directionChange: null, aiScore: null,
    aiLabel: null, aiTrendStart: null, aiSignal: null, ema20: close - 2,
  };
}

const daily: StockTechnicalChartData = {
  reportId: 71, stockCode: 'AAPL', market: 'us', reportAt: time('13:15'), asOfSession: day,
  status: 'available', reason: null, source: 'test', priceBasis: 'unadjusted', dataMode: 'report_snapshot',
  indicators: { supertrend: { length: 10, factor: 2.5, neighbors: 3, dataPoints: 10, priceLength: 20, predictionLength: 100, movingAverage: 'WMA' } },
  bars: Array.from({ length: 60 }, (_, index) => {
    const date = new Date(Date.UTC(2026, 10, 27) - (59 - index) * 86_400_000).toISOString().slice(0, 10);
    return candle(date, 170 + index);
  }),
};

const hours = ['09:30', '10:30', '11:30', '12:30', '13:00'];
const hourly: StockTechnicalChartData = {
  ...daily, interval: '1h', sessionTimezone: 'America/New_York', asOfAt: time('13:00'),
  // The provider may conservatively use an earlier saved clock.
  reportAt: time('13:14'), source: 'yfinance', dataMode: 'provider_reconstruction',
  bars: hours.slice(0, -1).map((start, i) => ({
    ...candle(day, 105 + i), timestamp: time(start), endedAt: time(hours[i + 1]), shortened: i === 3,
  })),
  momentumIndicators: {
    parameters: {
      squeeze: { bbLength: 20, bbStddevMultiplier: 2, kcLength: 20, kcTrueRangeMultiplier: 1.5, kcAverage: 'sma' },
      momentum: { length: 20, baseline: 'sma', regression: 'endpoint' },
      tsi: { longPeriod: 25, shortPeriod: 5, signalPeriod: 14, average: 'ema' },
      rsi: { period: 14, average: 'wilders' },
    },
    points: hours.slice(0, -1).map((start, i) => ({
      date: day, timestamp: new Date(time(start)).toISOString(), squeezeState: 'on', squeezeReleased: false,
      momentum: 1.25 + i, momentumHistogram: null, tsi: null, tsiSignal: null, rsi: null,
    })),
  },
};

const fullDay: ReportSessionChartData = {
  reportId: 71, reportAt: time('13:15'), stockCode: 'AAPL', market: 'us', interval: '5m', marketSession: 'all',
  sessionDate: day, sessionStartsAt: time('04:00'), sessionEndsAt: time('17:00'), asOfAt: time('13:15'),
  sessionTimezone: 'America/New_York', status: 'available', reason: null, source: 'Yahoo Finance', priceBasis: 'provider_adjusted',
  bars: [
    { ...candle(day, 105), marketSession: 'pre', timestamp: time('04:00'), endedAt: time('04:05') },
    { ...candle(day, 108), marketSession: 'regular', timestamp: time('09:30'), endedAt: time('09:35') },
    { ...candle(day, 110), marketSession: 'post', timestamp: time('13:00'), endedAt: time('13:05') },
  ],
  segments: ([
    ['pre', '04:00', '09:30', '09:30'], ['regular', '09:30', '13:00', '13:00'], ['post', '13:00', '17:00', '13:15'],
  ] as const).map(([marketSession, start, end, through]) => ({
    marketSession, sessionStartsAt: time(start), sessionEndsAt: time(end), asOfAt: time(through),
    status: 'available', reason: null, source: 'Yahoo Finance', priceBasis: 'provider_adjusted',
  })),
};

const candles = () => screen.getByTestId('stock-technical-chart').querySelectorAll('[data-candle-date]');
const hourReadout = () => within(screen.getByTestId('stock-technical-readout'));

function openChart() {
  fireEvent.click(screen.getByRole('button', { name: 'K线图' }));
}

describe('hourly report technical chart', () => {
  beforeEach(() => {
    request.mockReset();
    sessionRequest.mockReset();
  });
  afterEach(() => vi.useRealTimers());

  it('uses one 5-minute period for all phases and excludes candles after the archived observation', async () => {
    request.mockResolvedValueOnce(daily).mockResolvedValueOnce(hourly);
    sessionRequest.mockResolvedValue({
      ...fullDay,
      bars: [...fullDay.bars, {
        ...candle(day, 500), marketSession: 'post', timestamp: time('13:15'), endedAt: time('13:20'),
      }],
    });
    render(<ReportTechnicalChart meta={meta} />);
    openChart();
    await screen.findByTestId('stock-technical-chart');
    const periods = screen.getByRole('group', { name: 'K线周期' });
    expect(within(periods).getAllByRole('button').map((button) => button.textContent)).toEqual(['日线', '1小时', '5分钟']);
    const fiveMinutes = within(periods).getByRole('button', { name: '5分钟' });
    fireEvent.click(fiveMinutes);
    const panel = await screen.findByTestId('report-session-chart');
    const plot = await within(panel).findByTestId('stock-technical-chart');
    expect(fiveMinutes).toHaveAttribute('aria-pressed', 'true');
    expect(plot).toHaveAttribute('data-chart-interval', '5m');
    expect(sessionRequest).toHaveBeenCalledExactlyOnceWith(71, 'all', expect.any(AbortSignal));
    expect([...candles()].map((node) => node.getAttribute('data-candle-session'))).toEqual(['pre', 'regular', 'post']);
    expect(candles()[2]).toHaveAttribute('data-candle-ended-at', time('13:05'));
    expect(within(panel).getByText(/报告观测时间/)).toHaveTextContent('报告观测时间 13:15 美东');
    expect(within(panel).queryByLabelText('交易日期（美东）')).not.toBeInTheDocument();
    expect(within(panel).queryByRole('button', { name: /^(盘前|常规|盘后)$/ })).not.toBeInTheDocument();
    expect(within(panel).queryByRole('combobox')).not.toBeInTheDocument();

    fireEvent.click(within(periods).getByRole('button', { name: '1小时' }));
    expect(await screen.findByTestId('stock-technical-chart')).toHaveAttribute('data-chart-interval', '1h');
    expect(hourReadout().getByText(/12:30–13:00 美东/)).toBeVisible();
    fireEvent.click(within(periods).getByRole('button', { name: '日线' }));
    expect((await screen.findByTestId('stock-technical-chart'))).toHaveAttribute('data-chart-interval', '1d');
    expect(request).toHaveBeenCalledTimes(2);
  });

  it.each(['transport error', 'mismatched report'] as const)(
    'retains scoped partial 5-minute data after a background %s', async (failure) => {
      vi.useFakeTimers();
      request.mockResolvedValue(daily);
      sessionRequest.mockResolvedValueOnce({ ...fullDay, status: 'partial', reason: 'provider_pending' });
      if (failure === 'transport error') sessionRequest.mockRejectedValueOnce(new Error('503'));
      else sessionRequest.mockResolvedValueOnce({ ...fullDay, reportId: 72 });
      render(<ReportTechnicalChart meta={meta} />);
      await act(async () => openChart());
      await act(async () => fireEvent.click(screen.getByRole('button', { name: '5分钟' })));
      expect(candles()).toHaveLength(3);
      await act(async () => vi.advanceTimersByTimeAsync(1_000));
      expect(sessionRequest).toHaveBeenCalledTimes(2);
      expect(candles()).toHaveLength(3);
      expect(screen.getByText('正在读取当天的 5 分钟行情。')).toBeVisible();
    },
  );

  it.each([
    [time('13:20'), 4],
    ['2026-12-04T13:20:00-05:00', 3],
  ])('bounds pending rechecks at %s', async (now, expectedCalls) => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(now));
    request.mockResolvedValue(daily);
    sessionRequest.mockResolvedValue({ ...fullDay, status: 'partial', reason: 'provider_pending' });
    render(<ReportTechnicalChart meta={meta} />);
    await act(async () => openChart());
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '5分钟' })));
    expect(candles()).toHaveLength(3);
    await act(async () => vi.advanceTimersByTimeAsync(15_999));
    expect(sessionRequest).toHaveBeenCalledTimes(3);
    await act(async () => vi.advanceTimersByTimeAsync(501));
    expect(sessionRequest).toHaveBeenCalledTimes(expectedCalls);
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(sessionRequest).toHaveBeenCalledTimes(expectedCalls);
  });

  it('preserves same-day hours, aligned indicators and playback scope while caching both intervals', async () => {
    vi.useFakeTimers();
    request.mockResolvedValueOnce(daily).mockResolvedValueOnce(hourly);
    render(<ReportTechnicalChart meta={meta} />);
    await act(async () => openChart());
    expect(candles()).toHaveLength(60);
    fireEvent.click(screen.getByRole('button', { name: '挤压动量' }));
    const intervalControl = screen.getByRole('button', { name: '1小时' });
    intervalControl.focus();
    await act(async () => fireEvent.click(intervalControl));
    expect(intervalControl).toHaveFocus();
    expect(intervalControl).toHaveAttribute('aria-pressed', 'true');
    expect(candles()).toHaveLength(4);
    expect(candles()[3]).toHaveAttribute('data-candle-ended-at', time('13:00'));
    expect(hourReadout().getByText(/12:30–13:00 美东/)).toBeInTheDocument();
    expect(hourReadout().getByText('该段不足 1 小时')).toBeInTheDocument();
    expect(hourReadout().getByText('4.25')).toBeInTheDocument();
    expect(request).toHaveBeenNthCalledWith(1, 71, { signal: expect.any(AbortSignal) });
    expect(request).toHaveBeenNthCalledWith(2, 71, { signal: expect.any(AbortSignal), interval: '1h' });

    fireEvent.keyDown(screen.getByTestId('stock-technical-plot-group'), { key: 'ArrowLeft' });
    expect(screen.getByTestId('stock-technical-readout').querySelector('time')).toHaveTextContent('11:30–12:30 美东');
    expect(hourReadout().getByText('3.25')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '播放' }));
    expect(candles()).toHaveLength(1);
    expect(hourReadout().getByText(/09:30–10:30 美东/)).toBeInTheDocument();
    expect(hourReadout().getByText('1.25')).toBeInTheDocument();
    expect(hourReadout().queryByText('4.25')).not.toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(900));
    expect(candles()).toHaveLength(2);
    expect(hourReadout().getByText(/10:30–11:30 美东/)).toBeInTheDocument();
    expect(hourReadout().getByText('2.25')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '日线' }));
    expect(candles()).toHaveLength(60);
    fireEvent.click(intervalControl);
    expect(candles()).toHaveLength(4);
    await act(() => vi.advanceTimersByTimeAsync(1_800));
    expect(candles()).toHaveLength(4);
    expect(hourReadout().getByText('4.25')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '关闭抽屉' }));
    openChart();
    expect(candles()).toHaveLength(4);
    expect(request).toHaveBeenCalledTimes(2);
  });

  it('aborts a daily request and ignores its late response once hourly is selected', async () => {
    let finish: (value: StockTechnicalChartData) => void = () => {};
    request.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    request.mockResolvedValueOnce(hourly);
    render(<ReportTechnicalChart meta={meta} />);
    openChart();
    const oldSignal = request.mock.calls[0][1]?.signal;
    fireEvent.click(screen.getByRole('button', { name: '1小时' }));
    expect(await screen.findByRole('img', { name: 'AAPL 1 小时 K 线图' })).toBeInTheDocument();
    expect(oldSignal?.aborted).toBe(true);
    await act(async () => finish(daily));
    expect(candles()).toHaveLength(4);
    expect(hourReadout().queryByText('229.00')).not.toBeInTheDocument();
  });

  it.each([
    { ...hourly, interval: '1d' as const },
    { ...hourly, reportAt: time('13:16') },
    {
      ...hourly, asOfAt: time('12:29'),
      bars: [hourly.bars[3]], momentumIndicators: null,
    },
    {
      ...hourly, bars: [hourly.bars[0], hourly.bars[0]], momentumIndicators: null,
    },
  ])('rejects hourly responses outside the selected interval, cutoff or unique slots', async (invalid) => {
    request.mockResolvedValueOnce(daily).mockResolvedValueOnce(invalid);
    render(<ReportTechnicalChart meta={meta} />);
    openChart();
    fireEvent.click(screen.getByRole('button', { name: '1小时' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法加载技术走势');
    expect(screen.queryByTestId('stock-technical-chart')).not.toBeInTheDocument();
  });

  it('rereads only provider-pending hours twice and retains manual retry', async () => {
    vi.useFakeTimers();
    const pending: StockTechnicalChartData = { ...hourly, status: 'unavailable', reason: 'provider_pending', bars: [], momentumIndicators: null };
    request.mockResolvedValueOnce(daily).mockResolvedValueOnce(pending).mockResolvedValueOnce(pending)
      .mockResolvedValueOnce(pending).mockResolvedValueOnce(hourly);
    render(<ReportTechnicalChart meta={meta} />);
    await act(async () => openChart());
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '1小时' })));
    expect(screen.getByRole('status')).toHaveTextContent('正在读取 1 小时历史行情');
    await act(() => vi.advanceTimersByTimeAsync(3_500));
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(request).toHaveBeenCalledTimes(4);
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '重试' })));
    expect(candles()).toHaveLength(4);
    expect(request).toHaveBeenCalledTimes(5);
  });
});
