import { useEffect, useRef, useState, type PointerEvent } from 'react';
import type { StockTechnicalBar, StockTechnicalMomentumPoint } from '../../types/stockTechnicalChart';
import styles from './StockTechnicalPanel.module.css';

export type TechnicalChartGroup = 'trend' | 'squeeze' | 'strength';

function useChartWidth() {
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  useEffect(() => {
    const node = container.current;
    if (!node) return;
    const resize = (next: number) => {
      if (next > 0) setWidth(Math.max(240, Math.floor(next)));
    };
    resize(node.clientWidth);
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => resize(entry.contentRect.width));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return { container, width };
}

function scaleFrom(low: number, high: number, top: number, bottom: number) {
  const range = high - low || 1;
  return (value: number) => bottom - (value - low) / range * (bottom - top);
}

function lineSegments(values: (number | null | undefined)[], x: (i: number) => number, y: (value: number) => number) {
  const segments: { index: number; path: string; length: number }[] = [];
  let current: typeof segments[number] | undefined;
  values.forEach((value, index) => {
    if (typeof value !== 'number' || !Number.isFinite(value)) {
      current = undefined;
    } else if (current) {
      current.path += `L${x(index)},${y(value)}`;
      current.length += 1;
    } else {
      current = { index, path: `M${x(index)},${y(value)}`, length: 1 };
      segments.push(current);
    }
  });
  return segments;
}

interface StockTechnicalChartProps {
  bars: StockTechnicalBar[];
  index: number;
  chooseBar: (index: number) => void;
  group: TechnicalChartGroup;
  showVolume: boolean;
  momentum: (StockTechnicalMomentumPoint | undefined)[];
  priceAxis: (value: number) => string;
  dateAxis: (date: string) => string;
  labels: { price: string; volume: string; squeeze: string; tsi: string; rsi: string };
}

export function StockTechnicalChart({ bars, index, chooseBar, group, showVolume, momentum, priceAxis, dateAxis, labels }: StockTechnicalChartProps) {
  const { container, width } = useChartWidth();
  const left = 9;
  const right = width - 49;
  const slot = (right - left) / bars.length;
  const x = (i: number) => left + slot * (i + 0.5);
  const bodyWidth = Math.min(15, Math.max(1.25, slot * 0.65));
  const chartBottom = showVolume ? 248 : 203;
  const priceTop = 14;
  const priceBottom = 185;
  const volumeTop = priceBottom + 17;
  const volumeBottom = chartBottom - 16;
  const showTrend = group === 'trend';
  const prices = bars.flatMap((bar) => [bar.low, bar.high, ...(showTrend && Number.isFinite(bar.supertrend) && bar.supertrend !== null ? [bar.supertrend] : [])]);
  const min = Math.min(...prices);
  const max = Math.max(...prices);
  const padding = (max - min) * 0.12 || Math.max(0.01, max * 0.02);
  const minAxis = Math.max(0, min - padding);
  const maxAxis = max + padding;
  const y = scaleFrom(minAxis, maxAxis, priceTop, priceBottom);
  const priceTicks = Array.from({ length: 5 }, (_, i) => maxAxis - (maxAxis - minAxis) * i / 4);
  const biggestVolume = Math.max(1, ...bars.map((bar) => bar.volume ?? 0));
  const dateTicks = [...new Set([0, Math.floor((bars.length - 1) / 2), bars.length - 1])];

  const selectAtPointer = (event: PointerEvent<SVGSVGElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    if (bounds.width <= 0) return;
    const position = (event.clientX - bounds.left) / bounds.width * width;
    if (position < left || position > right) return;
    chooseBar(Math.min(bars.length - 1, Math.floor((position - left) / slot)));
  };

  return (
    <div ref={container} className={styles.plot}>
      <svg
        data-testid="stock-technical-chart" role="img" aria-label={labels.price}
        width="100%" height={chartBottom + 4} viewBox={`0 0 ${width} ${chartBottom + 4}`}
        onPointerDown={selectAtPointer}
        onPointerMove={(event) => { if (event.pointerType === 'mouse') selectAtPointer(event); }}
      >
        {priceTicks.map((price, i) => (
          <g key={i}>
            <line className={styles.gridLine} x1={left} x2={right} y1={y(price)} y2={y(price)} />
            <text className={styles.axis} textAnchor="start" x={right + 4} y={y(price) + 3}>{priceAxis(price)}</text>
          </g>
        ))}
        <line className={styles.cursor} x1={x(index)} x2={x(index)} y1={priceTop} y2={chartBottom - 16} />
        {bars.map((bar, i) => {
          const falling = bar.close < bar.open;
          const top = y(Math.max(bar.open, bar.close));
          const bodyHeight = Math.max(1, Math.abs(y(bar.open) - y(bar.close)));
          const volumeHeight = bar.volume === null ? 0 : Math.max(0, bar.volume) / biggestVolume * (volumeBottom - volumeTop);
          return (
            <g key={bar.date} data-candle-date={bar.date} data-direction={falling ? 'bearish' : bar.close > bar.open ? 'bullish' : 'neutral'}>
              <line className={styles.wick} x1={x(i)} x2={x(i)} y1={y(bar.high)} y2={y(bar.low)} />
              <rect className={styles.candle} x={x(i) - bodyWidth / 2} y={top} width={bodyWidth} height={bodyHeight} />
              {showVolume && volumeHeight > 0 && <rect className={styles.volume} data-volume-bar="true" x={x(i) - bodyWidth / 2} y={volumeBottom - volumeHeight} width={bodyWidth} height={volumeHeight} />}
            </g>
          );
        })}
        {showTrend && (['bullish', 'bearish'] as const).map((direction) => {
          const values = bars.map((bar) => bar.direction === direction ? bar.supertrend : null);
          return lineSegments(values, x, y).map((segment) => (
            segment.length > 1
              ? <path key={`${direction}-${segment.index}`} className={styles.trendLine} data-direction={direction} d={segment.path} />
              : <circle key={`${direction}-${segment.index}`} className={styles.trendDot} data-direction={direction} cx={x(segment.index)} cy={y(values[segment.index]!)} r={2} />
          ));
        })}
        {showTrend && bars.map((bar, i) => {
          const flip = bar.aiSignal ?? bar.directionChange;
          const aiStart = bar.aiTrendStart;
          if (!flip && !aiStart) return null;
          const center = x(i);
          const point = (side: 'bullish' | 'bearish') => side === 'bullish' ? Math.min(priceBottom - 3, y(bar.low) + 9) : Math.max(priceTop + 3, y(bar.high) - 9);
          const flipY = flip ? point(flip) : 0;
          const flipSize = flip === 'bullish' ? -4.5 : 4.5;
          return (
            <g key={bar.date}>
              {flip && <path className={styles.flip} data-direction={flip} data-signal={bar.aiSignal ? 'confirmed' : 'flip'} d={`M${center},${flipY + flipSize}l-4,${-flipSize * 2}h8Z`} />}
              {aiStart && <circle className={styles.aiStart} data-direction={aiStart} data-signal="knn-start" cx={center + (flip ? 6 : 0)} cy={point(aiStart)} r={2.7} />}
            </g>
          );
        })}
        {showVolume && <text className={styles.axis} x={left + 2} y={volumeTop - 2}>{labels.volume}</text>}
        {dateTicks.map((i) => (
          <text key={i} className={styles.axis} textAnchor={i === 0 ? 'start' : i === bars.length - 1 ? 'end' : 'middle'} x={i === 0 ? left : i === bars.length - 1 ? right : x(i)} y={chartBottom - 3}>
            {dateAxis(bars[i].date)}
          </text>
        ))}
      </svg>
      {group === 'squeeze' && momentum.some((point) => point && (point.momentum !== null || point.squeezeState !== null)) && (
        <MomentumPlot points={momentum} index={index} width={width} left={left} right={right} slot={slot} x={x} label={labels.squeeze} />
      )}
      {group === 'strength' && (
        <>
          {momentum.some((point) => point && (point.tsi !== null || point.tsiSignal !== null)) && (
            <StrengthPlot primary={momentum.map((point) => point?.tsi)} comparison={momentum.map((point) => point?.tsiSignal)} index={index} width={width} left={left} right={right} x={x} label={labels.tsi} />
          )}
          {momentum.some((point) => point && point.rsi !== null) && (
            <StrengthPlot primary={momentum.map((point) => point?.rsi)} isRsi index={index} width={width} left={left} right={right} x={x} label={labels.rsi} />
          )}
        </>
      )}
    </div>
  );
}

type PlotPosition = { index: number; width: number; left: number; right: number; label: string; x: (i: number) => number };

function MomentumPlot({ points, index, width, left, right, slot, x, label }: PlotPosition & { points: (StockTechnicalMomentumPoint | undefined)[]; slot: number }) {
  const values = points.map((point) => point?.momentum ?? 0);
  const max = Math.max(0, ...values);
  const min = Math.min(0, ...values);
  const y = scaleFrom(min * 1.05 || (max ? 0 : -1), max * 1.05 || (min ? 0 : 1), 21, 81);
  const zero = y(0);
  return (
    <svg className={styles.subplot} data-testid="stock-technical-squeeze" role="img" aria-label={label} width="100%" height={100} viewBox={`0 0 ${width} 100`}>
      <text className={styles.axis} x={left + 2} y={14}>{label}</text>
      <line className={styles.gridLine} x1={left} x2={right} y1={zero} y2={zero} />
      <line className={styles.cursor} x1={x(index)} x2={x(index)} y1={19} y2={94} />
      {points.map((point, i) => point && (
        <g key={point.date}>
          {point.momentum !== null && <rect className={styles.histogram} data-histogram={point.momentumHistogram ?? 'neutral'} x={x(i) - slot * .32} y={Math.min(zero, y(point.momentum))} width={Math.max(1, slot * .64)} height={Math.abs(zero - y(point.momentum))} />}
          {point.squeezeState && <circle className={styles.squeezeDot} data-squeeze={point.squeezeState} data-release={point.squeezeReleased ? 'true' : undefined} cx={x(i)} cy={90} r={point.squeezeReleased ? 3.2 : 1.9} />}
        </g>
      ))}
    </svg>
  );
}

function StrengthPlot({ primary, comparison = [], isRsi = false, index, width, left, right, x, label }: PlotPosition & {
  primary: (number | null | undefined)[];
  comparison?: (number | null | undefined)[];
  isRsi?: boolean;
}) {
  const values = [...primary, ...comparison].filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
  const top = 20;
  const bottom = 81;
  const y = isRsi ? scaleFrom(0, 100, top, bottom) : scaleFrom(Math.min(-1, ...values) * 1.12, Math.max(1, ...values) * 1.12, top, bottom);
  const guides = isRsi ? [70, 30] : [0];
  return (
    <svg className={styles.subplot} data-testid={isRsi ? 'stock-technical-rsi' : 'stock-technical-tsi'} role="img" aria-label={label} width="100%" height={92} viewBox={`0 0 ${width} 92`}>
      <text className={styles.axis} x={left + 2} y={13}>{label}</text>
      {guides.map((value) => (
        <g key={value}>
          <line className={styles.gridLine} x1={left} x2={right} y1={y(value)} y2={y(value)} />
          <text className={styles.axis} x={right + 4} y={y(value) + 3}>{value}</text>
        </g>
      ))}
      <line className={styles.cursor} x1={x(index)} x2={x(index)} y1={top} y2={bottom} />
      {[primary, comparison].map((series, i) => lineSegments(series, x, y).map((segment) => (
        segment.length > 1
          ? <path key={`${i}-${segment.index}`} className={styles.oscillator} data-comparison={i === 1} d={segment.path} />
          : <circle key={`${i}-${segment.index}`} className={styles.oscillatorDot} data-comparison={i === 1} cx={x(segment.index)} cy={y(series[segment.index]!)} r={2} />
      )))}
    </svg>
  );
}
