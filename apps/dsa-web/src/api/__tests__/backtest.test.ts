import { beforeEach, describe, expect, it, vi } from 'vitest';
import { backtestApi } from '../backtest';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../index', () => ({ default: { get, post } }));

describe('backtestApi', () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
  });

  it('uses a long POST timeout and preserves explicit 1-day scope without force', async () => {
    post.mockResolvedValueOnce({ data: {
      processed: 1, saved: 0, completed: 0, insufficient: 0, errors: 0,
      applied_eval_window_days: 1, waiting_for_trading_days: 1, unusable_anchor_or_calendar: 0,
      diagnostics: { empty_reason: 'waiting_for_trading_days', reason_counts: { window_not_due: 1 } },
    } });

    const result = await backtestApi.run({
      code: 'DEMO', evalWindowDays: 1, analysisDateFrom: '2026-06-08', analysisDateTo: '2026-06-09',
    });

    expect(post.mock.calls).toStrictEqual([['/api/v1/backtest/run', {
      code: 'DEMO', eval_window_days: 1, analysis_date_from: '2026-06-08', analysis_date_to: '2026-06-09',
    }, { timeout: 300_000 }]]);
    expect(result.waitingForTradingDays).toBe(1);
    expect(result.unusableAnchorOrCalendar).toBe(0);
    expect(result.diagnostics).toEqual({ emptyReason: 'waiting_for_trading_days', reasonCounts: { windowNotDue: 1 } });
  });

  it('accepts a successful empty list and rejects a malformed response', async () => {
    get.mockResolvedValueOnce({ data: { total: 0, page: 1, limit: 20, items: [] } })
      .mockResolvedValueOnce({ data: { total: 0, page: 1, limit: 20 } });

    expect(await backtestApi.getResults()).toEqual({ total: 0, page: 1, limit: 20, items: [] });
    expect(get).toHaveBeenCalledWith('/api/v1/backtest/results', { params: { page: 1, limit: 20 } });
    await expect(backtestApi.getResults()).rejects.toThrow('Invalid backtest results response');
  });

  it('keeps a missing summary distinct from a failed summary request', async () => {
    const failure = { response: { status: 500, data: 'Internal error' } };
    get.mockRejectedValueOnce({ response: { status: 404 } }).mockRejectedValueOnce(failure);

    expect(await backtestApi.getOverallPerformance()).toBeNull();
    await expect(backtestApi.getStockPerformance('DEMO')).rejects.toBe(failure);
  });
});
