import { useCallback, useEffect, useRef, useState } from 'react';
import { homeAttentionApi, type HomeAttentionSnapshot } from '../api/homeAttention';

const ONE_HOUR_MS = 60 * 60 * 1000;
const PENDING_RECHECK_MS = { earnings: [5_000], keyDates: [6_500, 16_000], daily: [12_000, 18_000] } as const;
type PendingSource = keyof typeof PENDING_RECHECK_MS;

function nextReadAt(snapshot: HomeAttentionSnapshot, now: number): number {
  const slot = Date.parse(snapshot.nextRefreshAt ?? '');
  if (slot > now) return slot;
  return now + ONE_HOUR_MS;
}

function pendingSources(snapshot: HomeAttentionSnapshot): PendingSource[] {
  const rows = [...(snapshot.attention.coverage ?? []), ...(snapshot.weeklyEvents.coverage ?? [])];
  const sources: PendingSource[] = [];
  if (rows.some(({ source, reason, refreshPending }) => source === 'earnings' && (reason === 'public_pending' || refreshPending))) sources.push('earnings');
  if (snapshot.keyDates?.coverage?.some(({ refreshPending }) => refreshPending)) sources.push('keyDates');
  if (rows.some(({ source, refreshPending }) => (source === 'daily_prices' || source === 'indicators') && refreshPending)) sources.push('daily');
  return sources;
}

export function useHomeAttention(active: boolean, refreshTick: number) {
  const [snapshot, setSnapshot] = useState<HomeAttentionSnapshot | null>(null);
  const [hasError, setHasError] = useState(false);
  const [canRecheckPending, setCanRecheckPending] = useState(false);
  const request = useRef<AbortController | null>(null);
  const nextAllowedRead = useRef(0);
  const recheckedPending = useRef(new Map<PendingSource, number>());
  const pendingTimer = useRef<number | undefined>(undefined);

  const refresh = useCallback(async function read(force = false) {
    if (!active || document.visibilityState === 'hidden' || request.current
      || (!force && Date.now() < nextAllowedRead.current)) return;

    window.clearTimeout(pendingTimer.current);
    pendingTimer.current = undefined;
    const controller = new AbortController();
    request.current = controller;
    setHasError(false);
    try {
      const result = await homeAttentionApi.getSnapshot(controller.signal);
      if (controller.signal.aborted) return;
      if (!result?.attention || !result.weeklyEvents) throw new Error('Home attention snapshot incomplete');
      setSnapshot(result);
      const now = Date.now();
      const pending = pendingSources(result);
      for (const source of recheckedPending.current.keys()) {
        if (!pending.includes(source)) recheckedPending.current.delete(source);
      }
      const toRecheck = pending.find((source) => (recheckedPending.current.get(source) ?? 0) < PENDING_RECHECK_MS[source].length);
      setCanRecheckPending(pending.length > 0 && !toRecheck);
      if (toRecheck) {
        const attempt = recheckedPending.current.get(toRecheck) ?? 0;
        const delay = PENDING_RECHECK_MS[toRecheck][attempt];
        recheckedPending.current.set(toRecheck, attempt + 1);
        nextAllowedRead.current = now + delay;
        pendingTimer.current = window.setTimeout(() => void read(true), delay);
      } else {
        nextAllowedRead.current = nextReadAt(result, now);
      }
    } catch {
      if (controller.signal.aborted) return;
      setHasError(true);
      nextAllowedRead.current = Date.now() + ONE_HOUR_MS;
    } finally {
      if (request.current === controller) request.current = null;
    }
  }, [active]);

  useEffect(() => {
    void refresh();
  }, [refresh, refreshTick]);

  useEffect(() => () => {
    window.clearTimeout(pendingTimer.current);
    request.current?.abort();
    request.current = null;
  }, [active]);

  return { snapshot, hasError, canRecheckPending, refresh };
}

export type HomeAttentionState = ReturnType<typeof useHomeAttention>;
