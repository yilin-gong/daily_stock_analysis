import { ExternalLink } from 'lucide-react';
import type { EarningsAnalystEstimate, EarningsExpectation, EarningsExpectationMetric, EarningsQuarter } from '../../api/stockEarnings';
import type { ReportLanguage } from '../../types/analysis';
import { hourTimestamp, NEW_YORK } from '../../utils/stockTechnicalTime';
import { analystEstimateFor, formatEarningsSurprisePercent, matchesEarningsEstimate } from './quarterlyExpectationFormat';
import { EXPECTATION_TEXT } from './quarterlyExpectationText';
import { reportedMetricSources } from './stockEarningsSources';
import { STOCK_EARNINGS_TEXT } from './stockEarningsText';

type Outcome = EarningsExpectation['outcome'] | 'missing';
type DetailProps = { id: string; quarter: EarningsQuarter; metric: EarningsExpectationMetric; language: ReportLanguage };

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

function ReportedMetricLinks({ quarter, metric, language }: Omit<DetailProps, 'id'>) {
  const financialMetric = metric === 'eps' ? 'dilutedEps' : 'revenue';
  if (!Number.isFinite(quarter.metrics[financialMetric])) return null;
  const sources = reportedMetricSources(quarter, financialMetric);
  return sources.size ? <div data-reported-metric-sources={financialMetric} className="flex flex-wrap gap-x-2 text-[11px] text-secondary-text">
    {[...sources].map(([url, label]) => <a key={url} href={url} target="_blank" rel="noopener noreferrer"
      className="inline-flex min-h-8 items-center gap-1 break-words text-primary underline underline-offset-2 focus-visible:outline-2">
      {EXPECTATION_TEXT[language].reportedSource}{label ? ` · ${label}` : ''}<ExternalLink size={12} aria-hidden="true" />
    </a>)}
  </div> : null;
}

export function QuarterlyExpectationDetails({ id, quarter, metric, language }: DetailProps) {
  const copy = EXPECTATION_TEXT[language];
  const financial = STOCK_EARNINGS_TEXT[language];
  const observedAt = new Intl.DateTimeFormat(financial.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: NEW_YORK });
  const point = quarter.expectations?.[metric];
  const estimate = analystEstimateFor(quarter, metric);
  const sameEstimate = point && estimate && matchesEarningsEstimate(estimate, point);
  const companyActual = quarter.metrics[metric === 'eps' ? 'dilutedEps' : 'revenue'];
  const companyCurrency = /^[A-Z]{3}$/.test(quarter.currency ?? '') ? quarter.currency : null;
  const number = (value: number, signed: boolean, currency: string | null) => new Intl.NumberFormat(financial.locale, {
    ...(currency ? { style: 'currency', currency } : {}), notation: metric === 'revenue' ? 'compact' : 'standard',
    maximumFractionDigits: metric === 'eps' ? 4 : 3, signDisplay: signed ? 'exceptZero' : 'auto',
  }).format(value);
  const surprise = point && point.estimate !== 0 ? formatEarningsSurprisePercent(point.surprisePct, financial.locale) : null;
  const sourceDetails = (source: EarningsAnalystEstimate, perShare: boolean) => {
    const verifiedAt = hourTimestamp(source.knownBy);
    return <div className="flex flex-wrap items-center gap-x-2 text-[11px] leading-snug text-secondary-text">
      <span>{copy.basis[source.basis]} · {source.currency}{perShare ? ` · ${copy.perShare}` : ''}</span>
      <a className="inline-flex min-h-8 min-w-6 items-center gap-1 break-words text-primary underline underline-offset-2 focus-visible:outline-2"
        href={source.sourceUrl} target="_blank" rel="noopener noreferrer">
        {source.sourceLabel}<ExternalLink size={12} className="shrink-0" aria-hidden="true" />
      </a>
      {Number.isFinite(verifiedAt) ? <span>{copy.evidenceTime}{' '}
        <time dateTime={source.knownBy}>{observedAt.format(verifiedAt)} {financial.et}</time>
      </span> : null}
    </div>;
  };
  return (
    <section id={id} aria-labelledby={`${id}-heading`} data-testid="stock-earnings-expectations-detail"
      data-inspected-quarter={quarter.periodEnd} className="mt-2 min-w-0 space-y-2 rounded-lg border border-subtle px-2 py-2 sm:px-3">
      <h4 id={`${id}-heading`} className="text-sm font-semibold text-foreground">
        {copy.title} · {financial.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)}{' '}
        <time dateTime={quarter.periodEnd} className="text-xs font-normal text-secondary-text">{quarter.periodEnd}</time>
      </h4>
        <div data-expectation-detail-metric={metric} className="min-w-0 rounded-md bg-secondary/35 px-2 py-1.5 text-xs">
          <strong className="font-semibold text-foreground">{copy.metrics[metric]}</strong>
          <dl className="my-1 grid grid-cols-2 gap-1 tabular-nums">
            <div className="min-w-0" data-earnings-detail-series="actual">
              <dt className="text-secondary-text">{copy.companyActual}</dt>
              <dd className="font-semibold text-foreground [overflow-wrap:anywhere]">
                {typeof companyActual === 'number' && Number.isFinite(companyActual) ? number(companyActual, false, companyCurrency) : copy.companyActualMissing(copy.metrics[metric])}
              </dd>
              {quarter.accountingBasis ? <dd className="text-[11px] text-secondary-text">{financial.accounting[quarter.accountingBasis]}</dd> : null}
            </div>
            <div className="min-w-0" data-earnings-detail-series="estimate">
              <dt className="text-secondary-text">{copy.estimate}</dt>
              <dd className="font-semibold text-foreground [overflow-wrap:anywhere]">
                {estimate ? number(estimate.estimate, false, estimate.currency) : copy.chartMissing}
              </dd>
            </div>
          </dl>
          <ReportedMetricLinks quarter={quarter} metric={metric} language={language} />
          {estimate ? sourceDetails(estimate, metric === 'eps') : null}
          {estimate && !sameEstimate ? <p className="text-secondary-text">{point ? copy.separateComparison : copy.noComparableActual}</p> : null}
          {point ? <div data-earnings-comparison className="mt-1 border-t border-subtle pt-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-secondary-text">{copy.pairedResult}</span>
              <ExpectationMark outcome={point.outcome} /><span className="font-medium text-foreground">{copy.outcomes[point.outcome]}</span>
              {surprise ? <span className="font-semibold tabular-nums text-foreground">{surprise}</span> : null}
            </div>
            <dl className={`my-1 grid gap-1 tabular-nums ${sameEstimate ? 'grid-cols-2' : 'grid-cols-3'}`}>
              {([{ label: copy.actual, value: point.actual }, { label: copy.delta, value: point.delta, signed: true },
                ...(sameEstimate ? [] : [{ label: copy.compareEstimate, value: point.estimate }])]).map(({ label, value, signed }) => (
                <div key={label} className="min-w-0">
                  <dt className="text-secondary-text">{label}</dt>
                  <dd className="font-semibold text-foreground [overflow-wrap:anywhere]">{number(value, Boolean(signed), point.currency)}</dd>
                </div>
              ))}
            </dl>
            {sameEstimate ? <span className="text-[11px] text-secondary-text">{copy.basis[point.basis]}</span> : sourceDetails(point, metric === 'eps')}
            {point.actualSourceUrl && point.actualSourceUrl !== point.sourceUrl ? <a href={point.actualSourceUrl} target="_blank" rel="noopener noreferrer"
              className="ml-2 inline-flex min-h-8 items-center gap-1 text-[11px] text-primary underline underline-offset-2 focus-visible:outline-2">
              {copy.companySource}<ExternalLink size={12} aria-hidden="true" />
            </a> : null}
          </div> : !estimate ? <p className="text-secondary-text">{copy.outcomes.missing}</p> : null}
        </div>
      {point ? <p className="text-[11px] leading-relaxed text-secondary-text">{copy.help}</p> : null}
    </section>
  );
}

export function QuarterlyEarningsGuidanceDetails({ id, quarter, metric, language }: DetailProps) {
  const copy = EXPECTATION_TEXT[language];
  const financial = STOCK_EARNINGS_TEXT[language];
  const target = quarter.issuerGuidance?.[metric];
  const outlooks = target ? [] : quarter.issuerGuidanceNotes ?? [];
  const actual = quarter.metrics[metric === 'eps' ? 'dilutedEps' : 'revenue'];
  const known = hourTimestamp(target?.knownBy);
  const actualKnown = hourTimestamp(target?.actualKnownBy);
  const clock = new Intl.DateTimeFormat(financial.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: NEW_YORK });
  const amount = (value: number, currency: string | null, perShare = metric === 'eps') => new Intl.NumberFormat(financial.locale, {
    ...(currency && /^[A-Z]{3}$/.test(currency) ? { style: 'currency', currency } : {}),
    notation: perShare ? 'standard' : 'compact', maximumFractionDigits: perShare ? 4 : 3,
  }).format(value);
  const compareActual = typeof target?.actual === 'number' ? target.actual : null;
  const bounds = target ? (target.low === target.high ? amount(target.low, target.currency)
    : `${amount(target.low, target.currency)} – ${amount(target.high, target.currency)}`) : copy.quarterlyGuidanceMissing(copy.metrics[metric]);
  return <section id={id} aria-labelledby={`${id}-heading`} data-testid="stock-earnings-guidance-detail"
    data-inspected-quarter={quarter.periodEnd} className="mt-2 min-w-0 space-y-1 rounded-lg border border-subtle px-2.5 py-2 text-xs">
    <h4 id={`${id}-heading`} className="text-sm font-semibold text-foreground">
      {copy.guidance} · {copy.metrics[metric]} · {financial.fiscal(quarter.fiscalYear, quarter.fiscalQuarter)}
    </h4>
    <time dateTime={quarter.periodEnd} className="text-secondary-text">{quarter.periodEnd}</time>
    <dl className="grid grid-cols-2 gap-x-2 gap-y-1 text-secondary-text sm:grid-cols-3">
      <div className="min-w-0"><dt>{copy.companyActual}</dt><dd className="font-semibold text-foreground [overflow-wrap:anywhere]">
        {typeof actual === 'number' && Number.isFinite(actual) ? amount(actual, quarter.currency) : copy.companyActualMissing(copy.metrics[metric])}
      </dd>{quarter.accountingBasis && Number.isFinite(actual) ? <dd className="text-[11px] text-secondary-text">
        {financial.accounting[quarter.accountingBasis]}
      </dd> : null}</div>
      <div className="min-w-0"><dt>{copy.guidance}</dt><dd className="font-semibold text-foreground [overflow-wrap:anywhere]">{bounds}</dd></div>
      {target ? <div className="min-w-0"><dt>{copy.actual}</dt><dd className="font-semibold text-foreground [overflow-wrap:anywhere]">
        {compareActual !== null ? amount(compareActual, target.currency) : copy.guidanceNoResult}
      </dd></div> : null}
    </dl>
    <ReportedMetricLinks quarter={quarter} metric={metric} language={language} />
    {target ? <div className="flex flex-wrap items-center gap-x-2 text-[11px] leading-snug text-secondary-text">
      <span>{copy.basis[target.basis]} · {target.currency}{metric === 'eps' ? ` · ${copy.perShare}` : ''}</span>
      {compareActual !== null ? <strong className="font-semibold text-foreground">
        {target.outcome ? copy.guidanceOutcomes[target.outcome] : copy.guidanceNoVerdict}
      </strong> : null}
      <a href={target.sourceUrl} target="_blank" rel="noopener noreferrer"
        className="inline-flex min-h-8 items-center gap-1 break-words text-primary underline underline-offset-2 focus-visible:outline-2">
        {target.sourceLabel}<ExternalLink size={12} aria-hidden="true" />
      </a>
      {Number.isFinite(known) ? <span>{copy.guidanceAsOf}{' '}<time dateTime={target.knownBy}>{clock.format(known)} {financial.et}</time></span> : null}
      {compareActual !== null && target.actualSourceUrl ? <a href={target.actualSourceUrl} target="_blank" rel="noopener noreferrer"
        className="inline-flex min-h-8 items-center gap-1 text-primary underline underline-offset-2 focus-visible:outline-2">
        {copy.companySource}<ExternalLink size={12} aria-hidden="true" />
      </a> : null}
      {compareActual !== null && Number.isFinite(actualKnown) ? <span>{copy.evidenceTime}{' '}
        <time dateTime={target.actualKnownBy ?? undefined}>{clock.format(actualKnown)} {financial.et}</time>
      </span> : null}
    </div> : null}
    {outlooks.length ? <aside data-testid="stock-earnings-guidance-notes" className="mt-2 border-t border-subtle pt-1 text-[11px] leading-snug text-secondary-text">
      <p>{copy.outlookScope}</p>
      <ul className="mt-1 space-y-1">
        {outlooks.map((outlook) => {
          const low = amount(outlook.low, outlook.currency, false);
          const range = outlook.low === outlook.high ? low : `${low} – ${amount(outlook.high, outlook.currency, false)}`;
          const observed = hourTimestamp(outlook.knownBy);
          return <li key={`${outlook.metric}-${outlook.targetYear}-${outlook.sourceUrl}`} className="flex flex-wrap items-center gap-x-2">
            <strong className="font-medium tabular-nums text-foreground">{copy.outlookLabel[outlook.metric](outlook.targetYear)} · {range} {outlook.currency}</strong>
            <a href={outlook.sourceUrl} target="_blank" rel="noopener noreferrer"
              className="inline-flex min-h-8 items-center gap-1 break-words text-primary underline underline-offset-2 focus-visible:outline-2">
              {outlook.sourceLabel}<ExternalLink size={12} aria-hidden="true" />
            </a>
            {Number.isFinite(observed) ? <time dateTime={outlook.knownBy}>{clock.format(observed)} {financial.et}</time> : null}
          </li>;
        })}
      </ul>
    </aside> : null}
  </section>;
}
