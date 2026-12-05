import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { homeAttentionApi, type HomeAttentionEvent, type HomeAttentionSnapshot, type HomeEventCoverage } from '../../../api/homeAttention';
import { HomeAttention } from '../HomeAttention';

vi.mock('../../../api/homeAttention', () => ({ homeAttentionApi: { getSnapshot: vi.fn() } }));

const getSnapshot = vi.mocked(homeAttentionApi.getSnapshot);
const changed: HomeAttentionEvent = {
  id: 'signal:AAPL:71', kind: 'signal_changed', stockCode: 'AAPL', stockName: 'Apple',
  date: '2026-12-04', dateEnd: null, occurredAt: '2026-12-04T20:50:00Z', timeOfDay: 'unknown',
  source: 'analysis', scope: 'watchlist', navigation: { kind: 'report', reportId: 71 },
  details: { previousAction: 'hold', action: 'reduce' },
};
const earnings: HomeAttentionEvent = {
  id: 'earnings:BRK.B:2026-12-07', kind: 'earnings', stockCode: 'BRK.B', stockName: null,
  date: '2026-12-07', dateEnd: '2026-12-08', occurredAt: null, timeOfDay: 'after_close',
  source: 'yfinance', scope: 'holding', navigation: { kind: 'stock', reportId: null }, details: {},
};

const empty: HomeAttentionSnapshot = {
  checkedAt: '2026-12-05T17:00:00Z', marketState: 'closed', nextRefreshAt: '2026-12-07T14:30:00Z',
  attention: { status: 'empty', items: [], coverage: [] },
  weeklyEvents: { weekStart: '2026-12-07', weekEnd: '2026-12-11', status: 'empty', items: [], coverage: [] },
};

const pending: HomeEventCoverage = {
  source: 'earnings', status: 'unavailable', checkedCount: 0, requestedCount: 1, reason: 'public_pending',
};

function attentionRegion() {
  return within(screen.getByRole('region', { name: '现在需要看' }));
}

function weeklyRegion() {
  return within(screen.getByRole('region', { name: '本周持仓事件' }));
}

describe('Home attention and holding events', () => {
  beforeEach(() => getSnapshot.mockReset());

  it('shows sources and weekend date coverage, deduplicates saved IDs, and opens the right destination', async () => {
    getSnapshot.mockResolvedValue({
      ...empty,
      attention: { status: 'ready', items: [changed, changed, earnings] },
      weeklyEvents: { ...empty.weeklyEvents, status: 'ready', items: [earnings, earnings] },
    });
    const onReport = vi.fn();
    render(<HomeAttention active refreshTick={0} onReport={onReport} />);

    const signal = await attentionRegion().findByRole('button', { name: /AAPL.*自选.*持有 → 减仓/ });
    expect(signal).toHaveTextContent('已保存分析');
    expect(signal.querySelector('time')).toHaveAttribute('datetime', '2026-12-04');
    expect(attentionRegion().getAllByRole('listitem')).toHaveLength(1);
    fireEvent.click(signal);
    expect(onReport).toHaveBeenCalledWith(71);

    expect(weeklyRegion().getByText('下个交易周')).toBeVisible();
    expect(weeklyRegion().getByText('12月11日')).toHaveAttribute('datetime', '2026-12-11');
    const event = weeklyRegion().getByRole('link', { name: /BRK\.B.*持仓.*财报.*盘后.*Yahoo Finance/ });
    expect(event).toHaveAttribute('href', 'https://finance.yahoo.com/calendar/earnings/?symbol=BRK-B');
    expect(event).toHaveAttribute('rel', 'noopener noreferrer');
    expect(weeklyRegion().getAllByRole('listitem')).toHaveLength(1);
  });

  it('distinguishes first-check history and partial input from confirmed holdings with no upcoming events', async () => {
    getSnapshot.mockResolvedValue({
      ...empty,
      attention: { status: 'partial', items: [], coverage: [
        { source: 'signals', status: 'checked', checkedCount: 0, requestedCount: 2, reason: 'no_history' },
        { source: 'daily_prices', status: 'unavailable', checkedCount: 0, requestedCount: 2, reason: 'no_saved_daily_bars' },
      ] },
      weeklyEvents: { ...empty.weeklyEvents, coverage: [
        { source: 'holdings', status: 'checked', checkedCount: 1, requestedCount: null, reason: null },
      ] },
    });
    render(<HomeAttention active refreshTick={0} onReport={vi.fn()} />);

    expect(await attentionRegion().findByText('还没有可比较的分析记录。')).toBeVisible();
    expect(attentionRegion().getByText('部分数据暂不可用 · 日线')).toBeVisible();
    expect(attentionRegion().queryByText('已取得的数据中暂无新变化。')).not.toBeInTheDocument();
    expect(weeklyRegion().getByText('目前没有已记录的即将发生事件。')).toBeVisible();
  });

  it('names the Nasdaq source and opens its earnings detail for a verified event', async () => {
    const item = { ...earnings, stockCode: 'AAPL', source: 'nasdaq' };
    getSnapshot.mockResolvedValue({ ...empty, weeklyEvents: { ...empty.weeklyEvents, status: 'ready', items: [item] } });
    render(<HomeAttention active refreshTick={0} onReport={vi.fn()} />);

    const link = await weeklyRegion().findByRole('link', { name: /AAPL.*Nasdaq/ });
    expect(link).toHaveAttribute('href', 'https://www.nasdaq.com/market-activity/stocks/aapl/earnings');
  });

  it('shows three entries initially and expands without another request', async () => {
    const items = ['AAPL', 'MSFT', 'NVDA', 'META', 'AMD'].map((stockCode, i): HomeAttentionEvent => ({
      ...changed, stockCode, stockName: null, id: `signal:${stockCode}:${71 + i}`,
      navigation: { kind: 'report', reportId: 71 + i },
    }));
    getSnapshot.mockResolvedValue({ ...empty, attention: { status: 'ready', items } });
    render(<HomeAttention active refreshTick={0} onReport={vi.fn()} />);

    const more = await attentionRegion().findByRole('button', { name: '查看其余 2 条' });
    expect(attentionRegion().getAllByRole('listitem')).toHaveLength(3);
    expect(more).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(more);
    expect(attentionRegion().getAllByRole('listitem')).toHaveLength(5);
    expect(attentionRegion().getByRole('button', { name: '收起事件' })).toHaveAttribute('aria-expanded', 'true');
    expect(getSnapshot).toHaveBeenCalledTimes(1);
  });

  it('shows load errors separately from an unavailable source and recovers through retry', async () => {
    getSnapshot.mockRejectedValueOnce(new Error('fixture transport failure'));
    getSnapshot.mockResolvedValueOnce({ ...empty, weeklyEvents: { ...empty.weeklyEvents, status: 'unavailable' } });
    getSnapshot.mockResolvedValueOnce(empty);
    render(<HomeAttention active refreshTick={0} onReport={vi.fn()} />);

    expect(weeklyRegion().getByText('正在检查已记录的数据…')).toBeVisible();
    expect(await weeklyRegion().findByText('暂时无法读取事件。')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await weeklyRegion().findByText('本周持仓事件暂不可用。')).toBeVisible();
    expect(attentionRegion().getByText('已取得的数据中暂无新变化。')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await weeklyRegion().findByText('目前没有已记录的即将发生事件。')).toBeVisible();
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
  });

  it('does one bounded re-read for a pending public calendar before returning to the market schedule', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(empty.checkedAt));
    try {
      getSnapshot.mockResolvedValue({
        ...empty, attention: { status: 'partial', items: [], coverage: [pending] },
        weeklyEvents: { ...empty.weeklyEvents, status: 'partial', coverage: [pending] },
      });
      const onReport = vi.fn();
      let view: ReturnType<typeof render>;
      await act(async () => { view = render(<HomeAttention active refreshTick={0} onReport={onReport} />); });
      expect(weeklyRegion().getByText('正在核实财报日期…')).toBeVisible();
      expect(weeklyRegion().queryByText('目前没有已记录的即将发生事件。')).not.toBeInTheDocument();
      expect(getSnapshot).toHaveBeenCalledTimes(1);

      await act(async () => vi.advanceTimersByTimeAsync(4_999));
      expect(getSnapshot).toHaveBeenCalledTimes(1);
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      view!.rerender(<HomeAttention active refreshTick={2} onReport={onReport} />);
      expect(getSnapshot).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('waits for the server’s hourly slot, keeps previously read rows during refresh, and aborts on report navigation', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-04T15:30:00Z'));
    try {
      getSnapshot.mockResolvedValueOnce({
        ...empty,
        marketState: 'open', checkedAt: '2026-12-04T15:30:00Z', nextRefreshAt: '2026-12-04T16:30:00Z',
        attention: { status: 'ready', items: [changed] },
      });
      getSnapshot.mockImplementationOnce(() => new Promise(() => {}));
      const show = (refreshTick: number, active = true) => <HomeAttention active={active} refreshTick={refreshTick} onReport={vi.fn()} />;
      let view: ReturnType<typeof render>;
      await act(async () => { view = render(show(0)); });

      await act(async () => vi.advanceTimersByTimeAsync(30 * 60_000));
      view!.rerender(show(1));
      expect(getSnapshot).toHaveBeenCalledTimes(1);
      await act(async () => vi.advanceTimersByTimeAsync(30 * 60_000));
      view!.rerender(show(2));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      expect(attentionRegion().getByRole('button', { name: /AAPL/ })).toBeVisible();

      const signal = getSnapshot.mock.calls[1][0];
      view!.rerender(show(2, false));
      expect(signal.aborted).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});
