import type { ReactNode } from 'react';
import { hourTimestamp, NEW_YORK, sessionTimestamp } from '../../utils/stockTechnicalTime';

type Copy = { locale: string; et: string; noValue: string };

export function EvidenceTime({ value, copy }: { value?: string | null; copy: Copy }) {
  const dateOnly = sessionTimestamp(value);
  const instant = hourTimestamp(value);
  if (Number.isFinite(dateOnly)) return <time dateTime={value ?? undefined}>{new Intl.DateTimeFormat(copy.locale, {
    dateStyle: 'medium', timeZone: 'UTC',
  }).format(dateOnly)}</time>;
  if (Number.isFinite(instant)) return <time dateTime={value ?? undefined}>{new Intl.DateTimeFormat(copy.locale, {
    dateStyle: 'medium', timeStyle: 'short', timeZone: NEW_YORK,
  }).format(instant)} {copy.et}</time>;
  return null;
}

export function Value({ value, copy }: { value: string | null; copy: Copy }) {
  return value ?? <><span aria-hidden="true">—</span><span className="sr-only">{copy.noValue}</span></>;
}

export function Readout({ label, value, note, emphasized, testId, copy, fullMobile }: {
  label: string; value: string | null; note?: ReactNode; emphasized?: boolean; testId: string; copy: Copy; fullMobile?: boolean;
}) {
  return <div data-testid={testId} className={`min-w-0 rounded-xl border px-3 py-2.5 ${fullMobile ? 'col-span-2 sm:col-span-1' : ''} ${emphasized ? 'border-primary/40 bg-primary/8' : 'border-subtle'}`}>
    <dt className="text-xs font-medium text-secondary-text">{label}</dt>
    <dd className="mt-1 overflow-x-auto whitespace-nowrap text-base font-semibold tabular-nums text-foreground sm:text-lg"><Value value={value} copy={copy} /></dd>
    {note ? <dd className="mt-1 text-xs leading-5 text-secondary-text">{note}</dd> : null}
  </div>;
}
