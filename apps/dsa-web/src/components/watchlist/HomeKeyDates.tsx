import { ArrowUpRight, ChevronDown } from 'lucide-react';
import { useId, useState } from 'react';
import type { HomeEventStatus, HomeKeyDateEvent } from '../../api/homeAttention';
import type { HomeAttentionState } from '../../hooks/useHomeAttention';
import type { UiLanguage } from '../../i18n/uiText';
import { HOME_KEY_DATES_TEXT } from '../../locales/homeKeyDates';
import { dateOnlyLabel, safeHomeEventSource } from '../../utils/homeEventDisplay';
import { HomeEventFacts } from './HomeEventEvidence';
import styles from './HomeAttention.module.css';

const NEXT_LIMIT = 3;
const RECENT_LIMIT = 2;
const EASTERN = 'America/New_York';
const ET_DATE = new Intl.DateTimeFormat('en-CA', { year: 'numeric', month: '2-digit', day: '2-digit', timeZone: EASTERN });

function easternClock(event: HomeKeyDateEvent, locale: string) {
  if (event.timeOfDay !== 'exact' || !event.occurredAt || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(event.occurredAt)) return null;
  const instant = new Date(event.occurredAt);
  if (!Number.isFinite(instant.getTime())) return null;
  const localDay = ET_DATE.format(instant);
  if (localDay !== event.date && localDay !== event.dateEnd) return null;
  return new Intl.DateTimeFormat(locale, { hour: 'numeric', minute: 'numeric', timeZone: EASTERN }).format(instant);
}

function distinctKeyDates(items: HomeKeyDateEvent[]) {
  const distinct = new Map<string, HomeKeyDateEvent>();
  for (const item of items) {
    if (!distinct.has(item.id) && item.title?.trim() && /^\d{4}-\d{2}-\d{2}$/.test(item.date)) distinct.set(item.id, item);
  }
  return [...distinct.values()];
}

function KeyDateRow({ item, language, upcoming }: { item: HomeKeyDateEvent; language: UiLanguage; upcoming: boolean }) {
  const copy = HOME_KEY_DATES_TEXT[language];
  if (!Object.hasOwn(copy.factKinds, item.kind)) return null;
  const provider = Object.hasOwn(copy.provider, item.source) ? copy.provider[item.source as keyof typeof copy.provider] : copy.metricSource;
  const href = safeHomeEventSource(item.sourceUrl, item.source);
  const clock = easternClock(item, language === 'zh' ? 'zh-CN' : 'en-US');
  const marketTime = Object.hasOwn(copy.timeOfDay, item.timeOfDay) ? copy.timeOfDay[item.timeOfDay as keyof typeof copy.timeOfDay] : null;
  const scope = item.scope === 'holding' ? copy.holding : item.scope === 'watchlist' ? copy.watchlist : null;

  return (
    <li>
      <div className={styles.keyDateRow}>
        <div className={styles.keyDateWhen}>
          <div aria-label={copy.et}><time dateTime={item.date}>{dateOnlyLabel(item.date, language)}</time>{item.dateEnd && item.dateEnd > item.date ? (
            <>–<time dateTime={item.dateEnd}>{dateOnlyLabel(item.dateEnd, language)}</time></>
          ) : null}</div>
          {clock ? <time dateTime={item.occurredAt ?? undefined}>{clock} {copy.et}</time>
            : item.kind === 'issuer_hearing' || item.kind === 'earnings' ? <span>{marketTime ?? copy.timeUnknown}</span> : null}
        </div>
        <div className={styles.keyDateIdentity}>
          <strong>{item.title}</strong>
          <span className={styles.evidence}>
            <span>{copy.factKinds[item.kind]}</span>
            {item.stockCode ? <strong>{item.stockCode}</strong> : null}
            {scope ? <span>{scope}</span> : null}
            {item.status === 'tentative' ? <span>{copy.tentative}</span> : null}
            {item.status === 'requested' ? <span>{copy.requested}</span> : null}
            {item.kind === 'issuer_hearing' && item.details?.closed === true ? <span>{copy.closed}</span> : null}
            {item.details?.stale === true ? <span>{copy.stale}</span> : null}
          </span>
        </div>
        {href ? <a className={styles.keyDateSource} href={href} target="_blank" rel="noopener noreferrer">
          {provider}<ArrowUpRight size={14} aria-hidden="true" />
        </a> : null}
      </div>
      <HomeEventFacts evidence={item} details={item.details} kind={item.kind} language={language} source={item.source} stockCode={item.stockCode}
        upcoming={upcoming} estimatedDate={item.status === 'tentative' && item.kind === 'earnings'} />
    </li>
  );
}

function DateRows({ items, status, start, end, limit, upcoming, hasPending, language, headingAs: Heading }: {
  items: HomeKeyDateEvent[];
  status: HomeEventStatus;
  start?: string | null;
  end?: string | null;
  limit: number;
  upcoming: boolean;
  hasPending: boolean;
  language: UiLanguage;
  headingAs: 'h3' | 'h4';
}) {
  const copy = HOME_KEY_DATES_TEXT[language];
  const dates = distinctKeyDates(items);
  const [expanded, setExpanded] = useState(false);
  const listId = useId();
  const heading = useId();
  const visible = expanded ? dates : dates.slice(0, limit);
  const message = status === 'unavailable' ? copy.unavailable : status === 'partial' ? copy.partial : !dates.length ? copy.empty : null;
  return (
    <section className={styles.keyDateRange} aria-labelledby={heading}>
      <header className={styles.header}>
        <Heading id={heading}>{upcoming ? copy.upcoming : copy.recent}</Heading>
        {start && end ? <span className={styles.weekRange}>
          <time dateTime={start}>{dateOnlyLabel(start, language)}</time>–<time dateTime={end}>{dateOnlyLabel(end, language)}</time><span>{copy.et}</span>
        </span> : null}
      </header>
      {visible.length ? <ul className={styles.events} id={listId}>
        {visible.map((item) => <KeyDateRow key={item.id} item={item} language={language} upcoming={upcoming} />)}
      </ul> : null}
      {dates.length > limit ? <button type="button" className={styles.more} aria-controls={listId} aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? copy.showLess : copy.showMore(dates.length - limit)}
      </button> : null}
      {message && (!hasPending || dates.length > 0) ? <p className={styles.status}>{message}</p> : null}
    </section>
  );
}

export function HomeKeyDates({ state, language, headingAs: Heading = 'h2' }: {
  state: HomeAttentionState;
  language: UiLanguage;
  headingAs?: 'h2' | 'h3';
}) {
  const copy = HOME_KEY_DATES_TEXT[language];
  const heading = useId();
  const { snapshot, hasError, canRecheckPending, refresh } = state;
  const section = snapshot?.keyDates;
  if (snapshot && !section) return null;

  const coverage = section?.coverage ?? [];
  const pending = coverage.some(({ refreshPending }) => refreshPending);
  const retryable = hasError || (pending ? canRecheckPending : coverage.some(({ reason }) => [
    'source_error', 'source_unavailable', 'provider_unavailable', 'stale_source',
  ].includes(reason ?? '')));
  return (
    <section className={styles.keyDates} aria-labelledby={heading} data-testid="home-key-dates">
      <header className={styles.header}><Heading id={heading}>{copy.title}</Heading></header>
      {section && hasError ? <p role="status" className={styles.status}>{copy.refreshFailed}</p> : null}
      {!section ? <p role="status" className={styles.status}>{hasError ? copy.unavailable : copy.loading}</p> : <>
        <div className={styles.keyDateLists}>
          <DateRows items={section.items} status={section.status} start={section.windowStart} end={section.windowEnd}
            limit={NEXT_LIMIT} upcoming hasPending={pending} language={language} headingAs={Heading === 'h3' ? 'h4' : 'h3'} />
          {section.recentItems ? <DateRows items={section.recentItems} status={section.recentStatus ?? section.status}
            start={section.recentWindowStart} end={section.recentWindowEnd}
            limit={RECENT_LIMIT} upcoming={false} hasPending={pending && section.recentStatus !== 'empty'} language={language}
            headingAs={Heading === 'h3' ? 'h4' : 'h3'} /> : null}
        </div>
        {pending && !hasError ? <p role="status" className={styles.status}>{canRecheckPending ? copy.stillPending : copy.pending}</p> : null}
      </>}
      {retryable ? <button type="button" className={styles.more} onClick={() => void refresh(true)}>{copy.retry}</button> : null}
      {coverage.length ? <details className={styles.coverage} data-testid="home-key-date-coverage">
        <summary>{copy.coverage}<ChevronDown size={14} aria-hidden="true" /></summary>
        <p className={styles.status}>{copy.coverageNotes}</p>
        <p className={styles.status}>{copy.coverageCadence}</p>
        <ul className={styles.keyDateCoverage}>{coverage.map(({ source, status, reason, refreshPending }) => {
          if (!Object.hasOwn(copy.coverageNames, source) || !Object.hasOwn(copy.coverageStatus, status)) return null;
          const why = reason && Object.hasOwn(copy.coverageReasons, reason) ? copy.coverageReasons[reason as keyof typeof copy.coverageReasons] : null;
          return <li key={source}>
            <strong>{copy.coverageNames[source as keyof typeof copy.coverageNames]}</strong>
            <span>{copy.coverageStatus[status]}{refreshPending ? ` · ${copy.coverageReasons.refresh_pending}` : why ? ` · ${why}` : ''}</span>
          </li>;
        })}</ul>
      </details> : null}
    </section>
  );
}
