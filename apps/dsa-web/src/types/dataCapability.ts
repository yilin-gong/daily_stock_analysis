export type ProviderCapabilityStatus = 'ok' | 'partial' | 'unconfigured' | 'unavailable' | 'unknown';

export type DatasetQualityStatus =
  | 'ok'
  | 'degraded'
  | 'partial'
  | 'unconfigured'
  | 'unavailable'
  | 'unknown'
  | 'stale';

export type DataProviderCapability = {
  name: string;
  label: string;
  enabled: boolean;
  configured: boolean;
  status: ProviderCapabilityStatus;
  priority?: number | null;
  markets: string[];
  datasets: string[];
  datasetMarkets: Record<string, string[]>;
  warnings: string[];
  lastSuccess?: string | null;
  observedMarkets?: Record<string, string>;
  lastError?: string | null;
  cooldown?: boolean | null;
};

export type DataDatasetStatus = {
  status: DatasetQualityStatus;
  /** Source selected by routing, without assuming a successful fetch. */
  source?: string | null;
  observedSource?: string | null;
  stale?: boolean | null;
  lastSuccess?: string | null;
  lastError?: string | null;
  fallbackFrom: string[];
  warnings: string[];
};

export type DataDatasetQuality = DataDatasetStatus & {
  dataset: string;
  coverage?: (Record<string, unknown> & {
    markets?: Record<string, DataDatasetStatus>;
    observedMarket?: string | null;
    configuredSources?: string[];
  }) | null;
};

export type DataPriorityView = {
  scenario: string;
  providers: string[];
  source: string;
  warnings: string[];
};

export type DataCapabilityOverview = {
  asOf: string;
  providers: DataProviderCapability[];
  datasets: DataDatasetQuality[];
  priorities: DataPriorityView[];
  warnings: string[];
};
