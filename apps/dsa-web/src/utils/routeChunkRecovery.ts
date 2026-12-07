import { WEB_BUILD_INFO } from './constants';

const ROUTE_ASSET_LOAD_ERROR = /^(?:Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|Unable to preload CSS for)(?=[\s:.]|$)/i;
const VITE_ROUTE_ASSET = /^\/assets\/[\w.-]+-[\w-]{8,}\.(?:js|mjs|css)$/i;
const PROBE_TIMEOUT_MS = 2500;

export class RouteImportError extends Error {
  constructor(cause: unknown) {
    super('Route module failed to load', { cause });
  }
}

type Release = Pick<typeof WEB_BUILD_INFO, 'revision' | 'buildTime'>;

type RecoveryBrowser = {
  location: Pick<Location, 'href' | 'origin' | 'reload'>;
  navigator: Pick<Navigator, 'onLine'>;
  sessionStorage: Pick<Storage, 'getItem' | 'setItem'>;
  fetch: typeof fetch;
};

function getFailedAsset(message: string, origin: string): URL | null {
  const source = message.match(/(?:https?:\/\/|\/assets\/)[^\s'"<>]+/i)?.[0];
  if (!source) return null;
  try {
    const url = new URL(source, origin);
    return url.origin === origin && VITE_ROUTE_ASSET.test(url.pathname) ? url : null;
  } catch {
    return null;
  }
}

async function hasDifferentRelease(browser: RecoveryBrowser, release: Release, options: RequestInit) {
  const response = await browser.fetch('/build-info.json', options);
  if (!response.ok || !response.headers.get('content-type')?.startsWith('application/json')) {
    return false;
  }
  const latest = await response.json();
  if (
    latest?.schemaVersion !== 1
    || typeof latest.revision !== 'string'
    || !latest.revision.trim()
    || typeof latest.buildTime !== 'string'
    || !Number.isFinite(Date.parse(latest.buildTime))
  ) {
    return false;
  }
  return latest.revision !== release.revision || Date.parse(latest.buildTime) !== Date.parse(release.buildTime);
}

/** Reload once if a route could not fetch a verified stale or missing build asset. */
export async function recoverRouteChunk(
  error: unknown,
  canReload: () => boolean,
  browser: RecoveryBrowser = window,
  release: Release = WEB_BUILD_INFO,
): Promise<void> {
  if (
    !(error instanceof RouteImportError)
    || !(error.cause instanceof Error)
    || !ROUTE_ASSET_LOAD_ERROR.test(error.cause.message)
    || !Number.isFinite(Date.parse(release.buildTime))
    || !browser.navigator.onLine
    || !canReload()
  ) {
    return;
  }

  const { href, origin } = browser.location;
  const attempt = `dsa.route-chunk-reload:${release.revision}:${release.buildTime}`;
  try {
    if (browser.sessionStorage.getItem(attempt)) return;

    const asset = getFailedAsset(error.cause.message, origin);
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS);
    const options: RequestInit = { cache: 'no-store', redirect: 'error', signal: controller.signal };

    const proofs = [hasDifferentRelease(browser, release, options)];
    if (asset) {
      proofs.push(browser.fetch(asset, { ...options, method: 'HEAD' })
        .then(({ status }) => status === 404 || status === 410));
    }
    // Resolve on the first positive proof. A failed or blocked probe never authorizes a reload.
    const verified = await Promise.any(proofs.map(async (proof) => {
      if (!await proof) throw new Error('No stale route asset proof');
      return true;
    })).catch(() => false).finally(() => {
      clearTimeout(timeout);
      controller.abort();
    });

    if (!verified || href !== browser.location.href || !browser.navigator.onLine || !canReload()) return;
    if (browser.sessionStorage.getItem(attempt)) return;
    browser.sessionStorage.setItem(attempt, '1');
    browser.location.reload();
  } catch {
    // Offline fetches and unavailable session storage leave the manual fallback visible.
  }
}
