import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { historyApi } from '../../../api/history';
import type { ReportMeta } from '../../../types/analysis';
import type { StockTechnicalChartData } from '../../../types/stockTechnicalChart';
import { ReportTechnicalChart } from '../ReportTechnicalChart';
import type { StockTechnicalPanelProps } from '../StockTechnicalPanel';

vi.mock('../../../api/history', () => ({ historyApi: { getTechnicalChart: vi.fn() } }));
vi.mock('../StockTechnicalPanel', async (importOriginal) => ({
  ...await importOriginal<typeof import('../StockTechnicalPanel')>(),
  StockTechnicalPanel: ({ data, phase, onRetry }: Pick<StockTechnicalPanelProps, 'data' | 'phase' | 'onRetry'>) => (
    <>
      <output>{phase === 'ready' ? `${data?.reportId} ${data?.market} ${data?.bars[0]?.close}` : phase}</output>
      {phase === 'error' || (phase === 'ready' && data?.status !== 'available') ? (
        <button type="button" onClick={onRetry}>重试</button>
      ) : null}
    </>
  ),
}));

const meta: ReportMeta = {
  id: 71,
  queryId: 'synthetic-report',
  stockCode: 'AAPL',
  stockName: 'Synthetic stock',
  reportType: 'detailed',
  createdAt: '2026-11-04T16:32:00-05:00',
  marketPhaseSummary: { market: 'us', phase: 'postmarket', effectiveDailyBarDate: '2026-11-04', warnings: [] },
};

const data: StockTechnicalChartData = {
  reportId: 71,
  stockCode: 'AAPL',
  market: 'us',
  reportAt: meta.createdAt,
  asOfSession: '2026-11-04',
  status: 'available',
  reason: null,
  source: 'test',
  priceBasis: 'unadjusted',
  dataMode: 'report_snapshot',
  bars: [{
    date: '2026-11-04', open: 98, high: 101, low: 97, close: 100, volume: 1000,
    supertrend: null, direction: null, directionChange: null,
    aiScore: null, aiLabel: null, aiTrendStart: null, aiSignal: null,
  }],
  indicators: { supertrend: {
    length: 10, factor: 2.5, neighbors: 3, dataPoints: 10, priceLength: 20, predictionLength: 100, movingAverage: 'WMA',
  } },
};

const getTechnicalChart = vi.mocked(historyApi.getTechnicalChart);

function chartWithFullWindow(overrides: Partial<StockTechnicalChartData> = {}): StockTechnicalChartData {
  const session = overrides.asOfSession ?? data.asOfSession;
  const anchor = new Date(`${session}T00:00:00Z`);
  const bars = [];
  while (bars.length < 60) {
    const weekday = anchor.getUTCDay();
    if (weekday > 0 && weekday < 6) bars.unshift({ ...data.bars[0], date: anchor.toISOString().slice(0, 10) });
    anchor.setUTCDate(anchor.getUTCDate() - 1);
  }
  return { ...data, bars, ...overrides };
}

function openChart() {
  fireEvent.click(screen.getByRole('button', { name: 'K线图' }));
  return within(screen.getByRole('dialog'));
}

function closeChart() {
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭抽屉' }));
}

describe('ReportTechnicalChart', () => {
  beforeEach(() => getTechnicalChart.mockReset());

  it.each([
    { reportId: 72 },
    { stockCode: 'TSLA' },
    { market: 'hk' },
    { asOfSession: '2026-11-05' },
    { bars: [{ ...data.bars[0], date: '2026-11-05' }] },
  ])('rejects chart responses outside the selected report identity or date: %o', async (override) => {
    getTechnicalChart.mockResolvedValueOnce({ ...data, ...override });
    render(<ReportTechnicalChart meta={meta} />);

    fireEvent.click(screen.getByRole('button', { name: 'K线图' }));
    const dialog = screen.getByRole('dialog', { name: 'K线图 · AAPL' });
    expect(await within(dialog).findByText('error')).toBeInTheDocument();
    expect(getTechnicalChart).toHaveBeenCalledWith(71, { signal: expect.any(AbortSignal) });
  });

  it('reopens a verified complete chart in the same mounted report without fetching again', async () => {
    getTechnicalChart.mockResolvedValueOnce(chartWithFullWindow());
    render(<ReportTechnicalChart meta={meta} />);
    expect(getTechnicalChart).not.toHaveBeenCalled();

    expect(await openChart().findByText('71 us 100')).toBeInTheDocument();
    closeChart();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    expect(openChart().getByText('71 us 100')).toBeInTheDocument();
    expect(getTechnicalChart).toHaveBeenCalledTimes(1);
  });

  it('restores focus to the chart trigger after an activation that did not move focus', async () => {
    getTechnicalChart.mockResolvedValueOnce(chartWithFullWindow());
    render(<><button type="button">Previous action</button><ReportTechnicalChart meta={meta} /></>);
    screen.getByRole('button', { name: 'Previous action' }).focus();
    const opener = screen.getByRole('button', { name: 'K线图' });

    expect(await openChart().findByText('71 us 100')).toBeInTheDocument();
    closeChart();

    expect(opener).toHaveFocus();
    expect(opener).toHaveAttribute('aria-expanded', 'false');
  });

  it.each([
    ['mismatched identity', chartWithFullWindow({ reportId: 72 }), 'error'],
    ['awaiting provider', { ...data, status: 'unavailable', reason: 'provider_pending', bars: [] }, '71 us undefined'],
    ['partial history', { ...data, status: 'partial', reason: 'insufficient_history' }, '71 us 100'],
    ['success with too few bars', data, '71 us 100'],
    ['older end date', chartWithFullWindow({ asOfSession: '2026-11-03' }), '71 us 100'],
    ['duplicate bars', { ...chartWithFullWindow(), bars: Array(60).fill(data.bars[0]) }, '71 us 100'],
  ] satisfies [string, StockTechnicalChartData, string][])(
    'does not retain %s after closing', async (_scenario, response, display) => {
      getTechnicalChart.mockResolvedValueOnce(response).mockResolvedValueOnce(chartWithFullWindow());
      render(<ReportTechnicalChart meta={meta} />);

      expect(await openChart().findByText(display)).toBeInTheDocument();
      closeChart();
      expect(await openChart().findByText('71 us 100')).toBeInTheDocument();
      expect(getTechnicalChart).toHaveBeenCalledTimes(2);
      closeChart();
      expect(openChart().getByText('71 us 100')).toBeInTheDocument();
      expect(getTechnicalChart).toHaveBeenCalledTimes(2);
    },
  );

  it('allows a manual retry after a failed or pending response', async () => {
    getTechnicalChart.mockRejectedValueOnce(new Error('synthetic request failure'))
      .mockResolvedValueOnce({ ...data, status: 'unavailable', reason: 'provider_pending', bars: [] })
      .mockResolvedValueOnce(chartWithFullWindow());
    render(<ReportTechnicalChart meta={meta} />);
    const dialog = openChart();

    expect(await dialog.findByText('error')).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '重试' }));
    expect(await dialog.findByText('71 us undefined')).toBeInTheDocument();
    fireEvent.click(dialog.getByRole('button', { name: '重试' }));
    expect(await dialog.findByText('71 us 100')).toBeInTheDocument();
    expect(getTechnicalChart).toHaveBeenCalledTimes(3);
  });

  it('does not reuse completed chart data after the report ID changes or the report unmounts', async () => {
    getTechnicalChart.mockResolvedValueOnce(chartWithFullWindow())
      .mockResolvedValueOnce(chartWithFullWindow({ reportId: 72 }))
      .mockResolvedValueOnce(chartWithFullWindow());
    const report = render(<ReportTechnicalChart meta={meta} />);
    expect(await openChart().findByText('71 us 100')).toBeInTheDocument();
    closeChart();

    report.rerender(<ReportTechnicalChart meta={{ ...meta, id: 72 }} />);
    expect(await openChart().findByText('72 us 100')).toBeInTheDocument();
    report.unmount();

    render(<ReportTechnicalChart meta={meta} />);
    expect(await openChart().findByText('71 us 100')).toBeInTheDocument();
    expect(getTechnicalChart.mock.calls.map(([recordId]) => recordId)).toEqual([71, 72, 71]);
  });

  it('aborts an old chart while switching to a newer report for the same ticker', async () => {
    let resolveOld: (value: StockTechnicalChartData) => void = () => {};
    getTechnicalChart.mockImplementationOnce(() => new Promise((resolve) => { resolveOld = resolve; }));
    getTechnicalChart.mockResolvedValueOnce({ ...data, reportId: 72, bars: [{ ...data.bars[0], close: 101 }] });
    const { rerender } = render(<ReportTechnicalChart meta={meta} />);

    fireEvent.click(screen.getByRole('button', { name: 'K线图' }));
    expect(within(screen.getByRole('dialog')).getByText('loading')).toBeInTheDocument();
    const oldSignal = getTechnicalChart.mock.calls[0][1]?.signal;
    rerender(<ReportTechnicalChart meta={{ ...meta, id: 72 }} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(oldSignal?.aborted).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: 'K线图' }));
    expect(await within(screen.getByRole('dialog')).findByText('72 us 101')).toBeInTheDocument();
    await act(async () => resolveOld(data));
    expect(screen.queryByText('71 us 100')).not.toBeInTheDocument();
    expect(screen.getByText('72 us 101')).toBeInTheDocument();
  });

  it.each([
    { id: undefined },
    { assetType: 'index' as const },
    { stockCode: 'MARKET', reportType: 'market_review' as const },
  ])('omits chart controls for unsaved or non-stock reports: %o', (override) => {
    render(<ReportTechnicalChart meta={{ ...meta, ...override }} />);
    expect(screen.queryByRole('button', { name: 'K线图' })).not.toBeInTheDocument();
    expect(getTechnicalChart).not.toHaveBeenCalled();
  });
});
