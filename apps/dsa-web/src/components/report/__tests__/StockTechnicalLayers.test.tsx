import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { StockTechnicalBar, StockTechnicalMomentumPoint } from '../../../types/stockTechnicalChart';
import { StockTechnicalChart, type StockTechnicalChartLayers } from '../StockTechnicalChart';

const DATES = ['2026-12-01', '2026-12-02', '2026-12-04', '2026-12-07'];

function candle(date: string, index: number): StockTechnicalBar {
  return {
    date, open: 100 + index, high: 108 + index, low: 97 + index, close: 105 + index,
    volume: 300 + 50 * index, supertrend: 95 + index, direction: 'bullish',
    directionChange: null, aiScore: 1, aiLabel: 'bullish', aiTrendStart: null, aiSignal: null,
  };
}

const bars = DATES.map((date, i): StockTechnicalBar => ({
  ...candle(date, i),
  sessionBreak: i === 2,
  ema20: 99 + i, ema50: 98 + i, bbUpper: 110 + i, bbMiddle: 101 + i, bbLower: 92 + i,
  volumeSma20: 280 + i, macd: i < 2 ? 400 + i : -300 + i,
  macdSignal: i < 2 ? 250 + i : -110 + i, macdHistogram: i < 2 ? 150 : -190,
}));

const momentum = DATES.map((date, i): StockTechnicalMomentumPoint => ({
  date, momentum: i < 2 ? 3 + i : -9 + i, momentumHistogram: i < 2 ? 'rising_above_zero' : 'falling_below_zero',
  squeezeState: 'on', squeezeReleased: false, tsi: 14 + i, tsiSignal: 10 + i, rsi: 62 + i,
}));

const allLayers: StockTechnicalChartLayers = {
  trend: true, ema: true, bollinger: true, volume: true, volumeAverage: true,
  squeeze: true, macd: true, strength: true,
};

const labels = {
  price: 'Daily candles', volume: 'Volume', squeeze: 'Squeeze momentum', tsi: 'TSI', rsi: 'RSI',
  ema20: 'EMA 20', ema50: 'EMA 50', bollinger: 'Bollinger Bands', volumeAverage: '20-day average volume',
  macd: 'MACD', macdSignal: 'MACD signal', macdHistogram: 'MACD histogram',
};

function chart({ samples = bars, points = momentum, layers = allLayers }: {
  samples?: StockTechnicalBar[];
  points?: StockTechnicalMomentumPoint[];
  layers?: StockTechnicalChartLayers;
} = {}) {
  return <StockTechnicalChart bars={samples} index={samples.length - 1} inspect={vi.fn()} pin={vi.fn()} clearInspection={() => false}
    inspectLabel="Select session" hintId="chart-hint" layers={layers} momentum={points}
    priceAxis={(value) => value.toFixed(2)} dateAxis={(date) => date.slice(5)} labels={labels} />;
}

function overlay(svg: HTMLElement, name: string) {
  return svg.querySelector(`[data-overlay="${name}"]`);
}

function axis(svg: HTMLElement): number[] {
  return [...svg.querySelectorAll('[data-axis-value]')].map((node) => Number(node.getAttribute('data-axis-value')));
}

describe('StockTechnicalChart layers', () => {
  it('draws all selected overlays together and aligns independently scaled subplots', () => {
    render(chart());

    const price = screen.getByTestId('stock-technical-chart');
    const macd = screen.getByTestId('stock-technical-macd');
    const squeeze = screen.getByTestId('stock-technical-squeeze');
    const tsi = screen.getByTestId('stock-technical-tsi');
    const rsi = screen.getByTestId('stock-technical-rsi');
    const sharedCursor = price.querySelector('[data-chart-cursor]')?.getAttribute('x1');

    expect(price.querySelectorAll('[data-candle-date]')).toHaveLength(4);
    expect(price.querySelectorAll('[data-volume-bar]')).toHaveLength(4);
    for (const name of ['ema20', 'ema50', 'bbUpper', 'bbMiddle', 'bbLower', 'volumeSma20']) {
      expect(overlay(price, name)?.querySelectorAll('path')).toHaveLength(2);
    }
    expect(price.querySelectorAll('[data-band="bollinger"]')).toHaveLength(2);
    expect(overlay(macd, 'macd')?.querySelectorAll('path')).toHaveLength(2);
    expect(overlay(macd, 'macdSignal')?.querySelectorAll('path')).toHaveLength(2);
    expect(overlay(macd, 'macdHistogram')?.querySelectorAll('rect')).toHaveLength(4);
    expect(overlay(macd, 'macdHistogram')?.querySelectorAll('[data-direction="bearish"]')).toHaveLength(2);
    for (const plot of [price, macd, squeeze, tsi, rsi]) {
      expect(plot.querySelectorAll('[data-session-gap]')).toHaveLength(1);
      expect(plot.querySelector('[data-chart-cursor]')).toHaveAttribute('x1', sharedCursor);
    }
    expect(Math.max(...axis(price))).toBeLessThan(140);
    expect(Math.max(...axis(macd))).toBeGreaterThan(400);
    expect(Math.max(...axis(squeeze))).toBeLessThan(10);
    expect(Math.max(...axis(tsi))).toBeLessThan(22);
    expect(axis(rsi)).toEqual([100, 70, 30, 0]);
  });

  it('omits toggled and absent series while retaining the same daily candle slots', () => {
    const { rerender } = render(chart());
    const price = screen.getByTestId('stock-technical-chart');
    const dates = [...price.querySelectorAll('[data-candle-date]')].map((node) => node.getAttribute('data-candle-date'));
    rerender(chart({ layers: { ...allLayers, ema: false, volume: false, macd: false, strength: false } }));
    expect([...price.querySelectorAll('[data-candle-date]')].map((node) => node.getAttribute('data-candle-date'))).toEqual(dates);
    expect(overlay(price, 'ema20')).not.toBeInTheDocument();
    expect(overlay(price, 'bbUpper')).toBeInTheDocument();
    expect(overlay(price, 'volumeSma20')).toBeInTheDocument();
    expect(price.querySelector('[data-volume-bar]')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stock-technical-macd')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stock-technical-rsi')).not.toBeInTheDocument();
    expect(screen.getByTestId('stock-technical-squeeze')).toBeInTheDocument();

    rerender(chart({ samples: DATES.map(candle), points: [] }));
    expect(price.querySelectorAll('[data-candle-date]')).toHaveLength(4);
    expect(price.querySelector('[data-overlay]')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stock-technical-macd')).not.toBeInTheDocument();
    expect(price.innerHTML).not.toMatch(/NaN|Infinity/);
  });

  it('leaves a null point empty and ignores oscillator data beyond the visible or matching dates', () => {
    const samples = [{ ...bars[0], ema20: null }, bars[1]];
    const { rerender } = render(chart({ samples, points: momentum }));
    const price = screen.getByTestId('stock-technical-chart');
    const squeeze = screen.getByTestId('stock-technical-squeeze');
    expect(overlay(price, 'ema20')?.querySelectorAll('circle')).toHaveLength(1);
    expect(overlay(price, 'ema20')?.querySelector('path')).not.toBeInTheDocument();
    expect(price.querySelector('[data-session-gap]')).not.toBeInTheDocument();
    expect(squeeze.querySelectorAll('[data-histogram]')).toHaveLength(2);
    expect(Math.max(...axis(squeeze))).toBeLessThan(5);

    const mismatched = [momentum[0], { ...momentum[3], momentum: 1_000_000, tsi: 999 }, ...momentum.slice(2)];
    rerender(chart({ samples, points: mismatched }));
    expect(squeeze.querySelectorAll('[data-histogram]')).toHaveLength(1);
    expect(Math.max(...axis(squeeze))).toBeLessThan(5);
    expect(Math.max(...axis(screen.getByTestId('stock-technical-tsi')))).toBeLessThan(20);

    rerender(chart({ samples, points: momentum.slice(0, 2).map((point) => ({ ...point, momentum: null })) }));
    expect(squeeze.querySelectorAll('[data-squeeze]')).toHaveLength(2);
    expect(axis(squeeze)).toEqual([]);
  });

  it('draws measured zero for oscillators with values and omits entirely missing panels', () => {
    const samples = [candle(DATES[0], 0), candle(DATES[1], 1)];
    const points = momentum.slice(0, 2).map((point) => ({ ...point, momentum: null, tsi: null, tsiSignal: null, rsi: null }));
    const { rerender } = render(chart({ samples, points }));

    expect(screen.queryByTestId('stock-technical-macd')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stock-technical-tsi')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stock-technical-rsi')).not.toBeInTheDocument();
    expect(axis(screen.getByTestId('stock-technical-squeeze'))).toEqual([]);

    rerender(chart({
      samples: samples.map((bar) => ({ ...bar, macd: 0, macdSignal: 0, macdHistogram: 0 })),
      points: points.map((point) => ({ ...point, momentum: 0, tsi: 0, tsiSignal: 0, rsi: 0 })),
    }));
    for (const name of ['macd', 'squeeze', 'tsi', 'rsi']) {
      expect(axis(screen.getByTestId(`stock-technical-${name}`))).toContain(0);
    }
    expect(overlay(screen.getByTestId('stock-technical-macd'), 'macd')?.querySelector('path')).toBeInTheDocument();
    expect(screen.getByTestId('stock-technical-rsi').querySelector('[data-comparison="false"]')).toBeInTheDocument();
  });
});
