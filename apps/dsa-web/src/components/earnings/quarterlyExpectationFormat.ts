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
