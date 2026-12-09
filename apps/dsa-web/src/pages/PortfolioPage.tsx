import type React from 'react';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, FileChartColumn, Layers3, ShieldCheck } from 'lucide-react';
import { decisionSignalsApi } from '../api/decisionSignals';
import { portfolioApi } from '../api/portfolio';
import type { ParsedApiError } from '../api/error';
import { getParsedApiError } from '../api/error';
import { ApiErrorAlert, Card, Badge, ConfirmDialog, EmptyState, InlineAlert, StatusDot, Tooltip } from '../components/common';
import { PortfolioSignalSummary } from '../components/decision-signals/DecisionSignalDisplay';
import { EarningsCalendar } from '../components/earnings/EarningsCalendar';
import { StockEarningsHistoryDrawer } from '../components/earnings/StockEarningsHistory';
import { STOCK_EARNINGS_TEXT } from '../components/earnings/stockEarningsText';
import { StockMarketStructureButton } from '../components/report/StockMarketStructure';
import { PortfolioSectorDailyPnl } from '../components/portfolio/PortfolioSectorDailyPnl';
import { ReportMarkdownDrawer } from '../components/report/ReportMarkdownDrawer';
import { getUsQuoteKey, US_INDEX_CODES } from '../components/watchlist/watchlistRowState';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { formatUiText } from '../i18n/uiText';
import { PORTFOLIO_TEXT } from '../locales/featureText';
import type { FxRefreshFeedback } from '../utils/portfolioFormat';
import {
  buildFxRefreshFeedback,
  formatBrokerLabel,
  formatCashDirectionLabel,
  formatCorporateActionLabel,
  formatMoney,
  formatPct,
  formatPositionMoney,
  formatPositionPrice,
  formatSideLabel,
  formatSignedPct,
  getCsvCommitVariant,
  getCsvParseVariant,
  getFxRefreshFeedbackVariant,
  getPositionPriceLabel,
  getTodayIso,
  hasPositionPrice,
} from '../utils/portfolioFormat';
import type {
  DecisionSignalItem,
  DecisionSignalMarket,
} from '../types/decisionSignals';
import type {
  PortfolioAccountItem,
  PortfolioCashDirection,
  PortfolioCashLedgerListItem,
  PortfolioCorporateActionListItem,
  PortfolioCorporateActionType,
  PortfolioCostMethod,
  PortfolioDrawdownUnavailableReason,
  PortfolioImportBrokerItem,
  PortfolioImportCommitResponse,
  PortfolioImportParseResponse,
  PortfolioPositionItem,
  PortfolioRiskResponse,
  PortfolioSectorConcentrationItem,
  PortfolioSide,
  PortfolioSnapshotResponse,
  PortfolioTradeListItem,
} from '../types/portfolio';
import { areStockCodesEquivalent, normalizeStockCode } from '../utils/stockCode';
import { parseDecisionSignalDate } from '../utils/decisionSignalTime';
import { buildDecisionActionLabelMap, getDecisionActionLabel } from '../utils/decisionAction';

const UNCLASSIFIED_SECTOR = 'UNCLASSIFIED';
const DEFAULT_PAGE_SIZE = 20;
const PORTFOLIO_SIGNAL_LOOKUP_CONCURRENCY = 6;
const SECTOR_PNL_RETRY_DELAYS = [1500, 4000];
const FALLBACK_BROKERS: PortfolioImportBrokerItem[] = [
  { broker: 'huatai', aliases: [], displayName: '华泰' },
  { broker: 'citic', aliases: ['zhongxin'], displayName: '中信' },
  { broker: 'cmb', aliases: ['cmbchina', 'zhaoshang'], displayName: '招商' },
];

type AccountOption = 'all' | number;
type EventType = 'trade' | 'cash' | 'corporate';

type FlatPosition = PortfolioPositionItem & {
  accountId: number;
  accountName: string;
};

type PortfolioSignalLookup = {
  key: string;
  stockCode: string;
  market?: DecisionSignalMarket;
};

type PortfolioSignalLookupResult = {
  item?: DecisionSignalItem;
  error: string | null;
};

type PortfolioSignalBatch = {
  lookups: PortfolioSignalLookup[];
  refreshKey: number;
  results: ReadonlyMap<string, PortfolioSignalLookupResult>;
};

type PortfolioPageLanguage = 'zh' | 'en';

const PORTFOLIO_LIMITATION_LABELS: Record<string, Record<PortfolioPageLanguage, string>> = {
  quote_coverage_partial: { zh: '部分持仓缺少价格', en: 'Some positions have no quote' },
  quotes_stale: { zh: '部分持仓使用历史行情', en: 'Some positions use historical quotes' },
  fx_rates_missing: { zh: '部分货币缺少汇率', en: 'Some exchange rates are missing' },
  realtime_quote_best_effort: {
    zh: '实时行情为尽力获取',
    en: 'Realtime quotes are best-effort',
  },
  fx_and_cost_basis_partial: {
    zh: '汇率与成本基础为部分口径',
    en: 'FX and cost basis are partial',
  },
  sector_and_risk_metrics_limited: {
    zh: '行业与风险指标覆盖有限',
    en: 'Sector and risk metrics are limited',
  },
};

type PendingDelete = { eventType: EventType; id: number; accountId: number; message: string };

type EventListView = { key: string; status: 'loading' | 'ready' } | { key: string; status: 'error'; error: ParsedApiError };

type PendingAccountDelete = {
  accountId: number;
  accountName: string;
};

type FxRefreshContext = {
  viewKey: string;
  requestId: number;
};

const PORTFOLIO_INPUT_CLASS =
  'input-surface input-focus-glow h-11 w-full rounded-xl border bg-transparent px-4 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';
const PORTFOLIO_SELECT_CLASS = `${PORTFOLIO_INPUT_CLASS} appearance-none pr-10`;
const PORTFOLIO_FILE_PICKER_CLASS =
  'input-surface input-focus-glow flex h-11 w-full cursor-pointer items-center justify-center rounded-xl border bg-transparent px-4 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60';
const PORTFOLIO_RISK_DASHBOARD_TEXT = {
  zh: {
    title: '风险与暴露看板',
    riskFlags: '风险旗标',
    marketExposure: '市场暴露',
    currencyExposure: '币种暴露',
    noExposure: '暂无暴露数据',
    exposureUnavailable: '暴露不可用',
    concentration: '个股集中',
    sector: '行业集中',
    drawdown: '回撤',
    stopLoss: '止损',
    aiSignal: 'AI 信号',
    priceQuality: '价格质量',
    quoteCoverage: '行情覆盖',
    quoteCoverageDetail: '当前报价 {fresh}/{total} · 历史报价 {historical} · 缺价 {missing} · 纳入估值 {valued}/{total}',
    snapshotDate: '持仓日期 {date}',
    partialHistoricalValue: '部分历史估值',
    partialMarketValue: '部分持仓市值',
    estimatedMarketValue: '估算市值',
    partialEquity: '已估值权益',
    estimatedEquity: '估算权益',
    partialCash: '可折算现金',
    estimatedCash: '估算现金',
    rowFxUnavailable: '缺少汇率',
    fxUnavailable: '缺少汇率，无法折算的金额未计入。',
    fxEstimated: '部分金额使用历史汇率。',
    nonLocalSector: '部分市场暂不支持行业分类。',
    sectorCoverage: '已分类 {classified}/{total} 个标的 · 未分类 {unclassified} 个',
    sectorValueCoverage: '已分类标的占已估值市值 {pct}',
    sectorUnsupported: '{count} 个标的暂无行业数据支持',
    sectorPending: '{count} 个标的待查询',
    sectorFailed: '{count} 个标的分类查询失败',
    sectorSources: '分类来源 {sources}',
    sectorPartialLeader: '已分类行业中权重最高：{sector}',
    sectorPortfolioWeight: '占组合市值 {pct}',
    sectorPortfolioBasis: '组合市值占比',
    sectorPartialPositionChart: '行业覆盖与个股集中度',
    concentrationTitle: '组合集中度',
    concentrationLoading: '正在加载集中度',
    concentrationSnapshotFailed: '无法读取持仓估值',
    concentrationRiskFailed: '风险数据未加载',
    concentrationRetryRisk: '重试风险数据',
    concentrationEmpty: '当前范围暂无持仓',
    concentrationIncomplete: '估值覆盖不足，暂无法计算集中度',
    concentrationValuationCoverage: '已纳入估值 {valued}/{total} 项持仓',
    concentrationMissingQuotes: '{count} 项持仓缺少报价',
    concentrationStaleQuotes: '{count} 项持仓使用过期报价',
    concentrationMissingFx: '部分金额缺少汇率',
    concentrationStaleFx: '部分金额使用过期汇率',
    concentrationUnavailable: '集中度数据不可用',
    concentrationRanking: '按组合市值占比排名，最多显示前六项',
    estimated: '估算',
    partialAssessment: '部分评估',
    partialAvailable: '部分可用',
    stopLossCoverage: '已评估 {evaluated} 条，无法评估 {unavailable} 条',
    showPositionDetails: '展开财务明细',
    hidePositionDetails: '收起财务明细',
    active: '需处理',
    stable: '正常',
    unavailable: '不可用',
    maxDrawdown: '最大回撤',
    drawdownPoints: '权益样本 {count} 天',
    drawdownDateRange: '{first} 至 {latest}',
    drawdownMissingPriceDates: '因历史价格不足跳过 {count} 天',
    drawdownMissingFxDates: '因缺少历史汇率跳过 {count} 天',
    drawdownReasons: {
      no_history: '评估窗口内暂无带日期的权益快照。',
      insufficient_points: '至少需要两天有效权益快照。',
      missing_prices: '历史价格覆盖不足，暂无法计算回撤。',
      missing_fx: '缺少历史汇率，暂无法折算组合权益。',
      stale_fx: '权益快照含过期汇率，暂无法计算回撤。',
      nonpositive_equity: '资金流调整后的权益基数不足，暂无法计算回撤。',
    } satisfies Record<PortfolioDrawdownUnavailableReason, string>,
    topPosition: 'Top1',
    topSector: 'Top1',
    triggered: '触发',
    near: '接近',
    missingPrice: '缺价',
    stalePrice: '过期价',
    positions: '持仓',
    snapshotUnavailable: '持仓快照不可用',
    snapshotUnavailableDescription: '无法确认持仓数量或估值，请刷新重试。',
  },
  en: {
    title: 'Risk and exposure dashboard',
    riskFlags: 'Risk flags',
    marketExposure: 'Market exposure',
    currencyExposure: 'Currency exposure',
    noExposure: 'No exposure data',
    exposureUnavailable: 'Exposure unavailable',
    concentration: 'Position concentration',
    sector: 'Sector concentration',
    drawdown: 'Drawdown',
    stopLoss: 'Stop loss',
    aiSignal: 'AI signals',
    priceQuality: 'Price quality',
    quoteCoverage: 'Quote coverage',
    quoteCoverageDetail: 'Current quotes {fresh}/{total} · Historical quotes {historical} · Missing quotes {missing} · Included in valuation {valued}/{total}',
    snapshotDate: 'Holdings date {date}',
    partialHistoricalValue: 'Partial historical valuation',
    partialMarketValue: 'Partial market value',
    estimatedMarketValue: 'Estimated market value',
    partialEquity: 'Equity with available valuation',
    estimatedEquity: 'Estimated equity',
    partialCash: 'Cash with available FX',
    estimatedCash: 'Estimated cash',
    rowFxUnavailable: 'Missing FX rate',
    fxUnavailable: 'Amounts without an exchange rate are excluded.',
    fxEstimated: 'Some amounts use historical exchange rates.',
    nonLocalSector: 'Sector classification is unavailable in some markets.',
    sectorCoverage: '{classified}/{total} symbols classified · {unclassified} unclassified',
    sectorValueCoverage: 'Classified holdings: {pct} of valued holdings',
    sectorUnsupported: '{count} symbols lack provider sector coverage',
    sectorPending: '{count} symbols pending lookup',
    sectorFailed: 'Sector lookup failed for {count} symbols',
    sectorSources: 'Classification sources: {sources}',
    sectorPartialLeader: 'Largest classified sector: {sector}',
    sectorPortfolioWeight: '{pct} of portfolio market value',
    sectorPortfolioBasis: 'Share of portfolio market value',
    sectorPartialPositionChart: 'Sector coverage and position concentration',
    concentrationTitle: 'Portfolio concentration',
    concentrationLoading: 'Loading concentration',
    concentrationSnapshotFailed: 'Holdings valuation could not be loaded',
    concentrationRiskFailed: 'Risk data could not be loaded',
    concentrationRetryRisk: 'Retry risk data',
    concentrationEmpty: 'No holdings in this view',
    concentrationIncomplete: 'Concentration unavailable because valuation is incomplete',
    concentrationValuationCoverage: '{valued}/{total} positions included in valuation',
    concentrationMissingQuotes: 'Missing quotes for {count} positions',
    concentrationStaleQuotes: 'Stale quotes for {count} positions',
    concentrationMissingFx: 'Some values lack an exchange rate',
    concentrationStaleFx: 'Some values use stale exchange rates',
    concentrationUnavailable: 'Concentration data unavailable',
    concentrationRanking: 'Up to six entries ranked by share of portfolio market value',
    estimated: 'Estimate',
    partialAssessment: 'Partial assessment',
    partialAvailable: 'Partially available',
    stopLossCoverage: 'Evaluated {evaluated} · unavailable {unavailable}',
    showPositionDetails: 'Show financial details',
    hidePositionDetails: 'Hide financial details',
    active: 'Needs action',
    stable: 'Normal',
    unavailable: 'Unavailable',
    maxDrawdown: 'Max drawdown',
    drawdownPoints: 'Equity sample dates: {count}',
    drawdownDateRange: '{first} through {latest}',
    drawdownMissingPriceDates: 'Skipped {count} days for missing historical prices',
    drawdownMissingFxDates: 'Skipped {count} days for missing historical FX rates',
    drawdownReasons: {
      no_history: 'No dated equity snapshots in the evaluation window.',
      insufficient_points: 'Drawdown needs at least two valid daily equity snapshots.',
      missing_prices: 'Historical price coverage is insufficient to calculate drawdown.',
      missing_fx: 'Missing historical FX prevents conversion of portfolio equity.',
      stale_fx: 'Equity snapshots contain stale FX rates. Drawdown is unavailable.',
      nonpositive_equity: 'Cash-flow-adjusted equity is insufficient to calculate drawdown.',
    } satisfies Record<PortfolioDrawdownUnavailableReason, string>,
    topPosition: 'Top1',
    topSector: 'Top1',
    triggered: 'Triggered',
    near: 'Near',
    missingPrice: 'Missing price',
    stalePrice: 'Stale price',
    positions: 'Positions',
    snapshotUnavailable: 'Portfolio snapshot unavailable',
    snapshotUnavailableDescription: 'Holdings and valuation are unknown. Refresh to try again.',
  },
} as const;

type RiskDashboardText = typeof PORTFOLIO_RISK_DASHBOARD_TEXT[PortfolioPageLanguage];
type PortfolioRiskFlagTone = 'success' | 'warning' | 'danger' | 'neutral';

type PortfolioRiskFlag = {
  key: string;
  label: string;
  value: string;
  detail: string;
  tone: PortfolioRiskFlagTone;
  estimated?: boolean;
  partiallyEvaluated?: boolean;
  partiallyAvailable?: boolean;
  metricScope?: string;
};

type PortfolioRiskAvailability = {
  concentration: boolean;
  sectorConcentration: boolean;
  partialSectorLeader: PortfolioSectorConcentrationItem | null;
  drawdown: boolean;
  stopLoss: boolean;
  decisionSignalRisk: boolean;
};

type PortfolioExposureRow = {
  key: string;
  label: string;
  value: number;
  weightPct: number;
  count: number;
};

function getSignalTime(item: DecisionSignalItem): number {
  return parseDecisionSignalDate(item.createdAt)?.getTime()
    ?? parseDecisionSignalDate(item.updatedAt)?.getTime()
    ?? 0;
}

function isNewerSignal(left: DecisionSignalItem | undefined, right: DecisionSignalItem): boolean {
  if (!left) return true;
  const difference = getSignalTime(right) - getSignalTime(left);
  return difference > 0 || (difference === 0 && right.id > left.id);
}

function formatPortfolioLimitation(limitation: string, language: PortfolioPageLanguage): string {
  return PORTFOLIO_LIMITATION_LABELS[limitation]?.[language] ?? limitation;
}

function sumPositionMarketValue(positions: PortfolioPositionItem[]): number {
  return positions.reduce((sum, position) => sum + Number(position.marketValueBase || 0), 0);
}

function hasRiskBlockField(value: unknown, field: string): value is Record<string, unknown> {
  return value != null && typeof value === 'object' && field in value;
}

function hasBooleanField(value: unknown, field: string): value is Record<string, boolean> {
  if (!hasRiskBlockField(value, field)) return false;
  return typeof value[field] === 'boolean';
}

function hasNumberField(value: unknown, field: string): value is Record<string, number> {
  if (!hasRiskBlockField(value, field)) return false;
  return typeof value[field] === 'number' && Number.isFinite(value[field]);
}

function hasMissingFxLimitation(snapshot: PortfolioSnapshotResponse | null): boolean {
  return snapshot?.limitations?.includes('fx_rates_missing') === true
    || snapshot?.accounts.some((account) => account.limitations?.includes('fx_rates_missing')) === true;
}

function hasFreshFxEvidence(snapshot: PortfolioSnapshotResponse | null): boolean {
  return snapshot !== null
    && snapshot.fxStale === false
    && Array.isArray(snapshot.accounts)
    && !hasMissingFxLimitation(snapshot)
    && snapshot.accounts.every((account) => account.fxStale === false);
}

function hasUsablePositionQuote(position: PortfolioPositionItem): boolean {
  return position.priceAvailable === true
    && hasPositionPrice(position)
    && Number.isFinite(position.lastPrice)
    && position.lastPrice > 0;
}

function hasCompletePositionPriceCoverage(snapshot: PortfolioSnapshotResponse | null): boolean {
  return snapshot !== null
    && Array.isArray(snapshot.accounts)
    && snapshot.accounts.every((account) => (
      Array.isArray(account.positions)
        && account.positions.every((position) => hasUsablePositionQuote(position) && position.fxAvailable !== false)
    ));
}

function getValidTopPositionRows(risk: PortfolioRiskResponse | null) {
  const concentration = risk?.concentration;
  const rows = concentration?.topPositions;
  if (concentration?.coverageComplete === false || !Array.isArray(rows) || rows.length === 0) return [];
  // Keep the summary, Top1 label and chart on the same complete evidence.
  // Filtering malformed rows could silently promote a different holding to Top1.
  const valid = rows.every((item, index) => (
    typeof item?.symbol === 'string'
      && item.symbol.trim().length > 0
      && typeof item.weightPct === 'number'
      && Number.isFinite(item.weightPct)
      && item.weightPct >= 0
      && item.weightPct <= 100
      && (index === 0 || item.weightPct <= rows[index - 1].weightPct)
  ));
  return valid && rows[0].weightPct > 0 && rows[0].weightPct === concentration?.topWeightPct ? rows : [];
}

function isUnclassifiedSector(sector: string) {
  return sector.trim().toUpperCase() === UNCLASSIFIED_SECTOR;
}

function getValidSectorRows(risk: PortfolioRiskResponse | null) {
  const rows = risk?.sectorConcentration?.topSectors;
  if (!Array.isArray(rows) || rows.length === 0) return [];
  // Sector flags, Top1 and rankings must obey the same ordering/summary
  // contract as position concentration, without silently filtering bad rows.
  const valid = rows.every((item, index) => (
    typeof item?.sector === 'string'
      && item.sector.trim().length > 0
      && typeof item.weightPct === 'number'
      && Number.isFinite(item.weightPct)
      && item.weightPct >= 0
      && item.weightPct <= 100
      && (index === 0 || item.weightPct <= rows[index - 1].weightPct)
  ));
  return valid && rows[0].weightPct > 0 && rows[0].weightPct === risk?.sectorConcentration?.topWeightPct ? rows : [];
}

function getClassifiedSectorRows(risk: PortfolioRiskResponse | null) {
  const rows = getValidSectorRows(risk);
  return rows.some((row) => isUnclassifiedSector(row.sector)) ? [] : rows;
}

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function getSectorClassifiedValuePct(risk: PortfolioRiskResponse | null) {
  const sector = risk?.sectorConcentration;
  if (!hasNumberField(sector, 'totalMarketValue') || sector.totalMarketValue <= 0) return null;
  const pct = sector.classifiedMarketValuePct;
  return typeof pct === 'number' && Number.isFinite(pct) && pct >= 0 && pct <= 100 ? pct : null;
}

function getPartialSectorLeader(risk: PortfolioRiskResponse | null) {
  const pct = getSectorClassifiedValuePct(risk);
  const coverage = risk?.sectorConcentration?.coverage;
  if (pct == null || pct <= 0 || !isCount(coverage?.classifiedCount) || coverage.classifiedCount === 0
    || !isCount(coverage?.unclassifiedCount) || coverage.unclassifiedCount === 0) return null;

  const leader = getValidSectorRows(risk).find((row) => !isUnclassifiedSector(row.sector));
  return leader && leader.weightPct > 0 && leader.weightPct <= pct ? leader : null;
}

function getDrawdownReason(risk: PortfolioRiskResponse | null, text: RiskDashboardText) {
  const reason = risk?.drawdown?.unavailableReason;
  return reason && Object.hasOwn(text.drawdownReasons, reason) ? text.drawdownReasons[reason] : null;
}

function hasCompleteSectorCoverage(risk: PortfolioRiskResponse | null) {
  const sectorConcentration = risk?.sectorConcentration;
  if (!sectorConcentration || sectorConcentration.coverageComplete === false) return false;
  if (!Array.isArray(sectorConcentration.topSectors)) return false;
  if (!Array.isArray(sectorConcentration.errors)) return false;
  const coverage = sectorConcentration.coverage || {};
  if (
    !hasNumberField(coverage, 'classifiedCount')
    || !hasNumberField(coverage, 'unclassifiedCount')
    || !hasNumberField(coverage, 'failedCount')
  ) return false;
  const hasUnclassifiedRows = (sectorConcentration.topSectors || []).some((item) => (
    typeof item?.sector === 'string'
      && item.sector.trim().toUpperCase() === UNCLASSIFIED_SECTOR
      && Number.isFinite(Number(item.weightPct))
      && Number(item.weightPct) > 0
  ));
  const hasInvalidRows = (sectorConcentration.topSectors || []).some((item) => (
    typeof item?.sector !== 'string'
      || item.sector.trim().length === 0
      || typeof item.weightPct !== 'number'
      || !Number.isFinite(item.weightPct)
      || item.weightPct < 0
  ));
  return !hasUnclassifiedRows
    && !hasInvalidRows
    && coverage.classifiedCount > 0
    && coverage.unclassifiedCount === 0
    && coverage.failedCount === 0
    && sectorConcentration.errors.length === 0;
}

function getPortfolioRiskAvailability(
  risk: PortfolioRiskResponse | null,
  snapshot: PortfolioSnapshotResponse | null,
): PortfolioRiskAvailability {
  const concentration = risk?.concentration;
  const sectorConcentration = risk?.sectorConcentration;
  const drawdown = risk?.drawdown;
  const stopLoss = risk?.stopLoss;
  const decisionSignalRisk = risk?.decisionSignalRisk;

  const fxQualityAvailable = hasFreshFxEvidence(snapshot);
  const priceCoverageAvailable = hasCompletePositionPriceCoverage(snapshot);
  const concentrationValuationAvailable = fxQualityAvailable
    && priceCoverageAvailable
    && concentration?.coverageComplete !== false;
  const sectorValuationAvailable = concentrationValuationAvailable && snapshot?.accounts.every(
    (account) => account.positions.every((position) => position.priceStale !== true),
  ) === true;

  return {
    concentration: concentrationValuationAvailable
      && hasNumberField(concentration, 'topWeightPct')
      && hasBooleanField(concentration, 'alert')
      && getValidTopPositionRows(risk).length > 0,
    sectorConcentration: sectorValuationAvailable
      && hasNumberField(sectorConcentration, 'topWeightPct')
      && hasBooleanField(sectorConcentration, 'alert')
      && hasCompleteSectorCoverage(risk)
      && getClassifiedSectorRows(risk).length > 0,
    partialSectorLeader: sectorValuationAvailable
      && snapshot?.accounts.some((account) => account.positions.length > 0) ? getPartialSectorLeader(risk) : null,
    drawdown: hasNumberField(drawdown, 'currentDrawdownPct')
      && hasNumberField(drawdown, 'maxDrawdownPct')
      && isCount(drawdown?.seriesPoints)
      && drawdown.seriesPoints > 1
      && hasBooleanField(drawdown, 'fxStale')
      && drawdown.fxStale === false
      && !drawdown.unavailableReason
      && hasBooleanField(drawdown, 'alert'),
    stopLoss: (stopLoss?.evaluatedCount != null
      ? stopLoss.evaluatedCount > 0
      : fxQualityAvailable && priceCoverageAvailable
        && snapshot?.accounts.every((account) => account.positions.every((position) => position.priceStale !== true)) === true)
      && hasNumberField(stopLoss, 'triggeredCount')
      && hasNumberField(stopLoss, 'nearCount')
      && hasBooleanField(stopLoss, 'nearAlert'),
    decisionSignalRisk: hasBooleanField(decisionSignalRisk, 'available')
      && decisionSignalRisk.available === true
      && hasNumberField(decisionSignalRisk, 'total'),
  };
}

function buildExposureRows(
  snapshot: PortfolioSnapshotResponse | null,
  groupBy: 'market' | 'currency',
): PortfolioExposureRow[] {
  if (!snapshot) return [];
  if (!hasFreshFxEvidence(snapshot)) return [];
  if (!hasCompletePositionPriceCoverage(snapshot)) return [];
  const accounts = snapshot.accounts || [];
  const totalMarketValue = Number(snapshot.totalMarketValue || 0);
  if (!Number.isFinite(totalMarketValue) || totalMarketValue <= 0) return [];
  const snapshotCurrency = String(snapshot.currency || 'CNY').toUpperCase();
  const rawPortfolioValue = accounts.reduce(
    (sum, account) => sum + sumPositionMarketValue(account.positions || []),
    0,
  );
  const valuationCurrencies = new Set<string>();
  for (const account of accounts) {
    for (const position of account.positions || []) {
      const rawValue = position.marketValueBase;
      if (typeof rawValue !== 'number' || !Number.isFinite(rawValue) || rawValue < 0) return [];
      if (rawValue === 0) continue;
      const valuationCurrency = String(position.valuationCurrency || account.baseCurrency || snapshotCurrency).toUpperCase();
      valuationCurrencies.add(valuationCurrency);
    }
  }
  const mixedValuationCurrencies = valuationCurrencies.size > 1;
  const [valuationCurrency = snapshotCurrency] = Array.from(valuationCurrencies);
  const scale = valuationCurrency === snapshotCurrency
    ? 1
    : rawPortfolioValue > 0
      ? totalMarketValue / rawPortfolioValue
      : 0;
  if (!Number.isFinite(scale)) return [];

  const groups = new Map<string, { value: number; count: number }>();
  for (const account of accounts) {
    let accountScale = scale;
    if (mixedValuationCurrencies) {
      const baseCurrency = String(account.baseCurrency).toUpperCase();
      const rawValue = sumPositionMarketValue(account.positions || []);
      if (rawValue === 0 && account.positions.length === 0) continue;
      if (account.positions.some((position) => (
        String(position.valuationCurrency || baseCurrency).toUpperCase() !== baseCurrency
      ))) return [];
      const convertedValue = baseCurrency === snapshotCurrency
        ? rawValue
        : account.totalMarketValueAggregate;
      if (typeof convertedValue !== 'number' || !Number.isFinite(convertedValue)
        || convertedValue < 0) return [];
      if (rawValue === 0 && convertedValue !== 0) return [];
      accountScale = rawValue > 0 ? convertedValue / rawValue : 0;
    }
    for (const position of account.positions || []) {
      const key = String(groupBy === 'market' ? position.market : position.currency || position.valuationCurrency || 'unknown').toUpperCase();
      const current = groups.get(key) ?? { value: 0, count: 0 };
      current.value += Number(position.marketValueBase || 0) * accountScale;
      current.count += 1;
      groups.set(key, current);
    }
  }
  return Array.from(groups.entries())
    .map(([key, item]) => ({
      key,
      label: key,
      value: item.value,
      weightPct: totalMarketValue > 0 ? (item.value / totalMarketValue) * 100 : 0,
      count: item.count,
    }))
    .filter((item) => item.value > 0)
    .sort((a, b) => b.value - a.value);
}

function buildPortfolioRiskFlags(
  risk: PortfolioRiskResponse | null,
  positions: FlatPosition[],
  snapshot: PortfolioSnapshotResponse | null,
  text: RiskDashboardText,
): PortfolioRiskFlag[] {
  const missingPriceCount = positions.filter((position) => !hasUsablePositionQuote(position)).length;
  const stalePriceCount = positions.filter((position) => hasUsablePositionQuote(position) && position.priceStale).length;
  const priceIssueCount = missingPriceCount + stalePriceCount;
  const concentration = risk?.concentration;
  const topPosition = getValidTopPositionRows(risk)[0];
  const sectorConcentration = risk?.sectorConcentration;
  const topClassifiedSector = getClassifiedSectorRows(risk)[0];
  const drawdown = risk?.drawdown;
  const stopLoss = risk?.stopLoss;
  const decisionSignalRisk = risk?.decisionSignalRisk;
  const availability = getPortfolioRiskAvailability(risk, snapshot);
  const partialSectorLeader = availability.partialSectorLeader;
  const hasPositions = snapshot !== null && positions.length > 0;
  const hasSignalCoverage = hasPositions && availability.decisionSignalRisk;
  const defensiveSignalCount = hasSignalCoverage ? (decisionSignalRisk?.total ?? 0) : 0;

  return [
    {
      key: 'concentration',
      estimated: stalePriceCount > 0,
      label: text.concentration,
      value: availability.concentration ? formatPct(concentration?.topWeightPct) : '--',
      detail: availability.concentration ? `${text.topPosition}: ${topPosition?.symbol}` : text.unavailable,
      tone: availability.concentration ? (concentration?.alert ? 'danger' : 'success') : 'neutral',
    },
    {
      key: 'sector',
      estimated: stalePriceCount > 0,
      partiallyAvailable: partialSectorLeader !== null,
      label: text.sector,
      value: availability.sectorConcentration ? formatPct(topClassifiedSector?.weightPct) : formatPct(partialSectorLeader?.weightPct),
      detail: partialSectorLeader ? formatUiText(text.sectorPartialLeader, { sector: partialSectorLeader.sector })
        : availability.sectorConcentration ? `${text.topSector}: ${topClassifiedSector?.sector ?? '--'}` : text.unavailable,
      metricScope: partialSectorLeader ? text.sectorPortfolioBasis : undefined,
      tone: partialSectorLeader ? 'warning' : availability.sectorConcentration ? (sectorConcentration?.alert ? 'danger' : 'success') : 'neutral',
    },
    {
      key: 'drawdown',
      label: text.drawdown,
      value: availability.drawdown ? formatPct(drawdown?.currentDrawdownPct) : '--',
      detail: availability.drawdown ? `${text.maxDrawdown}: ${formatPct(drawdown?.maxDrawdownPct)}` : getDrawdownReason(risk, text) || text.unavailable,
      tone: availability.drawdown ? (drawdown?.alert ? 'danger' : 'success') : 'neutral',
    },
    {
      key: 'stop-loss',
      partiallyEvaluated: (stopLoss?.unavailableCount ?? 0) > 0,
      label: text.stopLoss,
      value: availability.stopLoss ? String(stopLoss?.triggeredCount ?? 0) : '--',
      detail: availability.stopLoss ? `${text.triggered}: ${stopLoss?.triggeredCount ?? 0} · ${text.near}: ${stopLoss?.nearCount ?? 0}` : text.unavailable,
      tone: availability.stopLoss ? (stopLoss?.nearAlert ? 'danger' : 'success') : 'neutral',
    },
    {
      key: 'ai-signal',
      label: text.aiSignal,
      value: hasSignalCoverage ? String(defensiveSignalCount) : '--',
      detail: hasSignalCoverage ? `${text.active}: ${defensiveSignalCount}` : text.unavailable,
      tone: hasSignalCoverage ? (defensiveSignalCount > 0 ? 'warning' : 'success') : 'neutral',
    },
    {
      key: 'price-quality',
      label: text.priceQuality,
      value: hasPositions ? String(priceIssueCount) : '--',
      detail: hasPositions
        ? `${text.missingPrice}: ${missingPriceCount} · ${text.stalePrice}: ${stalePriceCount}`
        : text.unavailable,
      tone: hasPositions
        ? missingPriceCount > 0 ? 'danger' : stalePriceCount > 0 ? 'warning' : 'success'
        : 'neutral',
    },
  ];
}

function riskFlagBadgeVariant(tone: PortfolioRiskFlagTone): 'success' | 'warning' | 'danger' | 'default' {
  if (tone === 'success') return 'success';
  if (tone === 'warning') return 'warning';
  if (tone === 'danger') return 'danger';
  return 'default';
}

const PortfolioRiskFlagCard: React.FC<{
  flag: PortfolioRiskFlag;
  text: RiskDashboardText;
}> = ({ flag, text }) => (
  <div className="flex h-full flex-col rounded-xl border border-border/80 bg-card px-3.5 py-3 shadow-xs">
    <div className="flex min-w-0 flex-wrap items-start justify-between gap-1.5">
      <div className="flex min-w-0 items-center gap-2">
        <StatusDot tone={flag.tone} className="h-2 w-2 shrink-0" />
        <span className="text-sm font-semibold leading-snug text-foreground">{flag.label}</span>
      </div>
      <Badge variant={riskFlagBadgeVariant(flag.tone)} className="shrink-0">
        {flag.tone === 'neutral' ? text.unavailable : flag.partiallyAvailable ? text.partialAvailable : flag.partiallyEvaluated ? text.partialAssessment : flag.estimated ? text.estimated : flag.tone === 'success' ? text.stable : text.active}
      </Badge>
    </div>
    <div className="mt-auto pt-2.5 text-lg font-semibold tabular-nums text-foreground">{flag.value}</div>
    <div className="mt-1 break-words text-xs leading-5 text-secondary">{flag.detail}</div>
    {flag.metricScope ? <div className="mt-1 text-xs text-muted-text">{flag.metricScope}</div> : null}
  </div>
);

const PortfolioExposureList: React.FC<{
  title: string;
  rows: PortfolioExposureRow[];
  currency: string;
  emptyLabel: string;
  positionLabel: string;
}> = ({ title, rows, currency, emptyLabel, positionLabel }) => (
  <div className="rounded-xl border border-border/70 bg-surface/45 p-3">
    <h3 className="text-sm font-semibold text-foreground">{title}</h3>
    {rows.length === 0 ? (
      <div className="mt-3 rounded-lg border border-dashed border-border px-3 py-6 text-center text-xs text-secondary">
        {emptyLabel}
      </div>
    ) : (
      <div className="mt-3 space-y-3">
        {rows.map((row) => (
          <div key={row.key}>
            <div className="flex items-center justify-between gap-3 text-xs">
              <span className="font-mono font-semibold text-foreground">{row.label}</span>
              <span className="text-secondary">{formatPct(row.weightPct)}</span>
            </div>
            <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-border/60">
              <div
                className="h-full rounded-full bg-cyan"
                style={{ width: `${Math.min(100, Math.max(0, row.weightPct))}%` }}
              />
            </div>
            <div className="mt-1 flex justify-between gap-2 text-[11px] text-muted-text">
              <span>{formatMoney(row.value, currency)}</span>
              <span>{positionLabel} {row.count}</span>
            </div>
          </div>
        ))}
      </div>
    )}
  </div>
);

const DECISION_SIGNAL_MARKETS = new Set<DecisionSignalMarket>(['cn', 'hk', 'us', 'jp', 'kr', 'tw']);
type PortfolioAccountMarket = 'cn' | 'hk' | 'us' | 'jp' | 'kr' | 'tw';
const ACCOUNT_MARKET_CURRENCIES: Record<PortfolioAccountMarket, string> = {
  cn: 'CNY', hk: 'HKD', us: 'USD', jp: 'JPY', kr: 'KRW', tw: 'TWD',
};

function toDecisionSignalMarket(value: string | null | undefined): DecisionSignalMarket | undefined {
  const normalized = String(value || '').toLowerCase();
  return DECISION_SIGNAL_MARKETS.has(normalized as DecisionSignalMarket)
    ? normalized as DecisionSignalMarket
    : undefined;
}

function toPositionSignalLookupKey(stockCode: string, market?: DecisionSignalMarket): string {
  return `${market || ''}:${normalizeStockCode(stockCode).toUpperCase()}`;
}

async function mapWithConcurrency<T, R>(
  items: T[],
  concurrency: number,
  mapper: (item: T) => Promise<R>,
): Promise<R[]> {
  const results = new Array<R>(items.length);
  let nextIndex = 0;
  const workerCount = Math.min(Math.max(1, concurrency), items.length);

  await Promise.all(Array.from({ length: workerCount }, async () => {
    while (nextIndex < items.length) {
      const currentIndex = nextIndex;
      nextIndex += 1;
      results[currentIndex] = await mapper(items[currentIndex]);
    }
  }));

  return results;
}

async function loadPortfolioSignalLookup(lookup: PortfolioSignalLookup): Promise<PortfolioSignalLookupResult> {
  try {
    const response = await decisionSignalsApi.getLatest(lookup.stockCode, {
      market: lookup.market,
      limit: 1,
    });
    let item: DecisionSignalItem | undefined;
    for (const candidate of response.items) {
      if (candidate.status !== 'active' || (lookup.market && candidate.market !== lookup.market)
        || !areStockCodesEquivalent(lookup.stockCode, candidate.stockCode)) continue;
      if (isNewerSignal(item, candidate)) item = candidate;
    }
    return { item, error: null };
  } catch (err) {
    return { error: getParsedApiError(err).message };
  }
}

function PositionEarningsAction({ stockCode }: { stockCode: string }) {
  const { language } = useUiLanguage();
  const label = STOCK_EARNINGS_TEXT[language].title;
  const [open, setOpen] = useState(false);
  return <>
    <Tooltip content={label}>
      <button type="button" aria-label={`${label} · ${stockCode}`} aria-haspopup="dialog"
        className="grid size-11 place-items-center rounded-md text-secondary hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-cyan"
        onClick={() => setOpen(true)}>
        <FileChartColumn size={16} aria-hidden="true" />
      </button>
    </Tooltip>
    {open ? <StockEarningsHistoryDrawer scope={{ stockCode }} onClose={() => setOpen(false)} /> : null}
  </>;
}

const PortfolioPage: React.FC = () => {
  const { language, t } = useUiLanguage();
  const text = PORTFOLIO_TEXT[language];
  const riskDashboardText = PORTFOLIO_RISK_DASHBOARD_TEXT[language];
  const decisionActionLabels = useMemo(() => buildDecisionActionLabelMap(t), [t]);

  // Set page title
  useEffect(() => {
    document.title = text.documentTitle;
  }, [text.documentTitle]);

  const [accounts, setAccounts] = useState<PortfolioAccountItem[]>([]);
  const [accountsLoading, setAccountsLoading] = useState(true);
  const [accountsError, setAccountsError] = useState<ParsedApiError | null>(null);
  const accountsRequestRef = useRef(0);
  const [selectedAccount, setSelectedAccount] = useState<AccountOption>('all');
  const [showCreateAccount, setShowCreateAccount] = useState(false);
  const [accountCreating, setAccountCreating] = useState(false);
  const [accountCreateError, setAccountCreateError] = useState<string | null>(null);
  const [accountCreateSuccess, setAccountCreateSuccess] = useState<string | null>(null);
  const [accountForm, setAccountForm] = useState(() => ({
    name: '',
    broker: '',
    market: (import.meta.env.VITE_DSA_DEFAULT_MARKET === 'us' ? 'us' : 'cn') as PortfolioAccountMarket,
    baseCurrency: null as string | null,
  }));
  const accountCurrency = accountForm.baseCurrency ?? ACCOUNT_MARKET_CURRENCIES[accountForm.market];
  const [costMethod, setCostMethod] = useState<PortfolioCostMethod>('fifo');
  const [portfolioData, setPortfolioData] = useState<{
    viewKey: string;
    requestId: number;
    snapshot: PortfolioSnapshotResponse;
    risk: PortfolioRiskResponse | null;
    riskWarning: string | null;
  } | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [fxRefreshing, setFxRefreshing] = useState(false);
  const [fxRefreshFeedback, setFxRefreshFeedback] = useState<FxRefreshFeedback | null>(null);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const [snapshotFailureViewKey, setSnapshotFailureViewKey] = useState<string | null>(null);
  const [writeWarning, setWriteWarning] = useState<string | null>(null);
  const [portfolioSignalBatch, setPortfolioSignalBatch] = useState<PortfolioSignalBatch | null>(null);
  const [holdingSignalReport, setHoldingSignalReport] = useState<{ recordId: number; stockCode: string } | null>(null);
  const [portfolioSignalsRefreshKey, setPortfolioSignalsRefreshKey] = useState(0);
  const portfolioSignalsRequestRef = useRef(0);
  const [showPositionDetails, setShowPositionDetails] = useState(false);
  const [positionAnalysisLoadingKey, setPositionAnalysisLoadingKey] = useState<string | null>(null);
  const [positionAnalysisMessage, setPositionAnalysisMessage] = useState<string | null>(null);

  const [brokers, setBrokers] = useState<PortfolioImportBrokerItem[]>([]);
  const [selectedBroker, setSelectedBroker] = useState('huatai');
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [csvDryRun, setCsvDryRun] = useState(true);
  const [csvParsing, setCsvParsing] = useState(false);
  const [csvCommitting, setCsvCommitting] = useState(false);
  const [csvParseResult, setCsvParseResult] = useState<PortfolioImportParseResponse | null>(null);
  const [csvCommitResult, setCsvCommitResult] = useState<PortfolioImportCommitResponse | null>(null);
  const [brokerLoadWarning, setBrokerLoadWarning] = useState<string | null>(null);

  const [eventType, setEventType] = useState<EventType>('trade');
  const [eventDateFrom, setEventDateFrom] = useState('');
  const [eventDateTo, setEventDateTo] = useState('');
  const [eventSymbol, setEventSymbol] = useState('');
  const [eventSide, setEventSide] = useState<'' | PortfolioSide>('');
  const [eventDirection, setEventDirection] = useState<'' | PortfolioCashDirection>('');
  const [eventActionType, setEventActionType] = useState<'' | PortfolioCorporateActionType>('');
  const [eventPage, setEventPage] = useState(1);
  const [eventTotal, setEventTotal] = useState(0);
  const [eventListView, setEventListView] = useState<EventListView>();
  const eventRequestRef = useRef(0);
  const [tradeEvents, setTradeEvents] = useState<PortfolioTradeListItem[]>([]);
  const [cashEvents, setCashEvents] = useState<PortfolioCashLedgerListItem[]>([]);
  const [corporateEvents, setCorporateEvents] = useState<PortfolioCorporateActionListItem[]>([]);
  const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null);
  const [deleteLoading, setDeleteLoading] = useState(false);
  const [pendingAccountDelete, setPendingAccountDelete] = useState<PendingAccountDelete | null>(null);
  const [accountDeleteLoading, setAccountDeleteLoading] = useState(false);

  const [tradeForm, setTradeForm] = useState({
    symbol: '',
    tradeDate: getTodayIso(),
    side: 'buy' as PortfolioSide,
    quantity: '',
    price: '',
    fee: '',
    tax: '',
    tradeUid: '',
    note: '',
  });
  const [cashForm, setCashForm] = useState({
    eventDate: getTodayIso(),
    direction: 'in' as PortfolioCashDirection,
    amount: '',
    currency: '',
    note: '',
  });
  const [corpForm, setCorpForm] = useState({
    symbol: '',
    effectiveDate: getTodayIso(),
    actionType: 'cash_dividend' as PortfolioCorporateActionType,
    cashDividendPerShare: '',
    splitRatio: '',
    note: '',
  });

  const queryAccountId = selectedAccount === 'all' ? undefined : selectedAccount;
  const refreshViewKey = `${selectedAccount === 'all' ? 'all' : `account:${selectedAccount}`}:cost:${costMethod}`;
  const refreshContextRef = useRef<FxRefreshContext>({ viewKey: refreshViewKey, requestId: 0 });
  const currentPortfolioData = portfolioData?.viewKey === refreshViewKey ? portfolioData : null;
  const snapshot = currentPortfolioData?.snapshot ?? null;
  const risk = currentPortfolioData?.risk ?? null;
  const activePortfolioRequestId = currentPortfolioData?.requestId;
  const riskAsOf = risk?.asOf;
  const sectorPnlPending = risk?.sectorDailyPnl?.refreshPending === true;
  const riskWarning = currentPortfolioData?.riskWarning ?? null;
  const hasAccounts = accounts.length > 0;
  const writableAccount = selectedAccount === 'all' ? undefined : accounts.find((item) => item.id === selectedAccount);
  const writableAccountId = writableAccount?.id;
  const writeBlocked = !writableAccountId;
  const eventScopeKey = JSON.stringify([queryAccountId, eventType, eventDateFrom, eventDateTo,
    eventSymbol, eventSide, eventDirection, eventActionType]);
  const eventScopeRef = useRef(eventScopeKey);
  const eventViewKey = `${eventScopeKey}:${eventPage}`;
  const activeEventView = eventListView?.key === eventViewKey ? eventListView : undefined;
  const eventLoading = !activeEventView || activeEventView.status === 'loading';
  const eventReady = activeEventView?.status === 'ready';
  const activePendingDelete = pendingDelete?.accountId === writableAccountId ? pendingDelete : null;
  const canDeleteSelectedAccount = Boolean(writableAccountId) && !isLoading && !fxRefreshing && !accountDeleteLoading;
  const totalEventPages = Math.max(1, Math.ceil(eventTotal / DEFAULT_PAGE_SIZE));
  const currentEventCount = eventType === 'trade'
    ? tradeEvents.length
    : eventType === 'cash'
      ? cashEvents.length
      : corporateEvents.length;

  const isActiveRefreshContext = useCallback((requestedViewKey: string, requestedRequestId: number) => {
    return (
      refreshContextRef.current.viewKey === requestedViewKey
      && refreshContextRef.current.requestId === requestedRequestId
    );
  }, []);

  const loadAccounts = useCallback(async () => {
    const requestId = ++accountsRequestRef.current;
    setAccountsLoading(true);
    setAccountsError(null);
    try {
      const response = await portfolioApi.getAccounts(false);
      if (requestId !== accountsRequestRef.current) return;
      const items = response.accounts || [];
      setAccounts(items);
      setSelectedAccount((prev) => {
        if (items.length === 0) return 'all';
        if (prev !== 'all' && !items.some((item) => item.id === prev)) return items[0].id;
        return prev;
      });
      if (items.length === 0) setShowCreateAccount(true);
    } catch (err) {
      if (requestId === accountsRequestRef.current) setAccountsError(getParsedApiError(err));
    } finally {
      if (requestId === accountsRequestRef.current) setAccountsLoading(false);
    }
  }, []);

  const loadBrokers = useCallback(async () => {
    try {
      const response = await portfolioApi.listImportBrokers();
      const brokerItems = response.brokers || [];
      if (brokerItems.length === 0) {
        setBrokers(FALLBACK_BROKERS);
        setBrokerLoadWarning('券商列表接口返回为空，已回退为内置券商列表（华泰/中信/招商）。');
        if (!FALLBACK_BROKERS.some((item) => item.broker === selectedBroker)) {
          setSelectedBroker(FALLBACK_BROKERS[0].broker);
        }
        return;
      }
      setBrokers(brokerItems);
      setBrokerLoadWarning(null);
      if (!brokerItems.some((item) => item.broker === selectedBroker)) {
        setSelectedBroker(brokerItems[0].broker);
      }
    } catch {
      setBrokers(FALLBACK_BROKERS);
      setBrokerLoadWarning('券商列表接口不可用，已回退为内置券商列表（华泰/中信/招商）。');
      if (!FALLBACK_BROKERS.some((item) => item.broker === selectedBroker)) {
        setSelectedBroker(FALLBACK_BROKERS[0].broker);
      }
    }
  }, [selectedBroker]);

  const reloadSnapshotAndRiskForScope = useCallback(async (
    requestedViewKey: string,
    requestedRequestId: number,
    requestedAccountId: number | undefined,
    requestedCostMethod: PortfolioCostMethod,
  ): Promise<boolean> => {
    const isCurrent = () => isActiveRefreshContext(requestedViewKey, requestedRequestId);
    if (!isCurrent()) return false;

    const query = {
      accountId: requestedAccountId,
      costMethod: requestedCostMethod,
      includeRealtime: true,
    };
    try {
      const snapshotData = await portfolioApi.getSnapshot(query);
      if (!isCurrent()) return false;

      let riskData: PortfolioRiskResponse | null = null;
      let warning: string | null = null;
      try {
        riskData = await portfolioApi.getRisk(query);
      } catch (riskErr) {
        warning = getParsedApiError(riskErr).message;
      }
      if (!isCurrent()) return false;
      setPortfolioData({ viewKey: requestedViewKey, requestId: requestedRequestId, snapshot: snapshotData, risk: riskData, riskWarning: warning });
      setSnapshotFailureViewKey(null);
      setError(null);
      return true;
    } catch (err) {
      if (!isCurrent()) return false;
      setPortfolioData(null);
      setSnapshotFailureViewKey(requestedViewKey);
      setError(getParsedApiError(err));
      return false;
    }
  }, [isActiveRefreshContext]);

  const loadSnapshotAndRisk = useCallback(async () => {
    const requestId = refreshContextRef.current.requestId + 1;
    refreshContextRef.current = { viewKey: refreshViewKey, requestId };
    setFxRefreshing(false);
    setIsLoading(true);
    try {
      await reloadSnapshotAndRiskForScope(refreshViewKey, requestId, queryAccountId, costMethod);
    } finally {
      if (isActiveRefreshContext(refreshViewKey, requestId)) setIsLoading(false);
    }
  }, [queryAccountId, costMethod, refreshViewKey, reloadSnapshotAndRiskForScope, isActiveRefreshContext]);

  const loadEventsPage = useCallback(async (page: number) => {
    if (eventScopeRef.current !== eventScopeKey) return;
    const requestId = ++eventRequestRef.current;
    const key = `${eventScopeKey}:${page}`;
    const isCurrent = () => requestId === eventRequestRef.current && eventScopeRef.current === eventScopeKey;
    setEventListView({ key, status: 'loading' });
    try {
      if (eventType === 'trade') {
        const response = await portfolioApi.listTrades({
          accountId: queryAccountId,
          dateFrom: eventDateFrom || undefined,
          dateTo: eventDateTo || undefined,
          symbol: eventSymbol || undefined,
          side: eventSide || undefined,
          page,
          pageSize: DEFAULT_PAGE_SIZE,
        });
        if (!isCurrent()) return;
        setTradeEvents(response.items || []);
        setEventTotal(response.total || 0);
      } else if (eventType === 'cash') {
        const response = await portfolioApi.listCashLedger({
          accountId: queryAccountId,
          dateFrom: eventDateFrom || undefined,
          dateTo: eventDateTo || undefined,
          direction: eventDirection || undefined,
          page,
          pageSize: DEFAULT_PAGE_SIZE,
        });
        if (!isCurrent()) return;
        setCashEvents(response.items || []);
        setEventTotal(response.total || 0);
      } else {
        const response = await portfolioApi.listCorporateActions({
          accountId: queryAccountId,
          dateFrom: eventDateFrom || undefined,
          dateTo: eventDateTo || undefined,
          symbol: eventSymbol || undefined,
          actionType: eventActionType || undefined,
          page,
          pageSize: DEFAULT_PAGE_SIZE,
        });
        if (!isCurrent()) return;
        setCorporateEvents(response.items || []);
        setEventTotal(response.total || 0);
      }
      setEventListView({ key, status: 'ready' });
    } catch (err) {
      if (isCurrent()) setEventListView({ key, status: 'error', error: getParsedApiError(err) });
    }
  }, [
    eventActionType,
    eventDateFrom,
    eventDateTo,
    eventDirection,
    eventSide,
    eventScopeKey,
    eventSymbol,
    eventType,
    queryAccountId,
  ]);

  const loadEvents = useCallback(async () => {
    await loadEventsPage(eventPage);
  }, [eventPage, loadEventsPage]);

  const refreshPortfolioData = useCallback(async (page = eventPage) => {
    await Promise.all([loadSnapshotAndRisk(), loadEventsPage(page)]);
  }, [eventPage, loadEventsPage, loadSnapshotAndRisk]);

  useEffect(() => {
    void loadAccounts();
    void loadBrokers();
  }, [loadAccounts, loadBrokers]);

  useEffect(() => {
    void loadSnapshotAndRisk();
  }, [loadSnapshotAndRisk]);

  useEffect(() => {
    if (!sectorPnlPending || isLoading || fxRefreshing || activePortfolioRequestId == null || !riskAsOf) return;
    const controller = new AbortController();
    const { signal } = controller;
    const isCurrent = () => !signal.aborted && isActiveRefreshContext(refreshViewKey, activePortfolioRequestId);
    const query = { accountId: queryAccountId, asOf: riskAsOf, costMethod, includeRealtime: true };
    let retryTimer: number;

    const retry = async (attempt: number) => {
      if (!isCurrent()) return;
      try {
        const response = await portfolioApi.getRisk(query, signal);
        const sectorDailyPnl = response.sectorDailyPnl;
        if (!isCurrent() || !sectorDailyPnl || response.asOf !== riskAsOf
          || (response.accountId ?? undefined) !== queryAccountId || response.costMethod !== costMethod) return;

        setPortfolioData((current) => {
          if (!current?.risk || current.viewKey !== refreshViewKey || current.requestId !== activePortfolioRequestId) return current;
          return { ...current, risk: { ...current.risk, sectorDailyPnl } };
        });
        if (sectorDailyPnl.refreshPending && attempt + 1 < SECTOR_PNL_RETRY_DELAYS.length) {
          retryTimer = window.setTimeout(() => void retry(attempt + 1), SECTOR_PNL_RETRY_DELAYS[attempt + 1]);
        }
      } catch {
        // Keep the last response and let an explicit refresh recover request failures.
      }
    };

    retryTimer = window.setTimeout(() => void retry(0), SECTOR_PNL_RETRY_DELAYS[0]);
    return () => {
      window.clearTimeout(retryTimer);
      controller.abort();
    };
  }, [activePortfolioRequestId, costMethod, fxRefreshing, isActiveRefreshContext, isLoading, queryAccountId, refreshViewKey, riskAsOf, sectorPnlPending]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  useLayoutEffect(() => {
    eventScopeRef.current = eventScopeKey;
    return () => { eventScopeRef.current = ''; };
  }, [eventScopeKey]);

  useEffect(() => {
    setFxRefreshFeedback(null);
  }, [refreshViewKey]);

  useEffect(() => {
    setEventPage(1);
  }, [eventType, queryAccountId, eventDateFrom, eventDateTo, eventSymbol, eventSide, eventDirection, eventActionType]);

  useEffect(() => {
    setPendingDelete(null);
  }, [queryAccountId]);

  useEffect(() => {
    if (!writeBlocked) {
      setWriteWarning(null);
    }
  }, [writeBlocked]);

  const positionRows: FlatPosition[] = useMemo(() => {
    if (!snapshot) return [];
    const rows: FlatPosition[] = [];
    for (const account of snapshot.accounts || []) {
      for (const position of account.positions || []) {
        rows.push({
          ...position,
          accountId: account.accountId,
          accountName: account.accountName,
        });
      }
    }
    rows.sort((a, b) => Number(b.marketValueBase || 0) - Number(a.marketValueBase || 0));
    return rows;
  }, [snapshot]);
  // A missing snapshot is unknown, not a successfully loaded empty portfolio.
  const positionCount = snapshot === null ? '--' : positionRows.length;
  const accountTotals = snapshot?.accounts.length === 1 ? snapshot.accounts[0] : null;
  const valuationCurrency = accountTotals?.baseCurrency || snapshot?.currency;
  const valuation = accountTotals ?? snapshot;
  const missingQuotes = positionRows.filter((row) => !hasUsablePositionQuote(row)).length;
  const historicalQuotes = positionRows.filter((row) => hasUsablePositionQuote(row) && row.priceStale === true).length;
  const missingFx = positionRows.some((row) => row.fxAvailable === false) || hasMissingFxLimitation(snapshot);
  const staleFx = !missingFx && (
    snapshot?.fxStale === true || snapshot?.accounts.some((account) => account.fxStale === true) === true
  );
  const valuedPositions = positionRows.length - missingQuotes
    - positionRows.filter((row) => hasUsablePositionQuote(row) && row.fxAvailable === false).length;
  const valuationPartial = missingQuotes > 0 || missingFx;
  const valuationEstimated = historicalQuotes > 0 || staleFx;
  const exposureTotal = positionRows.length > 0 && valuedPositions === 0 ? null : valuation?.totalMarketValue;
  const financialColumn = showPositionDetails ? '' : 'hidden md:table-cell';
  const marketValueLabel = valuationPartial
    ? historicalQuotes > 0 ? riskDashboardText.partialHistoricalValue : riskDashboardText.partialMarketValue
    : valuationEstimated ? riskDashboardText.estimatedMarketValue : text.totalMarketValue;
  const exposureEmptyLabel = snapshot !== null && positionRows.length === 0 && hasFreshFxEvidence(snapshot)
    ? riskDashboardText.noExposure
    : riskDashboardText.exposureUnavailable;
  const exposureSnapshot = useMemo(() => {
    if (!snapshot || !accountTotals) return snapshot;
    return {
      ...snapshot,
      currency: accountTotals.baseCurrency,
      totalMarketValue: accountTotals.totalMarketValue,
      fxStale: accountTotals.fxStale,
    };
  }, [snapshot, accountTotals]);
  const marketExposureRows = useMemo(
    () => buildExposureRows(exposureSnapshot, 'market'),
    [exposureSnapshot],
  );
  const currencyExposureRows = useMemo(
    () => buildExposureRows(exposureSnapshot, 'currency'),
    [exposureSnapshot],
  );
  const portfolioRiskFlags = useMemo(
    () => buildPortfolioRiskFlags(risk, positionRows, snapshot, riskDashboardText),
    [positionRows, risk, riskDashboardText, snapshot],
  );
  const riskAvailability = useMemo(
    () => getPortfolioRiskAvailability(risk, snapshot),
    [risk, snapshot],
  );
  const topClassifiedSector = useMemo(() => getClassifiedSectorRows(risk)[0], [risk]);
  const concentrationTopWeight = riskAvailability.sectorConcentration
    ? topClassifiedSector?.weightPct
    : riskAvailability.concentration
      ? risk?.concentration?.topWeightPct
      : null;

  const snapshotMatchesAccountScope = useMemo(() => {
    if (!snapshot) return false;
    const snapshotAccountIds = new Set((snapshot.accounts || []).map((account) => account.accountId));
    if (queryAccountId !== undefined) {
      return snapshotAccountIds.size === 1 && snapshotAccountIds.has(queryAccountId);
    }
    return accounts.length === 0 || Number(snapshot.accountCount || 0) === accounts.length;
  }, [accounts.length, queryAccountId, snapshot]);
  const earningsStockCodes = useMemo(() => (
    snapshotMatchesAccountScope ? positionRows.filter((row) => row.market === 'us').map((row) => row.symbol) : []
  ), [positionRows, snapshotMatchesAccountScope]);

  const positionSignalLookups = useMemo(() => {
    const lookups = new Map<string, PortfolioSignalLookup>();
    for (const row of positionRows) {
      if (row.decisionSignalState) continue;
      const stockCode = String(row.symbol || '').trim();
      if (!stockCode) continue;
      const market = toDecisionSignalMarket(row.market);
      const key = toPositionSignalLookupKey(stockCode, market);
      if (!lookups.has(key)) {
        lookups.set(key, { key, stockCode, market });
      }
    }
    return Array.from(lookups.values());
  }, [positionRows]);

  useEffect(() => {
    const requestId = portfolioSignalsRequestRef.current + 1;
    portfolioSignalsRequestRef.current = requestId;

    if (positionSignalLookups.length === 0 || !snapshotMatchesAccountScope) return;

    const isActiveRequest = () => portfolioSignalsRequestRef.current === requestId;

    const loadPortfolioSignals = async () => {
      const results = await mapWithConcurrency(
        positionSignalLookups,
        PORTFOLIO_SIGNAL_LOOKUP_CONCURRENCY,
        loadPortfolioSignalLookup,
      );
      if (!isActiveRequest()) return;
      setPortfolioSignalBatch({
        lookups: positionSignalLookups,
        refreshKey: portfolioSignalsRefreshKey,
        results: new Map(positionSignalLookups.map(({ key }, index) => [key, results[index]])),
      });
    };

    void loadPortfolioSignals();

    return () => {
      portfolioSignalsRequestRef.current += 1;
    };
  }, [portfolioSignalsRefreshKey, positionSignalLookups, snapshotMatchesAccountScope]);

  const signalResults = snapshotMatchesAccountScope && portfolioSignalBatch?.lookups === positionSignalLookups
    && portfolioSignalBatch.refreshKey === portfolioSignalsRefreshKey ? portfolioSignalBatch.results : null;
  const portfolioSignalsLoading = snapshotMatchesAccountScope && positionSignalLookups.length > 0 && !signalResults;
  const settledSignalResults = signalResults ? Array.from(signalResults.values()) : [];
  const firstSignalFailure = settledSignalResults.find((result) => result.error)?.error;
  const portfolioSignalsWarning = firstSignalFailure && settledSignalResults.some((result) => !result.error)
    ? formatUiText(t('decisionSignals.portfolioPartialWarning'), { message: firstSignalFailure })
    : firstSignalFailure;

  const handleAnalyzePosition = async (row: FlatPosition) => {
    const key = `${row.accountId}-${row.symbol}-${row.market}`;
    setPositionAnalysisLoadingKey(key);
    setPositionAnalysisMessage(null);
    setError(null);
    try {
      const task = await portfolioApi.analyzePosition(row.symbol, {
        accountId: row.accountId,
        analysisPhase: 'auto',
        force: false,
      });
      setPositionAnalysisMessage(`已提交 ${row.symbol} 分析任务：${task.taskId}`);
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setPositionAnalysisLoadingKey(null);
    }
  };

  const sectorWeightRows = useMemo(() => {
    if (!riskAvailability.sectorConcentration) return [];
    return getClassifiedSectorRows(risk)
      .slice(0, 6)
      .map((item) => ({
        name: item.sector,
        value: Number(item.weightPct || 0),
      }))
      .filter((item) => item.value > 0);
  }, [risk, riskAvailability.sectorConcentration]);

  const positionFallbackWeightRows = useMemo(() => {
    if (!riskAvailability.concentration) {
      return [];
    }
    return getValidTopPositionRows(risk)
      .slice(0, 6)
      .map((item) => ({
        name: item.symbol,
        value: Number(item.weightPct || 0),
      }))
      .filter((item) => item.value > 0);
  }, [risk, riskAvailability.concentration]);

  const concentrationMode = sectorWeightRows.length > 0 ? 'sector' : 'position';
  const concentrationWeightRows = concentrationMode === 'sector' ? sectorWeightRows : positionFallbackWeightRows;
  const valuationIncomplete = risk?.concentration?.coverageComplete === false
    || missingQuotes > 0 || historicalQuotes > 0 || missingFx || staleFx;
  const concentrationReasons = [
    missingQuotes > 0 ? formatUiText(riskDashboardText.concentrationMissingQuotes, { count: missingQuotes }) : null,
    historicalQuotes > 0 ? formatUiText(riskDashboardText.concentrationStaleQuotes, { count: historicalQuotes }) : null,
    missingFx ? riskDashboardText.concentrationMissingFx : null,
    staleFx ? riskDashboardText.concentrationStaleFx : null,
  ];
  let concentrationState: 'loading' | 'snapshotError' | 'empty' | 'riskError' | 'ranking' | 'incomplete' | 'unavailable';
  if (isLoading || fxRefreshing || (!snapshot && snapshotFailureViewKey !== refreshViewKey)) {
    concentrationState = 'loading';
  } else if (!snapshot) {
    concentrationState = 'snapshotError';
  } else if (positionRows.length === 0) {
    concentrationState = 'empty';
  } else if (!risk) {
    concentrationState = 'riskError';
  } else if (concentrationWeightRows.length > 0) {
    concentrationState = 'ranking';
  } else {
    concentrationState = valuationIncomplete ? 'incomplete' : 'unavailable';
  }
  const hasConcentrationResult = concentrationState === 'ranking'
    || concentrationState === 'incomplete'
    || concentrationState === 'unavailable';
  const sectorBlock = risk?.sectorConcentration;
  const sectorCoverage = sectorBlock?.coverage;
  const classifiedCount = sectorCoverage?.classifiedCount;
  const unclassifiedCount = sectorCoverage?.unclassifiedCount;
  const sectorCoverageTotal = isCount(classifiedCount) && isCount(unclassifiedCount)
    ? classifiedCount + unclassifiedCount : 0;
  const measuredSectorCoverage = getSectorClassifiedValuePct(risk);
  const classifiedMarketValuePct = valuationIncomplete ? null : measuredSectorCoverage;
  const hasCurrentSectorDiagnostics = measuredSectorCoverage != null
    || isCount(sectorCoverage?.unsupportedCount) || isCount(sectorCoverage?.pendingCount);
  const sectorCoverageReasons = [
    { count: sectorCoverage?.unsupportedCount, label: riskDashboardText.sectorUnsupported },
    { count: sectorCoverage?.pendingCount, label: riskDashboardText.sectorPending },
    { count: sectorCoverage?.failedCount, label: riskDashboardText.sectorFailed },
  ].flatMap(({ count, label }) => isCount(count) && count > 0 && isCount(unclassifiedCount) && count <= unclassifiedCount
    ? [formatUiText(label, { count })] : []);
  const sectorSources = [...new Set((Array.isArray(sectorBlock?.sources) ? sectorBlock.sources : [])
    .filter((source) => typeof source === 'string' && source.trim())
    .map((source) => source.trim().toLowerCase() === 'yfinance' ? 'Yahoo Finance' : source.trim()))];
  const partialSectorLeader = riskAvailability.partialSectorLeader;
  const concentrationTitle = concentrationState !== 'ranking' ? riskDashboardText.concentrationTitle
    : concentrationMode === 'sector' ? text.sectorConcentration
      : hasCurrentSectorDiagnostics && sectorCoverageTotal > 0
        ? riskDashboardText.sectorPartialPositionChart : text.positionConcentrationFallback;
  const drawdown = risk?.drawdown;
  const drawdownReason = getDrawdownReason(risk, riskDashboardText);
  const drawdownSampleDates = [drawdown?.firstSnapshotDate, drawdown?.latestSnapshotDate]
    .filter((value): value is string => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value));
  const drawdownDateRange = drawdownSampleDates.length === 2 && drawdownSampleDates[0] < drawdownSampleDates[1]
    ? formatUiText(riskDashboardText.drawdownDateRange, { first: drawdownSampleDates[0], latest: drawdownSampleDates[1] })
    : drawdownSampleDates[0];

  const handleTradeSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      await portfolioApi.createTrade({
        accountId: writableAccountId,
        symbol: tradeForm.symbol,
        tradeDate: tradeForm.tradeDate,
        side: tradeForm.side,
        quantity: Number(tradeForm.quantity),
        price: Number(tradeForm.price),
        fee: Number(tradeForm.fee || 0),
        tax: Number(tradeForm.tax || 0),
        tradeUid: tradeForm.tradeUid || undefined,
        note: tradeForm.note || undefined,
      });
      await refreshPortfolioData();
      setTradeForm((prev) => ({ ...prev, symbol: '', tradeUid: '', note: '' }));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleCashSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      await portfolioApi.createCashLedger({
        accountId: writableAccountId,
        eventDate: cashForm.eventDate,
        direction: cashForm.direction,
        amount: Number(cashForm.amount),
        currency: cashForm.currency || undefined,
        note: cashForm.note || undefined,
      });
      await refreshPortfolioData();
      setCashForm((prev) => ({ ...prev, note: '' }));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleCorporateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      await portfolioApi.createCorporateAction({
        accountId: writableAccountId,
        symbol: corpForm.symbol,
        effectiveDate: corpForm.effectiveDate,
        actionType: corpForm.actionType,
        cashDividendPerShare: corpForm.cashDividendPerShare ? Number(corpForm.cashDividendPerShare) : undefined,
        splitRatio: corpForm.splitRatio ? Number(corpForm.splitRatio) : undefined,
        note: corpForm.note || undefined,
      });
      await refreshPortfolioData();
      setCorpForm((prev) => ({ ...prev, symbol: '', note: '' }));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleParseCsv = async () => {
    if (!csvFile) return;
    try {
      setCsvParsing(true);
      const parsed = await portfolioApi.parseCsvImport(selectedBroker, csvFile);
      setCsvParseResult(parsed);
      setCsvCommitResult(null);
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setCsvParsing(false);
    }
  };

  const handleCommitCsv = async () => {
    if (!csvFile) return;
    if (!writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行录入或导入提交。');
      return;
    }
    try {
      setWriteWarning(null);
      setCsvCommitting(true);
      const committed = await portfolioApi.commitCsvImport(writableAccountId, selectedBroker, csvFile, csvDryRun);
      setCsvCommitResult(committed);
      if (!csvDryRun) {
        await refreshPortfolioData();
      }
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setCsvCommitting(false);
    }
  };

  const openDeleteDialog = (item: PendingDelete) => {
    if (!eventReady || !writableAccountId || item.accountId !== writableAccountId) {
      setWriteWarning('请先在右上角选择具体账户，再进行删除修正。');
      return;
    }
    setPendingDelete(item);
  };

  const openAccountDeleteDialog = () => {
    if (!writableAccount) {
      setWriteWarning('请先选择具体账户，再删除持仓账户。');
      return;
    }
    setPendingAccountDelete({
      accountId: writableAccount.id,
      accountName: writableAccount.name,
    });
  };

  const handleConfirmAccountDelete = async () => {
    if (!pendingAccountDelete || accountDeleteLoading) return;

    try {
      setAccountDeleteLoading(true);
      setWriteWarning(null);
      await portfolioApi.deleteAccount(pendingAccountDelete.accountId);
      const nextAccount = accounts.find((item) => item.id !== pendingAccountDelete.accountId);
      setSelectedAccount(nextAccount?.id ?? 'all');
      setPendingAccountDelete(null);
      setShowCreateAccount(!nextAccount);
      await loadAccounts();
      setEventPage(1);
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setAccountDeleteLoading(false);
    }
  };

  const handleConfirmDelete = async () => {
    if (!activePendingDelete || deleteLoading) return;

    const nextPage = currentEventCount === 1 && eventPage > 1 ? eventPage - 1 : eventPage;
    try {
      setDeleteLoading(true);
      setWriteWarning(null);
      if (activePendingDelete.eventType === 'trade') {
        await portfolioApi.deleteTrade(activePendingDelete.id);
      } else if (activePendingDelete.eventType === 'cash') {
        await portfolioApi.deleteCashLedger(activePendingDelete.id);
      } else {
        await portfolioApi.deleteCorporateAction(activePendingDelete.id);
      }
      setPendingDelete(null);
      if (eventScopeRef.current !== eventScopeKey) return;
      if (nextPage !== eventPage) {
        setEventPage(nextPage);
      }
      await refreshPortfolioData(nextPage);
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setDeleteLoading(false);
    }
  };

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = accountForm.name.trim();
    if (!name) {
      setAccountCreateError(language === 'en' ? 'Enter an account name.' : '请输入账户名称。');
      setAccountCreateSuccess(null);
      return;
    }
    try {
      setAccountCreating(true);
      setAccountCreateError(null);
      setAccountCreateSuccess(null);
      const created = await portfolioApi.createAccount({
        name,
        broker: accountForm.broker.trim() || undefined,
        market: accountForm.market,
        baseCurrency: accountCurrency.trim() || ACCOUNT_MARKET_CURRENCIES[accountForm.market],
      });
      await loadAccounts();
      setSelectedAccount(created.id);
      setShowCreateAccount(false);
      setWriteWarning(null);
      setAccountForm({
        name: '',
        broker: '',
        market: accountForm.market,
        baseCurrency: accountForm.baseCurrency,
      });
      setAccountCreateSuccess(language === 'en' ? 'Account created and selected.' : '账户创建成功，已自动切换到该账户。');
    } catch (err) {
      const parsed = getParsedApiError(err);
      setAccountCreateError(parsed.message || '创建账户失败，请稍后重试。');
      setAccountCreateSuccess(null);
    } finally {
      setAccountCreating(false);
    }
  };

  const handleRefresh = async () => {
    await Promise.all([loadAccounts(), loadSnapshotAndRisk(), loadEvents(), loadBrokers()]);
    setPortfolioSignalsRefreshKey((current) => current + 1);
  };

  const handleRefreshFx = async () => {
    if (!hasAccounts || isLoading || fxRefreshing) {
      return;
    }

    const requestedViewKey = refreshViewKey;
    const requestedAccountId = queryAccountId;
    const requestedCostMethod = costMethod;
    const requestedRequestId = refreshContextRef.current.requestId + 1;
    refreshContextRef.current = {
      viewKey: requestedViewKey,
      requestId: requestedRequestId,
    };

    try {
      setFxRefreshing(true);
      setFxRefreshFeedback(null);
      const result = await portfolioApi.refreshFx({
        accountId: requestedAccountId,
      });
      if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return;
      }
      const reloaded = await reloadSnapshotAndRiskForScope(
        requestedViewKey,
        requestedRequestId,
        requestedAccountId,
        requestedCostMethod,
      );
      if (!reloaded || !isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return;
      }
      setFxRefreshFeedback(buildFxRefreshFeedback(result));
    } catch (err) {
      if (!isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        return;
      }
      setError(getParsedApiError(err));
    } finally {
      if (isActiveRefreshContext(requestedViewKey, requestedRequestId)) {
        setFxRefreshing(false);
      }
    }
  };

  const decisionSignalRiskPreviewItems = (risk?.decisionSignalRisk?.items ?? []).slice(0, 3);
  const formatDecisionSignalRiskAction = (signal: Partial<DecisionSignalItem>): string => (
    getDecisionActionLabel(
      signal.action,
      signal.actionLabel,
      null,
      text.alert,
      decisionActionLabels,
    ) ?? text.alert
  );
  const snapshotQualityMessage = snapshot?.dataQuality === 'partial' && snapshot.limitations?.length
    ? snapshot.limitations
      .map((limitation) => formatPortfolioLimitation(limitation, language))
      .join(language === 'en' ? '; ' : '；')
    : null;

  return (
    <div className="portfolio-page mx-auto min-h-screen max-w-[1440px] space-y-5 p-4 md:p-6">
      <section className="space-y-3">
        <div className="space-y-1.5">
          <h1 className="text-xl font-semibold tracking-tight text-foreground md:text-2xl">{text.title}</h1>
          <p className="text-xs leading-5 text-secondary md:text-sm">
            {text.description}
          </p>
        </div>
        {hasAccounts ? (
          <div className="rounded-2xl border border-border bg-card p-3.5 shadow-soft-card">
            <div className="grid grid-cols-1 items-end gap-2.5 xl:grid-cols-[minmax(0,1fr)_220px_280px]">
              <div>
                <label htmlFor="portfolio-account" className="mb-1 block text-xs text-secondary">{text.accountView}</label>
                <select id="portfolio-account"
                  value={String(selectedAccount)}
                  onChange={(e) => setSelectedAccount(e.target.value === 'all' ? 'all' : Number(e.target.value))}
                  className={PORTFOLIO_SELECT_CLASS}
                >
                  <option value="all">{text.allAccounts}</option>
                  {accounts.map((account) => (
                    <option key={account.id} value={account.id}>
                      {account.name} (#{account.id})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="portfolio-cost-method" className="mb-1 block text-xs text-secondary">{text.costMethod}</label>
                <select id="portfolio-cost-method"
                  value={costMethod}
                  onChange={(e) => setCostMethod(e.target.value as PortfolioCostMethod)}
                  className={PORTFOLIO_SELECT_CLASS}
                >
                  <option value="fifo">{text.fifo}</option>
                  <option value="avg">{text.avg}</option>
                </select>
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className="btn-secondary flex-1 text-sm"
                  onClick={() => {
                    setShowCreateAccount((prev) => !prev);
                    setAccountCreateError(null);
                    setAccountCreateSuccess(null);
                  }}
                >
                  {showCreateAccount ? text.collapseCreate : text.createAccount}
                </button>
                <button
                  type="button"
                  onClick={() => void handleRefresh()}
                  disabled={isLoading || fxRefreshing}
                  className="btn-secondary flex-1 text-sm"
                >
                  {isLoading ? text.refreshing : text.refreshData}
                </button>
                <button
                  type="button"
                  onClick={openAccountDeleteDialog}
                  disabled={!canDeleteSelectedAccount}
                  className="btn-secondary flex-1 border-danger/40 text-sm text-danger hover:border-danger/60 hover:bg-danger/10 hover:text-danger disabled:border-border disabled:text-secondary"
                >
                  {accountDeleteLoading ? text.deletingAccount : text.deleteAccount}
                </button>
              </div>
            </div>
          </div>
        ) : accountsLoading ? (
          <p role="status" className="text-sm text-secondary">{text.refreshing}</p>
        ) : !accountsError ? (
          <InlineAlert
            variant="warning"
            className="inline-block rounded-lg px-3 py-2 text-xs shadow-none"
            message={text.noAccounts}
          />
        ) : null}
      </section>

      {accountsError ? <ApiErrorAlert error={accountsError} actionLabel={t('common.retry')} onAction={() => void loadAccounts()} /> : null}
      {error ? <ApiErrorAlert error={error} onDismiss={() => setError(null)} /> : null}
      {riskWarning && !isLoading && !fxRefreshing ? (
        <InlineAlert
          variant="warning"
          title={text.riskDegraded}
          message={riskWarning}
        />
      ) : null}
      {writeWarning ? (
        <InlineAlert
          variant="warning"
          title={text.operationHint}
          message={writeWarning}
        />
      ) : null}
      {positionAnalysisMessage ? (
        <InlineAlert
          variant="success"
          title={text.analysisTask}
          message={positionAnalysisMessage}
        />
      ) : null}

      {(showCreateAccount || (!hasAccounts && !accountsLoading && !accountsError)) ? (
        <Card padding="md">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-foreground">{language === 'en' ? 'New account' : '新建账户'}</h2>
            {hasAccounts ? (
              <button
                type="button"
                className="btn-secondary text-xs px-3 py-1"
                onClick={() => {
                  setShowCreateAccount(false);
                  setAccountCreateError(null);
                  setAccountCreateSuccess(null);
                }}
              >
                收起
              </button>
            ) : (
              <span className="text-xs text-secondary">{language === 'en' ? 'New accounts are selected automatically' : '创建后自动切换到该账户'}</span>
            )}
          </div>
          {accountCreateError ? (
            <InlineAlert
              variant="danger"
              className="mt-2 rounded-lg px-2 py-1 text-xs shadow-none"
              title={language === 'en' ? 'Could not create account' : '创建账户失败'}
              message={accountCreateError}
            />
          ) : null}
          {accountCreateSuccess ? (
            <InlineAlert
              variant="success"
              className="mt-2 rounded-lg px-2 py-1 text-xs shadow-none"
              title={language === 'en' ? 'Account created' : '创建账户成功'}
              message={accountCreateSuccess}
            />
          ) : null}
          <form className="mt-3 grid grid-cols-1 md:grid-cols-2 gap-2" onSubmit={handleCreateAccount}>
            <label className="grid gap-1 text-xs text-secondary md:col-span-2">
              {language === 'en' ? 'Account name (required)' : '账户名称（必填）'}
              <input className={PORTFOLIO_INPUT_CLASS} required value={accountForm.name}
                onChange={(e) => setAccountForm((prev) => ({ ...prev, name: e.target.value }))} />
            </label>
            <label className="grid gap-1 text-xs text-secondary">
              {language === 'en' ? 'Broker (optional)' : '券商（可选）'}
              <input className={PORTFOLIO_INPUT_CLASS} value={accountForm.broker}
                onChange={(e) => setAccountForm((prev) => ({ ...prev, broker: e.target.value }))} />
            </label>
            <label className="grid gap-1 text-xs text-secondary">
              {language === 'en' ? 'Base currency' : '基准币种'}
              <input className={PORTFOLIO_INPUT_CLASS}
                placeholder={ACCOUNT_MARKET_CURRENCIES[accountForm.market]} value={accountCurrency}
                onChange={(e) => setAccountForm((prev) => ({ ...prev, baseCurrency: e.target.value.toUpperCase() }))} />
            </label>
            <label className="grid gap-1 text-xs text-secondary">
              {language === 'en' ? 'Account market' : '账户市场'}
              <select className={PORTFOLIO_SELECT_CLASS} value={accountForm.market}
                onChange={(e) => setAccountForm((prev) => ({ ...prev, market: e.target.value as PortfolioAccountMarket }))}>
                <option value="cn">{language === 'en' ? 'China A shares' : 'A 股'}</option>
                <option value="hk">{language === 'en' ? 'Hong Kong' : '港股'}</option>
                <option value="us">{language === 'en' ? 'United States' : '美股'}</option>
                <option value="jp">{language === 'en' ? 'Japan' : '日股'}</option>
                <option value="kr">{language === 'en' ? 'South Korea' : '韩股'}</option>
                <option value="tw">{language === 'en' ? 'Taiwan' : '台股'}</option>
              </select>
            </label>
            <button type="submit" className="btn-secondary text-sm" disabled={accountCreating}>
              {accountCreating ? (language === 'en' ? 'Creating…' : '创建中…') : (language === 'en' ? 'Create account' : '创建账户')}
            </button>
          </form>
        </Card>
      ) : null}

      {snapshotQualityMessage ? (
        <InlineAlert
          variant="warning"
          title={text.snapshotPartialTitle}
          message={snapshotQualityMessage}
          className="rounded-xl px-3 py-2 text-xs shadow-none"
        />
      ) : null}

      {snapshot && (positionRows.length > 0 || missingFx || staleFx) ? (
        <section className="rounded-xl border border-border bg-surface/55 p-4" aria-label={riskDashboardText.quoteCoverage}>
          <h2 className="text-sm font-semibold text-foreground">{riskDashboardText.quoteCoverage}</h2>
          <div className="mt-1 space-y-1 text-sm text-secondary" role="status">
            <p>{formatUiText(riskDashboardText.quoteCoverageDetail, {
              fresh: positionRows.length - missingQuotes - historicalQuotes,
              total: positionRows.length,
              historical: historicalQuotes,
              missing: missingQuotes,
              valued: valuedPositions,
            })}</p>
            <p>{formatUiText(riskDashboardText.snapshotDate, { date: snapshot.asOf })}</p>
            {missingFx || staleFx ? <p className="text-warning">{missingFx ? riskDashboardText.fxUnavailable : riskDashboardText.fxEstimated}</p> : null}
          </div>
        </section>
      ) : null}

      <section className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3" aria-busy={isLoading}>
        <Card variant="gradient" padding="md">
          <p className="text-xs text-secondary">{valuationPartial ? riskDashboardText.partialEquity : valuationEstimated ? riskDashboardText.estimatedEquity : text.totalEquity}</p>
          <p className="mt-1 text-xl font-semibold text-foreground">{formatMoney(valuation?.totalEquity, valuationCurrency)}</p>
        </Card>
        <Card variant="gradient" padding="md">
          <p className="text-xs text-secondary">{marketValueLabel}</p>
          <p className="mt-1 text-xl font-semibold text-foreground">{formatMoney(exposureTotal, valuationCurrency)}</p>
        </Card>
        <Card variant="gradient" padding="md">
          <p className="text-xs text-secondary">{missingFx ? riskDashboardText.partialCash : staleFx ? riskDashboardText.estimatedCash : text.totalCash}</p>
          <p className="mt-1 text-xl font-semibold text-foreground">{formatMoney(valuation?.totalCash, valuationCurrency)}</p>
        </Card>
        <Card variant="gradient" padding="md">
          <div className="flex items-start justify-between gap-3">
            <p className="text-xs text-secondary">{text.fxStatus}</p>
            <button
              type="button"
              className="btn-secondary !px-3 !py-1 !text-xs shrink-0"
              onClick={() => void handleRefreshFx()}
              disabled={!hasAccounts || isLoading || fxRefreshing}
            >
              {fxRefreshing ? text.refreshing : text.refreshFx}
            </button>
          </div>
          <div className="mt-2">{!hasAccounts
            ? <Badge variant="default">{language === 'en' ? 'No account' : '暂无账户'}</Badge>
            : missingFx
            ? <Badge variant="warning">{riskDashboardText.unavailable}</Badge>
            : valuation?.fxStale === true
              ? <Badge variant="warning">{text.stale}</Badge>
              : valuation?.fxStale === false
              ? <Badge variant="success">{text.latest}</Badge>
              : <Badge variant="default">{riskDashboardText.unavailable}</Badge>}</div>
          {fxRefreshFeedback ? (
            <InlineAlert
              variant={getFxRefreshFeedbackVariant(fxRefreshFeedback.tone)}
              title={text.fxRefreshResult}
              message={fxRefreshFeedback.text}
              className="mt-3 rounded-xl px-3 py-2 text-xs shadow-none"
            />
          ) : null}
        </Card>
      </section>

      <EarningsCalendar stockCodes={earningsStockCodes} scopeKey={String(selectedAccount)} />

      <section>
        <Card padding="md">
          <div className="mb-4 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-cyan" />
              <h2 className="text-sm font-semibold text-foreground">{riskDashboardText.title}</h2>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-secondary">
              <span>{riskDashboardText.positions}: {positionCount}</span>
              <span>{marketValueLabel}: {formatMoney(exposureTotal, valuationCurrency)}</span>
            </div>
          </div>
          <div className="grid gap-4 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,0.75fr)]">
            <div className="min-w-0">
              <div className="mb-2 flex items-center gap-2 text-xs font-semibold text-secondary">
                <AlertTriangle className="h-3.5 w-3.5 text-warning" />
                {riskDashboardText.riskFlags}
              </div>
              <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
                {portfolioRiskFlags.map((flag) => (
                  <PortfolioRiskFlagCard key={flag.key} flag={flag} text={riskDashboardText} />
                ))}
              </div>
            </div>
            <div className="grid min-w-0 gap-3 md:grid-cols-2 xl:grid-cols-1">
              <div className="mb-[-0.25rem] hidden items-center gap-2 text-xs font-semibold text-secondary xl:flex">
                <Layers3 className="h-3.5 w-3.5 text-cyan" />
                {riskDashboardText.marketExposure} / {riskDashboardText.currencyExposure}
              </div>
              <PortfolioExposureList
                title={riskDashboardText.marketExposure}
                rows={marketExposureRows}
                currency={valuationCurrency || 'CNY'}
                emptyLabel={exposureEmptyLabel}
                positionLabel={riskDashboardText.positions}
              />
              <PortfolioExposureList
                title={riskDashboardText.currencyExposure}
                rows={currencyExposureRows}
                currency={valuationCurrency || 'CNY'}
                emptyLabel={exposureEmptyLabel}
                positionLabel={riskDashboardText.positions}
              />
            </div>
          </div>
        </Card>
      </section>

      {risk?.sectorDailyPnl ? <PortfolioSectorDailyPnl data={risk.sectorDailyPnl} language={language} /> : null}

      <section className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <Card className="xl:col-span-2" padding="md">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold text-foreground">{text.positionsTitle}</h2>
            <span className="text-xs text-secondary">{formatUiText(text.countItems, { count: positionCount })}</span>
          </div>
          {positionRows.length > 0 ? (
            <button type="button" className="btn-secondary mb-3 md:hidden" aria-expanded={showPositionDetails}
              aria-controls="portfolio-positions-table" onClick={() => setShowPositionDetails((value) => !value)}>
              {showPositionDetails ? riskDashboardText.hidePositionDetails : riskDashboardText.showPositionDetails}
            </button>
          ) : null}
          {portfolioSignalsWarning ? (
            <InlineAlert
              variant="warning"
              title={t('decisionSignals.portfolioWarningTitle')}
              message={portfolioSignalsWarning}
              className="mb-3 rounded-xl px-3 py-2 text-xs shadow-none"
            />
          ) : null}
          {snapshot === null && snapshotFailureViewKey !== refreshViewKey ? (
            <p role="status" className="px-4 py-8 text-center text-sm text-secondary">{text.refreshing}</p>
          ) : snapshot === null ? (
            <EmptyState
              title={riskDashboardText.snapshotUnavailable}
              description={riskDashboardText.snapshotUnavailableDescription}
              className="border-none bg-transparent px-4 py-8 shadow-none"
            />
          ) : positionRows.length === 0 ? (
            <EmptyState
              title={text.noPositionsTitle}
              description={text.noPositionsDescription}
              className="border-none bg-transparent px-4 py-8 shadow-none"
            />
          ) : (
            <div className="overflow-x-auto rounded-lg focus-visible:outline-2 focus-visible:outline-cyan" tabIndex={0} role="region" aria-label={text.positionsTitle}>
              <table id="portfolio-positions-table" className={`w-full text-sm ${showPositionDetails ? 'min-w-[860px]' : 'md:min-w-[860px]'}`}>
                <thead className="border-b border-border text-xs text-secondary">
                  <tr>
                    <th scope="col" className={`text-left py-2 pr-2 ${financialColumn}`}>{text.account}</th>
                    <th className="text-left py-2 pr-2">{text.code}</th>
                    <th scope="col" className={`text-right py-2 pr-2 ${financialColumn}`}>{text.quantity}</th>
                    <th scope="col" className={`text-right py-2 pr-2 ${financialColumn}`}>{text.avgCost}</th>
                    <th scope="col" className="text-right py-2 pr-2">{text.lastPrice}</th>
                    <th scope="col" className={`text-right py-2 pr-2 ${financialColumn}`}>{text.marketValue}</th>
                    <th scope="col" className={`text-right py-2 pr-3 ${financialColumn}`}>{text.unrealizedPnl}</th>
                    <th scope="col" className={`text-right py-2 pr-3 ${financialColumn}`}>{text.returnPct}</th>
                    <th scope="col" className="min-w-[5.25rem] py-2 pr-2 text-right md:min-w-[11rem]">{t('decisionSignals.portfolioColumn')}</th>
                    <th className="w-20 text-right py-2">{text.action}</th>
                  </tr>
                </thead>
                <tbody>
                  {positionRows.map((row) => {
                    const rowKey = `${row.accountId}-${row.symbol}-${row.market}`;
                    const usTicker = row.market === 'us' ? getUsQuoteKey(row.symbol) : '';
                    const analyzing = positionAnalysisLoadingKey === rowKey;
                    const usingSnapshotSignal = Boolean(row.decisionSignalState);
                    const legacySignal = usingSnapshotSignal ? undefined
                      : signalResults?.get(toPositionSignalLookupKey(row.symbol, toDecisionSignalMarket(row.market)));
                    const signalState = row.decisionSignalState ?? (!snapshotMatchesAccountScope || legacySignal?.error
                      ? 'unavailable' : legacySignal?.item ? 'active' : 'none');
                    const item = signalState === 'active' || signalState === 'historical'
                      ? (usingSnapshotSignal ? row.decisionSignal ?? undefined : legacySignal?.item) : undefined;
                    const sourceReportId = item?.sourceType === 'analysis' || item?.sourceType === 'agent'
                      ? item.sourceReportId ?? undefined : undefined;
                    return (
                    <tr key={rowKey} className="border-b border-border/60 transition-colors hover:bg-hover/40">
                      <td className={`py-2 pr-2 text-secondary ${financialColumn}`}>{row.accountName}</td>
                      <th scope="row" className="py-2 pr-2 text-left font-mono font-normal text-foreground">
                        {row.symbol}
                        {!showPositionDetails ? <span className="block text-xs text-secondary md:hidden">{row.accountName}</span> : null}
                      </th>
                      <td className={`py-2 pr-2 text-right ${financialColumn}`}>{row.quantity.toFixed(2)}</td>
                      <td className={`py-2 pr-2 text-right ${financialColumn}`}>{row.avgCost.toFixed(4)}</td>
                      <td className="py-2 pr-2 text-right">
                        <div>{formatPositionPrice(row)}</div>
                        <div className={`text-[11px] ${hasPositionPrice(row) && !row.priceStale ? 'text-secondary' : 'text-warning'}`}>
                          {getPositionPriceLabel(row, language)}
                        </div>
                      </td>
                      <td className={`py-2 pr-2 text-right ${financialColumn}`}>
                        {formatPositionMoney(row.marketValueBase, row)}
                        {row.fxAvailable === false ? <div className="text-xs text-warning">{riskDashboardText.rowFxUnavailable}</div> : null}
                      </td>
                      <td
                        className={`py-2 pr-3 text-right ${financialColumn} ${
                          hasPositionPrice(row) && row.fxAvailable !== false
                            ? row.unrealizedPnlBase >= 0
                              ? 'text-success'
                              : 'text-danger'
                            : 'text-secondary'
                        }`}
                      >
                        {formatPositionMoney(row.unrealizedPnlBase, row)}
                      </td>
                      <td
                        className={`py-2 pr-3 text-right ${financialColumn} ${
                          hasPositionPrice(row) && row.fxAvailable !== false && row.unrealizedPnlPct !== null && row.unrealizedPnlPct !== undefined
                            ? row.unrealizedPnlPct >= 0
                              ? 'text-success'
                              : 'text-danger'
                            : 'text-secondary'
                        }`}
                      >
                        {hasPositionPrice(row) && row.fxAvailable !== false ? formatSignedPct(row.unrealizedPnlPct) : '--'}
                      </td>
                      <td className="py-2 pr-2 text-right align-top">
                        <PortfolioSignalSummary
                          item={item}
                          state={signalState}
                          loading={!usingSnapshotSignal && portfolioSignalsLoading}
                          holdingAdvice={usingSnapshotSignal && sourceReportId ? row.holdingAdvice : undefined}
                          onOpenReport={sourceReportId ? () => setHoldingSignalReport({ recordId: sourceReportId, stockCode: row.symbol }) : undefined}
                          compactOnMobile={!showPositionDetails}
                        />
                      </td>
                      <td className="py-2 text-right">
                        <div className="inline-flex items-center gap-1 whitespace-nowrap">
                          {snapshotMatchesAccountScope && usTicker && !US_INDEX_CODES.has(usTicker) ? <>
                            <PositionEarningsAction key={`${refreshViewKey}:earnings`} stockCode={row.symbol} />
                            <StockMarketStructureButton key={`${refreshViewKey}:structure`} scope={{ stockCode: row.symbol }} compact />
                          </> : null}
                          <button
                            type="button"
                            onClick={() => void handleAnalyzePosition(row)}
                            disabled={analyzing}
                            className="btn-secondary px-2 py-1 text-xs disabled:cursor-wait disabled:opacity-60"
                          >
                            {analyzing ? text.submitting : text.analyze}
                          </button>
                        </div>
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Card>

        <Card padding="md">
          <h2 className="text-sm font-semibold text-foreground mb-3">{concentrationTitle}</h2>
          {hasConcentrationResult && sectorCoverageTotal > 0 ? (
            <div className="mb-3 space-y-1 text-xs text-secondary">
              <p>{formatUiText(riskDashboardText.sectorCoverage, {
                classified: classifiedCount ?? 0, unclassified: unclassifiedCount ?? 0, total: sectorCoverageTotal,
              })}</p>
              {classifiedMarketValuePct != null ? (
                <p>{formatUiText(riskDashboardText.sectorValueCoverage, { pct: formatPct(classifiedMarketValuePct) })}</p>
              ) : null}
              {sectorSources.length > 0 ? <p>{formatUiText(riskDashboardText.sectorSources, { sources: sectorSources.join(' · ') })}</p> : null}
              {sectorCoverageReasons.length > 0 ? <p>{sectorCoverageReasons.join(' · ')}</p> : null}
              {partialSectorLeader ? (
                <p className="font-medium text-foreground">
                  {formatUiText(riskDashboardText.sectorPartialLeader, { sector: partialSectorLeader.sector })}
                  {' · '}{formatUiText(riskDashboardText.sectorPortfolioWeight, { pct: formatPct(partialSectorLeader.weightPct) })}
                </p>
              ) : null}
            </div>
          ) : null}
          {concentrationState === 'ranking' ? (
            <>
              <p className="mb-3 text-xs text-secondary">{riskDashboardText.concentrationRanking}</p>
              <ul className="space-y-3">
                {concentrationWeightRows.map(({ name, value }) => (
                  <li key={name}>
                    <div className="mb-1 flex justify-between gap-3 text-sm">
                      <span className="min-w-0 break-words text-foreground">{name}</span>
                      <span className="shrink-0 tabular-nums text-secondary">{formatPct(value)}</span>
                    </div>
                    <div className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden="true">
                      <div className="h-full rounded-full bg-primary" style={{ width: `${value}%` }} data-testid="portfolio-weight-bar" />
                    </div>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {concentrationState === 'loading' ? (
            <p role="status" className="py-4 text-sm text-secondary">{riskDashboardText.concentrationLoading}</p>
          ) : null}
          {concentrationState === 'riskError' || concentrationState === 'snapshotError' ? (
            <div className="space-y-3 py-4">
              <p className="text-sm font-medium text-foreground">
                {concentrationState === 'riskError' ? riskDashboardText.concentrationRiskFailed : riskDashboardText.concentrationSnapshotFailed}
              </p>
              <button type="button" className="btn-secondary min-h-11 px-3 py-1.5 text-xs" onClick={() => void loadSnapshotAndRisk()}>
                {concentrationState === 'riskError' ? riskDashboardText.concentrationRetryRisk : t('common.retry')}
              </button>
            </div>
          ) : null}
          {concentrationState === 'empty' ? (
            <p className="py-4 text-sm text-secondary">{riskDashboardText.concentrationEmpty}</p>
          ) : null}
          {concentrationState === 'incomplete' ? (
            <div className="space-y-1 py-4">
              <p className="text-sm font-medium text-foreground">{riskDashboardText.concentrationIncomplete}</p>
              <p className="text-xs text-secondary">
                {formatUiText(riskDashboardText.concentrationValuationCoverage, { valued: valuedPositions, total: positionRows.length })}
              </p>
              {concentrationReasons.map((reason) => reason ? <p key={reason} className="text-xs text-secondary">{reason}</p> : null)}
            </div>
          ) : null}
          {concentrationState === 'unavailable' ? (
            <p className="py-4 text-sm text-secondary">{riskDashboardText.concentrationUnavailable}</p>
          ) : null}
          <div className="mt-3 text-xs text-secondary space-y-1">
            {concentrationState === 'ranking' ? (
              <div>{text.displayScope}: {concentrationMode === 'sector' ? text.sectorDimension : text.positionDimensionFallback}</div>
            ) : null}
            {hasConcentrationResult ? (
              <div>{text.sectorAlert}: {riskAvailability.sectorConcentration ? (risk?.sectorConcentration?.alert ? text.yes : text.no) : riskDashboardText.unavailable}</div>
            ) : null}
            {concentrationState === 'ranking' && !hasCurrentSectorDiagnostics && concentrationMode === 'position' && positionRows.some((row) => row.market.toLowerCase() !== 'cn') ? (
              <p>{riskDashboardText.nonLocalSector}</p>
            ) : null}
            {hasConcentrationResult ? (
              <div>{text.topWeight}: {formatPct(concentrationTopWeight)}</div>
            ) : null}
          </div>
        </Card>
      </section>

      {writeBlocked && hasAccounts ? (
        <InlineAlert
          variant="warning"
          className="rounded-lg px-3 py-2 text-xs shadow-none"
          message={text.writeBlocked}
        />
      ) : null}

      <section className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-2">{text.drawdownMonitor}</h3>
          <div className="text-xs text-secondary space-y-1">
            {!riskAvailability.drawdown && drawdownReason ? <p className="font-medium text-foreground">{drawdownReason}</p> : null}
            {drawdown?.method === 'cashflow_adjusted_end_of_period' ? (
              <p>{language === 'en' ? 'Investment drawdown, adjusted for deposits and withdrawals' : '投资回撤已剔除入金和出金影响'}</p>
            ) : null}
            <div>{text.maxDrawdown}: {riskAvailability.drawdown ? formatPct(drawdown?.maxDrawdownPct) : '--'}</div>
            <div>{text.currentDrawdown}: {riskAvailability.drawdown ? formatPct(drawdown?.currentDrawdownPct) : '--'}</div>
            <div>{text.alert}: {riskAvailability.drawdown ? (drawdown?.alert ? text.yes : text.no) : riskDashboardText.unavailable}</div>
            {isCount(drawdown?.seriesPoints) ? (
              <p>
                {formatUiText(riskDashboardText.drawdownPoints, { count: drawdown.seriesPoints })}
                {drawdownDateRange ? ` · ${drawdownDateRange}` : null}
              </p>
            ) : null}
            {isCount(drawdown?.excludedMissingPriceDates) && drawdown.excludedMissingPriceDates > 0 ? (
              <p>{formatUiText(riskDashboardText.drawdownMissingPriceDates, { count: drawdown.excludedMissingPriceDates })}</p>
            ) : null}
            {isCount(drawdown?.excludedMissingFxDates) && drawdown.excludedMissingFxDates > 0 ? (
              <p>{formatUiText(riskDashboardText.drawdownMissingFxDates, { count: drawdown.excludedMissingFxDates })}</p>
            ) : null}
          </div>
        </Card>
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-2">{text.stopLossWarning}</h3>
          <div className="text-xs text-secondary space-y-1">
            <div>{text.triggeredCount}: {riskAvailability.stopLoss ? (risk?.stopLoss?.triggeredCount ?? 0) : '--'}</div>
            <div>{text.nearCount}: {riskAvailability.stopLoss ? (risk?.stopLoss?.nearCount ?? 0) : '--'}</div>
            <div>{text.alert}: {riskAvailability.stopLoss
              ? risk?.stopLoss?.nearAlert ? text.yes : (risk?.stopLoss?.unavailableCount ?? 0) > 0 ? riskDashboardText.partialAssessment : text.no
              : riskDashboardText.unavailable}</div>
            {risk?.stopLoss?.evaluatedCount != null && risk.stopLoss.unavailableCount != null ? (
              <div>{formatUiText(riskDashboardText.stopLossCoverage, {
                evaluated: risk.stopLoss.evaluatedCount,
                unavailable: risk.stopLoss.unavailableCount,
              })}</div>
            ) : null}
          </div>
        </Card>
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-2">{text.scope}</h3>
          <div className="text-xs text-secondary space-y-1">
            <div>{text.accountCount}: {snapshot?.accountCount ?? '--'}</div>
            <div>{text.currency}: {valuationCurrency || '--'}</div>
            <div>{text.costMethodShort}: {(snapshot?.costMethod || costMethod).toUpperCase()}</div>
          </div>
        </Card>
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-2">{text.aiRiskSignals}</h3>
          <div className="text-xs text-secondary space-y-1">
            {!riskAvailability.decisionSignalRisk ? (
              <div className="text-warning">{text.aiRiskUnavailable}</div>
            ) : (
              <>
                <div>{text.aiRiskTotal}: {risk?.decisionSignalRisk?.total ?? 0}</div>
                <div>
                  {text.sellSignals}: {risk?.decisionSignalRisk?.actions?.sell ?? 0} · {text.reduceSignals}: {risk?.decisionSignalRisk?.actions?.reduce ?? 0} · {text.alertSignals}: {risk?.decisionSignalRisk?.actions?.alert ?? 0}
                </div>
                {decisionSignalRiskPreviewItems.length > 0 ? (
                  <div className="space-y-1 pt-1">
                    {decisionSignalRiskPreviewItems.map((item) => (
                      <div key={`${item.accountId ?? 'all'}-${item.market}-${item.symbol}-${item.signal.id ?? item.signal.action}`} className="truncate text-foreground">
                        {item.symbol} · {formatDecisionSignalRiskAction(item.signal)}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div>{text.noAiRiskSignals}</div>
                )}
              </>
            )}
          </div>
        </Card>
      </section>

      <section className="grid grid-cols-1 xl:grid-cols-3 gap-3">
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">手工录入：交易</h3>
          <form className="space-y-2" onSubmit={handleTradeSubmit}>
            <input className={PORTFOLIO_INPUT_CLASS} placeholder={(writableAccount?.market ?? accountForm.market) === 'us' ? 'AAPL' : '600519'} aria-label={language === 'en' ? 'Stock symbol' : '股票代码'} value={tradeForm.symbol}
              onChange={(e) => setTradeForm((prev) => ({ ...prev, symbol: e.target.value }))} required />
            <div className="grid grid-cols-2 gap-2">
              <input className={PORTFOLIO_INPUT_CLASS} type="date" aria-label={language === 'en' ? 'Trade date' : '交易日期'} value={tradeForm.tradeDate}
                onChange={(e) => setTradeForm((prev) => ({ ...prev, tradeDate: e.target.value }))} required />
              <select className={PORTFOLIO_SELECT_CLASS} aria-label={language === 'en' ? 'Trade side' : '交易方向'} value={tradeForm.side}
                onChange={(e) => setTradeForm((prev) => ({ ...prev, side: e.target.value as PortfolioSide }))}>
                <option value="buy">买入</option>
                <option value="sell">卖出</option>
              </select>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <input className={PORTFOLIO_INPUT_CLASS} type="number" min="0" step="0.0001" placeholder="数量（必填）" aria-label={language === 'en' ? 'Quantity' : '成交数量'} value={tradeForm.quantity}
                onChange={(e) => setTradeForm((prev) => ({ ...prev, quantity: e.target.value }))} required />
              <input className={PORTFOLIO_INPUT_CLASS} type="number" min="0" step="0.0001" placeholder="成交价（必填）" aria-label={language === 'en' ? 'Execution price' : '成交价'} value={tradeForm.price}
                onChange={(e) => setTradeForm((prev) => ({ ...prev, price: e.target.value }))} required />
            </div>
            <div className="grid grid-cols-2 gap-2">
              <input className={PORTFOLIO_INPUT_CLASS} type="number" min="0" step="0.0001" placeholder="手续费（可选）" aria-label={language === 'en' ? 'Fee' : '手续费'} value={tradeForm.fee}
                onChange={(e) => setTradeForm((prev) => ({ ...prev, fee: e.target.value }))} />
              <input className={PORTFOLIO_INPUT_CLASS} type="number" min="0" step="0.0001" placeholder="税费（可选）" aria-label={language === 'en' ? 'Tax' : '税费'} value={tradeForm.tax}
                onChange={(e) => setTradeForm((prev) => ({ ...prev, tax: e.target.value }))} />
            </div>
            <p className="text-xs text-secondary">手续费和税费可留空，系统将按 0 处理。</p>
            <button type="submit" className="btn-secondary w-full" disabled={!writableAccountId}>提交交易</button>
          </form>
        </Card>

        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">手工录入：资金流水</h3>
          <form className="space-y-2" onSubmit={handleCashSubmit}>
            <div className="grid grid-cols-2 gap-2">
              <input className={PORTFOLIO_INPUT_CLASS} type="date" aria-label={language === 'en' ? 'Cash transaction date' : '资金流水日期'} value={cashForm.eventDate}
                onChange={(e) => setCashForm((prev) => ({ ...prev, eventDate: e.target.value }))} required />
              <select className={PORTFOLIO_SELECT_CLASS} aria-label={language === 'en' ? 'Cash direction' : '资金方向'} value={cashForm.direction}
                onChange={(e) => setCashForm((prev) => ({ ...prev, direction: e.target.value as PortfolioCashDirection }))}>
                <option value="in">流入</option>
                <option value="out">流出</option>
              </select>
            </div>
            <input className={PORTFOLIO_INPUT_CLASS} type="number" min="0" step="0.0001" placeholder="金额"
              aria-label={language === 'en' ? 'Amount' : '金额'} value={cashForm.amount} onChange={(e) => setCashForm((prev) => ({ ...prev, amount: e.target.value }))} required />
            <input className={PORTFOLIO_INPUT_CLASS} placeholder={`币种（可选，默认 ${writableAccount?.baseCurrency || '账户基准币'}）`} aria-label={language === 'en' ? 'Currency' : '币种'} value={cashForm.currency}
              onChange={(e) => setCashForm((prev) => ({ ...prev, currency: e.target.value }))} />
            <button type="submit" className="btn-secondary w-full" disabled={!writableAccountId}>提交资金流水</button>
          </form>
        </Card>

        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">手工录入：公司行为</h3>
          <form className="space-y-2" onSubmit={handleCorporateSubmit}>
            <input className={PORTFOLIO_INPUT_CLASS} placeholder="股票代码" aria-label={language === 'en' ? 'Stock symbol' : '股票代码'} value={corpForm.symbol}
              onChange={(e) => setCorpForm((prev) => ({ ...prev, symbol: e.target.value }))} required />
            <div className="grid grid-cols-2 gap-2">
              <input className={PORTFOLIO_INPUT_CLASS} type="date" aria-label={language === 'en' ? 'Corporate action date' : '公司行为日期'} value={corpForm.effectiveDate}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, effectiveDate: e.target.value }))} required />
              <select className={PORTFOLIO_SELECT_CLASS} aria-label={language === 'en' ? 'Corporate action type' : '公司行为类型'} value={corpForm.actionType}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, actionType: e.target.value as PortfolioCorporateActionType }))}>
                <option value="cash_dividend">现金分红</option>
                <option value="split_adjustment">拆并股调整</option>
              </select>
            </div>
            {corpForm.actionType === 'cash_dividend' ? (
              <input className={PORTFOLIO_INPUT_CLASS} type="number" min="0" step="0.000001" placeholder="每股分红"
                aria-label={language === 'en' ? 'Cash dividend per share' : '每股现金分红'} value={corpForm.cashDividendPerShare}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, cashDividendPerShare: e.target.value, splitRatio: '' }))} required />
            ) : (
              <input className={PORTFOLIO_INPUT_CLASS} type="number" min="0" step="0.000001" placeholder="拆并股比例"
                aria-label={language === 'en' ? 'Split ratio' : '拆并股比例'} value={corpForm.splitRatio}
                onChange={(e) => setCorpForm((prev) => ({ ...prev, splitRatio: e.target.value, cashDividendPerShare: '' }))} required />
            )}
            <button type="submit" className="btn-secondary w-full" disabled={!writableAccountId}>提交企业行为</button>
          </form>
        </Card>
      </section>

      <section className="grid grid-cols-1 xl:grid-cols-2 gap-3">
        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">券商 CSV 导入</h3>
          <div className="space-y-2">
            {brokerLoadWarning ? (
              <InlineAlert
                variant="warning"
                className="rounded-lg px-2 py-1 text-xs shadow-none"
                message={brokerLoadWarning}
              />
            ) : null}
            <div className="grid grid-cols-2 gap-2">
              <select className={PORTFOLIO_SELECT_CLASS} value={selectedBroker}
                aria-label={language === 'en' ? 'CSV broker' : 'CSV 券商'} onChange={(e) => setSelectedBroker(e.target.value)}>
                {brokers.length > 0 ? (
                  brokers.map((item) => <option key={item.broker} value={item.broker}>{formatBrokerLabel(item.broker, item.displayName)}</option>)
                ) : (
                  <option value="huatai">huatai（华泰）</option>
                )}
              </select>
              <label className={`${PORTFOLIO_FILE_PICKER_CLASS} focus-within:outline-2 focus-within:outline-cyan`}>
                {language === 'en' ? 'Choose CSV file' : '选择 CSV'}
                <input type="file" accept=".csv" className="sr-only"
                  onChange={(e) => setCsvFile(e.target.files && e.target.files[0] ? e.target.files[0] : null)} />
              </label>
            </div>
            <div className="flex items-center gap-2 text-xs text-secondary">
              <input id="csv-dry-run" type="checkbox" checked={csvDryRun} onChange={(e) => setCsvDryRun(e.target.checked)} />
              <label htmlFor="csv-dry-run">仅预演（不写入）</label>
            </div>
            <div className="flex gap-2">
              <button type="button" className="btn-secondary flex-1" disabled={!csvFile || csvParsing} onClick={() => void handleParseCsv()}>
                {csvParsing ? '解析中...' : '解析文件'}
              </button>
              <button type="button" className="btn-secondary flex-1"
                disabled={!csvFile || !writableAccountId || csvCommitting} onClick={() => void handleCommitCsv()}>
                {csvCommitting ? '提交中...' : '提交导入'}
              </button>
            </div>
            {csvParseResult ? (
              <InlineAlert
                variant={getCsvParseVariant(csvParseResult)}
                title="CSV 解析结果"
                message={`有效 ${csvParseResult.recordCount} 条，跳过 ${csvParseResult.skippedCount} 条，错误 ${csvParseResult.errorCount} 条。`}
                className="rounded-lg px-3 py-2 text-xs shadow-none"
              />
            ) : null}
            {csvCommitResult ? (
              <InlineAlert
                variant={getCsvCommitVariant(csvCommitResult, csvCommitResult.dryRun)}
                title={csvCommitResult.dryRun ? 'CSV 预演结果' : 'CSV 提交结果'}
                message={`${csvCommitResult.dryRun ? '预演检查' : '实际写入'}：写入 ${csvCommitResult.insertedCount} 条，重复 ${csvCommitResult.duplicateCount} 条，失败 ${csvCommitResult.failedCount} 条。`}
                className="rounded-lg px-3 py-2 text-xs shadow-none"
              />
            ) : null}
          </div>
        </Card>

        <Card padding="md">
          <h3 className="text-sm font-semibold text-foreground mb-3">事件记录</h3>
          <div className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <select className={PORTFOLIO_SELECT_CLASS} value={eventType} aria-label={language === 'en' ? 'Event type' : '流水类型'} onChange={(e) => setEventType(e.target.value as EventType)}>
                <option value="trade">交易流水</option>
                <option value="cash">资金流水</option>
                <option value="corporate">公司行为</option>
              </select>
              <button type="button" className="btn-secondary text-sm" onClick={() => void loadEvents()} disabled={eventLoading}>
                {eventLoading ? '加载中...' : '刷新流水'}
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2">
              <input className={PORTFOLIO_INPUT_CLASS} type="date" aria-label={language === 'en' ? 'From date' : '起始日期'} value={eventDateFrom} onChange={(e) => setEventDateFrom(e.target.value)} />
              <input className={PORTFOLIO_INPUT_CLASS} type="date" aria-label={language === 'en' ? 'To date' : '截止日期'} value={eventDateTo} onChange={(e) => setEventDateTo(e.target.value)} />
            </div>
            {(eventType === 'trade' || eventType === 'corporate') ? (
              <input className={PORTFOLIO_INPUT_CLASS} placeholder="按股票代码筛选" value={eventSymbol}
                aria-label={language === 'en' ? 'Filter events by symbol' : '按股票代码筛选流水'}
                onChange={(e) => setEventSymbol(e.target.value)} />
            ) : null}
            {eventType === 'trade' ? (
              <select className={PORTFOLIO_SELECT_CLASS} value={eventSide} aria-label={language === 'en' ? 'Buy or sell' : '买卖方向'}
                onChange={(e) => setEventSide(e.target.value as '' | PortfolioSide)}>
                <option value="">全部买卖方向</option>
                <option value="buy">买入</option>
                <option value="sell">卖出</option>
              </select>
            ) : null}
            {eventType === 'cash' ? (
              <select className={PORTFOLIO_SELECT_CLASS} value={eventDirection}
                aria-label={language === 'en' ? 'Cash event direction' : '资金流水方向'}
                onChange={(e) => setEventDirection(e.target.value as '' | PortfolioCashDirection)}>
                <option value="">全部资金方向</option>
                <option value="in">流入</option>
                <option value="out">流出</option>
              </select>
            ) : null}
            {eventType === 'corporate' ? (
              <select className={PORTFOLIO_SELECT_CLASS} value={eventActionType}
                aria-label={language === 'en' ? 'Corporate action filter' : '公司行为筛选'}
                onChange={(e) => setEventActionType(e.target.value as '' | PortfolioCorporateActionType)}>
                <option value="">全部公司行为</option>
                <option value="cash_dividend">现金分红</option>
                <option value="split_adjustment">拆并股调整</option>
              </select>
            ) : null}
            <div className="text-[11px] text-secondary">
              {writeBlocked ? '删除修正仅在单账户视图可用。请先选择具体账户后再删除错误流水。' : '如有错误流水，可直接删除后重新录入。'}
            </div>
            <div tabIndex={0} role="region" aria-label={language === 'en' ? 'Event records' : '事件记录'} aria-busy={eventLoading}
              className="max-h-64 overflow-auto rounded-xl border border-border p-2.5 focus-visible:outline-2 focus-visible:outline-primary">
              {eventLoading ? <p role="status" className="p-2 text-sm text-secondary">{text.refreshing}</p> : null}
              {activeEventView?.status === 'error' ? (
                <ApiErrorAlert error={activeEventView.error} actionLabel={t('common.retry')} onAction={() => void loadEvents()} />
              ) : null}
              {eventReady && eventType === 'trade' && tradeEvents.map((item) => (
                <div key={`t-${item.id}`} className="flex items-start justify-between gap-3 border-b border-border/60 py-2 text-xs text-secondary last:border-b-0">
                  <div className="min-w-0 tabular-nums">
                    {item.tradeDate} {formatSideLabel(item.side)} {item.symbol} 数量={item.quantity} 价格={item.price}
                  </div>
                  {item.accountId === writableAccountId ? (
                    <button
                      type="button"
                      className="btn-secondary shrink-0 !px-3 !py-1 !text-[11px]"
                      onClick={() => openDeleteDialog({
                        eventType: 'trade',
                        id: item.id,
                        accountId: item.accountId,
                        message: `确认删除 ${item.tradeDate} 的${formatSideLabel(item.side)}流水 ${item.symbol}（数量 ${item.quantity}，价格 ${item.price}）吗？`,
                      })}
                    >
                      删除
                    </button>
                  ) : null}
                </div>
              ))}
              {eventReady && eventType === 'cash' && cashEvents.map((item) => (
                <div key={`c-${item.id}`} className="flex items-start justify-between gap-3 border-b border-border/60 py-2 text-xs text-secondary last:border-b-0">
                  <div className="min-w-0 tabular-nums">
                    {item.eventDate} {formatCashDirectionLabel(item.direction)} {item.amount} {item.currency}
                  </div>
                  {item.accountId === writableAccountId ? (
                    <button
                      type="button"
                      className="btn-secondary shrink-0 !px-3 !py-1 !text-[11px]"
                      onClick={() => openDeleteDialog({
                        eventType: 'cash',
                        id: item.id,
                        accountId: item.accountId,
                        message: `确认删除 ${item.eventDate} 的资金流水（${formatCashDirectionLabel(item.direction)} ${item.amount} ${item.currency}）吗？`,
                      })}
                    >
                      删除
                    </button>
                  ) : null}
                </div>
              ))}
              {eventReady && eventType === 'corporate' && corporateEvents.map((item) => (
                <div key={`ca-${item.id}`} className="flex items-start justify-between gap-3 border-b border-border/60 py-2 text-xs text-secondary last:border-b-0">
                  <div className="min-w-0">
                    {item.effectiveDate} {formatCorporateActionLabel(item.actionType)} {item.symbol}
                  </div>
                  {item.accountId === writableAccountId ? (
                    <button
                      type="button"
                      className="btn-secondary shrink-0 !px-3 !py-1 !text-[11px]"
                      onClick={() => openDeleteDialog({
                        eventType: 'corporate',
                        id: item.id,
                        accountId: item.accountId,
                        message: `确认删除 ${item.effectiveDate} 的公司行为 ${formatCorporateActionLabel(item.actionType)}（${item.symbol}）吗？`,
                      })}
                    >
                      删除
                    </button>
                  ) : null}
                </div>
              ))}
              {eventReady && currentEventCount === 0 ? (
                    <EmptyState
                      title="暂无流水"
                      description="调整筛选条件或先录入一笔交易、资金流水或公司行为。"
                      className="border-none bg-transparent px-3 py-6 shadow-none"
                    />
                  ) : null}
            </div>
            {eventReady && eventTotal > 0 ? <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-secondary">
              <span>第 {eventPage} / {totalEventPages} 页</span>
              <div className="flex gap-2">
                <button type="button" className="btn-secondary text-xs px-3 py-1" disabled={eventPage <= 1}
                  onClick={() => setEventPage((prev) => Math.max(1, prev - 1))}>
                  上一页
                </button>
                <button type="button" className="btn-secondary text-xs px-3 py-1" disabled={eventPage >= totalEventPages}
                  onClick={() => setEventPage((prev) => Math.min(totalEventPages, prev + 1))}>
                  下一页
                </button>
              </div>
            </div> : null}
          </div>
        </Card>
      </section>
      <ConfirmDialog
        isOpen={Boolean(activePendingDelete)}
        title="删除错误流水"
        message={activePendingDelete?.message || '确认删除这条流水吗？'}
        confirmText={deleteLoading ? '删除中...' : '确认删除'}
        cancelText="取消"
        isDanger
        onConfirm={() => void handleConfirmDelete()}
        onCancel={() => {
          if (!deleteLoading) {
            setPendingDelete(null);
          }
        }}
      />
      <ConfirmDialog
        isOpen={Boolean(pendingAccountDelete)}
        title={text.deleteAccountTitle}
        message={
          pendingAccountDelete
            ? formatUiText(text.deleteAccountMessage, {
              name: pendingAccountDelete.accountName,
              id: pendingAccountDelete.accountId,
            })
            : ''
        }
        confirmText={accountDeleteLoading ? text.deletingAccount : text.deleteAccountConfirm}
        isDanger
        onConfirm={() => void handleConfirmAccountDelete()}
        onCancel={() => {
          if (!accountDeleteLoading) {
            setPendingAccountDelete(null);
          }
        }}
      />
      {holdingSignalReport ? (
        <ReportMarkdownDrawer
          key={holdingSignalReport.recordId}
          recordId={holdingSignalReport.recordId}
          stockCode={holdingSignalReport.stockCode}
          stockName=""
          reportLanguage={language}
          onClose={() => setHoldingSignalReport(null)}
        />
      ) : null}
    </div>
  );
};

export default PortfolioPage;
