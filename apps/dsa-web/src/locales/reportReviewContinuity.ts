export const REPORT_REVIEW_CONTINUITY_TEXT = {
  zh: {
    title: '回看要点', previousReport: '此前分析', previousMarket: '此前复盘', priorView: '当时观点',
    relatedMarket: '关联大盘', currentMarket: '本次大盘线索', session: '交易日', saved: '归档于', savedZone: '美东',
    openReport: '查看此前报告', openMarket: '查看大盘复盘', moreReports: '更多此前记录', moreMarket: '更多大盘线索',
    reported: '报道归因', context: '相关背景', excerpt: '原文摘录', published: '发表于', updated: '更新于', indices: '指数', sectors: '板块',
    regions: { us: '美股', cn: 'A 股', hk: '港股', jp: '日股', kr: '韩股', tw: '台股' },
    noCause: '存档未包含可核实的涨跌原因。', unavailable: '暂时无法核对此前记录。',
  },
  en: {
    title: 'From previous reports', previousReport: 'Earlier analysis', previousMarket: 'Earlier review', priorView: 'View at the time',
    relatedMarket: 'Related market review', currentMarket: 'Market drivers in this review', session: 'Trading session', saved: 'Saved', savedZone: 'ET',
    openReport: 'Open earlier report', openMarket: 'Open market review', moreReports: 'More previous records', moreMarket: 'More market context',
    reported: 'Publisher attribution', context: 'Related context', excerpt: 'Source excerpt', published: 'Published', updated: 'Updated', indices: 'Indices', sectors: 'Sectors',
    regions: { us: 'U.S. stocks', cn: 'A-shares', hk: 'Hong Kong', jp: 'Japan', kr: 'Korea', tw: 'Taiwan' },
    noCause: 'No verifiable explanation for the moves was saved.', unavailable: 'Earlier records could not be verified.',
  },
  ko: {
    title: '이전 보고서 요점', previousReport: '이전 분석', previousMarket: '이전 시장 리뷰', priorView: '당시 의견',
    relatedMarket: '관련 시장 리뷰', currentMarket: '이번 시장 리뷰의 변동 요인', session: '거래일', saved: '저장', savedZone: '미 동부시간',
    openReport: '이전 보고서 열기', openMarket: '시장 리뷰 열기', moreReports: '이전 기록 더 보기', moreMarket: '시장 배경 더 보기',
    reported: '보도에서 지목한 원인', context: '관련 배경', excerpt: '원문 발췌', published: '발행', updated: '업데이트', indices: '지수', sectors: '업종',
    regions: { us: '미국 주식', cn: '중국 A주', hk: '홍콩', jp: '일본', kr: '한국', tw: '대만' },
    noCause: '검증할 수 있는 변동 원인이 저장되지 않았습니다.', unavailable: '이전 기록을 확인할 수 없습니다.',
  },
} as const;
