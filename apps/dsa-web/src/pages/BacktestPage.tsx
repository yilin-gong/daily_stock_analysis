import type React from 'react';
import { useState, useEffect, useCallback, useRef } from 'react';
import { Check, Minus, X } from 'lucide-react';
import { backtestApi } from '../api/backtest';
import type { ParsedApiError } from '../api/error';
import { getParsedApiError } from '../api/error';
import { ApiErrorAlert, Card, Badge, EmptyState, Pagination, StatusDot, Tooltip } from '../components/common';
import { BacktestCohortComparison } from '../components/backtest/BacktestCohortComparison';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { formatUiText, type UiLanguage } from '../i18n/uiText';
import {
  BACKTEST_DIRECTION_EXPECTED_LABELS,
  BACKTEST_MOVEMENT_LABELS,
  BACKTEST_OUTCOME_LABELS,
  BACKTEST_PHASE_FILTER_OPTIONS,
  BACKTEST_PHASE_LABELS,
  BACKTEST_STATUS_LABELS,
  BACKTEST_TEXT,
} from '../locales/featureText';
import type {
  BacktestResultItem,
  BacktestRunResponse,
  PerformanceMetrics,
  BacktestPhaseFilter,
} from '../types/backtest';
import { buildDecisionActionLabelMap, getDecisionActionLabel } from '../utils/decisionAction';
import { getMarketPhaseSummaryLabel } from '../utils/marketPhase';

const BACKTEST_INPUT_CLASS =
  'input-surface input-focus-glow h-11 w-full rounded-xl border bg-transparent px-4 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';
const BACKTEST_COMPACT_INPUT_CLASS =
  'input-surface input-focus-glow h-10 rounded-xl border bg-transparent px-3 py-2 text-xs transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';
const PAGE_SIZE = 20;
type BacktestText = (typeof BACKTEST_TEXT)[UiLanguage];
type BacktestFilters = {
  code?: string;
  evalWindowDays?: number;
  analysisDateFrom?: string;
  analysisDateTo?: string;
  analysisPhase?: BacktestPhaseFilter;
};
type BacktestRunMode = 'standard' | 'nextDay';
type BacktestInputIssue = 'invalidEvalWindow' | 'invalidDate' | 'invalidDateRange';

// ============ Helpers ============

function pct(value?: number | null): string {
  if (value == null) return '--';
  return `${value.toFixed(1)}%`;
}

function phaseLabel(row: BacktestResultItem, language: UiLanguage): string {
  const label = getMarketPhaseSummaryLabel(row.marketPhaseSummary, language);
  if (label) {
    return label
      .replace('市场阶段: ', '')
      .replace('市场阶段：', '')
      .replace('Market phase: ', '');
  }
  return (row.marketPhase ? BACKTEST_PHASE_LABELS[language][row.marketPhase] : undefined) || row.marketPhase || '--';
}

function normalizeBacktestCode(value: string): string | undefined {
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  return trimmed.toUpperCase();
}

function parseEvalWindowDays(value: string): number | undefined {
  const days = Number(value);
  return Number.isInteger(days) && days >= 1 && days <= 120 ? days : undefined;
}

function isValidDateInput(value: string): boolean {
  if (!value) return true;
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000-')) return false;
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

function labelFromMap(value: string | null | undefined, labels: Record<string, string>): string {
  if (!value) return '--';
  return labels[value] ?? value;
}

function outcomeBadge(outcome: string | undefined, language: UiLanguage) {
  const labels = BACKTEST_OUTCOME_LABELS[language];
  if (!outcome) return <Badge variant="default">--</Badge>;
  switch (outcome) {
    case 'win':
      return <Badge variant="success" glow>{labels.win}</Badge>;
    case 'loss':
      return <Badge variant="danger" glow>{labels.loss}</Badge>;
    case 'neutral':
      return <Badge variant="warning">{labels.neutral}</Badge>;
    default:
      return <Badge variant="default">{outcome}</Badge>;
  }
}

function statusBadge(status: string, language: UiLanguage) {
  const labels = BACKTEST_STATUS_LABELS[language];
  switch (status) {
    case 'completed':
      return <Badge variant="success">{labels.completed}</Badge>;
    case 'insufficient':
    case 'insufficient_data':
      return <Badge variant="warning">{labels.insufficient}</Badge>;
    case 'error':
      return <Badge variant="danger">{labels.error}</Badge>;
    default:
      return <Badge variant="default">{status}</Badge>;
  }
}

function actualMovementBadge(movement: string | null | undefined, language: UiLanguage) {
  const labels = BACKTEST_MOVEMENT_LABELS[language];
  switch (movement) {
    case 'up':
      return <Badge variant="success">{labels.up}</Badge>;
    case 'down':
      return <Badge variant="danger">{labels.down}</Badge>;
    case 'flat':
      return <Badge variant="warning">{labels.flat}</Badge>;
    default:
      return <Badge variant="default">--</Badge>;
  }
}

function boolIcon(value: boolean | null | undefined, text: BacktestText) {
  if (value === true) {
    return (
      <span
        className="backtest-status-chip backtest-status-chip-success"
        aria-label={text.yes}
      >
        <StatusDot tone="success" className="backtest-status-chip-dot" />
        <Check className="h-3.5 w-3.5" />
      </span>
    );
  }

  if (value === false) {
    return (
      <span
        className="backtest-status-chip backtest-status-chip-danger"
        aria-label={text.no}
      >
        <StatusDot tone="danger" className="backtest-status-chip-dot" />
        <X className="h-3.5 w-3.5" />
      </span>
    );
  }

  return (
    <span
      className="backtest-status-chip backtest-status-chip-neutral"
      aria-label={text.unknown}
    >
      <StatusDot tone="neutral" className="backtest-status-chip-dot" />
      <Minus className="h-3.5 w-3.5" />
    </span>
  );
}

// ============ Metric Row ============

const MetricRow: React.FC<{ label: string; value: string; accent?: boolean }> = ({ label, value, accent }) => (
  <div className="backtest-metric-row">
    <span className="label">{label}</span>
    <span className={`value ${accent ? 'accent' : ''}`}>{value}</span>
  </div>
);

function phaseBreakdownText(metrics: PerformanceMetrics, language: UiLanguage): string | null {
  const breakdown = metrics.diagnostics?.phaseBreakdown;
  if (!breakdown || typeof breakdown !== 'object') return null;
  const item = breakdown as Record<string, unknown>;
  const phaseLabels = BACKTEST_PHASE_LABELS[language];
  const parts = [
    [phaseLabels.premarket, item.premarket],
    [phaseLabels.intraday, item.intraday],
    [phaseLabels.postmarket, item.postmarket],
    [phaseLabels.unknown, item.unknown],
  ]
    .map(([label, value]) => `${label} ${Number(value || 0)}`)
    .join(' / ');
  return parts;
}

// ============ Performance Card ============

const PerformanceCard: React.FC<{ metrics: PerformanceMetrics; title: string; language: UiLanguage }> = ({ metrics, title, language }) => {
  const text = BACKTEST_TEXT[language];
  const phaseText = phaseBreakdownText(metrics, language);
  const risk = metrics.diagnostics?.sampleRisk;
  return (
    <Card variant="gradient" padding="md" className="animate-fade-in">
      <div className="mb-3">
        <span className="label-uppercase">{title}</span>
        <span className="ml-2 text-xs text-muted-text">{formatUiText(text.dayWindow, { days: metrics.evalWindowDays })}</span>
      </div>
      <MetricRow label={text.directionAccuracy} value={pct(metrics.directionAccuracyPct)} accent />
      <MetricRow label={text.winRate} value={pct(metrics.winRatePct)} accent />
      <MetricRow label={text.avgSimulatedReturn} value={pct(metrics.avgSimulatedReturnPct)} />
      <MetricRow label={text.avgStockReturn} value={pct(metrics.avgStockReturnPct)} />
      {risk && (
        <details className="my-2 text-sm">
          <summary className="w-fit cursor-pointer py-2">{text.sampleRisk}</summary>
          <MetricRow label={text.usableReturns} value={String(risk.sampleCount)} />
          <MetricRow label={text.sampleDrawdown} value={pct(risk.maxDrawdownPct)} />
          <MetricRow label={text.sampleSharpe} value={risk.sharpePerSample?.toFixed(2) ?? '--'} />
          <p className="py-2 text-xs text-secondary-text">{text.sampleRiskBasis}</p>
        </details>
      )}
      <MetricRow label={text.stopLossTriggerRate} value={pct(metrics.stopLossTriggerRate)} />
      <MetricRow label={text.takeProfitTriggerRate} value={pct(metrics.takeProfitTriggerRate)} />
      <MetricRow label={text.avgDaysToFirstHit} value={metrics.avgDaysToFirstHit != null ? metrics.avgDaysToFirstHit.toFixed(1) : '--'} />
      <div className="backtest-metric-footer">
        <span className="text-xs text-muted-text">{text.evaluationCount}</span>
        <span className="text-xs text-secondary-text font-mono">
          {Number(metrics.completedCount)} / {Number(metrics.totalEvaluations)}
        </span>
      </div>
      <div className="flex items-center justify-between">
        <span className="text-xs text-muted-text">{text.outcomeSummary}</span>
        <span className="text-xs font-mono">
          <span className="text-success">{metrics.winCount}</span>
          {' / '}
          <span className="text-danger">{metrics.lossCount}</span>
          {' / '}
          <span className="text-warning">{metrics.neutralCount}</span>
        </span>
      </div>
      {phaseText ? (
        <div className="mt-3 border-t border-border/70 pt-2 text-xs text-muted-text">
          {formatUiText(text.phaseDistribution, { text: phaseText })}
        </div>
      ) : null}
    </Card>
  );
};

// ============ Run Summary ============

const RunSummary: React.FC<{ data: BacktestRunResponse; language: UiLanguage }> = ({ data, language }) => {
  const text = BACKTEST_TEXT[language];
  const { waitingForTradingDays, unusableAnchorOrCalendar } = data;
  const hasDailyBarClassification = waitingForTradingDays != null || unusableAnchorOrCalendar != null;
  const reason = data.diagnostics?.emptyReason;
  const message = reason && Object.hasOwn(text.runReasons, reason)
    && (reason !== 'insufficient_daily_data' || hasDailyBarClassification)
    ? text.runReasons[reason]
    : data.message;
  return (
  <div className="backtest-summary animate-fade-in" role="status">
    <span className="label">{text.processed} <span className="value">{data.processed}</span></span>
    <span className="label">{text.saved} <span className="value primary">{data.saved}</span></span>
    <span className="label">{text.completed} <span className="value success">{data.completed}</span></span>
    <span className="label">{hasDailyBarClassification ? text.missingDailyBars : text.insufficient} <span className="value warning">{data.insufficient}</span></span>
    {waitingForTradingDays != null && waitingForTradingDays > 0 && (
      <span className="label">{text.waitingForSessions} <span className="value warning">{waitingForTradingDays}</span></span>
    )}
    {unusableAnchorOrCalendar != null && unusableAnchorOrCalendar > 0 && (
      <span className="label">{text.unusableAnchorOrCalendar} <span className="value warning">{unusableAnchorOrCalendar}</span></span>
    )}
    {data.errors > 0 && (
      <span className="label">{text.errors} <span className="value danger">{data.errors}</span></span>
    )}
    {message && (
      <span className="label message">{message}</span>
    )}
  </div>
  );
};

// ============ Main Page ============

const BacktestPage: React.FC = () => {
  const { language, t } = useUiLanguage();
  const text = BACKTEST_TEXT[language];
  const phaseFilterOptions = BACKTEST_PHASE_FILTER_OPTIONS[language];
  const actionLabels = buildDecisionActionLabelMap(t);

  // Set page title
  useEffect(() => {
    document.title = text.documentTitle;
  }, [text.documentTitle]);

  // Input state
  const [codeFilter, setCodeFilter] = useState('');
  const [analysisDateFrom, setAnalysisDateFrom] = useState('');
  const [analysisDateTo, setAnalysisDateTo] = useState('');
  const [phaseFilter, setPhaseFilter] = useState<BacktestPhaseFilter>('all');
  const [evalDays, setEvalDays] = useState('');
  const [forceRerun, setForceRerun] = useState(false);
  const [runningMode, setRunningMode] = useState<BacktestRunMode | null>(null);
  const [inputIssue, setInputIssue] = useState<BacktestInputIssue | null>(null);
  const [runResult, setRunResult] = useState<BacktestRunResponse | null>(null);
  const [runError, setRunError] = useState<ParsedApiError | null>(null);
  const [appliedFilters, setAppliedFilters] = useState<BacktestFilters>({});
  const runInFlight = useRef(false);
  const lastRunFilters = useRef<BacktestFilters>({});
  const mounted = useRef(false);
  const evalWindowInput = useRef<HTMLInputElement>(null);
  const startDateInput = useRef<HTMLInputElement>(null);
  const endDateInput = useRef<HTMLInputElement>(null);
  const isRunning = runningMode !== null;

  // Results state
  const [results, setResults] = useState<BacktestResultItem[]>([]);
  const [totalResults, setTotalResults] = useState(0);
  const [currentPage, setCurrentPage] = useState(1);
  const [isLoadingResults, setIsLoadingResults] = useState(true);
  const [resultsError, setResultsError] = useState<ParsedApiError | null>(null);
  const resultsRequestRef = useRef(0);

  // Performance state
  const [overallPerf, setOverallPerf] = useState<PerformanceMetrics | null>(null);
  const [stockPerf, setStockPerf] = useState<PerformanceMetrics | null>(null);
  const [isLoadingPerf, setIsLoadingPerf] = useState(true);
  const [performanceError, setPerformanceError] = useState<ParsedApiError | null>(null);
  const performanceRequestRef = useRef(0);
  const isNextDayValidation = appliedFilters.evalWindowDays === 1;
  const draftFilters: BacktestFilters = {
    code: normalizeBacktestCode(codeFilter),
    evalWindowDays: parseEvalWindowDays(evalDays),
    analysisDateFrom: analysisDateFrom || undefined,
    analysisDateTo: analysisDateTo || undefined,
    analysisPhase: phaseFilter === 'all' ? undefined : phaseFilter,
  };
  const phaseLabelForFilter = phaseFilterOptions.find((option) => option.value === appliedFilters.analysisPhase)?.label;
  const hasDateOrPhaseFilter = Boolean(appliedFilters.analysisDateFrom || appliedFilters.analysisDateTo || appliedFilters.analysisPhase);
  const windowLabel = appliedFilters.evalWindowDays
    ? formatUiText(text.dayWindow, { days: appliedFilters.evalWindowDays })
    : hasDateOrPhaseFilter ? text.inferredWindow : text.allWindows;
  const filterDescription = [
    appliedFilters.code ? formatUiText(text.filteredStock, { code: appliedFilters.code }) : text.allStocks,
    windowLabel,
    phaseLabelForFilter,
    appliedFilters.analysisDateFrom && formatUiText(text.fromDate, { date: appliedFilters.analysisDateFrom }),
    appliedFilters.analysisDateTo && formatUiText(text.toDate, { date: appliedFilters.analysisDateTo }),
  ].filter(Boolean).join(' · ');
  const hasAppliedFilters = Object.values(appliedFilters).some(Boolean);
  const invalidDates = inputIssue === 'invalidDate' || inputIssue === 'invalidDateRange';
  const cohortMetrics = appliedFilters.code ? stockPerf : overallPerf;

  const fetchResults = useCallback(async (filters: BacktestFilters, page = 1) => {
    const requestId = ++resultsRequestRef.current;
    setCurrentPage(page);
    setIsLoadingResults(true);
    setResultsError(null);
    try {
      const response = await backtestApi.getResults({ ...filters, page, limit: PAGE_SIZE });
      if (requestId !== resultsRequestRef.current) return;
      setResults(response.items);
      setTotalResults(response.total);
      setCurrentPage(response.page);
    } catch (err) {
      if (requestId === resultsRequestRef.current) setResultsError(getParsedApiError(err));
    } finally {
      if (requestId === resultsRequestRef.current) setIsLoadingResults(false);
    }
  }, []);

  const fetchPerformance = useCallback(async ({ code, ...filters }: BacktestFilters) => {
    const requestId = ++performanceRequestRef.current;
    setIsLoadingPerf(true);
    setPerformanceError(null);
    const [overall, stock] = await Promise.allSettled([
      backtestApi.getOverallPerformance(filters),
      code ? backtestApi.getStockPerformance(code, filters) : Promise.resolve(null),
    ]);
    if (requestId !== performanceRequestRef.current) return;

    const summary = overall.status === 'fulfilled' ? overall.value : null;
    setOverallPerf(summary);
    setStockPerf(stock.status === 'fulfilled' ? stock.value : null);
    const failure = [overall, stock].find((result) => result.status === 'rejected');
    if (failure) setPerformanceError(getParsedApiError(failure.reason));
    setIsLoadingPerf(false);
  }, []);

  useEffect(() => {
    mounted.current = true;
    void fetchResults({});
    void fetchPerformance({});
    return () => {
      mounted.current = false;
      resultsRequestRef.current += 1;
      performanceRequestRef.current += 1;
    };
  }, [fetchPerformance, fetchResults]);

  const applyFilters = (filters: BacktestFilters) => {
    setAppliedFilters(filters);
    void fetchResults(filters);
    void fetchPerformance(filters);
  };

  const validateInput = (useDraftWindow: boolean): boolean => {
    if (!isValidDateInput(analysisDateFrom) || !isValidDateInput(analysisDateTo)
      || startDateInput.current?.validity.badInput || endDateInput.current?.validity.badInput) {
      setInputIssue('invalidDate');
      return false;
    }
    if (analysisDateFrom && analysisDateTo && analysisDateFrom > analysisDateTo) {
      setInputIssue('invalidDateRange');
      return false;
    }
    if (useDraftWindow && ((evalDays.trim() && draftFilters.evalWindowDays == null)
      || evalWindowInput.current?.validity.badInput)) {
      setInputIssue('invalidEvalWindow');
      return false;
    }
    setInputIssue(null);
    return true;
  };

  const handleRun = async (mode: BacktestRunMode) => {
    if (runInFlight.current || !validateInput(mode === 'standard')) return;
    runInFlight.current = true;
    setRunningMode(mode);
    setRunResult(null);
    setRunError(null);
    try {
      const { analysisPhase, ...runFilters } = draftFilters;
      const evalWindowDays = mode === 'nextDay' ? 1 : runFilters.evalWindowDays;
      const force = mode === 'standard' && forceRerun;
      lastRunFilters.current = { ...runFilters, evalWindowDays, analysisPhase };
      const response = await backtestApi.run({
        ...runFilters,
        evalWindowDays,
        ...(force ? { force: true, minAgeDays: 0 } : {}),
      });
      if (!mounted.current) return;
      setRunResult(response);
      const effectiveEvalWindowDays = response.appliedEvalWindowDays ?? evalWindowDays;
      if (effectiveEvalWindowDays != null) {
        setEvalDays(String(effectiveEvalWindowDays));
      }
      applyFilters({ ...runFilters, evalWindowDays: effectiveEvalWindowDays, analysisPhase });
    } catch (err) {
      if (!mounted.current) return;
      const error = getParsedApiError(err);
      setRunError(error.category === 'upstream_timeout' || error.status === 504
        ? { ...error, category: 'upstream_timeout', title: text.timedOutRunTitle, message: text.timedOutRun }
        : error);
    } finally {
      runInFlight.current = false;
      if (mounted.current) setRunningMode(null);
    }
  };

  const handleFilter = () => {
    if (runInFlight.current || !validateInput(true)) return;
    setRunResult(null);
    setRunError(null);
    applyFilters(draftFilters);
  };

  const clearFilters = () => {
    setCodeFilter('');
    setAnalysisDateFrom('');
    setAnalysisDateTo('');
    setEvalDays('');
    setPhaseFilter('all');
    setInputIssue(null);
    setRunResult(null);
    setRunError(null);
    applyFilters({});
  };

  const totalPages = Math.ceil(totalResults / PAGE_SIZE);
  const handlePageChange = (page: number) => {
    void fetchResults(appliedFilters, page);
  };

  return (
    <div className="mx-auto flex min-h-full max-w-[1440px] flex-col px-2 py-2 sm:px-4">
      {/* Header */}
      <header className="flex-shrink-0 border-b border-border/75 px-3 py-3 sm:px-4">
        <h1 className="mb-3 text-xl font-semibold tracking-tight text-foreground">{t('layout.route.backtest.title')}</h1>
        <form
          className="grid max-w-5xl grid-cols-2 gap-2 sm:flex sm:flex-wrap sm:items-end"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            if (!isLoadingResults && !isRunning) handleFilter();
          }}
        >
          <label className="col-span-2 grid min-w-0 gap-1 sm:flex-[1_1_220px]">
            <span className="text-xs text-secondary-text">{text.stock}</span>
            <input
              type="text"
              value={codeFilter}
              onChange={(e) => setCodeFilter(e.target.value.toUpperCase())}
              placeholder={text.codePlaceholder}
              disabled={isRunning}
              className={BACKTEST_INPUT_CLASS}
            />
          </label>
          <label className="grid min-w-0 gap-1 sm:w-24">
            <span className="text-xs text-secondary-text">{text.evalWindow}</span>
            <input
              ref={evalWindowInput}
              type="number"
              min={1}
              max={120}
              value={evalDays}
              onChange={(e) => { setEvalDays(e.target.value); setInputIssue(null); }}
              placeholder={text.evalWindowDefault}
              aria-invalid={inputIssue === 'invalidEvalWindow'}
              aria-describedby={inputIssue === 'invalidEvalWindow' ? 'backtest-input-error' : undefined}
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} min-h-11 w-full text-center tabular-nums`}
            />
          </label>
          <label className="grid min-w-0 gap-1 sm:w-28">
            <span className="text-xs text-secondary-text">{text.resultPhase}</span>
            <select
              value={phaseFilter}
              onChange={(e) => setPhaseFilter(e.target.value as BacktestPhaseFilter)}
              aria-describedby={phaseFilter !== 'all' ? 'backtest-phase-hint' : undefined}
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} min-h-11 w-full`}
            >
              {phaseFilterOptions.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <label className="grid min-w-0 gap-1 sm:w-40">
            <span className="text-xs text-secondary-text">{text.startDate}</span>
            <input
              ref={startDateInput}
              type="date"
              aria-label={text.startDateAria}
              value={analysisDateFrom}
              onChange={(e) => { setAnalysisDateFrom(e.target.value); setInputIssue(null); }}
              aria-invalid={invalidDates}
              aria-describedby={invalidDates ? 'backtest-input-error' : undefined}
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} min-h-11 w-full min-w-0 text-center tabular-nums`}
            />
          </label>
          <label className="grid min-w-0 gap-1 sm:w-40">
            <span className="text-xs text-secondary-text">{text.endDate}</span>
            <input
              ref={endDateInput}
              type="date"
              aria-label={text.endDateAria}
              value={analysisDateTo}
              onChange={(e) => { setAnalysisDateTo(e.target.value); setInputIssue(null); }}
              aria-invalid={invalidDates}
              aria-describedby={invalidDates ? 'backtest-input-error' : undefined}
              disabled={isRunning}
              className={`${BACKTEST_COMPACT_INPUT_CLASS} min-h-11 w-full min-w-0 text-center tabular-nums`}
            />
          </label>
          <button
            type="button"
            onClick={() => void handleRun('nextDay')}
            disabled={isRunning}
            className={`backtest-force-btn min-h-11 justify-center ${isNextDayValidation ? 'active' : ''}`}
          >
            <span className="dot" aria-hidden="true" />
            {runningMode === 'nextDay' ? text.runningNextDay : text.oneDayValidation}
          </button>
          <button
            type="button"
            onClick={() => setForceRerun(!forceRerun)}
            disabled={isRunning}
            aria-pressed={forceRerun}
            aria-describedby={forceRerun ? 'backtest-force-hint' : undefined}
            className={`backtest-force-btn min-h-11 justify-center ${forceRerun ? 'active' : ''}`}
          >
            <span className="dot" aria-hidden="true" />
            {text.forceRerun}
          </button>
          <button
            type="submit"
            disabled={isLoadingResults || isRunning}
            className="btn-secondary flex min-h-11 items-center justify-center gap-1.5 whitespace-nowrap"
          >
            {text.filter}
          </button>
          <button
            type="button"
            onClick={() => void handleRun('standard')}
            disabled={isRunning}
            className="btn-primary flex min-h-11 items-center justify-center gap-1.5 whitespace-nowrap"
          >
            {runningMode === 'standard' ? (
              <>
                <svg className="w-3.5 h-3.5 animate-spin" fill="none" viewBox="0 0 24 24" aria-hidden="true">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
                </svg>
                {text.running}
              </>
            ) : (
              text.runBacktest
            )}
          </button>
        </form>
        {inputIssue && (
          <p id="backtest-input-error" role="alert" className="mt-2 text-sm text-danger">{text[inputIssue]}</p>
        )}
        {runResult && (
          <div className="mt-2 max-w-4xl">
            <RunSummary data={runResult} language={language} />
          </div>
        )}
        {runError && (
          <ApiErrorAlert
            error={runError}
            className="mt-2 max-w-4xl"
            actionLabel={runError.category === 'upstream_timeout' ? text.refreshResults : undefined}
            onAction={runError.category === 'upstream_timeout' ? () => applyFilters(lastRunFilters.current) : undefined}
          />
        )}
        <p className="mt-2 text-xs text-muted-text">
          {isNextDayValidation
            ? text.oneDayModeDescription
            : text.windowModeDescription}
        </p>
        {phaseFilter !== 'all' && <p id="backtest-phase-hint" className="mt-1 text-xs text-muted-text">{text.resultPhaseDescription}</p>}
        {hasDateOrPhaseFilter && !appliedFilters.evalWindowDays && (
          <p className="mt-1 text-xs text-muted-text">{text.inferredWindowHint}</p>
        )}
        {forceRerun && <p id="backtest-force-hint" className="mt-1 text-xs text-muted-text">{text.forceHint}</p>}
        <details className="mt-2 text-xs text-muted-text">
          <summary className="w-fit cursor-pointer">{text.fillRulesLabel}</summary>
          <p className="mt-1">{text.fillRules}</p>
        </details>
      </header>

      {/* Main content */}
      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden p-3 lg:flex-row">
        {/* Left sidebar - Performance */}
        <div className="flex flex-col gap-3 lg:w-60 lg:flex-shrink-0 lg:overflow-y-auto">
          {performanceError ? (
            <ApiErrorAlert
              error={performanceError}
              actionLabel={t('common.retry')}
              onAction={() => void fetchPerformance(appliedFilters)}
            />
          ) : null}
          {isLoadingPerf ? (
            <div className="flex items-center justify-center gap-2 py-8" role="status">
              <div className="backtest-spinner sm" aria-hidden="true" />
              <span className="text-sm text-secondary-text">{text.loadingMetrics}</span>
            </div>
          ) : overallPerf ? (
            <PerformanceCard metrics={overallPerf} title={text.overallPerformance} language={language} />
          ) : !performanceError ? (
            <EmptyState
              title={text.noMetricsTitle}
              description={text.noMetricsDescription}
              className="h-full min-h-[12rem] border-dashed bg-card/45 shadow-none"
            />
          ) : null}

          {!isLoadingPerf && stockPerf && (
            <PerformanceCard metrics={stockPerf} title={stockPerf.code || appliedFilters.code || text.stock} language={language} />
          )}
          {!isLoadingPerf && overallPerf && appliedFilters.code && !stockPerf && !performanceError && (
            <p className="text-sm text-secondary-text">{formatUiText(text.stockNoMetrics, { code: appliedFilters.code })}</p>
          )}
        </div>

        {/* Right content - Results table */}
        <section className="min-h-0 min-w-0 flex-1 overflow-y-auto">
          {!isLoadingPerf && cohortMetrics ? <BacktestCohortComparison metrics={cohortMetrics} language={language} /> : null}
          {isLoadingResults ? (
            <div className="flex flex-col items-center justify-center h-64" role="status">
              <div className="backtest-spinner md" aria-hidden="true" />
              <p className="mt-3 text-secondary-text text-sm">{text.loadingResults}</p>
            </div>
          ) : resultsError ? (
            <ApiErrorAlert
              error={resultsError}
              actionLabel={t('common.retry')}
              onAction={() => void fetchResults(appliedFilters, currentPage)}
            />
          ) : results.length === 0 ? (
            <EmptyState
              title={hasAppliedFilters ? text.filteredResultsEmptyTitle : text.noResultsTitle}
              description={hasAppliedFilters
                ? formatUiText(text.filteredResultsEmptyDescription, { filters: filterDescription })
                : text.noResultsDescription}
              className="backtest-empty-state border-dashed"
              action={hasAppliedFilters && (
                <button type="button" className="btn-secondary min-h-11" onClick={clearFilters} disabled={isRunning}>
                  {text.clearFilters}
                </button>
              )}
              icon={(
                <svg className="h-6 w-6" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
                </svg>
              )}
            />
          ) : (
            <div className="animate-fade-in">
              <div className="backtest-table-toolbar">
                <div className="backtest-table-toolbar-meta">
                  <span id="backtest-results-title" className="label-uppercase">{isNextDayValidation ? text.nextDayValidation : text.resultSet}</span>
                  <span className="text-xs text-secondary-text">
                    {filterDescription}
                  </span>
                </div>
                <span className="backtest-table-scroll-hint">{text.scrollHint}</span>
              </div>
              <div
                className="backtest-table-wrapper focus-visible:outline-2 focus-visible:outline-cyan"
                role="region"
                aria-labelledby="backtest-results-title"
                tabIndex={0}
              >
                <table className="backtest-table min-w-[1020px] w-full text-sm">
                  <thead className="backtest-table-head">
                    <tr className="text-left">
                      <th scope="col" className="backtest-table-head-cell">{text.stock}</th>
                      <th scope="col" className="backtest-table-head-cell">{text.analysisDate}</th>
                      <th scope="col" className="backtest-table-head-cell">{text.phase}</th>
                      <th scope="col" className="backtest-table-head-cell">{text.reportPrediction}</th>
                      <th scope="col" className="backtest-table-head-cell">{text.adviceBasis}</th>
                      <th scope="col" className="backtest-table-head-cell">
                        {isNextDayValidation ? text.actualPerformance : text.windowReturn}
                      </th>
                      <th scope="col" className="backtest-table-head-cell">
                        {isNextDayValidation ? text.accuracy : text.directionMatch}
                      </th>
                      <th scope="col" className="backtest-table-head-cell">{text.result}</th>
                      <th scope="col" className="backtest-table-head-cell">{text.status}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {results.map((row) => {
                      const actionLabel = getDecisionActionLabel(row.action, row.actionLabel, null, null, actionLabels);
                      const forecast = row.trendPrediction?.trim();
                      const advice = row.operationAdvice?.trim();
                      const ruleDirection = row.directionExpected === 'flat'
                        ? advice ? text.ruleFlat : text.ruleDirectionUnverified
                        : row.directionExpected ? labelFromMap(row.directionExpected, BACKTEST_DIRECTION_EXPECTED_LABELS[language]) : '';

                      return (
                        <tr
                          key={`${row.analysisHistoryId}:${row.evalWindowDays}:${row.engineVersion}`}
                          className="backtest-table-row"
                        >
                          <td className="backtest-table-cell backtest-table-code">
                            <div className="flex flex-col">
                              <span>{row.code}</span>
                              <span className="text-xs text-muted-text">{row.stockName || '--'}</span>
                            </div>
                          </td>
                          <td className="backtest-table-cell text-secondary-text">
                            {row.analysisDate || '--'}
                            {!appliedFilters.evalWindowDays && (
                              <span className="block text-xs text-muted-text">{formatUiText(text.dayWindow, { days: row.evalWindowDays })}</span>
                            )}
                          </td>
                          <td className="backtest-table-cell text-secondary-text">{phaseLabel(row, language)}</td>
                          <td className="backtest-table-cell max-w-[220px] text-foreground">
                            {forecast ? <>
                              <Tooltip content={forecast} focusable><span className="block truncate">{forecast}</span></Tooltip>
                              <span className="mt-1 block text-xs text-secondary-text">{text.predictionSourceUnrecorded}</span>
                            </> : <span className="text-secondary-text">{text.predictionUnrecorded}</span>}
                          </td>
                          <td className="backtest-table-cell max-w-[220px] text-foreground">
                            {advice ? <Tooltip content={advice} focusable><span className="block truncate">{advice}</span></Tooltip>
                              : <span className="text-secondary-text">{text.adviceUnrecorded}</span>}
                            {actionLabel && actionLabel !== advice ? (
                              <span className="mt-1 flex flex-wrap gap-x-1 text-xs text-secondary-text">
                                <span>{text.recordedAction}</span><span>{actionLabel}</span>
                              </span>
                            ) : null}
                          </td>
                          <td className="backtest-table-cell">
                            <div className="flex items-center gap-2">
                              {actualMovementBadge(row.actualMovement, language)}
                              <span className={
                                row.actualReturnPct != null
                                  ? row.actualReturnPct > 0 ? 'text-success' : row.actualReturnPct < 0 ? 'text-danger' : 'text-secondary-text'
                                  : 'text-muted-text'
                              }>
                                {pct(row.actualReturnPct)}
                              </span>
                            </div>
                          </td>
                          <td className="backtest-table-cell">
                            <span className="flex items-center gap-2">
                              {boolIcon(row.directionCorrect, text)}
                              <span className="text-muted-text">
                                {ruleDirection}
                              </span>
                            </span>
                          </td>
                          <td className="backtest-table-cell">{outcomeBadge(row.outcome, language)}</td>
                          <td className="backtest-table-cell">
                            {statusBadge(row.evalStatus, language)}
                            {row.simulatedExitReason === 'unverified_target_price_basis' && (
                              <span className="mt-1 block text-xs text-secondary-text">{text.targetReplayUnknownBasis}</span>
                            )}
                            {row.simulatedExitReason === 'unverified_target_price_data' && (
                              <span className="mt-1 block text-xs text-secondary-text">{text.targetReplayMissingBars}</span>
                            )}
                            {row.simulatedExitReason === 'invalid_targets' && (
                              <span className="mt-1 block text-xs text-secondary-text">{text.targetReplayInvalid}</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {/* Pagination */}
              <div className="mt-4">
                <Pagination
                  currentPage={currentPage}
                  totalPages={totalPages}
                  onPageChange={handlePageChange}
                />
              </div>

              <p className="text-xs text-muted-text text-center mt-2">
                {formatUiText(text.totalPage, { total: totalResults, page: currentPage, pages: Math.max(totalPages, 1) })}
              </p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
};

export default BacktestPage;
