import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { watchlistQuotesApi, type WatchlistQuotesSnapshot } from '../../api/watchlistQuotes';
import { useWatchlistQuotes } from '../useWatchlistQuotes';

vi.mock('../../api/watchlistQuotes', () => ({
  watchlistQuotesApi: { getSnapshot: vi.fn() },
}));

const getSnapshot = vi.mocked(watchlistQuotesApi.getSnapshot);
const openSnapshot: WatchlistQuotesSnapshot = {
  marketState: 'open',
  updatedAt: '2026-12-04T15:30:00Z',
  nextRefreshAt: '2026-12-04T16:30:00Z',
  quotes: [],
};

async function advance(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe('useWatchlistQuotes', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-04T16:29:55Z'));
    getSnapshot.mockReset().mockResolvedValue(openSnapshot);
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('reads the cache on enabled mount and after the next slot grace period', async () => {
    const updatedSnapshot = {
      ...openSnapshot,
      updatedAt: '2026-12-04T16:30:02Z',
      nextRefreshAt: '2026-12-04T17:30:00Z',
    };
    getSnapshot.mockResolvedValueOnce(openSnapshot).mockResolvedValueOnce(updatedSnapshot);
    const { result } = renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance();

    expect(getSnapshot).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot).toEqual(openSnapshot);
    await advance(7_999);
    expect(getSnapshot).toHaveBeenCalledTimes(1);
    await advance(1);

    expect(getSnapshot).toHaveBeenCalledTimes(2);
    expect(result.current.snapshot).toEqual(updatedSnapshot);
  });

  it('limits the delay between cache reads to one minute while the market is open', async () => {
    getSnapshot.mockResolvedValue({
      ...openSnapshot,
      nextRefreshAt: '2026-12-04T17:30:00Z',
    });
    renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance(59_999);
    expect(getSnapshot).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it('rechecks a legacy extended-session snapshot without a known phase boundary', async () => {
    getSnapshot.mockResolvedValue({
      ...openSnapshot, marketState: 'closed', extendedMarketPhase: 'premarket',
      nextRefreshAt: '2026-12-04T17:30:00Z',
    });
    renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance(59_999);
    expect(getSnapshot).toHaveBeenCalledOnce();
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it('checks an overdue slot again while the server snapshot is pending', async () => {
    getSnapshot.mockResolvedValue({
      ...openSnapshot,
      nextRefreshAt: '2026-12-04T16:28:45Z',
    });
    renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance(14_999);
    expect(getSnapshot).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it('reads the extended-hours cache before the next regular opening', async () => {
    const snapshot = {
      ...openSnapshot, marketState: 'closed' as const,
      nextRefreshAt: '2026-12-07T14:30:00Z', nextExtendedRefreshAt: '2026-12-04T16:30:00Z',
      nextScheduledExtendedRefreshAt: '2026-12-04T17:00:00Z',
    };
    getSnapshot.mockResolvedValue(snapshot);
    renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance(7_999);
    expect(getSnapshot).toHaveBeenCalledOnce();
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it('reads at the verified opening even when the next scheduled job is hours away', async () => {
    vi.setSystemTime(new Date('2026-12-08T14:29:55Z'));
    getSnapshot.mockResolvedValueOnce({
      ...openSnapshot, marketState: 'closed', extendedMarketPhase: 'premarket',
      autoQuotesEnabled: false, hourlyAnalysisEnabled: false, nextRefreshAt: null,
      nextReviewAt: '2026-12-08T21:16:00Z', nextMarketPhaseAt: '2026-12-08T14:30:00Z',
    }).mockResolvedValueOnce({ ...openSnapshot, nextMarketPhaseAt: '2026-12-08T21:00:00Z' });
    const { result } = renderHook(() => useWatchlistQuotes(true, 'AAPL'));

    await advance(7_999);
    expect(getSnapshot).toHaveBeenCalledOnce();
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
    expect(result.current.snapshot?.marketState).toBe('open');
  });

  it('refreshes the market phase at an early close with automatic jobs disabled', async () => {
    vi.setSystemTime(new Date('2026-11-27T17:59:55Z'));
    getSnapshot.mockResolvedValueOnce({
      ...openSnapshot, autoQuotesEnabled: false, hourlyAnalysisEnabled: false,
      afterCloseReviewDelayMinutes: null, nextMarketPhaseAt: '2026-11-27T13:00:00-05:00',
    }).mockResolvedValueOnce({
      ...openSnapshot, marketState: 'closed', extendedMarketPhase: 'postmarket',
    });
    const { result } = renderHook(() => useWatchlistQuotes(true, 'AAPL'));

    await advance(7_999);
    expect(getSnapshot).toHaveBeenCalledOnce();
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
    expect(result.current.snapshot?.extendedMarketPhase).toBe('postmarket');
  });

  it('keeps the previous snapshot when a cache read fails and retries after one minute', async () => {
    const updated = { ...openSnapshot, updatedAt: '2026-12-04T16:30:02Z' };
    getSnapshot.mockResolvedValueOnce(openSnapshot).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(updated);
    const { result } = renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance(8_000);

    expect(result.current.isError).toBe(true);
    expect(result.current.snapshot).toEqual(openSnapshot);
    await advance(59_999);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
    await advance(1);

    expect(result.current.isError).toBe(false);
    expect(result.current.snapshot).toEqual(updated);
  });

  it('waits for the advertised slot instead of polling every minute while closed', async () => {
    getSnapshot.mockResolvedValue({
      ...openSnapshot,
      marketState: 'closed',
      nextRefreshAt: '2026-12-04T16:31:00Z',
    });
    renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance(67_999);
    expect(getSnapshot).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it.each([true, false])('wakes for the closing review before Monday (quotes enabled: %s)', async (hasQuotes) => {
    vi.setSystemTime(new Date('2026-12-04T21:15:55Z'));
    const closed = {
      ...openSnapshot, marketState: 'closed', autoQuotesEnabled: hasQuotes,
      nextRefreshAt: hasQuotes ? '2026-12-07T09:30:00-05:00' : null, afterCloseReviewDelayMinutes: 16,
    } satisfies WatchlistQuotesSnapshot;
    getSnapshot.mockResolvedValueOnce({
      ...closed, nextReviewAt: '2026-12-04T16:16:00-05:00',
    }).mockResolvedValueOnce({
      ...closed, nextReviewAt: '2026-12-07T16:16:00-05:00',
    });
    const { result } = renderHook(() => useWatchlistQuotes(true, hasQuotes ? 'AAPL' : ''));
    await advance(7_999);
    expect(getSnapshot).toHaveBeenCalledOnce();
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
    expect(result.current.snapshot?.nextReviewAt).toBe('2026-12-07T16:16:00-05:00');
    await advance(59_000);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it('uses an earlier saved analysis time before the quote and review times', async () => {
    getSnapshot.mockResolvedValueOnce({
      ...openSnapshot, autoQuotesEnabled: true, nextRefreshAt: '2026-12-04T17:30:00Z',
      hourlyAnalysisEnabled: true, nextAnalysisAt: '2026-12-04T16:30:00Z',
      afterCloseReviewDelayMinutes: 16, nextReviewAt: '2026-12-04T21:16:00Z',
    });
    renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance(7_999);
    expect(getSnapshot).toHaveBeenCalledOnce();
    await advance(1);
    expect(getSnapshot).toHaveBeenCalledTimes(2);
  });

  it('reloads cached quotes on focus and watchlist changes after being enabled', async () => {
    const { result, rerender } = renderHook(
      ({ enabled, key }) => useWatchlistQuotes(enabled, key),
      { initialProps: { enabled: false, key: 'AAPL' } },
    );
    await advance();
    expect(getSnapshot).not.toHaveBeenCalled();

    rerender({ enabled: true, key: 'AAPL' });
    await advance();
    expect(getSnapshot).toHaveBeenCalledTimes(1);
    act(() => window.dispatchEvent(new Event('focus')));
    await advance();
    expect(getSnapshot).toHaveBeenCalledTimes(2);

    rerender({ enabled: true, key: 'AAPL,MSFT' });
    await advance();
    expect(getSnapshot).toHaveBeenCalledTimes(3);
    act(() => result.current.refresh());
    await advance();
    expect(getSnapshot).toHaveBeenCalledTimes(4);
  });

  it('aborts an in-flight read and stops reloading on unmount', async () => {
    getSnapshot.mockImplementationOnce(() => new Promise(() => undefined));
    const { unmount } = renderHook(() => useWatchlistQuotes(true, 'AAPL'));
    await advance();
    const [signal] = getSnapshot.mock.calls[0];
    expect(signal?.aborted).toBe(false);

    unmount();
    expect(signal?.aborted).toBe(true);
    act(() => window.dispatchEvent(new Event('focus')));
    await advance(60_000);
    expect(getSnapshot).toHaveBeenCalledTimes(1);
  });
});
