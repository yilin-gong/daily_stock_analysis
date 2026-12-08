import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../../contexts/UiLanguageContext';
import { UI_LANGUAGE_STORAGE_KEY } from '../../../utils/uiLanguage';
import { StockHistoryTrendDrawer } from '../StockHistoryTrendDrawer';
import type { AnalysisReport, HistoryItem } from '../../../types/analysis';

const report: AnalysisReport = {
  meta: {
    id: 1,
    queryId: 'q-1',
    stockCode: '600519',
    stockName: '贵州茅台',
    reportType: 'detailed',
    createdAt: '2026-03-20T08:00:00Z',
  },
  summary: {
    analysisSummary: '等待确认',
    operationAdvice: '买入',
    action: 'avoid',
    actionLabel: '回避',
    trendPrediction: '震荡',
    sentimentScore: 35,
  },
};

const items: HistoryItem[] = [
  {
    id: 1,
    queryId: 'q-1',
    stockCode: '600519',
    stockName: '贵州茅台',
    sentimentScore: 35,
    operationAdvice: '买入',
    action: 'avoid',
    actionLabel: '回避',
    trendPrediction: '震荡',
    createdAt: '2026-03-20T08:00:00Z',
  },
];

const archivedReview: AnalysisReport = { ...report, meta: { ...report.meta, stockCode: 'MARKET', reportType: 'market_review' } };
const archive: HistoryItem = {
  ...items[0], stockCode: 'MARKET', stockName: '大盘复盘', reportType: 'market_review', sentimentScore: 50,
  currentPrice: 194.35, modelUsed: 'synthetic-model', createdAt: '2026-12-08T12:30:00Z',
};

function renderArchive(overrides: Partial<React.ComponentProps<typeof StockHistoryTrendDrawer>> = {}) {
  const onClose = vi.fn();
  const onSelectRecord = vi.fn();
  const onRangeChange = vi.fn();
  render(<UiLanguageProvider><StockHistoryTrendDrawer report={archivedReview} items={[archive]}
    total={1} hasMore={false} isLoading={false} isLoadingMore={false} filters={{ range: 'all', model: 'all', sort: 'desc' }}
    onClose={onClose} onSelectRecord={onSelectRecord} onRangeChange={onRangeChange} onLoadMore={vi.fn()} onRetry={vi.fn()}
    {...overrides} /></UiLanguageProvider>);
  return { onClose, onSelectRecord, onRangeChange };
}

describe('StockHistoryTrendDrawer', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('uses structured action in summary and rows', () => {
    render(
      <StockHistoryTrendDrawer
        report={report}
        items={items}
        total={1}
        hasMore={false}
        isLoading={false}
        isLoadingMore={false}
        filters={{ range: 'all', model: 'all', sort: 'desc' }}
        onClose={vi.fn()}
        onRangeChange={vi.fn()}
        onLoadMore={vi.fn()}
        onSelectRecord={vi.fn()}
        onRetry={vi.fn()}
      />,
    );

    expect(screen.getAllByText('回避').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('买入')).not.toBeInTheDocument();
  });

  it('keeps full legacy operation advice when structured action is absent', () => {
    render(
      <StockHistoryTrendDrawer
        report={{
          ...report,
          summary: {
            ...report.summary,
            operationAdvice: '继续持有，等待突破',
            action: null,
            actionLabel: null,
          },
        }}
        items={[
          {
            ...items[0],
            operationAdvice: '继续持有，等待突破',
            action: null,
            actionLabel: null,
          },
        ]}
        total={1}
        hasMore={false}
        isLoading={false}
        isLoadingMore={false}
        filters={{ range: 'all', model: 'all', sort: 'desc' }}
        onClose={vi.fn()}
        onRangeChange={vi.fn()}
        onLoadMore={vi.fn()}
        onSelectRecord={vi.fn()}
        onRetry={vi.fn()}
      />,
    );

    expect(screen.getAllByText('继续持有，等待突破').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('持有')).not.toBeInTheDocument();
  });

  it('keeps multi-guard legacy advice as full text when structured action is absent', () => {
    render(
      <StockHistoryTrendDrawer
        report={{
          ...report,
          summary: {
            ...report.summary,
            operationAdvice: 'risk alert, avoid buying',
            action: null,
            actionLabel: null,
          },
        }}
        items={[
          {
            ...items[0],
            operationAdvice: 'risk alert, avoid buying',
            action: null,
            actionLabel: null,
          },
        ]}
        total={1}
        hasMore={false}
        isLoading={false}
        isLoadingMore={false}
        filters={{ range: 'all', model: 'all', sort: 'desc' }}
        onClose={vi.fn()}
        onRangeChange={vi.fn()}
        onLoadMore={vi.fn()}
        onSelectRecord={vi.fn()}
        onRetry={vi.fn()}
      />,
    );

    expect(screen.getAllByText('risk alert, avoid buying').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('回避')).not.toBeInTheDocument();
    expect(screen.queryByText('预警')).not.toBeInTheDocument();
  });

  it('uses localized taxonomy labels before server labels in English UI mode', () => {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');

    render(
      <UiLanguageProvider>
        <StockHistoryTrendDrawer
          report={{
            ...report,
            summary: {
              ...report.summary,
              action: 'sell',
              actionLabel: '买入',
            },
          }}
          items={[
            {
              ...items[0],
              action: 'sell',
              actionLabel: '买入',
            },
          ]}
          total={1}
          hasMore={false}
          isLoading={false}
          isLoadingMore={false}
          filters={{ range: 'all', model: 'all', sort: 'desc' }}
          onClose={vi.fn()}
          onRangeChange={vi.fn()}
          onLoadMore={vi.fn()}
          onSelectRecord={vi.fn()}
          onRetry={vi.fn()}
        />
      </UiLanguageProvider>,
    );

    expect(screen.getAllByText('Sell').length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('买入')).not.toBeInTheDocument();
  });

  it('shows the saved trading date, Eastern archive time and signed moves without stock placeholders', () => {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
    const { onClose, onSelectRecord, onRangeChange } = renderArchive({ items: [{ ...archive,
      marketReview: { region: 'us', sessionDate: '2026-12-07', indices: [
        { code: 'SPX', name: '标普 500', changePct: 1.25, sessionDate: '2026-12-07' },
        { code: 'NDX', name: '纳斯达克 100', changePct: -0.84, sessionDate: '2026-12-04' },
        { code: 'DJI', name: '道琼斯', changePct: 0 },
      ], sectors: ['科技', '金融', '能源', '公用事业', '医疗'].map((name, index) => ({ name, changePct: 1.25 - index, sessionDate: '2026-12-07' })) },
    }] });

    expect(screen.getByRole('heading', { name: '大盘复盘历史' })).toBeVisible();
    const record = within(screen.getByTestId('market-review-history-record'));
    expect(record.getByText('归档时间（美东）').parentElement).toHaveTextContent(/12月8日.*07:30/);
    expect(record.getByText('2026-12-07')).toHaveAttribute('datetime', '2026-12-07');
    const indices = within(record.getByRole('region', { name: '指数涨跌' }));
    expect(indices.getByText('+1.25%')).toHaveAttribute('data-direction', 'up');
    expect(indices.getByText('-0.84%')).toHaveAttribute('data-direction', 'down');
    expect(indices.getByText('0.00%')).toHaveAttribute('data-direction', 'flat');
    expect(indices.getByText('2026-12-04')).toHaveAttribute('datetime', '2026-12-04');
    expect(indices.getByText('行情日期未记录')).toBeVisible();
    fireEvent.click(record.getByText('查看其余 1 项板块涨跌'));
    expect(record.getByText('医疗')).toBeVisible();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    for (const placeholder of ['当前观点', '当前分数', '股价', '换手率', '回避', '50', '194.35', 'synthetic-model']) {
      expect(screen.queryByText(placeholder)).not.toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole('button', { name: '近30天' }));
    expect(onRangeChange).toHaveBeenCalledWith('30d');
    const open = record.getByRole('button', { name: '查看复盘报告' });
    expect(open).toHaveAttribute('aria-current', 'true');
    fireEvent.click(open);
    expect(onSelectRecord).toHaveBeenCalledExactlyOnceWith(1);
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('keeps each market session separate and explains missing older archives in English', () => {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');
    renderArchive({ report: { ...archivedReview, meta: { ...archivedReview.meta, reportType: 'detailed' } }, items: [
      { ...archive, marketReview: { region: 'us,jp', indices: [], sectors: [], markets: [
        { region: 'us', sessionDate: '2026-12-07', indices: [{ name: 'S&P 500', changePct: 2.5, sessionDate: '2026-12-07' }], sectors: [] },
        { region: 'jp', sessionDate: '2026-12-08', indices: [], sectors: [{ name: 'Technology', changePct: -0.002, sessionDate: '2026-12-08' }] },
      ] } },
      { ...archive, id: 2, createdAt: '2026-12-05T12:30:00', region: 'us', marketReview: null },
    ] });

    expect(screen.getByRole('heading', { name: 'Market review history' })).toBeVisible();
    const [latest, legacy] = screen.getAllByTestId('market-review-history-record');
    const [us, japan] = within(latest).getAllByTestId('market-review-history-market');
    expect(within(us).getByText('2026-12-07')).toBeVisible();
    expect(within(us).getByText('+2.50%')).toBeVisible();
    expect(within(us).queryByText('2026-12-08')).not.toBeInTheDocument();
    expect(within(japan).getByText('2026-12-08')).toBeVisible();
    expect(within(japan).getByText('-0.002%')).toBeVisible();
    expect(within(legacy).getByText('Archive time not recorded')).toBeVisible();
    expect(within(legacy).getByText('Trading session not recorded')).toBeVisible();
    expect(within(legacy).getByText('This archive has no saved index or sector moves.')).toBeVisible();
    expect(within(legacy).getByRole('button', { name: 'View market review' })).toBeEnabled();
  });
});
