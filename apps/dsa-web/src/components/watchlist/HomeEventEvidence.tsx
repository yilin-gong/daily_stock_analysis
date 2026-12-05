import type { HomeEventEvidence as Evidence, HomeEventFactDetails, HomeEventMetric, HomeKeyDateKind } from '../../api/homeAttention';
import type { UiLanguage } from '../../i18n/uiText';
import { HOME_KEY_DATES_TEXT } from '../../locales/homeKeyDates';
import { safeHomeEventSource } from '../../utils/homeEventDisplay';
import { ComparisonBadge, type ComparisonDirection } from '../common/ComparisonBadge';
import styles from './HomeAttention.module.css';

type EventCopy = (typeof HOME_KEY_DATES_TEXT)[UiLanguage];

function periodLabel(value: string, language: UiLanguage) {
  if (!/^\d{4}-\d{2}$/.test(value)) return value;
  const month = new Date(`${value}-01T12:00:00Z`);
  if (!Number.isFinite(month.getTime())) return value;
  return new Intl.DateTimeFormat(language === 'zh' ? 'zh-CN' : 'en-US', { year: 'numeric', month: 'short', timeZone: 'UTC' }).format(month);
}

function finite(value?: number | null): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function metricValue(metric: HomeEventMetric, value: number, formatter: Intl.NumberFormat, copy: EventCopy) {
  const formatted = formatter.format(value);
  const currency = /^[A-Z]{3}$/.test(metric.currency ?? '') ? metric.currency : null;
  switch (metric.unit) {
    case 'percent': return `${formatted}%`;
    case 'percentage_points': return `${formatted} ${copy.points}`;
    case 'jobs': return `${formatted} ${copy.jobs}`;
    case 'index': return `${formatted} ${copy.indices}`;
    case 'usd_per_share': return `${formatted} USD / ${copy.perShare}`;
    case 'usd': return `${formatted} USD`;
    case 'per_share': return `${formatted} ${currency ?? copy.currencyUnknown} / ${copy.perShare}`;
    case 'amount': return `${formatted} ${currency ?? copy.currencyUnknown}`;
    default: return `${formatted}${metric.unit ? ` ${metric.unit}` : ''}`;
  }
}

function metricLabel(metric: HomeEventMetric, copy: EventCopy) {
  if (metric.key === 'eps_consensus') return copy.metrics.eps;
  return Object.hasOwn(copy.metrics, metric.key) ? copy.metrics[metric.key as keyof EventCopy['metrics']] : metric.label?.trim();
}

function comparison(actual: number, reference: number, formatter: Intl.NumberFormat): ComparisonDirection | null {
  if (actual === reference) return 'equal';
  if (formatter.format(actual) === formatter.format(reference)) return null;
  return actual > reference ? 'above' : 'below';
}

function ExternalFactLink({ href, label }: { href: string | null; label: string }) {
  return href ? <a href={href} target="_blank" rel="noopener noreferrer">{label}</a> : null;
}

export function HomeEventFacts({ evidence, details, kind, language, source, stockCode, upcoming = false, estimatedDate = false }: {
  evidence: Evidence;
  details?: HomeEventFactDetails | null;
  kind: HomeKeyDateKind;
  language: UiLanguage;
  source: string;
  stockCode?: string | null;
  upcoming?: boolean;
  estimatedDate?: boolean;
}) {
  const copy = HOME_KEY_DATES_TEXT[language];
  const locale = language === 'zh' ? 'zh-CN' : 'en-US';
  const formatter = new Intl.NumberFormat(locale, { maximumFractionDigits: 6 });
  const metrics = (evidence.metrics ?? []).filter((item) => metricLabel(item, copy)
    && (finite(item.actual) || finite(item.previous) || finite(item.consensus)));
  const earnings = kind === 'earnings';
  const missing = earnings && upcoming ? [
    ...(metrics.some((metric) => ['eps', 'eps_consensus', 'earnings_per_share'].includes(metric.key) && finite(metric.consensus)) ? [] : [copy.metrics.eps]),
    ...(metrics.some((metric) => metric.key === 'revenue' && finite(metric.consensus)) ? [] : [copy.metrics.revenue]),
  ] : [];
  const noResult = evidence.resultStatus === 'awaiting_release' || evidence.resultStatus === 'unavailable';
  const releaseNote = noResult && kind === 'issuer_hearing' ? copy.hearingResultPending
    : evidence.resultStatus === 'awaiting_release' ? copy.resultPending : evidence.resultStatus === 'unavailable' ? copy.resultUnavailable : null;
  const nextRelease = details?.nextScheduledAt && /(?:Z|[+-]\d{2}:\d{2})$/i.test(details.nextScheduledAt) ? new Date(details.nextScheduledAt) : null;
  const nextSource = safeHomeEventSource(details?.nextSourceUrl, source);
  const nextReleaseText = nextRelease && Number.isFinite(nextRelease.getTime()) && nextSource
    ? new Intl.DateTimeFormat(locale, { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: 'numeric', timeZone: 'America/New_York' }).format(nextRelease)
    : null;
  const notes = [
    { label: copy.period, value: details?.referencePeriod ? periodLabel(details.referencePeriod, language) : null },
    { label: copy.fiscalPeriod, value: details?.fiscalPeriodEnd },
    { label: copy.committee, value: details?.committee },
    { label: copy.witness, value: details?.witness },
    { label: copy.topic, value: language === 'zh' ? details?.eventTopicZh || details?.eventTopic : details?.eventTopic },
  ].filter(({ value }) => value);
  const [what, impact] = copy.facts[kind];
  const chipExport = kind === 'issuer_hearing' && stockCode === 'NVDA'
    && /(export controls?|export licen[cs]|出口管制|出口许可|出口限制)/i.test(`${details?.eventTopic ?? ''} ${details?.eventTopicZh ?? ''}`);

  return (
    <div className={styles.eventFacts}>
      {releaseNote ? <p>{releaseNote}</p> : null}
      {metrics.length ? <ul className={styles.metrics}>
        {metrics.map((metric) => {
          const currentPeriod = metric.referencePeriod ? periodLabel(metric.referencePeriod, language) : null;
          const priorPeriod = metric.previousReferencePeriod ? periodLabel(metric.previousReferencePeriod, language) : null;
          const currentSource = safeHomeEventSource(metric.sourceUrl, source);
          const priorSource = safeHomeEventSource(metric.previousSourceUrl, source);
          const consensusSource = safeHomeEventSource(metric.consensusSourceUrl, source);
          // The API only pairs normalized values within one metric. A standalone EPS
          // forecast is kept separate from reported EPS when their basis differs.
          const actual = evidence.resultStatus === 'published' && metric.key !== 'eps_consensus' && metric.unit?.trim() ? metric.actual : null;
          const consensus = finite(actual) && finite(metric.consensus) ? comparison(actual, metric.consensus, formatter) : null;
          const previous = finite(actual) && finite(metric.previous) ? comparison(actual, metric.previous, formatter) : null;
          return (
            <li key={metric.key}>
              <div className={styles.metricTitle}><strong>{metricLabel(metric, copy)}</strong>{currentPeriod ? <span>{currentPeriod}</span> : null}</div>
              <dl className={styles.metricValues}>
                {finite(metric.actual) ? <div><dt>{copy.actual}</dt><dd>{metricValue(metric, metric.actual, formatter, copy)}</dd></div> : null}
                {finite(metric.consensus) ? <div><dt>{copy.consensus}</dt><dd>{metricValue(metric, metric.consensus, formatter, copy)}{metric.consensusCount && Number.isInteger(metric.consensusCount) && metric.consensusCount > 0 ? <small>{copy.analysts(metric.consensusCount)}</small> : null}</dd></div> : null}
                {finite(metric.previous) ? <div><dt>{copy.previous}{priorPeriod ? ` · ${priorPeriod}` : ''}</dt><dd>{metricValue(metric, metric.previous, formatter, copy)}</dd></div> : null}
              </dl>
              {consensus ? <ComparisonBadge direction={consensus} label={copy.comparedWithConsensus[consensus]} /> : null}
              {previous ? <ComparisonBadge direction={previous} label={copy.comparedWithPrevious[previous]} /> : null}
              {currentSource || priorSource || consensusSource ? <div className={styles.factLinks}>
                <ExternalFactLink href={currentSource} label={copy.metricSource} />
                {priorSource !== currentSource ? <ExternalFactLink href={priorSource} label={copy.previousSource} /> : null}
                {consensusSource !== currentSource ? <ExternalFactLink href={consensusSource} label={copy.consensusSource} /> : null}
              </div> : null}
            </li>
          );
        })}
      </ul> : null}
      {nextReleaseText && nextSource ? <p className={styles.factLinks}>{copy.nextRelease} <a href={nextSource} target="_blank" rel="noopener noreferrer"><time dateTime={details?.nextScheduledAt ?? undefined}>{nextReleaseText} {copy.et}</time></a></p> : null}
      {missing.length ? <p>{copy.missingEstimates(missing.join(language === 'zh' ? '、' : ' and '))}</p> : null}
      <details className={styles.factDisclosure}>
        <summary>{copy.details}</summary>
        <p>{what}</p>
        {notes.length ? <dl className={styles.factNotes}>{notes.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl> : null}
        <p>{impact}</p>
        {chipExport ? <p>{copy.chipExportImpact}</p> : null}
        {estimatedDate ? <p>{copy.estimatedDates}</p> : null}
        <ExternalFactLink href={safeHomeEventSource(details?.statementUrl, source)} label={copy.statement} />
      </details>
    </div>
  );
}
