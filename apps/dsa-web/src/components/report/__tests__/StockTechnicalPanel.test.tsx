import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { StockTechnicalBar, StockTechnicalChartData } from '../../../types/stockTechnicalChart';
import { StockTechnicalPanel } from '../StockTechnicalPanel';

function candle(date: string, fields: Partial<StockTechnicalBar> = {}): StockTechnicalBar {
  return {
    date, open: 100, high: 110, low: 95, close: 103, volume: null,
    supertrend: null, direction: null, directionChange: null, aiScore: null, aiLabel: null,
    aiTrendStart: null, aiSignal: null, ...fields,
  };
}

const chart: StockTechnicalChartData = {
  reportId: 14, stockCode: 'AAPL', market: 'us', reportAt: '2026-12-04T22:05:00Z', asOfSession: '2026-12-04',
  status: 'partial', reason: 'missing_sessions', source: 'YfinanceFetcher', priceBasis: 'provider_adjusted', dataMode: 'local_reconstruction',
  bars: [
    candle('2026-12-07'),
    candle('2026-12-04', { open: 102, close: 99, volume: 103, supertrend: 107, direction: 'bearish', directionChange: 'bearish', aiLabel: 'neutral' }),
    candle('2026-12-01'),
    candle('2026-12-02', { close: 102, volume: 83, supertrend: 97, direction: 'bullish', directionChange: 'bullish', aiLabel: 'bullish', aiSignal: 'bullish', aiTrendStart: 'bullish' }),
  ],
  indicators: { supertrend: { length: 10, factor: 2.5, neighbors: 3, dataPoints: 10, priceLength: 20, predictionLength: 100, movingAverage: 'WMA' } },
  momentumIndicators: {
    parameters: {
      squeeze: { bbLength: 20, bbStddevMultiplier: 2, kcLength: 20, kcTrueRangeMultiplier: 1.5, kcAverage: 'SMA' },
      momentum: { length: 20, baseline: 'midpoint', regression: 'linear' },
      tsi: { longPeriod: 25, shortPeriod: 5, signalPeriod: 14, average: 'EMA' }, rsi: { period: 14, average: 'WMA' },
    },
    points: [{ date: '2026-12-04', squeezeState: 'off', squeezeReleased: true, momentum: -1.2, momentumHistogram: 'falling_below_zero', tsi: 3.06, tsiSignal: 2, rsi: 47 }],
  },
};

describe('StockTechnicalPanel', () => {
  it('plots real OHLC, volume and distinct calculated change marks, with a dated accessible readout', () => {
    const { container } = render(<StockTechnicalPanel stockCode="AAPL" data={chart} phase="ready" onRetry={vi.fn()} />);

    expect(screen.getByTestId('stock-technical-ticker')).toHaveTextContent('AAPL');
    expect(screen.getByTestId('stock-technical-market')).toHaveTextContent('US');
    expect(screen.getByText(/Yahoo Finance/)).toBeVisible();
    expect(screen.getByText('部分交易日缺少行情。')).toBeVisible();
    const candles = screen.getByRole('img', { name: 'AAPL 日线 K 线图' });
    expect([...candles.querySelectorAll('[data-candle-date]')].map((node) => node.getAttribute('data-candle-date'))).toEqual(['2026-12-01', '2026-12-02', '2026-12-04']);
    expect(candles.querySelectorAll('[data-volume-bar]')).toHaveLength(2);
    for (const kind of ['confirmed', 'flip', 'knn-start']) expect(candles.querySelector(`[data-signal="${kind}"]`)).toBeInTheDocument();

    const values = screen.getByRole('group', { name: '所选交易日行情' });
    expect(within(values).getByText('混合')).toBeVisible();
    expect(within(values).getByText('99.00')).toBeVisible();
    const slider = screen.getByRole('slider', { name: '选择交易日' });
    expect(slider).toHaveAttribute('aria-valuetext', expect.stringContaining('99.00'));
    fireEvent.change(slider, { target: { value: '1' } });
    expect(within(values).getByText('KNN 确认翻转')).toBeVisible();
    expect(within(values).getByText('偏多')).toBeVisible();
    expect(slider).toHaveAttribute('aria-valuetext', expect.stringContaining('102.00'));
    fireEvent.change(slider, { target: { value: '0' } });
    expect(within(values).getByText('该日暂无可用指标')).toBeVisible();
    expect(within(values).queryByText('KNN 确认翻转')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('checkbox', { name: '成交量' }));
    expect(container.querySelector('[data-volume-bar]')).not.toBeInTheDocument();
  });

  it('switches among all three chart groups and plots only dated auxiliary samples', () => {
    render(<StockTechnicalPanel stockCode="AAPL" data={chart} phase="ready" onRetry={vi.fn()} />);
    const values = screen.getByRole('group', { name: '所选交易日行情' });
    fireEvent.click(screen.getByRole('button', { name: '挤压动量' }));
    expect(screen.getByRole('button', { name: '挤压动量' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('stock-technical-squeeze').querySelectorAll('[data-histogram]')).toHaveLength(1);
    expect(within(values).getByText('挤压解除')).toBeVisible();
    expect(screen.getByTestId('stock-technical-chart').querySelector('[data-signal]')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'TSI / RSI' }));
    expect(screen.getByTestId('stock-technical-tsi')).toBeVisible();
    expect(screen.getByTestId('stock-technical-rsi')).toBeVisible();
    expect(within(values).getByText('3.06')).toBeVisible();
    expect(within(values).getByText('47.00')).toBeVisible();
    expect(screen.queryByTestId('stock-technical-squeeze')).not.toBeInTheDocument();
  });

  it('preserves the stock identity in loading, error and unavailable states', () => {
    const onRetry = vi.fn();
    const { rerender } = render(<StockTechnicalPanel stockCode="AAPL" data={null} phase="loading" onRetry={onRetry} language="en" />);
    expect(screen.getByText('Loading the technical chart…')).toBeVisible();
    expect(screen.getByTestId('stock-technical-ticker')).toHaveTextContent('AAPL');
    rerender(<StockTechnicalPanel stockCode="AAPL" data={null} phase="error" onRetry={onRetry} language="en" />);
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    rerender(<StockTechnicalPanel stockCode="AAPL" data={{ ...chart, status: 'unavailable', reason: 'no_daily_bars', bars: [] }} phase="ready" onRetry={onRetry} language="en" />);
    expect(screen.getByText('No daily candles are available at the report cutoff.')).toBeVisible();
    expect(screen.queryByTestId('stock-technical-chart')).not.toBeInTheDocument();
  });

  it('retains same-report candles while the provider is pending and allows one manual retry', () => {
    const onRetry = vi.fn();
    const data = { ...chart, reason: 'provider_pending' };
    const { rerender } = render(<StockTechnicalPanel stockCode="AAPL" data={data} phase="ready" onRetry={onRetry} />);
    expect(screen.getByTestId('stock-technical-chart')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalledOnce();
    rerender(<StockTechnicalPanel stockCode="AAPL" data={data} phase="loading" onRetry={onRetry} />);
    expect(screen.getByText('正在加载技术走势…')).toBeVisible();
    expect(screen.getByTestId('stock-technical-chart')).toBeVisible();
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
  });

  it.each([
    ['zh', '本次分析失败，技术图不可用。'],
    ['en', 'The analysis for this report failed. The technical chart is unavailable.'],
    ['ko', '이 리포트의 분석에 실패하여 기술 차트를 사용할 수 없습니다.'],
  ] as const)('explains a failed report in %s without offering a quote retry', (language, message) => {
    render(<StockTechnicalPanel stockCode="AAPL" data={{ ...chart, status: 'unavailable', reason: 'report_failed', bars: [] }} phase="ready" onRetry={vi.fn()} language={language} />);
    expect(screen.getByRole('status')).toHaveTextContent(message);
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});
