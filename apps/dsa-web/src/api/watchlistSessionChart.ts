import apiClient from './index';
import { toCamelCase } from './utils';
import type { WatchlistSession } from './watchlistQuotes';

export type WatchlistMarketSession = WatchlistSession;
export type CandleMarketSession = WatchlistMarketSession | 'all';

export interface WatchlistSessionBar {
  date: string;
  timestamp: string;
  endedAt: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number | null;
  sessionBreak?: boolean | null;
  marketSession?: WatchlistMarketSession | null;
}

export interface WatchlistSessionSegment {
  marketSession: WatchlistMarketSession;
  sessionStartsAt: string | null;
  sessionEndsAt: string | null;
  asOfAt: string | null;
  status: 'available' | 'partial' | 'unavailable';
  reason: string | null;
  source: string | null;
  priceBasis: string | null;
}

export interface WatchlistSessionChartData {
  stockCode: string;
  market: 'us' | null;
  interval: '5m';
  marketSession: CandleMarketSession;
  mixedPriceBasis?: boolean;
  sessionDate: string | null;
  sessionStartsAt: string | null;
  sessionEndsAt: string | null;
  sessionTimezone: string | null;
  asOfAt: string | null;
  status: 'available' | 'partial' | 'unavailable';
  reason: string | null;
  source: string | null;
  priceBasis: string | null;
  bars: WatchlistSessionBar[];
  segments?: WatchlistSessionSegment[];
}

export interface ReportSessionChartData extends WatchlistSessionChartData {
  reportId: number;
  reportAt: string | null;
}

export const watchlistSessionChartApi = {
  async getChart(
    stockCode: string, sessionDate: string | null, session: CandleMarketSession, signal?: AbortSignal,
  ): Promise<WatchlistSessionChartData> {
    const response = await apiClient.get('/api/v1/stocks/watchlist/session-chart', {
      params: { code: stockCode, session, ...(sessionDate ? { session_date: sessionDate } : {}) }, signal,
    });
    return toCamelCase<WatchlistSessionChartData>(response.data);
  },
};
