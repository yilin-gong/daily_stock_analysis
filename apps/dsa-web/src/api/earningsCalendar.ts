import apiClient from './index';
import { toCamelCase } from './utils';

export type EarningsReleaseTime = 'before_open' | 'after_close' | 'during_session' | 'unknown';
export type EarningsSource = 'yfinance' | 'nasdaq' | 'finnhub' | 'alpha_vantage';

export interface EarningsEvent {
  symbol: string;
  name: string | null;
  reportDate: string;
  reportDateEnd?: string | null;
  fiscalDateEnding: string | null;
  estimate: number | null;
  currency: string | null;
  timeOfDay: EarningsReleaseTime;
  source: EarningsSource;
  dateCertainty?: 'confirmed' | 'estimated';
  sourceUrl?: string | null;
  stale?: boolean;
}

export interface EarningsCalendarSnapshot {
  source: EarningsSource | 'mixed' | null;
  status: 'ready' | 'partial' | 'stale' | 'unconfigured' | 'unavailable';
  reason: string | null;
  fetchedAt: string | null;
  events: EarningsEvent[];
  matchedSymbolCount?: number;
  requestedSymbolCount?: number;
  reasonCounts?: Record<string, number>;
  refreshPending?: boolean;
}

export const earningsCalendarApi = {
  async getSnapshot(stockCodes: string[], signal?: AbortSignal): Promise<EarningsCalendarSnapshot> {
    const response = await apiClient.post('/api/v1/stocks/earnings-calendar', { stock_codes: stockCodes }, { signal });
    return toCamelCase<EarningsCalendarSnapshot>(response.data);
  },
};
