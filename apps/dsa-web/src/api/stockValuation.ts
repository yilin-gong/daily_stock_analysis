import apiClient from './index';
import { toCamelCase } from './utils';

export const VALUATION_ASSUMPTION_PARAMS = {
  revenueGrowth: 'revenue_growth',
  longRunRevenueGrowth: 'long_run_revenue_growth',
  ebitdaGrowth: 'ebitda_growth',
  longRunEbitdaGrowth: 'long_run_ebitda_growth',
  targetEbitdaMargin: 'target_ebitda_margin',
  depreciationPct: 'depreciation_pct',
  capexPct: 'capex_pct',
  nwcPct: 'nwc_pct',
  taxRate: 'tax_rate',
  wacc: 'wacc',
  terminalGrowth: 'terminal_growth',
  exitEbitdaMultiple: 'exit_ebitda_multiple',
  exitRevenueMultiple: 'exit_revenue_multiple',
  exitNetDebt: 'exit_net_debt',
} as const;

export const VALUATION_MULTIPLES = ['priceToSales', 'priceToEarnings', 'priceToBook', 'evToEbit', 'evToEbitda', 'evToRevenue'] as const;
export const VALUATION_DRIVERS = ['revenue', 'ebitda'] as const;
export const VALUATION_TERMINALS = ['ev_ebitda', 'ev_revenue', 'perpetual_growth'] as const;
export const VALUATION_YEARS = [5, 10] as const;

export type ValuationAssumption = keyof typeof VALUATION_ASSUMPTION_PARAMS;
export type ValuationAssumptions = Partial<Record<ValuationAssumption, number | null>>;
export type ValuationOverrides = Partial<Record<ValuationAssumption, number>>;
export type ValuationAssumptionSource = 'user' | 'model_default' | 'ttm_ratio' | 'ttm_growth';
export type ValuationMultiple = typeof VALUATION_MULTIPLES[number];
export type ValuationDriver = typeof VALUATION_DRIVERS[number];
export type ValuationTerminal = typeof VALUATION_TERMINALS[number];
export type ValuationYears = typeof VALUATION_YEARS[number];

export interface ValuationMetric {
  value: number;
  source: string;
  url?: string | null;
  sourceUrls?: string[];
  periodEnd?: string | null;
  knownBy?: string | null;
  basis?: string | null;
}

export interface ValuationModel {
  years: ValuationYears;
  driver: ValuationDriver;
  terminalMethod: ValuationTerminal;
  status: 'available' | 'unavailable';
  reason?: string | null;
  fairValue: number | null;
  exitPrice: number | null;
  impliedUpsidePct: number | null;
  enterpriseValue?: number | null;
  terminalEnterpriseValue?: number | null;
  sensitivityLow: number | null;
  sensitivityHigh: number | null;
  warnings?: string[];
}

export interface StockValuation {
  symbol: string;
  companyName?: string | null;
  status: 'available' | 'partial' | 'unavailable' | 'unsupported' | 'pending';
  reason?: string | null;
  currency: string | null;
  asOf: string | null;
  priceDate?: string | null;
  warnings: string[];
  metrics: Record<string, ValuationMetric>;
  multiples: Partial<Record<ValuationMultiple | 'enterpriseValue', number | null>>;
  assumptions: ValuationAssumptions;
  defaultAssumptions: ValuationAssumptions;
  assumptionSources?: Partial<Record<ValuationAssumption, ValuationAssumptionSource>>;
  models: ValuationModel[];
}

export const stockValuationApi = {
  async get(stockCode: string, overrides: ValuationOverrides, signal: AbortSignal): Promise<StockValuation> {
    const params = Object.fromEntries((Object.keys(VALUATION_ASSUMPTION_PARAMS) as ValuationAssumption[]).flatMap((key) => {
      const value = overrides[key];
      return Number.isFinite(value) ? [[VALUATION_ASSUMPTION_PARAMS[key], value]] : [];
    }));
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(stockCode)}/valuation`, { params, signal });
    return toCamelCase<StockValuation>(response.data);
  },
};
