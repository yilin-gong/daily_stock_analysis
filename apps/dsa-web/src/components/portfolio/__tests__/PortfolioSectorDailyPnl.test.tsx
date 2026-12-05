import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PortfolioSectorDailyPnl as SectorDailyPnl } from '../../../types/portfolio';
import { PortfolioSectorDailyPnl } from '../PortfolioSectorDailyPnl';

const complete: SectorDailyPnl = {
  status: 'available',
  reason: null,
  market: 'us',
  currency: 'USD',
  sessionDate: '2026-12-04',
  referenceDate: '2026-12-03',
  priceSource: 'yfinance_daily_close',
  totalPnlBase: 60,
  positionCount: 2,
  pricedCount: 2,
  classifiedCount: 1,
  rows: [
    { sector: 'Technology', pnlBase: 100, positionCount: 1 },
    { sector: null, pnlBase: -40, positionCount: 1 },
  ],
  exclusions: { missingPrices: 0, missingFx: 0, staleFx: 0, unsupportedEvents: 0 },
};

describe('PortfolioSectorDailyPnl', () => {
  it('shows signed reconciled amounts, both exact trading dates, and the unknown sector contribution', () => {
    render(<PortfolioSectorDailyPnl data={complete} language="zh" />);

    const region = screen.getByRole('region', { name: '板块当日盈亏' });
    expect(within(region).getByTestId('portfolio-sector-daily-pnl-total')).toHaveTextContent('+USD 60.00');
    expect(within(region).getByRole('row', { name: /Technology/ })).toHaveTextContent('+USD 100.00');
    expect(within(region).getByRole('row', { name: /未知板块/ })).toHaveTextContent('-USD 40.00');
    expect(within(region).getByText('2026-12-04')).toHaveAttribute('datetime', '2026-12-04');
    expect(within(region).getByText('2026-12-03')).toHaveAttribute('datetime', '2026-12-03');
    expect(within(region).getByText('计入盈亏 2 / 2 笔持仓')).toBeInTheDocument();
    expect(within(region).getByText('其中 1 / 2 笔已归入板块')).toBeInTheDocument();
    expect(within(region).getByText(/常规交易时段收盘价。成交按账本日期归集，记在同日的盘后成交也计入/)).toBeInTheDocument();
    expect(within(region).getByText('收盘价来自 Yahoo Finance')).toBeInTheDocument();
  });

  it('names Alpaca SIP as the source for unadjusted historical closing prices in both languages', () => {
    const historical: SectorDailyPnl = { ...complete, priceSource: 'alpaca_daily_close' };
    const { rerender } = render(<PortfolioSectorDailyPnl data={historical} language="zh" />);
    expect(screen.getByText('收盘价来自 Alpaca SIP（未复权）')).toBeInTheDocument();

    rerender(<PortfolioSectorDailyPnl data={historical} language="en" />);
    expect(screen.getByText('Unadjusted closing prices from Alpaca SIP')).toBeInTheDocument();
    expect(screen.queryByText(/Yahoo Finance/)).not.toBeInTheDocument();
  });

  it('shows a partial total in the actual currency and explains excluded holdings', () => {
    const partial: SectorDailyPnl = {
      ...complete,
      status: 'partial',
      reason: 'incomplete_coverage',
      currency: 'CAD',
      positionCount: 5,
      exclusions: { missingPrices: 1, missingFx: 0, staleFx: 1, unsupportedEvents: 1 },
    };
    render(<PortfolioSectorDailyPnl data={partial} language="en" />);

    const region = screen.getByRole('region', { name: 'Sector daily P&L' });
    expect(within(region).getByText('Partial coverage')).toBeInTheDocument();
    expect(within(region).getByText('P&L for included positions')).toBeInTheDocument();
    expect(within(region).getByTestId('portfolio-sector-daily-pnl-total')).toHaveTextContent('+CAD 60.00');
    expect(within(region).getByText('Positions included in P&L: 2 of 5')).toBeInTheDocument();
    expect(within(region).getByText('Included positions with a known sector: 1 of 2')).toBeInTheDocument();
    expect(within(region).getByText('1 missing closing prices')).toBeInTheDocument();
    expect(within(region).getByText('1 with stale exchange rates')).toBeInTheDocument();
    expect(within(region).getByText('1 with unreconciled trades or corporate actions')).toBeInTheDocument();
    expect(within(region).getByText(/regular-session closes.*ledger date.*after-hours executions/)).toBeInTheDocument();
  });

  it('distinguishes an observed net zero from unavailable data and amounts that fail reconciliation', () => {
    const zeroRows = [complete.rows[0], { ...complete.rows[1], pnlBase: -100 }];
    const { rerender } = render(<PortfolioSectorDailyPnl data={{ ...complete, rows: zeroRows, totalPnlBase: 0 }} language="zh" />);
    expect(screen.getByTestId('portfolio-sector-daily-pnl-total')).toHaveTextContent(/^USD 0\.00$/);

    rerender(<PortfolioSectorDailyPnl data={{ ...complete, totalPnlBase: 0 }} language="zh" />);
    expect(screen.getByText('本次板块明细与合计无法核对，暂不显示盈亏。')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.queryByTestId('portfolio-sector-daily-pnl-total')).not.toBeInTheDocument();

    rerender(<PortfolioSectorDailyPnl data={{ ...complete, status: 'unavailable', reason: 'unsupported_market', rows: [], totalPnlBase: null }} language="zh" />);
    expect(screen.getByText('请选择仅含美股持仓的账户查看该数据。')).toBeInTheDocument();
    expect(screen.queryByTestId('portfolio-sector-daily-pnl-total')).not.toBeInTheDocument();
  });
});
