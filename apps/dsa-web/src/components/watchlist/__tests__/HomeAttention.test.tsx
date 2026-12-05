import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { homeAttentionApi, type HomeAttentionEvent, type HomeAttentionSnapshot, type HomeEventCoverage, type HomeKeyDateEvent } from '../../../api/homeAttention';
import { toCamelCase } from '../../../api/utils';
import { useHomeAttention } from '../../../hooks/useHomeAttention';
import { HomeAttention } from '../HomeAttention';
import { HomeEventFacts } from '../HomeEventEvidence';
import { HomeKeyDates } from '../HomeKeyDates';

vi.mock('../../../api/homeAttention', () => ({ homeAttentionApi: { getSnapshot: vi.fn() } }));

const getSnapshot = vi.mocked(homeAttentionApi.getSnapshot);
const changed: HomeAttentionEvent = {
  id: 'signal:AAPL:71', kind: 'signal_changed', stockCode: 'AAPL', stockName: 'Apple',
  date: '2026-12-04', dateEnd: null, occurredAt: '2026-12-04T20:50:00Z', timeOfDay: 'unknown',
  source: 'analysis', scope: 'watchlist', navigation: { kind: 'report', reportId: 71 },
  details: { previousAction: 'hold', action: 'reduce' },
};
const earnings: HomeAttentionEvent = {
  id: 'earnings:BRK.B:2026-12-07', kind: 'earnings', stockCode: 'BRK.B', stockName: null,
  date: '2026-12-07', dateEnd: '2026-12-08', occurredAt: null, timeOfDay: 'after_close',
  source: 'yfinance', scope: 'holding', navigation: { kind: 'stock', reportId: null }, details: {},
};

const empty: HomeAttentionSnapshot = {
  checkedAt: '2026-12-05T17:00:00Z', marketState: 'closed', nextRefreshAt: '2026-12-07T14:30:00Z',
  attention: { status: 'empty', items: [], coverage: [] },
  weeklyEvents: { weekStart: '2026-12-07', weekEnd: '2026-12-11', status: 'empty', items: [], coverage: [] },
};

const pending: HomeEventCoverage = {
  source: 'earnings', status: 'unavailable', checkedCount: 0, requestedCount: 1, reason: 'public_pending',
};

const cpi: HomeKeyDateEvent = {
  id: 'cpi:2026-12-11', kind: 'cpi', title: 'Consumer Price Index', date: '2026-12-11',
  timeOfDay: 'exact', occurredAt: '2026-12-11T13:30:00Z', source: 'bls', sourceUrl: 'https://www.bls.gov/schedule/',
  status: 'scheduled', resultStatus: 'scheduled', scope: 'market',
};
const hearing: HomeKeyDateEvent = {
  id: 'hearing:synthetic', kind: 'issuer_hearing', title: 'Synthetic hearing', date: '2026-12-09',
  timeOfDay: 'unknown', source: 'us_house', sourceUrl: 'https://docs.house.gov/committee/fixture',
  scope: 'watchlist', stockCode: 'NVDA', status: 'requested', details: {
    eventTopic: 'Synthetic export controls agenda', eventTopicZh: '模拟芯片出口许可议程', closed: true,
  },
};
const completeEarnings: HomeEventCoverage = {
  source: 'earnings', status: 'checked', requestedCount: 4, checkedCount: 3, reason: null,
  reasonCounts: { confirmedNoEvent: 3, notApplicable: 1 },
};

function AttentionDashboard({ active, refreshTick, onReport }: { active: boolean; refreshTick: number; onReport: (id: number) => void }) {
  const state = useHomeAttention(active, refreshTick);
  return <>
    <HomeAttention state={state} onReport={onReport} />
    <HomeKeyDates state={state} language="zh" />
  </>;
}

function attentionRegion() {
  return within(screen.getByRole('region', { name: '现在需要看' }));
}

function weeklyRegion() {
  return within(screen.getByRole('region', { name: '本周持仓事件' }));
}

describe('Home attention and holding events', () => {
  beforeEach(() => getSnapshot.mockReset());

  it('shows sources and weekend date coverage, deduplicates saved IDs, and opens the right destination', async () => {
    getSnapshot.mockResolvedValue({
      ...empty,
      attention: { status: 'ready', items: [changed, changed, earnings] },
      weeklyEvents: { ...empty.weeklyEvents, status: 'ready', items: [earnings, earnings] },
    });
    const onReport = vi.fn();
    render(<AttentionDashboard active refreshTick={0} onReport={onReport} />);

    const signal = await attentionRegion().findByRole('button', { name: /AAPL.*自选.*持有 → 减仓/ });
    expect(signal).toHaveTextContent('已保存分析');
    expect(signal.querySelector('time')).toHaveAttribute('datetime', '2026-12-04');
    expect(attentionRegion().getAllByRole('listitem')).toHaveLength(1);
    fireEvent.click(signal);
    expect(onReport).toHaveBeenCalledWith(71);

    expect(weeklyRegion().getByText('下个交易周')).toBeVisible();
    expect(weeklyRegion().getByText('12月11日')).toHaveAttribute('datetime', '2026-12-11');
    const event = weeklyRegion().getByRole('link', { name: /BRK\.B.*持仓.*财报.*盘后.*Yahoo Finance/ });
    expect(event).toHaveAttribute('href', 'https://finance.yahoo.com/calendar/earnings/?symbol=BRK-B');
    expect(event).toHaveAttribute('rel', 'noopener noreferrer');
    expect(weeklyRegion().getAllByRole('listitem')).toHaveLength(1);
  });

  it('distinguishes first-check history and partial input from confirmed holdings with no upcoming events', async () => {
    getSnapshot.mockResolvedValue({
      ...empty,
      attention: { status: 'partial', items: [], coverage: [
        { source: 'signals', status: 'checked', checkedCount: 0, requestedCount: 2, reason: 'no_history' },
        { source: 'daily_prices', status: 'unavailable', checkedCount: 0, requestedCount: 2, reason: 'no_saved_daily_bars' },
      ] },
      weeklyEvents: { ...empty.weeklyEvents, coverage: [
        { source: 'holdings', status: 'checked', checkedCount: 1, requestedCount: null, reason: null },
      ] },
    });
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    expect(await attentionRegion().findByText('还没有可比较的分析记录。')).toBeVisible();
    expect(attentionRegion().getByText('部分数据暂不可用 · 日线')).toBeVisible();
    expect(attentionRegion().queryByText('已取得的数据中暂无新变化。')).not.toBeInTheDocument();
    expect(weeklyRegion().getByText('目前没有已记录的即将发生事件。')).toBeVisible();
  });

  it('names the Nasdaq source and opens its earnings detail for a verified event', async () => {
    const item = { ...earnings, stockCode: 'AAPL', source: 'nasdaq' };
    getSnapshot.mockResolvedValue({ ...empty, weeklyEvents: { ...empty.weeklyEvents, status: 'ready', items: [item] } });
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    const link = await weeklyRegion().findByRole('link', { name: /AAPL.*Nasdaq/ });
    expect(link).toHaveAttribute('href', 'https://www.nasdaq.com/market-activity/stocks/aapl/earnings');
  });

  it('shows separately scoped denominators and reason counts only after expanding coverage', async () => {
    const snapshot = toCamelCase<HomeAttentionSnapshot>({
      checked_at: empty.checkedAt,
      attention: { status: 'partial', items: [], coverage: [
        {
          source: 'daily_prices', status: 'partial', checked_count: 1, requested_count: 4, as_of_session: '2026-12-04',
          latest_close_checked_count: 3, close_checked_count: 2, volume_checked_count: 1,
          reason_counts: { missing_latest_close: 1, insufficient_history: 2, missing_volume: 3 },
        },
        {
          source: 'signals', status: 'partial', checked_count: 2, requested_count: 4, reason: 'partial_history',
          reason_counts: { no_reports: 1, no_comparable_history: 1, unchanged: 1, changed: 1 },
        },
        {
          source: 'earnings', status: 'partial', checked_count: 1, requested_count: 4, reason: 'earnings_unverified',
          reason_counts: { confirmed_no_event: 1, estimated_date: 2, provider_unavailable: 1 },
        },
      ] },
      weekly_events: { status: 'partial', items: [], week_start: '2026-12-07', week_end: '2026-12-11', coverage: [
        { source: 'earnings', status: 'partial', checked_count: 1, requested_count: 2, reason_counts: { confirmed_date: 1, estimated_date: 1 } },
      ] },
    });
    getSnapshot.mockResolvedValue(snapshot);
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    const disclosure = await screen.findByTestId('home-attention-coverage');
    expect(disclosure).not.toHaveAttribute('open');
    expect(within(disclosure).getByText('最近完成收盘价')).not.toBeVisible();
    fireEvent.click(within(disclosure).getByText('数据覆盖与缺口'));
    const union = within(screen.getByRole('region', { name: '持仓与自选' }));
    const holdings = within(screen.getByRole('region', { name: '本周持仓' }));
    const value = (scope: typeof union, label: string) => scope.getByText(label, { selector: 'dt' }).nextElementSibling;
    expect(value(union, '最近完成收盘价')).toHaveTextContent('3/4');
    expect(value(union, '20 日均线交叉检查')).toHaveTextContent('2/4');
    expect(value(union, '放量检查')).toHaveTextContent('1/4');
    expect(value(union, '可同时核对均线和放量')).toHaveTextContent('1/4');
    expect(value(union, '历史日线不足')).toHaveTextContent('2');
    expect(value(union, '缺少成交量')).toHaveTextContent('3');
    expect(value(union, '近 7 天建议可比较')).toHaveTextContent('2/4');
    expect(value(union, '有近期建议，缺少可比较的前一份')).toHaveTextContent('1');
    expect(value(union, '已核实日期或确认无事件')).toHaveTextContent('1/4');
    expect(value(holdings, '已核实日期或确认无事件')).toHaveTextContent('1/2');
    expect(value(holdings, '仅有估算日期')).toHaveTextContent('1');
    expect(union.getByText('2026-12-04')).toHaveAttribute('datetime', '2026-12-04');
    expect(disclosure.textContent).not.toContain('%');
    expect(getSnapshot).toHaveBeenCalledOnce();
  });

  it('distinguishes estimated and stale earnings from confirmed dates and checks provider links', async () => {
    const item: HomeAttentionEvent = { ...earnings, stockCode: 'AAPL', source: 'nasdaq', details: {
      dateCertainty: 'estimated', stale: true, sourceUrl: 'https://www.nasdaq.com/market-activity/earnings?date=2026-12-07',
    } };
    getSnapshot.mockResolvedValue({ ...empty, weeklyEvents: { ...empty.weeklyEvents, status: 'partial', items: [item] } });
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    const link = await weeklyRegion().findByRole('link', { name: /AAPL.*预计日期.*日历缓存已过期.*Nasdaq/ });
    expect(link).toHaveAttribute('href', item.details.sourceUrl);
    expect(weeklyRegion().queryByText('日期已确认')).not.toBeInTheDocument();
  });

  it('distinguishes verified weekly absence, missing dates and provider failure', async () => {
    getSnapshot.mockResolvedValueOnce({ ...empty, weeklyEvents: { ...empty.weeklyEvents, coverage: [completeEarnings] } });
    getSnapshot.mockResolvedValueOnce({ ...empty, weeklyEvents: { ...empty.weeklyEvents, status: 'partial', coverage: [{
      ...completeEarnings, status: 'partial', checkedCount: 1, reason: 'earnings_unverified',
      reasonCounts: { confirmedNoEvent: 1, notApplicable: 1, unverified: 2 },
    }] } });
    getSnapshot.mockResolvedValueOnce({ ...empty, weeklyEvents: { ...empty.weeklyEvents, status: 'unavailable', coverage: [{
      ...completeEarnings, status: 'unavailable', checkedCount: 0, reason: 'provider_unavailable', reasonCounts: { providerUnavailable: 4 },
    }] } });
    for (const [index, message] of [
      '已核实，所示时段没有持仓财报。', '仍有持仓的财报日期待核实。', '财报数据源暂不可用，本周日期仍待核实。',
    ].entries()) {
      const view = render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);
      expect(await weeklyRegion().findByText(message)).toBeVisible();
      if (index === 1) expect(weeklyRegion().getByText('已核实 1 / 3 只持仓')).toBeVisible();
      view.unmount();
    }
  });

  it('renders scheduled and reported records separately with official links and sourced units', async () => {
    const apple: HomeKeyDateEvent = {
      id: 'earnings:synthetic', stockCode: 'AAPL', date: '2026-12-02', kind: 'earnings', title: 'Apple earnings',
      scope: 'holding', status: 'scheduled', timeOfDay: 'unknown', resultStatus: 'published',
      source: 'finnhub', sourceUrl: 'https://finnhub.io/docs/api/earnings-calendar',
      metrics: [{ key: 'eps', actual: 2.19, consensus: 2.13, currency: 'USD', unit: 'per_share' }],
    };
    const employment: HomeKeyDateEvent = {
      ...cpi, id: 'jobs:2026-12-04', title: 'Employment Situation', kind: 'employment', date: '2026-12-04',
      occurredAt: '2026-12-04T13:30:00Z', resultStatus: 'published', metrics: [
        { key: 'nonfarm_payroll_change', actual: 52000, previous: 0, unit: 'jobs', referencePeriod: '2026-11', previousReferencePeriod: '2026-10', sourceUrl: 'https://www.bls.gov/news.release/empsit.htm' },
      ],
    };
    getSnapshot.mockResolvedValue({ ...empty,
      keyDates: { status: 'partial', recentStatus: 'ready', windowStart: '2026-12-05', windowEnd: '2027-01-03',
        recentWindowStart: '2026-11-29', recentWindowEnd: '2026-12-05', timezone: 'America/New_York',
        items: [cpi, hearing, { ...cpi, id: '3', title: 'GDP release', kind: 'gdp' },
          { ...cpi, id: '4', title: 'PCE release', kind: 'pce', source: 'bea', sourceUrl: 'https://www.bea.gov/news/schedule' }],
        recentItems: [employment, apple],
        coverage: [{ ...completeEarnings, source: 'issuer_hearings', status: 'partial', reason: 'limited_coverage' }],
      },
      weeklyEvents: { ...empty.weeklyEvents, status: 'ready', items: [{ ...earnings, details: { dateCertainty: 'estimated', metrics: [
        { key: 'eps', consensus: 1.7, unit: 'per_share' },
      ] } }] },
    });
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    const future = within(await screen.findByRole('region', { name: '未来 30 天' }));
    const recent = within(screen.getByRole('region', { name: '近 7 天' }));
    expect(future.getAllByText('08:30 美东')[0]).toHaveAttribute('datetime', cpi.occurredAt);
    expect(future.getAllByRole('link', { name: '美国劳工统计局' })[0]).toHaveAttribute('href', cpi.sourceUrl);
    expect(future.getByText('已受邀，出席待确认')).toBeVisible();
    expect(future.queryByText('Apple earnings')).not.toBeInTheDocument();
    expect(recent.getAllByText('实际', { selector: 'dt' })).toHaveLength(2);
    expect(recent.getByText('52,000 个岗位')).toBeVisible();
    expect(recent.getByText('0 个岗位')).toBeVisible();
    expect(recent.getByText('2.19 USD / 每股')).toBeVisible();
    expect(recent.getByText('2.13 USD / 每股')).toBeVisible();
    expect(recent.getByText('高于一致预期')).toHaveAttribute('data-comparison', 'above');
    expect(recent.getByText('高于前值')).toHaveAttribute('data-comparison', 'above');
    expect(recent.getByRole('link', { name: '数值来源' })).toHaveAttribute('href', 'https://www.bls.gov/news.release/empsit.htm');
    expect(weeklyRegion().getByText('营收一致预期暂未核实。')).toBeVisible();
    expect(weeklyRegion().getByText('1.7 币种未记录 / 每股')).toBeVisible();

    fireEvent.click(future.getByRole('button', { name: '查看其余 1 个日期' }));
    expect(future.getByText('PCE release')).toBeVisible();
    const hearingFacts = future.getByText(hearing.title).closest('li')!;
    expect(within(hearingFacts).getByText('闭门听证')).toBeVisible();
    fireEvent.click(within(hearingFacts).getByText('事件说明与影响'));
    expect(within(hearingFacts).getByText('模拟芯片出口许可议程')).toBeVisible();
    expect(within(hearingFacts).getByText(/公司是否受到影响取决于已公布议题/)).toBeVisible();
    expect(within(hearingFacts).getByText(/调整芯片出口限制或许可条件/)).toBeVisible();
    expect(getSnapshot).toHaveBeenCalledOnce();
  });

  it('highlights both valid comparisons and keeps zero, missing and unmatched estimates distinct', () => {
    const { container, rerender } = render(<HomeEventFacts evidence={{ resultStatus: 'published', metrics: [
      { key: 'eps', unit: 'per_share', actual: 0, consensus: -0, previous: -1 },
      { key: 'revenue', unit: 'amount', actual: 0, previous: 500 },
      { key: 'eps_consensus', unit: 'usd_per_share', consensus: 1 },
      { key: 'incomplete_unit', label: 'Unit not recorded', unit: '', actual: 2, previous: 1 },
      { key: 'below_precision', label: 'Below shown precision', unit: 'amount', actual: 1.00000002, previous: 1 },
    ] }} kind="earnings" language="en" source="yfinance" />);

    expect(screen.getByText('In line with consensus')).toHaveAttribute('data-comparison', 'equal');
    expect(screen.getByText('Above previous')).toHaveAttribute('data-comparison', 'above');
    expect(screen.getByText('Below previous')).toHaveAttribute('data-comparison', 'below');
    expect(container.querySelectorAll('[data-comparison]')).toHaveLength(3);
    expect(screen.getByText('Below previous').querySelector('svg')).toHaveAttribute('aria-hidden', 'true');

    rerender(<HomeEventFacts evidence={{ resultStatus: 'awaiting_release', metrics: [
      { key: 'eps', unit: 'usd_per_share', actual: 3, consensus: 2 },
    ] }} kind="earnings" language="en" source="yfinance" />);
    expect(container.querySelectorAll('[data-comparison]')).toHaveLength(0);
  });

  it('rechecks pending key dates only twice and then makes a manual retry available', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(empty.checkedAt));
    try {
      const snapshot: HomeAttentionSnapshot = { ...empty, keyDates: {
        status: 'unavailable', recentStatus: 'unavailable', timezone: 'America/New_York',
        items: [], recentItems: [], windowStart: '2026-12-05', windowEnd: '2027-01-03',
        coverage: [{ source: 'macro_bls', status: 'unavailable', reason: 'refresh_pending', refreshPending: true, checkedCount: null, requestedCount: null }],
      } };
      getSnapshot.mockResolvedValue(snapshot);
      await act(async () => { render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />); });
      const keyDates = within(screen.getByRole('region', { name: '关键日期' }));
      expect(keyDates.getByText('正在核对部分来源…')).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(6_500));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(16_000));
      expect(getSnapshot).toHaveBeenCalledTimes(3);
      await act(async () => vi.advanceTimersByTimeAsync(30_000));
      expect(getSnapshot).toHaveBeenCalledTimes(3);
      expect(keyDates.getByText('部分来源仍待核实。')).toBeVisible();
      fireEvent.click(keyDates.getByRole('button', { name: '重新检查关键日期' }));
      await act(async () => {});
      expect(getSnapshot).toHaveBeenCalledTimes(4);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows three entries initially and expands without another request', async () => {
    const items = ['AAPL', 'MSFT', 'NVDA', 'META', 'AMD'].map((stockCode, i): HomeAttentionEvent => ({
      ...changed, stockCode, stockName: null, id: `signal:${stockCode}:${71 + i}`,
      navigation: { kind: 'report', reportId: 71 + i },
    }));
    getSnapshot.mockResolvedValue({ ...empty, attention: { status: 'ready', items } });
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    const more = await attentionRegion().findByRole('button', { name: '查看其余 2 条' });
    expect(attentionRegion().getAllByRole('listitem')).toHaveLength(3);
    expect(more).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(more);
    expect(attentionRegion().getAllByRole('listitem')).toHaveLength(5);
    expect(attentionRegion().getByRole('button', { name: '收起事件' })).toHaveAttribute('aria-expanded', 'true');
    expect(getSnapshot).toHaveBeenCalledTimes(1);
  });

  it('shows load errors separately from an unavailable source and recovers through retry', async () => {
    getSnapshot.mockRejectedValueOnce(new Error('fixture transport failure'));
    getSnapshot.mockResolvedValueOnce({ ...empty, weeklyEvents: { ...empty.weeklyEvents, status: 'unavailable' } });
    getSnapshot.mockResolvedValueOnce(empty);
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    expect(weeklyRegion().getByText('正在检查已记录的数据…')).toBeVisible();
    expect(await weeklyRegion().findByText('暂时无法读取事件。')).toBeVisible();
    const dates = within(screen.getByRole('region', { name: '关键日期' }));
    expect(dates.getByText('关键日期暂时无法核实。')).toBeVisible();
    fireEvent.click(dates.getByRole('button', { name: '重新检查关键日期' }));
    expect(await weeklyRegion().findByText('本周持仓事件暂不可用。')).toBeVisible();
    expect(attentionRegion().getByText('已取得的数据中暂无新变化。')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await weeklyRegion().findByText('目前没有已记录的即将发生事件。')).toBeVisible();
    expect(screen.queryByRole('button', { name: '重试' })).not.toBeInTheDocument();
    expect(getSnapshot).toHaveBeenCalledTimes(3);
  });

  it('keeps the last calendar evidence and passes retry results to both dashboard panels', async () => {
    const keyDates = {
      status: 'partial', windowStart: '2026-12-05', windowEnd: '2027-01-03', timezone: 'America/New_York',
      items: [cpi], coverage: [{ source: 'macro_bls', status: 'partial', reason: 'stale_source', checkedCount: null, requestedCount: null }],
    } satisfies NonNullable<HomeAttentionSnapshot['keyDates']>;
    getSnapshot.mockResolvedValueOnce({ ...empty, keyDates });
    getSnapshot.mockRejectedValueOnce(new Error('fixture refresh failure'));
    getSnapshot.mockResolvedValueOnce({
      ...empty, keyDates: { ...keyDates, status: 'ready', coverage: [] },
      attention: { status: 'ready', items: [changed] },
    });
    render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />);

    const dates = within(screen.getByRole('region', { name: '关键日期' }));
    const retry = await dates.findByRole('button', { name: '重新检查关键日期' });
    fireEvent.click(retry);
    expect(await dates.findByText('刷新失败，显示上次核对的关键日期。')).toBeVisible();
    expect(dates.getByText(cpi.title)).toBeVisible();
    fireEvent.click(dates.getByRole('button', { name: '重新检查关键日期' }));
    expect(await attentionRegion().findByRole('button', { name: /AAPL.*持有 → 减仓/ })).toBeVisible();
    expect(dates.getByText(cpi.title)).toBeVisible();
    expect(dates.queryByRole('button', { name: '重新检查关键日期' })).not.toBeInTheDocument();
    expect(getSnapshot).toHaveBeenCalledTimes(3);
  });

  it('does one bounded re-read for a pending public calendar before returning to the market schedule', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(empty.checkedAt));
    try {
      getSnapshot.mockResolvedValue({
        ...empty, attention: { status: 'partial', items: [], coverage: [pending] },
        weeklyEvents: { ...empty.weeklyEvents, status: 'partial', coverage: [pending] },
      });
      const onReport = vi.fn();
      let view: ReturnType<typeof render>;
      await act(async () => { view = render(<AttentionDashboard active refreshTick={0} onReport={onReport} />); });
      expect(weeklyRegion().getByText('正在核实财报日期…')).toBeVisible();
      expect(weeklyRegion().queryByText('目前没有已记录的即将发生事件。')).not.toBeInTheDocument();
      expect(getSnapshot).toHaveBeenCalledTimes(1);

      await act(async () => vi.advanceTimersByTimeAsync(4_999));
      expect(getSnapshot).toHaveBeenCalledTimes(1);
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      view!.rerender(<AttentionDashboard active refreshTick={2} onReport={onReport} />);
      expect(getSnapshot).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('bounds concurrent earnings and daily backfill re-reads independently', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(empty.checkedAt));
    try {
      const daily: HomeEventCoverage = {
        source: 'daily_prices', status: 'partial', reason: 'incomplete_completed_bars',
        checkedCount: 1, requestedCount: 4, latestCloseCheckedCount: 3, refreshPending: true,
      };
      getSnapshot.mockResolvedValue({
        ...empty, attention: { status: 'partial', items: [], coverage: [daily, pending] },
        weeklyEvents: { ...empty.weeklyEvents, status: 'partial', coverage: [pending] },
      });
      const show = (refreshTick: number) => <AttentionDashboard active refreshTick={refreshTick} onReport={vi.fn()} />;
      let view: ReturnType<typeof render>;
      await act(async () => { view = render(show(0)); });
      expect(attentionRegion().getByText('正在补齐美股日线…')).toBeVisible();
      expect(weeklyRegion().getByText('正在核实财报日期…')).toBeVisible();

      await act(async () => vi.advanceTimersByTimeAsync(5_000));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(11_999));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(getSnapshot).toHaveBeenCalledTimes(3);
      await act(async () => vi.advanceTimersByTimeAsync(18_000));
      expect(getSnapshot).toHaveBeenCalledTimes(4);
      await act(async () => vi.advanceTimersByTimeAsync(60_000));
      view!.rerender(show(2));
      expect(getSnapshot).toHaveBeenCalledTimes(4);
    } finally {
      vi.useRealTimers();
    }
  });

  it('offers a single manual coverage recheck inside the disclosure when pending work outlasts automatic reads', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(empty.checkedAt));
    try {
      const cold: HomeAttentionSnapshot = {
        ...empty, attention: { status: 'partial', items: [], coverage: [pending] },
        weeklyEvents: { ...empty.weeklyEvents, status: 'partial', coverage: [pending] },
      };
      getSnapshot.mockResolvedValueOnce(cold).mockResolvedValueOnce(cold);
      let finish: (result: HomeAttentionSnapshot) => void = () => {};
      getSnapshot.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
      await act(async () => { render(<AttentionDashboard active refreshTick={0} onReport={vi.fn()} />); });

      const disclosure = screen.getByTestId('home-attention-coverage');
      fireEvent.click(within(disclosure).getByText('数据覆盖与缺口'));
      expect(within(disclosure).queryByRole('button', { name: '重新检查覆盖' })).not.toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(5_000));
      const recheck = within(disclosure).getByRole('button', { name: '重新检查覆盖' });
      expect(getSnapshot).toHaveBeenCalledTimes(2);

      fireEvent.click(recheck);
      const busy = within(disclosure).getByRole('button', { name: '正在重新检查…' });
      expect(busy).toBeDisabled();
      fireEvent.click(busy);
      expect(getSnapshot).toHaveBeenCalledTimes(3);

      await act(async () => finish({
        ...empty, attention: { status: 'empty', items: [], coverage: [
          { ...pending, status: 'checked', checkedCount: 1, reason: null },
        ] },
      }));
      expect(within(disclosure).queryByRole('button', { name: /重新检查/ })).not.toBeInTheDocument();
      expect(attentionRegion().getByText('已取得的数据中暂无新变化。')).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it('waits for the server’s hourly slot, keeps previously read rows during refresh, and aborts on report navigation', async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-04T15:30:00Z'));
    try {
      getSnapshot.mockResolvedValueOnce({
        ...empty,
        marketState: 'open', checkedAt: '2026-12-04T15:30:00Z', nextRefreshAt: '2026-12-04T16:30:00Z',
        attention: { status: 'ready', items: [changed] },
      });
      getSnapshot.mockImplementationOnce(() => new Promise(() => {}));
      const show = (refreshTick: number, active = true) => <AttentionDashboard active={active} refreshTick={refreshTick} onReport={vi.fn()} />;
      let view: ReturnType<typeof render>;
      await act(async () => { view = render(show(0)); });

      await act(async () => vi.advanceTimersByTimeAsync(30 * 60_000));
      view!.rerender(show(1));
      expect(getSnapshot).toHaveBeenCalledTimes(1);
      await act(async () => vi.advanceTimersByTimeAsync(30 * 60_000));
      view!.rerender(show(2));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      expect(attentionRegion().getByRole('button', { name: /AAPL/ })).toBeVisible();

      const signal = getSnapshot.mock.calls[1][0];
      view!.rerender(show(2, false));
      expect(signal.aborted).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});
