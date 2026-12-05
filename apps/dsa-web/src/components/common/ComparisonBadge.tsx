import { ArrowDown, ArrowUp, Minus } from 'lucide-react';
import styles from './ComparisonBadge.module.css';

const ICON = { above: ArrowUp, below: ArrowDown, equal: Minus };

export type ComparisonDirection = keyof typeof ICON;

export function ComparisonBadge({ direction, label }: { direction: ComparisonDirection; label: string }) {
  const Icon = ICON[direction];
  return (
    <span className={styles.badge} data-comparison={direction}>
      <Icon size={12} aria-hidden="true" focusable="false" />
      {label}
    </span>
  );
}
