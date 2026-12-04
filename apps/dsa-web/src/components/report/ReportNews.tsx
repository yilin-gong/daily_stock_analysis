import type React from 'react';
import { useState, useEffect, useCallback, useRef } from 'react';
import type { ParsedApiError } from '../../api/error';
import { getParsedApiError } from '../../api/error';
import { ApiErrorAlert, Card } from '../common';
import { DashboardPanelHeader, DashboardStateBlock } from '../dashboard';
import { historyApi } from '../../api/history';
import type { NewsIntelItem, ReportLanguage } from '../../types/analysis';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';

interface ReportNewsProps {
  recordId?: number;  // 分析历史记录主键 ID
  limit?: number;
  language?: ReportLanguage;
}

const NEWS_SOURCE_TEXT = {
  zh: {
    sourceLabel: '已保存',
    sourceHint: '显示与本次报告关联的资讯。分析使用的内容见输入数据块。',
    reload: '重新读取',
    empty: '这份报告没有保存相关资讯。',
  },
  en: {
    sourceLabel: 'Saved',
    sourceHint: 'Shows news linked to this report. See Input Blocks for the evidence used in the analysis.',
    reload: 'Reload saved news',
    empty: 'No related news was saved with this report.',
  },
  ko: {
    sourceLabel: '저장됨',
    sourceHint: '이 리포트에 연결된 뉴스를 표시합니다. 분석에 사용한 자료는 입력 데이터 블록에서 확인할 수 있습니다.',
    reload: '저장된 뉴스 다시 불러오기',
    empty: '이 리포트에 저장된 관련 뉴스가 없습니다.',
  },
} as const;

/**
 * 资讯区组件 - 终端风格
 */
export const ReportNews: React.FC<ReportNewsProps> = ({ recordId, limit = 8, language = 'zh' }) => (
  recordId ? <ReportNewsPanel key={`${recordId}:${limit}`} recordId={recordId} limit={limit} language={language} /> : null
);

function ReportNewsPanel({ recordId, limit, language }: Required<ReportNewsProps>) {
  const reportLanguage = normalizeReportLanguage(language);
  const text = getReportText(reportLanguage);
  const sourceText = NEWS_SOURCE_TEXT[reportLanguage];
  const [isLoading, setIsLoading] = useState(true);
  const [items, setItems] = useState<NewsIntelItem[]>([]);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const requestGeneration = useRef(0);

  const fetchNews = useCallback(async () => {
    const generation = ++requestGeneration.current;
    setIsLoading(true);
    setError(null);

    try {
      const response = await historyApi.getNews(recordId, limit);
      if (generation === requestGeneration.current) setItems(response.items || []);
    } catch (err) {
      if (generation === requestGeneration.current) setError(getParsedApiError(err));
    } finally {
      if (generation === requestGeneration.current) setIsLoading(false);
    }
  }, [recordId, limit]);

  useEffect(() => {
    void fetchNews();
    return () => { requestGeneration.current += 1; };
  }, [fetchNews]);

  return (
    <Card variant="bordered" padding="md" className="home-panel-card">
      <DashboardPanelHeader
        eyebrow={text.newsFeed}
        title={text.relatedNews}
        actions={(
          <div className="flex items-center gap-2">
            {isLoading ? (
              <div className="home-spinner h-3.5 w-3.5 animate-spin border-2" aria-hidden="true" />
            ) : null}
            <span className="home-accent-chip px-2 py-0.5 text-xs text-muted-text">
              {sourceText.sourceLabel}
            </span>
            <button
              type="button"
              onClick={() => void fetchNews()}
              disabled={isLoading}
              className="home-accent-link min-h-8 text-xs disabled:opacity-65"
            >
              {sourceText.reload}
            </button>
          </div>
        )}
      />
      <p className="mb-3 text-xs leading-5 text-muted-text">
        {sourceText.sourceHint}
      </p>

      {error && !isLoading && (
        <ApiErrorAlert
          error={error}
          actionLabel={text.retry}
          onAction={() => void fetchNews()}
          dismissLabel={text.dismiss}
        />
      )}

      {isLoading && items.length === 0 && (
        <DashboardStateBlock
          compact
          loading
          title={text.loadingNews}
        />
      )}

      {!isLoading && !error && items.length === 0 && (
        <DashboardStateBlock
          compact
          title={text.noNews}
          description={sourceText.empty}
          icon={(
            <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5} d="M19 14l-7-7m0 0l-7 7m7-7v18" />
            </svg>
          )}
        />
      )}

      {items.length > 0 && (
        <div aria-busy={isLoading} className="space-y-3 text-left">
          {items.map((item, index) => (
            <div
              key={`${item.title}-${index}`}
              className="home-subpanel home-news-item group p-4"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex-1 min-w-0 text-left">
                  <p className="home-news-title text-sm font-medium leading-6 text-foreground text-left">
                    {item.title}
                  </p>
                  {item.snippet && (
                    <p className="home-news-snippet mt-2 text-sm leading-6 text-secondary-text text-left overflow-hidden [display:-webkit-box] [-webkit-line-clamp:3] [-webkit-box-orient:vertical]">
                      {item.snippet}
                    </p>
                  )}
                </div>
                {item.url && (
                  <a
                    href={item.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="home-accent-pill-link shrink-0 whitespace-nowrap px-2.5 py-1 text-xs"
                    aria-label={`${text.openLink} ${item.title}`}
                  >
                    {text.openLink}
                    <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        strokeWidth={2}
                        d="M14 3h7m0 0v7m0-7L10 14"
                      />
                    </svg>
                  </a>
                )}
              </div>
            </div>
          ))}

        </div>
      )}
    </Card>
  );
}
