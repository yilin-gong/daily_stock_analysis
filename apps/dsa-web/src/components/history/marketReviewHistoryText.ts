export const MARKET_REVIEW_HISTORY_TEXT = {
  zh: {
    loading: '正在加载大盘复盘历史…', records: '复盘记录', rangeEmpty: '所选范围暂无大盘复盘',
    loaded: (loaded: number, total: number) => `已加载 ${loaded} / ${total} 条`,
    archiveTime: '归档时间（美东）', archiveMissing: '未记录归档时间', session: '交易日', sessionMissing: '未记录交易日',
    market: '市场', indices: '指数涨跌', sectors: '板块涨跌', indexMissing: '未保存指数涨跌。', sectorMissing: '未保存板块涨跌。',
    movesMissing: '该存档未保存指数或板块涨跌。', moveDateMissing: '行情日期未记录',
    moreMoves: (count: number, group: string) => `查看其余 ${count} 项${group}`,
    open: '查看复盘报告',
  },
  en: {
    loading: 'Loading market review history…', records: 'Archived reviews', rangeEmpty: 'No market reviews in this range',
    loaded: (loaded: number, total: number) => `Loaded ${loaded} of ${total}`,
    archiveTime: 'Saved at (ET)', archiveMissing: 'Archive time not recorded', session: 'Trading session', sessionMissing: 'Trading session not recorded',
    market: 'Market', indices: 'Index moves', sectors: 'Sector moves', indexMissing: 'No index moves saved.', sectorMissing: 'No sector moves saved.',
    movesMissing: 'This archive has no saved index or sector moves.', moveDateMissing: 'Quote date not recorded',
    moreMoves: (count: number, group: string) => `${group} · ${count} more`,
    open: 'View market review',
  },
} as const;
