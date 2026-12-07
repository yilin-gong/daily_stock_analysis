import apiClient from './index';
import { toCamelCase } from './utils';

type SectorPriceProvider = 'alpaca_sip' | 'yfinance';

export interface SectorNewsEvidence {
  title: string;
  url: string;
  publisher?: string | null;
  publishedAt?: string | null;
  relationship: 'context' | 'reported_explanation';
  summary?: string | null;
}

export interface UsMarketSector {
  sectorId: string;
  name: string;
  symbol: string;
  changePct: number | null;
  asOfDate: string | null;
  previousClose: number | null;
  close: number | null;
  status: 'available' | 'missing';
  sourceUrl?: string | null;
  priceSourceUrl?: string | null;
  provider: SectorPriceProvider | null;
  newsStatus?: 'linked_context' | 'no_verified_news' | 'unavailable' | 'pending';
  newsEvidence?: SectorNewsEvidence[];
}

export interface UsMarketSectorSnapshot {
  market: 'us';
  asOfDate: string | null;
  asOf?: string | null;
  previousSessionDate: string | null;
  status: 'ready' | 'partial' | 'unavailable';
  provider?: SectorPriceProvider | 'mixed' | null;
  reason?: 'awaiting_daily_bars' | 'trading_calendar_unavailable' | 'provider_unavailable' | 'partial_daily_bars' | 'refresh_in_progress' | null;
  sectors: UsMarketSector[];
}

export const usMarketSectorsApi = {
  async getSnapshot(signal?: AbortSignal): Promise<UsMarketSectorSnapshot> {
    const response = await apiClient.get('/api/v1/market/sectors', { params: { market: 'us' }, signal });
    const snapshot = toCamelCase<UsMarketSectorSnapshot>(response.data);
    if (snapshot?.market !== 'us' || !Array.isArray(snapshot.sectors)) {
      throw new Error('Invalid US sector snapshot');
    }
    return snapshot;
  },
};
