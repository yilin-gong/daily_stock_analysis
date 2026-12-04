import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { historyApi } from '../../../api/history';
import { ReportNews } from '../ReportNews';

vi.mock('../../../api/history', () => ({
  historyApi: {
    getNews: vi.fn(),
  },
}));

describe('ReportNews', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders news items and refreshes with preserved subpanel styling', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 1,
      items: [
        {
          title: '茅台发布最新经营数据',
          snippet: '公司披露季度经营情况，市场关注度提升。',
          url: 'https://example.com/news',
        },
      ],
    });

    const { container } = render(<ReportNews recordId={1} />);

    expect(await screen.findByText('茅台发布最新经营数据')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '阅读原文 茅台发布最新经营数据' })).toHaveAttribute('href', 'https://example.com/news');
    expect(screen.getByText('已保存')).toBeVisible();
    expect(screen.getByText('显示与本次报告关联的资讯。分析使用的内容见输入数据块。')).toBeVisible();
    expect(container.querySelector('.home-panel-card')).toBeTruthy();
    expect(container.querySelector('.home-subpanel')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '重新读取' }));

    await waitFor(() => {
      expect(historyApi.getNews).toHaveBeenCalledTimes(2);
    });
  });

  it('renders the empty state when no news exists', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 0,
      items: [],
    });

    render(<ReportNews recordId={1} />);

    expect(await screen.findByText('暂无相关资讯')).toBeInTheDocument();
    expect(screen.getByText('这份报告没有保存相关资讯。')).toBeInTheDocument();
  });

  it('localizes the empty state description for english reports', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 0,
      items: [],
    });

    render(<ReportNews recordId={1} language="en" />);

    expect(await screen.findByText('No related news')).toBeInTheDocument();
    expect(screen.getByText('No related news was saved with this report.')).toBeInTheDocument();
    expect(screen.getByText('Saved')).toBeVisible();
  });

  it('shows publisher, source date and an original-link action without duplicating attribution', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValue({
      total: 1,
      items: [{
        title: 'Apple reports earnings',
        publisher: 'Example Wire',
        publishedAt: '2026-12-04',
        sourceChannel: 'Finnhub',
        summary: 'Issuer reports quarterly results.',
        snippet: 'Example Wire · 2026-12-04 — Issuer reports quarterly results.',
        url: 'https://example.com/earnings',
      }],
    });

    render(<ReportNews recordId={1} language="en" />);

    expect(await screen.findByText('Example Wire')).toBeVisible();
    expect(screen.getByText('Dec 4, 2026')).toHaveAttribute('datetime', '2026-12-04');
    expect(screen.getByRole('link', { name: 'Read original Apple reports earnings' })).toHaveAttribute(
      'href', 'https://example.com/earnings',
    );
    expect(screen.queryByText(/Example Wire ·/)).not.toBeInTheDocument();
  });

  it('labels supplemental links and preserves the underlying search status', async () => {
    vi.mocked(historyApi.getNews).mockResolvedValueOnce({ total: 0, items: [] });

    const { rerender } = render(<ReportNews recordId={1} language="en" searchStatus="no_results" />);

    expect(await screen.findByText('News search ran and returned no results.')).toBeVisible();
    vi.mocked(historyApi.getNews).mockResolvedValueOnce({
      total: 1,
      items: [{
        title: 'Supplemental source',
        snippet: 'example.com',
        url: 'https://example.com/one',
        verification: 'link_only',
      }],
    });
    rerender(<ReportNews recordId={2} language="en" searchStatus="filtered" />);
    expect(await screen.findByText('Link opened. Issuer and publication date unverified.')).toBeVisible();
  });

  it('renders the error state and supports retry', async () => {
    vi.mocked(historyApi.getNews)
      .mockRejectedValueOnce(new Error('network failed'))
      .mockResolvedValueOnce({
        total: 1,
        items: [
          {
            title: '重试成功',
            snippet: '第二次请求成功返回。',
            url: 'https://example.com/retry',
          },
        ],
      });

    render(<ReportNews recordId={1} />);

    expect(await screen.findByRole('alert')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '重试' }));

    expect(await screen.findByText('重试成功')).toBeInTheDocument();
  });

  it('ignores news that resolves after switching to a different report', async () => {
    const response = (title: string) => ({ total: 1, items: [{ title, snippet: '', url: 'https://example.com/news' }] });
    let finishFirst!: (value: ReturnType<typeof response>) => void;
    vi.mocked(historyApi.getNews)
      .mockReturnValueOnce(new Promise((resolve) => { finishFirst = resolve; }))
      .mockResolvedValueOnce(response('当前报告资讯'));

    const { rerender } = render(<ReportNews recordId={1} />);
    rerender(<ReportNews recordId={2} />);
    expect(await screen.findByText('当前报告资讯')).toBeInTheDocument();

    finishFirst(response('第一份报告的延迟资讯'));
    await waitFor(() => expect(screen.getByText('当前报告资讯')).toBeInTheDocument());
    expect(screen.queryByText('第一份报告的延迟资讯')).not.toBeInTheDocument();
  });
});
