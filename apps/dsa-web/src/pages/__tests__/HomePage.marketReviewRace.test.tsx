import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { analysisApi } from '../../api/analysis';
import { agentApi } from '../../api/agent';
import { historyApi } from '../../api/history';
import { systemConfigApi } from '../../api/systemConfig';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import { useDashboardLifecycle } from '../../hooks/useDashboardLifecycle';
import { useStockPoolStore } from '../../stores';
import type { AnalysisReport, HistoryItem, TaskInfo, TaskStatus } from '../../types/analysis';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import HomePage from '../HomePage';

vi.mock('../../api/analysis', async (importOriginal) => {
  const api = await importOriginal<typeof import('../../api/analysis')>();
  return {
    ...api,
    analysisApi: { ...api.analysisApi, triggerMarketReview: vi.fn(), getStatus: vi.fn() },
  };
});

vi.mock('../../api/agent', () => ({ agentApi: { getSkills: vi.fn() } }));
vi.mock('../../api/history', () => ({
  historyApi: { getDetail: vi.fn(), getDiagnostics: vi.fn(), getList: vi.fn(), getNews: vi.fn(), getStockBarList: vi.fn() },
}));
vi.mock('../../api/systemConfig', () => ({
  systemConfigApi: { getSetupStatus: vi.fn(), getWatchlist: vi.fn() },
}));
vi.mock('../../hooks/useDashboardLifecycle', () => ({ useDashboardLifecycle: vi.fn() }));
vi.mock('../../hooks/useStockIndex', () => {
  const index: never[] = [];
  return { useStockIndex: () => ({ index, loaded: true, loading: false, error: null }) };
});

const taskAccepted = {
  taskId: 'market-review',
  status: 'accepted' as const,
  message: 'Market review submitted',
  region: 'us' as const,
  sendNotification: true,
};
const processing: TaskStatus = { taskId: taskAccepted.taskId, status: 'processing', progress: 30 };

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((finish) => { resolve = finish; });
  return { promise, resolve };
}

function BrowserBackControl() {
  const navigate = useNavigate();
  return <button type="button" onClick={() => navigate(-1)}>Browser Back</button>;
}

async function renderHome(path = '/') {
  let unmount!: () => void;
  await act(async () => {
    ({ unmount } = render(
      <MemoryRouter initialEntries={[path]}>
        <BrowserBackControl />
        <UiLanguageProvider>
          <HomePage />
        </UiLanguageProvider>
      </MemoryRouter>,
    ));
  });
  return unmount;
}

async function openMarketReviewControls() {
  const unmount = await renderHome();
  fireEvent.click(screen.getByText('大盘复盘', { selector: 'summary' }));
  return { unmount, runButton: screen.getByRole('button', { name: '生成大盘复盘' }) };
}

describe('Home market review requests', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.useFakeTimers();
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
    useStockPoolStore.getState().resetDashboardState();
    vi.mocked(systemConfigApi.getWatchlist).mockResolvedValue([]);
    vi.mocked(systemConfigApi.getSetupStatus).mockResolvedValue({
      isComplete: true, readyForSmoke: true, requiredMissingKeys: [], nextStepKey: null, checks: [],
    });
    vi.mocked(agentApi.getSkills).mockResolvedValue({ skills: [], default_skill_id: '' });
    vi.mocked(historyApi.getDiagnostics).mockResolvedValue({
      status: 'unknown', statusLabel: '未知', reason: '无诊断信息', components: {}, copyText: '',
    });
    vi.mocked(historyApi.getList).mockResolvedValue({ total: 0, page: 1, limit: 20, items: [] });
    vi.mocked(historyApi.getNews).mockResolvedValue({ total: 0, items: [] });
    vi.mocked(historyApi.getStockBarList).mockResolvedValue({ total: 0, items: [] });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    window.localStorage.removeItem(UI_LANGUAGE_STORAGE_KEY);
  });

  it('waits for an in-flight status before scheduling the next poll', async () => {
    const slowStatus = deferred<TaskStatus>();
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue(taskAccepted);
    vi.mocked(analysisApi.getStatus)
      .mockResolvedValueOnce(processing)
      .mockReturnValueOnce(slowStatus.promise)
      .mockResolvedValueOnce({ taskId: taskAccepted.taskId, status: 'completed', marketReviewReport: 'US report' });
    const { runButton } = await openMarketReviewControls();

    await act(async () => { fireEvent.click(runButton); });
    expect(analysisApi.getStatus).toHaveBeenCalledTimes(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(8000); });
    expect(analysisApi.getStatus).toHaveBeenCalledTimes(2);
    expect(analysisApi.getStatus).toHaveBeenLastCalledWith(taskAccepted.taskId, { signal: expect.any(AbortSignal) });

    await act(async () => { slowStatus.resolve(processing); });
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(analysisApi.getStatus).toHaveBeenCalledTimes(3);
    expect(screen.getByText('US report')).toBeInTheDocument();
  });

  it('ignores a status callback that resolves after leaving the page', async () => {
    const slowStatus = deferred<TaskStatus>();
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue(taskAccepted);
    vi.mocked(analysisApi.getStatus).mockReturnValue(slowStatus.promise);
    const { runButton, unmount } = await openMarketReviewControls();

    await act(async () => { fireEvent.click(runButton); });
    const signal = vi.mocked(analysisApi.getStatus).mock.calls[0][1]?.signal;
    expect(signal?.aborted).toBe(false);
    unmount();
    expect(signal?.aborted).toBe(true);

    await act(async () => { slowStatus.resolve(processing); });
    await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
    expect(analysisApi.getStatus).toHaveBeenCalledTimes(1);
  });

  it.each(['Browser Back', '返回看板'])('ignores a status returned after %s closes the live review', async (backButton) => {
    const slowStatus = deferred<TaskStatus>();
    vi.mocked(analysisApi.triggerMarketReview).mockResolvedValue(taskAccepted);
    vi.mocked(analysisApi.getStatus).mockReturnValue(slowStatus.promise);
    const { runButton } = await openMarketReviewControls();

    await act(async () => { fireEvent.click(runButton); });
    const signal = vi.mocked(analysisApi.getStatus).mock.calls[0][1]?.signal;
    expect(signal?.aborted).toBe(false);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: backButton })); });
    expect(signal?.aborted).toBe(true);

    await act(async () => { slowStatus.resolve(processing); });
    await act(async () => { await vi.advanceTimersByTimeAsync(6000); });
    expect(analysisApi.getStatus).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('大盘复盘进行中')).toBeNull();
  });

  it('submits only once when the run button is activated twice before a response', async () => {
    const submission = deferred<typeof taskAccepted>();
    vi.mocked(analysisApi.triggerMarketReview).mockReturnValue(submission.promise);
    vi.mocked(analysisApi.getStatus).mockResolvedValue(processing);
    const { runButton } = await openMarketReviewControls();

    await act(async () => {
      runButton.click();
      runButton.click();
    });
    expect(analysisApi.triggerMarketReview).toHaveBeenCalledTimes(1);
    await act(async () => { submission.resolve(taskAccepted); });
    expect(analysisApi.getStatus).toHaveBeenCalledTimes(1);
  });

  it('keeps the submission running when returning to the dashboard before it is accepted', async () => {
    const submission = deferred<typeof taskAccepted>();
    vi.mocked(analysisApi.triggerMarketReview).mockReturnValue(submission.promise);
    const { runButton } = await openMarketReviewControls();

    await act(async () => { fireEvent.click(runButton); });
    expect(analysisApi.triggerMarketReview).toHaveBeenCalledExactlyOnceWith({
      sendNotification: true, regions: undefined,
    });
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '返回看板' })); });
    await act(async () => { submission.resolve(taskAccepted); });
    expect(analysisApi.getStatus).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: '研究看板' })).toBeVisible();
  });

  it('keeps a linked report pinned when a new analysis of the same stock completes', async () => {
    const pinned: HistoryItem = {
      id: 7, stockCode: 'DEMO', stockName: 'Demo', queryId: 'pinned', createdAt: '2026-11-30T13:00:00Z',
    };
    const newest: HistoryItem = {
      ...pinned, id: 9, queryId: 'newest', createdAt: '2026-12-01T13:00:00Z',
    };
    const reportFor = (item: HistoryItem, text: string): AnalysisReport => ({
      meta: { ...item, stockName: item.stockName ?? item.stockCode, reportType: 'detailed', reportLanguage: 'zh' },
      summary: { analysisSummary: text, operationAdvice: '观察', trendPrediction: '震荡', sentimentScore: 55 },
    });
    vi.mocked(historyApi.getDetail).mockImplementation(async (id) => id === pinned.id
      ? reportFor(pinned, '固定报告正文')
      : reportFor(newest, '新报告正文'));
    await renderHome('/?report=7');
    expect(screen.getByText('固定报告正文')).toBeVisible();

    const completedTask: TaskInfo = {
      taskId: newest.queryId, stockCode: newest.stockCode, status: 'completed', progress: 100,
      reportType: 'detailed', createdAt: newest.createdAt,
    };
    const historyUpdate = deferred<Awaited<ReturnType<typeof historyApi.getList>>>();
    vi.mocked(historyApi.getList).mockReturnValue(historyUpdate.promise);
    const lifecycle = vi.mocked(useDashboardLifecycle).mock.lastCall?.[0];
    expect(lifecycle).toBeDefined();
    if (!lifecycle) throw new Error('Dashboard lifecycle was not registered');
    await act(async () => {
      lifecycle.syncTaskUpdated(completedTask);
      const refreshing = lifecycle.refreshHistoryForCompletedTask?.(completedTask) ?? lifecycle.refreshHistory(true);
      historyUpdate.resolve({ total: 2, page: 1, limit: 20, items: [newest, pinned] });
      await refreshing;
    });

    expect(screen.getByText('固定报告正文')).toBeVisible();
    expect(screen.queryByText('新报告正文')).toBeNull();
    expect(historyApi.getDetail).toHaveBeenCalledExactlyOnceWith(pinned.id);
  });
});
