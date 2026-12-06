import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { stockEarningsApi, type EarningsQuarter, type StockEarningsCall, type StockEarningsHistory } from '../../../api/stockEarnings';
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
});
