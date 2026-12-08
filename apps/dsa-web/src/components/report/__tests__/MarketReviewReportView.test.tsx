import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { AnalysisReport, MarketReviewPayload } from '../../../types/analysis';
import { MarketReviewReportView } from '../MarketReviewReportView';

vi.mock('../../../api/history', () => ({
  historyApi: {
    getMarkdown: vi.fn(),
  },
}));

const englishMarketReviewReport: AnalysisReport = {
  meta: {
    queryId: 'market-review-q-1',
    stockCode: 'MARKET',
    stockName: 'Market Review',
    reportType: 'market_review',
    reportLanguage: 'en',
    createdAt: '2026-03-18T08:00:00Z',
  },
  summary: {
    analysisSummary: '',
    operationAdvice: '',
    trendPrediction: '',
    sentimentScore: undefined as unknown as number,
  },
};

const combinedMarketReviewPayload: MarketReviewPayload = {
  version: 1,
  kind: 'market_review',
  region: 'cn,hk',
  language: 'zh',
  rootTitle: '大盘复盘',
  markets: {
    cn: {
      title: 'A股市场',
      breadth: {
        upCount: 3120,
        downCount: 1420,
        limitUpCount: 72,
        limitDownCount: 4,
        totalAmount: 9600,
        turnoverUnit: '亿元',
      },
      indices: [{
        code: '000300',
        name: '沪深300',
        current: 3920.2,
        changePct: 1.2,
        high: 3940.5,
        low: 3860.1,
      }],
      sectors: {
        top: [{ name: '半导体', changePct: 2.35 }],
        bottom: [{ name: '煤炭', changePct: -1.1 }],
      },
      concepts: {
        top: [{ name: '机器人概念', changePct: 4.2 }],
        bottom: [{ name: '转基因', changePct: -2.05 }],
      },
    },
    hk: {
      title: '港股市场',
      breadth: {
        upCount: 680,
        downCount: 410,
        limitUpCount: 0,
        limitDownCount: 0,
        totalAmount: 1180,
        turnoverUnit: '亿港元',
      },
      indices: [{
        code: 'HSI',
        name: '恒生指数',
        current: 18920.4,
        changePct: -0.5,
        high: 19050.2,
        low: 18780.3,
      }],
    },
  },
};

const noBreadthMarketReviewPayload: MarketReviewPayload = {
  version: 1,
  kind: 'market_review',
  region: 'us',
  language: 'en',
  title: 'Market Review',
  rootTitle: 'Market Review',
  indices: [{
    code: 'SPX',
    name: 'S&P 500',
    current: 5200,
    changePct: 0.68,
    high: 5235.2,
    low: 5170.4,
  }],
  sectors: {
    top: [{ name: 'Technology', changePct: 1.9 }],
    bottom: [{ name: 'Energy', changePct: -0.8 }],
  },
  news: [],
  sections: [],
};

describe('MarketReviewReportView', () => {
  it('shows the archived summary without the compatibility score or stock advice', () => {
    render(
      <MarketReviewReportView
        report={{ ...englishMarketReviewReport, summary: {
          analysisSummary: 'Technology led while energy lagged.',
          sentimentScore: 50,
          trendPrediction: 'Market review',
          operationAdvice: 'View review',
        } }}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Review Summary')).toBeInTheDocument();
    expect(screen.getByText('Technology led while energy lagged.')).toBeInTheDocument();
    expect(screen.queryByText('50 / 100')).not.toBeInTheDocument();
    expect(screen.queryByText('View review')).not.toBeInTheDocument();
    expect(screen.queryByText('复盘摘要')).not.toBeInTheDocument();
    expect(screen.queryByText('暂无摘要')).not.toBeInTheDocument();
  });

  it('labels the reviewed New York session separately from the later archive time', () => {
    const createdAt = '2026-11-30T13:30:00Z';
    const report: AnalysisReport = { ...englishMarketReviewReport, meta: { ...englishMarketReviewReport.meta, createdAt } };
    const payload: MarketReviewPayload = {
      ...noBreadthMarketReviewPayload,
      date: '2026-11-27',
      usSectorSnapshot: {
        market: 'us',
        asOfDate: '2026-11-27',
        asOf: '2026-11-27T13:00:00-05:00',
        previousSessionDate: '2026-11-25',
        status: 'partial',
        sectors: [],
      },
    };
    const { rerender } = render(
      <MarketReviewReportView report={report} payload={payload} content="# Market Review" reportLanguage="en" />,
    );

    expect(screen.getByText('New York trading session')).toContainElement(screen.getByText('2026-11-27'));
    expect(screen.getByText('2026-11-27')).toHaveAttribute('datetime', '2026-11-27');
    expect(screen.getByText('Archived').querySelector('time')).toHaveAttribute('datetime', createdAt);

    rerender(<MarketReviewReportView
      report={report} payload={{ ...payload, date: '2026-11-30' }} content="# Market Review" reportLanguage="en"
    />);
    expect(screen.queryByText('New York trading session')).not.toBeInTheDocument();
  });

  it('shows saved U.S. dispersion, qualified sources and the next session without duplicating the text section', () => {
    const payload: MarketReviewPayload = {
      ...noBreadthMarketReviewPayload,
      date: '2026-11-27',
      usSectorSnapshot: {
        market: 'us', asOfDate: '2026-11-27', previousSessionDate: '2026-11-25',
        asOf: '2026-11-27T13:00:00-05:00', status: 'partial', sectors: [],
      },
      usSectorReview: {
        version: 1, sessionDate: '2026-11-27', previousSessionDate: '2026-11-25', nextSessionDate: '2026-11-30',
        coverage: { priced: 3, total: 11, attributed: 1, contextOnly: 1, withoutNews: 1 },
        breadth: { up: 1, down: 1, flat: 1 }, spreadPp: 4.25,
        strongest: [{ symbol: 'XLK', changePct: 2.5 }], weakest: [{ symbol: 'XLE', changePct: -1.75 }],
        missingSymbols: ['XLY'],
        catalysts: [
          { symbol: 'XLK', relationship: 'reported_explanation', title: 'Verified source says tech led',
            publisher: 'Reuters', url: 'https://www.reuters.com/markets/sample/', publishedAt: '2026-11-27T13:05:00-05:00',
            updatedAt: '2026-11-27T18:05:30Z', summary: 'Chipmakers rose after a stronger-than-expected forecast.' },
          { symbol: 'XLE', relationship: 'context', title: 'A separate energy headline',
            publisher: 'CNBC', url: 'https://www.cnbc.com/sample/', publishedAt: '2026-11-27T12:05:00-05:00', updatedAt: '2026-11-27T17:05:00Z' },
        ],
      },
      sections: [{ key: 'us_sector_review', title: 'U.S. sector divergence and next session', markdown: 'Printed summary.' },
        { key: 'sector_table', title: 'U.S. sector ETF closes', markdown: 'Detailed sector table.' }],
    };
    const { rerender } = render(<MarketReviewReportView payload={payload} reportLanguage="en" />);
    const section = within(screen.getByRole('region', { name: 'U.S. sector divergence and next session' }));
    expect(section.getByText('3/11')).toBeInTheDocument();
    expect(section.getByText('XLK +2.50%')).toBeInTheDocument();
    expect(section.getByText('XLE -1.75%')).toBeInTheDocument();
    expect(section.getByText('4.25 percentage points')).toBeInTheDocument();
    expect(section.getByText('2026-11-30')).toHaveAttribute('datetime', '2026-11-30');
    expect(section.getByText('Check whether XLK continues to outperform XLE.')).toBeInTheDocument();
    expect(section.getByText(/Recheck missing closes for XLY/)).toBeInTheDocument();
    expect(section.getByText('XLK · Publisher attribution · Reuters')).toBeInTheDocument();
    expect(section.getByText('XLE · Related coverage · CNBC')).toBeInTheDocument();
    const attribution = section.getByRole('link', { name: 'Verified source says tech led' });
    expect(attribution).toHaveAttribute('href', 'https://www.reuters.com/markets/sample/');
    expect(attribution).toHaveAttribute('rel', 'noopener noreferrer');
    const source = within(attribution.closest('li')!);
    expect(source.getByText('Chipmakers rose after a stronger-than-expected forecast.')).toBeVisible();
    expect(source.getByText(/13:05:00 ET/)).toHaveAttribute('datetime', '2026-11-27T13:05:00-05:00');
    expect(source.getByText(/13:05:30 ET/)).toHaveAttribute('datetime', '2026-11-27T18:05:30Z');
    const background = section.getByRole('link', { name: 'A separate energy headline' }).closest('li')!;
    expect(background.querySelectorAll('time')).toHaveLength(1);
    expect(within(background).queryByText('Source excerpt')).not.toBeInTheDocument();
    expect(screen.queryByText('Printed summary.')).not.toBeInTheDocument();
    expect(screen.getByText('Detailed sector table.')).toBeInTheDocument();

    rerender(<MarketReviewReportView payload={{ ...payload, date: '2026-11-30' }} reportLanguage="en" />);
    expect(screen.queryByTestId('us-sector-review')).not.toBeInTheDocument();
    expect(screen.getByText('Printed summary.')).toBeInTheDocument();
  });

  it('renders structured data for every market in a combined market review payload', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('A股市场')).toBeInTheDocument();
    expect(screen.getByText('港股市场')).toBeInTheDocument();
    expect(screen.getByText('沪深300')).toBeInTheDocument();
    expect(screen.getByText('恒生指数')).toBeInTheDocument();
    expect(screen.getByText('3120')).toBeInTheDocument();
    expect(screen.getByText('680')).toBeInTheDocument();
  });

  it('renders industry and concept rankings from structured market review payloads', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getAllByText('行业板块')).toHaveLength(2);
    expect(screen.getAllByText('概念板块')).toHaveLength(2);
    expect(screen.getByText('半导体')).toBeInTheDocument();
    expect(screen.getByText('机器人概念')).toBeInTheDocument();
    expect(screen.getByText('+4.20%')).toBeInTheDocument();
    expect(screen.getByText('-2.05%')).toBeInTheDocument();
  });

  it('localizes structured market data labels for Chinese reports', () => {
    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        reportLanguage="zh"
      />,
    );

    expect(screen.getByText('结构化大盘数据')).toBeInTheDocument();
    expect(screen.getAllByText('上涨家数')).toHaveLength(2);
    expect(screen.getAllByText('下跌家数')).toHaveLength(2);
    expect(screen.getAllByText('涨停/跌停')).toHaveLength(2);
    expect(screen.getAllByText('成交额')).toHaveLength(2);
    expect(screen.getAllByText('指数')).toHaveLength(2);
    expect(screen.getAllByText('最新')).toHaveLength(2);
    expect(screen.getAllByText('涨跌幅')).toHaveLength(2);
    expect(screen.getAllByText('高/低')).toHaveLength(2);
    expect(screen.queryByText('Structured Market Data')).not.toBeInTheDocument();
    expect(screen.queryByText('Advancers')).not.toBeInTheDocument();
    expect(screen.queryByText('Index')).not.toBeInTheDocument();
  });

  it('shows "No data" when breadth is not available for a market review payload', () => {
    render(
      <MarketReviewReportView
        payload={noBreadthMarketReviewPayload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('Structured Market Data')).toBeInTheDocument();
    expect(screen.getByText('No data')).toBeInTheDocument();
    expect(screen.getByText('S&P 500')).toBeInTheDocument();
    expect(screen.getAllByText('Industry Sectors').length).toBeGreaterThan(0);
    expect(screen.getByText('Technology')).toBeInTheDocument();
    expect(screen.getByText('Energy')).toBeInTheDocument();
    expect(screen.queryByText('Advancers')).not.toBeInTheDocument();
    expect(screen.queryByText('Decliners')).not.toBeInTheDocument();
  });

  it('formats structured market numbers to two decimal places', () => {
    const payload: MarketReviewPayload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'Market Review',
      rootTitle: 'Market Review',
      breadth: {
        upCount: 4327,
        downCount: 1145,
        limitUpCount: 222,
        limitDownCount: 12,
        totalAmount: 36822.49698199988,
        turnoverUnit: 'bn',
      },
      indices: [{
        code: '000001',
        name: 'Shanghai Composite',
        current: 4112.446,
        changePct: 0.44079750937683315,
        high: 4143.314,
        low: 4087.536,
      }],
    };

    render(
      <MarketReviewReportView
        payload={payload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('36822.50 bn')).toBeInTheDocument();
    expect(screen.getByText('4112.45')).toBeInTheDocument();
    expect(screen.getByText('0.44%')).toBeInTheDocument();
    expect(screen.getByText('4143.31 / 4087.54')).toBeInTheDocument();
    expect(screen.queryByText(/36822\.496/)).not.toBeInTheDocument();
    expect(screen.queryByText(/0\.440797/)).not.toBeInTheDocument();
  });

  it('formats string-backed market numbers and hides missing high/low zeros', () => {
    const payload = {
      version: 1,
      kind: 'market_review',
      region: 'cn',
      language: 'en',
      title: 'Market Review',
      rootTitle: 'Market Review',
      breadth: {
        upCount: '4,327',
        downCount: '1,145',
        limitUpCount: '0',
        limitDownCount: '12',
        totalAmount: '36,822.49698199988',
        turnoverUnit: 'bn',
      },
      indices: [{
        code: '000001',
        name: 'Shanghai Composite',
        current: '4,112.446',
        changePct: '0.44079750937683315%',
        high: 0,
        low: '0',
      }],
    } as unknown as MarketReviewPayload;

    render(
      <MarketReviewReportView
        payload={payload}
        content="# Market Review"
        reportLanguage="en"
      />,
    );

    expect(screen.getByText('4327')).toBeInTheDocument();
    expect(screen.getByText('36822.50 bn')).toBeInTheDocument();
    expect(screen.getByText('4112.45')).toBeInTheDocument();
    expect(screen.getByText('0.44%')).toBeInTheDocument();
    expect(screen.queryByText('0.00 / 0.00')).not.toBeInTheDocument();
    expect(screen.queryByText(/0\.440797/)).not.toBeInTheDocument();
  });

  it('opens run flow for historical market review records', () => {
    const onOpenRunFlow = vi.fn();

    render(
      <MarketReviewReportView
        payload={combinedMarketReviewPayload}
        content="# 大盘复盘"
        recordId={7}
        reportLanguage="zh"
        onOpenRunFlow={onOpenRunFlow}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: '查看历史记录 7 运行流' }));

    expect(onOpenRunFlow).toHaveBeenCalledWith(7);
  });
});
