import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  stockEarningsApi, type EarningsQuarter, type StockEarningsCall, type StockEarningsHistory,
} from '../../../api/stockEarnings';
import { StockEarningsHistoryDrawer, StockEarningsHistoryReportButton } from '../StockEarningsHistory';

vi.mock('../../../api/stockEarnings', async (original) => ({
  ...await original<typeof import('../../../api/stockEarnings')>(),
  stockEarningsApi: { getHistory: vi.fn(), getCall: vi.fn() },
}));

const REPORT_ID = 73;
const REPORT_CUTOFF = '2026-10-22T21:00:00Z';
const LATEST_CUTOFF = '2026-12-04T21:00:00Z';
const REPORT_QUARTER = '2026-06-30';
const LATEST_QUARTER = '2026-09-30';
const historyClient = vi.mocked(stockEarningsApi.getHistory);
const callClient = vi.mocked(stockEarningsApi.getCall);

function quarter(latest: boolean): EarningsQuarter {
  return {
    periodStart: latest ? '2026-07-01' : '2026-04-01',
    periodEnd: latest ? LATEST_QUARTER : REPORT_QUARTER,
    fiscalYear: 2027, fiscalQuarter: latest ? 3 : 2, currency: 'USD',
    filing: {
      accession: latest ? 'second' : 'first', form: '10-Q',
      filed: latest ? '2026-11-20' : '2026-08-28',
      acceptedAt: latest ? '2026-11-20T20:30:00Z' : '2026-08-28T20:30:00Z',
      url: 'https://www.sec.gov/Archives/edgar/data/1/1/filing.htm',
    },
    metrics: { dilutedEps: latest ? 2 : 1, revenue: latest ? 8e9 : 4e9 },
  };
}

function history(latest: boolean): StockEarningsHistory {
  return {
    symbol: 'NVDA', reportId: latest ? null : REPORT_ID, status: 'available', source: 'sec_edgar', reason: null,
    asOf: latest ? LATEST_CUTOFF : REPORT_CUTOFF, quarters: latest ? [quarter(true), quarter(false)] : [quarter(false)],
  };
}

function call(latest: boolean): StockEarningsCall {
  return {
    symbol: 'NVDA', reportId: latest ? null : REPORT_ID, asOf: latest ? LATEST_CUTOFF : REPORT_CUTOFF,
    periodEnd: latest ? LATEST_QUARTER : REPORT_QUARTER, status: 'available', reason: null,
    sourceKind: 'full_transcript', sourceUrl: 'https://investor.nvidia.com/earnings/example',
    summary: [{ category: 'management', text: latest ? 'Latest permitted earnings call.' : 'Archived earnings call.' }],
  };
}

function openSavedReport() {
  render(<StockEarningsHistoryReportButton stockName="NVIDIA" language="zh"
    scope={{ stockCode: 'NVDA', reportId: REPORT_ID, reportCutoff: REPORT_CUTOFF }} />);
  fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
}

function chooseScope(latest: boolean) {
  fireEvent.click(screen.getByRole('button', { name: latest ? '查看最新数据' : '截至报告时间' }));
}

async function showQuarter(periodEnd: string) {
  expect(await screen.findByRole('combobox', { name: '财季' })).toHaveValue(periodEnd);
}

describe('Earnings history scope in the drawer', () => {
  beforeEach(() => {
    historyClient.mockReset();
    callClient.mockReset();
  });

  it('defaults to the selected report and switches both history and calls to the live symbol', async () => {
    historyClient.mockImplementation(async (_symbol, id) => history(id === null));
    callClient.mockImplementation(async (_symbol, _end, id) => call(id === null));
    openSavedReport();

    expect(screen.getByRole('button', { name: '截至报告时间' })).toHaveAttribute('aria-pressed', 'true');
    await showQuarter(REPORT_QUARTER);
    expect(historyClient).toHaveBeenCalledExactlyOnceWith('NVDA', REPORT_ID, expect.any(AbortSignal));

    fireEvent.click(screen.getByRole('button', { name: '查看电话会摘要' }));
    expect(callClient).toHaveBeenLastCalledWith('NVDA', REPORT_QUARTER, REPORT_ID, expect.any(AbortSignal));
    expect(await screen.findByText('Archived earnings call.')).toBeVisible();

    chooseScope(true);
    expect(screen.getByRole('button', { name: '查看最新数据' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/可能包含报告之后发布的信息/)).toBeVisible();
    expect(screen.queryByText('Archived earnings call.')).not.toBeInTheDocument();
    await showQuarter(LATEST_QUARTER);
    expect(historyClient).toHaveBeenLastCalledWith('NVDA', null, expect.any(AbortSignal));
    expect(screen.queryByText(/报告观测截止/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '查看电话会摘要' }));
    expect(callClient).toHaveBeenLastCalledWith('NVDA', LATEST_QUARTER, null, expect.any(AbortSignal));
    expect(await screen.findByText('Latest permitted earnings call.')).toBeVisible();

    chooseScope(false);
    await showQuarter(REPORT_QUARTER);
    expect(historyClient).toHaveBeenLastCalledWith('NVDA', REPORT_ID, expect.any(AbortSignal));
    expect(screen.getByText(/报告观测截止/)).toBeVisible();
    expect(screen.queryByText('Latest permitted earnings call.')).not.toBeInTheDocument();

    chooseScope(true);
    await showQuarter(LATEST_QUARTER);
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: '历史财报' }));
    await showQuarter(REPORT_QUARTER);
    expect(screen.getByRole('button', { name: '截至报告时间' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('aborts previous history and call requests without rendering their late responses', async () => {
    let resolveArchive!: (data: StockEarningsHistory) => void;
    let resolveCall!: (data: StockEarningsCall) => void;
    historyClient.mockImplementationOnce(() => new Promise((resolve) => { resolveArchive = resolve; }));
    historyClient.mockImplementation(async (_symbol, id) => history(id === null));
    callClient.mockImplementation(() => new Promise((resolve) => { resolveCall = resolve; }));

    openSavedReport();
    const firstHistorySignal = historyClient.mock.calls[0][2];
    chooseScope(true);
    expect(firstHistorySignal.aborted).toBe(true);
    await showQuarter(LATEST_QUARTER);
    await act(async () => resolveArchive(history(false)));
    await showQuarter(LATEST_QUARTER);

    fireEvent.click(screen.getByRole('button', { name: '查看电话会摘要' }));
    const latestCallSignal = callClient.mock.calls[0][3];
    chooseScope(false);
    expect(latestCallSignal.aborted).toBe(true);
    await act(async () => resolveCall(call(true)));
    await showQuarter(REPORT_QUARTER);
    expect(screen.queryByText('Latest permitted earnings call.')).not.toBeInTheDocument();
  });

  it('does not expose extra scope choices for a watchlist-style symbol-only drawer', async () => {
    historyClient.mockResolvedValue(history(true));
    render(<StockEarningsHistoryDrawer scope={{ stockCode: 'NVDA' }} language="zh"
      stockName="NVIDIA" onClose={vi.fn()} />);
    await showQuarter(LATEST_QUARTER);
    expect(historyClient).toHaveBeenCalledExactlyOnceWith('NVDA', null, expect.any(AbortSignal));
    expect(screen.queryByRole('group', { name: '财报数据范围' })).not.toBeInTheDocument();
  });
});
