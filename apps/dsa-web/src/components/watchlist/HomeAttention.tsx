import { useId, useState } from 'react';
import { ArrowRight, ArrowUpRight } from 'lucide-react';
import type { HomeAttentionEvent, HomeAttentionSnapshot, HomeEventSection } from '../../api/homeAttention';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { useHomeAttention } from '../../hooks/useHomeAttention';
import type { DecisionAction } from '../../types/analysis';
import { buildDecisionActionLabelMap, type DecisionActionLabelMap } from '../../utils/decisionAction';
import { HomeAttentionCoverage } from './HomeAttentionCoverage';
import styles from './HomeAttention.module.css';

const ITEM_LIMIT = 3;
const NEW_YORK_DATE = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' });

const COPY = {
  zh: {
    attention: '现在需要看', weekly: '本周持仓事件', nextWeek: '下个交易周',
    loading: '正在检查已记录的数据…', retry: '重试', requestError: '暂时无法读取事件。',
    lastCheck: '刷新失败，显示上次检查结果。',
    attentionEmpty: '已取得的数据中暂无新变化。', otherEmpty: '已取得的数据中暂无其他新变化。', weeklyEmpty: '目前没有已记录的即将发生事件。',
    earningsPending: '正在核实财报日期…', dailyPending: '正在补齐美股日线…',
    showMore: (remaining: number) => `查看其余 ${remaining} 条`, showLess: '收起事件',
    noHistory: '还没有可比较的分析记录。', partialHistory: '部分标的还没有可比较的分析记录。',
    noHoldings: '当前没有已记录的美股持仓。',
    attentionUnavailable: '目前没有足够的数据检查近期变化。', weeklyUnavailable: '本周持仓事件暂不可用。',
    partial: '部分数据暂不可用', holding: '持仓', watchlist: '自选',
    signal: 'AI 建议变化', volume: '成交量放大', cross: '均线交叉', earnings: '财报',
    dateConfirmed: '日期已确认', dateEstimated: '预计日期', dateStale: '日历缓存已过期',
    up: (period: number) => `上穿 ${period} 日均线`, down: (period: number) => `下穿 ${period} 日均线`,
    volumeEvidence: (ratio: string, sessions: number) => `成交量为近 ${sessions} 个交易日均量的 ${ratio} 倍`,
    sourceAnalysis: '已保存分析', sourceAgent: '已保存 Agent 分析', sourceUnknown: '来源未记录',
    timeOfDay: { before_open: '盘前', during_session: '盘中', after_close: '盘后', unknown: '' },
    coverage: { holdings: '持仓', watchlist: '自选', signals: 'AI 建议', daily_prices: '日线', indicators: '指标', earnings: '财报日历' },
  },
  en: {
    attention: 'Needs attention', weekly: 'This week’s holding events', nextWeek: 'Next trading week',
    loading: 'Checking recorded data…', retry: 'Retry', requestError: 'Unable to load events.',
    lastCheck: 'Refresh failed. Showing the previous check.',
    attentionEmpty: 'The available records show no new changes.', otherEmpty: 'The available records show no other new changes.', weeklyEmpty: 'No upcoming events are currently recorded.',
    earningsPending: 'Checking earnings dates…', dailyPending: 'Filling missing US daily bars…',
    showMore: (remaining: number) => `Show ${remaining} more`, showLess: 'Show fewer events',
    noHistory: 'No comparable analysis records yet.', partialHistory: 'Some symbols have no comparable analysis records yet.',
    noHoldings: 'No US holdings are currently recorded.',
    attentionUnavailable: 'There is insufficient data to check recent changes.', weeklyUnavailable: 'Holding events are unavailable for this week.',
    partial: 'Some data is unavailable', holding: 'Holding', watchlist: 'Watchlist',
    signal: 'AI recommendation changed', volume: 'Volume spike', cross: 'Moving-average crossover', earnings: 'Earnings',
    dateConfirmed: 'Date confirmed', dateEstimated: 'Estimated date', dateStale: 'Stale calendar cache',
    up: (period: number) => `Crossed above the ${period}-day moving average`, down: (period: number) => `Crossed below the ${period}-day moving average`,
    volumeEvidence: (ratio: string, sessions: number) => `${ratio}× the average volume over the previous ${sessions} sessions`,
    sourceAnalysis: 'Saved analysis', sourceAgent: 'Saved agent analysis', sourceUnknown: 'Source unrecorded',
    timeOfDay: { before_open: 'Before open', during_session: 'During session', after_close: 'After close', unknown: '' },
    coverage: { holdings: 'Holdings', watchlist: 'Watchlist', signals: 'AI recommendations', daily_prices: 'Daily prices', indicators: 'Indicators', earnings: 'Earnings calendar' },
  },
} as const;

type AttentionCopy = (typeof COPY)[keyof typeof COPY];

const PROVIDERS: Record<string, string> = {
  alpha_vantage: 'Alpha Vantage', alphavantage: 'Alpha Vantage', alphavantagefetcher: 'Alpha Vantage',
  yfinance: 'Yahoo Finance', yfinancefetcher: 'Yahoo Finance', yahoo_finance: 'Yahoo Finance', yfinance_adjusted: 'Yahoo Finance',
  nasdaq: 'Nasdaq',
  alpaca: 'Alpaca', alpaca_sip: 'Alpaca SIP', alpaca_sip_all: 'Alpaca SIP', akshare: 'AkShare', aksharefetcher: 'AkShare',
  finnhub: 'Finnhub', finnhubfetcher: 'Finnhub', longbridge: 'Longbridge', stooq: 'Stooq',
  longbridgefetcher: 'Longbridge', futu: 'Futu', futufetcher: 'Futu',
};

const EARNINGS_PROVIDER_HOSTS: Record<string, string[]> = {
  yfinance: ['finance.yahoo.com'],
  nasdaq: ['www.nasdaq.com', 'nasdaq.com'],
  finnhub: ['finnhub.io'],
  alpha_vantage: ['www.alphavantage.co', 'alphavantage.co'],
};

function sourceName(source: string, copy: AttentionCopy) {
  const provider = source.trim().toLowerCase();
  if (provider === 'analysis') return copy.sourceAnalysis;
  if (provider === 'agent') return copy.sourceAgent;
  return PROVIDERS[provider] ?? copy.sourceUnknown;
}

function eventLabel(event: HomeAttentionEvent, copy: AttentionCopy, actions: DecisionActionLabelMap) {
  const { previousAction, action, ratio, baselineSessions, direction, movingAveragePeriod } = event.details;
  if (event.kind === 'signal_changed') {
    const previous = previousAction && actions[previousAction as DecisionAction];
    const current = action && actions[action as DecisionAction];
    return previous && current ? `${copy.signal} ${previous} → ${current}` : copy.signal;
  }
  if (event.kind === 'volume_spike') {
    return typeof ratio === 'number' && Number.isFinite(ratio) && baselineSessions
      ? copy.volumeEvidence(ratio.toFixed(1), baselineSessions) : copy.volume;
  }
  if (event.kind === 'ma_cross') {
    return direction && movingAveragePeriod ? copy[direction](movingAveragePeriod) : copy.cross;
  }
  return copy.earnings;
}

function quoteLink(event: HomeAttentionEvent) {
  const symbol = event.stockCode.trim().toUpperCase().replace(/\.US$/, '').replace('.', '-');
  if (!/^[A-Z]{1,6}(?:-[A-Z])?$/.test(symbol)) return null;
  const source = event.source.toLowerCase();
  if (event.kind === 'earnings' && event.details.sourceUrl) {
    try {
      const link = new URL(event.details.sourceUrl);
      if (link.protocol === 'https:' && !link.username && !link.password && EARNINGS_PROVIDER_HOSTS[source]?.includes(link.hostname)) {
        return link.href;
      }
    } catch {
      // Use the normal symbol link when the saved evidence has no valid provider URL.
    }
  }
  if (event.kind === 'earnings' && source === 'nasdaq') {
    return `https://www.nasdaq.com/market-activity/stocks/${encodeURIComponent(symbol.toLowerCase())}/earnings`;
  }
  return event.kind === 'earnings'
    ? `https://finance.yahoo.com/calendar/earnings/?symbol=${encodeURIComponent(symbol)}`
    : `https://finance.yahoo.com/quote/${encodeURIComponent(symbol)}/chart/`;
}

function dateLabel(value: string, formatter: Intl.DateTimeFormat) {
  const date = new Date(`${value}T12:00:00Z`);
  return Number.isFinite(date.getTime()) ? formatter.format(date) : value;
}

function EventDate({ start, end, formatter }: { start: string; end?: string | null; formatter: Intl.DateTimeFormat }) {
  return <span className={styles.date}><time dateTime={start}>{dateLabel(start, formatter)}</time>{end && end !== start ? (
    <>–<time dateTime={end}>{dateLabel(end, formatter)}</time></>
  ) : null}</span>;
}

function distinctEvents(items: ReadonlyArray<HomeAttentionEvent> = []) {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (!item.id || seen.has(item.id)) return false;
    seen.add(item.id);
    return true;
  });
}

function EventRow({ event, copy, actions, formatter, onReport }: {
  event: HomeAttentionEvent;
  copy: AttentionCopy;
  actions: DecisionActionLabelMap;
  formatter: Intl.DateTimeFormat;
  onReport: (id: number) => void;
}) {
  const { reportId, kind } = event.navigation;
  const savedReport = kind === 'report' && reportId != null && Number.isSafeInteger(reportId) && reportId > 0 ? reportId : null;
  const href = savedReport == null ? quoteLink(event) : null;
  const certainty = event.details.dateCertainty;
  const content = (
    <span className={styles.summary}>
      <span className={styles.identity}>
        <strong>{event.stockCode}</strong>
        {event.stockName && event.stockName !== event.stockCode ? <span className={styles.name}>{event.stockName}</span> : null}
        <span className={styles.scope}>{copy[event.scope]}</span>
      </span>
      <span className={styles.change}>{eventLabel(event, copy, actions)}</span>
      <span className={styles.evidence}>
        <EventDate start={event.date} end={event.dateEnd} formatter={formatter} />
        {event.kind === 'earnings' && copy.timeOfDay[event.timeOfDay] ? <span>{copy.timeOfDay[event.timeOfDay]}</span> : null}
        {event.kind === 'earnings' && certainty === 'estimated' ? <span>{copy.dateEstimated}</span> : null}
        {event.kind === 'earnings' && certainty === 'confirmed' && !event.details.stale ? <span>{copy.dateConfirmed}</span> : null}
        {event.kind === 'earnings' && event.details.stale ? <span>{copy.dateStale}</span> : null}
        <span>{sourceName(event.source, copy)}</span>
      </span>
    </span>
  );
  if (savedReport !== null) {
    return <button type="button" className={styles.row} onClick={() => onReport(savedReport)}>{content}<ArrowRight size={14} aria-hidden="true" /></button>;
  }
  if (href) {
    return <a className={styles.row} href={href} target="_blank" rel="noopener noreferrer">{content}<ArrowUpRight size={14} aria-hidden="true" /></a>;
  }
  return <div className={styles.row}>{content}</div>;
}

function WeekRange({ week, checkedAt, formatter, copy }: {
  week: HomeAttentionSnapshot['weeklyEvents'];
  checkedAt: string;
  formatter: Intl.DateTimeFormat;
  copy: AttentionCopy;
}) {
  if (!week.weekStart || !week.weekEnd) return null;
  const checked = new Date(checkedAt);
  const next = Number.isFinite(checked.getTime()) && NEW_YORK_DATE.format(checked) < week.weekStart;
  return <span className={styles.weekRange}>{next ? <span>{copy.nextWeek}</span> : null}<EventDate start={week.weekStart} end={week.weekEnd} formatter={formatter} /></span>;
}

function AttentionSection({ section, skipIds, title, type, hasError, footer, copy, actions, formatter, onReport }: {
  section?: HomeEventSection;
  skipIds?: ReadonlySet<string>;
  title: string;
  type: 'attention' | 'weekly';
  hasError: boolean;
  footer?: React.ReactNode;
  copy: AttentionCopy;
  actions: DecisionActionLabelMap;
  formatter: Intl.DateTimeFormat;
  onReport: (id: number) => void;
}) {
  const heading = useId();
  const listId = useId();
  const [showAll, setShowAll] = useState(false);
  const events = distinctEvents(section?.items.filter((item) => !skipIds?.has(item.id)));
  const rows = showAll ? events : events.slice(0, ITEM_LIMIT);
  const hasWeeklyDuplicate = (section?.weeklyOverlapCount ?? 0) > 0
    || section?.items.some((item) => skipIds?.has(item.id));
  const signalCoverage = section?.coverage?.find((item) => item.source === 'signals');
  const holdings = section?.coverage?.find((item) => item.source === 'holdings');
  const earningsPending = section?.coverage?.some(({ source, reason, refreshPending }) => (
    source === 'earnings' && (reason === 'public_pending' || refreshPending)
  ));
  const dailyPending = section?.coverage?.some(({ source, refreshPending }) => (
    (source === 'daily_prices' || source === 'indicators') && refreshPending
  ));
  const pending = earningsPending || dailyPending;
  const noHistory = signalCoverage?.reason === 'no_history'
    || (signalCoverage?.status !== 'unavailable' && signalCoverage?.checkedCount === 0 && Number(signalCoverage.requestedCount) > 0);
  const partialHistory = signalCoverage?.reason === 'partial_history';
  const noHoldings = holdings?.status === 'checked' && holdings.checkedCount === 0;
  const incompleteSources = [...new Set([
    ...(section?.unavailableSources ?? []),
    ...(section?.coverage?.filter((item) => item.status !== 'checked' && item.reason !== 'no_history').map((item) => item.source) ?? []),
  ])].flatMap((key) => Object.hasOwn(copy.coverage, key)
    && (!earningsPending || key !== 'earnings') && (!dailyPending || (key !== 'daily_prices' && key !== 'indicators'))
    && (!(partialHistory || noHistory) || key !== 'signals')
    ? [copy.coverage[key as keyof AttentionCopy['coverage']]] : []);
  const loading = !section && !hasError;
  let message: string | null = null;
  if (loading) message = copy.loading;
  else if (!section) message = copy.requestError;
  else if (type === 'weekly' && noHoldings) message = copy.noHoldings;
  else if (section.status === 'unavailable' && !pending) message = type === 'attention' ? copy.attentionUnavailable : copy.weeklyUnavailable;
  else if (!rows.length && !pending) {
    if (type === 'weekly') message = copy.weeklyEmpty;
    else if (noHistory) message = copy.noHistory;
    else message = hasWeeklyDuplicate ? copy.otherEmpty : copy.attentionEmpty;
  }

  return (
    <section className={styles.section} aria-labelledby={heading} aria-busy={loading} data-testid={type === 'attention' ? 'home-attention' : 'home-weekly-events'}>
      <header className={styles.header}><h2 id={heading}>{title}</h2>{footer}</header>
      {message ? <p className={styles.status} role="status">{message}</p> : null}
      {rows.length ? (
        <ul id={listId} className={styles.events}>{rows.map((event) => <li key={event.id}><EventRow event={event} copy={copy} actions={actions} formatter={formatter} onReport={onReport} /></li>)}</ul>
      ) : null}
      {events.length > ITEM_LIMIT ? (
        <button type="button" className={styles.more} aria-controls={listId} aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
          {showAll ? copy.showLess : copy.showMore(events.length - ITEM_LIMIT)}
        </button>
      ) : null}
      {earningsPending ? <p className={styles.status} role="status">{copy.earningsPending}</p> : null}
      {dailyPending ? <p className={styles.status} role="status">{copy.dailyPending}</p> : null}
      {partialHistory ? <p className={styles.status}>{copy.partialHistory}</p> : null}
      {section?.status === 'partial' && (incompleteSources.length || (!pending && !partialHistory && !noHistory)) ? (
        <p className={styles.status}>{copy.partial}{incompleteSources.length ? ` · ${incompleteSources.join(' · ')}` : null}</p>
      ) : null}
    </section>
  );
}

export function HomeAttention({ active, refreshTick, onReport }: { active: boolean; refreshTick: number; onReport: (id: number) => void }) {
  const { language, t } = useUiLanguage();
  const copy = COPY[language];
  const { snapshot, hasError, canRecheckPending, refresh } = useHomeAttention(active, refreshTick);
  const formatter = new Intl.DateTimeFormat(language === 'zh' ? 'zh-CN' : 'en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
  const actions = buildDecisionActionLabelMap(t);
  const weeklyIds = new Set(distinctEvents(snapshot?.weeklyEvents.items).map((item) => item.id));
  const unavailable = snapshot?.attention.status === 'unavailable' || snapshot?.weeklyEvents.status === 'unavailable';

  return (
    <div className={styles.module}>
      <div className={styles.sections}>
        <AttentionSection section={snapshot?.attention} skipIds={weeklyIds} title={copy.attention} type="attention" hasError={hasError}
          copy={copy} actions={actions} formatter={formatter} onReport={onReport} />
        <AttentionSection section={snapshot?.weeklyEvents} title={copy.weekly} type="weekly" hasError={hasError}
          footer={snapshot ? <WeekRange week={snapshot.weeklyEvents} checkedAt={snapshot.checkedAt} formatter={formatter} copy={copy} /> : undefined}
          copy={copy} actions={actions} formatter={formatter} onReport={onReport} />
      </div>
      {snapshot ? <HomeAttentionCoverage snapshot={snapshot} language={language}
        onRecheck={canRecheckPending && !hasError && !unavailable ? () => refresh(true) : undefined} /> : null}
      {hasError || unavailable ? (
        <div className={styles.recover}>
          {hasError && snapshot ? <p role="status">{copy.lastCheck}</p> : null}
          <button type="button" onClick={() => void refresh(true)}>{copy.retry}</button>
        </div>
      ) : null}
    </div>
  );
}
