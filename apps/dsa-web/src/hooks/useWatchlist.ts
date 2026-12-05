import { useCallback, useEffect, useRef, useState } from 'react';
import { systemConfigApi } from '../api/systemConfig';
import { findMatchingStockCode, includesStockCode } from '../utils/stockCode';

export interface UseWatchlistReturn {
  watchlistCodes: string[];
  isLoading: boolean;
  hasLoaded: boolean;
  refreshFailed: boolean;
  isActioning: boolean;
  actionMessage: string | null;
  isInWatchlist: (stockCode: string) => boolean;
  addToWatchlist: (stockCode: string) => Promise<void>;
  removeFromWatchlist: (stockCode: string) => Promise<void>;
  toggleWatchlist: (stockCode: string) => Promise<void>;
  refresh: () => Promise<void>;
}

export function useWatchlist(): UseWatchlistReturn {
  const [snapshot, setSnapshot] = useState({
    codes: [] as string[], isLoading: true, hasLoaded: false, refreshFailed: false,
  });
  const { codes, isLoading, hasLoaded, refreshFailed } = snapshot;
  const [isActioning, setIsActioning] = useState(false);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const messageTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const refreshRequestRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      refreshRequestRef.current += 1;
      if (messageTimerRef.current !== null) {
        window.clearTimeout(messageTimerRef.current);
      }
    };
  }, []);

  const applySnapshot = useCallback((nextCodes: string[]) => {
    setSnapshot({ codes: nextCodes, isLoading: false, hasLoaded: true, refreshFailed: false });
  }, []);

  const refresh = useCallback(async () => {
    const requestId = ++refreshRequestRef.current;
    setSnapshot((current) => current.hasLoaded || current.isLoading ? current : { ...current, isLoading: true });
    try {
      const result = await systemConfigApi.getWatchlist();
      if (mountedRef.current && requestId === refreshRequestRef.current) {
        applySnapshot(result);
      }
    } catch {
      if (mountedRef.current && requestId === refreshRequestRef.current) {
        setSnapshot((current) => ({ ...current, isLoading: false, refreshFailed: true }));
      }
    }
  }, [applySnapshot]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const showMessage = useCallback((msg: string) => {
    if (messageTimerRef.current !== null) {
      window.clearTimeout(messageTimerRef.current);
    }
    setActionMessage(msg);
    messageTimerRef.current = window.setTimeout(() => {
      if (mountedRef.current) {
        setActionMessage(null);
      }
    }, 3000);
  }, []);

  const isInWatchlist = useCallback(
    (stockCode: string) => includesStockCode(codes, stockCode),
    [codes],
  );

  const addToWatchlist = useCallback(async (stockCode: string) => {
    if (!stockCode || isActioning) return;
    setIsActioning(true);
    try {
      const result = await systemConfigApi.addToWatchlist(stockCode);
      if (mountedRef.current) {
        refreshRequestRef.current += 1;
        applySnapshot(result);
        showMessage(`已加入自选 ${stockCode}`);
      }
    } catch {
      if (mountedRef.current) showMessage('操作失败');
    } finally {
      if (mountedRef.current) setIsActioning(false);
    }
  }, [applySnapshot, isActioning, showMessage]);

  const removeFromWatchlist = useCallback(async (stockCode: string) => {
    if (!stockCode || isActioning) return;
    setIsActioning(true);
    try {
      const result = await systemConfigApi.removeFromWatchlist(stockCode);
      if (mountedRef.current) {
        refreshRequestRef.current += 1;
        applySnapshot(result);
        showMessage(`已从自选移除 ${stockCode}`);
      }
    } catch {
      if (mountedRef.current) showMessage('操作失败');
    } finally {
      if (mountedRef.current) setIsActioning(false);
    }
  }, [applySnapshot, isActioning, showMessage]);

  const toggleWatchlist = useCallback(async (stockCode: string) => {
    const existingStockCode = findMatchingStockCode(codes, stockCode);
    if (existingStockCode) {
      await removeFromWatchlist(existingStockCode);
    } else {
      await addToWatchlist(stockCode);
    }
  }, [codes, removeFromWatchlist, addToWatchlist]);

  return {
    watchlistCodes: codes,
    isLoading,
    hasLoaded,
    refreshFailed,
    isActioning,
    actionMessage,
    isInWatchlist,
    addToWatchlist,
    removeFromWatchlist,
    toggleWatchlist,
    refresh,
  };
}
