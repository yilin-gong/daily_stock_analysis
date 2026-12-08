import type { MarketPhaseValue } from '../types/analysis';
import type {
  DecisionSignalHorizon,
  DecisionSignalItem,
  DecisionSignalMarket,
  DecisionSignalPlanQuality,
  DecisionSignalSourceType,
} from '../types/decisionSignals';
import type { UiTextKey } from '../i18n/uiText';

type Translator = (key: UiTextKey) => string;

const MARKET_LABEL_KEYS: Record<DecisionSignalMarket, UiTextKey> = {
  cn: 'decisionSignals.market.cn',
  hk: 'decisionSignals.market.hk',
  us: 'decisionSignals.market.us',
  jp: 'decisionSignals.market.jp',
  kr: 'decisionSignals.market.kr',
  tw: 'decisionSignals.market.tw',
};

const MARKET_PHASE_LABEL_KEYS: Record<MarketPhaseValue, UiTextKey> = {
  premarket: 'decisionSignals.marketPhase.premarket',
  intraday: 'decisionSignals.marketPhase.intraday',
  lunch_break: 'decisionSignals.marketPhase.lunch_break',
  closing_auction: 'decisionSignals.marketPhase.closing_auction',
  postmarket: 'decisionSignals.marketPhase.postmarket',
  non_trading: 'decisionSignals.marketPhase.non_trading',
  unknown: 'decisionSignals.marketPhase.unknown',
};

const HORIZON_LABEL_KEYS: Record<DecisionSignalHorizon, UiTextKey> = {
  intraday: 'decisionSignals.horizon.intraday',
  '1d': 'decisionSignals.horizon.1d',
  '3d': 'decisionSignals.horizon.3d',
  '5d': 'decisionSignals.horizon.5d',
  '10d': 'decisionSignals.horizon.10d',
  swing: 'decisionSignals.horizon.swing',
  long: 'decisionSignals.horizon.long',
};

const PLAN_QUALITY_LABEL_KEYS: Record<DecisionSignalPlanQuality, UiTextKey> = {
  complete: 'decisionSignals.planQuality.complete',
  partial: 'decisionSignals.planQuality.partial',
  minimal: 'decisionSignals.planQuality.minimal',
  unknown: 'decisionSignals.planQuality.unknown',
};

const SOURCE_TYPE_LABEL_KEYS: Record<DecisionSignalSourceType, UiTextKey> = {
  analysis: 'decisionSignals.sourceType.analysis',
  agent: 'decisionSignals.sourceType.agent',
  alert: 'decisionSignals.sourceType.alert',
  market_review: 'decisionSignals.sourceType.market_review',
  manual: 'decisionSignals.sourceType.manual',
};

const REVIEW_DIRECTION_LABEL_KEYS: Record<string, UiTextKey> = {
  up: 'decisionSignals.expected.up',
  down: 'decisionSignals.expected.down',
  not_down: 'decisionSignals.expected.not_down',
  not_up: 'decisionSignals.expected.not_up',
  flat: 'decisionSignals.expected.flat',
};

function translatedKnownValue<Value extends string>(
  value: Value | null | undefined,
  keys: Record<Value, UiTextKey>,
  t: Translator,
): string {
  if (!value || !Object.hasOwn(keys, value)) return '-';
  const key = keys[value];
  return key ? t(key) || '-' : '-';
}

export function getDecisionSignalMarketLabel(
  market: DecisionSignalMarket | null | undefined,
  t: Translator,
): string {
  return translatedKnownValue(market, MARKET_LABEL_KEYS, t);
}

export function getDecisionSignalMarketPhaseLabel(
  marketPhase: MarketPhaseValue | null | undefined,
  t: Translator,
): string {
  return translatedKnownValue(marketPhase, MARKET_PHASE_LABEL_KEYS, t);
}

export function getDecisionSignalHorizonLabel(
  horizon: DecisionSignalHorizon | null | undefined,
  t: Translator,
): string {
  return translatedKnownValue(horizon, HORIZON_LABEL_KEYS, t);
}

export function getDecisionSignalPlanQualityLabel(
  planQuality: DecisionSignalPlanQuality | null | undefined,
  t: Translator,
): string {
  return translatedKnownValue(planQuality, PLAN_QUALITY_LABEL_KEYS, t);
}

export function getDecisionSignalSourceTypeLabel(
  sourceType: DecisionSignalSourceType | null | undefined,
  t: Translator,
): string {
  return translatedKnownValue(sourceType, SOURCE_TYPE_LABEL_KEYS, t);
}

export function getDecisionSignalForecastSource(
  signal: Pick<DecisionSignalItem, 'sourceType' | 'sourceAgent' | 'metadata'>,
  t: Translator,
): string {
  const { sourceType, sourceAgent, metadata } = signal;
  const origin = metadata && typeof metadata === 'object' && 'decision_action_source' in metadata
    ? metadata.decision_action_source : null;
  const reportAi = origin === 'model_action' || origin === 'model_advice' || origin === 'position_advice';
  const label = sourceType === 'analysis' ? t(reportAi ? 'decisionSignals.aiReportAdvice' : 'decisionSignals.archiveReportAdvice')
    : getDecisionSignalSourceTypeLabel(sourceType, t);
  const agent = sourceAgent?.trim();
  return agent ? `${label} · ${agent}` : label;
}

export function getDecisionSignalRecordedHorizon(horizon: DecisionSignalHorizon | null | undefined, t: Translator): string {
  const label = getDecisionSignalHorizonLabel(horizon, t);
  return label === '-' ? t('decisionSignals.horizonUnknown') : label;
}

export function getDecisionSignalReviewDirection(direction: string | null | undefined, t: Translator): string {
  return translatedKnownValue(direction, REVIEW_DIRECTION_LABEL_KEYS, t);
}
