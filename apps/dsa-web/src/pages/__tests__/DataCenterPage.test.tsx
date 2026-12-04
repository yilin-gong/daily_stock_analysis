import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider, useUiLanguage } from '../../contexts/UiLanguageContext';
import DataCenterPage from '../DataCenterPage';

const { getOverview } = vi.hoisted(() => ({ getOverview: vi.fn() }));

vi.mock('../../api/dataCapability', () => ({
  dataCapabilityApi: { getOverview: () => getOverview() },
}));

const overview = {
  asOf: '2026-08-29T09:30:00+08:00',
  providers: [
    {
      name: 'akshare',
      label: 'AkShare',
      enabled: true,
      configured: true,
      status: 'partial',
      priority: 0,
      markets: ['CN'],
      datasets: ['quote.snapshot', 'financial.snapshot'],
      datasetMarkets: {
        'quote.snapshot': ['CN'],
        'financial.snapshot': ['CN'],
      },
      warnings: ['runtime_probe_unknown'],
      lastError: null,
      cooldown: false,
    },
  ],
  datasets: [
    {
      dataset: 'screening.snapshot',
      status: 'unknown',
      source: 'em_datacenter',
      stale: null,
      lastSuccess: null,
      lastError: null,
      fallbackFrom: [],
      coverage: null,
      warnings: ['screening_health_unknown'],
    },
    {
      dataset: 'quote.snapshot',
      status: 'ok',
      source: 'akshare',
      stale: false,
      lastSuccess: '2026-08-29T09:29:00+08:00',
      lastError: null,
      fallbackFrom: [],
      coverage: null,
      warnings: [],
    },
    {
      dataset: 'quote.realtime',
      status: 'partial',
      source: null,
      stale: null,
      lastSuccess: null,
      lastError: null,
      fallbackFrom: [],
      coverage: {
        markets: {
          cn: { status: 'unavailable', source: null, fallbackFrom: ['tencent'], warnings: ['source_status:tencent:cooldown'] },
          us: {
            status: 'ok', source: 'yfinance', fallbackFrom: [], warnings: [],
            observedSource: 'longbridge', lastSuccess: '2026-08-29T09:29:00+08:00',
          },
          'us.index': { status: 'unknown', source: null, fallbackFrom: [], warnings: ['runtime_probe_not_performed'] },
        },
      },
      warnings: [],
    },
    {
      dataset: 'daily.quality',
      status: 'partial',
      source: 'efinance',
      stale: null,
      lastSuccess: null,
      lastError: null,
      fallbackFrom: [],
      coverage: {
        markets: {
          cn: { status: 'ok', source: 'efinance', fallbackFrom: [], warnings: [] },
          hk: { status: 'unavailable', source: null, fallbackFrom: [], warnings: [] },
          us: { status: 'unavailable', source: null, fallbackFrom: [], warnings: ['request_available_priority_empty'] },
        },
      },
      warnings: [],
    },
    {
      dataset: 'news.events', status: 'ok', source: null, fallbackFrom: [], warnings: [],
      observedSource: 'intelligence', lastSuccess: '2026-08-29T09:28:00+08:00',
      coverage: {
        configuredSources: ['intelligence', 'codex_web'], observedMarket: 'cn',
        markets: {
          cn: {
            status: 'ok', source: null, observedSource: 'intelligence',
            lastSuccess: '2026-08-29T09:28:00+08:00', fallbackFrom: [], warnings: [],
          },
        },
      },
    },
  ],
  priorities: [
    { scenario: 'cn.quote', providers: ['tencent', 'akshare'], source: 'runtime', warnings: [] },
    { scenario: 'news.events', providers: ['intelligence', 'codex_web'], source: 'runtime', warnings: [] },
  ],
  warnings: ['screening_health_unknown'],
};

function LanguageSwitch() {
  const { language, setLanguage } = useUiLanguage();
  return <button onClick={() => setLanguage(language === 'zh' ? 'en' : 'zh')}>switch language</button>;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.clearAllMocks();
  getOverview.mockResolvedValue(overview);
});

describe('DataCenterPage', () => {
  it('renders the canonical overview without requesting or exposing configuration values', async () => {
    render(<MemoryRouter><DataCenterPage /></MemoryRouter>);

    expect(await screen.findByRole('heading', { name: '数据中心' })).toBeInTheDocument();
    expect(getOverview).toHaveBeenCalledTimes(1);
    expect(screen.getAllByText('AkShare').length).toBeGreaterThan(0);
    expect(screen.getByRole('article', { name: '选股行情' })).toBeInTheDocument();
    const quote = within(screen.getByRole('article', { name: '实时行情' }));
    fireEvent.click(quote.getByText('查看各市场'));
    expect(quote.getByText('Yahoo Finance')).toBeVisible();
    expect(quote.getByText('tencent：暂时冷却')).toBeVisible();
    expect(screen.queryByText('screening_health_unknown', { exact: false })).not.toBeInTheDocument();
    expect(screen.getByText('tencent → AkShare')).toBeInTheDocument();
    expect(screen.queryByText(/API[_ ]?KEY/i)).not.toBeInTheDocument();
  });

  it('keeps cold-start quality unknown instead of presenting it as healthy', async () => {
    render(<MemoryRouter><DataCenterPage /></MemoryRouter>);

    const card = await screen.findByRole('article', { name: '选股行情' });
    expect(card).toHaveTextContent('未验证');
    expect(card).not.toHaveTextContent('就绪');
  });

  it('shows only selected market routes with scoped observations while retaining global news', async () => {
    render(<MemoryRouter><DataCenterPage /></MemoryRouter>);

    await screen.findByRole('article', { name: '实时行情' });
    fireEvent.change(screen.getByRole('combobox', { name: '查看市场' }), { target: { value: 'us' } });

    const quote = within(screen.getByRole('article', { name: '实时行情 · 美股' }));
    expect(quote.getByText('Yahoo Finance')).toBeVisible();
    expect(quote.getByText('longbridge')).toBeVisible();
    expect(quote.getByText('最近成功:')).toBeInTheDocument();
    expect(quote.queryByText('tencent')).not.toBeInTheDocument();
    const index = within(screen.getByRole('article', { name: '实时行情 · 美股 · 指数' }));
    expect(index.getByText('未验证')).toBeVisible();
    expect(index.getByText('未记录成功时间')).toBeVisible();
    expect(within(screen.getByRole('article', { name: '股票日线 · 美股' })).getByText('不可用')).toBeVisible();
    const news = within(screen.getByRole('article', { name: '新闻与事件' }));
    expect(news.getByText('全局')).toBeVisible();
    expect(news.getByText('A 股')).toBeVisible();
    expect(news.getByText(/已配置渠道: RSS 资讯池 · Codex Web Search/)).toBeVisible();
    expect(screen.getByText('RSS 资讯池 · Codex Web Search', { exact: true })).toBeInTheDocument();
    expect(screen.queryByText('tencent → AkShare')).not.toBeInTheDocument();
    expect(getOverview).toHaveBeenCalledTimes(1);
  });

  it('shows empty and error states and can retry the endpoint', async () => {
    getOverview.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({
      asOf: '2026-08-29T09:30:00+08:00',
      providers: [],
      datasets: [],
      priorities: [],
      warnings: [],
    });

    render(<MemoryRouter><DataCenterPage /></MemoryRouter>);

    expect(await screen.findByText('数据概览加载失败')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('暂无能力数据')).toBeInTheDocument();
    await waitFor(() => expect(getOverview).toHaveBeenCalledTimes(2));
  });

  it('updates the language while a pending overview request loads only once', async () => {
    window.localStorage.setItem('dsa.uiLanguage', 'zh');
    const first = deferred<typeof overview>();
    getOverview.mockReset().mockReturnValueOnce(first.promise);

    render(
      <UiLanguageProvider>
        <LanguageSwitch />
        <MemoryRouter><DataCenterPage /></MemoryRouter>
      </UiLanguageProvider>,
    );

    await waitFor(() => expect(getOverview).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'switch language' }));
    expect(await screen.findByRole('heading', { name: 'Data center' })).toBeVisible();
    first.resolve(overview);
    expect(await screen.findByRole('article', { name: 'Realtime quotes' })).toBeVisible();
    expect(screen.queryByText('Could not load data overview')).not.toBeInTheDocument();
    expect(getOverview).toHaveBeenCalledTimes(1);
  });

  it('keeps the last successful snapshot when a refresh fails', async () => {
    getOverview.mockResolvedValueOnce(overview).mockRejectedValueOnce(new Error('offline'));
    render(<MemoryRouter><DataCenterPage /></MemoryRouter>);
    expect(await screen.findByRole('article', { name: '行情快照' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '刷新' }));
    expect(await screen.findByText('刷新失败，仍显示上次成功的快照。')).toBeInTheDocument();
    expect(screen.getByRole('article', { name: '行情快照' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '数据集质量' })).toBeVisible();
  });
});
