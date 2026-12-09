import type React from 'react';
import { useEffect } from 'react';
import { Home } from 'lucide-react';
import { Link } from 'react-router-dom';
import { useUiLanguage } from '../contexts/UiLanguageContext';

const NotFoundPage: React.FC = () => {
  const { t } = useUiLanguage();

  // Set page title
  useEffect(() => {
    document.title = t('notFound.pageTitle');
  }, [t]);

  return (
    <div className="flex min-h-[70vh] flex-col items-center justify-center px-4 text-center">
      <div className="mb-5">
        <span className="font-mono text-7xl font-semibold tracking-tight tabular-nums text-primary sm:text-8xl">
          404
        </span>
      </div>

      <h1 className="mb-2 text-2xl font-semibold tracking-tight text-foreground">{t('notFound.title')}</h1>
      <p className="mb-7 max-w-md text-sm leading-6 text-secondary-text">{t('notFound.description')}</p>

      <Link to="/" className="btn-primary flex min-h-11 items-center gap-2">
        <Home className="size-4" aria-hidden="true" />
        {t('notFound.backHome')}
      </Link>
    </div>
  );
};

export default NotFoundPage;
