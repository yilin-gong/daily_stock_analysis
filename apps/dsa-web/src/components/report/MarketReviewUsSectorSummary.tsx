import { useId } from 'react';
import type { ReportLanguage, UsSectorReview, UsSectorReviewMove } from '../../types/analysis';
import { hourTimestamp, NEW_YORK } from '../../utils/stockTechnicalTime';
import { Card } from '../common';

const TEXT = {
  zh: {
    heading: '美股板块分化与下一交易日',
    scope: '标普 500 行业 ETF 收盘价对比',
    prices: '行情覆盖', up: '上涨', down: '下跌', flat: '持平', strongest: '最强', weakest: '最弱',
    spread: '首尾差', unit: '个百分点', equal: '已取得行情的板块涨跌幅相同。',
    insufficient: '可比收盘价不足，暂无法衡量分化。',
    evidence: '同期消息与来源', attributed: '媒体明确归因', context: '同期报道', excerpt: '原文摘录',
    published: '发表于', updated: '更新于', timeZone: '美东',
    noNews: '未保存核实报道', showAll: '查看全部来源', atSave: '按本次复盘保存的证据统计。',
    watch: '下一交易日观察', nextUnavailable: '下一交易日暂无法核实。',
    relative: (high: string, low: string) => `观察 ${high} 相对 ${low} 的强势是否延续。`,
    missing: (symbols: string) => `补齐 ${symbols} 的收盘价后再判断全板块表现。`,
    noWatch: '现有收盘价未提供明确的相对强弱观察项。',
  },
  en: {
    heading: 'U.S. sector divergence and next session',
    scope: 'S&P 500 sector ETFs, close-to-close',
    prices: 'Price coverage', up: 'Up', down: 'Down', flat: 'Flat', strongest: 'Strongest', weakest: 'Weakest',
    spread: 'Return spread', unit: 'percentage points', equal: 'All observed sector returns were equal.',
    insufficient: 'Too few confirmed closes to compare sector returns.',
    evidence: 'Contemporaneous sources', attributed: 'Publisher attribution', context: 'Related coverage', excerpt: 'Source excerpt',
    published: 'Published', updated: 'Updated', timeZone: 'ET',
    noNews: 'No verified story saved', showAll: 'View all sources', atSave: 'Counts reflect the evidence saved with this review.',
    watch: 'Next session to watch', nextUnavailable: 'The next trading session could not be verified.',
    relative: (high: string, low: string) => `Check whether ${high} continues to outperform ${low}.`,
    missing: (symbols: string) => `Recheck missing closes for ${symbols} before judging the full sector universe.`,
    noWatch: 'The observed closes show no clear relative leadership to watch.',
  },
  ko: {
    heading: '미국 섹터 차별화와 다음 거래일',
    scope: 'S&P 500 섹터 ETF 종가 비교',
    prices: '종가 확인', up: '상승', down: '하락', flat: '보합', strongest: '상위', weakest: '하위',
    spread: '수익률 격차', unit: '%p', equal: '관측된 섹터 등락률이 모두 같았습니다.',
    insufficient: '섹터 수익률 비교에 필요한 종가가 부족합니다.',
    evidence: '동일 시점 기사 및 출처', attributed: '매체가 명시한 원인', context: '관련 기사', excerpt: '원문 발췌',
    published: '발행', updated: '업데이트', timeZone: '미 동부시간',
    noNews: '저장된 확인 기사 없음', showAll: '모든 출처 보기', atSave: '이 리뷰에 저장된 자료를 기준으로 집계했습니다.',
    watch: '다음 거래일 확인 사항', nextUnavailable: '다음 거래일을 확인할 수 없습니다.',
    relative: (high: string, low: string) => `${high}가 ${low}보다 계속 강한지 확인합니다.`,
    missing: (symbols: string) => `누락된 ${symbols} 종가를 확인한 후 전체 섹터를 비교합니다.`,
    noWatch: '관측된 종가만으로는 뚜렷한 상대 강세를 확인할 수 없습니다.',
  },
} as const;

function sourceLink(value: string) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

export function MarketReviewUsSectorSummary({ review, language }: {
  review: UsSectorReview;
  language: ReportLanguage;
}) {
  const title = useId();
  const copy = TEXT[language];
  const { coverage, breadth, strongest, weakest, missingSymbols, spreadPp } = review;
  const locale = { zh: 'zh-CN', en: 'en-US', ko: 'ko-KR' }[language];
  const number = new Intl.NumberFormat(locale, {
    minimumFractionDigits: 2, maximumFractionDigits: 2,
  });
  const date = new Intl.DateTimeFormat(locale, {
    timeZone: NEW_YORK, year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  });
  const showMove = (moves: UsSectorReviewMove[]) => moves.map(({ symbol, changePct }) => (
    `${symbol} ${changePct > 0 ? '+' : ''}${number.format(changePct)}%`
  )).join(', ');
  const showSymbols = (moves: UsSectorReviewMove[]) => moves.map(({ symbol }) => symbol).join(', ');
  const hasSpread = typeof spreadPp === 'number' && Number.isFinite(spreadPp) && spreadPp > 0
    && strongest.length > 0 && weakest.length > 0;
  const counters = [
    [copy.prices, `${coverage.priced}/${coverage.total}`],
    [copy.up, breadth.up], [copy.down, breadth.down], [copy.flat, breadth.flat],
  ];
  const stories = review.catalysts.flatMap((story) => {
    const href = sourceLink(story.url);
    return href ? [{ ...story, href }] : [];
  });
  const showStories = (items: typeof stories) => (
    <ul className="space-y-2">
      {items.map(({ symbol, relationship, publisher, title: label, href, publishedAt, updatedAt, summary }) => {
        const published = hourTimestamp(publishedAt);
        const updated = hourTimestamp(updatedAt);
        const excerpt = summary?.trim();
        return <li className="min-w-0 space-y-1" key={`${symbol}:${href}`}>
          <p className="text-xs text-secondary-text">
            {symbol} · {relationship === 'reported_explanation' ? copy.attributed : copy.context}
            {publisher ? ` · ${publisher}` : ''}
          </p>
          <a className="block break-words text-sm text-primary underline" href={href} target="_blank" rel="noopener noreferrer">
            {label}
          </a>
          {excerpt && excerpt !== label.trim() && <blockquote cite={href} className="border-s border-subtle ps-2 text-xs leading-5 text-foreground">
            <span className="me-1 font-semibold text-secondary-text">{copy.excerpt}</span> {excerpt}
          </blockquote>}
          {Number.isFinite(published) && <p className="flex flex-wrap gap-x-2 text-xs text-secondary-text">
            <span>{copy.published} <time dateTime={publishedAt}>{date.format(published)} {copy.timeZone}</time></span>
            {updated > published && <span>{copy.updated} <time dateTime={updatedAt ?? undefined}>{date.format(updated)} {copy.timeZone}</time></span>}
          </p>}
        </li>;
      })}
    </ul>
  );

  return (
    <Card variant="bordered" padding="md" className="home-panel-card">
      <section aria-labelledby={title} data-testid="us-sector-review" className="space-y-4 text-left">
        <header>
          <h3 id={title} className="text-base font-semibold text-foreground">{copy.heading}</h3>
          <p className="mt-1 break-words text-xs text-secondary-text">
            {copy.scope} · <time dateTime={review.previousSessionDate}>{review.previousSessionDate}</time>
            {' → '}<time dateTime={review.sessionDate}>{review.sessionDate}</time>
          </p>
        </header>
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {counters.map(([label, count]) => (
            <div className="rounded-md border border-subtle p-2" key={label}>
              <dt className="text-xs text-secondary-text">{label}</dt>
              <dd className="font-mono text-base text-foreground">{coverage.priced > 0 || label === copy.prices ? count : '—'}</dd>
            </div>
          ))}
        </dl>
        {hasSpread ? (
          <dl className="grid gap-2 text-sm sm:grid-cols-3">
            <div><dt className="text-xs text-secondary-text">{copy.strongest}</dt><dd>{showMove(strongest)}</dd></div>
            <div><dt className="text-xs text-secondary-text">{copy.weakest}</dt><dd>{showMove(weakest)}</dd></div>
            <div><dt className="text-xs text-secondary-text">{copy.spread}</dt><dd>{number.format(spreadPp)} {copy.unit}</dd></div>
          </dl>
        ) : <p className="text-sm text-secondary-text">{spreadPp === 0 ? copy.equal : copy.insufficient}</p>}
        <div className="space-y-2 border-t border-subtle pt-3">
          <h4 className="text-sm font-semibold text-foreground">{copy.evidence}</h4>
          <p className="text-xs text-secondary-text">
            {copy.attributed} {coverage.attributed} · {copy.context} {coverage.contextOnly} · {copy.noNews} {coverage.withoutNews}
          </p>
          {stories.length > 0 && showStories(stories.slice(0, 3))}
          {stories.length > 3 && (
            <details className="space-y-2">
              <summary className="cursor-pointer text-sm text-primary">{copy.showAll}</summary>
              {showStories(stories.slice(3))}
            </details>
          )}
          <p className="text-xs text-secondary-text">{copy.atSave}</p>
        </div>
        <div className="space-y-2 border-t border-subtle pt-3">
          <h4 className="text-sm font-semibold text-foreground">
            {copy.watch}{review.nextSessionDate && <> · <time dateTime={review.nextSessionDate}>{review.nextSessionDate}</time></>}
          </h4>
          {review.nextSessionDate ? (
            <p className="text-sm text-secondary-text">
              {hasSpread ? copy.relative(showSymbols(strongest), showSymbols(weakest)) : copy.noWatch}
            </p>
          ) : <p className="text-sm text-secondary-text">{copy.nextUnavailable}</p>}
          {missingSymbols.length > 0 && <p className="text-sm text-secondary-text">{copy.missing(missingSymbols.join(', '))}</p>}
        </div>
      </section>
    </Card>
  );
}
