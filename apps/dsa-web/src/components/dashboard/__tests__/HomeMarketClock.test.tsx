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
    expect(schedule.getByText('Regular-session quotes, Watchlist analysis')).toBeVisible();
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
    expect(schedule.getByText('Regular-session quotes')).toBeVisible();
    rerender(clock(state(future, true)));
    expect(schedule.getByText('Time unavailable')).toBeVisible();
    expect(schedule.queryByText('Regular-session quotes')).not.toBeInTheDocument();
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

  it('enters regular trading at the verified opening while awaiting a new schedule', () => {
    vi.setSystemTime(new Date('2026-12-08T09:29:59-05:00'));
    const opens = '2026-12-08T14:30:00Z';
    const closes = '2026-12-08T21:00:00Z';
    const premarket: WatchlistQuotesSnapshot = {
      ...closed, extendedMarketPhase: 'premarket', nextMarketPhaseAt: opens,
      regularSessionOpenAt: opens, regularSessionCloseAt: closes, nextRefreshAt: opens,
      nextExtendedRefreshAt: opens, nextScheduledExtendedRefreshAt: closes,
    };
    const renderClock = (snapshot: WatchlistQuotesSnapshot) => <HomeMarketClock market="us" language="zh" active schedule={state(snapshot)} />;
    const { rerender } = render(renderClock(premarket));
    const phase = screen.getByTestId('home-market-state');
    const schedule = within(screen.getByTestId('home-update-schedule'));
    expect(phase).toHaveTextContent('盘前交易中');
    expect(schedule.getByText('常规盘行情')).toBeVisible();

    act(() => vi.advanceTimersByTime(1_000));
    expect(phase).toHaveTextContent('常规交易中');
    expect(schedule.getByText('已到计划时间，等待读取新计划')).toBeVisible();

    rerender(renderClock({ ...premarket, marketState: 'open', extendedMarketPhase: null,
      nextMarketPhaseAt: closes, nextRefreshAt: '2026-12-08T15:30:00Z',
      nextExtendedRefreshAt: '2026-12-08T14:30:05Z', nextScheduledExtendedRefreshAt: closes,
    }));
    expect(phase).toHaveTextContent('常规交易中');
    expect(schedule.getByText('常规盘行情')).toBeVisible();
    expect(schedule.getByText(/10:30 美东/)).toHaveAttribute('datetime', '2026-12-08T15:30:00.000Z');
    expect(schedule.queryByText('盘前盘后行情')).not.toBeInTheDocument();
  });

  it('distinguishes a real scheduled after-hours update from the verified early-close trading phase', () => {
    vi.setSystemTime(new Date('2026-11-27T12:59:59-05:00'));
    const opens = '2026-11-27T14:30:00Z';
    const closes = '2026-11-27T18:00:00Z';
    const earlyClose: WatchlistQuotesSnapshot = {
      ...closed, marketState: 'open', nextMarketPhaseAt: closes, regularSessionOpenAt: opens, regularSessionCloseAt: closes,
      nextRefreshAt: '2026-11-30T14:30:00Z', nextExtendedRefreshAt: closes, nextScheduledExtendedRefreshAt: closes,
    };
    const renderClock = (snapshot: WatchlistQuotesSnapshot) => <HomeMarketClock market="us" language="en" active schedule={state(snapshot)} />;
    const { rerender } = render(renderClock(earlyClose));
    const phase = screen.getByTestId('home-market-state');
    const schedule = within(screen.getByTestId('home-update-schedule'));
    expect(phase).toHaveTextContent('Regular session open');
    expect(schedule.getByText('Extended-hours quotes')).toBeVisible();
    expect(schedule.getByText(/13:00 ET/)).toHaveAttribute('datetime', '2026-11-27T18:00:00.000Z');

    act(() => vi.advanceTimersByTime(1_000));
    expect(phase).toHaveTextContent('Market status unconfirmed');
    expect(schedule.getByText(/Waiting for the updated schedule/)).toBeVisible();

    rerender(renderClock({ ...earlyClose, marketState: 'closed', extendedMarketPhase: 'postmarket',
      nextMarketPhaseAt: '2026-11-27T22:00:00Z', nextScheduledExtendedRefreshAt: '2026-11-27T18:30:00Z',
    }));
    expect(phase).toHaveTextContent('After hours');
    expect(schedule.getByText(/13:30 ET/)).toHaveAttribute('datetime', '2026-11-27T18:30:00.000Z');
  });

  it('never infers an opening on an unverified weekday or from incomplete exchange bounds', () => {
    vi.setSystemTime(new Date('2026-11-26T10:00:00-05:00'));
    const { rerender } = render(<HomeMarketClock market="us" language="en" active schedule={state(closed)} />);
    const phase = screen.getByTestId('home-market-state');
    expect(phase).toHaveTextContent('Market closed');
    rerender(<HomeMarketClock market="us" language="en" active schedule={state({ ...closed, marketState: 'unknown',
      regularSessionOpenAt: '2026-11-26T09:30:00', regularSessionCloseAt: '2026-11-26T16:00:00-05:00',
    })} />);
    expect(phase).toHaveTextContent('Market status unconfirmed');
  });
});
