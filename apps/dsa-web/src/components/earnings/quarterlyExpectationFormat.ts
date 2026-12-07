import type { EarningsAnalystEstimate, EarningsExpectation, EarningsExpectationMetric, EarningsQuarter } from '../../api/stockEarnings';

export function analystEstimateFor(quarter: EarningsQuarter, metric: EarningsExpectationMetric) {
  return quarter.analystEstimates?.[metric] ?? quarter.expectations?.[metric];
}

export function matchesEarningsEstimate(estimate: EarningsAnalystEstimate, pair: EarningsExpectation) {
  return estimate.estimate === pair.estimate && estimate.currency === pair.currency
    && estimate.basis === pair.basis && estimate.sourceLabel === pair.sourceLabel && estimate.sourceUrl === pair.sourceUrl;
}

export function formatEarningsSurprisePercent(value: number | null, locale: string): string | null {
  if (value === null || !Number.isFinite(value)) return null;

  const magnitude = Math.abs(value);
  const precision: Intl.NumberFormatOptions = magnitude > 0 && magnitude < 0.1
    ? { maximumSignificantDigits: 3, notation: magnitude < 0.00001 ? 'scientific' : 'standard' }
    : { maximumFractionDigits: 1 };

  // The provider already expresses the value in percentage units.
  return new Intl.NumberFormat(locale, {
    style: 'unit', unit: 'percent', unitDisplay: 'narrow', signDisplay: 'exceptZero', ...precision,
  }).format(value);
}
