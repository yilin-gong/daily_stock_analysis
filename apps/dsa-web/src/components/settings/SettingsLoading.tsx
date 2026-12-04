import type React from 'react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

export const SettingsLoading: React.FC = () => {
  const { t } = useUiLanguage();
  return (
    <div role="status" className="motion-safe:animate-fade-in">
      <span className="sr-only">{t('common.loading')}</span>
      <div className="space-y-4" aria-hidden="true">
        {Array.from({ length: 6 }).map((_, index) => (
          <div key={index} className="rounded-[1.15rem] border settings-border bg-[var(--settings-surface)] p-4 shadow-soft-card">
            <div className="settings-skeleton-strong h-3 w-32 rounded" />
            <div className="settings-skeleton-soft mt-3 h-10 rounded-lg" />
          </div>
        ))}
      </div>
    </div>
  );
};
