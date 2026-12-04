import { fireEvent, render, screen, within } from '@testing-library/react';
import type React from 'react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../../contexts/UiLanguageContext';
import { ConfirmDialog } from '../ConfirmDialog';
import { Drawer } from '../Drawer';

function renderDialog(overrides: Partial<React.ComponentProps<typeof ConfirmDialog>> = {}) {
  const onConfirm = vi.fn();
  const onCancel = vi.fn();
  const result = render(
    <UiLanguageProvider>
      <ConfirmDialog
        isOpen
        title="确认操作"
        message="确认继续吗？"
        confirmText="确定"
        cancelText="取消"
        onConfirm={onConfirm}
        onCancel={onCancel}
        {...overrides}
      />
    </UiLanguageProvider>,
  );
  return { onConfirm, onCancel, ...result };
}

describe('ConfirmDialog', () => {
  it('disables confirm and cancel actions independently', () => {
    const { onConfirm, onCancel } = renderDialog({
      confirmDisabled: true,
      cancelDisabled: true,
    });

    fireEvent.click(screen.getByRole('button', { name: '确定' }));
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    fireEvent.click(document.body.lastElementChild as HTMLElement);

    expect(screen.getByRole('button', { name: '确定' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled();
    expect(onConfirm).not.toHaveBeenCalled();
    expect(onCancel).not.toHaveBeenCalled();
  });

  it('keeps the default confirm and cancel behavior when not disabled', () => {
    const { onConfirm, onCancel } = renderDialog();

    fireEvent.click(screen.getByRole('button', { name: '确定' }));
    fireEvent.click(screen.getByRole('button', { name: '取消' }));

    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it('keeps focus in the top modal and restores each opener when Escape closes it', () => {
    function StackedModals() {
      const [drawerOpen, setDrawerOpen] = useState(false);
      const [confirmOpen, setConfirmOpen] = useState(false);
      return <>
        <button type="button" onClick={() => setDrawerOpen(true)}>Open drawer</button>
        <Drawer isOpen={drawerOpen} ariaLabel="Details" onClose={() => setDrawerOpen(false)}>
          <button type="button" onClick={() => setConfirmOpen(true)}>Begin delete</button>
          <ConfirmDialog isOpen={confirmOpen} isDanger title="Delete entry" message="This removes the entry."
            confirmText="Delete" cancelText="Keep entry" onConfirm={() => setConfirmOpen(false)}
            onCancel={() => setConfirmOpen(false)} />
        </Drawer>
      </>;
    }

    render(<StackedModals />);
    const openDrawer = screen.getByRole('button', { name: 'Open drawer' });
    openDrawer.focus();
    fireEvent.click(openDrawer);

    const drawer = screen.getByRole('dialog', { name: 'Details' });
    const close = within(drawer).getByRole('button', { name: '关闭抽屉' });
    const beginDelete = within(drawer).getByRole('button', { name: 'Begin delete' });
    expect(close).toHaveFocus();
    fireEvent.keyDown(close, { key: 'Tab', shiftKey: true });
    expect(beginDelete).toHaveFocus();
    fireEvent.click(beginDelete);

    const dialog = screen.getByRole('alertdialog', { name: 'Delete entry' });
    const keep = within(dialog).getByRole('button', { name: 'Keep entry' });
    const remove = within(dialog).getByRole('button', { name: 'Delete' });
    expect(dialog).toHaveAccessibleDescription('This removes the entry.');
    expect(keep).toHaveFocus();
    fireEvent.keyDown(keep, { key: 'Tab', shiftKey: true });
    expect(remove).toHaveFocus();
    fireEvent.keyDown(remove, { key: 'Tab' });
    expect(keep).toHaveFocus();
    openDrawer.focus();
    expect(keep).toHaveFocus();

    fireEvent.keyDown(keep, { key: 'Escape' });
    expect(dialog).not.toBeInTheDocument();
    expect(drawer).toBeInTheDocument();
    expect(beginDelete).toHaveFocus();
    fireEvent.keyDown(beginDelete, { key: 'Escape' });
    expect(drawer).not.toBeInTheDocument();
    expect(openDrawer).toHaveFocus();
  });
});
