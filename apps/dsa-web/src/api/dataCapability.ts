import type {
  DataCapabilityOverview,
  DataDatasetQuality,
  DataDatasetStatus,
  DataPriorityView,
  DataProviderCapability,
} from '../types/dataCapability';
import apiClient from './index';

type RawOverview = {
  as_of: string;
  providers: Array<Record<string, unknown>>;
  datasets: Array<Record<string, unknown>>;
  priorities: Array<Record<string, unknown>>;
  warnings: string[];
};

const strings = (value: unknown): string[] => (
  Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
);
const asRecord = (value: unknown): Record<string, unknown> | null => (
  value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
);
const stringOrNull = (value: unknown) => typeof value === 'string' && value.trim() ? value : null;
const providerStatuses = new Set(['ok', 'partial', 'unconfigured', 'unavailable', 'unknown']);
const datasetStatuses = new Set([...providerStatuses, 'degraded', 'stale']);

function mapProvider(raw: Record<string, unknown>): DataProviderCapability {
  return {
    name: String(raw.name ?? ''),
    label: String(raw.label ?? ''),
    enabled: Boolean(raw.enabled),
    configured: Boolean(raw.configured),
    status: providerStatuses.has(String(raw.status)) ? raw.status as DataProviderCapability['status'] : 'unknown',
    priority: raw.priority == null ? null : Number(raw.priority),
    markets: strings(raw.markets),
    datasets: strings(raw.datasets),
    datasetMarkets: Object.fromEntries(Object.entries(asRecord(raw.dataset_markets) ?? {})
      .map(([dataset, markets]) => [dataset, strings(markets)])),
    warnings: strings(raw.warnings),
    lastSuccess: stringOrNull(raw.last_success),
    observedMarkets: Object.fromEntries(Object.entries(asRecord(raw.observed_markets) ?? {}).flatMap(([market, value]) => {
      const timestamp = stringOrNull(value);
      return timestamp ? [[market.trim().toLowerCase(), timestamp]] : [];
    })),
    lastError: raw.last_error == null ? null : String(raw.last_error),
    cooldown: raw.cooldown == null ? null : Boolean(raw.cooldown),
  };
}

function mapDatasetStatus(raw: Record<string, unknown>): DataDatasetStatus {
  return {
    status: datasetStatuses.has(String(raw.status)) ? raw.status as DataDatasetStatus['status'] : 'unknown',
    source: stringOrNull(raw.source),
    observedSource: stringOrNull(raw.observed_source),
    stale: typeof raw.stale === 'boolean' ? raw.stale : null,
    lastSuccess: stringOrNull(raw.last_success),
    lastError: stringOrNull(raw.last_error),
    fallbackFrom: strings(raw.fallback_from),
    warnings: strings(raw.warnings),
  };
}

function mapDataset(raw: Record<string, unknown>): DataDatasetQuality {
  const coverage = asRecord(raw.coverage);
  const status = mapDatasetStatus(raw);
  const marketEntries = Object.entries(asRecord(coverage?.markets) ?? {});
  const markets = Object.fromEntries(marketEntries.flatMap(([market, value]) => {
    const record = asRecord(value);
    return record ? [[market.toLowerCase(), mapDatasetStatus(record)]] : [];
  }));
  return {
    ...status,
    dataset: String(raw.dataset ?? ''),
    observedSource: status.observedSource ?? stringOrNull(coverage?.observed_source),
    coverage: coverage ? {
      ...coverage,
      markets,
      observedMarket: stringOrNull(coverage.observed_market),
      configuredSources: strings(coverage.configured_sources),
    } : null,
  };
}

function mapPriority(raw: Record<string, unknown>): DataPriorityView {
  return {
    scenario: String(raw.scenario ?? ''),
    providers: strings(raw.providers),
    source: String(raw.source ?? ''),
    warnings: strings(raw.warnings),
  };
}

export const dataCapabilityApi = {
  async getOverview(): Promise<DataCapabilityOverview> {
    const response = await apiClient.get<RawOverview>('/api/v1/data/overview');
    return {
      asOf: response.data.as_of,
      providers: response.data.providers.map(mapProvider),
      datasets: response.data.datasets.map(mapDataset),
      priorities: response.data.priorities.map(mapPriority),
      warnings: strings(response.data.warnings),
    };
  },
};
