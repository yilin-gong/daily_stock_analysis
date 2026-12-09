import { useEffect, useId, useState } from 'react';
import { ArrowDown, ArrowUp, ChevronDown, Minus } from 'lucide-react';
import { usMarketSectorsApi, type UsMarketSector, type UsMarketSectorSnapshot } from '../../api/usMarketSectors';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import styles from './HomeUsSectors.module.css';

const SECTOR_COUNT = 11;
const PRICE_RETRY_MS = 2500;
const NEWS_RETRY_TIMES_MS = [6500, 45000] as const;
const CHINESE_SECTORS: Record<string, string> = {
  communication_services: '通信服务',
  consumer_discretionary: '非必需消费',
  consumer_staples: '必需消费',
  energy: '能源',
  financials: '金融',
  health_care: '医疗保健',
  industrials: '工业',
  information_technology: '信息技术',
  materials: '原材料',
  real_estate: '房地产',
  utilities: '公用事业',
};

const TEXT = {
  zh: {
    title: '美股板块',
    close: '美东收盘',
    coverage: (count: number) => `${count} / ${SECTOR_COUNT} 个板块有行情`,
    breadth: '板块涨跌分布',
    rising: '上涨',
    flat: '持平',
    falling: '下跌',
    leading: '领涨',
    lagging: '领跌',
    noGainer: '所获行情中无上涨',
    noDecliner: '所获行情中无下跌',
    expand: '查看全部板块',
    collapse: '收起板块',
    loading: '正在加载板块行情',
    error: '板块行情加载失败',
    unavailable: '暂无板块行情',
    waiting: '等待最新收盘行情',
    calendarUnavailable: '暂无法确认美股交易日',
    missingPrice: '暂无行情',
    priceSource: '行情来源',
    etfLink: (symbol: string) => `${symbol} ETF 资料`,
    methods: '以 11 只标普 500 行业 ETF 代表板块表现。涨跌幅相对上一交易日收盘。',
    reason: '媒体报道的原因',
    context: '相关报道',
    noReason: '暂无已核实的涨跌原因',
    noNews: '暂无已核实的板块报道',
    newsUnavailable: '板块报道暂不可用',
    newsPending: '正在核实板块报道',
    newsStillPending: '板块报道仍在核实',
    retryNews: '重试板块报道',
    previousClose: '对比收盘日',
  },
  en: {
    title: 'US sectors',
    close: 'ET close',
    coverage: (count: number) => `${count} of ${SECTOR_COUNT} sectors with prices`,
    breadth: 'Sector breadth',
    rising: 'Up',
    flat: 'Flat',
    falling: 'Down',
    leading: 'Top gainer',
    lagging: 'Top decliner',
    noGainer: 'No gains among available prices',
    noDecliner: 'No declines among available prices',
    expand: 'View all sectors',
    collapse: 'Collapse sectors',
    loading: 'Loading sector prices',
    error: 'Unable to load sector prices',
    unavailable: 'Sector prices are unavailable',
    waiting: 'Waiting for the latest closing prices',
    calendarUnavailable: 'Unable to confirm the US trading session',
    missingPrice: 'Price unavailable',
    priceSource: 'Price source',
    etfLink: (symbol: string) => `${symbol} ETF reference`,
    methods: 'Eleven S&P 500 sector ETFs serve as proxies. Returns are relative to the previous session’s close.',
    reason: 'Publisher-reported cause',
    context: 'Related coverage',
    noReason: 'No verified explanation for the move',
    noNews: 'No verified sector coverage',
    newsUnavailable: 'Sector coverage is unavailable',
    newsPending: 'Verifying sector coverage',
    newsStillPending: 'Sector coverage is still being verified',
    retryNews: 'Retry sector coverage',
    previousClose: 'Previous close',
  },
};

type PanelState = UsMarketSectorSnapshot | { status: 'loading' | 'error' };

function externalUrl(value?: string | null): string | undefined {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    return (url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password ? url.href : undefined;
  } catch {
    return undefined;
  }
}

function sessionDate(value?: string | null): Date | null {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const date = new Date(`${value}T12:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value ? date : null;
}

function sectorMove(sector: UsMarketSector, asOfDate: string | null): number | null {
  const move = sector.changePct;
  return sector.status === 'available' && asOfDate && sector.asOfDate === asOfDate
    && [sector.close, sector.previousClose].every((price) => typeof price === 'number' && Number.isFinite(price) && price > 0)
    && typeof move === 'number' && Number.isFinite(move) ? move : null;
}

export function HomeUsSectors({ active, headingAs: Heading = 'h2' }: { active: boolean; headingAs?: 'h2' | 'h3' }) {
  const { language, t } = useUiLanguage();
  const text = TEXT[language];
  const headingId = useId();
  const coverageId = useId();
  const listId = useId();
  const [state, setState] = useState<PanelState>({ status: 'loading' });
  const [retry, setRetry] = useState({ newsOnly: false });
  const [newsRetryAvailable, setNewsRetryAvailable] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const SectorHeading = Heading === 'h3' ? 'h4' : 'h3';

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let retryTimer: number | undefined;
    let canRetryPrices = true;
    let newsPendingSince: number | null = null;
    let nextNewsRetry = 0;

    const retryPendingNews = () => {
      const targetTime = NEWS_RETRY_TIMES_MS[nextNewsRetry];
      if (retry.newsOnly || targetTime === undefined) {
        setNewsRetryAvailable(true);
        return;
      }
      nextNewsRetry += 1;
      retryTimer = window.setTimeout(() => void load(), Math.max(0, (newsPendingSince ?? Date.now()) + targetTime - Date.now()));
    };

    const load = async () => {
      try {
        const snapshot = await usMarketSectorsApi.getSnapshot(controller.signal);
        if (controller.signal.aborted) return;
        setState(snapshot);
        setNewsRetryAvailable(false);
        const newsPending = snapshot.sectors.some(({ newsStatus }) => newsStatus === 'pending');
        newsPendingSince = newsPending ? newsPendingSince ?? Date.now() : null;
        if (canRetryPrices && snapshot.reason === 'refresh_in_progress') {
          canRetryPrices = false;
          retryTimer = window.setTimeout(() => void load(), PRICE_RETRY_MS);
        } else if (newsPending) {
          retryPendingNews();
        }
      } catch {
        if (!controller.signal.aborted) {
          setState((previous) => 'sectors' in previous && previous.sectors.length > 0 ? previous : { status: 'error' });
          if (newsPendingSince !== null || retry.newsOnly) retryPendingNews();
        }
      }
    };
    void load();
    return () => {
      controller.abort();
      window.clearTimeout(retryTimer);
    };
  }, [active, retry]);

  const locale = language === 'zh' ? 'zh-CN' : 'en-US';
  const dateFormat = new Intl.DateTimeFormat(locale, { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' });
  const articleFormat = new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', timeZone: 'America/New_York' });
  const percentages = new Intl.NumberFormat(locale, { style: 'percent', signDisplay: 'exceptZero', minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const snapshot = 'sectors' in state ? state : null;
  const asOfDate = snapshot?.asOfDate ?? null;
  const closeDate = sessionDate(asOfDate);
  const previousCloseDate = sessionDate(snapshot?.previousSessionDate);
  const rows = (snapshot?.sectors ?? []).map((sector) => ({
    sector,
    name: language === 'zh' ? CHINESE_SECTORS[sector.sectorId] ?? sector.name : sector.name,
    move: closeDate ? sectorMove(sector, asOfDate) : null,
  })).sort((left, right) => (right.move ?? -Infinity) - (left.move ?? -Infinity));
  const available = rows.filter((row) => row.move !== null);
  const rising = available.filter(({ move }) => (move ?? 0) > 0).length;
  const falling = available.filter(({ move }) => (move ?? 0) < 0).length;
  const breadth = [
    { direction: 'up', label: text.rising, count: rising, Icon: ArrowUp },
    { direction: 'flat', label: text.flat, count: available.length - rising - falling, Icon: Minus },
    { direction: 'down', label: text.falling, count: falling, Icon: ArrowDown },
  ];
  const leader = available[0];
  const laggard = available.at(-1);
  const stateMessage = state.status === 'loading' ? text.loading
    : state.status === 'error' ? text.error
      : snapshot?.reason === 'trading_calendar_unavailable' ? text.calendarUnavailable
        : snapshot?.reason === 'awaiting_daily_bars' || snapshot?.reason === 'refresh_in_progress' ? text.waiting
          : available.length === 0 ? text.unavailable : null;
  const canRetryMissingPrices = state.status === 'error' || Boolean(stateMessage && snapshot && available.length < SECTOR_COUNT);
  const canRetryPendingNews = newsRetryAvailable && snapshot?.sectors.some(({ newsStatus }) => newsStatus === 'pending');
  const hasUnavailableNews = available.length > 0 && available.every(({ sector }) => sector.newsStatus === 'unavailable');
  const canRetryNews = canRetryPendingNews || hasUnavailableNews;

  const onRetry = (newsOnly: boolean) => {
    if (!active) return;
    if (!newsOnly) setState({ status: 'loading' });
    setNewsRetryAvailable(false);
    setRetry({ newsOnly });
  };

  return (
    <section className={styles.panel} aria-labelledby={headingId} data-testid="home-us-sectors" aria-busy={state.status === 'loading'}>
      <header className={styles.heading}>
        <Heading id={headingId}>{text.title}</Heading>
        {closeDate && <time dateTime={asOfDate ?? undefined}>{dateFormat.format(closeDate)} · {text.close}</time>}
      </header>
      {snapshot && <p id={coverageId} className={styles.coverage}>{text.coverage(available.length)}</p>}
      {available.length > 0 && (
        <div
          role="group"
          aria-label={text.breadth}
          aria-describedby={coverageId}
          className={styles.breadth}
          data-testid="home-sector-breadth"
        >
          <dl className={styles.breadthCounts}>
            {breadth.map(({ direction, label, count, Icon }) => (
              <div key={direction} data-direction={direction}>
                <dt><Icon size={12} aria-hidden="true" />{label}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
          <div className={styles.breadthBar} aria-hidden="true">
            {breadth.filter(({ count }) => count > 0).map(({ direction, count }) => (
              <span key={direction} data-direction={direction} style={{ width: `${count / SECTOR_COUNT * 100}%` }} />
            ))}
          </div>
        </div>
      )}
      {available.length > 0 && (
        <dl className={styles.overview}>
          {[
            { row: (leader?.move ?? 0) > 0 ? leader : null, title: text.leading, empty: text.noGainer, Icon: ArrowUp, direction: 'up' },
            { row: (laggard?.move ?? 0) < 0 ? laggard : null, title: text.lagging, empty: text.noDecliner, Icon: ArrowDown, direction: 'down' },
          ].map(({ row, title, empty, Icon, direction }) => (
            <div className={styles.overviewRow} key={direction}>
              <dt><Icon size={14} aria-hidden="true" />{title}</dt>
              <dd>
                {row && row.move !== null ? (
                  <><span>{row.name}</span><strong data-direction={direction}>{percentages.format(row.move / 100)}</strong></>
                ) : <span className={styles.emptyDirection}>{empty}</span>}
              </dd>
            </div>
          ))}
        </dl>
      )}
      {(stateMessage || canRetryNews) && (
        <div className={styles.status}>
          <p role="status">{stateMessage ?? (canRetryPendingNews ? text.newsStillPending : text.newsUnavailable)}</p>
          {(canRetryMissingPrices || canRetryNews) && (
            <button type="button" aria-label={canRetryMissingPrices ? undefined : text.retryNews} onClick={() => onRetry(!canRetryMissingPrices)}>
              {t('common.retry')}
            </button>
          )}
        </div>
      )}
      {rows.length > 0 && (
        <button type="button" className={styles.toggle} aria-expanded={expanded} aria-controls={listId} onClick={() => setExpanded((wasOpen) => !wasOpen)}>
          {expanded ? text.collapse : text.expand}
          <ChevronDown size={15} aria-hidden="true" />
        </button>
      )}
      <div id={listId} hidden={!expanded}>
        {expanded && (
          <>
            <p className={styles.method}>
              {text.methods}{previousCloseDate && <> {text.previousClose}{' '}<time dateTime={snapshot?.previousSessionDate ?? undefined}>{dateFormat.format(previousCloseDate)}</time></>}
            </p>
            <ul className={styles.sectors}>
              {rows.map(({ sector, name, move }) => {
                const etfUrl = externalUrl(sector.sourceUrl);
                const priceUrl = move !== null ? externalUrl(sector.priceSourceUrl) : undefined;
                const provider = move === null ? null : sector.provider === 'alpaca_sip' ? 'Alpaca SIP'
                  : sector.provider === 'yfinance' ? 'Yahoo Finance' : null;
                const headlines = (sector.newsEvidence ?? []).flatMap((article) => {
                  const href = externalUrl(article.url);
                  return href && article.title.trim() && ['reported_explanation', 'context'].includes(article.relationship)
                    ? [{ ...article, href }] : [];
                });
                const hasReason = headlines.some((article) => article.relationship === 'reported_explanation');

                return (
                  <li key={sector.sectorId} className={styles.sector}>
                    <div className={styles.sectorHeading}>
                      <SectorHeading>{name}</SectorHeading>
                      <strong data-direction={move !== null && move !== 0 ? (move > 0 ? 'up' : 'down') : undefined}>
                        {move !== null ? percentages.format(move / 100) : text.missingPrice}
                      </strong>
                    </div>
                    <div className={styles.sources}>
                      {etfUrl ? <a href={etfUrl} target="_blank" rel="noopener noreferrer" aria-label={text.etfLink(sector.symbol)}>{sector.symbol}</a> : <span>{sector.symbol}</span>}
                      {priceUrl ? <a href={priceUrl} target="_blank" rel="noopener noreferrer">{provider ?? text.priceSource}</a> : provider}
                    </div>
                    {!hasReason && (
                      <p className={styles.noEvidence}>
                        {sector.newsStatus === 'pending' ? text.newsPending
                          : sector.newsStatus === 'unavailable' ? text.newsUnavailable
                            : headlines.length > 0 ? text.noReason : text.noNews}
                      </p>
                    )}
                    {headlines.length > 0 && (
                      <ul className={styles.evidence}>
                        {headlines.map((headline) => {
                          const publishedDate = headline.publishedAt ? new Date(headline.publishedAt) : null;
                          const dateLabel = publishedDate && Number.isFinite(publishedDate.getTime())
                            ? (sessionDate(headline.publishedAt) ? dateFormat : articleFormat).format(publishedDate) : null;
                          return (
                            <li key={headline.href}>
                              <div className={styles.articleMeta}>
                                <strong>{headline.relationship === 'reported_explanation' ? text.reason : text.context}</strong>
                                {headline.publisher && <span>{headline.publisher}</span>}
                                {dateLabel && <time dateTime={headline.publishedAt ?? undefined}>{dateLabel}</time>}
                              </div>
                              <a href={headline.href} target="_blank" rel="noopener noreferrer">{headline.title}</a>
                              {headline.summary && <p>{headline.summary}</p>}
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </div>
    </section>
  );
}
