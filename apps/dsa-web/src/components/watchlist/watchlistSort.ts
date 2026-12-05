import type { WatchlistQuote } from '../../api/watchlistQuotes';
import { getUsQuoteKey } from './watchlistRowState';

export const WATCHLIST_SORTS = [
  'original', 'change-desc', 'change-asc', 'price-desc', 'price-asc', 'symbol-asc', 'symbol-desc',
] as const;
export type WatchlistSort = typeof WATCHLIST_SORTS[number];

const STORAGE_KEY = 'dsa.watchlist.sort';
const symbolOrder = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });

export function readWatchlistSort(): WatchlistSort {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    return WATCHLIST_SORTS.find((sort) => sort === saved) ?? 'original';
  } catch {
    return 'original';
  }
}

export function saveWatchlistSort(sort: WatchlistSort) {
  try {
    window.localStorage.setItem(STORAGE_KEY, sort);
  } catch {
    // The selected order still works for this session when storage is unavailable.
  }
}

export function hasQuotePrice<T extends WatchlistQuote>(quote: T | undefined): quote is T & { currentPrice: number } {
  return Boolean(quote && typeof quote.currentPrice === 'number' && Number.isFinite(quote.currentPrice) && quote.currentPrice > 0);
}

export function sortWatchlistRows<Row extends { code: string }>(
  rows: Row[], sort: WatchlistSort, quotes: ReadonlyMap<string, WatchlistQuote>,
): Row[] {
  if (sort === 'original') return rows;
  const direction = sort.endsWith('-asc') ? 1 : -1;
  if (sort === 'symbol-asc' || sort === 'symbol-desc') {
    return [...rows].sort((a, b) => direction * symbolOrder.compare(a.code, b.code));
  }

  const byPrice = sort === 'price-asc' || sort === 'price-desc';
  const withValues = rows.map((row) => {
    const quote = quotes.get(getUsQuoteKey(row.code));
    const value = hasQuotePrice(quote) ? (byPrice ? quote.currentPrice : quote.changePercent) : null;
    return { row, value: typeof value === 'number' && Number.isFinite(value) ? value : null };
  });
  return withValues.sort((a, b) => {
    if (a.value === null || b.value === null) return Number(a.value === null) - Number(b.value === null);
    return direction * (a.value - b.value);
  }).map(({ row }) => row);
}
