import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { operatingBookValuationApi, type OperatingBookValuationData } from '../../../api/operatingBookValuation';
import { stockValuationApi, type StockValuation } from '../../../api/stockValuation';
import { StockValuationButton } from '../StockValuation';

vi.mock('../../../api/stockValuation', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../../api/stockValuation')>(), stockValuationApi: { get: vi.fn() },
}));
vi.mock('../../../api/operatingBookValuation', () => ({ operatingBookValuationApi: { get: vi.fn() } }));

const get = vi.mocked(stockValuationApi.get);
const getBook = vi.mocked(operatingBookValuationApi.get);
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

const book: OperatingBookValuationData = {
  symbol: 'NVDA', status: 'available', currency: 'USD', asOf: '2026-12-04T21:35:00Z', priceDate: '2026-12-04',
  warnings: [], metrics: { ...fixture.metrics, bookValue: { value: 9e9, source: 'SEC EDGAR', periodEnd: '2026-10-25' } },
  assumptions: { reserveMonths: 1, cashRealization: 1, percentile: 50, manualMultiple: null },
  valuation: { operatingBook: 8e9, operatingCashReserve: 1e9, excessCash: 1e9, recognizedCash: 1e9,
    selectedMultiple: 4, multipleSource: 'historical', fairValue: 132, upsidePct: 32, low: 105, high: 156 },
  history: { minimum: 8, count: 8, percentiles: { p25: 3, p50: 4, p75: 5 }, samples: Array.from({ length: 8 }, (_, index) => ({
    fiscalEnd: `2025-${String(index + 1).padStart(2, '0')}-03`,
    filedAt: `2025-${String(index + 1).padStart(2, '0')}-10T15:00:00Z`, quoteDate: `2025-${String(index + 1).padStart(2, '0')}-10`,
    adjustedPb: 3 + index / 10, secUrl: `https://www.sec.gov/Archives/${index}`, priceUrl: 'https://finance.yahoo.com/quote/NVDA/history/',
  })) },
};

function open(language: 'zh' | 'en' = 'zh') {
  render(<StockValuationButton stockCode="NVDA" stockName="NVIDIA" language={language} />);
  const opener = screen.getByRole('button', { name: language === 'zh' ? '公允估值' : 'Fair value' });
  expect(get).not.toHaveBeenCalled();
  fireEvent.click(opener);
  return { opener, drawer: within(screen.getByRole('dialog', { name: /NVDA/ })) };
}

describe('Stock valuation drawer', () => {
  beforeEach(() => { get.mockReset(); getBook.mockReset(); });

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

  it('loads operating book history only on tab activation and preserves the existing DCF state', async () => {
    get.mockResolvedValue(fixture);
    getBook.mockResolvedValue(book);
    const { drawer } = open();
    await drawer.findByTestId('stock-valuation-fair');
    const dcf = drawer.getByRole('tab', { name: '现金流折现（DCF）' });
    const pb = drawer.getByRole('tab', { name: '周期调整 P/B' });
    expect(dcf).toHaveAttribute('aria-selected', 'true');
    expect(getBook).not.toHaveBeenCalled();
    fireEvent.change(drawer.getByLabelText('预测年限'), { target: { value: '10' } });

    dcf.focus();
    fireEvent.keyDown(dcf, { key: 'ArrowRight' });
    expect(pb).toHaveFocus();
    expect(getBook).not.toHaveBeenCalled();
    fireEvent.click(pb);
    expect(getBook).toHaveBeenCalledExactlyOnceWith('NVDA', {}, expect.any(AbortSignal));
    const panel = within(drawer.getByRole('tabpanel', { name: '周期调整 P/B' }));
    expect(await panel.findByTestId('stock-operating-book-fair')).toHaveTextContent('US$132.00');
    expect(panel.getByTestId('stock-operating-book-fair')).toHaveTextContent('+32%');
    expect(panel.getByTestId('stock-operating-book-multiple')).toHaveTextContent('历史 P50');
    expect(panel.getByTestId('stock-operating-book-low')).toHaveTextContent('US$105.00');
    expect(panel.getByTestId('stock-operating-book-high')).toHaveTextContent('US$156.00');
    expect(panel.getByTestId('stock-operating-book-sample-count')).toHaveTextContent('8 个财季样本');
    expect(panel.getByTestId('stock-operating-book-operating-book')).toHaveTextContent('US$80亿');
    fireEvent.click(panel.getByText('采用的历史样本'));
    expect(panel.getAllByRole('link', { name: '财报原文' })[0]).toHaveAttribute('href', 'https://www.sec.gov/Archives/0');
    expect(panel.getAllByRole('link', { name: '收盘行情来源' })).toHaveLength(8);
    fireEvent.click(dcf);
    expect(drawer.getByLabelText('预测年限')).toHaveValue('10');
    fireEvent.click(pb);
    expect(get).toHaveBeenCalledTimes(1);
    expect(getBook).toHaveBeenCalledTimes(1);
  });

  it('permits a positive manual multiple with thin history and never shows synthetic historical bounds', async () => {
    const thin: OperatingBookValuationData = { ...book, status: 'partial', reason: 'insufficient_history',
      history: { ...book.history, count: 2, samples: book.history.samples.slice(0, 2), reason: 'insufficient_filing_history' },
      valuation: { ...book.valuation, selectedMultiple: null, multipleSource: null, fairValue: null, upsidePct: null },
    };
    const manual: OperatingBookValuationData = { ...thin, status: 'available', reason: null,
      assumptions: { reserveMonths: 0, cashRealization: 0, percentile: 50, manualMultiple: 3.5 },
      valuation: { ...thin.valuation, selectedMultiple: 3.5, multipleSource: 'manual', fairValue: 98, recognizedCash: 0, upsidePct: -2 },
    };
    get.mockResolvedValue(fixture);
    getBook.mockResolvedValueOnce(thin).mockResolvedValueOnce(manual).mockResolvedValueOnce(thin);
    const { drawer } = open('en');
    fireEvent.click(drawer.getByRole('tab', { name: 'Cycle-adjusted P/B' }));
    const panel = within(drawer.getByRole('tabpanel', { name: 'Cycle-adjusted P/B' }));
    expect(await panel.findByText(/2 fiscal quarters used. 8 are required/)).toBeVisible();
    expect(panel.queryByTestId('stock-operating-book-low')).not.toBeInTheDocument();
    expect(panel.getByTestId('stock-operating-book-fair')).toHaveTextContent('Data unavailable');
    fireEvent.change(panel.getByLabelText('Target multiple'), { target: { value: 'manual' } });
    const multiple = panel.getByLabelText('Manual multiple (×)');
    fireEvent.change(multiple, { target: { value: '0' } });
    const calculate = panel.getByRole('button', { name: 'Calculate P/B value' });
    expect(calculate).toBeDisabled();
    fireEvent.change(multiple, { target: { value: '3.5' } });
    fireEvent.change(panel.getByLabelText('Operating cash reserve (months)'), { target: { value: '0' } });
    fireEvent.change(panel.getByLabelText('Excess cash realization (%)'), { target: { value: '0' } });
    expect(getBook).toHaveBeenCalledTimes(1);
    fireEvent.click(calculate);
    expect(getBook).toHaveBeenLastCalledWith('NVDA', { percentile: 50, reserveMonths: 0, cashRealization: 0, manualMultiple: 3.5 }, expect.any(AbortSignal));
    await waitFor(() => expect(panel.getByTestId('stock-operating-book-fair')).toHaveTextContent('$98.00'));
    expect(panel.getByTestId('stock-operating-book-multiple')).toHaveTextContent('Manual multiple');
    expect(panel.getByTestId('stock-operating-book-recognized-cash')).toHaveTextContent('$0');
    expect(panel.queryByTestId('stock-operating-book-low')).not.toBeInTheDocument();
    fireEvent.click(panel.getByRole('button', { name: 'Restore P/B defaults' }));
    expect(getBook).toHaveBeenLastCalledWith('NVDA', {}, expect.any(AbortSignal));
  });

  it('lets the reader retry pending historical prices from an otherwise loaded partial result', async () => {
    get.mockResolvedValue(fixture);
    getBook.mockResolvedValueOnce({ ...book, status: 'partial', reason: 'insufficient_history',
      history: { count: 0, minimum: 8, percentiles: {}, samples: [], reason: 'price_provider_pending' }, valuation: {},
    }).mockResolvedValueOnce(book);
    const { drawer } = open();
    fireEvent.click(drawer.getByRole('tab', { name: '周期调整 P/B' }));
    const panel = within(drawer.getByRole('tabpanel', { name: '周期调整 P/B' }));
    expect(await panel.findByText(/正在准备历史收盘行情/)).toBeVisible();
    expect(getBook).toHaveBeenCalledTimes(1);
    fireEvent.click(panel.getByRole('button', { name: '重试' }));
    await waitFor(() => expect(panel.getByTestId('stock-operating-book-fair')).toHaveTextContent('US$132.00'));
    expect(getBook).toHaveBeenCalledTimes(2);
  });
});
