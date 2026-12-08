import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { decisionSignalsApi } from '../../api/decisionSignals';
import { earningsCalendarApi } from '../../api/earningsCalendar';
import { createApiError, createParsedApiError } from '../../api/error';
import { historyApi } from '../../api/history';
import { stockEarningsApi } from '../../api/stockEarnings';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import type { DecisionSignalItem } from '../../types/decisionSignals';
import type { PortfolioSectorDailyPnl } from '../../types/portfolio';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import PortfolioPage from '../PortfolioPage';

const {
  getAccounts,
  getSnapshot,
  getRisk,
  refreshFx,
  listImportBrokers,
  listTrades,
  listCashLedger,
  listCorporateActions,
  createTrade,
  deleteTrade,
  createCashLedger,
  deleteCashLedger,
  createCorporateAction,
  deleteCorporateAction,
  parseCsvImport,
  commitCsvImport,
  createAccount,
  deleteAccount,
  analyzePosition,
  listDecisionSignals,
  getLatestDecisionSignals,
} = vi.hoisted(() => ({
  getAccounts: vi.fn(),
  getSnapshot: vi.fn(),
  getRisk: vi.fn(),
  refreshFx: vi.fn(),
  listImportBrokers: vi.fn(),
  listTrades: vi.fn(),
  listCashLedger: vi.fn(),
  listCorporateActions: vi.fn(),
  createTrade: vi.fn(),
  deleteTrade: vi.fn(),
  createCashLedger: vi.fn(),
  deleteCashLedger: vi.fn(),
  createCorporateAction: vi.fn(),
  deleteCorporateAction: vi.fn(),
  parseCsvImport: vi.fn(),
  commitCsvImport: vi.fn(),
  createAccount: vi.fn(),
  deleteAccount: vi.fn(),
  analyzePosition: vi.fn(),
  listDecisionSignals: vi.fn(),
  getLatestDecisionSignals: vi.fn(),
}));

vi.mock('../../api/decisionSignals', () => ({
  decisionSignalsApi: {
    list: listDecisionSignals,
    getLatest: getLatestDecisionSignals,
  },
}));

vi.mock('../../api/earningsCalendar', () => ({
  earningsCalendarApi: { getSnapshot: vi.fn() },
}));

vi.mock('../../api/history', () => ({ historyApi: { getMarkdown: vi.fn() } }));

vi.mock('../../api/portfolio', () => ({
  portfolioApi: {
    getAccounts,
    getSnapshot,
    getRisk,
    refreshFx,
    listImportBrokers,
    listTrades,
    listCashLedger,
    listCorporateActions,
    createTrade,
    deleteTrade,
    createCashLedger,
    deleteCashLedger,
    createCorporateAction,
    deleteCorporateAction,
    parseCsvImport,
    commitCsvImport,
    createAccount,
    deleteAccount,
    analyzePosition,
  },
}));

type AccountItem = {
  id: number;
  name: string;
  market?: 'cn' | 'hk' | 'us' | 'jp' | 'kr' | 'tw';
  baseCurrency?: string;
};

function makeAccounts(items: AccountItem[] = [{ id: 1, name: 'Main' }]) {
  return {
    accounts: items.map((item) => ({
      id: item.id,
      name: item.name,
      broker: 'Demo',
      market: item.market ?? 'us',
      baseCurrency: item.baseCurrency ?? 'CNY',
      isActive: true,
      ownerId: null,
      createdAt: '2026-03-19T00:00:00Z',
      updatedAt: '2026-03-19T00:00:00Z',
    })),
  };
}

function makeSnapshot(options: {
  accountId?: number;
  fxStale?: boolean;
  accountCount?: number;
  dataQuality?: string;
  limitations?: string[];
  positions?: Array<Record<string, unknown>>;
} = {}) {
  const accountId = options.accountId ?? 1;
  return {
    asOf: '2026-03-19',
    costMethod: 'fifo' as const,
    currency: 'CNY',
    accountCount: options.accountCount ?? 1,
    totalCash: 1000,
    totalMarketValue: 2000,
    totalEquity: 3000,
    realizedPnl: 0,
    unrealizedPnl: 0,
    feeTotal: 0,
    taxTotal: 0,
    fxStale: options.fxStale ?? true,
    dataQuality: options.dataQuality ?? 'ok',
    limitations: options.limitations ?? [],
    accounts: [
      {
        accountId,
        accountName: `Account ${accountId}`,
        ownerId: null,
        broker: 'Demo',
        market: 'us',
        baseCurrency: 'CNY',
        asOf: '2026-03-19',
        costMethod: 'fifo' as const,
        totalCash: 1000,
        totalMarketValue: 2000,
        totalEquity: 3000,
        realizedPnl: 0,
        unrealizedPnl: 0,
        feeTotal: 0,
        taxTotal: 0,
        fxStale: options.fxStale ?? true,
        positions: options.positions ?? [],
      },
    ],
  };
}

function makePosition(overrides: Record<string, unknown> = {}) {
  return {
    symbol: '600519',
    market: 'cn',
    currency: 'CNY',
    quantity: 1,
    avgCost: 1500,
    totalCost: 1500,
    lastPrice: 1600,
    marketValueBase: 1600,
    unrealizedPnlBase: 100,
    unrealizedPnlPct: 6.67,
    valuationCurrency: 'CNY',
    priceSource: 'history_close',
    priceDate: '2026-06-17',
    priceStale: false,
    priceAvailable: true,
    ...overrides,
  };
}

function makeRisk(overrides: Record<string, unknown> = {}) {
  return {
    asOf: '2026-03-19',
    accountId: null,
    costMethod: 'fifo' as const,
    currency: 'CNY',
    thresholds: {},
    concentration: {
      totalMarketValue: 0,
      topWeightPct: 0,
      alert: false,
      topPositions: [],
    },
    sectorConcentration: {
      totalMarketValue: 0,
      topWeightPct: 0,
      alert: false,
      topSectors: [],
      coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
      errors: [],
    },
    drawdown: {
      seriesPoints: 0,
      maxDrawdownPct: 0,
      currentDrawdownPct: 0,
      alert: false,
      fxStale: false,
    },
    stopLoss: {
      nearAlert: false,
      triggeredCount: 0,
      nearCount: 0,
      items: [],
    },
    decisionSignalRisk: {
      available: true,
      total: 0,
      actions: { sell: 0, reduce: 0, alert: 0 },
      items: [],
    },
    ...overrides,
  };
}

function makeSectorDailyPnl(overrides: Partial<PortfolioSectorDailyPnl> = {}): PortfolioSectorDailyPnl {
  return {
    status: 'available', reason: null, market: 'us', currency: 'USD',
    sessionDate: '2026-03-19', referenceDate: '2026-03-18', priceSource: 'yfinance_daily_close',
    totalPnlBase: 60, positionCount: 1, pricedCount: 1, classifiedCount: 1,
    rows: [{ sector: 'Technology', pnlBase: 60, positionCount: 1 }],
    exclusions: { missingPrices: 0, missingFx: 0, staleFx: 0, unsupportedEvents: 0 },
    ...overrides,
  };
}

function makeDecisionSignal(overrides: Partial<DecisionSignalItem> = {}): DecisionSignalItem {
  return {
    id: 100,
    stockCode: '600519',
    stockName: '贵州茅台',
    market: 'cn',
    sourceType: 'analysis',
    sourceReportId: 1,
    traceId: null,
    marketPhase: 'intraday',
    triggerSource: 'portfolio',
    action: 'hold',
    actionLabel: null,
    confidence: 0.7,
    score: 80,
    horizon: '3d',
    entryLow: null,
    entryHigh: null,
    stopLoss: null,
    targetPrice: null,
    invalidation: null,
    watchConditions: '观察量能',
    reason: '趋势延续',
    riskSummary: '短线回撤风险',
    catalystSummary: null,
    evidence: undefined,
    dataQualitySummary: undefined,
    planQuality: 'partial',
    status: 'active',
    expiresAt: null,
    createdAt: '2026-06-17T08:00:00',
    updatedAt: '2026-06-17T08:00:00',
    metadata: undefined,
    ...overrides,
  };
}

function deferredPromise<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function waitForInitialLoad() {
  await waitFor(() => expect(getAccounts).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(getSnapshot).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(getRisk).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(listTrades).toHaveBeenCalledTimes(1));
}

describe('PortfolioPage FX refresh', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    vi.mocked(earningsCalendarApi.getSnapshot).mockReset();
    vi.mocked(earningsCalendarApi.getSnapshot).mockImplementation(() => new Promise(() => undefined));

    getAccounts.mockResolvedValue(makeAccounts());
    getSnapshot.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => makeSnapshot({ accountId, fxStale: true }));
    getRisk.mockResolvedValue(makeRisk());
    refreshFx.mockResolvedValue({
      asOf: '2026-03-19',
      accountCount: 1,
      refreshEnabled: true,
      disabledReason: null,
      pairCount: 1,
      updatedCount: 1,
      staleCount: 0,
      errorCount: 0,
    });
    listImportBrokers.mockResolvedValue({
      brokers: [{ broker: 'huatai', aliases: [], displayName: '华泰' }],
    });
    listTrades.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 });
    listCashLedger.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 });
    listCorporateActions.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 });
    createTrade.mockResolvedValue({ id: 1 });
    deleteTrade.mockResolvedValue({ deleted: 1 });
    createCashLedger.mockResolvedValue({ id: 1 });
    deleteCashLedger.mockResolvedValue({ deleted: 1 });
    createCorporateAction.mockResolvedValue({ id: 1 });
    deleteCorporateAction.mockResolvedValue({ deleted: 1 });
    parseCsvImport.mockResolvedValue({ broker: 'huatai', recordCount: 0, skippedCount: 0, errorCount: 0, records: [], errors: [] });
    commitCsvImport.mockResolvedValue({
      accountId: 1,
      recordCount: 0,
      insertedCount: 0,
      duplicateCount: 0,
      failedCount: 0,
      dryRun: true,
      errors: [],
    });
    createAccount.mockResolvedValue({ id: 1 });
    deleteAccount.mockResolvedValue({ deleted: 1 });
    analyzePosition.mockResolvedValue({
      taskId: 'task-portfolio-1',
      traceId: 'task-portfolio-1',
      status: 'pending',
      message: '分析任务已加入队列: HK00700',
      analysisPhase: 'auto',
    });
    getLatestDecisionSignals.mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 1 });
  });

  function renderEnglishPage() {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');
    render(
      <UiLanguageProvider>
        <PortfolioPage />
      </UiLanguageProvider>,
    );
  }

  it('defaults new US accounts to USD and preserves a manually chosen base currency', async () => {
    vi.stubEnv('VITE_DSA_DEFAULT_MARKET', 'us');
    try {
      getAccounts.mockResolvedValue(makeAccounts([]));
      render(<PortfolioPage />);
      const market = await screen.findByRole('combobox', { name: '账户市场' });
      const currency = screen.getByRole('textbox', { name: '基准币种' });
      expect(market).toHaveValue('us');
      expect(currency).toHaveValue('USD');
      fireEvent.change(market, { target: { value: 'hk' } });
      expect(currency).toHaveValue('HKD');
      fireEvent.change(currency, { target: { value: 'EUR' } });
      fireEvent.change(market, { target: { value: 'us' } });
      expect(currency).toHaveValue('EUR');
      fireEvent.change(screen.getByRole('textbox', { name: '账户名称（必填）' }), { target: { value: 'US account' } });
      fireEvent.click(screen.getByRole('button', { name: '创建账户' }));
      await waitFor(() => expect(createAccount).toHaveBeenCalledWith({
        name: 'US account', broker: undefined, market: 'us', baseCurrency: 'EUR',
      }));
    } finally {
      vi.unstubAllEnvs();
    }
  });

  it('keeps snapshot and risk requests current when no date was selected', async () => {
    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(getSnapshot).toHaveBeenCalledWith({ accountId: undefined, costMethod: 'fifo', includeRealtime: true });
    expect(getRisk).toHaveBeenCalledWith({ accountId: undefined, costMethod: 'fifo', includeRealtime: true });
  });

  it('does not expose ledger rows or deletion actions from a late account response', async () => {
    const response = (accountId: number, symbol: string) => ({
      items: [{ id: accountId, accountId, symbol, market: 'us', currency: 'USD', tradeDate: '2026-03-18',
        side: 'buy', quantity: 1, price: 12, fee: 0, tax: 0 }], total: 1, page: 1, pageSize: 20,
    });
    const older = deferredPromise<ReturnType<typeof response>>();
    getAccounts.mockResolvedValue(makeAccounts([{ id: 1, name: 'First account' }, { id: 2, name: 'Second account' }]));
    listTrades.mockImplementation(({ accountId }) => accountId === 1 ? older.promise
      : Promise.resolve(accountId === 2 ? response(2, 'SECOND') : { items: [], total: 0 }));
    render(<PortfolioPage />);
    await waitForInitialLoad();
    const account = screen.getByRole('combobox', { name: '账户视图' });
    fireEvent.change(account, { target: { value: '1' } });
    await waitFor(() => expect(listTrades).toHaveBeenLastCalledWith(expect.objectContaining({ accountId: 1 })));
    fireEvent.change(account, { target: { value: '2' } });
    const ledger = screen.getByRole('region', { name: '事件记录' });
    expect(await within(ledger).findByText(/SECOND/)).toBeInTheDocument();
    await act(async () => older.resolve(response(1, 'FIRST')));
    expect(within(ledger).queryByText(/FIRST/)).not.toBeInTheDocument();
    fireEvent.click(within(ledger).getByRole('button', { name: /^删除$/ }));
    expect(screen.getByRole('alertdialog')).toHaveTextContent('SECOND');
    fireEvent.change(account, { target: { value: '1' } });
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(deleteTrade).not.toHaveBeenCalled();
  });

  it('shows a retryable ledger read error before the genuine empty response', async () => {
    listTrades.mockRejectedValueOnce(new Error('Ledger unavailable'));
    render(<PortfolioPage />);
    const ledger = screen.getByRole('region', { name: '事件记录' });
    expect(await within(ledger).findByRole('alert')).toHaveTextContent('Ledger unavailable');
    expect(within(ledger).queryByText('暂无流水')).not.toBeInTheDocument();
    fireEvent.click(within(ledger).getByRole('button', { name: '重试' }));
    expect(await within(ledger).findByText('暂无流水')).toBeInTheDocument();
  });

  it('offers account-list recovery before indicating there are no accounts', async () => {
    getAccounts.mockRejectedValueOnce(new Error('Account list unavailable'));
    render(<PortfolioPage />);
    const accountError = await screen.findByRole('alert');
    expect(accountError).toHaveTextContent('Account list unavailable');
    expect(screen.queryByRole('heading', { name: '新建账户' })).not.toBeInTheDocument();
    fireEvent.click(within(accountError).getByRole('button', { name: '重试' }));
    expect(await screen.findByRole('combobox', { name: '账户视图' })).toBeInTheDocument();
  });

  it('queries earnings only for the selected account’s US holdings', async () => {
    getAccounts.mockResolvedValue(makeAccounts([{ id: 1, name: 'First account' }, { id: 2, name: 'Second account' }]));
    const first = makeSnapshot({ accountId: 1, positions: [makePosition({ symbol: 'AAPL', market: 'us' })] });
    const second = makeSnapshot({ accountId: 2, positions: [makePosition(), makePosition({ symbol: 'MSFT', market: 'us' })] });
    getSnapshot.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => {
      if (accountId === 1) return first;
      if (accountId === 2) return second;
      return { ...first, accountCount: 2, accounts: [...first.accounts, ...second.accounts] };
    });

    render(<PortfolioPage />);
    const lookup = vi.mocked(earningsCalendarApi.getSnapshot);
    await waitFor(() => expect(lookup).toHaveBeenCalledWith(['AAPL', 'MSFT'], expect.any(AbortSignal)));
    fireEvent.change(screen.getByRole('combobox', { name: '账户视图' }), { target: { value: '2' } });
    await waitFor(() => expect(lookup).toHaveBeenLastCalledWith(['MSFT'], expect.any(AbortSignal)));
  });

  it('opens stock-specific earnings on demand for US positions only', async () => {
    getAccounts.mockResolvedValue(makeAccounts([{ id: 1, name: 'First account' }, { id: 2, name: 'Second account' }]));
    const first = makeSnapshot({ accountId: 1, positions: [
      makePosition({ symbol: 'AAPL', market: 'us' }), makePosition({ symbol: '^GSPC', market: 'us' }),
    ] });
    const second = makeSnapshot({ accountId: 2, positions: [
      makePosition({ symbol: 'MSFT', market: 'us' }), makePosition({ symbol: '00700', market: 'hk' }),
    ] });
    getSnapshot.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => {
      if (accountId === 1) return first;
      if (accountId === 2) return second;
      return { ...first, accountCount: 2, accounts: [...first.accounts, ...second.accounts] };
    });
    const getHistory = vi.spyOn(stockEarningsApi, 'getHistory').mockResolvedValue({
      symbol: 'AAPL', reportId: null, asOf: null, status: 'unavailable', source: 'sec_edgar', reason: null, quarters: [],
    });
    try {
      render(<PortfolioPage />);
      const aapl = await screen.findByRole('button', { name: '历史财报 · AAPL' });
      const account = screen.getByRole('combobox', { name: '账户视图' });
      expect(screen.queryByRole('button', { name: '历史财报 · ^GSPC' })).toBeNull();
      expect(screen.queryByRole('button', { name: '历史财报 · 00700' })).toBeNull();
      expect(getHistory).not.toHaveBeenCalled();

      fireEvent.click(aapl);
      expect(await screen.findByRole('dialog', { name: '历史财报 · AAPL' })).toBeInTheDocument();
      expect(getHistory).toHaveBeenCalledExactlyOnceWith('AAPL', null, expect.any(AbortSignal));
      expect(analyzePosition).not.toHaveBeenCalled();

      fireEvent.change(account, { target: { value: '2' } });
      expect(await screen.findByRole('button', { name: '历史财报 · MSFT' })).toBeInTheDocument();
      expect(screen.queryByRole('dialog', { name: '历史财报 · AAPL' })).toBeNull();
      expect(getHistory).toHaveBeenCalledTimes(1);
    } finally {
      getHistory.mockRestore();
    }
  });

  it('never renders late holdings or risk from a previous account', async () => {
    const oldAccount = deferredPromise<ReturnType<typeof makeSnapshot>>();
    getAccounts.mockResolvedValue(makeAccounts([{ id: 1, name: 'First account' }, { id: 2, name: 'Second account' }]));
    getSnapshot.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => {
      if (accountId === 1) return oldAccount.promise;
      return makeSnapshot({ accountId, positions: accountId === 2 ? [makePosition({ symbol: 'MSFT' })] : [] });
    });
    render(<PortfolioPage />);
    await waitForInitialLoad();

    const account = screen.getByRole('combobox', { name: '账户视图' });
    fireEvent.change(account, { target: { value: '1' } });
    await waitFor(() => expect(getSnapshot).toHaveBeenLastCalledWith({ accountId: 1, costMethod: 'fifo', includeRealtime: true }));
    fireEvent.change(account, { target: { value: '2' } });
    expect(await screen.findByRole('rowheader', { name: /MSFT/ })).toBeInTheDocument();

    await act(async () => oldAccount.resolve(makeSnapshot({ accountId: 1, positions: [makePosition({ symbol: 'AAPL' })] })));
    expect(screen.getByRole('rowheader', { name: /MSFT/ })).toBeInTheDocument();
    expect(screen.queryByRole('rowheader', { name: /AAPL/ })).not.toBeInTheDocument();
    expect(getRisk.mock.calls.some(([query]) => query.accountId === 1)).toBe(false);
  });

  it('shows session P&L for the selected account and ignores late risk from another account', async () => {
    const oldRisk = deferredPromise<ReturnType<typeof makeRisk>>();
    const data = makeSectorDailyPnl();
    getAccounts.mockResolvedValue(makeAccounts([{ id: 1, name: 'First account' }, { id: 2, name: 'Second account' }]));
    getSnapshot.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => makeSnapshot({ accountId }));
    getRisk.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => {
      if (accountId === 1) return oldRisk.promise;
      return makeRisk({ accountId, sectorDailyPnl: accountId === 2 ? data : undefined });
    });

    render(<PortfolioPage />);
    await waitForInitialLoad();

    const account = screen.getByRole('combobox', { name: '账户视图' });
    fireEvent.change(account, { target: { value: '1' } });
    await waitFor(() => expect(getRisk).toHaveBeenLastCalledWith({ accountId: 1, costMethod: 'fifo', includeRealtime: true }));
    fireEvent.change(account, { target: { value: '2' } });
    const region = await screen.findByRole('region', { name: '板块当日盈亏' });
    expect(within(region).getByTestId('portfolio-sector-daily-pnl-total')).toHaveTextContent('+USD 60.00');
    expect(within(region).getByText('2026-03-19')).toBeInTheDocument();

    await act(async () => oldRisk.resolve(makeRisk({
      accountId: 1,
      sectorDailyPnl: { ...data, totalPnlBase: 100, rows: [{ sector: 'Healthcare', pnlBase: 100, positionCount: 1 }] },
    })));
    expect(within(region).getByRole('rowheader', { name: 'Technology' })).toBeInTheDocument();
    expect(screen.queryByRole('rowheader', { name: 'Healthcare' })).not.toBeInTheDocument();
  });

  it('refreshes pending sector data for the same date without reloading the snapshot', async () => {
    vi.useFakeTimers();
    try {
      getRisk.mockResolvedValueOnce(makeRisk({ sectorDailyPnl: makeSectorDailyPnl({
        refreshPending: true, classifiedCount: 0, rows: [{ sector: null, pnlBase: 60, positionCount: 1 }],
      }) }));
      getRisk.mockResolvedValueOnce(makeRisk({ sectorDailyPnl: makeSectorDailyPnl({ refreshPending: false }) }));

      await act(async () => { render(<PortfolioPage />); });
      expect(screen.getByText('行情或板块分类待更新')).toBeInTheDocument();
      expect(screen.getByRole('rowheader', { name: '未知板块' })).toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(1500));

      expect(getRisk).toHaveBeenLastCalledWith(
        { accountId: undefined, asOf: '2026-03-19', costMethod: 'fifo', includeRealtime: true },
        expect.any(AbortSignal),
      );
      expect(screen.getByRole('rowheader', { name: 'Technology' })).toBeInTheDocument();
      expect(screen.queryByText('行情或板块分类待更新')).not.toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      expect(getRisk).toHaveBeenCalledTimes(2);
      expect(getSnapshot).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([[false, 1], [true, 3]])('bounds follow-up risk requests when prices remain unavailable (pending=%s)', async (refreshPending, requestCount) => {
    vi.useFakeTimers();
    try {
      getRisk.mockResolvedValue(makeRisk({ sectorDailyPnl: makeSectorDailyPnl({
        status: 'unavailable', reason: 'missing_prices', totalPnlBase: null, refreshPending,
        pricedCount: 0, classifiedCount: 0, rows: [],
      }) }));

      await act(async () => { render(<PortfolioPage />); });
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      expect(getRisk).toHaveBeenCalledTimes(requestCount);
      expect(getSnapshot).toHaveBeenCalledTimes(1);
      expect(screen.queryByTestId('portfolio-sector-daily-pnl-total')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('renders stale FX status with a manual refresh button', async () => {
    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(await screen.findByText('过期')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '刷新汇率' })).toBeInTheDocument();
  });

  it('renders portfolio risk flags and exposure dashboard from snapshot and risk data', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: false,
      positions: [
        makePosition({
          symbol: '600519',
          market: 'cn',
          currency: 'CNY',
          valuationCurrency: 'CNY',
          marketValueBase: 6000,
        }),
        makePosition({
          symbol: 'HK00700',
          market: 'hk',
          currency: 'HKD',
          valuationCurrency: 'CNY',
          marketValueBase: 4000,
          priceStale: true,
        }),
      ],
    }));
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 10000,
        topWeightPct: 60,
        alert: true,
        topPositions: [{ symbol: '600519', marketValueBase: 6000, weightPct: 60, isAlert: true }],
      },
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: true,
        topSectors: [{ sector: '白酒', marketValueBase: 7000, weightPct: 70, symbolCount: 2, isAlert: true }],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      },
      drawdown: {
        seriesPoints: 10,
        maxDrawdownPct: 18.5,
        currentDrawdownPct: 12.5,
        alert: true,
        fxStale: false,
      },
      stopLoss: {
        nearAlert: true,
        triggeredCount: 1,
        nearCount: 2,
        items: [],
      },
      decisionSignalRisk: {
        available: true,
        total: 1,
        actions: { sell: 0, reduce: 1, alert: 0 },
        items: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(dashboard).not.toBeNull();
    const dashboardScope = within(dashboard as HTMLElement);

    expect(dashboardScope.getByText('风险旗标')).toBeInTheDocument();
    expect(dashboardScope.getAllByText('需处理').length).toBeGreaterThanOrEqual(2);
    expect(dashboardScope.getAllByText('估算')).toHaveLength(1);
    expect(dashboardScope.getByText('个股集中')).toBeInTheDocument();
    expect(dashboardScope.getByText('Top1: 600519')).toBeInTheDocument();
    expect(dashboardScope.getByText('行业集中')).toBeInTheDocument();
    expect(dashboardScope.queryByText('Top1: 白酒')).not.toBeInTheDocument();
    expect(dashboardScope.getByText('最大回撤: 18.50%')).toBeInTheDocument();
    const stopLossFlag = dashboardScope.getByText('止损').closest('div.rounded-xl');
    expect(within(stopLossFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    expect(dashboardScope.getByText('缺价: 0 · 过期价: 1')).toBeInTheDocument();
    expect(dashboardScope.getAllByText('市场暴露').length).toBeGreaterThan(0);
    expect(dashboardScope.getAllByText('币种暴露').length).toBeGreaterThan(0);
    expect(dashboardScope.getByText('CN')).toBeInTheDocument();
    expect(dashboardScope.getByText('HK')).toBeInTheDocument();
    expect(dashboardScope.getByText('CNY')).toBeInTheDocument();
    expect(dashboardScope.getByText('HKD')).toBeInTheDocument();
  });

  it('shows single-account market exposure in its base currency', async () => {
    getSnapshot.mockResolvedValueOnce({
      asOf: '2026-03-19',
      costMethod: 'fifo' as const,
      currency: 'CNY',
      accountCount: 1,
      totalCash: 0,
      totalMarketValue: 700,
      totalEquity: 700,
      realizedPnl: 0,
      unrealizedPnl: 0,
      feeTotal: 0,
      taxTotal: 0,
      fxStale: false,
      dataQuality: 'ok',
      limitations: [],
      accounts: [
        {
          accountId: 1,
          accountName: 'USD Account',
          ownerId: null,
          broker: 'Demo',
          market: 'us',
          baseCurrency: 'USD',
          asOf: '2026-03-19',
          costMethod: 'fifo' as const,
          totalCash: 0,
          totalMarketValue: 100,
          totalEquity: 100,
          realizedPnl: 0,
          unrealizedPnl: 0,
          feeTotal: 0,
          taxTotal: 0,
          fxStale: false,
          dataQuality: 'ok',
          limitations: [],
          positions: [
            makePosition({
              symbol: 'AAPL',
              market: 'us',
              currency: 'USD',
              valuationCurrency: 'USD',
              marketValueBase: 100,
            }),
          ],
        },
      ],
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(dashboard).not.toBeNull();
    const dashboardScope = within(dashboard as HTMLElement);
    expect(dashboardScope.getByText('US')).toBeInTheDocument();
    expect(dashboardScope.getAllByText('USD 100.00').length).toBeGreaterThan(0);
    expect(dashboardScope.queryByText('CNY 700.00')).not.toBeInTheDocument();
    expect(dashboardScope.getAllByText('100.00%').length).toBeGreaterThan(0);
  });

  it('converts mixed CNY and USD accounts using per-account aggregate market values', async () => {
    getSnapshot.mockResolvedValueOnce({
      asOf: '2026-03-19',
      costMethod: 'fifo' as const,
      currency: 'CNY',
      accountCount: 2,
      totalCash: 0,
      totalMarketValue: 770,
      totalEquity: 770,
      realizedPnl: 0,
      unrealizedPnl: 0,
      feeTotal: 0,
      taxTotal: 0,
      fxStale: false,
      dataQuality: 'ok',
      limitations: [],
      accounts: [
        {
          accountId: 1,
          accountName: 'CNY Account',
          ownerId: null,
          broker: 'Demo',
          market: 'cn',
          baseCurrency: 'CNY',
          asOf: '2026-03-19',
          costMethod: 'fifo' as const,
          totalCash: 0,
          totalMarketValue: 70,
          totalEquity: 70,
          realizedPnl: 0,
          unrealizedPnl: 0,
          feeTotal: 0,
          taxTotal: 0,
          fxStale: false,
          dataQuality: 'ok',
          limitations: [],
          positions: [
            makePosition({
              symbol: '600519',
              market: 'cn',
              currency: 'CNY',
              valuationCurrency: 'CNY',
              marketValueBase: 70,
            }),
          ],
        },
        {
          accountId: 2,
          accountName: 'USD Account',
          ownerId: null,
          broker: 'Demo',
          market: 'us',
          baseCurrency: 'USD',
          asOf: '2026-03-19',
          costMethod: 'fifo' as const,
          totalCash: 0,
          totalMarketValue: 100,
          totalMarketValueAggregate: 700,
          totalEquity: 100,
          realizedPnl: 0,
          unrealizedPnl: 0,
          feeTotal: 0,
          taxTotal: 0,
          fxStale: false,
          dataQuality: 'ok',
          limitations: [],
          positions: [
            makePosition({
              symbol: 'AAPL',
              market: 'us',
              currency: 'USD',
              valuationCurrency: 'USD',
              marketValueBase: 100,
            }),
          ],
        },
      ],
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(dashboard).not.toBeNull();
    const dashboardScope = within(dashboard as HTMLElement);
    for (const label of ['市场暴露', '币种暴露']) {
      const exposure = dashboardScope.getByText(label).closest('div.rounded-xl');
      const scope = within(exposure as HTMLElement);
      expect(scope.getByText('CNY 70.00')).toBeInTheDocument();
      expect(scope.getByText('CNY 700.00')).toBeInTheDocument();
      expect(scope.getByText('9.09%')).toBeInTheDocument();
      expect(scope.getByText('90.91%')).toBeInTheDocument();
      expect(scope.queryByText('CNY 100.00')).not.toBeInTheDocument();
    }
    expect(dashboardScope.queryByText('暴露不可用')).not.toBeInTheDocument();
  });

  it.each(['fresh', 'stale', 'missing', 'zero-value-account'] as const)('handles three account valuation currencies with %s conversion evidence', async (evidence) => {
    const snapshot = makeSnapshot({ fxStale: false });
    const specs = [
      { currency: 'CNY', market: 'cn', symbol: '600519', raw: 70, converted: 70 },
      { currency: 'USD', market: 'us', symbol: 'AAPL', raw: 100, converted: 700 },
      { currency: 'HKD', market: 'hk', symbol: 'HK00700', raw: 200, converted: 180 },
    ];
    const accounts = specs.map((item, index) => ({
      ...snapshot.accounts[0],
      accountId: index + 1,
      baseCurrency: item.currency,
      totalMarketValue: item.raw,
      totalMarketValueAggregate: evidence === 'missing' && index === 1 ? undefined : item.converted,
      fxStale: evidence === 'stale' && index === 1,
      positions: [makePosition({
        symbol: item.symbol, market: item.market, currency: item.currency,
        valuationCurrency: item.currency, marketValueBase: item.raw,
      })],
    }));
    if (evidence === 'zero-value-account') {
      accounts.push({
        ...accounts[2], accountId: 4, totalMarketValue: 0, totalMarketValueAggregate: 0,
        positions: [makePosition({
          symbol: 'HK09988', market: 'hk', currency: 'HKD', valuationCurrency: 'HKD', marketValueBase: 0,
        })],
      });
    }
    getSnapshot.mockResolvedValueOnce({ ...snapshot, accounts, accountCount: accounts.length, totalMarketValue: 950 });

    render(<PortfolioPage />);
    await waitForInitialLoad();
    const dashboard = within(screen.getByText('风险与暴露看板').closest('section') as HTMLElement);
    if (evidence === 'stale' || evidence === 'missing') {
      expect(dashboard.getAllByText('暴露不可用')).toHaveLength(2);
      expect(dashboard.queryByText('73.68%')).not.toBeInTheDocument();
      return;
    }
    for (const label of ['市场暴露', '币种暴露']) {
      const exposure = within(dashboard.getByText(label).closest('div.rounded-xl') as HTMLElement);
      for (const value of ['CNY 700.00', 'CNY 180.00', 'CNY 70.00', '73.68%', '18.95%', '7.37%']) {
        expect(exposure.getByText(value)).toBeInTheDocument();
      }
      if (evidence === 'zero-value-account') {
        expect(exposure.getByText('持仓 2')).toBeInTheDocument();
      }
    }
  });

  it.each([NaN, Infinity, -1, undefined])('does not hide invalid position valuation %s in otherwise complete exposure', async (marketValueBase) => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: false,
      positions: [makePosition(), makePosition({ symbol: 'AAPL', market: 'us', marketValueBase })],
    }));

    render(<PortfolioPage />);
    await waitForInitialLoad();
    const dashboard = within(screen.getByText('风险与暴露看板').closest('section') as HTMLElement);
    expect(dashboard.getAllByText('暴露不可用')).toHaveLength(2);
  });

  it('distinguishes an empty portfolio from unavailable exposure', async () => {
    const snapshot = makeSnapshot({ fxStale: false });
    getSnapshot.mockResolvedValueOnce({
      ...snapshot, totalMarketValue: 0, totalEquity: 1000,
      accounts: [{ ...snapshot.accounts[0], totalMarketValue: 0, totalEquity: 1000 }],
    });

    render(<PortfolioPage />);
    await waitForInitialLoad();
    const dashboard = within(screen.getByText('风险与暴露看板').closest('section') as HTMLElement);
    expect(dashboard.getAllByText('暂无暴露数据')).toHaveLength(2);
    expect(dashboard.getByText('总市值: CNY 0.00')).toBeInTheDocument();
    expect(dashboard.getByText('持仓: 0')).toBeInTheDocument();
    expect(screen.getByText('共 0 项')).toBeInTheDocument();
    expect(screen.getByText('当前无持仓数据')).toBeInTheDocument();
    expect(screen.getByText('最新')).toBeInTheDocument();
    expect(dashboard.queryByText('暴露不可用')).not.toBeInTheDocument();
  });

  it('labels unavailable exposure in English when FX evidence is stale', async () => {
    renderEnglishPage();
    await waitForInitialLoad();
    const dashboard = within(screen.getByText('Risk and exposure dashboard').closest('section') as HTMLElement);
    expect(dashboard.getAllByText('Exposure unavailable')).toHaveLength(2);
    expect(dashboard.queryByText('No exposure data')).not.toBeInTheDocument();
  });

  it('hides exposure breakdowns when positions mix valuation currencies under one aggregate snapshot', async () => {
    getSnapshot.mockResolvedValueOnce({
      asOf: '2026-03-19',
      costMethod: 'fifo' as const,
      currency: 'CNY',
      accountCount: 1,
      totalCash: 0,
      totalMarketValue: 1040,
      totalEquity: 1040,
      realizedPnl: 0,
      unrealizedPnl: 0,
      feeTotal: 0,
      taxTotal: 0,
      fxStale: false,
      dataQuality: 'ok',
      limitations: [],
      accounts: [
        {
          accountId: 1,
          accountName: 'Mixed FX Account',
          ownerId: null,
          broker: 'Demo',
          market: 'us',
          baseCurrency: 'USD',
          asOf: '2026-03-19',
          costMethod: 'fifo' as const,
          totalCash: 0,
          totalMarketValue: 300,
          totalEquity: 300,
          realizedPnl: 0,
          unrealizedPnl: 0,
          feeTotal: 0,
          taxTotal: 0,
          fxStale: false,
          dataQuality: 'ok',
          limitations: [],
          positions: [
            makePosition({
              symbol: 'AAPL',
              market: 'us',
              currency: 'USD',
              valuationCurrency: 'USD',
              marketValueBase: 100,
            }),
            makePosition({
              symbol: 'HK00700',
              market: 'hk',
              currency: 'HKD',
              valuationCurrency: 'HKD',
              marketValueBase: 200,
            }),
          ],
        },
      ],
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(dashboard).not.toBeNull();
    const dashboardScope = within(dashboard as HTMLElement);
    expect(dashboardScope.getAllByText('暴露不可用')).toHaveLength(2);
  });

  it('renders every market exposure group instead of silently dropping the remainder', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: false,
      positions: [
        makePosition({ symbol: '600519', market: 'cn', marketValueBase: 100 }),
        makePosition({ symbol: 'HK00700', market: 'hk', marketValueBase: 100 }),
        makePosition({ symbol: 'AAPL', market: 'us', marketValueBase: 100 }),
        makePosition({ symbol: '7203.T', market: 'jp', marketValueBase: 100 }),
        makePosition({ symbol: '005930.KS', market: 'kr', marketValueBase: 100 }),
        makePosition({ symbol: '2330.TW', market: 'tw', marketValueBase: 100 }),
      ],
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const marketExposure = screen.getByText('市场暴露').closest('div.rounded-xl');
    expect(marketExposure).not.toBeNull();
    const exposureScope = within(marketExposure as HTMLElement);
    for (const market of ['CN', 'HK', 'US', 'JP', 'KR', 'TW']) {
      expect(exposureScope.getByText(market)).toBeInTheDocument();
    }
  });

  it('hides exposure amounts and weights when aggregate FX uses stale fallback values', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: true,
      positions: [
        makePosition({
          symbol: 'AAPL',
          market: 'us',
          currency: 'USD',
          valuationCurrency: 'USD',
          marketValueBase: 100,
        }),
      ],
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(dashboard).not.toBeNull();
    const dashboardScope = within(dashboard as HTMLElement);
    expect(dashboardScope.getAllByText('暴露不可用')).toHaveLength(2);
    expect(dashboardScope.queryByText('CNY 100.00')).not.toBeInTheDocument();
    expect(dashboardScope.queryByText('100.00%')).not.toBeInTheDocument();
  });

  it('marks server-derived risk flags unavailable when risk loading fails', async () => {
    getSnapshot.mockResolvedValue(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockRejectedValueOnce(
      createApiError(
        createParsedApiError({
          title: '风险失败',
          message: '风险接口暂不可用',
        }),
      ),
    );

    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(await screen.findByText('风险模块降级')).toBeInTheDocument();
    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(dashboard).not.toBeNull();
    const dashboardScope = within(dashboard as HTMLElement);
    expect(dashboardScope.getAllByText('不可用').length).toBeGreaterThanOrEqual(5);

    const concentrationCard = screen.getByRole('heading', { name: '组合集中度' }).closest('div.rounded-2xl');
    expect(concentrationCard).not.toBeNull();
    const concentrationScope = within(concentrationCard as HTMLElement);
    expect(concentrationScope.getByText('风险数据未加载')).toBeInTheDocument();
    expect(concentrationScope.queryByText('当前范围暂无持仓')).not.toBeInTheDocument();
    expect(concentrationScope.queryByText(/展示口径/)).not.toBeInTheDocument();

    const drawdownCard = screen.getByText('回撤监控').closest('div.rounded-2xl');
    expect(drawdownCard).not.toBeNull();
    const drawdownScope = within(drawdownCard as HTMLElement);
    expect(drawdownScope.getByText('最大回撤: --')).toBeInTheDocument();
    expect(drawdownScope.getByText('当前回撤: --')).toBeInTheDocument();
    expect(drawdownScope.getByText('告警: 不可用')).toBeInTheDocument();

    const stopLossCard = screen.getByText('止损接近预警').closest('div.rounded-2xl');
    expect(stopLossCard).not.toBeNull();
    const stopLossScope = within(stopLossCard as HTMLElement);
    expect(stopLossScope.getByText('触发数: --')).toBeInTheDocument();
    expect(stopLossScope.getByText('接近数: --')).toBeInTheDocument();
    expect(stopLossScope.getByText('告警: 不可用')).toBeInTheDocument();

    const aiRiskCard = screen.getByText('AI 风险信号').closest('div.rounded-2xl');
    expect(aiRiskCard).not.toBeNull();
    expect(within(aiRiskCard as HTMLElement).getByText('信号风险暂不可用')).toBeInTheDocument();

    fireEvent.click(concentrationScope.getByRole('button', { name: '重试风险数据' }));
    await waitFor(() => expect(getRisk).toHaveBeenCalledTimes(2));
    expect(getRisk.mock.calls[1]).toEqual(getRisk.mock.calls[0]);
    expect(await concentrationScope.findByText('集中度数据不可用')).toBeInTheDocument();
  });

  it('keeps the new account scope when the previous risk request completes late', async () => {
    const previousRisk = deferredPromise<ReturnType<typeof makeRisk>>();
    getAccounts.mockResolvedValue(makeAccounts([{ id: 1, name: 'Investing' }, { id: 2, name: 'Cash only' }]));
    getSnapshot.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => {
      const cashOnly = accountId === 2;
      const snapshot = makeSnapshot({ accountId, fxStale: false, positions: cashOnly ? [] : [makePosition()] });
      if (!cashOnly) return snapshot;
      return {
        ...snapshot, totalMarketValue: 0, totalEquity: snapshot.totalCash,
        accounts: snapshot.accounts.map((account) => ({ ...account, totalMarketValue: 0, totalEquity: account.totalCash })),
      };
    });
    getRisk.mockImplementationOnce(() => previousRisk.promise).mockRejectedValueOnce(new Error('Risk unavailable'));

    render(<PortfolioPage />);
    await waitForInitialLoad();
    const concentrationCard = screen.getByRole('heading', { name: '组合集中度' }).closest('div.rounded-2xl');
    const concentrationScope = within(concentrationCard as HTMLElement);
    expect(concentrationScope.getByRole('status')).toHaveTextContent('正在加载集中度');
    expect(concentrationScope.queryByText(/展示口径/)).not.toBeInTheDocument();

    fireEvent.change(screen.getByRole('combobox', { name: '账户视图' }), { target: { value: '2' } });
    expect(await concentrationScope.findByText('当前范围暂无持仓')).toBeInTheDocument();
    expect(getRisk).toHaveBeenLastCalledWith({ accountId: 2, costMethod: 'fifo', includeRealtime: true });

    await act(async () => previousRisk.resolve(makeRisk({
      concentration: {
        totalMarketValue: 1600, topWeightPct: 100, alert: true, coverageComplete: true,
        topPositions: [{ symbol: '600519', marketValueBase: 1600, weightPct: 100, isAlert: true }],
      },
    })));
    expect(concentrationScope.getByText('当前范围暂无持仓')).toBeInTheDocument();
    expect(concentrationScope.queryByText('风险数据未加载')).not.toBeInTheDocument();
    expect(concentrationScope.queryByText(/展示口径/)).not.toBeInTheDocument();
    expect(concentrationScope.queryByTestId('portfolio-weight-bar')).not.toBeInTheDocument();
  });

  it('treats empty server risk blocks as unavailable instead of normal', async () => {
    getRisk.mockResolvedValueOnce({
      ...makeRisk(),
      concentration: {},
      sectorConcentration: {},
      drawdown: {},
      stopLoss: {},
      decisionSignalRisk: {} as never,
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(dashboard).not.toBeNull();
    const dashboardScope = within(dashboard as HTMLElement);
    expect(dashboardScope.getAllByText('不可用').length).toBeGreaterThanOrEqual(5);
    expect(dashboardScope.getAllByText('--').length).toBeGreaterThanOrEqual(5);
  });

  it('treats zero-point drawdown as unavailable even when numeric fields are zero', async () => {
    getRisk.mockResolvedValueOnce(makeRisk({
      drawdown: {
        seriesPoints: 0,
        maxDrawdownPct: 0,
        currentDrawdownPct: 0,
        alert: false,
        fxStale: false,
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const drawdownFlag = screen.getByText('回撤').closest('div.rounded-xl');
    expect(drawdownFlag).not.toBeNull();
    expect(within(drawdownFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(drawdownFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
  });

  it('treats one-point drawdown as unavailable because no decline can be measured', async () => {
    getRisk.mockResolvedValueOnce(makeRisk({
      drawdown: {
        seriesPoints: 1,
        maxDrawdownPct: 0,
        currentDrawdownPct: 0,
        alert: false,
        fxStale: false,
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const drawdownFlag = screen.getByText('回撤').closest('div.rounded-xl');
    expect(drawdownFlag).not.toBeNull();
    expect(within(drawdownFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(drawdownFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
  });

  it('treats stale-FX drawdown as unavailable instead of normal', async () => {
    getRisk.mockResolvedValueOnce(makeRisk({
      drawdown: {
        seriesPoints: 10,
        maxDrawdownPct: 0,
        currentDrawdownPct: 0,
        alert: false,
        fxStale: true,
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const drawdownFlag = screen.getByText('回撤').closest('div.rounded-xl');
    expect(drawdownFlag).not.toBeNull();
    expect(within(drawdownFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(drawdownFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
  });

  it.each([
    ['no_history', 0, '评估窗口内暂无带日期的权益快照。'],
    ['insufficient_points', 1, '至少需要两天有效权益快照。'],
    ['missing_prices', 1, '历史价格覆盖不足，暂无法计算回撤。'],
    ['missing_fx', 1, '缺少历史汇率，暂无法折算组合权益。'],
    ['stale_fx', 2, '权益快照含过期汇率，暂无法计算回撤。'],
  ])('explains %s without interpreting unavailable drawdown as zero', async (reason, seriesPoints, message) => {
    getRisk.mockResolvedValueOnce(makeRisk({
      drawdown: {
        seriesPoints,
        maxDrawdownPct: 12,
        currentDrawdownPct: 3,
        alert: true,
        fxStale: false,
        unavailableReason: reason,
        firstSnapshotDate: seriesPoints ? '2026-03-17' : null,
        latestSnapshotDate: seriesPoints > 1 ? '2026-03-18' : null,
        excludedMissingPriceDates: reason === 'missing_prices' ? 4 : 0,
        excludedMissingFxDates: reason === 'missing_fx' ? 2 : 0,
      },
    }));

    render(<PortfolioPage />);
    await waitForInitialLoad();

    const card = within(screen.getByText('回撤监控').closest('div.rounded-2xl') as HTMLElement);
    expect(card.getByText(message)).toBeInTheDocument();
    expect(card.getByText('最大回撤: --')).toBeInTheDocument();
    expect(card.getByText('告警: 不可用')).toBeInTheDocument();
    expect(card.getByText(new RegExp(`权益样本 ${seriesPoints} 天`))).toBeInTheDocument();
    if (reason === 'missing_prices') expect(card.getByText('因历史价格不足跳过 4 天')).toBeInTheDocument();
    if (reason === 'missing_fx') expect(card.getByText('因缺少历史汇率跳过 2 天')).toBeInTheDocument();
    if (reason === 'stale_fx') expect(card.getByText(/2026-03-17 至 2026-03-18/)).toBeInTheDocument();
  });

  it.each(['stale', 'missing'] as const)('treats %s FX concentration summaries as unavailable instead of authoritative', async (fx) => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: fx === 'stale',
      positions: [makePosition()],
      limitations: fx === 'missing' ? ['fx_rates_missing'] : [],
    }));
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 10000,
        topWeightPct: 60,
        alert: true,
        topPositions: [{ symbol: '600519', marketValueBase: 6000, weightPct: 60, isAlert: true }],
      },
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: true,
        topSectors: [{ sector: '白酒', marketValueBase: 7000, weightPct: 70, symbolCount: 2, isAlert: true }],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    for (const label of ['个股集中', '行业集中']) {
      const flag = screen.getByText(label).closest('div.rounded-xl');
      expect(flag).not.toBeNull();
      expect(within(flag as HTMLElement).getByText('--')).toBeInTheDocument();
      expect(within(flag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    }
    expect(screen.queryByText('Top1: 白酒')).not.toBeInTheDocument();
    expect(screen.queryByText('60.00%')).not.toBeInTheDocument();
    expect(screen.getByText(fx === 'stale' ? '部分金额使用过期汇率' : '部分金额缺少汇率')).toBeInTheDocument();
    expect(screen.queryByTestId('portfolio-weight-bar')).not.toBeInTheDocument();
  });

  it.each<{
    priceAvailable?: boolean;
    priceSource: string;
    lastPrice: number;
    separateAccount?: boolean;
  }>([
    { priceAvailable: false, priceSource: 'missing', lastPrice: 0 },
    { priceAvailable: undefined, priceSource: 'missing', lastPrice: 0 },
    { priceAvailable: undefined, priceSource: 'history_close', lastPrice: 1600 },
    { priceAvailable: false, priceSource: 'history_close', lastPrice: 1600 },
    { priceAvailable: true, priceSource: 'missing', lastPrice: 1600 },
    { priceAvailable: true, priceSource: 'history_close', lastPrice: 0 },
    { priceAvailable: true, priceSource: 'history_close', lastPrice: -1 },
    { priceAvailable: true, priceSource: 'history_close', lastPrice: NaN },
    { priceAvailable: true, priceSource: 'history_close', lastPrice: Infinity },
    { priceAvailable: false, priceSource: 'missing', lastPrice: 0, separateAccount: true },
  ])('hides concentration and exposure conclusions for an unusable quote: %j', async ({ separateAccount = false, ...quote }) => {
    const snapshot = makeSnapshot({
      fxStale: false,
      positions: [
        makePosition({
          symbol: '600519',
          market: 'cn',
          currency: 'CNY',
          valuationCurrency: 'CNY',
          marketValueBase: 6000,
          priceAvailable: true,
        }),
        makePosition({
          symbol: 'AAPL',
          market: 'us',
          currency: 'USD',
          valuationCurrency: 'CNY',
          marketValueBase: 0,
          priceDate: null,
          priceStale: true,
          ...quote,
        }),
      ],
    });
    snapshot.totalMarketValue = 6000;
    snapshot.accounts[0].totalMarketValue = 6000;
    if (separateAccount) {
      const unpricedPosition = snapshot.accounts[0].positions.pop()!;
      snapshot.accounts.push({
        ...snapshot.accounts[0],
        accountId: 2,
        accountName: 'Account 2',
        totalMarketValue: 0,
        positions: [unpricedPosition],
      });
      snapshot.accountCount = 2;
    }
    getSnapshot.mockResolvedValueOnce(snapshot);
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 6000,
        topWeightPct: 100,
        alert: true,
        topPositions: [{ symbol: '600519', marketValueBase: 6000, weightPct: 100, isAlert: true }],
      },
      sectorConcentration: {
        totalMarketValue: 6000,
        topWeightPct: 100,
        alert: true,
        topSectors: [{ sector: '白酒', marketValueBase: 6000, weightPct: 100, symbolCount: 1, isAlert: true }],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      },
      stopLoss: {
        nearAlert: true,
        triggeredCount: 1,
        nearCount: 1,
        items: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    for (const label of ['个股集中', '行业集中']) {
      const flag = screen.getByText(label).closest('div.rounded-xl');
      expect(flag).not.toBeNull();
      expect(within(flag as HTMLElement).getByText('--')).toBeInTheDocument();
      expect(within(flag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    }
    expect(screen.getAllByText('暴露不可用')).toHaveLength(2);
    expect(screen.queryByText('US')).not.toBeInTheDocument();
    expect(screen.queryByText('100.00%')).not.toBeInTheDocument();
    const concentrationCard = screen.getByRole('heading', { name: '组合集中度' }).closest('div.rounded-2xl');
    expect(concentrationCard).not.toBeNull();
    const concentrationScope = within(concentrationCard as HTMLElement);
    expect(concentrationScope.getByText('估值覆盖不足，暂无法计算集中度')).toBeInTheDocument();
    expect(concentrationScope.getByText('1 项持仓缺少报价')).toBeInTheDocument();
    expect(concentrationScope.queryByText(/展示口径/)).not.toBeInTheDocument();
    expect(concentrationScope.getByText('板块集中度告警: 不可用')).toBeInTheDocument();
    expect(concentrationScope.getByText('Top1 权重: --')).toBeInTheDocument();
    const priceFlag = screen.getByText('价格质量').closest('div.rounded-xl');
    expect(priceFlag).not.toBeNull();
    expect(within(priceFlag as HTMLElement).getByText('缺价: 1 · 过期价: 0')).toBeInTheDocument();
    expect(within(priceFlag as HTMLElement).getByText('需处理')).toBeInTheDocument();
    const stopLossFlag = screen.getByText('止损', { exact: true }).closest('div.rounded-xl');
    expect(stopLossFlag).not.toBeNull();
    expect(within(stopLossFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    const stopLossCard = screen.getByText('止损接近预警').closest('div.rounded-2xl');
    expect(stopLossCard).not.toBeNull();
    const stopLossScope = within(stopLossCard as HTMLElement);
    expect(stopLossScope.getByText('触发数: --')).toBeInTheDocument();
    expect(stopLossScope.getByText('接近数: --')).toBeInTheDocument();
    expect(stopLossScope.getByText('告警: 不可用')).toBeInTheDocument();
  });

  it.each([false, true])('keeps genuine 100%% concentration available with a usable quote (stale: %s)', async (priceStale) => {
    const snapshot = makeSnapshot({
      fxStale: false,
      positions: [makePosition({ priceStale })],
    });
    snapshot.totalMarketValue = 1600;
    snapshot.accounts[0].totalMarketValue = 1600;
    getSnapshot.mockResolvedValueOnce(snapshot);
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 1600,
        topWeightPct: 100,
        alert: true,
        topPositions: [{ symbol: '600519', marketValueBase: 1600, weightPct: 100, isAlert: true }],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const flag = screen.getByText('个股集中').closest('div.rounded-xl');
    expect(flag).not.toBeNull();
    const flagScope = within(flag as HTMLElement);
    expect(flagScope.getByText('100.00%')).toBeInTheDocument();
    expect(flagScope.getByText('Top1: 600519')).toBeInTheDocument();
    expect(flagScope.getByText(priceStale ? '估算' : '需处理')).toBeInTheDocument();
    expect(screen.getByText('Top1 权重: 100.00%')).toBeInTheDocument();
    expect(screen.getByTestId('portfolio-weight-bar')).toHaveStyle({ width: '100%' });
  });

  it('uses nested account FX quality when the aggregate flag is incorrectly fresh', async () => {
    const snapshot = makeSnapshot({
      fxStale: false,
      positions: [makePosition({ marketValueBase: 6000 })],
    });
    snapshot.accounts[0].fxStale = true;
    getSnapshot.mockResolvedValueOnce(snapshot);
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 6000,
        topWeightPct: 100,
        alert: true,
        topPositions: [{ symbol: '600519', marketValueBase: 6000, weightPct: 100, isAlert: true }],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const concentrationFlag = screen.getByText('个股集中').closest('div.rounded-xl');
    expect(concentrationFlag).not.toBeNull();
    expect(within(concentrationFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(concentrationFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    expect(screen.getAllByText('暴露不可用')).toHaveLength(2);
  });

  it('marks price quality unavailable when the portfolio snapshot fails', async () => {
    getSnapshot.mockRejectedValueOnce(new Error('snapshot unavailable'));

    render(<PortfolioPage />);

    await screen.findByText('snapshot unavailable');
    const priceFlag = (await screen.findByText('价格质量')).closest('div.rounded-xl');
    expect(priceFlag).not.toBeNull();
    expect(within(priceFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(priceFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    const dashboard = screen.getByText('风险与暴露看板').closest('section');
    expect(within(dashboard as HTMLElement).getByText('总市值: --')).toBeInTheDocument();
    expect(within(dashboard as HTMLElement).queryByText(/总市值: CNY 0/)).not.toBeInTheDocument();
    expect(within(dashboard as HTMLElement).getByText('持仓: --')).toBeInTheDocument();
    expect(screen.getByText('共 -- 项')).toBeInTheDocument();
    expect(screen.getByText('账户数: --')).toBeInTheDocument();
    expect(screen.getByText('计价币种: --')).toBeInTheDocument();
    expect(screen.getByText('持仓快照不可用')).toBeInTheDocument();
    expect(screen.queryByText('当前无持仓数据')).not.toBeInTheDocument();
    expect(screen.queryByText('最新')).not.toBeInTheDocument();
    expect(screen.getByText('无法读取持仓估值')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '刷新数据' })).toHaveLength(1);
    expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
    expect(screen.queryByText('当前范围暂无持仓')).not.toBeInTheDocument();
  });

  it('treats partial server risk blocks as unavailable instead of normal', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockResolvedValueOnce({
      ...makeRisk(),
      concentration: {
        totalMarketValue: 10000,
        topWeightPct: 60,
        topPositions: [{ symbol: '600519', marketValueBase: 6000, weightPct: 60, isAlert: true }],
      } as never,
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        topSectors: [{ sector: '白酒', marketValueBase: 7000, weightPct: 70, symbolCount: 2, isAlert: true }],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      } as never,
      drawdown: {
        seriesPoints: 10,
        maxDrawdownPct: 18.5,
        currentDrawdownPct: 12.5,
        fxStale: false,
      } as never,
      stopLoss: {
        triggeredCount: 1,
        nearCount: 2,
        items: [],
      } as never,
      decisionSignalRisk: {
        total: 1,
        actions: { sell: 0, reduce: 1, alert: 0 },
        items: [],
      } as never,
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    for (const label of ['个股集中', '行业集中', '回撤', '止损', 'AI 信号']) {
      const card = screen.getByText(label).closest('div.rounded-xl');
      expect(card).not.toBeNull();
      const cardScope = within(card as HTMLElement);
      expect(cardScope.getAllByText('不可用').length).toBeGreaterThanOrEqual(1);
      expect(cardScope.getByText('--')).toBeInTheDocument();
    }

    const concentrationCard = screen.getByRole('heading', { name: '组合集中度' }).closest('div.rounded-2xl');
    expect(concentrationCard).not.toBeNull();
    const concentrationScope = within(concentrationCard as HTMLElement);
    expect(concentrationScope.getByText('板块集中度告警: 不可用')).toBeInTheDocument();
    expect(concentrationScope.getByText('Top1 权重: --')).toBeInTheDocument();
    expect(concentrationScope.getByText('集中度数据不可用')).toBeInTheDocument();
    expect(concentrationScope.queryByText('600519')).not.toBeInTheDocument();

    const drawdownCard = screen.getByText('回撤监控').closest('div.rounded-2xl');
    expect(drawdownCard).not.toBeNull();
    const drawdownScope = within(drawdownCard as HTMLElement);
    expect(drawdownScope.getByText('最大回撤: --')).toBeInTheDocument();
    expect(drawdownScope.getByText('当前回撤: --')).toBeInTheDocument();
    expect(drawdownScope.getByText('告警: 不可用')).toBeInTheDocument();

    const stopLossCard = screen.getByText('止损接近预警').closest('div.rounded-2xl');
    expect(stopLossCard).not.toBeNull();
    const stopLossScope = within(stopLossCard as HTMLElement);
    expect(stopLossScope.getByText('触发数: --')).toBeInTheDocument();
    expect(stopLossScope.getByText('接近数: --')).toBeInTheDocument();
    expect(stopLossScope.getByText('告警: 不可用')).toBeInTheDocument();

    const aiRiskCard = screen.getByText('AI 风险信号').closest('div.rounded-2xl');
    expect(aiRiskCard).not.toBeNull();
    expect(within(aiRiskCard as HTMLElement).getByText('信号风险暂不可用')).toBeInTheDocument();
  });

  it('treats an all-UNCLASSIFIED sector result as unavailable and falls back to positions', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: false,
      positions: [makePosition({ symbol: 'AAPL', market: 'us' }), makePosition({ symbol: 'SOXX', market: 'us' })],
    }));
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 10000,
        topWeightPct: 60,
        alert: true,
        topPositions: [{ symbol: 'AAPL', marketValueBase: 6000, weightPct: 60, isAlert: true }],
      },
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 100,
        alert: true,
        topSectors: [{
          sector: 'UNCLASSIFIED',
          marketValueBase: 10000,
          weightPct: 100,
          symbolCount: 2,
          isAlert: true,
        }],
        coverage: { classifiedCount: 0, unclassifiedCount: 2, failedCount: 0 },
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(sectorFlag).not.toBeNull();
    expect(within(sectorFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    expect(within(sectorFlag as HTMLElement).getByText('--')).toBeInTheDocument();

    const concentrationCard = screen.getByText('行业数据暂不可用，当前展示个股集中度').closest('div.rounded-2xl');
    expect(concentrationCard).not.toBeNull();
    const concentrationScope = within(concentrationCard as HTMLElement);
    expect(concentrationScope.getByText('板块集中度告警: 不可用')).toBeInTheDocument();
    expect(concentrationScope.getByText('Top1 权重: 60.00%')).toBeInTheDocument();
    expect(screen.queryByText('UNCLASSIFIED')).not.toBeInTheDocument();
  });

  it('treats partially covered sector risk as unavailable instead of presenting a subset as complete', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: false,
      positions: ['AAPL', 'SOXX', 'JEPQ'].map((symbol) => makePosition({ symbol, market: 'us' })),
    }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 60,
        alert: true,
        topSectors: [
          {
            sector: 'UNCLASSIFIED',
            marketValueBase: 6000,
            weightPct: 60,
            symbolCount: 2,
            isAlert: true,
          },
          {
            sector: 'Technology',
            marketValueBase: 4000,
            weightPct: 40,
            symbolCount: 1,
            isAlert: false,
          },
        ],
        coverage: { classifiedCount: 1, unclassifiedCount: 2, failedCount: 0 },
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(screen.queryByText('Top1: Technology')).not.toBeInTheDocument();
    expect(screen.queryByText('40.00%')).not.toBeInTheDocument();
    const concentrationCard = screen.getByRole('heading', { name: '组合集中度' }).closest('div.rounded-2xl');
    expect(concentrationCard).not.toBeNull();
    const concentrationScope = within(concentrationCard as HTMLElement);
    expect(concentrationScope.getByText('已分类 1/3 个标的 · 未分类 2 个')).toBeInTheDocument();
    expect(concentrationScope.getByText('集中度数据不可用')).toBeInTheDocument();
    expect(concentrationScope.queryByText(/展示口径/)).not.toBeInTheDocument();
    expect(concentrationScope.getByText('板块集中度告警: 不可用')).toBeInTheDocument();
    expect(concentrationScope.getByText('Top1 权重: --')).toBeInTheDocument();
    expect(screen.queryByText('UNCLASSIFIED')).not.toBeInTheDocument();
  });

  it.each(['complete', 'missingPrice', 'missingFx'] as const)('shows diagnostics for verified partial sector coverage (%s)', async (valuation) => {
    const positions = ['AAPL', 'TSLA', 'SOXX', 'PLTR', 'ARKK'].map((symbol, index) => makePosition({
      symbol,
      market: 'us',
      marketValueBase: [800, 400, 320, 240, 240][index],
      priceAvailable: index !== 0 || valuation !== 'missingPrice',
      fxAvailable: index !== 0 || valuation !== 'missingFx',
    }));
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions }));
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 2000,
        topWeightPct: 40,
        coverageComplete: valuation === 'complete',
        alert: valuation === 'complete',
        topPositions: [{ symbol: 'AAPL', marketValueBase: 800, weightPct: 40, isAlert: valuation === 'complete' }],
      },
      sectorConcentration: {
        totalMarketValue: 2000,
        topWeightPct: 40,
        coverageComplete: false,
        alert: false,
        topSectors: [
          { sector: 'UNCLASSIFIED', marketValueBase: 800, weightPct: 40, symbolCount: 3, isAlert: false },
          { sector: 'Technology', marketValueBase: 800, weightPct: 40, symbolCount: 1, isAlert: false },
          { sector: 'Consumer Cyclical', marketValueBase: 400, weightPct: 20, symbolCount: 1, isAlert: false },
        ],
        coverage: { classifiedCount: 2, unclassifiedCount: 3, unsupportedCount: 1, pendingCount: 1, failedCount: 1 },
        classifiedMarketValuePct: 60,
        sources: ['yfinance'],
        errors: ['ARKK: unavailable'],
      },
    }));

    render(<PortfolioPage />);
    await waitForInitialLoad();

    expect(screen.getByText('已分类 2/5 个标的 · 未分类 3 个')).toBeInTheDocument();
    expect(screen.getByText('1 个标的暂无行业数据支持 · 1 个标的待查询 · 1 个标的分类查询失败')).toBeInTheDocument();
    expect(screen.getByText('分类来源 Yahoo Finance')).toBeInTheDocument();
    expect(screen.getByText('板块集中度告警: 不可用')).toBeInTheDocument();
    expect(screen.queryByText('Top1: Technology')).not.toBeInTheDocument();
    const flag = within(screen.getByText('行业集中').closest('div.rounded-xl') as HTMLElement);
    if (valuation === 'complete') {
      expect(screen.getByText('已分类标的占已估值市值 60.00%')).toBeInTheDocument();
      expect(flag.getByText('部分可用')).toBeInTheDocument();
      expect(flag.getByText('40.00%')).toBeInTheDocument();
      expect(flag.getByText('已分类行业中权重最高：Technology')).toBeInTheDocument();
      expect(screen.getByText('已分类行业中权重最高：Technology · 占组合市值 40.00%')).toBeInTheDocument();
      expect(flag.queryByText('需处理')).not.toBeInTheDocument();
    } else {
      expect(screen.queryByText('已分类标的占已估值市值 60.00%')).not.toBeInTheDocument();
      expect(flag.getByText('--')).toBeInTheDocument();
      expect(flag.queryByText('已分类行业中权重最高：Technology')).not.toBeInTheDocument();
      expect(screen.getByText(valuation === 'missingPrice'
        ? '1 项持仓缺少报价'
        : '部分金额缺少汇率')).toBeInTheDocument();
    }
  });

  it.each(['classified', 'partial', 'stale'] as const)('uses absolute portfolio weights and truthful classification coverage (%s)', async (scope) => {
    const weights = [31, 14, 10, 7, 6, 4, 3, ...Array<number>(26).fill(0.9), 1.6];
    const positions = weights.map((weight, index) => makePosition({
      symbol: `US${index + 1}`, market: 'us', currency: 'USD', valuationCurrency: 'USD',
      marketValueBase: weight * 100,
      priceStale: scope === 'stale' && index >= 28,
      fxAvailable: true,
    }));
    const snapshot = makeSnapshot({ fxStale: false, positions });
    snapshot.currency = 'USD';
    snapshot.totalMarketValue = 10000;
    snapshot.accounts[0].baseCurrency = 'USD';
    snapshot.accounts[0].totalMarketValue = 10000;
    getSnapshot.mockResolvedValueOnce(snapshot);
    const classified = scope === 'classified';
    const topPositions = weights.slice(0, 7).map((weightPct, index) => ({
      symbol: positions[index].symbol, marketValueBase: weightPct * 100, weightPct, isAlert: false,
    }));
    const topSectors = topPositions.map((position, index) => ({
      sector: `Sector ${index + 1}`, marketValueBase: position.marketValueBase,
      weightPct: position.weightPct, symbolCount: 1, isAlert: false,
    }));
    if (!classified) {
      topSectors.splice(4, 0, {
        sector: 'UNCLASSIFIED', marketValueBase: 610, weightPct: 6.1, symbolCount: 6, isAlert: false,
      });
    }
    getRisk.mockResolvedValueOnce(makeRisk({
      currency: 'USD',
      concentration: {
        totalMarketValue: 10000, topWeightPct: 31, alert: false,
        coverageComplete: scope !== 'stale', topPositions,
      },
      sectorConcentration: {
        totalMarketValue: 10000, topWeightPct: 31, alert: false, coverageComplete: classified,
        topSectors,
        coverage: { classifiedCount: classified ? 34 : 28, unclassifiedCount: classified ? 0 : 6, failedCount: 0 },
        classifiedMarketValuePct: classified ? 100 : 93.9,
        errors: [],
      },
    }));

    render(<PortfolioPage />);
    await waitForInitialLoad();
    const title = scope === 'stale' ? '组合集中度' : classified ? '行业集中度分布' : '行业覆盖与个股集中度';
    const concentrationCard = screen.getByRole('heading', { name: title }).closest('div.rounded-2xl');
    const concentrationScope = within(concentrationCard as HTMLElement);

    if (classified) expect(concentrationScope.getByText('已分类 34/34 个标的 · 未分类 0 个')).toBeInTheDocument();
    else expect(concentrationScope.getByText('已分类 28/34 个标的 · 未分类 6 个')).toBeInTheDocument();
    expect(concentrationScope.queryByText('UNCLASSIFIED')).not.toBeInTheDocument();

    if (scope === 'stale') {
      expect(concentrationScope.getByText('估值覆盖不足，暂无法计算集中度')).toBeInTheDocument();
      expect(concentrationScope.getByText('已纳入估值 34/34 项持仓')).toBeInTheDocument();
      expect(concentrationScope.getByText('6 项持仓使用过期报价')).toBeInTheDocument();
      expect(concentrationScope.queryByText(/展示口径|已分类标的占已估值市值/)).not.toBeInTheDocument();
      expect(concentrationScope.queryByTestId('portfolio-weight-bar')).not.toBeInTheDocument();
    } else {
      expect(concentrationScope.getAllByTestId('portfolio-weight-bar')).toHaveLength(6);
      expect(concentrationScope.getAllByTestId('portfolio-weight-bar')[0]).toHaveStyle({ width: '31%' });
      expect(concentrationScope.getByText(classified ? 'Sector 1' : 'US1')).toBeInTheDocument();
      expect(concentrationScope.queryByText(classified ? 'Sector 7' : 'US7')).not.toBeInTheDocument();
      expect(concentrationScope.getByText(`板块集中度告警: ${classified ? '否' : '不可用'}`)).toBeInTheDocument();
    }
  });

  it.each([
    { classifiedCount: 0, unclassifiedCount: 0, failedCount: 0, errors: [] },
    { classifiedCount: undefined, unclassifiedCount: 0, failedCount: 0, errors: [] },
    { classifiedCount: 1, unclassifiedCount: 1, failedCount: 0, errors: [] },
    { classifiedCount: 1, unclassifiedCount: 0, failedCount: 1, errors: [] },
    { classifiedCount: 1, unclassifiedCount: 0, failedCount: 0, errors: ['classification failed'] },
  ])('marks sector risk unavailable for incomplete classification evidence: %j', async ({ errors, ...coverage }) => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 100,
        alert: true,
        topSectors: [{ sector: 'Technology', marketValueBase: 10000, weightPct: 100, symbolCount: 1, isAlert: true }],
        coverage,
        errors,
      },
    }));

    render(<PortfolioPage />);
    await waitForInitialLoad();
    const flag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(within(flag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(flag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    expect(screen.getByText('板块集中度告警: 不可用')).toBeInTheDocument();
    expect(screen.queryByText('Top1: Technology')).not.toBeInTheDocument();
  });

  it('requires explicit sector coverage counters before declaring sector risk available', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: false,
        topSectors: [{ sector: '白酒', marketValueBase: 7000, weightPct: 70, symbolCount: 2, isAlert: false }],
        coverage: {},
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(sectorFlag).not.toBeNull();
    expect(within(sectorFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(sectorFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    expect(screen.queryByText('Top1: 白酒')).not.toBeInTheDocument();
  });

  it('requires an explicit sector error array before declaring sector risk available', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: false,
        topSectors: [{ sector: '白酒', marketValueBase: 7000, weightPct: 70, symbolCount: 2, isAlert: false }],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
      } as never,
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(sectorFlag).not.toBeNull();
    expect(within(sectorFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(screen.queryByText('Top1: 白酒')).not.toBeInTheDocument();
  });

  it('rejects numeric-string sector weights without crashing the page', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: false,
        topSectors: [{
          sector: '白酒',
          marketValueBase: 7000,
          weightPct: '70',
          symbolCount: 2,
          isAlert: false,
        } as never],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(sectorFlag).not.toBeNull();
    expect(within(sectorFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(screen.getByText('集中度数据不可用')).toBeInTheDocument();
    expect(screen.queryByText(/展示口径/)).not.toBeInTheDocument();
  });

  it('treats malformed sector rows as unavailable instead of crashing the page', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: true,
        topSectors: [{
          sector: null,
          marketValueBase: 7000,
          weightPct: 70,
          symbolCount: 2,
          isAlert: true,
        } as never],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(sectorFlag).not.toBeNull();
    expect(within(sectorFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(screen.getByText('集中度数据不可用')).toBeInTheDocument();
  });

  it('treats a malformed sector row collection as unavailable', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: true,
        topSectors: { sector: 'Technology', weightPct: 70 } as never,
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(sectorFlag).not.toBeNull();
    expect(within(sectorFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(screen.getByText('集中度数据不可用')).toBeInTheDocument();
  });

  it('requires a valid top-position row before showing concentration status', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false }));
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 10000,
        topWeightPct: 60,
        alert: true,
        topPositions: { symbol: '600519', weightPct: 60 } as never,
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const concentrationFlag = screen.getByText('个股集中').closest('div.rounded-xl');
    expect(concentrationFlag).not.toBeNull();
    expect(within(concentrationFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(concentrationFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
  });

  it.each([
    [{ symbol: '', weightPct: 60 }, { symbol: 'AAPL', weightPct: 40 }],
    [{ symbol: '600519', weightPct: 40 }, { symbol: 'AAPL', weightPct: 60 }],
    [{ symbol: '600519', weightPct: 60 }, { symbol: '', weightPct: 40 }],
    [{ symbol: '600519', weightPct: '60' }],
    [{ symbol: '600519', weightPct: 60 }, { symbol: 'AAPL', weightPct: 70 }],
  ])('rejects inconsistent concentration rows instead of relabeling Top1: %j', async (...topPositions) => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 10000,
        topWeightPct: 60,
        alert: true,
        topPositions: topPositions as never,
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const concentrationFlag = screen.getByText('个股集中').closest('div.rounded-xl');
    expect(within(concentrationFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(concentrationFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    expect(screen.queryByText('Top1: AAPL')).not.toBeInTheDocument();
    expect(screen.getByText('集中度数据不可用')).toBeInTheDocument();
    expect(screen.queryByTestId('portfolio-weight-bar')).not.toBeInTheDocument();
  });

  it.each([
    { summary: 80, weights: [20, 80] },
    { summary: 80, weights: [70, 30] },
    { summary: 70, weights: [70, 80] },
    { summary: 120, weights: [120] },
  ])('rejects inconsistent sector Top1 evidence: %j', async ({ summary, weights }) => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition()] }));
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: {
        totalMarketValue: 10000, topWeightPct: 60, alert: true,
        topPositions: [{ symbol: '600519', marketValueBase: 6000, weightPct: 60, isAlert: true }],
      },
      sectorConcentration: {
        totalMarketValue: 10000, topWeightPct: summary, alert: true,
        topSectors: weights.map((weightPct, index) => ({
          sector: index === 0 ? '白酒' : '科技', marketValueBase: weightPct * 100,
          weightPct, symbolCount: 1, isAlert: true,
        })),
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 }, errors: [],
      },
    }));
    render(<PortfolioPage />);
    await waitForInitialLoad();
    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(within(sectorFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(sectorFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    expect(screen.queryByText('Top1: 白酒')).not.toBeInTheDocument();
    expect(screen.getByText('行业数据暂不可用，当前展示个股集中度')).toBeInTheDocument();
    expect(screen.getByText('Top1: 600519')).toBeInTheDocument();
  });

  it.each(['position', 'sector'])('keeps valid %s concentration with rounded-zero tail weights', async (kind) => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [
      makePosition({ symbol: '600519', marketValueBase: 10000000 }),
      makePosition({ symbol: '000001', lastPrice: 1, marketValueBase: 1 }),
    ] }));
    const topPositions = [
      { symbol: '600519', marketValueBase: 10000000, weightPct: 100, isAlert: true },
      { symbol: '000001', marketValueBase: 1, weightPct: 0, isAlert: false },
    ];
    getRisk.mockResolvedValueOnce(makeRisk({
      concentration: { totalMarketValue: 10000001, topWeightPct: 100, alert: true, topPositions },
      ...(kind === 'sector' ? { sectorConcentration: {
        totalMarketValue: 10000001, topWeightPct: 100, alert: true,
        topSectors: topPositions.map((row, index) => ({ ...row, sector: index ? '银行' : '白酒', symbolCount: 1 })),
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 }, errors: [],
      } } : {}),
    }));
    render(<PortfolioPage />);
    await waitForInitialLoad();
    const flag = screen.getByText(kind === 'sector' ? '行业集中' : '个股集中').closest('div.rounded-xl');
    expect(within(flag as HTMLElement).getByText('100.00%')).toBeInTheDocument();
    expect(within(flag as HTMLElement).getByText('需处理')).toBeInTheDocument();
    expect(within(flag as HTMLElement).getByText(kind === 'sector' ? 'Top1: 白酒' : 'Top1: 600519')).toBeInTheDocument();
    expect(screen.getByTestId('portfolio-weight-bar')).toHaveStyle({ width: '100%' });
    expect(screen.getByText(kind === 'sector' ? '行业集中度分布' : '行业数据暂不可用，当前展示个股集中度')).toBeInTheDocument();
  });

  it('marks stop-loss risk unavailable when any holding lacks a usable quote', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      fxStale: false,
      positions: [makePosition({
        lastPrice: 0,
        priceAvailable: false,
        priceStale: true,
      })],
    }));
    getRisk.mockResolvedValueOnce(makeRisk({
      stopLoss: {
        nearAlert: true,
        triggeredCount: 1,
        nearCount: 0,
        items: [{ symbol: '600519' }],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const stopLossFlag = screen.getByText('止损').closest('div.rounded-xl');
    expect(stopLossFlag).not.toBeNull();
    expect(within(stopLossFlag as HTMLElement).getByText('--')).toBeInTheDocument();
    expect(within(stopLossFlag as HTMLElement).getAllByText('不可用')).toHaveLength(2);
    const stopLossCard = screen.getByText('止损接近预警').closest('div.rounded-2xl');
    expect(stopLossCard).not.toBeNull();
    expect(within(stopLossCard as HTMLElement).getByText('告警: 不可用')).toBeInTheDocument();
  });

  it('uses the validated sector block alert when a top row disagrees', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: false, positions: [makePosition(), makePosition({ symbol: '000001' })] }));
    getRisk.mockResolvedValueOnce(makeRisk({
      sectorConcentration: {
        totalMarketValue: 10000,
        topWeightPct: 70,
        alert: true,
        topSectors: [{ sector: '白酒', marketValueBase: 7000, weightPct: 70, symbolCount: 2, isAlert: false }],
        coverage: { classifiedCount: 2, unclassifiedCount: 0, failedCount: 0 },
        errors: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();
    const sectorFlag = screen.getByText('行业集中').closest('div.rounded-xl');
    expect(sectorFlag).not.toBeNull();
    expect(within(sectorFlag as HTMLElement).getByText('需处理')).toBeInTheDocument();
    expect(within(sectorFlag as HTMLElement).getByText('70.00%')).toBeInTheDocument();
    expect(screen.getByText('板块集中度告警: 是')).toBeInTheDocument();
  });

  it('counts missing and stale price-quality positions without double counting missing quotes', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      positions: [
        makePosition({
          symbol: 'HK00700',
          market: 'hk',
          currency: 'HKD',
          valuationCurrency: 'CNY',
          marketValueBase: 4200,
          priceStale: true,
          priceAvailable: true,
        }),
        makePosition({
          symbol: 'AAPL',
          market: 'us',
          currency: 'USD',
          valuationCurrency: 'CNY',
          marketValueBase: 0,
          lastPrice: 0,
          priceSource: 'missing',
          priceDate: null,
          priceStale: true,
          priceAvailable: false,
        }),
      ],
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const card = screen.getByText('价格质量').closest('div.rounded-xl');
    expect(card).not.toBeNull();
    const cardScope = within(card as HTMLElement);
    expect(cardScope.getByText('2')).toBeInTheDocument();
    expect(cardScope.getByText('缺价: 1 · 过期价: 1')).toBeInTheDocument();
  });

  it('labels an incomplete USD account valuation and excludes missing FX and quote rows', async () => {
    const snapshot = makeSnapshot({
      positions: [
        makePosition({ symbol: 'AAPL', priceStale: true, marketValueBase: 100, priceCurrency: 'USD' }),
        makePosition({ symbol: 'MSFT', priceAvailable: false, marketValueBase: 0 }),
        makePosition({ symbol: 'HK00700', fxAvailable: false, marketValueBase: 0 }),
      ],
    });
    snapshot.accounts[0].baseCurrency = 'USD';
    snapshot.accounts[0].totalMarketValue = 100;
    getSnapshot.mockResolvedValueOnce(snapshot);

    render(<PortfolioPage />);

    expect(await screen.findByText('当前报价 1/3 · 历史报价 1 · 缺价 1 · 纳入估值 1/3')).toBeInTheDocument();
    expect(screen.getByText('部分历史估值: USD 100.00')).toBeInTheDocument();
    expect(screen.getByText('缺少汇率，无法折算的金额未计入。')).toBeInTheDocument();
    expect(screen.getByText('USD 1600.0000')).toBeInTheDocument();
    expect(screen.queryByText('总市值: CNY 2,000.00')).not.toBeInTheDocument();
  });

  it('counts a missing quote once when it is also marked stale', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      positions: [
        makePosition({
          symbol: 'AAPL',
          market: 'us',
          currency: 'USD',
          valuationCurrency: 'USD',
          marketValueBase: 0,
          lastPrice: 0,
          priceSource: 'missing',
          priceDate: null,
          priceStale: true,
          priceAvailable: false,
        }),
      ],
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const card = screen.getByText('价格质量').closest('div.rounded-xl');
    expect(card).not.toBeNull();
    const cardScope = within(card as HTMLElement);
    expect(cardScope.getByText('1')).toBeInTheDocument();
    expect(cardScope.getByText('缺价: 1 · 过期价: 0')).toBeInTheDocument();
  });

  it('shows aggregate partial valuation limitations near summary totals', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({
      dataQuality: 'partial',
      limitations: ['realtime_quote_best_effort', 'fx_and_cost_basis_partial'],
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(await screen.findByText('组合估值限制')).toBeInTheDocument();
    expect(screen.getByText(/实时行情为尽力获取/)).toBeInTheDocument();
    expect(screen.getByText(/汇率与成本基础为部分口径/)).toBeInTheDocument();
  });

  it('renders portfolio risk drawdown labels in English UI mode', async () => {
    renderEnglishPage();

    await waitForInitialLoad();

    expect(await screen.findByText('Portfolio management')).toBeInTheDocument();
    expect(screen.getByText('Drawdown monitor')).toBeInTheDocument();
    expect(screen.getAllByText(/Max drawdown:/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Current drawdown:/).length).toBeGreaterThan(0);
    expect(screen.getByText('Stop-loss proximity warning')).toBeInTheDocument();
    expect(screen.getByText('Scope')).toBeInTheDocument();
    expect(screen.getByText('AI risk signals')).toBeInTheDocument();
    expect(screen.getByText('No defensive signals')).toBeInTheDocument();
    expect(screen.queryByText('回撤监控')).not.toBeInTheDocument();
  });

  it('renders portfolio decision signal risk summary', async () => {
    getRisk.mockResolvedValueOnce(makeRisk({
      decisionSignalRisk: {
        available: true,
        total: 2,
        actions: { sell: 1, reduce: 0, alert: 1 },
        items: [
          {
            accountId: 1,
            symbol: '600519',
            market: 'cn',
            signal: makeDecisionSignal({ id: 201, action: 'sell', actionLabel: null }),
          },
          {
            accountId: 1,
            symbol: '300750',
            market: 'cn',
            signal: makeDecisionSignal({ id: 202, stockCode: '300750', action: 'alert', actionLabel: null }),
          },
        ],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(screen.getByText('AI 风险信号')).toBeInTheDocument();
    expect(screen.getByText(/风险信号: 2/)).toBeInTheDocument();
    expect(screen.getByText(/卖出: 1 · 减仓: 0 · 预警: 1/)).toBeInTheDocument();
    expect(screen.getByText('600519 · 卖出')).toBeInTheDocument();
    expect(screen.getByText('300750 · 预警')).toBeInTheDocument();
    expect(screen.queryByText('600519 · sell')).not.toBeInTheDocument();
    expect(screen.queryByText('300750 · alert')).not.toBeInTheDocument();
  });

  it('uses the current UI language for portfolio decision signal risk action labels', async () => {
    getRisk.mockResolvedValueOnce(makeRisk({
      decisionSignalRisk: {
        available: true,
        total: 1,
        actions: { sell: 1, reduce: 0, alert: 0 },
        items: [
          {
            accountId: 1,
            symbol: '600519',
            market: 'cn',
            signal: makeDecisionSignal({ id: 203, action: 'sell', actionLabel: '卖出' }),
          },
        ],
      },
    }));

    renderEnglishPage();

    await waitForInitialLoad();

    expect(screen.getByText('AI risk signals')).toBeInTheDocument();
    expect(screen.getByText('600519 · Sell')).toBeInTheDocument();
    expect(screen.queryByText('600519 · 卖出')).not.toBeInTheDocument();
    expect(screen.queryByText('600519 · sell')).not.toBeInTheDocument();
  });

  it('renders portfolio decision signal risk fail-open state', async () => {
    getRisk.mockResolvedValueOnce(makeRisk({
      decisionSignalRisk: {
        available: false,
        total: 0,
        actions: { sell: 0, reduce: 0, alert: 0 },
        items: [],
      },
    }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(screen.getByText('信号风险暂不可用')).toBeInTheDocument();
  });

  it('refreshes FX for a single selected account and only reloads snapshot/risk', async () => {
    getSnapshot
      .mockResolvedValueOnce(makeSnapshot({ fxStale: true }))
      .mockResolvedValueOnce(makeSnapshot({ accountId: 1, fxStale: true }))
      .mockResolvedValueOnce(makeSnapshot({ accountId: 1, fxStale: false }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const accountSelect = screen.getAllByRole('combobox')[0];
    fireEvent.change(accountSelect, { target: { value: '1' } });

    await waitFor(() => {
      expect(getSnapshot).toHaveBeenLastCalledWith({ accountId: 1, costMethod: 'fifo', includeRealtime: true });
    });

    const snapshotCallsBeforeRefresh = getSnapshot.mock.calls.length;
    const riskCallsBeforeRefresh = getRisk.mock.calls.length;
    const tradeCallsBeforeRefresh = listTrades.mock.calls.length;

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));

    await waitFor(() => expect(refreshFx).toHaveBeenCalledWith({ accountId: 1 }));
    expect(await screen.findByText('汇率已刷新，共更新 1 对。')).toBeInTheDocument();
    await waitFor(() => expect(getSnapshot).toHaveBeenCalledTimes(snapshotCallsBeforeRefresh + 1));
    await waitFor(() => expect(getRisk).toHaveBeenCalledTimes(riskCallsBeforeRefresh + 1));
    expect(listTrades).toHaveBeenCalledTimes(tradeCallsBeforeRefresh);
    expect(listCashLedger).not.toHaveBeenCalled();
    expect(listCorporateActions).not.toHaveBeenCalled();
    expect(screen.getByText('最新')).toBeInTheDocument();
  });

  it('refreshes FX for the full portfolio without sending accountId and shows neutral feedback when no pair exists', async () => {
    refreshFx.mockResolvedValueOnce({
      asOf: '2026-03-19',
      accountCount: 1,
      refreshEnabled: true,
      disabledReason: null,
      pairCount: 0,
      updatedCount: 0,
      staleCount: 0,
      errorCount: 0,
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));

    await waitFor(() => expect(refreshFx).toHaveBeenCalledWith({ accountId: undefined }));
    expect(await screen.findByText('当前范围无可刷新的汇率对。')).toBeInTheDocument();
  });

  it('shows disabled feedback when FX online refresh is disabled even without a disabled reason', async () => {
    refreshFx.mockResolvedValueOnce({
      asOf: '2026-03-19',
      accountCount: 1,
      refreshEnabled: false,
      pairCount: 1,
      updatedCount: 0,
      staleCount: 0,
      errorCount: 0,
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));

    expect(await screen.findByText('汇率在线刷新已被禁用。')).toBeInTheDocument();
  });

  it('renders backend-provided position valuation fields and stale missing-price hint', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: true, positions: [
      { symbol: 'HK00700', market: 'hk', currency: 'HKD', quantity: 10, avgCost: 400, totalCost: 4000, lastPrice: 420, marketValueBase: 4200, unrealizedPnlBase: 200, unrealizedPnlPct: 5, valuationCurrency: 'HKD', priceSource: 'history_close', priceDate: '2026-03-18', priceStale: true, priceAvailable: true },
      { symbol: 'AAPL', market: 'us', currency: 'USD', quantity: 5, avgCost: 100, totalCost: 500, lastPrice: 0, marketValueBase: 0, unrealizedPnlBase: 0, unrealizedPnlPct: null, valuationCurrency: 'USD', priceSource: 'missing', priceDate: null, priceStale: true, priceAvailable: false },
    ] }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    expect(await screen.findByText('HK00700')).toBeInTheDocument();
    expect(screen.getByText('420.0000')).toBeInTheDocument();
    expect(screen.getByText('HKD 4,200.00')).toBeInTheDocument();
    expect(screen.getByText('+5.00%')).toBeInTheDocument();
    expect(screen.getByText('收盘价 · 2026-03-18')).toBeInTheDocument();
    expect(screen.getByText('缺价')).toBeInTheDocument();
    expect(screen.getAllByText('--').length).toBeGreaterThanOrEqual(2);

    const hkRow = screen.getByText('HK00700').closest('tr');
    const aaplRow = screen.getByText('AAPL').closest('tr');
    expect(hkRow).not.toBeNull();
    expect(aaplRow).not.toBeNull();

    const hkRowCells = within(hkRow as HTMLTableRowElement).getAllByRole('cell');
    const aaplRowCells = within(aaplRow as HTMLTableRowElement).getAllByRole('cell');
    expect(hkRowCells.at(-3)).toHaveClass('text-success');
    expect(aaplRowCells.at(-3)).toHaveClass('text-secondary');
  });

  it('loads latest active signals for holdings without scanning paginated signal lists', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ positions: [
      { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
    ] }));
    const latestSignal = makeDecisionSignal({
      id: 101,
      stockCode: '600519',
      riskSummary: '分页后的风险摘要',
      watchConditions: '分页后的观察条件',
    });
    getLatestDecisionSignals.mockResolvedValueOnce({ items: [latestSignal], total: 1, page: 1, pageSize: 1 });

    render(<PortfolioPage />);

    expect(await screen.findByText('600519')).toBeInTheDocument();
    expect(await screen.findByText('分页后的风险摘要')).toBeInTheDocument();
    expect(decisionSignalsApi.getLatest).toHaveBeenCalledWith('600519', {
      market: 'cn',
      limit: 1,
    });
    expect(decisionSignalsApi.list).not.toHaveBeenCalled();
  });

  it('refreshes holding signals when manually refreshing unchanged portfolio data', async () => {
    const position = { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true };
    getSnapshot.mockResolvedValue(makeSnapshot({ positions: [position] }));
    getLatestDecisionSignals
      .mockResolvedValueOnce({
        items: [makeDecisionSignal({ stockCode: '600519', riskSummary: '旧 AI 风险' })],
        total: 1,
        page: 1,
        pageSize: 1,
      })
      .mockResolvedValueOnce({
        items: [makeDecisionSignal({ stockCode: '600519', riskSummary: '新 AI 风险' })],
        total: 1,
        page: 1,
        pageSize: 1,
      });

    render(<PortfolioPage />);

    expect(await screen.findByText('旧 AI 风险')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '刷新数据' }));

    expect(await screen.findByText('新 AI 风险')).toBeInTheDocument();
    await waitFor(() => expect(getLatestDecisionSignals).toHaveBeenCalledTimes(2));
    expect(screen.queryByText('旧 AI 风险')).not.toBeInTheDocument();
  });

  it('waits for the selected-account snapshot before loading account-scoped holding signals', async () => {
    getAccounts.mockResolvedValueOnce(makeAccounts([
      { id: 1, name: 'Main' },
      { id: 2, name: 'Alt' },
    ]));
    const accountTwoSnapshot = deferredPromise<ReturnType<typeof makeSnapshot>>();
    getSnapshot
      .mockResolvedValueOnce(makeSnapshot({
        accountCount: 2,
        positions: [
          { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
        ],
      }))
      .mockReturnValueOnce(accountTwoSnapshot.promise);
    getLatestDecisionSignals.mockResolvedValue({
      items: [makeDecisionSignal({ stockCode: '600519', riskSummary: '账号信号' })],
      total: 1,
      page: 1,
      pageSize: 1,
    });

    render(<PortfolioPage />);

    expect(await screen.findByText('账号信号')).toBeInTheDocument();
    const signalCallsBeforeSwitch = getLatestDecisionSignals.mock.calls.length;

    const accountSelect = screen.getAllByRole('combobox')[0];
    fireEvent.change(accountSelect, { target: { value: '2' } });

    await waitFor(() => {
      expect(getSnapshot).toHaveBeenLastCalledWith({ accountId: 2, costMethod: 'fifo', includeRealtime: true });
    });
    expect(screen.queryByText('账号信号')).not.toBeInTheDocument();
    expect(getLatestDecisionSignals).toHaveBeenCalledTimes(signalCallsBeforeSwitch);

    await act(async () => {
      accountTwoSnapshot.resolve(makeSnapshot({
        accountId: 2,
        positions: [
          { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
        ],
      }));
      await accountTwoSnapshot.promise;
    });

    await waitFor(() => {
      expect(getLatestDecisionSignals).toHaveBeenLastCalledWith('600519', {
        market: 'cn',
        limit: 1,
      });
    });
  });

  it('drops late holding-signal responses after switching account scope', async () => {
    getAccounts.mockResolvedValueOnce(makeAccounts([
      { id: 1, name: 'Main' },
      { id: 2, name: 'Alt' },
    ]));
    getSnapshot
      .mockResolvedValueOnce(makeSnapshot({
        accountCount: 2,
        positions: [
          { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
        ],
      }))
      .mockResolvedValueOnce(makeSnapshot({
        accountId: 2,
        positions: [
          { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
        ],
      }));
    const oldSignals = deferredPromise<{
      items: DecisionSignalItem[];
      total: number;
      page: number;
      pageSize: number;
    }>();
    getLatestDecisionSignals
      .mockReturnValueOnce(oldSignals.promise)
      .mockResolvedValueOnce({
        items: [makeDecisionSignal({ stockCode: '600519', riskSummary: '新账号信号' })],
        total: 1,
        page: 1,
        pageSize: 1,
      });

    render(<PortfolioPage />);

    expect(await screen.findByText('600519')).toBeInTheDocument();

    const accountSelect = screen.getAllByRole('combobox')[0];
    fireEvent.change(accountSelect, { target: { value: '2' } });

    expect(await screen.findByText('新账号信号')).toBeInTheDocument();

    await act(async () => {
      oldSignals.resolve({
        items: [makeDecisionSignal({ stockCode: '600519', riskSummary: '旧账号晚返回信号' })],
        total: 1,
        page: 1,
        pageSize: 1,
      });
      await oldSignals.promise;
    });

    expect(screen.getByText('新账号信号')).toBeInTheDocument();
    expect(screen.queryByText('旧账号晚返回信号')).not.toBeInTheDocument();
  });

  it('matches holding signals by stock-code equivalence and leaves unmatched rows empty', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ positions: [
      { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
      { symbol: 'SH600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
      { symbol: '00700.HK', market: 'hk', currency: 'HKD', quantity: 10, avgCost: 400, totalCost: 4000, lastPrice: 420, marketValueBase: 4200, unrealizedPnlBase: 200, unrealizedPnlPct: 5, valuationCurrency: 'HKD', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
      { symbol: 'AAPL', market: 'us', currency: 'USD', quantity: 2, avgCost: 180, totalCost: 360, lastPrice: 190, marketValueBase: 380, unrealizedPnlBase: 20, unrealizedPnlPct: 5.56, valuationCurrency: 'USD', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
    ] }));
    getLatestDecisionSignals.mockImplementation(async (stockCode: string) => {
      if (stockCode.includes('600519')) {
        return {
          items: [makeDecisionSignal({ id: 1, stockCode: '600519', market: 'cn', riskSummary: 'A 股风险' })],
          total: 1,
          page: 1,
          pageSize: 1,
        };
      }
      if (stockCode.includes('00700')) {
        return {
          items: [makeDecisionSignal({ id: 2, stockCode: 'HK00700', market: 'hk', riskSummary: '港股风险', watchConditions: '观察回购' })],
          total: 1,
          page: 1,
          pageSize: 1,
        };
      }
      return { items: [], total: 0, page: 1, pageSize: 1 };
    });

    render(<PortfolioPage />);

    expect(await screen.findAllByText('A 股风险')).toHaveLength(2);
    expect(screen.getByText('港股风险')).toBeInTheDocument();
    const latestLookupSymbols = getLatestDecisionSignals.mock.calls.map(([stockCode]) => String(stockCode));
    expect(latestLookupSymbols.filter((stockCode) => stockCode.includes('600519'))).toEqual(['600519']);
    expect(getLatestDecisionSignals).toHaveBeenCalledTimes(3);
    expect(getLatestDecisionSignals).toHaveBeenCalledWith('00700.HK', {
      market: 'hk',
      limit: 1,
    });
    const aaplRow = screen.getByText('AAPL').closest('tr');
    expect(aaplRow).not.toBeNull();
    expect(within(aaplRow as HTMLTableRowElement).getByText('暂无有效信号')).toBeInTheDocument();
  });

  it('shows each scoped snapshot action, its original holding advice, and distinct history and empty states', async () => {
    const holdingAdvice = '已持仓可继续观察。若收盘跌破 250 美元，再考虑减仓。';
    const agentAdvice = '持仓维持原比例，等成交量恢复后再复核。';
    vi.mocked(historyApi.getMarkdown).mockResolvedValueOnce('# TSLA 来源报告');
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ positions: [
      makePosition({ symbol: 'AAPL', market: 'us', decisionSignalState: 'active', holdingAdvice,
        decisionSignal: makeDecisionSignal({ stockCode: 'AAPL', market: 'us', action: 'watch', decisionProfile: 'balanced' }) }),
      makePosition({ symbol: 'MSFT', market: 'us', decisionSignalState: 'active',
        decisionSignal: makeDecisionSignal({ stockCode: 'MSFT', market: 'us', action: 'buy', actionLabel: '观望', metadata: { raw_action: 'watch' } }) }),
      makePosition({ symbol: 'NVDA', market: 'us', decisionSignalState: 'historical',
        decisionSignal: makeDecisionSignal({ stockCode: 'NVDA', market: 'us', action: 'reduce', status: 'expired', createdAt: '2026-06-16T17:20:00Z' }) }),
      makePosition({ symbol: 'AMZN', market: 'us', decisionSignalState: 'none' }),
      makePosition({ symbol: 'GOOGL', market: 'us', decisionSignalState: 'unavailable' }),
      makePosition({ symbol: 'TSLA', market: 'us', decisionSignalState: 'active', holdingAdvice: agentAdvice,
        decisionSignal: makeDecisionSignal({ stockCode: 'TSLA', market: 'us', action: 'hold', sourceType: 'agent', sourceReportId: 23 }) }),
    ] }));

    render(<PortfolioPage />);

    await screen.findByRole('columnheader', { name: '持仓关联信号' });
    const row = (symbol: string) => within(screen.getByText(symbol).closest('tr') as HTMLTableRowElement);
    expect(row('AAPL').getByText('观望')).toBeInTheDocument();
    expect(row('AAPL').queryByText('减仓', { exact: true })).not.toBeInTheDocument();
    expect(row('AAPL').getByText('报告信号')).toBeInTheDocument();
    expect(row('AAPL').getByText(/风格 均衡/)).toBeInTheDocument();
    fireEvent.click(row('AAPL').getByText('已持仓建议（报告原文）'));
    expect(row('AAPL').getByText(holdingAdvice)).toBeVisible();
    expect(row('MSFT').getByText('买入')).toBeInTheDocument();
    expect(row('MSFT').queryByText('观望')).not.toBeInTheDocument();
    expect(row('NVDA').getByText('历史信号')).toBeInTheDocument();
    expect(row('NVDA').getByText('减仓')).toBeInTheDocument();
    expect(screen.getByText('NVDA').closest('tr')?.querySelector('time')).toHaveAttribute('datetime', '2026-06-16T17:20:00Z');
    expect(row('AMZN').getByText('暂无有效信号')).toBeInTheDocument();
    expect(row('GOOGL').getByText('信号暂不可读')).toBeInTheDocument();
    expect(row('TSLA').getByText('持有')).toBeInTheDocument();
    expect(row('TSLA').getByText('Agent')).toBeInTheDocument();
    fireEvent.click(row('TSLA').getByText('已持仓建议（报告原文）'));
    expect(row('TSLA').getByText(agentAdvice)).toBeVisible();
    fireEvent.click(row('TSLA').getByRole('button', { name: '查看报告' }));
    expect(await screen.findByRole('heading', { name: 'TSLA 来源报告' }, { timeout: 8000 })).toBeInTheDocument();
    expect(historyApi.getMarkdown).toHaveBeenCalledWith(23);
    expect(getLatestDecisionSignals).not.toHaveBeenCalled();
  });

  it('shows a visible partial warning when one latest holding signal lookup fails', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ positions: [
      { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
      { symbol: 'AAPL', market: 'us', currency: 'USD', quantity: 2, avgCost: 180, totalCost: 360, lastPrice: 190, marketValueBase: 380, unrealizedPnlBase: 20, unrealizedPnlPct: 5.56, valuationCurrency: 'USD', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
    ] }));
    getLatestDecisionSignals
      .mockResolvedValueOnce({
        items: [makeDecisionSignal({ stockCode: '600519', riskSummary: '已加载风险' })],
        total: 1,
        page: 1,
        pageSize: 1,
      })
      .mockRejectedValueOnce(new Error('latest AAPL failed'));

    render(<PortfolioPage />);

    expect(await screen.findByText('已加载风险')).toBeInTheDocument();
    expect(await screen.findByText('AI 建议降级')).toBeInTheDocument();
    expect(screen.getByText(/latest AAPL failed/)).toBeInTheDocument();
    const row = within(screen.getByText('AAPL').closest('tr') as HTMLTableRowElement);
    expect(row.getByText('信号暂不可读')).toBeInTheDocument();
    expect(row.queryByText('暂无有效信号')).not.toBeInTheDocument();
  });

  it('loads each unique holding through the latest endpoint once', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ positions: [
      { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 1, avgCost: 1500, totalCost: 1500, lastPrice: 1600, marketValueBase: 1600, unrealizedPnlBase: 100, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
      { symbol: '600519', market: 'cn', currency: 'CNY', quantity: 2, avgCost: 1500, totalCost: 3000, lastPrice: 1600, marketValueBase: 3200, unrealizedPnlBase: 200, unrealizedPnlPct: 6.67, valuationCurrency: 'CNY', priceSource: 'history_close', priceDate: '2026-06-17', priceStale: false, priceAvailable: true },
    ] }));
    getLatestDecisionSignals.mockResolvedValueOnce({
      items: [makeDecisionSignal({ stockCode: '600519', riskSummary: '唯一 latest 风险' })],
      total: 1,
      page: 1,
      pageSize: 1,
    });

    render(<PortfolioPage />);

    expect(await screen.findAllByText('唯一 latest 风险')).toHaveLength(2);
    expect(getLatestDecisionSignals).toHaveBeenCalledTimes(1);
    expect(decisionSignalsApi.list).not.toHaveBeenCalled();
  });

  it('limits concurrent latest lookups for large portfolios', async () => {
    const positions = Array.from({ length: 10 }, (_, index) => makePosition({
      symbol: `AAPL${index}`,
      market: 'us',
      currency: 'USD',
      totalCost: 100 + index,
      marketValueBase: 120 + index,
    }));
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ positions }));
    let inFlight = 0;
    let maxInFlight = 0;
    getLatestDecisionSignals.mockImplementation(async () => {
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      await new Promise((resolve) => setTimeout(resolve, 5));
      inFlight -= 1;
      return { items: [], total: 0, page: 1, pageSize: 1 };
    });

    render(<PortfolioPage />);

    expect(await screen.findByText('AAPL0')).toBeInTheDocument();
    await waitFor(() => expect(getLatestDecisionSignals).toHaveBeenCalledTimes(10));
    await waitFor(() => expect(inFlight).toBe(0));
    expect(maxInFlight).toBeLessThanOrEqual(6);
  });

  it('submits manual analysis for a held position without exposing portfolio details in the UI call', async () => {
    getSnapshot.mockResolvedValueOnce(makeSnapshot({ fxStale: true, positions: [
      { symbol: 'HK00700', market: 'hk', currency: 'HKD', quantity: 10, avgCost: 400, totalCost: 4000, lastPrice: 420, marketValueBase: 4200, unrealizedPnlBase: 200, unrealizedPnlPct: 5, valuationCurrency: 'HKD', priceSource: 'history_close', priceDate: '2026-03-18', priceStale: true, priceAvailable: true },
    ] }));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const row = screen.getByText('HK00700').closest('tr');
    expect(row).not.toBeNull();
    fireEvent.click(within(row as HTMLTableRowElement).getByRole('button', { name: '分析' }));

    await waitFor(() => {
      expect(analyzePosition).toHaveBeenCalledWith('HK00700', {
        accountId: 1,
        analysisPhase: 'auto',
        force: false,
      });
    });
    expect(await screen.findByText('已提交 HK00700 分析任务：task-portfolio-1')).toBeInTheDocument();
  });

  it('prefers disabled feedback over empty-pair feedback when refresh is disabled', async () => {
    refreshFx.mockResolvedValueOnce({
      asOf: '2026-03-19',
      accountCount: 1,
      refreshEnabled: false,
      disabledReason: 'portfolio_fx_update_disabled',
      pairCount: 0,
      updatedCount: 0,
      staleCount: 0,
      errorCount: 0,
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));

    expect(await screen.findByText('汇率在线刷新已被禁用。')).toBeInTheDocument();
    expect(screen.queryByText('当前范围无可刷新的汇率对。')).not.toBeInTheDocument();
  });

  it('shows warning feedback when FX refresh still falls back to stale rates', async () => {
    refreshFx.mockResolvedValueOnce({
      asOf: '2026-03-19',
      accountCount: 1,
      pairCount: 2,
      updatedCount: 1,
      staleCount: 1,
      errorCount: 0,
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));

    expect(await screen.findByText(/stale\/fallback 汇率/)).toBeInTheDocument();
  });

  it('shows warning feedback when FX refresh returns online errors without stale pairs', async () => {
    refreshFx.mockResolvedValueOnce({
      asOf: '2026-03-19',
      accountCount: 1,
      pairCount: 1,
      updatedCount: 0,
      staleCount: 0,
      errorCount: 1,
    });

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const snapshotCallsBeforeRefresh = getSnapshot.mock.calls.length;
    const riskCallsBeforeRefresh = getRisk.mock.calls.length;
    const tradeCallsBeforeRefresh = listTrades.mock.calls.length;

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));

    expect(await screen.findByText(/在线刷新未完全成功/)).toBeInTheDocument();
    await waitFor(() => expect(getSnapshot).toHaveBeenCalledTimes(snapshotCallsBeforeRefresh + 1));
    await waitFor(() => expect(getRisk).toHaveBeenCalledTimes(riskCallsBeforeRefresh + 1));
    expect(listTrades).toHaveBeenCalledTimes(tradeCallsBeforeRefresh);
    expect(listCashLedger).not.toHaveBeenCalled();
    expect(listCorporateActions).not.toHaveBeenCalled();
  });

  it('restores the button state and shows the existing error alert when FX refresh fails', async () => {
    refreshFx.mockRejectedValueOnce(
      createApiError(
        createParsedApiError({
          title: '刷新失败',
          message: '汇率服务暂时不可用',
        }),
      ),
    );

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const refreshButton = screen.getByRole('button', { name: '刷新汇率' });
    fireEvent.click(refreshButton);

    const fxAlertTitle = await screen.findByText('刷新失败');
    expect(fxAlertTitle.closest('[role="alert"]')).toHaveTextContent('汇率服务暂时不可用');
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新汇率' })).not.toBeDisabled());
  });

  it('does not keep success feedback when snapshot reload fails after FX refresh succeeds', async () => {
    getSnapshot
      .mockResolvedValueOnce(makeSnapshot({ fxStale: true }))
      .mockRejectedValueOnce(
        createApiError(
          createParsedApiError({
            title: '快照刷新失败',
            message: '无法加载最新持仓快照',
          }),
        ),
      );

    render(<PortfolioPage />);

    await waitForInitialLoad();

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));

    const fxAlertTitle = await screen.findByText('快照刷新失败');
    expect(fxAlertTitle.closest('[role="alert"]')).toHaveTextContent('无法加载最新持仓快照');
    await waitFor(() => expect(screen.queryByText('汇率已刷新，共更新 1 对。')).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新汇率' })).not.toBeDisabled());
  });

  it('drops late FX refresh results after switching to another account scope', async () => {
    getAccounts.mockResolvedValueOnce(makeAccounts([{ id: 1, name: 'Main' }, { id: 2, name: 'Alt' }]));
    getSnapshot.mockImplementation(async ({ accountId }: { accountId?: number } = {}) => {
      if (accountId === 2) {
        return makeSnapshot({ accountId: 2, fxStale: false });
      }
      return makeSnapshot({ accountId: accountId ?? 1, fxStale: true, accountCount: accountId ? 1 : 2 });
    });

    const pendingRefresh = deferredPromise<{
      asOf: string;
      accountCount: number;
      pairCount: number;
      updatedCount: number;
      staleCount: number;
      errorCount: number;
    }>();
    refreshFx.mockImplementationOnce(() => pendingRefresh.promise);

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const accountSelect = screen.getAllByRole('combobox')[0];
    fireEvent.change(accountSelect, { target: { value: '1' } });
    await waitFor(() => expect(getSnapshot).toHaveBeenLastCalledWith({ accountId: 1, costMethod: 'fifo', includeRealtime: true }));

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));
    expect(await screen.findByRole('button', { name: '刷新中...' })).toBeDisabled();

    fireEvent.change(accountSelect, { target: { value: '2' } });
    await waitFor(() => expect(getSnapshot).toHaveBeenLastCalledWith({ accountId: 2, costMethod: 'fifo', includeRealtime: true }));
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新汇率' })).not.toBeDisabled());

    const snapshotCallsAfterSwitch = getSnapshot.mock.calls.length;
    const riskCallsAfterSwitch = getRisk.mock.calls.length;

    await act(async () => {
      pendingRefresh.resolve({
        asOf: '2026-03-19',
        accountCount: 1,
        pairCount: 1,
        updatedCount: 1,
        staleCount: 0,
        errorCount: 0,
      });
      await pendingRefresh.promise;
    });

    expect(getSnapshot).toHaveBeenCalledTimes(snapshotCallsAfterSwitch);
    expect(getRisk).toHaveBeenCalledTimes(riskCallsAfterSwitch);
    expect(screen.queryByText('汇率已刷新，共更新 1 对。')).not.toBeInTheDocument();
  });

  it('drops late FX refresh results after switching cost method', async () => {
    const pendingRefresh = deferredPromise<{
      asOf: string;
      accountCount: number;
      pairCount: number;
      updatedCount: number;
      staleCount: number;
      errorCount: number;
    }>();
    refreshFx.mockImplementationOnce(() => pendingRefresh.promise);

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const costMethodSelect = screen.getAllByRole('combobox')[1];

    fireEvent.click(screen.getByRole('button', { name: '刷新汇率' }));
    expect(await screen.findByRole('button', { name: '刷新中...' })).toBeDisabled();

    fireEvent.change(costMethodSelect, { target: { value: 'avg' } });
    await waitFor(() => expect(getSnapshot).toHaveBeenLastCalledWith({ accountId: undefined, costMethod: 'avg', includeRealtime: true }));
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新汇率' })).not.toBeDisabled());

    const snapshotCallsAfterSwitch = getSnapshot.mock.calls.length;
    const riskCallsAfterSwitch = getRisk.mock.calls.length;

    await act(async () => {
      pendingRefresh.resolve({
        asOf: '2026-03-19',
        accountCount: 1,
        pairCount: 1,
        updatedCount: 1,
        staleCount: 0,
        errorCount: 0,
      });
      await pendingRefresh.promise;
    });

    expect(getSnapshot).toHaveBeenCalledTimes(snapshotCallsAfterSwitch);
    expect(getRisk).toHaveBeenCalledTimes(riskCallsAfterSwitch);
    expect(screen.queryByText('汇率已刷新，共更新 1 对。')).not.toBeInTheDocument();
  });

  it('deactivates the selected account from the account toolbar and reloads accounts', async () => {
    getAccounts
      .mockResolvedValueOnce(makeAccounts([{ id: 1, name: 'Main' }, { id: 2, name: 'Alt' }]))
      .mockResolvedValueOnce(makeAccounts([{ id: 2, name: 'Alt' }]));

    render(<PortfolioPage />);

    await waitForInitialLoad();

    const accountSelect = screen.getAllByRole('combobox')[0];
    fireEvent.change(accountSelect, { target: { value: '1' } });

    await waitFor(() => expect(getSnapshot).toHaveBeenLastCalledWith({ accountId: 1, costMethod: 'fifo', includeRealtime: true }));
    fireEvent.click(screen.getByRole('button', { name: '删除账户' }));

    const dialog = await screen.findByText('删除持仓账户');
    expect(dialog.closest('[role="dialog"]') ?? document.body).toHaveTextContent(
      '删除后该账户会从默认列表、快照、风险和录入入口隐藏',
    );
    fireEvent.click(screen.getByRole('button', { name: '确认删除' }));

    await waitFor(() => expect(deleteAccount).toHaveBeenCalledWith(1));
    await waitFor(() => expect(getAccounts).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByText('Main (#1)')).not.toBeInTheDocument());
    expect(screen.getByRole('option', { name: 'Alt (#2)' })).toBeInTheDocument();
  });
});
