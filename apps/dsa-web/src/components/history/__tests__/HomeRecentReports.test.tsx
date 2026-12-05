import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../../contexts/UiLanguageContext';
import type { HistoryItem } from '../../../types/analysis';
import { UI_LANGUAGE_STORAGE_KEY } from '../../../utils/uiLanguage';
import { HomeRecentReports } from '../HomeRecentReports';

function report(id: number, overrides: Partial<HistoryItem> = {}): HistoryItem {
  return {
    id,
    queryId: `report-${id}`,
    stockCode: `STOCK${id}`,
    createdAt: `2026-12-0${id}T17:00:00Z`,
    ...overrides,
  };
}

const actions = { onSelectReport: vi.fn(), onOpenHistory: vi.fn() };

afterEach(() => {
  window.localStorage.removeItem(UI_LANGUAGE_STORAGE_KEY);
  vi.clearAllMocks();
});

describe('HomeRecentReports', () => {
  it('selects genuine report rows, orders and deduplicates by report ID, and opens history by symbol', () => {
    const marketReview = report(7, { stockCode: 'MARKET', reportType: 'market_review' });
    const apple = report(6, { stockCode: 'AAPL', stockName: 'Apple', reportType: 'full', action: 'reduce' });
    render(<HomeRecentReports
      {...actions}
      items={[report(1), apple, report(4), marketReview, report(3), report(5), marketReview]}
      selectedRecordId={6}
    />);

    const region = screen.getByRole('region', { name: '最近报告' });
    const rows = within(region).getAllByRole('listitem');
    expect(rows).toHaveLength(5);
    expect(within(rows[0]).getByRole('button', { name: /大盘复盘/ })).toBeInTheDocument();
    const selected = within(rows[1]).getByRole('button', { name: /Apple, AAPL, 完整/ });
    expect(selected).toHaveAttribute('aria-current', 'true');
    expect(within(selected).getByText('Apple')).not.toHaveAttribute('title');
    expect(within(selected).getByText('减仓')).toBeInTheDocument();
    expect(selected.querySelector('time')).toHaveAttribute('datetime', apple.createdAt);
    expect(within(region).queryByText('STOCK1')).not.toBeInTheDocument();

    fireEvent.click(selected);
    fireEvent.click(within(region).getByRole('button', { name: '按标的查看' }));
    expect(actions.onSelectReport).toHaveBeenCalledWith(6);
    expect(actions.onOpenHistory).toHaveBeenCalledOnce();
  });

  it('separates loading, failure and empty states and keeps available reports during a partial failure', () => {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');
    const view = (items: HistoryItem[], isLoading = false, hasLoadError = false) => (
      <UiLanguageProvider>
        <HomeRecentReports {...actions} items={items} isLoading={isLoading} hasLoadError={hasLoadError} />
      </UiLanguageProvider>
    );
    const { rerender } = render(view([], true));
    expect(screen.getByRole('region', { name: 'Recent reports' })).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('status')).toHaveTextContent('Loading history...');

    rerender(view([], false, true));
    expect(screen.getByRole('status')).toHaveTextContent('Unable to load reports');
    expect(screen.queryByText('No analysis history')).not.toBeInTheDocument();

    rerender(view([]));
    expect(screen.getByRole('status')).toHaveTextContent('No analysis history');

    rerender(view([report(5, { stockCode: 'MSFT', reportType: 'brief', operationAdvice: 'buy', actionLabel: 'Watch' })], false, true));
    expect(screen.getByRole('status')).toHaveTextContent('Some reports could not be loaded');
    const row = screen.getByRole('button', { name: /MSFT, Brief/ });
    expect(within(row).queryByText(/buy|watch/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Browse by symbol' })).toBeEnabled();
  });
});
