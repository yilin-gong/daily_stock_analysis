import type React from 'react';
import { cn } from '../../utils/cn';

interface PageHeaderProps {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: React.ReactNode;
  className?: string;
}

export const PageHeader: React.FC<PageHeaderProps> = ({
  eyebrow,
  title,
  description,
  actions,
  className = '',
}) => {
  return (
    <header className={cn('rounded-2xl border border-border bg-card px-5 py-4 shadow-soft-card sm:px-6 sm:py-5', className)}>
      <div className="flex flex-col gap-3.5 md:flex-row md:items-end md:justify-between">
        <div className="min-w-0">
          {eyebrow ? <span className="label-uppercase mb-1.5">{eyebrow}</span> : null}
          <h1 className="text-xl font-semibold tracking-tight text-foreground md:text-2xl">{title}</h1>
          {description ? <p className="mt-1.5 max-w-2xl text-sm leading-6 text-secondary-text">{description}</p> : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
    </header>
  );
};
