import type { EarningsFiling, EarningsMetric, EarningsQuarter } from '../../api/stockEarnings';

export function safeSource(url: string | null | undefined, sec = false): string | null {
  try {
    const link = new URL(url ?? '');
    if (link.protocol !== 'https:' || link.username || link.password || link.port) return null;
    if (sec && link.hostname !== 'www.sec.gov' && link.hostname !== 'sec.gov') return null;
    return link.href;
  } catch {
    return null;
  }
}

export function disclosureUrl(filing: EarningsFiling) {
  const kind = filing.sourceKind ?? 'sec_filing';
  if (kind === 'issuer_release') return safeSource(filing.url);
  return kind === 'sec_filing' ? safeSource(filing.url, true) : null;
}

export function reportedMetricSources(quarter: EarningsQuarter, metric: EarningsMetric) {
  const filings = quarter.metricFilings?.[metric] ?? [quarter.filing];
  return new Map(filings.flatMap((source) => {
    const url = disclosureUrl(source);
    return url ? [[url, source.sourceLabel || source.form] as const] : [];
  }));
}
