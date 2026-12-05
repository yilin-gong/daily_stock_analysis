import { ArrowUpRight } from 'lucide-react';
import { useId } from 'react';
import { REPORT_PRICE_MOVE_TEXT } from '../../locales/reportPriceMove';
import type { ReportLanguage } from '../../types/analysis';
import type { StockMoveExplanation } from '../../types/stockMoveExplanation';
import { areStockCodesEquivalent } from '../../utils/stockCode';
import { Card } from '../common';
import { ComparisonBadge } from '../common/ComparisonBadge';

const LOCALES = { zh: 'zh-CN', en: 'en-US', ko: 'ko-KR' } as const;
const SOURCE_LABELS: Record<string, string> = {
  alpaca: 'Alpaca', alpaca_sip: 'Alpaca SIP', alpacafetcher: 'Alpaca', alpaca_sip_all: 'Alpaca SIP',
  yfinance: 'Yahoo Finance', yfinancefetcher: 'Yahoo Finance', yahoo_finance: 'Yahoo Finance',
  yfinance_us_daily: 'Yahoo Finance', yfinance_adjusted: 'Yahoo Finance',
  akshare: 'AkShare', aksharefetcher: 'AkShare', akshare_eastmoney: 'AKShare / Eastmoney',
  finnhub: 'Finnhub', longbridge: 'Longbridge', stooq: 'Stooq', twelve_data: 'Twelve Data',
};
type Text = (typeof REPORT_PRICE_MOVE_TEXT)[ReportLanguage];

function finite(value?: number | null): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function sourceLink(value?: string | null) {
  if (!value) return null;
  try {
    const link = new URL(value);
    return link.protocol === 'https:' && !link.username && !link.password && !link.port
      && /\.[a-z]{2,}$/i.test(link.hostname) && !/\.(local|internal|localhost|invalid|test)$/i.test(link.hostname) ? link.href : null;
  } catch {
    return null;
  }
}

function sourceLabel(value: string | null | undefined, fallback: string) {
  const key = value?.trim().toLowerCase();
  return key && Object.hasOwn(SOURCE_LABELS, key) ? SOURCE_LABELS[key] : fallback;
}

function sessionDate(value: string | null | undefined, locale: string) {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const date = new Date(`${value}T12:00:00Z`);
  return !Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value ? null
    : new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' }).format(date);
}

function easternTime(value: string | null | undefined, locale: string) {
  if (!value || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(value)) return null;
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime())
    ? new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }).format(parsed)
    : null;
}

function displayPhase(move: StockMoveExplanation, text: Text) {
  if (move.basis === 'completed_daily_close') return text.close;
  if (move.phase === 'intraday') return text.intraday;
  if (move.phase === 'premarket') return text.premarket;
  if (move.phase === 'postmarket' || move.phase === 'after_hours') return text.postmarket;
  return text.unknownPhase;
}

function EvidenceLink({ url, label }: { url: string; label: string }) {
  return <a href={url} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-9 items-center gap-1 text-cyan hover:underline focus-visible:outline-2 focus-visible:outline-primary">
    <span className="min-w-0 break-words">{label}</span><ArrowUpRight size={12} className="shrink-0" aria-hidden="true" />
  </a>;
}

export function ReportPriceMove({ move, stockCode, language }: {
  move?: StockMoveExplanation | null;
  stockCode: string;
  language: ReportLanguage;
}) {
  const id = useId();
  const text = REPORT_PRICE_MOVE_TEXT[language];
  if (!move || move.market !== 'us' || (move.stockCode && !areStockCodesEquivalent(move.stockCode, stockCode))) return null;

  const locale = LOCALES[language];
  const date = sessionDate(move.sessionDate, locale);
  const lastDate = sessionDate(move.previousSessionDate, locale);
  const observed = easternTime(move.observedAt, locale);
  const { changePct, price, previousClose } = move;
  const quote = move.status === 'available' && date && finite(changePct) && finite(price) && price > 0 && finite(previousClose) && previousClose > 0
    ? { changePct, price, previousClose } : null;
  const unavailable = move.reason === 'missing_market_session' ? text.missingSession
    : move.reason === 'missing_comparable_prices' ? text.missingPrices : text.unavailable;
  const direction = !quote || quote.changePct === 0 ? 'flat' : quote.changePct > 0 ? 'up' : 'down';
  const percent = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2, minimumFractionDigits: 2, signDisplay: 'exceptZero' });
  const signed = new Intl.NumberFormat(locale, { maximumFractionDigits: 4, signDisplay: 'exceptZero' });
  const amount = new Intl.NumberFormat(locale, { maximumFractionDigits: 4, minimumFractionDigits: 2 });
  const basis = move.priceBasis === 'provider_adjusted' || move.priceBasis === 'split_dividend_adjusted'
    ? text.adjusted : move.priceBasis === 'unadjusted' ? text.unadjusted : text.basisUnknown;
  const currency = /^[A-Z]{3}$/.test(move.currency ?? '') ? move.currency : null;
  const seen = new Set<string>();
  const catalysts = (move.catalysts ?? []).flatMap((item) => {
    const link = sourceLink(item.url);
    if (!link || seen.has(link) || !item.title?.trim() || !['reported_explanation', 'issuer_event', 'related_issuer_coverage'].includes(item.relationship)) return [];
    seen.add(link);
    return [{ item, link, stamp: sessionDate(item.publishedAt, locale) ?? easternTime(item.publishedAt, locale) }];
  });
  const comparison = (move.comparisons ?? []).filter((row) => row.name?.trim() && finite(row.changePct)
    && ['benchmark', 'sector'].includes(row.kind) && (!row.sessionDate || row.sessionDate === move.sessionDate));
  const quoteLink = sourceLink(move.sourceUrl);
  const explanationLink = sourceLink(move.explanation?.sourceUrl);
  const explainedByPublisher = move.explanation?.kind === 'publisher_attribution' && explanationLink !== null && Boolean(move.explanation.text?.trim());
  const explanation = move.explanation && (move.explanation.kind !== 'publisher_attribution' || explainedByPublisher)
    ? move.explanation.text?.trim() : null;
  const confidence = explainedByPublisher ? text.attributedNote : catalysts.length ? text.limited : explanation ? null : text.unclear;
  const articleRows = (rows: typeof catalysts) => rows.map(({ item, link, stamp }) => (
    <li key={link} className="py-1">
      <EvidenceLink url={link} label={item.title} />
      <p className="flex flex-wrap gap-x-2 text-xs text-secondary-text">
        <span>{item.relationship === 'reported_explanation' ? text.attributed : item.relationship === 'issuer_event' ? text.observedEvent : text.candidate}</span>
        {item.publisher?.trim() ? <span>{item.publisher}</span> : null}
        {stamp ? <time dateTime={item.publishedAt ?? undefined}>{stamp}</time> : null}
      </p>
    </li>
  ));

  return (
    <Card variant="bordered" padding="sm" className="home-panel-card">
      <section aria-labelledby={id} data-testid="report-price-move" className="min-w-0 space-y-2">
        <header className="flex flex-wrap items-baseline justify-between gap-x-2">
          <h3 id={id} className="font-semibold text-foreground">{text.title}</h3>
          {quote ? <p className="text-sm font-semibold tabular-nums text-foreground">{text[direction]} {percent.format(quote.changePct / 100)}</p> : null}
        </header>
        {!quote ? <p className="text-sm text-secondary-text">{unavailable}</p> : <>
          <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-secondary-text">
            <span>{text.tradingDate} <time dateTime={move.sessionDate ?? undefined}>{date}</time> {text.et}</span>
            <span>{displayPhase(move, text)} · {basis}</span>
            {observed ? <span>{text.observed} <time dateTime={move.observedAt ?? undefined}>{observed}</time> {text.et}</span> : null}
          </p>
          <div className="flex flex-wrap items-baseline gap-x-3 text-xs text-secondary-text">
            <span>{text.previousClose} {lastDate ? <time dateTime={move.previousSessionDate ?? undefined}>{lastDate}</time> : null} <strong className="tabular-nums text-foreground">{amount.format(quote.previousClose)}</strong></span>
            <span>{text.latestPrice} <strong className="tabular-nums text-foreground">{amount.format(quote.price)}</strong>{currency ? ` ${currency}` : null}</span>
            <span>{text.source} {quoteLink ? <EvidenceLink url={quoteLink} label={sourceLabel(move.source, text.original)} /> : sourceLabel(move.source, text.sourceUnknown)}</span>
          </div>
          {explanation ? <p className="break-words text-sm leading-5 text-foreground">
            {explanation}{explanationLink ? <> <EvidenceLink url={explanationLink} label={text.original} /></> : null}
          </p> : null}
          <div className="grid gap-3 lg:grid-cols-2">
            <div className="min-w-0">
              <h4 className="text-sm font-semibold text-foreground">{text.company}</h4>
              {catalysts.length ? <>
                <ul className="divide-y divide-border/65">{articleRows(catalysts.slice(0, 2))}</ul>
                {catalysts.length > 2 ? <details className="text-xs text-secondary-text">
                  <summary className="min-h-10 cursor-pointer content-center focus-visible:outline-2 focus-visible:outline-primary">{text.more}</summary>
                  <ul className="divide-y divide-border/65">{articleRows(catalysts.slice(2))}</ul>
                </details> : null}
              </> : <p className="mt-1 text-xs leading-5 text-secondary-text">{text.noCompany}</p>}
            </div>
            <div className="min-w-0">
              <h4 className="text-sm font-semibold text-foreground">{text.context}</h4>
              {comparison.length ? <ul className="mt-1 grid gap-2 sm:grid-cols-2">{comparison.map((row) => {
                const href = sourceLink(row.sourceUrl);
                const relative = row.relativeChangePct;
                const delta = finite(relative) ? signed.format(relative) : null;
                const comparisonDirection = finite(relative) && row.sessionDate === move.sessionDate
                  ? relative === 0 ? 'equal' : relative > 0 ? 'above' : 'below' : null;
                return <li key={`${row.kind}-${row.symbol ?? row.name}`} className="min-w-0 rounded-lg border border-border/70 p-2 text-xs text-secondary-text">
                  <p>{row.kind === 'sector' ? text.sector : text.benchmark}</p>
                  <p className="flex flex-wrap items-baseline justify-between gap-x-2 font-semibold text-foreground">
                    <span className="min-w-0 break-words">{row.name}</span><span className="tabular-nums">{percent.format(row.changePct / 100)}</span>
                  </p>
                  {delta !== null && (relative === 0 || delta !== signed.format(0)) ? <p className="flex flex-wrap items-center gap-1.5">
                    {comparisonDirection ? <ComparisonBadge direction={comparisonDirection} label={text.relativeDirection[comparisonDirection]} /> : null}
                    <span>{text.relative(delta)}</span>
                  </p> : null}
                  {href ? <EvidenceLink url={href} label={sourceLabel(row.source, text.original)} /> : null}
                </li>;
              })}</ul> : <p className="mt-1 text-xs leading-5 text-secondary-text">{text.noContext}</p>}
            </div>
          </div>
          {confidence ? <p className="text-xs leading-5 text-secondary-text">{confidence}</p> : null}
        </>}
      </section>
    </Card>
  );
}
