import { useId } from 'react';
import type { ReportLanguage, UsVolumeProfile } from '../../types/analysis';
import { getReportText, normalizeReportLanguage } from '../../utils/reportLanguage';
import { Badge, Card } from '../common';

const TEXT = {
  zh: {
    description: '仅统计常规交易时段。每根 1 分钟 K 线的成交量计入其收盘价所在区间，反映样本内的成交活动。',
    saved: '已保存样本',
    partial: '含未收盘时段',
    unavailable: '暂不可用',
    source: '数据来源',
    channel: '数据渠道',
    providers: {
      akshare_eastmoney: '东方财富（经 AKShare）',
      alpaca_sip: 'Alpaca SIP（15 分钟延迟）',
    },
    unknownSource: '来源未记录',
    window: '样本区间（纽约时间）',
    sample: (sessions: string, bars: string, volume: string) => `${sessions} 个交易日 · ${bars} 根分钟线 · ${volume} 股`,
    separator: '至',
    priceRange: '价格区间（USD）',
    volume: '成交股数',
    share: '占样本成交量',
    unknown: '本报告未记录不可用的具体原因。',
    reasons: {
      unsupported_symbol: '当前数据源未覆盖该标的的美股分钟线。',
      provider_unavailable: '本次未能从数据源取得美股分钟线。',
      no_regular_session_data: '本次样本没有可用的常规交易时段分钟线。',
      temporarily_busy: '本次取数时数据服务繁忙。',
    },
  },
  en: {
    description: 'Regular session only. Each one-minute bar contributes its volume to the price range containing its close. The result describes trading activity in the sample.',
    saved: 'Saved sample',
    partial: 'Includes an open session',
    unavailable: 'Unavailable',
    source: 'Data source',
    channel: 'Data channel',
    providers: {
      akshare_eastmoney: 'Eastmoney via AKShare',
      alpaca_sip: 'Alpaca SIP (15-minute delay)',
    },
    unknownSource: 'Source not recorded',
    window: 'Sample window (New York time)',
    sample: (sessions: string, bars: string, volume: string) => `${sessions} trading days · ${bars} minute bars · ${volume} shares`,
    separator: 'to',
    priceRange: 'Price range (USD)',
    volume: 'Shares traded',
    share: 'Share of sampled volume',
    unknown: 'This report does not record a specific reason.',
    reasons: {
      unsupported_symbol: 'The data source does not cover US minute bars for this symbol.',
      provider_unavailable: 'US minute bars could not be retrieved from the data source for this report.',
      no_regular_session_data: 'The sample contained no usable minute bars from regular trading hours.',
      temporarily_busy: 'The data service was busy when this report was prepared.',
    },
  },
  ko: {
    description: '정규장만 집계합니다. 각 1분봉의 거래량을 해당 봉의 종가가 속한 가격 구간에 합산해 표본의 거래 활동을 보여줍니다.',
    saved: '저장된 표본',
    partial: '미종료 거래일 포함',
    unavailable: '사용 불가',
    source: '데이터 출처',
    channel: '데이터 채널',
    providers: {
      akshare_eastmoney: 'Eastmoney (AKShare 경유)',
      alpaca_sip: 'Alpaca SIP (15분 지연)',
    },
    unknownSource: '출처 기록 없음',
    window: '표본 기간 (뉴욕 시간)',
    sample: (sessions: string, bars: string, volume: string) => `거래일 ${sessions}일 · 1분봉 ${bars}개 · ${volume}주`,
    separator: '–',
    priceRange: '가격 구간 (USD)',
    volume: '거래 주식 수',
    share: '표본 거래량 비율',
    unknown: '이 보고서에는 사용할 수 없는 구체적인 이유가 기록되지 않았습니다.',
    reasons: {
      unsupported_symbol: '데이터 제공처가 이 종목의 미국 주식 1분봉을 지원하지 않습니다.',
      provider_unavailable: '리포트 생성 시 데이터 제공처에서 미국 주식 1분봉을 가져오지 못했습니다.',
      no_regular_session_data: '표본에 사용 가능한 정규장 1분봉이 없습니다.',
      temporarily_busy: '데이터 조회 시 데이터 서비스가 혼잡했습니다.',
    },
  },
} as const;

const NUMBER_LOCALES = { zh: 'zh-CN', en: 'en-US', ko: 'ko-KR' } as const;

interface ReportUsVolumeProfileProps {
  profile?: UsVolumeProfile | null;
  usedInAnalysis?: boolean | null;
  saved?: boolean;
  language?: ReportLanguage;
}

export function ReportUsVolumeProfile({ profile, usedInAnalysis, saved = false, language }: ReportUsVolumeProfileProps) {
  const id = useId();
  const reportLanguage = normalizeReportLanguage(language);
  const text = TEXT[reportLanguage];
  const reportText = getReportText(reportLanguage);
  const title = reportText.usVolumeProfile;

  if (!profile) {
    return (
      <section aria-labelledby={`${id}-title`}>
        <Card variant="bordered" padding="sm" className="home-panel-card text-left">
          <h3 id={`${id}-title`} className="text-base font-semibold text-foreground">{title}</h3>
          <p className="mt-2 text-sm leading-6 text-secondary-text">{reportText.usVolumeProfileUnrecorded}</p>
        </Card>
      </section>
    );
  }

  const locale = NUMBER_LOCALES[reportLanguage];
  const bins = [...profile.bins].sort((left, right) => right.priceLow - left.priceLow);
  const maxVolume = Math.max(0, ...bins.map((bin) => bin.volume));
  const available = profile.status === 'available' && maxVolume > 0;
  const inputStatus = usedInAnalysis ?? profile.usedInAnalysis;
  const inputLabel = inputStatus === true ? reportText.usVolumeProfileProvided
    : inputStatus === false ? reportText.usVolumeProfileReportOnly : reportText.usVolumeProfileInputUnrecorded;
  const volumeFormat = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 });
  const priceFormat = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 6 });
  const percentFormat = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2 });
  const dateFormat = new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium',
    timeStyle: 'short',
    timeZone: profile.sessionTimezone,
    hourCycle: 'h23',
  });
  const dateStart = profile.windowStart ? Date.parse(profile.windowStart) : NaN;
  const dateEnd = profile.windowEnd ? Date.parse(profile.windowEnd) : NaN;

  return (
    <section aria-labelledby={`${id}-title`}>
      <Card variant="bordered" padding="sm" className="home-panel-card text-left">
        <header className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h3 id={`${id}-title`} className="text-base font-semibold text-foreground">{title}</h3>
          {available && saved && <Badge>{text.saved}</Badge>}
          {available && <Badge variant={inputStatus === true ? 'info' : 'default'}>{inputLabel}</Badge>}
          {!available && <Badge>{text.unavailable}</Badge>}
          {available && profile.includesCurrentPartialSession && <Badge variant="warning">{text.partial}</Badge>}
        </header>

        {available ? (
          <p id={`${id}-description`} className="mt-2 text-xs leading-5 text-secondary-text">{text.description}</p>
        ) : (
          <p className="mt-2 text-sm leading-6 text-secondary-text">
            {(profile.reason && text.reasons[profile.reason]) || text.unknown}
          </p>
        )}

        <dl className="mt-2 flex flex-wrap gap-x-5 gap-y-2 text-xs leading-5">
          <div>
            <dt className="font-medium text-secondary-text">{available ? text.source : text.channel}</dt>
            <dd className="text-secondary-text">{text.providers[profile.source] ?? text.unknownSource}</dd>
          </div>
          {available && Number.isFinite(dateStart) && Number.isFinite(dateEnd) && (
            <div>
              <dt className="font-medium text-secondary-text">{text.window}</dt>
              <dd className="flex flex-wrap gap-x-1 text-secondary-text">
                <time dateTime={profile.windowStart ?? undefined}>{dateFormat.format(dateStart)}</time>
                {text.separator}
                <time dateTime={profile.windowEnd ?? undefined}>{dateFormat.format(dateEnd)}</time>
              </dd>
            </div>
          )}
        </dl>

        {available && (
          <>
            <p className="mb-2 mt-3 text-xs text-secondary-text">
              {text.sample(
                volumeFormat.format(profile.sessionCount),
                volumeFormat.format(profile.barCount),
                volumeFormat.format(profile.totalVolume),
              )}
            </p>
            <table aria-labelledby={`${id}-title`} aria-describedby={`${id}-description`} className="w-full table-fixed text-xs tabular-nums">
              <thead className="text-secondary-text">
                <tr className="home-divider border-b">
                  <th scope="col" className="w-2/5 pb-2 pr-2 text-left font-medium">{text.priceRange}</th>
                  <th scope="col" className="w-[26%] px-1 pb-2 text-right font-medium">{text.volume}</th>
                  <th scope="col" className="pb-2 pl-2 text-right font-medium">{text.share}</th>
                </tr>
              </thead>
              <tbody className="text-secondary-text">
                {bins.map((bin) => (
                  <tr key={`${bin.priceLow}-${bin.priceHigh}`} className="home-divider border-b last:border-none">
                    <th scope="row" className="break-words py-1.5 pr-2 text-left font-medium">
                      {priceFormat.format(bin.priceLow)}
                      {bin.priceLow !== bin.priceHigh && <>–<wbr />{priceFormat.format(bin.priceHigh)}</>}
                    </th>
                    <td className="break-words px-1 text-right">{volumeFormat.format(bin.volume)}</td>
                    <td className="pl-2">
                      <div className="flex items-center justify-end gap-1.5 sm:gap-2">
                        <div aria-hidden="true" className="h-1.5 min-w-2 max-w-24 flex-1">
                          <div className="h-full rounded-full bg-cyan" style={{ width: `${(bin.volume / maxVolume) * 100}%` }} />
                        </div>
                        <span className="w-[7ch] shrink-0 text-right">{percentFormat.format(bin.volumePercent / 100)}</span>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </Card>
    </section>
  );
}
