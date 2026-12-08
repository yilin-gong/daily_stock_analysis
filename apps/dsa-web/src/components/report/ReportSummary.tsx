import React from 'react';
import type { AnalysisResult, AnalysisReport } from '../../types/analysis';
import { ReportOverview } from './ReportOverview';
import { ReportStrategy } from './ReportStrategy';
import { ReportNews } from './ReportNews';
import { ReportDetails } from './ReportDetails';
import { ReportDiagnostics } from './ReportDiagnostics';
import { AnalysisContextSummary } from './AnalysisContextSummary';
import { MarketReviewReportView } from './MarketReviewReportView';
import { ReportAnalystTargets } from './ReportAnalystTargets';
import { ReportPriceMove } from './ReportPriceMove';
import { ReportReviewContinuity } from './ReportReviewContinuity';
import { ReportUsVolumeProfile } from './ReportUsVolumeProfile';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';

interface ReportSummaryProps {
  data: AnalysisResult | AnalysisReport;
  isHistory?: boolean;
  /** 自选相关 */
  watchlist?: {
    isInWatchlist: (code: string) => boolean;
    onToggle: (code: string) => void;
    isActioning: boolean;
    actionMessage: string | null;
  };
  onOpenRunFlow?: (recordId: number) => void;
}

/**
 * 完整报告展示组件
 * 按主体内容优先、透明度信息后置的顺序展示报告。
 */
export const ReportSummary: React.FC<ReportSummaryProps> = ({
  data,
  isHistory = false,
  watchlist,
  onOpenRunFlow,
}) => {
  // 兼容 AnalysisResult 和 AnalysisReport 两种数据格式
  const report: AnalysisReport = 'report' in data ? data.report : data;
  // 使用 report id，因为 queryId 在批量分析时可能重复，且历史报告详情接口需要 recordId 来获取关联资讯和详情数据
  const recordId = report.meta.id;
  const diagnosticSummary = 'diagnosticSummary' in data ? data.diagnosticSummary : undefined;

  const { meta, summary, strategy, details } = report;
  const reportLanguage = normalizeReportLanguage(meta.reportLanguage);
  const text = getReportText(reportLanguage);
  const volumeProfile = details?.usVolumeProfile;
  const reportMarket = (meta.marketPhaseSummary?.market || details?.analysisContextPackOverview?.subject.market)?.trim().toLowerCase();
  const isUsStockReport = meta.assetType !== 'index' && (Boolean(volumeProfile)
    || (reportMarket && reportMarket !== 'unknown' ? reportMarket === 'us' : /^[A-Z]{1,5}(?:[.-][A-Z])?(?:\.US)?$/i.test(meta.stockCode)));
  const volumeProfileInput = volumeProfile?.usedInAnalysis ?? details?.contextSnapshot?.usVolumeProfileUsedInAnalysis;
  const modelLabels = [
    [text.requestedModel, meta.requestedModel],
    [text.responseModel, meta.responseModel],
  ].filter(([, value]) => value?.trim());
  if (modelLabels.length === 0 && meta.modelUsed?.trim() && !/^(unknown|error|none|null|n\/a)$/i.test(meta.modelUsed.trim())) {
    modelLabels.push([text.analysisModel, meta.modelUsed]);
  }

  if (meta.reportType === 'market_review') {
    return (
      <MarketReviewReportView
        report={report}
        recordId={recordId}
        reportLanguage={reportLanguage}
        onOpenRunFlow={onOpenRunFlow}
      />
    );
  }

  return (
    <div className="space-y-5 pb-8 animate-fade-in">
      {/* 概览区（首屏） */}
      <ReportOverview
        meta={meta}
        summary={summary}
        details={details}
        isHistory={isHistory}
        watchlist={watchlist}
      />

      <ReportReviewContinuity continuity={details?.reviewContinuity} recordId={recordId} createdAt={meta.createdAt}
        stockCode={meta.stockCode} currentSummary={summary.analysisSummary} language={reportLanguage} />

      {isUsStockReport && details?.stockMoveExplanation ? (
        <ReportPriceMove move={details.stockMoveExplanation} stockCode={meta.stockCode} language={reportLanguage} />
      ) : null}

      {isUsStockReport ? (
        <ReportAnalystTargets key={meta.stockCode} symbol={meta.stockCode} language={reportLanguage} />
      ) : null}

      {/* 策略点位区 */}
      <ReportStrategy strategy={strategy} language={reportLanguage} />

      {/* 资讯区 */}
      <ReportNews recordId={recordId} limit={8} language={reportLanguage} searchStatus={details?.newsSearchStatus} />

      {isUsStockReport ? (
        <ReportUsVolumeProfile profile={volumeProfile} usedInAnalysis={volumeProfileInput} saved={Boolean(recordId)} language={reportLanguage} />
      ) : null}

      {/* 输入数据块低敏摘要 */}
      <AnalysisContextSummary
        overview={details?.analysisContextPackOverview}
        language={reportLanguage}
        historical={isHistory && Boolean(recordId)}
        isUsStockReport={isUsStockReport}
        usVolumeProfileInput={volumeProfile?.status === 'available' && volumeProfileInput === true ? volumeProfile : null}
      />

      {/* 运行诊断摘要 */}
      <ReportDiagnostics
        recordId={recordId}
        summary={diagnosticSummary}
        language={reportLanguage}
        onOpenRunFlow={onOpenRunFlow}
      />

      {/* 透明度与追溯区 */}
      <ReportDetails details={details} recordId={recordId} language={reportLanguage} />

      {/* 分析模型标记（Issue #528）— 报告末尾 */}
      {modelLabels.length > 0 && (
        <dl className="flex flex-wrap gap-x-5 gap-y-1 px-1 text-xs text-muted-text">
          {modelLabels.map(([label, value]) => (
            <div key={label} className="flex gap-2">
              <dt>{label}</dt>
              <dd className="break-all">{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
};
