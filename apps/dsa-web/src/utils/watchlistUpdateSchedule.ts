import type { WatchlistQuotesSnapshot } from '../api/watchlistQuotes';

type UpdateKind = 'quotes' | 'extended' | 'analysis' | 'review';
type ScheduledUpdate = { kind: UpdateKind; at: number };

export function watchlistScheduleInstant(time: string | null | undefined): number | null {
  if (!time || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(time)) return null;
  const at = Date.parse(time);
  return Number.isFinite(at) ? at : null;
}

export function getWatchlistUpdates(snapshot: WatchlistQuotesSnapshot, { includeExtendedCatchUp = false } = {}): ScheduledUpdate[] {
  const updates: ScheduledUpdate[] = [];
  const add = (kind: UpdateKind, time: string | null | undefined) => {
    const at = watchlistScheduleInstant(time);
    if (at !== null) updates.push({ kind, at });
  };

  if (snapshot.autoQuotesEnabled !== false) {
    add('quotes', snapshot.nextRefreshAt);
    add('extended', includeExtendedCatchUp || snapshot.nextScheduledExtendedRefreshAt === undefined
      ? snapshot.nextExtendedRefreshAt : snapshot.nextScheduledExtendedRefreshAt);
  }
  if (snapshot.hourlyAnalysisEnabled !== false) add('analysis', snapshot.nextAnalysisAt);
  if (snapshot.afterCloseReviewDelayMinutes !== null) add('review', snapshot.nextReviewAt);
  return updates.sort((left, right) => left.at - right.at);
}
