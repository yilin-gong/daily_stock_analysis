import { describe, expect, it, vi } from 'vitest';
import { recoverRouteChunk, RouteImportError } from '../routeChunkRecovery';

const origin = 'https://app.example.test';
const asset = `${origin}/assets/BacktestPage-Abc123_DE.js`;
const lazyFailure = new RouteImportError(new TypeError(`Failed to fetch dynamically imported module: ${asset}`));
const release = { revision: 'current', buildTime: '2026-12-04T20:00:00Z' };
const nextRelease = { schemaVersion: 1, revision: 'latest', buildTime: '2026-12-04T21:00:00Z' };

function mockTab() {
  const location = { origin, href: `${origin}/backtest?window=10#results`, reload: vi.fn() };
  const navigator = { onLine: true };
  const state = new Map<string, string>();
  const sessionStorage = {
    getItem: vi.fn((key: string) => state.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => { state.set(key, value); }),
  };
  const fetch = vi.fn<typeof globalThis.fetch>();
  return { location, navigator, sessionStorage, fetch };
}

const isSafe = () => true;

describe('stale route chunk recovery', () => {
  it('uses a known browser lazy error and a live revision probe, preserving the exact URL', async () => {
    const tab = mockTab();
    const safariError = new RouteImportError(new TypeError('Importing a module script failed.'));
    tab.fetch.mockResolvedValue(Response.json(nextRelease));

    await recoverRouteChunk(safariError, isSafe, tab, release);

    expect(tab.fetch).toHaveBeenCalledExactlyOnceWith('/build-info.json', expect.objectContaining({ cache: 'no-store', redirect: 'error' }));
    expect(tab.location.reload).toHaveBeenCalledTimes(1);
    expect(tab.location.href).toBe(`${origin}/backtest?window=10#results`);
  });

  it('accepts a verified missing hashed asset and records just one recovery across concurrent failures and routes', async () => {
    const tab = mockTab();
    tab.fetch.mockImplementation(async (_url, options) => (
      options?.method === 'HEAD'
        ? new Response(null, { status: 404 })
        : new Response('<html>old host</html>', { headers: { 'content-type': 'text/html' } })
    ));

    await Promise.all([recoverRouteChunk(lazyFailure, isSafe, tab, release), recoverRouteChunk(lazyFailure, isSafe, tab, release)]);
    expect(tab.fetch).toHaveBeenCalledWith(new URL(asset), expect.objectContaining({ method: 'HEAD', cache: 'no-store' }));
    expect(tab.location.reload).toHaveBeenCalledTimes(1);
    expect(tab.sessionStorage.setItem).toHaveBeenCalledTimes(1);

    tab.location.href = `${origin}/portfolio`;
    const probeCount = tab.fetch.mock.calls.length;
    await recoverRouteChunk(lazyFailure, isSafe, tab, release);
    expect(tab.fetch).toHaveBeenCalledTimes(probeCount);
    expect(tab.location.reload).toHaveBeenCalledTimes(1);
  });

  it.each([
    new Error(`Failed to fetch dynamically imported module: ${asset}`),
    new RouteImportError(new ReferenceError('broken component import')),
  ])('leaves runtime errors on the manual fallback without probing', async (error) => {
    const tab = mockTab();
    await recoverRouteChunk(error, isSafe, tab, release);
    expect(tab.fetch).not.toHaveBeenCalled();
    expect(tab.location.reload).not.toHaveBeenCalled();
  });

  it('does not reload with the current release and a failed asset probe', async () => {
    const tab = mockTab();
    tab.fetch.mockImplementation(async (_url, options) => (
      options?.method === 'HEAD'
        ? new Response(null, { status: 503 })
        : Response.json({ schemaVersion: 1, ...release })
    ));

    await recoverRouteChunk(lazyFailure, isSafe, tab, release);
    expect(tab.sessionStorage.setItem).not.toHaveBeenCalled();
    expect(tab.location.reload).not.toHaveBeenCalled();
  });

  it('does not probe assets on other origins or arbitrary same-origin paths', async () => {
    const tab = mockTab();
    tab.fetch.mockImplementation(async () => Response.json({ schemaVersion: 1, ...release }));

    for (const url of ['https://other.example.test/assets/Route-Abc123_DE.js', `${origin}/api/v1/setup`]) {
      await recoverRouteChunk(new RouteImportError(new TypeError(`Failed to fetch dynamically imported module: ${url}`)), isSafe, tab, release);
    }

    expect(tab.fetch.mock.calls.map(([url]) => url)).toEqual(['/build-info.json', '/build-info.json']);
    expect(tab.location.reload).not.toHaveBeenCalled();
  });

  it('leaves manual reload available when offline or unable to record a recovery', async () => {
    const tab = mockTab();
    tab.navigator.onLine = false;
    await recoverRouteChunk(lazyFailure, isSafe, tab, release);
    expect(tab.fetch).not.toHaveBeenCalled();

    tab.navigator.onLine = true;
    tab.fetch.mockImplementation(async () => Response.json(nextRelease));
    tab.sessionStorage.setItem.mockImplementation(() => { throw new Error('Storage disallowed'); });
    await recoverRouteChunk(lazyFailure, isSafe, tab, release);
    expect(tab.location.reload).not.toHaveBeenCalled();
  });

  it.each(['navigate', 'write', 'offline'])('rechecks reload safety after a successful probe (%s)', async (change) => {
    const tab = mockTab();
    let canReload = true;
    tab.fetch.mockImplementation(async () => {
      if (change === 'navigate') tab.location.href = `${origin}/backtest?window=10#another-section`;
      if (change === 'write') canReload = false;
      if (change === 'offline') tab.navigator.onLine = false;
      return Response.json(nextRelease);
    });

    await recoverRouteChunk(lazyFailure, () => canReload, tab, release);
    expect(tab.sessionStorage.setItem).not.toHaveBeenCalled();
    expect(tab.location.reload).not.toHaveBeenCalled();
  });
});
