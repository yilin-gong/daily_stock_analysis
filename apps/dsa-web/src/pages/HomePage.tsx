import type React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, BarChart3, Check, ChevronDown, Search, SlidersHorizontal, X } from 'lucide-react';
import { useLocation, useNavigate } from 'react-router-dom';
import { getParsedApiError, type ParsedApiError } from '../api/error';
import { analysisApi, DuplicateTaskError } from '../api/analysis';
import { historyApi } from '../api/history';
import { agentApi, type SkillInfo } from '../api/agent';
import { systemConfigApi } from '../api/systemConfig';
import { ApiErrorAlert, Button, Drawer, InlineAlert, Tooltip } from '../components/common';
import { DashboardStateBlock } from '../components/dashboard';
import { HomeMarketClock } from '../components/dashboard/HomeMarketClock';
import { StockAutocomplete } from '../components/StockAutocomplete';
import { StockHistoryTrendDrawer } from '../components/history';
import './HomePage.css';
import { ReportMarkdownDrawer } from '../components/report/ReportMarkdownDrawer';
import { MarketReviewReportView } from '../components/report/MarketReviewReportView';
import { MarketReviewRegionSelector } from '../components/market-review/MarketReviewRegionSelector';
import { HomeUsSectors } from '../components/market-review/HomeUsSectors';
import { HomeMarketNews } from '../components/intelligence/MarketNews';
import { ReportSummary } from '../components/report/ReportSummary';
import { RunFlowPanel } from '../components/run-flow';
import { TaskPanel } from '../components/tasks';
import { HomeAttention } from '../components/watchlist/HomeAttention';
import { HomeKeyDates } from '../components/watchlist/HomeKeyDates';
import {
  HomeStockWorkspace,
  type HomeWatchlistRow,
  type HomeWorkspaceTab,
  type WatchlistAnalyzeMode,
} from '../components/watchlist/HomeStockWorkspace';
import { getUsWatchlistQuoteKeys, isWatchlistRowPendingAnalysis } from '../components/watchlist/watchlistRowState';
import { useDashboardLifecycle, useHomeDashboardState } from '../hooks';
import { useHomeAttention } from '../hooks/useHomeAttention';
import { useWatchlist } from '../hooks/useWatchlist';
import { useWatchlistQuotes } from '../hooks/useWatchlistQuotes';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { SetupStatusResponse } from '../types/systemConfig';
import { normalizeReportLanguage } from '../utils/reportLanguage';
import type {
  AnalyzeAsyncResponse,
  HistoryItem,
  MarketReviewPayload,
  MarketReviewRegion,
  MarketReviewStage,
  StockBarItem,
  TaskInfo,
} from '../types/analysis';
import type { RunFlowSnapshotSource } from '../types/runFlow';
import { getTodayInShanghai } from '../utils/format';
import { useStockIndex } from '../hooks/useStockIndex';
import { resolveRegisteredIndexCanonical, toAssetAwareCodeKey, type AssetAwareAssetType } from '../utils/stockCode';
import { stockReportLookupCode } from '../utils/stockReportLookup';

type MarketReviewNotice = {
  variant: 'success' | 'warning' | 'danger';
  title: string;
  message: string;
  stage?: MarketReviewStage | null;
} | null;

type RunFlowDrawerState =
  | { open: false }
  | { open: true; source: RunFlowSnapshotSource; title: string };

type StockAnalysisNavigationState = {
  stockCode?: string;
  stockName?: string;
  autoAnalyze?: boolean;
  selectionSource?: string;
  skills?: string[];
};

const DUPLICATE_BANNER_AUTO_DISMISS_MS = 5000;
const BATCH_ANALYSIS_CHUNK_SIZE = 50;
const TODAY_ANALYSIS_PAGE_SIZE = 100;
const WATCHLIST_HISTORY_LOOKUP_CONCURRENCY = 4;
const TASK_PANEL_COLLAPSED_STORAGE_KEY = 'dsa.home.taskPanelCollapsed';
const SERVER_LOCAL_DATE_TIME_PATTERN = /^\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;
const SHANGHAI_DAY = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' });
const NEW_YORK_DAY = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' });

type BatchAnalyzeStatus = {
  variant: 'success' | 'warning' | 'danger';
  message: string;
} | null;

type WatchlistHistoryLookupState = {
  signature: string;
  settledKeys: Set<string>;
  failedKeys: Set<string>;
};

type WatchlistHistoryLookupResult = {
  code: string;
  item: HistoryItem | null;
  failed: boolean;
};

async function lookupWatchlistHistory(
  codes: string[],
  isCanceled: () => boolean,
  signal: AbortSignal,
): Promise<WatchlistHistoryLookupResult[]> {
  const results: Array<WatchlistHistoryLookupResult | undefined> = new Array(codes.length);
  let nextIndex = 0;

  const runWorker = async () => {
    while (!isCanceled()) {
      const index = nextIndex;
      if (index >= codes.length) {
        return;
      }
      nextIndex += 1;
      const code = codes[index];
      try {
        const response = await historyApi.getList(
          { stockCode: code, limit: 1 },
          { signal },
        );
        results[index] = { code, item: response.items[0] ?? null, failed: false };
      } catch {
        results[index] = { code, item: null, failed: true };
      }
    }
  };

  const workerCount = Math.min(WATCHLIST_HISTORY_LOOKUP_CONCURRENCY, codes.length);
  await Promise.all(Array.from({ length: workerCount }, () => runWorker()));
  return results.filter((entry): entry is WatchlistHistoryLookupResult => entry !== undefined);
}

function parseAnalysisTime(value: string): number {
  const trimmed = value.trim();
  const normalized = SERVER_LOCAL_DATE_TIME_PATTERN.test(trimmed)
    ? `${trimmed.replace(' ', 'T')}+08:00`
    : trimmed;
  return Date.parse(normalized);
}

function isUsInstrument(market?: string | null, code?: string | null) {
  if (market && market !== 'unknown') return market === 'us';
  return !!code && /^(?:\^[A-Z0-9]+|[A-Z]{1,5}(?:[.-][A-Z])?(?:\.US)?)$/.test(code.toUpperCase());
}

function isAnalysisToday(item: StockBarItem | undefined, shanghaiDay: string, newYorkDay: string): boolean {
  const value = item?.lastAnalysisTime?.trim();
  if (!value) return false;
  const time = parseAnalysisTime(value);
  if (!Number.isFinite(time)) return false;

  const market = item?.marketPhaseSummary?.market?.trim().toLowerCase();
  const code = item?.stockCode.trim().toUpperCase();
  const isUs = isUsInstrument(market, code);
  // Legacy timestamps did not identify the server offset and used Shanghai dates.
  const useNewYork = isUs && (!SERVER_LOCAL_DATE_TIME_PATTERN.test(value) || market === 'us');
  const formatter = useNewYork ? NEW_YORK_DAY : SHANGHAI_DAY;
  return formatter.format(time) === (useNewYork ? newYorkDay : shanghaiDay);
}

function getMarketDays() {
  return { shanghai: getTodayInShanghai(), newYork: NEW_YORK_DAY.format(new Date()) };
}

function shiftDateKey(dateKey: string, days: number): string {
  const date = new Date(`${dateKey}T12:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function getStockCodeKey(code?: string | null, assetType?: AssetAwareAssetType | null): string {
  // Direct delegation: `toAssetAwareCodeKey` already treats unknown/stock codes
  // with the existing stock normalization, so no extra branching is needed.
  return toAssetAwareCodeKey(code, assetType);
}

function chunkStockCodes(codes: string[]): string[][] {
  const chunks: string[][] = [];
  for (let index = 0; index < codes.length; index += BATCH_ANALYSIS_CHUNK_SIZE) {
    chunks.push(codes.slice(index, index + BATCH_ANALYSIS_CHUNK_SIZE));
  }
  return chunks;
}

function readTaskPanelCollapsedPreference(): boolean | null {
  if (typeof window === 'undefined') {
    return null;
  }
  try {
    const rawValue = window.sessionStorage.getItem(TASK_PANEL_COLLAPSED_STORAGE_KEY);
    if (rawValue === 'true') return true;
    if (rawValue === 'false') return false;
    return null;
  } catch {
    return null;
  }
}

function writeTaskPanelCollapsedPreference(collapsed: boolean): void {
  if (typeof window === 'undefined') {
    return;
  }
  try {
    window.sessionStorage.setItem(TASK_PANEL_COLLAPSED_STORAGE_KEY, String(collapsed));
  } catch {
    // Session storage is best-effort; keep the in-memory toggle state working.
  }
}

function countBatchAccepted(result: AnalyzeAsyncResponse): { accepted: number; duplicates: number; rejected: number } {
  if ('accepted' in result) {
    return {
      accepted: result.accepted.length,
      duplicates: result.duplicates.length,
      rejected: result.rejected?.length ?? 0,
    };
  }
  return { accepted: 1, duplicates: 0, rejected: 0 };
}

function toStockBarItemFromHistoryItem(item: HistoryItem): StockBarItem {
  return {
    id: item.id,
    stockCode: item.stockCode,
    stockName: item.stockName,
    reportType: item.reportType,
    sentimentScore: item.sentimentScore,
    operationAdvice: item.operationAdvice,
    action: item.action ?? null,
    actionLabel: item.actionLabel ?? null,
    analysisCount: 0,
    lastAnalysisTime: item.createdAt,
    modelUsed: item.modelUsed,
    marketPhaseSummary: item.marketPhaseSummary ?? null,
    assetType: item.assetType,
  };
}

async function getTodayAnalysisItems(dateKey: string): Promise<StockBarItem[]> {
  const items: StockBarItem[] = [];
  let loadedRecordCount = 0;
  let page = 1;

  while (true) {
    const response = await historyApi.getList({
      // History dates are filtered in the server's local timezone. Query the
      // adjacent dates too, then apply each report's market-day filter below.
      startDate: shiftDateKey(dateKey, -1),
      endDate: shiftDateKey(dateKey, 1),
      page,
      limit: TODAY_ANALYSIS_PAGE_SIZE,
    });

    loadedRecordCount += response.items.length;
    for (const item of response.items) {
      if (item.stockCode === 'MARKET' || item.reportType === 'market_review') {
        continue;
      }
      items.push(toStockBarItemFromHistoryItem(item));
    }

    if (
      response.items.length === 0
      || response.items.length < TODAY_ANALYSIS_PAGE_SIZE
      || loadedRecordCount >= response.total
    ) {
      break;
    }

    page += 1;
  }

  return items;
}

const HomePage: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { language: uiLanguage, t } = useUiLanguage();
  const {
    index: stockIndexItems,
    fallback: isStockIndexFallback,
    loaded: isStockIndexLoaded,
  } = useStockIndex();
  // Registry is "ready" once loaded — or once an explicit fallback happened
  // (load failure), which keeps the existing fail-open stock semantics.
  const isStockIndexReady = isStockIndexLoaded || isStockIndexFallback;

  // PR #2312: raw watchlist strings carry no asset type — only an exact
  // canonical/display/alias hit on a loaded ``assetType=index`` registry row
  // buckets the code as an index; anything else keeps the legacy stock
  // normalization (fail-open). Backend-tagged items/tasks/reports never touch
  // the registry — they use their explicit asset type directly.
  const getWatchlistCodeIdentity = useCallback(
    (code: string | null | undefined): { key: string; assetType: AssetAwareAssetType } => {
      const trimmed = (code ?? '').trim();
      if (!trimmed) {
        return { key: '', assetType: 'stock' };
      }
      const indexCanonical = resolveRegisteredIndexCanonical(stockIndexItems, trimmed);
      if (indexCanonical) {
        return { key: indexCanonical, assetType: 'index' };
      }
      return { key: getStockCodeKey(trimmed, 'stock'), assetType: 'stock' };
    },
    [stockIndexItems],
  );

  const getWatchlistCodeKey = useCallback(
    (code: string | null | undefined): string => getWatchlistCodeIdentity(code).key,
    [getWatchlistCodeIdentity],
  );

  const [isSubmittingMarketReview, setIsSubmittingMarketReview] = useState(false);
  const [marketReviewNotice, setMarketReviewNotice] = useState<MarketReviewNotice>(null);
  const [marketReviewError, setMarketReviewError] = useState<ParsedApiError | null>(null);
  const [marketReviewReport, setMarketReviewReport] = useState<string | null>(null);
  const [marketReviewPayload, setMarketReviewPayload] = useState<MarketReviewPayload | null>(null);
  const [marketReviewRegionOverride, setMarketReviewRegionOverride] = useState<MarketReviewRegion[] | undefined>();
  const [analysisSkills, setAnalysisSkills] = useState<SkillInfo[]>([]);
  const [selectedStrategyId, setSelectedStrategyId] = useState('');
  const [strategyMenuOpen, setStrategyMenuOpen] = useState(false);
  const [runFlowDrawer, setRunFlowDrawer] = useState<RunFlowDrawerState>({ open: false });
  const [duplicateBannerVisible, setDuplicateBannerVisible] = useState(false);
  const workspaceRef = useRef<HTMLElement>(null);
  const [sidebarWorkspaceTab, setSidebarWorkspaceTab] = useState<HomeWorkspaceTab | null>(null);
  const [isTaskPanelCollapsed, setIsTaskPanelCollapsed] = useState<boolean>(() => (
    readTaskPanelCollapsedPreference() ?? false
  ));
  const [isBatchAnalyzingWatchlist, setIsBatchAnalyzingWatchlist] = useState(false);
  const [batchAnalyzeStatus, setBatchAnalyzeStatus] = useState<BatchAnalyzeStatus>(null);
  const [watchlistHistoryItemsByCode, setWatchlistHistoryItemsByCode] = useState<Map<string, StockBarItem>>(new Map());
  const [watchlistHistoryLookupState, setWatchlistHistoryLookupState] = useState<WatchlistHistoryLookupState>({
    signature: '',
    settledKeys: new Set(),
    failedKeys: new Set(),
  });
  const [watchlistHistoryRetryVersion, setWatchlistHistoryRetryVersion] = useState(0);
  const [todayHistoryItems, setTodayHistoryItems] = useState<StockBarItem[]>([]);
  const [isLoadingTodayAnalysisItems, setIsLoadingTodayAnalysisItems] = useState(false);
  const [todayAnalysisLoadFailed, setTodayAnalysisLoadFailed] = useState(false);
  const [todayAnalysisRefreshVersion, setTodayAnalysisRefreshVersion] = useState(0);
  const [isStockBarInitialLoadSettled, setIsStockBarInitialLoadSettled] = useState(false);
  const [completedTaskRefreshPendingCounts, setCompletedTaskRefreshPendingCounts] = useState<Map<string, number>>(
    new Map(),
  );
  const duplicateBannerTimer = useRef<number | null>(null);
  const marketReviewPollTimer = useRef<number | null>(null);
  const marketReviewController = useRef<AbortController | null>(null);
  const marketReviewSubmission = useRef<AbortController | null>(null);
  const taskPanelPreferenceSettledRef = useRef(readTaskPanelCollapsedPreference() !== null);
  const dashboardScrollRef = useRef<HTMLElement | null>(null);
  const overviewHeading = useRef<HTMLHeadingElement>(null);
  const nowFocusRef = useRef<HTMLElement>(null);
  const originalTrigger = useRef<HTMLElement | null>(null);
  const previousDetail = useRef(false);
  const routeParams = useMemo(() => new URLSearchParams(location.search), [location.search]);
  const target = routeParams.get('report');
  const recordId = target && /^\d+$/.test(target) && Number.isSafeInteger(Number(target)) && Number(target) > 0
    ? Number(target) : null;
  const liveReviewOpen = location.state?.homeMarketReview === true;
  const readingReport = recordId !== null || liveReviewOpen;
  const stockLookupRequested = !routeParams.has('report') && !liveReviewOpen && routeParams.has('stock');
  const lookupCode = stockLookupRequested ? stockReportLookupCode(routeParams.get('stock')) : null;
  const [lookupResult, setLookupResult] = useState<{ locationKey: string; status: 'missing' | 'error' } | null>(null);
  const [lookupRetry, setLookupRetry] = useState(0);
  const lookupStatus = lookupResult?.locationKey === location.key ? lookupResult.status : 'loading';
  const usEdition = import.meta.env.VITE_DSA_DEFAULT_MARKET === 'us';
  const homeAttentionState = useHomeAttention(usEdition && !readingReport, todayAnalysisRefreshVersion);
  const strategyMenuRef = useRef<HTMLDivElement | null>(null);
  const strategyButtonRef = useRef<HTMLButtonElement | null>(null);
  const strategyItemRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const strategyInitialFocusIndexRef = useRef<number | null>(null);

  useEffect(() => {
    const destination = readingReport ? dashboardScrollRef.current
      : previousDetail.current ? originalTrigger.current : null;
    if (readingReport || previousDetail.current) {
      const element = destination?.isConnected ? destination : overviewHeading.current;
      element?.focus({ preventScroll: true });
      element?.scrollIntoView?.({ block: readingReport ? 'start' : 'nearest' });
    }
    previousDetail.current = readingReport;
  }, [readingReport, recordId]);

  const stopMarketReviewPolling = useCallback(() => {
    marketReviewController.current?.abort();
    marketReviewController.current = null;
    if (marketReviewPollTimer.current !== null) {
      window.clearTimeout(marketReviewPollTimer.current);
      marketReviewPollTimer.current = null;
    }
  }, []);

  const scrollMarketReviewFeedbackIntoView = useCallback(() => {
    if (liveReviewOpen) return;
    if (!readingReport) originalTrigger.current = document.activeElement as HTMLElement | null;
    const search = new URLSearchParams(location.search);
    search.delete('report');
    search.delete('stock');
    navigate({ pathname: location.pathname, search: search.toString(), hash: location.hash }, {
      replace: readingReport,
      state: { ...location.state, homeMarketReview: true, homeFromOverview: !readingReport || location.state?.homeFromOverview === true },
    });
  }, [liveReviewOpen, readingReport, location, navigate]);

  useEffect(() => () => {
    marketReviewSubmission.current = null;
    stopMarketReviewPolling();
  }, [stopMarketReviewPolling]);
  const [setupStatus, setSetupStatus] = useState<SetupStatusResponse | null>(null);

  const {
    query,
    inputError,
    duplicateError,
    error,
    isAnalyzing,
    selectedReport,
    isLoadingReport,
    isHistoryTrendOpen,
    marketReviewHistoryItems,
    isLoadingMarketReviewHistory,
    marketReviewHistoryLoadError,
    stockHistoryItems,
    stockHistoryTotal,
    stockHistoryHasMore,
    isLoadingStockHistory,
    isLoadingMoreStockHistory,
    stockHistoryError,
    stockHistoryFilters,
    activeTasks,
    markdownDrawerOpen,
    setQuery,
    clearError,
    refreshHistory,
    loadMarketReviewHistory,
    refreshMarketReviewHistory,
    selectHistoryItem,
    submitAnalysis,
    notify,
    setNotify,
    syncTaskCreated,
    syncTaskUpdated,
    syncTaskFailed,
    refreshActiveTasks,
    removeTask,
    openMarkdownDrawer,
    closeMarkdownDrawer,
    openHistoryTrend,
    closeHistoryTrend,
    setStockHistoryRange,
    loadMoreStockHistory,
    stockBarItems,
    isLoadingStockBar,
    stockBarRefreshFailed,
    loadStockBar,
    refreshStockBar,
  } = useHomeDashboardState();

  useEffect(() => {
    if (!lookupCode) return;
    const controller = new AbortController();
    setLookupResult(null);
    setQuery(lookupCode);
    void historyApi.getList({ stockCode: lookupCode, limit: 1 }, { signal: controller.signal }).then(({ items }) => {
      if (controller.signal.aborted) return;
      const id = items[0]?.id;
      if (id === undefined) {
        setLookupResult({ locationKey: location.key, status: 'missing' });
        return;
      }
      if (!Number.isSafeInteger(id) || id <= 0) {
        setLookupResult({ locationKey: location.key, status: 'error' });
        return;
      }
      const search = new URLSearchParams(location.search);
      search.delete('stock');
      search.set('report', String(id));
      navigate({ pathname: '/', search: search.toString(), hash: location.hash }, {
        replace: true, state: { homeFromOverview: location.state?.homeFromOverview === true },
      });
    }).catch(() => {
      if (!controller.signal.aborted) setLookupResult({ locationKey: location.key, status: 'error' });
    });
    return () => controller.abort();
  }, [location.hash, location.key, location.search, location.state, lookupCode, lookupRetry, navigate, setQuery]);

  const clearDuplicateBannerTimer = useCallback(() => {
    if (duplicateBannerTimer.current !== null) {
      window.clearTimeout(duplicateBannerTimer.current);
      duplicateBannerTimer.current = null;
    }
  }, []);

  const dismissDuplicateBanner = useCallback(() => {
    clearDuplicateBannerTimer();
    setDuplicateBannerVisible(false);
  }, [clearDuplicateBannerTimer]);

  useEffect(() => {
    if (!duplicateError) {
      clearDuplicateBannerTimer();
      setDuplicateBannerVisible(false);
      return undefined;
    }

    setDuplicateBannerVisible(true);
    clearDuplicateBannerTimer();
    duplicateBannerTimer.current = window.setTimeout(() => {
      duplicateBannerTimer.current = null;
      setDuplicateBannerVisible(false);
    }, DUPLICATE_BANNER_AUTO_DISMISS_MS);

    return clearDuplicateBannerTimer;
  }, [clearDuplicateBannerTimer, duplicateError]);

  useEffect(() => {
    if (taskPanelPreferenceSettledRef.current || activeTasks.length === 0) {
      return;
    }
    const nextCollapsed = activeTasks.length > 1;
    setIsTaskPanelCollapsed(nextCollapsed);
    writeTaskPanelCollapsedPreference(nextCollapsed);
    taskPanelPreferenceSettledRef.current = true;
  }, [activeTasks.length]);

  const handleTaskPanelCollapsedChange = useCallback((collapsed: boolean) => {
    setIsTaskPanelCollapsed(collapsed);
    taskPanelPreferenceSettledRef.current = true;
    writeTaskPanelCollapsedPreference(collapsed);
  }, []);

  useEffect(() => {
    document.title = t('home.pageTitle');
  }, [t]);

  useEffect(() => {
    let active = true;
    systemConfigApi.getSetupStatus()
      .then((status) => {
        if (active) {
          setSetupStatus(status);
        }
      })
      .catch(() => {
        if (active) {
          setSetupStatus(null);
        }
      });

    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    agentApi.getSkills()
      .then((response) => {
        if (active) {
          setAnalysisSkills(response.skills);
        }
      })
      .catch(() => {
        if (active) {
          setAnalysisSkills([]);
        }
      });

    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!strategyMenuOpen) {
      return;
    }

    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target;
      if (target instanceof Node && strategyMenuRef.current?.contains(target)) {
        return;
      }
      setStrategyMenuOpen(false);
    };

    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [strategyMenuOpen]);

  useEffect(() => {
    if (selectedStrategyId && !analysisSkills.some((skill) => skill.id === selectedStrategyId)) {
      setSelectedStrategyId('');
    }
  }, [analysisSkills, selectedStrategyId]);

  const reportLanguage = normalizeReportLanguage(selectedReport?.meta.reportLanguage);
  const liveMarketReviewLanguage = normalizeReportLanguage(marketReviewPayload?.language);
  const isMarketReviewHistoryReport = selectedReport?.meta.reportType === 'market_review';
  const isHistoryTrendUnavailable = !selectedReport || !selectedReport.meta.stockCode;

  useEffect(() => {
    if (!isHistoryTrendUnavailable || !isHistoryTrendOpen) {
      return;
    }
    closeHistoryTrend();
  }, [closeHistoryTrend, isHistoryTrendOpen, isHistoryTrendUnavailable]);

  const selectedStrategy = useMemo(
    () => analysisSkills.find((skill) => skill.id === selectedStrategyId),
    [analysisSkills, selectedStrategyId],
  );
  const selectedAnalysisSkills = useMemo(
    () => (selectedStrategyId ? [selectedStrategyId] : undefined),
    [selectedStrategyId],
  );
  const strategyOptions = useMemo(
    () => [
      { id: '', name: t('home.defaultStrategyName'), description: t('home.defaultStrategyDescription') },
      ...analysisSkills.map((skill) => ({
        id: skill.id,
        name: skill.name,
        description: skill.description,
      })),
    ],
    [analysisSkills, t],
  );
  const closeStrategyMenu = useCallback((restoreFocus = false) => {
    setStrategyMenuOpen(false);
    if (restoreFocus) {
      strategyButtonRef.current?.focus();
    }
  }, []);
  const selectStrategy = useCallback((strategyId: string) => {
    setSelectedStrategyId(strategyId);
    setStrategyMenuOpen(false);
  }, []);
  const focusStrategyItem = useCallback((index: number) => {
    const itemCount = strategyOptions.length;
    if (itemCount === 0) {
      return;
    }
    const nextIndex = (index + itemCount) % itemCount;
    strategyItemRefs.current[nextIndex]?.focus();
  }, [strategyOptions.length]);
  const getSelectedStrategyIndex = useCallback(() => {
    const selectedIndex = strategyOptions.findIndex((option) => option.id === selectedStrategyId);
    return selectedIndex >= 0 ? selectedIndex : 0;
  }, [selectedStrategyId, strategyOptions]);
  useEffect(() => {
    strategyItemRefs.current = strategyItemRefs.current.slice(0, strategyOptions.length);
  }, [strategyOptions.length]);
  useEffect(() => {
    if (!strategyMenuOpen) {
      return undefined;
    }

    const targetIndex = strategyInitialFocusIndexRef.current ?? getSelectedStrategyIndex();
    strategyInitialFocusIndexRef.current = null;
    const timeout = window.setTimeout(() => focusStrategyItem(targetIndex), 0);
    return () => window.clearTimeout(timeout);
  }, [focusStrategyItem, getSelectedStrategyIndex, strategyMenuOpen]);
  const handleStrategyButtonKeyDown = useCallback((event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') {
      return;
    }

    event.preventDefault();
    const targetIndex = event.key === 'ArrowUp' ? strategyOptions.length - 1 : 0;
    if (strategyMenuOpen) {
      focusStrategyItem(targetIndex);
      return;
    }
    strategyInitialFocusIndexRef.current = targetIndex;
    setStrategyMenuOpen(true);
  }, [focusStrategyItem, strategyMenuOpen, strategyOptions.length]);
  const handleStrategyMenuKeyDown = useCallback((event: React.KeyboardEvent<HTMLDivElement>) => {
    const itemCount = strategyOptions.length;
    if (itemCount === 0) {
      return;
    }

    const currentIndex = strategyItemRefs.current.findIndex((item) => item === document.activeElement);
    switch (event.key) {
      case 'Escape':
        event.preventDefault();
        closeStrategyMenu(true);
        break;
      case 'ArrowDown':
        event.preventDefault();
        focusStrategyItem(currentIndex >= 0 ? currentIndex + 1 : 0);
        break;
      case 'ArrowUp':
        event.preventDefault();
        focusStrategyItem(currentIndex >= 0 ? currentIndex - 1 : itemCount - 1);
        break;
      case 'Home':
        event.preventDefault();
        focusStrategyItem(0);
        break;
      case 'End':
        event.preventDefault();
        focusStrategyItem(itemCount - 1);
        break;
      case 'Tab':
        setStrategyMenuOpen(false);
        break;
      default:
        break;
    }
  }, [closeStrategyMenu, focusStrategyItem, strategyOptions.length]);
  const setupNeedsAction = setupStatus ? !setupStatus.isComplete : false;
  const setupMissingLabels = useMemo(() => {
    if (!setupStatus) {
      return '';
    }
    const requiredNeedsAction = setupStatus.checks
      .filter((check) => check.required && check.status === 'needs_action')
      .map((check) => check.title);
    return requiredNeedsAction.slice(0, 3).join(uiLanguage === 'en' ? ', ' : '、');
  }, [setupStatus, uiLanguage]);

  const handleCompletedTaskDataRefreshStarted = useCallback((task: TaskInfo) => {
    if (task.reportType === 'market_review') {
      return;
    }
    const key = getStockCodeKey(task.stockCode, task.assetType);
    if (!key) {
      return;
    }
    setCompletedTaskRefreshPendingCounts((current) => {
      const next = new Map(current);
      next.set(key, (next.get(key) ?? 0) + 1);
      return next;
    });
  }, []);

  const handleCompletedTaskDataRefreshed = useCallback((task: TaskInfo) => {
    if (task.reportType === 'market_review') {
      return;
    }
    const key = getStockCodeKey(task.stockCode, task.assetType);
    if (key) {
      setCompletedTaskRefreshPendingCounts((current) => {
        const pendingCount = current.get(key) ?? 0;
        if (pendingCount === 0) {
          return current;
        }
        const next = new Map(current);
        if (pendingCount === 1) {
          next.delete(key);
        } else {
          next.set(key, pendingCount - 1);
        }
        return next;
      });
    }
    setTodayAnalysisRefreshVersion((version) => version + 1);
  }, []);

  const handleDashboardDataRefresh = useCallback(() => {
    setTodayAnalysisRefreshVersion((version) => version + 1);
  }, []);

  const loadInitialStockBar = useCallback(async () => {
    try {
      await loadStockBar();
    } finally {
      setIsStockBarInitialLoadSettled(true);
    }
  }, [loadStockBar]);

  useDashboardLifecycle({
    loadInitialHistory: refreshHistory,
    refreshHistory,
    loadMarketReviewHistory,
    refreshMarketReviewHistory,
    loadStockBar: loadInitialStockBar,
    refreshStockBar,
    syncTaskCreated,
    syncTaskUpdated,
    syncTaskFailed,
    refreshActiveTasks,
    removeTask,
    onDashboardDataRefresh: handleDashboardDataRefresh,
    onCompletedTaskDataRefreshStarted: handleCompletedTaskDataRefreshStarted,
    onCompletedTaskDataRefreshed: handleCompletedTaskDataRefreshed,
  });

  const watchlistState = useWatchlist();
  const activeWorkspaceTab = sidebarWorkspaceTab ?? 'watchlist';
  const watchlistQuoteKey = useMemo(() => getUsWatchlistQuoteKeys(watchlistState.watchlistCodes).join(','), [watchlistState.watchlistCodes]);
  const watchlistQuotes = useWatchlistQuotes(
    !readingReport && !watchlistState.isLoading && (usEdition || (
      activeWorkspaceTab === 'watchlist' && Boolean(watchlistQuoteKey) && isStockIndexReady
    )),
    watchlistQuoteKey,
  );
  const refreshWatchlist = watchlistState.refresh;
  const watchlistCodesByNormalized = useMemo(() => {
    const codesByNormalized = new Map<string, string>();
    for (const code of watchlistState.watchlistCodes) {
      const key = getWatchlistCodeKey(code);
      if (!key || key === 'MARKET' || codesByNormalized.has(key)) {
        continue;
      }
      codesByNormalized.set(key, code);
    }
    return Array.from(codesByNormalized.entries());
  }, [getWatchlistCodeKey, watchlistState.watchlistCodes]);

  const stockBarItemByCode = useMemo(() => {
    const itemsByCode = new Map<string, StockBarItem>();
    for (const item of stockBarItems) {
      if (item.stockCode === 'MARKET') {
        continue;
      }
      const key = getStockCodeKey(item.stockCode, item.assetType);
      if (key) {
        itemsByCode.set(key, item);
      }
    }
    return itemsByCode;
  }, [stockBarItems]);

  // Watchlist identity resolution must never run while the stock index registry
  // is still loading: a raw index string (`sh000016`) would transiently fall
  // into the stock bucket and cross-link with the same-code stock. The lookup
  // stays off until the registry is loaded (or an explicit fallback happened),
  // at which point the existing fail-open semantics apply.
  const canLookupWatchlistHistory = isStockIndexReady && !isLoadingStockBar && isStockBarInitialLoadSettled;

  const watchlistMissingHistoryEntries = useMemo(
    () => (
      canLookupWatchlistHistory
        ? watchlistCodesByNormalized.filter(([key]) => !stockBarItemByCode.has(key))
        : []
    ),
    [canLookupWatchlistHistory, stockBarItemByCode, watchlistCodesByNormalized],
  );

  const watchlistMissingHistorySignature = useMemo(
    () => watchlistMissingHistoryEntries.map(([key]) => key).join('\n'),
    [watchlistMissingHistoryEntries],
  );

  useEffect(() => {
    if (!canLookupWatchlistHistory) {
      // Preserve the previous snapshot during a background refresh. Identity
      // resolution must still start fresh when the index registry is unavailable.
      if (!isStockIndexReady || !isStockBarInitialLoadSettled) {
        setWatchlistHistoryItemsByCode(new Map());
        setWatchlistHistoryLookupState({ signature: '', settledKeys: new Set(), failedKeys: new Set() });
      }
      return undefined;
    }

    const missingCodes = watchlistMissingHistoryEntries.map(([, code]) => code);
    const missingKeys = watchlistMissingHistoryEntries.map(([key]) => key);
    const currentSignature = watchlistMissingHistorySignature;

    if (missingCodes.length === 0) {
      setWatchlistHistoryItemsByCode(new Map());
      setWatchlistHistoryLookupState({ signature: '', settledKeys: new Set(), failedKeys: new Set() });
      return;
    }

    let isCanceled = false;
    const abortController = new AbortController();
    setWatchlistHistoryLookupState({ signature: currentSignature, settledKeys: new Set(), failedKeys: new Set() });
    void (async () => {
      try {
        const results = await lookupWatchlistHistory(
          missingCodes,
          () => isCanceled,
          abortController.signal,
        );

        if (isCanceled) {
          return;
        }

        const next = new Map<string, StockBarItem>();
        const failedKeys = new Set<string>();
        for (const entry of results) {
          const key = getWatchlistCodeKey(entry.code);
          if (!key) {
            continue;
          }
          if (entry.failed) {
            failedKeys.add(key);
            continue;
          }
          if (entry.item) {
            next.set(key, toStockBarItemFromHistoryItem(entry.item));
          }
        }
        setWatchlistHistoryItemsByCode((previous) => {
          const merged = new Map(next);
          for (const key of failedKeys) {
            const saved = previous.get(key);
            if (saved) merged.set(key, saved);
          }
          return merged;
        });
        setWatchlistHistoryLookupState({
          signature: currentSignature,
          settledKeys: new Set(missingKeys),
          failedKeys,
        });
      } catch {
        if (!isCanceled) {
          setWatchlistHistoryLookupState({
            signature: currentSignature,
            settledKeys: new Set(missingKeys),
            failedKeys: new Set(missingKeys),
          });
        }
      }
    })();

    return () => {
      isCanceled = true;
      abortController.abort();
    };
  }, [canLookupWatchlistHistory, isStockIndexReady, isStockBarInitialLoadSettled, getWatchlistCodeKey, watchlistHistoryRetryVersion, watchlistMissingHistoryEntries, watchlistMissingHistorySignature]);

  const clearMarketReviewState = useCallback(() => {
    stopMarketReviewPolling();
    setMarketReviewReport(null);
    setMarketReviewPayload(null);
    setMarketReviewNotice(null);
    setMarketReviewError(null);
  }, [stopMarketReviewPolling]);

  const handleHistoryItemClick = useCallback((id: number) => {
    if (!readingReport) originalTrigger.current = document.activeElement as HTMLElement | null;
    const search = new URLSearchParams(location.search);
    search.delete('stock');
    search.set('report', String(id));
    navigate({ pathname: location.pathname, search: search.toString(), hash: location.hash }, {
      replace: readingReport,
      state: { ...location.state, homeFromOverview: !readingReport || location.state?.homeFromOverview === true, homeMarketReview: false },
    });
  }, [location, navigate, readingReport]);

  useEffect(() => {
    if (liveReviewOpen) return clearMarketReviewState;
  }, [liveReviewOpen, clearMarketReviewState]);

  useEffect(() => {
    if (recordId !== null) {
      clearMarketReviewState();
      void selectHistoryItem(recordId);
    }
  }, [recordId, clearMarketReviewState, selectHistoryItem]);

  const returnToOverview = () => {
    clearMarketReviewState();
    closeHistoryTrend();
    closeMarkdownDrawer();
    if (location.state?.homeFromOverview) {
      navigate(-1);
    } else {
      const search = new URLSearchParams(location.search);
      search.delete('report');
      search.delete('stock');
      navigate({ pathname: location.pathname, search: search.toString(), hash: location.hash }, {
        replace: true, state: null,
      });
    }
  };

  const handleRefreshWatchlist = useCallback(async () => {
    await Promise.all([
      refreshWatchlist(),
      refreshStockBar(),
    ]);
    setWatchlistHistoryRetryVersion((version) => version + 1);
  }, [refreshStockBar, refreshWatchlist]);

  const [isDeletingStock, setIsDeletingStock] = useState(false);
  const handleDeleteStock = useCallback(async (stockCode: string) => {
    if (isDeletingStock) return;
    setIsDeletingStock(true);
    try {
      await historyApi.deleteByCode(stockCode);
      await refreshStockBar();
      await refreshHistory(true);
      if (stockCode === 'MARKET') {
        await refreshMarketReviewHistory(false);
      }
    } finally {
      setIsDeletingStock(false);
    }
  }, [isDeletingStock, refreshMarketReviewHistory, refreshStockBar, refreshHistory]);

  const handleSubmitAnalysis = useCallback(
    (
      stockCode?: string,
      stockName?: string,
      selectionSource?: 'manual' | 'autocomplete' | 'import' | 'image',
      analysisSkills?: string[],
    ) => {
      void submitAnalysis({
        stockCode,
        stockName,
        originalQuery: query,
        selectionSource: selectionSource ?? 'manual',
        skills: analysisSkills ?? selectedAnalysisSkills,
      });
    },
    [query, selectedAnalysisSkills, submitAnalysis],
  );

  useEffect(() => {
    const state = location.state as StockAnalysisNavigationState | null;
    const stockCode = typeof state?.stockCode === 'string' ? state.stockCode.trim() : '';
    if (!stockCode) {
      return;
    }
    const stockName = typeof state?.stockName === 'string' ? state.stockName.trim() : '';
    setQuery(stockCode);
    navigate({ pathname: location.pathname, search: location.search, hash: location.hash }, { replace: true, state: null });
    if (state?.autoAnalyze) {
      handleSubmitAnalysis(stockCode, stockName || undefined, 'import', state.skills);
    }
  }, [handleSubmitAnalysis, location.pathname, location.search, location.hash, location.state, navigate, setQuery]);

  const handleAskFollowUp = useCallback(() => {
    if (selectedReport?.meta.id === undefined || selectedReport.meta.reportType === 'market_review') {
      return;
    }

    const code = selectedReport.meta.stockCode;
    const name = selectedReport.meta.stockName;
    const rid = selectedReport.meta.id;
    navigate(`/chat?stock=${encodeURIComponent(code)}&name=${encodeURIComponent(name)}&recordId=${rid}`);
  }, [navigate, selectedReport]);

  const handleReanalyze = useCallback(() => {
    if (!selectedReport || selectedReport.meta.reportType === 'market_review') {
      return;
    }

    void submitAnalysis({
      stockCode: selectedReport.meta.stockCode,
      stockName: selectedReport.meta.stockName,
      originalQuery: selectedReport.meta.stockCode,
      selectionSource: 'manual',
      forceRefresh: true,
      skills: selectedAnalysisSkills,
    });
  }, [selectedAnalysisSkills, selectedReport, submitAnalysis]);

  const openTaskRunFlow = useCallback((task: TaskInfo) => {
    const stock = task.stockName || task.stockCode || task.taskId;
    setRunFlowDrawer({
      open: true,
      source: { type: 'task', taskId: task.taskId },
      title: t('runFlow.taskDrawerTitle', { stock }),
    });
  }, [t]);

  const openHistoryRunFlow = useCallback((recordId: number) => {
    const meta = selectedReport?.meta.id === recordId ? selectedReport.meta : null;
    const stock = meta?.stockName || meta?.stockCode || String(recordId);
    setRunFlowDrawer({
      open: true,
      source: { type: 'history', recordId },
      title: t('runFlow.historyDrawerTitle', { stock }),
    });
  }, [selectedReport, t]);

  const closeRunFlowDrawer = useCallback(() => {
    setRunFlowDrawer({ open: false });
  }, []);

  const pollMarketReviewStatus = useCallback(
    async (taskId: string, signal: AbortSignal) => {
      const maxAttempts = 120;
      const intervalMs = 2000;
      let attempts = 0;

      const poll = async (): Promise<boolean> => {
        if (signal.aborted) return false;
        if (attempts >= maxAttempts) {
          setMarketReviewReport(null);
          setMarketReviewPayload(null);
          setMarketReviewNotice({
            variant: 'danger',
            title: t('home.marketReviewTimeout'),
            message: t('home.marketReviewTimeoutMessage'),
          });
          return false;
        }

        attempts += 1;

        try {
          const status = await analysisApi.getStatus(taskId, { signal });
          if (signal.aborted) return false;
          if (status.status === 'pending' || status.status === 'processing') {
            setMarketReviewReport(null);
            setMarketReviewPayload(null);
            const progress = typeof status.progress === 'number'
              ? `${status.progress}%`
              : t('home.progressActive');
            const statusLabel = t(status.status === 'pending' ? 'taskPanel.pending' : 'taskPanel.processing');
            setMarketReviewNotice({
              variant: 'warning',
              title: t('home.marketReviewInProgress'),
              message: status.region
                ? t('home.taskStatusWithRegion', { status: statusLabel, progress, region: status.region })
                : t('home.taskStatus', { status: statusLabel, progress }),
              stage: status.marketReviewStage,
            });
            return true;
          }

          if (status.status === 'completed') {
            const marketReviewText = typeof status.marketReviewReport === 'string'
              ? status.marketReviewReport
              : '';
            setMarketReviewReport(marketReviewText ? marketReviewText.trim() : null);
            setMarketReviewPayload(status.marketReviewPayload ?? null);
            setMarketReviewNotice({
              variant: 'success',
              title: t('home.marketReviewCompleted'),
              message: marketReviewText ? t('home.marketReviewCompletedWithReport') : t('home.marketReviewCompletedWithoutReport'),
            });
            setMarketReviewError(null);
            await refreshMarketReviewHistory(true).catch(() => undefined);
            return false;
          }

          if (status.status === 'failed') {
            setMarketReviewReport(null);
            setMarketReviewPayload(null);
            setMarketReviewError(
              getParsedApiError({
                response: {
                  status: 500,
                  data: {
                    error: 'market_review_failed',
                    message: status.error || t('home.marketReviewFailed'),
                  },
                },
              }),
            );
            setMarketReviewNotice(null);
            return false;
          }

          setMarketReviewReport(null);
          setMarketReviewPayload(null);
          setMarketReviewNotice({
            variant: 'danger',
            title: t('home.marketReviewUnknownStatus'),
            message: t('home.unknownTaskStatus', { status: status.status }),
          });
          return false;
        } catch (err: unknown) {
          if (signal.aborted) return false;
          if (attempts >= maxAttempts) {
            setMarketReviewReport(null);
            setMarketReviewPayload(null);
            setMarketReviewError(getParsedApiError(err));
            setMarketReviewNotice(null);
            return false;
          }
          return true;
        }
      };

      const pollAndSchedule = async () => {
        if (await poll() && !signal.aborted) {
          marketReviewPollTimer.current = window.setTimeout(() => {
            marketReviewPollTimer.current = null;
            void pollAndSchedule();
          }, intervalMs);
        }
      };
      await pollAndSchedule();
    },
    [refreshMarketReviewHistory, t],
  );

  const handleTriggerMarketReview = useCallback(async () => {
    if (marketReviewSubmission.current !== null) return;
    stopMarketReviewPolling();
    const controller = new AbortController();
    marketReviewController.current = controller;
    marketReviewSubmission.current = controller;
    setIsSubmittingMarketReview(true);
    setMarketReviewNotice(null);
    setMarketReviewError(null);
    setMarketReviewReport(null);
    setMarketReviewPayload(null);
    scrollMarketReviewFeedbackIntoView();
    try {
      const result = await analysisApi.triggerMarketReview({
        sendNotification: notify,
        regions: marketReviewRegionOverride,
      });
      if (controller.signal.aborted) return;
      setMarketReviewNotice({
        variant: 'success',
        title: t('home.marketReviewSubmitted'),
        message: t('home.marketReviewSubmittedWithRegion', {
          message: result.message,
          region: result.region,
        }),
      });

      if (result.taskId) {
        await pollMarketReviewStatus(result.taskId, controller.signal);
      }
    } catch (err: unknown) {
      if (controller.signal.aborted) return;
      setMarketReviewError(getParsedApiError(err));
      setMarketReviewNotice(null);
    } finally {
      if (marketReviewSubmission.current === controller) {
        marketReviewSubmission.current = null;
        setIsSubmittingMarketReview(false);
      }
    }
  }, [marketReviewRegionOverride, notify, pollMarketReviewStatus, scrollMarketReviewFeedbackIntoView, stopMarketReviewPolling, t]);

  const [{ shanghai: todayDateKey, newYork: todayNewYorkKey }, setMarketDays] = useState(getMarketDays);
  useEffect(() => {
    const syncDays = () => {
      const next = getMarketDays();
      setMarketDays(previous => previous.shanghai === next.shanghai && previous.newYork === next.newYork ? previous : next);
    };
    const timer = window.setInterval(syncDays, 60_000);
    document.addEventListener('visibilitychange', syncDays);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', syncDays);
    };
  }, []);
  useEffect(() => {
    if (sidebarWorkspaceTab !== 'today') {
      return undefined;
    }

    let active = true;
    setIsLoadingTodayAnalysisItems(true);
    setTodayAnalysisLoadFailed(false);
    void getTodayAnalysisItems(todayDateKey)
      .then((items) => {
        if (active) {
          setTodayHistoryItems(items);
          setTodayAnalysisLoadFailed(false);
        }
      })
      .catch(() => {
        if (active) {
          setTodayHistoryItems([]);
          setTodayAnalysisLoadFailed(true);
        }
      })
      .finally(() => {
        if (active) {
          setIsLoadingTodayAnalysisItems(false);
        }
      });

    return () => {
      active = false;
    };
  }, [sidebarWorkspaceTab, todayAnalysisRefreshVersion, todayDateKey, todayNewYorkKey]);

  const activeTaskByCode = useMemo(() => {
    const tasksByCode = new Map<string, TaskInfo>();
    for (const task of activeTasks) {
      if (!['pending', 'processing', 'cancel_requested'].includes(task.status)) {
        continue;
      }
      if (task.reportType === 'market_review') {
        continue;
      }
      const key = getStockCodeKey(task.stockCode, task.assetType);
      if (key) {
        tasksByCode.set(key, task);
      }
    }
    return tasksByCode;
  }, [activeTasks]);
  const reportTask = selectedReport && !isMarketReviewHistoryReport
    ? activeTaskByCode.get(getStockCodeKey(selectedReport.meta.stockCode, selectedReport.meta.assetType))
    : undefined;
  const reportTaskRunning = reportTask?.status === 'pending' || reportTask?.status === 'processing';

  const watchlistRows = useMemo<HomeWatchlistRow[]>(() => (
    watchlistState.watchlistCodes.map((code) => {
      const identity = getWatchlistCodeIdentity(code);
      const key = identity.key;
      const latestItem = key
        ? stockBarItemByCode.get(key) ?? watchlistHistoryItemsByCode.get(key)
        : undefined;
      const isMissingFromStockBar = Boolean(key && !stockBarItemByCode.has(key));
      const hasPendingHistoryLookup = Boolean(
        isMissingFromStockBar
        && (
          !canLookupWatchlistHistory
          ||
          watchlistHistoryLookupState.signature !== watchlistMissingHistorySignature
          || !watchlistHistoryLookupState.settledKeys.has(key)
        ),
      );
      const hasFailedHistoryLookup = Boolean(
        isMissingFromStockBar
        && canLookupWatchlistHistory
        && watchlistHistoryLookupState.signature === watchlistMissingHistorySignature
        && watchlistHistoryLookupState.failedKeys.has(key)
      );
      const isTodayStatusLoading = Boolean(
        isLoadingStockBar
        || hasPendingHistoryLookup
        || (key && completedTaskRefreshPendingCounts.has(key))
      );
      const isTodayStatusUnknown = Boolean(
        hasFailedHistoryLookup
        || (stockBarRefreshFailed && !hasPendingHistoryLookup)
      );
      return {
        code,
        assetType: identity.assetType,
        // Registry-derived canonical identity: lets the workspace match a
        // canonical selected report against an alias-form raw watchlist row
        // (e.g. `000016.SH` -> identityKey `sh000016`) without re-parsing.
        identityKey: identity.key,
        latestItem,
        analyzedToday: !isTodayStatusLoading && !isTodayStatusUnknown && isAnalysisToday(latestItem, todayDateKey, todayNewYorkKey),
        isTodayStatusLoading,
        isTodayStatusUnknown,
        activeTask: key ? activeTaskByCode.get(key) : undefined,
      };
    })
  ), [
    activeTaskByCode,
    canLookupWatchlistHistory,
    completedTaskRefreshPendingCounts,
    isLoadingStockBar,
    stockBarRefreshFailed,
    getWatchlistCodeIdentity,
    stockBarItemByCode,
    todayDateKey,
    todayNewYorkKey,
    watchlistHistoryItemsByCode,
    watchlistHistoryLookupState,
    watchlistMissingHistorySignature,
    watchlistState.watchlistCodes,
  ]);

  const watchlistAnalyzedTodayCount = useMemo(
    () => watchlistRows.filter((row) => row.analyzedToday).length,
    [watchlistRows],
  );

  const pendingWatchlistCodes = useMemo(
    () => watchlistRows
      .filter(isWatchlistRowPendingAnalysis)
      .map((row) => row.code),
    [watchlistRows],
  );

  const watchlistTodayStatusBlocked = useMemo(
    () => watchlistRows.some((row) => row.isTodayStatusLoading || row.isTodayStatusUnknown),
    [watchlistRows],
  );

  const todayAnalysisItems = useMemo(() => {
    const itemsById = new Map<number, StockBarItem>();
    const addItem = (item: StockBarItem) => {
      if (item.stockCode === 'MARKET' || item.reportType === 'market_review') {
        return;
      }
      if (!isAnalysisToday(item, todayDateKey, todayNewYorkKey)) {
        return;
      }
      itemsById.set(item.id, item);
    };

    for (const item of todayHistoryItems) {
      addItem(item);
    }

    return Array.from(itemsById.values())
      .sort((left, right) => {
        const leftScore = typeof left.sentimentScore === 'number' ? left.sentimentScore : -1;
        const rightScore = typeof right.sentimentScore === 'number' ? right.sentimentScore : -1;
        if (rightScore !== leftScore) {
          return rightScore - leftScore;
        }
        const leftTime = parseAnalysisTime(left.lastAnalysisTime ?? '') || 0;
        const rightTime = parseAnalysisTime(right.lastAnalysisTime ?? '') || 0;
        return rightTime - leftTime;
      });
  }, [todayDateKey, todayNewYorkKey, todayHistoryItems]);

  const handleAnalyzeWatchlist = useCallback(async (mode: WatchlistAnalyzeMode) => {
    // The workspace button is disabled while the registry loads, but keep this
    // guard at the action boundary so no alternate caller can dedupe an index
    // alias with a same-code stock using the temporary fail-open key.
    if (!isStockIndexReady) {
      return;
    }
    if (mode === 'pending' && watchlistTodayStatusBlocked) {
      setBatchAnalyzeStatus({
        variant: 'warning',
        message: t('watchlist.pendingStatusUnavailable'),
      });
      return;
    }

    const sourceCodes = mode === 'pending' ? pendingWatchlistCodes : watchlistState.watchlistCodes;
    const seen = new Set<string>();
    const targetCodes = sourceCodes.filter((code) => {
      const key = getWatchlistCodeKey(code);
      if (!key || seen.has(key)) {
        return false;
      }
      seen.add(key);
      return true;
    });

    if (targetCodes.length === 0) {
      setBatchAnalyzeStatus({
        variant: 'warning',
        message: mode === 'pending' ? t('watchlist.noPendingAnalyze') : t('watchlist.noStocksAnalyze'),
      });
      return;
    }

    setIsBatchAnalyzingWatchlist(true);
    setBatchAnalyzeStatus(null);
    let acceptedCount = 0;
    let duplicateCount = 0;
    let rejectedCount = 0;
    let rejectionReason: string | undefined;
    let attemptedCodeCount = 0;
    let confirmedCodeCount = 0;
    let submissionError: ParsedApiError | null = null;
    try {
      for (const chunk of chunkStockCodes(targetCodes)) {
        attemptedCodeCount += chunk.length;
        try {
          const result = await analysisApi.analyzeAsync({
            stockCodes: chunk,
            reportType: 'detailed',
            notify,
            skills: selectedAnalysisSkills,
          });
          const counts = countBatchAccepted(result);
          acceptedCount += counts.accepted;
          duplicateCount += counts.duplicates;
          rejectedCount += counts.rejected;
          const rejected = 'rejected' in result ? result.rejected?.[0] : undefined;
          if (!rejectionReason && rejected) {
            rejectionReason = `${rejected.stockCode}: ${rejected.message}`;
          }
          // accepted + duplicates + rejected is the server's full disposition of
          // this chunk. Rejected entries are an explicit server response (not a
          // short/partial response), so they count toward "confirmed" and must
          // not be mistaken for an incomplete response that halts later chunks.
          const confirmedInChunk = counts.accepted + counts.duplicates + counts.rejected;
          confirmedCodeCount += Math.min(confirmedInChunk, chunk.length);
          if (confirmedInChunk !== chunk.length) {
            submissionError = getParsedApiError(new Error(t('watchlist.batchIncompleteResponse', {
              confirmed: confirmedInChunk,
              requested: chunk.length,
            })));
            break;
          }
        } catch (error: unknown) {
          if (error instanceof DuplicateTaskError && chunk.length === 1) {
            duplicateCount += 1;
            confirmedCodeCount += 1;
            continue;
          }
          submissionError = getParsedApiError(error);
          break;
        }
      }

      // Reconcile even after a failed request: a timeout or disconnect may occur
      // after the server has accepted tasks, and earlier chunks may be running.
      await refreshActiveTasks();
      setSidebarWorkspaceTab('watchlist');

      // This receipt describes this submission. The task panel and stock rows
      // show current work, which can change before the receipt is even rendered.
      const unconfirmedCount = attemptedCodeCount - confirmedCodeCount;
      const unsentCount = targetCodes.length - attemptedCodeCount;
      const messages = [
        acceptedCount > 0 && t('watchlist.batchQueued', { count: acceptedCount }),
        duplicateCount > 0 && t('watchlist.batchAlreadyQueued', { count: duplicateCount }),
        rejectedCount > 0 && t('watchlist.batchRejected', { count: rejectedCount }),
        unconfirmedCount > 0 && t('watchlist.batchUnconfirmed', { count: unconfirmedCount }),
        unsentCount > 0 && t('watchlist.batchNotSent', { count: unsentCount }),
        rejectionReason && t('watchlist.batchRejectionReason', { reason: rejectionReason }),
        submissionError && t('watchlist.batchInterrupted', { error: submissionError.message || t('watchlist.batchFailed') }),
      ];
      const allAccepted = !submissionError && acceptedCount === targetCodes.length;
      setBatchAnalyzeStatus({
        variant: allAccepted ? 'success' : submissionError && confirmedCodeCount === 0 ? 'danger' : 'warning',
        message: messages.filter(Boolean).join(t('watchlist.batchResultSeparator')),
      });
    } catch (error: unknown) {
      const parsed = getParsedApiError(error);
      setBatchAnalyzeStatus({
        variant: 'danger',
        message: parsed.message || t('watchlist.batchFailed'),
      });
    } finally {
      setIsBatchAnalyzingWatchlist(false);
    }
  }, [
    getWatchlistCodeKey,
    isStockIndexReady,
    notify,
    pendingWatchlistCodes,
    refreshActiveTasks,
    selectedAnalysisSkills,
    t,
    watchlistTodayStatusBlocked,
    watchlistState.watchlistCodes,
  ]);

  const latestMarketReview = marketReviewHistoryItems[0];
  const showMarketReviewShortcut = activeWorkspaceTab === 'watchlist';
  const marketReviewSession = latestMarketReview?.marketReview?.sessionDate;
  const marketReviewTime = marketReviewSession ? parseAnalysisTime(`${marketReviewSession}T12:00:00Z`)
    : latestMarketReview ? parseAnalysisTime(latestMarketReview.createdAt) : 0;
  const marketReviewDate = marketReviewTime ? new Intl.DateTimeFormat(uiLanguage === 'en' ? 'en-US' : 'zh-CN', {
    year: 'numeric', month: 'short', day: 'numeric', timeZone: marketReviewSession ? 'UTC' : 'America/New_York',
  }).format(marketReviewTime) : null;
  const marketReviewLabel = t('home.marketReviewHistoryTitle');
  const mergedStockBarItems = useMemo<StockBarItem[]>(() => {
    const stockItems = stockBarItems.filter((item) => item.stockCode !== 'MARKET');
    if (!latestMarketReview) {
      return stockItems;
    }

    const marketReviewItem: StockBarItem = {
      id: latestMarketReview.id,
      stockCode: 'MARKET',
      stockName: latestMarketReview.stockName || t('home.marketReview'),
      reportType: 'market_review',
      sentimentScore: latestMarketReview.sentimentScore,
      operationAdvice: latestMarketReview.operationAdvice,
      analysisCount: Math.max(marketReviewHistoryItems.length, 1),
      lastAnalysisTime: latestMarketReview.createdAt,
      modelUsed: latestMarketReview.modelUsed,
      marketPhaseSummary: latestMarketReview.marketPhaseSummary,
    };

    return [marketReviewItem, ...stockItems].sort((left, right) => {
      const leftTime = left.lastAnalysisTime ? Date.parse(left.lastAnalysisTime) : 0;
      const rightTime = right.lastAnalysisTime ? Date.parse(right.lastAnalysisTime) : 0;
      return rightTime - leftTime;
    });
  }, [latestMarketReview, marketReviewHistoryItems.length, stockBarItems, t]);

  return (
    <div className="research-home" data-testid="home-dashboard">
      <div hidden={readingReport}>
        <header className="research-masthead">
          <div className="research-title">
            <h1 ref={overviewHeading} tabIndex={-1}>{t('home.workspaceTitle')}</h1>
            {usEdition ? <a href="#home-now-focus" className="research-jump" onClick={(event) => {
              event.preventDefault();
              nowFocusRef.current?.scrollIntoView?.({ block: 'start' });
              nowFocusRef.current?.focus({ preventScroll: true });
            }}>{t('home.jumpToAttention')}<ArrowRight size={14} aria-hidden="true" /></a> : null}
          </div>
          <HomeMarketClock market={usEdition ? 'us' : 'cn'} language={uiLanguage} active={!readingReport}
            schedule={usEdition ? watchlistQuotes : undefined} />
        </header>
        <div className={usEdition ? 'research-layout research-layout--us' : 'research-layout'}>
          <div className="research-main">
            <div
              role="group"
              aria-label={t('home.stockAnalysisControls')}
              className="research-search"
            >
              <div className="research-search__field">
                <Search size={18} aria-hidden="true" className="research-search__icon" />
                <StockAutocomplete
                  value={query}
                  onChange={setQuery}
                  onSubmit={(stockCode, stockName, selectionSource) => {
                    handleSubmitAnalysis(stockCode, stockName, selectionSource);
                  }}
                  placeholder={t(import.meta.env.VITE_DSA_DEFAULT_MARKET === 'us' ? 'home.usSearch' : 'home.placeholder')}
                  ariaLabel={t('home.stockSearchLabel')}
                  disabled={isAnalyzing}
                  className={inputError ? 'border-danger/50' : undefined}
                />
              </div>
              {analysisSkills.length > 0 ? (
                <div ref={strategyMenuRef} className="relative flex-shrink-0">
                  <Tooltip content={selectedStrategy?.name || t('home.strategy')} side="bottom">
                    <button
                      ref={strategyButtonRef}
                      id="strategy-menu-button"
                      type="button"
                      aria-haspopup="menu"
                      aria-label={selectedStrategy ? t('home.selectedStrategy', { name: selectedStrategy.name }) : t('home.strategy')}
                      aria-expanded={strategyMenuOpen}
                      aria-controls={strategyMenuOpen ? 'strategy-menu' : undefined}
                      onClick={() => setStrategyMenuOpen((open) => !open)}
                      onKeyDown={handleStrategyButtonKeyDown}
                      disabled={isAnalyzing}
                      className="research-search__strategy"
                    >
                      <SlidersHorizontal className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
                      {selectedStrategy ? <span className="research-search__strategy-name">{selectedStrategy.name}</span> : null}
                    </button>
                  </Tooltip>
                  {strategyMenuOpen ? (
                    <div
                      id="strategy-menu"
                      role="menu"
                      aria-labelledby="strategy-menu-button"
                      onKeyDown={handleStrategyMenuKeyDown}
                      className="absolute right-0 top-11 z-[120] max-h-80 w-[min(18rem,calc(100vw-1.5rem))] overflow-y-auto rounded-xl border border-subtle bg-elevated p-1.5 text-sm text-foreground shadow-2xl"
                    >
                      {strategyOptions.map((option, index) => {
                        const selected = selectedStrategyId === option.id;
                        return (
                          <button
                            key={option.id || 'default'}
                            ref={(node) => {
                              strategyItemRefs.current[index] = node;
                            }}
                            type="button"
                            role="menuitemradio"
                            aria-checked={selected}
                            tabIndex={-1}
                            onClick={() => selectStrategy(option.id)}
                            className="flex w-full items-start gap-2 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-hover"
                          >
                            <Check className={`mt-0.5 h-4 w-4 flex-shrink-0 ${selected ? 'opacity-100' : 'opacity-0'}`} aria-hidden="true" />
                            <span className="min-w-0">
                              <span className="block font-medium">{option.name}</span>
                              <span className="mt-0.5 line-clamp-2 block text-xs leading-5 text-muted-text">{option.description}</span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  ) : null}
                </div>
              ) : null}
              <button
                type="button"
                onClick={() => handleSubmitAnalysis()}
                disabled={!query || isAnalyzing}
                className="research-search__submit"
              >
                {isAnalyzing ? (
                  <>
                    <svg className="h-3.5 w-3.5 animate-spin" fill="none" viewBox="0 0 24 24">
                      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
                    </svg>
                    {t('home.analyzing')}
                  </>
                ) : <>{t('home.analyze')}<ArrowRight size={15} aria-hidden="true" /></>}
              </button>
            </div>
            {stockLookupRequested ? (
              <div className="research-alert flex flex-wrap items-center gap-x-3 text-sm text-secondary-text">
                <p role="status" className="py-1">
                  {t(!lookupCode ? 'stockLookup.invalid' : lookupStatus === 'missing' ? 'stockLookup.noReport'
                    : lookupStatus === 'error' ? 'stockLookup.loadError' : 'stockLookup.loadingReport', { code: lookupCode ?? '' })}
                </p>
                {lookupStatus === 'error' ? (
                  <button type="button" className="min-h-11 rounded-lg px-2 text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary"
                    onClick={() => setLookupRetry((current) => current + 1)}>{t('common.retry')}</button>
                ) : null}
              </div>
            ) : null}
            {inputError || (duplicateError && duplicateBannerVisible) ? (
              <div className="research-alert">
                {inputError ? (
                  <InlineAlert
                    variant="danger"
                    title={t('home.inputInvalid')}
                    message={inputError}
                    className="rounded-xl px-3 py-2 text-xs shadow-none"
                  />
                ) : null}
                {!inputError && duplicateError && duplicateBannerVisible ? (
                  <InlineAlert
                    variant="warning"
                    title={t('home.duplicateTask')}
                    message={duplicateError}
                    action={(
                      <button
                        type="button"
                        onClick={dismissDuplicateBanner}
                        aria-label={t('common.close')}
                        className="-my-1 -mr-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg opacity-70 transition-colors hover:bg-warning/15 hover:opacity-100"
                      >
                        <X className="h-4 w-4" aria-hidden="true" />
                      </button>
                    )}
                    className="rounded-xl px-3 py-2 text-xs shadow-none"
                  />
                ) : null}
              </div>
            ) : null}

            {setupNeedsAction ? (
              <div className="research-alert">
                <InlineAlert
                  variant="warning"
                  title={t('home.setupIncomplete')}
                  message={
                    setupMissingLabels
                      ? t('home.setupMissingWithLabels', { labels: setupMissingLabels })
                      : t('home.setupMissingGeneric')
                  }
                  action={(
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => navigate('/settings')}
                    >
                      {t('home.goSettings')}
                    </Button>
                  )}
                  className="rounded-xl px-3 py-2 text-xs shadow-none"
                />
              </div>
            ) : null}

            {error && !(showMarketReviewShortcut && !latestMarketReview && error === marketReviewHistoryLoadError)
              ? <ApiErrorAlert error={error} onDismiss={clearError} /> : null}
            {showMarketReviewShortcut ? (latestMarketReview ? (
              <button type="button" className="research-review-shortcut research-review-shortcut--open" onClick={(event) => {
                event.currentTarget.focus({ preventScroll: true });
                handleHistoryItemClick(latestMarketReview.id);
              }}>
                <BarChart3 size={17} aria-hidden="true" />
                <span className="research-review-shortcut__label">{marketReviewLabel}</span>
                {marketReviewDate ? (
                  <time className="research-review-shortcut__status" dateTime={marketReviewSession || new Date(marketReviewTime).toISOString()}>
                    {t(marketReviewSession ? 'home.marketReviewTradingDate' : 'home.marketReviewSavedDate', { date: marketReviewDate })}
                  </time>
                ) : null}
                <ArrowRight size={16} aria-hidden="true" />
              </button>
            ) : (
              <div className="research-review-shortcut">
                <BarChart3 size={17} aria-hidden="true" />
                <span className="research-review-shortcut__label">{marketReviewLabel}</span>
                <span className="research-review-shortcut__status" role="status">
                  {isLoadingMarketReviewHistory ? t('common.loading') : marketReviewHistoryLoadError
                    ? t('home.marketReviewHistoryLoadFailed') : t('home.marketReviewHistoryEmptyTitle')}
                </span>
                {marketReviewHistoryLoadError && !isLoadingMarketReviewHistory ? (
                  <button type="button" className="research-review-shortcut__retry" onClick={() => void refreshMarketReviewHistory(false)}>
                    {t('common.retry')}
                  </button>
                ) : null}
              </div>
            )) : null}
            <section ref={workspaceRef} tabIndex={-1} aria-label={t('home.stockPanelTitle')} className="research-workspace">
              <HomeStockWorkspace
                activeTab={activeWorkspaceTab}
                onTabChange={(tab) => {
                  setSidebarWorkspaceTab(tab);
                  workspaceRef.current?.focus({ preventScroll: true });
                }}
                watchlistRows={watchlistRows}
                watchlistQuotes={watchlistQuotes}
                watchlistLoading={watchlistState.isLoading || !isStockIndexReady}
                watchlistActioning={watchlistState.isActioning}
                watchlistMessage={watchlistState.actionMessage}
                onAddToWatchlist={watchlistState.addToWatchlist}
                onRemoveFromWatchlist={watchlistState.removeFromWatchlist}
                onRefreshWatchlist={handleRefreshWatchlist}
                onAnalyzeWatchlist={handleAnalyzeWatchlist}
                isBatchAnalyzing={isBatchAnalyzingWatchlist}
                batchStatus={batchAnalyzeStatus}
                todayItems={todayAnalysisItems}
                isLoadingTodayItems={isLoadingTodayAnalysisItems}
                todayLoadError={todayAnalysisLoadFailed}
                watchlistAnalyzedTodayCount={watchlistAnalyzedTodayCount}
                historyItems={mergedStockBarItems}
                isLoadingHistory={isLoadingStockBar}
                selectedStockCode={selectedReport?.meta.stockCode}
                selectedAssetType={selectedReport?.meta.assetType ?? null}
                selectedRecordId={selectedReport?.meta.id}
                onHistoryItemClick={handleHistoryItemClick}
                onDeleteStock={handleDeleteStock}
                isDeleting={isDeletingStock}
                watchlistLoaded={watchlistState.hasLoaded}
                watchlistRefreshFailed={watchlistState.refreshFailed}
              />
            </section>
          </div>
          <aside className="research-rail" aria-label={t('home.reportsAndTools')}>
            {usEdition ? <section ref={nowFocusRef} id="home-now-focus" tabIndex={-1}
              className="research-now" aria-label={t('home.attentionRegion')}>
              <HomeAttention view="attention" state={homeAttentionState} onReport={handleHistoryItemClick} />
            </section> : null}
            <TaskPanel
              tasks={activeTasks}
              onOpenRunFlow={openTaskRunFlow}
              collapsed={isTaskPanelCollapsed}
              onCollapsedChange={handleTaskPanelCollapsedChange}
            />
            <details className="research-tools">
              <summary><BarChart3 size={17} aria-hidden="true" />{t('home.marketReview')}<ChevronDown size={16} aria-hidden="true" /></summary>
              <div
                role="group"
                aria-label={t('home.marketReview')}
                className="research-tools__controls"
              >
                <MarketReviewRegionSelector
                  value={marketReviewRegionOverride}
                  disabled={isSubmittingMarketReview}
                  onChange={setMarketReviewRegionOverride}
                />
                <label className="flex h-10 flex-shrink-0 cursor-pointer items-center gap-1.5 rounded-xl border border-subtle bg-surface/60 px-3 text-xs text-secondary-text select-none transition-colors hover:border-subtle-hover hover:text-foreground has-disabled:cursor-not-allowed has-disabled:opacity-50">
                  <input
                    type="checkbox"
                    checked={notify}
                    disabled={isSubmittingMarketReview}
                    onChange={(e) => setNotify(e.target.checked)}
                    className="h-3.5 w-3.5 rounded border-border accent-primary"
                  />
                  {t('home.notify')}
                </label>
                <Button
                  type="button"
                  variant="secondary"
                  size="md"
                  isLoading={isSubmittingMarketReview}
                  loadingText={t('home.submitMarketReview')}
                  onClick={() => void handleTriggerMarketReview()}
                  className="h-10 flex-1 whitespace-nowrap md:flex-none"
                >
                  <BarChart3 className="h-4 w-4" aria-hidden="true" />
                  {t('home.generateMarketReview')}
                </Button>
              </div>
            </details>
          </aside>
        </div>
        {usEdition ? <section className="research-secondary" aria-labelledby="home-market-context">
          <h2 id="home-market-context">{t('home.marketAndCalendar')}</h2>
          <div className="research-secondary__grid">
            <div className="research-secondary__column">
              <HomeAttention view="weekly" state={homeAttentionState} onReport={handleHistoryItemClick} />
              <HomeKeyDates state={homeAttentionState} language={uiLanguage} headingAs="h3" />
            </div>
            <div className="research-secondary__column">
              <HomeUsSectors active={!readingReport} headingAs="h3" />
              {!readingReport && <HomeMarketNews headingAs="h3" />}
            </div>
          </div>
        </section> : null}
      </div>

      {readingReport ? (
        <section ref={dashboardScrollRef} tabIndex={-1} data-testid="home-dashboard-scroll"
          aria-label={t('home.reportPanelTitle')} className="research-detail"
          data-quote-market={isUsInstrument(selectedReport?.meta.marketPhaseSummary?.market, selectedReport?.meta.stockCode) ? 'us' : undefined}>
          <button className="research-back" type="button" onClick={returnToOverview}>
            <ArrowLeft size={16} aria-hidden="true" />{t('home.backToDashboard')}
          </button>
          {marketReviewNotice ? (
            <div className="mb-3">
              <InlineAlert
                variant={marketReviewNotice.variant}
                title={marketReviewNotice.title}
                message={marketReviewNotice.stage
                  ? `${t(`marketReview.stage.${marketReviewNotice.stage}`)} · ${marketReviewNotice.message}`
                  : marketReviewNotice.message}
                className="rounded-xl px-3 py-2 text-xs shadow-none"
              />
            </div>
          ) : null}

          {marketReviewError ? (
            <div className="mb-3">
              <ApiErrorAlert
                error={marketReviewError}
                className="mb-1"
                onDismiss={() => setMarketReviewError(null)}
              />
            </div>
          ) : null}

          {marketReviewReport ? (
            <MarketReviewReportView
              content={marketReviewReport}
              payload={marketReviewPayload}
              reportLanguage={liveMarketReviewLanguage}
              className="mb-3"
            />
          ) : null}

          {error ? (
            <ApiErrorAlert
              error={error}
              className="mb-3"
              onDismiss={recordId !== null && selectedReport?.meta.id !== recordId ? undefined : clearError}
            />
          ) : null}
          {recordId !== null && error && selectedReport?.meta.id !== recordId ? (
            <Button variant="secondary" size="sm" onClick={() => { clearError(); void selectHistoryItem(recordId); }}>
              {t('common.retry')}
            </Button>
          ) : null}
          {recordId !== null && (isLoadingReport || (!error && selectedReport?.meta.id !== recordId)) ? (
            <div className="flex h-full flex-col items-center justify-center">
              <DashboardStateBlock title={t('home.loadingReport')} loading />
            </div>
          ) : recordId !== null && selectedReport?.meta.id === recordId ? (
            <div className="space-y-3 pb-4">
              <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
                <h2 className="text-sm font-semibold text-foreground">{t('home.reportPanelTitle')}</h2>
                <div className="flex flex-wrap items-center gap-1.5">
                  {!isMarketReviewHistoryReport ? (
                    <>
                      <Button
                        variant="home-action-ai"
                        size="sm"
                        disabled={isAnalyzing || reportTaskRunning || selectedReport.meta.id === undefined}
                        onClick={handleReanalyze}
                      >
                        <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
                        </svg>
                        {t('home.reanalyzeStock', { code: selectedReport.meta.stockCode })}
                      </Button>
                      <Button
                        variant="home-action-ai"
                        size="sm"
                        disabled={selectedReport.meta.id === undefined}
                        onClick={handleAskFollowUp}
                      >
                        <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
                        </svg>
                        {t('home.askAi')}
                      </Button>
                    </>
                  ) : (
                    <Button
                      variant="home-action-ai"
                      size="sm"
                      disabled={isSubmittingMarketReview}
                      isLoading={isSubmittingMarketReview}
                      loadingText={t('home.submitMarketReview')}
                      onClick={() => void handleTriggerMarketReview()}
                    >
                      <BarChart3 className="h-4 w-4" />
                      {t('home.rerunMarketReview')}
                    </Button>
                  )}
                  <Button
                    variant="home-action-ai"
                    size="sm"
                    disabled={selectedReport.meta.id === undefined || isHistoryTrendUnavailable}
                    className={isHistoryTrendOpen ? 'border-primary/70 bg-primary/15 text-primary shadow-glow-cyan' : undefined}
                    onClick={() => {
                      if (isHistoryTrendOpen) {
                        closeHistoryTrend();
                        return;
                      }
                      void openHistoryTrend();
                    }}
                  >
                    <BarChart3 className="h-4 w-4" />
                    {t(isMarketReviewHistoryReport ? 'home.marketReviewHistoryTitle' : 'home.historyTrend')}
                  </Button>
                  <Button
                    variant="home-action-ai"
                    size="sm"
                    disabled={selectedReport.meta.id === undefined}
                    onClick={openMarkdownDrawer}
                  >
                    <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
                    </svg>
                    {t('home.fullReport')}
                  </Button>
                </div>
              </div>
              {reportTaskRunning ? (
                <p role="status" className="mb-3 text-xs leading-5 text-secondary-text">
                  {t('home.reportAnalysisRunning', { code: selectedReport.meta.stockCode })}{' '}
                  {selectedReport.meta.marketPhaseSummary?.effectiveDailyBarDate
                    ? t('home.reportDailyThrough', { date: selectedReport.meta.marketPhaseSummary.effectiveDailyBarDate })
                    : null}
                </p>
              ) : null}
              {isHistoryTrendOpen ? (
                <StockHistoryTrendDrawer
                  key={`stock-history-${selectedReport.meta.id}`}
                  report={selectedReport}
                  items={stockHistoryItems}
                  total={stockHistoryTotal}
                  hasMore={stockHistoryHasMore}
                  isLoading={isLoadingStockHistory}
                  isLoadingMore={isLoadingMoreStockHistory}
                  error={stockHistoryError}
                  filters={stockHistoryFilters}
                  onClose={closeHistoryTrend}
                  onRangeChange={(range) => void setStockHistoryRange(range)}
                  onLoadMore={() => void loadMoreStockHistory()}
                  onSelectRecord={handleHistoryItemClick}
                  onRetry={() => void openHistoryTrend()}
                />
              ) : (
                <ReportSummary
                  data={selectedReport}
                  isHistory
                  onOpenRunFlow={openHistoryRunFlow}
                  watchlist={{
                    isInWatchlist: watchlistState.isInWatchlist,
                    onToggle: watchlistState.toggleWatchlist,
                    isActioning: watchlistState.isActioning,
                    actionMessage: watchlistState.actionMessage,
                  }}
                />
              )}
            </div>
          ) : liveReviewOpen && !marketReviewReport && !marketReviewNotice && !marketReviewError ? (
            <DashboardStateBlock title={t(isSubmittingMarketReview ? 'home.submitMarketReview' : 'home.reviewNoResult')} loading={isSubmittingMarketReview} />
          ) : null}
        </section>
      ) : null}

      {readingReport && markdownDrawerOpen && selectedReport?.meta.id ? (
        <ReportMarkdownDrawer
          key={selectedReport.meta.id}
          recordId={selectedReport.meta.id}
          stockName={selectedReport.meta.stockName || ''}
          stockCode={selectedReport.meta.stockCode}
          reportLanguage={reportLanguage}
          onClose={closeMarkdownDrawer}
        />
      ) : null}

      {runFlowDrawer.open ? (
        <Drawer
          isOpen={runFlowDrawer.open}
          onClose={closeRunFlowDrawer}
          title={t('runFlow.drawerTitle')}
          width="max-w-[96vw]"
          zIndex={80}
        >
          <RunFlowPanel
            key={`${runFlowDrawer.source.type}-${runFlowDrawer.source.type === 'task' ? runFlowDrawer.source.taskId : runFlowDrawer.source.recordId}`}
            source={runFlowDrawer.source}
            title={runFlowDrawer.title}
          />
        </Drawer>
      ) : null}

    </div>
  );
};

export default HomePage;
