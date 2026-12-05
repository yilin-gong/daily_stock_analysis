import type { UiLanguage } from '../i18n/uiText';

const TIMEZONE_OFFSET_PATTERN = /(?:Z|[+-]\d{2}:?\d{2})$/i;
const DATE_TIME_WITHOUT_TIMEZONE_PATTERN = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/;

function makeTimeFormatters(locale: string) {
  const fields: Intl.DateTimeFormatOptions = {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  };
  return {
    axis: new Intl.DateTimeFormat(locale, fields),
    detail: new Intl.DateTimeFormat(locale, { ...fields, timeZoneName: 'short' }),
    date: new Intl.DateTimeFormat(locale, { year: 'numeric', month: '2-digit', day: '2-digit' }),
  };
}

const TIME_FORMATTERS = {
  zh: makeTimeFormatters('zh-CN'),
  en: makeTimeFormatters('en-US'),
};

export function parseDecisionSignalDate(value: string | null | undefined): Date | null {
  if (!value) return null;
  const trimmedValue = value.trim();
  if (!trimmedValue) return null;
  const normalizedValue = DATE_TIME_WITHOUT_TIMEZONE_PATTERN.test(trimmedValue) && !TIMEZONE_OFFSET_PATTERN.test(trimmedValue)
    ? `${trimmedValue}Z`
    : trimmedValue;
  const date = new Date(normalizedValue);
  return Number.isNaN(date.getTime()) ? null : date;
}
export function formatDecisionSignalTime(value: string | null | undefined, language: UiLanguage, showTimeZone = true): string {
  const date = parseDecisionSignalDate(value);
  if (!date) return '-';
  const { axis, detail } = TIME_FORMATTERS[language];
  return (showTimeZone ? detail : axis).format(date);
}

export function formatDecisionSignalDate(value: string | null | undefined, language: UiLanguage): string {
  const date = parseDecisionSignalDate(value);
  if (!date) return '-';
  const literalDate = value?.trim();
  return literalDate && /^\d{4}-\d{2}-\d{2}$/.test(literalDate)
    ? literalDate : TIME_FORMATTERS[language].date.format(date);
}
