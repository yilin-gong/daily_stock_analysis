import apiClient from './index';
import { toCamelCase } from './utils';

export type MarketStructureSection = 'options' | 'gamma' | 'darkpool';
export type MarketStructureStatus = 'ready' | 'partial' | 'empty' | 'pending' | 'stale' | 'unavailable' | 'unconfigured' | 'quota';

export interface MarketStructureSource {
  status: MarketStructureStatus;
  reason?: string | null;
  source: 'tradytics';
  sourceUrl?: string | null;
  observedAt?: string | null;
  dataAsOf?: string | null;
  sessionDate?: string | null;
  refreshPending?: boolean;
}

export interface OptionsFlowSection extends MarketStructureSource {
  callPremiumUsd?: number | null;
  putPremiumUsd?: number | null;
  netPremiumUsd?: number | null;
  netDeltaUsd?: number | null;
  putCallRatio?: number | null;
  prints?: number | null;
}

export interface DealerGammaSection extends MarketStructureSource {
  spot?: number | null;
  netGammaUsdPer1Pct?: number | null;
  callWall?: number | null;
  putWall?: number | null;
  gammaFlip?: number | null;
  maxPain?: number | null;
}

export interface DarkPoolSection extends MarketStructureSource {
  windowSessions?: number | null;
  fromDate?: string | null;
  toDate?: string | null;
  levels?: { price: number; low?: number | null; high?: number | null; notionalUsd: number; prints?: number | null;
    share?: number | null; distancePct?: number | null }[];
}

export interface StockMarketStructure {
  symbol: string;
  market: 'us';
  reportId: number | null;
  status?: MarketStructureStatus;
  reason?: string | null;
  asOf?: string | null;
  checkedAt?: string | null;
  sessionDate?: string | null;
  optionsFlow?: OptionsFlowSection | null;
  dealerGamma?: DealerGammaSection | null;
  darkPool?: DarkPoolSection | null;
}

export const marketStructureApi = {
  async get(stockCode: string, section: MarketStructureSection, reportId: number | null, signal: AbortSignal): Promise<StockMarketStructure> {
    const response = await apiClient.get(`/api/v1/stocks/${encodeURIComponent(stockCode)}/market-structure`, {
      params: { section, ...(reportId === null ? {} : { report_id: reportId }) }, signal,
    });
    return toCamelCase<StockMarketStructure>(response.data);
  },
};
