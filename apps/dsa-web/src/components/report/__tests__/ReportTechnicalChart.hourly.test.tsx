import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { historyApi } from '../../../api/history';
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

  it('opens a report’s fixed 5-minute sessions and excludes candles after the archived observation', async () => {
    request.mockResolvedValue(daily);
    sessionRequest.mockResolvedValueOnce({
      reportId: 71, reportAt: time('13:15'), stockCode: 'AAPL', market: 'us', interval: '5m', marketSession: 'post',
      sessionDate: day, sessionStartsAt: time('13:00'), sessionEndsAt: time('17:00'), asOfAt: time('13:15'),
      sessionTimezone: 'America/New_York', status: 'available', reason: null, source: 'Yahoo Finance', priceBasis: 'provider_adjusted',
      bars: [
        { ...candle(day, 110), timestamp: time('13:00'), endedAt: time('13:05') },
        { ...candle(day, 500), timestamp: time('13:15'), endedAt: time('13:20') },
      ],
    }).mockResolvedValueOnce({
      reportId: 71, reportAt: time('13:15'), stockCode: 'AAPL', market: 'us', interval: '5m', marketSession: 'pre',
      sessionDate: day, sessionStartsAt: time('04:00'), sessionEndsAt: time('09:30'), asOfAt: time('09:30'),
      sessionTimezone: 'America/New_York', status: 'available', reason: null, source: 'Yahoo Finance', priceBasis: 'provider_adjusted',
      bars: [{ ...candle(day, 105), timestamp: time('04:00'), endedAt: time('04:05') }],
    });
    render(<ReportTechnicalChart meta={meta} />);
    openChart();
    fireEvent.click(screen.getByRole('button', { name: '5 分钟时段' }));
    const panel = await screen.findByTestId('report-session-chart');
    const plot = await within(panel).findByTestId('stock-technical-chart');
    expect(plot).toHaveAttribute('data-chart-interval', '5m');
    expect(sessionRequest).toHaveBeenNthCalledWith(1, 71, 'post', expect.any(AbortSignal));
    expect(candles()).toHaveLength(1);
    expect(candles()[0]).toHaveAttribute('data-candle-ended-at', time('13:05'));
    expect(within(panel).getByText(/报告观测时间/)).toHaveTextContent('报告观测时间 13:15 美东');
    expect(within(panel).queryByLabelText('交易日期（美东）')).not.toBeInTheDocument();

    fireEvent.click(within(panel).getByRole('button', { name: '盘前' }));
    expect(await within(panel).findByText('04:00–04:05 美东', { selector: 'time' })).toBeVisible();
    expect(sessionRequest).toHaveBeenNthCalledWith(2, 71, 'pre', expect.any(AbortSignal));
    fireEvent.click(screen.getByRole('button', { name: '日线 / 小时线' }));
    expect(await screen.findByRole('button', { name: '1小时' })).toBeVisible();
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
