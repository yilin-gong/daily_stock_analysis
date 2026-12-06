import type React from 'react';
import { useId, useMemo, useState } from 'react';
import {
  ArrowDownWideNarrow,
  ArrowDown,
  ArrowUp,
  CalendarDays,
  CheckCircle2,
  ChartCandlestick,
  FileChartColumn,
  Minus,
  Play,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import { Badge, Button, InlineAlert, Input, ScrollArea, StatusDot, Tooltip } from '../common';
import { DashboardPanelHeader, DashboardStateBlock } from '../dashboard';
import { EarningsCalendar } from '../earnings/EarningsCalendar';
import { StockEarningsHistoryDrawer } from '../earnings/StockEarningsHistory';
import { StockBar } from '../history';
import type { WatchlistQuote, WatchlistQuotesSnapshot, WatchlistSession } from '../../api/watchlistQuotes';
import { useWatchlistQuotes, type WatchlistQuotesState } from '../../hooks/useWatchlistQuotes';
import type { StockBarItem, TaskInfo } from '../../types/analysis';
import { buildDecisionActionLabelMap, getDecisionActionLabel, getDecisionActionTone, getLegacyDecisionAction } from '../../utils/decisionAction';
import { formatDateTime } from '../../utils/format';
import { areAssetAwareCodesEquivalent, toAssetAwareCodeKey, type AssetAwareAssetType } from '../../utils/stockCode';
import { truncateStockName } from '../../utils/stockName';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiTextKey, UiTextParams } from '../../i18n/uiText';
import { getUsQuoteKey, getUsWatchlistQuoteKeys, isWatchlistRowPendingAnalysis, US_INDEX_CODES } from './watchlistRowState';
import { hasQuotePrice, readWatchlistSort, saveWatchlistSort, sortWatchlistRows, WATCHLIST_SORTS } from './watchlistSort';
import { WatchlistSessionChart } from './WatchlistSessionChart';
import { WATCHLIST_LEDGER_TEXT } from './watchlistLedgerText';
import styles from './HomeStockWorkspace.module.css';

export type HomeWorkspaceTab = 'watchlist' | 'today' | 'history';
export type WatchlistAnalyzeMode = 'all' | 'pending';

const QUOTE_DIRECTIONS = [
  { direction: 'up', Icon: ArrowUp, color: 'hsl(var(--success))' },
  { direction: 'flat', Icon: Minus, color: 'hsl(var(--muted-text))' },
  { direction: 'down', Icon: ArrowDown, color: 'hsl(var(--danger))' },
] as const;

type QuoteDirection = typeof QUOTE_DIRECTIONS[number]['direction'];

function formatEasternTime(value: string | null | undefined, locale: string): string | null {
  const date = new Date(value ?? '');
  if (Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat(locale, {
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: 'America/New_York',
  }).format(date);
}

function quoteDirection(change: number): QuoteDirection {
  if (change > 0) return 'up';
  return change < 0 ? 'down' : 'flat';
}

interface DisplayedQuote extends WatchlistQuote {
  sourceLabel?: string;
  priceKind?: 'trade' | 'bar_close';
}

const SESSION_OPTIONS: WatchlistSession[] = ['pre', 'regular', 'post'];
const QUOTE_SOURCES: Record<string, string> = {
  alpaca_iex: 'Alpaca IEX', alpaca_sip_delayed: 'Alpaca SIP', yfinance: 'Yahoo Finance',
};

function sessionQuotes(snapshot: WatchlistQuotesSnapshot | null, session: WatchlistSession, delayedLabel: string) {
  const result = new Map<string, DisplayedQuote>();
  for (const quote of snapshot?.quotes ?? []) {
    const key = getUsQuoteKey(quote.stockCode);
    if (!key) continue;
    if (session === 'regular') {
      result.set(key, quote);
      continue;
    }
    const extended = session === 'pre' ? quote.preMarket : quote.postMarket;
    if (!extended || !snapshot?.sessionDate || extended.sessionDate !== snapshot.sessionDate
      || !Number.isFinite(Date.parse(extended.providerTimestamp))) continue;
    result.set(key, {
      stockCode: quote.stockCode, currentPrice: extended.price, changePercent: extended.changePercent,
      providerDate: extended.sessionDate, providerTimestamp: extended.observedThrough ?? extended.providerTimestamp,
      fetchedAt: extended.fetchedAt ?? quote.fetchedAt, stale: false, priceKind: extended.priceKind,
      sourceLabel: extended.source === 'alpaca_sip_delayed'
        ? `Alpaca SIP · ${delayedLabel}` : QUOTE_SOURCES[extended.source] ?? extended.source,
    });
  }
  return result;
}

function getWatchlistBreadth(quoteKeys: string[], quotesByCode: ReadonlyMap<string, WatchlistQuote>) {
  const counts = { up: 0, flat: 0, down: 0 };
  for (const key of quoteKeys) {
    const quote = quotesByCode.get(key);
    const change = quote?.changePercent;
    if (hasQuotePrice(quote) && !quote.stale && typeof change === 'number' && Number.isFinite(change)) counts[quoteDirection(change)] += 1;
  }
  return counts;
}

export interface HomeWatchlistRow {
  code: string;
  stockName?: string;
  assetType?: AssetAwareAssetType;
  /**
   * Asset-aware identity key already resolved by HomePage from the stock index
   * registry (canonical for registered indices, e.g. `sh000016` for a raw
   * watchlist string `000016.SH`). Row-selection compares against this key
   * FIRST instead of re-parsing the raw alias, so a canonical selected report
   * always selects its own alias-form row and never a same-code stock row.
   */
  identityKey?: string;
  latestItem?: StockBarItem;
  analyzedToday: boolean;
  isTodayStatusLoading?: boolean;
  isTodayStatusUnknown?: boolean;
  activeTask?: TaskInfo;
}

interface BatchStatus {
  variant: 'success' | 'warning' | 'danger';
  message: string;
}

type WatchlistSignalTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral';

interface WatchlistSignal {
  label: string;
  value: string;
  tone: WatchlistSignalTone;
  pulse?: boolean;
}

interface WatchlistRowSignals {
  change: WatchlistSignal;
  state: WatchlistSignal;
  nextAction: WatchlistSignal;
}

function buildSignalDescription(
  signals: WatchlistSignal[],
  t: (key: UiTextKey, params?: UiTextParams) => string,
) {
  return signals
    .map((signal) => t('watchlist.signalSummaryItem', { label: signal.label, value: signal.value }))
    .join(t('watchlist.signalSummarySeparator'));
}

interface HomeStockWorkspaceProps {
  activeTab: HomeWorkspaceTab;
  onTabChange: (tab: HomeWorkspaceTab) => void;
  watchlistRows: HomeWatchlistRow[];
  watchlistLoading: boolean;
  watchlistLoaded?: boolean;
  watchlistRefreshFailed?: boolean;
  watchlistQuotes?: WatchlistQuotesState;
  watchlistActioning: boolean;
  watchlistMessage: string | null;
  onAddToWatchlist: (code: string) => Promise<void>;
  onRemoveFromWatchlist: (code: string) => Promise<void>;
  onRefreshWatchlist: () => Promise<void>;
  onAnalyzeWatchlist: (mode: WatchlistAnalyzeMode) => Promise<void>;
  isBatchAnalyzing: boolean;
  batchStatus: BatchStatus | null;
  todayItems: StockBarItem[];
  isLoadingTodayItems: boolean;
  todayLoadError: boolean;
  watchlistAnalyzedTodayCount: number;
  historyItems: StockBarItem[];
  isLoadingHistory: boolean;
  selectedStockCode?: string;
  selectedAssetType?: AssetAwareAssetType | null;
  selectedRecordId?: number;
  onHistoryItemClick: (recordId: number) => void;
  onDeleteStock?: (stockCode: string) => Promise<void> | void;
  isDeleting?: boolean;
  className?: string;
}

function getTaskStatusLabel(task: TaskInfo | undefined, t: (key: UiTextKey, params?: UiTextParams) => string) {
  if (!task) return '';
  if (task.status === 'processing') return t('taskPanel.processing');
  if (task.status === 'pending') return t('taskPanel.pending');
  if (task.status === 'cancel_requested') return t('taskPanel.cancelRequested');
  return task.status;
}

function buildWatchlistRowSignals({
  row,
  canOpenDetail,
  isLatestDetailLoading,
  isLatestDetailUnavailable,
  taskLabel,
  t,
}: {
  row: HomeWatchlistRow;
  canOpenDetail: boolean;
  isLatestDetailLoading: boolean;
  isLatestDetailUnavailable: boolean;
  taskLabel: string;
  t: (key: UiTextKey, params?: UiTextParams) => string;
}): WatchlistRowSignals {
  let change: Omit<WatchlistSignal, 'label'>;
  let state: Omit<WatchlistSignal, 'label'>;
  let nextAction: Omit<WatchlistSignal, 'label'>;

  if (isLatestDetailLoading) {
    change = { value: t('watchlist.changeLoading'), tone: 'info', pulse: true };
    state = { value: t('watchlist.stateLoading'), tone: 'info', pulse: true };
    nextAction = { value: t('watchlist.nextWaitStatus'), tone: 'info', pulse: true };
  } else if (isLatestDetailUnavailable) {
    change = { value: t('watchlist.changeUnknown'), tone: 'warning' };
    state = { value: t('watchlist.stateUnknown'), tone: 'warning' };
    nextAction = { value: t('watchlist.nextRefresh'), tone: 'warning' };
  } else {
    if (row.analyzedToday) {
      change = { value: t('watchlist.changeAnalyzedToday'), tone: 'success' };
      state = { value: t('watchlist.stateAnalyzed'), tone: 'success' };
      nextAction = {
        value: canOpenDetail ? t('watchlist.nextOpenLatest') : t('watchlist.nextRefresh'),
        tone: canOpenDetail ? 'success' : 'warning',
      };
    } else if (row.latestItem) {
      change = { value: t('watchlist.changeHasLatest'), tone: 'info' };
      state = { value: t('watchlist.statePending'), tone: 'warning' };
      nextAction = { value: t('watchlist.nextAnalyze'), tone: 'warning' };
    } else {
      change = { value: t('watchlist.changeNoReport'), tone: 'neutral' };
      state = { value: t('watchlist.statePending'), tone: 'warning' };
      nextAction = { value: t('watchlist.nextAnalyze'), tone: 'warning' };
    }
  }

  if (row.activeTask) {
    state = {
      value: t('watchlist.stateTask', { status: taskLabel }),
      tone: row.activeTask.status === 'processing' ? 'info' : 'neutral',
      pulse: row.activeTask.status === 'processing',
    };
    nextAction = {
      value: t('watchlist.nextWaitTask'),
      tone: row.activeTask.status === 'processing' ? 'info' : 'neutral',
      pulse: row.activeTask.status === 'processing',
    };
  }

  return {
    change: { label: t('watchlist.change'), ...change },
    state: { label: t('watchlist.state'), ...state },
    nextAction: { label: t('watchlist.nextAction'), ...nextAction },
  };
}

function rowHasSelectedIdentity(
  row: HomeWatchlistRow,
  selectedStockCode: string | null | undefined,
  selectedAssetType: AssetAwareAssetType | null | undefined,
): boolean {
  // The registry-derived canonical identity (HomePage) wins: an alias-form raw
  // watchlist code (e.g. `000016.SH`) whose identityKey is `sh000016` must
  // match the canonical selected report without re-parsing the raw alias, and
  // must never fold with the bare `000016` stock row.
  if (row.identityKey) {
    return toAssetAwareCodeKey(selectedStockCode, selectedAssetType) === row.identityKey;
  }
  return areAssetAwareCodesEquivalent(selectedStockCode, selectedAssetType, row.code, row.assetType);
}

const ScoreBadge: React.FC<{ item?: StockBarItem; includeAction?: boolean }> = ({ item, includeAction = true }) => {
  const { t } = useUiLanguage();
  const score = typeof item?.sentimentScore === 'number' ? item.sentimentScore : null;
  if (score === null || !Number.isFinite(score)) {
    return <span className="text-[11px] text-muted-text">{t('common.noData')}</span>;
  }

  const actionLabels = buildDecisionActionLabelMap(t);
  const operationLabel = includeAction ? getDecisionActionLabel(
    item?.action,
    item?.actionLabel,
    item?.operationAdvice,
    t('history.sentiment'),
    actionLabels,
  ) : t('history.sentiment');

  return (
    <Badge
      variant={includeAction ? getDecisionActionTone(item?.action, item?.actionLabel, item?.operationAdvice) : 'default'}
      size="sm"
      className="shrink-0 shadow-none text-[11px] font-semibold leading-none"
    >
      {operationLabel} {score}
    </Badge>
  );
};

const WatchlistBreadth: React.FC<{ counts: Record<QuoteDirection, number>; eligible: number }> = ({ counts, eligible }) => {
  const { language } = useUiLanguage();
  const text = WATCHLIST_LEDGER_TEXT[language];
  const count = counts.up + counts.flat + counts.down;
  if (!count) return null;

  return (
    <figure className={styles.breadth} aria-label={text.breadth}>
      <figcaption className={styles.breadthTitle}>
        <strong>{text.breadth}</strong>
        {count < eligible ? <span>{text.returnsCoverage} {count}/{eligible}</span> : null}
      </figcaption>
      <div className={styles.breadthBar} aria-hidden="true">
        {QUOTE_DIRECTIONS.filter(({ direction }) => counts[direction] > 0).map(({ direction, color }) => (
          <span key={direction} style={{ backgroundColor: color, flex: counts[direction] }} />
        ))}
      </div>
      <div className={styles.breadthLegend}>
        {QUOTE_DIRECTIONS.map(({ direction, Icon }) => (
          <span key={direction}><Icon size={12} aria-hidden="true" />{text[direction]} {counts[direction]}</span>
        ))}
      </div>
    </figure>
  );
};

const WatchlistQuoteLine: React.FC<{
  id: string;
  quote?: DisplayedQuote;
  session: WatchlistSession;
  unavailable: boolean;
  pending: boolean;
}> = ({ id, quote, session, unavailable, pending }) => {
  const { language, t } = useUiLanguage();
  const text = WATCHLIST_LEDGER_TEXT[language];
  const locale = language === 'zh' ? 'zh-CN' : 'en-US';
  if (!hasQuotePrice(quote)) {
    return <span id={id} className={styles.quote}><span className={styles.quoteMeta}>
      {pending ? text.quotePending : session === 'regular' ? t('watchlist.quoteUnavailable') : text.sessionMissing}
    </span></span>;
  }

  const currencyOptions: Intl.NumberFormatOptions = US_INDEX_CODES.has(getUsQuoteKey(quote.stockCode))
    ? {}
    : { style: 'currency', currency: 'USD' };
  const price = new Intl.NumberFormat(locale, {
    ...currencyOptions,
    minimumFractionDigits: 2,
    maximumFractionDigits: 4,
  }).format(quote.currentPrice);
  const change = quote.changePercent;
  const hasChange = typeof change === 'number' && Number.isFinite(change);
  const changeText = hasChange
    ? new Intl.NumberFormat(locale, {
      style: 'percent',
      signDisplay: 'exceptZero',
      minimumFractionDigits: 2,
      maximumFractionDigits: 4,
    }).format(change / 100)
    : null;
  const direction = hasChange ? quoteDirection(change) : null;
  const MovementIcon = direction === 'up' ? ArrowUp : direction === 'down' ? ArrowDown : Minus;
  const isOlderQuote = quote.stale || unavailable;
  const providerTime = formatEasternTime(quote.providerTimestamp, locale);
  const cacheTime = formatEasternTime(quote.fetchedAt, locale);
  const timing = providerTime ? text.providerTime(providerTime) : cacheTime ? text.fetchedTime(cacheTime) : null;
  const quoteSource = [quote.sourceLabel, quote.priceKind === 'bar_close' ? text.fiveMinuteClose : null].filter(Boolean).join(' · ');
  const description = [
    `${t('watchlist.quotePrice')} ${price}`,
    changeText && `${t('watchlist.quoteDayChange')} ${changeText}`,
    direction && text[direction],
    timing, quoteSource,
    isOlderQuote && t('watchlist.quoteOlder'),
  ].filter(Boolean).join(' · ');

  return (
    <span className={styles.quote}>
      <span id={id} className="sr-only">{description}</span>
      <Tooltip className="block min-w-0" content={timing}>
        <span aria-hidden="true" className={styles.price}>{price}</span>
      </Tooltip>
      {direction ? (
        <span aria-hidden="true" className={styles.move} data-direction={direction}>
          <MovementIcon size={12} />
          <span>{changeText}</span>
        </span>
      ) : null}
      {timing ? <time aria-hidden="true" className={isOlderQuote || session !== 'regular' ? styles.quoteMeta : 'sr-only'} dateTime={providerTime ? quote.providerTimestamp ?? undefined : quote.fetchedAt}>{timing}</time> : null}
      {quoteSource ? <span aria-hidden="true" className={styles.quoteMeta}>{quoteSource}</span> : null}
      {isOlderQuote ? <span aria-hidden="true" className={styles.quoteMeta}>{t('watchlist.quoteOlder')}</span> : null}
    </span>
  );
};

const WatchlistRowItem: React.FC<{
  row: HomeWatchlistRow;
  showQuote: boolean;
  quote?: DisplayedQuote;
  session: WatchlistSession;
  quotesPending: boolean;
  quotesUnavailable: boolean;
  onRemove: (code: string) => Promise<void>;
  onOpenDetail: (row: HomeWatchlistRow) => void;
  onOpenChart?: () => void;
  onOpenEarnings?: () => void;
  managing: boolean;
  disabled: boolean;
  selected: boolean;
}> = ({ row, showQuote, quote, session, quotesPending, quotesUnavailable, onRemove, onOpenDetail, onOpenChart, onOpenEarnings, managing, disabled, selected }) => {
  const { t, language } = useUiLanguage();
  const signalDescriptionId = useId();
  const quoteDescriptionId = useId();
  const adviceDescriptionId = useId();
  const taskLabel = getTaskStatusLabel(row.activeTask, t);
  const isLatestDetailLoading = Boolean(row.isTodayStatusLoading);
  const isLatestDetailUnavailable = !isLatestDetailLoading && Boolean(row.isTodayStatusUnknown);
  const item = isLatestDetailLoading || isLatestDetailUnavailable ? undefined : row.latestItem;
  const stockName = row.latestItem?.stockName?.trim() || row.stockName?.trim();
  const savedReport = row.latestItem;
  const adviceText = WATCHLIST_LEDGER_TEXT[language];
  // A null taxonomy value is the report explicitly supplying no usable action.
  // Only the older response shape without that field needs local normalization.
  const savedAction = savedReport?.action === undefined
    ? getLegacyDecisionAction(savedReport?.actionLabel) ?? getLegacyDecisionAction(savedReport?.operationAdvice)
    : savedReport.action;
  const adviceLabel = savedReport
    ? getDecisionActionLabel(savedAction, null, null, adviceText.noAdvice, buildDecisionActionLabelMap(t))
    : null;
  const adviceDescription = adviceLabel
    ? adviceText.savedAdvice(adviceLabel, savedReport?.lastAnalysisTime ? formatDateTime(savedReport.lastAnalysisTime) : null)
    : null;
  const canOpenDetail = typeof item?.id === 'number';
  const signals = buildWatchlistRowSignals({
    row,
    canOpenDetail,
    isLatestDetailLoading,
    isLatestDetailUnavailable,
    taskLabel,
    t,
  });
  const signalDescription = buildSignalDescription([signals.change, signals.state, signals.nextAction], t);
  const displayState = !row.activeTask && !isLatestDetailLoading && !isLatestDetailUnavailable
    ? (row.analyzedToday || !row.latestItem ? signals.change : signals.state)
    : signals.state;

  return (
    <li className={styles.row} data-chart={Boolean(onOpenChart)} data-managing={managing} data-selected={selected} data-testid={`watchlist-row-${row.code}`}>
      <button
        type="button"
        aria-pressed={selected}
        aria-label={canOpenDetail
          ? t('watchlist.openLatestDetailAria', { code: row.code })
          : isLatestDetailLoading
            ? t('watchlist.latestDetailLoadingAria', { code: row.code })
            : isLatestDetailUnavailable
              ? t('watchlist.latestDetailUnavailableAria', { code: row.code })
              : t('watchlist.noLatestDetailAria', { code: row.code })}
        aria-describedby={[signalDescriptionId, showQuote && quoteDescriptionId, adviceDescription && adviceDescriptionId].filter(Boolean).join(' ')}
        className={styles.rowButton}
        onClick={() => onOpenDetail(row)}
      >
        <span id={signalDescriptionId} className="sr-only">{signalDescription}</span>
        <span className="min-w-0">
          <span className={styles.symbolLine}>
            <span className={`${styles.symbol} font-mono`}>{row.code}</span>
            {adviceLabel && adviceDescription ? (
              <>
                <Badge
                  variant={getDecisionActionTone(savedAction)}
                  size="sm"
                  className={styles.adviceBadge}
                  data-previous={!row.analyzedToday}
                  title={adviceDescription}
                >
                  {adviceLabel}
                </Badge>
                <span id={adviceDescriptionId} className="sr-only">{adviceDescription}</span>
              </>
            ) : null}
          </span>
          {stockName && stockName.toUpperCase() !== row.code.toUpperCase() ? (
            <Tooltip className="block min-w-0" content={stockName}>
              <span className={styles.company}>{stockName}</span>
            </Tooltip>
          ) : null}
        </span>
        {showQuote ? (
          <WatchlistQuoteLine id={quoteDescriptionId} quote={quote} session={session} pending={quotesPending} unavailable={quotesUnavailable} />
        ) : null}
        {managing || row.activeTask ? (
          <span className={styles.analysisState}>
            <StatusDot tone={displayState.tone} pulse={displayState.pulse} className="h-1.5 w-1.5" />
            <Tooltip content={item?.lastAnalysisTime ? formatDateTime(item.lastAnalysisTime) : null}>
              <span>{displayState.value}</span>
            </Tooltip>
            {managing && typeof item?.sentimentScore === 'number' ? <ScoreBadge item={item} includeAction={false} /> : null}
          </span>
        ) : null}
      </button>
      {managing || onOpenChart ? (
        <div className={styles.rowActions} data-stock-tools={Boolean(onOpenChart && onOpenEarnings)}>
          {onOpenChart ? (
            <button type="button" className={styles.openChart} onClick={onOpenChart}
              aria-label={adviceText.chartFor(row.code)} aria-haspopup="dialog">
              <ChartCandlestick size={15} aria-hidden="true" />
              <span>{adviceText.chart}</span>
            </button>
          ) : null}
          {onOpenEarnings ? (
            <button type="button" className={styles.openChart} onClick={onOpenEarnings}
              aria-label={adviceText.earningsFor(row.code)} aria-haspopup="dialog">
              <FileChartColumn size={15} aria-hidden="true" />
              <span>{adviceText.earnings}</span>
            </button>
          ) : null}
          {managing ? (
            <button
              type="button"
              className={`${styles.remove} grid h-11 w-11 place-items-center rounded-md hover:bg-hover disabled:cursor-not-allowed disabled:opacity-60`}
              disabled={disabled}
              aria-label={t('watchlist.removeAria', { code: row.code })}
              onClick={() => void onRemove(row.code)}
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          ) : null}
        </div>
      ) : null}
    </li>
  );
};

const TodayItem: React.FC<{ item: StockBarItem; onClick: (recordId: number) => void }> = ({ item, onClick }) => {
  const stockName = item.stockName || item.stockCode;

  return (
    <button
      type="button"
      className="home-subpanel grid w-full min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 px-3 py-2.5 text-left"
      onClick={() => onClick(item.id)}
    >
      <div className="min-w-0">
        <span className="block truncate text-sm font-semibold text-foreground">
          {truncateStockName(stockName)}
        </span>
        <span className="mt-1 block truncate font-mono text-[11px] text-secondary-text">
          {item.stockCode}
        </span>
      </div>
      <ScoreBadge item={item} />
    </button>
  );
};

export const HomeStockWorkspace: React.FC<HomeStockWorkspaceProps> = ({
  activeTab,
  onTabChange,
  watchlistRows,
  watchlistLoading,
  watchlistLoaded = true,
  watchlistRefreshFailed = false,
  watchlistQuotes,
  watchlistActioning,
  watchlistMessage,
  onAddToWatchlist,
  onRemoveFromWatchlist,
  onRefreshWatchlist,
  onAnalyzeWatchlist,
  isBatchAnalyzing,
  batchStatus,
  todayItems,
  isLoadingTodayItems,
  todayLoadError,
  watchlistAnalyzedTodayCount,
  historyItems,
  isLoadingHistory,
  selectedStockCode,
  selectedAssetType,
  selectedRecordId,
  onHistoryItemClick,
  onDeleteStock,
  isDeleting = false,
  className = '',
}) => {
  const { language, t } = useUiLanguage();
  const ledgerText = WATCHLIST_LEDGER_TEXT[language];
  const [draftCode, setDraftCode] = useState('');
  const [session, setSession] = useState<WatchlistSession>('regular');
  const [chart, setChart] = useState<{ code: string; name?: string } | null>(null);
  const [earnings, setEarnings] = useState<{ code: string; name?: string } | null>(null);
  const [sort, setSort] = useState(readWatchlistSort);
  const [manageOpen, setManageOpen] = useState(false);
  const [scheduleOpen, setScheduleOpen] = useState(false);
  const controlsId = useId();
  const addPlaceholder = t('watchlist.addPlaceholder', {
    symbol: import.meta.env.VITE_DSA_DEFAULT_MARKET === 'us' ? 'AAPL' : '600519',
  });
  const quoteKeys = useMemo(() => (
    getUsWatchlistQuoteKeys(watchlistRows.map((row) => row.code))
  ), [watchlistRows]);
  const hasUsQuotes = quoteKeys.length > 0;
  const earningsStockCodes = useMemo(() => watchlistRows.flatMap((row) => {
    const code = getUsQuoteKey(row.code);
    return code && row.assetType !== 'index' && !US_INDEX_CODES.has(code) ? [code] : [];
  }), [watchlistRows]);
  const standaloneQuotes = useWatchlistQuotes(!watchlistQuotes && activeTab === 'watchlist' && hasUsQuotes && !watchlistLoading, quoteKeys.join(','));
  const quotesState = watchlistQuotes ?? standaloneQuotes;
  const quotesPending = !quotesState.snapshot && !quotesState.isError;
  const quotesByCode = useMemo(
    () => sessionQuotes(quotesState.snapshot, session, ledgerText.delayed), [quotesState.snapshot, session, ledgerText.delayed],
  );
  const sessionDate = quotesState.snapshot?.sessionDate;
  const sortedRows = useMemo(
    () => sortWatchlistRows(watchlistRows, sort, quotesByCode),
    [watchlistRows, sort, quotesByCode],
  );
  const quoteUpdatedTime = formatEasternTime(session === 'regular' ? quotesState.snapshot?.updatedAt : null, language === 'zh' ? 'zh-CN' : 'en-US');
  const nextQuoteRefreshTime = !quotesState.isError
    ? formatEasternTime(quotesState.snapshot?.nextRefreshAt, language === 'zh' ? 'zh-CN' : 'en-US')
    : null;
  const quoteMarketLabel: Record<'open' | 'closed' | 'unknown', UiTextKey> = {
    open: 'watchlist.quotesMarketOpen',
    closed: 'watchlist.quotesMarketClosed',
    unknown: 'watchlist.quotesMarketUnknown',
  };
  const quoteMarketState = quotesState.isError
    ? t('watchlist.quotesLoadError')
    : t(quotesState.snapshot ? quoteMarketLabel[quotesState.snapshot.marketState] : 'watchlist.quotesLoading');
  const quoteCoverage = quoteKeys.filter((key) => hasQuotePrice(quotesByCode.get(key))).length;
  const breadth = getWatchlistBreadth(quoteKeys, quotesByCode);
  // PR #2312: the notice carries the *triggering row's own* identity
  // (code + assetType). Reusing the candidate row's assetType for the notice
  // code would let an index row and a same-code stock row cross-match (e.g.
  // notice code ``000016.SH`` classified with the stock row's asset type folds
  // to stock ``000016`` and attaches to the wrong row).
  const [workspaceNotice, setWorkspaceNotice] = useState<{ code: string; assetType: AssetAwareAssetType } | null>(null);
  const pendingWatchlistCount = watchlistRows.filter(isWatchlistRowPendingAnalysis).length;
  const isTodayStatusUnavailable = watchlistRows.some((row) => row.isTodayStatusLoading || row.isTodayStatusUnknown);
  const topTodayItem = todayItems[0];
  const managedEmpty = watchlistLoaded && !watchlistLoading && watchlistRows.length === 0;
  const showManage = manageOpen || managedEmpty;
  const initialLoadFailed = !watchlistLoaded && !watchlistLoading && watchlistRefreshFailed;
  const tabs: Array<{ key: HomeWorkspaceTab; label: string }> = [
    { key: 'history', label: t('watchlist.tabHistory') },
    { key: 'watchlist', label: t('watchlist.tabWatchlist') },
    { key: 'today', label: t('watchlist.tabToday') },
  ];

  const statusClassName = useMemo(() => {
    if (!batchStatus) return '';
    if (batchStatus.variant === 'danger') return 'border-danger/30 bg-danger/10 text-danger';
    if (batchStatus.variant === 'warning') return 'border-warning/30 bg-warning/10 text-warning';
    return 'border-success/30 bg-success/10 text-success';
  }, [batchStatus]);

  const visibleWorkspaceNotice = useMemo(() => {
    if (!workspaceNotice) return null;
    const row = watchlistRows.find(
      (item) => areAssetAwareCodesEquivalent(item.code, item.assetType, workspaceNotice.code, workspaceNotice.assetType),
    );
    if (!row) return null;
    if (row.isTodayStatusLoading) {
      return { message: t('watchlist.latestDetailLoading') };
    }
    if (row.isTodayStatusUnknown) {
      return { message: t('watchlist.latestDetailUnavailable') };
    }
    if (row.latestItem) return null;
    return { message: t('watchlist.noLatestDetail') };
  }, [t, watchlistRows, workspaceNotice]);

  const handleAddSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    const code = draftCode.trim();
    if (!code) return;
    setWorkspaceNotice(null);
    void onAddToWatchlist(code).then(() => setDraftCode(''));
  };

  const handleWatchlistRowOpen = (row: HomeWatchlistRow) => {
    if (row.isTodayStatusLoading || row.isTodayStatusUnknown) {
      setWorkspaceNotice({ code: row.code, assetType: row.assetType ?? 'stock' });
      return;
    }
    const recordId = row.latestItem?.id;
    if (typeof recordId === 'number') {
      setWorkspaceNotice(null);
      onHistoryItemClick(recordId);
      return;
    }
    setWorkspaceNotice({ code: row.code, assetType: row.assetType ?? 'stock' });
  };

  const handleRefresh = () => {
    setWorkspaceNotice(null);
    void onRefreshWatchlist();
    if (hasUsQuotes) quotesState.refresh();
  };

  const renderTabs = (
    <div className="grid grid-cols-3 gap-1 rounded-xl border border-subtle bg-base/40 p-1">
      {tabs.map((tab) => {
        const selected = activeTab === tab.key;
        return (
          <button
            key={tab.key}
            type="button"
            aria-pressed={selected}
            className={`h-8 rounded-lg px-2 text-xs font-medium transition-colors ${
              selected ? 'bg-primary/15 text-primary shadow-inner' : 'text-secondary-text hover:bg-hover hover:text-foreground'
            }`}
            onClick={() => {
              setWorkspaceNotice(null);
              onTabChange(tab.key);
            }}
          >
            {tab.label}
          </button>
        );
      })}
    </div>
  );

  if (activeTab === 'history') {
    return (
      <div
        data-testid="home-stock-workspace"
        className={`home-stock-scroll-shell flex min-h-0 flex-1 flex-col gap-2 ${className}`}
      >
        {renderTabs}
        <StockBar
          items={historyItems}
          isLoading={isLoadingHistory}
          selectedStockCode={selectedStockCode}
          selectedRecordId={selectedRecordId}
          onItemClick={onHistoryItemClick}
          onDeleteStock={onDeleteStock}
          isDeleting={isDeleting}
          className="flex-1"
        />
      </div>
    );
  }

  return (
    <aside
      data-testid="home-stock-workspace"
      className={`${activeTab === 'watchlist' ? styles.workspace : 'glass-card home-stock-scroll-shell'} flex min-h-0 flex-1 flex-col ${className}`}
    >
      <div className={`space-y-2.5 ${activeTab === 'watchlist' ? styles.toolbar : 'border-b border-subtle px-3 py-3 sm:px-4'}`}>
        {activeTab !== 'watchlist' ? renderTabs : null}

        {activeTab === 'watchlist' ? (
          <>
            <DashboardPanelHeader
              className="mb-0 flex-wrap gap-y-0"
              headingClassName="shrink-0 whitespace-nowrap"
              title={t('watchlist.title')}
              titleClassName="text-xl font-semibold leading-tight sm:text-2xl"
              actions={(
                <div className="flex flex-wrap items-center justify-end">
                  <button
                    type="button"
                    className="min-h-11 rounded-md px-2 text-xs font-medium text-secondary-text hover:bg-hover hover:text-foreground"
                    onClick={() => { setWorkspaceNotice(null); onTabChange('history'); }}
                  >
                    {ledgerText.historyBySymbol}
                  </button>
                  {!managedEmpty && watchlistLoaded && !watchlistLoading ? (
                    <button
                      type="button"
                      className={`${styles.refresh} min-h-11 rounded-md px-2 text-xs font-medium text-secondary-text hover:bg-hover`}
                      aria-expanded={showManage}
                      aria-controls={controlsId}
                      onClick={() => setManageOpen((visible) => !visible)}
                    >
                      {ledgerText.manage}
                    </button>
                  ) : null}
                  <Tooltip content={t('watchlist.refresh')}>
                    <button
                      type="button"
                      className={`${styles.refresh} grid h-11 w-11 place-items-center rounded-md text-secondary-text hover:bg-hover disabled:opacity-60`}
                      disabled={watchlistLoading}
                      onClick={handleRefresh}
                      aria-label={t('watchlist.refreshAria')}
                    >
                      <RefreshCw className="h-4 w-4" aria-hidden="true" />
                    </button>
                  </Tooltip>
                </div>
              )}
            />
            {watchlistLoaded && watchlistRefreshFailed ? (
              <p role="status" className="text-xs text-secondary-text">{ledgerText.refreshFailed}</p>
            ) : null}
            {hasUsQuotes && !watchlistLoading ? (
              <>
                <div className={styles.marketSummary} role="status">
                  <div className={styles.coverage}>
                    <span className={styles.marketState}>
                      <StatusDot tone={!quotesState.isError && quotesState.snapshot?.marketState === 'open' ? 'success' : 'neutral'} className="h-1.5 w-1.5" />
                      <span>{t('watchlist.quotesTitle')} · <span>{session === 'regular' ? quoteMarketState : ledgerText.sessions[session]}</span></span>
                    </span>
                    {quoteUpdatedTime ? <span>{t('watchlist.quotesUpdated', { time: quoteUpdatedTime })}</span> : null}
                    {quotesState.snapshot ? <span>{ledgerText.coverage} {quoteCoverage}/{quoteKeys.length}</span> : null}
                  </div>
                </div>
                {!quotesState.isError ? <WatchlistBreadth counts={breadth} eligible={quoteKeys.length} /> : null}
              </>
            ) : null}
            {watchlistLoaded && !watchlistLoading && watchlistRows.length > 0 ? (
              <div role="group" aria-label={t('watchlist.batchActions')} className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
                <Button
                  type="button"
                  size="sm"
                  variant="home-action-ai"
                  className="h-auto min-h-11 px-2 py-1.5 text-xs sm:px-3"
                  disabled={isBatchAnalyzing}
                  isLoading={isBatchAnalyzing}
                  loadingText={t('watchlist.submitting')}
                  onClick={() => void onAnalyzeWatchlist('all')}
                >
                  <Play className="h-4 w-4 shrink-0" aria-hidden="true" />
                  {t('watchlist.analyzeAll')}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  aria-label={t('watchlist.analyzePendingAria')}
                  className="h-auto min-h-11 px-2 py-1.5 text-xs sm:px-3"
                  disabled={pendingWatchlistCount === 0 || isTodayStatusUnavailable || isBatchAnalyzing}
                  onClick={() => void onAnalyzeWatchlist('pending')}
                >
                  <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
                  <span>{t('watchlist.analyzePending')}{pendingWatchlistCount > 0 ? ` (${pendingWatchlistCount})` : ''}</span>
                </Button>
              </div>
            ) : null}
            <div id={controlsId} hidden={!showManage}>
              <form className="grid max-w-md grid-cols-[minmax(0,1fr)_auto] gap-2" onSubmit={handleAddSubmit}>
                <Input
                  value={draftCode}
                  onChange={(event) => setDraftCode(event.target.value)}
                  placeholder={addPlaceholder}
                  className="h-11 rounded-md px-3 text-xs"
                  disabled={watchlistActioning}
                  aria-label={addPlaceholder}
                />
                <Button
                  type="submit"
                  size="sm"
                  variant="secondary"
                  className="h-11 w-11 px-0"
                  disabled={!draftCode.trim() || watchlistActioning}
                  isLoading={watchlistActioning}
                  aria-label={t('watchlist.add')}
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                </Button>
              </form>
              {watchlistRows.length ? (
                <p className="mt-2 flex flex-wrap gap-x-3 text-xs text-secondary-text">
                  <span>{t('watchlist.todayCoverage')} {watchlistAnalyzedTodayCount}/{watchlistRows.length}</span>
                  <span>{t('watchlist.pendingToday')} {pendingWatchlistCount}</span>
                </p>
              ) : null}
            </div>
            <div role="status" className={batchStatus ? `rounded-xl border px-3 py-2 text-xs ${statusClassName}` : 'sr-only'}>
              {batchStatus?.message}
            </div>
            {watchlistMessage ? (
              <div className="rounded-xl border border-subtle bg-base/35 px-3 py-2 text-xs text-secondary-text">
                {watchlistMessage}
              </div>
            ) : null}
            {visibleWorkspaceNotice ? (
              <InlineAlert
                variant="warning"
                message={visibleWorkspaceNotice.message}
                className="rounded-xl px-3 py-2 text-xs shadow-none"
              />
            ) : null}
          </>
        ) : (
          <>
            <DashboardPanelHeader
              className="mb-0"
              title={t('watchlist.todayTitle')}
              titleClassName="text-sm font-medium"
              leading={<CalendarDays className="h-4 w-4 text-cyan" aria-hidden="true" />}
              actions={<span className="text-[11px] text-muted-text">{t('common.itemsCount', { count: todayItems.length })}</span>}
            />
            <div className="flex flex-wrap gap-1.5">
              <Badge variant="default" className="gap-1 shadow-none text-[11px]">
                {t('watchlist.watchlistCoverage')} {watchlistAnalyzedTodayCount}/{watchlistRows.length}
              </Badge>
              <Badge variant="default" className="gap-1 shadow-none text-[11px]">
                {t('watchlist.topScore')} {topTodayItem?.sentimentScore ?? '-'}
              </Badge>
            </div>
          </>
        )}
      </div>

      {activeTab === 'watchlist' ? (
        watchlistLoading ? (
          <DashboardStateBlock loading compact title={t('watchlist.loading')} />
        ) : initialLoadFailed ? (
          <DashboardStateBlock compact title={ledgerText.loadFailed} action={(
            <Button type="button" size="sm" variant="secondary" className="min-h-11" onClick={handleRefresh}>
              {t('common.retry')}
            </Button>
          )} />
        ) : watchlistRows.length === 0 ? (
          <DashboardStateBlock
            compact
            title={t('watchlist.emptyTitle')}
            description={t('watchlist.emptyDescription')}
          />
        ) : (
          <div className={styles.ledger}>
            <div className={styles.ledgerControls}>
              {hasUsQuotes ? (
                <div role="group" aria-label={ledgerText.session} className={styles.sessionTabs}>
                  {SESSION_OPTIONS.map((value) => (
                    <button key={value} type="button" aria-pressed={session === value}
                      onClick={() => setSession(value)}>{ledgerText.sessions[value]}</button>
                  ))}
                </div>
              ) : null}
              <label className={styles.sortControl}>
                {ledgerText.sortBy}
                <select
                  value={sort}
                  onChange={(event) => {
                    const next = WATCHLIST_SORTS.find((option) => option === event.target.value);
                    if (next) {
                      setSort(next);
                      saveWatchlistSort(next);
                    }
                  }}
                >
                  {WATCHLIST_SORTS.map((option) => (
                    <option key={option} value={option}>{ledgerText.sortOptions[option]}</option>
                  ))}
                </select>
              </label>
            </div>
            {hasUsQuotes && session !== 'regular' ? (
              <p className={styles.sessionInfo}>
                {sessionDate ? <time dateTime={sessionDate}>{sessionDate} ET · </time> : null}
                {session === 'pre' ? ledgerText.preChange : ledgerText.postChange}
              </p>
            ) : null}
            <div
              className={styles.ledgerScroll}
              data-testid="home-stock-workspace-scroll"
              role="region"
              tabIndex={0}
              aria-label={ledgerText.scrollRegion}
            >
              <div className={styles.columnHeader} data-chart={hasUsQuotes} data-managing={showManage} aria-hidden="true">
                <div className={styles.columnHeaderMain}>
                  <span>{ledgerText.security}</span>
                  <span className="text-right">{hasUsQuotes ? (session === 'regular' ? ledgerText.quote : ledgerText.sessionQuote) : ''}</span>
                  {showManage ? <span className={styles.analysisHeading}>{ledgerText.analysis}</span> : null}
                </div>
              </div>
              <ul aria-label={t('watchlist.title')}>
                {sortedRows.map((row) => {
                  const quoteKey = getUsQuoteKey(row.code);
                  const hasStockTools = Boolean(quoteKey && row.assetType !== 'index' && !US_INDEX_CODES.has(quoteKey));
                  const instrument = { code: row.code, name: row.latestItem?.stockName ?? row.stockName };
                  return <WatchlistRowItem
                    key={row.code}
                    row={row}
                    showQuote={Boolean(quoteKey)}
                    quote={quotesByCode.get(quoteKey)}
                    session={session}
                    onOpenChart={hasStockTools ? () => setChart(instrument) : undefined}
                    onOpenEarnings={hasStockTools ? () => setEarnings(instrument) : undefined}
                    quotesPending={quotesPending}
                    quotesUnavailable={quotesState.isError}
                    onRemove={async (code) => {
                      setWorkspaceNotice(null);
                      await onRemoveFromWatchlist(code);
                    }}
                    onOpenDetail={handleWatchlistRowOpen}
                    managing={showManage}
                    disabled={watchlistActioning}
                    selected={
                      (typeof selectedRecordId === 'number' && selectedRecordId === row.latestItem?.id)
                      || (
                        Boolean(selectedStockCode)
                        && (
                          rowHasSelectedIdentity(row, selectedStockCode, selectedAssetType)
                          || areAssetAwareCodesEquivalent(selectedStockCode ?? '', selectedAssetType, row.latestItem?.stockCode ?? '', row.latestItem?.assetType)
                        )
                      )
                    }
                  />;
                })}
              </ul>
            </div>
            {hasUsQuotes ? (
              <details className="px-3 text-xs text-secondary-text" open={scheduleOpen}
                onToggle={(event) => setScheduleOpen(event.currentTarget.open)}>
                <summary className="min-h-11 cursor-pointer py-3 font-medium focus-visible:outline-2 focus-visible:outline-primary">
                  {ledgerText.schedule}
                </summary>
                <div className={`${styles.coverage} mb-2`}>
                  {nextQuoteRefreshTime ? <span>{t('watchlist.quotesNextRefresh', { time: nextQuoteRefreshTime })}</span> : null}
                  {nextQuoteRefreshTime ? <span>{ledgerText.regularSession}</span> : null}
                </div>
                {quotesState.snapshot?.hourlyAnalysisEnabled ? <p className="mb-2">{ledgerText.reportSchedule}</p> : null}
                {typeof quotesState.snapshot?.afterCloseReviewDelayMinutes === 'number' ? (
                  <p className="mb-2">{ledgerText.marketReviewSchedule(quotesState.snapshot.afterCloseReviewDelayMinutes)}</p>
                ) : null}
                {scheduleOpen ? <EarningsCalendar stockCodes={earningsStockCodes} compact /> : null}
              </details>
            ) : null}
          </div>
        )
      ) : (
        <ScrollArea
          viewportClassName="px-3 py-3 sm:px-4 overscroll-y-contain touch-pan-y"
          className="min-h-0 flex-1"
          testId="home-stock-workspace-scroll"
        >
          {isLoadingTodayItems ? (
            <DashboardStateBlock loading compact title={t('watchlist.loading')} />
          ) : todayLoadError ? (
            <DashboardStateBlock
              compact
              title={t('watchlist.todayLoadErrorTitle')}
              description={t('watchlist.todayLoadErrorDescription')}
            />
          ) : todayItems.length === 0 ? (
            <DashboardStateBlock
              compact
              title={t('watchlist.todayEmptyTitle')}
              description={t('watchlist.todayEmptyDescription')}
            />
          ) : (
            <div className="space-y-2">
              <div className="flex items-center gap-2 text-[11px] text-muted-text">
                <ArrowDownWideNarrow className="h-3.5 w-3.5" aria-hidden="true" />
                {t('watchlist.todaySortHint')}
              </div>
              {todayItems.map((item) => (
                <TodayItem key={`${item.stockCode}-${item.id}`} item={item} onClick={onHistoryItemClick} />
              ))}
            </div>
          )}
        </ScrollArea>
      )}
      {chart ? (
        <WatchlistSessionChart key={chart.code} stockCode={chart.code} stockName={chart.name} onClose={() => setChart(null)} />
      ) : null}
      {earnings ? (
        <StockEarningsHistoryDrawer scope={{ stockCode: earnings.code }} stockName={earnings.name} onClose={() => setEarnings(null)} />
      ) : null}
    </aside>
  );
};

export default HomeStockWorkspace;
