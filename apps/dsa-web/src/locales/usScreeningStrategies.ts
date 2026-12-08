import type { UiLanguage } from '../i18n/uiText';

const STRATEGIES = {
  us_momentum_liquidity: {
    zh: { title: '美股动量与流动性', description: '按最近收盘日的涨跌和美元成交额排序，观察当日活跃股。' },
    en: { title: 'U.S. Momentum & Liquidity', description: 'Ranks the latest completed session by price momentum and dollar trading volume to find active stocks.' },
  },
  us_momentum_6_1: {
    zh: { title: '6–1 月动量', description: '比较 126 到 21 个交易日前的收盘价，按区间涨幅排序，最低涨幅 0.01%。' },
    en: { title: '6–1 month momentum', description: 'Ranks gains from 126 to 21 sessions ago, with a minimum return of 0.01%.' },
  },
  us_near_52w_high: {
    zh: { title: '接近 52 周高点', description: '寻找收盘价距过去 252 个交易日最高价不超过 10% 的股票。' },
    en: { title: 'Near 52-week high', description: 'Finds stocks whose latest close is within 10% of their high over 252 sessions.' },
  },
  us_volume_breakout_20d: {
    zh: { title: '20 日放量突破', description: '收盘价至少高出此前 20 个交易日高点 0.01%，且成交量至少为此前 20 日均量的 1.5 倍。' },
    en: { title: '20-day volume breakout', description: 'Close at least 0.01% above the prior 20-session high, with at least 1.5× the prior 20-session average volume.' },
  },
  us_low_volatility_63d: {
    zh: { title: '63 日低波动', description: '寻找最近 63 个交易日年化波动率不高于 35% 的股票。' },
    en: { title: '63-day low volatility', description: 'Finds stocks with annualized volatility of 35% or less over the last 63 trading sessions.' },
  },
} as const;

export function getUsScreeningStrategy(language: UiLanguage, market: string | undefined, id: string | undefined) {
  return market === 'us' && id && Object.hasOwn(STRATEGIES, id) ? STRATEGIES[id as keyof typeof STRATEGIES][language] : undefined;
}
