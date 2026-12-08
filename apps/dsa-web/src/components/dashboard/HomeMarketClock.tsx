import { Clock3 } from 'lucide-react';
import { useEffect, useMemo, useState } from 'react';
import type { WatchlistQuotesSnapshot } from '../../api/watchlistQuotes';
import type { WatchlistQuotesState } from '../../hooks/useWatchlistQuotes';
import type { UiLanguage } from '../../i18n/uiText';
import { easternSessionDate, hourTimestamp, NEW_YORK } from '../../utils/stockTechnicalTime';
import { getWatchlistUpdates } from '../../utils/watchlistUpdateSchedule';
import styles from './HomeMarketClock.module.css';

const COPY = {
  zh: {
    us: '纽约时间', cn: '上海时间', eastern: '美东', schedule: '下次自动更新', loading: '正在读取计划…',
    market: { open: '常规交易中', premarket: '盘前交易中', postmarket: '盘后交易中', closed: '休市', unknown: '交易状态待确认' },
    unavailable: '暂时无法确认时间', disabled: '自动更新已关闭', expired: '已到计划时间，等待读取新计划',
    job: { quotes: '常规盘行情', extended: '盘前盘后行情', analysis: '自选分析', review: '收盘复盘' }, join: '、',
  },
  en: {
    us: 'New York time', cn: 'Shanghai time', eastern: 'ET', schedule: 'Next automatic update', loading: 'Loading schedule…',
    market: { open: 'Regular session open', premarket: 'Premarket', postmarket: 'After hours', closed: 'Market closed', unknown: 'Market status unconfirmed' },
    unavailable: 'Time unavailable', disabled: 'Automatic updates are off', expired: 'Scheduled time reached. Waiting for the updated schedule.',
    job: { quotes: 'Regular-session quotes', extended: 'Extended-hours quotes', analysis: 'Watchlist analysis', review: 'Closing review' }, join: ', ',
  },
} as const;

function currentPhase(snapshot: WatchlistQuotesSnapshot, now: number, phaseExpired: boolean) {
  const observed = snapshot.marketState === 'closed' ? snapshot.extendedMarketPhase ?? 'closed' : snapshot.marketState;
  const opensAt = hourTimestamp(snapshot.regularSessionOpenAt);
  const closesAt = hourTimestamp(snapshot.regularSessionCloseAt);
  const sameSession = opensAt < closesAt && easternSessionDate(opensAt) === easternSessionDate(closesAt);

  // A published exchange window can confirm regular trading while the boundary refresh is in flight.
  if (sameSession && opensAt <= now && now < closesAt) return 'open';
  if (phaseExpired || (sameSession && observed === 'open')) return 'unknown';
  return observed;
}

export function HomeMarketClock({ market, language, active, schedule }: {
  market: 'us' | 'cn';
  language: UiLanguage;
  active: boolean;
  schedule?: WatchlistQuotesState;
}) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!active) return;
    let timer: number;
    const tick = () => {
      const current = Date.now();
      setNow(current);
      timer = window.setTimeout(tick, 1_000 - current % 1_000);
    };
    timer = window.setTimeout(tick, 1_000 - Date.now() % 1_000);
    return () => window.clearTimeout(timer);
  }, [active]);

  const copy = COPY[language];
  const { date, clock, planned } = useMemo(() => {
    const locale = language === 'zh' ? 'zh-CN' : 'en-US';
    const timeZone = market === 'us' ? NEW_YORK : 'Asia/Shanghai';
    return {
      date: new Intl.DateTimeFormat(locale, { timeZone, weekday: 'short', month: 'long', day: 'numeric' }),
      clock: new Intl.DateTimeFormat(locale, { timeZone, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }),
      planned: new Intl.DateTimeFormat(locale, { timeZone, year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }),
    };
  }, [language, market]);

  const snapshot = schedule?.snapshot;
  const failed = schedule?.isError;
  const phaseExpired = now >= hourTimestamp(snapshot?.nextMarketPhaseAt);
  const phase = !failed && snapshot ? currentPhase(snapshot, now, phaseExpired) : 'unknown';
  const updates = snapshot && !failed ? getWatchlistUpdates(snapshot).filter(({ kind }) => (
    kind !== 'extended' || phase !== 'open' || snapshot.nextScheduledExtendedRefreshAt !== undefined
  )) : [];
  // Nominal times in an expired phase were projected from the previous session state.
  const next = phaseExpired ? undefined : updates.find(({ at }) => at > now);
  const nextLabels = next ? updates.filter(({ at }) => at === next.at).map(({ kind }) => copy.job[kind]).join(copy.join) : '';
  const disabled = snapshot?.autoQuotesEnabled === false && snapshot.hourlyAnalysisEnabled === false
    && snapshot.afterCloseReviewDelayMinutes === null;
  const status = failed ? copy.unavailable : !snapshot ? copy.loading
    : disabled ? copy.disabled : phaseExpired || updates.length ? copy.expired : copy.unavailable;

  return (
    <div className={styles.block}>
      <div className={styles.topline}>
        {schedule ? <span className={styles.marketState} data-phase={phase} role="status" data-testid="home-market-state">
          <span aria-hidden="true" />{copy.market[phase]}
        </span> : null}
        <div className={styles.clock}>
          <Clock3 size={14} aria-hidden="true" />
          <time dateTime={new Date(now).toISOString()} data-testid="home-live-clock">
            <span>{date.format(now)}</span><strong>{clock.format(now)}</strong>
          </time>
          <span>{copy[market]}</span>
        </div>
      </div>
      {schedule ? <div className={styles.schedule} aria-live="polite" data-testid="home-update-schedule">
        <span>{copy.schedule}</span>
        {next ? <>
          <strong>{nextLabels}</strong>
          <time dateTime={new Date(next.at).toISOString()}>{planned.format(next.at)}{market === 'us' ? ` ${copy.eastern}` : ''}</time>
        </> : <span>{status}</span>}
      </div> : null}
    </div>
  );
}
