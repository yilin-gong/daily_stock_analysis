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
  it('shows the prospectus revenue precision and leaves unreported EPS unplotted', () => {
    const prospectus = { ...filing, form: '424B4', sourceLabel: 'Anthropic prospectus (Form 424B4) · $17.0 billion as published' };
    const disclosed = { ...quarter(3, { revenue: 17_000_000_000, dilutedEps: null }),
      filing: prospectus, metricFilings: { revenue: [prospectus] } };
    const { container } = render(<QuarterlyEarningsTrend quarters={[disclosed]} selectedPeriodEnd={disclosed.periodEnd}
      onSelectQuarter={vi.fn()} language="en" />);

    expect(screen.getByText(prospectus.sourceLabel)).toBeVisible();
    expect(container.querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '17000000000');
    fireEvent.click(screen.getByRole('button', { name: 'EPS' }));
    expect(screen.queryByText(prospectus.sourceLabel)).not.toBeInTheDocument();
    expect(container.querySelector('[data-earnings-series="actual"]')).not.toBeInTheDocument();
  });

  it('orders periods, marks a skipped quarter, and selects a period without merging currencies', () => {
    const selectQuarter = vi.fn();
    const { rerender, container } = render(<QuarterlyEarningsTrend quarters={[later, skipped, earlier]}
      selectedPeriodEnd={skipped.periodEnd} onSelectQuarter={selectQuarter} language="en" />);

    const buttons = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getAllByRole('button');
    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot).toHaveAttribute('data-chart-view', 'reported-and-estimates');
    expect(plot.querySelectorAll('[data-earnings-series="actual"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-earnings-series="estimate"]')).toHaveLength(0);
    expect(buttons.map((button) => button.getAttribute('data-quarter'))).toEqual([earlier.periodEnd, skipped.periodEnd, later.periodEnd]);
    expect(buttons[1]).toHaveAttribute('aria-pressed', 'true');
    expect(buttons[1].querySelector('[data-chart-outcome="missing"]')).toHaveTextContent('No estimate');
    expect(buttons[1].querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '120');
    expect(buttons[2].querySelector('[data-chart-scale="independent"] [data-earnings-series="actual"]')).toHaveAttribute('data-value', '300');
    expect(container.querySelectorAll('[data-quarter-gap="true"]')).toHaveLength(1);
    expect(buttons[1].querySelector('[data-quarter-gap="true"]')).toBeInTheDocument();
    expect(screen.getByText('Left axis in USD')).toBeVisible();
    expect(screen.getByText('Dashed dividers mark breaks between fiscal quarters.')).toBeVisible();

    fireEvent.click(buttons[2]);
    expect(selectQuarter).toHaveBeenCalledWith(later.periodEnd);

    rerender(<QuarterlyEarningsTrend quarters={[later, skipped, earlier]} selectedPeriodEnd={later.periodEnd}
      onSelectQuarter={selectQuarter} language="en" />);
    expect(buttons[0].querySelector('[data-chart-scale="independent"] [data-earnings-series="actual"]')).toHaveAttribute('data-value', '100');
    expect(buttons[2].querySelector('[data-chart-scale="shared"] [data-earnings-series="actual"]')).toHaveAttribute('data-value', '300');
    expect(screen.getByText('Left axis in EUR')).toBeVisible();
  });

  it('distinguishes negative, zero, and missing values and compares percent margins across currencies', () => {
    const sameCurrency = { ...later, currency: 'USD' };
    const { rerender } = render(<QuarterlyEarningsTrend quarters={[earlier, skipped, sameCurrency]}
      selectedPeriodEnd={skipped.periodEnd} onSelectQuarter={vi.fn()} language="zh" />);
    const form = screen.getByRole('combobox', { name: '其他指标' });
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
    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot).toHaveAttribute('data-chart-view', 'reported-and-estimates');
    expect(within(buttons[0]).getByText('Beat')).toBeVisible();
    expect(within(buttons[1]).getByText('Met')).toBeVisible();
    expect(within(buttons[2]).getByText('No estimate')).toBeVisible();
    expect(buttons[0].querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '100');
    expect(buttons[0].querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '95');
    expect(buttons[2].querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '300');
    expect(buttons[2].querySelector('[data-earnings-series="estimate"]')).not.toBeInTheDocument();

    const detail = screen.getByTestId('stock-earnings-expectations-detail');
    expect(detail).toHaveAttribute('data-inspected-quarter', earlier.periodEnd);
    fireEvent.mouseEnter(buttons[1]); // A drawer appearing under a stationary pointer must not change the default quarter.
    expect(detail).toHaveAttribute('data-inspected-quarter', earlier.periodEnd);
    const eps = within(detail.querySelector<HTMLElement>('[data-expectation-detail-metric="eps"]')!);
    expect(eps.getByText('Adjusted basis · USD · Per share')).toBeVisible();
    expect(eps.getByText('$0.20')).toBeVisible();
    expect(eps.getByText('$4.20')).toBeVisible();
    expect(eps.getByText('$5.00')).toBeVisible();
    expect(eps.getByText('-$0.80')).toBeVisible();
    expect(eps.getByRole('link', { name: 'Nasdaq' })).toHaveAttribute('href', source);
    fireEvent.click(screen.getByRole('button', { name: 'EPS' }));
    expect(within(buttons[0]).getByText('Miss')).toBeVisible();
    expect(within(buttons[0]).getByText('Adjusted basis')).toBeVisible();
    expect(buttons[0].querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '0.2');
    expect(buttons[0].querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '5');
    expect(within(buttons[2]).getByText('Beat')).toBeVisible();
    expect(buttons[2].querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '0.8');
    expect(buttons[2].querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '0');
    expect(buttons[0]).toHaveAccessibleName(/\$0\.20/);
    expect(parseFloat(buttons[0].querySelector<HTMLElement>('[data-earnings-series="actual"]')!.style.height)).toBeCloseTo(4);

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
    expect(within(screen.getByTestId('quarterly-trend-plot')).getByText('Miss')).toBeVisible();
    expect(revenue.getByText('低于预期')).toBeVisible();
    expect(revenue.getByText('-0.0356%')).toBeVisible();
    expect(revenue.queryByText('0%')).not.toBeInTheDocument();
  });

  it('preserves independently published amounts and scales each currency across quarters', () => {
    const periods: EarningsQuarter[] = [
      { ...earlier, accountingBasis: 'ifrs', expectations: { revenue: expectation({ actual: 1_000, estimate: 500, delta: 500 }) } },
      { ...quarter(2, { revenue: 100 }, 'EUR'), accountingBasis: 'us_gaap', expectations: { revenue: expectation({ currency: 'EUR', actual: 400, estimate: 200, delta: 200 }) } },
      { ...skipped, accountingBasis: 'us_gaap', expectations: { revenue: expectation() } },
    ];
    render(<QuarterlyEarningsTrend quarters={periods} selectedPeriodEnd={skipped.periodEnd}
      onSelectQuarter={vi.fn()} language="en" />);

    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot.querySelectorAll('[data-chart-outcome="beat"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-earnings-series="actual"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-earnings-series="estimate"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-chart-scale="independent"] [data-independent-zero]')).toHaveLength(2);
    expect(plot.querySelector('[data-chart-scale="independent"] [data-earnings-series="actual"]')).toHaveStyle('height: 50%');
    expect(plot.querySelector('[data-chart-scale="independent"] [data-earnings-series="estimate"]')).toHaveStyle('height: 100%');
    expect(screen.getByText('Left axis in USD')).toBeVisible();
  });

  it('keeps standalone estimates and adjusted comparisons independent of official EPS', () => {
    const past = { ...earlier, analystEstimates: { eps: expectation({ estimate: -0.05, basis: 'adjusted', sourceLabel: 'MarketBeat' }) } } satisfies EarningsQuarter;
    const recent = { ...later, currency: 'USD', accountingBasis: 'us_gaap', metrics: { dilutedEps: 0.22 },
      expectations: { eps: expectation({ actual: 0.59, estimate: 0.55, delta: 0.04,
        surprisePct: 7.27, basis: 'adjusted', sourceLabel: 'Electrek' }) } } satisfies EarningsQuarter;
    render(<QuarterlyEarningsTrend quarters={[recent, past]} selectedPeriodEnd={recent.periodEnd}
      onSelectQuarter={vi.fn()} language="zh" />);

    fireEvent.click(screen.getByRole('button', { name: 'EPS' }));
    const [older, latest] = within(screen.getByRole('group', { name: '选择财季' })).getAllByRole('button');
    expect(within(older).getByText('暂无可比结果')).toBeVisible();
    expect(older.querySelector('[data-earnings-series="actual"]')).not.toBeInTheDocument();
    expect(older.querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '-0.05');
    expect(latest.querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '0.22');
    expect(latest.querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '0.55');
    expect(within(latest).getByText('Beat')).toBeVisible();
    expect(within(latest).getByText('调整后口径')).toBeVisible();
    const detail = within(screen.getByTestId('stock-earnings-expectations-detail'));
    expect(detail.getByText('US$0.59')).toBeVisible();
  });

  it('keeps evidence links separate when a provider has different sources for the same estimate', () => {
    const comparison = expectation({ actual: 0.59, estimate: 0.55, delta: 0.04, basis: 'adjusted', sourceLabel: 'MarketBeat' });
    const estimateUrl = 'https://www.marketbeat.com/stocks/TSLA/earnings/';
    const period = { ...earlier, metrics: { revenue: 100 }, analystEstimates: { revenue: { ...comparison, sourceUrl: estimateUrl } },
      expectations: { revenue: comparison } } satisfies EarningsQuarter;
    render(<QuarterlyEarningsTrend quarters={[period]} selectedPeriodEnd={period.periodEnd}
      onSelectQuarter={vi.fn()} language="en" />);

    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot.querySelector('[data-chart-outcome="missing"]')).toHaveTextContent('No comparable result');
    expect(plot.querySelector('[data-chart-outcome="beat"]')).not.toBeInTheDocument();
    const detail = within(screen.getByTestId('stock-earnings-expectations-detail'));
    expect(detail.getByText('No comparable result')).toBeVisible();
    expect(detail.getAllByRole('link', { name: 'MarketBeat' }).map((link) => link.getAttribute('href'))).toEqual([estimateUrl, source]);
    const paired = within(screen.getByTestId('stock-earnings-expectations-detail').querySelector<HTMLElement>('[data-earnings-comparison]')!);
    expect(paired.getByRole('link', { name: 'MarketBeat' })).toHaveAttribute('href', source);
  });
});
