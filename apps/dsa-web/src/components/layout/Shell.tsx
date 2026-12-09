import type React from 'react';
import { useEffect, useRef, useState } from 'react';
import { Menu, PanelLeftClose, PanelLeftOpen, Search } from 'lucide-react';
import { Outlet, useLocation, useMatch, useNavigate } from 'react-router-dom';
import { Drawer } from '../common/Drawer';
import { SidebarNav } from './SidebarNav';
import { DesktopUpdateIndicator } from './DesktopUpdateIndicator';
import { StockReportLookup } from './StockReportLookup';
import { cn } from '../../utils/cn';
import { ThemeToggle } from '../theme/ThemeToggle';
import { UiLanguageToggle } from '../i18n/UiLanguageToggle';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiTextKey } from '../../i18n/uiText';

type ShellProps = {
  children?: React.ReactNode;
};

const SIDEBAR_STORAGE_KEY = 'dsa.sidebar.collapsed';

const ROUTE_TITLES: Record<string, { title: UiTextKey; description: UiTextKey }> = {
  '/': { title: 'layout.route.home.title', description: 'layout.route.home.description' },
  '/chat': { title: 'layout.route.chat.title', description: 'layout.route.chat.description' },
  '/screening': { title: 'layout.route.screening.title', description: 'layout.route.screening.description' },
  '/portfolio': { title: 'layout.route.portfolio.title', description: 'layout.route.portfolio.description' },
  '/decision-signals': { title: 'layout.route.decisionSignals.title', description: 'layout.route.decisionSignals.description' },
  '/backtest': { title: 'layout.route.backtest.title', description: 'layout.route.backtest.description' },
  '/alerts': { title: 'layout.route.alerts.title', description: 'layout.route.alerts.description' },
  '/data': { title: 'layout.route.dataCenter.title', description: 'layout.route.dataCenter.description' },
  '/usage': { title: 'layout.route.usage.title', description: 'layout.route.usage.description' },
  '/settings': { title: 'layout.route.settings.title', description: 'layout.route.settings.description' },
};

function readInitialCollapsed(): boolean {
  try {
    return typeof window !== 'undefined' && window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

export const Shell: React.FC<ShellProps> = ({ children }) => {
  const [mobileOpen, setMobileOpen] = useState(false);
  const [lookupOpen, setLookupOpen] = useState(false);
  const [collapsed, setCollapsed] = useState<boolean>(readInitialCollapsed);
  const mainContent = useRef<HTMLElement>(null);
  const { t } = useUiLanguage();
  const onHomePage = Boolean(useMatch('/'));
  const location = useLocation();
  const navigate = useNavigate();
  const normalizedPath = location.pathname !== '/' ? location.pathname.replace(/\/+$/, '') : '/';
  const currentRoute = ROUTE_TITLES[normalizedPath];

  function toggleCollapsed() {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(next));
      } catch {
        // Ignore storage errors in restricted contexts.
      }
      return next;
    });
  }

  useEffect(() => {
    function openLookup(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.repeat || event.altKey || event.shiftKey
        || !(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'k'
        || document.querySelector('[role="dialog"][aria-modal="true"]')) return;
      event.preventDefault();
      setLookupOpen(true);
    }
    window.addEventListener('keydown', openLookup);
    return () => window.removeEventListener('keydown', openLookup);
  }, []);

  function openStockReport(stockCode: string) {
    setLookupOpen(false);
    const search = new URLSearchParams(onHomePage ? location.search : '');
    const replacingDetail = onHomePage && (search.has('report') || location.state?.homeMarketReview === true);
    const replacingLookup = onHomePage && search.has('stock');
    search.delete('report');
    search.set('stock', stockCode);
    navigate({ pathname: '/', search: search.toString(), hash: onHomePage ? location.hash : '' }, {
      replace: replacingDetail || replacingLookup,
      state: { homeFromOverview: onHomePage && (!replacingDetail && !replacingLookup || location.state?.homeFromOverview === true) },
    });
  }

  useEffect(() => {
    if (!mobileOpen) {
      return undefined;
    }

    const handleResize = () => {
      if (window.innerWidth >= 1024) {
        setMobileOpen(false);
      }
    };

    window.addEventListener('resize', handleResize);
    return () => {
      window.removeEventListener('resize', handleResize);
    };
  }, [mobileOpen]);

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      <a
        href="#main-content"
        onClick={(event) => {
          event.preventDefault();
          mainContent.current?.focus();
        }}
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[100] focus:rounded-lg focus:border focus:border-border focus:bg-card focus:px-4 focus:py-2.5 focus:text-sm focus:font-medium focus:text-foreground focus:shadow-soft-card focus:outline-2 focus:outline-primary"
      >
        {t('layout.skipToContent')}
      </a>

      <aside
        className={cn(
          'sticky top-0 z-40 hidden h-screen shrink-0 flex-col overflow-visible border-r border-[var(--shell-sidebar-border)] bg-card transition-[width] duration-200 lg:flex',
          collapsed ? 'w-[68px] px-2 py-3' : 'w-[216px] px-3 py-3.5',
        )}
        aria-label={t('layout.desktopSidebar')}
      >
        <SidebarNav collapsed={collapsed} variant="rail" onNavigate={() => setMobileOpen(false)} />
      </aside>

      <div className="flex min-h-screen min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 h-14 shrink-0 border-b border-border/80 bg-background/90 backdrop-blur-md">
          <div className="mx-auto flex h-full w-full max-w-[1520px] items-center justify-between gap-3 px-3 sm:px-5 lg:px-6">
            <div className="flex min-w-0 items-center gap-2.5">
              <button
                type="button"
                onClick={(event) => {
                  event.currentTarget.focus();
                  setMobileOpen(true);
                }}
                className="inline-flex h-9 w-9 shrink-0 cursor-pointer items-center justify-center rounded-lg border border-border bg-card text-secondary-text transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary lg:hidden"
                aria-label={t('layout.openNav')}
                aria-haspopup="dialog"
                aria-expanded={mobileOpen}
              >
                <Menu className="h-4.5 w-4.5" aria-hidden="true" />
              </button>

              <button
                type="button"
                onClick={toggleCollapsed}
                className="hidden h-9 w-9 shrink-0 cursor-pointer items-center justify-center rounded-lg border border-border/80 bg-card text-secondary-text transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary lg:inline-flex"
                aria-label={collapsed ? t('layout.expandSidebar') : t('layout.collapseSidebar')}
                aria-pressed={collapsed}
              >
                {collapsed ? (
                  <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
                ) : (
                  <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
                )}
              </button>

              {currentRoute ? (
                <div className="hidden min-w-0 items-baseline gap-2.5 sm:flex">
                  <span className="truncate text-sm font-semibold tracking-tight text-foreground">
                    {t(currentRoute.title)}
                  </span>
                  <span className="hidden truncate text-xs text-muted-text xl:inline">
                    {t(currentRoute.description)}
                  </span>
                </div>
              ) : null}
            </div>

            <div className="flex shrink-0 items-center gap-2">
              <button
                type="button"
                onClick={(event) => {
                  event.currentTarget.focus();
                  setLookupOpen(true);
                }}
                className="inline-flex h-9 shrink-0 cursor-pointer items-center justify-between gap-2.5 rounded-lg border border-border bg-card px-3 text-sm text-secondary-text shadow-xs transition-colors hover:border-primary/40 hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary sm:min-w-[208px]"
                aria-label={t('stockLookup.title')}
                aria-keyshortcuts="Control+K Meta+K"
                aria-haspopup="dialog"
                aria-expanded={lookupOpen}
              >
                <span className="flex items-center gap-2">
                  <Search className="size-3.5 text-muted-text" aria-hidden="true" />
                  <span className="hidden text-xs font-medium sm:inline">{t('stockLookup.title')}</span>
                </span>
                <kbd
                  aria-hidden="true"
                  className="hidden rounded border border-border/80 bg-muted px-1.5 py-0.5 font-mono text-[11px] leading-none text-muted-text md:inline"
                >
                  {/Mac|iPad|iPhone/.test(navigator.platform) ? '⌘K' : 'Ctrl K'}
                </kbd>
              </button>
              <DesktopUpdateIndicator />
              <div className="flex items-center gap-1.5 lg:hidden">
                <UiLanguageToggle />
                <ThemeToggle />
              </div>
            </div>
          </div>
        </header>

        <main
          ref={mainContent}
          id="main-content"
          tabIndex={-1}
          className="min-h-0 min-w-0 flex-1 focus:outline-none touch-pan-y"
        >
          {children ?? <Outlet />}
        </main>
      </div>

      <Drawer
        isOpen={mobileOpen}
        onClose={() => setMobileOpen(false)}
        title={t('layout.navMenu')}
        width="max-w-xs"
        zIndex={90}
        side="left"
      >
        <SidebarNav onNavigate={() => setMobileOpen(false)} />
      </Drawer>
      {lookupOpen ? <StockReportLookup onClose={() => setLookupOpen(false)} onSelect={openStockReport} /> : null}
    </div>
  );
};
