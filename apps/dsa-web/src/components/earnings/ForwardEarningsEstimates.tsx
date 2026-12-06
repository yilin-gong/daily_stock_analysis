import { useId } from 'react';
import { ExternalLink } from 'lucide-react';
import { EARNINGS_EXPECTATION_METRICS, EARNINGS_REVISION_WINDOWS, type EarningsForwardQuarter } from '../../api/stockEarnings';
import type { ReportLanguage } from '../../types/analysis';
import { hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { EXPECTATION_TEXT } from './quarterlyExpectationText';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

const TEXT = {
  zh: {
    title: '未来财季预估', scope: '这些财季尚未取得公司实绩。各项数值为分析师预测。',
    periodEnd: '财季期末', providerPeriodEnd: '数据源标注的期末', expectedDate: '预计披露日',
    analysts: (count: number) => `${count} 位分析师`, verifiedAt: '核实于',
    range: '预估区间', revisions: (days: string, up: number, down: number) => `${days} 天内上调 ${up}、下调 ${down}`,
    pending: '正在核对未来财季预估。', unavailable: '暂无法读取未来财季预估。', empty: '暂无可核实的未来财季分析师预估。',
  },
  en: {
    title: 'Upcoming fiscal-quarter estimates', scope: 'Company-reported results have not been verified for these quarters. Figures are analyst forecasts.',
    periodEnd: 'Fiscal period end', providerPeriodEnd: 'Provider-listed period end', expectedDate: 'Estimated report date',
    analysts: (count: number) => `${count} ${count === 1 ? 'analyst' : 'analysts'}`, verifiedAt: 'Checked at',
    range: 'Estimate range', revisions: (days: string, up: number, down: number) => `${days} days: ${up} up, ${down} down`,
    pending: 'Checking upcoming fiscal-quarter estimates.', unavailable: 'Unable to load upcoming fiscal-quarter estimates.', empty: 'No verified upcoming analyst estimates are available.',
  },
  ko: {
    title: '향후 회계 분기 예상치', scope: '아직 기업 실적을 확인하지 못한 분기입니다. 수치는 애널리스트 예상치입니다.',
    periodEnd: '회계 분기 말', providerPeriodEnd: '제공처 표기 분기 말', expectedDate: '예상 발표일',
    analysts: (count: number) => `애널리스트 ${count}명`, verifiedAt: '확인 시각',
    range: '예상치 범위', revisions: (days: string, up: number, down: number) => `${days}일 상향 ${up}건, 하향 ${down}건`,
    pending: '향후 회계 분기 예상치를 확인하고 있습니다.', unavailable: '향후 회계 분기 예상치를 불러올 수 없습니다.', empty: '확인된 향후 분기 애널리스트 예상치가 없습니다.',
  },
} as const;

export function ForwardEarningsEstimates({ quarters, pending, error, language, retry }: {
  quarters: EarningsForwardQuarter[]; pending: boolean; error: boolean; language: ReportLanguage; retry?: () => void;
}) {
  const heading = useId();
  const copy = TEXT[language];
  const earnings = STOCK_EARNINGS_TEXT[language];
  const estimates = EXPECTATION_TEXT[language];
  const date = new Intl.DateTimeFormat(earnings.locale, { dateStyle: 'medium', timeZone: 'UTC' });
  const stamp = new Intl.DateTimeFormat(earnings.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: NEW_YORK });
  return <section aria-labelledby={heading} data-testid="stock-earnings-forward-estimates" className="mt-3 min-w-0 space-y-2 rounded-lg border border-subtle px-2.5 py-2 sm:px-3">
    <h4 id={heading} className="text-sm font-semibold text-foreground">{copy.title}</h4>
    {quarters.length ? <>
      <p className="text-xs text-secondary-text">{copy.scope}</p>
      <ul className="grid gap-2 md:grid-cols-2">
        {quarters.map((quarter) => <li key={quarter.periodEnd} data-forward-quarter={quarter.periodEnd} className="min-w-0 rounded-md bg-secondary/35 px-2 py-1.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-secondary-text">
            {quarter.fiscalYear && quarter.fiscalQuarter ? <strong className="text-xs font-semibold text-foreground">
              {earnings.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)}
            </strong> : null}
            <span>{quarter.periodEndBasis === 'verified' ? copy.periodEnd : copy.providerPeriodEnd}{' '}
              <time dateTime={quarter.periodEnd}>{date.format(sessionTimestamp(quarter.periodEnd))}</time>
            </span>
            {quarter.expectedReportDate ? <span>{copy.expectedDate}{' '}
              <time dateTime={quarter.expectedReportDate}>{date.format(sessionTimestamp(quarter.expectedReportDate))}</time>
            </span> : null}
          </div>
          <dl className="mt-1 grid grid-cols-2 gap-2">
            {EARNINGS_EXPECTATION_METRICS.map((metric) => {
              const value = quarter.estimates[metric];
              const format = value ? new Intl.NumberFormat(earnings.locale, {
                style: 'currency', currency: value.currency, notation: metric === 'revenue' ? 'compact' : 'standard',
                maximumFractionDigits: metric === 'eps' ? 4 : 3,
              }) : null;
              return <div key={metric} data-forward-metric={metric} className="min-w-0 text-xs text-secondary-text">
                <dt>{estimates.metrics[metric]}</dt>
                <dd className="font-semibold tabular-nums text-foreground [overflow-wrap:anywhere]">
                  {value && format ? format.format(value.estimate) : estimates.chartMissing}
                </dd>
                {value && format ? <dd className="text-[11px] leading-snug">
                  <span>{estimates.basis[value.basis]} · {value.currency}{metric === 'eps' ? ` · ${estimates.perShare}` : ''}</span>
                  {value.analystCount ? <span className="block">{copy.analysts(value.analystCount)}</span> : null}
                  {value.estimateLow != null && value.estimateHigh != null ? <span data-estimate-range className="block tabular-nums">
                    {copy.range} {format.format(value.estimateLow)} – {format.format(value.estimateHigh)}
                  </span> : null}
                  {metric === 'eps' ? EARNINGS_REVISION_WINDOWS.map((days) => {
                    const counts = value.revisionCounts?.[days];
                    return counts ? <span key={days} data-revision-window={days} className="block tabular-nums">
                      {copy.revisions(days, counts.up, counts.down)}
                    </span> : null;
                  }) : null}
                  <a href={value.sourceUrl} target="_blank" rel="noopener noreferrer"
                    className="flex min-h-8 w-fit max-w-full items-center gap-1 break-words text-primary underline underline-offset-2 focus-visible:outline-2">
                    {value.sourceLabel}<ExternalLink size={12} className="shrink-0" aria-hidden="true" />
                  </a>
                  <span>{copy.verifiedAt}{' '}
                    <time dateTime={value.knownBy}>{stamp.format(hourTimestamp(value.knownBy))} {earnings.et}</time>
                  </span>
                </dd> : null}
              </div>;
            })}
          </dl>
        </li>)}
      </ul>
    </> : null}
    {pending || error || !quarters.length ? <div className="flex flex-wrap items-center justify-between gap-x-2 text-xs text-secondary-text">
      <p role={error ? 'alert' : pending ? 'status' : undefined}>{error ? copy.unavailable : pending ? copy.pending : copy.empty}</p>
      {retry ? <button type="button" className="min-h-9 rounded-md px-2 font-medium text-primary focus-visible:outline-2 focus-visible:outline-primary"
        onClick={retry}>{earnings.retry}</button> : null}
    </div> : null}
  </section>;
}
