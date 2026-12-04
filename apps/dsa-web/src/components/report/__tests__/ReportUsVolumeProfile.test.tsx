import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { toCamelCase } from '../../../api/utils';
import type { AnalysisReport } from '../../../types/analysis';
import { ReportSummary } from '../ReportSummary';

const stockReport = {
  meta: {
    query_id: 'q-us',
    stock_code: 'AAPL',
    stock_name: 'Apple',
    report_type: 'detailed',
    created_at: '2026-12-04T17:01:00Z',
  },
  summary: {
    analysis_summary: '样本分析',
    operation_advice: '继续观察',
    trend_prediction: '震荡',
    sentiment_score: 50,
  },
};

const profile = {
  stock_code: 'AAPL',
  status: 'available',
  reason: null,
  source: 'akshare_eastmoney',
  method: 'minute_close',
  bar_interval_minutes: 1,
  session_timezone: 'America/New_York',
  provider_symbol: '105.AAPL',
  window_start: '2026-12-03T14:30:00Z',
  window_end: '2026-12-04T17:00:00Z',
  session_count: 2,
  includes_current_partial_session: true,
  bar_count: 541,
  total_volume: 1234000,
  bins: [
    { price_low: 270, price_high: 271, volume: 250000, volume_percent: 20.26 },
    { price_low: 271, price_high: 272, volume: 984000, volume_percent: 79.74 },
  ],
};

describe('US volume profile in a stock report', () => {
  it('renders a saved profile with its estimated method, local dates and accessible price buckets', () => {
    const data = toCamelCase<AnalysisReport>({ ...stockReport, details: { us_volume_profile: profile } });
    render(<ReportSummary data={data} isHistory />);

    const title = '成交量分布（估算）';
    const panel = within(screen.getByRole('region', { name: title }));
    expect(panel.getByText('含未收盘时段')).toBeInTheDocument();
    expect(panel.getByText('东方财富（经 AKShare）')).toBeInTheDocument();
    expect(panel.getByText('样本区间（纽约时间）')).toBeInTheDocument();
    expect(panel.getByText(/09:30$/)).toHaveAttribute('datetime', profile.window_start);
    expect(panel.getByText(/12:00$/)).toHaveAttribute('datetime', profile.window_end);
    expect(panel.getByText('2 个交易日 · 541 根分钟线 · 1,234,000 股')).toBeInTheDocument();
    const table = within(panel.getByRole('table', { name: title, description: /1 分钟 K 线的成交量计入其收盘价所在区间/ }));
    const rows = table.getAllByRole('row');
    expect(within(rows[1]).getByRole('rowheader', { name: /271\.00.*272\.00/ })).toBeInTheDocument();
    expect(within(rows[1]).getByRole('cell', { name: '984,000' })).toBeInTheDocument();
    expect(within(rows[1]).getByRole('cell', { name: '79.74%' })).toBeInTheDocument();
    expect(within(rows[2]).getByRole('cell', { name: '20.26%' })).toBeInTheDocument();
  });

  it('shows the unavailable reason and prospective data channel without a chart', () => {
    const data = toCamelCase<AnalysisReport>({
      ...stockReport,
      details: {
        us_volume_profile: {
          ...profile,
          status: 'unavailable',
          reason: 'provider_unavailable',
          window_start: null,
          window_end: null,
          session_count: 0,
          includes_current_partial_session: false,
          bar_count: 0,
          total_volume: 0,
          bins: [],
        },
      },
    });

    render(<ReportSummary data={data} />);
    const panel = within(screen.getByRole('region', { name: '成交量分布（估算）' }));
    expect(panel.getByText('暂不可用')).toBeInTheDocument();
    expect(panel.getByText('本次未能从数据源取得美股分钟线。')).toBeInTheDocument();
    expect(panel.getByText('数据渠道')).toBeInTheDocument();
    expect(panel.queryByRole('table')).not.toBeInTheDocument();
  });

  it.each([
    ['zh', '成交量分布（估算）', 'Alpaca SIP（15 分钟延迟）'],
    ['en', 'Volume by Price (Estimated)', 'Alpaca SIP (15-minute delay)'],
  ])('shows recorded Alpaca SIP provenance and delay for %s reports', (language, title, sourceLabel) => {
    const data = toCamelCase<AnalysisReport>({
      ...stockReport,
      meta: { ...stockReport.meta, report_language: language },
      details: { us_volume_profile: { ...profile, source: 'alpaca_sip', provider_symbol: 'AAPL' } },
    });

    render(<ReportSummary data={data} isHistory />);
    const panel = within(screen.getByRole('region', { name: title }));
    expect(panel.getByText(sourceLabel)).toBeInTheDocument();
    expect(panel.queryByText(/AKShare/)).not.toBeInTheDocument();
    expect(panel.getByRole('table', { name: title })).toBeInTheDocument();
  });

  it('distinguishes requested and provider-reported models when both were recorded', () => {
    const data = toCamelCase<AnalysisReport>({
      ...stockReport,
      meta: { ...stockReport.meta, requested_model: 'requested-alias', response_model: 'reported-snapshot' },
    });
    render(<ReportSummary data={data} isHistory />);
    expect(screen.getByText('请求的模型').nextElementSibling).toHaveTextContent('requested-alias');
    expect(screen.getByText('服务端返回的模型').nextElementSibling).toHaveTextContent('reported-snapshot');
  });

  it('preserves legacy reports that have no profile snapshot', () => {
    const data = toCamelCase<AnalysisReport>(stockReport);
    render(<ReportSummary data={data} isHistory />);
    expect(screen.queryByRole('region', { name: '成交量分布（估算）' })).not.toBeInTheDocument();
  });
});
