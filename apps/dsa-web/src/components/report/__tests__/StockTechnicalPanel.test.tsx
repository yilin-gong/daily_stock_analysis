import { act, fireEvent, render, screen, within } from '@testing-library/react';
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
    expect(screen.queryByRole('checkbox', { name: '成交量' })).not.toBeInTheDocument();

    fireEvent.change(slider, { target: { value: '2' } });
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

  it('shows a price cache receipt only when the server confirms saving or reusing provider history', () => {
    const show = (data: StockTechnicalChartData) => <StockTechnicalPanel stockCode="AAPL" data={data} phase="ready" onRetry={vi.fn()} />;
    const reconstructed: StockTechnicalChartData = { ...chart, dataMode: 'provider_reconstruction' };
    const { rerender } = render(show(reconstructed));
    expect(screen.queryByText('历史行情已保存')).not.toBeInTheDocument();
    rerender(show({ ...reconstructed, priceCache: 'saved' }));
    expect(screen.getByText('历史行情已保存')).toBeVisible();
    rerender(show({ ...reconstructed, priceCache: 'reused' }));
    expect(screen.getByText('已复用历史行情')).toBeVisible();
    expect(screen.queryByText('历史行情已保存')).not.toBeInTheDocument();
    rerender(show({ ...chart, priceCache: 'reused' }));
    expect(screen.queryByText('已复用历史行情')).not.toBeInTheDocument();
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

  it('plays the observed prefix, pauses, keeps playing across indicator groups, and restarts at the end', async () => {
    vi.useFakeTimers();
    try {
      render(<StockTechnicalPanel stockCode="AAPL" data={chart} phase="ready" onRetry={vi.fn()} />);
      const svg = screen.getByTestId('stock-technical-chart');
      const candleDates = () => [...svg.querySelectorAll('[data-candle-date]')].map((bar) => bar.getAttribute('data-candle-date'));
      const slider = screen.getByRole('slider', { name: '选择交易日' });
      expect(candleDates()).toEqual(['2026-12-01', '2026-12-02', '2026-12-04']);
      expect(screen.getByRole('button', { name: '播放' })).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(1800));
      expect(slider).toHaveValue('2');

      fireEvent.click(screen.getByRole('button', { name: '播放' }));
      expect(candleDates()).toEqual(['2026-12-01']);
      expect(svg.querySelector('[data-signal]')).not.toBeInTheDocument();
      expect(screen.queryByText('最近信号变化')).not.toBeInTheDocument();
      expect(screen.queryByText(/报告行情截止/)).not.toBeInTheDocument();
      expect(screen.queryByText('部分交易日缺少行情。')).not.toBeInTheDocument();
      expect(screen.queryByRole('checkbox', { name: '成交量' })).not.toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(899));
      expect(slider).toHaveValue('0');
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(candleDates()).toEqual(['2026-12-01', '2026-12-02']);
      expect(svg.querySelectorAll('[data-volume-bar]')).toHaveLength(1);
      expect(svg.querySelector('[data-signal="confirmed"]')).toBeInTheDocument();
      expect(svg.querySelector('[data-signal="flip"]')).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: '暂停' }));
      await act(async () => vi.advanceTimersByTimeAsync(1800));
      expect(slider).toHaveValue('1');
      fireEvent.click(screen.getByRole('button', { name: '播放' }));
      fireEvent.click(screen.getByRole('button', { name: '挤压动量' }));
      expect(screen.queryByTestId('stock-technical-squeeze')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'TSI / RSI' }));
      expect(screen.queryByTestId('stock-technical-tsi')).not.toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(900));
      expect(slider).toHaveValue('2');
      expect(screen.getByTestId('stock-technical-tsi')).toBeVisible();
      expect(screen.getByTestId('stock-technical-rsi')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: '挤压动量' }));
      expect(screen.getByTestId('stock-technical-squeeze')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: '重播' }));
      expect(candleDates()).toEqual(['2026-12-01']);
      expect(screen.queryByTestId('stock-technical-squeeze')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('pauses on both slider dragging and a date change, and clears playback on another report or unmount', async () => {
    vi.useFakeTimers();
    try {
      const { rerender, unmount } = render(<StockTechnicalPanel stockCode="AAPL" data={chart} phase="ready" onRetry={vi.fn()} />);
      const slider = screen.getByRole('slider');
      fireEvent.click(screen.getByRole('button', { name: '播放' }));
      fireEvent.pointerDown(slider);
      expect(screen.getByRole('button', { name: '播放' })).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(900));
      expect(slider).toHaveValue('0');
      fireEvent.click(screen.getByRole('button', { name: '播放' }));
      fireEvent.change(slider, { target: { value: '1' } });
      expect(screen.getByRole('button', { name: '播放' })).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(900));
      expect(slider).toHaveValue('1');
      fireEvent.click(screen.getByRole('button', { name: '播放' }));
      expect(vi.getTimerCount()).toBe(1);
      rerender(<StockTechnicalPanel stockCode="MSFT" data={{ ...chart, stockCode: 'MSFT', reportId: 15 }} phase="ready" onRetry={vi.fn()} />);
      expect(screen.getByTestId('stock-technical-ticker')).toHaveTextContent('MSFT');
      expect(slider).toHaveValue('2');
      expect(vi.getTimerCount()).toBe(0);
      fireEvent.click(screen.getByRole('button', { name: '播放' }));
      expect(vi.getTimerCount()).toBe(1);
      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows a single observed candle without a playback or date scrubbing control', () => {
    render(<StockTechnicalPanel stockCode="AAPL" data={{ ...chart, bars: [candle('2026-12-04')] }} phase="ready" onRetry={vi.fn()} />);
    expect(screen.getByTestId('stock-technical-chart').querySelectorAll('[data-candle-date]')).toHaveLength(1);
    expect(screen.queryByTestId('stock-technical-playback')).not.toBeInTheDocument();
    expect(screen.queryByRole('slider')).not.toBeInTheDocument();
  });

  it('combines selected price overlays and synchronized panels, then restores the sparse default', () => {
    const upgraded: StockTechnicalChartData = {
      ...chart,
      bars: chart.bars.map((bar) => bar.date === '2026-12-04' ? {
        ...bar, ema20: 105.27, ema50: 101.33, bbUpper: 122.05, bbMiddle: 106.21, bbLower: 90.37,
        volumeSma20: 78, macd: 1.81, macdSignal: 1.55, macdHistogram: 0.26,
      } : bar),
    };
    render(<StockTechnicalPanel stockCode="AAPL" data={upgraded} phase="ready" onRetry={vi.fn()} />);
    const price = screen.getByTestId('stock-technical-chart');
    expect(price.querySelector('[data-overlay="ema20"]')).toBeInTheDocument();
    expect(price.querySelector('[data-overlay="ema50"]')).toBeInTheDocument();
    expect(price.querySelector('[data-overlay="bbUpper"]')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stock-technical-macd')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('组合指标', { selector: 'summary' }));
    const options = within(screen.getByTestId('stock-technical-combination'));
    for (const name of ['布林带 (20, 2)', '20 日均量', '挤压动量', 'MACD', 'TSI / RSI']) {
      fireEvent.click(options.getByRole('checkbox', { name }));
    }
    expect(price.querySelector('[data-signal="confirmed"]')).toBeInTheDocument();
    for (const series of ['bbUpper', 'bbMiddle', 'bbLower', 'volumeSma20']) {
      expect(price.querySelector(`[data-overlay="${series}"]`)).toBeInTheDocument();
    }
    for (const panel of ['squeeze', 'macd', 'tsi', 'rsi']) {
      expect(screen.getByTestId(`stock-technical-${panel}`)).toBeVisible();
    }
    const readout = within(screen.getByRole('group', { name: '所选交易日行情' }));
    for (const value of ['105.27', '101.33', '122.05', '78', '1.81', '1.55', '0.26', '3.06']) {
      expect(readout.getByText(value)).toBeVisible();
    }

    fireEvent.change(screen.getByRole('slider'), { target: { value: '1' } });
    for (const value of ['105.27', '122.05', '78', '1.81', '0.26', '3.06']) {
      expect(readout.queryByText(value)).not.toBeInTheDocument();
    }
    expect(readout.getByText('布林上轨').nextElementSibling).toHaveTextContent('—');
    expect(readout.getByText('DIF 主线').nextElementSibling).toHaveTextContent('—');
    expect(price.querySelector('[data-candle-date="2026-12-04"]')).not.toBeInTheDocument();

    fireEvent.click(options.getByRole('button', { name: '恢复默认组合' }));
    expect(options.getByRole('checkbox', { name: 'EMA 20 / 50' })).toBeChecked();
    expect(options.getByRole('checkbox', { name: 'MACD' })).not.toBeChecked();
    expect(options.getByRole('checkbox', { name: '布林带 (20, 2)' })).not.toBeChecked();
    expect(screen.getByRole('button', { name: '量能趋势' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('slider')).toHaveValue('1');
  });
});
