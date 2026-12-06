import { ExternalLink } from 'lucide-react';
import { EARNINGS_EXPECTATION_METRICS, type EarningsExpectation, type EarningsQuarter } from '../../api/stockEarnings';
import type { ReportLanguage } from '../../types/analysis';
import { hourTimestamp, NEW_YORK } from '../../utils/stockTechnicalTime';
import { EXPECTATION_TEXT } from './quarterlyExpectationText';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

type Outcome = EarningsExpectation['outcome'] | 'missing';

const MARKS = {
  beat: ['↑', 'border-success/35 bg-success/10 text-foreground'],
  miss: ['↓', 'border-danger/35 bg-danger/10 text-[hsl(var(--color-danger-alert-text))]'],
  met: ['=', 'border-primary/35 bg-primary/10 text-foreground'],
  missing: ['—', 'border-transparent text-secondary-text'],
} as const;

export function ExpectationMark({ outcome }: { outcome: Outcome }) {
  const [symbol, tone] = MARKS[outcome];
  return <span aria-hidden="true" className={`inline-grid size-5 shrink-0 place-items-center rounded border text-xs font-semibold leading-none ${tone}`}>
    {symbol}
  </span>;
}

export function QuarterlyExpectationDetails({ id, quarter, language }: { id: string; quarter: EarningsQuarter; language: ReportLanguage }) {
  const copy = EXPECTATION_TEXT[language];
  const financial = STOCK_EARNINGS_TEXT[language];
  const observedAt = new Intl.DateTimeFormat(financial.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: NEW_YORK });
  const hasComparison = EARNINGS_EXPECTATION_METRICS.some((metric) => quarter.expectations?.[metric]);
  return (
    <section id={id} aria-labelledby={`${id}-heading`} data-testid="stock-earnings-expectations-detail"
      data-inspected-quarter={quarter.periodEnd} className="mt-2 min-w-0 space-y-2 rounded-lg border border-subtle px-2 py-2 sm:px-3">
      <h4 id={`${id}-heading`} className="text-sm font-semibold text-foreground">
        {copy.title} · {financial.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)}{' '}
        <time dateTime={quarter.periodEnd} className="text-xs font-normal text-secondary-text">{quarter.periodEnd}</time>
      </h4>
      <div className="grid min-w-0 gap-2 sm:grid-cols-2">{EARNINGS_EXPECTATION_METRICS.map((metric) => {
        const point = quarter.expectations?.[metric];
        const outcome = point?.outcome ?? 'missing';
        const verifiedAt = hourTimestamp(point?.knownBy);
        const number = (value: number, signed: boolean, currency: string) => new Intl.NumberFormat(financial.locale, {
          style: 'currency', currency, notation: metric === 'revenue' ? 'compact' : 'standard',
          maximumFractionDigits: metric === 'eps' ? 4 : 3, signDisplay: signed ? 'exceptZero' : 'auto',
        }).format(value);
        const surprise = point && point.estimate !== 0 && point.surprisePct !== null && Number.isFinite(point.surprisePct)
          ? new Intl.NumberFormat(financial.locale, { style: 'percent', maximumFractionDigits: 1, signDisplay: 'exceptZero' }).format(point.surprisePct / 100)
          : null;
        return <div key={metric} data-expectation-detail-metric={metric} className="min-w-0 rounded-md bg-secondary/35 px-2 py-1.5">
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <strong className="font-semibold text-foreground">{copy.metrics[metric]}</strong>
            <ExpectationMark outcome={outcome} /><span className="text-secondary-text">{copy.outcomes[outcome]}</span>
            {surprise ? <span className="font-semibold tabular-nums text-foreground">{surprise}</span> : null}
          </div>
          {point ? <>
            <dl className="my-1 grid grid-cols-3 gap-1 text-xs tabular-nums">
              {([{ label: copy.actual, value: point.actual }, { label: copy.estimate, value: point.estimate },
                { label: copy.delta, value: point.delta, signed: true }]).map(({ label, value, signed }) => (
                <div key={label} className="min-w-0">
                  <dt className="text-secondary-text">{label}</dt>
                  <dd className="font-semibold text-foreground [overflow-wrap:anywhere]">{number(value, Boolean(signed), point.currency)}</dd>
                </div>
              ))}
            </dl>
            <div className="flex flex-wrap items-center gap-x-2 text-[11px] leading-snug text-secondary-text">
              <span>{copy.basis[point.basis]} · {point.currency}{metric === 'eps' ? ` · ${copy.perShare}` : ''}</span>
              <a className="inline-flex min-h-8 min-w-6 items-center gap-1 break-words text-primary underline underline-offset-2 focus-visible:outline-2"
                href={point.sourceUrl} target="_blank" rel="noopener noreferrer">
                {point.sourceLabel}<ExternalLink size={12} className="shrink-0" aria-hidden="true" />
              </a>
              {Number.isFinite(verifiedAt) ? <span>{copy.evidenceTime}{' '}
                <time dateTime={point.knownBy}>{observedAt.format(verifiedAt)} {financial.et}</time>
              </span> : null}
            </div>
          </> : null}
        </div>;
      })}</div>
      {hasComparison ? <p className="text-[11px] leading-relaxed text-secondary-text">{copy.help}</p> : null}
    </section>
  );
}
