import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import { UI_LANGUAGE_STORAGE_KEY } from '../../utils/uiLanguage';
import type { BacktestRunResponse, PerformanceMetrics } from '../../types/backtest';
import BacktestPage from '../BacktestPage';

const {
  mockGetResults,
  mockGetOverallPerformance,
  mockGetStockPerformance,
  mockRun,
} = vi.hoisted(() => ({
  mockGetResults: vi.fn(),
  mockGetOverallPerformance: vi.fn(),
  mockGetStockPerformance: vi.fn(),
  mockRun: vi.fn(),
}));

vi.mock('../../api/backtest', () => ({
  backtestApi: {
    getResults: mockGetResults,
    getOverallPerformance: mockGetOverallPerformance,
    getStockPerformance: mockGetStockPerformance,
    run: mockRun,
  },
}));

const basePerformance = {
  scope: 'overall',
  evalWindowDays: 10,
  engineVersion: 'test-engine',
  totalEvaluations: 3,
  completedCount: 2,
  insufficientCount: 1,
  longCount: 2,
  cashCount: 1,
  winCount: 1,
  lossCount: 1,
  neutralCount: 0,
  directionAccuracyPct: 66.7,
  winRatePct: 50,
  neutralRatePct: 0,
  avgStockReturnPct: 2.4,
  avgSimulatedReturnPct: 1.2,
  stopLossTriggerRate: 10,
  takeProfitTriggerRate: 20,
  ambiguousRate: 0,
  avgDaysToFirstHit: 3.5,
  adviceBreakdown: {},
  diagnostics: {},
};

const baseResultItem = {
  analysisHistoryId: 101,
  code: '600519',
  stockName: '贵州茅台',
  analysisDate: '2026-03-20',
  evalWindowDays: 10,
  engineVersion: 'test-engine',
  evalStatus: 'completed',
  operationAdvice: '继续持有',
  action: 'watch',
  actionLabel: '观望',
  trendPrediction: '震荡偏多',
  actualMovement: 'up',
  actualReturnPct: 3.8,
  directionExpected: 'long',
  directionCorrect: true,
  outcome: 'win',
  simulatedReturnPct: 3.8,
};

beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.clear();
  mockGetOverallPerformance.mockResolvedValue(basePerformance);
  mockGetStockPerformance.mockResolvedValue(null);
  mockGetResults.mockResolvedValue({
    total: 1,
    page: 1,
    limit: 20,
    items: [baseResultItem],
  });
  mockRun.mockResolvedValue({
    processed: 1,
    saved: 1,
    completed: 1,
    insufficient: 0,
    errors: 0,
  });
});

describe('BacktestPage', () => {
  function renderEnglishPage() {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');
    render(
      <UiLanguageProvider>
        <BacktestPage />
      </UiLanguageProvider>,
    );
  }

  it('renders shared surface inputs and prediction tracking outputs', async () => {
    render(<BacktestPage />);

    const filterInput = await screen.findByPlaceholderText('按股票代码筛选（留空表示全部）');
    const windowInput = screen.getByRole('spinbutton', { name: '评估窗口' });

    expect(filterInput).toHaveClass('input-surface');
    expect(filterInput).toHaveClass('input-focus-glow');
    expect(windowInput).toHaveClass('input-surface');
    expect(windowInput).toHaveClass('input-focus-glow');
    expect(screen.getByRole('heading', { level: 1, name: '回测' })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: '股票' })).toBe(filterInput);
    expect(screen.getByRole('spinbutton', { name: '评估窗口' })).toBe(windowInput);
    expect(screen.getByRole('combobox', { name: '结果阶段' })).toBeInTheDocument();

    expect(await screen.findByText('盈利')).toBeInTheDocument();
    expect(screen.getByText('已完成')).toBeInTheDocument();
    expect(screen.getByText('600519')).toBeInTheDocument();
    expect(screen.getByText('贵州茅台')).toBeInTheDocument();
    const resultRow = screen.getByText('600519').closest('tr');
    expect(resultRow).not.toBeNull();
    const rowScope = within(resultRow as HTMLElement);
    expect(rowScope.getByText('观望')).toBeInTheDocument();
    expect(rowScope.getByText('震荡偏多')).toBeInTheDocument();
    expect(rowScope.getByText('继续持有')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '报告方向预测' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '回测依据 · 操作建议' })).toBeInTheDocument();
    const forecastCell = rowScope.getByText('震荡偏多').closest('td') as HTMLElement;
    const basisCell = rowScope.getByText('继续持有').closest('td') as HTMLElement;
    expect(within(forecastCell).getByText('来源未记录')).toBeInTheDocument();
    expect(forecastCell).not.toContainElement(rowScope.getByText('观望'));
    expect(basisCell).toContainElement(rowScope.getByText('观望'));
    expect(screen.getByText('上涨')).toBeInTheDocument();
    expect(screen.getByText('窗口收益')).toBeInTheDocument();
    expect(screen.getByText('方向匹配')).toBeInTheDocument();
    expect(screen.getByText('做多')).toBeInTheDocument();
    expect(screen.getAllByLabelText('是').length).toBeGreaterThan(0);
    expect(screen.getByText('方向准确率')).toBeInTheDocument();
    expect(screen.getByText('平均模拟收益')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '结果集' })).toHaveAttribute('tabindex', '0');
  });

  it('keeps an unrecorded forecast or advice distinct from a saved flat market result', async () => {
    mockGetResults.mockResolvedValueOnce({ total: 1, page: 1, limit: 20, items: [{ ...baseResultItem,
      trendPrediction: null, operationAdvice: null, action: null, actionLabel: null, directionExpected: 'flat',
      actualMovement: 'flat', actualReturnPct: 0, outcome: 'neutral',
    }] });

    render(<BacktestPage />);

    const row = (await screen.findByText('贵州茅台')).closest('tr') as HTMLElement;
    expect(within(row).getByText('预测未记录')).toBeInTheDocument();
    expect(within(row).getByText('建议未记录')).toBeInTheDocument();
    expect(within(row).getByText('回测规则方向未核实')).toBeInTheDocument();
    expect(within(row).getByText('持平')).toBeInTheDocument();
    expect(within(row).getByText('0.0%')).toBeInTheDocument();
  });

  it('shows a usable empty state when no performance summary or results have been saved', async () => {
    mockGetOverallPerformance.mockResolvedValueOnce(null);
    mockGetResults.mockResolvedValueOnce({ total: 0, page: 1, limit: 20, items: [] });

    render(<BacktestPage />);

    expect(await screen.findByText('暂无结果')).toBeInTheDocument();
    expect(screen.getByText('暂无指标')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '运行回测' })).toBeEnabled();
    expect(mockGetResults).toHaveBeenCalledWith({ page: 1, limit: 20 });
  });

  it('shows risk from usable simulated samples and the compounding assumption', async () => {
    mockGetOverallPerformance.mockResolvedValueOnce({
      ...basePerformance, diagnostics: { sampleRisk: { sampleCount: 2, maxDrawdownPct: 19, sharpePerSample: 0 } },
    });
    render(<BacktestPage />);
    fireEvent.click(await screen.findByText('信号样本风险'));
    expect(screen.getByText('19.0%')).toBeVisible();
    expect(screen.getByText('0.00')).toBeVisible();
    expect(screen.getByText(/信号持有期可能重叠/)).toBeVisible();
  });

  it('compares paired sample indexes and keeps the selected symbol scope', async () => {
    const comparison = {
      status: 'available', cohortCount: 2, memberCount: 3, skippedCohortCount: 1,
      strategyReturnPct: -7.3, holdReturnPct: 0.7, maxDrawdownPct: 10, sharpePerCohort: -0.38,
      points: [
        { analysisDate: '2026-11-25', memberCount: 2, strategyReturnPct: 3, holdReturnPct: 6, strategyIndex: 103, holdIndex: 106 },
        { analysisDate: '2026-11-27', memberCount: 1, strategyReturnPct: -10, holdReturnPct: -5, strategyIndex: 92.7, holdIndex: 100.7 },
      ],
    };
    mockGetOverallPerformance.mockResolvedValue({ ...basePerformance, diagnostics: { activeLongCohort: comparison } });
    mockGetStockPerformance.mockResolvedValue({
      ...basePerformance, code: 'NVDA', scope: 'stock', diagnostics: { activeLongCohort: { ...comparison, status: 'empty', points: [] } },
    });
    render(<BacktestPage />);

    const card = within(await screen.findByRole('region', { name: '同日多头等权回测' }));
    expect(card.getByRole('img')).toBeVisible();
    expect(card.getByText('-7.30%')).toBeVisible();
    expect(card.getByText('+0.70%')).toBeVisible();
    expect(card.getByText(/前向评估窗口可能重叠/)).toBeVisible();
    expect(card.getByText(/另有 1 个分析日/)).toBeVisible();
    const dates = card.getByRole('combobox', { name: '查看分析日' });
    expect(dates).toHaveValue('2026-11-27');
    fireEvent.change(dates, { target: { value: '2026-11-25' } });
    expect(card.getByText('模拟退出 +3.00% · 指数 103')).toBeVisible();
    expect(card.getByText('持有至窗口结束 +6.00% · 指数 106')).toBeVisible();

    fireEvent.change(screen.getByRole('textbox', { name: '股票' }), { target: { value: 'NVDA' } });
    fireEvent.click(screen.getByRole('button', { name: '应用筛选' }));
    expect(await screen.findByText('暂无收益配对齐全的买入或加仓样本。')).toBeVisible();
    const filteredCard = within(screen.getByRole('region', { name: '同日多头等权回测' }));
    expect(filteredCard.getByText(/NVDA/)).toBeVisible();
    expect(filteredCard.queryByRole('img')).not.toBeInTheDocument();
  });

  it('loads existing results and retries the summary when the performance endpoint fails', async () => {
    mockGetOverallPerformance.mockRejectedValueOnce(new Error('Summary unavailable'));

    render(<BacktestPage />);

    const error = await screen.findByRole('alert');
    expect(error).toHaveTextContent('Summary unavailable');
    expect(await screen.findByText('贵州茅台')).toBeInTheDocument();
    expect(screen.queryByText('暂无指标')).not.toBeInTheDocument();

    fireEvent.click(within(error).getByRole('button', { name: '重试' }));

    expect(await screen.findByText('方向准确率')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(mockGetResults).toHaveBeenCalledTimes(1);
  });

  it('shows saved results while metrics load without replacing a draft window', async () => {
    let resolveMetrics!: (value: PerformanceMetrics) => void;
    mockGetOverallPerformance.mockReturnValueOnce(new Promise<PerformanceMetrics>((resolve) => {
      resolveMetrics = resolve;
    }));

    render(<BacktestPage />);

    expect(await screen.findByText('贵州茅台')).toBeVisible();
    expect(screen.getByText('正在加载指标…')).toBeVisible();
    const input = screen.getByRole('spinbutton', { name: '评估窗口' });
    fireEvent.change(input, { target: { value: '15' } });
    await act(async () => resolveMetrics(basePerformance));

    expect(input).toHaveValue(15);
    expect(await screen.findByText('方向准确率')).toBeVisible();
    expect(mockGetResults).toHaveBeenCalledExactlyOnceWith({ page: 1, limit: 20 });
    expect(screen.getByText('全部股票 · 所有窗口')).toBeVisible();
  });

  it('distinguishes a failed results request from a successful empty result and retries the read', async () => {
    mockGetResults.mockRejectedValueOnce(new Error('Results unavailable'));
    render(<BacktestPage />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Results unavailable');
    expect(screen.queryByText('暂无结果')).not.toBeInTheDocument();
    fireEvent.click(within(alert).getByRole('button', { name: '重试' }));

    expect(await screen.findByText('贵州茅台')).toBeVisible();
    expect(mockRun).not.toHaveBeenCalled();
  });

  it('shows the applied scope on a filtered empty result and clears the scope without running a backtest', async () => {
    mockGetResults.mockImplementation(async ({ code }: { code?: string }) => ({
      total: code ? 0 : 1, page: 1, limit: 20, items: code ? [] : [baseResultItem],
    }));
    render(<BacktestPage />);
    expect(await screen.findByText('贵州茅台')).toBeVisible();

    const input = screen.getByRole('textbox', { name: '股票' });
    fireEvent.change(input, { target: { value: 'DEMO' } });
    fireEvent.click(screen.getByRole('button', { name: '应用筛选' }));

    expect(await screen.findByText('没有符合筛选条件的结果')).toBeVisible();
    expect(screen.getByText('当前结果范围为 筛选 DEMO · 所有窗口。')).toBeVisible();
    expect(screen.getByText('暂无 DEMO 的匹配指标')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }));

    expect(await screen.findByText('贵州茅台')).toBeVisible();
    expect(input).toHaveValue('');
    expect(mockRun).not.toHaveBeenCalled();
  });

  it('keeps draft filters out of the loaded result headings and pagination', async () => {
    const result = { total: 21, page: 1, limit: 20, items: [baseResultItem] };
    mockGetResults.mockResolvedValueOnce(result).mockResolvedValueOnce({ ...result, page: 2 });

    render(<BacktestPage />);

    expect(await screen.findByText('全部股票 · 所有窗口')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('按股票代码筛选（留空表示全部）'), { target: { value: 'aapl' } });
    fireEvent.change(screen.getByRole('spinbutton', { name: '评估窗口' }), { target: { value: '1' } });
    fireEvent.change(screen.getByDisplayValue('全部阶段'), { target: { value: 'intraday' } });
    fireEvent.change(screen.getByLabelText('分析开始日期'), { target: { value: '2026-03-01' } });

    expect(screen.getByText('全部股票 · 所有窗口')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '窗口收益' })).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: '实际表现' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '2' }));

    expect(await screen.findByText('共 21 条结果 · 第 2 / 2 页')).toBeInTheDocument();
    expect(mockGetResults).toHaveBeenLastCalledWith({ page: 2, limit: 20 });

    fireEvent.click(screen.getByRole('button', { name: '应用筛选' }));

    expect(await screen.findByRole('columnheader', { name: '实际表现' })).toBeInTheDocument();
    expect(screen.getByText('筛选 AAPL · 1 日窗口 · 盘中 · 自 2026-03-01')).toBeInTheDocument();
    expect(mockGetResults).toHaveBeenLastCalledWith({
      code: 'AAPL', evalWindowDays: 1, analysisDateFrom: '2026-03-01', analysisPhase: 'intraday', page: 1, limit: 20,
    });
  });

  it('labels a phase-filtered blank window as server-selected instead of all windows', async () => {
    render(<BacktestPage />);
    expect(await screen.findByText('全部股票 · 所有窗口')).toBeVisible();
    fireEvent.change(screen.getByRole('combobox', { name: '结果阶段' }), { target: { value: 'intraday' } });
    fireEvent.click(screen.getByRole('button', { name: '应用筛选' }));

    expect(await screen.findByText('全部股票 · 自动选择评估窗口 · 盘中')).toBeVisible();
    expect(screen.getByText('可填写评估窗口，查看指定交易日数的结果。')).toBeVisible();
    expect(within(screen.getByRole('region', { name: '结果集' })).getByText('10 日窗口')).toBeVisible();
    expect(mockGetResults).toHaveBeenLastCalledWith({ analysisPhase: 'intraday', page: 1, limit: 20 });
  });

  it('falls back to the taxonomy label when backtest actionLabel is missing', async () => {
    mockGetResults.mockResolvedValueOnce({
      total: 1,
      page: 1,
      limit: 20,
      items: [
        {
          ...baseResultItem,
          action: 'watch',
          actionLabel: null,
        },
      ],
    });

    render(<BacktestPage />);

    const codeCell = await screen.findByText('600519');
    const resultRow = codeCell.closest('tr');
    expect(resultRow).not.toBeNull();
    const rowScope = within(resultRow as HTMLElement);
    expect(rowScope.getByText('观望')).toBeInTheDocument();
    expect(rowScope.getByText('继续持有')).toBeInTheDocument();
  });

  it('uses localized taxonomy labels before server labels in English UI mode', async () => {
    mockGetResults.mockResolvedValueOnce({
      total: 1,
      page: 1,
      limit: 20,
      items: [
        {
          ...baseResultItem,
          operationAdvice: 'continue holding',
          action: 'watch',
          actionLabel: '观望',
          trendPrediction: 'range-bound',
        },
      ],
    });

    renderEnglishPage();

    const codeCell = await screen.findByText('600519');
    const resultRow = codeCell.closest('tr');
    expect(resultRow).not.toBeNull();
    const rowScope = within(resultRow as HTMLElement);
    expect(rowScope.getByText('Watch')).toBeInTheDocument();
    expect(rowScope.getByText('continue holding')).toBeInTheDocument();
    expect(rowScope.queryByText('观望')).not.toBeInTheDocument();
  });

  it('keeps operation advice visible when backtest action fields are absent for multi-guard advice', async () => {
    mockGetResults.mockResolvedValueOnce({
      total: 1,
      page: 1,
      limit: 20,
      items: [
        {
          ...baseResultItem,
          operationAdvice: 'risk alert, avoid buying',
          action: null,
          actionLabel: null,
        },
      ],
    });

    render(<BacktestPage />);

    const codeCell = await screen.findByText('600519');
    const resultRow = codeCell.closest('tr');
    expect(resultRow).not.toBeNull();
    const rowScope = within(resultRow as HTMLElement);
    expect(rowScope.getByText('震荡偏多')).toBeInTheDocument();
    expect(rowScope.getByText('risk alert, avoid buying')).toBeInTheDocument();
    expect(rowScope.queryByText('回避')).not.toBeInTheDocument();
    expect(rowScope.queryByText('预警')).not.toBeInTheDocument();
  });

  it('renders backtest controls and result headings in English UI mode', async () => {
    renderEnglishPage();

    expect(await screen.findByPlaceholderText('Filter by stock code (leave empty for all)')).toBeInTheDocument();
    expect(screen.getByText('Evaluation window')).toBeInTheDocument();
    expect(screen.getAllByText('Phase').length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Run backtest' })).toBeInTheDocument();
    expect(screen.getByText('Window return')).toBeInTheDocument();
    expect(screen.getByText('Direction match')).toBeInTheDocument();
    expect(screen.getByText('Direction accuracy')).toBeInTheDocument();
    expect(screen.queryByText('运行回测')).not.toBeInTheDocument();
    expect(screen.queryByText('窗口收益')).not.toBeInTheDocument();
  });

  it('filters results with stock code, window, phase, and analysis date range when clicking Filter', async () => {
    render(<BacktestPage />);

    const filterInput = await screen.findByPlaceholderText('按股票代码筛选（留空表示全部）');
    const windowInput = screen.getByRole('spinbutton', { name: '评估窗口' });
    const phaseSelect = screen.getByDisplayValue('全部阶段');
    const fromInput = screen.getByLabelText('分析开始日期');
    const toInput = screen.getByLabelText('分析结束日期');

    fireEvent.change(filterInput, { target: { value: 'aapl' } });
    fireEvent.change(windowInput, { target: { value: '20' } });
    fireEvent.change(phaseSelect, { target: { value: 'intraday' } });
    fireEvent.change(fromInput, { target: { value: '2026-03-01' } });
    fireEvent.change(toInput, { target: { value: '2026-03-31' } });
    fireEvent.click(screen.getByRole('button', { name: '应用筛选' }));

    await waitFor(() => {
      expect(mockGetResults).toHaveBeenLastCalledWith({
        code: 'AAPL',
        evalWindowDays: 20,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
        analysisPhase: 'intraday',
        page: 1,
        limit: 20,
      });
      expect(mockGetStockPerformance).toHaveBeenLastCalledWith('AAPL', {
        evalWindowDays: 20,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
        analysisPhase: 'intraday',
      });
    });
  });

  it('runs a backtest and refreshes results using the shared filter values', async () => {
    mockRun.mockResolvedValueOnce({
      processed: 0,
      saved: 0,
      completed: 0,
      insufficient: 0,
      errors: 0,
      message: '未找到符合条件的历史分析记录',
      diagnostics: { emptyReason: 'no_matching_analysis' },
    });
    render(<BacktestPage />);

    const filterInput = await screen.findByPlaceholderText('按股票代码筛选（留空表示全部）');
    const windowInput = screen.getByRole('spinbutton', { name: '评估窗口' });
    const fromInput = screen.getByLabelText('分析开始日期');
    const toInput = screen.getByLabelText('分析结束日期');

    fireEvent.change(filterInput, { target: { value: '600519.SH' } });
    fireEvent.change(windowInput, { target: { value: '15' } });
    fireEvent.change(fromInput, { target: { value: '2026-03-01' } });
    fireEvent.change(toInput, { target: { value: '2026-03-31' } });
    fireEvent.click(screen.getByRole('button', { name: '运行回测' }));

    await waitFor(() => {
      expect(mockRun).toHaveBeenCalledWith({
        code: '600519.SH',
        evalWindowDays: 15,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
      });
    });

    await waitFor(() => {
      expect(mockGetResults).toHaveBeenLastCalledWith({
        code: '600519.SH',
        evalWindowDays: 15,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
        analysisPhase: undefined,
        page: 1,
        limit: 20,
      });
      expect(mockGetStockPerformance).toHaveBeenLastCalledWith('600519.SH', {
        evalWindowDays: 15,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
        analysisPhase: undefined,
      });
    });

    expect(await screen.findByText('已处理:')).toBeInTheDocument();
    expect(screen.getByText('已保存:')).toBeInTheDocument();
    expect(screen.getByText('没有符合本次回测条件的历史分析。')).toBeInTheDocument();
  });

  it('uses backend-applied eval window when run input is empty', async () => {
    mockRun.mockResolvedValueOnce({
      processed: 0,
      saved: 0,
      completed: 0,
      insufficient: 0,
      errors: 0,
      appliedEvalWindowDays: 10,
      message: '未找到符合条件的历史分析记录',
      diagnostics: { emptyReason: 'no_matching_analysis' },
    });
    render(<BacktestPage />);

    const filterInput = await screen.findByPlaceholderText('按股票代码筛选（留空表示全部）');
    const windowInput = screen.getByRole('spinbutton', { name: '评估窗口' });
    const fromInput = screen.getByLabelText('分析开始日期');
    const toInput = screen.getByLabelText('分析结束日期');

    fireEvent.change(filterInput, { target: { value: '600519.SH' } });
    fireEvent.change(windowInput, { target: { value: '' } });
    fireEvent.change(fromInput, { target: { value: '2026-03-01' } });
    fireEvent.change(toInput, { target: { value: '2026-03-31' } });
    fireEvent.click(screen.getByRole('button', { name: '运行回测' }));

    await waitFor(() => {
      expect(mockRun).toHaveBeenCalledWith({
        code: '600519.SH',
        evalWindowDays: undefined,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
      });
    });

    await waitFor(() => {
      expect(windowInput).toHaveValue(10);
      expect(mockGetResults).toHaveBeenLastCalledWith({
        code: '600519.SH',
        evalWindowDays: 10,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
        analysisPhase: undefined,
        page: 1,
        limit: 20,
      });
      expect(mockGetStockPerformance).toHaveBeenLastCalledWith('600519.SH', {
        evalWindowDays: 10,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
        analysisPhase: undefined,
      });
      expect(mockGetOverallPerformance).toHaveBeenLastCalledWith({
        evalWindowDays: 10,
        analysisDateFrom: '2026-03-01',
        analysisDateTo: '2026-03-31',
        analysisPhase: undefined,
      });
    });

    expect(await screen.findByText('没有符合本次回测条件的历史分析。')).toBeInTheDocument();
  });

  it('runs single-session validation once in the selected scope without force', async () => {
    let resolveRun!: (value: BacktestRunResponse) => void;
    mockRun.mockReturnValueOnce(new Promise<BacktestRunResponse>((resolve) => { resolveRun = resolve; }));
    render(<BacktestPage />);

    await screen.findByText('贵州茅台');
    fireEvent.change(screen.getByRole('textbox', { name: '股票' }), { target: { value: 'demo' } });
    fireEvent.change(screen.getByRole('spinbutton', { name: '评估窗口' }), { target: { value: '10' } });
    fireEvent.change(screen.getByLabelText('分析开始日期'), { target: { value: '2026-06-08' } });
    fireEvent.change(screen.getByLabelText('分析结束日期'), { target: { value: '2026-06-09' } });
    fireEvent.change(screen.getByRole('combobox', { name: '结果阶段' }), { target: { value: 'intraday' } });
    fireEvent.click(screen.getByRole('button', { name: '重新计算已有结果' }));

    const nextDay = screen.getByRole('button', { name: '运行次日验证' });
    const run = screen.getByRole('button', { name: '运行回测' });
    act(() => {
      nextDay.click();
      run.click();
    });

    expect(mockRun.mock.calls).toStrictEqual([[{
      code: 'DEMO', evalWindowDays: 1, analysisDateFrom: '2026-06-08', analysisDateTo: '2026-06-09',
    }]]);
    expect(run).toBeDisabled();
    expect(screen.getByText('阶段只筛选已保存的结果和指标。')).toBeVisible();
    await act(async () => resolveRun({
      processed: 6, saved: 1, completed: 0, insufficient: 1, errors: 0,
      waitingForTradingDays: 2, unusableAnchorOrCalendar: 3, appliedEvalWindowDays: 1,
      diagnostics: { emptyReason: 'waiting_for_trading_days' },
    }));

    await waitFor(() => {
      expect(mockGetResults).toHaveBeenLastCalledWith({
        code: 'DEMO',
        evalWindowDays: 1,
        analysisDateFrom: '2026-06-08',
        analysisDateTo: '2026-06-09',
        analysisPhase: 'intraday',
        page: 1,
        limit: 20,
      });
      expect(mockGetOverallPerformance).toHaveBeenLastCalledWith({
        evalWindowDays: 1,
        analysisDateFrom: '2026-06-08',
        analysisDateTo: '2026-06-09',
        analysisPhase: 'intraday',
      });
    });

    expect(screen.getByText('实际表现')).toBeInTheDocument();
    expect(screen.getByText('准确性')).toBeInTheDocument();
    expect(screen.getByText('次日验证比较报告参考交易日收盘与随后第一个交易日收盘。')).toBeInTheDocument();
    expect(screen.getByText('等待交易日')).toHaveTextContent('等待交易日 2');
    expect(screen.getByText('缺少日线')).toHaveTextContent('缺少日线 1');
    expect(screen.getByText('锚点或日历不可用')).toHaveTextContent('锚点或日历不可用 3');
    expect(screen.getByText('所需交易日尚未收盘，暂缓验证。')).toBeVisible();
  });

  it('rejects invalid evaluation windows and reversed dates before issuing a run', async () => {
    render(<BacktestPage />);
    const window = screen.getByRole('spinbutton', { name: '评估窗口' });
    fireEvent.change(window, { target: { value: '1.5' } });
    fireEvent.click(screen.getByRole('button', { name: '运行回测' }));
    expect(screen.getByRole('alert')).toHaveTextContent('评估窗口须为 1 至 120 的整数。');
    expect(window).toHaveAttribute('aria-invalid', 'true');
    expect(mockRun).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('分析开始日期'), { target: { value: '2026-06-09' } });
    fireEvent.change(screen.getByLabelText('分析结束日期'), { target: { value: '2026-06-01' } });
    fireEvent.click(screen.getByRole('button', { name: '运行次日验证' }));
    expect(screen.getByRole('alert')).toHaveTextContent('分析开始日期不能晚于结束日期。');
    expect(mockRun).not.toHaveBeenCalled();
  });

  it.each([
    { code: 'ECONNABORTED', message: 'timeout of 300000ms exceeded' },
    { response: { status: 504, data: '' } },
  ])('refreshes saved results for an unconfirmed run without resubmitting the backtest (%j)', async (error) => {
    mockRun.mockRejectedValueOnce(error);
    render(<BacktestPage />);
    fireEvent.change(screen.getByRole('textbox', { name: '股票' }), { target: { value: 'DEMO' } });
    fireEvent.click(screen.getByRole('button', { name: '运行次日验证' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('服务器可能仍在计算。');
    fireEvent.change(screen.getByRole('textbox', { name: '股票' }), { target: { value: 'OTHER' } });
    fireEvent.click(within(alert).getByRole('button', { name: '刷新结果' }));

    expect(mockGetResults).toHaveBeenLastCalledWith(expect.objectContaining({ code: 'DEMO', evalWindowDays: 1 }));
    expect(mockRun).toHaveBeenCalledTimes(1);
  });
});
