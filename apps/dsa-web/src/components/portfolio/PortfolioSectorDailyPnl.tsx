import { useId } from 'react';
import { formatUiText } from '../../i18n/uiText';
import type { PortfolioSectorDailyPnl as SectorDailyPnl } from '../../types/portfolio';
import { formatMoney } from '../../utils/portfolioFormat';
import { Badge, Card } from '../common';

const TEXT = {
  zh: {
    title: '板块当日盈亏',
    session: '美股已结束交易日',
    reference: '上一交易日',
    method: '价格取常规交易时段收盘价。成交按账本日期归集，记在同日的盘后成交也计入。盈亏包含交易费用与可核对的分红，剔除入金和出金。',
    priceSources: {
      yfinance_daily_close: '收盘价来自 Yahoo Finance',
      alpaca_daily_close: '收盘价来自 Alpaca SIP（未复权）',
    },
    total: '当日盈亏合计',
    coveredTotal: '已计入持仓的盈亏合计',
    partial: '部分覆盖',
    pending: '行情或板块分类待更新',
    unavailable: '暂无可用盈亏',
    priced: '计入盈亏 {count} / {total} 笔持仓',
    classified: '其中 {count} / {total} 笔已归入板块',
    positionUnit: '同一标的按账户和记账币种分别计数，已全部卖出的持仓也可能计入。',
    unknown: '未知板块',
    sector: '板块',
    positions: '持仓数',
    contribution: '盈亏贡献',
    incomplete: '部分持仓缺少可用数据，合计仅包含已计入的持仓。',
    inconsistent: '本次板块明细与合计无法核对，暂不显示盈亏。',
    reasons: {
      no_positions: '该交易日没有持仓或相关交易。',
      unsupported_market: '请选择仅含美股持仓的账户查看该数据。',
      market_calendar_unavailable: '暂时无法确认美股交易日。',
      missing_prices: '缺少计算所需的收盘价。',
      missing_fx: '缺少计算所需的汇率。',
      stale_fx: '适用汇率已过期。',
      unsupported_events: '部分交易或公司行动暂时无法核对。',
      incomplete_coverage: '没有持仓具备完整的计算数据。',
    },
    exclusions: {
      missingPrices: '缺少收盘价 {count} 笔',
      missingFx: '缺少汇率 {count} 笔',
      staleFx: '汇率过期 {count} 笔',
      unsupportedEvents: '交易或公司行动无法核对 {count} 笔',
    },
  },
  en: {
    title: 'Sector daily P&L',
    session: 'Completed US session',
    reference: 'Previous session',
    method: 'Prices use regular-session closes. Trades are grouped by their ledger date, including after-hours executions recorded on the same date. P&L includes fees and verifiable dividends and excludes deposits and withdrawals.',
    priceSources: {
      yfinance_daily_close: 'Closing prices from Yahoo Finance',
      alpaca_daily_close: 'Unadjusted closing prices from Alpaca SIP',
    },
    total: 'Total daily P&L',
    coveredTotal: 'P&L for included positions',
    partial: 'Partial coverage',
    pending: 'Prices or sector classifications pending',
    unavailable: 'Daily P&L unavailable',
    priced: 'Positions included in P&L: {count} of {total}',
    classified: 'Included positions with a known sector: {count} of {total}',
    positionUnit: 'Holdings are counted separately by account and ledger currency. Positions sold in full may be included.',
    unknown: 'Unknown sector',
    sector: 'Sector',
    positions: 'Positions',
    contribution: 'P&L contribution',
    incomplete: 'Some positions lack usable data. The total covers only the included positions.',
    inconsistent: 'Sector contributions could not be reconciled with the total. Daily P&L is unavailable.',
    reasons: {
      no_positions: 'There were no holdings or related trades for this session.',
      unsupported_market: 'Select an account with US holdings only to see this data.',
      market_calendar_unavailable: 'The US trading session could not be confirmed.',
      missing_prices: 'Required closing prices are missing.',
      missing_fx: 'Required exchange rates are missing.',
      stale_fx: 'Applicable exchange rates are stale.',
      unsupported_events: 'Some trades or corporate actions could not be reconciled.',
      incomplete_coverage: 'No position had complete inputs for calculation.',
    },
    exclusions: {
      missingPrices: '{count} missing closing prices',
      missingFx: '{count} missing exchange rates',
      staleFx: '{count} with stale exchange rates',
      unsupportedEvents: '{count} with unreconciled trades or corporate actions',
    },
  },
};

function isCount(value: number): boolean {
  return Number.isSafeInteger(value) && value >= 0;
}

function isSessionDate(value: string | null): value is string {
  return typeof value === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(value);
}

function moneyInCents(value: number): number {
  return Math.round(value * 100);
}

function hasReconciledPnl(data: SectorDailyPnl): boolean {
  if (data.totalPnlBase == null || !Number.isFinite(data.totalPnlBase)
    || !isCount(data.positionCount) || !isCount(data.pricedCount) || !isCount(data.classifiedCount)
    || data.pricedCount === 0 || data.pricedCount > data.positionCount || data.classifiedCount > data.pricedCount
    || (data.status === 'available') !== (data.pricedCount === data.positionCount)
    || !/^[A-Z]{3}$/.test(data.currency)
    || !isSessionDate(data.sessionDate) || !isSessionDate(data.referenceDate) || data.referenceDate >= data.sessionDate
    || data.rows.some((row) => !Number.isFinite(row.pnlBase) || !isCount(row.positionCount) || row.positionCount === 0)) {
    return false;
  }

  const includedCount = data.rows.reduce((sum, row) => sum + row.positionCount, 0);
  const knownSectorCount = data.rows.reduce((sum, row) => sum + (row.sector === null ? 0 : row.positionCount), 0);
  const amountCents = data.rows.reduce((sum, row) => sum + moneyInCents(row.pnlBase), 0);
  return includedCount === data.pricedCount && knownSectorCount === data.classifiedCount
    && amountCents === moneyInCents(data.totalPnlBase);
}

function signedAmount(value: number, currency: string): string {
  const cents = moneyInCents(value);
  return `${cents > 0 ? '+' : cents < 0 ? '-' : ''}${formatMoney(Math.abs(cents) / 100, currency)}`;
}

function pnlTone(value: number): string {
  const cents = moneyInCents(value);
  return cents > 0 ? 'text-success' : cents < 0 ? 'text-danger' : 'text-foreground';
}

export function PortfolioSectorDailyPnl({ data, language }: { data: SectorDailyPnl; language: 'zh' | 'en' }) {
  const titleId = useId();
  const text = TEXT[language];
  const partial = data.status === 'partial';
  const hasPnl = (data.status === 'available' || partial) && hasReconciledPnl(data);
  const showsSession = isSessionDate(data.sessionDate) && isSessionDate(data.referenceDate)
    && data.referenceDate < data.sessionDate;
  const exclusions = (Object.keys(text.exclusions) as Array<keyof SectorDailyPnl['exclusions']>)
    .filter((key) => data.exclusions[key] > 0);
  const reason = data.reason == null ? null : text.reasons[data.reason];

  return (
    <section aria-labelledby={titleId} data-testid="portfolio-sector-daily-pnl">
      <Card padding="md">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id={titleId} className="text-sm font-semibold text-foreground">{text.title}</h2>
          <div className="flex flex-wrap gap-2">
            {partial && hasPnl ? <Badge variant="warning">{text.partial}</Badge> : null}
            {data.refreshPending ? <Badge variant="default">{text.pending}</Badge> : null}
          </div>
        </div>
        {showsSession ? (
          <p className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-secondary">
            <span>{text.session} <time dateTime={data.sessionDate ?? undefined}>{data.sessionDate}</time></span>
            <span>{text.reference} <time dateTime={data.referenceDate ?? undefined}>{data.referenceDate}</time></span>
          </p>
        ) : null}
        {hasPnl && data.totalPnlBase != null ? (
          <div className="mt-4 grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
            <div className="space-y-2">
              <p className="text-xs text-secondary">{partial ? text.coveredTotal : text.total}</p>
              <p data-testid="portfolio-sector-daily-pnl-total" className={`break-words text-xl font-semibold tabular-nums ${pnlTone(data.totalPnlBase)}`}>
                {signedAmount(data.totalPnlBase, data.currency)}
              </p>
              <p className="text-xs text-secondary">{formatUiText(text.priced, { count: data.pricedCount, total: data.positionCount })}</p>
              <p className="text-xs text-secondary">{formatUiText(text.classified, { count: data.classifiedCount, total: data.pricedCount })}</p>
              {partial && exclusions.length === 0 ? <p className="text-xs text-warning">{text.incomplete}</p> : null}
            </div>
            <table className="w-full table-fixed text-sm" aria-labelledby={titleId}>
              <thead className="text-xs text-secondary">
                <tr>
                  <th scope="col" className="pb-2 text-left font-medium">{text.sector}</th>
                  <th scope="col" className="w-[23%] px-2 pb-2 text-center font-medium">{text.positions}</th>
                  <th scope="col" className="w-[35%] pb-2 text-right font-medium">{text.contribution}</th>
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row) => (
                  <tr key={row.sector ?? 'unknown-sector'} className="border-t border-border">
                    <th scope="row" className="break-words py-2 text-left font-medium text-foreground">{row.sector ?? text.unknown}</th>
                    <td className="px-2 py-2 text-center tabular-nums text-secondary">{row.positionCount}</td>
                    <td className={`break-words py-2 text-right font-medium tabular-nums ${pnlTone(row.pnlBase)}`}>
                      {signedAmount(row.pnlBase, data.currency)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="mt-4 text-sm text-secondary">
            {data.status === 'unavailable' ? reason ?? text.unavailable : text.inconsistent}
          </p>
        )}
        {exclusions.length > 0 ? (
          <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-warning">
            {exclusions.map((key) => (
              <li key={key}>{formatUiText(text.exclusions[key], { count: data.exclusions[key] })}</li>
            ))}
          </ul>
        ) : null}
        {showsSession ? (
          <div className="mt-4 space-y-1 text-xs text-secondary">
            <p>{text.method}</p>
            {data.priceSource ? <p>{text.priceSources[data.priceSource]}</p> : null}
            {hasPnl ? <p>{text.positionUnit}</p> : null}
          </div>
        ) : null}
      </Card>
    </section>
  );
}
