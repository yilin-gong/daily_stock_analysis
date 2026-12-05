import { createPortal } from 'react-dom';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { Drawer } from '../common';
import { SessionCandlestickPanel, type SessionSelection } from '../report/SessionCandlestickPanel';

export type { WatchlistMarketSession } from '../../api/watchlistSessionChart';

export interface WatchlistSessionChartProps extends SessionSelection {
  stockName?: string | null;
  sessionDate: string;
  onDateChange?: (sessionDate: string) => void;
  onClose: () => void;
}

export function WatchlistSessionChart({ stockCode, stockName, onClose, ...selection }: WatchlistSessionChartProps) {
  const { language } = useUiLanguage();
  const title = language === 'zh' ? '时段K线' : 'Session candlestick chart';
  const name = stockName?.trim();
  const instrument = name && name.toUpperCase() !== stockCode.toUpperCase() ? `${name} (${stockCode})` : stockCode;
  return createPortal(
    <Drawer isOpen onClose={onClose} title={`${title} · ${instrument}`} width="max-w-4xl" zIndex={100}>
      <SessionCandlestickPanel stockCode={stockCode} {...selection} />
    </Drawer>, document.body,
  );
}
