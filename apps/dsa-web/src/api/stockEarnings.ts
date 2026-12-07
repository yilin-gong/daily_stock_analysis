import apiClient from './index';
import { toCamelCase } from './utils';

export const EARNINGS_METRICS = ['revenue', 'netIncome', 'dilutedEps', 'grossProfit', 'operatingCashFlow', 'grossMarginPct'] as const;
export const EARNINGS_EXPECTATION_METRICS = ['revenue', 'eps'] as const;
export const EARNINGS_HISTORY_QUARTERS = 12;
export const EARNINGS_REVISION_WINDOWS = ['7', '30', '60', '90'] as const;
export type EarningsMetric = typeof EARNINGS_METRICS[number];
export type EarningsExpectationMetric = typeof EARNINGS_EXPECTATION_METRICS[number];
export type EarningsMetricMethod = 'reported' | 'annual_less_ytd' | 'ytd_difference' | 'derived_ratio' | 'revenue_less_cost';
export type EarningsFilingKind = 'sec_filing' | 'issuer_release';

export interface EarningsFiling {
  accession: string | null;
  form: string;
  filed: string | null;
  acceptedAt: string | null;
  url: string;
  sourceKind?: EarningsFilingKind;
  sourceLabel?: string | null;
  publishedAt?: string | null;
  knownBy?: string | null;
}

export function isSecEarningsExhibit(filing: EarningsFiling) {
  return (filing.sourceKind ?? 'sec_filing') === 'sec_filing' && /^8-K(?:\/A)?$/i.test(filing.form.trim());
}

export function isPreliminaryEarningsFiling(filing: EarningsFiling | undefined) {
  return Boolean(filing && (filing.sourceKind === 'issuer_release' || isSecEarningsExhibit(filing)));
}

export interface EarningsComparison {
  previous: number;
  originalPrevious?: number | null;
  current: number;
  delta: number;
  changePct: number | null;
  turn: 'profit_to_loss' | 'loss_to_profit' | null;
  previousPeriodEnd: string;
  comparisonSourceUrl?: string | null;
}

export interface EarningsAnalystEstimate {
  estimate: number;
  basis: 'reported' | 'adjusted' | 'provider_comparable';
  currency: string;
  sourceLabel: string;
  sourceUrl: string;
  knownBy: string;
}

export interface EarningsExpectation extends EarningsAnalystEstimate {
  actual: number;
  delta: number;
  surprisePct: number | null;
  outcome: 'beat' | 'miss' | 'met';
  comparisonMethod?: 'provider_pair' | 'company_vs_estimate';
  actualSourceUrl?: string | null;
}

export interface EarningsForwardEstimate extends EarningsAnalystEstimate {
  analystCount?: number | null;
  estimateLow?: number | null;
  estimateHigh?: number | null;
  revisionCounts?: Partial<Record<typeof EARNINGS_REVISION_WINDOWS[number], { up: number; down: number }>> | null;
}

export interface EarningsForwardQuarter {
  periodEnd: string;
  periodEndBasis?: 'verified' | 'provider' | null;
  fiscalYear?: number | null;
  fiscalQuarter?: number | null;
  expectedReportDate?: string | null;
  estimates: Partial<Record<EarningsExpectationMetric, EarningsForwardEstimate>>;
}

export interface EarningsIssuerGuidance {
  low: number;
  high: number;
  basis: 'reported' | 'adjusted';
  currency: string;
  sourceLabel: string;
  sourceUrl: string;
  knownBy: string;
  actual?: number | null;
  actualSourceUrl?: string | null;
  actualKnownBy?: string | null;
  outcome?: 'above' | 'within' | 'below' | null;
}

export interface EarningsIssuerGuidanceNote {
  metric: 'year_end_arr' | 'fiscal_year_revenue';
  targetYear: number;
  low: number;
  high: number;
  currency: string;
  sourceLabel: string;
  sourceUrl: string;
  knownBy: string;
}

export interface EarningsQuarter {
  periodStart: string;
  periodEnd: string;
  fiscalYear: number;
  fiscalQuarter: number;
  currency: string | null;
  accountingBasis?: 'us_gaap' | 'ifrs' | null;
  filing: EarningsFiling;
  metrics: Partial<Record<EarningsMetric, number | null>>;
  metricMethods?: Partial<Record<EarningsMetric, EarningsMetricMethod>>;
  metricScopes?: Partial<Record<'netIncome', 'issuer_attributable'>>;
  metricFilings?: Partial<Record<EarningsMetric, EarningsFiling[]>>;
  comparisons?: Partial<Record<'qoq' | 'yoy', Partial<Record<EarningsMetric, EarningsComparison>>>>;
  expectations?: Partial<Record<EarningsExpectationMetric, EarningsExpectation>>;
  analystEstimates?: Partial<Record<EarningsExpectationMetric, EarningsAnalystEstimate>>;
  issuerGuidance?: Partial<Record<EarningsExpectationMetric, EarningsIssuerGuidance>>;
  issuerGuidanceNotes?: EarningsIssuerGuidanceNote[];
}

export interface StockEarningsScope {
  symbol: string;
  reportId: number | null;
  asOf: string | null;
}

export interface StockEarningsHistory extends StockEarningsScope {
  source: 'sec_edgar' | 'issuer_ir' | 'sec_edgar_and_issuer_ir' | null;
  status: 'available' | 'partial' | 'unavailable' | 'pending';
  reason: string | null;
  coverageReason?: string | null;
  quarters: EarningsQuarter[];
  expectationsPending?: boolean;
  forwardEstimates?: EarningsForwardQuarter[];
  forwardEstimatesPending?: boolean;
  issuerUrl?: string | null;
  recentAnnouncements?: EarningsFiling[];
  newerPeriodicFiling?: (EarningsFiling & { periodEnd: string }) | null;
  sourceQuality?: 'fresh' | 'stale' | 'unavailable' | null;
  sourceFetchedAt?: string | null;
}

export interface StockEarningsCall extends StockEarningsScope {
  periodEnd: string;
  status: 'available' | 'pending' | 'unavailable';
  reason: string | null;
  fiscalYear?: number | null;
  fiscalQuarter?: number | null;
  callDate?: string | null;
  callDateSourceUrl?: string | null;
  callAt?: string | null;
  publishedAt?: string | null;
  sourceKind?: 'full_transcript' | 'prepared_remarks' | null;
  sourceLabel?: string | null;
  sourceQuality?: 'seed_snapshot' | 'live' | null;
  sourceObservedAt?: string | null;
  sourceUrl?: string | null;
  summary: { category: 'management' | 'guidance' | 'qa'; speaker?: string | null; text: string; textZh?: string | null; format?: 'fact' | 'excerpt' }[];
}

export const stockEarningsApi = {
  async getHistory(symbol: string, reportId: number | null, signal: AbortSignal, options?: { includeForward?: boolean }): Promise<StockEarningsHistory> {
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(symbol)}/earnings-history`, {
      params: reportId !== null ? { report_id: reportId } : options?.includeForward ? { include_forward: true } : undefined, signal,
    });
    return toCamelCase<StockEarningsHistory>(response.data);
  },
  async getCall(symbol: string, periodEnd: string, reportId: number | null, signal: AbortSignal): Promise<StockEarningsCall> {
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(symbol)}/earnings-call`, {
      params: { period_end: periodEnd, ...(reportId === null ? {} : { report_id: reportId }) }, signal,
    });
    return toCamelCase<StockEarningsCall>(response.data);
  },
};
