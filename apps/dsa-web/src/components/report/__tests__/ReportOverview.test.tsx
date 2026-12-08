import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ReportOverview } from '../ReportOverview';

const baseMeta = {
  queryId: 'q-1',
  stockCode: '600519',
  stockName: '贵州茅台',
  reportType: 'detailed' as const,
  reportLanguage: 'zh' as const,
  createdAt: '2026-03-21T08:00:00Z',
};

const baseSummary = {
  analysisSummary: '趋势维持强势',
  operationAdvice: '继续观察买点',
  trendPrediction: '短线震荡偏强',
  sentimentScore: 78,
};

describe('ReportOverview', () => {
  it('labels the recorded directional forecast apart from the market snapshot and sentiment score', () => {
    render(<ReportOverview meta={{ ...baseMeta, id: 72, currentPrice: 203.2, changePct: 2.5,
      responseModel: 'gpt-6.2-sol', requestedModel: 'codex' }}
    summary={{ ...baseSummary, trendPrediction: '未来走势偏弱', trendPredictionSource: 'model' }} />);

    const forecast = within(screen.getByTestId('report-ai-forecast'));
    expect(forecast.getByRole('heading', { name: 'AI 方向预测' })).toBeInTheDocument();
    expect(forecast.getByText('未来走势偏弱')).toBeInTheDocument();
    expect(forecast.getByText('gpt-6.2-sol')).toBeVisible();
    expect(forecast.getByText(/报告未记录预测期限.*报告未附复盘结果/)).toBeVisible();
    expect(forecast.getByRole('link', { name: '查看本报告的信号与复盘' })).toHaveAttribute('href', '/decision-signals?sourceReportId=72');
    expect(forecast.queryByText('203.20')).not.toBeInTheDocument();
    expect(screen.getByText('行情快照')).toBeVisible();
    expect(screen.getByRole('heading', { name: '报告情绪评分' })).toBeInTheDocument();
    expect(screen.getByText(/此处展示情绪得分（0–100）/)).toBeVisible();
  });

  it('keeps a request model distinct from an unknown response model and omits unsaved review links', () => {
    render(<ReportOverview meta={{ ...baseMeta, requestedModel: 'codex' }} summary={{ ...baseSummary, trendPredictionSource: 'model', sentimentScore: NaN }} />);

    const forecast = within(screen.getByTestId('report-ai-forecast'));
    expect(forecast.getByText('实际响应模型未记录')).toBeVisible();
    expect(forecast.getByText('请求模型 · codex')).toBeVisible();
    expect(forecast.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('评分未记录')).toBeVisible();
  });

  it('preserves an archived direction without treating the recorded response model as its source', () => {
    render(<ReportOverview meta={{ ...baseMeta, responseModel: 'gpt-6.2-sol' }} summary={baseSummary} />);

    const forecast = within(screen.getByTestId('report-ai-forecast'));
    expect(forecast.getByRole('heading', { name: '报告方向（来源未记录）' })).toBeVisible();
    expect(forecast.getByText('短线震荡偏强')).toBeVisible();
    expect(forecast.queryByText('gpt-6.2-sol')).not.toBeInTheDocument();
  });

  it.each([
    ['technical', '技术指标方向判断'],
    ['rule', '规则方向判断'],
  ] as const)('labels a %s source without attributing it to AI', (source, title) => {
    render(<ReportOverview meta={{ ...baseMeta, responseModel: 'gpt-6.2-sol' }}
      summary={{ ...baseSummary, trendPredictionSource: source }} />);

    const forecast = within(screen.getByTestId('report-ai-forecast'));
    expect(forecast.getByRole('heading', { name: title })).toBeVisible();
    expect(forecast.getByText('短线震荡偏强')).toBeVisible();
    expect(forecast.queryByText('gpt-6.2-sol')).not.toBeInTheDocument();
  });

  it('does not display a synthesized sideways direction when the source is unavailable', () => {
    render(<ReportOverview meta={{ ...baseMeta, id: 72, responseModel: 'gpt-6.2-sol' }}
      summary={{ ...baseSummary, trendPrediction: '震荡', trendPredictionSource: 'unavailable' }} />);

    const forecast = within(screen.getByTestId('report-ai-forecast'));
    expect(forecast.getByRole('heading', { name: '方向预测不可用' })).toBeVisible();
    expect(forecast.getByText('本次分析未提供可显示的方向预测。')).toBeVisible();
    expect(forecast.queryByText('震荡')).not.toBeInTheDocument();
    expect(forecast.queryByText('gpt-6.2-sol')).not.toBeInTheDocument();
    expect(forecast.getByRole('link', { name: '查看本报告的信号与复盘' })).toBeInTheDocument();
  });

  it('offers latest valuation for a US stock report while excluding index and non-US reports', () => {
    const us = { ...baseMeta, stockCode: 'NVDA', stockName: 'NVIDIA' };
    const view = render(<ReportOverview meta={us} summary={baseSummary} />);
    expect(screen.getByRole('button', { name: '公允估值' })).toHaveAttribute('aria-haspopup', 'dialog');
    view.rerender(<ReportOverview meta={{ ...us, assetType: 'index' }} summary={baseSummary} />);
    expect(screen.queryByRole('button', { name: '公允估值' })).not.toBeInTheDocument();
    view.rerender(<ReportOverview meta={baseMeta} summary={baseSummary} />);
    expect(screen.queryByRole('button', { name: '公允估值' })).not.toBeInTheDocument();
  });

  it('renders final market phase and partial-bar labels from report metadata', () => {
    render(
      <ReportOverview
        meta={{
          ...baseMeta,
          marketPhaseSummary: {
            market: 'cn',
            phase: 'intraday',
            marketLocalTime: '2026-03-21T10:30:00+08:00',
            sessionDate: '2026-03-21',
            effectiveDailyBarDate: '2026-03-20',
            isTradingDay: true,
            isMarketOpenNow: true,
            isPartialBar: true,
            minutesToOpen: null,
            minutesToClose: 150,
            triggerSource: 'api',
            analysisIntent: 'auto',
            warnings: [],
          },
        }}
        summary={baseSummary}
      />,
    );

    expect(screen.getByLabelText('市场阶段: CN · 盘中')).toBeInTheDocument();
    expect(screen.getByText('市场阶段: CN · 盘中')).toBeVisible();
    expect(screen.getByLabelText('日线未完成')).toBeInTheDocument();
  });

  it('renders English final market phase and partial-bar labels', () => {
    render(
      <ReportOverview
        meta={{
          ...baseMeta,
          reportLanguage: 'en',
          marketPhaseSummary: {
            market: 'us',
            phase: 'postmarket',
            marketLocalTime: '2026-03-21T16:30:00-04:00',
            sessionDate: '2026-03-21',
            effectiveDailyBarDate: '2026-03-21',
            isTradingDay: true,
            isMarketOpenNow: false,
            isPartialBar: true,
            minutesToOpen: null,
            minutesToClose: null,
            triggerSource: 'api',
            analysisIntent: 'auto',
            warnings: [],
          },
        }}
        summary={baseSummary}
      />,
    );

    expect(screen.getByLabelText('Market phase: US · Post-market')).toBeInTheDocument();
    expect(screen.getByLabelText('Partial bar')).toBeInTheDocument();
  });

  it('renders unknown final phase without partial-bar label', () => {
    render(
      <ReportOverview
        meta={{
          ...baseMeta,
          marketPhaseSummary: {
            market: null,
            phase: 'unknown',
            marketLocalTime: null,
            sessionDate: null,
            effectiveDailyBarDate: null,
            isTradingDay: null,
            isMarketOpenNow: null,
            isPartialBar: false,
            minutesToOpen: null,
            minutesToClose: null,
            triggerSource: 'api',
            analysisIntent: 'auto',
            warnings: ['calendar_unavailable'],
          },
        }}
        summary={baseSummary}
      />,
    );

    expect(screen.getByText('市场阶段: 阶段未知')).toBeVisible();
    expect(screen.queryByText('日线未完成')).not.toBeInTheDocument();
  });

  it('does not render a market phase placeholder for legacy reports', () => {
    render(<ReportOverview meta={baseMeta} summary={baseSummary} />);

    expect(screen.queryByText(/市场阶段/)).not.toBeInTheDocument();
    expect(screen.queryByText('日线未完成')).not.toBeInTheDocument();
  });

  it('renders related boards with leading and lagging markers', () => {
    render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          belongBoards: [
            { name: ' 白酒 ', type: '行业' },
            { name: '消费', type: '概念' },
            { name: '新能源' },
          ],
          sectorRankings: {
            top: [{ name: '白酒', changePct: 2.31 }],
            bottom: [{ name: '新能源', changePct: -1.2 }],
          },
          conceptRankings: {
            top: [{ name: '消费', changePct: 4.56 }],
            bottom: [],
          },
        }}
      />,
    );

    expect(screen.getByText('关联板块')).toBeInTheDocument();
    expect(screen.getByText('白酒')).toBeInTheDocument();
    expect(screen.getAllByText('领涨')).toHaveLength(2);
    expect(screen.getByText('+2.31%')).toBeInTheDocument();
    expect(screen.getByText('+4.56%')).toBeInTheDocument();
    expect(screen.getByText('领跌')).toBeInTheDocument();
    expect(screen.getByText('-1.20%')).toBeInTheDocument();
    expect(screen.queryByText('中性')).not.toBeInTheDocument();
  });

  it('does not apply industry ranking to a concept board with the same name', () => {
    render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          belongBoards: [{ name: '白酒', type: '概念' }],
          sectorRankings: {
            top: [{ name: '白酒', changePct: 2.31 }],
            bottom: [],
          },
          conceptRankings: {
            top: [],
            bottom: [{ name: '白酒', changePct: -3.2 }],
          },
        }}
      />,
    );

    expect(screen.getByText('白酒')).toBeInTheDocument();
    expect(screen.getByText('关联板块')).toBeInTheDocument();
    expect(screen.getByText('领跌')).toBeInTheDocument();
    expect(screen.getByText('-3.20%')).toBeInTheDocument();
    expect(screen.queryByText('+2.31%')).not.toBeInTheDocument();
  });

  it('renders untyped boards in a single related-board row with ranking matches', () => {
    const conceptRankingBoard = '榜单样例甲';
    const fallbackConceptBoard = '未标注板块';
    const sectorRankingBoard = '榜单样例乙';

    render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          belongBoards: [
            { name: conceptRankingBoard },
            { name: fallbackConceptBoard },
            { name: sectorRankingBoard },
          ],
          sectorRankings: {
            top: [{ name: sectorRankingBoard, changePct: 1.11 }],
            bottom: [],
          },
          conceptRankings: {
            top: [{ name: conceptRankingBoard, changePct: 3.21 }],
            bottom: [],
          },
        }}
      />,
    );

    const relatedBoardsRegion = screen.getByRole('region', { name: '关联板块' });

    expect(within(relatedBoardsRegion).getByText(sectorRankingBoard)).toBeInTheDocument();
    expect(within(relatedBoardsRegion).getByText(conceptRankingBoard)).toBeInTheDocument();
    expect(within(relatedBoardsRegion).getByText(fallbackConceptBoard)).toBeInTheDocument();
    expect(within(relatedBoardsRegion).getByText('+3.21%')).toBeInTheDocument();
  });

  it('places related boards below action advice in one horizontal row', () => {
    const { container } = render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          belongBoards: [
            { name: '白酒', type: '行业' },
            { name: '消费', type: '概念' },
            { name: '高端制造' },
            { name: '沪股通' },
          ],
        }}
      />,
    );

    const actionAdviceTitle = screen.getByText('操作建议');
    const relatedBoardsRegion = screen.getByRole('region', { name: '关联板块' });
    const boardLists = container.querySelectorAll('.home-related-board-list');

    expect(actionAdviceTitle.compareDocumentPosition(relatedBoardsRegion) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText('关联板块')).toBeInTheDocument();
    expect(screen.getByText('沪股通')).toBeInTheDocument();
    expect(boardLists[0]).toHaveClass(
      'flex-nowrap',
      'overflow-x-auto',
      'w-full',
      'min-w-0',
      'max-w-full',
      'touch-pan-x',
    );
  });

  it('shows board list when rankings are unavailable', () => {
    render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          belongBoards: [{ name: '半导体', type: '行业' }],
        }}
      />,
    );

    expect(screen.getByText('关联板块')).toBeInTheDocument();
    expect(screen.getByText('半导体')).toBeInTheDocument();
    expect(screen.queryByText('中性')).not.toBeInTheDocument();
    expect(screen.queryByText('领涨')).not.toBeInTheDocument();
    expect(screen.queryByText('领跌')).not.toBeInTheDocument();
  });

  it('shows only the board when a matching ranking has no change percent', () => {
    render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          belongBoards: [{ name: '白酒', type: '行业' }],
          sectorRankings: {
            top: [{ name: '白酒' }],
            bottom: [],
          },
        }}
      />,
    );

    expect(screen.getByText('关联板块')).toBeInTheDocument();
    expect(screen.getByText('白酒')).toBeInTheDocument();
    expect(screen.queryByText('行业')).not.toBeInTheDocument();
    expect(screen.queryByText('领涨')).not.toBeInTheDocument();
    expect(screen.queryByText('领跌')).not.toBeInTheDocument();
  });

  it('hides related boards section when no boards are available', () => {
    render(<ReportOverview meta={baseMeta} summary={baseSummary} details={{ belongBoards: [] }} />);

    expect(screen.queryByText('板块联动')).not.toBeInTheDocument();
  });

  it('renders the persisted empty-news disclosure beside the core conclusion', () => {
    render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          emptyNewsDisclosure: '⚠️ 未配置搜索渠道，本次分析未纳入新闻面证据。',
        }}
      />,
    );

    expect(screen.getByRole('note')).toHaveTextContent('未配置搜索渠道');
    expect(screen.getByRole('note')).toHaveTextContent('未纳入新闻面证据');
  });

  it('fails open on malformed ranking payloads', () => {
    render(
      <ReportOverview
        meta={baseMeta}
        summary={baseSummary}
        details={{
          belongBoards: [{ name: ' 白酒 ' }],
          sectorRankings: {
            top: {} as unknown as never[],
            bottom: [{ name: '白酒', changePct: '-2.5%' as unknown as number }],
          },
        }}
      />,
    );

    expect(screen.getByText('关联板块')).toBeInTheDocument();
    expect(screen.getByText('白酒')).toBeInTheDocument();
    expect(screen.getByText('领跌')).toBeInTheDocument();
    expect(screen.getByText('-2.50%')).toBeInTheDocument();
  });

  it('hides the stock-only watchlist card for index reports', () => {
    render(
      <ReportOverview
        meta={{ ...baseMeta, stockCode: 'sh000016', assetType: 'index' }}
        summary={baseSummary}
        watchlist={{
          isInWatchlist: () => false,
          onToggle: () => {},
          isActioning: false,
          actionMessage: null,
        }}
      />,
    );

    expect(screen.queryByText('自选')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /自选/ })).not.toBeInTheDocument();
  });

  it('keeps the stock-only watchlist card for stock reports', () => {
    render(
      <ReportOverview
        meta={{ ...baseMeta, stockCode: '600519', assetType: 'stock' }}
        summary={baseSummary}
        watchlist={{
          isInWatchlist: () => false,
          onToggle: () => {},
          isActioning: false,
          actionMessage: null,
        }}
      />,
    );

    expect(screen.getByText('自选')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '加入自选' })).toBeInTheDocument();
  });

  it('keeps the stock-only watchlist card when assetType is absent (legacy)', () => {
    render(
      <ReportOverview
        meta={{ ...baseMeta, stockCode: '600519' }}
        summary={baseSummary}
        watchlist={{
          isInWatchlist: () => false,
          onToggle: () => {},
          isActioning: false,
          actionMessage: null,
        }}
      />,
    );

    expect(screen.getByText('自选')).toBeInTheDocument();
  });
});
