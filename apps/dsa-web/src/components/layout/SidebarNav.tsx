import React, { useState } from 'react';
import { Activity, BarChart3, Bell, BriefcaseBusiness, Database, Gauge, Home, LogOut, MessageSquareQuote, Search, Settings2 } from 'lucide-react';
import { NavLink, useLocation } from 'react-router-dom';
import { useAuth } from '../../contexts/AuthContext';
import { useAgentChatStore } from '../../stores/agentChatStore';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiTextKey } from '../../i18n/uiText';
import { cn } from '../../utils/cn';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { StatusDot } from '../common/StatusDot';
import { UiLanguageToggle } from '../i18n/UiLanguageToggle';
import { ThemeToggle } from '../theme/ThemeToggle';

type SidebarNavProps = {
  collapsed?: boolean;
  onNavigate?: () => void;
  variant?: 'default' | 'rail';
};

type NavItem = {
  key: string;
  labelKey: UiTextKey;
  to: string;
  icon: React.ComponentType<{ className?: string }>;
  exact?: boolean;
  badge?: 'completion';
};

const NAV_ITEMS: NavItem[] = [
  { key: 'home', labelKey: 'layout.nav.home', to: '/', icon: Home, exact: true },
  { key: 'chat', labelKey: 'layout.nav.chat', to: '/chat', icon: MessageSquareQuote, badge: 'completion' },
  { key: 'screening', labelKey: 'layout.nav.screening', to: '/screening', icon: Search },
  { key: 'portfolio', labelKey: 'layout.nav.portfolio', to: '/portfolio', icon: BriefcaseBusiness },
  { key: 'decision-signals', labelKey: 'layout.nav.decisionSignals', to: '/decision-signals', icon: Activity },
  { key: 'backtest', labelKey: 'layout.nav.backtest', to: '/backtest', icon: BarChart3 },
  { key: 'alerts', labelKey: 'layout.nav.alerts', to: '/alerts', icon: Bell },
  { key: 'data', labelKey: 'layout.nav.dataCenter', to: '/data', icon: Database },
  { key: 'usage', labelKey: 'layout.nav.usage', to: '/usage', icon: Gauge },
  { key: 'settings', labelKey: 'layout.nav.settings', to: '/settings', icon: Settings2 },
];

export const SidebarNav: React.FC<SidebarNavProps> = ({ collapsed = false, onNavigate, variant = 'default' }) => {
  const { authEnabled, logout } = useAuth();
  const location = useLocation();
  const { t } = useUiLanguage();
  const completionBadge = useAgentChatStore((state) => state.completionBadge);
  const [showLogoutConfirm, setShowLogoutConfirm] = useState(false);
  const isRail = variant === 'rail';
  const itemBaseClass = cn(
    'group relative flex h-[var(--nav-item-height)] w-full cursor-pointer items-center overflow-hidden rounded-xl border border-transparent text-[0.875rem] leading-none text-secondary-text transition-colors duration-150',
    collapsed
      ? 'justify-center px-0'
      : 'justify-start gap-2.5 px-[var(--nav-item-padding-x)]'
  );
  const itemInteractiveClass = cn(
    itemBaseClass,
    'hover:bg-[var(--nav-hover-bg)] hover:text-foreground focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary'
  );
  const itemActiveClass = cn(
    'bg-[var(--nav-active-bg)] font-medium text-[hsl(var(--primary))]',
    !collapsed && 'before:absolute before:bottom-2 before:left-0 before:top-2 before:w-[3px] before:rounded-r-full before:bg-[var(--nav-indicator-bg)]'
  );
  const itemIconClass = 'h-[18px] w-[18px] shrink-0';
  const itemLabelClass = 'truncate';

  return (
    <div className={cn('flex h-full min-h-0 w-full flex-col')}>
      <div
        className={cn(
          'flex shrink-0 items-center pb-4 pt-0.5',
          collapsed ? 'justify-center px-0' : 'gap-2.5 px-2'
        )}
      >
        <div
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-primary text-[hsl(var(--primary-foreground))] shadow-xs"
        >
          <BarChart3 className="h-[17px] w-[17px]" aria-hidden="true" />
        </div>
        {!collapsed ? (
          <div className="min-w-0 leading-tight">
            <p className="truncate text-[0.95rem] font-semibold tracking-tight text-foreground">DSA</p>
            <p className="truncate text-[11px] text-muted-text">Research Desk</p>
          </div>
        ) : null}
      </div>

      <nav className={cn('flex flex-1 flex-col gap-0.5', isRail ? 'min-h-0 overflow-y-auto' : '')} aria-label={t('layout.mainNav')}>
        {NAV_ITEMS.map(({ key, labelKey, to, icon: Icon, exact, badge }) => {
          const label = t(labelKey);
          return (
            <NavLink
              key={key}
              to={to}
              end={exact}
              onClick={onNavigate}
              aria-label={label}
              className={({ isActive }) =>
                cn(
                  itemInteractiveClass,
                  'shrink-0',
                  isActive ? itemActiveClass : ''
                )
              }
            >
              {({ isActive }) => (
                <>
                  <Icon className={cn(itemIconClass, isActive ? 'text-[var(--nav-icon-active)]' : 'text-current opacity-80 group-hover:opacity-100')} aria-hidden="true" />
                  {!collapsed ? <span className={itemLabelClass}>{label}</span> : null}
                  {badge === 'completion' && completionBadge ? (
                    <StatusDot
                      tone="info"
                      data-testid="chat-completion-badge"
                      className={cn(
                        'absolute border-2 border-card',
                        collapsed ? 'right-2 top-2' : 'right-2.5'
                      )}
                      aria-label={t('layout.newChatMessage')}
                    />
                  ) : null}
                </>
              )}
            </NavLink>
          );
        })}
      </nav>

      <div className="mt-2.5 flex shrink-0 flex-col gap-0.5 border-t border-border/75 pt-2.5">
        <ThemeToggle
          variant={isRail ? 'rail' : 'nav'}
          collapsed={collapsed}
          wrapperClassName="w-full"
          triggerClassName={itemInteractiveClass}
          triggerActiveClassName={itemActiveClass}
          iconClassName={itemIconClass}
          labelClassName={itemLabelClass}
        />
        <UiLanguageToggle
          variant={isRail ? 'rail' : 'nav'}
          collapsed={collapsed}
          wrapperClassName="w-full"
          triggerClassName={itemInteractiveClass}
          iconClassName={itemIconClass}
          labelClassName={itemLabelClass}
        />
      </div>

      {authEnabled ? (
        <button
          type="button"
          aria-label={t('layout.logout')}
          onClick={() => setShowLogoutConfirm(true)}
          className={cn(
            itemInteractiveClass,
            'mt-1 shrink-0 text-secondary-text hover:text-danger'
          )}
        >
          <LogOut className={itemIconClass} aria-hidden="true" />
          {!collapsed ? <span className={itemLabelClass}>{t('layout.logout')}</span> : null}
        </button>
      ) : null}

      <ConfirmDialog
        isOpen={showLogoutConfirm}
        title={t('layout.logoutTitle')}
        message={t(/^\/settings\/?$/.test(location.pathname) ? 'layout.logoutSettingsMessage' : 'layout.logoutMessage')}
        confirmText={t('layout.logoutConfirm')}
        cancelText={t('common.cancel')}
        isDanger
        onConfirm={() => {
          setShowLogoutConfirm(false);
          onNavigate?.();
          void logout();
        }}
        onCancel={() => setShowLogoutConfirm(false)}
      />
    </div>
  );
};
