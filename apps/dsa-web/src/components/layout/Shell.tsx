import type React from 'react';
import { useEffect, useRef, useState } from 'react';
import { Menu, Search } from 'lucide-react';
import { Outlet, useLocation, useMatch, useNavigate } from 'react-router-dom';
import { Drawer } from '../common/Drawer';
import { SidebarNav } from './SidebarNav';
import { DesktopUpdateIndicator } from './DesktopUpdateIndicator';
import { StockReportLookup } from './StockReportLookup';
import { cn } from '../../utils/cn';
import { ThemeToggle } from '../theme/ThemeToggle';
import { UiLanguageToggle } from '../i18n/UiLanguageToggle';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

type ShellProps = {
  children?: React.ReactNode;
};

export const Shell: React.FC<ShellProps> = ({ children }) => {
  const [mobileOpen, setMobileOpen] = useState(false);
  const [lookupOpen, setLookupOpen] = useState(false);
  const mainContent = useRef<HTMLElement>(null);
  const collapsed = false;
  const { t } = useUiLanguage();
  const onHomePage = Boolean(useMatch('/'));
  const location = useLocation();
  const navigate = useNavigate();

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
    <div className="min-h-screen bg-background text-foreground">
      <a href="#main-content"
        onClick={(event) => { event.preventDefault(); mainContent.current?.focus(); }}
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[100] focus:rounded-lg focus:bg-card focus:px-4 focus:py-3 focus:text-foreground focus:outline-2 focus:outline-primary">
        {t('layout.skipToContent')}
      </a>
      <div className={cn(
        'fixed inset-x-0 z-40 flex items-start justify-between px-3',
        onHomePage ? 'top-0 bg-background py-3 lg:pointer-events-none lg:top-3 lg:bg-transparent lg:py-0' : 'pointer-events-none top-3',
      )}>
        <button
          type="button"
          onClick={(event) => {
            event.currentTarget.focus();
            setMobileOpen(true);
          }}
          className="pointer-events-auto inline-flex h-11 w-11 items-center justify-center rounded-xl border border-border/70 bg-card/85 text-secondary-text shadow-soft-card backdrop-blur-md transition-colors hover:bg-hover hover:text-foreground lg:hidden"
          aria-label={t('layout.openNav')}
          aria-haspopup="dialog"
          aria-expanded={mobileOpen}
        >
          <Menu className="h-5 w-5" aria-hidden="true" />
        </button>
        <div className="pointer-events-auto ml-auto flex items-center gap-2">
          <button type="button" onClick={(event) => { event.currentTarget.focus(); setLookupOpen(true); }}
            className="inline-flex h-11 shrink-0 items-center justify-center gap-2 rounded-xl border border-border/70 bg-card/85 px-3 text-secondary-text shadow-soft-card backdrop-blur-md transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary"
            aria-label={t('stockLookup.title')} aria-keyshortcuts="Control+K Meta+K" aria-haspopup="dialog" aria-expanded={lookupOpen}>
            <Search className="size-4" aria-hidden="true" />
            <span className="hidden text-sm lg:inline">{t('stockLookup.title')}</span>
            <kbd aria-hidden="true" className="hidden rounded bg-hover px-1.5 py-0.5 text-xs xl:inline">{/Mac|iPad|iPhone/.test(navigator.platform) ? '⌘ K' : 'Ctrl K'}</kbd>
          </button>
          <DesktopUpdateIndicator />
          <div className="flex items-center gap-2 lg:hidden">
            <UiLanguageToggle />
            <ThemeToggle />
          </div>
        </div>
      </div>

      <div className="mx-auto flex min-h-screen w-full max-w-[1680px] px-3 py-3 sm:px-4 sm:py-4 lg:px-5">
        <aside
          className={cn(
            'sticky top-3 z-40 hidden shrink-0 flex-col overflow-visible rounded-[1.5rem] border border-[var(--shell-sidebar-border)] bg-card/72 p-2.5 shadow-soft-card backdrop-blur-sm transition-[width] duration-200 lg:flex',
            'max-h-[calc(100vh-1.5rem)] self-start sm:top-4 sm:max-h-[calc(100vh-2rem)]',
            collapsed ? 'w-[64px]' : 'w-[136px]'
          )}
          aria-label={t('layout.desktopSidebar')}
        >
          <SidebarNav collapsed={collapsed} variant="rail" onNavigate={() => setMobileOpen(false)} />
        </aside>

        <main ref={mainContent} id="main-content" tabIndex={-1}
          className="min-h-0 min-w-0 flex-1 scroll-mt-16 pt-14 focus:outline-none lg:scroll-mt-0 lg:pl-3 lg:pt-0 touch-pan-y">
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
