import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { EarningsQuarter } from '../../../api/stockEarnings';
import { QuarterlyEarningsTrend } from '../QuarterlyEarningsTrend';

const filing = { accession: 'test', form: '10-Q', filed: '2026-12-01', acceptedAt: null, url: 'https://www.sec.gov/' };

function quarter(fiscalQuarter: number, metrics: EarningsQuarter['metrics'], currency: string | null = 'USD'): EarningsQuarter {
  const ends = ['2026-03-31', '2026-06-30', '2026-09-30', '2026-12-31'];
  const starts = ['2026-01-01', '2026-04-01', '2026-07-01', '2026-10-01'];
  return { fiscalYear: 2026, fiscalQuarter, periodStart: starts[fiscalQuarter - 1], periodEnd: ends[fiscalQuarter - 1], currency, filing, metrics };
}

const earlier = quarter(1, { revenue: 100, netIncome: -25, grossMarginPct: 0 });
const skipped = quarter(3, { revenue: 120, netIncome: 0, grossMarginPct: null });
const later = quarter(4, { revenue: 300, netIncome: 45, grossMarginPct: 30 }, 'EUR');

function signal(button: HTMLElement) {
  return button.querySelector<HTMLElement>('[data-trend-direction]')!;
}

describe('QuarterlyEarningsTrend', () => {
  it('orders periods, marks a skipped quarter, and selects a period without merging currencies', () => {
    const selectQuarter = vi.fn();
    const { rerender, container } = render(<QuarterlyEarningsTrend quarters={[later, skipped, earlier]}
      selectedPeriodEnd={skipped.periodEnd} onSelectQuarter={selectQuarter} language="en" />);

    const buttons = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getAllByRole('button');
    expect(buttons.map((button) => button.getAttribute('data-quarter'))).toEqual([earlier.periodEnd, skipped.periodEnd, later.periodEnd]);
    expect(buttons[1]).toHaveAttribute('aria-pressed', 'true');
    expect(signal(buttons[2])).toHaveAttribute('data-trend-direction', 'missing');
    expect(container.querySelectorAll('[data-quarter-gap="true"]')).toHaveLength(1);
    expect(buttons[1].querySelector('[data-quarter-gap="true"]')).toBeInTheDocument();
    expect(screen.getByText('Only amounts reported in USD are plotted.')).toBeVisible();
    expect(screen.getByText('Dashed dividers mark breaks between fiscal quarters.')).toBeVisible();

    fireEvent.click(buttons[2]);
    expect(selectQuarter).toHaveBeenCalledWith(later.periodEnd);

    rerender(<QuarterlyEarningsTrend quarters={[later, skipped, earlier]} selectedPeriodEnd={later.periodEnd}
      onSelectQuarter={selectQuarter} language="en" />);
    expect(signal(buttons[0])).toHaveAttribute('data-trend-direction', 'missing');
    expect(signal(buttons[2])).toHaveAttribute('data-trend-direction', 'up');
    expect(screen.getByText('Only amounts reported in EUR are plotted.')).toBeVisible();
  });

  it('distinguishes negative, zero, and missing values and compares percent margins across currencies', () => {
    const sameCurrency = { ...later, currency: 'USD' };
    const { rerender } = render(<QuarterlyEarningsTrend quarters={[earlier, skipped, sameCurrency]}
      selectedPeriodEnd={skipped.periodEnd} onSelectQuarter={vi.fn()} language="zh" />);
    const form = screen.getByRole('combobox', { name: '趋势指标' });
    const buttons = within(screen.getByRole('group', { name: '选择财季' })).getAllByRole('button');
    fireEvent.change(form, { target: { value: 'netIncome' } });
    const [down, zero, up] = buttons.map(signal);
    expect(down).toHaveAttribute('data-trend-direction', 'down');
    expect(zero).toHaveAttribute('data-trend-direction', 'zero');
    expect(down.style.top).toBe(zero.style.top);
    expect(up.style.top).toBe('0%');

    rerender(<QuarterlyEarningsTrend quarters={[earlier, skipped, later]} selectedPeriodEnd={skipped.periodEnd}
      onSelectQuarter={vi.fn()} language="zh" />);
    fireEvent.change(form, { target: { value: 'grossMarginPct' } });
    expect(buttons.map((button) => signal(button).dataset.trendDirection)).toEqual(['zero', 'missing', 'up']);
    expect(buttons[1]).toHaveAccessibleName(/暂无数值/);
    expect(buttons[2]).toHaveAccessibleName(/30%/);
    expect(screen.queryByText(/仅绘制报告币种/)).not.toBeInTheDocument();
  });
});
