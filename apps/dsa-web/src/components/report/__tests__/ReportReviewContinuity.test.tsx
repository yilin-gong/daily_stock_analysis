import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { toCamelCase } from '../../../api/utils';
import type { AnalysisReport, MarketReviewPayload, ReportReviewContinuity as ReviewContinuity } from '../../../types/analysis';
import { MarketReviewReportView } from '../MarketReviewReportView';
import { ReportReviewContinuity } from '../ReportReviewContinuity';
import { ReportSummary } from '../ReportSummary';

vi.mock('../ReportNews', () => ({ ReportNews: () => null }));
vi.mock('../ReportDiagnostics', () => ({ ReportDiagnostics: () => null }));

const createdAt = '2026-12-08T20:30:00Z';
const previousReport = { record_id: 7, stock_code: 'NVDA', created_at: '2026-12-08T19:30:00Z', session_date: '2026-12-08',
  summary: '此前要点：仍需观察高成交量是否延续。', action_label: '观察' };
const attribution = { title: 'Publisher discusses semiconductor weakness', publisher: 'Sample Business News',
  url: 'https://www.example.com/market/semiconductors', relationship: 'reported_explanation', symbol: 'XLK',
  published_at: '2026-12-07T21:10:00Z', updated_at: '2026-12-07T21:16:00Z', session_date: '2026-12-07',
  summary: 'Semiconductor shares fell as weak guidance weighed on the sector.' };
const background = { region: 'us', session_date: '2026-12-07',
  indices: [{ name: '标普 500', code: 'SPX', change_pct: -1.2, session_date: '2026-12-07' }],
  sectors: [{ name: '科技板块', code: 'XLK', change_pct: -2.6, session_date: '2026-12-07' }],
  catalysts: [
    { ...attribution, relationship: 'context', title: 'Separate background report', url: 'https://www.example.com/context',
      updated_at: '2026-12-07T16:10:00-05:00', summary: undefined },
    attribution,
    { ...attribution, title: 'Untrusted private hostname', url: 'https://cluster.internal/market' },
    { ...attribution, title: 'Future publication', published_at: '2026-12-08T03:15:00Z', url: 'https://www.example.com/future' },
    { ...attribution, title: 'Revised after archive cutoff', updated_at: '2026-12-07T21:20:00Z', url: 'https://www.example.com/revised' },
    { ...attribution, title: 'Duplicate permalink', url: `${attribution.url}#newsroom` },
  ],
};
const marketArchive = { record_id: 6, created_at: '2026-12-07T21:18:00Z', session_date: '2026-12-07', region: 'us',
  summary: '科技板块领跌。', background };

describe('ReportReviewContinuity', () => {
  it('integrates earlier observations and filed market context without repeating the current, duplicate or future report', () => {
    const report = toCamelCase<AnalysisReport>({
      meta: { id: 9, query_id: 'current-stock', stock_code: 'NVDA', stock_name: 'NVIDIA', report_type: 'detailed', created_at: createdAt },
      summary: { analysis_summary: '当前已经写过的观点', operation_advice: '观察', trend_prediction: '整理', sentiment_score: 58 },
      details: { review_continuity: { status: 'available', previous_reports: [
        previousReport, { ...previousReport, record_id: 9, summary: '自引用报告' },
        { ...previousReport, record_id: 5 }, { ...previousReport, record_id: 4, summary: '当前已经写过的观点' },
        { ...previousReport, record_id: 8, created_at: '2026-12-08T21:30:00Z', summary: '未来报告' },
        { ...previousReport, record_id: 3, stock_code: 'MSFT', summary: '错误股票报告' },
        { ...previousReport, record_id: 2, summary: '还有一条不同的观察。' },
      ], market_reviews: [marketArchive] } },
    });
    render(<ReportSummary data={report} />);

    const card = within(screen.getByRole('region', { name: '回看要点' }));
    const previous = card.getByText(previousReport.summary).closest('li')!;
    expect(previous).toBeVisible();
    expect(within(previous).getByRole('link', { name: '查看此前报告' })).toHaveAttribute('href', '?report=7');
    expect(within(previous).getByText('2026-12-08')).toHaveAttribute('datetime', previousReport.session_date);
    expect(within(previous).getByText(/14:30 美东/)).toHaveAttribute('datetime', previousReport.created_at);
    expect(within(previous).getByText('当时观点 · 观察')).toBeVisible();
    expect(card.getByRole('heading', { name: '关联大盘' })).toBeVisible();
    expect(card.getByText('-2.6%')).toBeVisible();
    expect(card.getByRole('link', { name: '查看大盘复盘' })).toHaveAttribute('href', '?report=6');
    expect(card.getByText('报道归因')).toBeVisible();
    expect(card.getByRole('link', { name: attribution.title })).toHaveAttribute('href', attribution.url);
    expect(card.getByRole('link', { name: attribution.title })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(card.getByText(attribution.summary)).toBeVisible();
    expect(card.queryByText('自引用报告')).not.toBeInTheDocument();
    expect(card.queryByText('未来报告')).not.toBeInTheDocument();
    expect(card.queryByText('错误股票报告')).not.toBeInTheDocument();
    expect(card.queryByText('当前已经写过的观点')).not.toBeInTheDocument();
    expect(card.queryByText('Future publication')).not.toBeInTheDocument();
    expect(card.queryByText('Revised after archive cutoff')).not.toBeInTheDocument();
    expect(card.queryByText('Untrusted private hostname')).not.toBeInTheDocument();
    expect(card.queryByText('Duplicate permalink')).not.toBeInTheDocument();
    expect(card.getByText('Separate background report')).not.toBeVisible();
    fireEvent.click(card.getByText('更多大盘线索'));
    expect(card.getByText('Separate background report')).toBeVisible();
    expect(card.getByText('相关背景')).toBeVisible();
    const context = card.getByRole('link', { name: 'Separate background report' }).closest('li')!;
    expect(within(context).queryByText('更新于')).not.toBeInTheDocument();
    expect(card.getByText('还有一条不同的观察。')).not.toBeVisible();
    fireEvent.click(card.getByText('更多此前记录'));
    expect(card.getByText('还有一条不同的观察。')).toBeVisible();
    expect(card.getAllByText(previousReport.summary)).toHaveLength(1);
  });

  it('includes market drivers in a live review and keeps press attribution distinct from observed market moves', async () => {
    const payload = toCamelCase<MarketReviewPayload>({
      title: 'Live Market Review', region: 'us', date: '2026-12-07', generated_at: '2026-12-07T21:18:00Z',
      review_continuity: { status: 'available', previous_reports: [], market_reviews: [], current_market_background: background },
    });
    render(<MarketReviewReportView payload={payload} content={'# US Market Review\n\nOriginal review'} reportLanguage="en" />);

    const card = within(screen.getByRole('region', { name: 'Market drivers in this review' }));
    expect(card.getByRole('heading', { name: 'Market drivers in this review' })).toBeVisible();
    expect(card.getByText('U.S. stocks')).toBeVisible();
    expect(card.getByText('-1.2%')).toBeVisible();
    expect(card.getByText('Publisher attribution')).toBeVisible();
    const source = card.getByRole('link', { name: attribution.title }).closest('li')!;
    expect(within(source).getByText(/16:10:00 ET/)).toHaveAttribute('datetime', attribution.published_at);
    expect(within(source).getByText(/16:16:00 ET/)).toHaveAttribute('datetime', attribution.updated_at);
    expect(await screen.findByText('Original review')).toBeVisible();
  });

  it('omits older data with no verified links and explains unavailable continuity provided in the record', () => {
    const { rerender } = render(<ReportReviewContinuity language="en" />);
    expect(screen.queryByTestId('report-review-continuity')).not.toBeInTheDocument();
    rerender(<ReportReviewContinuity language="en" continuity={{ status: 'unavailable', previousReports: [], marketReviews: [] }} />);
    expect(screen.getByText('Earlier records could not be verified.')).toBeVisible();

    const continuity = toCamelCase<ReviewContinuity>({ status: 'available', previous_reports: [], market_reviews: [],
      current_market_background: { ...background, catalysts: [{ ...attribution, url: 'javascript:alert(1)' }] },
    });
    rerender(<ReportReviewContinuity marketReview language="en" continuity={continuity} createdAt={createdAt} />);
    expect(screen.getByText('No verifiable explanation for the moves was saved.')).toBeVisible();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });
});
