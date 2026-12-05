import { expect, test } from '@playwright/test';

// Exercise the real workspace even in a narrow column, with enough rows to scroll.
const rows = [
  { code: '600519', analyzedToday: true, latestItem: { id: 21, stockCode: '600519', stockName: '贵州茅台', sentimentScore: 88, operationAdvice: '买入', analysisCount: 1, lastAnalysisTime: '2026-10-01T09:00:00+08:00' } },
  { code: '00700', analyzedToday: false },
  { code: 'AAPL', analyzedToday: false, activeTask: { taskId: 'aapl-demo', stockCode: 'AAPL', status: 'processing', progress: 25, reportType: 'simple', createdAt: '2026-10-01T09:20:00+08:00' } },
  ...Array.from({ length: 12 }, (_, index) => ({ code: String(600100 + index), analyzedToday: true })),
];

test('watchlist signals stay readable and accessible at sidebar widths', async ({ page }, testInfo) => {
  await page.route('**/api/v1/stocks/watchlist/quotes', (route) => route.fulfill({ json: {
    market_state: 'open',
    updated_at: '2026-12-04T15:30:04Z',
    next_refresh_at: '2026-12-04T16:30:00Z',
    quotes: [{
      stock_code: 'AAPL', current_price: 213.47, change_percent: -1.09,
      fetched_at: '2026-12-04T15:30:04Z', provider_timestamp: null, stale: false,
    }],
  } }));
  await page.route(/\/src\/main\.tsx(?:\?|$)/, (route) => route.fulfill({
    contentType: 'application/javascript',
    body: `
      import React from '/node_modules/.vite/deps/react.js';
      import ReactDOMClient from '/node_modules/.vite/deps/react-dom_client.js';
      import '/src/index.css';
      import { HomeStockWorkspace } from '/src/components/watchlist/HomeStockWorkspace.tsx';
      import { UiLanguageProvider } from '/src/contexts/UiLanguageContext.tsx';
      const noop = async () => {};
      ReactDOMClient.createRoot(document.getElementById('root')).render(React.createElement(UiLanguageProvider, null,
        React.createElement('main', {className: 'min-h-screen bg-background p-4 text-foreground'},
          React.createElement('div', {className: 'flex h-[1100px] w-full md:w-64 lg:w-72'},
            React.createElement(HomeStockWorkspace, {
              activeTab: 'watchlist', onTabChange: noop, watchlistRows: ${JSON.stringify(rows)},
              watchlistLoading: false, watchlistActioning: false, watchlistMessage: null,
              onAddToWatchlist: noop, onRemoveFromWatchlist: noop, onRefreshWatchlist: noop,
              onAnalyzeWatchlist: async (mode) => { document.documentElement.dataset.analysisMode = mode; },
              isBatchAnalyzing: false, batchStatus: null, todayItems: [], isLoadingTodayItems: false,
              todayLoadError: false, watchlistAnalyzedTodayCount: ${rows.filter((row) => row.analyzedToday).length}, historyItems: [],
              isLoadingHistory: false, selectedStockCode: '600519', selectedRecordId: 21,
              onHistoryItemClick: noop
            })
          )
        )
      ));
    `,
  }));
  await page.goto('/');
  const manage = page.getByRole('button', { name: '管理自选' });
  await expect(manage).toHaveAttribute('aria-expanded', 'false');
  const quoteRow = page.getByTestId('watchlist-row-AAPL');
  await expect(quoteRow).toContainText('$213.47');
  await expect(quoteRow).toContainText(/[-−]1\.09%/);
  await expect(page.getByRole('button', { name: '暂无 AAPL 的分析详情，可先分析' })).toHaveAccessibleDescription(
    /^变化：等待首次分析；状态：任务分析中；下一步：等待任务完成/,
  );
  await page.getByRole('button', { name: '分析全部自选', exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('data-analysis-mode', 'all');
  await page.getByRole('button', { name: '补齐今日报告，仅分析今日未分析的股票', exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('data-analysis-mode', 'pending');
  for (const width of [900, 1280, 390]) {
    await page.setViewportSize({ width, height: 1200 });
    const workspace = page.getByTestId('home-stock-workspace');
    const viewport = workspace.getByRole('region', { name: '自选股行情列表' });
    await expect(viewport.getByRole('listitem')).toHaveCount(rows.length);
    await viewport.focus();
    await page.keyboard.press('PageDown');
    await expect.poll(() => viewport.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
    await page.keyboard.press('Home');
    await expect.poll(() => viewport.evaluate((element) => element.scrollTop)).toBe(0);
    for (const code of ['600519', '00700', 'AAPL']) {
      const row = page.getByTestId(`watchlist-row-${code}`);
      await expect(row).toBeVisible();
      await expect(row.getByRole('button')).toHaveAccessibleDescription(/下一步/);
      expect(await row.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    const screenshot = testInfo.outputPath(`watchlist-signals-${width}.png`);
    await workspace.screenshot({ path: screenshot, animations: 'disabled' });
    await testInfo.attach(`watchlist-${width}`, { path: screenshot, contentType: 'image/png' });
  }
});
