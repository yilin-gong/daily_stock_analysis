import { useId, useMemo } from 'react';
import { ArrowRight } from 'lucide-react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { HistoryItem, ReportType } from '../../types/analysis';
import { cn } from '../../utils/cn';
import { buildDecisionActionLabelMap, getDecisionActionTone } from '../../utils/decisionAction';
import { Badge } from '../common';
import './HomeRecentReports.css';

const RECENT_REPORT_LIMIT = 5;
const REPORT_COPY = {
  zh: {
    title: '最近报告',
    browseBySymbol: '按标的查看',
    loadError: '报告加载失败',
    partialError: '部分报告未能加载',
    types: { simple: '普通', detailed: '标准', full: '完整', brief: '简版', market_review: '大盘复盘' },
  },
  en: {
    title: 'Recent reports',
    browseBySymbol: 'Browse by symbol',
    loadError: 'Unable to load reports',
    partialError: 'Some reports could not be loaded',
    types: { simple: 'Simple', detailed: 'Detailed', full: 'Full', brief: 'Brief', market_review: 'Market review' },
  },
} satisfies Record<'zh' | 'en', {
  title: string;
  browseBySymbol: string;
  loadError: string;
  partialError: string;
  types: Record<ReportType, string>;
}>;

interface HomeRecentReportsProps {
  items: readonly HistoryItem[];
  isLoading?: boolean;
  hasLoadError?: boolean;
  selectedRecordId?: number;
  onSelectReport: (recordId: number) => void;
  onOpenHistory: () => void;
  className?: string;
}

function mostRecentReports(items: readonly HistoryItem[]) {
  const reports = new Map<number, { item: HistoryItem; timestamp: number }>();
  for (const item of items) {
    if (!reports.has(item.id)) {
      const date = Date.parse(item.createdAt);
      reports.set(item.id, { item, timestamp: Number.isNaN(date) ? -Infinity : date });
    }
  }
  return [...reports.values()]
    .sort((left, right) => (right.timestamp - left.timestamp) || (right.item.id - left.item.id))
    .slice(0, RECENT_REPORT_LIMIT);
}

export function HomeRecentReports({
  items,
  isLoading = false,
  hasLoadError = false,
  selectedRecordId,
  onSelectReport,
  onOpenHistory,
  className,
}: HomeRecentReportsProps) {
  const titleId = useId();
  const { language, t } = useUiLanguage();
  const copy = REPORT_COPY[language];
  const actionLabels = buildDecisionActionLabelMap(t);
  const reports = useMemo(() => mostRecentReports(items), [items]);
  const stateMessage = reports.length > 0
    ? (hasLoadError ? copy.partialError : null)
    : (isLoading ? t('history.loading') : hasLoadError ? copy.loadError : t('history.defaultEmptyTitle'));
  const dateFormatters = useMemo(() => {
    const locale = language === 'zh' ? 'zh-CN' : 'en-US';
    return {
      day: new Intl.DateTimeFormat(locale, { year: 'numeric', month: 'short', day: 'numeric' }),
      time: new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }),
    };
  }, [language]);

  return (
    <section className={cn('home-recent-reports', className)} aria-labelledby={titleId} aria-busy={isLoading}>
      <header className="home-recent-reports__header">
        <h2 id={titleId}>{copy.title}</h2>
        <button type="button" className="home-recent-reports__view-all" onClick={onOpenHistory}>
          {copy.browseBySymbol}
          <ArrowRight size={14} aria-hidden="true" />
        </button>
      </header>
      {stateMessage ? <p className="home-recent-reports__state" role="status">{stateMessage}</p> : null}
      {reports.length > 0 ? (
        <ul className="home-recent-reports__list">
          {reports.map(({ item, timestamp }) => {
            const isMarketReview = item.reportType === 'market_review' || item.stockCode === 'MARKET';
            const stockName = item.stockName?.trim();
            const name = isMarketReview && (!stockName || stockName === 'MARKET')
              ? copy.types.market_review : stockName || item.stockCode;
            const symbol = !isMarketReview && name !== item.stockCode ? item.stockCode : undefined;
            const typeLabel = item.reportType && Object.hasOwn(copy.types, item.reportType)
              ? copy.types[item.reportType] : undefined;
            const displayType = typeLabel !== name ? typeLabel : undefined;
            const actionLabel = !isMarketReview && item.action && Object.hasOwn(actionLabels, item.action)
              ? actionLabels[item.action] : undefined;
            const dateTime = Number.isFinite(timestamp) ? dateFormatters.time.format(timestamp) : undefined;
            return (
              <li key={item.id}>
                <button
                  type="button"
                  className="home-recent-reports__row"
                  aria-current={selectedRecordId === item.id ? 'true' : undefined}
                  aria-label={[name, symbol, displayType, dateTime, actionLabel].filter(Boolean).join(', ')}
                  onClick={() => onSelectReport(item.id)}
                >
                  <span className="home-recent-reports__details">
                    <span className="home-recent-reports__name">{name}</span>
                    <span className="home-recent-reports__meta">
                      {symbol ? (
                        <span className="home-recent-reports__symbol">{symbol}</span>
                      ) : null}
                      {displayType ? <span>{displayType}</span> : null}
                      {dateTime ? (
                        <time dateTime={item.createdAt} title={dateTime}>{dateFormatters.day.format(timestamp)}</time>
                      ) : null}
                    </span>
                  </span>
                  {actionLabel ? (
                    <Badge variant={getDecisionActionTone(item.action)} className="home-recent-reports__action">
                      {actionLabel}
                    </Badge>
                  ) : null}
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
