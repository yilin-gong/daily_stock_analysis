export type StockTechnicalInterval = '1d' | '1h';
export type StockTechnicalViewInterval = StockTechnicalInterval | '5m';

export type StockTechnicalChartLoadPhase = 'loading' | 'error' | 'ready';

type TrendDirection = 'bullish' | 'bearish';

export interface StockTechnicalBar {
  date: string;
  timestamp?: string | null;
  endedAt?: string | null;
  shortened?: boolean | null;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number | null;
  marketSession?: 'pre' | 'regular' | 'post' | null;
  sessionBreak?: boolean | null;
  ema20?: number | null;
  ema50?: number | null;
  bbUpper?: number | null;
  bbMiddle?: number | null;
  bbLower?: number | null;
  macd?: number | null;
  macdSignal?: number | null;
  macdHistogram?: number | null;
  volumeSma20?: number | null;
  supertrend: number | null;
  direction: TrendDirection | null;
  directionChange: TrendDirection | null;
  aiScore: number | null;
  aiLabel: TrendDirection | 'neutral' | null;
  aiTrendStart: TrendDirection | null;
  aiSignal: TrendDirection | null;
}

export interface StockTechnicalMomentumPoint {
  date: string;
  timestamp?: string | null;
  squeezeState: 'on' | 'off' | 'neutral' | null;
  squeezeReleased: boolean | null;
  momentum: number | null;
  momentumHistogram: 'rising_above_zero' | 'falling_above_zero' | 'falling_below_zero' | 'rising_below_zero' | 'neutral' | null;
  tsi: number | null;
  tsiSignal: number | null;
  rsi: number | null;
}

export interface StockTechnicalMomentumIndicators {
  parameters: {
    squeeze: { bbLength: number; bbStddevMultiplier: number; kcLength: number; kcTrueRangeMultiplier: number; kcAverage: string };
    momentum: { length: number; baseline: string; regression: string };
    tsi: { longPeriod: number; shortPeriod: number; signalPeriod: number; average: string };
    rsi: { period: number; average: string };
  };
  points: StockTechnicalMomentumPoint[];
}

export interface StockTechnicalPlotData {
  stockCode: string;
  market: string | null;
  interval?: StockTechnicalInterval;
  asOfAt?: string | null;
  sessionTimezone?: string | null;
  providerFetchedAt?: string | null;
  asOfSession: string | null;
  status: 'available' | 'partial' | 'unavailable';
  reason: string | null;
  source: string | null;
  priceBasis: 'unadjusted' | 'provider_adjusted' | 'unknown' | null;
  priceCache?: 'saved' | 'reused' | null;
  dataMode: 'report_snapshot' | 'local_reconstruction' | 'provider_reconstruction' | null;
  bars: StockTechnicalBar[];
  indicators: {
    supertrend: { length: number; factor: number; neighbors: number; dataPoints: number; priceLength: number; predictionLength: number; movingAverage: 'WMA' };
    ema?: { periods: number[]; average: 'ema_sma_seed' };
    bollinger?: { period: number; stddevMultiplier: number; middleAverage: 'sma'; stddev: 'population' };
    macd?: {
      fastPeriod: number;
      slowPeriod: number;
      signalPeriod: number;
      average: 'ema_sma_seed';
      histogram?: 'dif_minus_dea';
    };
    volumeSma?: { period: number; average: 'sma' };
  };
  momentumIndicators?: StockTechnicalMomentumIndicators | null;
}

export interface StockTechnicalChartData extends StockTechnicalPlotData {
  reportId: number;
  reportAt: string | null;
}
