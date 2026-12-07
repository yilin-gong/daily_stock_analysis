import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { toCamelCase } from '../../../api/utils';
import type { AnalysisReport } from '../../../types/analysis';
import type { StockMoveExplanation } from '../../../types/stockMoveExplanation';
import { ReportPriceMove } from '../ReportPriceMove';
import { ReportSummary } from '../ReportSummary';

const wire = {
  status: 'available', market: 'us', stock_code: 'NVDA', phase: 'postmarket',
  session_date: '2026-12-04', previous_session_date: '2026-12-03', observed_at: '2026-12-04T21:00:00Z',
  direction: 'down', change_pct: -4.5, price: 95.5, previous_close: 100, currency: 'USD',
  basis: 'completed_daily_close', price_basis: 'split_dividend_adjusted', source: 'yfinance_adjusted',
  catalysts: [
    { title: 'Synthetic company disclosure', url: 'https://example.com/disclosure', publisher: 'Issuer', published_at: '2026-12-04T15:00:00Z', relationship: 'issuer_event' },
    { title: 'Synthetic company coverage', url: 'https://example.com/coverage', publisher: 'Financial newsroom', published_at: '2026-12-04', relationship: 'related_issuer_coverage' },
    { title: 'Untrusted URL', url: 'javascript:alert(1)', publisher: 'Untrusted', relationship: 'issuer_event' },
  ],
  comparisons: [
    { kind: 'benchmark', name: 'S&P 500 ETF (SPY)', symbol: 'SPY', session_date: '2026-12-04', change_pct: -1, relative_change_pct: -3.5,
      source: 'yfinance_adjusted', source_url: 'https://finance.yahoo.com/quote/SPY/history/' },
    { kind: 'sector', name: 'Technology ETF (XLK)', symbol: 'XLK', session_date: '2026-12-04', change_pct: -2,
      relationship: 'same_direction', source: 'yfinance_adjusted', source_url: 'https://finance.yahoo.com/quote/XLK/history/' },
    { kind: 'sector', name: 'Future comparator', symbol: 'XLC', session_date: '2026-12-07', change_pct: 5 },
  ],
};
const move = toCamelCase<StockMoveExplanation>(wire);

describe('ReportPriceMove', () => {
  it('uses only the report’s dated close and sourced candidates, with separate same-session market context', () => {
    const report = toCamelCase<AnalysisReport>({
      meta: { query_id: 'fixture', stock_code: 'NVDA', stock_name: 'Nvidia', report_type: 'detailed', created_at: '2026-12-04T22:30:00Z' },
      summary: { analysis_summary: '样本', operation_advice: '观察', trend_prediction: '观察', sentiment_score: 55 },
      details: { stock_move_explanation: wire },
    });
    render(<ReportSummary data={report} isHistory />);
    const card = within(screen.getByRole('region', { name: '为什么涨跌' }));
    expect(card.getByText('下跌 -4.50%')).toBeVisible();
    expect(card.getByText(/常规收盘 · 复权/)).toBeVisible();
    expect(card.getByText('95.50')).toBeVisible();
    expect(card.getByText(/行情来源 Yahoo Finance/)).toBeVisible();
    expect(card.getByRole('link', { name: 'Synthetic company disclosure' })).toHaveAttribute('href', 'https://example.com/disclosure');
    expect(card.getByRole('link', { name: 'Synthetic company coverage' })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(card.getByText('有来源的公司事件')).toBeVisible();
    expect(card.getByText('可能相关')).toBeVisible();
    expect(card.getByText('证据有限，无法判断各因素对涨跌的贡献。')).toBeVisible();
    expect(card.getByText('Technology ETF (XLK)')).toBeVisible();
    expect(card.getByText('相对差值 -3.5 个百分点')).toBeVisible();
    expect(card.getByText('弱于对照')).toHaveAttribute('data-comparison', 'below');
    expect(card.queryByText('Future comparator')).not.toBeInTheDocument();
    expect(card.queryByText('Untrusted URL')).not.toBeInTheDocument();
  });

  it('highlights only known and matched-session relative performance', () => {
    const [benchmark, sector, future] = move.comparisons!;
    render(<ReportPriceMove move={{ ...move, comparisons: [
      { ...benchmark, relativeChangePct: 0 }, { ...sector, relativeChangePct: 0.0001 }, { ...future, relativeChangePct: -0.25 },
    ] }} stockCode="NVDA" language="en" />);
    const card = within(screen.getByTestId('report-price-move'));
    expect(card.getByText('Matched')).toHaveAttribute('data-comparison', 'equal');
    expect(card.getByText('Outperformed')).toHaveAttribute('data-comparison', 'above');
    expect(card.getByText('Relative difference: +0.0001 percentage points')).toBeVisible();
    expect(card.queryByText('Underperformed')).not.toBeInTheDocument();
  });

  it('shows publisher attribution with a cited sentence and withholds attribution without a valid source', () => {
    const explanation: StockMoveExplanation['explanation'] = {
      kind: 'publisher_attribution', text: '样本报道将下跌归因于已披露的事件。', sourceUrl: 'https://example.com/coverage',
    };
    const { rerender } = render(<ReportPriceMove move={{ ...move, explanation }} stockCode="NVDA" language="zh" />);
    const card = within(screen.getByTestId('report-price-move'));
    expect(card.getByText('样本报道将下跌归因于已披露的事件。')).toBeVisible();
    expect(card.getByRole('link', { name: '查看来源' })).toHaveAttribute('href', explanation.sourceUrl);
    expect(card.getByText('该归因来自所列报道，其他因素及其实际影响仍待核实。')).toBeVisible();

    rerender(<ReportPriceMove move={{ ...move, explanation: { ...explanation, sourceUrl: 'javascript:alert(1)' } }} stockCode="NVDA" language="zh" />);
    expect(card.queryByText('样本报道将下跌归因于已披露的事件。')).not.toBeInTheDocument();
    expect(card.getByText('证据有限，无法判断各因素对涨跌的贡献。')).toBeVisible();
  });

  it('keeps verified price information when evidence is incomplete and never invents a cause or external comparison', () => {
    render(<ReportPriceMove move={{ ...move, basis: 'session_quote', phase: 'premarket', price: 100, changePct: 0,
      previousClose: 100, catalysts: [], comparisons: [] }} stockCode="NVDA" language="en" />);
    const card = within(screen.getByRole('region', { name: 'Why the stock moved' }));
    expect(card.getByText('Unchanged 0.00%')).toBeVisible();
    expect(card.getByText(/Premarket snapshot/)).toBeVisible();
    expect(card.getByText('The available records do not establish a cause.')).toBeVisible();
    expect(card.queryByRole('link')).not.toBeInTheDocument();
  });

  it('hides absent and mismatched records and states the actual failure when an attempt was recorded', () => {
    const { rerender } = render(<ReportPriceMove stockCode="NVDA" language="ko" />);
    expect(screen.queryByTestId('report-price-move')).not.toBeInTheDocument();
    rerender(<ReportPriceMove move={move} stockCode="AAPL" language="ko" />);
    expect(screen.queryByTestId('report-price-move')).not.toBeInTheDocument();
    rerender(<ReportPriceMove move={{ ...move, status: 'unavailable', reason: 'missing_comparable_prices' }} stockCode="NVDA" language="ko" />);
    const card = within(screen.getByRole('region', { name: '주가 변동 요인' }));
    expect(card.getByText('같은 기준으로 비교할 수 있는 관측 가격이나 전일 종가가 없습니다.')).toBeVisible();
    expect(card.queryByText('95.50')).not.toBeInTheDocument();
  });
});
