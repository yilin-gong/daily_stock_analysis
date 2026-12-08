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
    <div className="min-h-screen flex flex-col items-center justify-center text-center px-4">
      {/* 404 */}
      <div className="relative mb-8">
        <span 
          className="text-8xl font-bold text-transparent bg-clip-text"
          style={{
            backgroundImage: 'linear-gradient(135deg, #00d4ff 0%, #a855f7 100%)',
          }}
        >
          404
        </span>
      </div>

      <h1 className="mb-2 text-2xl font-bold text-foreground">{t('notFound.title')}</h1>
      <p className="mb-8 text-secondary-text">{t('notFound.description')}</p>

      <Link to="/" className="btn-primary flex min-h-11 items-center gap-2">
        <Home className="size-4" aria-hidden="true" />
        {t('notFound.backHome')}
      </Link>
    </div>
  );
};

export default NotFoundPage;
