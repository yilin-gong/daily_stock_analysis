import { useEffect, useId, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { getParsedApiError } from '../../api/error';
import { screeningApi, type ScreeningRunChange, type ScreeningRunScorecard as Scorecard, type ScreeningScorecardWindow } from '../../api/screening';
import { SCORECARD_TEXT } from '../../locales/screeningScorecard';

const SCORECARD_FOLLOWUP_MS = 8000;
const HORIZONS = [5, 10] as const;
const CHANGE_TYPES = ['entered', 'exited', 'retained'] as const;
const LOCALES = { zh: 'zh-CN', en: 'en-US', ko: 'ko-KR' } as const;
type Language = keyof typeof LOCALES;
type Text = typeof SCORECARD_TEXT[Language];
type ReadState = {
  phase: 'loading' | 'ready' | 'refreshing' | 'error' | 'missing';
  data: Scorecard | null;
  scheduled: boolean;
};

function knownLabel<T extends Record<string, string>>(map: T, key?: string | null) {
  return key && Object.hasOwn(map, key) ? map[key] : null;
}

function finite(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function needsPrices(data: Scorecard) {
  return data.performance.windows.some(({ status }) => status === 'partial' || status === 'missing_prices');
}

function dateOnly(value: string | null | undefined) {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const date = new Date(`${value}T12:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value ? date : null;
}

function RankChange({ change, text }: { change: ScreeningRunChange; text: Text }) {
  const previous = finite(change.previousRank) ? text.rank(change.previousRank) : null;
  const current = finite(change.rank) ? text.rank(change.rank) : null;
  if (!previous && !current) return null;
  const movement = previous && current && finite(change.rankChange)
    ? change.rankChange === 0 ? text.rankSame : change.rankChange > 0 ? text.rankUp(change.rankChange) : text.rankDown(-change.rankChange)
    : null;
  return (
    <span className="text-xs tabular-nums text-secondary-text">
      {change.status === 'retained' && previous && current ? <>{previous} <span aria-hidden="true">→</span> {current}</> : current ?? previous}
      {movement && <> · {movement}</>}
    </span>
  );
}

function Comparison({ comparison, text, locale }: { comparison: Scorecard['comparison']; text: Text; locale: string }) {
  const hasComparison = comparison.status === 'ready' || comparison.status === 'partial';
  const reason = knownLabel(text.comparisonReasons, comparison.reason) ?? (!hasComparison ? text.comparisonReasons.no_comparable_run : null);
  const previousTime = Date.parse(comparison.previousRunCreatedAt ?? '');
  const previousTimeText = Number.isFinite(previousTime)
    ? new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'America/New_York' }).format(previousTime)
    : null;
  const points = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 });
  const delta = new Intl.NumberFormat(locale, { maximumFractionDigits: 2, signDisplay: 'exceptZero' });
  const summaries = CHANGE_TYPES.map((type) => ({ type, changes: comparison.changes.filter((change) => change.status === type) }));

  return (
    <div className="min-w-0 space-y-2">
      <h4 className="font-semibold text-foreground">{text.comparison}</h4>
      {hasComparison && previousTimeText && <p className="text-xs text-secondary-text">{comparison.status === 'ready' ? text.previous : text.previousUnverified} <time dateTime={comparison.previousRunCreatedAt ?? undefined}>{previousTimeText} ET</time></p>}
      {reason && <p className="text-xs leading-5 text-secondary-text">{reason}</p>}
      {hasComparison && (
        <>
          <dl className="grid grid-cols-3 gap-x-2 border-t border-border/65 pt-2 text-xs">
            {summaries.map(({ type, changes }) => (
              <div key={type} className="min-w-0">
                <dt className="text-secondary-text">{text[type]}</dt>
                <dd className="mt-0.5 font-semibold tabular-nums text-foreground">{changes.length}</dd>
                {type !== 'retained' && changes.length > 0 && (
                  <dd className="mt-0.5 break-words text-secondary-text">{changes.slice(0, 3).map(({ code }) => code).join(' · ')}{changes.length > 3 && ` +${changes.length - 3}`}</dd>
                )}
              </div>
            ))}
          </dl>
          {comparison.changes.length === 0 ? <p className="text-xs text-secondary-text">{text.noChanges}</p> : (
            <details className="text-xs">
              <summary className="min-h-11 cursor-pointer content-center text-cyan focus-visible:outline-2 focus-visible:outline-primary">{text.comparisonDetails}</summary>
              {comparison.selectionVariantEnabled && <p className="pb-2 text-secondary-text">{text.rotation}</p>}
              <ul className="divide-y divide-border/70 border-t border-border/70">
                {comparison.changes.map((change) => (
                  <li key={`${change.status}-${change.code}`} className="space-y-1 py-2">
                    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                      <strong className="text-foreground">{change.code}</strong>
                      {change.name && change.name !== change.code && <span className="min-w-0 break-words text-secondary-text">{change.name}</span>}
                      <span className="font-medium text-foreground">{text[change.status]}</span>
                      <RankChange change={change} text={text} />
                    </div>
                    {comparison.status === 'ready' && change.factorChanges.map(({ key, value, previousValue, change: difference }) => {
                      const label = knownLabel(text.factors, key);
                      return label && finite(value) && finite(previousValue) && finite(difference) && difference !== 0 ? (
                        <p key={key} className="break-words tabular-nums text-secondary-text">
                          {label} {points.format(previousValue)} <span aria-hidden="true">→</span> {points.format(value)} ({delta.format(difference)})
                        </p>
                      ) : null;
                    })}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </div>
  );
}

function WindowResult({ row, horizon, text, locale, benchmark }: {
  row?: ScreeningScorecardWindow;
  horizon: number;
  text: Text;
  locale: string;
  benchmark: string;
}) {
  const percent = new Intl.NumberFormat(locale, { style: 'percent', signDisplay: 'exceptZero', minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const percentPoints = new Intl.NumberFormat(locale, { signDisplay: 'exceptZero', minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const formatPercent = (value: number | null) => finite(value) ? percent.format(value / 100) : '—';
  const mature = row && row.status !== 'waiting_for_trading_days' && row.status !== 'unavailable';
  const basket = mature && row.pricedCount > 0 && row.pricedCount === row.totalCount ? row.equalWeightReturnPct : null;
  const spy = mature ? row.benchmarkReturnPct : null;
  const excess = finite(basket) && finite(spy) && finite(row?.excessReturnPct) ? row.excessReturnPct : null;
  const target = dateOnly(row?.targetDate);
  const dateLabel = target ? new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', timeZone: 'UTC' }).format(target) : null;
  const reason = knownLabel(text.windowReasons, row?.reason);
  const titleId = useId();

  return (
    <article className="min-w-0 space-y-1.5 rounded-lg border border-border/75 px-2.5 py-2" aria-labelledby={titleId} data-testid={`screening-return-${horizon}`}>
      <div className="flex flex-wrap justify-between gap-x-2">
        <h5 id={titleId} className="text-xs font-semibold text-foreground">{text.horizon(horizon)}</h5>
        <span className="text-xs text-secondary-text">{row?.reason === 'awaiting_daily_bars' ? text.awaitingDaily : knownLabel(text.status, row?.status) ?? text.status.unavailable}</span>
      </div>
      <dl className="grid grid-cols-3 gap-x-2 text-xs">
        {[
          { label: text.basket, value: formatPercent(basket) },
          { label: benchmark, value: formatPercent(spy) },
          { label: text.excess, value: excess !== null ? `${percentPoints.format(excess)} ${text.points}` : '—' },
        ].map(({ label, value }) => (
          <div key={label} className="min-w-0">
            <dt className="text-secondary-text">{label}</dt>
            <dd className="mt-0.5 break-words font-semibold tabular-nums text-foreground">{value}</dd>
          </div>
        ))}
      </dl>
      {row && <p className="flex flex-wrap gap-x-2 text-xs leading-5 text-secondary-text">
        <span>{text.sample(row.pricedCount, row.totalCount)}</span>
        {row.missingPriceCount > 0 && <span>{text.pricesMissing(row.missingPriceCount)}</span>}
        {dateLabel && <time dateTime={row.targetDate ?? undefined}>{text.date(dateLabel)}</time>}
      </p>}
      {reason && <p className="text-xs leading-5 text-secondary-text">{reason}</p>}
    </article>
  );
}

function ScorecardContent({ runId, language }: { runId: string; language: Language }) {
  const [requestVersion, setRequestVersion] = useState(0);
  const [state, setState] = useState<ReadState>({ phase: 'loading', data: null, scheduled: false });
  const id = useId();
  const text = SCORECARD_TEXT[language];
  const locale = LOCALES[language];

  useEffect(() => {
    const controller = new AbortController();
    let followup: number | undefined;
    const load = async (canFollow: boolean) => {
      try {
        const data = await screeningApi.getRunScorecard(runId, controller.signal);
        if (controller.signal.aborted) return;
        if (data?.runId !== runId || data.market !== 'us' || !Array.isArray(data.comparison?.changes) || !Array.isArray(data.performance?.windows)) {
          throw new Error('Scorecard identity or format does not match the selected run');
        }
        const scheduled = canFollow && data.performance.refreshPending === true && needsPrices(data);
        setState({ phase: 'ready', data, scheduled });
        if (scheduled) followup = window.setTimeout(() => void load(false), SCORECARD_FOLLOWUP_MS);
      } catch (error) {
        if (controller.signal.aborted) return;
        const missing = getParsedApiError(error).status === 404;
        setState((current) => ({ phase: missing ? 'missing' : 'error', data: missing ? null : current.data, scheduled: false }));
      }
    };
    void load(true);
    return () => { controller.abort(); window.clearTimeout(followup); };
  }, [runId, requestVersion]);

  const { data, phase, scheduled } = state;
  const busy = phase === 'loading' || phase === 'refreshing';
  const mayRefresh = !busy && !scheduled && (data ? data.performance.canRetry === true && needsPrices(data) : phase === 'error');
  const refresh = () => {
    setState((current) => ({ ...current, phase: current.data ? 'refreshing' : 'loading' }));
    setRequestVersion((value) => value + 1);
  };
  const baseline = dateOnly(data?.performance.baselineDate);
  const baselineLabel = baseline ? new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' }).format(baseline) : null;
  const performanceReason = knownLabel(text.performanceReasons, data?.performance.reason ?? data?.reason);
  const firstSession = data?.performance.windows.find(({ horizonDays }) => horizonDays === 1);
  const message = phase === 'error' ? (data ? text.refreshFailed : text.error)
    : phase === 'missing' ? text.missingRecord
      : phase === 'loading' ? text.loading
        : phase === 'refreshing' ? text.refreshing
          : data?.performance.refreshPending && needsPrices(data) ? text.pending : null;

  return (
    <section className="mb-5 min-w-0 rounded-xl border border-border/80 bg-surface/50 px-3 py-2.5 text-sm" aria-labelledby={id} aria-busy={busy} data-testid="screening-run-scorecard">
      <header className="flex min-h-10 flex-wrap items-center justify-between gap-x-2">
        <h3 id={id} className="font-semibold text-foreground">{text.title}</h3>
        {mayRefresh && <button className="inline-flex min-h-11 items-center gap-1.5 px-1.5 text-xs font-medium text-cyan focus-visible:outline-2 focus-visible:outline-primary" type="button" onClick={refresh}>
          <RefreshCw size={14} aria-hidden="true" />{text.refresh}
        </button>}
      </header>
      {message && <p role="status" className="mb-2 text-xs leading-5 text-secondary-text">{message}</p>}
      {data && (
        <>
          <div className="grid min-w-0 gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.65fr)]">
            <Comparison comparison={data.comparison} text={text} locale={locale} />
            <div className="min-w-0 space-y-2">
              <h4 className="font-semibold text-foreground">{text.performance}</h4>
              {baselineLabel && <p className="text-xs text-secondary-text">{text.baseline} <time dateTime={data.performance.baselineDate ?? undefined}>{baselineLabel}</time></p>}
              {performanceReason && <p className="text-xs leading-5 text-secondary-text">{performanceReason}</p>}
              <div className="grid gap-2 sm:grid-cols-2">
                {HORIZONS.map((horizon) => <WindowResult key={horizon} horizon={horizon} row={data.performance.windows.find(({ horizonDays }) => horizonDays === horizon)} benchmark={data.performance.benchmark} text={text} locale={locale} />)}
              </div>
              {firstSession && (
                <details className="text-xs text-secondary-text">
                  <summary className="min-h-11 cursor-pointer content-center focus-visible:outline-2 focus-visible:outline-primary">{text.firstSession}</summary>
                  <WindowResult horizon={1} row={firstSession} benchmark={data.performance.benchmark} text={text} locale={locale} />
                </details>
              )}
            </div>
          </div>
          <details className="mt-2 border-t border-border/65 text-xs text-secondary-text">
            <summary className="min-h-11 cursor-pointer content-center focus-visible:outline-2 focus-visible:outline-primary">{text.methodology}</summary>
            <p className="mb-1 leading-5">{text.methods}</p>
            <p className="mb-1 leading-5">{text.fullCohort}</p>
          </details>
        </>
      )}
    </section>
  );
}

export function ScreeningRunScorecard({ runId, language }: { runId: string; language: Language }) {
  return <ScorecardContent key={runId} runId={runId} language={language} />;
}
