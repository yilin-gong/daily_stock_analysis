import type React from 'react';
import { useId, useRef } from 'react';
import { createPortal } from 'react-dom';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { useModalFocus } from './useModalFocus';

interface ConfirmDialogProps {
  isOpen: boolean;
  title: string;
  message: string;
  confirmText?: string;
  cancelText?: string;
  confirmDisabled?: boolean;
  cancelDisabled?: boolean;
  isDanger?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * Generic confirmation dialog component.
 * Style is consistent with ChatPage.
 */
export const ConfirmDialog: React.FC<ConfirmDialogProps> = ({
  isOpen,
  title,
  message,
  confirmText,
  cancelText,
  confirmDisabled = false,
  cancelDisabled = false,
  isDanger = false,
  onConfirm,
  onCancel,
}) => {
  const { t } = useUiLanguage();
  const titleId = useId();
  const messageId = `${titleId}-description`;
  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const handleCancel = () => {
    if (!cancelDisabled) onCancel();
  };
  useModalFocus(isOpen, dialogRef, handleCancel, cancelRef);

  if (!isOpen) return null;

  const dialog = (
    <div
      className="fixed inset-0 z-[150] flex items-center justify-center bg-[var(--page-drawer-overlay-bg)] backdrop-blur-xs transition-all"
      onClick={handleCancel}
    >
      <div
        ref={dialogRef}
        role={isDanger ? 'alertdialog' : 'dialog'}
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={messageId}
        tabIndex={-1}
        className="mx-4 w-full max-w-sm rounded-2xl border border-border bg-card p-6 shadow-soft-card-strong motion-safe:animate-in motion-safe:fade-in motion-safe:zoom-in duration-200"
        onClick={(e) => e.stopPropagation()}
      >
        <h2 id={titleId} className="mb-2 text-base font-semibold tracking-tight text-foreground">{title}</h2>
        <p id={messageId} className="mb-6 text-sm leading-relaxed text-secondary-text">
          {message}
        </p>
        <div className="flex justify-end gap-2.5">
          <button
            ref={cancelRef}
            type="button"
            onClick={onCancel}
            disabled={cancelDisabled}
            className="min-h-10 cursor-pointer rounded-xl border border-border bg-card px-4 py-2 text-sm font-medium text-secondary-text transition-colors hover:bg-hover hover:text-foreground disabled:cursor-not-allowed disabled:opacity-55"
          >
            {cancelText ?? t('common.cancel')}
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={confirmDisabled}
            className={`min-h-10 cursor-pointer rounded-xl px-4 py-2 text-sm font-medium transition-colors ${
              isDanger
                ? 'bg-danger text-destructive-foreground hover:brightness-105'
                : 'bg-primary text-primary-foreground hover:brightness-105'
            } disabled:cursor-not-allowed disabled:opacity-55`}
          >
            {confirmText ?? t('common.confirm')}
          </button>
        </div>
      </div>
    </div>
  );

  return createPortal(dialog, document.body);
};
