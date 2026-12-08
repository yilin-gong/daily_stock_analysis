import { useEffect, useId, useMemo, useState } from 'react';
import { ChartCandlestick, ChevronDown, Pause, Play, RefreshCw, RotateCcw, SlidersHorizontal } from 'lucide-react';
import type { ReportLanguage } from '../../types/analysis';
import type { StockTechnicalBar, StockTechnicalChartData, StockTechnicalChartLoadPhase, StockTechnicalInterval, StockTechnicalPlotData, StockTechnicalViewInterval } from '../../types/stockTechnicalChart';
import { normalizeReportLanguage } from '../../utils/reportLanguage';
import { chartBarKey, hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { StockTechnicalChart, type StockTechnicalChartLayers } from './StockTechnicalChart';
import { STOCK_TECHNICAL_TEXT } from './stockTechnicalText';
import styles from './StockTechnicalPanel.module.css';

export interface StockTechnicalPanelProps {
  stockCode: string;
  data: (StockTechnicalPlotData & Partial<Pick<StockTechnicalChartData, 'reportId' | 'reportAt'>>) | null;
  phase: StockTechnicalChartLoadPhase;
  onRetry: () => void;
  language?: ReportLanguage;
  interval?: StockTechnicalInterval;
  playbackScope?: number;
}

export function StockTechnicalIntervalSelector({ interval, language, onIntervalChange }: {
  interval: StockTechnicalViewInterval;
  language: ReportLanguage;
  onIntervalChange: (interval: StockTechnicalViewInterval) => void;
}) {
  const text = STOCK_TECHNICAL_TEXT[language];
  const choices = [['1d', text.interval], ['1h', text.hourly.interval], ['5m', text.fiveMinuteInterval]] as const;
  return (
    <div className={`${styles.groups} ${styles.intervals} mb-4`} role="group" aria-label={text.intervalGroup}>
      {choices.map(([value, label]) => (
        <button key={value} type="button" aria-pressed={interval === value} onClick={() => onIntervalChange(value)}>{label}</button>
      ))}
    </div>
  );
}

const NUMBER_LOCALES = { zh: 'zh-CN', en: 'en-US', ko: 'ko-KR' } as const;
const GROUPS = ['trend', 'squeeze', 'strength'] as const;
const DEFAULT_LAYERS: StockTechnicalChartLayers = {
  trend: true, ema: true, bollinger: false, volume: true, volumeAverage: false, squeeze: false, macd: false, strength: false,
};
const LAYER_CHOICES = [
  { title: 'priceLayers', choices: [['trend', 'band'], ['ema', 'ema'], ['bollinger', 'bollinger']] },
  { title: 'volume', choices: [['volumeAverage', 'volumeAverage']] },
  { title: 'subplots', choices: [['squeeze', 'squeeze'], ['macd', 'macd'], ['strength', 'strength']] },
] as const;
const PLAYBACK_STEP_MS = 900;
const DATE_NAVIGATION_KEYS = new Set(['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown']);
type Text = (typeof STOCK_TECHNICAL_TEXT)[ReportLanguage];
type Playback = { scope: string; barKey: string; playing: boolean };
type Inspection = { scope: string; through: string; hover: string | null; pinned: string | null };
type Reading = { label: string; value: string; direction?: 'bullish' | 'bearish' | 'neutral' };

function observedBars(data: StockTechnicalPlotData, cutoff: string | null) {
  const hourly = data.interval === '1h';
  const hourlyCutoff = hourTimestamp(data.asOfAt);
  const distinct = new Map<string, StockTechnicalBar>();
  for (const bar of data.bars) {
    const start = hourTimestamp(bar.timestamp);
    const end = hourTimestamp(bar.endedAt);
    if (Number.isFinite(sessionTimestamp(bar.date)) && (!cutoff || bar.date <= cutoff)
      && (!hourly || (Number.isFinite(start) && start < end && end <= hourlyCutoff))
      && [bar.open, bar.high, bar.low, bar.close].every((value) => Number.isFinite(value) && value > 0)
      && bar.high >= Math.max(bar.open, bar.close) && bar.low <= Math.min(bar.open, bar.close)) {
      distinct.set(chartBarKey(bar), bar);
    }
  }
  return [...distinct.values()].sort((left, right) => hourly
    ? hourTimestamp(left.timestamp) - hourTimestamp(right.timestamp) : left.date.localeCompare(right.date));
}

function sourceLabel(source: string) {
  const token = source.trim().toLowerCase();
  if (token.includes('yfinance') || token.includes('yahoo')) return 'Yahoo Finance';
  if (token.includes('alpaca') && token.includes('sip')) return 'Alpaca SIP';
  if (token.includes('alpaca')) return 'Alpaca';
  if (token.includes('akshare')) return 'AKShare';
  if (token.includes('tushare')) return 'Tushare';
  return source;
}

function signalEvents(bar: StockTechnicalBar) {
  const events: { type: 'flip' | 'confirmed' | 'knnStart'; direction: 'bullish' | 'bearish' }[] = [];
  if (bar.aiSignal) events.push({ type: 'confirmed', direction: bar.aiSignal });
  else if (bar.directionChange) events.push({ type: 'flip', direction: bar.directionChange });
  if (bar.aiTrendStart) events.push({ type: 'knnStart', direction: bar.aiTrendStart });
  return events;
}

function indicatorLegend(layers: StockTechnicalChartLayers, text: Omit<Text, 'volumeAverage'> & { volumeAverage: string }) {
  return [
    ...(layers.trend ? [
      { icon: 'band-up', label: `${text.band} · ${text.bullish}` }, { icon: 'band-down', label: text.bearish },
      { icon: 'flip', label: text.flip }, { icon: 'confirmed', label: text.confirmed }, { icon: 'knn', label: text.knnStart },
    ] : []),
    ...(layers.ema ? [{ icon: 'ema20', label: text.ema20 }, { icon: 'ema50', label: text.ema50 }] : []),
    ...(layers.bollinger ? [{ icon: 'bollinger', label: text.bollinger }] : []),
    ...(layers.volumeAverage ? [{ icon: 'volumeAverage', label: text.volumeAverage }] : []),
    ...(layers.squeeze ? [
      { icon: 'above', label: text.aboveZero }, { icon: 'below', label: text.belowZero },
      { icon: 'squeeze', label: text.squeezeOn }, { icon: 'off', label: text.squeezeOff }, { icon: 'release', label: text.release },
    ] : []),
    ...(layers.macd ? [
      { icon: 'macd', label: text.macdLine }, { icon: 'signal', label: text.macdSignal }, { icon: 'macdHistogram', label: text.macdHistogram },
    ] : []),
    ...(layers.strength ? [{ icon: 'band', label: text.tsi }, { icon: 'signal', label: text.tsiSignal }, { icon: 'guide', label: text.reference }] : []),
  ];
}

export function StockTechnicalPanel({
  stockCode, data, phase, onRetry, language, interval = data?.interval ?? '1d', playbackScope = 0,
}: StockTechnicalPanelProps) {
  const id = useId();
  const [layers, setLayers] = useState<StockTechnicalChartLayers>(DEFAULT_LAYERS);
  const [playback, setPlayback] = useState<Playback | null>(null);
  const [inspection, setInspection] = useState<Inspection | null>(null);
  const reportLanguage = normalizeReportLanguage(language);
  const text = STOCK_TECHNICAL_TEXT[reportLanguage];
  const locale = NUMBER_LOCALES[reportLanguage];
  const hourly = interval === '1h';
  const periodText = hourly ? text.hourly : text;
  const asOfSession = Number.isFinite(sessionTimestamp(data?.asOfSession)) ? data?.asOfSession ?? null : null;
  const timeline = useMemo(() => data && data.status !== 'unavailable' ? observedBars(data, asOfSession) : [], [data, asOfSession]);
  const fromReport = data?.reportId !== undefined;
  const scope = data ? `${data.reportId ?? stockCode}:${interval}:${playbackScope}` : undefined;
  const scopedPlayback = playback?.scope === scope ? playback : null;
  const pickedIndex = scopedPlayback ? timeline.findIndex((bar) => chartBarKey(bar) === scopedPlayback.barKey) : -1;
  const selectedIndex = pickedIndex >= 0 ? pickedIndex : timeline.length - 1;
  const selected = timeline[selectedIndex];
  const selectedKey = selected ? chartBarKey(selected) : undefined;
  const atEnd = selectedIndex === timeline.length - 1;
  // Plots, indicators, marker history and the tooltip all receive the same observed prefix.
  const bars = useMemo(() => atEnd ? timeline : timeline.slice(0, selectedIndex + 1), [atEnd, selectedIndex, timeline]);
  const activeInspection = inspection?.scope === scope && inspection?.through === selectedKey ? inspection : null;
  const inspectedKey = activeInspection?.hover ?? activeInspection?.pinned;
  const inspectedIndex = inspectedKey ? bars.findIndex((bar) => chartBarKey(bar) === inspectedKey) : -1;
  const cursorIndex = inspectedIndex >= 0 ? inspectedIndex : selectedIndex;
  const readingBar = bars[cursorIndex];
  const next = timeline[selectedIndex + 1];
  const nextKey = next ? chartBarKey(next) : undefined;
  const nextIsLast = selectedIndex + 1 === timeline.length - 1;
  const canPlay = phase === 'ready' && timeline.length > 1;
  const playing = Boolean(canPlay && scopedPlayback?.playing && nextKey);

  useEffect(() => {
    if (!playing || scope === undefined || !nextKey) return;
    const timer = window.setTimeout(() => {
      setPlayback((current) => current?.scope === scope && current.playing && current.barKey === selectedKey
        ? { scope, barKey: nextKey, playing: !nextIsLast }
        : current);
    }, PLAYBACK_STEP_MS);
    return () => window.clearTimeout(timer);
  }, [nextKey, nextIsLast, playing, scope, selectedKey]);

  const dateFormatter = new Intl.DateTimeFormat(locale, { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' });
  const axisDateFormatter = new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', timeZone: 'UTC' });
  const intradayDateFormatter = new Intl.DateTimeFormat(locale, {
    month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: NEW_YORK,
  });
  const clockFormatter = new Intl.DateTimeFormat(locale, {
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: NEW_YORK,
  });
  const priceFormatter = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  const compactFormatter = new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 });
  const volumeFormatter = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const formatPrice = (value: number) => priceFormatter.format(value);
  const formatPoint = (value: number | null | undefined) => typeof value === 'number' && Number.isFinite(value) ? formatPrice(value) : '—';
  const formatVolume = (value: number | null | undefined) => typeof value === 'number' && Number.isFinite(value) ? volumeFormatter.format(value) : '—';
  const labelDate = (date: string) => dateFormatter.format(sessionTimestamp(date));
  const labelBar = (bar: StockTechnicalBar) => {
    if (!hourly) return labelDate(bar.date);
    const start = clockFormatter.format(hourTimestamp(bar.timestamp));
    const end = clockFormatter.format(hourTimestamp(bar.endedAt));
    return `${labelDate(bar.date)} ${start}–${end} ${text.exchangeTime}`;
  };
  const labelBarAxis = (date: string, bar?: StockTechnicalBar) => hourly && bar?.timestamp
    ? intradayDateFormatter.format(hourTimestamp(bar.timestamp))
    : axisDateFormatter.format(sessionTimestamp(date));
  const barDateTime = (bar: StockTechnicalBar) => bar.timestamp ?? bar.date;
  const asOfAt = data?.asOfAt && Number.isFinite(hourTimestamp(data.asOfAt)) ? data.asOfAt : null;
  const market = data?.market?.trim().toUpperCase();
  const currency = market === 'US' ? 'USD' : null;
  const priceBasis = data?.priceBasis === 'provider_adjusted' ? text.adjusted : data?.priceBasis === 'unadjusted' ? text.raw : text.unknownBasis;
  const provenanceByMode = { report_snapshot: text.snapshot, local_reconstruction: text.local, provider_reconstruction: text.provider };
  const provenance = fromReport && data?.dataMode ? provenanceByMode[data.dataMode] : undefined;
  const reasonCode = data?.reason;
  const noBars = reasonCode === 'no_daily_bars' || reasonCode === 'no_hourly_bars';
  const reason = !fromReport && noBars ? periodText.empty
    : (reasonCode && hourly && Object.hasOwn(text.hourlyReasons, reasonCode)
      ? text.hourlyReasons[reasonCode as keyof Text['hourlyReasons']] : null)
      ?? (reasonCode && Object.hasOwn(text.reasons, reasonCode) ? text.reasons[reasonCode as keyof Text['reasons']] : null);
  const hasVolume = bars.some(({ volume }) => volume !== null && Number.isFinite(volume) && volume >= 0);
  const hasAverageVolume = bars.some(({ volumeSma20 }) => typeof volumeSma20 === 'number' && Number.isFinite(volumeSma20));
  const showVolume = layers.volume && (hasVolume || (layers.volumeAverage && hasAverageVolume));
  const pointsByBar = new Map((data?.momentumIndicators?.points ?? []).map((point) => [chartBarKey(point), point]));
  const momentum = bars.map((bar) => pointsByBar.get(chartBarKey(bar)));
  const activePoint = momentum[cursorIndex];
  const recentEvents = layers.trend
    ? bars.flatMap((bar) => signalEvents(bar).map((event) => ({ ...event, bar }))).slice(-4).reverse()
    : [];
  const params = data?.indicators?.supertrend;
  const overlayParams = data?.indicators;
  const groupParams = data?.momentumIndicators?.parameters;
  const activePreset = !layers.macd && GROUPS.find((name) => layers[name] && GROUPS.every((other) => other === name || !layers[other]));
  const applyPreset = (name: (typeof GROUPS)[number]) => {
    setLayers((current) => ({ ...current, trend: name === 'trend', squeeze: name === 'squeeze', strength: name === 'strength', macd: false }));
  };
  const toggleLayer = (name: keyof StockTechnicalChartLayers, checked: boolean) => {
    setLayers((current) => ({
      ...current,
      [name]: checked,
      ...(name === 'volumeAverage' && checked ? { volume: true } : {}),
      ...(name === 'volume' && !checked ? { volumeAverage: false } : {}),
    }));
  };
  const select = (barKey: string) => {
    if (scope === undefined) return;
    setInspection(null);
    setPlayback({ scope, barKey, playing: false });
  };
  const selectBar = (index: number) => {
    if (timeline[index]) select(chartBarKey(timeline[index]));
  };
  const togglePlayback = () => {
    if (!canPlay || scope === undefined || !selected) return;
    const start = !playing && atEnd ? timeline[0] : selected;
    setInspection(null);
    setPlayback({ scope, barKey: chartBarKey(start), playing: !playing });
  };
  const inspectBar = (index: number | null) => {
    if (scope === undefined || !selectedKey) return;
    const bar = index === null ? undefined : bars[index];
    const hover = bar ? chartBarKey(bar) : null;
    setInspection((current) => {
      const scoped = current?.scope === scope && current.through === selectedKey ? current : null;
      if ((scoped?.hover ?? null) === hover) return current;
      const pinned = scoped?.pinned ?? null;
      return hover || pinned ? { scope, through: selectedKey, hover, pinned } : null;
    });
  };
  const pinBar = (index: number, toggle = false) => {
    const bar = bars[index];
    if (scope === undefined || !selectedKey || !bar) return;
    const pinned = chartBarKey(bar);
    if (playing) setPlayback({ scope, barKey: selectedKey, playing: false });
    setInspection(toggle && activeInspection?.pinned === pinned ? null : { scope, through: selectedKey, hover: null, pinned });
  };
  const clearInspection = () => {
    if (!activeInspection) return false;
    setInspection(null);
    return true;
  };
  const replay = atEnd && scopedPlayback !== null;
  const PlaybackIcon = playing ? Pause : replay ? RotateCcw : Play;

  const knnLabel = readingBar?.aiLabel === 'bullish' ? text.knnBullish : readingBar?.aiLabel === 'bearish' ? text.knnBearish
    : readingBar?.aiLabel === 'neutral' ? text.knnNeutral : '—';
  const squeezeState = activePoint?.squeezeState === 'on' ? text.squeezeOn : activePoint?.squeezeState === 'off' ? text.squeezeOff
    : activePoint?.squeezeState === 'neutral' ? text.squeezeNeutral : '—';
  const legend = indicatorLegend(layers, { ...text, volumeAverage: periodText.volumeAverage });
  const readings: { title: string; values: Reading[] }[] = [
    { title: text.priceLayers, values: [
      ...(layers.trend && readingBar ? [
        { label: text.band, value: formatPoint(readingBar.supertrend) },
        { label: text.direction, value: readingBar.direction ? text[readingBar.direction] : '—', direction: readingBar.direction ?? undefined },
        { label: text.knn, value: knnLabel, direction: readingBar.aiLabel ?? undefined },
        { label: text.knnScore, value: formatPoint(readingBar.aiScore) },
        ...signalEvents(readingBar).map((event) => ({ label: text[event.type], value: text[event.direction], direction: event.direction })),
      ] : []),
      ...(layers.ema ? [{ label: text.ema20, value: formatPoint(readingBar?.ema20) }, { label: text.ema50, value: formatPoint(readingBar?.ema50) }] : []),
      ...(layers.bollinger ? [
        { label: text.bbUpper, value: formatPoint(readingBar?.bbUpper) }, { label: text.bbMiddle, value: formatPoint(readingBar?.bbMiddle) },
        { label: text.bbLower, value: formatPoint(readingBar?.bbLower) },
      ] : []),
    ] },
    { title: text.volume, values: layers.volumeAverage ? [{ label: periodText.volumeAverage, value: formatVolume(readingBar?.volumeSma20) }] : [] },
    { title: text.squeeze, values: layers.squeeze ? [
      { label: text.momentum, value: formatPoint(activePoint?.momentum) },
      { label: text.squeezeState, value: activePoint?.squeezeReleased ? text.release : squeezeState },
    ] : [] },
    { title: text.macd, values: layers.macd ? [
      { label: text.macdLine, value: formatPoint(readingBar?.macd) }, { label: text.macdSignal, value: formatPoint(readingBar?.macdSignal) },
      { label: text.macdHistogram, value: formatPoint(readingBar?.macdHistogram) },
    ] : [] },
    { title: text.strength, values: layers.strength ? [
      { label: text.tsi, value: formatPoint(activePoint?.tsi) }, { label: text.tsiSignal, value: formatPoint(activePoint?.tsiSignal) },
      { label: text.rsi, value: formatPoint(activePoint?.rsi) },
    ] : [] },
  ];
  const shownReadings = readings.filter(({ values }) => values.length > 0);
  const hasSelectedIndicator = shownReadings.some(({ values }) => values.some(({ value }) => value !== '—'));
  const providerPending = data?.reason === 'provider_pending';
  const retry = <button type="button" className={styles.retry} onClick={() => { if (selectedKey) select(selectedKey); onRetry(); }}><RefreshCw size={14} aria-hidden="true" />{text.retry}</button>;

  return (
    <section className={styles.panel} data-testid="stock-technical-panel" aria-labelledby={`${id}-title`} aria-busy={phase === 'loading'}>
      <header className={styles.header}>
        <div className={styles.title}>
          <ChartCandlestick size={19} aria-hidden="true" />
          <h3 id={`${id}-title`}>{text.title}</h3>
          <strong data-testid="stock-technical-ticker">{stockCode}</strong>
          {market && <span className={styles.market} data-testid="stock-technical-market">{market}</span>}
        </div>
        {selected && <span className={styles.coverage}>{periodText.sample(bars.length)}</span>}
      </header>
      {phase === 'loading' && <p className={styles.notice} role="status">{text.loading}</p>}
      {phase === 'error' && <div className={styles.notice} role="alert"><p>{text.error}</p>{retry}</div>}
      {phase === 'ready' && !selected && (
        <div className={styles.notice} role="status">
          <p>{reason ?? periodText.empty}</p>
          {(providerPending || noBars) && retry}
        </div>
      )}
      {selected && (
        <>
          <div className={styles.provenance}>
            {atEnd && asOfSession && (!hourly || asOfAt) && (
              <span>{fromReport ? text.through : text.marketThrough} <time dateTime={hourly && asOfAt ? asOfAt : asOfSession}>
                {hourly && asOfAt ? `${intradayDateFormatter.format(hourTimestamp(asOfAt))} ${text.exchangeTime}` : labelDate(asOfSession)}
              </time></span>
            )}
            {(hourly || !atEnd || asOfSession !== selected.date) && (
              <span>{atEnd ? periodText.lastBar : text.replayDate} <time dateTime={barDateTime(selected)}>{labelBar(selected)}</time></span>
            )}
            {provenance && <span>{provenance}</span>}
            {data?.dataMode === 'provider_reconstruction' && data.priceCache === 'saved' && <span>{text.cacheSaved}</span>}
            {data?.dataMode === 'provider_reconstruction' && data.priceCache === 'reused' && <span>{text.cacheReused}</span>}
            {data?.source && <span>{text.source} {sourceLabel(data.source)}</span>}
            <span>{priceBasis}{currency && ` · ${currency}`}</span>
          </div>
          {atEnd && data?.status === 'partial' && (
            <div className={styles.partial}>
              <p role="status">{reason ?? text.partial}</p>
              {phase === 'ready' && providerPending && retry}
            </div>
          )}

          <div className={styles.controls}>
            <div className={styles.groups} role="group" aria-label={text.indicators}>
              {GROUPS.map((item) => (
                <button key={item} type="button" onClick={() => applyPreset(item)} aria-pressed={activePreset === item}>{text[item]}</button>
              ))}
            </div>
            {(hasVolume || hasAverageVolume) && <label className={styles.volumeControl}><input type="checkbox" checked={layers.volume} onChange={(event) => toggleLayer('volume', event.target.checked)} />{text.volume}</label>}
          </div>
          <details className={styles.combination} data-testid="stock-technical-combination">
            <summary><SlidersHorizontal size={15} aria-hidden="true" />{text.combination}<ChevronDown size={15} aria-hidden="true" /></summary>
            <div className={styles.layerOptions}>
              {LAYER_CHOICES.map(({ title, choices }) => (
                <fieldset key={title}>
                  <legend>{text[title]}</legend>
                  {choices.map(([name, label]) => (
                    <label key={name}>
                      <input type="checkbox" checked={layers[name]} onChange={(event) => toggleLayer(name, event.target.checked)} />
                      {label === 'volumeAverage' ? periodText.volumeAverage : text[label]}
                    </label>
                  ))}
                </fieldset>
              ))}
              <button type="button" className={styles.resetLayers} onClick={() => setLayers(DEFAULT_LAYERS)}>{text.resetLayers}</button>
            </div>
          </details>
          {legend.length > 0 && <ul className={styles.legend} aria-label={text.indicators}>
            {legend.map(({ icon, label }) => <li key={label}><span data-legend={icon} aria-hidden="true" />{label}</li>)}
          </ul>}
          {timeline.length > 1 && <div className={styles.dateControl}>
            <button type="button" className={styles.playback} data-testid="stock-technical-playback" disabled={!canPlay} onClick={togglePlayback}>
              <PlaybackIcon size={15} aria-hidden="true" />{playing ? text.pause : replay ? text.replay : text.play}
            </button>
            <label htmlFor={`${id}-date`}>{periodText.selectDate}</label>
            <input id={`${id}-date`} type="range" min={0} max={timeline.length - 1} value={selectedIndex}
              aria-valuetext={`${labelBar(selected)}, ${text.close} ${formatPrice(selected.close)}`}
              onPointerDown={() => select(chartBarKey(selected))}
              onKeyDown={(event) => { if (DATE_NAVIGATION_KEYS.has(event.key)) select(chartBarKey(selected)); }}
              onChange={(event) => selectBar(event.target.valueAsNumber)} />
          </div>}
          <div className={styles.chartWorkspace}>
            <div className={styles.readout} role="group" aria-label={periodText.values} data-testid="stock-technical-readout"
              data-inspection-mode={activeInspection?.hover ? 'hover' : activeInspection?.pinned ? 'pinned' : undefined}>
              <div className={styles.readoutHeader}>
                <time dateTime={barDateTime(readingBar)} className={styles.activeDate}>{labelBar(readingBar)}</time>
                {hourly && readingBar.shortened && <span className={styles.inspectionHint}>{text.shortened}</span>}
                <span className={styles.inspectionHint} id={`${id}-inspection`}>{text.inspectHint}</span>
                <span className="sr-only" aria-live="polite">{activeInspection?.pinned && !activeInspection.hover ? labelBar(readingBar) : ''}</span>
              </div>
              <dl className={styles.prices}>
                {[
                  { label: text.open, value: formatPrice(readingBar.open) }, { label: text.high, value: formatPrice(readingBar.high) },
                  { label: text.low, value: formatPrice(readingBar.low) }, { label: text.close, value: formatPrice(readingBar.close) },
                  ...(layers.volume ? [{ label: text.volume, value: formatVolume(readingBar.volume) }] : []),
                ].map(({ label, value }) => <div key={label}><dt>{label}</dt><dd aria-label={value === '—' ? periodText.missingValue : undefined}>{value}</dd></div>)}
              </dl>
              {shownReadings.map(({ title, values }) => (
                <dl key={title} className={styles.indicatorValues} aria-label={title}>
                  {values.map(({ label, value, direction }) => <div key={label}><dt>{label}</dt><dd data-direction={direction} aria-label={value === '—' ? periodText.missingValue : undefined}>{value}</dd></div>)}
                </dl>
              ))}
              {shownReadings.length > 0 && !hasSelectedIndicator && <p className={styles.warmup}>{periodText.warmup}</p>}
            </div>
            <StockTechnicalChart
              bars={bars} interval={interval} index={cursorIndex} inspect={inspectBar} pin={pinBar} clearInspection={clearInspection}
              inspectLabel={periodText.inspect} hintId={`${id}-inspection`} layers={{ ...layers, volume: showVolume }} momentum={momentum}
              priceAxis={(value) => value >= 1000 ? compactFormatter.format(value) : formatPrice(value)}
              dateAxis={labelBarAxis}
              volumeProfile={{ language: reportLanguage, formatPrice }}
              labels={{
                price: `${stockCode} ${periodText.chart}`, volume: text.volume, squeeze: text.squeeze, tsi: text.tsi, rsi: text.rsi,
                ema20: text.ema20, ema50: text.ema50, bollinger: text.bollinger, volumeAverage: periodText.volumeAverage,
                macd: text.macd, macdSignal: text.macdSignal, macdHistogram: text.macdHistogram,
              }}
            />
          </div>

          {recentEvents.length > 0 && <div className={styles.events}>
            <h4>{text.recent}</h4>
            <ul>
              {recentEvents.map((event) => <li key={`${chartBarKey(event.bar)}-${event.type}`}>
                <button type="button" onClick={() => select(chartBarKey(event.bar))}>
                  <time dateTime={barDateTime(event.bar)}>{labelBarAxis(event.bar.date, event.bar)}</time>
                  <span>{text[event.type]}</span><strong data-direction={event.direction}>{text[event.direction]}</strong>
                </button>
              </li>)}
            </ul>
          </div>}
          <details className={styles.settings}>
            <summary>{text.settings}</summary>
            {params && <p><strong>{text.band}</strong> · {text.length} {params.length} · {text.factor} {params.factor} · {text.average} {params.movingAverage} · {text.neighbors} {params.neighbors} · {text.dataPoints} {params.dataPoints} · {text.priceLength} {params.priceLength} · {text.predictionLength} {params.predictionLength}</p>}
            {overlayParams?.ema && <p><strong>EMA</strong> · {text.length} {overlayParams.ema.periods.join(' / ')}</p>}
            {(overlayParams?.bollinger || layers.bollinger) && <p>{periodText.bandMethod(overlayParams?.bollinger?.period ?? 20, overlayParams?.bollinger?.stddevMultiplier ?? 2)}</p>}
            {overlayParams?.volumeSma && <p><strong>{periodText.volumeAverage}</strong> · SMA {overlayParams.volumeSma.period}</p>}
            {(overlayParams?.macd || layers.macd) && <p>{text.macdMethod(overlayParams?.macd?.fastPeriod ?? 12, overlayParams?.macd?.slowPeriod ?? 26, overlayParams?.macd?.signalPeriod ?? 9)}</p>}
            {groupParams && (
              <>
                <p><strong>{text.squeeze}</strong> · BB {groupParams.squeeze.bbLength} × {groupParams.squeeze.bbStddevMultiplier} · KC {groupParams.squeeze.kcLength} × {groupParams.squeeze.kcTrueRangeMultiplier} · {text.momentum} {groupParams.momentum.length}</p>
                <p>{text.squeezeMethod}</p>
                <p><strong>{text.strength}</strong> · TSI ({groupParams.tsi.longPeriod}, {groupParams.tsi.shortPeriod}, {groupParams.tsi.signalPeriod}) · RSI ({groupParams.rsi.period})</p>
              </>
            )}
          </details>
          <p className={styles.method}>{fromReport ? periodText.methodology : periodText.watchlistMethodology}</p>
        </>
      )}
    </section>
  );
}
