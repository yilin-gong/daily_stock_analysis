import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Link, MemoryRouter, useLocation, type NavigateOptions, type To } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { analysisApi, DuplicateTaskError } from '../../api/analysis';
import { agentApi } from '../../api/agent';
import { historyApi } from '../../api/history';
import { homeAttentionApi } from '../../api/homeAttention';
import { systemConfigApi } from '../../api/systemConfig';
import { usMarketSectorsApi } from '../../api/usMarketSectors';
import { watchlistQuotesApi } from '../../api/watchlistQuotes';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import { useTaskStream } from '../../hooks/useTaskStream';
import { useStockPoolStore } from '../../stores';
import type { RunFlowSnapshot } from '../../types/runFlow';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import HomePage from '../HomePage';

const navigateMock = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  const { useCallback } = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useNavigate: () => {
      const navigate = actual.useNavigate();
      return useCallback((to: To | number, options?: NavigateOptions) => {
        if (options === undefined) navigateMock(to);
        else navigateMock(to, options);
        if (typeof to === 'number') navigate(to);
        else navigate(to, options);
      }, [navigate]);
    },
  };
});

vi.mock('../../api/history', () => ({
  historyApi: {
    getList: vi.fn(),
    getDetail: vi.fn(),
    getTechnicalChart: vi.fn(),
    getNews: vi.fn().mockResolvedValue({ total: 0, items: [] }),
    getMarkdown: vi.fn().mockResolvedValue('# report'),
    getDiagnostics: vi.fn(),
    getRecordFlow: vi.fn(),
    getStockBarList: vi.fn().mockResolvedValue({ total: 0, items: [] }),
    deleteByCode: vi.fn(),
  },
}));

vi.mock('../../api/analysis', async () => {
  const actual = await vi.importActual<typeof import('../../api/analysis')>('../../api/analysis');
  return {
    ...actual,
    analysisApi: {
      analyzeAsync: vi.fn(),
      triggerMarketReview: vi.fn(),
      getStatus: vi.fn(),
      getTasks: vi.fn(),
      getTaskFlow: vi.fn(),
    },
  };
});

vi.mock('../../api/systemConfig', () => ({
  systemConfigApi: {
    getConfig: vi.fn(),
    getSetupStatus: vi.fn(),
    getWatchlist: vi.fn().mockResolvedValue([]),
    addToWatchlist: vi.fn().mockResolvedValue([]),
    removeFromWatchlist: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock('../../api/agent', () => ({
  agentApi: {
    getSkills: vi.fn(),
  },
}));

vi.mock('../../api/usMarketSectors', () => ({ usMarketSectorsApi: { getSnapshot: vi.fn() } }));
vi.mock('../../api/homeAttention', () => ({ homeAttentionApi: { getSnapshot: vi.fn() } }));
vi.mock('../../api/watchlistQuotes', () => ({ watchlistQuotesApi: { getSnapshot: vi.fn() } }));

vi.mock('../../hooks/useTaskStream', () => ({
  useTaskStream: vi.fn(),
}));

let stockIndexItems: Array<{
  canonicalCode: string;
  displayCode: string;
  aliases?: string[];
  assetType: string;
}> = [];
let stockIndexLoading = false;
let stockIndexFallback = false;
let stockIndexLoaded = true;

vi.mock('../../hooks/useStockIndex', () => ({
  useStockIndex: () => ({
    index: stockIndexItems,
    loading: stockIndexLoading,
    error: null,
    fallback: stockIndexFallback,
    loaded: stockIndexLoaded,
  }),
}));

const historyItem = {
  id: 1,
  queryId: 'q-1',
  stockCode: '600519',
  stockName: '贵州茅台',
  sentimentScore: 82,
  operationAdvice: '买入',
  createdAt: '2026-03-18T08:00:00Z',
};

const historyReport = {
  meta: {
    id: 1,
    queryId: 'q-1',
    stockCode: '600519',
    stockName: '贵州茅台',
    reportType: 'detailed' as const,
    reportLanguage: 'zh' as const,
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '趋势维持强势',
    operationAdvice: '继续观察买点',
    trendPrediction: '短线震荡偏强',
    sentimentScore: 78,
  },
};

function configureWatchlistBatch(count: number): string[] {
  const codes = Array.from({ length: count }, (_, index) => `T${String(index + 1).padStart(3, '0')}`);
  vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(codes);
  vi.mocked(historyApi.getStockBarList).mockResolvedValue({
    total: codes.length,
    items: codes.map((code, index) => ({
      id: 500 + index,
      stockCode: code,
      stockName: code,
      reportType: 'detailed',
      sentimentScore: 60,
      operationAdvice: '观察',
      analysisCount: 1,
      lastAnalysisTime: '2026-01-01T09:00:00+08:00',
    })),
  });
  vi.mocked(historyApi.getList).mockResolvedValue({
    total: 0,
    page: 1,
    limit: 20,
    items: [],
  });
  return codes;
}

const marketReviewHistoryItem = {
  id: 2,
  queryId: 'market-review-q-1',
  stockCode: 'MARKET',
  stockName: '大盘复盘',
  reportType: 'market_review' as const,
  createdAt: '2026-03-18T08:00:00Z',
};

const marketReviewHistoryReport = {
  meta: {
    id: 2,
    queryId: 'market-review-q-1',
    stockCode: 'MARKET',
    stockName: '大盘复盘',
    reportType: 'market_review' as const,
    reportLanguage: 'zh' as const,
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '大盘复盘摘要',
    operationAdvice: '查看复盘',
    trendPrediction: '大盘复盘',
    sentimentScore: 50,
  },
};

const runFlowSnapshot: RunFlowSnapshot = {
  taskId: 'task-1',
  traceId: 'trace-1',
  stockCode: '600519',
  stockName: '贵州茅台',
  status: 'running',
  generatedAt: '2026-06-08T08:00:00Z',
  summary: {
    elapsedMs: 1200,
    failedAttempts: 0,
    fallbackCount: 0,
    dataSourceCount: 1,
    eventCount: 1,
  },
  lanes: [
    { id: 'entry', label: '入口', order: 1 },
    { id: 'analysis', label: '分析引擎', order: 2 },
  ],
  nodes: [
    {
      id: 'request',
      lane: 'entry',
      kind: 'entry',
      label: '用户请求',
      status: 'success',
    },
    {
      id: 'analysis',
      lane: 'analysis',
      kind: 'analysis',
      label: '分析流程',
      status: 'running',
    },
  ],
  edges: [
    {
      id: 'request-analysis',
      from: 'request',
      to: 'analysis',
      kind: 'control',
      status: 'running',
      label: '调度',
    },
  ],
  events: [
    {
      id: 'evt-1',
      timestamp: '2026-06-08T08:00:00Z',
      severity: 'info',
      type: 'task_started',
      nodeId: 'analysis',
      title: '任务开始',
    },
  ],
};

async function openSavedReport(name: RegExp = /^贵州茅台 600519 历史记录$/) {
  const workspace = await openHistoryWorkspace();
  fireEvent.click(await within(workspace).findByRole('button', { name }));
  return screen.findByRole('region', { name: '分析报告' });
}

async function openHistoryWorkspace() {
  fireEvent.click(await screen.findByRole('button', { name: '按标的查看' }));
  return screen.getByRole('region', { name: '自选股与报告' });
}

async function openTodayWorkspace() {
  const workspace = await openHistoryWorkspace();
  fireEvent.click(within(workspace).getByRole('button', { name: '今日' }));
  return within(workspace);
}

async function openWatchlistManagement() {
  fireEvent.click(await screen.findByRole('button', { name: '管理自选' }));
}

async function openMarketReviewOptions(name = '大盘复盘') {
  const summary = await screen.findByText(name, { selector: 'summary' });
  if (!summary.closest('details')?.open) fireEvent.click(summary);
}

function HomeLocation() {
  const { search } = useLocation();
  return <output data-testid="home-test-location">{search}</output>;
}

describe('HomePage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    navigateMock.mockReset();
    stockIndexItems = [];
    stockIndexLoading = false;
    stockIndexFallback = false;
    stockIndexLoaded = true;
    window.localStorage.clear();
    window.sessionStorage.clear();
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
    useStockPoolStore.getState().resetDashboardState();
    vi.mocked(historyApi.getStockBarList).mockReset().mockResolvedValue({ total: 0, items: [] });
    vi.mocked(homeAttentionApi.getSnapshot).mockReset().mockResolvedValue({
      checkedAt: '2026-12-04T19:00:00Z', attention: { status: 'empty', items: [] },
      weeklyEvents: { status: 'empty', items: [], weekStart: '2026-11-30', weekEnd: '2026-12-04' },
    });
    vi.mocked(watchlistQuotesApi.getSnapshot).mockReset().mockResolvedValue({
      marketState: 'unknown', updatedAt: null, nextRefreshAt: null, quotes: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 0,
      pending: 0,
      processing: 0,
      tasks: [],
    });
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue([]);
    vi.mocked(agentApi.getSkills).mockResolvedValue({ skills: [], default_skill_id: '' });
    vi.mocked(historyApi.getDiagnostics).mockResolvedValue({
      status: 'unknown',
      statusLabel: '未知',
      reason: '旧报告或诊断证据不足，无法判断本次运行状态',
      components: {},
      copyText: 'data_status: unknown',
    });
    vi.mocked(historyApi.getRecordFlow).mockResolvedValue(runFlowSnapshot);
    vi.mocked(analysisApi.getTaskFlow).mockResolvedValue(runFlowSnapshot);
    vi.mocked(systemConfigApi.getSetupStatus).mockResolvedValue({
      isComplete: true,
      readyForSmoke: true,
      requiredMissingKeys: [],
      nextStepKey: null,
      checks: [],
    });
  });

  it('leads with the watchlist and separates current alerts from the market and calendar sections', async () => {
    vi.stubEnv('VITE_DSA_DEFAULT_MARKET', 'us');
    try {
      vi.mocked(historyApi.getList).mockResolvedValue({ total: 0, page: 1, limit: 20, items: [] });
      vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
      vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue({
        market: 'us', status: 'unavailable', asOfDate: null, previousSessionDate: null, sectors: [],
      });
      vi.mocked(homeAttentionApi.getSnapshot).mockResolvedValue({
        checkedAt: '2026-12-04T19:00:00Z', attention: { status: 'empty', items: [] },
        weeklyEvents: { status: 'empty', items: [], weekStart: '2026-11-30', weekEnd: '2026-12-04' },
        keyDates: {
          status: 'ready', windowStart: '2026-12-04', windowEnd: '2027-01-02', timezone: 'America/New_York',
          items: [{ id: 'cpi:fixture', kind: 'cpi', title: 'Consumer Price Index', date: '2026-12-11',
            timeOfDay: 'exact', occurredAt: '2026-12-11T13:30:00Z', source: 'bls', sourceUrl: 'https://www.bls.gov/schedule/',
            scope: 'market', status: 'scheduled' }],
        },
      });

      render(<MemoryRouter><HomePage /></MemoryRouter>);

      const panel = screen.getByRole('region', { name: '美股板块' });
      const keyDates = screen.getByRole('region', { name: '关键日期' });
      const watchlist = screen.getByRole('region', { name: '自选股与报告' });
      const attention = screen.getByRole('region', { name: '现在需要看' });
      const context = screen.getByRole('region', { name: '市场与日历' });
      const weekly = within(context).getByRole('region', { name: '本周持仓事件' });
      expect(await within(panel).findByText('暂无板块行情')).toBeVisible();
      expect(await within(keyDates).findByRole('link', { name: '美国劳工统计局' })).toHaveAttribute('href', 'https://www.bls.gov/schedule/');
      expect(context).toContainElement(panel);
      expect(context).toContainElement(keyDates);
      expect(context).not.toContainElement(attention);
      expect(screen.getAllByRole('region', { name: '关键日期' })).toHaveLength(1);
      expect(watchlist.compareDocumentPosition(attention) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(attention.compareDocumentPosition(weekly) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(await within(attention).findByText('已取得的数据中暂无新变化。')).toBeVisible();
      expect(within(watchlist).getByRole('heading', { name: '自选股', level: 2 })).toBeVisible();
      expect(within(context).getByRole('heading', { name: '关键日期', level: 3 })).toBeVisible();
      expect(homeAttentionApi.getSnapshot).toHaveBeenCalledOnce();
      expect(screen.queryByRole('region', { name: '最近报告' })).not.toBeInTheDocument();
      expect(screen.queryByRole('region', { name: '分析报告' })).not.toBeInTheDocument();
      expect(historyApi.getDetail).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it('uses one quote snapshot for the next scheduled update and the watchlist price', async () => {
    vi.stubEnv('VITE_DSA_DEFAULT_MARKET', 'us');
    try {
      vi.mocked(historyApi.getList).mockResolvedValue({ total: 0, page: 1, limit: 20, items: [] });
      vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
      vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue({
        market: 'us', status: 'unavailable', asOfDate: null, previousSessionDate: null, sectors: [],
      });
      const next = new Date(Date.now() + 60 * 60_000).toISOString();
      const fetchedAt = new Date().toISOString();
      vi.mocked(watchlistQuotesApi.getSnapshot).mockResolvedValue({
        marketState: 'open', updatedAt: fetchedAt, nextRefreshAt: next, autoQuotesEnabled: true,
        hourlyAnalysisEnabled: true, nextAnalysisAt: next,
        quotes: [{ stockCode: 'AAPL', currentPrice: 154.32, changePercent: 0.8, fetchedAt, stale: false }],
      });

      render(<MemoryRouter><HomePage /></MemoryRouter>);

      const schedule = within(screen.getByTestId('home-update-schedule'));
      expect(await schedule.findByText('常规盘行情、自选分析')).toBeVisible();
      expect(screen.getByTestId('home-market-state')).toHaveTextContent('常规交易中');
      expect(screen.getByTestId('home-update-schedule').querySelector('time')).toHaveAttribute('datetime', next);
      const row = within(await screen.findByTestId('watchlist-row-AAPL'));
      expect(await row.findByText('US$154.32')).toBeVisible();
      expect(row.getByRole('button', { pressed: false })).toHaveAccessibleDescription(/报价 US\$154\.32/);
      expect(watchlistQuotesApi.getSnapshot).toHaveBeenCalledOnce();
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it('opens the saved attention report without changing the existing query parameters or hash', async () => {
    vi.stubEnv('VITE_DSA_DEFAULT_MARKET', 'us');
    try {
      vi.mocked(historyApi.getList).mockResolvedValue({ total: 0, page: 1, limit: 20, items: [] });
      vi.mocked(historyApi.getDetail).mockResolvedValue({
        ...historyReport,
        meta: { ...historyReport.meta, id: 21, stockCode: 'AAPL', stockName: 'Apple' },
      });
      vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue({
        market: 'us', status: 'unavailable', asOfDate: null, previousSessionDate: null, sectors: [],
      });
      vi.mocked(homeAttentionApi.getSnapshot).mockResolvedValue({
        checkedAt: '2026-12-04T19:00:00Z',
        attention: { status: 'ready', items: [{
          id: 'signal:AAPL:21', kind: 'signal_changed', stockCode: 'AAPL', stockName: 'Apple', date: '2026-12-04',
          dateEnd: null, occurredAt: '2026-12-04T19:00:00Z', timeOfDay: 'unknown', source: 'analysis', scope: 'holding',
          navigation: { kind: 'report', reportId: 21 }, details: { previousAction: 'hold', action: 'reduce' },
        }] },
        weeklyEvents: { status: 'empty', items: [], weekStart: '2026-11-30', weekEnd: '2026-12-04' },
      });

      render(<MemoryRouter initialEntries={['/?source=kept#watchlist']}><HomePage /></MemoryRouter>);
      const section = screen.getByRole('region', { name: '现在需要看' });
      const search = screen.getByRole('combobox', { name: '股票代码或名称' });
      const ledger = screen.getByRole('region', { name: '自选股与报告' });
      expect(search.compareDocumentPosition(ledger) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(ledger.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      fireEvent.click(screen.getByRole('link', { name: '看提醒' }));
      expect(screen.getByRole('region', { name: '近期提醒' })).toHaveFocus();
      expect(navigateMock).not.toHaveBeenCalled();
      const trigger = await within(section).findByRole('button', { name: /AAPL.*持有 → 减仓/ });
      trigger.focus();
      fireEvent.click(trigger);
      const report = await screen.findByRole('region', { name: '分析报告' });
      expect(await within(report).findByRole('heading', { name: 'Apple' })).toBeVisible();
      expect(historyApi.getDetail).toHaveBeenCalledWith(21);
      expect(navigateMock).toHaveBeenCalledWith({ pathname: '/', search: 'source=kept&report=21', hash: '#watchlist' }, expect.any(Object));
      expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
      fireEvent.click(within(report).getByRole('button', { name: '返回看板' }));
      await waitFor(() => expect(trigger).toHaveFocus());
      expect(homeAttentionApi.getSnapshot).toHaveBeenCalledTimes(1);
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it('opens the watchlist and search without opening the latest report', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519']);
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-1',
      status: 'pending',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(screen.getByRole('heading', { name: '研究看板', level: 1 })).toBeVisible();
    expect(screen.getByRole('combobox', { name: '股票代码或名称' })).toBeVisible();
    const workspace = screen.getByRole('region', { name: '自选股与报告' });
    expect(await within(workspace).findByTestId('watchlist-row-600519')).toBeVisible();
    expect(homeAttentionApi.getSnapshot).not.toHaveBeenCalled();
    expect(screen.queryByRole('region', { name: '关键日期' })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '最近报告' })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: '分析报告' })).not.toBeInTheDocument();
    expect(historyApi.getDetail).not.toHaveBeenCalled();
    expect(historyApi.getMarkdown).not.toHaveBeenCalled();
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
  });

  it('opens a saved watchlist report and returns focus to the dashboard', async () => {
    const selected = {
      ...historyItem,
      id: 19,
      stockName: '示例研究',
      stockCode: 'DEMO',
      createdAt: '2026-03-17T08:00:00Z',
    };
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 2, page: 1, limit: 20, items: [historyItem, selected],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue({
      ...historyReport,
      meta: { ...historyReport.meta, id: selected.id, stockName: selected.stockName, stockCode: selected.stockCode },
      summary: { ...historyReport.summary, analysisSummary: '这是选择的示例报告' },
    });
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue([selected.stockCode]);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1, items: [{ ...selected, analysisCount: 1, lastAnalysisTime: selected.createdAt }],
    });
    const scrollDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
    const scrolled: HTMLElement[] = [];
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value(this: HTMLElement) { scrolled.push(this); },
    });

    try {
      render(<MemoryRouter><HomePage /><HomeLocation /></MemoryRouter>);
      const heading = screen.getByRole('heading', { name: '研究看板', level: 1 });
      expect(screen.queryByRole('region', { name: '分析报告' })).not.toBeInTheDocument();
      expect(scrolled).toEqual([]);

      const source = await screen.findByRole('button', { name: '打开 DEMO 最新分析详情' });
      source.focus();
      fireEvent.click(source);
      const report = await screen.findByRole('region', { name: '分析报告' });
      expect(await within(report).findByText('这是选择的示例报告')).toBeVisible();
      expect(historyApi.getDetail).toHaveBeenCalledWith(selected.id);
      expect(screen.getByTestId('home-test-location')).toHaveTextContent(`?report=${selected.id}`);
      await waitFor(() => expect(report).toHaveFocus());
      expect(scrolled).toContain(report);
      expect(heading).not.toBeVisible();

      fireEvent.click(within(report).getByRole('button', { name: '返回看板' }));

      await waitFor(() => expect(source).toHaveFocus());
      expect(scrolled.at(-1)).toBe(source);
      expect(heading).toBeVisible();
      expect(screen.getByRole('region', { name: '自选股与报告' })).toBeVisible();
      expect(screen.queryByRole('region', { name: '分析报告' })).not.toBeInTheDocument();
      expect(screen.getByTestId('home-test-location')).toBeEmptyDOMElement();
      expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
    } finally {
      if (scrollDescriptor) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', scrollDescriptor);
      else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
    }
  });

  it('opens a direct report link and returns to the overview without an earlier route', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({ total: 0, page: 1, limit: 20, items: [] });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

    render(<MemoryRouter initialEntries={['/?report=1']}><HomePage /><HomeLocation /></MemoryRouter>);

    const report = await screen.findByRole('region', { name: '分析报告' });
    expect(await within(report).findByText('趋势维持强势')).toBeVisible();
    expect(historyApi.getDetail).toHaveBeenCalledWith(1);
    expect(historyApi.getTechnicalChart).not.toHaveBeenCalled();

    vi.mocked(historyApi.getTechnicalChart).mockImplementationOnce(() => new Promise(() => {}));
    const chartButton = within(report).getByRole('button', { name: 'K线图' });
    chartButton.focus();
    fireEvent.click(chartButton);
    expect(await screen.findByRole('dialog', { name: 'K线图 · 600519' })).toBeVisible();
    const signal = vi.mocked(historyApi.getTechnicalChart).mock.calls[0][1]?.signal;
    expect(historyApi.getTechnicalChart).toHaveBeenCalledWith(1, { signal: expect.any(AbortSignal) });
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: 'K线图 · 600519' })).not.toBeInTheDocument();
    expect(signal?.aborted).toBe(true);
    expect(chartButton).toHaveFocus();

    fireEvent.click(within(report).getByRole('button', { name: '返回看板' }));

    const heading = await screen.findByRole('heading', { name: '研究看板', level: 1 });
    expect(heading).toHaveFocus();
    expect(screen.getByTestId('home-test-location')).toBeEmptyDOMElement();
    expect(screen.queryByRole('region', { name: '分析报告' })).not.toBeInTheDocument();
  });

  it('resolves a stock URL to the latest saved report independently of dashboard date filters', async () => {
    vi.mocked(historyApi.getList).mockImplementation(async (parameters) => ({
      total: parameters?.stockCode === 'NVDA' ? 1 : 0, page: 1, limit: 1,
      items: parameters?.stockCode === 'NVDA' ? [{ ...historyItem, id: 81, stockCode: 'NVDA' }] : [],
    }));
    vi.mocked(historyApi.getDetail).mockResolvedValue({ ...historyReport, meta: { ...historyReport.meta, id: 81, stockCode: 'NVDA', stockName: 'NVIDIA' } });
    render(<MemoryRouter initialEntries={['/?stock=nvda&source=kept']}><HomePage /><HomeLocation /></MemoryRouter>);

    const report = await screen.findByRole('region', { name: '分析报告' }, { timeout: 3_000 });
    expect(await within(report).findByText('趋势维持强势', {}, { timeout: 3_000 })).toBeVisible();
    expect(historyApi.getList).toHaveBeenCalledWith({ stockCode: 'NVDA', limit: 1 }, { signal: expect.any(AbortSignal) });
    expect(historyApi.getDetail).toHaveBeenCalledWith(81);
    expect(screen.getByTestId('home-test-location')).toHaveTextContent('?source=kept&report=81');
    fireEvent.click(within(report).getByRole('button', { name: '返回看板' }));
    expect(screen.getByTestId('home-test-location')).toHaveTextContent('?source=kept');
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
  });

  it('keeps an explicit report ID authoritative over a stock URL', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({ total: 0, page: 1, limit: 20, items: [] });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    render(<MemoryRouter initialEntries={['/?stock=NVDA&report=1']}><HomePage /><HomeLocation /></MemoryRouter>);

    const report = await screen.findByRole('region', { name: '分析报告' }, { timeout: 3_000 });
    expect(await within(report).findByText('趋势维持强势', {}, { timeout: 3_000 })).toBeVisible();
    expect(historyApi.getDetail).toHaveBeenCalledWith(1);
    expect(vi.mocked(historyApi.getList).mock.calls.some(([parameters]) => parameters?.stockCode === 'NVDA')).toBe(false);
    fireEvent.click(within(report).getByRole('button', { name: '返回看板' }));
    expect(screen.getByTestId('home-test-location')).toBeEmptyDOMElement();
  });

  it('cancels an obsolete stock lookup and keeps an empty result read-only', async () => {
    let resolveFirst: (value: Awaited<ReturnType<typeof historyApi.getList>>) => void = () => {};
    const empty = { total: 0, page: 1, limit: 1, items: [] };
    vi.mocked(historyApi.getList).mockImplementation(async (parameters) => parameters?.stockCode === 'NVDA'
      ? new Promise((resolve) => { resolveFirst = resolve; }) : empty);
    render(<MemoryRouter initialEntries={['/?stock=NVDA']}><HomePage /><Link to="/?stock=MSFT">查找 MSFT</Link></MemoryRouter>);

    await screen.findByText(/正在查找 NVDA 的已保存报告/, {}, { timeout: 3_000 });
    const firstSignal = vi.mocked(historyApi.getList).mock.calls.find(([parameters]) => parameters?.stockCode === 'NVDA')?.[1]?.signal;
    fireEvent.click(screen.getByRole('link', { name: '查找 MSFT' }));
    expect(await screen.findByText(/MSFT 暂无已保存报告/, {}, { timeout: 3_000 })).toBeVisible();
    expect(firstSignal?.aborted).toBe(true);
    await act(async () => resolveFirst({ ...empty, total: 1, items: [{ ...historyItem, id: 81, stockCode: 'NVDA' }] }));
    expect(screen.getByRole('combobox', { name: '股票代码或名称' })).toHaveValue('MSFT');
    expect(historyApi.getDetail).not.toHaveBeenCalled();
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
  });

  it('returns to the overview after selecting an older report from the history trend', async () => {
    const earlierItem = {
      ...historyItem,
      id: 19,
      queryId: 'q-earlier',
      sentimentScore: 42,
      createdAt: '2026-03-17T08:00:00Z',
    };
    vi.mocked(historyApi.getList).mockImplementation(async (parameters) => {
      const items = parameters?.stockCode === '600519'
        ? [historyItem, earlierItem]
        : parameters?.stockCode ? [] : [historyItem];
      return { total: items.length, page: 1, limit: 20, items };
    });
    vi.mocked(historyApi.getDetail).mockImplementation(async (id) => id === earlierItem.id ? {
      meta: { ...historyReport.meta, id, queryId: earlierItem.queryId, createdAt: earlierItem.createdAt },
      summary: { ...historyReport.summary, analysisSummary: '之前一份报告' },
    } : historyReport);

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1, items: [{ ...historyItem, analysisCount: 1, lastAnalysisTime: historyItem.createdAt }],
    });
    render(<MemoryRouter><HomePage /><HomeLocation /></MemoryRouter>);

    const report = await openSavedReport();
    fireEvent.click(await within(report).findByRole('button', { name: '历史趋势' }));
    const earlier = await within(report).findByRole('row', { name: /42.*查看报告/ });
    fireEvent.click(within(earlier).getByRole('button', { name: '查看报告' }));

    await waitFor(() => expect(historyApi.getDetail).toHaveBeenCalledWith(earlierItem.id));
    expect(screen.getByTestId('home-test-location')).toHaveTextContent(`?report=${earlierItem.id}`);
    fireEvent.click(within(report).getByRole('button', { name: '返回看板' }));

    expect(await screen.findByRole('heading', { name: '研究看板', level: 1 })).toBeVisible();
    expect(screen.getByTestId('home-test-location')).toBeEmptyDOMElement();
    expect(screen.queryByRole('region', { name: '分析报告' })).not.toBeInTheDocument();
  });

  it('loads markdown only after opening the full report drawer', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(historyApi.getMarkdown).mockResolvedValue('# Full Markdown Report');

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1, items: [{ ...historyItem, analysisCount: 1, lastAnalysisTime: historyItem.createdAt }],
    });
    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const report = await openSavedReport();
    const fullReportButton = await within(report).findByRole('button', {
      name: getReportText(normalizeReportLanguage(historyReport.meta.reportLanguage)).fullReport,
    });
    expect(historyApi.getMarkdown).not.toHaveBeenCalled();

    fireEvent.click(fullReportButton);

    await waitFor(() => {
      expect(historyApi.getMarkdown).toHaveBeenCalledWith(historyReport.meta.id);
    });
    expect(await screen.findByRole('heading', { name: 'Full Markdown Report' })).toBeInTheDocument();
  });

  it('shows the research workspace with no reports and a stock search', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('region', { name: '自选股与报告' })).toBeVisible();
    expect(screen.queryByRole('region', { name: '最近报告' })).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: '股票代码或名称' })).toBeVisible();
    expect(screen.queryByRole('region', { name: '分析报告' })).not.toBeInTheDocument();
    expect(historyApi.getDetail).not.toHaveBeenCalled();
  });

  it('opens the run-flow drawer from an active task in TaskPanel', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 1,
      pending: 0,
      processing: 1,
      tasks: [
        {
          taskId: 'task-1',
          traceId: 'trace-1',
          stockCode: '600519',
          stockName: '贵州茅台',
          status: 'processing',
          progress: 35,
          message: '分析中',
          reportType: 'detailed',
          createdAt: '2026-06-08T08:00:00Z',
        },
      ],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: '查看 贵州茅台 运行流' }));

    await waitFor(() => {
      expect(analysisApi.getTaskFlow).toHaveBeenCalledWith('task-1');
    });
    expect(await screen.findByTestId('run-flow-panel')).toBeInTheDocument();
    expect(screen.getByText('贵州茅台 运行流')).toBeInTheDocument();
  });

  it('opens the run-flow drawer from completed report diagnostics', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1, items: [{ ...historyItem, analysisCount: 1, lastAnalysisTime: historyItem.createdAt }],
    });
    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const report = await openSavedReport();
    fireEvent.click(await within(report).findByText('运行状态'));
    fireEvent.click(screen.getByRole('button', { name: '查看历史记录 1 运行流' }));

    await waitFor(() => {
      expect(historyApi.getRecordFlow).toHaveBeenCalledWith(1);
    });
    expect(await screen.findByTestId('run-flow-panel')).toBeInTheDocument();
    expect(screen.getByText('贵州茅台 历史运行流')).toBeInTheDocument();
  });

  it('opens the saved market review from above the watchlist and keeps its stock bar history', async () => {
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: 'AAPL',
        stockName: 'Apple',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: '2026-03-19T08:00:00Z',
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { reportType?: string } = {}) => {
      if (params.reportType === 'market_review') {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 10,
          items: [{ ...marketReviewHistoryItem, marketReview: {
            region: 'us', sessionDate: '2026-03-18', indices: [], sectors: [],
          } }],
        });
      }
      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(marketReviewHistoryReport);

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const shortcut = await screen.findByRole('button', { name: /^大盘复盘历史/ });
    expect(shortcut.querySelector('time')).toHaveAttribute('datetime', '2026-03-18');
    expect(within(shortcut).getByText(/交易日/)).toBeInTheDocument();
    const watchlist = screen.getByTestId('home-stock-workspace');
    expect(shortcut.compareDocumentPosition(watchlist) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(shortcut);
    expect(await screen.findByText('大盘复盘摘要')).toBeInTheDocument();
    expect(historyApi.getDetail).toHaveBeenCalledWith(marketReviewHistoryItem.id);
    expect(analysisApi.triggerMarketReview).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '返回看板' }));
    await waitFor(() => expect(shortcut).toHaveFocus());

    const workspace = await openHistoryWorkspace();
    const newerStockButton = await within(workspace).findByRole('button', { name: /AAPL/ });
    const marketButton = within(workspace).getByRole('button', { name: /MARKET/ });
    expect(newerStockButton.compareDocumentPosition(marketButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText('大盘复盘历史')).not.toBeInTheDocument();
    expect(historyApi.getList).toHaveBeenCalledWith({
      stockCode: 'MARKET',
      reportType: 'market_review',
      page: 1,
      limit: 10,
    });

    fireEvent.click(marketButton);

    expect(await screen.findByText('大盘复盘摘要')).toBeInTheDocument();
  });

  it('distinguishes a failed market review history load from an empty one and retries', async () => {
    let fail = true;
    vi.mocked(historyApi.getList).mockImplementation(async (params: { reportType?: string } = {}) => {
      if (params.reportType === 'market_review' && fail) throw new Error('offline');
      return { total: 0, page: 1, limit: 10, items: [] };
    });
    render(<MemoryRouter><HomePage /></MemoryRouter>);

    expect(await screen.findByText('记录读取失败')).toBeVisible();
    expect(screen.queryByText('暂无大盘复盘')).not.toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('暂无大盘复盘')).toBeVisible();
    expect(screen.queryByRole('button', { name: /^大盘复盘历史/ })).not.toBeInTheDocument();
    expect(analysisApi.triggerMarketReview).not.toHaveBeenCalled();
  });

  it('treats timezone-less stock-bar timestamps as Shanghai local time for watchlist pending state', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: `${todayInShanghai}T23:30:00`,
      }],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();

    expect(await screen.findByRole('button', { description: /变化：今日已更新/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' })).toBeDisabled();
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
  });

  it('opens the latest report when clicking a watchlist row and marks it selected', async () => {
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 21,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 88,
        operationAdvice: '买入',
        analysisCount: 1,
        lastAnalysisTime: '2026-03-19T09:00:00+08:00',
      }],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue({
      ...historyReport,
      meta: {
        ...historyReport.meta,
        id: 21,
      },
      summary: {
        ...historyReport.summary,
        analysisSummary: '自选股详情已打开',
      },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );


    const rowButton = await screen.findByRole('button', { name: '打开 600519 最新分析详情' });
    fireEvent.click(rowButton);

    await waitFor(() => {
      expect(historyApi.getDetail).toHaveBeenCalledWith(21);
    });
    expect(await screen.findByText('自选股详情已打开')).toBeInTheDocument();
    expect(rowButton).toHaveAttribute('aria-pressed', 'true');
  });

  it('keeps index and same-code stock watchlist rows independent when stock-bar and active tasks coexist (PR #2312)', async () => {
    stockIndexItems = [
      { canonicalCode: 'sh000016', displayCode: 'sh000016', aliases: ['000016.SH'], assetType: 'index' },
    ];
    // The index watchlist input is the raw ALIAS form (`000016.SH`) while the
    // stock-bar items and active tasks stay on the parser canonical
    // (`sh000016`) — the registry-resolved identity must bridge them without
    // crossing into the bare `000016` stock row.
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['000016.SH', '000016']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 2,
      items: [
        {
          id: 61,
          stockCode: 'sh000016',
          stockName: '上证50',
          reportType: 'detailed',
          sentimentScore: 70,
          operationAdvice: '观察',
          analysisCount: 3,
          lastAnalysisTime: '2026-03-19T09:00:00+08:00',
          assetType: 'index',
        },
        {
          id: 62,
          stockCode: '000016',
          stockName: '深康佳A',
          reportType: 'detailed',
          sentimentScore: 75,
          operationAdvice: '买入',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-19T09:00:00+08:00',
          assetType: 'stock',
        },
      ],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 2,
      pending: 1,
      processing: 1,
      tasks: [
        {
          taskId: 'task-index',
          stockCode: 'sh000016',
          stockName: '上证50',
          status: 'processing',
          progress: 40,
          reportType: 'detailed',
          createdAt: '2026-03-19T08:00:00Z',
          assetType: 'index',
        },
        {
          taskId: 'task-stock',
          stockCode: '000016',
          stockName: '深康佳A',
          status: 'pending',
          progress: 0,
          reportType: 'detailed',
          createdAt: '2026-03-19T08:00:00Z',
          assetType: 'stock',
        },
      ],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );


    // The alias-form watchlist row (`000016.SH`) must pair with the INDEX
    // stock-bar row and the INDEX task through the registry-resolved identity;
    // the bare `000016` row must pair with the STOCK row/task. Before the fix
    // the shared stock-normalization key folded both rows to the stock identity.
    const indexRow = await screen.findByTestId('watchlist-row-000016.SH');
    const stockRow = screen.getByTestId('watchlist-row-000016');

    expect(indexRow).toHaveTextContent('上证50');
    expect(indexRow).not.toHaveTextContent('深康佳A');
    await waitFor(() => expect(indexRow).toHaveTextContent('任务分析中'));
    expect(indexRow).not.toHaveTextContent('任务等待中');

    expect(stockRow).toHaveTextContent('深康佳A');
    expect(stockRow).not.toHaveTextContent('上证50');
    expect(stockRow).toHaveTextContent('任务等待中');
    expect(stockRow).not.toHaveTextContent('任务分析中');
  });

  it('keeps the watchlist workspace loading and defers history lookup until the index registry is ready (PR #2312)', async () => {
    stockIndexItems = [
      { canonicalCode: 'sh000016', displayCode: 'sh000016', aliases: ['000016.SH'], assetType: 'index' },
    ];
    stockIndexLoading = true;
    stockIndexLoaded = false;
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['000016.SH']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({ total: 0, items: [] });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    const view = render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    // Registry still loading: the watchlist stays in the loading state, rows
    // are not rendered, and no per-code history lookup runs — no transient
    // fallback stock bucketing inside the load window.
    expect(screen.getByTestId('home-stock-workspace')).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByTestId('watchlist-row-000016.SH')).not.toBeInTheDocument();
    });
    expect(screen.queryByRole('button', { name: '管理自选' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '分析全部自选' })).not.toBeInTheDocument();
    expect(vi.mocked(historyApi.getList).mock.calls.some(([parameters]) => (
      parameters?.stockCode === '000016.SH'
    ))).toBe(false);
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();

    stockIndexLoading = false;
    stockIndexLoaded = true;
    view.rerender(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    // Ready: the alias row renders through the registry-resolved canonical
    // identity, and the deferred missing-history lookup now runs for the raw
    // watchlist code (the backend resolves the alias to the index record and
    // the result is keyed by the canonical identity).
    await waitFor(() => expect(screen.getByTestId('watchlist-row-000016.SH')).toBeInTheDocument());
    expect(historyApi.getList).toHaveBeenCalledWith(
      expect.objectContaining({ stockCode: '000016.SH', limit: 1 }),
      expect.anything(),
    );
    expect(screen.getByRole('button', { name: '分析全部自选' })).toBeEnabled();
  });

  it('fails open to stock identity after the index registry load fails (PR #2312)', async () => {
    stockIndexItems = [];
    stockIndexLoading = false;
    stockIndexLoaded = false;
    stockIndexFallback = true;
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['000016.SH']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 63,
        stockCode: '000016',
        stockName: '深康佳A',
        reportType: 'detailed',
        sentimentScore: 75,
        operationAdvice: '买入',
        analysisCount: 1,
        lastAnalysisTime: '2026-03-19T09:00:00+08:00',
        assetType: 'stock',
      }],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();

    const row = await screen.findByTestId('watchlist-row-000016.SH');
    expect(row).toHaveTextContent('深康佳A');
    expect(screen.getByRole('button', { name: '分析全部自选' })).toBeEnabled();
  });

  it('does not open details when removing a watchlist row', async () => {
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 21,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 88,
        operationAdvice: '买入',
        analysisCount: 1,
        lastAnalysisTime: '2026-03-19T09:00:00+08:00',
      }],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(systemConfigApi.removeFromWatchlist).mockResolvedValue([]);

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    fireEvent.click(await screen.findByRole('button', { name: '从自选股移除 600519' }));

    await waitFor(() => {
      expect(systemConfigApi.removeFromWatchlist).toHaveBeenCalledWith('600519');
    });
    expect(historyApi.getDetail).not.toHaveBeenCalled();
  });

  it('shows explicit feedback when a watchlist row has no report details yet', async () => {
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 0,
      items: [],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL' && params.limit === 1) {
        return Promise.resolve({
          total: 0,
          page: 1,
          limit: 1,
          items: [],
        });
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const rowButton = await screen.findByRole('button', { name: '暂无 AAPL 的分析详情，可先分析' }, { timeout: 3000 });
    fireEvent.click(rowButton);

    expect(await screen.findByRole('alert')).toHaveTextContent('暂无分析详情，可先分析。');
    expect(historyApi.getDetail).not.toHaveBeenCalled();
  });

  it('blocks pending watchlist submission when the stock-bar refresh after completion fails', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519']);
    vi.mocked(historyApi.getStockBarList)
      .mockResolvedValueOnce({
        total: 1,
        items: [{
          id: 11,
          stockCode: '600519',
          stockName: '贵州茅台',
          reportType: 'detailed',
          sentimentScore: 72,
          operationAdvice: '观察',
          analysisCount: 1,
          lastAnalysisTime: '2026-01-01T09:00:00+08:00',
        }],
      })
      .mockRejectedValueOnce(new Error('temporary stock-bar failure'))
      .mockResolvedValueOnce({
        total: 1,
        items: [{
          id: 13,
          stockCode: '600519',
          stockName: '贵州茅台',
          reportType: 'detailed',
          sentimentScore: 80,
          operationAdvice: '观察',
          analysisCount: 2,
          lastAnalysisTime: `${todayInShanghai}T10:00:00+08:00`,
        }],
      });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    expect(await screen.findByRole('button', { description: /状态：待更新/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' })).toBeEnabled();

    const taskStreamOptions = vi.mocked(useTaskStream).mock.calls.at(-1)?.[0];
    act(() => {
      taskStreamOptions?.onTaskCompleted?.({
        taskId: 'task-600519',
        stockCode: '600519',
        stockName: '贵州茅台',
        status: 'completed',
        progress: 100,
        reportType: 'detailed',
        createdAt: '2026-03-18T08:00:00Z',
      });
    });

    expect(await screen.findByRole('button', { description: /状态：待刷新/ })).toBeInTheDocument();
    const analyzePendingButton = screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' });
    expect(analyzePendingButton).toBeDisabled();
    fireEvent.click(analyzePendingButton);
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '刷新自选股列表' }));

    expect(await screen.findByRole('button', { description: /变化：今日已更新/ })).toBeInTheDocument();
    expect(historyApi.getStockBarList).toHaveBeenCalledTimes(3);
  });

  it('keeps a stale fallback row unknown when the completion stock-bar refresh fails', async () => {
    let rejectCompletionStockBar!: (reason?: unknown) => void;
    const completionStockBarPromise = new Promise<Awaited<ReturnType<typeof historyApi.getStockBarList>>>((_, reject) => {
      rejectCompletionStockBar = reject;
    });
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList)
      .mockResolvedValueOnce({
        total: 1,
        items: [{
          id: 11,
          stockCode: '600519',
          stockName: '贵州茅台',
          reportType: 'detailed',
          sentimentScore: 72,
          operationAdvice: '观察',
          analysisCount: 1,
          lastAnalysisTime: '2026-01-01T09:00:00+08:00',
        }],
      })
      .mockReturnValueOnce(completionStockBarPromise);
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL') {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 1,
          items: [{
            id: 12,
            queryId: 'q-aapl-old',
            stockCode: 'AAPL',
            stockName: 'Apple',
            reportType: 'detailed' as const,
            sentimentScore: 68,
            operationAdvice: '中性',
            createdAt: '2026-01-01T09:20:00+08:00',
          }],
        });
      }
      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    expect(await screen.findByRole('button', { description: /状态：待更新/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' })).toBeEnabled();

    const taskStreamOptions = vi.mocked(useTaskStream).mock.calls.at(-1)?.[0];
    act(() => {
      taskStreamOptions?.onTaskCompleted?.({
        taskId: 'task-aapl',
        stockCode: 'AAPL',
        stockName: 'Apple',
        status: 'completed',
        progress: 100,
        reportType: 'detailed',
        createdAt: '2026-03-18T08:00:00Z',
      });
    });

    expect(await screen.findByRole('button', { description: /状态：正在确认/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '打开 AAPL 最新分析详情' })).not.toBeInTheDocument();

    await act(async () => {
      rejectCompletionStockBar(new Error('temporary stock-bar failure'));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(await screen.findByRole('button', { description: /状态：待刷新/ })).toBeInTheDocument();
    const unavailableDetailButton = screen.getByRole('button', {
      name: 'AAPL 的最新分析详情暂时无法确认，请稍后重试',
    });
    expect(screen.queryByRole('button', { name: '打开 AAPL 最新分析详情' })).not.toBeInTheDocument();
    fireEvent.click(unavailableDetailButton);
    expect(await screen.findByRole('alert')).toHaveTextContent('最新分析详情暂时无法确认，请稍后重试。');
    expect(historyApi.getDetail).not.toHaveBeenCalled();
    const analyzePendingButton = screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' });
    expect(analyzePendingButton).toBeDisabled();
    fireEvent.click(analyzePendingButton);
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
  });

  it('blocks a stale stock-bar detail while a manual refresh is pending', async () => {
    let resolveStockBarRefresh!: (response: Awaited<ReturnType<typeof historyApi.getStockBarList>>) => void;
    const stockBarRefreshPromise = new Promise<Awaited<ReturnType<typeof historyApi.getStockBarList>>>((resolve) => {
      resolveStockBarRefresh = resolve;
    });
    const staleStockBarItem = {
      id: 11,
      stockCode: '600519',
      stockName: '贵州茅台',
      reportType: 'detailed' as const,
      sentimentScore: 72,
      operationAdvice: '观察',
      action: 'watch' as const,
      analysisCount: 1,
      lastAnalysisTime: '2026-01-01T09:00:00+08:00',
    };
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519']);
    vi.mocked(historyApi.getStockBarList)
      .mockResolvedValueOnce({ total: 1, items: [staleStockBarItem] })
      .mockReturnValueOnce(stockBarRefreshPromise);
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('button', { name: '打开 600519 最新分析详情' })).toBeInTheDocument();

    const row = screen.getByTestId('watchlist-row-600519');
    expect(within(row).getByText('观望')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '刷新自选股列表' }));

    expect(await screen.findByRole('button', { description: /状态：正在确认/ })).toBeInTheDocument();
    expect(screen.getByTestId('watchlist-row-600519')).toBe(row);
    expect(within(row).getByText('贵州茅台')).toBeVisible();
    expect(within(row).getByText('观望')).toBeVisible();
    expect(screen.queryByRole('button', { name: '打开 600519 最新分析详情' })).not.toBeInTheDocument();
    expect(historyApi.getDetail).not.toHaveBeenCalled();

    await act(async () => {
      resolveStockBarRefresh({
        total: 1,
        items: [{ ...staleStockBarItem, id: 13 }],
      });
      await stockBarRefreshPromise;
    });

    expect(await screen.findByRole('button', { name: '打开 600519 最新分析详情' })).toBeInTheDocument();
  });

  it('stays unsettled when a completion refresh is superseded by a manual refresh', async () => {
    let resolveCompletionRefresh!: (response: Awaited<ReturnType<typeof historyApi.getStockBarList>>) => void;
    let resolveManualRefresh!: (response: Awaited<ReturnType<typeof historyApi.getStockBarList>>) => void;
    const completionRefreshPromise = new Promise<Awaited<ReturnType<typeof historyApi.getStockBarList>>>((resolve) => {
      resolveCompletionRefresh = resolve;
    });
    const manualRefreshPromise = new Promise<Awaited<ReturnType<typeof historyApi.getStockBarList>>>((resolve) => {
      resolveManualRefresh = resolve;
    });
    const oldFallbackItem = {
      id: 12,
      queryId: 'q-aapl-old',
      stockCode: 'AAPL',
      stockName: 'Apple',
      reportType: 'detailed' as const,
      sentimentScore: 68,
      operationAdvice: '中性',
      createdAt: '2026-01-01T09:20:00+08:00',
    };
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList)
      .mockResolvedValueOnce({ total: 0, items: [] })
      .mockReturnValueOnce(completionRefreshPromise)
      .mockReturnValueOnce(manualRefreshPromise);
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => (
      Promise.resolve({
        total: params.stockCode === 'AAPL' ? 1 : 0,
        page: 1,
        limit: params.limit ?? 20,
        items: params.stockCode === 'AAPL' ? [oldFallbackItem] : [],
      })
    ));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('button', { name: '打开 AAPL 最新分析详情' }, { timeout: 3_000 })).toBeInTheDocument();

    const taskStreamOptions = vi.mocked(useTaskStream).mock.calls.at(-1)?.[0];
    act(() => {
      taskStreamOptions?.onTaskCompleted?.({
        taskId: 'task-aapl-overlap',
        stockCode: 'AAPL',
        stockName: 'Apple',
        status: 'completed',
        progress: 100,
        reportType: 'detailed',
        createdAt: '2026-03-18T08:00:00Z',
      });
    });
    expect(await screen.findByRole('button', { description: /状态：正在确认/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '刷新自选股列表' }));

    await act(async () => {
      resolveCompletionRefresh({ total: 0, items: [] });
      await completionRefreshPromise;
      await Promise.resolve();
    });

    expect(screen.getByRole('button', { description: /状态：正在确认/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '打开 AAPL 最新分析详情' })).not.toBeInTheDocument();

    await act(async () => {
      resolveManualRefresh({
        total: 1,
        items: [{
          id: 13,
          stockCode: 'AAPL',
          stockName: 'Apple',
          reportType: 'detailed',
          sentimentScore: 80,
          operationAdvice: '观察',
          analysisCount: 2,
          lastAnalysisTime: '2026-03-18T10:00:00+08:00',
        }],
      });
      await manualRefreshPromise;
    });

    expect(await screen.findByRole('button', { name: '打开 AAPL 最新分析详情' })).toBeInTheDocument();
  });

  it('falls back to watchlist history lookup when watchlist code is outside stock-bar window', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: `${todayInShanghai}T22:00:00`,
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string } = {}) => {
      if (params.stockCode === 'AAPL') {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 1,
          items: [{
            id: 12,
            queryId: 'q-aapl',
            stockCode: 'AAPL',
            stockName: 'Apple',
            reportType: 'detailed' as const,
            sentimentScore: 68,
            operationAdvice: '中性',
            createdAt: `${todayInShanghai}T09:20:00`,
          }],
        });
      }
      if (params.stockCode) {
        return Promise.resolve({
          total: 0,
          page: 1,
          limit: 1,
          items: [],
        });
      }
      if ('startDate' in params) {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 100,
          items: [{
            id: 12,
            queryId: 'q-aapl',
            stockCode: 'AAPL',
            stockName: 'Apple',
            reportType: 'detailed' as const,
            sentimentScore: 68,
            operationAdvice: '中性',
            createdAt: `${todayInShanghai}T09:20:00`,
          }],
        });
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();

    expect(await screen.findByRole('button', { description: /变化：今日已更新/ })).toBeInTheDocument();
    const analyzePendingButton = screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' });
    expect(analyzePendingButton).toBeDisabled();
    fireEvent.click(analyzePendingButton);
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
    expect(screen.queryByText('今天还没有分析结果')).not.toBeInTheDocument();
    const today = await openTodayWorkspace();
    expect(await today.findByRole('button', { name: /Apple/ })).toBeInTheDocument();
  });

  it('limits concurrent fallback history lookups for large watchlists', async () => {
    const codes = Array.from({ length: 10 }, (_, index) => `T${String(index + 1).padStart(3, '0')}`);
    type HistoryListResponse = Awaited<ReturnType<typeof historyApi.getList>>;
    const pending = new Map<string, (response: HistoryListResponse) => void>();
    let inFlight = 0;
    let maxInFlight = 0;

    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(codes);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({ total: 0, items: [] });
    vi.mocked(historyApi.getList).mockImplementation((
      params: { stockCode?: string; limit?: number } = {},
      options: { signal?: AbortSignal } = {},
    ) => {
      if (!params.stockCode || !codes.includes(params.stockCode)) {
        return Promise.resolve({
          total: 0,
          page: 1,
          limit: params.limit ?? 20,
          items: [],
        });
      }

      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      return new Promise<HistoryListResponse>((resolve) => {
        const stockCode = params.stockCode!;
        const settle = (response: HistoryListResponse) => {
          if (!pending.delete(stockCode)) {
            return;
          }
          inFlight -= 1;
          resolve(response);
        };
        pending.set(stockCode, settle);
        options.signal?.addEventListener('abort', () => {
          settle({ total: 0, page: 1, limit: 1, items: [] });
        }, { once: true });
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await waitFor(() => expect(pending.size).toBe(4));
    expect(maxInFlight).toBe(4);
    expect(vi.mocked(historyApi.getList).mock.calls
      .filter(([params]) => Boolean(params?.stockCode && codes.includes(params.stockCode)))
      .every(([, options]) => options?.signal instanceof AbortSignal)).toBe(true);

    for (let index = 0; index < codes.length; index += 1) {
      await waitFor(() => expect(pending.size).toBeGreaterThan(0));
      const nextPending = pending.entries().next().value as [string, (response: HistoryListResponse) => void];
      await act(async () => {
        nextPending[1]({
          total: 0,
          page: 1,
          limit: 1,
          items: [],
        });
      });
    }

    await waitFor(() => {
      const stockCodeCalls = vi.mocked(historyApi.getList).mock.calls
        .filter(([params]) => Boolean(params?.stockCode && codes.includes(params.stockCode)));
      expect(stockCodeCalls).toHaveLength(codes.length);
    });
    expect(maxInFlight).toBe(4);
  });

  it('keeps pending watchlist submission disabled while fallback history lookup is unresolved', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    let resolveAaplHistory!: (response: Awaited<ReturnType<typeof historyApi.getList>>) => void;
    const aaplHistoryPromise = new Promise<Awaited<ReturnType<typeof historyApi.getList>>>((resolve) => {
      resolveAaplHistory = resolve;
    });

    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: `${todayInShanghai}T22:00:00`,
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL') {
        return aaplHistoryPromise;
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();

    await waitFor(() => {
      expect(historyApi.getList).toHaveBeenCalledWith(
        { stockCode: 'AAPL', limit: 1 },
        { signal: expect.any(AbortSignal) },
      );
    });
    expect(await screen.findByRole('button', { description: /状态：正在确认/ })).toBeInTheDocument();

    const analyzePendingButton = screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' });
    expect(analyzePendingButton).toBeDisabled();
    fireEvent.click(analyzePendingButton);
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();

    await act(async () => {
      resolveAaplHistory({
        total: 1,
        page: 1,
        limit: 1,
        items: [{
          id: 12,
          queryId: 'q-aapl',
          stockCode: 'AAPL',
          stockName: 'Apple',
          reportType: 'detailed',
          sentimentScore: 68,
          operationAdvice: '中性',
          createdAt: `${todayInShanghai}T09:20:00`,
        }],
      });
      await aaplHistoryPromise;
    });
    expect(await screen.findByRole('button', { description: /变化：今日已更新/ })).toBeInTheDocument();
  });

  it('does not show no-detail feedback while watchlist fallback history lookup is still pending', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    let resolveAaplHistory!: (response: Awaited<ReturnType<typeof historyApi.getList>>) => void;
    const aaplHistoryPromise = new Promise<Awaited<ReturnType<typeof historyApi.getList>>>((resolve) => {
      resolveAaplHistory = resolve;
    });

    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: `${todayInShanghai}T22:00:00`,
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL') {
        return aaplHistoryPromise;
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue({
      meta: {
        id: 12,
        queryId: 'q-aapl',
        stockCode: 'AAPL',
        stockName: 'Apple',
        reportType: 'detailed',
        reportLanguage: 'zh',
        createdAt: `${todayInShanghai}T09:20:00`,
      },
      summary: {
        analysisSummary: 'Apple 分析摘要',
        operationAdvice: '继续观察',
        trendPrediction: '短线震荡',
        sentimentScore: 68,
      },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(historyApi.getList).toHaveBeenCalledWith(
        { stockCode: 'AAPL', limit: 1 },
        { signal: expect.any(AbortSignal) },
      );
    });

    const loadingRow = await screen.findByRole('button', { name: '正在查找 AAPL 的最新分析详情' });
    fireEvent.click(loadingRow);

    expect(await screen.findByRole('alert')).toHaveTextContent('正在查找最新分析详情，请稍候。');
    expect(screen.queryByText('暂无分析详情，可先分析。')).not.toBeInTheDocument();
    expect(historyApi.getDetail).not.toHaveBeenCalled();

    await act(async () => {
      resolveAaplHistory({
        total: 1,
        page: 1,
        limit: 1,
        items: [{
          id: 12,
          queryId: 'q-aapl',
          stockCode: 'AAPL',
          stockName: 'Apple',
          reportType: 'detailed',
          sentimentScore: 68,
          operationAdvice: '中性',
          createdAt: `${todayInShanghai}T09:20:00`,
        }],
      });
      await aaplHistoryPromise;
    });

    const readyRow = await screen.findByRole('button', { name: '打开 AAPL 最新分析详情' });
    fireEvent.click(readyRow);
    await waitFor(() => {
      expect(historyApi.getDetail).toHaveBeenCalledWith(12);
    });
  });

  it('keeps watchlist fallback rows loading while stock-bar refresh has failed but history lookup is still pending', async () => {
    let resolveAaplHistory!: (response: Awaited<ReturnType<typeof historyApi.getList>>) => void;
    const aaplHistoryPromise = new Promise<Awaited<ReturnType<typeof historyApi.getList>>>((resolve) => {
      resolveAaplHistory = resolve;
    });

    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockRejectedValue(new Error('stock-bar unavailable'));
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL') {
        return aaplHistoryPromise;
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();

    await waitFor(() => {
      expect(historyApi.getList).toHaveBeenCalledWith(
        { stockCode: 'AAPL', limit: 1 },
        { signal: expect.any(AbortSignal) },
      );
    });

    const loadingRow = await screen.findByRole('button', { name: '正在查找 AAPL 的最新分析详情' });
    expect(screen.getByRole('button', { description: /状态：正在确认/ })).toBeInTheDocument();
    fireEvent.click(loadingRow);

    expect(await screen.findByRole('alert')).toHaveTextContent('正在查找最新分析详情，请稍候。');
    expect(screen.queryByText('暂无分析详情，可先分析。')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' })).toBeDisabled();

    await act(async () => {
      resolveAaplHistory({
        total: 0,
        page: 1,
        limit: 1,
        items: [],
      });
      await aaplHistoryPromise;
    });

    expect(await screen.findByRole('button', { description: /状态：待刷新/ })).toBeInTheDocument();
  });

  it('does not show no-detail feedback while a failed stock-bar refresh still has a pending fallback detail lookup', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    let resolveAaplHistory!: (response: Awaited<ReturnType<typeof historyApi.getList>>) => void;
    const aaplHistoryPromise = new Promise<Awaited<ReturnType<typeof historyApi.getList>>>((resolve) => {
      resolveAaplHistory = resolve;
    });

    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockRejectedValue(new Error('stock-bar unavailable'));
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL') {
        return aaplHistoryPromise;
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue({
      meta: {
        id: 12,
        queryId: 'q-aapl',
        stockCode: 'AAPL',
        stockName: 'Apple',
        reportType: 'detailed',
        reportLanguage: 'zh',
        createdAt: `${todayInShanghai}T09:20:00`,
      },
      summary: {
        analysisSummary: 'Apple 分析摘要',
        operationAdvice: '继续观察',
        trendPrediction: '短线震荡',
        sentimentScore: 68,
      },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(historyApi.getList).toHaveBeenCalledWith(
        { stockCode: 'AAPL', limit: 1 },
        { signal: expect.any(AbortSignal) },
      );
    });

    const loadingRow = await screen.findByRole('button', { name: '正在查找 AAPL 的最新分析详情' });
    fireEvent.click(loadingRow);

    expect(await screen.findByRole('alert')).toHaveTextContent('正在查找最新分析详情，请稍候。');
    expect(screen.queryByText('暂无分析详情，可先分析。')).not.toBeInTheDocument();

    await act(async () => {
      resolveAaplHistory({
        total: 1,
        page: 1,
        limit: 1,
        items: [{
          id: 12,
          queryId: 'q-aapl',
          stockCode: 'AAPL',
          stockName: 'Apple',
          reportType: 'detailed',
          sentimentScore: 68,
          operationAdvice: '中性',
          createdAt: `${todayInShanghai}T09:20:00`,
        }],
      });
      await aaplHistoryPromise;
    });

    expect(await screen.findByRole('button', {
      name: 'AAPL 的最新分析详情暂时无法确认，请稍后重试',
    })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '打开 AAPL 最新分析详情' })).not.toBeInTheDocument();
    expect(historyApi.getDetail).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { description: /状态：待刷新/ })).toBeInTheDocument();
  });

  it('retries a failed per-code lookup but keeps detail blocked while upstream state is unknown', async () => {
    let aaplLookupCount = 0;
    vi.mocked(systemConfigApi.getWatchlist)
      .mockResolvedValueOnce(['AAPL'])
      .mockRejectedValue(new Error('watchlist unavailable'));
    vi.mocked(historyApi.getStockBarList).mockRejectedValue(new Error('stock-bar unavailable'));
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL') {
        aaplLookupCount += 1;
        if (aaplLookupCount === 1) {
          return Promise.reject(new Error('detail unavailable'));
        }
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 1,
          items: [{
            id: 12,
            queryId: 'q-aapl-recovered',
            stockCode: 'AAPL',
            stockName: 'Apple',
            reportType: 'detailed' as const,
            sentimentScore: 68,
            operationAdvice: 'neutral',
            createdAt: '2026-03-18T09:20:00+08:00',
          }],
        });
      }
      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByRole('button', { name: 'AAPL 的最新分析详情暂时无法确认，请稍后重试' }, { timeout: 3_000 })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '刷新自选股列表' }));

    await waitFor(() => expect(aaplLookupCount).toBe(2), { timeout: 3_000 });
    expect(await screen.findByRole('button', {
      name: 'AAPL 的最新分析详情暂时无法确认，请稍后重试',
    }, { timeout: 3_000 })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '打开 AAPL 最新分析详情' })).not.toBeInTheDocument();
  });

  it('waits for stock-bar load before launching watchlist fallback lookups', async () => {
    let resolveStockBar!: (response: Awaited<ReturnType<typeof historyApi.getStockBarList>>) => void;
    const stockBarPromise = new Promise<Awaited<ReturnType<typeof historyApi.getStockBarList>>>((resolve) => {
      resolveStockBar = resolve;
    });

    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockReturnValue(stockBarPromise);
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );


    expect(await screen.findByRole('button', { description: /状态：正在确认/ })).toBeInTheDocument();
    expect(
      vi.mocked(historyApi.getList).mock.calls.some(([params]) => params?.stockCode === 'AAPL'),
    ).toBe(false);

    await act(async () => {
      resolveStockBar({
        total: 0,
        items: [],
      });
      await stockBarPromise;
    });

    await waitFor(() => {
      expect(historyApi.getList).toHaveBeenCalledWith(
        { stockCode: 'AAPL', limit: 1 },
        { signal: expect.any(AbortSignal) },
      );
    });
  });

  it('keeps failed fallback history lookups out of pending submission', async () => {
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['AAPL']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: '2026-03-18T22:00:00',
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; limit?: number } = {}) => {
      if (params.stockCode === 'AAPL') {
        return Promise.reject(new Error('temporary history failure'));
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();

    expect(await screen.findByRole('button', { description: /状态：待刷新/ })).toBeInTheDocument();
    const analyzePendingButton = screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' });
    expect(analyzePendingButton).toBeDisabled();
    fireEvent.click(analyzePendingButton);
    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
  });

  it('loads the Today ranking from paginated history instead of the capped stock bar', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    const rangeStart = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeStart.setUTCDate(rangeStart.getUTCDate() - 1);
    const rangeEnd = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeEnd.setUTCDate(rangeEnd.getUTCDate() + 1);
    const startDate = rangeStart.toISOString().slice(0, 10);
    const endDate = rangeEnd.toISOString().slice(0, 10);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: '600519',
        stockName: '贵州茅台',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: `${todayInShanghai}T10:00:00`,
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: {
      startDate?: string;
      endDate?: string;
      reportType?: string;
      page?: number;
      limit?: number;
    } = {}) => {
      if (params.startDate === startDate && params.endDate === endDate && params.limit === 100) {
        if (params.page === 1) {
          return Promise.resolve({
            total: 101,
            page: 1,
            limit: 100,
            items: Array.from({ length: 100 }, (_, index) => ({
              id: 31 + index,
              queryId: `q-today-${index}`,
              stockCode: index === 0 ? 'AAPL' : `T${index.toString().padStart(3, '0')}`,
              stockName: index === 0 ? 'Apple' : `Stock ${index}`,
              reportType: 'detailed' as const,
              sentimentScore: index === 0 ? 61 : 50,
              operationAdvice: '观察',
              createdAt: `${index === 0 ? todayInShanghai : startDate}T09:${String(index % 60).padStart(2, '0')}:00`,
            })),
          });
        }

        return Promise.resolve({
          total: 101,
          page: 2,
          limit: 100,
          items: [{
            id: 131,
            queryId: 'q-nvda-today',
            stockCode: 'NVDA',
            stockName: 'NVIDIA',
            reportType: 'detailed' as const,
            sentimentScore: 93,
            operationAdvice: '买入',
            createdAt: `${todayInShanghai}T11:00:00`,
          }],
        });
      }

      return Promise.resolve({
        total: 0,
        page: params.page ?? 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const today = await openTodayWorkspace();

    await waitFor(() => {
      expect(historyApi.getList).toHaveBeenCalledWith({
        startDate,
        endDate,
        page: 2,
        limit: 100,
      });
    });

    const highScoreButton = await today.findByRole('button', { name: /NVIDIA/ });
    const lowerScoreButton = today.getByRole('button', { name: /Apple/ });
    expect(highScoreButton).toBeInTheDocument();
    expect(
      highScoreButton.compareDocumentPosition(lowerScoreButton) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it('keeps the task panel collapsed after task stream updates', async () => {
    window.sessionStorage.setItem('dsa.home.taskPanelCollapsed', 'false');
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 2,
      pending: 1,
      processing: 1,
      tasks: [
        {
          taskId: 'task-1',
          traceId: 'trace-1',
          stockCode: '600519',
          stockName: '贵州茅台',
          status: 'processing',
          progress: 35,
          message: '分析中',
          reportType: 'detailed',
          createdAt: '2026-06-08T08:00:00Z',
        },
        {
          taskId: 'task-2',
          stockCode: 'AAPL',
          stockName: 'Apple',
          status: 'pending',
          progress: 0,
          message: '等待中',
          reportType: 'detailed',
          createdAt: '2026-06-08T08:01:00Z',
        },
      ],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const collapseButton = await screen.findByRole('button', { name: '折叠任务面板' });
    fireEvent.click(collapseButton);

    expect(await screen.findByTestId('task-panel-collapsed-summary')).toHaveTextContent('1 进行中');
    expect(screen.queryByTestId('task-panel-item')).not.toBeInTheDocument();

    const taskStreamOptions = vi.mocked(useTaskStream).mock.calls.at(-1)?.[0];
    act(() => {
      taskStreamOptions?.onTaskProgress?.({
        taskId: 'task-1',
        traceId: 'trace-1',
        stockCode: '600519',
        stockName: '贵州茅台',
        status: 'processing',
        progress: 72,
        message: '分析进度更新',
        reportType: 'detailed',
        createdAt: '2026-06-08T08:00:00Z',
      });
    });

    expect(await screen.findByRole('button', { name: '展开任务面板' })).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByTestId('task-panel-collapsed-summary')).toHaveTextContent('1 进行中');
    expect(screen.getByTestId('task-panel-collapsed-summary')).toHaveTextContent('1 等待中');
    expect(screen.queryByTestId('task-panel-item')).not.toBeInTheDocument();
  });

  it('keeps the task panel usable when sessionStorage access is blocked', async () => {
    const sessionGetItemSpy = vi.spyOn(window.sessionStorage, 'getItem').mockImplementation((key: string) => {
      if (key === 'dsa.home.taskPanelCollapsed') {
        throw new DOMException('Access denied', 'SecurityError');
      }
      return null;
    });
    const sessionSetItemSpy = vi.spyOn(window.sessionStorage, 'setItem').mockImplementation((key: string, value: string) => {
      void value;
      if (key === 'dsa.home.taskPanelCollapsed') {
        throw new DOMException('Access denied', 'SecurityError');
      }
    });
    try {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
      vi.mocked(analysisApi.getTasks).mockResolvedValue({
        total: 2,
        pending: 1,
        processing: 1,
        tasks: [
          {
            taskId: 'task-1',
            traceId: 'trace-1',
            stockCode: '600519',
            stockName: '贵州茅台',
            status: 'processing',
            progress: 35,
            message: '分析中',
            reportType: 'detailed',
            createdAt: '2026-06-08T08:00:00Z',
          },
          {
            taskId: 'task-2',
            stockCode: 'AAPL',
            stockName: 'Apple',
            status: 'pending',
            progress: 0,
            message: '等待中',
            reportType: 'detailed',
            createdAt: '2026-06-08T08:01:00Z',
          },
        ],
      });

      render(
        <MemoryRouter>
          <HomePage />
        </MemoryRouter>,
      );

      expect(await screen.findByTestId('task-panel-collapsed-summary')).toHaveTextContent('1 进行中');

      fireEvent.click(screen.getByRole('button', { name: '展开任务面板' }));

      expect(await screen.findByRole('button', { name: '折叠任务面板' })).toHaveAttribute('aria-expanded', 'true');
    } finally {
      sessionGetItemSpy.mockRestore();
      sessionSetItemSpy.mockRestore();
    }
  });

  it('keeps Shanghai-day records that fall on the previous server date', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    const rangeStart = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeStart.setUTCDate(rangeStart.getUTCDate() - 1);
    const rangeEnd = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeEnd.setUTCDate(rangeEnd.getUTCDate() + 1);
    const startDate = rangeStart.toISOString().slice(0, 10);
    const endDate = rangeEnd.toISOString().slice(0, 10);

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({ total: 0, items: [] });
    vi.mocked(historyApi.getList).mockImplementation((params: {
      startDate?: string;
      endDate?: string;
      page?: number;
      limit?: number;
    } = {}) => {
      if (params.startDate === startDate && params.endDate === endDate) {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 100,
          items: [{
            id: 71,
            queryId: 'q-shanghai-boundary',
            stockCode: '600519',
            stockName: '贵州茅台',
            reportType: 'detailed' as const,
            sentimentScore: 88,
            operationAdvice: '买入',
            createdAt: `${startDate}T16:30:00Z`,
          }],
        });
      }

      return Promise.resolve({
        total: 0,
        page: params.page ?? 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openTodayWorkspace();

    expect(await screen.findByRole('button', { name: /贵州茅台/ })).toBeInTheDocument();
  });

  it('keeps a US morning report in Today after Shanghai moves to the next day', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-04T16:30:00Z'));
    try {
      vi.mocked(historyApi.getList).mockImplementation(async (params) => ({
        total: params?.limit === 100 ? 1 : 0,
        page: 1,
        limit: params?.limit ?? 20,
        items: params?.limit === 100 ? [{
          id: 71,
          queryId: 'q-us-day-boundary',
          stockCode: 'AAPL',
          stockName: 'Apple',
          reportType: 'detailed',
          sentimentScore: 88,
          operationAdvice: '买入',
          createdAt: '2026-12-04T09:45:00-05:00',
        }] : [],
      }));

      render(<MemoryRouter><HomePage /></MemoryRouter>);
      await openTodayWorkspace();
      expect(await screen.findByRole('button', { name: /Apple/ })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows an error instead of capped stock-bar fallback when Today ranking load fails', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    const rangeStart = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeStart.setUTCDate(rangeStart.getUTCDate() - 1);
    const rangeEnd = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeEnd.setUTCDate(rangeEnd.getUTCDate() + 1);
    const startDate = rangeStart.toISOString().slice(0, 10);
    const endDate = rangeEnd.toISOString().slice(0, 10);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [{
        id: 11,
        stockCode: 'AAPL',
        stockName: 'Apple',
        reportType: 'detailed',
        sentimentScore: 72,
        operationAdvice: '观察',
        analysisCount: 2,
        lastAnalysisTime: `${todayInShanghai}T10:00:00`,
      }],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { startDate?: string; endDate?: string } = {}) => {
      if (params.startDate === startDate && params.endDate === endDate) {
        return Promise.reject(new Error('today history failed'));
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openTodayWorkspace();

    expect(await screen.findByText('今日排行加载失败')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Apple/ })).not.toBeInTheDocument();
  });

  it('refreshes the Today ranking after a stock analysis task completes', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    const rangeStart = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeStart.setUTCDate(rangeStart.getUTCDate() - 1);
    const rangeEnd = new Date(`${todayInShanghai}T12:00:00Z`);
    rangeEnd.setUTCDate(rangeEnd.getUTCDate() + 1);
    const startDate = rangeStart.toISOString().slice(0, 10);
    const endDate = rangeEnd.toISOString().slice(0, 10);
    let taskCompleted = false;
    vi.mocked(historyApi.getStockBarList).mockImplementation(() => Promise.resolve({
      total: 1,
      items: [{
        id: taskCompleted ? 12 : 11,
        stockCode: taskCompleted ? 'NVDA' : 'AAPL',
        stockName: taskCompleted ? 'NVIDIA' : 'Apple',
        reportType: 'detailed',
        sentimentScore: taskCompleted ? 93 : 72,
        operationAdvice: taskCompleted ? '买入' : '观察',
        analysisCount: 1,
        lastAnalysisTime: `${todayInShanghai}T${taskCompleted ? '11' : '10'}:00:00`,
      }],
    }));
    vi.mocked(historyApi.getList).mockImplementation((params: {
      startDate?: string;
      endDate?: string;
      page?: number;
      limit?: number;
    } = {}) => {
      if (params.startDate === startDate && params.endDate === endDate) {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 100,
          items: [{
            id: taskCompleted ? 12 : 11,
            queryId: taskCompleted ? 'q-nvda-today' : 'q-aapl-today',
            stockCode: taskCompleted ? 'NVDA' : 'AAPL',
            stockName: taskCompleted ? 'NVIDIA' : 'Apple',
            reportType: 'detailed' as const,
            sentimentScore: taskCompleted ? 93 : 72,
            operationAdvice: taskCompleted ? '买入' : '观察',
            createdAt: `${todayInShanghai}T${taskCompleted ? '11' : '10'}:00:00`,
          }],
        });
      }

      return Promise.resolve({
        total: 0,
        page: params.page ?? 1,
        limit: params.limit ?? 20,
        items: [],
      });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const today = await openTodayWorkspace();
    expect(await today.findByRole('button', { name: /Apple/ })).toBeInTheDocument();

    const taskStreamOptions = vi.mocked(useTaskStream).mock.calls.at(-1)?.[0];
    expect(taskStreamOptions).toBeDefined();
    taskCompleted = true;
    act(() => {
      taskStreamOptions?.onTaskCompleted?.({
        taskId: 'task-nvda',
        stockCode: 'NVDA',
        stockName: 'NVIDIA',
        status: 'completed',
        progress: 100,
        reportType: 'detailed',
        createdAt: `${todayInShanghai}T10:59:00`,
        completedAt: `${todayInShanghai}T11:00:00`,
      });
    });

    const completedReport = await today.findByRole('button', { name: /NVIDIA/ });
    expect(historyApi.getTechnicalChart).not.toHaveBeenCalled();
    vi.mocked(historyApi.getDetail).mockResolvedValueOnce({
      ...historyReport,
      meta: { ...historyReport.meta, id: 12, stockCode: 'NVDA', stockName: 'NVIDIA' },
    });
    fireEvent.click(completedReport);
    const report = await screen.findByRole('region', { name: '分析报告' });
    expect(historyApi.getDetail).toHaveBeenCalledWith(12);
    expect(historyApi.getTechnicalChart).not.toHaveBeenCalled();
    vi.mocked(historyApi.getTechnicalChart).mockImplementationOnce(() => new Promise(() => {}));
    fireEvent.click(await within(report).findByRole('button', { name: 'K线图' }));
    expect(await screen.findByRole('dialog', { name: 'K线图 · NVDA' })).toBeVisible();
    expect(historyApi.getTechnicalChart).toHaveBeenCalledWith(12, { signal: expect.any(AbortSignal) });
    expect(today.queryByRole('button', { name: /Apple/ })).not.toBeInTheDocument();
  });

  it('refreshes the Today ranking when the dashboard becomes visible', async () => {
    const todayInShanghai = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
    let refreshed = false;
    vi.mocked(historyApi.getList).mockImplementation((params: { startDate?: string } = {}) => {
      if (params.startDate) {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 100,
          items: [{
            id: refreshed ? 42 : 41,
            queryId: refreshed ? 'q-nvda-visible' : 'q-aapl-visible',
            stockCode: refreshed ? 'NVDA' : 'AAPL',
            stockName: refreshed ? 'NVIDIA' : 'Apple',
            reportType: 'detailed' as const,
            sentimentScore: refreshed ? 93 : 72,
            operationAdvice: refreshed ? '买入' : '观察',
            createdAt: `${todayInShanghai}T10:00:00`,
          }],
        });
      }

      return Promise.resolve({ total: 0, page: 1, limit: 20, items: [] });
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const today = await openTodayWorkspace();
    expect(await today.findByRole('button', { name: /Apple/ })).toBeInTheDocument();

    refreshed = true;
    act(() => {
      Object.defineProperty(document, 'visibilityState', {
        configurable: true,
        value: 'visible',
      });
      document.dispatchEvent(new Event('visibilitychange'));
    });

    expect(await today.findByRole('button', { name: /NVIDIA/ })).toBeInTheDocument();
    expect(today.queryByRole('button', { name: /Apple/ })).not.toBeInTheDocument();
  });

  it('submits a watchlist in multiple chunks and reports the confirmed totals', async () => {
    configureWatchlistBatch(51);
    vi.mocked(analysisApi.analyzeAsync).mockImplementation(async ({ stockCodes = [] }) => ({
      accepted: stockCodes.map((stockCode, index) => ({
        taskId: `task-${stockCode}-${index}`,
        stockCode,
        status: 'pending' as const,
      })),
      duplicates: [],
      message: 'accepted',
    }));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const analyzeAll = await screen.findByRole('button', { name: '分析全部自选' });
    const taskRefreshCallsBeforeSubmit = vi.mocked(analysisApi.getTasks).mock.calls.length;
    fireEvent.click(analyzeAll);

    expect(await screen.findByText('已将 51 个新任务加入队列。')).toHaveAttribute('role', 'status');
    expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(2);
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[0]?.[0].stockCodes).toHaveLength(50);
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[1]?.[0].stockCodes).toHaveLength(1);
    expect(vi.mocked(analysisApi.getTasks).mock.calls.length).toBeGreaterThan(taskRefreshCallsBeforeSubmit);
  });

  it('keeps the 43-task submission receipt separate from live queued, processing and completed states', async () => {
    const codes = configureWatchlistBatch(43);
    const queued = {
      taskId: 'task-first', stockCode: codes[0], status: 'pending' as const, progress: 0,
      reportType: 'detailed', createdAt: '2026-12-07T17:00:00Z',
    };
    const running = { ...queued, taskId: 'task-second', stockCode: codes[1], status: 'processing' as const, progress: 10 };
    let submitted = false;
    vi.mocked(analysisApi.analyzeAsync).mockImplementation(async () => {
      submitted = true;
      return {
        accepted: codes.map((stockCode, index) => ({
          stockCode, taskId: [queued.taskId, running.taskId][index] ?? `task-${index}`, status: 'pending',
        })),
        duplicates: [], message: 'accepted',
      };
    });
    vi.mocked(analysisApi.getTasks).mockImplementation(async () => submitted
      ? { total: 2, pending: 1, processing: 1, tasks: [queued, running] }
      : { total: 0, pending: 0, processing: 0, tasks: [] });

    render(<MemoryRouter><HomePage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: '分析全部自选' }));

    const receipt = await screen.findByText('已将 43 个新任务加入队列。');
    expect(receipt).toHaveAttribute('role', 'status');
    expect(screen.queryByText(/0 个正在运行/)).not.toBeInTheDocument();
    expect(screen.getAllByText('1 等待中').length).toBeGreaterThan(0);
    expect(screen.getAllByText('1 进行中').length).toBeGreaterThan(0);

    act(() => {
      useStockPoolStore.getState().syncTaskUpdated({ ...queued, status: 'completed', progress: 100 });
      useStockPoolStore.getState().syncTaskUpdated({ ...running, status: 'completed', progress: 100 });
    });
    expect(screen.queryByText('1 等待中')).not.toBeInTheDocument();
    expect(screen.queryByText('1 进行中')).not.toBeInTheDocument();
    expect(receipt).toHaveTextContent('已将 43 个新任务加入队列。');
  });

  it('deduplicates index aliases while keeping the same-code stock in analyze-all (PR #2312)', async () => {
    stockIndexItems = [
      { canonicalCode: 'sh000016', displayCode: 'sh000016', aliases: ['000016.SH'], assetType: 'index' },
    ];
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['000016.SH', 'sh000016', '000016']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 2,
      items: [
        {
          id: 71,
          stockCode: 'sh000016',
          stockName: '上证50',
          reportType: 'detailed',
          sentimentScore: 70,
          operationAdvice: '观察',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-19T09:00:00+08:00',
          assetType: 'index',
        },
        {
          id: 72,
          stockCode: '000016',
          stockName: '深康佳A',
          reportType: 'detailed',
          sentimentScore: 75,
          operationAdvice: '买入',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-19T09:00:00+08:00',
          assetType: 'stock',
        },
      ],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.analyzeAsync).mockImplementation(async ({ stockCodes = [] }) => ({
      accepted: stockCodes.map((stockCode, index) => ({
        taskId: `task-${index}`,
        stockCode,
        status: 'pending' as const,
      })),
      duplicates: [],
      message: 'accepted',
    }));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    fireEvent.click(await screen.findByRole('button', { name: '分析全部自选' }));

    await waitFor(() => expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(1));
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[0]?.[0].stockCodes).toEqual([
      '000016.SH',
      '000016',
    ]);
  });

  it('reports partial watchlist submission and refreshes accepted tasks after a later chunk fails', async () => {
    configureWatchlistBatch(51);
    vi.mocked(analysisApi.analyzeAsync)
      .mockImplementationOnce(async ({ stockCodes = [] }) => ({
        accepted: stockCodes.slice(0, 45).map((stockCode, index) => ({
          taskId: `task-${stockCode}-${index}`,
          stockCode,
          status: 'pending' as const,
        })),
        duplicates: stockCodes.slice(45).map((stockCode, index) => ({
          stockCode,
          existingTaskId: `existing-${index}`,
          message: 'already running',
        })),
        message: 'accepted',
      }))
      .mockRejectedValueOnce(new Error('gateway timeout'));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    const taskRefreshCallsBeforeSubmit = vi.mocked(analysisApi.getTasks).mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '分析全部自选' }));

    const status = await screen.findByText(/已将 45 个新任务加入队列。5 个标的已有任务，本次跳过。1 个标的的提交结果未确认/);
    expect(status).not.toHaveTextContent('尚未提交');
    expect(status).toHaveTextContent('服务端访问外部依赖时超时');
    expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(2);
    expect(vi.mocked(analysisApi.getTasks).mock.calls.length).toBeGreaterThan(taskRefreshCallsBeforeSubmit);
  });

  it('stops when a successful batch response does not account for every requested stock', async () => {
    configureWatchlistBatch(51);
    vi.mocked(analysisApi.analyzeAsync).mockImplementationOnce(async ({ stockCodes = [] }) => ({
      accepted: stockCodes.slice(0, 40).map((stockCode, index) => ({
        taskId: `task-${stockCode}-${index}`,
        stockCode,
        status: 'pending' as const,
      })),
      duplicates: [],
      message: 'incomplete response',
    }));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    const taskRefreshCallsBeforeSubmit = vi.mocked(analysisApi.getTasks).mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '分析全部自选' }));

    const status = await screen.findByText(/已将 40 个新任务加入队列。10 个标的的提交结果未确认。另有 1 个标的尚未提交/);
    expect(status).toHaveTextContent('本组请求 50 只，仅确认 40 只');
    expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(1);
    expect(vi.mocked(analysisApi.getTasks).mock.calls.length).toBeGreaterThan(taskRefreshCallsBeforeSubmit);
  });

  it('distinguishes an unconfirmed first request from later batches never sent', async () => {
    configureWatchlistBatch(51);
    vi.mocked(analysisApi.analyzeAsync).mockRejectedValueOnce(new Error('gateway timeout'));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    const taskRefreshCallsBeforeSubmit = vi.mocked(analysisApi.getTasks).mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '分析全部自选' }));

    const status = await screen.findByText(/50 个标的的提交结果未确认。另有 1 个标的尚未提交/);
    expect(status).toHaveTextContent('服务端访问外部依赖时超时');
    expect(status).not.toHaveTextContent('加入队列');
    expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(1);
    expect(vi.mocked(analysisApi.getTasks).mock.calls.length).toBeGreaterThan(taskRefreshCallsBeforeSubmit);
  });

  it('counts a single-stock conflict as skipped for an existing task without guessing its current phase', async () => {
    configureWatchlistBatch(1);
    vi.mocked(analysisApi.analyzeAsync).mockRejectedValueOnce(
      new DuplicateTaskError('T001', 'existing-task', 'T001 is already running'),
    );

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    fireEvent.click(screen.getByRole('button', { name: '分析全部自选' }));

    expect(await screen.findByText('1 个标的已有任务，本次跳过。')).toBeInTheDocument();
    expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(1);
  });

  it('continues to the next chunk when a full chunk is accepted+duplicate+rejected', async () => {
    configureWatchlistBatch(51);
    vi.mocked(analysisApi.analyzeAsync)
      .mockImplementationOnce(async ({ stockCodes = [] }) => ({
        accepted: stockCodes.slice(0, 40).map((stockCode, index) => ({
          taskId: `task-${stockCode}-${index}`,
          stockCode,
          status: 'pending' as const,
        })),
        duplicates: stockCodes.slice(40, 45).map((stockCode, index) => ({
          stockCode,
          existingTaskId: `existing-${index}`,
          message: 'already running',
        })),
        rejected: stockCodes.slice(45).map((stockCode) => ({
          stockCode,
          message: 'unregistered CSI index',
        })),
        message: 'accepted',
      }))
      .mockImplementationOnce(async ({ stockCodes = [] }) => ({
        accepted: stockCodes.map((stockCode, index) => ({
          taskId: `task-${stockCode}-${index}`,
          stockCode,
          status: 'pending' as const,
        })),
        duplicates: [],
        message: 'accepted',
      }));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();
    const taskRefreshCallsBeforeSubmit = vi.mocked(analysisApi.getTasks).mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '分析全部自选' }));

    // 40 accepted + 5 duplicates + 5 rejected = 50 = full chunk, so the next
    // chunk is submitted (2 analyzeAsync calls), not reported as incomplete.
    const status = await screen.findByText(/已将 41 个新任务加入队列。5 个标的已有任务，本次跳过。服务端拒绝了 5 个标的的提交/);
    expect(status).toHaveTextContent('unregistered CSI index');
    expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(2);
    expect(vi.mocked(analysisApi.getTasks).mock.calls.length).toBeGreaterThan(taskRefreshCallsBeforeSubmit);
  });

  it('removes the MARKET stock bar item after deleting market review history', async () => {
    let isMarketReviewDeleted = false;
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 0,
      items: [],
    });
    vi.mocked(historyApi.getList).mockImplementation((params: { reportType?: string } = {}) => {
      if (params.reportType === 'market_review') {
        return Promise.resolve({
          total: isMarketReviewDeleted ? 0 : 1,
          page: 1,
          limit: 10,
          items: isMarketReviewDeleted ? [] : [marketReviewHistoryItem],
        });
      }
      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });
    vi.mocked(historyApi.deleteByCode).mockImplementation(async () => {
      isMarketReviewDeleted = true;
      return { deleted: 1 };
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const workspace = await openHistoryWorkspace();
    expect(await within(workspace).findByRole('button', { name: /MARKET/ })).toBeInTheDocument();

    fireEvent.click(within(workspace).getByRole('button', { name: '删除 大盘复盘 历史记录' }));
    expect(historyApi.deleteByCode).not.toHaveBeenCalled();
    const confirmation = await screen.findByRole('alertdialog', { name: '删除标的历史报告' });
    fireEvent.click(within(confirmation).getByRole('button', { name: '删除' }));

    await waitFor(() => {
      expect(within(workspace).queryByRole('button', { name: /MARKET/ })).not.toBeInTheDocument();
    });
    expect(historyApi.deleteByCode).toHaveBeenCalledWith('MARKET');
  });

  it('surfaces duplicate task warnings from dashboard submission', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.analyzeAsync).mockRejectedValue(
      new DuplicateTaskError('600519', 'task-1', '股票 600519 正在分析中'),
    );

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const input = await screen.findByRole('combobox', { name: '股票代码或名称' });
    fireEvent.change(input, { target: { value: '600519' } });
    fireEvent.click(screen.getByRole('button', { name: '分析' }));

    await waitFor(() => {
      expect(screen.getByText(/股票 600519 正在分析中/)).toBeInTheDocument();
    });
    expect(screen.getByText(/股票 600519 正在分析中/).closest('[role="alert"]')).toBeInTheDocument();
  });

  it('dismisses the duplicate task banner when its close button is clicked', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await screen.findByRole('combobox', { name: '股票代码或名称' });

    act(() => {
      useStockPoolStore.setState({ duplicateError: '股票 600519 正在分析中，请等待完成' });
    });

    expect(screen.getByText(/股票 600519 正在分析中/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));

    expect(screen.queryByText(/股票 600519 正在分析中/)).not.toBeInTheDocument();
  });

  it('auto-dismisses the duplicate task banner after 5 seconds', async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });

      render(
        <MemoryRouter>
          <HomePage />
        </MemoryRouter>,
      );

      await act(async () => {
        await Promise.resolve();
      });

      act(() => {
        useStockPoolStore.setState({ duplicateError: '股票 600519 正在分析中，请等待完成' });
      });

      expect(screen.getByText(/股票 600519 正在分析中/)).toBeInTheDocument();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(4999);
      });
      expect(screen.getByText(/股票 600519 正在分析中/)).toBeInTheDocument();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(screen.queryByText(/股票 600519 正在分析中/)).not.toBeInTheDocument();
    } finally {
      vi.runOnlyPendingTimers();
      vi.useRealTimers();
    }
  });

  it('restarts the auto-dismiss countdown when a duplicate task is triggered again', async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(historyApi.getList).mockResolvedValue({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });

      render(
        <MemoryRouter>
          <HomePage />
        </MemoryRouter>,
      );

      await act(async () => {
        await Promise.resolve();
      });

      act(() => {
        useStockPoolStore.setState({ duplicateError: '股票 600519 正在分析中，请等待完成' });
      });

      await act(async () => {
        await vi.advanceTimersByTimeAsync(4000);
      });
      expect(screen.getByText(/股票 600519 正在分析中/)).toBeInTheDocument();

      // Trigger the duplicate prompt again (the store clears then re-sets the message).
      act(() => {
        useStockPoolStore.setState({ duplicateError: null });
      });
      act(() => {
        useStockPoolStore.setState({ duplicateError: '股票 600519 正在分析中，请等待完成' });
      });

      // 4s after the restart: still within the fresh 5s window because the countdown reset.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4000);
      });
      expect(screen.getByText(/股票 600519 正在分析中/)).toBeInTheDocument();

      // Crossing the fresh 5s threshold finally closes the banner.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
      expect(screen.queryByText(/股票 600519 正在分析中/)).not.toBeInTheDocument();
    } finally {
      vi.runOnlyPendingTimers();
      vi.useRealTimers();
    }
  });

  it('submits market review from the home toolbar', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      region: 'cn',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValueOnce({
      taskId: 'task-1',
      status: 'processing',
      marketReviewStage: 'fetch',
      progress: 20,
      message: 'Fetching market prices and news',
    }).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '市场复盘报告示例文本',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openMarketReviewOptions();
    const regionSelector = await screen.findByRole('button', { name: '选择大盘复盘市场' });
    expect(regionSelector).toHaveTextContent('服务器默认');
    expect(regionSelector).not.toHaveTextContent('A 股');
    expect(systemConfigApi.getConfig).not.toHaveBeenCalled();

    fireEvent.click(await screen.findByRole('button', { name: '生成大盘复盘' }));

    await waitFor(() => {
      expect(analysisApi.triggerMarketReview).toHaveBeenCalledWith({
        sendNotification: true,
        regions: undefined,
      });
    });
    expect(await screen.findByText(/正在读取市场行情和资讯/)).toBeVisible();
    expect(await screen.findByText('大盘复盘已完成', {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByText(/正在读取市场行情和资讯/)).not.toBeInTheDocument();
    expect(await screen.findByText('市场复盘报告示例文本')).toBeInTheDocument();
    expect(analysisApi.getStatus).toHaveBeenCalledWith('task-1', {
      signal: expect.any(AbortSignal),
    });
  });

  it('submits a one-time multi-market override without saving system config', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      region: 'cn,us',
      taskId: 'task-region',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-region',
      status: 'completed',
      marketReviewReport: '多市场复盘',
      marketReviewPayload: { kind: 'market_review', region: 'cn,us', sections: [] },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openMarketReviewOptions();
    fireEvent.click(await screen.findByRole('button', { name: '选择大盘复盘市场' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /A 股/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /美股/ }));
    fireEvent.click(screen.getByRole('button', { name: '生成大盘复盘' }));

    await waitFor(() => {
      expect(analysisApi.triggerMarketReview).toHaveBeenCalledWith({
        sendNotification: true,
        regions: ['cn', 'us'],
      });
    });
    expect(systemConfigApi.getConfig).not.toHaveBeenCalled();
  });

  it('keeps report language unset when only the UI language is English', async () => {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-1',
      status: 'pending',
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: 'Market review task submitted',
      region: 'us',
      taskId: 'market-task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'market-task-1',
      status: 'completed',
      marketReviewReport: 'Market review report',
      marketReviewPayload: {
        kind: 'market_review',
        language: 'en',
        title: 'Market review',
        sections: [],
      },
    });

    render(
      <UiLanguageProvider>
        <MemoryRouter>
          <HomePage />
        </MemoryRouter>
      </UiLanguageProvider>,
    );

    fireEvent.change(await screen.findByRole('combobox', { name: 'Stock code or name' }), {
      target: { value: 'AAPL' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Analyze' }));
    await openMarketReviewOptions('Market review');
    fireEvent.click(screen.getByRole('button', { name: 'Generate market review' }));

    await waitFor(() => {
      expect(analysisApi.analyzeAsync).toHaveBeenCalled();
      expect(analysisApi.triggerMarketReview).toHaveBeenCalledWith({
        sendNotification: true,
        regions: undefined,
      });
    });
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[0]?.[0]).not.toHaveProperty('reportLanguage');
  });

  it('uses the payload language for live market review controls', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: 'Market review task submitted',
      region: 'us',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '# US Market Recap\n\n## Summary\n\nUS market review body',
      marketReviewPayload: {
        kind: 'market_review',
        region: 'us',
        language: 'en',
        title: 'US Market Recap',
        sections: [
          {
            key: 'summary',
            title: 'Summary',
            markdown: 'US market review body',
          },
        ],
      },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openMarketReviewOptions();
    fireEvent.click(await screen.findByRole('button', { name: '生成大盘复盘' }));

    expect(await screen.findByRole('button', { name: 'Copy Markdown Source' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copy Plain Text' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '复制 Markdown 源码' })).not.toBeInTheDocument();
  });

  it('moves focus to market review feedback once after explicit submission', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      region: 'cn',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '市场复盘报告示例文本',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const scrollDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
    const scrolled: HTMLElement[] = [];
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
      configurable: true,
      value(this: HTMLElement) { scrolled.push(this); },
    });

    try {
      await openMarketReviewOptions();
      fireEvent.click(screen.getByRole('button', { name: '生成大盘复盘' }));

      const report = await screen.findByRole('region', { name: '分析报告' });
      expect(await within(report).findByText('大盘复盘已完成')).toBeVisible();
      expect(report).toHaveFocus();
      expect(scrolled.filter((element) => element === report)).toHaveLength(1);
    } finally {
      if (scrollDescriptor) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', scrollDescriptor);
      else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
    }
  });

  it('keeps market review results in the main dashboard scroll area', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      region: 'cn',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: [
        '# A股市场复盘',
        '',
        '> 市场情绪修复',
        '',
        '## 指数概览',
        '',
        '| 指数 | 表现 |',
        '| --- | --- |',
        '| 上证指数 | 震荡走强 |',
        '',
        '## 风险提示',
        '',
        '- 资金回流核心资产',
      ].join('\n'),
      marketReviewPayload: {
        kind: 'market_review',
        region: 'cn',
        title: 'A股市场复盘',
        breadth: {
          upCount: 3200,
          downCount: 1700,
          limitUpCount: 60,
          limitDownCount: 8,
          totalAmount: 9800,
          turnoverUnit: '亿',
        },
        indices: [
          {
            code: '000001',
            name: '上证指数',
            current: 3150.2,
            changePct: 0.62,
            high: 3168.4,
            low: 3120.8,
          },
        ],
        sections: [
          {
            key: 'index_overview',
            title: '指数概览',
            markdown: '| 指数 | 表现 |\n| --- | --- |\n| 上证指数 | 震荡走强 |',
          },
          {
            key: 'risk',
            title: '风险提示',
            markdown: '- 资金回流核心资产',
          },
        ],
      },
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openMarketReviewOptions();
    fireEvent.click(await screen.findByRole('button', { name: '生成大盘复盘' }));

    const dashboardScroll = screen.getByTestId('home-dashboard-scroll');
    const marketReviewReport = await screen.findByTestId('market-review-report');
    expect(dashboardScroll).toContainElement(marketReviewReport);
    expect(marketReviewReport.className).not.toContain('max-h-64');
    expect(marketReviewReport.className).not.toContain('overflow-y-auto');
    expect(screen.getByRole('heading', { name: '结构化大盘数据' })).toBeInTheDocument();
    expect(screen.getByText('3200')).toBeInTheDocument();
    expect(screen.getByText('3150.20')).toBeInTheDocument();
    expect(marketReviewReport.querySelector('h2, h3')?.textContent).not.toBe('A股市场复盘');
    expect(screen.getByRole('heading', { name: '指数概览' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '风险提示' })).toBeInTheDocument();
    expect(screen.getAllByRole('table').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('# A股市场复盘')).not.toBeInTheDocument();
    expect(screen.queryByText('开始分析')).not.toBeInTheDocument();
  });

  it('shows first-run setup gaps and links to settings', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(systemConfigApi.getSetupStatus).mockResolvedValue({
      isComplete: false,
      readyForSmoke: false,
      requiredMissingKeys: ['llm_primary', 'stock_list'],
      nextStepKey: 'llm_primary',
      checks: [
        {
          key: 'llm_primary',
          title: 'LLM 主渠道',
          category: 'ai_model',
          required: true,
          status: 'needs_action',
          message: '缺少主模型配置',
        },
        {
          key: 'stock_list',
          title: '自选股',
          category: 'base',
          required: true,
          status: 'needs_action',
          message: '缺少自选股',
        },
      ],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByText('基础配置未完成')).toBeInTheDocument();
    expect(screen.getByText(/LLM 主渠道、自选股/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '去配置' }));
    expect(navigateMock).toHaveBeenCalledWith('/settings');
  });

  it('navigates to chat with report context when asking a follow-up question', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1, items: [{ ...historyItem, analysisCount: 1, lastAnalysisTime: historyItem.createdAt }],
    });
    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const report = await openSavedReport();
    const followUpButton = await within(report).findByRole('button', { name: '就这份报告提问' });
    fireEvent.click(followUpButton);

    expect(navigateMock).toHaveBeenCalledWith(
      '/chat?stock=600519&name=%E8%B4%B5%E5%B7%9E%E8%8C%85%E5%8F%B0&recordId=1',
    );
  });

  it('focuses the inline history workspace and switches back to its watchlist', async () => {
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519']);
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    const { container } = render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const workspace = await openHistoryWorkspace();
    await waitFor(() => expect(workspace).toHaveFocus());
    expect(within(workspace).getByRole('button', { name: '历史' })).toHaveAttribute('aria-pressed', 'true');
    expect(within(workspace).getByRole('button', { name: '今日' })).toBeVisible();
    expect(screen.queryByRole('dialog', { name: '自选股与报告' })).not.toBeInTheDocument();
    expect(container.querySelector('.page-drawer-overlay')).toBeNull();
    expect(screen.getByRole('combobox', { name: '股票代码或名称' })).toBeVisible();

    fireEvent.click(within(workspace).getByRole('button', { name: '自选' }));

    expect(await within(workspace).findByTestId('watchlist-row-600519')).toBeVisible();
    expect(screen.getAllByRole('region', { name: '自选股与报告' })).toHaveLength(1);
    expect(screen.getByRole('combobox', { name: '股票代码或名称' })).toBeVisible();
  });

  it('keeps same-stock history range controls in empty result state and allows switching back', async () => {
    const staleReport = {
      ...historyReport,
      meta: {
        ...historyReport.meta,
        createdAt: '2020-01-01T08:00:00Z',
      },
    };

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 1,
          stockCode: '600519',
          stockName: '贵州茅台',
          reportType: 'detailed',
          sentimentScore: 58,
          operationAdvice: '继续观察买点',
          analysisCount: 2,
          lastAnalysisTime: '2026-03-21T08:00:00Z',
        },
      ],
    });

    vi.mocked(historyApi.getList).mockImplementation((params: { stockCode?: string; startDate?: string } = {}) => {
      if (!Object.prototype.hasOwnProperty.call(params, 'stockCode')) {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 20,
          items: [historyItem],
        });
      }

      return Promise.resolve({
        total: 0,
        page: 1,
        limit: 20,
        items: [],
      });
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(staleReport);

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1, items: [{ ...historyItem, analysisCount: 1, lastAnalysisTime: historyItem.createdAt }],
    });
    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const report = await openSavedReport();
    const historyTrendButton = await within(report).findByRole('button', { name: '历史趋势' });
    fireEvent.click(historyTrendButton);

    const range30Button = await screen.findByRole('button', { name: '近30天' });
    fireEvent.click(range30Button);

    await waitFor(() => {
      expect(screen.getByText('暂无更多同股历史分析')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: '全部历史' })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: '全部历史' }));

    await waitFor(() => {
      expect(screen.queryByText('暂无更多同股历史分析')).not.toBeInTheDocument();
    });
    expect(within(report).getByRole('row', { name: /继续观察买点.*78/ })).toBeVisible();
    expect(within(report).getByRole('button', { name: '查看报告' })).toBeVisible();

    const historyCalls = vi.mocked(historyApi.getList).mock.calls.filter((call) => call[0]?.stockCode === '600519');
    expect(historyCalls).toHaveLength(3);
    expect(historyCalls[1][0]).toHaveProperty('startDate');
    expect(historyCalls[2][0]).not.toHaveProperty('startDate');
  });

  it('renders active task panel content from dashboard state', async () => {
    const activeTask = {
      taskId: 'task-1',
      stockCode: '600519',
      stockName: '贵州茅台',
      status: 'processing' as const,
      progress: 45,
      message: '正在抓取最新行情',
      reportType: 'detailed',
      createdAt: '2026-03-18T08:00:00Z',
    };
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 1,
      pending: 0,
      processing: 1,
      tasks: [activeTask],
    });

    useStockPoolStore.setState({
      activeTasks: [activeTask],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    expect(await screen.findByText('分析任务')).toBeInTheDocument();
    expect(screen.getByText('正在抓取最新行情')).toBeInTheDocument();
  });

  it('excludes watchlist rows with active tasks from pending batch submissions', async () => {
    const activeTask = {
      taskId: 'task-600519',
      stockCode: '600519',
      stockName: '贵州茅台',
      status: 'processing' as const,
      progress: 45,
      message: '正在抓取最新行情',
      reportType: 'detailed' as const,
      createdAt: '2026-03-18T08:00:00Z',
    };
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue(['600519', 'AAPL']);
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 2,
      items: [
        {
          id: 11,
          stockCode: '600519',
          stockName: '贵州茅台',
          reportType: 'detailed',
          sentimentScore: 72,
          operationAdvice: '观察',
          analysisCount: 1,
          lastAnalysisTime: '2026-01-01T09:00:00+08:00',
        },
        {
          id: 12,
          stockCode: 'AAPL',
          stockName: 'Apple',
          reportType: 'detailed',
          sentimentScore: 68,
          operationAdvice: '中性',
          analysisCount: 1,
          lastAnalysisTime: '2026-01-01T09:20:00+08:00',
        },
      ],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.getTasks).mockResolvedValue({
      total: 1,
      pending: 0,
      processing: 1,
      tasks: [activeTask],
    });
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-aapl',
      status: 'pending',
    });

    useStockPoolStore.setState({
      activeTasks: [activeTask],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openWatchlistManagement();

    const analyzePendingButton = screen.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' });
    expect(analyzePendingButton).toBeEnabled();
    fireEvent.click(analyzePendingButton);

    await waitFor(() => {
      expect(analysisApi.analyzeAsync).toHaveBeenCalledWith(expect.objectContaining({
        stockCodes: ['AAPL'],
      }));
    });
    expect(analysisApi.analyzeAsync).toHaveBeenCalledTimes(1);
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[0]?.[0].stockCodes).not.toContain('600519');
  });

  it('triggers reanalyze for the current report even if the search input has other text', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [historyItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(historyReport);
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-re-1',
      status: 'pending',
    });

    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1, items: [{ ...historyItem, analysisCount: 1, lastAnalysisTime: historyItem.createdAt }],
    });
    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const input = screen.getByRole('combobox', { name: '股票代码或名称' });
    fireEvent.change(input, { target: { value: 'AAPL' } });

    const report = await openSavedReport();
    const reanalyzeButton = await within(report).findByRole('button', { name: /重新分析\s+600519/ });
    fireEvent.click(reanalyzeButton);

    // Verify that analyzeAsync is called with the report's stock code, not the search box text
    expect(analysisApi.analyzeAsync).toHaveBeenCalledWith(expect.objectContaining({
      stockCode: '600519',
      originalQuery: '600519',
      forceRefresh: true,
    }));
    expect(vi.mocked(analysisApi.analyzeAsync).mock.calls[0]?.[0]).not.toHaveProperty('reportLanguage');
  });

  it('passes the selected strategy when submitting stock analysis', async () => {
    vi.mocked(agentApi.getSkills).mockResolvedValue({
      default_skill_id: 'bull_trend',
      skills: [
        { id: 'bull_trend', name: '默认多头趋势', description: '趋势分析' },
        { id: 'growth_quality', name: '成长质量', description: '成长股分析' },
      ],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });
    vi.mocked(analysisApi.analyzeAsync).mockResolvedValue({
      taskId: 'task-strategy-1',
      status: 'pending',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole('button', { name: '策略' }));
    fireEvent.click(screen.getByRole('menuitemradio', { name: /成长质量/ }));

    const input = screen.getByRole('combobox', { name: '股票代码或名称' });
    fireEvent.change(input, { target: { value: '600519' } });
    fireEvent.click(screen.getByRole('button', { name: '分析' }));

    await waitFor(() => {
      expect(analysisApi.analyzeAsync).toHaveBeenCalledWith(expect.objectContaining({
        stockCode: '600519',
        skills: ['growth_quality'],
      }));
    });
  });

  it('supports keyboard navigation in the strategy menu', async () => {
    vi.mocked(agentApi.getSkills).mockResolvedValue({
      default_skill_id: 'bull_trend',
      skills: [
        { id: 'bull_trend', name: '默认多头趋势', description: '趋势分析' },
        { id: 'growth_quality', name: '成长质量', description: '成长股分析' },
      ],
    });
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 0,
      page: 1,
      limit: 20,
      items: [],
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    const trigger = await screen.findByRole('button', { name: '策略' });
    fireEvent.keyDown(trigger, { key: 'ArrowDown' });

    const defaultOption = await screen.findByRole('menuitemradio', { name: /默认策略/ });
    await waitFor(() => {
      expect(defaultOption).toHaveFocus();
    });

    const menu = screen.getByRole('menu');
    fireEvent.keyDown(menu, { key: 'ArrowDown' });
    expect(screen.getByRole('menuitemradio', { name: /默认多头趋势/ })).toHaveFocus();

    fireEvent.keyDown(menu, { key: 'End' });
    expect(screen.getByRole('menuitemradio', { name: /成长质量/ })).toHaveFocus();

    fireEvent.keyDown(menu, { key: 'Escape' });
    await waitFor(() => {
      expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    });
    expect(trigger).toHaveFocus();
  });

  it('renders market review history reports with a dedicated markdown view', async () => {
    vi.mocked(historyApi.getList).mockResolvedValue({
      total: 1,
      page: 1,
      limit: 20,
      items: [marketReviewHistoryItem],
    });
    vi.mocked(historyApi.getDetail).mockResolvedValue(marketReviewHistoryReport);
    vi.mocked(historyApi.getMarkdown).mockResolvedValue([
      '# 大盘复盘详情',
      '',
      '## 市场情绪与赚钱效应',
      '',
      '**赚钱效应** 改善',
      '',
      '## 行业/主题轮动',
      '',
      '| 方向 | 状态 |',
      '| --- | --- |',
      '| 半导体 | 轮动增强 |',
    ].join('\n'));

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openSavedReport(/^大盘复盘 MARKET 历史记录$/);
    expect(await screen.findByText('大盘复盘摘要')).toBeVisible();
    expect(screen.queryByRole('heading', { name: '大盘复盘详情' })).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: '市场情绪与赚钱效应' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '行业/主题轮动' })).toBeInTheDocument();
    expect(screen.getByText('赚钱效应')).toBeInTheDocument();
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /重新分析/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '就这份报告提问' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重新复盘' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '大盘复盘历史' })).toBeInTheDocument();
    expect(historyApi.getMarkdown).toHaveBeenCalledWith(marketReviewHistoryReport.meta.id);

    expect(analysisApi.analyzeAsync).not.toHaveBeenCalled();
    expect(navigateMock).not.toHaveBeenCalledWith(expect.stringMatching(/^\/chat/));
  });

  it('clears live market review output when switching to a history report', async () => {
    vi.mocked(historyApi.getList).mockImplementation((params: { reportType?: string } = {}) => {
      if (params.reportType === 'market_review') {
        return Promise.resolve({
          total: 1,
          page: 1,
          limit: 10,
          items: [marketReviewHistoryItem],
        });
      }
      return Promise.resolve({
        total: 1,
        page: 1,
        limit: 20,
        items: [historyItem],
      });
    });
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 1,
          stockCode: '600519',
          stockName: '贵州茅台',
          sentimentScore: 82,
          operationAdvice: '买入',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-18T08:00:00Z',
          reportType: 'detailed',
        },
      ],
    });
    vi.mocked(historyApi.getDetail).mockImplementation((recordId: number) => {
      if (recordId === 2) {
        return Promise.resolve(marketReviewHistoryReport);
      }
      return Promise.resolve(historyReport);
    });
    vi.mocked(historyApi.getMarkdown).mockResolvedValue([
      '# 大盘复盘详情',
      '',
      '## 市场情绪与赚钱效应',
      '',
      '**赚钱效应** 改善',
      '',
      '## 行业/主题轮动',
      '',
      '| 方向 | 状态 |',
      '| --- | --- |',
      '| 半导体 | 轮动增强 |',
    ].join('\n'));
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue({
      status: 'accepted',
      sendNotification: true,
      message: '大盘复盘任务已提交',
      region: 'cn',
      taskId: 'task-1',
    });
    vi.mocked(analysisApi.getStatus).mockResolvedValue({
      taskId: 'task-1',
      status: 'completed',
      marketReviewReport: '市场复盘报告示例文本',
    });

    render(
      <MemoryRouter>
        <HomePage />
      </MemoryRouter>,
    );

    await openMarketReviewOptions();
    fireEvent.click(screen.getByRole('button', { name: '生成大盘复盘' }));

    await waitFor(() => {
      expect(screen.getByText('大盘复盘已完成')).toBeInTheDocument();
      expect(screen.getByText('市场复盘报告示例文本')).toBeInTheDocument();
    });

    const report = screen.getByRole('region', { name: '分析报告' });
    fireEvent.click(within(report).getByRole('button', { name: '返回看板' }));
    await openSavedReport(/^大盘复盘 MARKET 历史记录$/);

    await waitFor(() => {
      expect(screen.queryByText('市场复盘报告示例文本')).not.toBeInTheDocument();
      expect(screen.queryByText('大盘复盘已完成')).not.toBeInTheDocument();
    });
    expect(await screen.findByText('大盘复盘摘要')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: '市场情绪与赚钱效应' })).toBeInTheDocument();
    expect(vi.mocked(historyApi.getDetail)).toHaveBeenCalledWith(2);
  });
});
