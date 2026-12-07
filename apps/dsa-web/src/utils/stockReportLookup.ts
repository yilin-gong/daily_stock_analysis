import { validateStockCode } from './validation';

/** Preserve exchange and index qualifiers for the server's history identity resolver. */
export function stockReportLookupCode(value: string | null): string | null {
  if (!value) return null;
  const { valid, normalized } = validateStockCode(value.normalize('NFKC'));
  return valid || /^(?:[A-Z]{1,5}-[A-Z](?:\.US)?|[A-Z]{1,5}\.[A-Z]\.US|\^[A-Z0-9]{1,15}|\d{4,6}\.TWO?)$/.test(normalized)
    ? normalized : null;
}
