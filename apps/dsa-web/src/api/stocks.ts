import apiClient from './index';

export type ExtractItem = {
  code?: string | null;
  name?: string | null;
  confidence: string;
};

export type ExtractFromImageResponse = {
  codes: string[];
  items?: ExtractItem[];
  rawText?: string;
};

export interface AnalystPriceTargets {
  stock_code: string;
  status: 'ready' | 'pending' | 'stale' | 'unavailable' | 'not_applicable';
  source: string | null;
  source_url: string | null;
  fetched_at: string | null;
  checked_at: string | null;
  provider_as_of: string | null;
  currency: string | null;
  mean: number | null;
  median: number | null;
  high: number | null;
  low: number | null;
  analyst_count: number | null;
  refresh_pending: boolean;
}

export const stocksApi = {
  async analystPriceTargets(symbol: string, signal: AbortSignal): Promise<AnalystPriceTargets> {
    const response = await apiClient.get<AnalystPriceTargets>(
      `/api/v1/stocks/${encodeURIComponent(symbol)}/analyst-price-targets`, { signal },
    );
    return response.data;
  },

  async extractFromImage(file: File): Promise<ExtractFromImageResponse> {
    const formData = new FormData();
    formData.append('file', file);

    const headers: { [key: string]: string | undefined } = { 'Content-Type': undefined };
    const response = await apiClient.post(
      '/api/v1/stocks/extract-from-image',
      formData,
      {
        headers,
        timeout: 60000, // Vision API can be slow; 60s
      },
    );

    const data = response.data as { codes?: string[]; items?: ExtractItem[]; raw_text?: string };
    return {
      codes: data.codes ?? [],
      items: data.items,
      rawText: data.raw_text,
    };
  },

  async parseImport(file?: File, text?: string): Promise<ExtractFromImageResponse> {
    if (file) {
      const formData = new FormData();
      formData.append('file', file);
      const headers: { [key: string]: string | undefined } = { 'Content-Type': undefined };
      const response = await apiClient.post('/api/v1/stocks/parse-import', formData, { headers });
      const data = response.data as { codes?: string[]; items?: ExtractItem[] };
      return { codes: data.codes ?? [], items: data.items };
    }
    if (text) {
      const response = await apiClient.post('/api/v1/stocks/parse-import', { text });
      const data = response.data as { codes?: string[]; items?: ExtractItem[] };
      return { codes: data.codes ?? [], items: data.items };
    }
    throw new Error('请提供文件或粘贴文本');
  },
};
