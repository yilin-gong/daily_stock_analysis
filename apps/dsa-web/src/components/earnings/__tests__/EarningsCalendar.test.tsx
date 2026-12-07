import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { earningsCalendarApi, type EarningsCalendarSnapshot, type EarningsEvent } from '../../../api/earningsCalendar';
import { EarningsCalendar } from '../EarningsCalendar';

vi.mock('../../../api/earningsCalendar', () => ({
  earningsCalendarApi: { getSnapshot: vi.fn() },
}));

const loadCalendar = vi.mocked(earningsCalendarApi.getSnapshot);
const event: EarningsEvent = {
  symbol: 'AAPL', name: 'Apple', reportDate: '2026-12-15', fiscalDateEnding: null,
  estimate: null, currency: null, timeOfDay: 'unknown', source: 'yfinance',
};
const ready: EarningsCalendarSnapshot = {
  source: 'yfinance', status: 'ready', reason: null, fetchedAt: '2026-12-04T20:15:00Z', events: [event],
};

describe('EarningsCalendar', () => {
  beforeEach(() => loadCalendar.mockReset());

  it('shows partial coverage, both tentative dates and each provider’s own event', async () => {
    loadCalendar.mockResolvedValue({
      ...ready, source: 'mixed', status: 'partial', matchedSymbolCount: 2, requestedSymbolCount: 3,
      events: [
        { ...event, reportDateEnd: '2026-12-16', dateCertainty: 'estimated' },
        { ...event, symbol: 'TSLA', timeOfDay: 'after_close', estimate: 0, currency: 'USD', source: 'alpha_vantage' },
      ],
    });

    render(<EarningsCalendar stockCodes={['tsla', 'AAPL', 'MSFT', 'aapl']} />);
    const calendar = within(screen.getByRole('region', { name: '财报日历' }));
    expect(await calendar.findByText('部分可用')).toBeInTheDocument();
    expect(loadCalendar).toHaveBeenCalledWith(['AAPL', 'MSFT', 'TSLA'], expect.any(AbortSignal));
    expect(calendar.getByText('找到 2/3 只美股的财报记录。')).toBeInTheDocument();
    const [first, second] = calendar.getAllByRole('listitem').map((item) => within(item));
    expect(first.getByText('2026年12月15日')).toHaveAttribute('datetime', '2026-12-15');
    expect(first.getByText('2026年12月16日')).toHaveAttribute('datetime', '2026-12-16');
    expect(first.getByText('Yahoo Finance')).toBeInTheDocument();
    expect(first.getByText('预计日期')).toBeInTheDocument();
    expect(first.queryByRole('link', { name: 'Yahoo Finance' })).not.toBeInTheDocument();
    expect(first.queryByText(/EPS/)).not.toBeInTheDocument();
    expect(second.getByText('Alpha Vantage')).toBeInTheDocument();
    expect(second.getByText(/EPS 预估.*0\.00/)).toBeInTheDocument();
    expect(second.getByText('盘后')).toBeInTheDocument();
  });

  it('distinguishes stale cache with no matched dates, verified empty and missing fallback credentials', async () => {
    loadCalendar.mockResolvedValueOnce({ ...ready, status: 'stale', reason: 'quota', events: [] });
    loadCalendar.mockResolvedValueOnce({ ...ready, events: [] });
    loadCalendar.mockResolvedValueOnce({ ...ready, status: 'unconfigured', source: null, reason: 'missing_key', fetchedAt: null, events: [] });
    const view = render(<EarningsCalendar stockCodes={['AAPL']} scopeKey="1" />);

    expect(await screen.findByText('缓存数据')).toBeInTheDocument();
    expect(screen.getByText('上次缓存中暂无这些美股的待发布财报。')).toBeInTheDocument();
    expect(screen.getByText(/请求额度不足/)).toBeInTheDocument();

    view.rerender(<EarningsCalendar stockCodes={['AAPL']} scopeKey="2" />);
    expect(await screen.findByText('暂无未来财报记录')).toBeInTheDocument();
    expect(screen.queryByText('缓存数据')).not.toBeInTheDocument();

    view.rerender(<EarningsCalendar stockCodes={['AAPL']} scopeKey="3" />);
    expect(await screen.findByText('未配置数据源')).toBeInTheDocument();
    expect(screen.queryByText('暂无未来财报记录')).not.toBeInTheDocument();
  });

  it('aborts the previous account’s lookup and discards a late result', async () => {
    let previousSignal: AbortSignal | undefined;
    let finishPrevious: (snapshot: EarningsCalendarSnapshot) => void = () => {};
    loadCalendar.mockImplementationOnce((_symbols, signal) => {
      previousSignal = signal;
      return new Promise((resolve) => { finishPrevious = resolve; });
    });
    loadCalendar.mockResolvedValueOnce({ ...ready, events: [{ ...event, symbol: 'MSFT' }] });
    const view = render(<EarningsCalendar stockCodes={['AAPL']} scopeKey="account-1" />);
    view.rerender(<EarningsCalendar stockCodes={['MSFT']} scopeKey="account-2" />);
    expect(previousSignal?.aborted).toBe(true);
    expect(await screen.findByText('MSFT')).toBeInTheDocument();

    await act(async () => finishPrevious(ready));
    expect(screen.queryByText('AAPL')).not.toBeInTheDocument();
    expect(screen.getByText('MSFT')).toBeInTheDocument();
  });

  it('retries a failed request and skips requests for an empty scope', async () => {
    loadCalendar.mockRejectedValueOnce(new Error('network'));
    loadCalendar.mockResolvedValueOnce(ready);
    const view = render(<EarningsCalendar stockCodes={[]} />);
    expect(loadCalendar).not.toHaveBeenCalled();

    view.rerender(<EarningsCalendar stockCodes={['AAPL']} />);
    expect(await screen.findByText('暂不可用')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('AAPL')).toBeInTheDocument();
    expect(loadCalendar).toHaveBeenCalledTimes(2);
  });

  it('bounds pending refreshes and cancels timers for scopes that leave', async () => {
    vi.useFakeTimers();
    try {
      const pending: EarningsCalendarSnapshot = {
        ...ready, status: 'unavailable', source: null, reason: null, refreshPending: true, fetchedAt: null, events: [],
      };
      loadCalendar.mockResolvedValue(pending);
      const view = render(<EarningsCalendar stockCodes={['AAPL']} />);
      await act(async () => undefined);
      expect(screen.getByText('等待公开数据')).toBeInTheDocument();
      view.rerender(<EarningsCalendar stockCodes={['MSFT']} />);
      await act(async () => undefined);
      await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
      expect(loadCalendar.mock.calls.map(([codes]) => codes)).toEqual([['AAPL'], ['MSFT'], ['MSFT']]);
      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
      await act(async () => { await vi.advanceTimersByTimeAsync(9000); });
      await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
      expect(loadCalendar.mock.calls.map(([codes]) => codes)).toEqual([['AAPL'], ['MSFT'], ['MSFT'], ['MSFT'], ['MSFT']]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('links an actual dated public record and only names the other provider', async () => {
    const sourceUrl = 'https://www.nasdaq.com/market-activity/earnings?date=2026-12-15';
    loadCalendar.mockResolvedValue({ ...ready, source: 'mixed', events: [
      { ...event, source: 'nasdaq', sourceUrl, dateCertainty: 'estimated' },
      { ...event, symbol: 'IBM', source: 'finnhub', stale: true },
    ] });
    render(<EarningsCalendar stockCodes={['AAPL', 'IBM']} />);
    expect(await screen.findByRole('link', { name: 'Nasdaq' })).toHaveAttribute('href', sourceUrl);
    expect(screen.getByText('Finnhub')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Finnhub' })).not.toBeInTheDocument();
    expect(screen.getByText('缓存数据')).toBeInTheDocument();
  });
});
