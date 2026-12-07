import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { stockValuationApi, type StockValuation } from '../../../api/stockValuation';
import { StockValuationButton } from '../StockValuation';

vi.mock('../../../api/stockValuation', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../../api/stockValuation')>(), stockValuationApi: { get: vi.fn() },
}));

const get = vi.mocked(stockValuationApi.get);
const defaults = { wacc: 0.10, revenueGrowth: 0.08, capexPct: 0.05, terminalGrowth: 0.025, exitNetDebt: null };
const base: StockValuation['models'][number] = {
  years: 5, driver: 'revenue', terminalMethod: 'ev_ebitda', status: 'available', fairValue: 125, exitPrice: 230,
  impliedUpsidePct: 25, sensitivityLow: 91, sensitivityHigh: 150, warnings: ['preferred_equity_assumed_zero'],
};
const fixture: StockValuation = {
  symbol: 'NVDA', status: 'available', currency: 'USD', asOf: '2026-12-04T21:35:00Z', priceDate: '2026-12-04',
  warnings: ['stale_financial_period'],
  metrics: { price: { value: 100, source: 'Yahoo Finance', url: 'https://finance.yahoo.com/quote/NVDA/', periodEnd: '2026-12-04' },
    revenue: { value: 2e11, source: 'SEC EDGAR', url: 'https://www.sec.gov/a', sourceUrls: ['https://www.sec.gov/a', 'https://www.sec.gov/b', 'javascript:alert(1)'],
      periodEnd: '2026-10-25', knownBy: '2026-11-18T23:45:00Z', basis: 'Trailing four verified fiscal quarters' },
    revenueGrowthYoy: { value: 0.25, source: 'SEC EDGAR' },
  },
  multiples: { priceToSales: 11, priceToEarnings: null, priceToBook: 4, evToEbit: 8, evToEbitda: 7.5, evToRevenue: 9 },
  assumptions: defaults, defaultAssumptions: defaults, assumptionSources: { wacc: 'model_default', capexPct: 'ttm_ratio' },
  models: [base, { ...base, years: 10, fairValue: 165, exitPrice: 340, impliedUpsidePct: 65 },
    { ...base, years: 10, driver: 'ebitda', fairValue: 178, impliedUpsidePct: 78 },
    { ...base, years: 10, driver: 'ebitda', terminalMethod: 'perpetual_growth', status: 'unavailable', reason: 'invalid_terminal_spread', fairValue: null, exitPrice: null }],
};

function open(language: 'zh' | 'en' = 'zh') {
  render(<StockValuationButton stockCode="NVDA" stockName="NVIDIA" language={language} />);
  const opener = screen.getByRole('button', { name: language === 'zh' ? '公允估值' : 'Fair value' });
  expect(get).not.toHaveBeenCalled();
  fireEvent.click(opener);
  return { opener, drawer: within(screen.getByRole('dialog', { name: /NVDA/ })) };
}

describe('Stock valuation drawer', () => {
  beforeEach(() => get.mockReset());

  it('loads on click and distinguishes the quote, present value, terminal estimate, multiples and sources', async () => {
    get.mockResolvedValue(fixture);
    const { drawer, opener } = open();
    expect(get).toHaveBeenCalledExactlyOnceWith('NVDA', {}, expect.any(AbortSignal));
    const fair = await drawer.findByTestId('stock-valuation-fair');
    expect(fair).toHaveTextContent('US$125.00');
    expect(fair).toHaveTextContent('+25%');
    const quote = drawer.getByTestId('stock-valuation-quote');
    expect(quote).toHaveTextContent('US$100.00');
    expect(quote.querySelector('time')).toHaveAttribute('datetime', '2026-12-04');
    expect(drawer.getByTestId('stock-valuation-exit')).toHaveTextContent('第 5 年退出价US$230.00');
    expect(drawer.getByTestId('stock-valuation-sensitivity')).toHaveTextContent('US$91.00');
    expect(within(drawer.getByRole('region', { name: '估值倍数' })).getByText('7.5×')).toBeVisible();
    expect(within(drawer.getByRole('region', { name: '估值倍数' })).getByText('暂无可用数据')).toBeInTheDocument();
    fireEvent.click(drawer.getByText('输入数据与来源'));
    expect(drawer.getByRole('link', { name: '来源 2' })).toHaveAttribute('href', 'https://www.sec.gov/b');
    expect(drawer.getByText('四个可核实的连续财季')).toBeInTheDocument();
    expect(drawer.getByText('最近可核实的财务期间已超过约六个月。')).toBeInTheDocument();
    expect(drawer.queryByRole('link', { name: '来源 3' })).not.toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('switches locally between models and sends only explicit valid percent changes', async () => {
    get.mockResolvedValueOnce(fixture).mockResolvedValueOnce({ ...fixture, assumptions: { ...defaults, wacc: 0.12 } }).mockResolvedValueOnce(fixture);
    const { drawer } = open();
    await drawer.findByTestId('stock-valuation-fair');
    fireEvent.change(drawer.getByLabelText('预测年限'), { target: { value: '10' } });
    expect(drawer.getByTestId('stock-valuation-exit')).toHaveTextContent('第 10 年退出价US$340.00');
    fireEvent.change(drawer.getByLabelText('预测基础'), { target: { value: 'ebitda' } });
    expect(drawer.getByTestId('stock-valuation-fair')).toHaveTextContent('US$178.00');
    fireEvent.change(drawer.getByLabelText('终值方法'), { target: { value: 'perpetual_growth' } });
    expect(drawer.getByText(/永续增长率必须低于折现率/)).toBeVisible();
    expect(drawer.getByTestId('stock-valuation-fair')).not.toHaveTextContent('US$178.00');
    expect(get).toHaveBeenCalledTimes(1);

    fireEvent.click(drawer.getByText('调整估值假设'));
    const wacc = drawer.getByRole('spinbutton', { name: '折现率（WACC） (%)' });
    fireEvent.change(wacc, { target: { value: '0' } });
    expect(wacc).toHaveAttribute('aria-invalid', 'true');
    expect(drawer.getByRole('button', { name: '计算估值' })).toBeDisabled();
    fireEvent.change(wacc, { target: { value: '12' } });
    expect(get).toHaveBeenCalledTimes(1);
    fireEvent.click(drawer.getByRole('button', { name: '计算估值' }));
    expect(get).toHaveBeenLastCalledWith('NVDA', { wacc: 0.12 }, expect.any(AbortSignal));
    const reset = drawer.getByRole('button', { name: '恢复默认' });
    await waitFor(() => expect(reset).toBeEnabled());
    fireEvent.click(reset);
    expect(get).toHaveBeenLastCalledWith('NVDA', {}, expect.any(AbortSignal));
  });

  it('rejects data for another symbol and aborts a closed drawer request', async () => {
    let resolve: (data: StockValuation) => void = () => {};
    get.mockResolvedValueOnce({ ...fixture, symbol: 'MSFT' }).mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    const { drawer } = open('en');
    expect(await drawer.findByRole('alert')).toHaveTextContent('Unable to read valuation data.');
    fireEvent.click(drawer.getByRole('button', { name: 'Retry' }));
    const signal = get.mock.calls[1][2];
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(signal.aborted).toBe(true);
    await act(async () => resolve(fixture));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('keeps a verified quote and multiples visible when the data cannot support a company DCF', async () => {
    get.mockResolvedValue({ ...fixture, status: 'partial', reason: 'financial_company_dcf_unsupported', models: [], multiples: { priceToBook: 3.15 } });
    const { drawer } = open();
    expect(await drawer.findByText(/金融机构的资本结构不同/)).toBeVisible();
    expect(drawer.getByTestId('stock-valuation-quote')).toHaveTextContent('US$100.00');
    expect(drawer.getByTestId('stock-valuation-fair')).toHaveTextContent('暂无可用数据');
    expect(drawer.getByText('3.15×')).toBeVisible();
    expect(drawer.queryByRole('combobox', { name: '预测基础' })).not.toBeInTheDocument();
  });
});
