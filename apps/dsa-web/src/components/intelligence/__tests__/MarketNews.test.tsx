import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { marketNewsApi, type MarketNewsHeadline } from '../../../api/marketNews';
import { HomeMarketNews, MarketNewsSourceMonitor } from '../MarketNews';

vi.mock('../../../api/marketNews', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../../api/marketNews')>(),
  marketNewsApi: { getSources: vi.fn(), getHeadlines: vi.fn() },
}));

const observed = '2026-12-04T20:16:00+00:00';
const us = { id: 1, market: 'us', title: '美股样本', url: 'https://wallstreetcn.com/livenews/10', publishedAt: observed, fetchedAt: observed } as const;
const global = { ...us, id: 2, market: 'global', title: '全球样本', url: 'https://wallstreetcn.com/livenews/11' } as const;
const whales = { ...us, id: 3, title: 'Unusual Whales sample', url: 'https://x.com/unusual_whales/status/12' } as const;

function renderHome() {
  return render(<MemoryRouter><HomeMarketNews /></MemoryRouter>);
}

describe('Market news', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(marketNewsApi.getSources).mockImplementation(async (source) => source === 'wallstreetcn' ? [
      { id: 1, market: 'us', enabled: true, lastStatus: 'success', lastFetchedAt: observed },
      { id: 2, market: 'global', enabled: true, lastStatus: 'failed', lastFetchedAt: observed },
    ] : [{ id: 3, market: 'us', enabled: true, lastStatus: 'fetching', lastFetchedAt: null }]);
    vi.mocked(marketNewsApi.getHeadlines).mockImplementation(async (channel) => ({ us: [us], global: [global], whales: [whales] })[channel]);
  });

  it('switches all three channels, verifies publisher permalinks, and labels the source dates', async () => {
    vi.mocked(marketNewsApi.getHeadlines).mockResolvedValueOnce([
      us,
      { ...us, id: 4, title: 'Duplicate item', url: `${us.url}?from=example#extra` },
      { ...us, id: 5, title: 'Unsafe story', url: 'https://wallstreetcn.com.example.test/livenews/10' },
    ]);
    renderHome();

    const usLink = await screen.findByRole('link', { name: /美股样本/ });
    expect(usLink).toHaveAttribute('href', us.url);
    expect(usLink.querySelector('time')).toHaveAttribute('datetime', observed);
    expect(screen.queryByText('Duplicate item')).not.toBeInTheDocument();
    expect(screen.queryByText('Unsafe story')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: '来源状态' })).toHaveAttribute('href', '/data#market-news-sources');
    expect(marketNewsApi.getSources).not.toHaveBeenCalledWith('unusual_whales', expect.anything());

    fireEvent.click(screen.getByRole('button', { name: '见闻 · 全球' }));
    expect(await screen.findByRole('link', { name: /全球样本/ })).toHaveAttribute('href', global.url);
    expect(screen.getByText(/最近收录失败/)).toHaveTextContent('最近成功收录');
    expect(screen.queryByRole('link', { name: /美股样本/ })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Unusual Whales · X' }));
    expect(await screen.findByRole('link', { name: /Unusual Whales sample/ })).toHaveAttribute('href', whales.url);
    expect(await screen.findByText('正在收录')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Unusual Whales · X' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('cancels a previous channel and keeps its late response out of the selected list', async () => {
    let resolveUs: (rows: MarketNewsHeadline[]) => void = () => {};
    vi.mocked(marketNewsApi.getHeadlines).mockImplementationOnce(() => new Promise((resolve) => { resolveUs = resolve; }));
    renderHome();
    const firstSignal = vi.mocked(marketNewsApi.getHeadlines).mock.calls[0][1];

    fireEvent.click(screen.getByRole('button', { name: '见闻 · 全球' }));
    expect(firstSignal?.aborted).toBe(true);
    expect(await screen.findByRole('link', { name: /全球样本/ })).toBeVisible();
    await act(async () => resolveUs([us]));
    expect(screen.queryByRole('link', { name: /美股样本/ })).not.toBeInTheDocument();
  });

  it('distinguishes a failed archive read from a successfully loaded empty recent window', async () => {
    vi.mocked(marketNewsApi.getHeadlines).mockRejectedValueOnce(new Error('test')).mockResolvedValueOnce([]);
    renderHome();
    expect(await screen.findByText('暂时无法读取快讯')).toBeVisible();
    expect(screen.queryByText('过去两天暂无已收录快讯')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('过去两天暂无已收录快讯')).toBeVisible();
    expect(screen.queryByText('暂时无法读取快讯')).not.toBeInTheDocument();
  });

  it('shows independent source status, including preserved successful timestamps on a failed channel', async () => {
    render(<MemoryRouter initialEntries={['/data#market-news-sources']}><MarketNewsSourceMonitor refresh={0} /></MemoryRouter>);
    const monitor = screen.getByRole('region', { name: '快讯来源监测' });
    expect(monitor).toHaveAttribute('id', 'market-news-sources');
    expect(await within(monitor).findByText('收录成功')).toBeVisible();
    expect(await within(monitor).findByText('最近收录失败')).toBeVisible();
    expect(await within(monitor).findByText('正在收录')).toBeVisible();
    expect(monitor.querySelectorAll(`time[datetime="${observed}"]`)).toHaveLength(2);
    expect(within(monitor).getByRole('link', { name: '见闻 · 全球 发布者页面' })).toHaveAttribute('href', 'https://wallstreetcn.com/live');
    expect(within(monitor).getByRole('link', { name: 'Unusual Whales · X 发布者页面' })).toHaveAttribute('href', 'https://x.com/unusual_whales');
    expect(marketNewsApi.getHeadlines).not.toHaveBeenCalled();
  });
});
