import { useLayoutEffect, useRef, type RefObject } from 'react';

interface ModalEntry {
  dialog: HTMLElement;
  dismiss: () => void;
  trigger: HTMLElement | null;
}

const openModals: ModalEntry[] = [];
let previousOverflow = '';

function canFocus(element: HTMLElement): boolean {
  return element.isConnected
    && !element.matches(':disabled, input[type="hidden"]')
    && !element.closest('[hidden], [inert], [aria-hidden="true"]')
    && (element.checkVisibility?.({ visibilityProperty: true }) ?? true);
}

function tabbableChildren(dialog: HTMLElement): HTMLElement[] {
  return [...dialog.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, summary, [tabindex], [contenteditable="true"]')]
    .filter((element) => element.tabIndex >= 0 && canFocus(element));
}

function focusDialog(dialog: HTMLElement, preferred?: HTMLElement | null) {
  const target = preferred
    ? canFocus(preferred) ? preferred : dialog
    : tabbableChildren(dialog)[0] ?? dialog;
  target.focus({ preventScroll: true });
}

function handleModalFocus(event: FocusEvent) {
  const dialog = openModals.at(-1)?.dialog;
  if (dialog && event.target instanceof Node && !dialog.contains(event.target)) {
    focusDialog(dialog);
  }
}

function handleModalKeyDown(event: KeyboardEvent) {
  const top = openModals.at(-1);
  if (!top) return;

  if (event.key === 'Escape') {
    event.preventDefault();
    event.stopImmediatePropagation();
    top.dismiss();
    return;
  }
  if (event.key !== 'Tab') return;

  const { dialog } = top;
  const tabbable = tabbableChildren(dialog);
  const first = tabbable[0];
  const last = tabbable.at(-1);
  const active = document.activeElement;
  if (!first || !last || active === dialog || !dialog.contains(active)
    || (event.shiftKey ? active === first : active === last)) {
    event.preventDefault();
    (event.shiftKey ? last ?? dialog : first ?? dialog).focus();
  }
}

/** Keep keyboard focus and Escape within the most recently opened modal. */
export function useModalFocus(
  open: boolean,
  dialogRef: RefObject<HTMLElement | null>,
  onDismiss: () => void,
  initialFocusRef?: RefObject<HTMLElement | null>,
) {
  const onDismissRef = useRef(onDismiss);
  useLayoutEffect(() => {
    onDismissRef.current = onDismiss;
  }, [onDismiss]);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;

    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const entry = { dialog, dismiss: () => onDismissRef.current(), trigger };
    if (openModals.length === 0) {
      previousOverflow = document.body.style.overflow;
      document.body.style.overflow = 'hidden';
      document.addEventListener('keydown', handleModalKeyDown, true);
      document.addEventListener('focusin', handleModalFocus, true);
    }
    openModals.push(entry);
    focusDialog(dialog, initialFocusRef?.current);

    return () => {
      const wasTop = openModals.at(-1) === entry;
      const index = openModals.indexOf(entry);
      if (index >= 0) {
        const next = openModals[index + 1];
        if (next?.trigger && dialog.contains(next.trigger)) next.trigger = entry.trigger;
        openModals.splice(index, 1);
      }
      if (openModals.length === 0) {
        document.removeEventListener('keydown', handleModalKeyDown, true);
        document.removeEventListener('focusin', handleModalFocus, true);
        document.body.style.overflow = previousOverflow;
      }
      if (!wasTop) return;

      const { trigger } = entry;
      const nextDialog = openModals.at(-1)?.dialog;
      if (trigger && canFocus(trigger) && (!nextDialog || nextDialog.contains(trigger))) {
        trigger.focus({ preventScroll: true });
      } else if (nextDialog) {
        focusDialog(nextDialog);
      }
    };
  }, [dialogRef, initialFocusRef, open]);
}
