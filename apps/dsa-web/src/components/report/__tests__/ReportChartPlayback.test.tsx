import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { StockTechnicalBar, StockTechnicalChartData, StockTechnicalMomentumPoint } from '../../../types/stockTechnicalChart';
import { StockTechnicalPanel } from '../StockTechnicalPanel';

const DAYS = ['2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04'];

function makeBar(index: number, overrides: Partial<StockTechnicalBar> = {}): StockTechnicalBar {
  return {
    date: DAYS[index],
    open: 100 + 4 * index,
    high: 104 + 4 * index,
    low: 98 + 4 * index,
    close: 102 + 4 * index,
    volume: 200 + 100 * index,
    supertrend: 96.25 + index,
    direction: 'bullish',
    directionChange: null,
    aiScore: 1,
    aiLabel: 'bullish',
    aiTrendStart: null,
    aiSignal: null,
    ...overrides,
  };
}

function makePoint(index: number, overrides: Partial<StockTechnicalMomentumPoint> = {}): StockTechnicalMomentumPoint {
  return {
    date: DAYS[index],
    squeezeState: index > 0 ? 'off' : 'on',
    squeezeReleased: index === 1,
    momentum: 1.25 + 0.5 * index,
    momentumHistogram: 'rising_above_zero',
    tsi: 11.5 + index,
    tsiSignal: 9.5 + index,
    rsi: 60 + index,
    ...overrides,
  };
}

const report: StockTechnicalChartData = {
  reportId: 71, stockCode: 'AAPL', market: 'us', reportAt: '2026-12-04T22:00:00Z', asOfSession: DAYS[3],
  status: 'available', reason: null, source: 'synthetic', priceBasis: 'unadjusted', dataMode: 'report_snapshot',
  bars: [makeBar(0, { aiTrendStart: 'bullish' }), makeBar(1), makeBar(2), makeBar(3, { aiSignal: 'bearish' })],
  indicators: { supertrend: { length: 10, factor: 2.5, neighbors: 3, dataPoints: 10, priceLength: 20, predictionLength: 100, movingAverage: 'WMA' } },
  momentumIndicators: {
    parameters: {
      squeeze: { bbLength: 20, bbStddevMultiplier: 2, kcLength: 20, kcTrueRangeMultiplier: 1.5, kcAverage: 'sma_true_range' },
      momentum: { length: 20, baseline: 'donchian_midpoint_and_sma_average', regression: 'least_squares_endpoint' },
      tsi: { longPeriod: 25, shortPeriod: 5, signalPeriod: 14, average: 'ema_sma_seed' },
      rsi: { period: 14, average: 'wilder_sma_seed' },
    },
    points: DAYS.map((_, index) => makePoint(index)),
  },
};

function renderChart(data: StockTechnicalChartData = report) {
  return render(<StockTechnicalPanel stockCode={data.stockCode} data={data} phase="ready" onRetry={vi.fn()} />);
}

function press(name: string) {
  fireEvent.click(screen.getByRole('button', { name }));
}

function displayedDays() {
  return [...screen.getByTestId('stock-technical-chart').querySelectorAll('[data-candle-date]')]
    .map((candle) => candle.getAttribute('data-candle-date'));
}

function readValue(label: string) {
  const readout = screen.getByRole('group', { name: '所选交易日行情' });
  return within(readout).getByText(label, { selector: 'dt' }).nextElementSibling?.textContent;
}

function seek(index: number) {
  fireEvent.change(screen.getByRole('slider', { name: '选择交易日' }), { target: { value: String(index) } });
}

describe('Technical chart playback', () => {
  it('advances every 900ms, pauses and resumes at the same frame, and stops at the report end', () => {
    vi.useFakeTimers();
    try {
      const { unmount } = renderChart();
      expect(displayedDays()).toEqual(DAYS);
      expect(screen.getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '1400');

      press('播放');
      expect(screen.getByRole('button', { name: '暂停' })).toBeVisible();
      expect(displayedDays()).toEqual(DAYS.slice(0, 1));
      expect(screen.getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '200');
      expect(readValue('收盘')).toBe('102.00');
      act(() => vi.advanceTimersByTime(899));
      expect(displayedDays()).toEqual(DAYS.slice(0, 1));
      act(() => vi.advanceTimersByTime(1));
      expect(displayedDays()).toEqual(DAYS.slice(0, 2));
      expect(screen.getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '500');
      expect(readValue('收盘')).toBe('106.00');

      press('暂停');
      act(() => vi.advanceTimersByTime(2700));
      expect(displayedDays()).toEqual(DAYS.slice(0, 2));
      expect(screen.getByRole('slider', { name: '选择交易日' })).toHaveAttribute('aria-valuetext', expect.stringContaining('106.00'));
      expect(readValue('Volume SuperTrend')).toBe('97.25');
      press('挤压动量');
      expect(readValue('动量')).toBe('1.75');
      expect(readValue('挤压状态')).toBe('本根刚解除挤压');
      press('TSI / RSI');
      expect(readValue('TSI')).toBe('12.50');
      expect(readValue('RSI')).toBe('61.00');

      press('播放');
      act(() => vi.advanceTimersByTime(900));
      expect(displayedDays()).toEqual(DAYS.slice(0, 3));
      expect(readValue('TSI')).toBe('13.50');
      press('挤压动量');
      expect(readValue('挤压状态')).toBe('未处于挤压');
      act(() => vi.advanceTimersByTime(900));
      expect(displayedDays()).toEqual(DAYS);
      expect(screen.getByRole('button', { name: '重播' })).toBeVisible();
      act(() => vi.advanceTimersByTime(900));
      expect(displayedDays()).toEqual(DAYS);

      press('重播');
      expect(displayedDays()).toEqual(DAYS.slice(0, 1));
      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps first-day prewarmed values and produces identical plots when unseen prices, volume, and indicators are changed', () => {
    const momentum = report.momentumIndicators!;
    const extremeFuture: StockTechnicalChartData = {
      ...report,
      bars: [report.bars[0], makeBar(1, {
        open: 1000, high: 2400, low: 900, close: 2200, volume: 10_000_000, supertrend: 7800,
        aiTrendStart: 'bearish', aiSignal: 'bearish',
      }), ...report.bars.slice(2)],
      momentumIndicators: { ...momentum, points: [momentum.points[0], makePoint(1, {
        momentum: -9800, momentumHistogram: 'falling_below_zero', tsi: -98, tsiSignal: -95, rsi: 1,
      }), ...momentum.points.slice(2)] },
    };

    const firstFrame = (data: StockTechnicalChartData) => {
      const { container, unmount } = renderChart(data);
      seek(0);
      expect(displayedDays()).toEqual([DAYS[0]]);
      expect(screen.getByText('1 个交易日')).toBeVisible();
      expect(container.querySelector(`time[datetime="${DAYS[1]}"]`)).not.toBeInTheDocument();
      expect(container.querySelector(`time[datetime="${DAYS[3]}"]`)).not.toBeInTheDocument();
      const candles = screen.getByTestId('stock-technical-chart');
      expect(candles.querySelectorAll('[data-volume-bar]')).toHaveLength(1);
      expect(candles.querySelector('[data-signal="confirmed"]')).not.toBeInTheDocument();
      expect(candles.querySelector('[data-signal="knn-start"]')).toBeInTheDocument();
      expect(readValue('Volume SuperTrend')).toBe('96.25');
      expect(readValue('KNN 状态')).toBe('偏多');
      const pricePlot = candles.innerHTML;
      expect(screen.getByTestId('stock-technical-price-volume')).toHaveAttribute('data-total-volume', '200');
      expect(candles.querySelector('[data-price-high="104"]')).toBeInTheDocument();

      press('挤压动量');
      expect(readValue('动量')).toBe('1.25');
      expect(readValue('挤压状态')).toBe('挤压中');
      const squeezePlot = screen.getByTestId('stock-technical-squeeze').innerHTML;

      press('TSI / RSI');
      expect(readValue('TSI')).toBe('11.50');
      expect(readValue('TSI 信号线')).toBe('9.50');
      expect(readValue('RSI')).toBe('60.00');
      const tsiPlot = screen.getByTestId('stock-technical-tsi').innerHTML;
      const rsiPlot = screen.getByTestId('stock-technical-rsi').innerHTML;
      unmount();
      return { pricePlot, squeezePlot, tsiPlot, rsiPlot };
    };

    expect(firstFrame(extremeFuture)).toEqual(firstFrame(report));
  });

  it('advances from the last observed day across a gap and does not invent indicators after the gap', () => {
    vi.useFakeTimers();
    try {
      const momentum = report.momentumIndicators!;
      renderChart({
        ...report, status: 'partial', reason: 'missing_sessions',
        bars: [{ ...report.bars[0], volume: null }, report.bars[1], makeBar(3, {
          volume: null, supertrend: null, direction: null, aiLabel: null, aiScore: null,
        })],
        momentumIndicators: { ...momentum, points: [momentum.points[0], momentum.points[1], makePoint(3, {
          squeezeState: null, squeezeReleased: null, momentum: null, momentumHistogram: null,
          tsi: null, tsiSignal: null, rsi: null,
        })] },
      });

      seek(0);
      expect(screen.queryByRole('checkbox', { name: '成交量' })).not.toBeInTheDocument();
      expect(screen.queryByTestId('stock-technical-price-volume')).not.toBeInTheDocument();
      expect(screen.getByTestId('stock-technical-price-volume-details')).toHaveTextContent('0/1 根 K 线有成交量数据');
      seek(1);
      expect(screen.getByRole('checkbox', { name: '成交量' })).toBeVisible();
      expect(screen.getByTestId('stock-technical-price-volume')).toHaveAttribute('data-valid-bar-count', '1');
      expect(screen.queryByText('部分交易日缺少行情。')).not.toBeInTheDocument();
      press('挤压动量');
      expect(readValue('动量')).toBe('1.75');
      expect(readValue('挤压状态')).toBe('本根刚解除挤压');
      press('播放');
      act(() => vi.advanceTimersByTime(900));
      expect(displayedDays()).toEqual([DAYS[0], DAYS[1], DAYS[3]]);
      expect(screen.getByText('部分交易日缺少行情。')).toBeVisible();
      expect(screen.getByText('该日暂无可用指标')).toBeVisible();
      press('量能趋势');
      expect(screen.getByText('该日暂无可用指标')).toBeVisible();
      press('TSI / RSI');
      expect(screen.getByText('该日暂无可用指标')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });
});
