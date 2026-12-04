import { beforeEach, describe, expect, it, vi } from 'vitest';
import apiClient from '../index';
import { dataCapabilityApi } from '../dataCapability';

vi.mock('../index', () => ({
  default: { get: vi.fn() },
}));

describe('dataCapabilityApi', () => {
  beforeEach(() => vi.clearAllMocks());

  it('uses the canonical overview endpoint and maps exact dataset markets', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        as_of: '2026-08-29T09:30:00+08:00',
        providers: [{
          name: 'yfinance',
          label: 'YFinance',
          enabled: true,
          configured: true,
          status: 'ok',
          priority: 2,
          markets: ['CN', 'HK', 'US'],
          datasets: ['financial.snapshot'],
          dataset_markets: { 'financial.snapshot': ['HK', 'US'] },
          last_success: '2026-08-29T09:29:00+08:00',
          observed_markets: { US: '2026-08-29T09:29:00+08:00', hk: '2026-08-28T09:28:00+08:00', cn: 42 },
          warnings: [],
        }],
        datasets: [],
        priorities: [],
        warnings: [],
      },
    });

    const result = await dataCapabilityApi.getOverview();

    expect(apiClient.get).toHaveBeenCalledWith('/api/v1/data/overview');
    expect(result.providers[0].datasetMarkets).toEqual({ 'financial.snapshot': ['HK', 'US'] });
    expect(result.providers[0].lastSuccess).toBe('2026-08-29T09:29:00+08:00');
    expect(result.providers[0].observedMarkets).toEqual({
      us: '2026-08-29T09:29:00+08:00', hk: '2026-08-28T09:28:00+08:00',
    });
  });

  it('keeps routing and observed market evidence separate', async () => {
    vi.mocked(apiClient.get).mockResolvedValue({
      data: {
        as_of: '2026-08-29T09:30:00+08:00',
        providers: [],
        datasets: [
          {
            dataset: 'quote.realtime', status: 'partial', source: null,
            coverage: {
              markets: {
                US: {
                  status: 'ok', source: 'yfinance', fallback_from: ['longbridge'], warnings: [],
                  last_success: '2026-08-29T09:29:00+08:00', observed_source: 'longbridge',
                },
                cn: { status: 'unavailable', warnings: ['priority_empty'] },
              },
            },
          },
          {
            dataset: 'news.events', status: 'unknown', source: null,
            last_success: '2026-08-29T09:28:00+08:00',
            coverage: { observed_market: 'cn', observed_source: 'intelligence', configured_sources: ['intelligence', 'codex_web'] },
          },
        ],
        priorities: [],
        warnings: [],
      },
    });

    const { datasets } = await dataCapabilityApi.getOverview();
    expect(datasets[0].coverage?.markets?.us).toMatchObject({
      status: 'ok', source: 'yfinance', observedSource: 'longbridge',
      lastSuccess: '2026-08-29T09:29:00+08:00', fallbackFrom: ['longbridge'],
    });
    expect(datasets[0].coverage?.markets?.cn).toMatchObject({
      status: 'unavailable', source: null, lastSuccess: null, observedSource: null,
    });
    expect(datasets[1]).toMatchObject({
      observedSource: 'intelligence',
      lastSuccess: '2026-08-29T09:28:00+08:00',
      coverage: { observedMarket: 'cn', configuredSources: ['intelligence', 'codex_web'] },
    });
  });
});
