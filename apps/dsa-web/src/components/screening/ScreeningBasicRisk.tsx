import { useId } from 'react';
import type { ScreeningBasicRisk, ScreeningBasicRiskLevel } from '../../api/screening';
import type { UiLanguage } from '../../i18n/uiText';
import { SCREENING_BASIC_RISK_TEXT } from '../../locales/screeningBasicRisk';

type RiskProps = { risk?: ScreeningBasicRisk | null; language: UiLanguage };
type DisplayStatus = ScreeningBasicRisk['status'] | 'unrecorded';

const TONES: Record<ScreeningBasicRiskLevel, string> = {
  low: 'bg-success/10 text-success',
  medium: 'bg-warning/10 text-warning',
  high: 'bg-danger/10 text-danger',
};

function riskDisplay(risk?: ScreeningBasicRisk | null): { status: DisplayStatus; level: ScreeningBasicRiskLevel | null } {
  const status = !risk ? 'unrecorded' : risk.status === 'evaluated' || risk.status === 'partial' ? risk.status : 'unavailable';
  const level = risk?.level;
  const hasRatedChecks = status === 'evaluated' || (status === 'partial' && Boolean(risk?.flags?.length));
  return { status, level: level && hasRatedChecks && Object.hasOwn(TONES, level) ? level : null };
}

function historicalRiskSource(risk: ScreeningBasicRisk | null | undefined, code: string): string | null {
  if (risk?.source !== 'yfinance_us_daily' || !risk.sourceUrl) return null;
  const normalized = code.trim().toUpperCase().replace(/\.US$/, '').replace('.', '-');
  try {
    const url = new URL(risk.sourceUrl);
    return url.protocol === 'https:' && url.host === 'finance.yahoo.com' && !url.username && !url.password
      && url.pathname.replace(/\/$/, '') === `/quote/${normalized}/history` ? url.href : null;
  } catch {
    return null;
  }
}

export function ScreeningBasicRiskBadge({ risk, language, className }: RiskProps & { className?: string }) {
  const copy = SCREENING_BASIC_RISK_TEXT[language];
  const { status, level } = riskDisplay(risk);
  const label = level ? copy.levels[level] : status === 'partial' ? copy.partial
    : status === 'unrecorded' ? copy.unrecorded : copy.unavailable;

  return (
    <span data-testid="screening-basic-risk-badge" data-risk-status={status}
      className={`inline-flex min-w-0 flex-wrap items-baseline gap-x-1 rounded-md px-1.5 py-1 text-xs font-semibold leading-tight ${level ? TONES[level] : 'bg-surface text-secondary-text'} ${className ?? ''}`}>
      {label}
      {level && status === 'partial' ? <span className="font-normal">· {copy.partial}</span> : null}
    </span>
  );
}

export function ScreeningBasicRiskDetails({ risk, language, code }: RiskProps & { code: string }) {
  const heading = useId();
  const copy = SCREENING_BASIC_RISK_TEXT[language];
  const { status } = riskDisplay(risk);
  const coverage = risk?.coverage;
  const knownCoverage = Number.isSafeInteger(coverage?.required) && Number.isSafeInteger(coverage?.measured)
    && coverage && coverage.measured >= 0 && coverage.measured <= coverage.required && coverage.required > 0;
  const session = risk?.sessionDate && /^\d{4}-\d{2}-\d{2}$/.test(risk.sessionDate) ? risk.sessionDate : null;
  const source = historicalRiskSource(risk, code);
  const number = new Intl.NumberFormat(language === 'en' ? 'en-US' : 'zh-CN', { maximumSignificantDigits: 5 });
  const measuredFlags = status === 'evaluated' || status === 'partial' ? risk?.flags : null;
  const flags = (measuredFlags ?? []).filter((flag) => Object.hasOwn(copy.factors, flag.code)
    && Number.isFinite(flag.value) && Number.isFinite(flag.threshold)
    && (flag.comparison === 'gte' || flag.comparison === 'lte') && (flag.unit === 'pct' || flag.unit === 'ratio'));
  const missing = (coverage?.missing ?? []).filter((factor) => Object.hasOwn(copy.factors, factor));
  const reason = status === 'partial' ? (flags.length ? copy.reasons.partial : copy.reasons.partialWithoutFlags)
    : status === 'evaluated' ? (!flags.length ? copy.reasons.evaluatedWithoutFlags : null) : copy.reasons[status];

  return (
    <section aria-labelledby={heading} data-testid="screening-basic-risk" data-risk-status={status}
      className="min-w-0 rounded-xl border border-border bg-card px-3 py-2.5">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h3 id={heading} className="text-sm font-semibold text-foreground">{copy.title}</h3>
        {knownCoverage ? <span className="text-xs tabular-nums text-secondary-text">{copy.coverage(coverage.measured, coverage.required)}</span> : null}
      </div>
      {flags.length ? (
        <ul className="mt-1 divide-y divide-border">
          {flags.map((flag) => {
            const unit = flag.unit === 'pct' ? '%' : '×';
            const period = flag.code === 'volume_spike' && risk?.period?.volumeBaselineSessions
              ? copy.volumePeriod(risk.period.volumeBaselineSessions)
              : flag.code === 'high_volatility' && risk?.period?.volatilitySessions
                ? copy.volatilityPeriod(risk.period.volatilitySessions) : null;
            return <li key={flag.code} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 py-1.5">
              <div>
                <p className="text-sm font-medium text-foreground">{copy.factors[flag.code]}</p>
                {period ? <p className="text-xs text-secondary-text">{period}</p> : null}
              </div>
              <dl className="flex flex-wrap items-baseline gap-x-3 text-xs tabular-nums text-secondary-text">
                <div className="flex gap-1"><dt>{copy.observed}</dt><dd className="font-semibold text-foreground">{number.format(flag.value)}{unit}</dd></div>
                <div className="flex gap-1"><dt>{copy.threshold}</dt><dd>{flag.comparison === 'gte' ? '≥' : '≤'} {number.format(flag.threshold)}{unit}</dd></div>
              </dl>
            </li>;
          })}
        </ul>
      ) : null}
      {reason ? <p className="mt-1 text-xs leading-5 text-secondary-text">{reason}</p> : null}
      {missing.length ? <p className="mt-1 text-xs leading-5 text-secondary-text">{copy.missing} · {missing.map((factor) => copy.factors[factor]).join(copy.separator)}</p> : null}
      {session || risk?.source === 'yfinance_us_daily' ? <div className="mt-1 flex flex-wrap items-baseline gap-x-3 text-xs text-secondary-text">
        {session ? <time dateTime={session}>{copy.session(session)}</time> : null}
        {source ? <a href={source} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center rounded-sm text-cyan underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-cyan">{copy.source}</a>
          : risk?.source === 'yfinance_us_daily' ? <span>{copy.source}</span> : null}
      </div> : null}
      <p className="mt-1 border-t border-border pt-1.5 text-xs leading-5 text-secondary-text">{copy.scope}</p>
    </section>
  );
}
