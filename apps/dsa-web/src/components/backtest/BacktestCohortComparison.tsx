import { useId, useState } from 'react';
import { Card } from '../common';
import { formatUiText, type UiLanguage } from '../../i18n/uiText';
import { BACKTEST_TEXT } from '../../locales/featureText';
import type { ActiveLongCohortPoint, PerformanceMetrics } from '../../types/backtest';

const BASE = 100;
const WIDTH = 600;
const HEIGHT = 132;
const INSET = 8;

function percent(value: number | null, showSign = true) {
  return value == null ? '—' : `${showSign && value > 0 ? '+' : ''}${value.toFixed(2)}%`;
}

function indexText(value: number | null) {
  return value == null ? '—' : new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(value);
}

function indexPath(points: ActiveLongCohortPoint[], field: 'strategyIndex' | 'holdIndex', y: (value: number) => number) {
  let drawing = true;
  let path = `M ${INSET} ${y(BASE)}`;
  for (const [index, point] of points.entries()) {
    const value = point[field];
    if (value == null) {
      drawing = false;
      continue;
    }
    const x = INSET + (index + 1) / points.length * (WIDTH - 2 * INSET);
    path += ` ${drawing ? 'L' : 'M'} ${x} ${y(value)}`;
    drawing = true;
  }
  return path;
}

function CohortChart({ points, label }: { points: ActiveLongCohortPoint[]; label: string }) {
  const values = [BASE, ...points.flatMap(point => [point.strategyIndex, point.holdIndex])]
    .filter((value): value is number => typeof value === 'number' && Number.isFinite(value));
  const lowest = Math.min(...values);
  const highest = Math.max(...values);
  const min = lowest === highest ? BASE - 1 : lowest;
  const max = lowest === highest ? BASE + 1 : highest;
  const y = (value: number) => INSET + (max - value) / (max - min) * (HEIGHT - 2 * INSET);
  return (
    <div className="my-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-2" data-testid="backtest-cohort-chart">
      <div aria-hidden="true" className="flex flex-col justify-between py-1 text-right text-xs tabular-nums text-secondary-text">
        <span>{indexText(max)}</span>
        <span>{indexText(min)}</span>
      </div>
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" role="img" aria-label={label} className="h-32 min-w-0 w-full">
        <line x1={INSET} x2={WIDTH - INSET} y1={y(BASE)} y2={y(BASE)} className="stroke-border" strokeWidth={1} vectorEffect="non-scaling-stroke" />
        <path d={indexPath(points, 'holdIndex', y)} data-cohort-series="hold" className="stroke-secondary-text" fill="none" strokeWidth={1.75} strokeDasharray="4 4" vectorEffect="non-scaling-stroke" />
        <path d={indexPath(points, 'strategyIndex', y)} data-cohort-series="strategy" className="stroke-primary" fill="none" strokeWidth={2} vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="col-start-2 flex justify-between text-xs tabular-nums text-secondary-text" aria-hidden="true">
        <span>{points[0]?.analysisDate}</span>
        {points.length > 1 ? <span>{points.at(-1)?.analysisDate}</span> : null}
      </div>
    </div>
  );
}

export function BacktestCohortComparison({ metrics, language }: { metrics: PerformanceMetrics; language: UiLanguage }) {
  const text = BACKTEST_TEXT[language];
  const [selectedDate, setSelectedDate] = useState('');
  const heading = useId();
  const cohort = metrics.diagnostics?.activeLongCohort;
  if (!cohort) return null;

  const selected = cohort.status === 'available'
    ? cohort.points.find(point => point.analysisDate === selectedDate) ?? cohort.points.at(-1)
    : undefined;

  return (
    <section aria-labelledby={heading} className="mb-3" data-testid="backtest-active-long-cohort">
      <Card variant="gradient" padding="md" className="min-w-0 space-y-2">
        <header className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <h2 id={heading} className="text-base font-semibold text-foreground">{text.cohortTitle}</h2>
          <span className="text-xs text-secondary-text">
            {metrics.code || text.allStocks} · {formatUiText(text.dayWindow, { days: metrics.evalWindowDays })}
          </span>
        </header>
        {cohort.status === 'unavailable' ? <p className="text-sm text-secondary-text">{text.cohortNarrow}</p> : <>
          <p className="text-xs leading-relaxed text-secondary-text">{text.cohortBasis}</p>
          {cohort.status === 'empty' ? <p className="text-sm text-secondary-text">{text.cohortEmpty}</p> : <>
            <dl className="grid grid-cols-2 gap-x-3 gap-y-2 text-sm sm:grid-cols-4">
              <div><dt className="text-primary">{text.cohortStrategy}</dt><dd className="font-mono">{percent(cohort.strategyReturnPct)}</dd></div>
              <div><dt className="text-secondary-text">{text.cohortHold}</dt><dd className="font-mono">{percent(cohort.holdReturnPct)}</dd></div>
              <div><dt className="text-secondary-text">{text.cohortDrawdown}</dt><dd className="font-mono">{percent(cohort.maxDrawdownPct, false)}</dd></div>
              <div><dt className="text-secondary-text">{text.cohortSharpe}</dt><dd className="font-mono">{cohort.sharpePerCohort?.toFixed(2) ?? '—'}</dd></div>
            </dl>
            {cohort.points.length > 0 ? <CohortChart points={cohort.points} label={text.cohortChart} /> : null}
            <p className="text-xs text-secondary-text">{formatUiText(text.cohortCoverage, { days: cohort.cohortCount, members: cohort.memberCount })}</p>
            {cohort.points.length < cohort.cohortCount ? (
              <p className="text-xs text-secondary-text">{formatUiText(text.cohortReduced, { shown: cohort.points.length, days: cohort.cohortCount })}</p>
            ) : null}
            {selected ? (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-secondary-text">
                <label className="flex items-center gap-2">
                  {text.cohortSelectDate}
                  <select value={selected.analysisDate} onChange={event => setSelectedDate(event.target.value)}
                    className="input-surface min-h-11 rounded-lg px-2 tabular-nums focus-visible:outline-2 focus-visible:outline-primary">
                    {cohort.points.map(point => <option key={point.analysisDate} value={point.analysisDate}>{point.analysisDate}</option>)}
                  </select>
                </label>
                <p aria-live="polite" className="flex flex-wrap gap-x-3">
                  <span>{formatUiText(text.cohortMembers, { count: selected.memberCount })}</span>
                  <span>{text.cohortStrategy} {percent(selected.strategyReturnPct)} · {text.cohortIndex} {indexText(selected.strategyIndex)}</span>
                  <span>{text.cohortHold} {percent(selected.holdReturnPct)} · {text.cohortIndex} {indexText(selected.holdIndex)}</span>
                </p>
              </div>
            ) : null}
          </>}
          {cohort.skippedCohortCount > 0 ? (
            <p className="text-xs text-secondary-text">{formatUiText(text.cohortSkipped, { days: cohort.skippedCohortCount })}</p>
          ) : null}
        </>}
      </Card>
    </section>
  );
}
