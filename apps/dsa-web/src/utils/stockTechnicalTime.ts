import type { StockTechnicalBar } from '../types/stockTechnicalChart';

export const NEW_YORK = 'America/New_York';

export function sessionTimestamp(date: string | null | undefined): number {
  if (!date || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return NaN;
  const stamp = Date.parse(`${date}T12:00:00Z`);
  return Number.isFinite(stamp) && new Date(stamp).toISOString().slice(0, 10) === date ? stamp : NaN;
}

export function hourTimestamp(value: string | null | undefined): number {
  if (!value || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)
    || !Number.isFinite(sessionTimestamp(value.slice(0, 10)))) return NaN;
  return Date.parse(value);
}

export function chartBarKey(bar: Pick<StockTechnicalBar, 'date' | 'timestamp'>): string {
  return bar.timestamp ? String(hourTimestamp(bar.timestamp)) : bar.date;
}

const eastDate = new Intl.DateTimeFormat('en-CA', {
  timeZone: NEW_YORK, year: 'numeric', month: '2-digit', day: '2-digit',
});

/** The calendar date of an observation in the exchange time zone. */
export function easternSessionDate(stamp: number): string {
  if (!Number.isFinite(stamp)) return '';
  const parts = eastDate.formatToParts(stamp);
  return ['year', 'month', 'day'].map((type) => parts.find((part) => part.type === type)?.value).join('-');
}
