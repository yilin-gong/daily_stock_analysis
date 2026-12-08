import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screeningApi, type ScreeningRunScorecard as Scorecard, type ScreeningScorecardWindow } from '../../../api/screening';
import { ScreeningRunScorecard } from '../ScreeningRunScorecard';

vi.mock('../../../api/screening', () => ({ screeningApi: { getRunScorecard: vi.fn() } }));

function windowResult(horizonDays: 1 | 5 | 10, fields: Partial<ScreeningScorecardWindow> = {}): ScreeningScorecardWindow {
  return {
    horizonDays, targetDate: { 1: '2026-11-25', 5: '2026-12-01', 10: '2026-12-08' }[horizonDays], status: 'completed', reason: null,
    totalCount: 2, dueCount: 2, pricedCount: 2, missingPriceCount: 0, coveragePct: 100,
    equalWeightReturnPct: 4.75, benchmarkReturnPct: 2.5, excessReturnPct: 2.25, ...fields,
  };
}

const fixture: Scorecard = {
  runId: 'run-a', market: 'us', strategy: 'us_momentum_liquidity', runCreatedAt: '2026-11-24T21:05:00Z', status: 'ready', reason: null, candidateCount: 2,
  comparison: {
    status: 'ready', reason: null, previousRunId: 'run-earlier', previousRunCreatedAt: '2026-11-23T21:00:00Z', currentCount: 2, previousCount: 2,
    selectionVariantEnabled: true,
    changes: [
      { code: 'AAPL', name: 'Apple', status: 'entered', rank: 2, previousRank: null, rankChange: null, factorChanges: [] },
      { code: 'MSFT', name: 'Microsoft', status: 'retained', rank: 1, previousRank: 2, rankChange: 1, factorChanges: [{ key: 'momentum', value: 78, previousValue: 72, change: 6 }] },
      { code: 'XOM', name: 'Exxon Mobil', status: 'exited', rank: null, previousRank: 1, rankChange: null, factorChanges: [] },
    ],
  },
  performance: {
    baselineDate: '2026-11-25', baseline: 'next_session_open', priceBasis: 'split_dividend_adjusted', benchmark: 'SPY',
    refreshPending: false, canRetry: false, windows: [windowResult(1, { equalWeightReturnPct: 1 }), windowResult(5), windowResult(10, {
      status: 'waiting_for_trading_days', reason: 'awaiting_session_close', dueCount: 0, pricedCount: 0,
      coveragePct: null, equalWeightReturnPct: null, benchmarkReturnPct: null, excessReturnPct: null,
    })],
  },
};

describe('ScreeningRunScorecard', () => {
  beforeEach(() => vi.resetAllMocks());

  it('shows saved candidates, observed factors and a separate first-session disclosure', async () => {
    vi.mocked(screeningApi.getRunScorecard).mockResolvedValue(fixture);
    render(<ScreeningRunScorecard runId="run-a" language="zh" />);

    expect(await screen.findByText('上一可比记录')).toBeVisible();
    expect(screen.getByText('新入', { selector: 'dt' })).toBeVisible();
    expect(screen.getByText('退出', { selector: 'dt' })).toBeVisible();
    const five = within(screen.getByTestId('screening-return-5'));
    const ten = within(screen.getByTestId('screening-return-10'));
    expect(five.getByText('+4.75%')).toBeVisible();
    expect(five.getByText('+2.50%')).toBeVisible();
    expect(five.getByText('+2.25 百分点')).toBeVisible();
    expect(five.getByText('实际样本 2 / 2 只')).toBeVisible();
    expect(ten.getByText('未到期')).toBeVisible();
    expect(ten.getAllByText('—')).toHaveLength(3);
    const first = screen.getByTestId('screening-return-1');
    expect(first).not.toBeVisible();
    fireEvent.click(screen.getByText('查看第 1 个交易日'));
    expect(first).toBeVisible();
    expect(within(first).getByText('已完成')).toBeVisible();
    expect(within(first).getByText('+1.00%')).toBeVisible();
    expect(within(first).getByText('实际样本 2 / 2 只')).toBeVisible();
    expect(screen.queryByRole('button', { name: '刷新成绩单' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('查看排名与因子变化'));
    expect(screen.getByText('选股启用了临界近分候选轮换。')).toBeVisible();
    expect(screen.getByText(/升 1 位/)).toBeVisible();
    expect(screen.getByText(/动量 72.*78.*\+6/)).toBeVisible();
  });

  it('distinguishes legacy comparison, missing prices and closed sessions waiting for published bars', async () => {
    vi.mocked(screeningApi.getRunScorecard).mockResolvedValue({
      ...fixture,
      comparison: { ...fixture.comparison, status: 'partial', reason: 'coverage_not_verified' },
      performance: { ...fixture.performance, canRetry: true, windows: [
        windowResult(5, { status: 'partial', reason: 'missing_candidate_prices', pricedCount: 1, missingPriceCount: 1 }),
        windowResult(10, { status: 'waiting_for_trading_days', reason: 'awaiting_daily_bars', pricedCount: 0 }),
      ] },
    });
    render(<ScreeningRunScorecard runId="run-a" language="zh" />);
    expect(await screen.findByText('之前的已保存榜单')).toBeVisible();
    expect(screen.getByText('扫描范围无法完整核实，仅对比已保存榜单。')).toBeVisible();
    expect(screen.queryByText('上一可比记录')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('查看排名与因子变化'));
    expect(screen.queryByText(/动量 72/)).not.toBeInTheDocument();

    const five = within(screen.getByTestId('screening-return-5'));
    expect(five.getByText('+2.50%')).toBeVisible();
    expect(five.queryByText('+4.75%')).not.toBeInTheDocument();
    expect(five.getByText('实际样本 1 / 2 只')).toBeVisible();
    expect(five.getByText('1 只缺价')).toBeVisible();
    expect(screen.getByText('已收盘，等待完整日线发布。')).toBeVisible();
    expect(screen.getByRole('button', { name: '刷新成绩单' })).toBeVisible();
  });

  it('labels a measured strategy factor change as a score for a comparable same-strategy run', async () => {
    vi.mocked(screeningApi.getRunScorecard).mockResolvedValue({
      ...fixture, strategy: 'us_near_52w_high',
      comparison: { ...fixture.comparison, changes: [{ ...fixture.comparison.changes[1],
        factorChanges: [{ key: 'distance_52w_high_pct', value: 91, previousValue: 82, change: 9 }],
      }] },
    });
    render(<ScreeningRunScorecard runId="run-a" language="en" />);
    fireEvent.click(await screen.findByText('View rank and factor changes'));
    expect(screen.getByText(/52-week high proximity score 82.*91.*\+9/)).toBeVisible();
  });

  it('aborts the old run read and never displays results that arrive after selection changes', async () => {
    let completeOld: ((data: Scorecard) => void) | undefined;
    const old = new Promise<Scorecard>((resolve) => { completeOld = resolve; });
    const request = vi.mocked(screeningApi.getRunScorecard);
    request.mockReturnValueOnce(old).mockResolvedValueOnce({
      ...fixture, runId: 'run-b', comparison: { ...fixture.comparison, status: 'unavailable', reason: 'no_comparable_run', changes: [] },
    });
    const { rerender } = render(<ScreeningRunScorecard runId="run-a" language="zh" />);
    const signal = request.mock.calls[0]?.[1];
    rerender(<ScreeningRunScorecard runId="run-b" language="zh" />);
    expect(await screen.findByText('暂无筛选口径可比的往期记录。')).toBeVisible();
    expect(signal?.aborted).toBe(true);
    await act(async () => { completeOld?.(fixture); });
    expect(screen.queryByText('上一可比记录')).not.toBeInTheDocument();
    expect(request.mock.calls.map(([runId]) => runId)).toEqual(['run-a', 'run-b']);
  });

  it('refreshes a first-session price gap once in the background when later windows are still waiting', async () => {
    vi.useFakeTimers();
    try {
      const request = vi.mocked(screeningApi.getRunScorecard);
      request.mockResolvedValue({ ...fixture, performance: {
        ...fixture.performance, refreshPending: true, canRetry: true,
        windows: [
          windowResult(1, { status: 'missing_prices', pricedCount: 0, missingPriceCount: 2 }),
          ...([5, 10] as const).map((horizon) => windowResult(horizon, { status: 'waiting_for_trading_days', reason: 'awaiting_session_close', dueCount: 0, pricedCount: 0 })),
        ],
      } });
      const { unmount } = render(<ScreeningRunScorecard runId="run-a" language="zh" />);
      await act(async () => {});
      expect(screen.getByText('正在补查已到期的行情。')).toBeVisible();
      expect(screen.queryByRole('button', { name: '刷新成绩单' })).not.toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(8000));
      expect(request).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(24000));
      expect(request).toHaveBeenCalledTimes(2);
      fireEvent.click(screen.getByRole('button', { name: '刷新成绩单' }));
      await act(async () => {});
      expect(request.mock.calls.map(([runId]) => runId)).toEqual(['run-a', 'run-a', 'run-a']);
      unmount();
      await act(async () => vi.advanceTimersByTimeAsync(8000));
      expect(request).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });
});
