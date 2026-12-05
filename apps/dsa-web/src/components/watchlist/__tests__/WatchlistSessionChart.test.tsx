import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  watchlistSessionChartApi, type WatchlistMarketSession, type WatchlistSessionBar, type WatchlistSessionChartData,
} from '../../../api/watchlistSessionChart';
import { WatchlistSessionChart } from '../WatchlistSessionChart';

vi.mock('../../../api/watchlistSessionChart', () => ({ watchlistSessionChartApi: { getChart: vi.fn() } }));

const DAY = '2026-12-04';
const at = (time: string) => `${DAY}T${time}:00-05:00`;
const bar = (start: string, end: string, close: number): WatchlistSessionBar => ({
  date: DAY, timestamp: at(start), endedAt: at(end), open: close - 0.5, high: close + 0.5,
  low: close - 1, close, volume: 12_345,
});
const bounds = {
  pre: ['04:00', '09:30'], regular: ['09:30', '16:00'], post: ['16:00', '20:00'],
} as const;
const chart = (session: WatchlistMarketSession, bars: WatchlistSessionBar[]): WatchlistSessionChartData => ({
  stockCode: 'AAPL', market: 'us', interval: '5m', marketSession: session, sessionDate: DAY,
  sessionStartsAt: at(bounds[session][0]), sessionEndsAt: at(bounds[session][1]), sessionTimezone: 'America/New_York',
  asOfAt: at(bounds[session][1]), status: 'available', reason: null, source: 'Alpaca SIP (delayed)', priceBasis: 'unadjusted', bars,
});

function Example({ initial = 'pre', stockCode = 'AAPL' }: { initial?: WatchlistMarketSession; stockCode?: string }) {
  const [open, setOpen] = useState(false);
  const [date, setDate] = useState(DAY);
  const [session, setSession] = useState<WatchlistMarketSession>(initial);
  return <>
    <button type="button" onClick={() => setOpen(true)}>看K线</button>
    {open ? <WatchlistSessionChart stockCode={stockCode} stockName={stockCode === 'AAPL' ? 'Apple' : null} session={session} sessionDate={date}
      onSessionChange={setSession} onDateChange={setDate} onClose={() => setOpen(false)} /> : null}
  </>;
}

function openExample(initial?: WatchlistMarketSession, stockCode?: string) {
  render(<Example initial={initial} stockCode={stockCode} />);
  const opener = screen.getByRole('button', { name: '看K线' });
  opener.focus();
  fireEvent.click(opener);
  return opener;
}

function pointerAt(svg: HTMLElement, action: 'pointermove' | 'pointerup', pointerType: 'mouse' | 'touch') {
  const event = new MouseEvent(action, { bubbles: true, clientX: 100, button: 0 });
  Object.defineProperty(event, 'pointerType', { value: pointerType });
  fireEvent(svg, event);
}

describe('WatchlistSessionChart', () => {
  beforeEach(() => {
    vi.mocked(watchlistSessionChartApi.getChart).mockReset();
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-12-05T17:00:00Z'));
  });
  afterEach(() => vi.restoreAllMocks());

  it('shows phase-specific 5-minute OHLCV and restores focus on Escape', async () => {
    vi.mocked(watchlistSessionChartApi.getChart).mockResolvedValue(chart('pre', [
      bar('04:00', '04:05', 101), bar('04:05', '04:10', 102),
    ]));
    const opener = openExample();
    expect(watchlistSessionChartApi.getChart).toHaveBeenCalledWith('AAPL', DAY, 'pre', expect.any(AbortSignal));
    const dialog = screen.getByRole('dialog', { name: /时段K线.*Apple.*AAPL/ });
    expect(within(dialog).getByRole('button', { name: '盘前' })).toHaveAttribute('aria-pressed', 'true');
    const plot = await within(dialog).findByTestId('stock-technical-chart');
    expect(plot).toHaveAttribute('data-chart-interval', '5m');
    expect(plot.querySelectorAll('[data-candle-timestamp]')).toHaveLength(2);
    expect(within(dialog).getByText('行情来源 · Alpaca SIP（延迟） · 未复权')).toBeVisible();
    const detail = within(dialog).getByRole('group', { name: '该段行情' });
    expect(detail).toHaveTextContent('04:05–04:10 美东');
    expect(detail).toHaveTextContent('收盘102.00');
    expect(detail).toHaveTextContent('成交量12,345');

    fireEvent.keyDown(within(dialog).getByTestId('stock-technical-plot-group'), { key: 'ArrowLeft' });
    expect(detail).toHaveTextContent('04:00–04:05 美东');
    expect(detail).toHaveTextContent('最高101.50');
    fireEvent.change(within(dialog).getByRole('combobox', { name: '选择 5 分钟区间' }), { target: { value: '1' } });
    expect(detail).toHaveTextContent('04:05–04:10 美东');
    vi.spyOn(plot, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 260));
    pointerAt(plot, 'pointermove', 'mouse');
    expect(detail).toHaveTextContent('04:00–04:05 美东');
    fireEvent.pointerOut(plot, { relatedTarget: document.body });
    expect(detail).toHaveTextContent('04:05–04:10 美东');
    pointerAt(plot, 'pointerup', 'touch');
    expect(detail).toHaveTextContent('04:00–04:05 美东');

    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(dialog).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('never plots another phase, a future candle, or a late response for the old selection', async () => {
    const client = vi.mocked(watchlistSessionChartApi.getChart);
    let resolvePre!: (value: WatchlistSessionChartData) => void;
    client.mockImplementationOnce(() => new Promise((resolve) => { resolvePre = resolve; }));
    client.mockResolvedValueOnce({
      ...chart('post', [bar('04:00', '04:05', 90), bar('16:00', '16:05', 120), bar('16:15', '16:20', 130)]),
      asOfAt: at('16:10'), status: 'partial', reason: 'missing_sessions',
    });
    openExample();
    const discarded = client.mock.calls[0][3];
    fireEvent.click(screen.getByRole('button', { name: '盘后' }));
    expect(client).toHaveBeenLastCalledWith('AAPL', DAY, 'post', expect.any(AbortSignal));
    expect(discarded?.aborted).toBe(true);
    const plot = await screen.findByTestId('stock-technical-chart');
    expect([...plot.querySelectorAll('[data-candle-timestamp]')].map((e) => e.getAttribute('data-candle-timestamp')))
      .toEqual([at('16:00')]);
    expect(screen.getByRole('status')).toHaveTextContent('部分 5 分钟区间缺少行情');
    await act(async () => resolvePre(chart('pre', [bar('04:00', '04:05', 90)])));
    expect(plot.querySelector('[data-candle-timestamp]')).toHaveAttribute('data-candle-timestamp', at('16:00'));
    expect(screen.getByRole('button', { name: '盘后' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('honors the chosen ET date and shows a holiday without borrowing another session', async () => {
    const client = vi.mocked(watchlistSessionChartApi.getChart);
    client.mockResolvedValueOnce(chart('regular', [bar('09:30', '09:35', 101)]));
    client.mockResolvedValueOnce({
      ...chart('regular', []), sessionDate: '2026-11-26', sessionStartsAt: null, sessionEndsAt: null,
      asOfAt: null, status: 'unavailable', reason: 'non_trading_day',
    });
    openExample('regular');
    expect(await screen.findByTestId('stock-technical-chart')).toBeVisible();
    fireEvent.change(screen.getByLabelText('交易日期（美东）'), { target: { value: '2026-11-26' } });
    expect(client).toHaveBeenLastCalledWith('AAPL', '2026-11-26', 'regular', expect.any(AbortSignal));
    expect(await screen.findByText('所选日期不是美股交易日。')).toBeVisible();
    expect(screen.queryByTestId('stock-technical-chart')).not.toBeInTheDocument();
  });

  it('accepts the provider’s canonical US class-share code and honors an unsupported-asset response', async () => {
    const client = vi.mocked(watchlistSessionChartApi.getChart);
    client.mockResolvedValueOnce({ ...chart('pre', [bar('04:00', '04:05', 101)]), stockCode: 'BRK.B' });
    client.mockResolvedValueOnce({
      ...chart('regular', []), stockCode: 'BRK-B.US', market: null, sessionDate: null,
      sessionStartsAt: null, sessionEndsAt: null, asOfAt: null, status: 'unavailable', reason: 'unsupported_asset',
    });
    openExample('pre', 'BRK-B.US');
    expect(await screen.findByTestId('stock-technical-chart')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '常规' }));
    expect(await screen.findByText('该标的暂不支持美股时段 K 线。')).toBeVisible();
    expect(screen.queryByTestId('stock-technical-chart')).not.toBeInTheDocument();
  });
});
