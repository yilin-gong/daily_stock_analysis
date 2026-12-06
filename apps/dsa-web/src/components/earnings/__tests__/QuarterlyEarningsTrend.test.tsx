import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { EarningsExpectation, EarningsQuarter } from '../../../api/stockEarnings';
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
const source = 'https://www.nasdaq.com/market-activity/stocks/example/earnings';
const expectation = (fields: Partial<EarningsExpectation> = {}): EarningsExpectation => ({
  actual: 100, estimate: 95, delta: 5, surprisePct: 5.263, outcome: 'beat', basis: 'reported', currency: 'USD',
  sourceUrl: source, sourceLabel: 'Nasdaq', knownBy: '2026-12-04T21:00:00Z', ...fields,
});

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

  it('inspects independent outcomes by pointer and keyboard with adjusted EPS outside the official axis', () => {
    const selectQuarter = vi.fn();
    const periods: EarningsQuarter[] = [
      { ...earlier, metrics: { ...earlier.metrics, dilutedEps: 0.2 }, expectations: {
        revenue: expectation(), eps: expectation({ actual: 4.2, estimate: 5, delta: -0.8, surprisePct: -16, outcome: 'miss', basis: 'adjusted' }),
      } },
      { ...skipped, metrics: { ...skipped.metrics, dilutedEps: 0.4 }, expectations: {
        revenue: expectation({ actual: 120, estimate: 120, delta: 0, surprisePct: 0, outcome: 'met' }),
      } },
      { ...later, currency: 'USD', metrics: { ...later.metrics, dilutedEps: 0.8 }, expectations: {
        eps: expectation({ actual: 0.04, estimate: 0, delta: 0.04, surprisePct: null, outcome: 'beat', basis: 'provider_comparable' }),
      } },
    ];
    const { rerender } = render(<QuarterlyEarningsTrend quarters={periods} selectedPeriodEnd={earlier.periodEnd}
      onSelectQuarter={selectQuarter} language="en" />);
    const buttons = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getAllByRole('button');
    const states = buttons.map((button) => [...button.querySelectorAll<HTMLElement>('[data-expectation-metric]')]
      .map((mark) => mark.dataset.expectationOutcome));
    expect(states).toEqual([['beat', 'miss'], ['met', 'missing'], ['missing', 'beat']]);
    expect(buttons[0]).toHaveAccessibleName(/Revenue · Beat.*EPS · Miss/);
    expect(buttons[1]).toHaveAccessibleName(/Revenue · Met.*EPS · No comparable estimate/);

    const detail = screen.getByTestId('stock-earnings-expectations-detail');
    expect(detail).toHaveAttribute('data-inspected-quarter', earlier.periodEnd);
    fireEvent.mouseEnter(buttons[1]); // A drawer appearing under a stationary pointer must not change the default quarter.
    expect(detail).toHaveAttribute('data-inspected-quarter', earlier.periodEnd);
    const eps = within(detail.querySelector<HTMLElement>('[data-expectation-detail-metric="eps"]')!);
    expect(eps.getByText('Adjusted basis · USD · Per share')).toBeVisible();
    expect(eps.getByText('$4.20')).toBeVisible();
    expect(eps.getByText('$5.00')).toBeVisible();
    expect(eps.getByText('-$0.80')).toBeVisible();
    expect(eps.getByRole('link', { name: 'Nasdaq' })).toHaveAttribute('href', source);
    fireEvent.change(screen.getByRole('combobox', { name: 'Trend metric' }), { target: { value: 'dilutedEps' } });
    expect(buttons[0]).toHaveAccessibleName(/\$0\.20/);
    expect(parseFloat(signal(buttons[0]).style.height)).toBeCloseTo(25);
    expect(signal(buttons[2]).style.height).toBe('100%');

    fireEvent.mouseMove(buttons[1]);
    expect(detail).toHaveAttribute('data-inspected-quarter', skipped.periodEnd);
    expect(within(detail).getByText('No comparable estimate')).toBeVisible();
    expect(buttons[1]).toHaveAttribute('tabindex', '0');
    expect(selectQuarter).not.toHaveBeenCalled();
    fireEvent.keyDown(buttons[1], { key: 'ArrowRight' });
    expect(buttons[2]).toHaveFocus();
    expect(detail).toHaveAttribute('data-inspected-quarter', later.periodEnd);
    const zeroEstimate = within(detail.querySelector<HTMLElement>('[data-expectation-detail-metric="eps"]')!);
    expect(zeroEstimate.getByText('+$0.04')).toBeVisible();
    expect(zeroEstimate.queryByText(/\d%/)).not.toBeInTheDocument();
    fireEvent.click(buttons[2]);
    expect(selectQuarter).toHaveBeenCalledWith(later.periodEnd);
    rerender(<QuarterlyEarningsTrend quarters={periods} selectedPeriodEnd={later.periodEnd}
      onSelectQuarter={selectQuarter} language="en" />);
    expect(detail).toHaveAttribute('data-inspected-quarter', later.periodEnd);
  });

  it('shows the small TSLA revenue miss without rounding it to zero', () => {
    const actual = 28_050_000_000;
    const estimate = 28_060_000_000;
    const delta = actual - estimate;
    const teslaQuarter: EarningsQuarter = {
      ...earlier,
      metrics: { revenue: actual },
      expectations: { revenue: expectation({ actual, estimate, delta, surprisePct: (delta / estimate) * 100, outcome: 'miss' }) },
    };
    render(<QuarterlyEarningsTrend quarters={[teslaQuarter]} selectedPeriodEnd={teslaQuarter.periodEnd}
      onSelectQuarter={vi.fn()} language="zh" />);

    const detail = screen.getByTestId('stock-earnings-expectations-detail');
    const revenue = within(detail.querySelector<HTMLElement>('[data-expectation-detail-metric="revenue"]')!);
    expect(revenue.getByText('低于预期')).toBeVisible();
    expect(revenue.getByText('-0.0356%')).toBeVisible();
    expect(revenue.queryByText('0%')).not.toBeInTheDocument();
  });
});
