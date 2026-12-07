import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { earningsCalendarApi } from '../../../api/earningsCalendar';
import { stockEarningsApi } from '../../../api/stockEarnings';
import { watchlistQuotesApi } from '../../../api/watchlistQuotes';
import { watchlistSessionChartApi } from '../../../api/watchlistSessionChart';
import { watchlistTechnicalChartApi } from '../../../api/watchlistTechnicalChart';
import { UiLanguageProvider } from '../../../contexts/UiLanguageContext';
import { UI_LANGUAGE_STORAGE_KEY } from '../../../utils/uiLanguage';
import { HomeStockWorkspace } from '../HomeStockWorkspace';
import type { HomeWatchlistRow, HomeWorkspaceTab } from '../HomeStockWorkspace';

vi.mock('../../../api/watchlistQuotes', () => ({
  watchlistQuotesApi: { getSnapshot: vi.fn() },
}));

vi.mock('../../../api/earningsCalendar', () => ({
  earningsCalendarApi: { getSnapshot: vi.fn() },
}));
vi.mock('../../../api/stockEarnings', async (original) => ({
  ...await original<typeof import('../../../api/stockEarnings')>(),
  stockEarningsApi: { getHistory: vi.fn(), getCall: vi.fn() },
}));
vi.mock('../../../api/watchlistSessionChart', () => ({ watchlistSessionChartApi: { getChart: vi.fn() } }));
vi.mock('../../../api/watchlistTechnicalChart', () => ({ watchlistTechnicalChartApi: { getChart: vi.fn() } }));

const WATCHLIST_SORT_STORAGE_KEY = 'dsa.watchlist.sort';

function renderedWatchlistOrder() {
  return within(screen.getByTestId('home-stock-workspace-scroll')).getAllByRole('listitem')
    .map((row) => row.dataset.testid?.replace(/^watchlist-row-/, ''));
}

function renderWorkspace({
  watchlistRows,
  selectedRecordId,
  selectedStockCode,
  selectedAssetType,
  activeTab = 'watchlist',
  language = 'zh',
  watchlistLoaded = true,
  watchlistRefreshFailed = false,
}: {
  watchlistRows: HomeWatchlistRow[];
  selectedRecordId?: number;
  selectedStockCode?: string;
  selectedAssetType?: 'stock' | 'index' | null;
  activeTab?: HomeWorkspaceTab;
  language?: 'zh' | 'en';
  watchlistLoaded?: boolean;
  watchlistRefreshFailed?: boolean;
}) {
  const onHistoryItemClick = vi.fn();
  const onRemoveFromWatchlist = vi.fn().mockResolvedValue(undefined);
  const onAddToWatchlist = vi.fn().mockResolvedValue(undefined);
  const onRefreshWatchlist = vi.fn().mockResolvedValue(undefined);
  const onAnalyzeWatchlist = vi.fn().mockResolvedValue(undefined);
  window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, language);

  const renderView = (rows: HomeWatchlistRow[]) => (
    <UiLanguageProvider>
      <HomeStockWorkspace
        activeTab={activeTab}
        onTabChange={vi.fn()}
        watchlistRows={rows}
        watchlistLoading={false}
        watchlistLoaded={watchlistLoaded}
        watchlistRefreshFailed={watchlistRefreshFailed}
        watchlistActioning={false}
        watchlistMessage={null}
        onAddToWatchlist={onAddToWatchlist}
        onRemoveFromWatchlist={onRemoveFromWatchlist}
        onRefreshWatchlist={onRefreshWatchlist}
        onAnalyzeWatchlist={onAnalyzeWatchlist}
        isBatchAnalyzing={false}
        batchStatus={null}
        todayItems={[]}
        isLoadingTodayItems={false}
        todayLoadError={false}
        watchlistAnalyzedTodayCount={rows.filter((row) => row.analyzedToday).length}
        historyItems={[]}
        isLoadingHistory={false}
        selectedStockCode={selectedStockCode}
        selectedAssetType={selectedAssetType ?? null}
        selectedRecordId={selectedRecordId}
        onHistoryItemClick={onHistoryItemClick}
      />
    </UiLanguageProvider>
  );
  const view = render(renderView(watchlistRows));

  return {
    onHistoryItemClick,
    onAddToWatchlist,
    onRefreshWatchlist,
    onAnalyzeWatchlist,
    onRemoveFromWatchlist,
    unmount: view.unmount,
    rerenderWatchlistRows: (rows: HomeWatchlistRow[]) => view.rerender(renderView(rows)),
  };
}

describe('HomeStockWorkspace', () => {
  beforeEach(() => {
    window.localStorage.removeItem(WATCHLIST_SORT_STORAGE_KEY);
    vi.mocked(watchlistQuotesApi.getSnapshot).mockReset();
    vi.mocked(watchlistQuotesApi.getSnapshot).mockImplementation(() => new Promise(() => undefined));
    vi.mocked(earningsCalendarApi.getSnapshot).mockReset();
    vi.mocked(earningsCalendarApi.getSnapshot).mockImplementation(() => new Promise(() => undefined));
    vi.mocked(stockEarningsApi.getHistory).mockReset();
    vi.mocked(stockEarningsApi.getCall).mockReset();
    vi.mocked(watchlistTechnicalChartApi.getChart).mockReset().mockImplementation(() => new Promise(() => undefined));
    vi.mocked(watchlistSessionChartApi.getChart).mockReset().mockImplementation(() => new Promise(() => undefined));
  });

  afterEach(() => window.localStorage.removeItem(WATCHLIST_SORT_STORAGE_KEY));

  it('opens earnings for an eligible watchlist stock without requiring a saved report', async () => {
    vi.mocked(stockEarningsApi.getHistory).mockResolvedValue({
      symbol: 'AAPL', reportId: null, asOf: '2026-12-04T22:00:00Z', source: 'sec_edgar',
      status: 'unavailable', reason: 'no_verified_quarters', quarters: [],
    });
    const workspace = renderWorkspace({ watchlistRows: [
      { code: 'AAPL', stockName: 'Apple', analyzedToday: false },
      { code: 'SPX', assetType: 'index', analyzedToday: false },
    ] });
    expect(stockEarningsApi.getHistory).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: '查看 SPX 财报' })).not.toBeInTheDocument();
    const button = screen.getByRole('button', { name: '查看 AAPL 财报' });
    button.focus();
    fireEvent.click(button);
    const drawer = screen.getByRole('dialog', { name: '历史财报 · Apple (AAPL)' });
    expect(await within(drawer).findByText('暂无可核实的季度财报。')).toBeVisible();
    expect(stockEarningsApi.getHistory).toHaveBeenCalledExactlyOnceWith('AAPL', null, expect.any(AbortSignal));
    expect(stockEarningsApi.getCall).not.toHaveBeenCalled();
    expect(workspace.onHistoryItemClick).not.toHaveBeenCalled();
    fireEvent.keyDown(drawer, { key: 'Escape' });
    expect(button).toHaveFocus();
  });

  it('shows the latest saved advice beside the symbol and preserves explicit missing advice', () => {
    const stockDate = '2026-12-04T09:15:00-05:00';
    const rows: HomeWatchlistRow[] = [
      { code: 'MSFT', analyzedToday: true, latestItem: {
        id: 12, stockCode: 'MSFT', stockName: 'Microsoft', analysisCount: 1,
        action: 'watch', operationAdvice: 'buy', lastAnalysisTime: stockDate,
      } },
      { code: 'BRK-B', analyzedToday: false, latestItem: {
        id: 13, stockCode: 'BRK.B', analysisCount: 1, operationAdvice: 'trim', lastAnalysisTime: stockDate,
      } },
      { code: 'NVDA', analyzedToday: true, latestItem: {
        id: 14, stockCode: 'NVDA', analysisCount: 1, action: null, operationAdvice: 'buy',
      } },
      { code: 'AMZN', analyzedToday: false },
    ];
    const workspace = renderWorkspace({ watchlistRows: rows });
    const microsoft = within(screen.getByTestId('watchlist-row-MSFT'));
    expect(microsoft.getByText('MSFT').parentElement).toContainElement(microsoft.getByText('观望'));
    expect(microsoft.getByText('观望')).toHaveAttribute('title', expect.stringMatching(/^上次报告建议：观望 · \d{4}/));
    expect(microsoft.getByRole('button', { pressed: false })).toHaveAccessibleDescription(expect.stringContaining('上次报告建议：观望'));
    expect(within(screen.getByTestId('watchlist-row-BRK-B')).getByText('减仓')).toHaveAttribute('data-previous', 'true');
    const nvidia = within(screen.getByTestId('watchlist-row-NVDA'));
    expect(nvidia.getByText('暂无建议')).toBeVisible();
    expect(nvidia.queryByText('买入')).toBeNull();
    expect(within(screen.getByTestId('watchlist-row-AMZN')).queryByText('暂无建议')).toBeNull();

    workspace.rerenderWatchlistRows(rows.map((row) => row.code === 'MSFT' ? { ...row, isTodayStatusLoading: true } : row));
    expect(within(screen.getByTestId('watchlist-row-MSFT')).getByText('观望')).toBeVisible();
  });

  it.each([['us', 'AAPL'], ['cn', '600519']])('uses a %s stock example for an empty watchlist', (market, ticker) => {
    vi.stubEnv('VITE_DSA_DEFAULT_MARKET', market);
    try {
      renderWorkspace({ watchlistRows: [] });

      expect(screen.getByRole('textbox', { name: `添加代码，如 ${ticker}` })).toHaveAttribute('placeholder', `添加代码，如 ${ticker}`);
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it('loads the watchlist calendar on request and describes the enabled hourly and closing jobs', async () => {
    vi.mocked(watchlistQuotesApi.getSnapshot).mockResolvedValue({
      marketState: 'closed', quotes: [], nextRefreshAt: null, updatedAt: null,
      hourlyAnalysisEnabled: true, afterCloseReviewDelayMinutes: 16,
    });
    renderWorkspace({
      watchlistRows: [
        { code: 'aapl.us', analyzedToday: false },
        { code: 'BRK-B', analyzedToday: false },
        { code: '600519', analyzedToday: false },
        { code: 'NDX', assetType: 'index', analyzedToday: false },
        { code: 'DJI', analyzedToday: false },
      ],
    });

    expect(earningsCalendarApi.getSnapshot).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('更新安排与财报'));
    expect(await screen.findByRole('region', { name: '财报日历' })).toBeVisible();
    expect(earningsCalendarApi.getSnapshot).toHaveBeenCalledWith(['AAPL', 'BRK.B'], expect.any(AbortSignal));
    expect(await screen.findByText('美股个股分析从常规开盘起每小时运行一次。')).toBeVisible();
    expect(screen.getByText(/美股收盘 16 分钟后/)).toBeVisible();
  });

  it('preserves the existing scroll-shell contract for today content', () => {
    renderWorkspace({ watchlistRows: [], activeTab: 'today' });

    const workspace = screen.getByTestId('home-stock-workspace');
    expect(workspace).toHaveClass('home-stock-scroll-shell');
    expect(workspace).not.toHaveClass('overflow-hidden');
    expect(screen.getByTestId('home-stock-workspace-scroll')).toHaveClass('overscroll-y-contain', 'touch-pan-y');
  });

  it('uses the same mobile scroll-shell contract around history and StockBar', () => {
    renderWorkspace({ watchlistRows: [], activeTab: 'history' });

    const workspace = screen.getByTestId('home-stock-workspace');
    const stockBar = screen.getByTestId('home-stock-bar');
    expect(workspace).toHaveClass('home-stock-scroll-shell');
    expect(workspace).not.toHaveClass('overflow-hidden');
    expect(stockBar).toHaveClass('glass-card', 'home-stock-scroll-shell', 'min-h-0');
    expect(stockBar).not.toHaveClass('overflow-hidden');
    expect(screen.getByTestId('home-stock-bar-scroll')).toHaveClass('touch-pan-y');
  });

  it('opens the latest watchlist detail from a native button and keeps the row selected', () => {
    const { onHistoryItemClick } = renderWorkspace({
      watchlistRows: [{
        code: '600519',
        analyzedToday: true,
        latestItem: {
          id: 21,
          stockCode: '600519',
          stockName: '贵州茅台',
          sentimentScore: 88,
          operationAdvice: '买入',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-19T09:00:00+08:00',
        },
      }],
      selectedRecordId: 21,
    });

    const row = screen.getByRole('button', { name: '打开 600519 最新分析详情' });
    fireEvent.click(row);

    expect(onHistoryItemClick).toHaveBeenCalledWith(21);
    expect(row.tagName).toBe('BUTTON');
    expect(row).toHaveAttribute('aria-pressed', 'true');
  });

  it('shows the signed cached quotes and Eastern update time for US rows', async () => {
    const fetchedAt = '2026-03-09T14:31:00Z';
    vi.mocked(watchlistQuotesApi.getSnapshot).mockResolvedValue({
      marketState: 'open',
      updatedAt: fetchedAt,
      nextRefreshAt: '2026-03-09T15:30:00Z',
      quotes: [
        { stockCode: 'AAPL', currentPrice: 189.25, changePercent: 1.25, fetchedAt, providerTimestamp: '2026-03-09T14:29:00Z', stale: false },
        { stockCode: 'MSFT', currentPrice: 440.10, changePercent: -0.98, fetchedAt, stale: true },
        { stockCode: 'NVDA', currentPrice: 0, changePercent: null, fetchedAt, stale: false },
      ],
    });

    renderWorkspace({
      language: 'en',
      watchlistRows: ['AAPL.US', 'MSFT', 'NVDA', '600519'].map((code) => ({ code, analyzedToday: false })),
    });

    expect(await screen.findByText('Quote coverage 2/3')).toBeVisible();
    expect(screen.getByText(/Cache updated .*10:31 ET/)).toBeVisible();
    const appleRow = within(screen.getByTestId('watchlist-row-AAPL.US'));
    expect(appleRow.getByText('$189.25')).toBeVisible();
    expect(appleRow.getByText('+1.25%')).toBeVisible();
    expect(appleRow.getByText(/Quote time .*10:29 ET/, { selector: 'time' })).toHaveAttribute('datetime', '2026-03-09T14:29:00Z');
    expect(appleRow.getByRole('button', { name: /No analysis details for AAPL/ })).toHaveAccessibleDescription(
      /Quote \$189\.25 · Daily change \+1\.25%/,
    );
    const microsoftRow = within(screen.getByTestId('watchlist-row-MSFT'));
    expect(microsoftRow.getByText('-0.98%')).toBeVisible();
    expect(microsoftRow.getByText('Older quote')).toBeVisible();
    expect(microsoftRow.getByText(/Cache fetched .*10:31 ET/, { selector: 'time' })).toHaveAttribute('datetime', fetchedAt);
    expect(within(screen.getByTestId('watchlist-row-NVDA')).getByText('Quote unavailable')).toBeVisible();
    expect(within(screen.getByTestId('watchlist-row-600519')).queryByText('Quote unavailable')).not.toBeInTheDocument();
  });

  it('counts breadth only from finite, current changes for unique matching US symbols', async () => {
    const fetchedAt = '2026-03-09T14:31:00Z';
    vi.mocked(watchlistQuotesApi.getSnapshot).mockResolvedValue({
      marketState: 'open', updatedAt: fetchedAt, nextRefreshAt: null,
      quotes: [
        { stockCode: 'AAPL', currentPrice: 180, changePercent: 1.2, fetchedAt, stale: false },
        { stockCode: 'MSFT', currentPrice: 400, changePercent: -1.1, fetchedAt, stale: false },
        { stockCode: 'NVDA', currentPrice: 120, changePercent: 0, fetchedAt, stale: false },
        { stockCode: 'AMD', currentPrice: 110, changePercent: Number.NaN, fetchedAt, stale: false },
        { stockCode: 'TSLA', currentPrice: 280, changePercent: 1.9, fetchedAt, stale: true },
        { stockCode: 'AMZN', currentPrice: 201, changePercent: 9, fetchedAt, stale: false },
      ],
    });

    renderWorkspace({ language: 'en', watchlistRows: ['AAPL', 'AAPL.US', 'MSFT', 'NVDA', 'AMD', 'TSLA', '600519']
      .map((code) => ({ code, analyzedToday: false })) });

    const breadth = within(await screen.findByRole('figure', { name: 'Watchlist breadth' }));
    expect(breadth.getByText('Daily change coverage 3/5')).toBeVisible();
    expect(breadth.getByText('Up 1')).toBeVisible();
    expect(breadth.getByText('Flat 1')).toBeVisible();
    expect(breadth.getByText('Down 1')).toBeVisible();
    expect(within(screen.getByTestId('watchlist-row-NVDA')).getByRole('button', { pressed: false })).toHaveAccessibleDescription(/Daily change 0\.00% · Flat/);
    expect(within(screen.getByTestId('watchlist-row-AMD')).queryByText(/NaN/)).not.toBeInTheDocument();
  });

  it('offers native symbol sorting before quotes arrive, saves the preference and restores the original order', () => {
    const codes = ['TSLA', 'MSFT', 'AAPL', 'NVDA'];
    const watchlistRows = codes.map((code) => ({ code, analyzedToday: false }));
    const first = renderWorkspace({ watchlistRows });
    const sort = screen.getByRole('combobox', { name: '排序' });

    expect(sort.tagName).toBe('SELECT');
    expect(sort).toBeEnabled();
    expect(sort).toHaveValue('original');
    expect(renderedWatchlistOrder()).toEqual(codes);
    fireEvent.change(sort, { target: { value: 'symbol-asc' } });
    expect(renderedWatchlistOrder()).toEqual(['AAPL', 'MSFT', 'NVDA', 'TSLA']);
    fireEvent.change(sort, { target: { value: 'symbol-desc' } });
    expect(renderedWatchlistOrder()).toEqual(['TSLA', 'NVDA', 'MSFT', 'AAPL']);
    expect(window.localStorage.getItem(WATCHLIST_SORT_STORAGE_KEY)).toBe('symbol-desc');
    first.unmount();

    renderWorkspace({ watchlistRows, language: 'en' });
    const restored = screen.getByRole('combobox', { name: 'Sort by' });
    expect(restored).toHaveValue('symbol-desc');
    expect(renderedWatchlistOrder()).toEqual(['TSLA', 'NVDA', 'MSFT', 'AAPL']);
    fireEvent.change(restored, { target: { value: 'original' } });
    expect(renderedWatchlistOrder()).toEqual(codes);
  });

  it('sorts displayed prices and changes with stable ties and unavailable values last in both directions', async () => {
    const fetchedAt = '2026-03-09T14:31:00Z';
    vi.mocked(watchlistQuotesApi.getSnapshot).mockResolvedValue({
      marketState: 'open', updatedAt: fetchedAt, nextRefreshAt: null,
      quotes: [
        { stockCode: 'AMD', currentPrice: 120, changePercent: 0, fetchedAt, stale: false },
        { stockCode: 'META', currentPrice: Number.POSITIVE_INFINITY, changePercent: 19, fetchedAt, stale: false },
        { stockCode: 'MSFT', currentPrice: 200, changePercent: -1.1, fetchedAt, stale: true },
        { stockCode: 'AAPL', currentPrice: 120, changePercent: Number.NaN, fetchedAt, stale: false },
        { stockCode: 'TSLA', currentPrice: 0, changePercent: 9, fetchedAt, stale: false },
        { stockCode: 'AMZN', currentPrice: 180, changePercent: 2.22, fetchedAt, stale: false },
        { stockCode: 'NVDA', currentPrice: 300, changePercent: 2.22, fetchedAt, stale: false },
      ],
    });
    const codes = ['TSLA', 'NVDA', 'AAPL', 'AMD', 'MSFT', 'META', 'GOOG', 'AMZN'];
    renderWorkspace({ language: 'en', watchlistRows: codes.map((code) => ({ code, analyzedToday: false })) });
    await screen.findByText('$300.00');
    const sort = screen.getByRole('combobox', { name: 'Sort by' });

    fireEvent.change(sort, { target: { value: 'price-desc' } });
    expect(renderedWatchlistOrder()).toEqual(['NVDA', 'MSFT', 'AMZN', 'AAPL', 'AMD', 'TSLA', 'META', 'GOOG']);
    fireEvent.change(sort, { target: { value: 'price-asc' } });
    expect(renderedWatchlistOrder()).toEqual(['AAPL', 'AMD', 'AMZN', 'MSFT', 'NVDA', 'TSLA', 'META', 'GOOG']);
    fireEvent.change(sort, { target: { value: 'change-desc' } });
    expect(renderedWatchlistOrder()).toEqual(['NVDA', 'AMZN', 'AMD', 'MSFT', 'TSLA', 'AAPL', 'META', 'GOOG']);
    fireEvent.change(sort, { target: { value: 'change-asc' } });
    expect(renderedWatchlistOrder()).toEqual(['MSFT', 'AMD', 'NVDA', 'AMZN', 'TSLA', 'AAPL', 'META', 'GOOG']);
  });

  it('switches ranking, values and coverage to the selected trading session', async () => {
    const fetchedAt = '2026-12-04T23:30:00Z';
    const sessionDate = '2026-12-04';
    const pre = { price: 145, changePercent: 2, providerTimestamp: '2026-12-04T13:00:00Z', sessionDate, source: 'alpaca_iex' };
    const post = { ...pre, price: 140, changePercent: null, providerTimestamp: fetchedAt };
    vi.mocked(watchlistQuotesApi.getSnapshot).mockResolvedValue({
      marketState: 'closed', sessionDate, updatedAt: fetchedAt, nextRefreshAt: null,
      quotes: [
        { stockCode: 'AAPL', currentPrice: 150, changePercent: 5, fetchedAt, stale: false, postMarket: post,
          preMarket: { ...pre, sessionDate: '2026-12-03', price: 999 } },
        { stockCode: 'NVDA', currentPrice: null, changePercent: null, fetchedAt, stale: true,
          preMarket: pre, postMarket: { ...post, price: 138, changePercent: -1 } },
      ],
    });
    renderWorkspace({ language: 'en', watchlistRows: ['AAPL', 'NVDA'].map((code) => ({ code, analyzedToday: false })) });
    await screen.findByText('$150.00');
    fireEvent.change(screen.getByRole('combobox', { name: 'Sort by' }), { target: { value: 'change-desc' } });
    expect(renderedWatchlistOrder()).toEqual(['AAPL', 'NVDA']);
    fireEvent.click(screen.getByRole('button', { name: 'Pre-market' }));
    expect(renderedWatchlistOrder()).toEqual(['NVDA', 'AAPL']);
    expect(screen.getByText('$145.00')).toBeVisible();
    expect(screen.getByText('Alpaca IEX')).toBeVisible();
    expect(screen.getByText('No quote for this session')).toBeVisible();
    expect(screen.queryByText('$999.00')).not.toBeInTheDocument();
    expect(screen.queryByText('$150.00')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'After hours' }));
    expect(renderedWatchlistOrder()).toEqual(['NVDA', 'AAPL']);
    expect(screen.getByText('$140.00')).toBeVisible();
    expect(within(screen.getByTestId('watchlist-row-AAPL')).queryByText('0.00%')).not.toBeInTheDocument();
    const openChart = screen.getByRole('button', { name: 'View NVDA candlestick chart' });
    expect(openChart).toHaveAttribute('aria-haspopup', 'dialog');
    fireEvent.click(openChart);
    const dialog = screen.getByRole('dialog', { name: 'Candlestick chart · NVDA' });
    expect(watchlistTechnicalChartApi.getChart).toHaveBeenLastCalledWith('NVDA', '1d', expect.any(AbortSignal));
    fireEvent.click(within(dialog).getByRole('button', { name: '5 minutes' }));
    expect(watchlistSessionChartApi.getChart).toHaveBeenLastCalledWith('NVDA', null, 'all', expect.any(AbortSignal));
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'After hours' })).toHaveAttribute('aria-pressed', 'true');
    expect(watchlistQuotesApi.getSnapshot).toHaveBeenCalledOnce();
  });

  it('reorders rows when new quotes arrive without changing the selected ordering', async () => {
    const fetchedAt = '2026-03-09T14:31:00Z';
    const market = { marketState: 'open', updatedAt: fetchedAt, nextRefreshAt: null } as const;
    const apple = { stockCode: 'AAPL', currentPrice: 101, changePercent: null, fetchedAt, stale: false };
    const microsoft = { stockCode: 'MSFT', currentPrice: 180, changePercent: null, fetchedAt, stale: false };
    vi.mocked(watchlistQuotesApi.getSnapshot)
      .mockResolvedValueOnce({ ...market, quotes: [apple, microsoft] })
      .mockResolvedValueOnce({ ...market, quotes: [{ ...apple, currentPrice: 220 }, microsoft] });
    const { onRefreshWatchlist } = renderWorkspace({
      language: 'en', watchlistRows: ['AAPL', 'MSFT'].map((code) => ({ code, analyzedToday: false })),
    });
    await screen.findByText('$180.00');
    const sort = screen.getByRole('combobox', { name: 'Sort by' });
    fireEvent.change(sort, { target: { value: 'price-desc' } });
    expect(renderedWatchlistOrder()).toEqual(['MSFT', 'AAPL']);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh watchlist items' }));
    await screen.findByText('$220.00');
    expect(renderedWatchlistOrder()).toEqual(['AAPL', 'MSFT']);
    expect(sort).toHaveValue('price-desc');
    expect(onRefreshWatchlist).toHaveBeenCalledOnce();
  });

  it('shows all rows and batch actions before watchlist management is opened', async () => {
    const { onAddToWatchlist, onAnalyzeWatchlist, onRefreshWatchlist, onRemoveFromWatchlist } = renderWorkspace({
      watchlistRows: ['AAPL', 'MSFT', 'NVDA', 'AMD', 'TSLA', 'META', 'GOOGL'].map((code) => ({ code, analyzedToday: false })),
    });

    const region = screen.getByRole('region', { name: '自选股行情列表' });
    expect(region).toHaveAttribute('tabindex', '0');
    expect(region).toContainElement(screen.getByTestId('watchlist-row-GOOGL'));
    const list = within(region).getByRole('list', { name: '自选股' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(7);
    expect(region).not.toHaveClass('overscroll-y-contain');
    expect(region).not.toContainElement(screen.getByText('更新安排与财报'));
    const batch = screen.getByRole('group', { name: '自选股批量分析' });
    expect(region).not.toContainElement(batch);
    fireEvent.click(within(batch).getByRole('button', { name: '分析全部自选' }));
    fireEvent.click(within(batch).getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票' }));
    expect(onAnalyzeWatchlist.mock.calls).toEqual([['all'], ['pending']]);
    expect(screen.queryByRole('button', { name: '从自选股移除 AAPL' })).not.toBeInTheDocument();

    const manage = screen.getByRole('button', { name: '管理自选' });
    fireEvent.click(manage);
    expect(manage).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(within(region).getByRole('button', { name: '从自选股移除 GOOGL' }));
    expect(screen.getAllByRole('button', { name: '分析全部自选' })).toHaveLength(1);
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: ' SPY ' } });
    fireEvent.click(screen.getByRole('button', { name: '添加自选股' }));
    fireEvent.click(screen.getByRole('button', { name: '刷新自选股列表' }));
    expect(onRemoveFromWatchlist).toHaveBeenCalledWith('GOOGL');
    expect(onAddToWatchlist).toHaveBeenCalledWith('SPY');
    expect(onRefreshWatchlist).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(input).toHaveValue(''));
  });

  it('offers retry for an initial watchlist failure without claiming the list is empty', () => {
    const { onRefreshWatchlist } = renderWorkspace({ watchlistRows: [], watchlistLoaded: false, watchlistRefreshFailed: true });

    expect(screen.getByText('暂时无法读取自选股')).toBeVisible();
    expect(screen.queryByText('暂无自选股')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRefreshWatchlist).toHaveBeenCalledOnce();
  });

  it('shows change state and next-action signals for watchlist rows', () => {
    renderWorkspace({
      watchlistRows: [
        {
          code: '600519',
          analyzedToday: true,
          latestItem: {
            id: 21,
            stockCode: '600519',
            stockName: '贵州茅台',
            sentimentScore: 88,
            operationAdvice: '买入',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-19T09:00:00+08:00',
          },
        },
        {
          code: '00700',
          analyzedToday: false,
          latestItem: {
            id: 22,
            stockCode: '00700',
            stockName: '腾讯控股',
            sentimentScore: 68,
            operationAdvice: 'neutral',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-18T09:00:00+08:00',
          },
        },
        {
          code: 'AAPL',
          analyzedToday: false,
          activeTask: {
            taskId: 'task-aapl',
            stockCode: 'AAPL',
            status: 'processing',
            progress: 25,
            reportType: 'simple',
            createdAt: '2026-03-19T09:20:00+08:00',
          },
        },
      ],
    });

    fireEvent.click(screen.getByRole('button', { name: '管理自选' }));
    const analyzedRow = within(screen.getByTestId('watchlist-row-600519'));
    expect(analyzedRow.getByText('今日已更新')).toBeInTheDocument();
    const analyzedButton = analyzedRow.getByRole('button', { name: '打开 600519 最新分析详情' });
    expect(analyzedButton).toHaveAccessibleDescription(expect.stringContaining(
      '变化：今日已更新；状态：已完成；下一步：打开最新报告 上次报告建议：买入',
    ));

    const staleRow = within(screen.getByTestId('watchlist-row-00700'));
    expect(staleRow.getByText('待更新')).toBeInTheDocument();
    expect(staleRow.getByRole('button', { name: '打开 00700 最新分析详情' })).toHaveAccessibleDescription(
      expect.stringContaining('变化：有历史报告；状态：待更新；下一步：运行今日分析 上次报告建议：暂无建议'),
    );

    const taskRow = within(screen.getByTestId('watchlist-row-AAPL'));
    expect(taskRow.getByText('任务分析中')).toBeVisible();
    expect(taskRow.getByRole('button', { name: '暂无 AAPL 的分析详情，可先分析' })).toHaveAccessibleDescription(
      '变化：等待首次分析；状态：任务分析中；下一步：等待任务完成 等待报价',
    );
  });

  it('keeps asset-aware selection while excluding a running index from the pending count', () => {
    renderWorkspace({
      selectedStockCode: '000016',
      selectedAssetType: 'stock',
      watchlistRows: [
        { code: '000016', assetType: 'stock', analyzedToday: false },
        { code: '000016.SH', assetType: 'index', identityKey: 'sh000016', analyzedToday: false,
          activeTask: { taskId: 'index-task', stockCode: 'sh000016', status: 'processing', progress: 25,
            reportType: 'simple', createdAt: '2026-10-01T09:20:00+08:00' } },
      ],
    });
    fireEvent.click(screen.getByRole('button', { name: '管理自选' }));
    expect(screen.getByText('今日待分析 1')).toBeVisible();
    expect(screen.getByRole('button', { name: '暂无 000016 的分析详情，可先分析' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: '暂无 000016.SH 的分析详情，可先分析' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: '暂无 000016.SH 的分析详情，可先分析' })).toHaveAccessibleDescription(
      '变化：等待首次分析；状态：任务分析中；下一步：等待任务完成',
    );
  });

  it('localizes watchlist signal descriptions for assistive technology', () => {
    renderWorkspace({
      language: 'en',
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
        latestItem: {
          id: 22,
          stockCode: 'AAPL',
          stockName: 'Apple',
          sentimentScore: 68,
          operationAdvice: 'neutral',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-18T09:00:00+08:00',
        },
      }],
    });

    expect(screen.getByRole('button', { name: 'Open the latest analysis details for AAPL' })).toHaveAccessibleDescription(
      expect.stringContaining('Change: Has prior report; State: Pending update; Next action: Run today analysis Awaiting quote Last report advice: No advice'),
    );
  });

  it('shows an explicit notice when a watchlist row has no detail yet', async () => {
    const { onHistoryItemClick } = renderWorkspace({
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
      }],
    });

    const row = screen.getByRole('button', { name: '暂无 AAPL 的分析详情，可先分析' });
    fireEvent.click(row);

    expect(await screen.findByRole('alert')).toHaveTextContent('暂无分析详情，可先分析。');
    expect(onHistoryItemClick).not.toHaveBeenCalled();
  });

  it('shows loading feedback instead of no-detail copy while latest detail lookup is still pending', async () => {
    const { onHistoryItemClick } = renderWorkspace({
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
        isTodayStatusLoading: true,
      }],
    });

    const row = screen.getByRole('button', { name: '正在查找 AAPL 的最新分析详情' });
    fireEvent.click(row);

    expect(await screen.findByRole('alert')).toHaveTextContent('正在查找最新分析详情，请稍候。');
    expect(onHistoryItemClick).not.toHaveBeenCalled();
  });

  it('shows retry feedback instead of no-detail copy when the latest detail lookup failed', async () => {
    const { onHistoryItemClick } = renderWorkspace({
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
        isTodayStatusUnknown: true,
      }],
    });

    const row = screen.getByRole('button', { name: 'AAPL 的最新分析详情暂时无法确认，请稍后重试' });
    fireEvent.click(row);

    expect(await screen.findByRole('alert')).toHaveTextContent('最新分析详情暂时无法确认，请稍后重试。');
    expect(screen.queryByText('暂无分析详情，可先分析。')).not.toBeInTheDocument();
    expect(onHistoryItemClick).not.toHaveBeenCalled();
  });

  it('does not expose a cached detail while the current row status is unsettled', async () => {
    const cachedItem = {
      id: 24,
      stockCode: 'AAPL',
      stockName: 'Apple',
      sentimentScore: 68,
      operationAdvice: 'neutral',
      analysisCount: 1,
      lastAnalysisTime: '2026-03-18T09:20:00+08:00',
    };
    const { onHistoryItemClick, rerenderWatchlistRows } = renderWorkspace({
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
        latestItem: cachedItem,
        isTodayStatusLoading: true,
      }],
    });

    fireEvent.click(screen.getByRole('button', { name: '\u6b63\u5728\u67e5\u627e AAPL \u7684\u6700\u65b0\u5206\u6790\u8be6\u60c5' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('\u6b63\u5728\u67e5\u627e\u6700\u65b0\u5206\u6790\u8be6\u60c5\uff0c\u8bf7\u7a0d\u5019\u3002');
    expect(onHistoryItemClick).not.toHaveBeenCalled();

    rerenderWatchlistRows([{
      code: 'AAPL',
      analyzedToday: false,
      latestItem: cachedItem,
      isTodayStatusUnknown: true,
    }]);
    fireEvent.click(screen.getByRole('button', { name: 'AAPL \u7684\u6700\u65b0\u5206\u6790\u8be6\u60c5\u6682\u65f6\u65e0\u6cd5\u786e\u8ba4\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5' }));
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('\u6700\u65b0\u5206\u6790\u8be6\u60c5\u6682\u65f6\u65e0\u6cd5\u786e\u8ba4\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002');
    });
    expect(onHistoryItemClick).not.toHaveBeenCalled();
  });

  it('clears a loading notice when the same row detail lookup settles', async () => {
    const { rerenderWatchlistRows } = renderWorkspace({
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
        isTodayStatusLoading: true,
      }],
    });

    const row = screen.getByTestId('watchlist-row-AAPL');
    fireEvent.click(row.querySelector('button[aria-pressed]') as HTMLButtonElement);
    expect(await screen.findByRole('alert')).toBeInTheDocument();

    rerenderWatchlistRows([{
      code: 'AAPL',
      analyzedToday: false,
      latestItem: {
        id: 22,
        stockCode: 'AAPL',
        stockName: 'Apple',
        sentimentScore: 72,
        operationAdvice: 'neutral',
        analysisCount: 1,
        lastAnalysisTime: '2026-03-19T09:00:00+08:00',
      },
    }]);

    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(row.querySelector('button[aria-pressed]')).toBeInTheDocument();
  });

  it('clears a no-detail notice when the matching row receives a detail', async () => {
    const { rerenderWatchlistRows } = renderWorkspace({
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
      }],
    });

    fireEvent.click(screen.getByRole('button', { name: '暂无 AAPL 的分析详情，可先分析' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('暂无分析详情，可先分析。');

    rerenderWatchlistRows([{
      code: 'AAPL',
      analyzedToday: true,
      latestItem: {
        id: 23,
        stockCode: 'AAPL',
        stockName: 'Apple',
        sentimentScore: 80,
        operationAdvice: 'buy',
        analysisCount: 1,
        lastAnalysisTime: '2026-03-19T10:00:00+08:00',
      },
    }]);

    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: '打开 AAPL 最新分析详情' })).toBeInTheDocument();
  });

  it('derives an opened notice from the latest row state instead of retaining stale copy', async () => {
    const { rerenderWatchlistRows } = renderWorkspace({
      watchlistRows: [{
        code: 'AAPL',
        analyzedToday: false,
      }],
    });

    const row = screen.getByTestId('watchlist-row-AAPL');
    fireEvent.click(row.querySelector('button[aria-pressed]') as HTMLButtonElement);
    expect(await screen.findByRole('alert')).toHaveTextContent('\u6682\u65e0\u5206\u6790\u8be6\u60c5\uff0c\u53ef\u5148\u5206\u6790\u3002');

    rerenderWatchlistRows([{
      code: 'AAPL',
      analyzedToday: false,
      isTodayStatusLoading: true,
    }]);
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('\u6b63\u5728\u67e5\u627e\u6700\u65b0\u5206\u6790\u8be6\u60c5\uff0c\u8bf7\u7a0d\u5019\u3002');
    });

    rerenderWatchlistRows([{
      code: 'AAPL',
      analyzedToday: false,
      isTodayStatusUnknown: true,
    }]);
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('\u6700\u65b0\u5206\u6790\u8be6\u60c5\u6682\u65f6\u65e0\u6cd5\u786e\u8ba4\uff0c\u8bf7\u7a0d\u540e\u91cd\u8bd5\u3002');
    });
  });

  it('does not bubble delete clicks into detail opening', async () => {
    const { onHistoryItemClick, onRemoveFromWatchlist } = renderWorkspace({
      watchlistRows: [{
        code: '600519',
        analyzedToday: true,
        latestItem: {
          id: 21,
          stockCode: '600519',
          stockName: '贵州茅台',
          sentimentScore: 88,
          operationAdvice: '买入',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-19T09:00:00+08:00',
        },
      }],
    });

    fireEvent.click(screen.getByRole('button', { name: '管理自选' }));
    fireEvent.click(screen.getByRole('button', { name: '从自选股移除 600519' }));

    expect(onRemoveFromWatchlist).toHaveBeenCalledWith('600519');
    expect(onHistoryItemClick).not.toHaveBeenCalled();
  });

  it('keeps the watchlist row selected for equivalent stock-code formats', () => {
    renderWorkspace({
      watchlistRows: [{
        code: 'HK700',
        analyzedToday: true,
        latestItem: {
          id: 88,
          stockCode: '00700',
          stockName: '腾讯控股',
          sentimentScore: 91,
          operationAdvice: '买入',
          analysisCount: 1,
          lastAnalysisTime: '2026-03-19T09:00:00+08:00',
        },
      }],
      selectedStockCode: '00700.HK',
    });

    expect(screen.getByRole('button', { name: '打开 HK700 最新分析详情' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('keeps a same-code stock row selected without selecting the index row', () => {
    renderWorkspace({
      watchlistRows: [
        {
          code: 'sh000016',
          assetType: 'index',
          analyzedToday: true,
          latestItem: {
            id: 31,
            stockCode: 'sh000016',
            stockName: '上证50',
            sentimentScore: 66,
            operationAdvice: '观望',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-19T09:00:00+08:00',
            assetType: 'index',
          },
        },
        {
          code: '000016',
          assetType: 'stock',
          analyzedToday: true,
          latestItem: {
            id: 32,
            stockCode: '000016',
            stockName: '深康佳A',
            sentimentScore: 71,
            operationAdvice: '买入',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-19T09:00:00+08:00',
            assetType: 'stock',
          },
        },
      ],
      selectedStockCode: '000016',
      selectedAssetType: 'stock',
      selectedRecordId: 32,
    });

    const stockRowButton = screen.getByTestId('watchlist-row-000016').querySelector('button[aria-pressed]');
    const indexRowButton = screen.getByTestId('watchlist-row-sh000016').querySelector('button[aria-pressed]');
    expect(stockRowButton).toHaveAttribute('aria-pressed', 'true');
    expect(indexRowButton).toHaveAttribute('aria-pressed', 'false');
  });

  it('selects the index row when the index report is active', () => {
    renderWorkspace({
      watchlistRows: [
        {
          code: 'sh000016',
          assetType: 'index',
          analyzedToday: true,
          latestItem: {
            id: 41,
            stockCode: 'SH000016',
            stockName: '上证50',
            sentimentScore: 66,
            operationAdvice: '观望',
            analysisCount: 2,
            lastAnalysisTime: '2026-03-19T09:00:00+08:00',
            assetType: 'index',
          },
        },
        {
          code: '000016',
          assetType: 'stock',
          analyzedToday: true,
          latestItem: {
            id: 42,
            stockCode: '000016',
            stockName: '深康佳A',
            sentimentScore: 71,
            operationAdvice: '买入',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-19T09:00:00+08:00',
            assetType: 'stock',
          },
        },
      ],
      selectedStockCode: 'sh000016',
      selectedAssetType: 'index',
      selectedRecordId: 41,
    });

    const indexRowButton = screen.getByTestId('watchlist-row-sh000016').querySelector('button[aria-pressed]');
    const stockRowButton = screen.getByTestId('watchlist-row-000016').querySelector('button[aria-pressed]');
    expect(indexRowButton).toHaveAttribute('aria-pressed', 'true');
    expect(stockRowButton).toHaveAttribute('aria-pressed', 'false');
  });

  it('selects an alias-form index row via its registry identity even without a latest detail (PR #2312)', () => {
    renderWorkspace({
      watchlistRows: [
        {
          code: '000016.SH',
          assetType: 'index',
          identityKey: 'sh000016',
          analyzedToday: true,
        },
        {
          code: '000016',
          assetType: 'stock',
          analyzedToday: true,
        },
      ],
      selectedStockCode: 'sh000016',
      selectedAssetType: 'index',
    });

    // No `selectedRecordId` and no latest detail on either row, so selection
    // must come from the identity comparison: the canonical report pairs with
    // the alias row through `identityKey` (HomePage's registry resolution) and
    // never with the bare `000016` stock row.
    const aliasRowButton = screen.getByTestId('watchlist-row-000016.SH').querySelector('button[aria-pressed]');
    const stockRowButton = screen.getByTestId('watchlist-row-000016').querySelector('button[aria-pressed]');
    expect(aliasRowButton).toHaveAttribute('aria-pressed', 'true');
    expect(stockRowButton).toHaveAttribute('aria-pressed', 'false');
  });

  it('keeps the no-detail notice on the triggering index row instead of reusing the same-code stock row detail (PR #2312)', async () => {
    const { onHistoryItemClick } = renderWorkspace({
      watchlistRows: [
        {
          code: '000016',
          assetType: 'stock',
          analyzedToday: true,
          latestItem: {
            id: 99,
            stockCode: '000016',
            stockName: '深康佳A',
            sentimentScore: 70,
            operationAdvice: '买入',
            analysisCount: 1,
            lastAnalysisTime: '2026-03-19T09:00:00+08:00',
            assetType: 'stock',
          },
        },
        {
          code: '000016.SH',
          assetType: 'index',
          analyzedToday: false,
        },
      ],
    });

    fireEvent.click(screen.getByTestId('watchlist-row-000016.SH').querySelector('button[aria-pressed]') as HTMLButtonElement);

    // The index row has no detail yet. The notice carries the triggering row's
    // own code+assetType (000016.SH / index); without that, the shared stock
    // normalization would fold 000016.SH to 000016 and the notice would be
    // swallowed by the stock row (which HAS a detail).
    expect(await screen.findByRole('alert')).toHaveTextContent('暂无分析详情，可先分析。');
    expect(onHistoryItemClick).not.toHaveBeenCalled();
  });
});
