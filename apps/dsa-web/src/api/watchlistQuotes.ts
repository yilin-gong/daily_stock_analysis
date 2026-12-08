import apiClient from './index';
import { toCamelCase } from './utils';

export type WatchlistSession = 'pre' | 'regular' | 'post';

export interface ExtendedWatchlistQuote {
  price: number;
  changePercent: number | null;
  providerTimestamp: string;
  sessionDate: string;
  source: string;
  priceKind?: 'trade' | 'bar_close';
  observedThrough?: string;
  fetchedAt?: string;
}

export interface WatchlistQuote {
  stockCode: string;
  currentPrice: number | null;
  changePercent: number | null;
  fetchedAt: string;
  stale: boolean;
  providerTimestamp?: string | null;
  providerDate?: string | null;
  preMarket?: ExtendedWatchlistQuote | null;
  postMarket?: ExtendedWatchlistQuote | null;
}

export interface WatchlistQuotesSnapshot {
  marketState: 'open' | 'closed' | 'unknown';
  updatedAt: string | null;
  sessionDate?: string | null;
  nextExtendedRefreshAt?: string | null;
  nextScheduledExtendedRefreshAt?: string | null;
  extendedMarketPhase?: 'premarket' | 'postmarket' | null;
  nextMarketPhaseAt?: string | null;
  regularSessionOpenAt?: string | null;
  regularSessionCloseAt?: string | null;
  nextRefreshAt: string | null;
  autoQuotesEnabled?: boolean;
  hourlyAnalysisEnabled?: boolean;
  nextAnalysisAt?: string | null;
  afterCloseReviewDelayMinutes?: number | null;
  nextReviewAt?: string | null;
  quotes: WatchlistQuote[];
}

export const watchlistQuotesApi = {
  async getSnapshot(signal?: AbortSignal): Promise<WatchlistQuotesSnapshot> {
    const response = await apiClient.get('/api/v1/stocks/watchlist/quotes', { signal });
    return toCamelCase<WatchlistQuotesSnapshot>(response.data);
  },
};
