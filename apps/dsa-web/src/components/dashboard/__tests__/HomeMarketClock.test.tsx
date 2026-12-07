import { act, cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { WatchlistQuotesSnapshot } from '../../../api/watchlistQuotes';
import type { WatchlistQuotesState } from '../../../hooks/useWatchlistQuotes';
import { HomeMarketClock } from '../HomeMarketClock';

const closed: WatchlistQuotesSnapshot = { marketState: 'closed', updatedAt: null, nextRefreshAt: null, quotes: [] };
const state = (snapshot: WatchlistQuotesSnapshot | null, isError = false): WatchlistQuotesState => ({ snapshot, isError, refresh: vi.fn() });

describe('home market clock', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it('shows the New York midnight rollover without refreshing the quote snapshot', () => {
    vi.setSystemTime(new Date('2026-12-05T04:59:59Z'));
    const schedule = state(closed);
    render(<HomeMarketClock market="us" language="zh" active schedule={schedule} />);

    const clock = screen.getByTestId('home-live-clock');
    expect(clock).toHaveTextContent(/12月4日.*23:59:59/);
    act(() => vi.advanceTimersByTime(1_000));
    expect(clock).toHaveTextContent(/12月5日.*00:00:00/);
    expect(clock).toHaveAttribute('datetime', '2026-12-05T05:00:00.000Z');
    expect(schedule.refresh).not.toHaveBeenCalled();
  });

  it('skips the missing New York DST hour and independently shows the Shanghai day', () => {
    vi.setSystemTime(new Date('2026-03-08T06:59:59Z'));
    const { rerender } = render(<HomeMarketClock market="us" language="en" active />);
    expect(screen.getByTestId('home-live-clock')).toHaveTextContent('01:59:59');
    act(() => vi.advanceTimersByTime(1_000));
    expect(screen.getByTestId('home-live-clock')).toHaveTextContent('03:00:00');
    rerender(<HomeMarketClock market="cn" language="en" active />);
    expect(screen.getByTestId('home-live-clock')).toHaveTextContent('15:00:00');
    expect(screen.getByText('Shanghai time')).toBeVisible();
    expect(screen.queryByTestId('home-update-schedule')).not.toBeInTheDocument();
  });

  it('shows the Friday review first, then groups Monday updates across the DST change', () => {
    vi.setSystemTime(new Date('2026-03-06T21:15:59Z'));
    render(<HomeMarketClock market="us" language="en" active schedule={state({
      ...closed, autoQuotesEnabled: true, nextRefreshAt: '2026-03-09T13:30:00Z',
      hourlyAnalysisEnabled: true, nextAnalysisAt: '2026-03-09T09:30:00-04:00',
      afterCloseReviewDelayMinutes: 16, nextReviewAt: '2026-03-06T16:16:00-05:00',
    })} />);

    const schedule = within(screen.getByTestId('home-update-schedule'));
    expect(schedule.getByText('Closing review')).toBeVisible();
    expect(schedule.getByText(/Mar 6, 2026.*16:16 ET/)).toHaveAttribute('datetime', '2026-03-06T21:16:00.000Z');
    act(() => vi.advanceTimersByTime(1_000));
    expect(schedule.queryByText('Closing review')).not.toBeInTheDocument();
    expect(schedule.getByText('Quotes, Watchlist analysis')).toBeVisible();
    expect(schedule.getByText(/Mar 9, 2026.*09:30 ET/)).toHaveAttribute('datetime', '2026-03-09T13:30:00.000Z');
  });

  it('shows distinct loading, disabled, unknown, expired and failed states without guessing times', () => {
    vi.setSystemTime(new Date('2026-12-05T05:00:00Z'));
    const clock = (schedule: WatchlistQuotesState) => <HomeMarketClock market="us" language="en" active schedule={schedule} />;
    const { rerender } = render(clock(state(null)));
    const schedule = within(screen.getByTestId('home-update-schedule'));
    expect(schedule.getByText('Loading schedule…')).toBeVisible();

    rerender(clock(state({ ...closed, autoQuotesEnabled: false, hourlyAnalysisEnabled: false, afterCloseReviewDelayMinutes: null })));
    expect(schedule.getByText('Automatic updates are off')).toBeVisible();

    rerender(clock(state({ ...closed, marketState: 'unknown', nextRefreshAt: '2026-12-07T09:30:00' })));
    expect(schedule.getByText('Time unavailable')).toBeVisible();

    rerender(clock(state({ ...closed, nextRefreshAt: '2026-12-04T15:30:00Z' })));
    expect(schedule.getByText(/Waiting for the updated schedule/)).toBeVisible();

    const future = { ...closed, nextRefreshAt: '2026-12-07T14:30:00Z' };
    rerender(clock(state(future)));
    expect(schedule.getByText('Quotes')).toBeVisible();
    rerender(clock(state(future, true)));
    expect(schedule.getByText('Time unavailable')).toBeVisible();
    expect(schedule.queryByText('Quotes')).not.toBeInTheDocument();
  });

  it('uses the verified regular or extended session and clears it after a failed read', () => {
    const clock = (schedule: WatchlistQuotesState) => <HomeMarketClock market="us" language="zh" active schedule={schedule} />;
    const { rerender } = render(clock(state({ ...closed, extendedMarketPhase: 'premarket' })));
    const phase = screen.getByTestId('home-market-state');
    expect(phase).toHaveTextContent('盘前交易中');
    rerender(clock(state({ ...closed, extendedMarketPhase: 'postmarket' })));
    expect(phase).toHaveTextContent('盘后交易中');
    rerender(clock(state(closed)));
    expect(phase).toHaveTextContent('休市');
    rerender(clock(state({ ...closed, extendedMarketPhase: 'postmarket' }, true)));
    expect(phase).toHaveTextContent('交易状态待确认');
  });
});
