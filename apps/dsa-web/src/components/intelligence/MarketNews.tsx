import { useEffect, useId, useState } from 'react';
import { ArrowUpRight } from 'lucide-react';
import { Link, useLocation } from 'react-router-dom';
import {
  MARKET_NEWS_CHANNELS,
  MARKET_NEWS_FEEDS,
  marketNewsApi,
  type MarketNewsChannel,
  type MarketNewsHeadline,
  type MarketNewsSource,
  type MarketNewsSourceType,
} from '../../api/marketNews';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

const MONITOR_ID = 'market-news-sources';
const STORY_LIMIT = 4;
const TEXT = {
  zh: {
    title: '市场快讯', monitor: '快讯来源监测',
    us: '见闻 · 美股', global: '见闻 · 全球', whales: 'Unusual Whales · X', channels: '快讯频道',
    monitorLink: '来源状态', visit: '发布者页面', latestSuccess: '最近成功收录',
    loading: '正在读取已收录快讯', checking: '正在读取来源状态',
    error: '暂时无法读取快讯', sourceError: '暂时无法读取来源状态', retrySources: '重试读取快讯来源',
    cached: '显示上次读取的快讯', empty: '过去两天暂无已收录快讯',
    disabled: '已停用', unconfigured: '尚未配置', unverified: '尚无成功记录',
    collecting: '正在收录', success: '收录成功', failed: '最近收录失败',
    published: '发布', received: '收录', more: '查看更多已收录快讯',
  },
  en: {
    title: 'Market news', monitor: 'News source monitoring',
    us: 'WallstreetCN · US', global: 'WallstreetCN · Global', whales: 'Unusual Whales · X', channels: 'News channels',
    monitorLink: 'Source status', visit: 'Publisher page', latestSuccess: 'Last successful collection',
    loading: 'Loading collected news', checking: 'Loading source status',
    error: 'Unable to read the news archive', sourceError: 'Unable to read source status', retrySources: 'Retry news sources',
    cached: 'Showing the previously loaded entries', empty: 'No collected stories in the past two days',
    disabled: 'Disabled', unconfigured: 'Not configured', unverified: 'No successful collection yet',
    collecting: 'Collecting', success: 'Collection succeeded', failed: 'Latest collection failed',
    published: 'Published', received: 'Collected', more: 'More collected stories',
  },
};

type Copy = typeof TEXT.zh;
type CollectionState<T> = { items: T[] | null; failed: boolean };
const EMPTY: CollectionState<never> = { items: null, failed: false };
const RETRY_CLASS = 'inline-flex min-h-11 items-center rounded-lg px-2 text-sm font-medium text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary';
const LINK_CLASS = 'inline-flex min-h-11 items-center gap-1 rounded-lg text-sm font-medium text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary';
const FORMATTERS = {
  zh: new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'America/New_York', timeZoneName: 'short' }),
  en: new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'America/New_York', timeZoneName: 'short' }),
};

function timestamp(value?: string | null): number | null {
  if (!value || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(value)) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function Time({ value, language }: { value: string | null; language: keyof typeof TEXT }) {
  const parsed = timestamp(value);
  return parsed !== null ? <time dateTime={value ?? undefined}>{FORMATTERS[language].format(parsed)}</time> : null;
}

function publisherLink(value: string, channel: MarketNewsChannel): string | null {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || url.port) return null;
    if (channel === 'whales') {
      const post = /^\/unusual_whales\/status\/(\d+)\/?$/i.exec(url.pathname);
      return url.hostname === 'x.com' && post ? `https://x.com/unusual_whales/status/${post[1]}` : null;
    }
    return ['wallstreetcn.com', 'www.wallstreetcn.com'].includes(url.hostname) && /^\/livenews\/\d+\/?$/.test(url.pathname)
      ? `https://wallstreetcn.com${url.pathname.replace(/\/$/, '')}` : null;
  } catch {
    return null;
  }
}

function recentStories(items: MarketNewsHeadline[], channel: MarketNewsChannel) {
  const unique = new Map<string, MarketNewsHeadline>();
  for (const item of items) {
    if (item.market !== MARKET_NEWS_FEEDS[channel].market || !item.title.trim()) continue;
    const url = publisherLink(item.url, channel);
    if (url && !unique.has(url)) unique.set(url, { ...item, url });
  }
  const order = (item: MarketNewsHeadline) => timestamp(item.publishedAt) ?? timestamp(item.fetchedAt) ?? 0;
  return [...unique.values()].sort((left, right) => order(right) - order(left));
}

function sourceStatus(source: MarketNewsSource | undefined, copy: Copy): string {
  if (!source) return copy.unconfigured;
  if (!source.enabled) return copy.disabled;
  if (source.lastStatus === 'fetching') return copy.collecting;
  if (source.lastStatus === 'failed') return copy.failed;
  if (source.lastStatus === 'success' && timestamp(source.lastFetchedAt) !== null) return copy.success;
  return copy.unverified;
}

function useSources(sourceType: MarketNewsSourceType, refresh: number, active = true) {
  const [sources, setSources] = useState<CollectionState<MarketNewsSource>>(EMPTY);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    void marketNewsApi.getSources(sourceType, controller.signal).then(
      (items) => { if (!controller.signal.aborted) setSources({ items, failed: false }); },
      () => { if (!controller.signal.aborted) setSources((previous) => ({ ...previous, failed: true })); },
    );
    return () => controller.abort();
  }, [sourceType, refresh, active]);
  return sources;
}

function Headlines({ items, language, copy }: { items: MarketNewsHeadline[]; language: keyof typeof TEXT; copy: Copy }) {
  return (
    <ul className="divide-y divide-border/60">
      {items.map((item) => {
        const published = timestamp(item.publishedAt) !== null;
        const when = published ? item.publishedAt : item.fetchedAt;
        return (
          <li key={item.url}>
            <a href={item.url} target="_blank" rel="noopener noreferrer" className="group flex min-h-11 items-start justify-between gap-2 rounded-md py-2.5 focus-visible:outline-2 focus-visible:outline-primary">
              <span className="min-w-0">
                <span className="block break-words text-sm leading-5 text-foreground group-hover:underline">{item.title}</span>
                {timestamp(when) !== null ? <span className="mt-1 block text-xs text-secondary-text">{published ? copy.published : copy.received} <Time value={when} language={language} /></span> : null}
              </span>
              <ArrowUpRight className="mt-0.5 size-3.5 shrink-0 text-secondary-text" aria-hidden="true" />
            </a>
          </li>
        );
      })}
    </ul>
  );
}

export function HomeMarketNews({ headingAs: Heading = 'h2' }: { headingAs?: 'h2' | 'h3' } = {}) {
  const { language, t } = useUiLanguage();
  const copy = TEXT[language];
  const heading = useId();
  const [channel, setChannel] = useState<MarketNewsChannel>('us');
  const [refresh, setRefresh] = useState(0);
  const [results, setResults] = useState<Partial<Record<MarketNewsChannel, CollectionState<MarketNewsHeadline>>>>({});
  const wallstreetSources = useSources('wallstreetcn', refresh, channel !== 'whales');
  const whalesSources = useSources('unusual_whales', refresh, channel === 'whales');

  useEffect(() => {
    const controller = new AbortController();
    void marketNewsApi.getHeadlines(channel, controller.signal).then(
      (items) => {
        if (!controller.signal.aborted) setResults((previous) => ({ ...previous, [channel]: { items: recentStories(items, channel), failed: false } }));
      },
      () => {
        if (!controller.signal.aborted) setResults((previous) => ({ ...previous, [channel]: { items: previous[channel]?.items ?? null, failed: true } }));
      },
    );
    return () => controller.abort();
  }, [channel, refresh]);

  const result = results[channel] ?? EMPTY;
  const sources = channel === 'whales' ? whalesSources : wallstreetSources;
  const source = sources.items?.find((item) => item.market === MARKET_NEWS_FEEDS[channel].market);
  const status = sources.failed ? copy.sourceError : sources.items ? sourceStatus(source, copy) : copy.checking;

  return (
    <section aria-labelledby={heading} className="min-w-0 rounded-2xl border border-border bg-surface px-4 pb-3 pt-2" data-testid="home-market-news">
      <header className="flex flex-wrap items-center justify-between gap-x-3">
        <Heading id={heading} className="text-base font-semibold text-foreground">{copy.title}</Heading>
        <Link to={`/data#${MONITOR_ID}`} className={LINK_CLASS}>{copy.monitorLink}</Link>
      </header>
      <div role="group" aria-label={copy.channels} className="flex flex-wrap gap-2">
        {MARKET_NEWS_CHANNELS.map((market) => (
          <button key={market} type="button" aria-pressed={channel === market} onClick={() => setChannel(market)}
            className="min-h-11 rounded-lg border border-border px-3 text-sm font-medium text-secondary-text hover:bg-hover focus-visible:outline-2 focus-visible:outline-primary aria-pressed:border-primary/70 aria-pressed:bg-primary/10 aria-pressed:text-foreground">
            {copy[market]}
          </button>
        ))}
      </div>
      <p className="my-2 text-xs leading-5 text-secondary-text">
        {status}
        {timestamp(source?.lastFetchedAt) !== null ? <> · {copy.latestSuccess} <Time value={source?.lastFetchedAt ?? null} language={language} /></> : null}
      </p>
      {result.failed || sources.failed ? (
        <div className="flex flex-wrap items-center justify-between gap-x-2 text-sm text-secondary-text">
          {result.failed ? <p role="status">{copy.error}{result.items?.length ? ` · ${copy.cached}` : ''}</p> : null}
          <button type="button" className={RETRY_CLASS} onClick={() => setRefresh((value) => value + 1)}>{t('common.retry')}</button>
        </div>
      ) : null}
      {!result.items && !result.failed ? <p role="status" className="py-2 text-sm text-secondary-text">{copy.loading}</p> : null}
      {result.items?.length ? (
        <>
          <Headlines items={result.items.slice(0, STORY_LIMIT)} language={language} copy={copy} />
          {result.items.length > STORY_LIMIT ? (
            <details key={channel} className="border-t border-border/60">
              <summary className="min-h-11 cursor-pointer rounded-md py-3 text-sm font-medium text-primary focus-visible:outline-2 focus-visible:outline-primary">{copy.more}</summary>
              <Headlines items={result.items.slice(STORY_LIMIT)} language={language} copy={copy} />
            </details>
          ) : null}
        </>
      ) : result.items && !result.failed && source?.enabled && timestamp(source.lastFetchedAt) !== null ? (
        <p role="status" className="py-2 text-sm text-secondary-text">{copy.empty}</p>
      ) : null}
    </section>
  );
}

export function MarketNewsSourceMonitor({ refresh }: { refresh: number }) {
  const { language } = useUiLanguage();
  const { hash } = useLocation();
  const copy = TEXT[language];
  const heading = useId();
  const [retry, setRetry] = useState(0);
  const wallstreetSources = useSources('wallstreetcn', refresh + retry);
  const whalesSources = useSources('unusual_whales', refresh + retry);
  const failed = wallstreetSources.failed || whalesSources.failed;

  useEffect(() => {
    if (hash === `#${MONITOR_ID}`) document.getElementById(MONITOR_ID)?.scrollIntoView?.({ block: 'nearest' });
  }, [hash]);

  return (
    <section id={MONITOR_ID} aria-labelledby={heading} className="scroll-mt-24 rounded-2xl border border-border bg-surface p-4" data-testid="market-news-source-monitor">
      <h2 id={heading} className="text-base font-semibold text-foreground">{copy.monitor}</h2>
      {failed ? (
        <div className="flex flex-wrap items-center gap-x-2 text-sm text-secondary-text">
          <p role="status">{copy.sourceError}</p>
          <button type="button" className={RETRY_CLASS} onClick={() => setRetry((value) => value + 1)}>{copy.retrySources}</button>
        </div>
      ) : null}
      <ul className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {MARKET_NEWS_CHANNELS.map((channel) => {
          const feed = MARKET_NEWS_FEEDS[channel];
          const sources = channel === 'whales' ? whalesSources : wallstreetSources;
          const source = sources.items?.find((item) => item.market === feed.market);
          const status = sources.failed ? copy.sourceError : sources.items ? sourceStatus(source, copy) : copy.checking;
          return (
            <li key={channel} className="min-w-0 rounded-xl border border-border/70 px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-x-2">
                <h3 className="text-sm font-semibold text-foreground">{copy[channel]}</h3>
                <a href={feed.url} target="_blank" rel="noopener noreferrer" aria-label={`${copy[channel]} ${copy.visit}`} className={LINK_CLASS}>
                  {copy.visit}<ArrowUpRight className="size-3.5" aria-hidden="true" />
                </a>
              </div>
              <p className="text-sm text-secondary-text">{status}</p>
              {timestamp(source?.lastFetchedAt) !== null ? (
                <p className="my-1 text-xs text-secondary-text">{copy.latestSuccess} <Time value={source?.lastFetchedAt ?? null} language={language} /></p>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
