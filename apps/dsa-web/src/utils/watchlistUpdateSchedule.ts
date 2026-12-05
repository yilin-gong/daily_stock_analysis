import type { WatchlistQuotesSnapshot } from '../api/watchlistQuotes';

type UpdateKind = 'quotes' | 'extended' | 'analysis' | 'review';
type ScheduledUpdate = { kind: UpdateKind; at: number };

export function getWatchlistUpdates(snapshot: WatchlistQuotesSnapshot): ScheduledUpdate[] {
  const updates: ScheduledUpdate[] = [];
  const add = (kind: UpdateKind, time: string | null | undefined) => {
    if (!time || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(time)) return;
    const at = Date.parse(time);
    if (Number.isFinite(at)) updates.push({ kind, at });
  };

  if (snapshot.autoQuotesEnabled !== false) {
    add('quotes', snapshot.nextRefreshAt);
    add('extended', snapshot.nextExtendedRefreshAt);
  }
  if (snapshot.hourlyAnalysisEnabled !== false) add('analysis', snapshot.nextAnalysisAt);
  if (snapshot.afterCloseReviewDelayMinutes !== null) add('review', snapshot.nextReviewAt);
  return updates.sort((left, right) => left.at - right.at);
}
