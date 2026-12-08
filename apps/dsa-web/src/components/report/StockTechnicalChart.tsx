import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react';
import type { ReportLanguage } from '../../types/analysis';
import type { StockTechnicalBar, StockTechnicalInterval, StockTechnicalMomentumPoint } from '../../types/stockTechnicalChart';
import { buildPriceVolumeProfile } from '../../utils/priceVolumeProfile';
import { chartBarKey, hourTimestamp } from '../../utils/stockTechnicalTime';
import { StockPriceVolumeBars, StockPriceVolumeControls, StockPriceVolumeDetails, StockPriceVolumeSelection } from './StockChartPriceVolume';
import styles from './StockTechnicalPanel.module.css';
import layersCss from './StockTechnicalLayers.module.css';

export interface StockTechnicalChartLayers {
  trend: boolean;
  ema: boolean;
  bollinger: boolean;
  volume: boolean;
  volumeAverage: boolean;
  squeeze: boolean;
  macd: boolean;
  strength: boolean;
}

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

function finite(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function contiguous<T>(values: readonly (T | null | undefined)[], breaks: readonly boolean[]) {
  const segments: { start: number; values: T[] }[] = [];
  let current: (typeof segments)[number] | undefined;
  values.forEach((value, index) => {
    if (breaks[index]) current = undefined;
    if (value == null) {
      current = undefined;
      return;
    }
    if (!current) {
      current = { start: index, values: [] };
      segments.push(current);
    }
    current.values.push(value);
  });
  return segments;
}

type AxisFormat = (value: number) => string;
type NumberSeries = (number | null | undefined)[];

type OverlayName = 'ema20' | 'ema50' | 'bbUpper' | 'bbMiddle' | 'bbLower'
  | 'volumeSma20' | 'macd' | 'macdSignal' | 'macdHistogram';

const FIVE_MINUTES = 5 * 60_000;
const SESSION_PHASES = ['pre', 'regular', 'post'] as const;
type SessionPhase = typeof SESSION_PHASES[number];

interface FiveMinuteTimeScale {
  startsAt: string | null;
  endsAt: string | null;
  asOfAt: string | null;
  segments?: readonly {
    marketSession: SessionPhase;
    sessionStartsAt: string | null;
    sessionEndsAt: string | null;
    label: string;
  }[];
}

function fiveMinuteDomain(bars: StockTechnicalBar[], scale?: FiveMinuteTimeScale) {
  const starts = bars.map((bar) => hourTimestamp(bar.timestamp));
  if (starts.some((stamp, i) => !Number.isFinite(stamp) || (i > 0 && stamp < starts[i - 1] + FIVE_MINUTES))) return null;
  const first = starts[0];
  const last = starts[starts.length - 1] + FIVE_MINUTES;
  const sessionStart = hourTimestamp(scale?.startsAt);
  const cutoff = Math.min(hourTimestamp(scale?.endsAt), hourTimestamp(scale?.asOfAt));
  // Keep leading/trailing price gaps in the verified session without plotting unfinished intervals.
  const completedThrough = sessionStart + Math.floor((cutoff - sessionStart) / FIVE_MINUTES) * FIVE_MINUTES;
  const hasBounds = sessionStart <= first && completedThrough >= last && cutoff - sessionStart <= 24 * 60 * 60_000;
  return { starts, start: hasBounds ? sessionStart : first, end: hasBounds ? completedThrough : last };
}

function clockTicks(start: number, end: number, left: number, right: number, toX: (stamp: number) => number, segments?: FiveMinuteTimeScale['segments']) {
  const minimumGap = 58;
  const step = [5, 15, 30, 60, 120, 180, 240, 360, 720].map((minutes) => minutes * 60_000)
    .find((interval) => interval / (end - start) * (right - left) >= minimumGap);
  const ticks = [{ stamp: start, x: left }, { stamp: end, x: right }];
  const addTick = (stamp: number) => {
    if (!(stamp > start && stamp < end)) return;
    const x = toX(stamp);
    if (ticks.every((tick) => Math.abs(tick.x - x) >= minimumGap)) ticks.push({ stamp, x });
  };
  segments?.forEach((segment) => addTick(hourTimestamp(segment.sessionStartsAt)));
  if (step) {
    for (let stamp = Math.ceil(start / step) * step; stamp < end; stamp += step) addTick(stamp);
  }
  return ticks.sort((a, b) => a.stamp - b.stamp);
}

function SessionBands({ scale, start, end, top, bottom, toX }: {
  scale?: FiveMinuteTimeScale;
  start: number;
  end: number;
  top: number;
  bottom: number;
  toX: (stamp: number) => number;
}) {
  return scale?.segments?.map((segment) => {
    const from = Math.max(start, hourTimestamp(segment.sessionStartsAt));
    const through = Math.min(end, hourTimestamp(segment.sessionEndsAt));
    if (!(through > from) || !SESSION_PHASES.includes(segment.marketSession)) return null;
    const left = toX(from);
    const width = toX(through) - left;
    return (
      <g key={segment.marketSession} data-session-band={segment.marketSession}>
        <title>{segment.label}</title>
        <rect className={styles.sessionBand} x={left} y={top} width={width} height={bottom - top} />
        {from > start && <line className={styles.sessionBoundary} x1={left} x2={left} y1={top} y2={bottom} />}
        {width >= Math.max(58, segment.label.length * 6 + 12) && (
          <text className={styles.sessionLabel} x={left + 5} y={top + 12}>{segment.label}</text>
        )}
      </g>
    );
  });
}

interface PlotGeometry {
  width: number;
  left: number;
  right: number;
  index: number;
  cursorDate: string;
  cursorTimestamp?: string | null;
  slot: number;
  x: (index: number) => number;
  breaks: readonly boolean[];
}

function PlotLine({ values, plot, y, overlay, label, direction, comparison }: {
  values: NumberSeries;
  plot: PlotGeometry;
  y: (value: number) => number;
  overlay?: OverlayName;
  label?: string;
  direction?: 'bullish' | 'bearish';
  comparison?: boolean;
}) {
  const segments = contiguous(values.map((value) => finite(value) ? value : null), plot.breaks);
  if (!segments.length) return null;
  const line = overlay ? layersCss.line : direction ? styles.trendLine : styles.oscillator;
  const dot = overlay ? layersCss.dot : direction ? styles.trendDot : styles.oscillatorDot;
  return (
    <g className={overlay ? layersCss.overlay : undefined} data-overlay={overlay} data-direction={direction} aria-label={label}>
      {segments.map(({ start, values: segment }) => segment.length > 1 ? (
        <path key={start} className={line} data-comparison={comparison} d={segment.map((value, i) => (
          `${i === 0 ? 'M' : 'L'}${plot.x(start + i)},${y(value)}`
        )).join('')} />
      ) : <circle key={start} className={dot} data-comparison={comparison} cx={plot.x(start)} cy={y(segment[0])} r={direction ? 2 : 1.9} />)}
    </g>
  );
}

function BollingerBand({ upper, lower, plot, y }: {
  upper: NumberSeries;
  lower: NumberSeries;
  plot: PlotGeometry;
  y: (value: number) => number;
}) {
  const bounds = upper.map((value, i) => {
    const low = lower[i];
    return finite(value) && finite(low) && low <= value ? { upper: value, lower: low } : null;
  });
  return contiguous(bounds, plot.breaks).filter(({ values }) => values.length > 1).map(({ start, values }) => {
    const ceiling = values.map((value, i) => `${i === 0 ? 'M' : 'L'}${plot.x(start + i)},${y(value.upper)}`);
    const floor = values.map((value, i) => `L${plot.x(start + i)},${y(value.lower)}`).reverse();
    return <path key={start} data-band="bollinger" className={layersCss.band} d={`${ceiling.join('')}${floor.join('')}Z`} />;
  });
}

function TimeProjection({ plot, top, bottom }: { plot: PlotGeometry; top: number; bottom: number }) {
  return (
    <>
      {plot.breaks.map((hasGap, i) => hasGap && i > 0 ? (
        <line key={i} className={layersCss.gap} data-session-gap="true" x1={plot.x(i) - plot.slot / 2} x2={plot.x(i) - plot.slot / 2} y1={top} y2={bottom} />
      ) : null)}
      <line className={styles.cursor} data-chart-cursor="true" data-cursor-date={plot.cursorDate} data-cursor-timestamp={plot.cursorTimestamp ?? undefined} x1={plot.x(plot.index)} x2={plot.x(plot.index)} y1={top} y2={bottom} />
    </>
  );
}

function ScaleGuides({ ticks, y, plot, format, axisRight = plot.right }: {
  ticks: number[]; y: (value: number) => number; plot: PlotGeometry; format: AxisFormat; axisRight?: number;
}) {
  return ticks.map((value) => (
    <g key={value}>
      <line className={styles.gridLine} x1={plot.left} x2={axisRight} y1={y(value)} y2={y(value)} />
      <text className={styles.axis} data-axis-value={value} x={axisRight + 4} y={y(value) + 3}>{format(value)}</text>
    </g>
  ));
}

function TrendMarkers({ bars, plot, y, top, bottom }: {
  bars: StockTechnicalBar[];
  plot: PlotGeometry;
  y: (value: number) => number;
  top: number;
  bottom: number;
}) {
  const halfWidth = Math.min(4, plot.slot * .34);
  const radius = Math.min(2.7, plot.slot * .23);
  const padding = Math.max(halfWidth + 2, 4);
  return bars.map((bar, i) => {
    const flip = bar.aiSignal ?? bar.directionChange;
    const aiStart = bar.aiTrendStart;
    if (!flip && !aiStart) return null;
    const center = plot.x(i);
    const directionY = (side: 'bullish' | 'bearish', offset: number) => side === 'bullish'
      ? Math.min(bottom + 11, y(bar.low) + offset) : Math.max(top - 8, y(bar.high) - offset);
    const flipY = flip ? directionY(flip, padding) : 0;
    const flipSize = flip === 'bullish' ? -halfWidth : halfWidth;
    return (
      <g key={chartBarKey(bar)}>
        {flip && <path className={styles.flip} data-direction={flip} data-signal={bar.aiSignal ? 'confirmed' : 'flip'} d={`M${center},${flipY + flipSize}l-${halfWidth},${-flipSize * 2}h${halfWidth * 2}Z`} />}
        {aiStart && <circle className={styles.aiStart} data-direction={aiStart} data-signal="knn-start" cx={center} cy={directionY(aiStart, padding + (flip === aiStart ? halfWidth + radius + 2 : 0))} r={radius} />}
      </g>
    );
  });
}

interface ChartLabels {
  price: string;
  volume: string;
  squeeze: string;
  tsi: string;
  rsi: string;
  ema20: string;
  ema50: string;
  bollinger: string;
  volumeAverage: string;
  macd: string;
  macdSignal: string;
  macdHistogram: string;
}

interface StockTechnicalChartProps {
  bars: StockTechnicalBar[];
  interval?: StockTechnicalInterval | '5m';
  index: number;
  inspect: (index: number | null) => void;
  pin: (index: number, toggle?: boolean) => void;
  clearInspection: () => boolean;
  inspectLabel: string;
  hintId: string;
  layers: Readonly<StockTechnicalChartLayers>;
  momentum: (StockTechnicalMomentumPoint | undefined)[];
  priceAxis: AxisFormat;
  dateAxis: (date: string, bar?: StockTechnicalBar) => string;
  timeAxis?: (timestamp: string) => string;
  timeScale?: FiveMinuteTimeScale;
  volumeProfile?: { language: ReportLanguage; formatPrice: AxisFormat; mixedPriceBasis?: boolean };
  labels: ChartLabels;
}

export function StockTechnicalChart({
  bars, interval, index, inspect, pin, clearInspection, inspectLabel, hintId,
  layers, momentum, priceAxis, dateAxis, timeAxis, timeScale, volumeProfile, labels,
}: StockTechnicalChartProps) {
  const { container, width } = useChartWidth();
  const [profileEnabled, setProfileEnabled] = useState(true);
  const [bucket, setBucket] = useState<{ scope: string; hover: number | null; pinned: number | null } | null>(null);
  const includeProfile = Boolean(volumeProfile && !volumeProfile.mixedPriceBasis && profileEnabled);
  const profile = useMemo(() => includeProfile ? buildPriceVolumeProfile(bars) : null, [bars, includeProfile]);
  if (!bars.length) return null;

  const left = 9;
  const axisRight = width - 55;
  const showProfile = Boolean(profile && profile.totalVolume > 0);
  const right = showProfile ? axisRight - Math.min(140, Math.round((axisRight - left) / 4)) : axisRight;
  const profileScope = JSON.stringify([chartBarKey(bars[0]), chartBarKey(bars[bars.length - 1]), profile?.priceLow, profile?.priceHigh]);
  const activeBucket = bucket?.scope === profileScope ? bucket.hover ?? bucket.pinned : null;
  const domain = interval === '5m' ? fiveMinuteDomain(bars, timeScale) : null;
  const toX = (stamp: number) => domain ? left + (stamp - domain.start) * (right - left) / (domain.end - domain.start) : left;
  const slot = domain ? toX(domain.start + FIVE_MINUTES) - left : (right - left) / bars.length;
  const x = (i: number) => domain ? toX(domain.starts[i] + FIVE_MINUTES / 2) : left + slot * (i + .5);
  const plot: PlotGeometry = {
    width, left, right, index, cursorDate: bars[index].date, cursorTimestamp: bars[index].timestamp, slot, x,
    breaks: bars.map((bar, i) => bar.sessionBreak === true || Boolean(domain && i > 0 && domain.starts[i] - domain.starts[i - 1] > FIVE_MINUTES)),
  };
  const visibleMomentum = bars.map((bar, i) => {
    const point = momentum[i];
    return point && chartBarKey(point) === chartBarKey(bar) ? point : undefined;
  });
  const overlayValues = (field: OverlayName) => bars.map((bar) => bar[field]);
  const ema20 = layers.ema ? overlayValues('ema20') : [];
  const ema50 = layers.ema ? overlayValues('ema50') : [];
  const bbUpper = layers.bollinger ? overlayValues('bbUpper') : [];
  const bbMiddle = layers.bollinger ? overlayValues('bbMiddle') : [];
  const bbLower = layers.bollinger ? overlayValues('bbLower') : [];
  const volumeSma20 = layers.volumeAverage ? overlayValues('volumeSma20') : [];
  const macd = layers.macd ? overlayValues('macd') : [];
  const macdSignal = layers.macd ? overlayValues('macdSignal') : [];
  const macdHistogram = layers.macd ? overlayValues('macdHistogram') : [];
  const hasVolume = layers.volume || volumeSma20.some(finite);
  const bodyWidth = Math.min(15, slot * .65);
  const chartBottom = hasVolume ? 260 : 210;
  const priceTop = domain && timeScale?.segments?.length ? 25 : 15;
  const priceBottom = 186;
  const volumeTop = priceBottom + 26;
  const volumeBottom = chartBottom - 17;
  const prices = [
    ...bars.flatMap((bar) => [bar.low, bar.high, ...(layers.trend ? [bar.supertrend] : [])]),
    ...ema20, ...ema50, ...bbUpper, ...bbMiddle, ...bbLower,
  ].filter(finite);
  const min = Math.min(...prices);
  const max = Math.max(...prices);
  const padding = (max - min) * .12 || Math.max(.01, max * .02);
  const minAxis = min - padding;
  const maxAxis = max + padding;
  const y = scaleFrom(minAxis, maxAxis, priceTop, priceBottom);
  const priceTicks = Array.from({ length: 5 }, (_, i) => maxAxis - (maxAxis - minAxis) * i / 4);
  const volumeValues = layers.volume ? bars.map((bar) => bar.volume) : [];
  const biggestVolume = Math.max(1, ...[...volumeValues, ...volumeSma20].filter(finite));
  const volumeY = scaleFrom(0, biggestVolume, volumeTop, volumeBottom);
  const dateTicks = [...new Set(width < 320 ? [0, bars.length - 1] : [0, Math.floor((bars.length - 1) / 2), bars.length - 1])];
  const timeTicks = domain && timeAxis ? clockTicks(domain.start, domain.end, left, right, toX, timeScale?.segments) : null;
  const tsi = visibleMomentum.map((point) => point?.tsi);
  const tsiSignal = visibleMomentum.map((point) => point?.tsiSignal);
  const rsi = visibleMomentum.map((point) => point?.rsi);

  const pointerIndex = (event: PointerEvent<HTMLDivElement>) => {
    const svg = event.target instanceof SVGElement ? event.target.closest('svg') : null;
    const bounds = svg?.getBoundingClientRect();
    if (!bounds || bounds.width <= 0) return null;
    const position = (event.clientX - bounds.left) / bounds.width * width;
    if (!Number.isFinite(position) || position < left || position > right) return null;
    if (domain) {
      const hit = domain.starts.findIndex((_, i) => Math.abs(x(i) - position) <= slot / 2);
      return hit >= 0 ? hit : null;
    }
    return Math.min(bars.length - 1, Math.floor((position - left) / slot));
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === 'Delete') {
      if (clearInspection()) {
        event.preventDefault();
        event.stopPropagation();
      }
      return;
    }
    const actions: Record<string, number> = {
      ArrowLeft: Math.max(0, index - 1), ArrowRight: Math.min(bars.length - 1, index + 1), Home: 0, End: bars.length - 1,
    };
    const next = Object.hasOwn(actions, event.key) ? actions[event.key] : undefined;
    if (next === undefined) return;
    event.preventDefault();
    pin(next);
  };

  return (<>
    {volumeProfile && <StockPriceVolumeControls language={volumeProfile.language} enabled={profileEnabled}
      compatible={!volumeProfile.mixedPriceBasis} onToggle={(enabled) => { setProfileEnabled(enabled); setBucket(null); }} />}
    <div ref={container} className={styles.plot} role="group" tabIndex={0} aria-label={inspectLabel} aria-describedby={hintId}
      data-testid="stock-technical-plot-group" onKeyDown={onKeyDown}
      onPointerMove={(event) => { if (event.pointerType !== 'touch') inspect(pointerIndex(event)); }}
      onPointerLeave={() => inspect(null)}
      onPointerUp={(event) => {
        if (event.button !== 0) return;
        const index = pointerIndex(event);
        if (index !== null) pin(index, true);
      }}>
      <svg data-testid="stock-technical-chart" data-chart-interval={interval ?? (bars[0].timestamp ? '1h' : '1d')} role="img" aria-label={labels.price}
        width="100%" height={chartBottom + 4} viewBox={`0 0 ${width} ${chartBottom + 4}`}>
        {domain && <SessionBands scale={timeScale} start={domain.start} end={domain.end}
          top={4} bottom={chartBottom - 17} toX={toX} />}
        <ScaleGuides ticks={priceTicks} y={y} plot={plot} format={priceAxis} axisRight={axisRight} />
        <BollingerBand upper={bbUpper} lower={bbLower} plot={plot} y={y} />
        {bars.map((bar, i) => {
          const top = y(Math.max(bar.open, bar.close));
          const bodyHeight = Math.max(1, Math.abs(y(bar.open) - y(bar.close)));
          const volumeHeight = finite(bar.volume) ? volumeBottom - volumeY(Math.max(0, bar.volume)) : 0;
          return (
            <g key={chartBarKey(bar)} data-candle-date={bar.date} data-candle-timestamp={bar.timestamp ?? undefined}
              data-candle-ended-at={bar.endedAt ?? undefined} data-candle-session={bar.marketSession ?? undefined}
              data-direction={bar.close < bar.open ? 'bearish' : bar.close > bar.open ? 'bullish' : 'neutral'}>
              <line className={styles.wick} x1={x(i)} x2={x(i)} y1={y(bar.high)} y2={y(bar.low)} />
              <rect className={styles.candle} x={x(i) - bodyWidth / 2} y={top} width={bodyWidth} height={bodyHeight} />
              {layers.volume && volumeHeight > 0 && <rect className={styles.volume} data-volume-bar="true" x={x(i) - bodyWidth / 2} y={volumeBottom - volumeHeight} width={bodyWidth} height={volumeHeight} />}
            </g>
          );
        })}
        <PlotLine values={ema20} overlay="ema20" label={labels.ema20} plot={plot} y={y} />
        <PlotLine values={ema50} overlay="ema50" label={labels.ema50} plot={plot} y={y} />
        <PlotLine values={bbUpper} overlay="bbUpper" label={labels.bollinger} plot={plot} y={y} />
        <PlotLine values={bbMiddle} overlay="bbMiddle" label={labels.bollinger} plot={plot} y={y} />
        <PlotLine values={bbLower} overlay="bbLower" label={labels.bollinger} plot={plot} y={y} />
        {layers.trend && (['bullish', 'bearish'] as const).map((direction) => (
          <PlotLine key={direction} values={bars.map((bar) => bar.direction === direction ? bar.supertrend : null)} direction={direction} plot={plot} y={y} />
        ))}
        {hasVolume && <text className={styles.axis} x={left + 2} y={volumeTop - 2}>{labels.volume}</text>}
        <PlotLine values={volumeSma20} overlay="volumeSma20" label={labels.volumeAverage} plot={plot} y={volumeY} />
        <TimeProjection plot={plot} top={priceTop} bottom={chartBottom - 17} />
        {layers.trend && <TrendMarkers bars={bars} plot={plot} y={y} top={priceTop} bottom={priceBottom} />}
        {showProfile && profile && <StockPriceVolumeBars profile={profile} left={right + 4} right={axisRight} top={priceTop}
          bottom={priceBottom} y={y} active={activeBucket}
          onHover={(hover) => setBucket((current) => current?.scope === profileScope && current.hover === hover ? current
            : { scope: profileScope, hover, pinned: current?.scope === profileScope ? current.pinned : null })}
          onSelect={(pinned) => setBucket({ scope: profileScope, hover: null, pinned })} />}
        {timeTicks && timeAxis ? timeTicks.map(({ stamp, x }) => (
          <text key={stamp} className={styles.axis} data-axis-time={new Date(stamp).toISOString()}
            textAnchor={x === left ? 'start' : x === right ? 'end' : 'middle'} x={x} y={chartBottom - 3}>
            {timeAxis(new Date(stamp).toISOString())}
          </text>
        )) : dateTicks.map((i) => (
          <text key={i} className={styles.axis} textAnchor={i === 0 ? 'start' : i === bars.length - 1 ? 'end' : 'middle'} x={i === 0 ? left : i === bars.length - 1 ? right : x(i)} y={chartBottom - 3}>
            {dateAxis(bars[i].date, bars[i])}
          </text>
        ))}
      </svg>
      {volumeProfile && showProfile && profile && activeBucket !== null && <StockPriceVolumeSelection profile={profile}
        language={volumeProfile.language} formatPrice={volumeProfile.formatPrice} active={activeBucket} />}
      {volumeProfile && profile && <StockPriceVolumeDetails profile={profile} language={volumeProfile.language}
        formatPrice={volumeProfile.formatPrice} active={activeBucket} />}
      {layers.macd && [...macd, ...macdSignal, ...macdHistogram].some(finite) && (
        <OscillatorPlot kind="macd" primary={macd} comparison={macdSignal} histogram={macdHistogram} plot={plot} format={priceAxis} labels={labels} />
      )}
      {layers.squeeze && visibleMomentum.some((point) => point && (finite(point.momentum) || point.squeezeState !== null)) && (
        <MomentumPlot points={visibleMomentum} plot={plot} label={labels.squeeze} format={priceAxis} />
      )}
      {layers.strength && [...tsi, ...tsiSignal].some(finite) && (
        <OscillatorPlot kind="tsi" primary={tsi} comparison={tsiSignal} plot={plot} format={priceAxis} labels={labels} />
      )}
      {layers.strength && rsi.some(finite) && (
        <OscillatorPlot kind="rsi" primary={rsi} plot={plot} format={String} labels={labels} />
      )}
    </div>
  </>);
}

function extentOf(values: NumberSeries) {
  return Math.max(.01, ...values.filter(finite).map(Math.abs)) * 1.12;
}

function MomentumPlot({ points, plot, label, format }: {
  points: (StockTechnicalMomentumPoint | undefined)[];
  plot: PlotGeometry;
  label: string;
  format: AxisFormat;
}) {
  const values = points.map((point) => point?.momentum);
  const edge = extentOf(values);
  const y = scaleFrom(-edge, edge, 23, 80);
  const zero = y(0);
  return (
    <svg className={styles.subplot} data-testid="stock-technical-squeeze" role="img" aria-label={label} width="100%" height={102} viewBox={`0 0 ${plot.width} 102`}>
      <text className={styles.axis} x={plot.left + 2} y={14}>{label}</text>
      {values.some(finite) && <ScaleGuides ticks={[edge, 0, -edge]} y={y} plot={plot} format={format} />}
      {points.map((point, i) => point && (
        <g key={chartBarKey(point)}>
          {finite(point.momentum) && <rect className={styles.histogram} data-histogram={point.momentumHistogram ?? 'neutral'} x={plot.x(i) - plot.slot * .32} y={Math.min(zero, y(point.momentum))} width={plot.slot * .64} height={Math.abs(zero - y(point.momentum))} />}
          {point.squeezeState && <circle className={styles.squeezeDot} data-squeeze={point.squeezeState} data-release={point.squeezeReleased ? 'true' : undefined} cx={plot.x(i)} cy={92} r={Math.min(point.squeezeReleased ? 3.2 : 1.9, plot.slot * .41)} />}
        </g>
      ))}
      <TimeProjection plot={plot} top={21} bottom={97} />
    </svg>
  );
}

function OscillatorPlot({ kind, primary, comparison = [], histogram = [], plot, format, labels }: {
  kind: 'macd' | 'tsi' | 'rsi';
  primary: NumberSeries;
  comparison?: NumberSeries;
  histogram?: NumberSeries;
  plot: PlotGeometry;
  format: AxisFormat;
  labels: ChartLabels;
}) {
  const extent = extentOf([...primary, ...comparison, ...histogram]);
  const top = 23;
  const bottom = 88;
  const y = kind === 'rsi' ? scaleFrom(0, 100, top, bottom) : scaleFrom(-extent, extent, top, bottom);
  const ticks = kind === 'rsi' ? [100, 70, 30, 0] : [extent, 0, -extent];
  const zero = y(0);
  const label = labels[kind];
  const isMacd = kind === 'macd';
  return (
    <svg className={styles.subplot} data-testid={`stock-technical-${kind}`} role="img" aria-label={label} width="100%" height={99} viewBox={`0 0 ${plot.width} 99`}>
      <text className={styles.axis} x={plot.left + 2} y={14}>{label}</text>
      <ScaleGuides ticks={ticks} y={y} plot={plot} format={format} />
      {histogram.some(finite) && (
        <g data-overlay="macdHistogram" aria-label={labels.macdHistogram}>
          {histogram.map((value, i) => finite(value) && value !== 0 ? (
            <rect key={i} className={layersCss.macdHistogram} data-direction={value > 0 ? 'bullish' : 'bearish'}
              x={plot.x(i) - plot.slot * .32} y={Math.min(zero, y(value))} width={plot.slot * .64} height={Math.abs(zero - y(value))} />
          ) : null)}
        </g>
      )}
      <PlotLine values={primary} plot={plot} y={y} overlay={isMacd ? 'macd' : undefined} comparison={false} />
      <PlotLine values={comparison} plot={plot} y={y} overlay={isMacd ? 'macdSignal' : undefined} label={isMacd ? labels.macdSignal : undefined} comparison />
      <TimeProjection plot={plot} top={top} bottom={bottom} />
    </svg>
  );
}
