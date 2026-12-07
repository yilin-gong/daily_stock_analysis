import type { StockTechnicalBar } from '../types/stockTechnicalChart';

type PriceVolumeBar = Pick<StockTechnicalBar, 'open' | 'high' | 'low' | 'close' | 'volume'>;

export interface PriceVolumeBin {
  priceLow: number;
  priceHigh: number;
  volume: number;
}

export interface PriceVolumeProfile {
  bins: PriceVolumeBin[];
  totalVolume: number;
  maxVolume: number;
  priceLow: number | null;
  priceHigh: number | null;
  validBarCount: number;
  totalBarCount: number;
}

const DEFAULT_BUCKET_COUNT = 20;
const MAX_BUCKET_COUNT = 100;

function validBar(bar: PriceVolumeBar): bar is PriceVolumeBar & { volume: number } {
  const { open, high, low, close, volume } = bar;
  return [open, high, low, close].every(Number.isFinite)
    && low > 0 && open >= low && close >= low && open <= high && close <= high
    && volume !== null && Number.isFinite(volume) && volume >= 0;
}

function bucketEdges(low: number, high: number, count: number): number[] {
  const edges = [low];
  for (let index = 1; index < count; index += 1) {
    const edge = low + (high - low) * (index / count);
    // Very close prices may round to the same representable boundary.
    if (edge > edges[edges.length - 1] && edge < high) edges.push(edge);
  }
  edges.push(high);
  return edges;
}

/** Estimate volume by price from the supplied visible candles only. */
export function buildPriceVolumeProfile(
  bars: readonly PriceVolumeBar[], bucketCount = DEFAULT_BUCKET_COUNT,
): PriceVolumeProfile {
  const eligible = bars.filter(validBar);
  const result: PriceVolumeProfile = {
    bins: [], totalVolume: 0, maxVolume: 0, priceLow: null, priceHigh: null,
    validBarCount: eligible.length, totalBarCount: bars.length,
  };
  if (!eligible.length) return result;

  let priceLow = eligible[0].low;
  let priceHigh = eligible[0].high;
  let volumeTotal = 0;
  for (const bar of eligible) {
    priceLow = Math.min(priceLow, bar.low);
    priceHigh = Math.max(priceHigh, bar.high);
    volumeTotal += bar.volume;
  }
  if (!Number.isFinite(volumeTotal) || volumeTotal === 0) return { ...result, priceLow, priceHigh };

  const count = Number.isSafeInteger(bucketCount) ? Math.min(MAX_BUCKET_COUNT, Math.max(1, bucketCount)) : DEFAULT_BUCKET_COUNT;
  const edges = bucketEdges(priceLow, priceHigh, count);
  const bins = edges.slice(1).map((priceHigh, index) => ({ priceLow: edges[index], priceHigh, volume: 0 }));

  for (const bar of eligible) {
    if (bar.volume === 0) continue;
    if (bar.high === bar.low) {
      // Bins are half-open, except that the last bin includes the top price.
      const index = bins.findIndex((bin) => bar.low < bin.priceHigh);
      bins[index < 0 ? bins.length - 1 : index].volume += bar.volume;
      continue;
    }

    let remaining = bar.volume;
    for (const bin of bins) {
      const overlap = Math.min(bar.high, bin.priceHigh) - Math.max(bar.low, bin.priceLow);
      if (overlap <= 0) continue;
      const allocation = bin.priceHigh >= bar.high ? remaining
        : Math.min(remaining, bar.volume * (overlap / (bar.high - bar.low)));
      bin.volume += allocation;
      remaining -= allocation;
    }
  }

  // Reconcile floating-point accumulation against the known input volume while
  // preserving empty price bands and keeping each allocation nonnegative.
  const lastAllocated = bins.reduce((last, bin, index) => bin.volume > 0 ? index : last, -1);
  let totalVolume = 0;
  let maxVolume = 0;
  for (const [index, bin] of bins.entries()) {
    const remaining = Math.max(0, volumeTotal - totalVolume);
    if (index === lastAllocated) bin.volume = remaining;
    else if (bin.volume > remaining) bin.volume = remaining;
    totalVolume += bin.volume;
    maxVolume = Math.max(maxVolume, bin.volume);
  }
  return { ...result, bins, totalVolume, maxVolume, priceLow, priceHigh };
}
