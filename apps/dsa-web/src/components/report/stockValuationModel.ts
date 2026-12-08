import type {
  StockValuation, ValuationAssumption, ValuationAssumptions, ValuationDriver, ValuationModel, ValuationOverrides,
  ValuationTerminal, ValuationYears,
} from '../../api/stockValuation';

type Field = { key: ValuationAssumption; unit: '%' | '×' | 'USD'; min: number; max: number; greaterThanMin?: boolean };
export type ValuationDraft = Partial<Record<ValuationAssumption, string>>;
export type ValuationSelection = { driver: ValuationDriver; years: ValuationYears; terminalMethod: ValuationTerminal };

export const VALUATION_FIELDS: Field[] = [
  { key: 'wacc', unit: '%', min: 0, max: 50, greaterThanMin: true },
  { key: 'revenueGrowth', unit: '%', min: -95, max: 200 },
  { key: 'longRunRevenueGrowth', unit: '%', min: -95, max: 200 },
  { key: 'ebitdaGrowth', unit: '%', min: -95, max: 200 },
  { key: 'longRunEbitdaGrowth', unit: '%', min: -95, max: 200 },
  { key: 'targetEbitdaMargin', unit: '%', min: -100, max: 100 },
  { key: 'terminalGrowth', unit: '%', min: -10, max: 25 },
  { key: 'exitEbitdaMultiple', unit: '×', min: 0, max: 200, greaterThanMin: true },
  { key: 'exitRevenueMultiple', unit: '×', min: 0, max: 100, greaterThanMin: true },
  { key: 'depreciationPct', unit: '%', min: 0, max: 200 },
  { key: 'capexPct', unit: '%', min: 0, max: 200 },
  { key: 'nwcPct', unit: '%', min: -100, max: 100 },
  { key: 'taxRate', unit: '%', min: 0, max: 60 },
  { key: 'exitNetDebt', unit: 'USD', min: -1e15, max: 1e15 },
];

export function finite(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

export function valueFormat(copy: { locale: string }, currency: string | null, compact = false) {
  const money = currency && /^[A-Z]{3}$/.test(currency) ? new Intl.NumberFormat(copy.locale, {
    style: 'currency', currency, maximumFractionDigits: 2, ...(compact ? { notation: 'compact' } : {}),
  }) : null;
  return (value: number | null | undefined) => finite(value) && money ? money.format(value) : null;
}

function scale(field: Field) {
  return field.unit === '%' ? 100 : 1;
}

export function displayAssumption(field: Field, value: number | null | undefined): string {
  return finite(value) ? String(Number((value * scale(field)).toPrecision(12))) : '';
}

export function parseOverrides(draft: ValuationDraft, applied: ValuationOverrides, defaults: ValuationAssumptions) {
  const overrides = { ...applied };
  const invalid: ValuationAssumption[] = [];
  for (const field of VALUATION_FIELDS) {
    const raw = draft[field.key];
    if (raw === undefined) continue;
    if (raw.trim() === '' || raw === displayAssumption(field, defaults[field.key])) {
      delete overrides[field.key];
      continue;
    }
    const value = Number(raw);
    if (!finite(value) || value < field.min || value > field.max || (field.greaterThanMin && value === field.min)) {
      invalid.push(field.key);
    } else {
      overrides[field.key] = value / scale(field);
    }
  }
  return { invalid, overrides };
}

export function defaultValuationSelection(data: StockValuation): ValuationSelection {
  const preferred: ValuationSelection = { driver: 'revenue', years: 5, terminalMethod: 'ev_ebitda' };
  const primary = matchingValuationModel(data, preferred);
  if (primary?.status === 'available') return preferred;
  const first = data.models.find((model) => model.status === 'available');
  return first ? { driver: first.driver, years: first.years, terminalMethod: first.terminalMethod } : preferred;
}

export function matchingValuationModel(data: StockValuation, selection: ValuationSelection): ValuationModel | undefined {
  return data.models.find((model) => model.years === selection.years
    && model.driver === selection.driver && model.terminalMethod === selection.terminalMethod);
}
