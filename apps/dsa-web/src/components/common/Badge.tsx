import React from 'react';
import { cn } from '../../utils/cn';

type BadgeVariant = 'default' | 'success' | 'warning' | 'danger' | 'info' | 'history';

interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  children: React.ReactNode;
  variant?: BadgeVariant;
  size?: 'sm' | 'md';
  glow?: boolean;
  className?: string;
  style?: React.CSSProperties;
}

const variantStyles: Record<BadgeVariant, string> = {
  default: 'border-border bg-muted/70 text-secondary-text',
  success: 'border-success/25 bg-success/10 text-success',
  warning: 'border-warning/25 bg-warning/10 text-warning',
  danger: 'border-danger/25 bg-danger/10 text-danger',
  info: 'border-primary/25 bg-primary/10 text-primary',
  history: 'border-border bg-secondary text-secondary-text',
};

const glowStyles: Record<BadgeVariant, string> = {
  default: '',
  success: 'shadow-xs',
  warning: 'shadow-xs',
  danger: 'shadow-xs',
  info: 'shadow-xs',
  history: 'shadow-xs',
};

/**
 * Badge component with multiple semantic variants.
 */
export const Badge: React.FC<BadgeProps> = ({
  children,
  variant = 'default',
  size = 'sm',
  glow = false,
  className = '',
  style,
  ...rest
}) => {
  const sizeStyles = size === 'sm' ? 'px-2 py-0.5 text-xs' : 'px-2.5 py-0.5 text-sm';

  return (
    <span
      {...rest}
      style={style}
      className={cn(
        'inline-flex items-center gap-1 rounded-full border font-medium',
        sizeStyles,
        variantStyles[variant],
        glow && glowStyles[variant],
        className,
      )}
    >
      {children}
    </span>
  );
};
