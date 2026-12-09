import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { AppPage } from '../../common/AppPage';
import { Shell } from '../Shell';

const mockLogout = vi.fn().mockResolvedValue(undefined);

vi.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({
    authEnabled: true,
    logout: mockLogout,
  }),
}));

vi.mock('../../../stores/agentChatStore', () => ({
  useAgentChatStore: (selector: (state: { completionBadge: boolean }) => unknown) =>
    selector({ completionBadge: true }),
}));

vi.mock('../../../hooks/useStockIndex', () => ({
  useStockIndex: () => ({
    loading: false,
    index: [{ canonicalCode: 'NVDA', displayCode: 'NVDA', nameZh: 'NVIDIA', aliases: ['英伟达'], market: 'US', assetType: 'stock', active: true }],
  }),
}));

function CurrentRoute() {
  const { pathname, search } = useLocation();
  return <output data-testid="lookup-route">{pathname}{search}</output>;
}

beforeAll(() => {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: query === '(prefers-color-scheme: dark)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
});

describe('Shell', () => {
  afterEach(() => {
    delete (window as { dsaDesktop?: unknown }).dsaDesktop;
  });
  it.skip('renders navigation, theme toggle and completion badge', () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <ThemeProvider>
          <Shell>
            <div>page content</div>
          </Shell>
        </ThemeProvider>
      </MemoryRouter>
    );

    expect(screen.getAllByRole('button', { name: '切换主题' }).length).toBeGreaterThan(0);
    expect(screen.getByRole('link', { name: '问股' })).toBeInTheDocument();
    expect(screen.getByTestId('chat-completion-badge')).toBeInTheDocument();
    const logoutButton = screen.getByRole('button', { name: '退出' });
    expect(logoutButton).toBeInTheDocument();
    expect(logoutButton).toHaveClass('cursor-pointer');
  });

  it.skip('opens the theme menu from the sidebar toggle', async () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <ThemeProvider>
          <Shell>
            <div>page content</div>
          </Shell>
        </ThemeProvider>
      </MemoryRouter>
    );

    fireEvent.click(screen.getAllByRole('button', { name: '切换主题' })[0]);

    expect(await screen.findByRole('menu', { name: '主题模式' })).toBeInTheDocument();
  });

  it('hides the desktop update entry outside Electron runtime', () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <ThemeProvider>
          <Shell>
            <div>page content</div>
          </Shell>
        </ThemeProvider>
      </MemoryRouter>
    );

    expect(screen.queryByRole('button', { name: '桌面端更新' })).not.toBeInTheDocument();
  });

  it('lets keyboard users skip to the single page landmark', () => {
    render(<MemoryRouter initialEntries={['/data']}><ThemeProvider><Shell><AppPage>Page content</AppPage></Shell></ThemeProvider></MemoryRouter>);
    const skip = screen.getByRole('link', { name: '跳到页面内容' });
    const main = screen.getByRole('main');
    expect(skip).toHaveAttribute('href', `#${main.id}`);
    fireEvent.click(skip);
    expect(main).toHaveFocus();
  });

  it('supports both keyboard shortcuts and restores focus when dismissed', () => {
    render(<MemoryRouter initialEntries={['/chat']}><ThemeProvider><Shell /></ThemeProvider></MemoryRouter>);
    const trigger = screen.getByRole('button', { name: '查找股票报告' });
    expect(trigger).toHaveAttribute('aria-keyshortcuts', 'Control+K Meta+K');
    trigger.focus();
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(screen.getByRole('dialog', { name: '查找股票报告' })).toBeVisible();
    expect(screen.getByRole('combobox', { name: '股票代码或名称' })).toHaveFocus();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: '查找股票报告' })).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    fireEvent.keyDown(window, { key: 'k', metaKey: true });
    expect(screen.getByRole('combobox', { name: '股票代码或名称' })).toHaveFocus();
  });

  it('navigates from another page using a searched stock without an analysis action', async () => {
    render(<MemoryRouter initialEntries={['/portfolio']}><ThemeProvider><Shell><CurrentRoute /></Shell></ThemeProvider></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: '查找股票报告' }));
    const field = screen.getByRole('combobox', { name: '股票代码或名称' });
    fireEvent.change(field, { target: { value: '英伟达' } });
    const item = await screen.findByRole('option', { name: /NVDA NVIDIA US/ }, { timeout: 3_000 });
    fireEvent.keyDown(field, { key: 'ArrowDown' });
    expect(field).toHaveAttribute('aria-activedescendant', item.id);
    expect(item).toHaveAttribute('aria-selected', 'true');
    fireEvent.click(screen.getByRole('button', { name: '打开报告' }));
    expect(screen.getByTestId('lookup-route')).toHaveTextContent('/?stock=NVDA');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('shows the desktop update entry in Electron runtime', async () => {
    (window as { dsaDesktop?: unknown }).dsaDesktop = {
      version: '3.30.0',
      getUpdateState: vi.fn().mockResolvedValue({ status: 'idle', currentVersion: '3.30.0' }),
      checkForUpdates: vi.fn(),
      openReleasePage: vi.fn(),
      onUpdateStateChange: vi.fn(() => () => undefined),
    };

    render(
      <MemoryRouter initialEntries={['/chat']}>
        <ThemeProvider>
          <Shell>
            <div>page content</div>
          </Shell>
        </ThemeProvider>
      </MemoryRouter>
    );

    expect(await screen.findByRole('button', { name: '桌面端更新' })).toBeInTheDocument();
  });

  it('shows a confirmation dialog before logout', async () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <ThemeProvider>
          <Shell>
            <div>page content</div>
          </Shell>
        </ThemeProvider>
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole('button', { name: '退出' }));

    expect(await screen.findByRole('heading', { name: '退出登录' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '确认退出' }));
    expect(mockLogout).toHaveBeenCalled();
  });

  it('toggles desktop sidebar collapse state and persists it', () => {
    window.localStorage.removeItem('dsa.sidebar.collapsed');
    render(
      <MemoryRouter initialEntries={['/']}>
        <ThemeProvider>
          <Shell>
            <div>page content</div>
          </Shell>
        </ThemeProvider>
      </MemoryRouter>,
    );

    const collapseBtn = screen.getByRole('button', { name: '折叠侧边栏' });
    expect(collapseBtn).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(collapseBtn);

    const expandBtn = screen.getByRole('button', { name: '展开侧边栏' });
    expect(expandBtn).toHaveAttribute('aria-pressed', 'true');
    expect(window.localStorage.getItem('dsa.sidebar.collapsed')).toBe('true');

    fireEvent.click(expandBtn);
    expect(screen.getByRole('button', { name: '折叠侧边栏' })).toHaveAttribute('aria-pressed', 'false');
    expect(window.localStorage.getItem('dsa.sidebar.collapsed')).toBe('false');
  });
});
