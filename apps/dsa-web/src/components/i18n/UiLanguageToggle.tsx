import type React from 'react';
import { Languages } from 'lucide-react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { cn } from '../../utils/cn';

type UiLanguageToggleVariant = 'default' | 'nav' | 'rail';

interface UiLanguageToggleProps {
  variant?: UiLanguageToggleVariant;
  collapsed?: boolean;
  wrapperClassName?: string;
  triggerClassName?: string;
  triggerActiveClassName?: string;
  iconClassName?: string;
  labelClassName?: string;
}

export const UiLanguageToggle: React.FC<UiLanguageToggleProps> = ({
  variant = 'default',
  collapsed = false,
  wrapperClassName,
  triggerClassName,
  iconClassName,
  labelClassName,
}) => {
  const { language, setLanguage, t } = useUiLanguage();
  const nextLanguage = language === 'zh' ? 'en' : 'zh';
  const isNavVariant = variant === 'nav';
  const isRailVariant = variant === 'rail';
  const label = language === 'zh' ? t('language.uiLanguage') : t('language.current');

  return (
    <div className={cn('relative', isRailVariant ? 'w-full' : '', wrapperClassName)}>
      <button
        type="button"
        onClick={() => setLanguage(nextLanguage)}
        className={cn(
          triggerClassName
            ? triggerClassName
            : isRailVariant
              ? 'flex h-[var(--nav-item-height)] w-full cursor-pointer items-center gap-2.5 rounded-xl border border-transparent px-3 text-sm leading-none text-secondary-text transition-colors hover:bg-[var(--nav-hover-bg)] hover:text-foreground'
              : isNavVariant
                ? 'group relative flex h-10 w-full cursor-pointer select-none items-center gap-2.5 rounded-xl border border-transparent px-3 text-sm text-secondary-text transition-colors hover:bg-hover hover:text-foreground'
                : 'inline-flex h-9 cursor-pointer items-center gap-2 rounded-lg border border-border bg-card px-2.5 text-sm text-secondary-text transition-colors hover:bg-hover hover:text-foreground',
          (isNavVariant || isRailVariant) && collapsed ? 'justify-center px-0' : ''
        )}
        aria-label={t('language.toggle')}
      >
        <Languages className={iconClassName ?? cn('shrink-0', isRailVariant || isNavVariant ? 'h-[18px] w-[18px]' : 'h-4 w-4')} aria-hidden="true" />
        {collapsed && (isRailVariant || isNavVariant) ? null : isRailVariant ? (
          <span className={labelClassName}>{label}</span>
        ) : isNavVariant ? (
          <span className={cn('truncate', labelClassName)}>{label}</span>
        ) : (
          <span className="hidden text-xs font-medium sm:inline">{label}</span>
        )}
      </button>
    </div>
  );
};
