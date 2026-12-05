import type React from 'react';
import { useState, useCallback, useRef, useEffect, useId } from 'react';
import { Badge, Button, ConfirmDialog, ScrollArea } from '../common';
import { DashboardPanelHeader, DashboardStateBlock } from '../dashboard';
import { StockBarItemComponent } from './StockBarItem';
import type { StockBarItem as StockBarItemType } from '../../types/analysis';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

interface StockBarProps {
  items: StockBarItemType[];
  isLoading: boolean;
  selectedStockCode?: string;
  selectedRecordId?: number;
  onItemClick: (recordId: number) => void;
  onDeleteStock?: (stockCode: string) => Promise<void> | void;
  isDeleting?: boolean;
  className?: string;
}

/**
 * 个股栏组件：以股票维度展示历史分析记录，每只股票只显示一条。
 * 大盘复盘可作为 MARKET 项参与展示，并按最近分析时间排序。
 */
export const StockBar: React.FC<StockBarProps> = ({
  items,
  isLoading,
  selectedStockCode,
  selectedRecordId,
  onItemClick,
  onDeleteStock,
  isDeleting = false,
  className = '',
}) => {
  const { t } = useUiLanguage();
  const isMarketReview = (code: string) => code === 'MARKET';
  const [selectedCodes, setSelectedCodes] = useState<Set<string>>(new Set());
  const [pendingDelete, setPendingDelete] = useState<StockBarItemType[]>([]);
  const [confirming, setConfirming] = useState(false);
  const [deleteFailure, setDeleteFailure] = useState<{ code: string; deleted: number } | null>(null);
  const deletionInFlight = useRef(false);
  const selectAllRef = useRef<HTMLInputElement>(null);
  const selectAllId = useId();

  const deletableItems = items;
  const selectedVisible = deletableItems.filter((item) => selectedCodes.has(item.stockCode));
  const selectedCount = selectedVisible.length;
  const allVisibleSelected = deletableItems.length > 0 && selectedCount === deletableItems.length;
  const someVisibleSelected = selectedCount > 0 && !allVisibleSelected;
  const pendingVisible = pendingDelete.filter(({ stockCode }) => items.some((item) => item.stockCode === stockCode));
  const dialogItems = confirming ? pendingDelete : pendingVisible;
  const pendingCount = dialogItems.length;
  const pendingScope = dialogItems.slice(0, 6).map((item) => item.stockCode).join(', ');
  const countSummary = pendingCount > 0 && dialogItems.every((item) => Number.isSafeInteger(item.analysisCount) && item.analysisCount >= 1)
    ? t('history.deleteStockCount', { reports: dialogItems.reduce((total, item) => total + item.analysisCount, 0) })
    : '';

  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = someVisibleSelected;
    }
  }, [someVisibleSelected]);

  const toggleCode = useCallback((code: string) => {
    setSelectedCodes((prev) => {
      const next = new Set(prev);
      if (next.has(code)) next.delete(code);
      else next.add(code);
      return next;
    });
  }, []);

  const toggleSelectAll = useCallback(() => {
    setSelectedCodes((prev) => {
      if (deletableItems.every((item) => prev.has(item.stockCode))) return new Set();
      return new Set(deletableItems.map((item) => item.stockCode));
    });
  }, [deletableItems]);

  const requestDelete = (itemsToDelete: StockBarItemType[]) => {
    setDeleteFailure(null);
    setPendingDelete(itemsToDelete);
  };

  const confirmDelete = async () => {
    if (!onDeleteStock || isDeleting || pendingVisible.length === 0 || deletionInFlight.current) return;
    deletionInFlight.current = true;
    setPendingDelete(pendingVisible);
    setConfirming(true);
    const deleted = new Set<string>();
    try {
      for (const { stockCode } of pendingVisible) {
        try {
          await onDeleteStock(stockCode);
          deleted.add(stockCode);
        } catch {
          setDeleteFailure({ code: stockCode, deleted: deleted.size });
          break;
        }
      }
    } finally {
      deletionInFlight.current = false;
      setConfirming(false);
      setPendingDelete([]);
      setSelectedCodes((previous) => new Set([...previous].filter((code) => !deleted.has(code))));
    }
  };

  return (
    <aside
      data-testid="home-stock-bar"
      className={`glass-card home-stock-scroll-shell flex min-h-0 flex-col ${className}`}
    >
      <ScrollArea
        viewportClassName="p-4 overscroll-y-contain touch-pan-y"
        testId="home-stock-bar-scroll"
      >
        <div className="mb-4 space-y-3">
          <DashboardPanelHeader
            className="mb-1"
            title={t('stockBar.title')}
            titleClassName="text-sm font-medium"
            leading={(
              <svg className="h-4 w-4 text-primary" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z" />
              </svg>
            )}
            headingClassName="items-center"
            actions={
              selectedCount > 0 ? (
                <Badge variant="info" size="sm" className="animate-in fade-in zoom-in duration-200">
                  {t('common.selectedCount', { count: selectedCount })}
                </Badge>
              ) : items.length > 0 ? (
                <span className="text-[11px] text-muted-text">{t('common.itemsCount', { count: items.length })}</span>
              ) : undefined
            }
          />

          {items.length > 0 && onDeleteStock && (
            <div className="flex items-center gap-2">
              <label
                className="flex flex-1 cursor-pointer items-center gap-2 rounded-lg px-2 py-1"
                htmlFor={selectAllId}
              >
                <input
                  id={selectAllId}
                  ref={selectAllRef}
                  type="checkbox"
                  checked={allVisibleSelected}
                  onChange={toggleSelectAll}
                  disabled={isDeleting}
                  aria-label={t('history.selectAllStockAria')}
                  className="h-3.5 w-3.5 cursor-pointer bg-transparent accent-primary focus:ring-primary/30 disabled:opacity-50"
                />
                <span className="text-[11px] text-muted-text select-none">{t('common.selectAllCurrent')}</span>
              </label>
              <Button
                variant="danger-subtle"
                size="xsm"
                onClick={() => requestDelete(selectedVisible)}
                disabled={selectedCount === 0 || isDeleting || confirming}
                isLoading={isDeleting || confirming}
                className="min-h-11 disabled:!border-transparent disabled:!bg-transparent"
              >
                {isDeleting ? t('common.deleting') : t('common.delete')}
              </Button>
            </div>
          )}
        </div>

        {deleteFailure && <p className="mb-3 text-sm text-danger" role="alert">
          {t(deleteFailure.deleted > 0 ? 'history.deleteStockPartial' : 'history.deleteStockFailed', deleteFailure)}
        </p>}
        {isLoading ? (
          <DashboardStateBlock
            loading
            compact
            title={t('stockBar.loading')}
          />
        ) : items.length === 0 ? (
          <DashboardStateBlock
            title={t('stockBar.emptyTitle')}
            description={t('stockBar.emptyDescription')}
            icon={(
              <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
            )}
          />
        ) : (
          <div className="space-y-1.5">
            {items.map((item) => {
              const code = item.stockCode || '';
              const isMarket = isMarketReview(code);
              const isSelected = selectedRecordId === item.id || selectedStockCode === code;
              const isChecked = selectedCodes.has(code);

              return (
                <div key={`${code}-${item.id}`} className="flex items-start gap-2 group">
                  {onDeleteStock && (
                    <label className="grid min-h-11 min-w-11 cursor-pointer place-items-center">
                      <input
                        type="checkbox"
                        aria-label={t('history.selectStockAria', { name: item.stockName || code, code })}
                        checked={isChecked}
                        onChange={() => toggleCode(code)}
                        disabled={isDeleting}
                        className="h-3.5 w-3.5 cursor-pointer rounded border-subtle-hover bg-transparent accent-primary focus:ring-primary/30 disabled:opacity-50"
                      />
                    </label>
                  )}
                  <StockBarItemComponent
                    item={item}
                    isViewing={isSelected}
                    onClick={onItemClick}
                    onDelete={onDeleteStock ? () => requestDelete([item]) : undefined}
                    isDeleting={isDeleting || confirming}
                    isMarketReview={isMarket}
                  />
                </div>
              );
            })}
          </div>
        )}
      </ScrollArea>
      <ConfirmDialog
        isOpen={pendingCount > 0}
        isDanger
        title={t('history.deleteStockTitle')}
        message={[
          t('history.deleteStockPrompt', { count: pendingCount, scope: pendingScope + (pendingCount > 6 ? '…' : '') }),
          countSummary,
        ].filter(Boolean).join(' ')}
        confirmText={confirming ? t('common.deleting') : t('common.delete')}
        confirmDisabled={isDeleting || confirming}
        cancelDisabled={confirming}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setPendingDelete([])}
      />
    </aside>
  );
};
