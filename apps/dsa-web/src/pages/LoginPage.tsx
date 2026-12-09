import type React from 'react';
import { useState, useEffect, useRef } from 'react';
import { BarChart3, Lock, Loader2, ShieldCheck } from 'lucide-react';
import { Button, Input } from '../components/common';
import { UiLanguageToggle } from '../components/i18n/UiLanguageToggle';
import { ThemeToggle } from '../components/theme/ThemeToggle';
import { useNavigate, useSearchParams } from 'react-router-dom';
import type { ParsedApiError } from '../api/error';
import { isParsedApiError } from '../api/error';
import { useAuth } from '../hooks';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { SettingsAlert } from '../components/settings';
import { resolveLoginRedirect } from '../utils/loginRedirect';

const LoginPage: React.FC = () => {
  const { login, passwordSet, setupState } = useAuth();
  const { t } = useUiLanguage();
  const navigate = useNavigate();

  useEffect(() => {
    document.title = t('login.pageTitle');
  }, [t]);
  const [searchParams] = useSearchParams();
  const redirect = resolveLoginRedirect(searchParams.get('redirect'));

  const [password, setPassword] = useState('');
  const [passwordConfirm, setPasswordConfirm] = useState('');
  const [confirmMismatch, setConfirmMismatch] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | ParsedApiError | null>(null);
  const confirmationField = useRef<HTMLInputElement>(null);
  const errorSummary = useRef<HTMLDivElement>(null);

  const isFirstTime = setupState === 'no_password' || !passwordSet;

  useEffect(() => {
    if (confirmMismatch) confirmationField.current?.focus();
  }, [confirmMismatch]);

  useEffect(() => {
    if (error) errorSummary.current?.focus();
  }, [error]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isSubmitting) return;
    setError(null);
    if (isFirstTime && password !== passwordConfirm) {
      setConfirmMismatch(true);
      return;
    }
    setConfirmMismatch(false);
    setIsSubmitting(true);
    try {
      const result = await login(password, isFirstTime ? passwordConfirm : undefined);
      if (result.success) {
        navigate(redirect, { replace: true });
      } else {
        setError(result.error ?? t('login.loginFailed'));
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <main className="relative flex min-h-screen flex-col justify-center bg-[var(--login-bg-main)] px-4 py-12 font-sans selection:bg-[var(--login-accent-soft)] sm:px-6 lg:px-8">
      <div className="absolute right-4 top-4 z-30 flex items-center gap-2">
        <UiLanguageToggle />
        <ThemeToggle />
      </div>

      <div className="relative z-10 mx-auto w-full max-w-[420px]">
        <div className="mb-7 flex flex-col items-center text-center">
          <div className="mb-3.5 flex h-11 w-11 items-center justify-center rounded-xl bg-primary text-[hsl(var(--primary-foreground))] shadow-soft-card">
            <BarChart3 className="h-5 w-5" aria-hidden="true" />
          </div>
          <p className="text-xl font-semibold tracking-tight text-[var(--login-text-primary)]">
            Daily Stock Analysis
          </p>
          <p className="mt-1 text-xs font-medium uppercase tracking-[0.14em] text-[var(--login-text-muted)]">
            Research Workbench
          </p>
        </div>

        <div className="rounded-2xl border border-[var(--login-border-card)] bg-[var(--login-bg-card)] p-6 shadow-soft-card-strong sm:p-7">
          <div className="mb-6">
            <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight text-[var(--login-text-primary)]">
              {isFirstTime ? (
                <>
                  <ShieldCheck className="h-5 w-5 text-[var(--login-accent-text)]" aria-hidden="true" />
                  <span>{t('login.setupTitle')}</span>
                </>
              ) : (
                <>
                  <Lock className="h-4.5 w-4.5 text-[var(--login-accent-text)]" aria-hidden="true" />
                  <span>{t('login.adminLogin')}</span>
                </>
              )}
            </h1>
            <p className="mt-1.5 text-sm leading-6 text-[var(--login-text-secondary)]">
              {isFirstTime
                ? t('login.setupDescription')
                : t('login.loginDescription')}
            </p>
          </div>

          <form onSubmit={handleSubmit} className="space-y-5" aria-busy={isSubmitting}>
            {error && (
              <div ref={errorSummary} tabIndex={-1} className="rounded-xl focus-visible:outline-2 focus-visible:outline-[var(--login-accent-text)]">
                <SettingsAlert
                  title={isFirstTime ? t('login.setupFailed') : t('login.validationFailed')}
                  message={isParsedApiError(error) ? error.message : error}
                  variant="error"
                  className="!border-[var(--login-error-border)] !bg-[var(--login-error-bg)] !text-[var(--login-error-text)]"
                />
              </div>
            )}
            <div className="space-y-4">
              <Input
                id="password"
                type="password"
                appearance="login"
                allowTogglePassword
                iconType="password"
                label={isFirstTime ? t('login.adminPassword') : t('login.loginPassword')}
                placeholder={isFirstTime ? t('login.setupPasswordPlaceholder') : t('login.loginPasswordPlaceholder')}
                value={password}
                onChange={(e) => { setPassword(e.target.value); setConfirmMismatch(false); }}
                disabled={isSubmitting}
                required
                autoFocus
                autoComplete={isFirstTime ? 'new-password' : 'current-password'}
              />

              {isFirstTime && (
                <Input
                  id="passwordConfirm"
                  ref={confirmationField}
                  type="password"
                  appearance="login"
                  allowTogglePassword
                  iconType="password"
                  label={t('login.confirmPassword')}
                  placeholder={t('login.confirmPasswordPlaceholder')}
                  value={passwordConfirm}
                  onChange={(e) => { setPasswordConfirm(e.target.value); setConfirmMismatch(false); }}
                  error={confirmMismatch ? t('login.passwordMismatch') : undefined}
                  disabled={isSubmitting}
                  required
                  autoComplete="new-password"
                />
              )}
            </div>

            <Button
              type="submit"
              variant="primary"
              size="lg"
              className="h-11 w-full rounded-xl border-0 bg-[var(--login-brand-button-start)] font-medium text-[var(--login-button-text)] hover:bg-[var(--login-brand-button-start-hover)]"
              disabled={isSubmitting}
            >
              <span className="flex items-center justify-center gap-2">
                {isSubmitting ? (
                  <>
                    <Loader2 className="h-4 w-4 motion-safe:animate-spin" aria-hidden="true" />
                    <span>{isFirstTime ? t('login.setupSubmitting') : t('login.loginSubmitting')}</span>
                  </>
                ) : (
                  <span>{isFirstTime ? t('login.setupSubmit') : t('login.loginSubmit')}</span>
                )}
              </span>
            </Button>
          </form>
        </div>
      </div>
    </main>
  );
};

export default LoginPage;
