import { useCallback, useEffect, useState } from 'react';
import { watchlistQuotesApi, type WatchlistQuotesSnapshot } from '../api/watchlistQuotes';

const READ_INTERVAL_MS = 60_000;
const SLOT_GRACE_MS = 3_000;
const SLOT_RETRY_MS = 15_000;
const MAX_TIMEOUT_MS = 2_147_483_647;

function nextReadDelay(snapshot: WatchlistQuotesSnapshot): number {
  const slot = Date.parse(snapshot.nextRefreshAt ?? '');
  if (snapshot.marketState === 'unknown' || !Number.isFinite(slot)) return READ_INTERVAL_MS;

  const timeToSlot = slot - Date.now();
  const delay = timeToSlot < 0 ? SLOT_RETRY_MS : timeToSlot + SLOT_GRACE_MS;
  return Math.min(delay, snapshot.marketState === 'open' ? READ_INTERVAL_MS : MAX_TIMEOUT_MS);
}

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
