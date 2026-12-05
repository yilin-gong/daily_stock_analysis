export interface WatchlistPendingAnalysisState {
  analyzedToday: boolean;
  isTodayStatusLoading?: boolean;
  isTodayStatusUnknown?: boolean;
  activeTask?: unknown;
}

export function isWatchlistRowPendingAnalysis(row: WatchlistPendingAnalysisState): boolean {
  return !row.analyzedToday && !row.isTodayStatusLoading && !row.isTodayStatusUnknown && !row.activeTask;
}

export const US_INDEX_CODES = new Set([
  'SPX', '^GSPC', 'GSPC', 'DJI', '^DJI', 'DJIA', 'IXIC', '^IXIC', 'NASDAQ',
  'NDX', '^NDX', 'VIX', '^VIX', 'RUT', '^RUT',
]);

export function getUsQuoteKey(code: string): string {
  const key = code.trim().toUpperCase().replace(/\.US$/, '').replace(/-([A-Z])$/, '.$1');
  return US_INDEX_CODES.has(key) || /^[A-Z]{1,5}(?:\.[A-Z])?$/.test(key) ? key : '';
}

export function getUsWatchlistQuoteKeys(codes: string[]): string[] {
  return [...new Set(codes.map(getUsQuoteKey).filter(Boolean))].sort();
}
