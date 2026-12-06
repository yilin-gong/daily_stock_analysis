import apiClient from './index';
import { toCamelCase } from './utils';

export const EARNINGS_METRICS = ['revenue', 'netIncome', 'dilutedEps', 'grossProfit', 'operatingCashFlow', 'grossMarginPct'] as const;
export type EarningsMetric = typeof EARNINGS_METRICS[number];
export type EarningsMetricMethod = 'reported' | 'annual_less_ytd' | 'ytd_difference' | 'derived_ratio';

export interface EarningsFiling {
  accession: string;
  form: string;
  filed: string | null;
  acceptedAt: string | null;
  url: string;
}

export interface EarningsComparison {
  previous: number;
  current: number;
  delta: number;
  changePct: number | null;
  turn: 'profit_to_loss' | 'loss_to_profit' | null;
  previousPeriodEnd: string;
}

export interface EarningsQuarter {
  periodStart: string;
  periodEnd: string;
  fiscalYear: number;
  fiscalQuarter: number;
  currency: string | null;
  filing: EarningsFiling;
  metrics: Partial<Record<EarningsMetric, number | null>>;
  metricMethods?: Partial<Record<EarningsMetric, EarningsMetricMethod>>;
  metricFilings?: Partial<Record<EarningsMetric, EarningsFiling[]>>;
  comparisons?: Partial<Record<'qoq' | 'yoy', Partial<Record<EarningsMetric, EarningsComparison>>>>;
}

export interface StockEarningsScope {
  symbol: string;
  reportId: number | null;
  asOf: string | null;
}

export interface StockEarningsHistory extends StockEarningsScope {
  source: 'sec_edgar' | null;
  status: 'available' | 'partial' | 'unavailable' | 'pending';
  reason: string | null;
  quarters: EarningsQuarter[];
  recentAnnouncements?: EarningsFiling[];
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
  async getHistory(symbol: string, reportId: number | null, signal: AbortSignal): Promise<StockEarningsHistory> {
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(symbol)}/earnings-history`, {
      params: reportId === null ? undefined : { report_id: reportId }, signal,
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
