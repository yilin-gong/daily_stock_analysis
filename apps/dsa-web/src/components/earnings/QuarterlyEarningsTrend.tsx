import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { EARNINGS_HISTORY_QUARTERS, isPreliminaryEarningsFiling, isSecEarningsExhibit, type EarningsIssuerGuidance, type EarningsMetric, type EarningsQuarter } from '../../api/stockEarnings';
import type { ReportLanguage } from '../../types/analysis';
import { sessionTimestamp } from '../../utils/stockTechnicalTime';
import { ExpectationMark, QuarterlyEarningsGuidanceDetails, QuarterlyExpectationDetails } from './QuarterlyExpectationDetails';
import { analystEstimateFor, matchesEarningsEstimate } from './quarterlyExpectationFormat';
import { EXPECTATION_TEXT } from './quarterlyExpectationText';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

const METRICS = ['revenue', 'dilutedEps', 'netIncome', 'grossProfit', 'operatingCashFlow', 'grossMarginPct'] as const;
const MODES = ['reported', 'guidance', 'analysts'] as const;
const OUTCOMES = ['beat', 'miss', 'met', 'missing'] as const;
type TrendMetric = typeof METRICS[number];
type ComparisonMode = typeof MODES[number];

const TEXT = {
  zh: {
    title: '季度趋势', metric: '趋势指标', dilutedEps: '稀释 EPS', quarters: '选择财季', noValue: '暂无数值',
    quarterCount: (count: number) => `显示最近 ${count} 个已核实财季`,
    absent: '暂无可绘制的数据。', gap: '虚线标记财季不连续。',
    currency: (unit: string) => `仅绘制报告币种为 ${unit} 的金额。`,
    unknownCurrency: '报告币种未核实', basis: '主图按所选财季的会计口径绘制。其他口径的披露值可在对应财季查看。',
    outsidePlot: '该值采用不同币种或会计口径，未画柱', issuerLegend: '公司披露柱的虚线边框表示数值来自公司业绩公告。',
  },
  en: {
    title: 'Quarterly trend', metric: 'Trend metric', dilutedEps: 'Diluted EPS', quarters: 'Select a fiscal quarter', noValue: 'No value',
    quarterCount: (count: number) => `Showing ${count} verified fiscal ${count === 1 ? 'quarter' : 'quarters'}`,
    absent: 'No verified values to plot.', gap: 'Dashed dividers mark breaks between fiscal quarters.',
    currency: (unit: string) => `Only amounts reported in ${unit} are plotted.`,
    unknownCurrency: 'Reporting currency unverified', basis: 'The plot uses the selected quarter’s accounting basis. Figures on other bases are available in their quarter details.',
    outsidePlot: 'This value uses another currency or accounting basis and is unplotted',
    issuerLegend: 'Dashed outlines on company-reported bars mark figures from company earnings releases.',
  },
  ko: {
    title: '분기 추이', metric: '추이 지표', dilutedEps: '희석 EPS', quarters: '회계 분기 선택', noValue: '값 없음',
    quarterCount: (count: number) => `확인된 최근 ${count}개 회계 분기`,
    absent: '표시할 수 있는 확인된 값이 없습니다.', gap: '점선은 회계 분기가 이어지지 않는 구간입니다.',
    currency: (unit: string) => `${unit}(으)로 공시한 금액만 표시합니다.`,
    unknownCurrency: '보고 통화 미확인', basis: '선택한 분기의 회계 기준으로 그립니다. 다른 기준의 공시 수치는 해당 분기 상세에서 확인할 수 있습니다.',
    outsidePlot: '통화나 회계 기준이 달라 막대를 표시하지 않습니다',
    issuerLegend: '기업 공시 막대의 점선 테두리는 기업 실적 발표문의 수치를 나타냅니다.',
  },
} as const;

interface QuarterlyEarningsTrendProps {
  quarters: readonly EarningsQuarter[];
  selectedPeriodEnd: string;
  onSelectQuarter: (periodEnd: string) => void;
  language: ReportLanguage;
  estimatesPending?: boolean;
  forwardEstimates?: ReactNode;
  renderCompanyReadout?: (quarter: EarningsQuarter, metric: EarningsMetric, id: string, previous?: EarningsQuarter) => ReactNode;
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
  return { min, max, zero, y, position };
}

function QuarterPlotFrame({ scale, side, independentLabel, children }: {
  scale: ReturnType<typeof chartScale>;
  side: 'left' | 'right' | 'center';
  independentLabel?: string;
  children: ReactNode;
}) {
  const independent = Boolean(independentLabel);
  return <span data-chart-scale={independent ? 'independent' : 'shared'} className={`absolute inset-y-0 w-[42%] ${
    side === 'center' ? 'left-[29%]' : side === 'left' ? 'left-[6%]' : 'right-[6%]'} ${independent ? 'z-[1] rounded border border-dashed border-secondary-text/60 bg-card' : ''}`}>
    {independent ? <span className="absolute inset-x-0 top-0.5 px-0.5 text-center text-[10px] font-medium leading-[11px] text-secondary-text">
      {independentLabel}
    </span> : null}
    <span className={independent ? 'absolute inset-x-1 bottom-1.5 top-7' : 'absolute inset-0'}>
      {independent ? <span data-independent-zero className="absolute inset-x-0 border-t border-secondary-text/60" style={{ top: `${scale.zero}%` }} /> : null}
      {children}
    </span>
  </span>;
}

function QuarterFinancialBar({ value, scale, series, independentLabel, disclosure, single, actualKind }: {
  value: number;
  scale: ReturnType<typeof chartScale>;
  series: 'actual' | 'estimate';
  independentLabel?: string;
  disclosure?: string | null;
  single?: boolean;
  actualKind?: 'reported' | 'comparable';
}) {
  return <QuarterPlotFrame scale={scale} side={single ? 'center' : series === 'actual' ? 'left' : 'right'} independentLabel={independentLabel}>
    <span data-earnings-series={series} data-value={value} data-trend-source={disclosure ?? undefined} data-actual-kind={actualKind}
      className={`absolute inset-x-[18%] rounded-[2px] group-hover:brightness-125 ${value === 0 ? '-translate-y-1/2' : ''} ${series === 'actual'
        ? `bg-primary${disclosure ? ' border border-dashed border-foreground/70' : ''}` : 'border border-dashed border-foreground/70 bg-secondary/40'}`}
      style={scale.position(value)} />
  </QuarterPlotFrame>;
}

function QuarterGuidanceRange({ quote, scale, independentLabel }: {
  quote: EarningsIssuerGuidance; scale: ReturnType<typeof chartScale>; independentLabel?: string;
}) {
  const top = scale.y(quote.high);
  const height = scale.y(quote.low) - top;
  return <QuarterPlotFrame scale={scale} side="right" independentLabel={independentLabel}>
    <span data-earnings-series="guidance" data-low={quote.low} data-high={quote.high}
      className="absolute inset-x-[20%] min-h-px border-y border-current text-foreground" style={{ top: `${top}%`, height: `${height}%` }}>
      <span className="absolute inset-y-0 left-1/2 border-l border-current" />
    </span>
    {typeof quote.actual === 'number' ? <span data-earnings-series="guidance-actual" data-value={quote.actual}
      className="absolute right-[4%] size-2 -translate-y-1/2 rounded-full border border-card bg-primary ring-1 ring-primary"
      style={{ top: `${scale.y(quote.actual)}%` }} /> : null}
  </QuarterPlotFrame>;
}

export function QuarterlyEarningsTrend({ quarters, selectedPeriodEnd, onSelectQuarter, language, estimatesPending, forwardEstimates, renderCompanyReadout }: QuarterlyEarningsTrendProps) {
  const chartId = useId();
  const [metric, setMetric] = useState<TrendMetric>('revenue');
  const [mode, setMode] = useState<ComparisonMode>('reported');
  const [preview, setPreview] = useState<{ selection: string; periodEnd: string } | null>(null);
  const quarterButtons = useRef<Array<HTMLButtonElement | null>>([]);
  const chartViewport = useRef<HTMLDivElement>(null);
  const copy = TEXT[language];
  const earnings = STOCK_EARNINGS_TEXT[language];
  const expectations = EXPECTATION_TEXT[language];
  const ordered = [...quarters].sort((a, b) => a.periodEnd.localeCompare(b.periodEnd)).slice(-EARNINGS_HISTORY_QUARTERS);
  const selectedIndex = ordered.findIndex((quarter) => quarter.periodEnd === selectedPeriodEnd);
  const scrollIndex = selectedIndex < 0 ? ordered.length - 1 : selectedIndex;
  const scrollPeriod = ordered[scrollIndex]?.periodEnd;
  useLayoutEffect(() => {
    const button = quarterButtons.current[scrollIndex];
    if (chartViewport.current && button) keepQuarterVisible(chartViewport.current, button);
  }, [metric, mode, scrollIndex, scrollPeriod]);
  if (!ordered.length) return null;

  const percentage = metric === 'grossMarginPct';
  const expectationMetric = metric === 'revenue' ? 'revenue' : metric === 'dilutedEps' ? 'eps' : null;
  const analystMetric = mode === 'analysts' ? expectationMetric : null;
  const guidanceMetric = mode === 'guidance' ? expectationMetric : null;
  const comparing = Boolean(analystMetric || guidanceMetric);
  const selected = ordered[selectedIndex];
  const inspected = (preview?.selection === selectedPeriodEnd ? ordered.find((quarter) => quarter.periodEnd === preview.periodEnd) : null)
    ?? selected ?? ordered.at(-1)!;
  const previous = ordered[ordered.indexOf(inspected) - 1];
  const adjacent = gapBefore(previous, inspected) ? undefined : previous;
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
  const comparisonCurrency = ordered.reduce<string | null>((prior, quarter) => (
    (analystMetric ? analystEstimateFor(quarter, analystMetric)?.currency : null)
    ?? (guidanceMetric ? quarter.issuerGuidance?.[guidanceMetric]?.currency : null) ?? prior
  ), null);
  const chosenCurrency = percentage ? null : selectedCurrency ?? latestCurrency ?? comparisonCurrency;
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
    const estimate = analystMetric ? analystEstimateFor(quarter, analystMetric) : undefined;
    const pair = analystMetric ? quarter.expectations?.[analystMetric] : undefined;
    const guidance = guidanceMetric ? quarter.issuerGuidance?.[guidanceMetric] : undefined;
    const matchedPair = estimate && pair && matchesEarningsEstimate(estimate, pair) ? pair : undefined;
    const actualGuidance = typeof guidance?.actual === 'number' ? guidance : undefined;
    const plottedActual = matchedPair?.actual ?? actualGuidance?.actual ?? raw;
    const plottedCurrency = matchedPair?.currency ?? actualGuidance?.currency ?? currency;
    const actualKind = matchedPair || actualGuidance ? 'comparable' as const : 'reported' as const;
    return { quarter, raw, currency, basis, preliminary, releaseSource, value: comparable ? raw : null, estimate, guidance, matchedPair,
      plottedActual, plottedCurrency, actualKind,
      gap: gapBefore(ordered[index - 1], quarter) };
  });
  const valuesByCurrency = new Map<string, number[]>();
  if (expectationMetric) {
    for (const { plottedActual, plottedCurrency, estimate, guidance } of points) {
      if (plottedActual !== null && plottedCurrency) valuesByCurrency.set(plottedCurrency, [...(valuesByCurrency.get(plottedCurrency) ?? []), plottedActual]);
      if (estimate) valuesByCurrency.set(estimate.currency, [...(valuesByCurrency.get(estimate.currency) ?? []), estimate.estimate]);
      if (guidance) valuesByCurrency.set(guidance.currency, [...(valuesByCurrency.get(guidance.currency) ?? []), guidance.low, guidance.high]);
    }
  }
  const values = expectationMetric ? valuesByCurrency.get(chosenCurrency ?? '') ?? []
    : points.flatMap(({ value }) => value === null ? [] : [value]);
  const currencyScales = new Map([...valuesByCurrency].map(([currency, values]) => [currency, chartScale(values)]));
  const scale = currencyScales.get(chosenCurrency ?? '') ?? chartScale(values);
  const { min, max, zero } = scale;
  const differentUnits = !percentage && points.some(({ raw, currency }) => raw !== null && currency !== chosenCurrency);
  const differentBasis = points.some(({ raw, basis }) => raw !== null && basis !== chosenBasis);
  const coverage: { key: string; label: string; count: number }[] = [
    { key: 'reported', label: expectations.coverageReported, count: points.filter(({ raw }) => raw !== null).length },
  ];
  if (comparing) {
    coverage.push({ key: guidanceMetric ? 'guidance' : 'estimate', label: guidanceMetric ? expectations.guidance : expectations.estimate,
      count: points.filter(({ estimate, guidance }) => Boolean(estimate ?? guidance)).length });
    coverage.push({ key: 'paired', label: expectations.coveragePaired,
      count: points.filter(({ matchedPair, guidance }) => Boolean(matchedPair) || typeof guidance?.actual === 'number').length });
  }
  const describe = (raw: number | null, currency: string | null) => {
    if (raw === null) return copy.noValue;
    if (!percentage && !currency) return `${amount(raw, null)} · ${copy.unknownCurrency}`;
    return amount(raw, currency);
  };
  const guideLabel = (target: EarningsIssuerGuidance) => {
    const low = amount(target.low, target.currency);
    return target.low === target.high ? low : `${low} – ${amount(target.high, target.currency)}`;
  };

  return (
    <section aria-labelledby={chartId} className="min-w-0 rounded-xl border border-subtle px-2.5 py-2 sm:px-3">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 id={chartId} className="text-sm font-semibold text-foreground">{copy.title}</h3>
        <span className="text-xs text-secondary-text">{copy.quarterCount(ordered.length)}</span>
      </div>
      <fieldset className="mt-2 min-w-0">
        <legend className="sr-only">{expectations.comparisonMode}</legend>
        <div className="grid grid-cols-3 gap-1">
          {MODES.map((key) => <label key={key} className="min-w-0 cursor-pointer">
            <input type="radio" name={`${chartId}-mode`} value={key} checked={mode === key} onChange={() => setMode(key)} className="peer sr-only" />
            <span className="flex h-full min-h-11 items-center justify-center rounded-md border border-subtle px-1.5 py-0.5 text-center text-xs font-semibold leading-tight text-secondary-text peer-checked:border-primary peer-checked:bg-primary/15 peer-checked:text-foreground peer-focus-visible:outline-2 peer-focus-visible:outline-primary">
              {expectations.modes[key]}
            </span>
          </label>)}
        </div>
      </fieldset>
      <fieldset className="mt-2 min-w-0">
        <legend className="sr-only">{copy.metric}</legend>
        <div className="grid grid-cols-2 gap-1 min-[375px]:grid-cols-3 md:grid-cols-6">
          {METRICS.map((key) => <label key={key} className="min-w-0 cursor-pointer">
            <input type="radio" name={`${chartId}-metric`} value={key} checked={metric === key} onChange={() => setMetric(key)} className="peer sr-only" />
            <span className="flex h-full min-h-11 items-center justify-center rounded-md border border-subtle px-1.5 py-0.5 text-center text-xs font-medium leading-tight text-secondary-text peer-checked:border-primary peer-checked:bg-primary/10 peer-checked:text-foreground peer-focus-visible:outline-2 peer-focus-visible:outline-primary">
              {key === 'dilutedEps' ? copy.dilutedEps : earnings.metrics[key]}
            </span>
          </label>)}
        </div>
      </fieldset>
      <ul aria-label={expectations.coverage} data-testid="quarterly-trend-coverage" className="mt-2 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-secondary-text">
        {coverage.map(({ key, label, count }) => <li key={key} data-coverage-kind={key}>
          {label}{' '}<span className="font-medium tabular-nums text-foreground">{count}/{points.length}</span>
        </li>)}
      </ul>
      {comparing ? <ul aria-label={expectations.modes[mode]} className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary-text">
        <li className="inline-flex items-center gap-1"><span aria-hidden="true" className="size-3 rounded-sm bg-primary" />{expectations.plotActual}</li>
        {guidanceMetric
          ? <li className="inline-flex items-center gap-1"><span aria-hidden="true" className="size-3 border-y border-current" />{expectations.guidance}</li>
          : <li className="inline-flex items-center gap-1"><span aria-hidden="true" className="size-3 rounded-sm border border-dashed border-foreground/70 bg-secondary/40" />{expectations.estimate}</li>}
      </ul> : null}
      <div data-testid="quarterly-trend-plot" data-chart-view={mode === 'analysts' ? 'reported-and-estimates' : mode === 'guidance' ? 'company-guidance' : 'reported'} className="mt-2 flex min-w-0 gap-1.5">
        <div aria-hidden="true" className="w-10 shrink-0 text-right text-[9px] tabular-nums text-secondary-text">
          {comparing ? <div className="h-9" /> : null}
          <div className="relative h-24">
            {max > 0 && zero >= 12 ? <span className="absolute right-0 top-0 whitespace-nowrap">{amount(max, null)}</span> : null}
            <span className="absolute right-0 -translate-y-1/2" style={{ top: `${zero}%` }}>0</span>
            {min < 0 && zero <= 88 ? <span className="absolute bottom-0 right-0 whitespace-nowrap">{amount(min, null)}</span> : null}
          </div>
        </div>
        <div ref={chartViewport} data-testid="quarterly-trend-viewport" className="min-w-0 flex-1 overflow-x-auto">
        <div role="group" aria-label={copy.quarters} aria-describedby={`${chartId}-navigation`} className="relative grid w-full"
          style={{ gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))`, minWidth: `${points.length * (expectationMetric ? 5 : 4.5)}rem` }}>
          <span aria-hidden="true" className={`pointer-events-none absolute inset-x-0 h-24 ${comparing ? 'top-9' : 'top-0'}`}>
            <span className="absolute inset-x-0 border-t border-secondary-text/60" style={{ top: `${zero}%` }} />
          </span>
          {points.map(({ quarter, value, preliminary, releaseSource, gap, matchedPair, estimate, guidance, plottedActual, plottedCurrency, actualKind }, index) => {
            const isSelected = quarter.periodEnd === selectedPeriodEnd;
            const isInspected = quarter.periodEnd === inspected.periodEnd;
            const direction = value === null ? 'missing' : value < 0 ? 'down' : value > 0 ? 'up' : 'zero';
            const actualBasis = actualKind === 'comparable' ? matchedPair?.basis ?? guidance?.basis : null;
            const disclosure = actualKind === 'reported' ? releaseSource : null;
            const actualLabel = `${describe(plottedActual, plottedCurrency)}${actualBasis ? ` · ${expectations.basis[actualBasis]}`
              : quarter.accountingBasis ? ` · ${earnings.accounting[quarter.accountingBasis]}` : ''}${disclosure ? ` · ${preliminary ? earnings.preliminary : earnings.supplemented}` : ''}`;
            const estimateLabel = estimate ? `${amount(estimate.estimate, estimate.currency)} · ${expectations.basis[estimate.basis]}` : expectations.chartMissing;
            const outcome = matchedPair?.outcome ?? 'missing';
            const guidanceOutcome = typeof guidance?.actual === 'number' ? guidance.outcome : null;
            const guidanceVerdict = guidanceOutcome ? expectations.guidanceOutcomes[guidanceOutcome]
              : guidance ? typeof guidance.actual === 'number' ? expectations.guidanceNoVerdict : expectations.guidanceNoResult : expectations.guidanceMissing;
            const actualPrefix = actualKind === 'comparable' ? expectations.actual : expectations.companyActual;
            const comparisonLabel = analystMetric ? ` · ${expectations.estimate} ${estimateLabel} · ${outcome === 'missing'
              ? estimate ? expectations.noComparableActual : expectations.chartMissing : expectations.outcomes[outcome]}`
              : guidanceMetric ? ` · ${expectations.guidance}${guidance ? ` ${guideLabel(guidance)} · ${expectations.basis[guidance.basis]}` : ''} · ${guidanceVerdict}` : '';
            const actualCurrency = plottedCurrency && plottedCurrency !== chosenCurrency ? plottedCurrency : null;
            const alternateEstimateCurrency = estimate && estimate.currency !== chosenCurrency ? estimate.currency : null;
            const excluded = !expectationMetric && value === null && plottedActual !== null;
            return (
              <button key={quarter.periodEnd} ref={(element) => { quarterButtons.current[index] = element; }}
                type="button" tabIndex={isInspected ? 0 : -1} aria-pressed={isSelected} aria-controls={detailId}
                aria-label={`${earnings.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)} · ${quarter.periodEnd} · ${earnings.metrics[metric]} · ${actualPrefix} ${actualLabel}${comparisonLabel}${excluded ? ` · ${copy.outsidePlot}` : ''}`}
                onMouseMove={() => inspect(quarter.periodEnd)} onFocus={() => inspect(quarter.periodEnd)}
                onKeyDown={(event) => moveFocus(event, index)}
                onClick={() => { setPreview(null); onSelectQuarter(quarter.periodEnd); }}
                className={`group min-w-0 rounded-sm pb-0.5 focus-visible:z-10 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary ${isInspected ? 'bg-primary/5' : ''}`}
                data-quarter={quarter.periodEnd} data-inspected={isInspected || undefined}>
                {analystMetric ? <span aria-hidden="true" data-chart-outcome={outcome}
                  data-expectation-metric={analystMetric} data-expectation-outcome={outcome}
                  className={`mx-0.5 grid h-9 content-center place-items-center rounded px-0.5 text-center text-[11px] font-semibold leading-tight ${
                    outcome === 'miss' ? 'bg-danger/10 text-[hsl(var(--color-danger-alert-text))]'
                      : outcome === 'beat' ? 'bg-success/10 text-foreground'
                        : outcome === 'met' ? 'bg-primary/10 text-foreground' : 'text-secondary-text'}`}>
                  {outcome === 'missing' ? estimate ? expectations.noComparableActual : expectations.chartMissing : <>
                    <span>{EXPECTATION_TEXT.en.outcomes[outcome]}</span>
                    {matchedPair ? <span className="text-[10px] font-normal">{expectations.shortBasis[matchedPair.basis]}</span> : null}
                  </>}
                </span> : null}
                {guidanceMetric ? <span aria-hidden="true" data-guidance-outcome={guidanceOutcome ?? 'missing'}
                  className="mx-0.5 grid h-9 content-center place-items-center rounded bg-secondary/40 px-0.5 text-center text-[11px] font-semibold leading-tight text-foreground">
                  {guidanceVerdict}
                  {guidanceOutcome && guidance ? <span className="text-[10px] font-normal text-secondary-text">{expectations.shortBasis[guidance.basis]}</span> : null}
                </span> : null}
                <span aria-hidden="true" className="relative block h-24" data-quarter-gap={gap || undefined}>
                  {gap ? <span className="absolute inset-y-0 left-0 border-l border-dashed border-secondary-text/60" /> : null}
                  {expectationMetric ? <>
                    {plottedActual !== null ? <QuarterFinancialBar series="actual" value={plottedActual} disclosure={disclosure}
                      actualKind={actualKind} single={!comparing}
                      scale={plottedCurrency ? currencyScales.get(plottedCurrency) ?? scale : chartScale([plottedActual])}
                      independentLabel={actualCurrency ?? (plottedCurrency === null ? expectations.unknownUnit : undefined)} /> : null}
                    {estimate ? <QuarterFinancialBar series="estimate" value={estimate.estimate}
                      scale={currencyScales.get(estimate.currency) ?? scale} independentLabel={alternateEstimateCurrency ?? undefined} /> : null}
                    {guidance ? <QuarterGuidanceRange quote={guidance} scale={currencyScales.get(guidance.currency) ?? scale}
                      independentLabel={guidance.currency !== chosenCurrency ? guidance.currency : undefined} /> : null}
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
              </button>
            );
          })}
        </div>
        </div>
      </div>
      <p id={`${chartId}-navigation`} className="sr-only">{expectations.keyboard}</p>
      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-secondary-text">
        {prospectusRevenueLabel ? <span>{prospectusRevenueLabel}</span> : null}
        {expectationMetric && chosenCurrency ? <span>{expectations.axisCurrency(chosenCurrency)}</span> : null}
        {expectationMetric && (differentUnits || valuesByCurrency.size > 1) ? <span>{expectations.independentScaleHelp}</span> : null}
        {!expectationMetric && !percentage && chosenCurrency ? <span>{differentUnits ? copy.currency(chosenCurrency) : chosenCurrency}</span> : null}
        {differentBasis ? <span>{expectationMetric ? expectations.mixedReportingBasis : copy.basis}</span> : null}
        {points.some(({ releaseSource, value, raw, actualKind }) => releaseSource && actualKind === 'reported'
          && (expectationMetric ? raw !== null : value !== null)) ? <span>{copy.issuerLegend}</span> : null}
        {points.some(({ gap }) => gap) ? <span>{copy.gap}</span> : null}
        {!(expectationMetric ? points.some(({ plottedActual, estimate, guidance }) => plottedActual !== null || estimate || guidance) : values.length) ? <span>{copy.absent}</span> : null}
      </div>
      {points.length > 4 ? <p className={`mt-1 text-[11px] text-secondary-text ${points.length <= 8 ? 'md:hidden' : 'xl:hidden'}`}>{expectations.scroll}</p> : null}
      {analystMetric ? <ul aria-label={expectations.outcomeLegend} className="mt-2 flex flex-wrap gap-x-2 gap-y-1 text-[11px] text-secondary-text">
        {OUTCOMES.map((outcome) => <li key={outcome} className="inline-flex items-center gap-1">
          <ExpectationMark outcome={outcome} />{expectations.outcomes[outcome]}
          {language === 'zh' && outcome !== 'missing' ? ` ${EXPECTATION_TEXT.en.outcomes[outcome]}` : null}
        </li>)}
      </ul> : null}
      {mode === 'reported' ? <p className="mt-1 text-[11px] leading-relaxed text-secondary-text">{expectations.reportedHelp}</p> : null}
      {analystMetric && estimatesPending ? <p role="status" className="mt-1 text-xs text-secondary-text">{earnings.checkingEstimates}</p> : null}
      {analystMetric && points.some(({ estimate }) => estimate) ? <p className="mt-1 text-[11px] leading-relaxed text-secondary-text">{expectations.chartHelp}</p> : null}
      {guidanceMetric && points.some(({ guidance }) => guidance) ? <p className="mt-1 text-[11px] leading-relaxed text-secondary-text">{expectations.guidanceHelp}</p> : null}
      {expectationMetric === 'eps' && mode === 'reported' ? <p className="mt-1 text-[11px] leading-relaxed text-secondary-text">{expectations.epsShareBasis}</p> : null}
      {analystMetric ? <QuarterlyExpectationDetails id={detailId} quarter={inspected} metric={analystMetric} language={language} />
        : guidanceMetric ? <QuarterlyEarningsGuidanceDetails id={detailId} quarter={inspected} metric={guidanceMetric} language={language} />
          : <div id={detailId}>
            {mode !== 'reported' ? <p className="mt-1 text-[11px] text-secondary-text">
              {mode === 'guidance' ? expectations.noGuidanceMetric(earnings.metrics[metric]) : expectations.noEstimateMetric(earnings.metrics[metric])}
            </p> : null}
            {renderCompanyReadout?.(inspected, metric, `${detailId}-company`, adjacent)}
          </div>}
      {mode === 'analysts' ? forwardEstimates : null}
    </section>
  );
}
