import type React from 'react';
import { useId, useState } from 'react';
import { Bell, Trash2 } from 'lucide-react';
import { ApiErrorAlert, Badge, Button, Card, ConfirmDialog, EmptyState, Loading, Pagination, Select } from '../common';
import type { ParsedApiError } from '../../api/error';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { formatUiText, type UiLanguage } from '../../i18n/uiText';
import {
  ALERT_DIRECTION_LABELS,
  ALERT_ENABLED_FILTER_OPTIONS,
  ALERT_LIST_TEXT,
  ALERT_MARKET_LIGHT_STATUS_LABELS,
  ALERT_MARKET_REGION_LABELS,
  ALERT_SCOPE_LABELS,
  ALERT_SEVERITY_LABELS,
  ALERT_TYPE_FILTER_OPTIONS,
  ALERT_TYPE_LABELS,
} from '../../locales/featureText';
import type { AlertRuleItem, AlertType, MarketRegion } from '../../types/alerts';
import { formatDateTime } from '../../utils/format';
import styles from './AlertRuleList.module.css';

export type AlertRuleEnabledFilter = 'all' | 'enabled' | 'disabled';
export type AlertTypeFilter = 'all' | AlertType;
export type AlertRuleBusyAction = 'test' | 'toggle' | 'delete';

export interface AlertRuleBusyState {
  id: number;
  action: AlertRuleBusyAction;
}

function formatParameters(rule: AlertRuleItem, language: UiLanguage): string {
  const directionLabels = ALERT_DIRECTION_LABELS[language];
  if (rule.alertType === 'market_light_status') {
    const statuses = rule.parameters.statuses ?? [];
    return statuses.length > 0
      ? statuses.map((status) => ALERT_MARKET_LIGHT_STATUS_LABELS[language][status] ?? status).join(' / ')
      : '--';
  }
  if (rule.alertType === 'market_light_score_drop') {
    return formatUiText(ALERT_LIST_TEXT[language].scoreDropAtLeast, { value: rule.parameters.minDrop ?? '--' });
  }
  if (rule.alertType === 'price_cross') {
    return `${rule.parameters.direction === 'below' ? directionLabels.belowPrice : directionLabels.abovePrice} ${rule.parameters.price ?? '--'}`;
  }
  if (rule.alertType === 'price_change_percent') {
    return `${rule.parameters.direction === 'down' ? directionLabels.downChange : directionLabels.upChange} ${rule.parameters.changePct ?? '--'}%`;
  }
  if (rule.alertType === 'volume_spike') {
    return `${rule.parameters.multiplier ?? '--'}x`;
  }
  if (rule.alertType === 'ma_price_cross') {
    return `${rule.parameters.direction === 'below' ? directionLabels.belowThreshold : directionLabels.aboveThreshold} MA${rule.parameters.window ?? '--'}`;
  }
  if (rule.alertType === 'rsi_threshold') {
    return `RSI${rule.parameters.period ?? '--'} ${rule.parameters.direction === 'below' ? directionLabels.belowThreshold : directionLabels.aboveThreshold} ${rule.parameters.threshold ?? '--'}`;
  }
  if (rule.alertType === 'macd_cross' || rule.alertType === 'kdj_cross') {
    const direction = rule.parameters.direction === 'bearish_cross' ? directionLabels.bearishCross : directionLabels.bullishCross;
    if (rule.alertType === 'macd_cross') {
      return `MACD(${rule.parameters.fastPeriod ?? '--'},${rule.parameters.slowPeriod ?? '--'},${rule.parameters.signalPeriod ?? '--'}) ${direction}`;
    }
    return `KDJ(${rule.parameters.period ?? '--'},${rule.parameters.kPeriod ?? '--'},${rule.parameters.dPeriod ?? '--'}) ${direction}`;
  }
  if (rule.alertType === 'portfolio_stop_loss') {
    return rule.parameters.mode === 'breach' ? directionLabels.stopLossBreach : directionLabels.stopLossNear;
  }
  if (rule.alertType === 'portfolio_concentration') return language === 'en' ? 'Largest position weight' : '最大单一持仓占比';
  if (rule.alertType === 'portfolio_drawdown') return language === 'en' ? 'Maximum portfolio drawdown' : '组合最大回撤';
  if (rule.alertType === 'portfolio_price_stale') return language === 'en' ? 'Stale or unavailable quotes' : '报价过时或不可用';
  return `CCI${rule.parameters.period ?? '--'} ${rule.parameters.direction === 'below' ? directionLabels.belowThreshold : directionLabels.aboveThreshold} ${rule.parameters.threshold ?? '--'}`;
}

function isCoolingDown(rule: AlertRuleItem): boolean {
  return rule.cooldownActive === true;
}

function formatTarget(rule: AlertRuleItem, language: UiLanguage): string {
  if (rule.targetScope === 'market') return ALERT_MARKET_REGION_LABELS[language][rule.target as MarketRegion] ?? rule.target;
  if (rule.targetScope === 'watchlist') return language === 'en' ? 'Default list' : '默认列表';
  if (rule.targetScope === 'portfolio_account' || rule.targetScope === 'portfolio_holdings') {
    const text = ALERT_LIST_TEXT[language];
    return rule.target === 'all'
      ? text.allAccounts
      : formatUiText(text.accountTarget, { target: rule.target });
  }
  return rule.target;
}

function hasChildTargetCooldown(rule: AlertRuleItem): boolean {
  return rule.targetScope === 'watchlist' || rule.targetScope === 'portfolio_holdings';
}

interface AlertRuleListProps {
  rules: AlertRuleItem[];
  total: number;
  page: number;
  pageSize: number;
  className?: string;
  isLoading?: boolean;
  loadError?: ParsedApiError | null;
  onRetry?: () => void;
  enabledFilter: AlertRuleEnabledFilter;
  alertTypeFilter: AlertTypeFilter;
  onEnabledFilterChange: (value: AlertRuleEnabledFilter) => void;
  onAlertTypeFilterChange: (value: AlertTypeFilter) => void;
  onPageChange: (page: number) => void;
  onToggleEnabled: (rule: AlertRuleItem) => void;
  onDelete: (rule: AlertRuleItem) => void;
  onTest: (rule: AlertRuleItem) => void;
  busyRule?: AlertRuleBusyState | null;
}

export const AlertRuleList: React.FC<AlertRuleListProps> = ({
  rules,
  total,
  page,
  pageSize,
  className,
  isLoading = false,
  loadError,
  onRetry,
  enabledFilter,
  alertTypeFilter,
  onEnabledFilterChange,
  onAlertTypeFilterChange,
  onPageChange,
  onToggleEnabled,
  onDelete,
  onTest,
  busyRule = null,
}) => {
  const { language, t } = useUiLanguage();
  const text = ALERT_LIST_TEXT[language];
  const rulesId = useId();
  const isFiltered = enabledFilter !== 'all' || alertTypeFilter !== 'all';
  const [pendingDelete, setPendingDelete] = useState<AlertRuleItem | null>(null);
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const isRuleActionBusy = (rule: AlertRuleItem, action: AlertRuleBusyAction) => (
    busyRule?.id === rule.id && busyRule.action === action
  );

  return (
    <Card
      title={text.title}
      subtitle={!isLoading && !loadError ? formatUiText(text.subtitle, { total }) : undefined}
      variant="bordered"
      padding="md"
      className={className}
    >
      <div className="mb-4 grid gap-3 md:grid-cols-2">
        <Select
          label={text.enabledFilter}
          value={enabledFilter}
          options={ALERT_ENABLED_FILTER_OPTIONS[language]}
          onChange={(value) => {
            onEnabledFilterChange(value as AlertRuleEnabledFilter);
          }}
        />
        <Select
          label={text.alertTypeFilter}
          value={alertTypeFilter}
          options={ALERT_TYPE_FILTER_OPTIONS[language]}
          onChange={(value) => {
            onAlertTypeFilterChange(value as AlertTypeFilter);
          }}
        />
      </div>

      {isLoading ? (
        <div role="status"><Loading label={text.loadingRules} /></div>
      ) : loadError ? (
        <ApiErrorAlert error={loadError} actionLabel={t('common.retry')} onAction={onRetry} />
      ) : rules.length === 0 ? (
        <div className="flex min-h-[220px] flex-1 items-center justify-center">
          <EmptyState
            icon={<Bell className="h-6 w-6" />}
            title={isFiltered ? (language === 'en' ? 'No matching alert rules' : '没有符合筛选条件的告警规则') : text.emptyTitle}
            description={isFiltered ? (language === 'en' ? 'Change the status or rule type to see more rules.' : '调整启停状态或规则类型以查看更多规则。') : text.emptyDescription}
          />
        </div>
      ) : (
        <div className={`${styles.rules} min-h-0 min-w-0 flex-1`}>
          <table role="table" aria-label={text.title} className="w-full text-left text-sm">
            <thead className="border-b border-border/60 text-xs uppercase text-muted-text">
              <tr>
                {[text.rule, text.target, text.type, text.parameters, text.status, text.cooldown, text.updatedAt, text.action].map((label) => (
                  <th key={label} scope="col" className="px-3 py-2 font-medium last:text-right">{label}</th>
                ))}
              </tr>
            </thead>
            <tbody role="rowgroup" className="divide-y divide-border/40">
              {rules.map((rule) => {
                const nameId = `${rulesId}-${rule.id}`;
                return (
                <tr key={rule.id} role="row" className="align-top">
                  <th id={nameId} scope="row" className="px-3 py-3 font-normal">
                    <div className="font-medium text-foreground">{rule.name}</div>
                    <div className="mt-1 text-xs text-muted-text">{formatUiText(text.source, { source: rule.source })}</div>
                  </th>
                  <td role="cell" className="px-3 py-3 text-secondary-text">
                    <span aria-hidden="true" className={styles.cellLabel}>{text.target}</span>
                    <div className="font-mono">{formatTarget(rule, language)}</div>
                    <div className="mt-1 text-xs">{ALERT_SCOPE_LABELS[language][rule.targetScope] ?? rule.targetScope}</div>
                  </td>
                  <td role="cell" className="px-3 py-3">
                    <span aria-hidden="true" className={styles.cellLabel}>{text.type}</span>
                    <div className="flex flex-col items-start gap-1">
                      <Badge variant="info">{ALERT_TYPE_LABELS[language][rule.alertType]}</Badge>
                      <Badge variant={rule.severity === 'critical' ? 'danger' : rule.severity === 'warning' ? 'warning' : 'default'}>
                        {ALERT_SEVERITY_LABELS[language][rule.severity] ?? rule.severity}
                      </Badge>
                    </div>
                  </td>
                  <td role="cell" className="px-3 py-3 text-secondary-text">
                    <span aria-hidden="true" className={styles.cellLabel}>{text.parameters}</span>
                    {formatParameters(rule, language)}
                  </td>
                  <td role="cell" className="px-3 py-3">
                    <span aria-hidden="true" className={styles.cellLabel}>{text.status}</span>
                    <Badge variant={rule.enabled ? 'success' : 'default'}>
                      {rule.enabled ? text.enabled : text.disabled}
                    </Badge>
                  </td>
                  <td role="cell" className="px-3 py-3 text-xs text-secondary-text">
                    <span aria-hidden="true" className={styles.cellLabel}>{text.cooldown}</span>
                    <div>{isCoolingDown(rule) ? text.coolingDown : text.notCoolingDown}</div>
                    <div className="mt-1">{formatDateTime(rule.cooldownUntil)}</div>
                    {hasChildTargetCooldown(rule) ? (
                      <div className="mt-1 text-muted-text">{text.childTargetCooldown}</div>
                    ) : null}
                  </td>
                  <td role="cell" className="px-3 py-3 text-xs text-secondary-text">
                    <span aria-hidden="true" className={styles.cellLabel}>{text.updatedAt}</span>
                    {formatDateTime(rule.updatedAt ?? rule.createdAt)}
                  </td>
                  <td role="cell" className="px-3 py-3">
                    <div className={`${styles.actions} flex flex-wrap justify-end gap-2`}>
                      <Button
                        size="xsm"
                        variant="outline"
                        onClick={() => onTest(rule)}
                        isLoading={isRuleActionBusy(rule, 'test')}
                        loadingText={text.testing}
                        disabled={busyRule !== null}
                        aria-describedby={nameId}
                      >
                        {text.test}
                      </Button>
                      <Button
                        size="xsm"
                        variant={rule.enabled ? 'secondary' : 'primary'}
                        onClick={() => onToggleEnabled(rule)}
                        isLoading={isRuleActionBusy(rule, 'toggle')}
                        loadingText={rule.enabled ? text.disabling : text.enabling}
                        disabled={busyRule !== null}
                        aria-describedby={nameId}
                      >
                        {rule.enabled ? text.disable : text.enable}
                      </Button>
                      <Button
                        size="xsm"
                        variant="danger-subtle"
                        aria-label={formatUiText(text.deleteAria, { name: rule.name })}
                        onClick={() => setPendingDelete(rule)}
                        disabled={busyRule !== null}
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        {text.delete}
                      </Button>
                    </div>
                  </td>
                </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {!isLoading && !loadError && totalPages > 1 && (
        <nav aria-label={text.title}>
          <Pagination currentPage={page} totalPages={totalPages} onPageChange={onPageChange} className="mt-5" />
        </nav>
      )}

      <ConfirmDialog
        isOpen={pendingDelete != null}
        title={text.deleteTitle}
        message={pendingDelete ? formatUiText(text.deleteMessage, { name: pendingDelete.name }) : ''}
        confirmText={text.delete}
        cancelText={text.cancel}
        isDanger
        onConfirm={() => {
          if (pendingDelete) {
            onDelete(pendingDelete);
          }
          setPendingDelete(null);
        }}
        onCancel={() => setPendingDelete(null)}
      />
    </Card>
  );
};
