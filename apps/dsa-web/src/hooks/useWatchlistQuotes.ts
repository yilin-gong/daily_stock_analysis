import { useCallback, useEffect, useState } from 'react';
import { watchlistQuotesApi, type WatchlistQuotesSnapshot } from '../api/watchlistQuotes';
import { getWatchlistUpdates, watchlistScheduleInstant } from '../utils/watchlistUpdateSchedule';

const READ_INTERVAL_MS = 60_000;
const SLOT_GRACE_MS = 3_000;
const SLOT_RETRY_MS = 15_000;
const MAX_TIMEOUT_MS = 2_147_483_647;

function nextReadDelay(snapshot: WatchlistQuotesSnapshot): number {
  const next = getWatchlistUpdates(snapshot, { includeExtendedCatchUp: true })[0];
  const phaseAt = watchlistScheduleInstant(snapshot.nextMarketPhaseAt);
  const now = Date.now();
  const delayFor = (at: number | null | undefined) => at == null ? Infinity
    : at < now ? SLOT_RETRY_MS : at - now + SLOT_GRACE_MS;
  const unverifiedExtendedBoundary = phaseAt === null && snapshot.extendedMarketPhase != null;
  const limit = next && snapshot.marketState === 'closed' && !unverifiedExtendedBoundary ? MAX_TIMEOUT_MS : READ_INTERVAL_MS;
  return Math.min(delayFor(next?.at), delayFor(phaseAt), limit);
}

export type WatchlistQuotesState = ReturnType<typeof useWatchlistQuotes>;

export function useWatchlistQuotes(enabled: boolean, watchlistKey: string) {
  const [snapshot, setSnapshot] = useState<WatchlistQuotesSnapshot | null>(null);
  const [isError, setIsError] = useState(false);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const refresh = useCallback(() => setRefreshVersion((version) => version + 1), []);

  useEffect(() => {
    if (!enabled) return;

    const controller = new AbortController();
    let timer: number | undefined;
    let reading = false;

    const load = async () => {
      if (controller.signal.aborted || reading) return;
      reading = true;
      window.clearTimeout(timer);
      let delay = READ_INTERVAL_MS;
      try {
        const next = await watchlistQuotesApi.getSnapshot(controller.signal);
        if (controller.signal.aborted) return;
        setSnapshot(next);
        setIsError(false);
        delay = nextReadDelay(next);
      } catch {
        if (!controller.signal.aborted) setIsError(true);
      } finally {
        reading = false;
        if (!controller.signal.aborted) timer = window.setTimeout(load, delay);
      }
    };

    void load();
    window.addEventListener('focus', load);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      window.removeEventListener('focus', load);
    };
  }, [enabled, refreshVersion, watchlistKey]);

  return { snapshot, isError, refresh };
}
