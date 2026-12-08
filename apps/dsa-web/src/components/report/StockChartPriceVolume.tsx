import type { ReportLanguage } from '../../types/analysis';
import type { PriceVolumeProfile } from '../../utils/priceVolumeProfile';
import styles from './StockTechnicalPanel.module.css';

const COPY = {
  zh: {
    label: '成交量按价分布（估算）', details: '查看分布明细', interval: '价格区间', volume: '估算成交量', share: '占有效成交量',
    method: '按每根可见 K 线的最高价至最低价均摊成交量。',
    mixed: '不同时段使用不同价格口径，无法合并估算成交量分布。', missing: '当前范围没有可用的成交量数据。',
    noTrades: '当前范围内有成交量记录的 K 线均为零成交量。', coverage: (valid: string, total: string) => `${valid}/${total} 根 K 线有成交量数据`,
  },
  en: {
    label: 'Volume by price (estimated)', details: 'View profile details', interval: 'Price range', volume: 'Estimated volume', share: 'Share of observed volume',
    method: 'Spreads each visible candle’s volume evenly across its low–high range.',
    mixed: 'Volume profiles cannot be combined across sessions with different price bases.', missing: 'No usable volume data in the current range.',
    noTrades: 'The candles with recorded volume in this range all have zero volume.',
    coverage: (valid: string, total: string) => `${valid} of ${total} candles have volume data`,
  },
  ko: {
    label: '가격대별 거래량(추정)', details: '분포 내역 보기', interval: '가격 범위', volume: '추정 거래량', share: '확인된 거래량 비중',
    method: '표시된 각 캔들의 거래량을 저가부터 고가까지 균등하게 배분합니다.',
    mixed: '가격 기준이 서로 다른 거래 세션의 거래량 분포는 합산할 수 없습니다.', missing: '현재 범위에서 확인 가능한 거래량이 없습니다.',
    noTrades: '현재 범위에서 거래량이 기록된 캔들의 거래량이 모두 0입니다.',
    coverage: (valid: string, total: string) => `캔들 ${total}개 중 ${valid}개에 거래량 데이터 있음`,
  },
} as const;

type FormatPrice = (value: number) => string;
type Bucket = PriceVolumeProfile['bins'][number];
const LOCALES = { zh: 'zh-CN', en: 'en-US', ko: 'ko-KR' } as const;

function formatBucket(language: ReportLanguage, formatPrice: FormatPrice, totalVolume: number) {
  const locale = LOCALES[language];
  const amount = new Intl.NumberFormat(locale, { maximumSignificantDigits: 5 });
  const share = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2 });
  return {
    price: (bucket: Bucket) => bucket.priceLow === bucket.priceHigh
      ? formatPrice(bucket.priceLow) : `${formatPrice(bucket.priceLow)}–${formatPrice(bucket.priceHigh)}`,
    volume: (bucket: Bucket) => amount.format(bucket.volume),
    ratio: (bucket: Bucket) => share.format(bucket.volume / totalVolume),
  };
}

export function StockPriceVolumeControls({ language, enabled, compatible, onToggle }: {
  language: ReportLanguage;
  enabled: boolean;
  compatible: boolean;
  onToggle: (enabled: boolean) => void;
}) {
  const copy = COPY[language];
  return <div className={styles.priceVolumeControls}>
    {compatible ? (
      <label className={styles.volumeControl}>
        <input type="checkbox" checked={enabled} onChange={(event) => onToggle(event.currentTarget.checked)} />
        {copy.label}
      </label>
    ) : <p>{copy.label} · {copy.mixed}</p>}
  </div>;
}

export function StockPriceVolumeBars({ profile, left, right, top, bottom, y, active, onHover, onSelect }: {
  profile: PriceVolumeProfile;
  left: number;
  right: number;
  top: number;
  bottom: number;
  y: (value: number) => number;
  active: number | null;
  onHover: (bucket: number | null) => void;
  onSelect: (bucket: number) => void;
}) {
  return (
    <g aria-hidden="true" data-testid="stock-technical-price-volume" data-total-volume={profile.totalVolume}
      data-valid-bar-count={profile.validBarCount} data-total-bar-count={profile.totalBarCount} onPointerLeave={() => onHover(null)}>
      <line className={styles.priceVolumeDivider} x1={left} x2={left} y1={top} y2={bottom} />
      {profile.bins.map((bucket, i) => {
        if (bucket.volume <= 0) return null;
        const upper = y(bucket.priceHigh);
        const height = y(bucket.priceLow) - upper;
        const paintedHeight = height > 0 ? height * .88 : 3;
        const hitHeight = height > 0 ? height : 12;
        const width = bucket.volume / profile.maxVolume * (right - left - 5);
        return (
          <g key={i} data-price-volume-bucket={i} data-price-low={bucket.priceLow} data-price-high={bucket.priceHigh}
            data-volume={bucket.volume} data-active={active === i || undefined}
            onPointerMove={(event) => { if (event.pointerType !== 'touch') onHover(i); }} onClick={() => onSelect(i)}>
            <rect className={styles.priceVolumeBucket} x={right - width} width={width}
              y={upper + (height - paintedHeight) / 2} height={paintedHeight} />
            <rect className={styles.priceVolumeHit} x={left} width={right - left}
              y={upper + (height - hitHeight) / 2} height={hitHeight} />
          </g>
        );
      })}
    </g>
  );
}

export function StockPriceVolumeDetails({ profile, language, formatPrice, active }: {
  profile: PriceVolumeProfile;
  language: ReportLanguage;
  formatPrice: FormatPrice;
  active: number | null;
}) {
  const copy = COPY[language];
  const count = new Intl.NumberFormat(LOCALES[language]);
  const buckets = formatBucket(language, formatPrice, profile.totalVolume);
  const coverage = copy.coverage(count.format(profile.validBarCount), count.format(profile.totalBarCount));

  return <div className={styles.priceVolumeDetails} data-testid="stock-technical-price-volume-details">
    {profile.totalVolume > 0 ? <details>
      <summary>{copy.details}<span> · {coverage}</span></summary>
      <p>{copy.method}</p>
      <table aria-label={copy.label}>
        <thead><tr><th scope="col">{copy.interval}</th><th scope="col">{copy.volume}</th><th scope="col">{copy.share}</th></tr></thead>
        <tbody>{profile.bins.map((bucket, index) => bucket.volume > 0 ? (
          <tr key={index} data-active={active === index || undefined}>
            <td>{buckets.price(bucket)}</td><td>{buckets.volume(bucket)}</td><td>{buckets.ratio(bucket)}</td>
          </tr>
        ) : null)}</tbody>
      </table>
    </details> : <p>{profile.validBarCount > 0 ? copy.noTrades : copy.missing} {coverage}</p>}
  </div>;
}

export function StockPriceVolumeSelection({ profile, language, formatPrice, active }: {
  profile: PriceVolumeProfile;
  language: ReportLanguage;
  formatPrice: FormatPrice;
  active: number;
}) {
  const selected = profile.bins[active];
  if (!selected || selected.volume <= 0) return null;
  const buckets = formatBucket(language, formatPrice, profile.totalVolume);
  const copy = COPY[language];
  return <p className={styles.priceVolumeSelection} data-testid="stock-technical-price-volume-selection">
    <strong>{buckets.price(selected)}</strong> · {copy.volume} {buckets.volume(selected)} · {copy.share} {buckets.ratio(selected)}
  </p>;
}
