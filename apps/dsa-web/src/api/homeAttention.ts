import apiClient from './index';
import { toCamelCase } from './utils';

export type HomeEventKind = 'signal_changed' | 'volume_spike' | 'ma_cross' | 'earnings';
export type HomeEventStatus = 'ready' | 'partial' | 'empty' | 'unavailable';
export type HomeKeyDateKind = 'fomc' | 'cpi' | 'employment' | 'gdp' | 'pce' | 'issuer_hearing' | 'earnings';
export type HomeEventResultStatus = 'scheduled' | 'awaiting_release' | 'published' | 'unavailable';

export interface HomeEventMetric {
  key: string;
  label?: string | null;
  unit: string;
  currency?: string | null;
  actual?: number | null;
  previous?: number | null;
  consensus?: number | null;
  referencePeriod?: string | null;
  previousReferencePeriod?: string | null;
  sourceUrl?: string | null;
  previousSourceUrl?: string | null;
  consensusSourceUrl?: string | null;
  consensusCount?: number | null;
}

export interface HomeEventEvidence {
  metrics?: HomeEventMetric[];
  resultStatus?: HomeEventResultStatus | null;
  impactTopics?: string[];
}

export interface HomeEventFactDetails {
  referencePeriod?: string | null;
  fiscalPeriodEnd?: string | null;
  committee?: string | null;
  witness?: string | null;
  eventTopic?: string | null;
  eventTopicZh?: string | null;
  closed?: boolean | null;
  stale?: boolean | null;
  statementUrl?: string | null;
  nextScheduledAt?: string | null;
  nextSourceUrl?: string | null;
}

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
  details: HomeEventEvidence & HomeEventFactDetails & {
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

export interface HomeKeyDateEvent extends HomeEventEvidence {
  id: string;
  kind: HomeKeyDateKind;
  date: string;
  dateEnd?: string | null;
  occurredAt?: string | null;
  timeOfDay: 'exact' | 'before_open' | 'during_session' | 'after_close' | 'unknown';
  title: string;
  source: string;
  sourceUrl: string;
  stockCode?: string | null;
  stockName?: string | null;
  scope: 'market' | 'holding' | 'watchlist';
  status: 'scheduled' | 'tentative' | 'requested';
  details?: HomeEventFactDetails | null;
}

export interface HomeKeyDatesSection {
  status: HomeEventStatus;
  items: HomeKeyDateEvent[];
  recentStatus?: HomeEventStatus;
  recentItems?: HomeKeyDateEvent[];
  windowStart: string;
  windowEnd: string;
  recentWindowStart?: string | null;
  recentWindowEnd?: string | null;
  timezone: 'America/New_York';
  coverage?: HomeKeyDateCoverage[];
  unavailableSources?: string[];
}

interface HomeCoverage {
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

export interface HomeEventCoverage extends HomeCoverage {
  source: 'holdings' | 'watchlist' | 'signals' | 'daily_prices' | 'indicators' | 'earnings';
}

export interface HomeKeyDateCoverage extends HomeCoverage {
  source: string;
  fetchedAt?: string | null;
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
  keyDates?: HomeKeyDatesSection | null;
}

export const homeAttentionApi = {
  async getSnapshot(signal: AbortSignal): Promise<HomeAttentionSnapshot> {
    const response = await apiClient.get('/api/v1/home/attention', { signal });
    return toCamelCase<HomeAttentionSnapshot>(response.data);
  },
};
