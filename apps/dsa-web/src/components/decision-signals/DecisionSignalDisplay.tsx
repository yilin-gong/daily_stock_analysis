import type React from 'react';
import { PanelRightOpen } from 'lucide-react';
import { Badge, Card, JsonViewer } from '../common';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiTextKey } from '../../i18n/uiText';
import type {
  DecisionSignalFeedbackItem,
  DecisionSignalFeedbackValue,
  DecisionSignalItem,
  DecisionSignalMarket,
  DecisionSignalOutcomeItem,
  DecisionSignalOutcomeValue,
  DecisionSignalStatus,
} from '../../types/decisionSignals';
import type { PortfolioPositionDecisionSignal, PortfolioPositionDecisionSignalState } from '../../types/portfolio';
import {
  buildDecisionActionLabelMap,
  getDecisionActionLabel,
  getDecisionActionTone,
  type DecisionActionTone,
} from '../../utils/decisionAction';
import { cn } from '../../utils/cn';
import { formatDecisionSignalDate, formatDecisionSignalTime } from '../../utils/decisionSignalTime';
import { getDecisionProfile, getDecisionProfileLabel, getDecisionSignalProfileLabel } from '../../utils/decisionSignalProfile';
import {
  getDecisionSignalForecastSource,
  getDecisionSignalHorizonLabel,
  getDecisionSignalMarketLabel,
  getDecisionSignalMarketPhaseLabel,
  getDecisionSignalPlanQualityLabel,
  getDecisionSignalRecordedHorizon,
  getDecisionSignalReviewDirection,
} from '../../utils/decisionSignalLabels';

type BadgeVariant = 'default' | 'success' | 'warning' | 'danger' | 'info' | 'history';

const STATUS_LABEL_KEYS: Record<DecisionSignalStatus, UiTextKey> = {
  active: 'decisionSignals.active',
  expired: 'decisionSignals.expired',
  invalidated: 'decisionSignals.invalidated',
  closed: 'decisionSignals.closed',
  archived: 'decisionSignals.archived',
};

const STATUS_VARIANTS: Record<DecisionSignalStatus, BadgeVariant> = {
  active: 'success',
  expired: 'warning',
  invalidated: 'danger',
  closed: 'default',
  archived: 'history',
};

const ACTION_VARIANTS: Record<DecisionActionTone, BadgeVariant> = {
  success: 'success',
  warning: 'warning',
  danger: 'danger',
  default: 'default',
};

const OUTCOME_VARIANTS: Record<DecisionSignalOutcomeValue, BadgeVariant> = {
  hit: 'success',
  miss: 'danger',
  neutral: 'warning',
};

const OUTCOME_REASON_KEYS: Record<string, UiTextKey> = {
  window_not_due: 'decisionSignals.outcomeReason.waiting',
  missing_anchor_price: 'decisionSignals.outcomeReason.anchorPrice',
  invalid_anchor_price: 'decisionSignals.outcomeReason.anchorPrice',
  insufficient_forward_bars: 'decisionSignals.outcomeReason.forwardPrices',
  missing_end_close: 'decisionSignals.outcomeReason.forwardPrices',
  invalid_end_close: 'decisionSignals.outcomeReason.forwardPrices',
  invalid_price_window: 'decisionSignals.outcomeReason.invalidPriceWindow',
  inconsistent_price_basis: 'decisionSignals.outcomeReason.inconsistentPriceBasis',
  incomplete_daily_bar: 'decisionSignals.outcomeReason.incompleteDailyBar',
  trading_calendar_unavailable: 'decisionSignals.outcomeReason.calendar',
  anchor_not_trading_session: 'decisionSignals.outcomeReason.nonTradingDay',
  non_directional_action: 'decisionSignals.outcomeReason.direction',
  unsupported_horizon: 'decisionSignals.outcomeReason.horizon',
  missing_anchor_date: 'decisionSignals.outcomeReason.anchorDate',
};

const PRICE_CURRENCIES: Record<DecisionSignalMarket, string> = {
  cn: 'CNY', hk: 'HKD', us: 'USD', jp: 'JPY', kr: 'KRW', tw: 'TWD',
};

function formatNumber(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '-';
  return Number(value).toFixed(2).replace(/\.?0+$/, '');
}

function withPriceCurrency(value: string, market: DecisionSignalMarket): string {
  const currency = PRICE_CURRENCIES[market];
  return value === '-' || !currency ? value : `${value} ${currency}`;
}

function formatPercent(value: number | null | undefined): string {
  const number = formatNumber(value);
  return number === '-' ? number : `${number}%`;
}

function formatConfidence(value: number | null | undefined): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 100) return '-';
  const normalized = Math.abs(value) <= 1 ? value * 100 : value;
  return `${formatNumber(normalized)}%`;
}

function formatEntryRange(item: DecisionSignalItem): string {
  const hasLow = item.entryLow !== null && item.entryLow !== undefined;
  const hasHigh = item.entryHigh !== null && item.entryHigh !== undefined;
  if (hasLow && hasHigh) {
    return item.entryLow === item.entryHigh
      ? formatNumber(item.entryLow)
      : `${formatNumber(item.entryLow)} - ${formatNumber(item.entryHigh)}`;
  }
  if (hasLow) return formatNumber(item.entryLow);
  if (hasHigh) return formatNumber(item.entryHigh);
  return '-';
}

function formatJsonish(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === 'string') return value.trim() || null;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function asJsonViewerData(value: unknown): Record<string, unknown> | unknown[] | null {
  if (Array.isArray(value)) return value;
  if (value && typeof value === 'object') return value as Record<string, unknown>;
  return null;
}

function getActionLabel(item: Pick<DecisionSignalItem, 'action' | 'actionLabel'>, t: (key: UiTextKey) => string): string {
  return getDecisionActionLabel(
    item.action,
    item.actionLabel,
    null,
    t('decisionSignals.action'),
    buildDecisionActionLabelMap(t),
  ) ?? t('decisionSignals.action');
}

function getActionVariant(item: Pick<DecisionSignalItem, 'action' | 'actionLabel'>): BadgeVariant {
  return ACTION_VARIANTS[getDecisionActionTone(item.action, item.actionLabel, null)];
}

function getOutcomeLabel(value: DecisionSignalOutcomeValue | null | undefined, t: (key: UiTextKey) => string): string {
  if (!value) return '-';
  const key = `decisionSignals.outcome.${value}` as UiTextKey;
  return t(key);
}

function getFeedbackLabel(value: DecisionSignalFeedbackValue | null | undefined, t: (key: UiTextKey) => string): string {
  if (!value) return t('decisionSignals.feedbackNone');
  const key = `decisionSignals.feedback.${value}` as UiTextKey;
  return t(key);
}

function hasDisplayValue(value: string): boolean {
  return value !== '-';
}

type SignalMetricTone = 'default' | 'success' | 'warning' | 'danger';

const metricToneClass: Record<SignalMetricTone, string> = {
  default: 'text-foreground',
  success: 'text-success',
  warning: 'text-warning',
  danger: 'text-danger',
};

type SignalMetricProps = {
  label: string;
  value: string;
  tone?: SignalMetricTone;
};

const SignalMetric: React.FC<SignalMetricProps> = ({ label, value, tone = 'default' }) => (
  <div className="min-w-0 rounded-xl border border-border/60 bg-elevated/45 px-3 py-2">
    <p className="break-words text-[11px] text-muted-text">{label}</p>
    <p className={cn('mt-1 break-words text-sm font-semibold tabular-nums', metricToneClass[tone])}>{value}</p>
  </div>
);

type SignalTextTone = 'default' | 'warning' | 'danger' | 'info';

const textToneClass: Record<SignalTextTone, string> = {
  default: 'border-border/55 bg-elevated/35 text-secondary-text',
  warning: 'border-warning/25 bg-warning/10 text-warning',
  danger: 'border-danger/25 bg-danger/10 text-danger',
  info: 'border-cyan/25 bg-cyan/10 text-cyan',
};

type SignalTextBlockProps = {
  label: string;
  value?: string | null;
  tone?: SignalTextTone;
  clamp?: boolean;
};

const SignalTextBlock: React.FC<SignalTextBlockProps> = ({ label, value, tone = 'default', clamp = true }) => {
  const normalized = value?.trim();
  if (!normalized) return null;
  return (
    <div className={cn('rounded-xl border px-3 py-2.5', textToneClass[tone])}>
      <p className="text-[11px] font-medium text-current/80">{label}</p>
      <p className={cn('mt-1 text-sm leading-5 text-current', clamp ? 'line-clamp-2' : 'whitespace-pre-wrap')}>
        {normalized}
      </p>
    </div>
  );
};

type DecisionSignalCardProps = {
  item: DecisionSignalItem;
  onSelect?: (item: DecisionSignalItem) => void;
  selected?: boolean;
};

export const DecisionSignalCard: React.FC<DecisionSignalCardProps> = ({ item, onSelect, selected = false }) => {
  const { language, t } = useUiLanguage();
  const actionLabel = getActionLabel(item, t);
  const profileLabel = getDecisionSignalProfileLabel(item, t);
  const interactive = Boolean(onSelect);
  const entryRange = withPriceCurrency(formatEntryRange(item), item.market);
  const pricePlanItems = [
    { label: t('decisionSignals.entryRange'), value: entryRange, tone: 'default' as const },
    { label: t('decisionSignals.stopLoss'), value: withPriceCurrency(formatNumber(item.stopLoss), item.market), tone: 'danger' as const },
    { label: t('decisionSignals.targetPrice'), value: withPriceCurrency(formatNumber(item.targetPrice), item.market), tone: 'success' as const },
  ].filter((entry) => hasDisplayValue(entry.value));
  const className = cn(
    'block w-full rounded-2xl border bg-card/75 p-4 text-left',
    interactive ? 'transition-colors hover:border-cyan/40 hover:bg-hover/70' : '',
    selected ? 'border-cyan/50 bg-cyan/10' : 'border-border/70',
  );
  const content = (
    <>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={getActionVariant(item)}>{actionLabel}</Badge>
            <Badge variant={STATUS_VARIANTS[item.status]}>{t(STATUS_LABEL_KEYS[item.status])}</Badge>
            <Badge variant="info">{t('decisionSignals.profile')}: {profileLabel}</Badge>
            <span className="font-mono text-sm text-secondary-text">{item.stockCode}</span>
          </div>
          <h3 className="mt-2 text-base font-semibold text-foreground">
            {item.stockName || item.stockCode}
          </h3>
          <p data-testid="decision-signal-origin" className="mt-1 break-words text-xs text-secondary-text">{getDecisionSignalForecastSource(item, t)}</p>
        </div>
        <div className="text-right text-xs text-secondary-text">
          <div>{getDecisionSignalMarketLabel(item.market, t)}</div>
          <div className="mt-1">{formatDecisionSignalTime(item.createdAt, language)}</div>
        </div>
      </div>

      <div className="mt-4 grid grid-cols-3 gap-2">
        <SignalMetric label={t('decisionSignals.score')} value={formatNumber(item.score)} />
        <SignalMetric label={t('decisionSignals.confidence')} value={formatConfidence(item.confidence)} />
        <SignalMetric label={t('decisionSignals.horizon')} value={getDecisionSignalRecordedHorizon(item.horizon, t)} />
      </div>

      {pricePlanItems.length > 0 ? (
        <div className="mt-3 rounded-xl border border-border/60 bg-elevated/35 px-3 py-2.5">
          <div className="grid gap-2 sm:grid-cols-3">
            {pricePlanItems.map((entry) => (
              <div key={entry.label} className="min-w-0">
                <p className="truncate text-[11px] text-muted-text">{entry.label}</p>
                <p className={cn('mt-1 truncate text-sm font-semibold tabular-nums', metricToneClass[entry.tone])}>
                  {entry.value}
                </p>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      <div className="mt-3 grid gap-2">
        <SignalTextBlock label={t('decisionSignals.reason')} value={item.reason} />
        <SignalTextBlock label={t('decisionSignals.catalystSummary')} value={item.catalystSummary} tone="info" />
        <SignalTextBlock label={t('decisionSignals.watchConditions')} value={item.watchConditions} />
        <SignalTextBlock label={t('decisionSignals.riskSummary')} value={item.riskSummary} tone="warning" />
        <SignalTextBlock label={t('decisionSignals.invalidation')} value={item.invalidation} tone="danger" />
      </div>

      <div className="mt-3 flex flex-wrap gap-2 text-xs text-muted-text">
        <span>{t('decisionSignals.planQuality')}: {getDecisionSignalPlanQualityLabel(item.planQuality, t)}</span>
        <span>{t('decisionSignals.marketPhase')}: {getDecisionSignalMarketPhaseLabel(item.marketPhase, t)}</span>
        <span>{t('decisionSignals.expiresAt')}: {formatDecisionSignalTime(item.expiresAt, language)}</span>
        {item.sourceReportId ? <span>{t('decisionSignals.sourceReport')}: #{item.sourceReportId}</span> : null}
      </div>
    </>
  );

  if (!interactive) {
    return <div className={className}>{content}</div>;
  }

  return (
    <div className={className}>
      {content}
      <div className="mt-4 flex justify-end">
        <button
          type="button"
          onClick={() => onSelect?.(item)}
          className="btn-secondary inline-flex min-h-11 items-center gap-1.5 !px-3 !py-1.5 !text-xs"
          aria-label={t('decisionSignals.viewDetailsFor', { stock: item.stockName || item.stockCode })}
        >
          <PanelRightOpen className="h-3.5 w-3.5" />
          {t('common.details')}
        </button>
      </div>
    </div>
  );
};

type DetailRowProps = {
  label: string;
  value?: React.ReactNode;
};

const DetailRow: React.FC<DetailRowProps> = ({ label, value }) => (
  <div className="rounded-xl border border-border/60 bg-elevated/40 px-3 py-2">
    <p className="text-xs text-secondary-text">{label}</p>
    <div className="mt-1 text-sm text-foreground">{value || '-'}</div>
  </div>
);

type DecisionSignalDetailsProps = {
  item: DecisionSignalItem;
  actions?: React.ReactNode;
  outcomes?: DecisionSignalOutcomeItem[];
  outcomesLoading?: boolean;
  outcomesError?: string | null;
  feedback?: DecisionSignalFeedbackItem | null;
  feedbackLoading?: boolean;
  feedbackSaving?: boolean;
  feedbackError?: string | null;
  onFeedbackSubmit?: (value: DecisionSignalFeedbackValue) => void;
};

export const DecisionSignalDetails: React.FC<DecisionSignalDetailsProps> = ({
  item,
  actions,
  outcomes = [],
  outcomesLoading = false,
  outcomesError = null,
  feedback = null,
  feedbackLoading = false,
  feedbackSaving = false,
  feedbackError = null,
  onFeedbackSubmit,
}) => {
  const { language, t } = useUiLanguage();
  const actionLabel = getActionLabel(item, t);
  const profileLabel = getDecisionSignalProfileLabel(item, t);
  const entryRange = withPriceCurrency(formatEntryRange(item), item.market);
  const evidenceData = asJsonViewerData(item.evidence);
  const qualityData = asJsonViewerData(item.dataQualitySummary);
  const metadataData = asJsonViewerData(item.metadata);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={getActionVariant(item)} size="md">{actionLabel}</Badge>
            <Badge variant={STATUS_VARIANTS[item.status]} size="md">{t(STATUS_LABEL_KEYS[item.status])}</Badge>
            <Badge variant="info" size="md">{t('decisionSignals.profile')}: {profileLabel}</Badge>
          </div>
          <h3 className="mt-3 text-xl font-semibold text-foreground">{item.stockName || item.stockCode}</h3>
          <p className="mt-1 font-mono text-sm text-secondary-text">{item.stockCode} · {getDecisionSignalMarketLabel(item.market, t)}</p>
          <p data-testid="decision-signal-origin" className="mt-1 break-words text-sm text-secondary-text">{getDecisionSignalForecastSource(item, t)}</p>
        </div>
        {actions ? <div className="flex flex-wrap gap-2">{actions}</div> : null}
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <DetailRow label={t('decisionSignals.score')} value={formatNumber(item.score)} />
        <DetailRow label={t('decisionSignals.confidence')} value={formatConfidence(item.confidence)} />
        <DetailRow label={t('decisionSignals.horizon')} value={getDecisionSignalRecordedHorizon(item.horizon, t)} />
        <DetailRow label={t('decisionSignals.profile')} value={profileLabel} />
        <DetailRow label={t('decisionSignals.planQuality')} value={getDecisionSignalPlanQualityLabel(item.planQuality, t)} />
        <DetailRow label={t('decisionSignals.marketPhase')} value={getDecisionSignalMarketPhaseLabel(item.marketPhase, t)} />
        <DetailRow label={t('decisionSignals.sourceReport')} value={item.sourceReportId ? `#${item.sourceReportId}` : '-'} />
        <DetailRow label={t('decisionSignals.createdAt')} value={formatDecisionSignalTime(item.createdAt, language)} />
        <DetailRow label={t('decisionSignals.expiresAt')} value={formatDecisionSignalTime(item.expiresAt, language)} />
      </div>
      <p className="text-xs leading-5 text-secondary-text">{t('decisionSignals.scoreBasis')}</p>

      <Card title={t('decisionSignals.pricePlan')} padding="sm" className="rounded-xl">
        <div className="grid gap-3 sm:grid-cols-3">
          <DetailRow label={t('decisionSignals.entryRange')} value={entryRange} />
          <DetailRow label={t('decisionSignals.stopLoss')} value={withPriceCurrency(formatNumber(item.stopLoss), item.market)} />
          <DetailRow label={t('decisionSignals.targetPrice')} value={withPriceCurrency(formatNumber(item.targetPrice), item.market)} />
        </div>
      </Card>

      <Card padding="sm" className="rounded-xl">
        <div className="grid gap-3">
          <SignalTextBlock label={t('decisionSignals.reason')} value={formatJsonish(item.reason)} clamp={false} />
          <SignalTextBlock label={t('decisionSignals.catalystSummary')} value={formatJsonish(item.catalystSummary)} tone="info" clamp={false} />
          <SignalTextBlock label={t('decisionSignals.watchConditions')} value={formatJsonish(item.watchConditions)} clamp={false} />
          <SignalTextBlock label={t('decisionSignals.riskSummary')} value={formatJsonish(item.riskSummary)} tone="warning" clamp={false} />
          <SignalTextBlock label={t('decisionSignals.invalidation')} value={formatJsonish(item.invalidation)} tone="danger" clamp={false} />
        </div>
      </Card>

      <Card title={t('decisionSignals.outcomes')} padding="sm" className="rounded-xl">
        {outcomesLoading ? (
          <p className="text-sm text-secondary-text">{t('common.loading')}...</p>
        ) : outcomesError ? (
          <p className="text-sm text-danger">{outcomesError}</p>
        ) : outcomes.length === 0 ? (
          <p className="text-sm text-secondary-text">{t('decisionSignals.noOutcomes')}</p>
        ) : (
          <div className="grid gap-3">
            {outcomes.map((outcome) => (
              <div key={outcome.id} className="rounded-xl border border-border/60 bg-elevated/40 px-3 py-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-foreground">{getDecisionSignalRecordedHorizon(outcome.horizon, t)}</span>
                    {typeof outcome.evalWindowDays === 'number' && Number.isSafeInteger(outcome.evalWindowDays) && outcome.evalWindowDays > 0
                      ? <span className="text-xs text-secondary-text">{t('decisionSignals.reviewWindow', { days: outcome.evalWindowDays })}</span> : null}
                    {outcome.evalStatus === 'completed' ? <Badge variant="info">{t('decisionSignals.reviewRecorded')}</Badge>
                      : <Badge variant="warning">{t(outcome.unableReason === 'window_not_due'
                        ? 'decisionSignals.waitingReviewWindow' : 'decisionSignals.outcome.unable')}</Badge>}
                    {outcome.evalStatus === 'completed' && outcome.outcome ? (
                      <Badge variant={OUTCOME_VARIANTS[outcome.outcome]}>
                        {getOutcomeLabel(outcome.outcome, t)}
                      </Badge>
                    ) : null}
                  </div>
                  <span className="text-xs text-secondary-text">{outcome.engineVersion}</span>
                </div>
                <div className="mt-3 grid gap-2 sm:grid-cols-3">
                  <DetailRow label={t('decisionSignals.returnPct')} value={formatPercent(outcome.stockReturnPct)} />
                  <DetailRow label={t('decisionSignals.directionExpected')} value={getDecisionSignalReviewDirection(outcome.directionExpected, t)} />
                  {outcome.unableReason ? (
                    <DetailRow
                      label={t('decisionSignals.unableReason')}
                      value={t(OUTCOME_REASON_KEYS[outcome.unableReason] ?? 'decisionSignals.outcome.unable')}
                    />
                  ) : null}
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card title={t('decisionSignals.feedbackTitle')} padding="sm" className="rounded-xl">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="text-sm text-foreground">
              {feedbackLoading ? `${t('common.loading')}...` : getFeedbackLabel(feedback?.feedbackValue, t)}
            </p>
            {feedback?.reasonCode ? (
              <p className="mt-1 text-xs text-secondary-text">{feedback.reasonCode}</p>
            ) : null}
            {feedbackError ? <p className="mt-2 text-sm text-danger">{feedbackError}</p> : null}
          </div>
          {onFeedbackSubmit ? (
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className="btn-secondary !px-3 !py-1.5 !text-xs"
                disabled={feedbackSaving}
                onClick={() => onFeedbackSubmit('useful')}
              >
                {t('decisionSignals.feedback.useful')}
              </button>
              <button
                type="button"
                className="btn-secondary !px-3 !py-1.5 !text-xs"
                disabled={feedbackSaving}
                onClick={() => onFeedbackSubmit('not_useful')}
              >
                {t('decisionSignals.feedback.not_useful')}
              </button>
            </div>
          ) : null}
        </div>
      </Card>

      {evidenceData ? (
        <Card title={t('decisionSignals.evidence')} padding="sm" className="rounded-xl">
          <JsonViewer data={evidenceData} maxHeight="240px" />
        </Card>
      ) : null}
      {qualityData ? (
        <Card title={t('decisionSignals.dataQuality')} padding="sm" className="rounded-xl">
          <JsonViewer data={qualityData} maxHeight="240px" />
        </Card>
      ) : null}
      {metadataData ? (
        <Card title={t('decisionSignals.metadata')} padding="sm" className="rounded-xl">
          <JsonViewer data={metadataData} maxHeight="240px" />
        </Card>
      ) : null}
    </div>
  );
};

type PortfolioSignalSummaryProps = {
  item?: PortfolioPositionDecisionSignal & Pick<DecisionSignalItem, 'metadata'>;
  state?: PortfolioPositionDecisionSignalState;
  loading?: boolean;
  compactOnMobile?: boolean;
  holdingAdvice?: string | null;
  onOpenReport?: () => void;
};

export const PortfolioSignalSummary: React.FC<PortfolioSignalSummaryProps> = ({
  item, state = item ? 'active' : 'none', loading = false, compactOnMobile = false, holdingAdvice, onOpenReport,
}) => {
  const { language, t } = useUiLanguage();
  if (loading && !item) {
    return <span className="text-xs text-secondary-text">{t('decisionSignals.portfolioLoading')}</span>;
  }
  if (state === 'none') {
    return <span className="text-xs text-muted-text">{t('decisionSignals.portfolioEmpty')}</span>;
  }
  if (!item || state === 'unavailable') {
    return <span className="text-xs text-warning">{t('decisionSignals.portfolioUnavailable')}</span>;
  }
  const actionLabel = getActionLabel(item, t);
  const profile = getDecisionProfile(item);
  const detailClass = compactOnMobile ? 'hidden md:block' : undefined;
  const historical = state === 'historical';
  const timestamp = item.createdAt;
  const dateLabel = formatDecisionSignalDate(timestamp, language);
  return (
    <div className={cn('max-w-[18rem] text-left', compactOnMobile ? 'md:min-w-[11rem]' : 'min-w-[11rem]')}>
      <div className="flex flex-wrap items-center justify-end gap-1.5">
        {historical ? <Badge variant="history">{t('decisionSignals.portfolioHistorical')}</Badge> : null}
        <Badge variant={historical ? 'history' : getActionVariant(item)}>{actionLabel}</Badge>
        {item.horizon ? <span className={cn('text-[11px] text-secondary-text', detailClass)}>{getDecisionSignalHorizonLabel(item.horizon, t)}</span> : null}
      </div>
      <p className="mt-1 break-words text-right text-[11px] text-secondary-text">
        {item.sourceType === 'analysis' ? t('decisionSignals.portfolioReportSignal') : t(`decisionSignals.sourceType.${item.sourceType}`)}
        {profile !== 'unknown' ? <span className={compactOnMobile ? 'hidden md:inline' : undefined}>
          {' · '}{t('decisionSignals.profile')} {getDecisionProfileLabel(profile, t)}
        </span> : null}
      </p>
      {dateLabel !== '-' ? (
        <time dateTime={timestamp ?? undefined} className={cn('mt-1 text-right text-[11px] text-muted-text', historical ? 'block' : detailClass ?? 'block')}>
          {dateLabel}
        </time>
      ) : null}
      <div className={detailClass}>
        {item.riskSummary ? <p className="mt-1 line-clamp-2 text-[11px] text-warning">{item.riskSummary}</p> : null}
        {item.watchConditions ? <p className="mt-1 line-clamp-2 text-[11px] text-secondary-text">{item.watchConditions}</p> : null}
      </div>
      {holdingAdvice?.trim() ? (
        <details className="mt-1 break-words border-t border-border/60 pt-1 text-[11px] text-secondary-text">
          <summary className="min-h-11 cursor-pointer py-1 font-medium text-foreground">{t('decisionSignals.portfolioHoldingAdvice')}</summary>
          <p className="whitespace-pre-wrap">{holdingAdvice}</p>
        </details>
      ) : null}
      {onOpenReport ? (
        <button type="button" onClick={onOpenReport} className="home-accent-link ml-auto block min-h-11 whitespace-nowrap text-right text-[11px]">
          {t('decisionSignals.portfolioOpenReport')}
        </button>
      ) : null}
    </div>
  );
};
