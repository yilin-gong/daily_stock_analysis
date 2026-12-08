import { useId } from 'react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiLanguage, UiTextKey } from '../../i18n/uiText';
import type { HistoryItem, MarketReviewHistoryMarket } from '../../types/analysis';
import { hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';
import { Button } from '../common';
import { MARKET_REVIEW_HISTORY_TEXT } from './marketReviewHistoryText';

type HistoryCopy = (typeof MARKET_REVIEW_HISTORY_TEXT)[UiLanguage];
type Move = MarketReviewHistoryMarket['indices'][number];

const REGION_LABELS: Record<string, UiTextKey> = {
  cn: 'home.marketRegionCn', us: 'home.marketRegionUs', hk: 'home.marketRegionHk',
  jp: 'home.marketRegionJp', kr: 'home.marketRegionKr', tw: 'home.marketRegionTw',
};

const verifiedDate = (value?: string | null) => Number.isFinite(sessionTimestamp(value)) ? value : null;

function verifiedMoves(values: readonly Move[] | null | undefined): Move[] {
  return (values ?? []).filter(({ name, changePct }) => typeof name === 'string' && name.trim() && Number.isFinite(changePct));
}

function MoveGroup({ rows, label, empty, sessionDate, language, copy }: {
  rows: Move[]; label: string; empty: string; sessionDate?: string | null; language: UiLanguage; copy: HistoryCopy;
}) {
  const locale = language === 'zh' ? 'zh-CN' : 'en-US';
  const percentage = new Intl.NumberFormat(locale, {
    style: 'percent', signDisplay: 'exceptZero', minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
  const smallPercentage = new Intl.NumberFormat(locale, {
    style: 'percent', signDisplay: 'exceptZero', maximumSignificantDigits: 3,
  });
  const showMoveDate = Boolean(sessionDate || rows.some((row) => verifiedDate(row.sessionDate)));
  const renderRows = (moves: Move[]) => (
    <dl className="mt-1 grid gap-x-5 gap-y-1.5">
      {moves.map(({ code, name, changePct, sessionDate: moveDate }, index) => {
        const date = verifiedDate(moveDate);
        const direction = changePct > 0 ? 'up' : changePct < 0 ? 'down' : 'flat';
        const formatter = changePct !== 0 && Math.abs(changePct) < .01 ? smallPercentage : percentage;
        return (
          <div key={`${code || name}:${date ?? ''}:${index}`} className="flex min-w-0 items-baseline justify-between gap-2">
            <dt className="min-w-0 break-words text-xs text-secondary-text">
              {name}{code && code !== name ? <span className="ml-1 font-mono text-[11px]">{code}</span> : null}
              {date && date !== sessionDate ? <time className="mt-0.5 block text-[11px]" dateTime={date}>{date}</time> : null}
              {!date && showMoveDate ? <span className="mt-0.5 block text-[11px]">{copy.moveDateMissing}</span> : null}
            </dt>
            <dd data-direction={direction} className="shrink-0 whitespace-nowrap text-xs font-semibold tabular-nums"
              style={direction === 'flat' ? undefined : { color: `var(--home-price-${direction})` }}>
              {formatter.format(changePct / 100)}
            </dd>
          </div>
        );
      })}
    </dl>
  );
  const previewCount = 4;
  return <section aria-label={label} className="min-w-0">
    <h5 className="text-xs font-semibold text-foreground">{label}</h5>
    {rows.length ? renderRows(rows.slice(0, previewCount)) : <p className="mt-1 text-xs text-secondary-text">{empty}</p>}
    {rows.length > previewCount && <details className="mt-1 text-xs text-secondary-text">
      <summary className="min-h-11 w-fit cursor-pointer content-center rounded focus-visible:outline-2 focus-visible:outline-primary">
        {copy.moreMoves(rows.length - previewCount, label)}
      </summary>
      {renderRows(rows.slice(previewCount))}
    </details>}
  </section>;
}

function MarketEvidence({ market, copy, language }: { market: MarketReviewHistoryMarket; copy: HistoryCopy; language: UiLanguage }) {
  const { t } = useUiLanguage();
  const id = useId();
  const regions = (market.region ?? '').split(',').map((value) => value.trim().toLowerCase());
  const title = regions.filter((value) => Object.hasOwn(REGION_LABELS, value)).map((value) => t(REGION_LABELS[value])).join(' · ') || copy.market;
  const sessionDate = verifiedDate(market.sessionDate);
  const indices = verifiedMoves(market.indices);
  const sectors = verifiedMoves(market.sectors);

  return <section aria-labelledby={id} data-testid="market-review-history-market" className="space-y-2 rounded-lg border border-border/60 px-3 py-2.5">
    <header className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h4 id={id} className="text-sm font-semibold text-foreground">{title}</h4>
      <p className="text-xs text-secondary-text">
        {sessionDate ? <>{copy.session}{' '}<time dateTime={sessionDate} className="font-semibold tabular-nums text-foreground">{sessionDate}</time></>
          : <span>{copy.sessionMissing}</span>}
      </p>
    </header>
    {indices.length || sectors.length ? (
      <div className="grid gap-3 sm:grid-cols-2 sm:gap-5">
        <MoveGroup rows={indices} label={copy.indices} empty={copy.indexMissing} sessionDate={sessionDate} language={language} copy={copy} />
        <MoveGroup rows={sectors} label={copy.sectors} empty={copy.sectorMissing} sessionDate={sessionDate} language={language} copy={copy} />
      </div>
    ) : <p className="text-xs text-secondary-text">{copy.movesMissing}</p>}
  </section>;
}

export function MarketReviewHistoryRows({ items, currentRecordId, onOpenRecord }: {
  items: HistoryItem[]; currentRecordId?: number; onOpenRecord: (id: number) => void;
}) {
  const { language } = useUiLanguage();
  const copy = MARKET_REVIEW_HISTORY_TEXT[language];
  const idPrefix = useId();
  const archiveTime = new Intl.DateTimeFormat(language === 'zh' ? 'zh-CN' : 'en-US', {
    timeZone: NEW_YORK, year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  });

  return <ul className="mt-4 divide-y divide-border/65 border-y border-border/65">
    {items.map((item) => {
      const savedAt = hourTimestamp(item.createdAt);
      const id = `${idPrefix}-${item.id}`;
      const data = item.marketReview;
      const markets = data?.markets?.length ? data.markets : [{ ...data, region: data?.region ?? item.region,
        indices: data?.indices ?? [], sectors: data?.sectors ?? [] }];

      return <li key={item.id} className="py-3" data-testid="market-review-history-record">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <p id={id} className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-xs text-secondary-text">
            <span>{copy.archiveTime}</span>
            {Number.isFinite(savedAt) ? <time dateTime={item.createdAt} className="font-semibold tabular-nums text-foreground">{archiveTime.format(savedAt)}</time>
              : <span>{copy.archiveMissing}</span>}
          </p>
          <Button variant="outline" size="sm" className="min-h-11" aria-current={item.id === currentRecordId || undefined}
            aria-describedby={id} onClick={() => onOpenRecord(item.id)}>{copy.open}</Button>
        </div>
        <div className="space-y-2">
          {markets.map((market, index) => <MarketEvidence key={`${market.region ?? ''}:${market.sessionDate ?? ''}:${index}`}
            market={market} copy={copy} language={language} />)}
        </div>
      </li>;
    })}
  </ul>;
}
