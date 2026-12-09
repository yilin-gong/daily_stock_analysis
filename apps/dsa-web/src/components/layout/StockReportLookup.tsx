import { useDeferredValue, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { Search, X } from 'lucide-react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { useStockIndex } from '../../hooks/useStockIndex';
import { searchStocks } from '../../utils/searchStocks';
import { stockReportLookupCode } from '../../utils/stockReportLookup';
import { useModalFocus } from '../common/useModalFocus';

type Props = { onClose: () => void; onSelect: (stockCode: string) => void };

export function StockReportLookup({ onClose, onSelect }: Props) {
  const { t } = useUiLanguage();
  const { index, loading } = useStockIndex();
  const heading = useId();
  const resultsId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  const resultRefs = useRef<Array<HTMLLIElement | null>>([]);
  const [query, setQuery] = useState('');
  const [highlight, setHighlight] = useState(-1);
  const deferredQuery = useDeferredValue(query);
  const suggestions = useMemo(() => searchStocks(deferredQuery, index), [deferredQuery, index]);
  const options = query === deferredQuery ? suggestions : [];
  const selected = options[highlight];
  const exactMatch = options.find((entry) => entry.matchType === 'exact');
  const code = selected?.canonicalCode ?? exactMatch?.canonicalCode ?? stockReportLookupCode(query);
  useModalFocus(true, dialogRef, onClose, inputRef);

  useEffect(() => {
    if (selected) resultRefs.current[highlight]?.scrollIntoView?.({ block: 'nearest' });
  }, [highlight, selected]);

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing) {
      if (event.key === 'Enter') event.preventDefault();
      return;
    }
    if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && options.length > 0) {
      event.preventDefault();
      setHighlight((current) => {
        if (event.key === 'ArrowDown') return (current + 1) % options.length;
        return current <= 0 ? options.length - 1 : current - 1;
      });
    }
  }

  return (
    <div className="fixed inset-0 z-[130] flex items-start justify-center overflow-y-auto bg-[var(--page-drawer-overlay-bg)] px-3 pt-[min(12vh,6rem)] backdrop-blur-xs" role="presentation" onClick={onClose}>
      <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby={heading} tabIndex={-1}
        className="mb-4 w-full max-w-xl rounded-2xl border border-border bg-card p-4 shadow-soft-card-strong sm:p-5"
        onClick={(event) => event.stopPropagation()}>
        <div className="flex items-center justify-between gap-3">
          <h2 id={heading} className="text-base font-semibold tracking-tight text-foreground">{t('stockLookup.title')}</h2>
          <button type="button" onClick={onClose} aria-label={t('common.close')} className="inline-flex size-9 shrink-0 cursor-pointer items-center justify-center rounded-lg text-secondary-text transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-2 focus-visible:outline-primary">
            <X className="size-4.5" aria-hidden="true" />
          </button>
        </div>
        <form className="mt-3 flex gap-2" onSubmit={(event) => {
          event.preventDefault();
          if (code) onSelect(code);
        }}>
          <div className="relative min-w-0 flex-1">
            <Search className="pointer-events-none absolute left-3 top-3.5 size-4 text-muted-text" aria-hidden="true" />
            <input ref={inputRef} type="text" role="combobox" aria-label={t('home.stockSearchLabel')}
              aria-autocomplete="list" aria-expanded={options.length > 0} aria-controls={options.length ? resultsId : undefined}
              aria-activedescendant={selected ? `${resultsId}-${highlight}` : undefined}
              autoComplete="off" maxLength={80}
              placeholder={t(import.meta.env.VITE_DSA_DEFAULT_MARKET === 'us' ? 'home.usSearch' : 'home.placeholder')} value={query}
              onChange={(event) => { setQuery(event.target.value); setHighlight(-1); }} onKeyDown={handleKeyDown}
              className="input-surface input-focus-glow h-11 w-full rounded-xl border bg-transparent pl-9 pr-3 text-sm text-foreground" />
          </div>
          <button type="submit" disabled={!code} className="btn-primary min-h-11 shrink-0 px-4 text-sm disabled:cursor-not-allowed disabled:opacity-45">{t('stockLookup.open')}</button>
        </form>
        {options.length > 0 ? (
          <ul id={resultsId} role="listbox" aria-label={t('stockLookup.results')} className="mt-3 max-h-[min(46vh,21rem)] divide-y divide-border/50 overflow-y-auto rounded-xl border border-border/70 bg-background/50 p-1">
            {options.map((entry, index) => (
              <li key={entry.canonicalCode} id={`${resultsId}-${index}`} role="option" aria-selected={index === highlight}
                aria-label={`${entry.displayCode} ${entry.nameZh} ${entry.market}`}
                ref={(node) => { resultRefs.current[index] = node; }}
                onPointerDown={(event) => { if (event.pointerType === 'mouse') event.preventDefault(); }}
                onClick={() => onSelect(entry.canonicalCode)}
                className="flex min-h-11 cursor-pointer items-center gap-3 rounded-lg px-3 py-2 text-sm transition-colors hover:bg-hover aria-selected:bg-primary/10">
                <span className="shrink-0 font-mono font-semibold tabular-nums text-foreground">{entry.displayCode}</span>
                <span className="min-w-0 flex-1 truncate text-secondary-text">{entry.nameZh}</span>
                <span className="shrink-0 rounded-md border border-border/70 bg-card px-1.5 py-0.5 font-mono text-[11px] text-muted-text">{entry.market}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p role="status" className="mt-3 text-xs leading-5 text-secondary-text">
            {t(!query.trim() || code ? 'stockLookup.hint' : loading || query !== deferredQuery ? 'stockLookup.searching' : 'stockLookup.noMatches')}
          </p>
        )}
      </div>
    </div>
  );
}
