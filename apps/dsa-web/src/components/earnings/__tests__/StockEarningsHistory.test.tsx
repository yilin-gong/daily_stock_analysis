import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { stockEarningsApi, type EarningsFiling, type EarningsQuarter, type StockEarningsCall, type StockEarningsHistory } from '../../../api/stockEarnings';
import type { ReportMeta } from '../../../types/analysis';
import { ReportOverview } from '../../report/ReportOverview';
import { StockEarningsHistoryReportButton } from '../StockEarningsHistory';

vi.mock('../../../api/stockEarnings', async (original) => ({
  ...await original<typeof import('../../../api/stockEarnings')>(),
  stockEarningsApi: { getHistory: vi.fn(), getCall: vi.fn() },
}));

const CLOCK = '2026-12-05T18:00:00Z';
const FIRST = '2026-09-30';
const SECOND = '2026-06-30';
const FILING = 'https://www.sec.gov/Archives/edgar/data/1/1/first.htm';
const OLD_FILING = 'https://www.sec.gov/Archives/edgar/data/1/2/second.htm';
const CALL = 'https://investor.nvidia.com/events-and-presentations/source';
const EVENT = 'https://investor.nvidia.com/events-and-presentations/date';
const ISSUER_RELEASE = 'https://investor.nvidia.com/news/verified-earnings-release';
const releaseFiling: EarningsFiling = {
  sourceKind: 'issuer_release', accession: null, form: 'Earnings release', filed: '2026-11-20', acceptedAt: null,
  publishedAt: '2026-11-20T21:30:00Z', knownBy: '2026-11-20T21:30:00Z', sourceLabel: 'NVIDIA Investor Relations', url: ISSUER_RELEASE,
};
const first: EarningsQuarter = {
  periodStart: '2026-07-01', periodEnd: FIRST, fiscalYear: 2027, fiscalQuarter: 3, currency: 'USD',
  filing: { accession: 'first', form: '10-Q', filed: '2026-11-27', acceptedAt: '2026-11-25T20:10:00Z', url: FILING },
  metrics: { revenue: 10e9, netIncome: 2e9, dilutedEps: 2.15, operatingCashFlow: 1e9, grossMarginPct: 36 },
  metricMethods: { operatingCashFlow: 'ytd_difference' },
  comparisons: {
    qoq: { grossMarginPct: { previous: 33, current: 36, delta: 3, changePct: null, turn: null, previousPeriodEnd: SECOND } },
    yoy: {
      revenue: { previous: 8e9, current: 10e9, delta: 2e9, changePct: 25, turn: null, previousPeriodEnd: '2025-09-30' },
      netIncome: { previous: -1e9, current: 2e9, delta: 3e9, changePct: null, turn: 'loss_to_profit', previousPeriodEnd: '2025-09-30' },
      dilutedEps: { previous: 1, current: 2.15, delta: 1.15, changePct: 115, turn: null, previousPeriodEnd: '2025-09-30' },
    },
  },
};
const second: EarningsQuarter = {
  ...first, periodStart: '2026-04-01', periodEnd: SECOND, fiscalQuarter: 2, metrics: { revenue: 8e9 }, comparisons: {},
  filing: { accession: 'second', form: '10-Q', filed: '2026-08-03', acceptedAt: '2026-08-03T18:00:00Z', url: OLD_FILING },
};
const current = (patch: Partial<StockEarningsHistory> = {}): StockEarningsHistory => ({
  symbol: 'NVDA', reportId: null, asOf: CLOCK, status: 'available', reason: null, source: 'sec_edgar',
  quarters: [{ ...first, metricFilings: { operatingCashFlow: [first.filing, second.filing], netIncome: [second.filing] } }, second],
  ...patch,
});
const call = (patch: Partial<StockEarningsCall> = {}): StockEarningsCall => ({
  symbol: 'NVDA', reportId: null, asOf: CLOCK, periodEnd: FIRST, status: 'available', reason: null,
  callDate: '2026-11-20', callAt: '2026-11-20T22:00:00Z', callDateSourceUrl: EVENT,
  publishedAt: '2026-11-20T23:00:00Z', sourceKind: 'full_transcript', sourceUrl: CALL, sourceLabel: 'NVIDIA IR',
  summary: [
    { category: 'management', speaker: 'CFO', text: 'Reported revenue of $10 billion.', textZh: '申报营收 100 亿美元。', format: 'fact' },
    { category: 'guidance', text: 'We expect next-quarter revenue to be $11 billion.', format: 'excerpt' },
    { category: 'qa', text: 'A question about capacity.', format: 'excerpt' },
  ], ...patch,
});
const historyClient = vi.mocked(stockEarningsApi.getHistory);
const callClient = vi.mocked(stockEarningsApi.getCall);

function open(language: 'zh' | 'en' = 'zh') {
  render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NVDA' }} stockName="NVIDIA" language={language} />);
  const opener = screen.getByRole('button', { name: language === 'zh' ? '历史财报' : 'Earnings history' });
  opener.focus();
  fireEvent.click(opener);
  return opener;
}

function showCall() {
  fireEvent.click(screen.getByRole('button', { name: '查看电话会摘要' }));
  return within(screen.getByTestId('stock-earnings-call'));
}

describe('Stock earnings history', () => {
  beforeEach(() => {
    historyClient.mockReset();
    callClient.mockReset();
  });

  it('refreshes live estimates in place and stops once the lookup completes', async () => {
    vi.useFakeTimers();
    try {
      let historyReads = 0;
      let forecastReads = 0;
      historyClient.mockImplementation(async (_symbol, _id, _signal, options) => options?.includeForward
        ? current({ forwardEstimates: [], forwardEstimatesPending: forecastReads++ === 0 })
        : current({ expectationsPending: historyReads++ === 0 }));
      open();
      await act(async () => {});
      expect(screen.queryByText('正在获取分析师预期，图表会自动更新。')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('radio', { name: '分析师预期 vs 实际' }));
      expect(screen.getByText('正在获取分析师预期，图表会自动更新。')).toBeVisible();
      await act(async () => {});
      expect(screen.getByText('正在核对未来财季预估。')).toBeVisible();
      const quarter = screen.getByLabelText('财季');
      const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
      try {
        await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
        expect(historyReads).toBe(1);
        expect(forecastReads).toBe(1);
      } finally {
        visibility.mockRestore();
      }
      await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
      expect(screen.getByLabelText('财季')).toBe(quarter);
      expect(screen.queryByText('正在获取分析师预期，图表会自动更新。')).toBeNull();
      expect(screen.queryByText('正在核对未来财季预估。')).toBeNull();
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
      expect(historyReads).toBe(2);
      expect(forecastReads).toBe(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('loads two independently sourced upcoming quarters only upon entering the live analyst view', async () => {
    const revenueSource = 'https://finance.yahoo.com/quote/NVDA/analysis/';
    const epsSource = 'https://www.alphavantage.co/documentation/#earnings-estimates';
    const estimate = { estimate: 12e9, basis: 'provider_comparable' as const, currency: 'USD',
      sourceLabel: 'Yahoo Finance', sourceUrl: revenueSource, knownBy: CLOCK, analystCount: 17,
      estimateLow: 11e9, estimateHigh: 13e9, revisionCounts: { '7': { up: 99, down: 99 } } };
    historyClient.mockImplementation(async (_symbol, _id, _signal, options) => options?.includeForward ? current({ forwardEstimates: [
      { periodEnd: '2027-06-30', estimates: { revenue: estimate } },
      { periodEnd: '2027-03-31', periodEndBasis: 'provider', estimates: {
        revenue: { ...estimate, estimate: 14e9, analystCount: null },
        eps: { ...estimate, estimate: 0.71, knownBy: '2026-12-05T18:00:01Z' },
      } },
      { periodEnd: '2026-12-31', periodEndBasis: 'verified', fiscalYear: 2027, fiscalQuarter: 4, expectedReportDate: '2027-02-28', estimates: {
        revenue: estimate,
        eps: { ...estimate, estimate: 0, basis: 'adjusted', sourceLabel: 'Alpha Vantage', sourceUrl: epsSource, analystCount: 14,
          estimateLow: -0.25, estimateHigh: 0.25, revisionCounts: { '7': { up: 0, down: 2 }, '30': { up: -1, down: 3 } } },
      } },
      { periodEnd: '2026-09-30', estimates: { revenue: estimate } },
      { periodEnd: '2026-11-30', estimates: { revenue: { ...estimate, sourceUrl: 'http://finance.yahoo.com/' } } },
    ] }) : current());
    open();
    expect(await screen.findByLabelText('财季')).toHaveValue(FIRST);
    expect(historyClient).toHaveBeenCalledExactlyOnceWith('NVDA', null, expect.any(AbortSignal));
    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(screen.queryByTestId('stock-earnings-forward-estimates')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('radio', { name: '分析师预期 vs 实际' }));
    const future = await screen.findByTestId('stock-earnings-forward-estimates');
    await within(future).findByRole('link', { name: 'Alpha Vantage' });
    expect(historyClient).toHaveBeenLastCalledWith('NVDA', null, expect.any(AbortSignal), { includeForward: true });
    const rows = [...future.querySelectorAll<HTMLElement>('[data-forward-quarter]')];
    expect(rows.map((row) => row.dataset.forwardQuarter)).toEqual(['2026-12-31', '2027-03-31']);
    const [first, next] = rows.map((row) => within(row));
    expect(first.getByRole('link', { name: 'Yahoo Finance' })).toHaveAttribute('href', revenueSource);
    expect(first.getByRole('link', { name: 'Alpha Vantage' })).toHaveAttribute('href', epsSource);
    expect(first.getByText('17 位分析师')).toBeVisible();
    expect(first.getByText('14 位分析师')).toBeVisible();
    expect(first.getByText('US$0.00')).toBeVisible();
    expect(rows[0].querySelectorAll('[data-estimate-range]')).toHaveLength(2);
    expect(rows[0].querySelector('[data-revision-window="7"]')).toHaveTextContent('7 天内上调 0、下调 2');
    expect(rows[0].querySelectorAll('[data-revision-window]')).toHaveLength(1);
    expect(first.getByText(/预计披露日/).querySelector('time')).toHaveAttribute('datetime', '2027-02-28');
    expect(first.getAllByText(/核实于/)[0].querySelector('time')).toHaveAttribute('datetime', CLOCK);
    expect(next.getByText(/数据源标注的期末/)).toBeVisible();
    expect(next.getByText('暂无预期')).toBeVisible();
    expect(next.queryByText(/位分析师/)).not.toBeInTheDocument();
    expect(rows[1].querySelector('[data-estimate-range]')).not.toBeInTheDocument();
    expect(future.querySelector('[data-earnings-series], [data-chart-outcome]')).not.toBeInTheDocument();
    expect(plot.querySelector('[data-quarter="2026-12-31"]')).not.toBeInTheDocument();
  });

  it('keeps history visible when the forecast fails and retries the forecast independently', async () => {
    let forecastReads = 0;
    historyClient.mockImplementation(async (_symbol, _id, _signal, options) => {
      if (!options?.includeForward) return current();
      forecastReads++;
      if (forecastReads === 1) throw new Error('Forecast request unavailable');
      return current({ forwardEstimates: [] });
    });
    open();
    fireEvent.click(await screen.findByRole('radio', { name: '分析师预期 vs 实际' }));
    const future = within(screen.getByTestId('stock-earnings-forward-estimates'));
    expect(await future.findByRole('alert')).toHaveTextContent('暂无法读取未来财季预估');
    expect(screen.getByLabelText('财季')).toHaveValue(FIRST);
    fireEvent.click(future.getByRole('button', { name: '重试' }));
    expect(await future.findByText('暂无可核实的未来财季分析师预估。')).toBeVisible();
    expect(historyClient.mock.calls.filter(([, , , options]) => !options?.includeForward)).toHaveLength(1);
    expect(forecastReads).toBe(2);
  });

  it('fills live analyst comparisons from the opt-in response without replacing company results', async () => {
    const reference = 'https://finnhub.io/docs/api/earnings-surprises';
    const estimate = { estimate: 8e9, basis: 'provider_comparable' as const, currency: 'USD',
      sourceLabel: 'Finnhub', sourceUrl: reference, knownBy: CLOCK };
    historyClient.mockImplementation(async (_symbol, _id, _signal, options) => options?.includeForward ? current({
      forwardEstimates: [], quarters: [
        { ...first, metrics: { ...first.metrics, revenue: 123e9 }, analystEstimates: { revenue: estimate },
          expectations: { revenue: { ...estimate, actual: 9e9, delta: 1e9, surprisePct: 12.5, outcome: 'beat' } } },
        { ...second, fiscalQuarter: 1, analystEstimates: { revenue: { ...estimate, sourceLabel: 'Wrong fiscal period' } } },
      ],
    }) : current());
    open();
    await screen.findByLabelText('财季');
    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot.querySelector(`[data-quarter="${FIRST}"] [data-earnings-series="actual"]`)).toHaveAttribute('data-value', '10000000000');
    fireEvent.click(screen.getByRole('radio', { name: '分析师预期 vs 实际' }));
    expect(await screen.findByRole('link', { name: 'Finnhub' })).toHaveAttribute('href', reference);
    expect(plot.querySelector(`[data-quarter="${FIRST}"] [data-earnings-series="actual"]`)).toHaveAttribute('data-value', '9000000000');
    expect(plot.querySelector(`[data-quarter="${FIRST}"] [data-earnings-series="estimate"]`)).toHaveAttribute('data-value', '8000000000');
    expect(plot.querySelector(`[data-quarter="${SECOND}"] [data-earnings-series="estimate"]`)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: '公司历季实绩' }));
    expect(plot.querySelector(`[data-quarter="${FIRST}"] [data-earnings-series="actual"]`)).toHaveAttribute('data-value', '10000000000');
    expect(plot.querySelector('[data-earnings-series="estimate"]')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stock-earnings-forward-estimates')).not.toBeInTheDocument();
  });

  it('shows scoped dates, verified comparisons and distinct source filings before fetching the call', async () => {
    historyClient.mockResolvedValue(current());
    callClient.mockResolvedValue(call({ sourceQuality: 'live', sourceObservedAt: CLOCK }));
    const opener = open();
    expect(historyClient).toHaveBeenCalledExactlyOnceWith('NVDA', null, expect.any(AbortSignal));
    const drawer = screen.getByRole('dialog', { name: '历史财报 · NVIDIA (NVDA)' });
    expect(await within(drawer).findByLabelText('财季')).toHaveValue(FIRST);
    expect(within(drawer).getByText(/SEC 申报日期/)).toHaveTextContent('2026-11-27');
    expect(within(drawer).getByText(/财务期间/)).toHaveTextContent('2026-07-01–2026-09-30');
    const table = within(drawer).getByRole('table', { name: '季度财务指标' });
    expect(table).toHaveTextContent('+25%');
    expect(table).toHaveTextContent('扭亏为盈');
    expect(table).toHaveTextContent('+3 百分点');
    expect(table).toHaveTextContent('同财年累计额相减');
    const highlights = within(drawer).getByRole('region', { name: '财务亮点' });
    expect(within(highlights).getAllByRole('listitem').map((row) => row.querySelector('strong')?.textContent?.trim()))
      .toEqual(['净利润', '营收', '毛利率']);
    expect(within(drawer).getByRole('link', { name: '查看 SEC 原始申报 · 10-Q' })).toHaveAttribute('href', FILING);
    fireEvent.click(within(drawer).getByText('查看指标来源'));
    const inputs = within(drawer).getAllByRole('link', { name: '10-Q · 2026-08-03' });
    expect(inputs).toHaveLength(1);
    expect(inputs[0]).toHaveAttribute('href', OLD_FILING);
    expect(callClient).not.toHaveBeenCalled();

    const contents = showCall();
    expect(callClient).toHaveBeenCalledExactlyOnceWith('NVDA', FIRST, null, expect.any(AbortSignal));
    expect(await contents.findByText('申报营收 100 亿美元。')).toBeVisible();
    expect(contents.queryByText(/上次核实/)).not.toBeInTheDocument();
    expect(contents.getByRole('heading', { name: '业绩指引' })).toBeVisible();
    expect(contents.getByRole('heading', { name: '问答' })).toBeVisible();
    expect(contents.getAllByText('原文摘录')).toHaveLength(2);
    expect(contents.getByRole('link', { name: '查看公开原文' })).toHaveAttribute('href', CALL);
    expect(contents.getByRole('link', { name: '电话会日期来源' })).toHaveAttribute('href', EVENT);
    fireEvent.keyDown(drawer, { key: 'Escape' });
    expect(drawer).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('aborts a previous call when the quarter switches and loads the new period only on demand', async () => {
    historyClient.mockResolvedValue(current());
    let finish!: (value: StockEarningsCall) => void;
    callClient.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    const docs = 'https://www.alphavantage.co/documentation/#earnings-transcript';
    callClient.mockResolvedValueOnce(call({ periodEnd: SECOND, status: 'available', reason: 'summary_unavailable', summary: [], sourceUrl: docs }));
    open();
    const picker = await screen.findByLabelText('财季');
    showCall();
    const old = callClient.mock.calls[0][3];
    fireEvent.change(picker, { target: { value: SECOND } });
    expect(old.aborted).toBe(true);
    await act(async () => finish(call()));
    expect(callClient).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('申报营收 100 亿美元。')).not.toBeInTheDocument();
    const contents = showCall();
    expect(callClient).toHaveBeenLastCalledWith('NVDA', SECOND, null, expect.any(AbortSignal));
    expect(await contents.findByText('暂无法从供应商资料核实摘要。')).toBeVisible();
    expect(contents.getByRole('link', { name: '供应商文档' })).toHaveAttribute('href', docs);
    expect(contents.queryByRole('link', { name: '查看公开原文' })).not.toBeInTheDocument();
  });

  it('opens from saved report with its ID and filters future or unverifiable filings by actual acceptance', async () => {
    const asOf = '2026-11-25T21:00:00Z';
    historyClient.mockResolvedValue(current({ asOf, reportId: 9, quarters: [
      { ...first, periodEnd: '2026-10-31', filing: { ...first.filing, acceptedAt: '2026-11-25T22:00:00Z' } },
      { ...second, filing: { ...second.filing, acceptedAt: null } }, first,
    ] }));
    callClient.mockResolvedValue(call({ reportId: 9, asOf, reason: 'not_yet_available_as_of', status: 'unavailable',
      sourceQuality: 'seed_snapshot', sourceObservedAt: CLOCK }));
    const meta: ReportMeta = {
      id: 9, stockCode: 'NVDA', stockName: 'NVIDIA', queryId: 'earnings-test', reportType: 'detailed', createdAt: asOf,
      marketPhaseSummary: { market: 'us', phase: 'postmarket', warnings: [] },
    };
    render(<ReportOverview meta={meta} summary={{ analysisSummary: 'Test analysis', operationAdvice: 'Watch', trendPrediction: 'Flat', sentimentScore: 50 }} />);
    expect(historyClient).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    expect(historyClient).toHaveBeenCalledExactlyOnceWith('NVDA', 9, expect.any(AbortSignal));
    const picker = await screen.findByLabelText('财季');
    expect(within(picker).getAllByRole('option')).toHaveLength(1);
    expect(picker).toHaveValue(FIRST);
    expect(screen.getByText(/报告观测截止/)).toBeVisible();
    const contents = showCall();
    expect(callClient).toHaveBeenLastCalledWith('NVDA', FIRST, 9, expect.any(AbortSignal));
    expect(await contents.findByText('无法核实该材料在报告时点前已发布。')).toBeVisible();
    expect(contents.queryByRole('link')).not.toBeInTheDocument();
    expect(contents.queryByText(/上次核实/)).not.toBeInTheDocument();
  });

  it('dates verified fallback filings and call materials separately from the current observation', async () => {
    const checked = '2026-12-02T16:00:00Z';
    const transcriptChecked = '2026-12-01T21:00:00Z';
    historyClient.mockResolvedValue(current({ status: 'partial', reason: 'stale_source', sourceQuality: 'stale', sourceFetchedAt: checked }));
    callClient.mockResolvedValue(call({ sourceQuality: 'seed_snapshot', sourceObservedAt: transcriptChecked }));
    open();

    const visible = await screen.findByText('暂未能核对最新资料，显示上次核实的 SEC 财报。');
    expect(visible.querySelector('time')).toHaveAttribute('datetime', checked);
    expect(screen.getByRole('link', { name: '查看 SEC 原始申报 · 10-Q' })).toHaveAttribute('href', FILING);
    const contents = showCall();
    const fallback = await contents.findByText('暂未能重新取得电话会材料，显示上次核实的资料。');
    expect(fallback.querySelector('time')).toHaveAttribute('datetime', transcriptChecked);
    expect(contents.getByRole('link', { name: '查看公开原文' })).toHaveAttribute('href', CALL);
    expect(contents.getByText('申报营收 100 亿美元。')).toBeVisible();
  });

  it('allows retry for unavailable provider data without displaying unverified fallback content', async () => {
    historyClient.mockResolvedValueOnce(current({ status: 'unavailable', reason: 'source_unavailable', quarters: [] }));
    historyClient.mockResolvedValueOnce(current());
    callClient.mockResolvedValueOnce(call({ status: 'unavailable', reason: 'transcript_unavailable', sourceUrl: null, summary: [] }));
    callClient.mockResolvedValueOnce(call());
    open();
    expect(await screen.findByText('SEC 财报暂不可用，请稍后重试。')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    await screen.findByLabelText('财季');
    expect(historyClient).toHaveBeenCalledTimes(2);
    const contents = showCall();
    expect(await contents.findByText('此财季暂无可核实的电话会材料。')).toBeVisible();
    expect(contents.queryByRole('link')).not.toBeInTheDocument();
    fireEvent.click(contents.getByRole('button', { name: '重试' }));
    expect(await contents.findByText('申报营收 100 亿美元。')).toBeVisible();
    expect(callClient).toHaveBeenLastCalledWith('NVDA', FIRST, null, expect.any(AbortSignal));
  });

  it('shows an official announcement separately even without normalizable quarters and rejects unsafe sources', async () => {
    historyClient.mockResolvedValue(current({ status: 'unavailable', reason: 'no_verified_quarters', quarters: [], recentAnnouncements: [
      { ...first.filing, form: '8-K', filed: '2026-12-04', acceptedAt: '2026-12-04T18:00:00Z' },
      { ...second.filing, form: '8-K', url: 'javascript:alert(1)' },
    ] }));
    open('en');
    const release = await screen.findByRole('region', { name: 'Recent earnings releases' });
    expect(within(release).getByRole('link')).toHaveAttribute('href', FILING);
    expect(screen.getByText('No verified quarterly filings are available.')).toBeVisible();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(callClient).not.toHaveBeenCalled();
  });

  it('identifies a supplemented metric by source and names missing items for each fiscal quarter', async () => {
    const supplemented = {
      ...first, accountingBasis: 'us_gaap' as const, metrics: { ...first.metrics, grossProfit: 3e9 },
      metricFilings: { grossProfit: [releaseFiling] },
    };
    historyClient.mockResolvedValue(current({ source: 'sec_edgar_and_issuer_ir', status: 'partial', reason: 'incomplete_metrics',
      quarters: [supplemented, second] }));
    open();
    expect(await screen.findByTestId('stock-earnings-disclosure-kind')).toHaveTextContent('SEC 正式申报');
    const table = within(screen.getByRole('table', { name: '季度财务指标' }));
    expect(table.getByRole('rowheader', { name: /毛利润/ })).toHaveTextContent('公司公告补充');
    expect(screen.queryByText('本财季暂未核实')).not.toBeInTheDocument();
    const other = screen.getByText('查看其他财季缺项 (1)');
    fireEvent.click(other);
    expect(other.parentElement).toHaveTextContent('2027 财年 Q2 · 净利润 / 稀释每股收益 / 毛利润 / 经营现金流 / 毛利率');
    fireEvent.click(screen.getByText('查看指标来源'));
    expect(screen.getByRole('link', { name: /查看公司业绩公告/ })).toHaveAttribute('href', ISSUER_RELEASE);
    fireEvent.change(screen.getByLabelText('财季'), { target: { value: SECOND } });
    expect(screen.getByText('本财季暂未核实').parentElement).toHaveTextContent('净利润 / 稀释每股收益 / 毛利润 / 经营现金流 / 毛利率');
    const missing = within(screen.getByRole('row', { name: /经营现金流/ }));
    expect(missing.getByText('该财季暂无经核实的数值')).toBeInTheDocument();
    expect(missing.getAllByText('暂无可比数据')).toHaveLength(2);
  });

  it('labels the original and the restatement source while comparing on the restated sales base', async () => {
    const source = 'https://www.nokia.com/about-us/news/releases/2026/q3-results/';
    historyClient.mockResolvedValue(current({ symbol: 'NOK', source: 'issuer_ir', quarters: [{
      ...first, currency: 'EUR', accountingBasis: 'ifrs', filing: { ...releaseFiling, url: source, sourceLabel: 'Nokia' },
      metrics: { revenue: 5_154_000_000 }, comparisons: { yoy: { revenue: {
        previous: 4_700_000_000, originalPrevious: 4_828_000_000, current: 5_154_000_000, delta: 454_000_000,
        changePct: 454_000_000 / 4_700_000_000 * 100, turn: null, previousPeriodEnd: '2025-09-30', comparisonSourceUrl: source,
      } } },
    }] }));
    render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NOK' }} stockName="Nokia" language="en" />);
    fireEvent.click(screen.getByRole('button', { name: 'Earnings history' }));
    const table = await screen.findByRole('table', { name: 'Quarterly financial metrics' });
    const sales = within(table).getByRole('row', { name: /Revenue/ });
    const highlight = screen.getByRole('region', { name: 'Financial highlights' });
    expect(sales).toHaveTextContent('+9.7%');
    expect(highlight).toHaveTextContent('YoY from €4.7B to €5.15B (+9.7%)');
    for (const section of [sales, highlight]) {
      expect(within(section).getByRole('link', { name: 'Restated in this release. Originally reported €4.828B.' }))
        .toHaveAttribute('href', source);
    }
  });

  it('links a comparison basis disclosed in the current release without calling it a restatement', async () => {
    const reported = first.comparisons?.yoy?.revenue;
    if (!reported) throw new Error('Test fixture must include a comparable revenue observation');
    historyClient.mockResolvedValue(current({ quarters: [{
      ...first, comparisons: { yoy: { revenue: { ...reported, originalPrevious: null, comparisonSourceUrl: ISSUER_RELEASE } } },
    }] }));
    open();
    const table = await screen.findByRole('table', { name: '季度财务指标' });
    const change = within(table).getByRole('row', { name: /营收/ });
    const highlights = screen.getByRole('region', { name: '财务亮点' });
    expect(change).toHaveTextContent('+25%');
    for (const section of [change, highlights]) {
      expect(within(section).getByRole('link', { name: '比较基数由本次公告披露' })).toHaveAttribute('href', ISSUER_RELEASE);
      expect(within(section).queryByText(/按本次公告重列/)).not.toBeInTheDocument();
    }
  });

  it('shows a verified preliminary quarter using the company publication and marks its plotted data', async () => {
    const preliminary = { ...first, filing: releaseFiling, accountingBasis: 'us_gaap' as const,
      metrics: { ...first.metrics, dilutedEps: null } };
    historyClient.mockResolvedValue(current({ source: 'sec_edgar_and_issuer_ir', status: 'partial', coverageReason: 'limited_quarter_coverage',
      reason: 'limited_quarter_coverage', quarters: [preliminary, { ...second, accountingBasis: 'us_gaap' }],
      newerPeriodicFiling: { ...first.filing, periodEnd: FIRST } }));
    open();
    expect(await screen.findByTestId('stock-earnings-disclosure-kind')).toHaveTextContent('公司业绩预披露');
    expect(screen.getByText(/公司发布日期/).querySelector('time')).toHaveAttribute('datetime', releaseFiling.publishedAt);
    expect(screen.getByRole('link', { name: /查看公司业绩公告/ })).toHaveAttribute('href', ISSUER_RELEASE);
    expect(screen.queryByRole('link', { name: /查看 SEC 原始申报/ })).not.toBeInTheDocument();
    const formalNotice = within(screen.getByRole('region', { name: '已发布正式申报' }));
    expect(formalNotice.getByText(/结构化指标暂未取得/)).toBeVisible();
    expect(formalNotice.getByRole('link', { name: '10-Q · 2026-11-27' })).toHaveAttribute('href', FILING);
    expect(screen.getByText('本财季暂未核实').parentElement).toHaveTextContent('稀释每股收益');
    expect(screen.getByText(/已核实 2 个财季/)).toBeVisible();
    const trend = within(screen.getByRole('region', { name: '季度趋势' }));
    expect(trend.getByRole('button', { name: /Q3.*公司业绩预披露/ }).querySelector('[data-trend-source]'))
      .toHaveAttribute('data-trend-source', 'issuer_release');
    expect(screen.getByRole('table')).toHaveTextContent('+25%');
  });

  it('classifies an exact-time SEC 8-K exhibit as preliminary at the historical cutoff', async () => {
    const asOf = '2026-11-25T21:00:34Z';
    const secUrl = 'https://www.sec.gov/Archives/edgar/data/1/77/ex991.htm';
    const exhibit: EarningsFiling = {
      ...first.filing, sourceKind: 'sec_filing', form: '8-K', acceptedAt: asOf, knownBy: asOf,
      sourceLabel: 'SEC 8-K EX-99.1', url: secUrl,
    };
    historyClient.mockResolvedValue(current({ asOf, reportId: 9, quarters: [
      { ...first, filing: { ...first.filing, acceptedAt: '2026-11-25T21:00:35Z' } },
      { ...first, filing: exhibit },
      { ...first, filing: { ...exhibit, acceptedAt: '2026-11-25T21:00:35Z' }, periodEnd: '2026-10-31', fiscalQuarter: 4 },
      { ...first, filing: { ...releaseFiling, filed: '2026-11-26', publishedAt: null, knownBy: '2026-11-26T05:00:00Z' } },
    ] }));
    render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NVDA', reportId: 9, reportCutoff: asOf }} stockName="NVIDIA" />);
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    const picker = await screen.findByLabelText('财季');
    expect(within(picker).getAllByRole('option')).toHaveLength(1);
    expect(within(picker).getByRole('option')).toHaveTextContent('公司业绩预披露');
    expect(screen.getByTestId('stock-earnings-disclosure-kind')).toHaveTextContent('公司业绩预披露');
    const observed = screen.getByText(/SEC 接收时间/).querySelector('time');
    expect(observed).toHaveAttribute('datetime', asOf);
    expect(observed).toHaveTextContent('16:00:34');
    expect(screen.getByRole('link', { name: '查看 SEC 业绩公告附件 · SEC 8-K EX-99.1' })).toHaveAttribute('href', secUrl);
    expect(screen.queryByRole('link', { name: /查看 SEC 原始申报/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /查看公司业绩公告/ })).not.toBeInTheDocument();
    expect(screen.getByRole('region', { name: '季度趋势' }).querySelector('[data-trend-source="sec_exhibit"]')).toBeInTheDocument();
  });

  it('keeps historical releases and supplemented values out until every source is knowable', async () => {
    const asOf = '2026-11-25T21:00:00Z';
    const separateRelease = { ...releaseFiling, knownBy: '2026-11-26T00:00:00Z' };
    historyClient.mockResolvedValue(current({ asOf, reportId: 9, source: 'sec_edgar_and_issuer_ir', quarters: [
      { ...first, filing: separateRelease, periodEnd: '2026-10-31', fiscalQuarter: 4 },
      { ...first, metrics: { ...first.metrics, grossProfit: 3e9 }, metricFilings: { grossProfit: [first.filing, separateRelease] } },
    ], newerPeriodicFiling: { ...first.filing, periodEnd: '2026-10-31', knownBy: separateRelease.knownBy } }));
    render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NVDA', reportId: 9, reportCutoff: asOf }} stockName="NVIDIA" />);
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    const picker = await screen.findByLabelText('财季');
    expect(within(picker).getAllByRole('option')).toHaveLength(1);
    expect(picker).toHaveValue(FIRST);
    expect(screen.getByText('本财季暂未核实').parentElement).toHaveTextContent('毛利润');
    expect(screen.queryByText('公司公告补充')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /查看公司业绩公告/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '已发布正式申报' })).not.toBeInTheDocument();
  });

  it('shows each confirmed expectation only when its comparison was knowable at the saved cutoff', async () => {
    const asOf = '2026-11-25T21:00:00Z';
    historyClient.mockResolvedValue(current({ asOf, reportId: 9, quarters: [{
      ...first, analystEstimates: {
        eps: { estimate: 3, basis: 'adjusted', currency: 'USD', sourceLabel: 'Future standalone estimate',
          sourceUrl: ISSUER_RELEASE, knownBy: '2026-11-25T21:00:01Z' },
      }, expectations: {
        revenue: { actual: 10e9, estimate: 8e9, delta: 2e9, surprisePct: 25, outcome: 'beat', basis: 'reported',
          currency: 'USD', sourceLabel: 'Nasdaq', sourceUrl: ISSUER_RELEASE, knownBy: asOf },
        eps: { actual: 2.15, estimate: 3, delta: -0.85, surprisePct: -28.3, outcome: 'miss', basis: 'adjusted',
          currency: 'USD', sourceLabel: 'Later estimate', sourceUrl: ISSUER_RELEASE, knownBy: '2026-11-25T21:00:01Z' },
      },
    }] }));
    render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NVDA', reportId: 9, reportCutoff: asOf }} stockName="NVIDIA" />);
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    const company = await screen.findByTestId('stock-earnings-company-comparison');
    expect(company.querySelector('[data-company-period="yoy"]')).toHaveTextContent('+25%');
    expect(within(company).getByRole('link', { name: /查看实际值来源/ })).toHaveAttribute('href', FILING);
    expect(screen.queryByRole('list', { name: '预期结果图例' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: '分析师预期 vs 实际' }));
    const detail = await screen.findByTestId('stock-earnings-expectations-detail');
    const legend = within(screen.getByRole('list', { name: '预期结果图例' }));
    for (const label of ['超预期 Beat', '低于预期 Miss', '符合预期 Met', '暂无可比预期']) {
      expect(legend.getByText(label)).toBeVisible();
    }
    expect(within(detail).getByText('可比实际值')).toBeVisible();
    expect(within(detail).getByText('超预期')).toBeVisible();
    const quarter = within(screen.getByRole('group', { name: '选择财季' })).getByRole('button');
    expect(quarter).toHaveAccessibleName(/营收.*超预期/);
    expect(quarter).not.toHaveAccessibleName(/Beat/);
    expect(within(detail).getByRole('link', { name: 'Nasdaq' })).toHaveAttribute('href', ISSUER_RELEASE);
    expect(within(detail).getByText(/可核实时间/).querySelector('time')).toHaveAttribute('datetime', asOf);
    fireEvent.click(screen.getByRole('radio', { name: '稀释 EPS' }));
    expect(within(detail).getByText('暂无可比预期')).toBeVisible();
    expect(within(detail).queryByRole('link', { name: 'Later estimate' })).not.toBeInTheDocument();
    expect(within(detail).queryByRole('link', { name: 'Future standalone estimate' })).not.toBeInTheDocument();
    expect(quarter.querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '2.15');
    expect(quarter.querySelector('[data-earnings-series="estimate"]')).not.toBeInTheDocument();
    expect(screen.getByRole('table')).toHaveTextContent('US$2.15');
  });

  it('filters issuer guidance and its separately sourced actual by the saved cutoff', async () => {
    const asOf = '2026-11-25T21:00:00Z';
    const beforeCutoff = '2026-08-03T20:30:00Z';
    const afterCutoff = '2026-11-25T21:00:01Z';
    historyClient.mockResolvedValue(current({ asOf, reportId: 9, quarters: [{ ...first, issuerGuidance: {
      revenue: { low: 9e9, high: 10e9, actual: 11e9, outcome: 'above', basis: 'adjusted', currency: 'USD',
        sourceLabel: 'Prior company release', sourceUrl: ISSUER_RELEASE, knownBy: beforeCutoff,
        actualSourceUrl: 'https://investor.nvidia.com/news/not-yet-public', actualKnownBy: afterCutoff },
      eps: { low: 1, high: 2, basis: 'adjusted', currency: 'USD', sourceLabel: 'Unpublished guidance', sourceUrl: EVENT,
        knownBy: afterCutoff },
    } }] }));
    render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NVDA', reportId: 9, reportCutoff: asOf }} stockName="NVIDIA" />);
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    fireEvent.click(await screen.findByRole('radio', { name: '公司指引 vs 实际' }));

    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot.querySelector('[data-earnings-series="guidance"]')).toHaveAttribute('data-low', '9000000000');
    expect(plot.querySelector('[data-earnings-series="actual"][data-actual-kind="reported"]')).toHaveAttribute('data-value', '10000000000');
    expect(plot.querySelector('[data-earnings-series="guidance-actual"], [data-guidance-outcome="above"]')).not.toBeInTheDocument();
    const detail = within(screen.getByTestId('stock-earnings-guidance-detail'));
    expect(detail.getByRole('link', { name: 'Prior company release' })).toHaveAttribute('href', ISSUER_RELEASE);
    expect(detail.queryByRole('link', { name: /查看实际值来源/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('radio', { name: '稀释 EPS' }));
    expect(plot.querySelector('[data-earnings-series="guidance"]')).not.toBeInTheDocument();
    expect(detail.queryByRole('link', { name: 'Unpublished guidance' })).not.toBeInTheDocument();
  });

  it('shows verified whole-year company outlook separately from missing quarterly guidance', async () => {
    const asOf = '2026-11-25T21:00:00Z';
    const knownBy = '2026-11-25T20:10:00Z';
    const letter = 'https://nebius.com/newsroom/quarterly-letter';
    historyClient.mockResolvedValue(current({ asOf, symbol: 'NBIS', reportId: 9, quarters: [{ ...first,
      metrics: { revenue: 980_800_000, dilutedEps: null }, issuerGuidanceNotes: [
        { metric: 'fiscal_year_revenue', targetYear: 2027, low: 12e9, high: 13e9, currency: 'USD',
          sourceLabel: 'Nebius shareholder letter', sourceUrl: letter, knownBy },
        { metric: 'year_end_arr', targetYear: 2028, low: 10e9, high: 12e9, currency: 'USD',
          sourceLabel: 'Future outlook no earlier than cutoff', sourceUrl: letter, knownBy: '2026-11-25T21:00:01Z' },
        { metric: 'year_end_arr', targetYear: 2026, low: 6e9, high: 7e9, currency: 'USD',
          sourceLabel: 'Unsafe source', sourceUrl: 'http://nebius.com/quarterly-letter', knownBy },
      ],
    }] }));
    render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NBIS', reportId: 9, reportCutoff: asOf }} stockName="Nebius" />);
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    const guidance = await screen.findByRole('radio', { name: '公司指引 vs 实际' });
    expect(screen.queryByTestId('stock-earnings-guidance-notes')).not.toBeInTheDocument();
    fireEvent.click(guidance);

    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot.querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '980800000');
    expect(plot.querySelector('[data-earnings-series="guidance"]')).not.toBeInTheDocument();
    const detail = within(screen.getByTestId('stock-earnings-guidance-detail'));
    expect(detail.getByText('暂无可核实的单季营收指引')).toBeVisible();
    const notes = screen.getByTestId('stock-earnings-guidance-notes');
    expect(within(notes).getByText(/2027 财年全年营收展望/)).toBeVisible();
    expect(within(notes).getByRole('link', { name: 'Nebius shareholder letter' })).toHaveAttribute('href', letter);
    expect(notes.querySelector('time')).toHaveAttribute('datetime', knownBy);
    expect(within(notes).getAllByRole('link')).toHaveLength(1);

    fireEvent.click(screen.getByRole('radio', { name: '稀释 EPS' }));
    expect(detail.getByText('未取得本财季的EPS披露值')).toBeVisible();
    expect(detail.getByText('暂无可核实的单季EPS指引')).toBeVisible();
    expect(plot.querySelector('[data-earnings-series="actual"], [data-earnings-series="guidance"]')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: '分析师预期 vs 实际' }));
    expect(screen.queryByTestId('stock-earnings-guidance-notes')).not.toBeInTheDocument();
  });

  it('labels Nebius derived gross metrics and issuer-attributable income in the chart and table', async () => {
    historyClient.mockResolvedValue(current({ symbol: 'NBIS', quarters: [{ ...first,
      metrics: { revenue: 980_800_000, netIncome: -37_500_000, grossProfit: 761_100_000, grossMarginPct: 77.6 },
      metricMethods: { grossProfit: 'revenue_less_cost', grossMarginPct: 'derived_ratio' },
      metricScopes: { netIncome: 'issuer_attributable' }, comparisons: {},
    }] }));
    render(<StockEarningsHistoryReportButton scope={{ stockCode: 'NBIS' }} stockName="Nebius" />);
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    fireEvent.click(await screen.findByRole('radio', { name: '毛利润' }));
    const readout = within(screen.getByTestId('stock-earnings-company-comparison'));
    const table = within(screen.getByRole('table'));
    expect(readout.getByText('营收减去财报所列成本，折旧摊销另列')).toBeVisible();
    expect(table.getByRole('rowheader', { name: /^毛利润.*折旧摊销另列/ })).toBeVisible();
    fireEvent.click(screen.getByRole('radio', { name: '毛利率' }));
    expect(readout.getByText(/毛利润除以营收，折旧摊销另列/)).toBeVisible();
    expect(table.getByRole('rowheader', { name: /^毛利率.*折旧摊销另列/ })).toBeVisible();
    fireEvent.click(screen.getByRole('radio', { name: '净利润' }));
    expect(readout.getByRole('heading', { name: /归属于公司股东的净利润／亏损/ })).toBeVisible();
    expect(table.getByRole('rowheader', { name: '归属于公司股东的净利润／亏损' })).toBeVisible();
  });

  it('shows adjacent reported EPS and quarter-specific metric evidence without inventing a sequential rate', async () => {
    const earlierEpsFiling = { ...second.filing, url: 'https://www.sec.gov/Archives/edgar/data/1/2/earlier-eps.htm' };
    const latestEpsFiling = { ...first.filing, url: 'https://www.sec.gov/Archives/edgar/data/1/1/latest-eps.htm' };
    historyClient.mockResolvedValue(current({ quarters: [
      { ...first, accountingBasis: 'us_gaap', metricFilings: { dilutedEps: [latestEpsFiling] } },
      { ...second, accountingBasis: 'us_gaap', metrics: { ...second.metrics, dilutedEps: 1.5 }, metricFilings: { dilutedEps: [earlierEpsFiling] } },
    ] }));
    open();
    fireEvent.click(await screen.findByRole('radio', { name: '稀释 EPS' }));
    const company = screen.getByTestId('stock-earnings-company-comparison');
    const previous = within(company.querySelector<HTMLElement>('[data-company-period="qoq"]')!);
    expect(previous.getByText('上季披露 EPS')).toBeVisible();
    expect(previous.getByText('US$1.50')).toBeVisible();
    expect(previous.getByRole('link', { name: /上季披露原文/ })).toHaveAttribute('href', earlierEpsFiling.url);
    expect(previous.queryByText(/%/)).not.toBeInTheDocument();

    for (const [mode, id] of [
      ['分析师预期 vs 实际', 'stock-earnings-expectations-detail'],
      ['公司指引 vs 实际', 'stock-earnings-guidance-detail'],
    ] as const) {
      fireEvent.click(screen.getByRole('radio', { name: mode }));
      const chart = within(screen.getByRole('group', { name: '选择财季' }));
      const [older, latest] = chart.getAllByRole('button');
      fireEvent.mouseMove(latest);
      const readout = within(screen.getByTestId(id));
      expect(readout.getByRole('link', { name: /查看公司披露原文/ })).toHaveAttribute('href', latestEpsFiling.url);
      fireEvent.mouseMove(older);
      expect(readout.getByRole('link', { name: /查看公司披露原文/ })).toHaveAttribute('href', earlierEpsFiling.url);
    }
  });

  it.each([
    ['fund_not_applicable', '此标的是 ETF 或基金。适用的是基金定期披露，暂无单家公司财报与电话会。'],
    ['unsupported_symbol', '暂无法核实此代码对应的上市发行人，无法关联公司财报。'],
    ['no_standalone_issuer_quarters', '目前暂无该公司的独立季度财报可供核实。'],
  ])('explains %s without showing metric values', async (reason, label) => {
    historyClient.mockResolvedValue(current({ status: 'unavailable', reason, quarters: [], issuerUrl: ISSUER_RELEASE }));
    open();
    expect(await screen.findByText(label)).toBeVisible();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(callClient).not.toHaveBeenCalled();
    if (reason === 'no_standalone_issuer_quarters') {
      expect(screen.getByRole('link', { name: '查看公司公开披露' })).toHaveAttribute('href', ISSUER_RELEASE);
    }
  });
});
