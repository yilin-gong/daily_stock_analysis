/** Price and related evidence captured in a saved US stock report. */
export interface StockMoveExplanation {
  status: 'available' | 'unavailable';
  reason?: string | null;
  stockCode?: string | null;
  market: 'us' | string;
  sessionDate?: string | null;
  previousSessionDate?: string | null;
  observedAt?: string | null;
  phase?: string | null;
  direction?: 'up' | 'down' | 'flat' | null;
  changePct?: number | null;
  price?: number | null;
  previousClose?: number | null;
  basis?: 'completed_daily_close' | 'session_quote' | null;
  priceBasis?: 'unadjusted' | 'provider_adjusted' | 'split_dividend_adjusted' | null;
  currency?: string | null;
  source?: string | null;
  sourceUrl?: string | null;
  explanation?: {
    kind: 'publisher_attribution' | 'issuer_event' | 'co_movement' | 'unknown';
    text: string;
    sourceUrl?: string | null;
  } | null;
  catalysts?: StockMoveCatalyst[];
  comparisons?: StockMoveComparison[];
}

export interface StockMoveCatalyst {
  title: string;
  url: string;
  publisher?: string | null;
  publishedAt?: string | null;
  relationship: 'reported_explanation' | 'issuer_event' | 'related_issuer_coverage';
}

export interface StockMoveComparison {
  kind: 'benchmark' | 'sector';
  name: string;
  symbol?: string | null;
  sessionDate?: string | null;
  changePct: number;
  relativeChangePct?: number | null;
  relationship?: 'same_direction' | 'opposite_direction' | 'flat' | null;
  source?: string | null;
  sourceUrl?: string | null;
}
