import { describe, expect, it } from 'vitest';
import { buildPriceVolumeProfile } from '../priceVolumeProfile';

const candle = (low: number, high: number, volume: number | null) => ({ low, high, open: low, close: high, volume });

describe('buildPriceVolumeProfile', () => {
  it('allocates each candle by overlap length and preserves the total known volume', () => {
    const profile = buildPriceVolumeProfile([candle(10, 14, 100), candle(10.5, 12, 90)], 4);

    expect(profile.bins).toEqual([
      { priceLow: 10, priceHigh: 11, volume: 55 },
      { priceLow: 11, priceHigh: 12, volume: 85 },
      { priceLow: 12, priceHigh: 13, volume: 25 },
      { priceLow: 13, priceHigh: 14, volume: 25 },
    ]);
    expect(profile).toMatchObject({ priceLow: 10, priceHigh: 14, totalVolume: 190, maxVolume: 85, validBarCount: 2, totalBarCount: 2 });
  });

  it('uses half-open bins for flat candles with a closed final price edge', () => {
    const justUnder = 11 - 2 ** -49;
    const bars = [candle(10, 10, 1), candle(justUnder, justUnder, 3), candle(11, 11, 4),
      candle(12, 12, 5), candle(10, 11, 6)];
    expect(buildPriceVolumeProfile(bars, 2).bins.map((bin) => bin.volume)).toEqual([10, 9]);
  });

  it('uses one bucket when all trades share one price', () => {
    const profile = buildPriceVolumeProfile([candle(10.25, 10.25, 70), candle(10.25, 10.25, 30)]);
    expect(profile.bins).toEqual([{ priceLow: 10.25, priceHigh: 10.25, volume: 100 }]);
    expect(profile.maxVolume).toBe(100);
  });

  it('counts genuine zeros but excludes missing volume and invalid OHLCV from coverage and ranges', () => {
    const profile = buildPriceVolumeProfile([
      candle(10, 11, 20), candle(11, 12, 0), candle(1, 2000, null),
      candle(2, 50, NaN), candle(2, 50, -2), candle(2, 50, Infinity),
      candle(0, 4, 50), candle(15, 3, 50), candle(2, Infinity, 50),
      { ...candle(1, 20, 50), open: -2 }, { ...candle(1, 20, 50), close: 21 },
    ], 2);

    expect(profile).toMatchObject({ totalVolume: 20, validBarCount: 2, totalBarCount: 11, priceLow: 10, priceHigh: 12 });
    expect(profile.bins.map((bin) => bin.volume)).toEqual([20, 0]);
    expect(buildPriceVolumeProfile([candle(7, 8, 0), candle(8, 9, null)]))
      .toMatchObject({ bins: [], totalVolume: 0, validBarCount: 1, totalBarCount: 2 });
    expect(buildPriceVolumeProfile([])).toMatchObject({ bins: [], priceLow: null, priceHigh: null, totalBarCount: 0 });
  });

  it('does not allocate into representationally collapsed bins for neighboring prices', () => {
    const low = 100;
    const high = 100 + 2 ** -46;
    const profile = buildPriceVolumeProfile([candle(low, high, 70)], 20);
    expect(profile.bins).toEqual([{ priceLow: low, priceHigh: high, volume: 70 }]);
  });

  it('conserves fractional overlap volume within numeric precision and measures the actual largest bucket', () => {
    const bars = [candle(4, 8.75, 775), candle(5, 7.31, 830.2), candle(7, 8, 0.011)];
    const profile = buildPriceVolumeProfile(bars, 17);
    const fromBins = profile.bins.reduce((total, bin) => total + bin.volume, 0);
    expect(fromBins).toBe(profile.totalVolume);
    expect(fromBins).toBeCloseTo(bars.reduce((total, bar) => total + (bar.volume ?? 0), 0), 10);
    expect(profile.maxVolume).toBe(Math.max(...profile.bins.map((bin) => bin.volume)));
    expect(profile.bins.every((bin) => bin.volume >= 0)).toBe(true);
  });

  it('rebuilds for each supplied selected range without incorporating later candles', () => {
    const displayBars = [candle(11, 12, 20), candle(12, 14, 40), candle(14, 900, 1_000_000)];
    const later = buildPriceVolumeProfile(displayBars, 3);
    const earlier = buildPriceVolumeProfile(displayBars.slice(0, 2), 3);
    expect(later.totalVolume).toBe(1_000_060);
    expect(earlier).toMatchObject({ priceLow: 11, priceHigh: 14, totalVolume: 60, totalBarCount: 2 });
    expect(earlier.bins.map((bin) => bin.volume)).toEqual([20, 20, 20]);
  });
});
