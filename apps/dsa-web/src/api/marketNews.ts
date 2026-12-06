import apiClient from './index';
import { toCamelCase } from './utils';

export const MARKET_NEWS_CHANNELS = ['us', 'global', 'whales'] as const;
export type MarketNewsChannel = typeof MARKET_NEWS_CHANNELS[number];
export type MarketNewsSourceType = 'wallstreetcn' | 'unusual_whales';

export const MARKET_NEWS_FEEDS: Record<MarketNewsChannel, { type: MarketNewsSourceType; market: 'us' | 'global'; url: string }> = {
  us: { type: 'wallstreetcn', market: 'us', url: 'https://wallstreetcn.com/live' },
  global: { type: 'wallstreetcn', market: 'global', url: 'https://wallstreetcn.com/live' },
  whales: { type: 'unusual_whales', market: 'us', url: 'https://x.com/unusual_whales' },
};

export interface MarketNewsSource {
  id: number;
  market: 'us' | 'global';
  enabled: boolean;
  lastStatus: 'fetching' | 'success' | 'failed' | null;
  lastFetchedAt: string | null;
}

export interface MarketNewsHeadline {
  id: number;
  market: 'us' | 'global';
  title: string;
  url: string;
  publishedAt: string | null;
  fetchedAt: string | null;
}

export const marketNewsApi = {
  async getSources(sourceType: MarketNewsSourceType, signal?: AbortSignal): Promise<MarketNewsSource[]> {
    const { data } = await apiClient.get('/api/v1/intelligence/sources', {
      signal, params: { source_type: sourceType },
    });
    return toCamelCase<{ items: MarketNewsSource[] }>(data).items;
  },

  async getHeadlines(channel: MarketNewsChannel, signal?: AbortSignal): Promise<MarketNewsHeadline[]> {
    const { type, market } = MARKET_NEWS_FEEDS[channel];
    const { data } = await apiClient.get('/api/v1/intelligence/items', {
      signal,
      params: { source_type: type, scope_type: 'market', market, published_days: 2, page_size: 20 },
    });
    return toCamelCase<{ items: MarketNewsHeadline[] }>(data).items;
  },
};
