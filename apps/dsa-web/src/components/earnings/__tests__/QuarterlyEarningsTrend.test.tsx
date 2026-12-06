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
    fireEvent.click(screen.getByRole('radio', { name: 'Diluted EPS' }));
    expect(screen.queryByText(prospectus.sourceLabel)).not.toBeInTheDocument();
    expect(container.querySelector('[data-earnings-series="actual"]')).not.toBeInTheDocument();
  });

  it('orders periods, marks a skipped quarter, and selects a period without merging currencies', () => {
    const selectQuarter = vi.fn();
    const { rerender, container } = render(<QuarterlyEarningsTrend quarters={[later, skipped, earlier]}
      selectedPeriodEnd={skipped.periodEnd} onSelectQuarter={selectQuarter} language="en" />);

    const buttons = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getAllByRole('button');
    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot).toHaveAttribute('data-chart-view', 'reported');
    expect(plot.querySelectorAll('[data-earnings-series="actual"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-earnings-series="estimate"]')).toHaveLength(0);
    expect(buttons.map((button) => button.getAttribute('data-quarter'))).toEqual([earlier.periodEnd, skipped.periodEnd, later.periodEnd]);
    expect(buttons[1]).toHaveAttribute('aria-pressed', 'true');
    expect(buttons[1].querySelector('[data-chart-outcome]')).not.toBeInTheDocument();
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
    const buttons = within(screen.getByRole('group', { name: '选择财季' })).getAllByRole('button');
    fireEvent.click(screen.getByRole('radio', { name: '净利润' }));
    const [down, zero, up] = buttons.map(signal);
    expect(down).toHaveAttribute('data-trend-direction', 'down');
    expect(zero).toHaveAttribute('data-trend-direction', 'zero');
    expect(down.style.top).toBe(zero.style.top);
    expect(up.style.top).toBe('0%');

    rerender(<QuarterlyEarningsTrend quarters={[earlier, skipped, later]} selectedPeriodEnd={skipped.periodEnd}
      onSelectQuarter={vi.fn()} language="zh" />);
    fireEvent.click(screen.getByRole('radio', { name: '毛利率' }));
    expect(buttons.map((button) => signal(button).dataset.trendDirection)).toEqual(['zero', 'missing', 'up']);
    expect(buttons[1]).toHaveAccessibleName(/暂无数值/);
    expect(buttons[2]).toHaveAccessibleName(/30%/);
    expect(screen.queryByText(/仅绘制报告币种/)).not.toBeInTheDocument();
  });

  it('inspects analyst outcomes by pointer and keyboard using the comparable actual', () => {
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
    fireEvent.click(screen.getByRole('radio', { name: 'Analyst estimates vs actual' }));
    const buttons = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getAllByRole('button');
    const states = buttons.map((button) => [...button.querySelectorAll<HTMLElement>('[data-expectation-metric]')]
      .map((mark) => mark.dataset.expectationOutcome));
    expect(states).toEqual([['beat'], ['met'], ['missing']]);
    expect(buttons[0]).toHaveAccessibleName(/Revenue.*Analyst estimate .*Beat/);
    expect(buttons[1]).toHaveAccessibleName(/Revenue.*Analyst estimate .*Met/);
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
    fireEvent.click(screen.getByRole('radio', { name: 'Diluted EPS' }));
    const eps = within(detail.querySelector<HTMLElement>('[data-expectation-detail-metric="eps"]')!);
    expect(eps.getByText('Adjusted basis · USD · Per share')).toBeVisible();
    expect(eps.getByText('$0.20')).toBeVisible();
    expect(eps.getByText('$4.20')).toBeVisible();
    expect(eps.getByText('$5.00')).toBeVisible();
    expect(eps.getByText('-$0.80')).toBeVisible();
    expect(eps.getByRole('link', { name: 'Nasdaq' })).toHaveAttribute('href', source);
    expect(within(buttons[0]).getByText('Miss')).toBeVisible();
    expect(within(buttons[0]).getByText('Adjusted basis')).toBeVisible();
    expect(buttons[0].querySelector('[data-earnings-series="actual"][data-actual-kind="comparable"]')).toHaveAttribute('data-value', '4.2');
    expect(buttons[0].querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '5');
    expect(within(buttons[2]).getByText('Beat')).toBeVisible();
    expect(buttons[2].querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '0.04');
    expect(buttons[2].querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '0');
    expect(buttons[0]).toHaveAccessibleName(/\$4\.20/);
    expect(parseFloat(buttons[0].querySelector<HTMLElement>('[data-earnings-series="actual"]')!.style.height)).toBeCloseTo(84);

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
    fireEvent.click(screen.getByRole('radio', { name: '分析师预期 vs 实际' }));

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
    fireEvent.click(screen.getByRole('radio', { name: 'Analyst estimates vs actual' }));

    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot.querySelectorAll('[data-chart-outcome="beat"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-earnings-series="actual"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-earnings-series="estimate"]')).toHaveLength(3);
    expect(plot.querySelectorAll('[data-chart-scale="independent"] [data-independent-zero]')).toHaveLength(2);
    expect(plot.querySelector('[data-chart-scale="independent"] [data-earnings-series="actual"]')).toHaveStyle('height: 100%');
    expect(plot.querySelector('[data-chart-scale="independent"] [data-earnings-series="estimate"]')).toHaveStyle('height: 50%');
    expect(screen.getByText('Left axis in USD')).toBeVisible();
  });

  it('keeps standalone estimates and adjusted comparisons independent of official EPS', () => {
    const past = { ...earlier, analystEstimates: { eps: expectation({ estimate: -0.05, basis: 'adjusted', sourceLabel: 'MarketBeat' }) } } satisfies EarningsQuarter;
    const recent = { ...later, currency: 'USD', accountingBasis: 'us_gaap', metrics: { dilutedEps: 0.22 },
      expectations: { eps: expectation({ actual: 0.59, estimate: 0.55, delta: 0.04,
        surprisePct: 7.27, basis: 'adjusted', sourceLabel: 'Electrek' }) } } satisfies EarningsQuarter;
    render(<QuarterlyEarningsTrend quarters={[recent, past]} selectedPeriodEnd={recent.periodEnd}
      onSelectQuarter={vi.fn()} language="zh" />);

    fireEvent.click(screen.getByRole('radio', { name: '稀释 EPS' }));
    const [older, latest] = within(screen.getByRole('group', { name: '选择财季' })).getAllByRole('button');
    expect(latest.querySelector('[data-earnings-series="actual"][data-actual-kind="reported"]')).toHaveAttribute('data-value', '0.22');
    expect(latest.querySelector('[data-earnings-series="estimate"]')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: '分析师预期 vs 实际' }));
    expect(within(older).getByText('暂无可比结果')).toBeVisible();
    expect(older.querySelector('[data-earnings-series="actual"]')).not.toBeInTheDocument();
    expect(older.querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '-0.05');
    expect(latest.querySelector('[data-earnings-series="actual"][data-actual-kind="comparable"]')).toHaveAttribute('data-value', '0.59');
    expect(latest.querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '0.55');
    expect(within(latest).getByText('Beat')).toBeVisible();
    expect(within(latest).getByText('调整后口径')).toBeVisible();
    const detail = within(screen.getByTestId('stock-earnings-expectations-detail'));
    expect(detail.getByText('US$0.22')).toBeVisible();
    expect(detail.getByText('US$0.59')).toBeVisible();
  });

  it('keeps evidence links separate when a provider has different sources for the same estimate', () => {
    const comparison = expectation({ actual: 0.59, estimate: 0.55, delta: 0.04, basis: 'adjusted', sourceLabel: 'MarketBeat' });
    const estimateUrl = 'https://www.marketbeat.com/stocks/TSLA/earnings/';
    const period = { ...earlier, metrics: { revenue: 100 }, analystEstimates: { revenue: { ...comparison, sourceUrl: estimateUrl } },
      expectations: { revenue: comparison } } satisfies EarningsQuarter;
    render(<QuarterlyEarningsTrend quarters={[period]} selectedPeriodEnd={period.periodEnd}
      onSelectQuarter={vi.fn()} language="en" />);
    fireEvent.click(screen.getByRole('radio', { name: 'Analyst estimates vs actual' }));

    const plot = screen.getByTestId('quarterly-trend-plot');
    expect(plot.querySelector('[data-chart-outcome="missing"]')).toHaveTextContent('No comparable result');
    expect(plot.querySelector('[data-chart-outcome="beat"]')).not.toBeInTheDocument();
    const detail = within(screen.getByTestId('stock-earnings-expectations-detail'));
    expect(detail.getByText(/The displayed estimate has no comparable actual/)).toBeVisible();
    expect(detail.getAllByRole('link', { name: 'MarketBeat' }).map((link) => link.getAttribute('href'))).toEqual([estimateUrl, source]);
    const paired = within(screen.getByTestId('stock-earnings-expectations-detail').querySelector<HTMLElement>('[data-earnings-comparison]')!);
    expect(paired.getByRole('link', { name: 'MarketBeat' })).toHaveAttribute('href', source);
  });

  it('offers every financial metric in one native single-choice group', () => {
    const period = quarter(1, { revenue: 100, dilutedEps: 1.25, netIncome: 25, grossProfit: 70, operatingCashFlow: -5, grossMarginPct: 70 });
    render(<QuarterlyEarningsTrend quarters={[period]} selectedPeriodEnd={period.periodEnd}
      onSelectQuarter={vi.fn()} language="en" />);

    const controls = within(screen.getByRole('group', { name: 'Trend metric' }));
    const radios = controls.getAllByRole('radio');
    expect(radios.map((radio) => radio.getAttribute('value'))).toEqual([
      'revenue', 'dilutedEps', 'netIncome', 'grossProfit', 'operatingCashFlow', 'grossMarginPct',
    ]);
    expect(new Set(radios.map((radio) => radio.getAttribute('name'))).size).toBe(1);
    expect(controls.getByRole('radio', { name: 'Revenue' })).toBeChecked();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.queryByText(/Reported EPS uses each quarter/)).not.toBeInTheDocument();

    fireEvent.click(controls.getByRole('radio', { name: 'Diluted EPS' }));
    expect(screen.getByText(/Reported EPS uses each quarter/)).toBeVisible();

    const fiscalQuarter = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getByRole('button');
    fireEvent.click(controls.getByRole('radio', { name: 'Gross profit' }));
    expect(fiscalQuarter).toHaveAccessibleName(/\$70(?:\.00)?/);
    const cashFlow = controls.getByRole('radio', { name: 'Operating cash flow' });
    cashFlow.focus();
    expect(cashFlow).toHaveFocus();
    fireEvent.click(cashFlow);
    expect(cashFlow).toBeChecked();
    expect(controls.getByRole('radio', { name: 'Gross profit' })).not.toBeChecked();
    expect(signal(fiscalQuarter)).toHaveAttribute('data-trend-direction', 'down');
    expect(fiscalQuarter).toHaveAccessibleName(/-\$5/);
  });

  it('includes the latest twelve fiscal quarters and makes the oldest one keyboard-reachable', () => {
    const periods = Array.from({ length: 13 }, (_, index) => {
      const year = 2023 + Math.floor(index / 4);
      const draft = quarter(index % 4 + 1, { revenue: 100 + index });
      return { ...draft, fiscalYear: year, periodStart: draft.periodStart.replace('2026', String(year)),
        periodEnd: draft.periodEnd.replace('2026', String(year)) };
    });
    const latest = periods[12];
    const selectQuarter = vi.fn();
    render(<QuarterlyEarningsTrend quarters={[...periods].reverse()} selectedPeriodEnd={latest.periodEnd}
      onSelectQuarter={selectQuarter} language="en" />);

    const buttons = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getAllByRole('button');
    expect(buttons.map((button) => button.dataset.quarter)).toEqual(periods.slice(1).map((period) => period.periodEnd));
    expect(screen.getByText('Showing 12 verified fiscal quarters')).toBeVisible();
    expect(screen.getByText('Scroll sideways for more quarters.')).toBeVisible();
    expect(buttons[11]).toHaveAttribute('aria-pressed', 'true');
    fireEvent.keyDown(buttons[11], { key: 'Home' });
    expect(buttons[0]).toHaveFocus();
    fireEvent.click(buttons[0]);
    expect(selectQuarter).toHaveBeenCalledWith(periods[1].periodEnd);
  });

  it('isolates company results, official guidance ranges, and analyst projections while preserving the selected metric', () => {
    const guidanceUrl = 'https://www.example.com/ir/guidance';
    const reportedUrl = 'https://www.example.com/ir/results';
    const period: EarningsQuarter = { ...later, currency: 'USD', metrics: { revenue: 120, dilutedEps: 0.22 },
      issuerGuidance: { eps: { low: 0.38, high: 0.48, actual: 0.48, outcome: 'within', basis: 'adjusted',
        currency: 'USD', sourceLabel: 'Company IR', sourceUrl: guidanceUrl, actualSourceUrl: reportedUrl, knownBy: '2026-08-01T20:30:00Z' } },
      expectations: { eps: expectation({ actual: 0.48, estimate: 0.45, delta: 0.03, basis: 'adjusted', outcome: 'beat' }) },
    };
    const older = { ...earlier, metrics: { ...earlier.metrics, dilutedEps: 0.31 } };
    render(<QuarterlyEarningsTrend quarters={[period, older]} selectedPeriodEnd={period.periodEnd}
      onSelectQuarter={vi.fn()} language="en" />);

    const views = within(screen.getByRole('group', { name: 'Comparison view' }));
    const eps = screen.getByRole('radio', { name: 'Diluted EPS' });
    fireEvent.click(eps);
    const plot = screen.getByTestId('quarterly-trend-plot');
    const coverage = within(screen.getByRole('list', { name: 'Selected metric coverage' }));
    const [prior, current] = within(screen.getByRole('group', { name: 'Select a fiscal quarter' })).getAllByRole('button');
    expect(views.getByRole('radio', { name: 'Company results' })).toBeChecked();
    expect(plot).toHaveAttribute('data-chart-view', 'reported');
    expect(current.querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '0.22');
    expect(plot.querySelector('[data-chart-outcome], [data-guidance-outcome]')).not.toBeInTheDocument();
    expect(coverage.getAllByRole('listitem').map((item) => item.textContent)).toEqual(['Company disclosures 2/2']);

    fireEvent.click(views.getByRole('radio', { name: 'Guidance vs actual' }));
    expect(eps).toBeChecked();
    expect(plot).toHaveAttribute('data-chart-view', 'company-guidance');
    expect(current.querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '0.48');
    expect(current.querySelector('[data-earnings-series="guidance-actual"]')).toHaveAttribute('data-value', '0.48');
    const range = current.querySelector('[data-earnings-series="guidance"]');
    expect(range).toHaveAttribute('data-low', '0.38');
    expect(range).toHaveAttribute('data-high', '0.48');
    expect(current.querySelector('[data-guidance-outcome="within"]')).toHaveTextContent('Within guidance');
    expect(prior.querySelector('[data-earnings-series="actual"]')).toHaveAttribute('data-value', '0.31');
    expect(prior.querySelector('[data-guidance-outcome="missing"]')).toHaveTextContent('No guidance');
    expect(plot.querySelector('[data-earnings-series="estimate"]')).not.toBeInTheDocument();
    expect(coverage.getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'Company disclosures 2/2', 'Company guidance 1/2', 'Comparable pairs 1/2',
    ]);
    const guidanceDetail = within(screen.getByTestId('stock-earnings-guidance-detail'));
    expect(guidanceDetail.getByRole('link', { name: 'Company IR' })).toHaveAttribute('href', guidanceUrl);
    expect(guidanceDetail.getByRole('link', { name: 'Open source for actual' })).toHaveAttribute('href', reportedUrl);

    fireEvent.click(views.getByRole('radio', { name: 'Analyst estimates vs actual' }));
    expect(eps).toBeChecked();
    expect(plot).toHaveAttribute('data-chart-view', 'reported-and-estimates');
    expect(current.querySelector('[data-earnings-series="estimate"]')).toHaveAttribute('data-value', '0.45');
    expect(current.querySelector('[data-chart-outcome="beat"]')).toBeInTheDocument();
    expect(plot.querySelector('[data-earnings-series="guidance"]')).not.toBeInTheDocument();
    expect(coverage.getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'Company disclosures 2/2', 'Analyst estimate 1/2', 'Comparable pairs 1/2',
    ]);
  });

  it('distinguishes missing disclosures, standalone estimates, and verified pairs for the active metric', () => {
    const prior: EarningsQuarter = { ...earlier, metrics: { revenue: 100, dilutedEps: null },
      analystEstimates: { eps: expectation({ estimate: 0, sourceLabel: 'Standalone estimate' }) } };
    const recent: EarningsQuarter = { ...skipped, metrics: { revenue: 120, dilutedEps: 0 },
      expectations: { eps: expectation({ actual: 0, estimate: -0.15, delta: 0.15 }) } };
    render(<QuarterlyEarningsTrend quarters={[recent, prior]} selectedPeriodEnd={recent.periodEnd}
      onSelectQuarter={vi.fn()} language="en" />);
    const coverage = within(screen.getByRole('list', { name: 'Selected metric coverage' }));
    expect(coverage.getByRole('listitem')).toHaveTextContent('Company disclosures 2/2');
    fireEvent.click(screen.getByRole('radio', { name: 'Diluted EPS' }));
    expect(coverage.getByRole('listitem')).toHaveTextContent('Company disclosures 1/2');
    fireEvent.click(screen.getByRole('radio', { name: 'Analyst estimates vs actual' }));
    expect(coverage.getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'Company disclosures 1/2', 'Analyst estimate 2/2', 'Comparable pairs 1/2',
    ]);
    fireEvent.click(screen.getByRole('radio', { name: 'Gross profit' }));
    expect(coverage.getByRole('listitem')).toHaveTextContent('Company disclosures 0/2');
    expect(screen.getByText(/This view compares analyst estimates for quarterly revenue and EPS. Gross profit/)).toBeVisible();
  });
});
