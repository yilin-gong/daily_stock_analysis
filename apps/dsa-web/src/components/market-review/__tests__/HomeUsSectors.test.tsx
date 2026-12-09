import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { usMarketSectorsApi, type UsMarketSector, type UsMarketSectorSnapshot } from '../../../api/usMarketSectors';
import { UiLanguageProvider } from '../../../contexts/UiLanguageContext';
import { UI_LANGUAGE_STORAGE_KEY } from '../../../utils/uiLanguage';
import { HomeUsSectors } from '../HomeUsSectors';

vi.mock('../../../api/usMarketSectors', () => ({ usMarketSectorsApi: { getSnapshot: vi.fn() } }));

const date = '2026-12-04';
const tech: UsMarketSector = {
  sectorId: 'information_technology', name: 'Information Technology', symbol: 'XLK',
  asOfDate: date, changePct: 1.9, previousClose: 100, close: 101.9, status: 'available', provider: 'yfinance',
  sourceUrl: 'https://example.org/funds/xlk', priceSourceUrl: 'https://example.org/market/xlk',
  newsStatus: 'linked_context', newsEvidence: [{
    title: 'Technology shares rose after industry earnings', url: 'https://example.org/news/technology',
    publisher: 'Example Publisher', publishedAt: '2026-12-04T11:15:00-05:00',
    relationship: 'reported_explanation', summary: 'The report attributes the move to industry earnings.',
  }],
};
const energy: UsMarketSector = {
  sectorId: 'energy', name: 'Energy', symbol: 'XLE', asOfDate: date,
  changePct: -0.8, previousClose: 100, close: 99.2, status: 'available', provider: 'alpaca_sip',
  newsStatus: 'linked_context', newsEvidence: [{
    title: 'Energy inventory data released', url: 'https://example.org/news/energy', relationship: 'context',
  }, {
    title: 'Unsafe link', url: 'javascript:alert(1)', relationship: 'reported_explanation',
  }],
};
const utilities: UsMarketSector = {
  sectorId: 'utilities', name: 'Utilities', symbol: 'XLU', asOfDate: '2026-12-03',
  changePct: 3.45, previousClose: 100, close: 103.45, status: 'available', provider: 'yfinance',
};
const sample: UsMarketSectorSnapshot = {
  market: 'us', status: 'partial', asOfDate: date, previousSessionDate: '2026-12-03', sectors: [energy, utilities, tech],
};
const pending: UsMarketSectorSnapshot = {
  ...sample,
  sectors: [{ ...tech, newsStatus: 'pending', newsEvidence: [] }],
};

describe('HomeUsSectors', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    window.localStorage.removeItem(UI_LANGUAGE_STORAGE_KEY);
  });

  it('shows leaders and laggards from the same close and distinguishes attributed coverage from background', async () => {
    vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue(sample);
    render(<HomeUsSectors active />);

    expect(screen.getByRole('heading', { name: '美股板块' })).toBeVisible();
    expect(await screen.findByText('+1.90%')).toBeVisible();
    expect(screen.getByText('-0.80%')).toBeVisible();
    expect(screen.getByText('2 / 11 个板块有行情')).toBeVisible();
    expect(screen.getByText(/美东收盘/)).toHaveAttribute('datetime', date);
    expect(screen.queryByText('+3.45%')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Technology shares rose/ })).not.toBeInTheDocument();

    const toggle = screen.getByRole('button', { name: '查看全部板块' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAccessibleName('收起板块');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/以 11 只标普 500 行业 ETF/)).toBeVisible();
    expect(screen.getByText('暂无行情')).toBeVisible();
    expect(screen.getByRole('link', { name: 'Yahoo Finance' })).toHaveAttribute('href', 'https://example.org/market/xlk');
    expect(screen.getByRole('link', { name: 'XLK ETF 资料' })).toHaveAttribute('href', 'https://example.org/funds/xlk');

    const explicit = screen.getByRole('link', { name: 'Technology shares rose after industry earnings' }).closest('li');
    const context = screen.getByRole('link', { name: 'Energy inventory data released' }).closest('li');
    expect(within(explicit!).getByText('媒体报道的原因')).toBeVisible();
    expect(within(explicit!).getByText('Example Publisher')).toBeVisible();
    expect(within(context!).getByText('相关报道')).toBeVisible();
    expect(screen.getByText('暂无已核实的涨跌原因')).toBeVisible();
    expect(screen.queryByText('Unsafe link')).not.toBeInTheDocument();
    expect(usMarketSectorsApi.getSnapshot).toHaveBeenCalledTimes(1);
  });

  it('keeps missing prices out of the movers and lets the user retry an HTTP failure', async () => {
    vi.mocked(usMarketSectorsApi.getSnapshot)
      .mockRejectedValueOnce(new Error('unavailable'))
      .mockResolvedValueOnce({ ...sample, sectors: [tech], status: 'partial' });
    render(<HomeUsSectors active />);
    expect(await screen.findByText('板块行情加载失败')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(await screen.findByText('所获行情中无下跌')).toBeVisible();
    expect(screen.getByText('1 / 11 个板块有行情')).toBeVisible();
  });

  it('counts only finite same-session returns and sizes segments against the full 11-sector universe', async () => {
    const flat: UsMarketSector = {
      ...tech, sectorId: 'real_estate', name: 'Real Estate', symbol: 'XLRE', close: 100, changePct: 0,
    };
    vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue({
      ...sample,
      sectors: [
        ...sample.sectors,
        flat,
        { ...tech, sectorId: 'financials', changePct: Infinity },
        { ...tech, sectorId: 'health_care', previousClose: null },
        { ...tech, sectorId: 'industrials', status: 'missing' },
      ],
    });
    render(<HomeUsSectors active />);

    const group = await screen.findByRole('group', { name: '板块涨跌分布' });
    expect(group).toHaveAccessibleDescription('3 / 11 个板块有行情');
    for (const label of ['上涨', '持平', '下跌']) {
      const entry = within(group).getByText(label).closest('div');
      expect(entry).toHaveTextContent(`${label}1`);
    }
    const segments = group.querySelectorAll<HTMLSpanElement>('div[aria-hidden="true"] > span');
    expect(segments).toHaveLength(3);
    for (const segment of segments) {
      expect(Number.parseFloat(segment.style.width)).toBeCloseTo(100 / 11);
    }
    expect(usMarketSectorsApi.getSnapshot).toHaveBeenCalledTimes(1);
  });

  it('omits the breadth distribution when no sector has a price for the displayed session', async () => {
    vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue({
      ...sample, status: 'unavailable', sectors: [utilities],
    });
    render(<HomeUsSectors active />);

    expect(await screen.findByText('0 / 11 个板块有行情')).toBeVisible();
    expect(screen.getByText('暂无板块行情')).toBeVisible();
    expect(screen.queryByRole('group', { name: '板块涨跌分布' })).not.toBeInTheDocument();
  });

  it('shows each direction and the partial denominator in English even when two counts are zero', async () => {
    window.localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'en');
    vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue({ ...sample, sectors: [energy] });
    render(<UiLanguageProvider><HomeUsSectors active /></UiLanguageProvider>);

    const group = await screen.findByRole('group', { name: 'Sector breadth' });
    expect(group).toHaveAccessibleDescription('1 of 11 sectors with prices');
    for (const [label, count] of [['Up', 0], ['Flat', 0], ['Down', 1]]) {
      const entry = within(group).getByText(label).closest('div');
      expect(entry).toHaveTextContent(`${label}${count}`);
    }
  });

  it('updates pending evidence in place once it is ready and stops the automatic re-reads', async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(usMarketSectorsApi.getSnapshot)
        .mockResolvedValueOnce(pending)
        .mockResolvedValueOnce({ ...sample, sectors: [tech] });
      render(<HomeUsSectors active />);
      await act(async () => {});
      expect(screen.getByText('+1.90%')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: '查看全部板块' }));
      expect(screen.getByText('正在核实板块报道')).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(6500));
      expect(screen.getByRole('link', { name: /Technology shares rose/ })).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(45000));
      expect(usMarketSectorsApi.getSnapshot).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps prices after a transient failure and offers manual retry after two pending news re-reads', async () => {
    vi.useFakeTimers();
    try {
      const getSnapshot = vi.mocked(usMarketSectorsApi.getSnapshot);
      getSnapshot.mockResolvedValueOnce(pending).mockRejectedValueOnce(new Error('temporary')).mockResolvedValue(pending);

      render(<HomeUsSectors active />);
      await act(async () => {});
      expect(screen.getByText('+1.90%')).toBeVisible();
      await act(async () => vi.advanceTimersByTimeAsync(6500));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      expect(screen.getByText('+1.90%')).toBeVisible();
      expect(screen.queryByRole('button', { name: '重试板块报道' })).not.toBeInTheDocument();

      await act(async () => vi.advanceTimersByTimeAsync(38499));
      expect(getSnapshot).toHaveBeenCalledTimes(2);
      await act(async () => vi.advanceTimersByTimeAsync(1));
      expect(getSnapshot).toHaveBeenCalledTimes(3);
      expect(screen.getByText('板块报道仍在核实')).toBeVisible();
      const button = screen.getByRole('button', { name: '重试板块报道' });

      await act(async () => vi.advanceTimersByTimeAsync(90000));
      expect(getSnapshot).toHaveBeenCalledTimes(3);
      fireEvent.click(button);
      expect(screen.getByText('+1.90%')).toBeVisible();
      await act(async () => {});
      expect(getSnapshot).toHaveBeenCalledTimes(4);
      await act(async () => vi.advanceTimersByTimeAsync(90000));
      expect(getSnapshot).toHaveBeenCalledTimes(4);
      expect(screen.getByRole('button', { name: '重试板块报道' })).toBeVisible();
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not issue a sector request when the home overview is inactive', () => {
    render(<HomeUsSectors active={false} />);
    expect(usMarketSectorsApi.getSnapshot).not.toHaveBeenCalled();
  });

  it.each(['inactive', 'unmounted'] as const)('cancels pending news re-reads when the view becomes %s', async (transition) => {
    vi.useFakeTimers();
    try {
      const getSnapshot = vi.mocked(usMarketSectorsApi.getSnapshot).mockResolvedValue(pending);
      const { rerender, unmount } = render(<HomeUsSectors active />);
      await act(async () => {});
      const request = getSnapshot.mock.calls[0]?.[0];
      expect(request?.aborted).toBe(false);
      if (transition === 'inactive') rerender(<HomeUsSectors active={false} />);
      else unmount();
      expect(request?.aborted).toBe(true);
      await act(async () => vi.advanceTimersByTimeAsync(45000));
      expect(getSnapshot).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('offers an in-place news retry when all priced sectors report unavailable coverage', async () => {
    vi.mocked(usMarketSectorsApi.getSnapshot)
      .mockResolvedValueOnce({ ...sample, sectors: [{ ...tech, newsStatus: 'unavailable', newsEvidence: [] }] })
      .mockResolvedValueOnce({ ...sample, sectors: [tech] });

    render(<HomeUsSectors active />);
    expect(await screen.findByText('+1.90%')).toBeVisible();
    expect(screen.getByText('板块报道暂不可用')).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: '重试板块报道' }));
    expect(screen.getByText('+1.90%')).toBeVisible();
    await act(async () => {});
    expect(usMarketSectorsApi.getSnapshot).toHaveBeenCalledTimes(2);
    expect(screen.queryByText('板块报道暂不可用')).not.toBeInTheDocument();
  });
});
