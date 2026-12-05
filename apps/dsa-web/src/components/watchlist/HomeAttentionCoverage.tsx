import { ChevronDown } from 'lucide-react';
import { useState } from 'react';
import type { HomeAttentionSnapshot, HomeEventCoverage } from '../../api/homeAttention';
import type { UiLanguage } from '../../i18n/uiText';
import styles from './HomeAttention.module.css';

const COPY = {
  zh: {
    title: '数据覆盖与缺口', universe: '持仓与自选', holdings: '本周持仓',
    daily: '日线', indicators: '量能与均线指标', signals: 'AI 建议历史', earnings: '财报日历',
    close: '最近完成收盘价', crossover: '20 日均线交叉检查', volume: '放量检查',
    combined: '可同时核对均线和放量', comparable: '近 7 天建议可比较', verified: '已核实日期或确认无事件',
    unavailable: '暂不可用', unrecorded: '未记录覆盖数量', emptyScope: '没有待核对的标的',
    session: '最近完成交易日', pending: '正在补齐日线',
    recheck: '重新检查覆盖', rechecking: '正在重新检查…',
    reasons: {
      missingLatestClose: '缺少最近收盘价', incompleteLatestClose: '最近日线未确认收盘',
      insufficientHistory: '历史日线不足', incompatiblePriceBasis: '价格口径不一致', missingVolume: '缺少成交量',
      incompatibleVolumeBasis: '成交量口径不一致', splitInWindow: '样本内有拆股', splitHistoryUnavailable: '拆股记录未核实',
      noReports: '无近 180 天保存报告', noRecentReports: '近 7 天无报告', noRecommendations: '近期报告无可用建议',
      noComparableHistory: '有近期建议，缺少可比较的前一份', unchanged: '建议未变化', changed: '建议有变化',
      confirmedDate: '已确认财报日期', confirmedNoEvent: '确认范围内无事件', estimatedDate: '仅有估算日期',
      notApplicable: '不适用公司财报', pending: '日期核实中', stale: '日历缓存已过期',
      unverified: '未能核实日期', providerUnavailable: '财报数据源不可用',
    },
  },
  en: {
    title: 'Data coverage and gaps', universe: 'Holdings and watchlist', holdings: 'This week’s holdings',
    daily: 'Daily prices', indicators: 'Volume and moving-average checks', signals: 'AI recommendation history', earnings: 'Earnings calendar',
    close: 'Latest completed closes', crossover: '20-day crossover checks', volume: 'Volume spike checks',
    combined: 'Both indicator checks available', comparable: 'Comparable recommendations within 7 days', verified: 'Verified dates or confirmed no events',
    unavailable: 'Unavailable', unrecorded: 'Coverage counts not recorded', emptyScope: 'No symbols to check',
    session: 'Latest completed trading session', pending: 'Filling missing daily bars',
    recheck: 'Recheck coverage', rechecking: 'Rechecking…',
    reasons: {
      missingLatestClose: 'Missing latest close', incompleteLatestClose: 'Latest bar has no confirmed close',
      insufficientHistory: 'Insufficient daily history', incompatiblePriceBasis: 'Inconsistent price bases', missingVolume: 'Missing volume',
      incompatibleVolumeBasis: 'Inconsistent volume bases', splitInWindow: 'Stock split in sample window', splitHistoryUnavailable: 'Split history unverified',
      noReports: 'No saved reports in 180 days', noRecentReports: 'No report within 7 days', noRecommendations: 'No usable recommendation in recent report',
      noComparableHistory: 'Recent recommendation with no comparable earlier one', unchanged: 'Recommendation unchanged', changed: 'Recommendation changed',
      confirmedDate: 'Confirmed earnings date', confirmedNoEvent: 'Confirmed no event in the period', estimatedDate: 'Estimated date only',
      notApplicable: 'Corporate earnings do not apply', pending: 'Date verification pending', stale: 'Stale calendar cache',
      unverified: 'Date unverified', providerUnavailable: 'Earnings provider unavailable',
    },
  },
} as const;

type CoverageCopy = (typeof COPY)[UiLanguage];
type Metric = { label: string; count?: number | null };
const CLOSE_REASONS = new Set(['missingLatestClose', 'incompleteLatestClose']);

function validCount(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function CoverageRow({ title, coverage, metrics, copy, reasonFilter, date, pending }: {
  title: string;
  coverage: HomeEventCoverage;
  metrics: Metric[];
  copy: CoverageCopy;
  reasonFilter?: (reason: string) => boolean;
  date?: string | null;
  pending?: boolean;
}) {
  const { requestedCount, reasonCounts, status } = coverage;
  const verifiedMetrics = metrics.filter(({ count }) => validCount(count) && validCount(requestedCount) && count <= requestedCount);
  const reasons = Object.entries(reasonCounts ?? {}).flatMap(([key, count]) => {
    const label = Object.hasOwn(copy.reasons, key) ? copy.reasons[key as keyof CoverageCopy['reasons']] : null;
    return label && validCount(count) && count > 0 && (!validCount(requestedCount) || count <= requestedCount)
      && (reasonFilter?.(key) ?? true) ? [{ key, label, count }] : [];
  });
  const statusText = requestedCount === 0 ? copy.emptyScope : status === 'unavailable' ? copy.unavailable : copy.unrecorded;
  return (
    <li className={styles.coverageRow}>
      <h4>{title}</h4>
      {date ? <p className={styles.coverageDate}>{copy.session} <time dateTime={date}>{date}</time></p> : null}
      {pending ? <p className={styles.coverageDate}>{copy.pending}</p> : null}
      {verifiedMetrics.length && requestedCount !== 0 ? (
        <dl className={styles.coverageFacts}>{verifiedMetrics.map(({ label, count }) => (
          <div key={label}><dt>{label}</dt><dd>{count}/{requestedCount}</dd></div>
        ))}</dl>
      ) : <p className={styles.coverageDate}>{statusText}</p>}
      {reasons.length ? (
        <dl className={styles.coverageFacts}>{reasons.map(({ key, label, count }) => (
          <div key={key}><dt>{label}</dt><dd>{count}</dd></div>
        ))}</dl>
      ) : null}
    </li>
  );
}

function ScopeCoverage({ title, rows, copy }: { title: string; rows: HomeEventCoverage[]; copy: CoverageCopy }) {
  const daily = rows.find((row) => row.source === 'daily_prices');
  const indicators = rows.find((row) => row.source === 'indicators') ?? daily;
  const signals = rows.find((row) => row.source === 'signals');
  const earnings = rows.find((row) => row.source === 'earnings');
  if (!daily && !indicators && !signals && !earnings) return null;

  return (
    <section className={styles.coverageScope} aria-label={title}>
      <h3>{title}</h3>
      <ul className={styles.coverageList}>
        {daily ? <CoverageRow title={copy.daily} coverage={daily} copy={copy} date={daily.asOfSession}
          pending={daily.refreshPending}
          metrics={[{ label: copy.close, count: daily.latestCloseCheckedCount }]}
          reasonFilter={(reason) => CLOSE_REASONS.has(reason)} /> : null}
        {indicators ? <CoverageRow title={copy.indicators} coverage={indicators} copy={copy}
          metrics={[
            { label: copy.crossover, count: indicators.closeCheckedCount },
            { label: copy.volume, count: indicators.volumeCheckedCount },
            { label: copy.combined, count: indicators.checkedCount },
          ]}
          reasonFilter={(reason) => !CLOSE_REASONS.has(reason)} /> : null}
        {signals ? <CoverageRow title={copy.signals} coverage={signals} copy={copy}
          metrics={[{ label: copy.comparable, count: signals.checkedCount }]} /> : null}
        {earnings ? <CoverageRow title={copy.earnings} coverage={earnings} copy={copy}
          metrics={[{ label: copy.verified, count: earnings.checkedCount }]} /> : null}
      </ul>
    </section>
  );
}

export function HomeAttentionCoverage({ snapshot, language, onRecheck }: {
  snapshot: HomeAttentionSnapshot;
  language: UiLanguage;
  onRecheck?: () => Promise<void>;
}) {
  const copy = COPY[language];
  const [rechecking, setRechecking] = useState(false);
  const { attention, weeklyEvents } = snapshot;
  const hasDiagnostics = [attention, weeklyEvents].some(({ coverage }) => (
    coverage?.some(({ source }) => source !== 'holdings' && source !== 'watchlist')
  ));
  if (!hasDiagnostics) return null;

  const recheck = async () => {
    if (!onRecheck || rechecking) return;
    setRechecking(true);
    try {
      await onRecheck();
    } finally {
      setRechecking(false);
    }
  };

  return (
    <details className={styles.coverage} data-testid="home-attention-coverage">
      <summary>{copy.title}<ChevronDown size={14} aria-hidden="true" /></summary>
      <div className={styles.coverageBody}>
        <ScopeCoverage title={copy.universe} rows={attention.coverage ?? []} copy={copy} />
        <ScopeCoverage title={copy.holdings} rows={weeklyEvents.coverage ?? []} copy={copy} />
      </div>
      {onRecheck ? <button type="button" className={styles.more} disabled={rechecking} onClick={() => void recheck()}>
        {rechecking ? copy.rechecking : copy.recheck}
      </button> : null}
    </details>
  );
}
