import type { UiLanguage } from '../i18n/uiText';

const PUBLIC_PROVIDER_DOMAINS = ['federalreserve.gov', 'bls.gov', 'bea.gov', 'house.gov', 'senate.gov', 'congress.gov', 'sec.gov', 'nasdaq.com', 'yahoo.com', 'finnhub.io', 'alphavantage.co'];
const SYMBOL_SOURCE = new Set(['issuer', 'issuer_ir', 'official_issuer']);

export function safeHomeEventSource(url?: string | null, provider?: string) {
  if (!url) return null;
  try {
    const link = new URL(url);
    if (link.protocol !== 'https:' || link.username || link.password || link.port) return null;
    const host = link.hostname.toLowerCase();
    const isKnown = PUBLIC_PROVIDER_DOMAINS.some((domain) => host === domain || host.endsWith(`.${domain}`));
    // The backend only assigns an issuer source to a verified company disclosure.
    if (isKnown || (provider && SYMBOL_SOURCE.has(provider) && /\.[a-z]{2,}$/i.test(host) && !/\.(local|internal|localhost|test|invalid|example)$/i.test(host))) {
      return link.href;
    }
  } catch {
    return null;
  }
  return null;
}

export function dateOnlyLabel(value: string, language: UiLanguage) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
  const day = new Date(`${value}T12:00:00Z`);
  if (!Number.isFinite(day.getTime()) || day.toISOString().slice(0, 10) !== value) return value;
  return new Intl.DateTimeFormat(language === 'zh' ? 'zh-CN' : 'en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }).format(day);
}
