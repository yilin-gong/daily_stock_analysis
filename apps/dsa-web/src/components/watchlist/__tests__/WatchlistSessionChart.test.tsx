import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  watchlistSessionChartApi, type WatchlistMarketSession, type WatchlistSessionBar, type WatchlistSessionChartData,
} from '../../../api/watchlistSessionChart';
import { watchlistTechnicalChartApi, type WatchlistTechnicalChartData } from '../../../api/watchlistTechnicalChart';
import type { StockTechnicalInterval } from '../../../types/stockTechnicalChart';
import { WatchlistSessionChart } from '../WatchlistSessionChart';

vi.mock('../../../api/watchlistSessionChart', () => ({ watchlistSessionChartApi: { getChart: vi.fn() } }));
vi.mock('../../../api/watchlistTechnicalChart', () => ({ watchlistTechnicalChartApi: { getChart: vi.fn() } }));

const DAY = '2026-12-04';
const at = (time: string) => `${DAY}T${time}:00-05:00`;
const bar = (marketSession: WatchlistMarketSession, start: string, end: string, close: number): WatchlistSessionBar => ({
  marketSession, date: DAY, timestamp: at(start), endedAt: at(end), open: close - 0.5, high: close + 0.5,
  low: close - 1, close, volume: 12_345,
});
const bounds = { pre: ['04:00', '09:30'], regular: ['09:30', '16:00'], post: ['16:00', '20:00'] } as const;
const SOURCE = 'Alpaca SIP (delayed)';

const allDay = (bars: WatchlistSessionBar[]): WatchlistSessionChartData => ({
  stockCode: 'AAPL', market: 'us', interval: '5m', marketSession: 'all', sessionDate: DAY,
  sessionStartsAt: at('04:00'), sessionEndsAt: at('20:00'), sessionTimezone: 'America/New_York',
  asOfAt: at('20:00'), status: 'available', reason: null, source: SOURCE, priceBasis: 'unadjusted', bars,
  segments: (['pre', 'regular', 'post'] as const).map((marketSession) => ({
    marketSession, sessionStartsAt: at(bounds[marketSession][0]), sessionEndsAt: at(bounds[marketSession][1]),
    asOfAt: at(bounds[marketSession][1]), status: 'available', reason: null, source: SOURCE, priceBasis: 'unadjusted',
  })),
});

function regular(interval: StockTechnicalInterval, stockCode = 'AAPL'): WatchlistTechnicalChartData {
  const hourly = interval === '1h';
  return {
    stockCode, market: 'us', interval, asOfSession: DAY,
    ...(hourly ? { asOfAt: at('10:30'), sessionTimezone: 'America/New_York' } : {}),
    status: 'available', reason: null, source: 'Yahoo Finance', priceBasis: 'provider_adjusted',
    dataMode: 'provider_reconstruction', priceCache: 'reused',
    bars: [{
      date: DAY, ...(hourly ? { timestamp: at('09:30'), endedAt: at('10:30') } : {}),
      open: 100, high: 103, low: 99, close: 102, volume: 500,
      supertrend: null, direction: null, directionChange: null, aiScore: null, aiLabel: null, aiTrendStart: null, aiSignal: null,
    }],
    indicators: { supertrend: { length: 10, factor: 2.5, neighbors: 3, dataPoints: 10, priceLength: 20, predictionLength: 100, movingAverage: 'WMA' } },
  };
}

function Example({ stockCode }: { stockCode: string }) {
  const [open, setOpen] = useState(false);
  return <>
    <button type="button" onClick={() => setOpen(true)}>看K线</button>
    {open ? <WatchlistSessionChart stockCode={stockCode} stockName={stockCode === 'AAPL' ? 'Apple' : null}
      onClose={() => setOpen(false)} /> : null}
  </>;
}

function openExample(stockCode = 'AAPL') {
  render(<Example stockCode={stockCode} />);
  const opener = screen.getByRole('button', { name: '看K线' });
  opener.focus();
  fireEvent.click(opener);
  return opener;
}

function selectInterval(name: string) {
  fireEvent.click(within(screen.getByRole('group', { name: 'K线周期' })).getByRole('button', { name }));
}

function pointerAt(svg: HTMLElement, timestamp: string, action: 'pointermove' | 'pointerup', pointerType: 'mouse' | 'touch') {
  const wick = svg.querySelector(`[data-candle-timestamp="${timestamp}"] line`);
  expect(wick).toBeTruthy();
  const x = Number(wick?.getAttribute('x1'));
  const viewWidth = Number(svg.getAttribute('viewBox')?.split(' ')[2]);
  const bounds = svg.getBoundingClientRect();
  const event = new MouseEvent(action, { bubbles: true, clientX: bounds.left + x / viewWidth * bounds.width, button: 0 });
  Object.defineProperty(event, 'pointerType', { value: pointerType });
  fireEvent(svg, event);
}

const dailyClient = vi.mocked(watchlistTechnicalChartApi.getChart);
const sessionClient = vi.mocked(watchlistSessionChartApi.getChart);

describe('WatchlistSessionChart', () => {
  beforeEach(() => {
    sessionClient.mockReset();
    dailyClient.mockReset().mockImplementation(async (ticker, interval) => regular(interval, ticker));
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-12-05T17:00:00Z'));
  });
  afterEach(() => vi.restoreAllMocks());

  it('opens real daily, hourly, and full-day 5-minute charts without a report', async () => {
    sessionClient.mockResolvedValue(allDay([
      bar('pre', '04:00', '04:05', 101), bar('regular', '09:30', '09:35', 102), bar('post', '16:00', '16:05', 103),
    ]));
    const opener = openExample();
    const dialog = screen.getByRole('dialog', { name: /K 线.*Apple.*AAPL/ });
    expect(within(dialog).getByRole('button', { name: '日线' })).toHaveAttribute('aria-pressed', 'true');
    expect(dailyClient).toHaveBeenLastCalledWith('AAPL', '1d', expect.any(AbortSignal));
    expect(await within(dialog).findByTestId('stock-technical-chart')).toHaveAttribute('data-chart-interval', '1d');
    expect(within(dialog).getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '500');
    expect(within(dialog).getByText('日线和指标使用已核实的美股常规收盘行情。')).toBeVisible();
    expect(within(dialog).queryByText(/报告/)).not.toBeInTheDocument();
    expect(sessionClient).not.toHaveBeenCalled();

    selectInterval('1小时');
    expect(dailyClient).toHaveBeenLastCalledWith('AAPL', '1h', expect.any(AbortSignal));
    expect(await within(dialog).findByTestId('stock-technical-chart')).toHaveAttribute('data-chart-interval', '1h');
    expect(within(dialog).getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '500');
    expect(within(dialog).getByText('仅使用已结束并可核实的美股常规交易时段。盘尾不足 1 小时按实际区间显示。')).toBeVisible();

    selectInterval('5分钟');
    expect(sessionClient).toHaveBeenCalledWith('AAPL', null, 'all', expect.any(AbortSignal));
    const plot = await within(dialog).findByTestId('stock-technical-chart');
    expect(plot).toHaveAttribute('data-chart-interval', '5m');
    expect(plot.querySelectorAll('[data-candle-timestamp]')).toHaveLength(3);
    expect(within(dialog).getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '37035');
    expect([...plot.querySelectorAll('[data-session-band]')].map((node) => node.getAttribute('data-session-band')))
      .toEqual(['pre', 'regular', 'post']);
    expect(within(dialog).getByLabelText('交易日期（美东）')).toHaveValue(DAY);
    const detail = within(dialog).getByRole('group', { name: '该段行情' });
    expect(detail).toHaveTextContent('盘后 · 16:00–16:05 美东');
    expect(detail).toHaveTextContent('收盘103.00');
    expect(detail).toHaveTextContent('成交量12,345');
    fireEvent.keyDown(within(dialog).getByTestId('stock-technical-plot-group'), { key: 'ArrowLeft' });
    expect(detail).toHaveTextContent('常规 · 09:30–09:35 美东');
    vi.spyOn(plot, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 260));
    pointerAt(plot, at('04:00'), 'pointermove', 'mouse');
    expect(detail).toHaveTextContent('盘前 · 04:00–04:05 美东');
    expect(within(dialog).getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '37035');
    fireEvent.pointerOut(plot, { relatedTarget: document.body });
    expect(detail).toHaveTextContent('常规 · 09:30–09:35 美东');
    pointerAt(plot, at('04:00'), 'pointerup', 'touch');
    expect(detail).toHaveTextContent('盘前 · 04:00–04:05 美东');

    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(dialog).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('does not combine volume across different price bases in the same five-minute chart', async () => {
    const data = allDay([bar('pre', '04:00', '04:05', 101), bar('regular', '09:30', '09:35', 102)]);
    sessionClient.mockResolvedValue({ ...data, mixedPriceBasis: true,
      segments: data.segments?.map((segment) => segment.marketSession === 'pre' ? { ...segment, priceBasis: 'provider_adjusted' } : segment) });
    openExample();
    selectInterval('5分钟');
    expect(await screen.findByText(/不同时段使用不同价格口径/)).toBeVisible();
    expect(screen.getByTestId('stock-technical-chart').querySelectorAll('[data-candle-timestamp]')).toHaveLength(2);
    expect(screen.queryByTestId('stock-technical-price-volume')).not.toBeInTheDocument();
  });

  it('drops unfinished and out-of-phase candles instead of leaking a late interval response', async () => {
    let resolveDaily!: (value: WatchlistTechnicalChartData) => void;
    dailyClient.mockImplementationOnce(() => new Promise((resolve) => { resolveDaily = resolve; }));
    sessionClient.mockResolvedValueOnce({
      ...allDay([bar('pre', '04:00', '04:05', 90), bar('regular', '16:00', '16:05', 114),
        bar('post', '16:00', '16:05', 120), bar('post', '16:15', '16:20', 130)]),
      asOfAt: at('16:10'), status: 'partial', reason: 'missing_sessions',
    });
    openExample();
    const discarded = dailyClient.mock.calls[0][2];
    selectInterval('5分钟');
    expect(discarded?.aborted).toBe(true);
    const plot = await screen.findByTestId('stock-technical-chart');
    expect([...plot.querySelectorAll('[data-candle-timestamp]')].map((e) => e.getAttribute('data-candle-timestamp')))
      .toEqual([at('04:00'), at('16:00')]);
    expect(screen.getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '24690');
    await act(async () => resolveDaily(regular('1d')));
    expect(plot).toHaveAttribute('data-chart-interval', '5m');
    expect(screen.getByRole('button', { name: '5分钟' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('honors the chosen exchange date and keeps it while switching periods', async () => {
    const holiday: WatchlistSessionChartData = {
      ...allDay([]), sessionDate: '2026-11-26', sessionStartsAt: null, sessionEndsAt: null, segments: [],
      asOfAt: null, status: 'unavailable', reason: 'non_trading_day',
    };
    sessionClient.mockResolvedValueOnce(allDay([bar('regular', '09:30', '09:35', 101)]))
      .mockResolvedValue(holiday);
    openExample();
    selectInterval('5分钟');
    expect(await screen.findByTestId('stock-technical-chart')).toBeVisible();
    fireEvent.change(screen.getByLabelText('交易日期（美东）'), { target: { value: '2026-11-26' } });
    expect(sessionClient).toHaveBeenLastCalledWith('AAPL', '2026-11-26', 'all', expect.any(AbortSignal));
    expect(await screen.findByText('所选日期不是美股交易日。')).toBeVisible();
    expect(screen.queryByTestId('stock-technical-chart')).not.toBeInTheDocument();
    selectInterval('日线');
    expect(await screen.findByTestId('stock-technical-chart')).toHaveAttribute('data-chart-interval', '1d');
    expect(dailyClient).toHaveBeenLastCalledWith('AAPL', '1d', expect.any(AbortSignal));
    selectInterval('5分钟');
    expect(sessionClient).toHaveBeenLastCalledWith('AAPL', '2026-11-26', 'all', expect.any(AbortSignal));
  });

  it('honors canonical class shares, rejects another stock and allows retry in the same period', async () => {
    dailyClient.mockResolvedValueOnce(regular('1d', 'BRK.B'))
      .mockResolvedValueOnce(regular('1h', 'AAPL')).mockResolvedValueOnce(regular('1h', 'BRK.B'));
    openExample('BRK-B.US');
    expect(await screen.findByTestId('stock-technical-chart')).toBeVisible();
    selectInterval('1小时');
    const failure = await screen.findByRole('alert');
    expect(screen.queryByTestId('stock-technical-chart')).not.toBeInTheDocument();
    fireEvent.click(within(failure).getByRole('button', { name: '重试' }));
    expect(await screen.findByTestId('stock-technical-chart')).toHaveAttribute('data-chart-interval', '1h');
    expect(dailyClient).toHaveBeenLastCalledWith('BRK-B.US', '1h', expect.any(AbortSignal));
  });

  it('explains missing regular-period candles without referring to a report', async () => {
    dailyClient.mockImplementation(async (ticker, interval) => ({
      ...regular(interval, ticker), status: 'unavailable', bars: [],
      reason: interval === '1d' ? 'no_daily_bars' : 'no_hourly_bars',
    }));
    openExample();
    expect(await screen.findByText('暂无可用的已收盘日线。')).toBeVisible();
    selectInterval('1小时');
    expect(await screen.findByText('暂无可用的已完成 1 小时K线。')).toBeVisible();
    expect(screen.getByRole('button', { name: '重试' })).toBeEnabled();
  });
});
