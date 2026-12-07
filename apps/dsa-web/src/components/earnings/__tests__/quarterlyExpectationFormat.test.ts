import { describe, expect, it } from 'vitest';
import { formatEarningsSurprisePercent } from '../quarterlyExpectationFormat';

describe('formatEarningsSurprisePercent', () => {
  it.each([
    [2.849, '+2.8%'],
    [-16, '-16%'],
    [0, '0%'],
    [-0, '0%'],
    [0.010375, '+0.0104%'],
    [-0.0356379, '-0.0356%'],
    [0.000001235, '+1.24E-6%'],
    [-Number.MIN_VALUE, '-5E-324%'],
  ])('formats %s as %s', (value, formatted) => {
    expect(formatEarningsSurprisePercent(value, 'en-US')).toBe(formatted);
  });

  it('leaves missing and non-finite surprises undisplayed', () => {
    expect(formatEarningsSurprisePercent(null, 'zh-CN')).toBeNull();
    expect(formatEarningsSurprisePercent(Number.NaN, 'zh-CN')).toBeNull();
    expect(formatEarningsSurprisePercent(Number.POSITIVE_INFINITY, 'ko-KR')).toBeNull();
  });
});
