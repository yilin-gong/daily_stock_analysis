import type React from 'react';
import { Activity } from 'lucide-react';
import { ApiErrorAlert, Badge, Card, EmptyState, Loading } from '../common';
import type { ParsedApiError } from '../../api/error';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiLanguage } from '../../i18n/uiText';
import type { AlertTriggerItem } from '../../types/alerts';
import { formatDateTime } from '../../utils/format';
import { getMarketPhaseSummaryLabel } from '../../utils/marketPhase';

const TRIGGER_HISTORY_TEXT = {
  zh: {
    title: '触发历史',
    loading: '正在加载触发历史',
    empty: '暂无触发历史',
    description: '后台记录已触发、跳过、降级和失败的评估。正常未触发的评估不写入历史。',
    quality: '质量',
    unknownDataTime: '数据时间未知',
    columns: ['状态', '阶段 / 质量', '目标', '观察值', '阈值', '数据源', '数据时间', '评估记录时间', '原因'],
    statuses: { triggered: '已触发', skipped: '已跳过', degraded: '降级', failed: '失败' } as Record<string, string>,
  },
  en: {
    title: 'Trigger history',
    loading: 'Loading trigger history',
    empty: 'No trigger history',
    description: 'History contains triggered, skipped, degraded, and failed evaluations. Routine evaluations below the trigger threshold are omitted.',
    quality: 'Quality',
    unknownDataTime: 'Data time unknown',
    columns: ['Status', 'Phase / Quality', 'Target', 'Observed value', 'Threshold', 'Data source', 'Data time', 'Evaluation recorded', 'Reason'],
    statuses: { triggered: 'Triggered', skipped: 'Skipped', degraded: 'Degraded', failed: 'Failed' } as Record<string, string>,
  },
};

function statusVariant(status: string): 'success' | 'warning' | 'danger' | 'default' {
  if (status === 'triggered') return 'success';
  if (status === 'skipped' || status === 'degraded') return 'warning';
  if (status === 'failed') return 'danger';
  return 'default';
}

function formatNullable(value?: string | number | null): string {
  if (value === null || value === undefined || value === '') return '--';
  return String(value);
}

function renderPhaseQuality(trigger: AlertTriggerItem, language: UiLanguage): React.ReactNode {
  const phase = getMarketPhaseSummaryLabel(trigger.marketPhaseSummary, language);
  const quality = trigger.analysisContextPackOverview?.dataQuality?.level;
  const limitations = trigger.analysisContextPackOverview?.dataQuality?.limitations?.slice(0, 2) ?? [];
  if (!phase && !quality && limitations.length === 0) {
    return <span className="text-xs text-muted-text">--</span>;
  }
  return (
    <div className="space-y-1">
      {phase ? <Badge variant="default">{phase.replace('市场阶段: ', '').replace('市场阶段：', '')}</Badge> : null}
      {quality ? <div className="text-xs text-secondary-text">{TRIGGER_HISTORY_TEXT[language].quality}: {quality}</div> : null}
      {limitations.length ? (
        <div className="max-w-[180px] text-xs text-muted-text">{limitations.join('；')}</div>
      ) : null}
    </div>
  );
}

interface AlertTriggerHistoryProps {
  triggers: AlertTriggerItem[];
  isLoading?: boolean;
  error?: ParsedApiError;
  onRetry?: () => void;
  children?: React.ReactNode;
}

export const AlertTriggerHistory: React.FC<AlertTriggerHistoryProps> = ({ triggers, isLoading = false, error, onRetry, children }) => {
  const { language, t } = useUiLanguage();
  const text = TRIGGER_HISTORY_TEXT[language];

  return (
    <Card title={text.title} variant="bordered" padding="md" className="min-w-0">
      {isLoading ? <div role="status"><Loading label={text.loading} /></div> : null}
      {error ? <ApiErrorAlert error={error} actionLabel={t('common.retry')} onAction={onRetry} /> : null}
      {!isLoading && !error && triggers.length === 0 ? (
        <EmptyState
          icon={<Activity className="h-6 w-6" />}
          title={text.empty}
          description={text.description}
        />
      ) : null}
      {!isLoading && !error && triggers.length > 0 ? (
        <div tabIndex={0} role="region" aria-label={text.title} className="overflow-x-auto focus-visible:outline focus-visible:outline-cyan">
          <table className="w-full min-w-[860px] text-left text-sm">
            <thead className="border-b border-border/60 text-xs uppercase text-muted-text">
              <tr>
                {text.columns.map((column) => <th key={column} scope="col" className="px-3 py-2 font-medium">{column}</th>)}
              </tr>
            </thead>
            <tbody className="divide-y divide-border/40">
              {triggers.map((trigger) => (
                <tr key={trigger.id} className="align-top">
                  <td className="px-3 py-3">
                    <Badge variant={statusVariant(trigger.status)}>
                      {text.statuses[trigger.status] ?? trigger.status}
                    </Badge>
                  </td>
                  <td className="px-3 py-3">{renderPhaseQuality(trigger, language)}</td>
                  <td className="px-3 py-3 font-mono text-secondary-text">{trigger.target}</td>
                  <td className="px-3 py-3 text-secondary-text">{formatNullable(trigger.observedValue)}</td>
                  <td className="px-3 py-3 text-secondary-text">{formatNullable(trigger.threshold)}</td>
                  <td className="px-3 py-3 text-secondary-text">{formatNullable(trigger.dataSource)}</td>
                  <td className="px-3 py-3 text-xs text-secondary-text">
                    {trigger.dataTimestamp ? formatDateTime(trigger.dataTimestamp) : text.unknownDataTime}
                  </td>
                  <td className="px-3 py-3 text-xs text-secondary-text">
                    {formatDateTime(trigger.triggeredAt)}
                  </td>
                  <td className="px-3 py-3 text-secondary-text">
                    {trigger.reason || trigger.diagnostics || '--'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {children}
    </Card>
  );
};
