import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { StockTechnicalBar } from '../../../types/stockTechnicalChart';
import { StockTechnicalChart } from '../StockTechnicalChart';

const DATE = '2026-11-27';
const timestamp = (time: string) => `${DATE}T${time}:00-05:00`;
const displayTime = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});

function candle(time: string, close: number, marketSession: StockTechnicalBar['marketSession']): StockTechnicalBar {
  return {
    date: DATE, timestamp: timestamp(time), open: 100, high: 110, low: 95, close, volume: 200, marketSession,
    supertrend: null, direction: null, directionChange: null, aiScore: null, aiLabel: null, aiTrendStart: null, aiSignal: null,
  };
}

const labels = {
  price: '5-minute candles', volume: 'Volume', squeeze: 'Squeeze momentum', tsi: 'TSI', rsi: 'RSI', ema20: 'EMA 20',
  ema50: 'EMA 50', bollinger: 'Bollinger Bands', volumeAverage: 'Average volume', macd: 'MACD',
  macdSignal: 'MACD signal', macdHistogram: 'MACD histogram',
};

function chart(bars: StockTechnicalBar[], props: Partial<React.ComponentProps<typeof StockTechnicalChart>> = {}) {
  return <StockTechnicalChart bars={bars} interval="5m" index={bars.length - 1} inspect={vi.fn()} pin={vi.fn()}
    clearInspection={() => false} inspectLabel="Select a candle" hintId="chart-hint"
    layers={{ trend: false, ema: false, bollinger: false, volume: true, volumeAverage: false, squeeze: false, macd: false, strength: false }}
    momentum={[]} priceAxis={String} dateAxis={(date) => date} timeAxis={(stamp) => displayTime.format(new Date(stamp))}
    labels={labels} {...props} />;
}

function plot(svg: HTMLElement) {
  return [...svg.querySelectorAll('[data-candle-timestamp]')];
}

function center(group: Element) {
  return Number(group.querySelector('line')?.getAttribute('x1'));
}

function pointer(svg: HTMLElement, action: 'pointermove' | 'pointerup', clientX: number) {
  fireEvent(svg, new MouseEvent(action, { bubbles: true, clientX, button: 0 }));
}

describe('StockTechnicalChart intraday scale', () => {
  it('retains real gaps and colors each candle, wick and volume as a single price direction', () => {
    const inspect = vi.fn();
    const pin = vi.fn();
    const bars = [candle('09:25', 108, 'pre'), candle('09:30', 97, 'regular'), candle('09:45', 100, 'regular')];
    render(chart(bars, { inspect, pin, timeScale: { startsAt: timestamp('09:00'), endsAt: timestamp('13:00'), asOfAt: timestamp('09:53') } }));

    const svg = screen.getByTestId('stock-technical-chart');
    const groups = plot(svg);
    expect(groups.map((group) => group.getAttribute('data-direction'))).toEqual(['bullish', 'bearish', 'neutral']);
    expect(groups.map((group) => group.getAttribute('data-candle-session'))).toEqual(['pre', 'regular', 'regular']);
    const [first, second, third] = groups.map(center);
    expect((third - second) / (second - first)).toBeCloseTo(3);
    expect(svg.querySelectorAll('[data-session-gap]')).toHaveLength(1);
    expect(svg).toHaveTextContent('09:00');
    expect(svg).toHaveTextContent('09:50');
    expect(svg).not.toHaveTextContent('09:53');
    expect(svg).not.toHaveTextContent('13:00');
    for (const group of groups) {
      const [body, volume] = [...group.querySelectorAll('rect')];
      expect(volume).toHaveAttribute('data-volume-bar', 'true');
      expect(volume).toHaveAttribute('x', body.getAttribute('x'));
      expect(volume).toHaveAttribute('width', body.getAttribute('width'));
    }

    vi.spyOn(svg, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 264));
    pointer(svg, 'pointermove', third);
    expect(inspect).toHaveBeenLastCalledWith(2);
    pointer(svg, 'pointermove', (second + third) / 2);
    expect(inspect).toHaveBeenLastCalledWith(null);
    pointer(svg, 'pointerup', (second + third) / 2);
    expect(pin).not.toHaveBeenCalled();
    pointer(svg, 'pointerup', second);
    expect(pin).toHaveBeenLastCalledWith(1, true);
  });

  it('marks verified early-close session bounds and truncates shading at the last completed interval', () => {
    const bars = [candle('09:25', 105, 'pre'), candle('09:30', 98, 'regular'), candle('13:00', 100, 'post')];
    render(chart(bars, { timeScale: {
      startsAt: timestamp('04:00'), endsAt: timestamp('17:00'), asOfAt: timestamp('13:08'),
      segments: [
        { marketSession: 'pre', sessionStartsAt: timestamp('04:00'), sessionEndsAt: timestamp('09:30'), label: 'Pre-market' },
        { marketSession: 'regular', sessionStartsAt: timestamp('09:30'), sessionEndsAt: timestamp('13:00'), label: 'Regular' },
        { marketSession: 'post', sessionStartsAt: timestamp('13:00'), sessionEndsAt: timestamp('17:00'), label: 'After-hours' },
      ],
    } }));

    const svg = screen.getByTestId('stock-technical-chart');
    const bands = [...svg.querySelectorAll('[data-session-band]')];
    expect(bands.map((band) => band.getAttribute('data-session-band'))).toEqual(['pre', 'regular', 'post']);
    const [pre, regular, post] = bands.map((band) => band.querySelector('rect')!);
    expect(Number(pre.getAttribute('x')) + Number(pre.getAttribute('width'))).toBeCloseTo(Number(regular.getAttribute('x')));
    expect(Number(regular.getAttribute('x')) + Number(regular.getAttribute('width'))).toBeCloseTo(Number(post.getAttribute('x')));
    expect(Number(post.getAttribute('x')) + Number(post.getAttribute('width'))).toBeCloseTo(545);
    expect(Number(post.getAttribute('width'))).toBeLessThan(5);
    expect(svg).toHaveTextContent('13:05');
    expect(svg).not.toHaveTextContent('17:00');
  });

  it('shows a price-aligned volume strip without taking over candle hit testing', () => {
    const inspect = vi.fn();
    const pin = vi.fn();
    const bars = [candle('09:30', 103, 'regular'), { ...candle('09:35', 104, 'regular'), volume: null }];
    render(chart(bars, { inspect, pin, volumeProfile: { language: 'en', formatPrice: (price) => price.toFixed(2) } }));

    const toggle = screen.getByRole('checkbox', { name: 'Volume by price (estimated)' });
    const svg = screen.getByTestId('stock-technical-chart');
    const profile = screen.getByTestId('stock-technical-price-volume');
    const bucket = profile.querySelector('[data-price-volume-bucket="0"]')!;
    expect(toggle).toBeChecked();
    expect(profile).toHaveAttribute('data-valid-bar-count', '1');
    expect(profile).toHaveAttribute('data-total-bar-count', '2');
    expect(profile).toHaveAttribute('data-total-volume', '200');
    const yLow = Number(plot(svg)[0].querySelector('line')?.getAttribute('y2'));
    const painted = bucket.querySelector('rect')!;
    expect(Number(painted.getAttribute('y')) + Number(painted.getAttribute('height'))).toBeLessThan(yLow);
    expect(Number(painted.getAttribute('x'))).toBeGreaterThan(center(plot(svg)[1]));

    vi.spyOn(svg, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 600, 264));
    pointer(svg, 'pointermove', center(plot(svg)[0]));
    expect(inspect).toHaveBeenLastCalledWith(0);
    fireEvent.pointerMove(bucket.querySelector('rect:last-child')!, { clientX: 530 });
    expect(screen.getByTestId('stock-technical-price-volume-selection')).toHaveTextContent('95.00–95.75');
    expect(pin).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('View profile details'));
    expect(screen.getByRole('table', { name: 'Volume by price (estimated)' })).toHaveTextContent('95.00–95.75');

    const compressed = center(plot(svg)[1]);
    fireEvent.click(toggle);
    expect(screen.queryByTestId('stock-technical-price-volume')).not.toBeInTheDocument();
    expect(center(plot(svg)[1])).toBeGreaterThan(compressed);
    expect(plot(svg)).toHaveLength(2);
  });
});
