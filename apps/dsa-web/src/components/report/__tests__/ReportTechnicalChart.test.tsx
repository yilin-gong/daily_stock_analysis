import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { historyApi } from '../../../api/history';
import type { ReportMeta } from '../../../types/analysis';
import type { StockTechnicalChartData, StockTechnicalChartLoadPhase } from '../../../types/stockTechnicalChart';
import { ReportTechnicalChart } from '../ReportTechnicalChart';

vi.mock('../../../api/history', () => ({ historyApi: { getTechnicalChart: vi.fn() } }));
vi.mock('../StockTechnicalPanel', () => ({
  StockTechnicalPanel: ({ data, phase }: { data: StockTechnicalChartData | null; phase: StockTechnicalChartLoadPhase }) => (
    <output>{phase === 'ready' ? `${data?.reportId} ${data?.market} ${data?.bars[0]?.close}` : phase}</output>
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
