import type React from 'react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { cn } from '../../utils/cn';

interface PageButtonProps {
  page: number | string;
  isActive?: boolean;
  disabled?: boolean;
  label?: string;
  onClick?: () => void;
  children?: React.ReactNode;
}

const PageButton: React.FC<PageButtonProps> = ({ page, isActive, disabled, label, onClick, children }) => {
  const isEllipsis = page === '...';

  if (isEllipsis) {
    return <span className="px-2 py-2 text-muted-text" aria-hidden="true">…</span>;
  }

  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={label}
      aria-current={isActive ? 'page' : undefined}
      className={cn(
        'inline-flex h-10 min-w-[2.5rem] items-center justify-center rounded-xl border px-3 text-sm font-medium tabular-nums transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-primary',
        isActive
          ? 'border-primary bg-primary text-primary-foreground shadow-xs'
          : 'border-border bg-card text-secondary-text hover:border-primary/40 hover:bg-hover hover:text-foreground',
        disabled ? 'cursor-not-allowed opacity-50' : 'cursor-pointer',
      )}
    >
      {children || page}
    </button>
  );
};

interface PaginationProps {
  currentPage: number;
  totalPages: number;
  onPageChange: (page: number) => void;
  className?: string;
}

/**
 * Pagination component with terminal-inspired styling.
 */
export const Pagination: React.FC<PaginationProps> = ({
  currentPage,
  totalPages,
  onPageChange,
  className = '',
}) => {
  const { language } = useUiLanguage();
  const copy = language === 'en' ? { nav: 'Pagination', prev: 'Previous page', next: 'Next page' }
    : { nav: '分页', prev: '上一页', next: '下一页' };
  if (totalPages <= 1) return null;

  // Build the page list with ellipsis placeholders.
  const getPageNumbers = (): (number | string)[] => {
    const pages: (number | string)[] = [];
    const delta = 2;

    for (let i = 1; i <= totalPages; i++) {
      if (
        i === 1 ||
        i === totalPages ||
        (i >= currentPage - delta && i <= currentPage + delta)
      ) {
        pages.push(i);
      } else if (pages[pages.length - 1] !== '...') {
        pages.push('...');
      }
    }

    return pages;
  };

  return (
    <nav aria-label={copy.nav} className={cn('flex flex-wrap items-center justify-center gap-2', className)}>
      {/* Previous page */}
      <PageButton
        page="prev"
        label={copy.prev}
        disabled={currentPage === 1}
        onClick={() => onPageChange(currentPage - 1)}
      >
        <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
        </svg>
      </PageButton>

      {/* Page numbers */}
      {getPageNumbers().map((page, index) => (
        <PageButton
          key={`${page}-${index}`}
          page={page}
          isActive={page === currentPage}
          onClick={() => typeof page === 'number' && onPageChange(page)}
        />
      ))}

      {/* Next page */}
      <PageButton
        page="next"
        label={copy.next}
        disabled={currentPage === totalPages}
        onClick={() => onPageChange(currentPage + 1)}
      >
        <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
        </svg>
      </PageButton>
    </nav>
  );
};
