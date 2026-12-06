import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { EARNINGS_EXPECTATION_METRICS, isPreliminaryEarningsFiling, isSecEarningsExhibit, type EarningsQuarter } from '../../api/stockEarnings';
import type { ReportLanguage } from '../../types/analysis';
import { sessionTimestamp } from '../../utils/stockTechnicalTime';
import { ExpectationMark, QuarterlyExpectationDetails } from './QuarterlyExpectationDetails';
import { analystEstimateFor, matchesEarningsEstimate } from './quarterlyExpectationFormat';
import { EXPECTATION_TEXT } from './quarterlyExpectationText';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

const METRICS = ['revenue', 'dilutedEps', 'netIncome', 'grossMarginPct'] as const;
const OUTCOMES = ['beat', 'miss', 'met', 'missing'] as const;
type TrendMetric = typeof METRICS[number];

const TEXT = {
  zh: {
    title: '季度趋势', metric: '趋势指标', otherMetrics: '其他指标', quarters: '选择财季', noValue: '暂无数值',
    absent: '暂无可绘制的数据。', gap: '虚线标记财季不连续。',
    currency: (unit: string) => `仅绘制报告币种为 ${unit} 的金额。`,
    unknownCurrency: '报告币种未核实', basis: '不同会计准则的值分开显示。', issuerLegend: '公司披露柱的虚线边框表示数值来自公司业绩公告。',
  },
  en: {
    title: 'Quarterly trend', metric: 'Trend metrics', otherMetrics: 'Other metrics', quarters: 'Select a fiscal quarter', noValue: 'No value',
    absent: 'No verified values to plot.', gap: 'Dashed dividers mark breaks between fiscal quarters.',
    currency: (unit: string) => `Only amounts reported in ${unit} are plotted.`,
    unknownCurrency: 'Reporting currency unverified', basis: 'Different accounting standards are plotted separately.',
    issuerLegend: 'Dashed outlines on company-reported bars mark figures from company earnings releases.',
  },
  ko: {
    title: '분기 추이', metric: '추이 지표', otherMetrics: '기타 지표', quarters: '회계 분기 선택', noValue: '값 없음',
    absent: '표시할 수 있는 확인된 값이 없습니다.', gap: '점선은 회계 분기가 이어지지 않는 구간입니다.',
    currency: (unit: string) => `${unit}(으)로 공시한 금액만 표시합니다.`,
    unknownCurrency: '보고 통화 미확인', basis: '회계 기준이 다른 값은 따로 표시합니다.',
    issuerLegend: '기업 공시 막대의 점선 테두리는 기업 실적 발표문의 수치를 나타냅니다.',
  },
} as const;

interface QuarterlyEarningsTrendProps {
  quarters: readonly EarningsQuarter[];
  selectedPeriodEnd: string;
  onSelectQuarter: (periodEnd: string) => void;
  language: ReportLanguage;
}

function currencyOf(quarter: EarningsQuarter) {
  return /^[A-Z]{3}$/.test(quarter.currency ?? '') ? quarter.currency : null;
}

function numberOf(quarter: EarningsQuarter, metric: TrendMetric) {
  const value = quarter.metrics[metric];
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function gapBefore(previous: EarningsQuarter | undefined, next: EarningsQuarter) {
  if (!previous) return false;
  const fiscalDistance = (next.fiscalYear - previous.fiscalYear) * 4 + next.fiscalQuarter - previous.fiscalQuarter;
  const days = (sessionTimestamp(next.periodStart) - sessionTimestamp(previous.periodEnd)) / 86_400_000;
  return fiscalDistance !== 1 || days !== 1;
}

function keepQuarterVisible(viewport: HTMLDivElement, button: HTMLButtonElement) {
  const boundary = viewport.getBoundingClientRect();
  const quarter = button.getBoundingClientRect();
  if (quarter.right > boundary.right) viewport.scrollLeft += quarter.right - boundary.right;
  else if (quarter.left < boundary.left) viewport.scrollLeft -= boundary.left - quarter.left;
}

function chartScale(values: number[]) {
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const magnitude = Math.max(Math.abs(min), Math.abs(max), 1);
  const span = max / magnitude - min / magnitude;
  const y = (value: number) => span ? (max / magnitude - value / magnitude) / span * 100 : 50;
  const zero = y(0);
  const position = (value: number | null) => {
    const edge = value === null ? zero : y(value);
    return { top: `${Math.min(edge, zero)}%`, height: value === null || value === 0 ? 2 : `${Math.abs(edge - zero)}%` };
  };
  return { min, max, zero, position };
}

function QuarterFinancialBar({ value, scale, series, independentLabel, disclosure }: {
  value: number;
  scale: ReturnType<typeof chartScale>;
  series: 'actual' | 'estimate';
  independentLabel?: string;
  disclosure?: string | null;
}) {
  const independent = Boolean(independentLabel);
  return <span data-chart-scale={independent ? 'independent' : 'shared'} className={`absolute inset-y-0 w-[42%] ${
    series === 'actual' ? 'left-[6%]' : 'right-[6%]'} ${independent ? 'z-[1] rounded border border-dashed border-secondary-text/60 bg-card' : ''}`}>
    {independent ? <span className="absolute inset-x-0 top-0.5 px-0.5 text-center text-[10px] font-medium leading-[11px] text-secondary-text">
      {independentLabel}
    </span> : null}
    <span className={independent ? 'absolute inset-x-1 bottom-1.5 top-7' : 'absolute inset-0'}>
      {independent ? <span data-independent-zero className="absolute inset-x-0 border-t border-secondary-text/60" style={{ top: `${scale.zero}%` }} /> : null}
      <span data-earnings-series={series} data-value={value} data-trend-source={disclosure ?? undefined}
        className={`absolute inset-x-[18%] rounded-[2px] group-hover:brightness-125 ${value === 0 ? '-translate-y-1/2' : ''} ${series === 'actual'
          ? `bg-primary${disclosure ? ' border border-dashed border-foreground/70' : ''}` : 'border border-dashed border-foreground/70 bg-secondary/40'}`}
        style={scale.position(value)} />
    </span>
  </span>;
}

export function QuarterlyEarningsTrend({ quarters, selectedPeriodEnd, onSelectQuarter, language }: QuarterlyEarningsTrendProps) {
  const chartId = useId();
  const [metric, setMetric] = useState<TrendMetric>('revenue');
  const [preview, setPreview] = useState<{ selection: string; periodEnd: string } | null>(null);
  const quarterButtons = useRef<Array<HTMLButtonElement | null>>([]);
  const chartViewport = useRef<HTMLDivElement>(null);
  const copy = TEXT[language];
  const earnings = STOCK_EARNINGS_TEXT[language];
  const expectations = EXPECTATION_TEXT[language];
  const ordered = [...quarters].sort((a, b) => a.periodEnd.localeCompare(b.periodEnd)).slice(-8);
  const selectedIndex = ordered.findIndex((quarter) => quarter.periodEnd === selectedPeriodEnd);
  const scrollIndex = selectedIndex < 0 ? ordered.length - 1 : selectedIndex;
  const scrollPeriod = ordered[scrollIndex]?.periodEnd;
  useLayoutEffect(() => {
    const button = quarterButtons.current[scrollIndex];
    if (chartViewport.current && button) keepQuarterVisible(chartViewport.current, button);
  }, [scrollIndex, scrollPeriod]);
  if (!ordered.length) return null;

  const percentage = metric === 'grossMarginPct';
  const expectationMetric = metric === 'revenue' ? 'revenue' : metric === 'dilutedEps' ? 'eps' : null;
  const selected = ordered[selectedIndex];
  const estimateSeries = expectationMetric ? ordered.map((quarter) => analystEstimateFor(quarter, expectationMetric)) : [];
  const inspected = (preview?.selection === selectedPeriodEnd ? ordered.find((quarter) => quarter.periodEnd === preview.periodEnd) : null)
    ?? selected ?? ordered.at(-1)!;
  const prospectusRevenueLabel = metric === 'revenue'
    ? inspected.metricFilings?.revenue?.find((filing) => filing.form === '424B4')?.sourceLabel
    : null;
  const detailId = `${chartId}-expectations`;
  const inspect = (periodEnd: string) => setPreview((current) => current?.selection === selectedPeriodEnd && current.periodEnd === periodEnd
    ? current : { selection: selectedPeriodEnd, periodEnd });
  const moveFocus = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const last = ordered.length - 1;
    const positions = { ArrowLeft: Math.max(0, index - 1), ArrowRight: Math.min(last, index + 1), Home: 0, End: last };
    if (!Object.hasOwn(positions, event.key)) return;
    event.preventDefault();
    const target = quarterButtons.current[positions[event.key as keyof typeof positions]];
    target?.focus({ preventScroll: true });
    if (chartViewport.current && target) keepQuarterVisible(chartViewport.current, target);
  };
  const latestCurrency = ordered.reduce<string | null>((prior, quarter) => (
    (numberOf(quarter, metric) === null ? null : currencyOf(quarter)) ?? prior
  ), null);
  const selectedCurrency = selected ? currencyOf(selected) : null;
  const estimateCurrency = estimateSeries.reduce<string | null>((prior, estimate) => estimate?.currency ?? prior, null);
  const chosenCurrency = percentage ? null : selectedCurrency ?? latestCurrency ?? estimateCurrency;
  const chosenBasis = (selected ?? ordered.at(-1))?.accountingBasis ?? null;
  const moneyFormat = (unit: string | null) => new Intl.NumberFormat(earnings.locale, {
    ...(unit ? { style: 'currency', currency: unit } : {}),
    notation: metric === 'dilutedEps' ? 'standard' : 'compact', maximumFractionDigits: metric === 'dilutedEps' ? 4 : 2,
  });
  const percentFormat = new Intl.NumberFormat(earnings.locale, { maximumFractionDigits: 2 });
  const amount = (value: number, unit: string | null) =>
    percentage ? `${percentFormat.format(value)}%` : moneyFormat(unit).format(value);
  const points = ordered.map((quarter, index) => {
    const raw = numberOf(quarter, metric);
    const currency = currencyOf(quarter);
    const basis = quarter.accountingBasis ?? null;
    const comparable = basis === chosenBasis && (percentage || (currency !== null && currency === chosenCurrency));
    const preliminary = isPreliminaryEarningsFiling(quarter.filing);
    const disclosure = preliminary ? quarter.filing : quarter.metricFilings?.[metric]?.find(isPreliminaryEarningsFiling);
    const releaseSource = disclosure ? (isSecEarningsExhibit(disclosure) ? 'sec_exhibit' : 'issuer_release') : null;
    const estimate = estimateSeries[index];
    const pair = expectationMetric ? quarter.expectations?.[expectationMetric] : undefined;
    const outcome = estimate && pair && matchesEarningsEstimate(estimate, pair) ? pair.outcome : 'missing' as const;
    return { quarter, raw, currency, basis, preliminary, releaseSource, value: comparable ? raw : null, pair, estimate, outcome,
      gap: gapBefore(ordered[index - 1], quarter) };
  });
  const valuesByCurrency = new Map<string, number[]>();
  if (expectationMetric) {
    for (const { raw, currency, estimate } of points) {
      if (raw !== null && currency) valuesByCurrency.set(currency, [...(valuesByCurrency.get(currency) ?? []), raw]);
      if (estimate) valuesByCurrency.set(estimate.currency, [...(valuesByCurrency.get(estimate.currency) ?? []), estimate.estimate]);
    }
  }
  const values = expectationMetric ? valuesByCurrency.get(chosenCurrency ?? '') ?? []
    : points.flatMap(({ value }) => value === null ? [] : [value]);
  const currencyScales = new Map([...valuesByCurrency].map(([currency, values]) => [currency, chartScale(values)]));
  const scale = currencyScales.get(chosenCurrency ?? '') ?? chartScale(values);
  const { min, max, zero } = scale;
  const differentUnits = !percentage && points.some(({ raw, currency }) => raw !== null && currency !== chosenCurrency);
  const differentBasis = points.some(({ raw, basis }) => raw !== null && basis !== chosenBasis);
  const activePoint = points.find(({ quarter }) => quarter.periodEnd === selectedPeriodEnd);
  const otherMetrics = EARNINGS_EXPECTATION_METRICS.filter((item) => item !== expectationMetric);
  const describe = (raw: number | null, currency: string | null) => {
    if (raw === null) return copy.noValue;
    if (!percentage && !currency) return `${amount(raw, null)} · ${copy.unknownCurrency}`;
    return amount(raw, currency);
  };

  return (
    <section aria-labelledby={chartId} className="min-w-0 rounded-xl border border-subtle px-2.5 py-2 sm:px-3">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 id={chartId} className="text-sm font-semibold text-foreground">{copy.title}</h3>
        <div role="group" aria-label={copy.metric} className="flex flex-wrap items-center gap-1">
          {(['revenue', 'dilutedEps'] as const).map((item) => <button key={item} type="button" aria-pressed={metric === item}
            className={`min-h-10 rounded-md border px-2.5 text-xs font-medium focus-visible:outline-2 focus-visible:outline-primary ${
              metric === item ? 'border-primary bg-primary/10 text-foreground' : 'border-subtle text-secondary-text'}`}
            onClick={() => setMetric(item)}>{expectations.metrics[item === 'revenue' ? 'revenue' : 'eps']}</button>)}
          <label className="inline-flex min-h-10 items-center text-xs text-secondary-text">
            <span className="sr-only">{copy.otherMetrics}</span>
            <select className="min-h-10 rounded-md border border-subtle bg-card px-2 text-foreground"
              value={expectationMetric ? '' : metric} onChange={(event) => setMetric(event.currentTarget.value as TrendMetric)}>
              <option value="" disabled>{copy.otherMetrics}</option>
              {METRICS.slice(2).map((key) => <option key={key} value={key}>{earnings.metrics[key]}</option>)}
            </select>
          </label>
        </div>
      </div>
      {expectationMetric ? <ul aria-label={expectations.title} className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary-text">
        <li className="inline-flex items-center gap-1"><span aria-hidden="true" className="size-3 rounded-sm bg-primary" />{expectations.companyActual}</li>
        <li className="inline-flex items-center gap-1"><span aria-hidden="true" className="size-3 rounded-sm border border-dashed border-foreground/70 bg-secondary/40" />{expectations.estimate}</li>
      </ul> : null}
      <div data-testid="quarterly-trend-plot" data-chart-view={expectationMetric ? 'reported-and-estimates' : 'reported'} className="mt-2 flex min-w-0 gap-1.5">
        <div aria-hidden="true" className="w-10 shrink-0 text-right text-[9px] tabular-nums text-secondary-text">
          {expectationMetric ? <div className="h-9" /> : null}
          <div className="relative h-24">
            {max > 0 && zero >= 12 ? <span className="absolute right-0 top-0 whitespace-nowrap">{amount(max, null)}</span> : null}
            <span className="absolute right-0 -translate-y-1/2" style={{ top: `${zero}%` }}>0</span>
            {min < 0 && zero <= 88 ? <span className="absolute bottom-0 right-0 whitespace-nowrap">{amount(min, null)}</span> : null}
          </div>
          <div className="h-7" />
          {otherMetrics.map((item) => <span key={item} className="grid h-6 place-items-end content-center font-medium">
            {expectations.metrics[item]}
          </span>)}
        </div>
        <div ref={chartViewport} data-testid="quarterly-trend-viewport" className="min-w-0 flex-1 overflow-x-auto">
        <div role="group" aria-label={copy.quarters} aria-describedby={`${chartId}-navigation`} className="relative grid w-full"
          style={{ gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))`, minWidth: `${points.length * (expectationMetric ? 5 : 4.5)}rem` }}>
          <span aria-hidden="true" className={`pointer-events-none absolute inset-x-0 h-24 ${expectationMetric ? 'top-9' : 'top-0'}`}>
            <span className="absolute inset-x-0 border-t border-secondary-text/60" style={{ top: `${zero}%` }} />
          </span>
          {points.map(({ quarter, raw, currency, value, preliminary, releaseSource, gap, pair, estimate, outcome }, index) => {
            const isSelected = quarter.periodEnd === selectedPeriodEnd;
            const isInspected = quarter.periodEnd === inspected.periodEnd;
            const direction = value === null ? 'missing' : value < 0 ? 'down' : value > 0 ? 'up' : 'zero';
            const comparisonMarks = EARNINGS_EXPECTATION_METRICS.map((item) => ({ item, outcome: quarter.expectations?.[item]?.outcome ?? 'missing' } as const));
            const comparisonLabel = comparisonMarks.map(({ item, outcome: itemOutcome }) => {
              const text = item === expectationMetric
                ? outcome === 'missing' && estimate ? expectations.noComparableActual : expectations.outcomes[outcome]
                : expectations.outcomes[itemOutcome];
              return `${expectations.metrics[item]} · ${text}`;
            }).join(' · ');
            const actualLabel = `${describe(raw, currency)}${quarter.accountingBasis ? ` · ${earnings.accounting[quarter.accountingBasis]}` : ''}${releaseSource ? ` · ${preliminary ? earnings.preliminary : earnings.supplemented}` : ''}`;
            const estimateLabel = estimate ? `${amount(estimate.estimate, estimate.currency)} · ${expectations.basis[estimate.basis]}` : expectations.chartMissing;
            const plotLabel = expectationMetric ? `${expectations.companyActual} ${actualLabel} · ${expectations.estimate} ${estimateLabel}` : actualLabel;
            const actualCurrency = currency && currency !== chosenCurrency ? currency : null;
            const alternateEstimateCurrency = estimate && estimate.currency !== chosenCurrency ? estimate.currency : null;
            return (
              <button key={quarter.periodEnd} ref={(element) => { quarterButtons.current[index] = element; }}
                type="button" tabIndex={isInspected ? 0 : -1} aria-pressed={isSelected} aria-controls={detailId}
                aria-label={`${earnings.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)} · ${quarter.periodEnd} · ${plotLabel} · ${comparisonLabel}`}
                onMouseMove={() => inspect(quarter.periodEnd)} onFocus={() => inspect(quarter.periodEnd)}
                onKeyDown={(event) => moveFocus(event, index)}
                onClick={() => { setPreview(null); onSelectQuarter(quarter.periodEnd); }}
                className={`group min-w-0 rounded-sm pb-0.5 focus-visible:z-10 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary ${isInspected ? 'bg-primary/5' : ''}`}
                data-quarter={quarter.periodEnd} data-inspected={isInspected || undefined}>
                {expectationMetric ? <span aria-hidden="true" data-chart-outcome={outcome}
                  data-expectation-metric={expectationMetric} data-expectation-outcome={outcome}
                  className={`mx-0.5 grid h-9 content-center place-items-center rounded px-0.5 text-center text-[11px] font-semibold leading-tight ${
                    outcome === 'miss' ? 'bg-danger/10 text-[hsl(var(--color-danger-alert-text))]'
                      : outcome === 'beat' ? 'bg-success/10 text-foreground'
                        : outcome === 'met' ? 'bg-primary/10 text-foreground' : 'text-secondary-text'}`}>
                  {outcome === 'missing' ? estimate ? expectations.noComparableActual : expectations.chartMissing : <>
                    <span>{EXPECTATION_TEXT.en.outcomes[outcome]}</span>
                    {pair ? <span className="text-[10px] font-normal">{expectations.shortBasis[pair.basis]}</span> : null}
                  </>}
                </span> : null}
                <span aria-hidden="true" className="relative block h-24" data-quarter-gap={gap || undefined}>
                  {gap ? <span className="absolute inset-y-0 left-0 border-l border-dashed border-secondary-text/60" /> : null}
                  {expectationMetric ? <>
                    {raw !== null ? <QuarterFinancialBar series="actual" value={raw} disclosure={releaseSource}
                      scale={currency ? currencyScales.get(currency) ?? scale : chartScale([raw])}
                      independentLabel={actualCurrency ?? (currency === null ? expectations.unknownUnit : undefined)} /> : null}
                    {estimate ? <QuarterFinancialBar series="estimate" value={estimate.estimate}
                      scale={currencyScales.get(estimate.currency) ?? scale} independentLabel={alternateEstimateCurrency ?? undefined} /> : null}
                  </> : <span data-trend-direction={direction}
                    data-trend-source={value !== null ? releaseSource ?? undefined : undefined}
                    className={`absolute left-[22%] w-[56%] rounded-[2px] group-hover:brightness-125 ${direction === 'down'
                      ? '[background-color:hsl(var(--color-danger-alert-text))]' : direction === 'up' ? 'bg-primary'
                        : direction === 'zero' ? '-translate-y-1/2 bg-foreground' : '-translate-y-1/2 border-t border-dashed border-secondary-text/70'}${
                      releaseSource && value !== null ? ' border border-dashed border-foreground/70' : ''}`}
                    style={scale.position(value)} />}
                </span>
                <span aria-hidden="true" className={`block h-7 whitespace-nowrap pt-1 text-center text-[10px] leading-3 tabular-nums ${isSelected ? 'font-bold text-primary' : 'text-secondary-text'}`}>
                  {String(quarter.fiscalYear).slice(-2)}<br />Q{quarter.fiscalQuarter}
                </span>
                {comparisonMarks.filter(({ item }) => item !== expectationMetric).map(({ item, outcome }) => <span key={item} aria-hidden="true"
                  data-expectation-metric={item} data-expectation-outcome={outcome} className="grid h-6 place-items-center">
                  <ExpectationMark outcome={outcome} />
                </span>)}
              </button>
            );
          })}
        </div>
        </div>
      </div>
      <p id={`${chartId}-navigation`} className="sr-only">{expectations.keyboard}</p>
      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-secondary-text">
        {prospectusRevenueLabel ? <span>{prospectusRevenueLabel}</span> : null}
        {activePoint && !expectationMetric ? <span className="font-medium text-foreground">
          {earnings.fiscal(activePoint.quarter.fiscalYear, activePoint.quarter.fiscalQuarter)} · {describe(activePoint.raw, activePoint.currency)}
        </span> : null}
        {expectationMetric && chosenCurrency ? <span>{expectations.axisCurrency(chosenCurrency)}</span> : null}
        {expectationMetric && (differentUnits || valuesByCurrency.size > 1) ? <span>{expectations.independentScaleHelp}</span> : null}
        {!expectationMetric && !percentage && chosenCurrency ? <span>{differentUnits ? copy.currency(chosenCurrency) : chosenCurrency}</span> : null}
        {differentBasis ? <span>{expectationMetric ? expectations.mixedReportingBasis : copy.basis}</span> : null}
        {points.some(({ releaseSource, value, raw }) => releaseSource && (expectationMetric ? raw !== null : value !== null)) ? <span>{copy.issuerLegend}</span> : null}
        {points.some(({ gap }) => gap) ? <span>{copy.gap}</span> : null}
        {!(expectationMetric ? points.some(({ raw, estimate }) => raw !== null || estimate) : values.length) ? <span>{copy.absent}</span> : null}
      </div>
      {points.length > 4 ? <p className="mt-1 text-[11px] text-secondary-text sm:hidden">{expectations.scroll}</p> : null}
      <ul aria-label={expectations.outcomeLegend} className="mt-2 flex flex-wrap gap-x-2 gap-y-1 text-[11px] text-secondary-text">
        {OUTCOMES.map((outcome) => <li key={outcome} className="inline-flex items-center gap-1">
          <ExpectationMark outcome={outcome} />{expectations.outcomes[outcome]}
          {language === 'zh' && outcome !== 'missing' ? ` ${EXPECTATION_TEXT.en.outcomes[outcome]}` : null}
        </li>)}
      </ul>
      {expectationMetric ? <p className="mt-1 text-[11px] leading-relaxed text-secondary-text">{expectations.chartHelp}</p> : null}
      <QuarterlyExpectationDetails id={detailId} quarter={inspected} language={language} />
    </section>
  );
}
