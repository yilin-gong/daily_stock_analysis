import apiClient from './index';
import type { ValuationMetric } from './stockValuation';
import { toCamelCase } from './utils';

export type BookPercentile = 25 | 50 | 75;

export interface OperatingBookOverrides {
  reserveMonths?: number;
  cashRealization?: number;
  percentile?: BookPercentile;
  manualMultiple?: number | null;
}

type Amount = number | null | undefined;

export interface OperatingBookSample {
  fiscalEnd: string;
  filedAt?: string | null;
  quoteDate?: string | null;
  secUrl?: string | null;
  priceUrl?: string | null;
  adjustedPb: Amount;
  marketCap?: Amount;
  bookValue?: Amount;
  cash?: Amount;
  revenueTtm?: Amount;
  sharesOutstanding?: Amount;
}

export interface OperatingBookValuationData {
  symbol: string;
  companyName?: string | null;
  currency: string | null;
  asOf: string;
  priceDate?: string | null;
  status: 'available' | 'partial' | 'unsupported' | 'unavailable' | 'pending';
  reason?: string | null;
  warnings: string[];
  metrics: Record<string, ValuationMetric>;
  assumptions: Required<OperatingBookOverrides>;
  valuation: {
    operatingCashReserve?: Amount;
    excessCash?: Amount;
    recognizedCash?: Amount;
    operatingBook?: Amount;
    operatingValue?: Amount;
    selectedMultiple?: Amount;
    multipleSource?: 'historical' | 'manual' | null;
    equityValue?: Amount;
    fairValue?: Amount;
    upsidePct?: Amount;
    low?: Amount;
    high?: Amount;
  };
  history: {
    count: number;
    minimum: number;
    reason?: string | null;
    percentiles: { p25?: Amount; p50?: Amount; p75?: Amount };
    samples: OperatingBookSample[];
  };
}

export const operatingBookValuationApi = {
  async get(stockCode: string, overrides: OperatingBookOverrides, signal: AbortSignal): Promise<OperatingBookValuationData> {
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(stockCode)}/operating-book-valuation`, {
      params: {
        reserve_months: overrides.reserveMonths,
        cash_realization: overrides.cashRealization,
        percentile: overrides.percentile,
        manual_multiple: overrides.manualMultiple ?? undefined,
      },
      signal,
    });
    return toCamelCase<OperatingBookValuationData>(response.data);
  },
};
