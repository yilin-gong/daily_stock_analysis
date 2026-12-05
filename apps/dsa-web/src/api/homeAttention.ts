import apiClient from './index';
import { toCamelCase } from './utils';

export type HomeEventKind = 'signal_changed' | 'volume_spike' | 'ma_cross' | 'earnings';
export type HomeEventStatus = 'ready' | 'partial' | 'empty' | 'unavailable';

export interface HomeAttentionEvent {
  id: string;
  kind: HomeEventKind;
  stockCode: string;
  stockName: string | null;
  date: string;
  dateEnd: string | null;
  occurredAt: string | null;
  timeOfDay: 'before_open' | 'during_session' | 'after_close' | 'unknown';
  source: string;
  scope: 'holding' | 'watchlist';
  navigation: { kind: 'report' | 'stock'; reportId: number | null };
  details: {
    previousAction?: string | null;
    action?: string | null;
    decisionProfile?: string | null;
    ratio?: number | null;
    baselineSessions?: number | null;
    direction?: 'up' | 'down' | null;
    movingAveragePeriod?: number | null;
    currentClose?: number | null;
    movingAverage?: number | null;
    dateCertainty?: 'confirmed' | 'estimated' | null;
    sourceUrl?: string | null;
    stale?: boolean | null;
  };
}

export interface HomeEventCoverage {
  source: 'holdings' | 'watchlist' | 'signals' | 'daily_prices' | 'indicators' | 'earnings';
  status: 'checked' | 'partial' | 'unavailable';
  checkedCount: number | null;
  requestedCount: number | null;
  reason: string | null;
  reasonCounts?: Record<string, number>;
  asOfSession?: string | null;
  latestCloseCheckedCount?: number | null;
  closeCheckedCount?: number | null;
  volumeCheckedCount?: number | null;
  refreshPending?: boolean;
}

export interface HomeEventSection {
  status: HomeEventStatus;
  items: HomeAttentionEvent[];
  weeklyOverlapCount?: number;
  unavailableSources?: string[];
  coverage?: HomeEventCoverage[];
}

export interface HomeAttentionSnapshot {
  checkedAt: string;
  marketState?: 'open' | 'closed' | 'unknown';
  nextRefreshAt?: string | null;
  attention: HomeEventSection;
  weeklyEvents: HomeEventSection & { weekStart: string; weekEnd: string };
}

export const homeAttentionApi = {
  async getSnapshot(signal: AbortSignal): Promise<HomeAttentionSnapshot> {
    const response = await apiClient.get('/api/v1/home/attention', { signal });
    return toCamelCase<HomeAttentionSnapshot>(response.data);
  },
};
