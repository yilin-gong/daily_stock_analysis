import { ArrowUpRight } from 'lucide-react';
import { useId } from 'react';
import { REPORT_REVIEW_CONTINUITY_TEXT } from '../../locales/reportReviewContinuity';
import type {
  MarketReviewHistoryMove, ReportLanguage, ReportReviewContinuity, ReportReviewMarketBackground, ReportReviewMarketSource,
  ReportReviewPreviousMarket, ReportReviewPreviousStock,
} from '../../types/analysis';
import { areStockCodesEquivalent } from '../../utils/stockCode';
import { easternSessionDate, hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Card } from '../common';
import { safeSource } from '../earnings/stockEarningsSources';

type Copy = (typeof REPORT_REVIEW_CONTINUITY_TEXT)[ReportLanguage];
type Archive = ReportReviewPreviousStock | ReportReviewPreviousMarket;
type MarketEvidence = ReportReviewMarketSource & { href: string };
const LOCALES = { zh: 'zh-CN', en: 'en-US', ko: 'ko-KR' } as const;

function publicLink(url: string): string | null {
  const href = safeSource(url);
  if (!href) return null;
  const { hostname } = new URL(href);
  return /\.[a-z]{2,}$/i.test(hostname) && !/\.(?:local|internal|localhost|test|invalid)$/i.test(hostname) ? href : null;
}

function validDate(value?: string | null) {
  return Number.isFinite(sessionTimestamp(value)) ? value : null;
}

function dateDisplay(value: string | undefined | null, language: ReportLanguage, seconds = false) {
  const instant = hourTimestamp(value);
  if (Number.isFinite(instant)) {
    return `${new Intl.DateTimeFormat(LOCALES[language], {
      timeZone: NEW_YORK, year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
      second: seconds ? '2-digit' : undefined,
    }).format(instant)} ${REPORT_REVIEW_CONTINUITY_TEXT[language].savedZone}`;
  }
  return validDate(value);
}

function uniqueText(value?: string | null) {
  return value?.trim().replace(/\s+/g, ' ').toLowerCase() || '';
}

function archiveLabel(archive: Archive, language: ReportLanguage) {
  const copy = REPORT_REVIEW_CONTINUITY_TEXT[language];
  const session = validDate(archive.sessionDate);
  const saved = dateDisplay(archive.createdAt, language);
  return <p className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs text-secondary-text">
    {session && <span>{copy.session} <time dateTime={session}>{session}</time></span>}
    {saved && <span>{copy.saved} <time dateTime={archive.createdAt}>{saved}</time></span>}
  </p>;
}

function regionLabel(region: string | null | undefined, copy: Copy) {
  return region?.split(',').map((part) => part.trim().toLowerCase())
    .filter((key): key is keyof Copy['regions'] => Object.hasOwn(copy.regions, key))
    .map((key) => copy.regions[key]).join(' · ');
}

function ReportArchiveLink({ archive, label }: { archive: Archive; label: string }) {
  return <a href={`?report=${archive.recordId}`} className="inline-flex min-h-9 items-center rounded text-xs font-semibold text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary">{label}</a>;
}

function HistoricalNote({ archive, summary, language }: { archive: ReportReviewPreviousStock; summary: string; language: ReportLanguage }) {
  const copy = REPORT_REVIEW_CONTINUITY_TEXT[language];
  const action = archive.actionLabel?.trim() || archive.operationAdvice?.trim();
  return <li className="min-w-0 space-y-1">
    {archiveLabel(archive, language)}
    {summary && <p className="break-words text-sm leading-5 text-foreground">{summary}</p>}
    {action && uniqueText(action) !== uniqueText(summary) && <p className="break-words text-xs leading-5 text-secondary-text">{copy.priorView} · {action}</p>}
    <ReportArchiveLink archive={archive} label={copy.openReport} />
  </li>;
}

function selectEvidence(background: ReportReviewMarketBackground, cutoff: number, seenUrls: Set<string>): MarketEvidence[] {
  const sources = background.catalysts ?? [];
  // Put attributed evidence before contextual links, without changing either category.
  return ['reported_explanation', 'context'].flatMap((kind) => sources.flatMap((source) => {
    if (source.relationship !== kind || !source.title?.trim() || !source.publisher?.trim()) return [];
    const href = publicLink(source.url);
    const published = hourTimestamp(source.publishedAt);
    const updated = source.updatedAt ? hourTimestamp(source.updatedAt) : published;
    if (!href || !Number.isFinite(published) || !Number.isFinite(updated) || updated < published || updated > cutoff) return [];
    const unique = href.split('#', 1)[0];
    if (seenUrls.has(unique)) return [];
    seenUrls.add(unique);
    return [{ ...source, href }];
  }));
}

function verifiedMoves(moves: MarketReviewHistoryMove[] | undefined, cutoff: number) {
  const lastDay = easternSessionDate(cutoff);
  return (moves ?? []).filter((row) => row.name?.trim() && Number.isFinite(row.changePct)
    && (!lastDay || !row.sessionDate || row.sessionDate <= lastDay));
}

function marketContext(background: ReportReviewMarketBackground | undefined | null, cutoff: number, seenUrls: Set<string>) {
  if (!background) return null;
  const date = validDate(background.sessionDate);
  const lastDay = easternSessionDate(cutoff);
  if (date && lastDay && date > lastDay) return null;
  const indices = verifiedMoves(background.indices, cutoff);
  const sectors = verifiedMoves(background.sectors, cutoff);
  const sources = selectEvidence(background, cutoff, seenUrls);
  return sources.length || indices.length || sectors.length ? { date, region: background.region, sources, indices, sectors } : null;
}

type MarketContext = NonNullable<ReturnType<typeof marketContext>>;

function QuoteLine({ label, moves, date, language }: {
  label: string; moves: MarketReviewHistoryMove[]; date?: string | null; language: ReportLanguage;
}) {
  const percent = new Intl.NumberFormat(LOCALES[language], { style: 'percent', signDisplay: 'exceptZero', maximumFractionDigits: 4 });
  return moves.length ? <dl className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-secondary-text">
    <dt className="font-semibold">{label}</dt>
    {moves.map((row, index) => <dd key={`${row.code || row.name}:${index}`}>
      {row.name} <strong className="whitespace-nowrap tabular-nums text-foreground">{percent.format(row.changePct / 100)}</strong>
      {row.sessionDate !== date && validDate(row.sessionDate) && <span> · <time dateTime={row.sessionDate ?? undefined}>{row.sessionDate}</time></span>}
    </dd>)}
  </dl> : null;
}

function SourceLine({ item, copy, language }: { item: MarketEvidence; copy: Copy; language: ReportLanguage }) {
  const date = dateDisplay(item.publishedAt, language, true);
  const updated = hourTimestamp(item.updatedAt) > hourTimestamp(item.publishedAt) ? dateDisplay(item.updatedAt, language, true) : null;
  const session = validDate(item.sessionDate);
  const excerpt = item.summary?.trim();
  return <li className="min-w-0">
    <p className="flex flex-wrap gap-x-2 text-xs text-secondary-text">
      <strong className="font-medium text-foreground">{item.relationship === 'reported_explanation' ? copy.reported : copy.context}</strong>
      {item.symbol?.trim() && <span>{item.symbol}</span>}
      {session && <span>{copy.session} <time dateTime={session}>{session}</time></span>}
    </p>
    <a href={item.href} target="_blank" rel="noopener noreferrer"
      className="inline-flex max-w-full items-baseline gap-1 rounded text-sm font-medium text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary">
      <span className="min-w-0 break-words">{item.title}</span><ArrowUpRight size={12} className="shrink-0" aria-hidden="true" />
    </a>
    {excerpt && excerpt !== item.title.trim() && <blockquote cite={item.href} className="border-s border-subtle ps-2 text-xs leading-5 text-foreground">
      <span className="me-1 font-semibold text-secondary-text">{copy.excerpt}</span> {excerpt}
    </blockquote>}
    <p className="break-words text-xs text-secondary-text">
      {item.publisher}{date && <> · {copy.published} <time dateTime={item.publishedAt ?? undefined}>{date}</time></>}
      {updated && <> · {copy.updated} <time dateTime={item.updatedAt ?? undefined}>{updated}</time></>}
    </p>
  </li>;
}

function MarketNotes({ context, language, archived }: { context: MarketContext; language: ReportLanguage; archived?: boolean }) {
  const copy = REPORT_REVIEW_CONTINUITY_TEXT[language];
  const { indices, sectors, sources, date, region } = context;
  const location = regionLabel(region, copy);
  return <div className="space-y-2">
    {!archived && (date || location) && <p className="flex flex-wrap gap-x-2 text-xs text-secondary-text">
      {location && <span>{location}</span>}
      {date && <span>{copy.session} <time dateTime={date}>{date}</time></span>}
    </p>}
    <QuoteLine moves={indices.slice(0, 2)} label={copy.indices} date={date} language={language} />
    <QuoteLine moves={sectors.slice(0, 2)} label={copy.sectors} date={date} language={language} />
    {sources.length > 0 ? <ul><SourceLine item={sources[0]} copy={copy} language={language} /></ul>
      : <p className="text-xs text-secondary-text">{copy.noCause}</p>}
    {(sources.length > 1 || indices.length > 2 || sectors.length > 2) && <details className="border-t border-border/60 text-sm">
      <summary className="min-h-9 w-fit cursor-pointer content-center rounded text-xs font-medium text-primary focus-visible:outline-2 focus-visible:outline-primary">{copy.moreMarket}</summary>
      <div className="space-y-2 pb-1">
        <QuoteLine moves={indices.slice(2)} label={copy.indices} date={date} language={language} />
        <QuoteLine moves={sectors.slice(2)} label={copy.sectors} date={date} language={language} />
        {sources.length > 1 && <ul className="space-y-2">{sources.slice(1).map((item) => <SourceLine key={item.href} item={item} copy={copy} language={language} />)}</ul>}
      </div>
    </details>}
  </div>;
}

function LinkedMarketReview({ archive, context, language }: {
  archive: ReportReviewPreviousMarket; context: MarketContext | null; language: ReportLanguage;
}) {
  const copy = REPORT_REVIEW_CONTINUITY_TEXT[language];
  const location = regionLabel(archive.region, copy);
  return <li className="min-w-0 space-y-1.5">
    <header className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs text-secondary-text">
      {location && <span>{location}</span>}{archiveLabel(archive, language)}
    </header>
    {archive.summary?.trim() && <p className="break-words text-sm leading-5 text-foreground">{archive.summary}</p>}
    {context && <MarketNotes context={context} language={language} archived={context.date === archive.sessionDate} />}
    <ReportArchiveLink archive={archive} label={copy.openMarket} />
  </li>;
}

function EarlierRecords({ copy, children }: { copy: Copy; children: React.ReactNode }) {
  return <details className="border-t border-border/60 text-sm">
    <summary className="min-h-9 w-fit cursor-pointer content-center rounded text-xs font-medium text-primary focus-visible:outline-2 focus-visible:outline-primary">{copy.moreReports}</summary>
    <ul className="space-y-2 pb-1">{children}</ul>
  </details>;
}

export function ReportReviewContinuity({ continuity, recordId, createdAt, stockCode, currentSummary, language, marketReview = false }: {
  continuity?: ReportReviewContinuity | null;
  recordId?: number;
  createdAt?: string | null;
  stockCode?: string;
  currentSummary?: string | null;
  language: ReportLanguage;
  marketReview?: boolean;
}) {
  const id = useId();
  if (!continuity) return null;
  const copy = REPORT_REVIEW_CONTINUITY_TEXT[language];
  const cutoff = hourTimestamp(createdAt);
  const seenIds = new Set([recordId]);
  const seenNotes = new Set([uniqueText(currentSummary)]);
  const seenUrls = new Set<string>();
  const canShow = (archive: Archive) => Number.isSafeInteger(archive.recordId) && archive.recordId > 0
    && !seenIds.has(archive.recordId) && !(hourTimestamp(archive.createdAt) > cutoff);

  const current = marketReview ? marketContext(continuity.currentMarketBackground, cutoff, seenUrls) : null;
  const previous = marketReview ? [] : (continuity.previousReports ?? []).flatMap((archive) => {
    if (!canShow(archive) || !stockCode || !areStockCodesEquivalent(stockCode, archive.stockCode)) return [];
    const note = archive.summary?.trim() || '';
    const key = uniqueText(note || archive.actionLabel || archive.operationAdvice);
    if (key && seenNotes.has(key)) return [];
    seenIds.add(archive.recordId);
    if (key) seenNotes.add(key);
    return [{ archive, note }];
  }).slice(0, 3);
  const markets = (continuity.marketReviews ?? []).flatMap((archive) => {
    if (!canShow(archive)) return [];
    seenIds.add(archive.recordId);
    const key = uniqueText(archive.summary);
    const shownArchive = key && seenNotes.has(key) ? { ...archive, summary: null } : archive;
    if (key) seenNotes.add(key);
    return [{ archive: shownArchive, context: marketContext(archive.background, hourTimestamp(archive.createdAt), seenUrls) }];
  }).slice(0, marketReview ? 2 : 1);
  if (!current && !previous.length && !markets.length && continuity.status !== 'unavailable') return null;
  const title = current && !previous.length && !markets.length ? copy.currentMarket : copy.title;

  return <section aria-labelledby={id} data-testid="report-review-continuity" className="min-w-0">
    <Card variant="bordered" padding="sm" className="home-panel-card space-y-3 text-left">
      <h3 id={id} className="text-sm font-semibold text-foreground">{title}</h3>
      {continuity.status === 'unavailable' && <p className="text-xs text-secondary-text">{copy.unavailable}</p>}
      {current && <div className="space-y-1.5">
        {title !== copy.currentMarket && <h4 className="text-xs font-semibold text-foreground">{copy.currentMarket}</h4>}
        <MarketNotes context={current} language={language} />
      </div>}
      <div className={previous.length && markets.length ? 'grid min-w-0 gap-3 lg:grid-cols-2' : 'space-y-3'}>
        {previous.length > 0 && <div className="min-w-0 space-y-1.5">
          <h4 className="text-xs font-semibold text-foreground">{copy.previousReport}</h4>
          <ul><HistoricalNote archive={previous[0].archive} summary={previous[0].note} language={language} /></ul>
          {previous.length > 1 && <EarlierRecords copy={copy}>{previous.slice(1).map(({ archive, note }) => (
            <HistoricalNote key={archive.recordId} archive={archive} summary={note} language={language} />
          ))}</EarlierRecords>}
        </div>}
        {markets.length > 0 && <div className="min-w-0 space-y-1.5">
          <h4 className="text-xs font-semibold text-foreground">{marketReview ? copy.previousMarket : copy.relatedMarket}</h4>
          <ul><LinkedMarketReview archive={markets[0].archive} context={markets[0].context} language={language} /></ul>
          {markets.length > 1 && <EarlierRecords copy={copy}>{markets.slice(1).map(({ archive, context }) => (
            <LinkedMarketReview key={archive.recordId} archive={archive} context={context} language={language} />
          ))}</EarlierRecords>}
        </div>}
      </div>
    </Card>
  </section>;
}
