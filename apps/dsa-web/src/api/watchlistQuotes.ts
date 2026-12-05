import apiClient from './index';
import { toCamelCase } from './utils';

export interface WatchlistQuote {
  stockCode: string;
  currentPrice: number;
  changePercent: number | null;
  fetchedAt: string;
  stale: boolean;
  providerTimestamp?: string | null;
}

export interface WatchlistQuotesSnapshot {
  marketState: 'open' | 'closed' | 'unknown';
  updatedAt: string | null;
  nextRefreshAt: string | null;
  hourlyAnalysisEnabled?: boolean;
  afterCloseReviewDelayMinutes?: number | null;
  quotes: WatchlistQuote[];
}

export const watchlistQuotesApi = {
  async getSnapshot(signal?: AbortSignal): Promise<WatchlistQuotesSnapshot> {
    const response = await apiClient.get('/api/v1/stocks/watchlist/quotes', { signal });
    return toCamelCase<WatchlistQuotesSnapshot>(response.data);
  },
};
