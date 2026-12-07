import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { stocksApi, type AnalystPriceTargets } from '../../../api/stocks';
import { ReportAnalystTargets } from '../ReportAnalystTargets';

const ready: AnalystPriceTargets = {
  stock_code: 'NVDA', status: 'ready', source: 'yfinance', source_url: 'https://finance.yahoo.com/quote/NVDA/analysis/',
  fetched_at: '2026-12-04T22:00:00Z', checked_at: '2026-12-04T22:00:00Z', provider_as_of: null, currency: 'USD', mean: 160, median: null,
  low: null, high: null, analyst_count: null, refresh_pending: false,
};
afterEach(() => vi.restoreAllMocks());

describe('Report analyst price targets', () => {
  it('fetches on demand and preserves source coverage and timestamps', async () => {
    const fetchTargets = vi.spyOn(stocksApi, 'analystPriceTargets').mockResolvedValue(ready);
    render(<ReportAnalystTargets symbol="NVDA" language="zh" />);
    expect(fetchTargets).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '分析师目标价' }));
    expect(await screen.findByText('160.00')).toBeVisible();
    expect(screen.getByRole('link')).toHaveAttribute('href', ready.source_url);
    expect(screen.queryByText('最低')).not.toBeInTheDocument();
    expect(screen.queryByText(/来源更新日期/)).not.toBeInTheDocument();
    expect(screen.getByText(/数据获取日期/)).toBeVisible();
  });
  it('withholds a snapshot for another stock', async () => {
    vi.spyOn(stocksApi, 'analystPriceTargets').mockResolvedValue({ ...ready, stock_code: 'AAPL' });
    render(<ReportAnalystTargets symbol="NVDA" language="zh" />);
    fireEvent.click(screen.getByRole('button', { name: '分析师目标价' }));
    expect(await screen.findByText('数据源暂未提供可核实的目标价。')).toBeVisible();
    expect(screen.queryByText('160.00')).not.toBeInTheDocument();
  });
});
