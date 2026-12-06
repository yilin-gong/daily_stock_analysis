import { useId, useState } from 'react';
import { isPreliminaryEarningsFiling, isSecEarningsExhibit, type EarningsQuarter } from '../../api/stockEarnings';
import type { ReportLanguage } from '../../types/analysis';
import { sessionTimestamp } from '../../utils/stockTechnicalTime';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

const METRICS = ['revenue', 'netIncome', 'grossMarginPct'] as const;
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
  const copy = TEXT[language];
  const earnings = STOCK_EARNINGS_TEXT[language];
  const ordered = [...quarters].sort((a, b) => a.periodEnd.localeCompare(b.periodEnd)).slice(-8);
  if (!ordered.length) return null;

  const percentage = metric === 'grossMarginPct';
  const selected = ordered.find((quarter) => quarter.periodEnd === selectedPeriodEnd);
  const latestCurrency = ordered.reduce<string | null>((prior, quarter) => (
    (numberOf(quarter, metric) === null ? null : currencyOf(quarter)) ?? prior
  ), null);
  const chosenCurrency = percentage ? null : (selected && currencyOf(selected))
    ?? latestCurrency;
  const chosenBasis = (selected ?? ordered.at(-1))?.accountingBasis ?? null;
  const moneyFormat = (unit: string | null) => new Intl.NumberFormat(earnings.locale, {
    ...(unit ? { style: 'currency', currency: unit } : {}),
    notation: 'compact', maximumFractionDigits: 2,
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
        <div aria-hidden="true" className="relative h-24 w-10 shrink-0 text-right text-[9px] tabular-nums text-secondary-text">
          {max > 0 && zero >= 12 ? <span className="absolute right-0 top-0 whitespace-nowrap">{amount(max, null)}</span> : null}
          <span className="absolute right-0 -translate-y-1/2" style={{ top: `${zero}%` }}>0</span>
          {min < 0 && zero <= 88 ? <span className="absolute bottom-0 right-0 whitespace-nowrap">{amount(min, null)}</span> : null}
        </div>
        <div role="group" aria-label={copy.quarters} className="relative grid min-w-0 flex-1"
          style={{ gridTemplateColumns: `repeat(${points.length}, minmax(0, 1fr))` }}>
          <span aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-0 h-24">
            <span className="absolute inset-x-0 border-t border-secondary-text/60" style={{ top: `${zero}%` }} />
          </span>
          {points.map(({ quarter, raw, currency, value, preliminary, releaseSource, gap }) => {
            const isSelected = quarter.periodEnd === selectedPeriodEnd;
            const direction = value === null ? 'missing' : value < 0 ? 'down' : value > 0 ? 'up' : 'zero';
            const edge = value === null ? zero : y(value);
            return (
              <button key={quarter.periodEnd} type="button" aria-pressed={isSelected}
                aria-label={`${earnings.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)} · ${quarter.periodEnd} · ${describe(raw, currency)}${releaseSource ? ` · ${preliminary ? earnings.preliminary : earnings.supplemented}` : ''}`}
                onClick={() => onSelectQuarter(quarter.periodEnd)}
                className="group min-w-0 rounded-sm pb-0.5 focus-visible:z-10 focus-visible:outline-2 focus-visible:outline-primary"
                data-quarter={quarter.periodEnd}>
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
                <span aria-hidden="true" className={`mt-1 block whitespace-nowrap text-center text-[10px] leading-tight tabular-nums ${isSelected ? 'font-bold text-primary' : 'text-secondary-text'}`}>
                  {String(quarter.fiscalYear).slice(-2)}<br />Q{quarter.fiscalQuarter}
                </span>
              </button>
            );
          })}
        </div>
      </div>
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
    </section>
  );
}
