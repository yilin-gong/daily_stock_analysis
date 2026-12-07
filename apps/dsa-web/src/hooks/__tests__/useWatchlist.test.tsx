import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useWatchlist } from '../useWatchlist';

const {
  mockGetWatchlist,
  mockAddToWatchlist,
  mockRemoveFromWatchlist,
} = vi.hoisted(() => ({
  mockGetWatchlist: vi.fn(),
  mockAddToWatchlist: vi.fn(),
  mockRemoveFromWatchlist: vi.fn(),
}));

vi.mock('../../api/systemConfig', () => ({
  systemConfigApi: {
    getWatchlist: mockGetWatchlist,
    addToWatchlist: mockAddToWatchlist,
    removeFromWatchlist: mockRemoveFromWatchlist,
  },
}));

function deferredWatchlist() {
  let resolve!: (value: string[]) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<string[]>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

describe('useWatchlist', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetWatchlist.mockResolvedValue([]);
    mockAddToWatchlist.mockResolvedValue([]);
    mockRemoveFromWatchlist.mockResolvedValue([]);
  });

  it('distinguishes a first failed load from a successfully loaded empty watchlist', async () => {
    const initial = deferredWatchlist();
    mockGetWatchlist.mockReturnValueOnce(initial.promise).mockResolvedValueOnce([]);
    const { result } = renderHook(() => useWatchlist());

    expect(result.current).toMatchObject({ isLoading: true, hasLoaded: false, refreshFailed: false });
    await act(async () => initial.reject(new Error('offline')));
    expect(result.current).toMatchObject({ isLoading: false, hasLoaded: false, refreshFailed: true });

    await act(async () => result.current.refresh());
    expect(result.current).toMatchObject({ watchlistCodes: [], isLoading: false, hasLoaded: true, refreshFailed: false });
  });

  it('keeps the last successful watchlist when refreshing fails', async () => {
    mockGetWatchlist.mockResolvedValueOnce(['AAPL']).mockRejectedValueOnce(new Error('offline'));
    const { result } = renderHook(() => useWatchlist());
    await waitFor(() => expect(result.current.hasLoaded).toBe(true));

    await act(async () => result.current.refresh());

    expect(result.current).toMatchObject({ watchlistCodes: ['AAPL'], isLoading: false, hasLoaded: true, refreshFailed: true });
  });

  it('ignores failure from a refresh superseded by a newer successful refresh', async () => {
    const initial = deferredWatchlist();
    mockGetWatchlist.mockReturnValueOnce(initial.promise).mockResolvedValueOnce(['MSFT']);
    const { result } = renderHook(() => useWatchlist());

    await act(async () => result.current.refresh());
    await act(async () => initial.reject(new Error('old request')));

    expect(result.current).toMatchObject({ watchlistCodes: ['MSFT'], isLoading: false, hasLoaded: true, refreshFailed: false });
  });

  it('keeps the authoritative mutation response when an older refresh finishes later', async () => {
    const older = deferredWatchlist();
    mockGetWatchlist.mockReturnValueOnce(older.promise);
    mockAddToWatchlist.mockResolvedValueOnce(['AAPL']);
    const { result } = renderHook(() => useWatchlist());

    await act(async () => result.current.addToWatchlist('AAPL'));
    await act(async () => older.resolve([]));

    expect(result.current).toMatchObject({ watchlistCodes: ['AAPL'], isLoading: false, hasLoaded: true, refreshFailed: false });
  });

  it('matches raw HK watchlist entries against prefixed and suffixed variants', async () => {
    mockGetWatchlist.mockResolvedValue(['00700']);

    const { result } = renderHook(() => useWatchlist());

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.isInWatchlist('00700')).toBe(true);
    expect(result.current.isInWatchlist('HK00700')).toBe(true);
    expect(result.current.isInWatchlist('00700.HK')).toBe(true);
    expect(result.current.isInWatchlist('HK01810')).toBe(false);
  });

  it('removes the matched raw watchlist entry instead of adding a duplicate variant', async () => {
    mockGetWatchlist.mockResolvedValue(['00700']);
    mockRemoveFromWatchlist.mockResolvedValue([]);

    const { result } = renderHook(() => useWatchlist());

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    await act(async () => {
      await result.current.toggleWatchlist('HK00700');
    });

    expect(mockRemoveFromWatchlist).toHaveBeenCalledWith('00700');
    expect(mockAddToWatchlist).not.toHaveBeenCalled();
    await waitFor(() => {
      expect(result.current.watchlistCodes).toEqual([]);
    });
  });

  it('compares submitted and stored US tickers case-insensitively', async () => {
    mockGetWatchlist.mockResolvedValue(['aapl']);
    mockRemoveFromWatchlist.mockResolvedValue([]);

    const { result } = renderHook(() => useWatchlist());

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.isInWatchlist('AAPL')).toBe(true);

    await act(async () => {
      await result.current.toggleWatchlist('AAPL');
    });

    expect(mockRemoveFromWatchlist).toHaveBeenCalledWith('aapl');
    expect(mockAddToWatchlist).not.toHaveBeenCalled();
  });
});
