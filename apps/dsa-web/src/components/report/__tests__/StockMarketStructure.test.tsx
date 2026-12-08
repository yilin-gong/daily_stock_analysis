import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { marketStructureApi, type MarketStructureSource, type StockMarketStructure } from '../../../api/marketStructure';
import { StockMarketStructureButton } from '../StockMarketStructure';

vi.mock('../../../api/marketStructure', () => ({ marketStructureApi: { get: vi.fn() } }));

const get = vi.mocked(marketStructureApi.get);
const cutoff = '2026-12-04T22:00:00Z';
const source: MarketStructureSource = {
  status: 'ready', source: 'tradytics', sourceUrl: 'https://tradytics.com/options-flow',
  observedAt: '2026-12-04T21:15:00Z', dataAsOf: '2026-12-04T21:00:00Z', sessionDate: '2026-12-04',
};
const result = (reportId: number | null, fields: Partial<StockMarketStructure> = {}): StockMarketStructure => ({
  symbol: 'NVDA', market: 'us', reportId, asOf: reportId ? cutoff : null, checkedAt: '2026-12-06T18:00:00Z', ...fields,
});

function openReport() {
  render(<StockMarketStructureButton scope={{ stockCode: 'NVDA', reportId: 42, reportCutoff: cutoff }} stockName="NVIDIA" language="zh" />);
  expect(get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '市场结构' }));
  return within(screen.getByRole('dialog', { name: '市场结构 · NVIDIA (NVDA)' }));
}

describe('StockMarketStructure', () => {
  beforeEach(() => get.mockReset());

  it('loads only the requested section of the saved report and shows its evidence and scope', async () => {
    get.mockResolvedValue(result(42, { optionsFlow: { ...source, callPremiumUsd: 12e6, putPremiumUsd: -2e6,
      netDeltaUsd: 0, putCallRatio: 1.42, prints: 34 } }));
    const drawer = openReport();
    expect(get).toHaveBeenCalledExactlyOnceWith('NVDA', 'options', 42, expect.any(AbortSignal));
    const data = await drawer.findByTestId('stock-market-structure-section');
    expect(data).toHaveAttribute('data-status', 'ready');
    expect(drawer.getByText('1.42×')).toBeVisible();
    expect(drawer.getByText('US$0')).toBeVisible();
    expect(drawer.getByText(/报告截止/).querySelector('time')).toHaveAttribute('datetime', cutoff);
    expect(drawer.getByText(/取得时间/).querySelector('time')).toHaveAttribute('datetime', source.observedAt);
    expect(drawer.getByText(/数据截至/).querySelector('time')).toHaveAttribute('datetime', source.dataAsOf);
    expect(drawer.getByRole('link', { name: 'Tradytics 数据来源' })).toHaveAttribute('href', source.sourceUrl);
    expect(drawer.queryByText('标的价格')).not.toBeInTheDocument();
  });

  it('aborts the inactive section, presents stale gamma, and distinguishes a quota response', async () => {
    let resolveOptions!: (data: StockMarketStructure) => void;
    get.mockImplementation((_symbol, section, reportId) => section === 'options'
      ? new Promise((resolve) => { resolveOptions = resolve; })
      : Promise.resolve(result(reportId, section === 'gamma'
        ? { dealerGamma: { ...source, sourceUrl: 'https://tradytics.com/gamma', status: 'stale', spot: 143.43,
          netGammaUsdPer1Pct: -1e6, callWall: 150, gammaFlip: 142 } }
        : { darkPool: { ...source, status: 'quota', reason: 'provider_quota' } })));
    const drawer = openReport();
    const firstSignal = get.mock.calls[0][3];
    fireEvent.click(drawer.getByRole('button', { name: '做市商 Gamma' }));
    expect(firstSignal.aborted).toBe(true);
    expect(get).toHaveBeenLastCalledWith('NVDA', 'gamma', 42, expect.any(AbortSignal));
    expect(await drawer.findByText('显示上次取得的数据。')).toBeVisible();
    expect(drawer.getByText('US$143.43')).toBeVisible();
    expect(drawer.getByText('-US$100万')).toBeVisible();
    await act(async () => resolveOptions(result(42, { optionsFlow: { ...source, prints: 777 } })));
    expect(drawer.queryByText('777')).not.toBeInTheDocument();
    fireEvent.click(drawer.getByRole('button', { name: '场外成交' }));
    expect(await drawer.findByText('Tradytics 请求额度暂不可用。')).toBeVisible();
    expect(drawer.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
  });

  it('rejects later report evidence while an explicit latest request can show off-exchange levels', async () => {
    get.mockImplementation(async (_symbol, section, reportId) => reportId
      ? result(42, { optionsFlow: { ...source, observedAt: '2026-12-04T22:00:01Z', prints: 777 } })
      : result(null, section === 'options' ? { optionsFlow: { ...source, status: 'empty' } } : { darkPool: {
        ...source, sourceUrl: 'https://tradytics.com/darkpool', fromDate: '2026-11-20', toDate: '2026-12-04', windowSessions: 10,
        levels: [{ price: 140.25, low: 140, high: 140.5, notionalUsd: 1e6, prints: 25, share: 0.225 }],
      } }));
    const drawer = openReport();
    expect(await drawer.findByRole('alert')).toHaveTextContent('此范围暂无法取得 Tradytics 数据。');
    expect(drawer.queryByText('777')).not.toBeInTheDocument();
    fireEvent.click(drawer.getByRole('button', { name: '查看最新数据' }));
    expect(get).toHaveBeenLastCalledWith('NVDA', 'options', null, expect.any(AbortSignal));
    expect(await drawer.findByText('该范围暂无可展示的数据。')).toBeVisible();
    fireEvent.click(drawer.getByRole('button', { name: '场外成交' }));
    expect(await drawer.findByText(/占期内追踪成交额 22.5%/)).toBeVisible();
    expect(drawer.getByText(/最近 10 个交易日/)).toBeVisible();
    expect(drawer.getByText(/价格区间/)).toHaveTextContent('US$140.00–US$140.50');
    expect(drawer.queryByText(/报告截止/)).not.toBeInTheDocument();
  });

  it('keeps an unconfigured portfolio panel out of a retry loop and restores the opener', async () => {
    get.mockResolvedValue(result(null, { optionsFlow: { ...source, status: 'unconfigured', reason: 'not_configured', sourceUrl: 'http://nonsecure.example' } }));
    render(<><button type="button">Previous action</button><StockMarketStructureButton scope={{ stockCode: 'NVDA' }} compact language="en" /></>);
    const opener = screen.getByRole('button', { name: 'Market structure · NVDA' });
    expect(get).not.toHaveBeenCalled();
    screen.getByRole('button', { name: 'Previous action' }).focus();
    fireEvent.click(opener);
    const dialog = screen.getByRole('dialog', { name: 'Market structure · NVDA' });
    expect(await within(dialog).findByText('Tradytics is not configured.')).toBeVisible();
    expect(within(dialog).queryByRole('link')).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
    expect(get).toHaveBeenCalledExactlyOnceWith('NVDA', 'options', null, expect.any(AbortSignal));
  });
});
