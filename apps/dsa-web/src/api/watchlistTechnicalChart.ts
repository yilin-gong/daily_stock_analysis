import apiClient from './index';
import { toCamelCase } from './utils';
import type { StockTechnicalInterval, StockTechnicalPlotData } from '../types/stockTechnicalChart';

export interface WatchlistTechnicalChartData extends StockTechnicalPlotData {
  market: 'us' | null;
  interval: StockTechnicalInterval;
}

export const watchlistTechnicalChartApi = {
  async getChart(stockCode: string, interval: StockTechnicalInterval, signal?: AbortSignal): Promise<WatchlistTechnicalChartData> {
    const response = await apiClient.get('/api/v1/stocks/watchlist/technical-chart', {
      params: { code: stockCode, interval, limit: 60 }, signal,
    });
    return toCamelCase<WatchlistTechnicalChartData>(response.data);
  },
};
