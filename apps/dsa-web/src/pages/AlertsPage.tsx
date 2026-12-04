import type React from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { BellRing } from 'lucide-react';
import { alertsApi } from '../api/alerts';
import type { ParsedApiError } from '../api/error';
import { getParsedApiError } from '../api/error';
import { AlertRuleForm } from '../components/alerts/AlertRuleForm';
import {
  AlertRuleList,
  type AlertRuleBusyState,
  type AlertRuleEnabledFilter,
  type AlertTypeFilter,
} from '../components/alerts/AlertRuleList';
import { AlertTriggerHistory } from '../components/alerts/AlertTriggerHistory';
import { ApiErrorAlert, AppPage, Button, Card, EmptyState, InlineAlert, Loading, PageHeader } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { UiLanguage } from '../i18n/uiText';
import type {
  AlertNotificationItem,
  AlertRuleCreateRequest,
  AlertRuleItem,
  AlertRuleListResponse,
  AlertRuleTestResponse,
  AlertTriggerItem,
  AlertType,
} from '../types/alerts';
import { formatDateTime } from '../utils/format';

const PAGE_SIZE = 20;

const ALERTS_TEXT = {
  zh: {
    title: '告警中心',
    description: '管理事件告警、日线技术指标、自选股、持仓/账户联动和大盘红绿灯规则，执行一次性测试，并查看后台评估任务记录的触发历史。',
    testResult: '测试结果',
    testRuleName: '规则',
    notificationTitle: '通知尝试记录',
    notificationLoading: '正在加载通知尝试记录',
    notificationEmpty: '暂无通知尝试记录',
    notificationEmptyDescription: '此处显示已记录的通知尝试和发送结果。',
    triggerPages: '触发历史分页',
    notificationPages: '通知尝试记录分页',
    previous: '上一页',
    next: '下一页',
    loadingPage: '正在加载这一页',
    records: (first: number, last: number, total: number) => `第 ${first}–${last} 条，共 ${total} 条`,
    notificationColumns: ['渠道', '状态', '错误码', '耗时', '尝试时间', '诊断'],
  },
  en: {
    title: 'Alert center',
    description: 'Manage alert rules, run one-off tests, and review background evaluation and delivery records.',
    testResult: 'Test result',
    testRuleName: 'Rule',
    notificationTitle: 'Notification attempts',
    notificationLoading: 'Loading notification attempts',
    notificationEmpty: 'No notification attempts',
    notificationEmptyDescription: 'Recorded notification attempts and delivery results appear here.',
    triggerPages: 'Trigger history pages',
    notificationPages: 'Notification attempt pages',
    previous: 'Previous page',
    next: 'Next page',
    loadingPage: 'Loading page',
    records: (first: number, last: number, total: number) => `${first}–${last} of ${total} records`,
    notificationColumns: ['Channel', 'Status', 'Error code', 'Duration', 'Attempt time', 'Diagnostics'],
  },
};

type HistoryPage<T> = { items: T[]; total: number; pageSize: number };
type HistoryRequest = { page: number; pageSize: number };
type HistoryLoad<T> = { request: HistoryRequest } & (
  | { data: HistoryPage<T>; error?: never }
  | { error: ParsedApiError; data?: never }
);

function useAlertHistory<T>(fetchPage: (query: HistoryRequest) => Promise<HistoryPage<T>>) {
  const [request, setRequest] = useState<HistoryRequest>({ page: 1, pageSize: PAGE_SIZE });
  const [loaded, setLoaded] = useState<HistoryLoad<T> | null>(null);

  useEffect(() => {
    let current = true;
    void (async () => {
      try {
        const data = await fetchPage(request);
        if (!current) return;
        const lastPage = Math.max(1, Math.ceil(data.total / data.pageSize));
        if (request.page > lastPage) {
          setRequest({ ...request, page: lastPage });
          return;
        }
        setLoaded({ request, data });
      } catch (error) {
        if (current) setLoaded({ request, error: getParsedApiError(error) });
      }
    })();
    return () => { current = false; };
  }, [fetchPage, request]);

  return {
    result: loaded?.request === request ? loaded : null,
    lastPageData: loaded?.data,
    page: request.page,
    setPage: (page: number) => setRequest({ ...request, page }),
    retry: () => setRequest({ ...request }),
  };
}

interface HistoryPaginationProps {
  label: string;
  page: number;
  pageSize: number;
  total: number;
  count: number;
  isLoading: boolean;
  onPageChange: (page: number) => void;
}

const HistoryPagination: React.FC<HistoryPaginationProps> = ({ label, page, pageSize, total, count, isLoading, onPageChange }) => {
  const { language } = useUiLanguage();
  const text = ALERTS_TEXT[language];
  const first = (page - 1) * pageSize + 1;
  const last = Math.min(total, first + count - 1);
  const previousDisabled = isLoading || page === 1;
  const nextDisabled = isLoading || page * pageSize >= total;
  if (total === 0) return null;

  return (
    <nav aria-label={label} className="mt-3 flex flex-wrap items-center justify-between gap-2">
      <p aria-live="polite" className="text-sm text-secondary-text">
        {isLoading ? text.loadingPage : (count > 0 ? text.records(first, last, total) : null)}
      </p>
      {total > pageSize ? (
        <div className="flex gap-2">
          <Button
            variant="secondary" size="sm" aria-disabled={previousDisabled}
            className="aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
            onClick={() => { if (!previousDisabled) onPageChange(page - 1); }}
          >
            {text.previous}
          </Button>
          <Button
            variant="secondary" size="sm" aria-disabled={nextDisabled}
            className="aria-disabled:cursor-not-allowed aria-disabled:opacity-50"
            onClick={() => { if (!nextDisabled) onPageChange(page + 1); }}
          >
            {text.next}
          </Button>
        </div>
      ) : null}
    </nav>
  );
};

function enabledFilterToQuery(value: AlertRuleEnabledFilter): boolean | undefined {
  if (value === 'enabled') return true;
  if (value === 'disabled') return false;
  return undefined;
}

function alertTypeFilterToQuery(value: AlertTypeFilter): AlertType | undefined {
  return value === 'all' ? undefined : value;
}

function testVariant(result: AlertRuleTestResponse): 'success' | 'warning' | 'danger' {
  if (result.status === 'evaluation_error') return 'danger';
  return result.triggered ? 'success' : 'warning';
}

function renderTestResultMessage(result: AlertRuleTestResponse): React.ReactNode {
  const targetResults = result.targetResults ?? [];
  return (
    <div className="space-y-2">
      <div>
        {result.message}
        {' · 状态：'}
        {result.status}
        {' · 触发：'}
        {result.triggered ? '是' : '否'}
        {' · 观察值：'}
        {result.observedValue == null ? '--' : String(result.observedValue)}
      </div>
      {result.evaluatedCount != null && result.evaluatedCount > 1 ? (
        <div className="text-xs">
          评估 {result.evaluatedCount} · 触发 {result.triggeredCount ?? 0} · 降级 {result.degradedCount ?? 0} · 跳过 {result.skippedCount ?? 0}
        </div>
      ) : null}
      {targetResults.length > 1 ? (
        <div className="grid gap-1 text-xs">
          {targetResults.slice(0, 20).map((item) => (
            <div key={`${item.target}-${item.status}`} className="flex flex-wrap justify-between gap-2">
              <span>{item.displayTarget ?? item.target}</span>
              <span>
                {item.status}
                {item.recordStatus ? ` / ${item.recordStatus}` : ''}
              </span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

const notificationChannels: Record<string, Record<UiLanguage, string>> = {
  __cooldown__: { zh: '业务冷却', en: 'Rule cooldown' },
  __cooldown_read_failed__: { zh: '冷却读取失败', en: 'Cooldown unavailable' },
  __noise_suppressed__: { zh: '通知降噪', en: 'Noise suppression' },
  __no_channel__: { zh: '无可用渠道', en: 'No channels available' },
  __dispatch__: { zh: '通知调度', en: 'Delivery dispatch' },
  __context__: { zh: '会话渠道', en: 'Session channel' },
};

const notificationStatuses: Record<string, Record<UiLanguage, string>> = {
  cooldown_active: { zh: '冷却抑制', en: 'Cooldown suppression' },
  cooldown_read_failed: { zh: '冷却读取失败', en: 'Cooldown unavailable' },
  noise_suppressed: { zh: '降噪抑制', en: 'Noise suppression' },
  no_channel: { zh: '无渠道', en: 'No channel' },
  delivered: { zh: '成功', en: 'Delivered' },
  failed: { zh: '失败', en: 'Failed' },
};

function formatNotificationChannel(channel: string, language: UiLanguage): string {
  return notificationChannels[channel]?.[language] ?? channel;
}

function formatNotificationStatus(notification: AlertNotificationItem, language: UiLanguage): string {
  if (notification.success) return notificationStatuses.delivered[language];
  return notificationStatuses[notification.errorCode ?? '']?.[language] ?? notificationStatuses.failed[language];
}

const AlertsPage: React.FC = () => {
  const { language, t } = useUiLanguage();
  const text = ALERTS_TEXT[language];
  useEffect(() => {
    document.title = `${text.title} - DSA`;
  }, [text.title]);

  const [rules, setRules] = useState<AlertRuleItem[]>([]);
  const [rulesTotal, setRulesTotal] = useState(0);
  const [ruleSources, setRuleSources] = useState<AlertRuleListResponse['ruleSources']>(null);
  const [rulesPage, setRulesPage] = useState(1);
  const [enabledFilter, setEnabledFilter] = useState<AlertRuleEnabledFilter>('all');
  const [alertTypeFilter, setAlertTypeFilter] = useState<AlertTypeFilter>('all');
  const [rulesLoading, setRulesLoading] = useState(true);
  const [rulesLoadError, setRulesLoadError] = useState<ParsedApiError | null>(null);
  const [rulesError, setRulesError] = useState<ParsedApiError | null>(null);
  const [rulesRefreshKey, setRulesRefreshKey] = useState(0);

  const triggers = useAlertHistory<AlertTriggerItem>(alertsApi.listTriggers);
  const notifications = useAlertHistory<AlertNotificationItem>(alertsApi.listNotifications);

  const [createLoading, setCreateLoading] = useState(false);
  const [createError, setCreateError] = useState<ParsedApiError | null>(null);
  const [createSuccess, setCreateSuccess] = useState<string | null>(null);
  const [busyRule, setBusyRule] = useState<AlertRuleBusyState | null>(null);
  const [testResult, setTestResult] = useState<{ ruleName: string; data: AlertRuleTestResponse } | null>(null);
  const rulesRequestIdRef = useRef(0);

  const loadRules = useCallback(async () => {
    const requestId = rulesRequestIdRef.current + 1;
    rulesRequestIdRef.current = requestId;
    const isLatestRequest = () => rulesRequestIdRef.current === requestId;
    const requestedPage = rulesPage;
    const baseQuery = {
      enabled: enabledFilterToQuery(enabledFilter),
      alertType: alertTypeFilterToQuery(alertTypeFilter),
      pageSize: PAGE_SIZE,
    };
    setRulesLoading(true);
    setRulesLoadError(null);
    try {
      let response = await alertsApi.listRules({ ...baseQuery, page: requestedPage });
      if (!isLatestRequest()) return null;
      const lastPage = Math.max(1, Math.ceil(response.total / PAGE_SIZE));
      if (response.items.length === 0 && response.total > 0 && requestedPage > lastPage) {
        setRulesPage(lastPage);
        response = await alertsApi.listRules({ ...baseQuery, page: lastPage });
        if (!isLatestRequest()) return null;
      }
      setRules(response.items);
      setRulesTotal(response.total);
      setRuleSources(response.ruleSources ?? null);
      return response;
    } catch (error) {
      if (!isLatestRequest()) return null;
      setRulesLoadError(getParsedApiError(error));
      return null;
    } finally {
      if (isLatestRequest()) {
        setRulesLoading(false);
      }
    }
  }, [alertTypeFilter, enabledFilter, rulesPage]);

  useEffect(() => {
    void loadRules();
    return () => { rulesRequestIdRef.current += 1; };
  }, [loadRules, rulesRefreshKey]);

  const handleCreateRule = async (payload: AlertRuleCreateRequest) => {
    setCreateLoading(true);
    setCreateError(null);
    setCreateSuccess(null);
    try {
      const created = await alertsApi.createRule(payload);
      setCreateSuccess(`已创建告警规则「${created.name}」`);
      setRulesPage(1);
      setRulesRefreshKey((value) => value + 1);
      return true;
    } catch (error) {
      setCreateError(getParsedApiError(error));
      return false;
    } finally {
      setCreateLoading(false);
    }
  };

  const handleToggleEnabled = async (rule: AlertRuleItem) => {
    setBusyRule({ id: rule.id, action: 'toggle' });
    setRulesError(null);
    try {
      if (rule.enabled) {
        await alertsApi.disableRule(rule.id);
      } else {
        await alertsApi.enableRule(rule.id);
      }
      setRulesRefreshKey((value) => value + 1);
    } catch (error) {
      setRulesError(getParsedApiError(error));
    } finally {
      setBusyRule(null);
    }
  };

  const handleDeleteRule = async (rule: AlertRuleItem) => {
    setBusyRule({ id: rule.id, action: 'delete' });
    setRulesError(null);
    try {
      await alertsApi.deleteRule(rule.id);
      setRulesRefreshKey((value) => value + 1);
    } catch (error) {
      setRulesError(getParsedApiError(error));
    } finally {
      setBusyRule(null);
    }
  };

  const handleTestRule = async (rule: AlertRuleItem) => {
    setBusyRule({ id: rule.id, action: 'test' });
    setRulesError(null);
    setTestResult(null);
    try {
      const result = await alertsApi.testRule(rule.id);
      setTestResult({ ruleName: rule.name, data: result });
    } catch (error) {
      setRulesError(getParsedApiError(error));
    } finally {
      setBusyRule(null);
    }
  };

  return (
    <AppPage className="space-y-5">
      <PageHeader
        title={text.title}
        description={text.description}
      />

      {createError ? <ApiErrorAlert error={createError} onDismiss={() => setCreateError(null)} /> : null}
      {createSuccess ? (
        <InlineAlert
          title="创建成功"
          message={createSuccess}
          variant="success"
          action={(
            <button type="button" className="text-sm underline" onClick={() => setCreateSuccess(null)}>
              关闭
            </button>
          )}
        />
      ) : null}
      {rulesError ? <ApiErrorAlert error={rulesError} onDismiss={() => setRulesError(null)} /> : null}
      {!rulesLoading && !rulesLoadError && ruleSources && ruleSources.legacyConfigured > 0 ? (
        <InlineAlert
          title="存在环境变量告警规则"
          variant="warning"
          message={`环境变量配置了 ${ruleSources.legacyConfigured} 条有效规则，按当前启用的页面规则去重后有 ${ruleSources.legacyEffective} 条可供后台轮询。此数量不受页面筛选影响，也不表示后台轮询已启动。页面仅管理数据库规则；删除或禁用页面规则不会停用环境规则。若需停用，请在部署配置中修改 AGENT_EVENT_ALERT_RULES_JSON 并重新加载配置。`}
        />
      ) : null}

      <div className="grid items-stretch gap-5 xl:grid-cols-[380px_minmax(0,1fr)]">
        <AlertRuleForm onSubmit={handleCreateRule} isSubmitting={createLoading} />
        <div className="flex h-full min-h-0 flex-col gap-4">
          <AlertRuleList
            className="flex h-full min-h-0 flex-col"
            rules={rules}
            total={rulesTotal}
            page={rulesPage}
            pageSize={PAGE_SIZE}
            isLoading={rulesLoading}
            loadError={rulesLoadError}
            onRetry={() => setRulesRefreshKey((value) => value + 1)}
            enabledFilter={enabledFilter}
            alertTypeFilter={alertTypeFilter}
            onEnabledFilterChange={(value) => {
              setEnabledFilter(value);
              setRulesPage(1);
            }}
            onAlertTypeFilterChange={(value) => {
              setAlertTypeFilter(value);
              setRulesPage(1);
            }}
            onPageChange={setRulesPage}
            onToggleEnabled={(rule) => void handleToggleEnabled(rule)}
            onDelete={(rule) => void handleDeleteRule(rule)}
            onTest={(rule) => void handleTestRule(rule)}
            busyRule={busyRule}
          />
          {testResult ? (
            <InlineAlert
              title={text.testResult}
              variant={testVariant(testResult.data)}
              message={(
                <div className="space-y-2">
                  <p>{text.testRuleName}: {testResult.ruleName}</p>
                  {renderTestResultMessage(testResult.data)}
                </div>
              )}
            />
          ) : null}
        </div>
      </div>

      <AlertTriggerHistory
        triggers={triggers.result?.data?.items ?? []}
        isLoading={triggers.result === null}
        error={triggers.result?.error}
        onRetry={triggers.retry}
      >
        {triggers.lastPageData && (
          <HistoryPagination
            label={text.triggerPages}
            page={triggers.page}
            pageSize={triggers.lastPageData.pageSize}
            total={triggers.lastPageData.total}
            count={triggers.lastPageData.items.length}
            isLoading={triggers.result === null}
            onPageChange={triggers.setPage}
          />
        )}
      </AlertTriggerHistory>

      <Card title={text.notificationTitle} variant="bordered" padding="md" className="min-w-0">
        {!notifications.result ? <div role="status"><Loading label={text.notificationLoading} /></div> : null}
        {notifications.result?.error ? (
          <ApiErrorAlert error={notifications.result.error} actionLabel={t('common.retry')} onAction={notifications.retry} />
        ) : null}
        {notifications.result?.data?.items.length === 0 ? (
          <EmptyState
            icon={<BellRing className="h-6 w-6" />}
            title={text.notificationEmpty}
            description={text.notificationEmptyDescription}
          />
        ) : null}
        {notifications.result?.data && notifications.result.data.items.length > 0 ? (
          <div tabIndex={0} role="region" aria-label={text.notificationTitle} className="overflow-x-auto focus-visible:outline focus-visible:outline-cyan">
            <table className="w-full min-w-[680px] text-left text-sm">
              <thead className="border-b border-border/60 text-xs uppercase text-muted-text">
                <tr>
                  {text.notificationColumns.map((column) => <th key={column} scope="col" className="px-3 py-2 font-medium">{column}</th>)}
                </tr>
              </thead>
              <tbody className="divide-y divide-border/40">
                {notifications.result.data.items.map((notification) => (
                  <tr key={notification.id}>
                    <td className="px-3 py-3">{formatNotificationChannel(notification.channel, language)}</td>
                    <td className="px-3 py-3">{formatNotificationStatus(notification, language)}</td>
                    <td className="px-3 py-3">{notification.errorCode ?? '--'}</td>
                    <td className="px-3 py-3">{notification.latencyMs == null ? '--' : `${notification.latencyMs}ms`}</td>
                    <td className="px-3 py-3">{formatDateTime(notification.createdAt)}</td>
                    <td className="px-3 py-3">{notification.diagnostics ?? '--'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        {notifications.lastPageData && (
          <HistoryPagination
            label={text.notificationPages}
            page={notifications.page}
            pageSize={notifications.lastPageData.pageSize}
            total={notifications.lastPageData.total}
            count={notifications.lastPageData.items.length}
            isLoading={notifications.result === null}
            onPageChange={notifications.setPage}
          />
        )}
      </Card>
    </AppPage>
  );
};

export default AlertsPage;
