import { useId, useRef, useState, type KeyboardEvent } from 'react';
import { EARNINGS_EXPECTATION_METRICS, isPreliminaryEarningsFiling, isSecEarningsExhibit, type EarningsQuarter } from '../../api/stockEarnings';
import type { ReportLanguage } from '../../types/analysis';
import { sessionTimestamp } from '../../utils/stockTechnicalTime';
import { ExpectationMark, QuarterlyExpectationDetails } from './QuarterlyExpectationDetails';
import { EXPECTATION_TEXT } from './quarterlyExpectationText';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

const METRICS = ['revenue', 'dilutedEps', 'netIncome', 'grossMarginPct'] as const;
const OUTCOMES = ['beat', 'miss', 'met', 'missing'] as const;
type TrendMetric = typeof METRICS[number];

const TEXT = {
  zh: {
    title: '季度趋势', metric: '趋势指标', quarters: '选择财季', noValue: '暂无数值',
    absent: '暂无可绘制的数据。', gap: '虚线标记财季不连续。',
    currency: (unit: string) => `仅绘制报告币种为 ${unit} 的金额。`,
    unknownCurrency: '报告币种未核实', basis: '不同会计准则的值分开显示。', issuerLegend: '虚线边框表示来自公司公告的数值。',
  },
  en: {
    title: 'Quarterly trend', metric: 'Trend metric', quarters: 'Select a fiscal quarter', noValue: 'No value',
    absent: 'No verified values to plot.', gap: 'Dashed dividers mark breaks between fiscal quarters.',
    currency: (unit: string) => `Only amounts reported in ${unit} are plotted.`,
    unknownCurrency: 'Reporting currency unverified', basis: 'Different accounting standards are plotted separately.',
    issuerLegend: 'Dashed outlines mark figures from company releases.',
  },
  ko: {
    title: '분기 추이', metric: '추이 지표', quarters: '회계 분기 선택', noValue: '값 없음',
    absent: '표시할 수 있는 확인된 값이 없습니다.', gap: '점선은 회계 분기가 이어지지 않는 구간입니다.',
    currency: (unit: string) => `${unit}(으)로 공시한 금액만 표시합니다.`,
    unknownCurrency: '보고 통화 미확인', basis: '회계 기준이 다른 값은 따로 표시합니다.',
    issuerLegend: '점선 테두리는 기업 실적 발표문의 수치입니다.',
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

export function QuarterlyEarningsTrend({ quarters, selectedPeriodEnd, onSelectQuarter, language }: QuarterlyEarningsTrendProps) {
  const chartId = useId();
  const [metric, setMetric] = useState<TrendMetric>('revenue');
  const [preview, setPreview] = useState<{ selection: string; periodEnd: string } | null>(null);
  const quarterButtons = useRef<Array<HTMLButtonElement | null>>([]);
  const copy = TEXT[language];
  const earnings = STOCK_EARNINGS_TEXT[language];
  const expectations = EXPECTATION_TEXT[language];
  const ordered = [...quarters].sort((a, b) => a.periodEnd.localeCompare(b.periodEnd)).slice(-8);
  if (!ordered.length) return null;

  const percentage = metric === 'grossMarginPct';
  const selected = ordered.find((quarter) => quarter.periodEnd === selectedPeriodEnd);
  const inspected = (preview?.selection === selectedPeriodEnd ? ordered.find((quarter) => quarter.periodEnd === preview.periodEnd) : null)
    ?? selected ?? ordered.at(-1)!;
  const detailId = `${chartId}-expectations`;
  const inspect = (periodEnd: string) => setPreview((current) => current?.selection === selectedPeriodEnd && current.periodEnd === periodEnd
    ? current : { selection: selectedPeriodEnd, periodEnd });
  const moveFocus = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const last = ordered.length - 1;
    const positions = { ArrowLeft: Math.max(0, index - 1), ArrowRight: Math.min(last, index + 1), Home: 0, End: last };
    if (!Object.hasOwn(positions, event.key)) return;
    event.preventDefault();
    quarterButtons.current[positions[event.key as keyof typeof positions]]?.focus();
  };
  const latestCurrency = ordered.reduce<string | null>((prior, quarter) => (
    (numberOf(quarter, metric) === null ? null : currencyOf(quarter)) ?? prior
  ), null);
  const chosenCurrency = percentage ? null : (selected && currencyOf(selected))
    ?? latestCurrency;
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
    return { quarter, raw, currency, basis, preliminary, releaseSource, value: comparable ? raw : null,
      gap: gapBefore(ordered[index - 1], quarter) };
  });
  const values = points.flatMap(({ value }) => value === null ? [] : [value]);
  const min = Math.min(0, ...values);
  const max = Math.max(0, ...values);
  const magnitude = Math.max(Math.abs(min), Math.abs(max), 1);
  const span = max / magnitude - min / magnitude;
  const y = (value: number) => span ? (max / magnitude - value / magnitude) / span * 100 : 50;
  const zero = y(0);
  const differentUnits = !percentage && points.some(({ raw, currency }) => raw !== null && currency !== chosenCurrency);
  const differentBasis = points.some(({ raw, basis }) => raw !== null && basis !== chosenBasis);
  const activePoint = points.find(({ quarter }) => quarter.periodEnd === selectedPeriodEnd);
  const describe = (raw: number | null, currency: string | null) => {
    if (raw === null) return copy.noValue;
    if (!percentage && !currency) return copy.unknownCurrency;
    return amount(raw, currency);
  };

  return (
    <section aria-labelledby={chartId} className="min-w-0 rounded-xl border border-subtle px-2.5 py-2 sm:px-3">
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 id={chartId} className="text-sm font-semibold text-foreground">{copy.title}</h3>
        <label className="inline-flex min-h-10 items-center text-xs text-secondary-text">
          <span className="sr-only">{copy.metric}</span>
          <select className="min-h-10 rounded-md border border-subtle bg-card px-2 text-foreground"
            value={metric} onChange={(event) => setMetric(event.currentTarget.value as TrendMetric)}>
            {METRICS.map((key) => <option key={key} value={key}>{earnings.metrics[key]}</option>)}
          </select>
        </label>
      </div>
      <div className="mt-2 flex min-w-0 gap-1.5">
        <div aria-hidden="true" className="w-10 shrink-0 text-right text-[9px] tabular-nums text-secondary-text">
          <div className="relative h-24">
            {max > 0 && zero >= 12 ? <span className="absolute right-0 top-0 whitespace-nowrap">{amount(max, null)}</span> : null}
            <span className="absolute right-0 -translate-y-1/2" style={{ top: `${zero}%` }}>0</span>
            {min < 0 && zero <= 88 ? <span className="absolute bottom-0 right-0 whitespace-nowrap">{amount(min, null)}</span> : null}
          </div>
          <div className="h-7" />
          {EARNINGS_EXPECTATION_METRICS.map((item) => <span key={item} className="grid h-6 place-items-end content-center font-medium">
            {expectations.metrics[item]}
          </span>)}
        </div>
        <div role="group" aria-label={copy.quarters} aria-describedby={`${chartId}-navigation`} className="relative grid min-w-0 flex-1"
          style={{ gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))` }}>
          <span aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 h-24">
            <span className="absolute inset-x-0 border-t border-secondary-text/60" style={{ top: `${zero}%` }} />
          </span>
          {points.map(({ quarter, raw, currency, value, preliminary, releaseSource, gap }, index) => {
            const isSelected = quarter.periodEnd === selectedPeriodEnd;
            const isInspected = quarter.periodEnd === inspected.periodEnd;
            const direction = value === null ? 'missing' : value < 0 ? 'down' : value > 0 ? 'up' : 'zero';
            const edge = value === null ? zero : y(value);
            const comparisonMarks = EARNINGS_EXPECTATION_METRICS.map((item) => ({ item, outcome: quarter.expectations?.[item]?.outcome ?? 'missing' } as const));
            const comparisonLabel = comparisonMarks.map(({ item, outcome }) => `${expectations.metrics[item]} · ${expectations.outcomes[outcome]}`).join(' · ');
            return (
              <button key={quarter.periodEnd} ref={(element) => { quarterButtons.current[index] = element; }}
                type="button" tabIndex={isInspected ? 0 : -1} aria-pressed={isSelected} aria-controls={detailId}
                aria-label={`${earnings.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)} · ${quarter.periodEnd} · ${describe(raw, currency)}${releaseSource ? ` · ${preliminary ? earnings.preliminary : earnings.supplemented}` : ''} · ${comparisonLabel}`}
                onMouseMove={() => inspect(quarter.periodEnd)} onFocus={() => inspect(quarter.periodEnd)}
                onKeyDown={(event) => moveFocus(event, index)}
                onClick={() => { setPreview(null); onSelectQuarter(quarter.periodEnd); }}
                className={`group min-w-0 rounded-sm pb-0.5 focus-visible:z-10 focus-visible:outline-2 focus-visible:outline-primary ${isInspected ? 'bg-primary/5' : ''}`}
                data-quarter={quarter.periodEnd} data-inspected={isInspected || undefined}>
                <span aria-hidden="true" className="relative block h-24" data-quarter-gap={gap || undefined}>
                  {gap ? <span className="absolute inset-y-0 left-0 border-l border-dashed border-secondary-text/60" /> : null}
                  <span data-trend-direction={direction}
                    data-trend-source={value !== null ? releaseSource ?? undefined : undefined}
                    className={`absolute left-[22%] w-[56%] rounded-[2px] group-hover:brightness-125 ${direction === 'down'
                      ? '[background-color:hsl(var(--color-danger-alert-text))]' : direction === 'up' ? 'bg-primary'
                        : direction === 'zero' ? '-translate-y-1/2 bg-foreground' : '-translate-y-1/2 border-t border-dashed border-secondary-text/70'}${
                      releaseSource && value !== null ? ' border border-dashed border-foreground/70' : ''}`}
                    style={{ top: `${Math.min(edge, zero)}%`, height: value === null || value === 0 ? 2 : `${Math.abs(edge - zero)}%` }} />
                </span>
                <span aria-hidden="true" className={`block h-7 whitespace-nowrap pt-1 text-center text-[10px] leading-3 tabular-nums ${isSelected ? 'font-bold text-primary' : 'text-secondary-text'}`}>
                  {String(quarter.fiscalYear).slice(-2)}<br />Q{quarter.fiscalQuarter}
                </span>
                {comparisonMarks.map(({ item, outcome }) => <span key={item} aria-hidden="true"
                  data-expectation-metric={item} data-expectation-outcome={outcome} className="grid h-6 place-items-center">
                  <ExpectationMark outcome={outcome} />
                </span>)}
              </button>
            );
          })}
        </div>
      </div>
      <p id={`${chartId}-navigation`} className="sr-only">{expectations.keyboard}</p>
      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-secondary-text">
        {activePoint ? <span className="font-medium text-foreground">
          {earnings.fiscal(activePoint.quarter.fiscalYear, activePoint.quarter.fiscalQuarter)} · {describe(activePoint.raw, activePoint.currency)}
        </span> : null}
        {!percentage && chosenCurrency ? <span>{differentUnits ? copy.currency(chosenCurrency) : chosenCurrency}</span> : null}
        {differentBasis ? <span>{copy.basis}</span> : null}
        {points.some(({ releaseSource, value }) => releaseSource && value !== null) ? <span>{copy.issuerLegend}</span> : null}
        {points.some(({ gap }) => gap) ? <span>{copy.gap}</span> : null}
        {!values.length ? <span>{copy.absent}</span> : null}
      </div>
      <ul aria-label={expectations.outcomeLegend} className="mt-2 flex flex-wrap gap-x-2 gap-y-1 text-[11px] text-secondary-text">
        {OUTCOMES.map((outcome) => <li key={outcome} className="inline-flex items-center gap-1">
          <ExpectationMark outcome={outcome} />{expectations.outcomes[outcome]}
          {language === 'zh' && outcome !== 'missing' ? ` ${EXPECTATION_TEXT.en.outcomes[outcome]}` : null}
        </li>)}
      </ul>
      <p className="mt-1 text-[11px] leading-relaxed text-secondary-text">{expectations.officialSeparate}</p>
      <QuarterlyExpectationDetails id={detailId} quarter={inspected} language={language} />
    </section>
  );
}
