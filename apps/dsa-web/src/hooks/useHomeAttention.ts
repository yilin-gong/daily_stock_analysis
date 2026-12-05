import { useCallback, useEffect, useRef, useState } from 'react';
import { homeAttentionApi, type HomeAttentionSnapshot } from '../api/homeAttention';

const ONE_HOUR_MS = 60 * 60 * 1000;
const PENDING_RECHECK_MS = 5_000;

function nextReadAt(snapshot: HomeAttentionSnapshot, now: number): number {
  const slot = Date.parse(snapshot.nextRefreshAt ?? '');
  if (slot > now) return slot;
  return now + ONE_HOUR_MS;
}

export function useHomeAttention(active: boolean, refreshTick: number) {
  const [snapshot, setSnapshot] = useState<HomeAttentionSnapshot | null>(null);
  const [hasError, setHasError] = useState(false);
  const request = useRef<AbortController | null>(null);
  const nextAllowedRead = useRef(0);
  const recheckedPending = useRef(false);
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
      const pending = [result.attention, result.weeklyEvents].some((section) => (
        section.coverage?.some(({ reason }) => reason === 'public_pending')
      ));
      if (pending && !recheckedPending.current) {
        nextAllowedRead.current = now + PENDING_RECHECK_MS;
        pendingTimer.current = window.setTimeout(() => void read(true), PENDING_RECHECK_MS);
      } else {
        nextAllowedRead.current = nextReadAt(result, now);
      }
      recheckedPending.current = pending;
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

  return { snapshot, hasError, refresh };
}
