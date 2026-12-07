import { useId, useState } from 'react';
import { ArrowRight, ArrowUpRight } from 'lucide-react';
import type { HomeAttentionEvent, HomeAttentionSnapshot, HomeEventSection } from '../../api/homeAttention';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { HomeAttentionState } from '../../hooks/useHomeAttention';
import type { UiLanguage } from '../../i18n/uiText';
import type { DecisionAction } from '../../types/analysis';
import { buildDecisionActionLabelMap, type DecisionActionLabelMap } from '../../utils/decisionAction';
import { HomeAttentionCoverage } from './HomeAttentionCoverage';
import { HomeEventFacts } from './HomeEventEvidence';
import styles from './HomeAttention.module.css';

const ITEM_LIMIT = 3;
const NEW_YORK_DATE = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' });

const COPY = {
  zh: {
    attention: '现在需要看', weekly: '本周持仓事件', nextWeek: '下个交易周',
    loading: '正在检查已记录的数据…', retry: '重试', requestError: '暂时无法读取事件。',
    lastCheck: '刷新失败，显示上次检查结果。',
    attentionEmpty: '已取得的数据中暂无新变化。', otherEmpty: '已取得的数据中暂无其他新变化。', weeklyEmpty: '目前没有已记录的即将发生事件。',
    weeklyConfirmedEmpty: '已核实，所示时段没有持仓财报。', weeklyNotApplicable: '当前持仓没有适用公司财报的标的。',
    weeklyUnverified: '暂未核实本周持仓的财报日期。', weeklyPartial: '仍有持仓的财报日期待核实。',
    weeklyProviderError: '财报数据源暂不可用，本周日期仍待核实。', weeklyStillPending: '财报日期仍待核实。',
    weeklyCoverage: (checked: string, total: string) => `已核实 ${checked} / ${total} 只持仓`, recheckEarnings: '重新核实财报',
    easternTime: '美东',
    earningsPending: '正在核实财报日期…', dailyPending: '正在补齐美股日线…',
    showMore: (remaining: number) => `查看其余 ${remaining} 条`, showLess: '收起事件',
    noHistory: '还没有可比较的分析记录。', partialHistory: '部分标的还没有可比较的分析记录。',
    noHoldings: '当前没有已记录的美股持仓。',
    attentionUnavailable: '目前没有足够的数据检查近期变化。', weeklyUnavailable: '本周持仓事件暂不可用。',
    partial: '部分数据暂不可用', holding: '持仓', watchlist: '自选',
    signal: 'AI 建议变化', volume: '成交量放大', cross: '均线交叉', earnings: '财报',
    dateConfirmed: '日期已确认', dateEstimated: '预计日期', dateStale: '日历缓存已过期', dateUnverified: '日期未核实',
    up: (period: number) => `上穿 ${period} 日均线`, down: (period: number) => `下穿 ${period} 日均线`,
    volumeEvidence: (ratio: string, sessions: number) => `成交量为近 ${sessions} 个交易日均量的 ${ratio} 倍`,
    sourceAnalysis: '已保存分析', sourceAgent: '已保存 Agent 分析', sourceUnknown: '来源未记录',
    timeOfDay: { before_open: '盘前', during_session: '盘中', after_close: '盘后', unknown: '时间未公布' },
    coverage: { holdings: '持仓', watchlist: '自选', signals: 'AI 建议', daily_prices: '日线', indicators: '指标', earnings: '财报日历' },
  },
  en: {
    attention: 'Needs attention', weekly: 'This week’s holding events', nextWeek: 'Next trading week',
    loading: 'Checking recorded data…', retry: 'Retry', requestError: 'Unable to load events.',
    lastCheck: 'Refresh failed. Showing the previous check.',
    attentionEmpty: 'The available records show no new changes.', otherEmpty: 'The available records show no other new changes.', weeklyEmpty: 'No upcoming events are currently recorded.',
    weeklyConfirmedEmpty: 'Verified: no holding earnings are scheduled for the dates shown.', weeklyNotApplicable: 'None of the current holdings report company earnings.',
    weeklyUnverified: 'Earnings dates for this week could not be verified.', weeklyPartial: 'Earnings dates for some holdings still need verification.',
    weeklyProviderError: 'The earnings source is unavailable. This week’s dates remain unverified.', weeklyStillPending: 'Earnings dates still need verification.',
    weeklyCoverage: (checked: string, total: string) => `Verified ${checked} of ${total} holdings`, recheckEarnings: 'Recheck earnings dates',
    easternTime: 'ET',
    earningsPending: 'Checking earnings dates…', dailyPending: 'Filling missing US daily bars…',
    showMore: (remaining: number) => `Show ${remaining} more`, showLess: 'Show fewer events',
    noHistory: 'No comparable analysis records yet.', partialHistory: 'Some symbols have no comparable analysis records yet.',
    noHoldings: 'No US holdings are currently recorded.',
    attentionUnavailable: 'There is insufficient data to check recent changes.', weeklyUnavailable: 'Holding events are unavailable for this week.',
    partial: 'Some data is unavailable', holding: 'Holding', watchlist: 'Watchlist',
    signal: 'AI recommendation changed', volume: 'Volume spike', cross: 'Moving-average crossover', earnings: 'Earnings',
    dateConfirmed: 'Date confirmed', dateEstimated: 'Estimated date', dateStale: 'Stale calendar cache', dateUnverified: 'Date unverified',
    up: (period: number) => `Crossed above the ${period}-day moving average`, down: (period: number) => `Crossed below the ${period}-day moving average`,
    volumeEvidence: (ratio: string, sessions: number) => `${ratio}× the average volume over the previous ${sessions} sessions`,
    sourceAnalysis: 'Saved analysis', sourceAgent: 'Saved agent analysis', sourceUnknown: 'Source unrecorded',
    timeOfDay: { before_open: 'Before open', during_session: 'During session', after_close: 'After close', unknown: 'Time unannounced' },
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
  if (event.kind !== 'earnings') return `https://finance.yahoo.com/quote/${encodeURIComponent(symbol)}/chart/`;
  if (source === 'nasdaq') return `https://www.nasdaq.com/market-activity/stocks/${encodeURIComponent(symbol.toLowerCase())}/earnings`;
  return source === 'yfinance' || source === 'yahoo_finance' ? `https://finance.yahoo.com/calendar/earnings/?symbol=${encodeURIComponent(symbol)}` : null;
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
        {event.kind === 'earnings' && !certainty && !event.details.stale ? <span>{copy.dateUnverified}</span> : null}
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
  return <span className={styles.weekRange}>{next ? <span>{copy.nextWeek}</span> : null}<EventDate start={week.weekStart} end={week.weekEnd} formatter={formatter} /><span>{copy.easternTime}</span></span>;
}

function AttentionSection({ section, skipIds, title, type, hasError, footer, copy, actions, formatter, onReport, onEarningsRecheck, language, headingAs: Heading = 'h2' }: {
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
  onEarningsRecheck?: () => Promise<void>;
  language: UiLanguage;
  headingAs?: 'h2' | 'h3';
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
  const earnings = section?.coverage?.find(({ source }) => source === 'earnings');
  const earningsPending = earnings?.reason === 'public_pending' || earnings?.refreshPending === true;
  const dailyPending = section?.coverage?.some(({ source, refreshPending }) => (
    (source === 'daily_prices' || source === 'indicators') && refreshPending
  ));
  const pending = earningsPending || dailyPending;
  const noHistory = signalCoverage?.reason === 'no_history'
    || (signalCoverage?.status !== 'unavailable' && signalCoverage?.checkedCount === 0 && Number(signalCoverage.requestedCount) > 0);
  const partialHistory = signalCoverage?.reason === 'partial_history';
  const noHoldings = holdings?.status === 'checked' && holdings.checkedCount === 0;
  const requested = earnings?.requestedCount;
  const verified = earnings?.checkedCount;
  const excluded = earnings?.reasonCounts?.notApplicable;
  const notApplicable = typeof excluded === 'number' && Number.isSafeInteger(excluded) && excluded > 0 ? excluded : 0;
  const applicable = typeof requested === 'number' && Number.isSafeInteger(requested) && requested >= notApplicable ? requested - notApplicable : null;
  const hasCounts = applicable !== null && applicable > 0 && typeof verified === 'number'
    && Number.isSafeInteger(verified) && verified >= 0 && verified <= applicable;
  const providerError = ['provider_unavailable', 'source_error'].includes(earnings?.reason ?? '')
    || Number(earnings?.reasonCounts?.providerUnavailable) > 0;
  const countFormat = new Intl.NumberFormat(language === 'zh' ? 'zh-CN' : 'en-US');
  const incompleteSources = [...new Set([
    ...(section?.unavailableSources ?? []),
    ...(section?.coverage?.filter((item) => item.status !== 'checked' && item.reason !== 'no_history').map((item) => item.source) ?? []),
  ])].flatMap((key) => Object.hasOwn(copy.coverage, key)
    && (!earningsPending || key !== 'earnings') && (!dailyPending || (key !== 'daily_prices' && key !== 'indicators'))
    && (!(partialHistory || noHistory) || key !== 'signals') && (type !== 'weekly' || key !== 'earnings')
    ? [copy.coverage[key as keyof AttentionCopy['coverage']]] : []);
  const loading = !section && !hasError;
  let message: string | null = null;
  if (loading) message = copy.loading;
  else if (!section) message = copy.requestError;
  else if (type === 'weekly' && noHoldings) message = copy.noHoldings;
  else if (type === 'weekly' && !pending) {
    if (requested && applicable === 0) message = copy.weeklyNotApplicable;
    else if (providerError && !rows.length && !verified) message = copy.weeklyProviderError;
    else if (earnings && !rows.length && earnings.status === 'checked' && hasCounts && verified === applicable) message = copy.weeklyConfirmedEmpty;
    else if (earnings && !rows.length) message = verified ? copy.weeklyPartial : copy.weeklyUnverified;
    else if (earnings && earnings.status !== 'checked') message = copy.weeklyPartial;
    else if (section.status === 'unavailable') message = copy.weeklyUnavailable;
    else if (!rows.length) message = copy.weeklyEmpty;
  }
  else if (section.status === 'unavailable' && !pending) message = type === 'attention' ? copy.attentionUnavailable : copy.weeklyUnavailable;
  else if (!rows.length && !pending) {
    if (type === 'weekly') message = copy.weeklyEmpty;
    else if (noHistory) message = copy.noHistory;
    else message = hasWeeklyDuplicate ? copy.otherEmpty : copy.attentionEmpty;
  }

  return (
    <section className={styles.section} aria-labelledby={heading} aria-busy={loading} data-testid={type === 'attention' ? 'home-attention' : 'home-weekly-events'}>
      <header className={styles.header}><Heading id={heading}>{title}</Heading>{footer}</header>
      {message ? <p className={styles.status} role="status">{message}</p> : null}
      {rows.length ? (
        <ul id={listId} className={styles.events}>{rows.map((event) => <li key={event.id}>
          <EventRow event={event} copy={copy} actions={actions} formatter={formatter} onReport={onReport} />
          {type === 'weekly' && event.kind === 'earnings' ? <HomeEventFacts evidence={event.details} details={event.details} kind="earnings"
            language={language} source={event.source} upcoming estimatedDate={event.details.dateCertainty !== 'confirmed'} /> : null}
        </li>)}</ul>
      ) : null}
      {events.length > ITEM_LIMIT ? (
        <button type="button" className={styles.more} aria-controls={listId} aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
          {showAll ? copy.showLess : copy.showMore(events.length - ITEM_LIMIT)}
        </button>
      ) : null}
      {earningsPending ? <p className={styles.status} role="status">{type === 'weekly' && onEarningsRecheck ? copy.weeklyStillPending : copy.earningsPending}</p> : null}
      {type === 'weekly' && hasCounts && earnings?.status !== 'checked' ? (
        <p className={styles.status}>{copy.weeklyCoverage(countFormat.format(verified), countFormat.format(applicable))}</p>
      ) : null}
      {earningsPending && onEarningsRecheck ? <button type="button" className={styles.more} onClick={() => void onEarningsRecheck()}>{copy.recheckEarnings}</button> : null}
      {dailyPending ? <p className={styles.status} role="status">{copy.dailyPending}</p> : null}
      {partialHistory ? <p className={styles.status}>{copy.partialHistory}</p> : null}
      {section?.status === 'partial' && (incompleteSources.length || (type === 'attention' && !pending && !partialHistory && !noHistory)) ? (
        <p className={styles.status}>{copy.partial}{incompleteSources.length ? ` · ${incompleteSources.join(' · ')}` : null}</p>
      ) : null}
    </section>
  );
}

export function HomeAttention({ state, onReport, view = 'all' }: {
  state: HomeAttentionState;
  onReport: (id: number) => void;
  view?: 'all' | 'attention' | 'weekly';
}) {
  const { language, t } = useUiLanguage();
  const copy = COPY[language];
  const { snapshot, hasError, canRecheckPending, refresh } = state;
  const formatter = new Intl.DateTimeFormat(language === 'zh' ? 'zh-CN' : 'en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });
  const actions = buildDecisionActionLabelMap(t);
  const weeklyIds = new Set(distinctEvents(snapshot?.weeklyEvents.items).map((item) => item.id));
  const unavailable = snapshot?.attention.status === 'unavailable' || snapshot?.weeklyEvents.status === 'unavailable';

  return (
    <div className={styles.module} data-focus-card={view === 'attention' || undefined}>
      <div className={view === 'all' ? styles.sections : undefined}>
        {view !== 'weekly' ? <AttentionSection section={snapshot?.attention} skipIds={weeklyIds} title={copy.attention} type="attention" hasError={hasError}
          copy={copy} actions={actions} formatter={formatter} onReport={onReport} language={language} /> : null}
        {view !== 'attention' ? <AttentionSection section={snapshot?.weeklyEvents} title={copy.weekly} type="weekly" hasError={hasError}
          headingAs={view === 'weekly' ? 'h3' : 'h2'}
          footer={snapshot ? <WeekRange week={snapshot.weeklyEvents} checkedAt={snapshot.checkedAt} formatter={formatter} copy={copy} /> : undefined}
          copy={copy} actions={actions} formatter={formatter} onReport={onReport} language={language}
          onEarningsRecheck={canRecheckPending && !hasError ? () => refresh(true) : undefined} /> : null}
      </div>
      {view !== 'weekly' && snapshot ? <HomeAttentionCoverage snapshot={snapshot} language={language}
        onRecheck={canRecheckPending && !hasError && !unavailable ? () => refresh(true) : undefined} /> : null}
      {view !== 'weekly' && (hasError || unavailable) ? (
        <div className={styles.recover}>
          {hasError && snapshot ? <p role="status">{copy.lastCheck}</p> : null}
          <button type="button" onClick={() => void refresh(true)}>{copy.retry}</button>
        </div>
      ) : null}
    </div>
  );
}
