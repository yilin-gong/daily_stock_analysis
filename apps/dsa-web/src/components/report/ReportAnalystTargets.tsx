import { useEffect, useId, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { stocksApi, type AnalystPriceTargets } from '../../api/stocks';
import type { ReportLanguage } from '../../types/analysis';
import { areStockCodesEquivalent } from '../../utils/stockCode';
import { Card } from '../common';

const TEXT = {
  zh: {
    title: '分析师目标价', live: '最新市场预期', mean: '平均目标价', median: '中位数', low: '最低', high: '最高',
    count: '参与目标价预测的分析师', checkedAt: '数据获取日期', asOf: '来源更新日期', loading: '正在核对目标价…',
    empty: '数据源暂未提供可核实的目标价。', na: '该标的不适用个股目标价。', wait: '数据源仍在更新目标价。',
    stale: '本次显示最近一次成功获取的数据。', retry: '重新查看', source: '查看来源', noCurrency: '来源未注明币种',
  },
  en: {
    title: 'Analyst price targets', live: 'Latest market estimates', mean: 'Mean target', median: 'Median', low: 'Low', high: 'High',
    count: 'Analysts contributing targets', checkedAt: 'Retrieved', asOf: 'Source updated', loading: 'Checking price targets…',
    empty: 'No verified price targets are available.', na: 'Single-stock price targets do not apply to this instrument.', wait: 'Price targets are still updating.',
    stale: 'Showing the most recent successful observation.', retry: 'Check again', source: 'View source', noCurrency: 'Currency not reported',
  },
  ko: {
    title: '애널리스트 목표주가', live: '최신 시장 전망', mean: '평균 목표가', median: '중앙값', low: '최저', high: '최고',
    count: '목표가를 제시한 애널리스트', checkedAt: '조회일', asOf: '출처 갱신일', loading: '목표가 확인 중…',
    empty: '확인 가능한 목표가가 없습니다.', na: '이 종목에는 개별 주식 목표가가 적용되지 않습니다.', wait: '목표가를 갱신 중입니다.',
    stale: '최근 조회에 성공한 수치입니다.', retry: '다시 확인', source: '출처 보기', noCurrency: '통화 미제공',
  },
};

function sameSymbol(left: string, right: string) {
  const canonical = (value: string) => value.toUpperCase().replace(/\.US$/, '').replace('-', '.');
  return areStockCodesEquivalent(canonical(left), canonical(right));
}

function displayDate(raw: string, lang: string) {
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
  const value = new Date(raw);
  return Number.isNaN(value.getTime()) ? null : value.toLocaleDateString(lang, { timeZone: 'America/New_York' });
}

export function ReportAnalystTargets({ symbol, language }: { symbol: string; language: ReportLanguage }) {
  const copy = TEXT[language];
  const id = useId();
  const [open, setOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [record, setRecord] = useState<AnalystPriceTargets | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const read = async (poll: number) => {
      try {
        const result = await stocksApi.analystPriceTargets(symbol, controller.signal);
        if (controller.signal.aborted) return;
        if (!result?.stock_code || !sameSymbol(result.stock_code, symbol)) throw new Error();
        setRecord(result);
        setError(false);
        if ((result.refresh_pending || result.status === 'pending') && poll < 2) {
          timer = setTimeout(() => void read(poll + 1), poll === 0 ? 2500 : 6500);
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      }
    };
    void read(0);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [open, symbol, attempt]);

  const visible = record?.status === 'ready' || record?.status === 'stale';
  const unit = record?.currency && /^[A-Z]{3}$/.test(record.currency) ? record.currency : null;
  const format = new Intl.NumberFormat(language, { maximumFractionDigits: 2, minimumFractionDigits: 2 });
  const fetchAgain = () => { setError(false); setAttempt((value) => value + 1); };
  return (
    <Card variant="bordered" padding="sm" className="home-panel-card text-left">
      <button type="button" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(!open)}
        className="flex w-full items-center justify-between gap-3 text-left font-semibold text-foreground">
        {copy.title}<ChevronDown aria-hidden="true" size={16} className={open ? 'rotate-180' : ''} />
      </button>
      {open && <div id={id} className="mt-3 space-y-3 text-sm text-secondary-text">
        {visible && record && <>
          <p>{copy.live} · {unit ?? copy.noCurrency}</p>
          <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {(['mean', 'median', 'low', 'high'] as const).map((key) => {
              const value = record[key];
              return typeof value === 'number' && Number.isFinite(value) && value > 0
                ? <div key={key}><dt className="text-xs">{copy[key]}</dt><dd className="font-mono font-semibold text-foreground">{format.format(value)}</dd></div> : null;
            })}
          </dl>
          {record.analyst_count != null && record.analyst_count > 0 && <p>{copy.count} · {record.analyst_count}</p>}
          <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
            {record.provider_as_of && <span>{copy.asOf} · {displayDate(record.provider_as_of, language)}</span>}
            {record.fetched_at && <span>{copy.checkedAt} · {displayDate(record.fetched_at, language)}</span>}
            {record.source_url?.startsWith('https://') && <a href={record.source_url} target="_blank" rel="noopener noreferrer" className="underline">
              {copy.source} · {record.source === 'yfinance' ? 'Yahoo Finance' : record.source}
            </a>}
          </p>
        </>}
        {record?.status === 'stale' && <p>{copy.stale}</p>}
        {(!visible || error) && <p role="status">{error ? copy.empty : record?.status === 'not_applicable' ? copy.na
          : record?.status === 'pending' ? copy.wait : record ? copy.empty : copy.loading}</p>}
        {(error || record?.status === 'pending' || record?.status === 'unavailable') &&
          <button type="button" onClick={fetchAgain} className="underline">{copy.retry}</button>}
      </div>}
    </Card>
  );
}
