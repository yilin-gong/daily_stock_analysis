import axios from 'axios';
import type { InternalAxiosRequestConfig } from 'axios';
import { API_BASE_URL } from '../utils/constants';
import { attachParsedApiError } from './error';

const readMethods = new Set(['get', 'head', 'options']);
const pendingWrites = new Set<InternalAxiosRequestConfig>();

export const hasPendingApiWrites = () => pendingWrites.size > 0;

const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
});

apiClient.interceptors.request.use((config) => {
  if (!readMethods.has((config.method ?? 'get').toLowerCase())) pendingWrites.add(config);
  return config;
}, undefined, { synchronous: true });

apiClient.interceptors.response.use(
  (response) => {
    pendingWrites.delete(response.config);
    return response;
  },
  (error) => {
    pendingWrites.delete(error?.config);
    if (error.response?.status === 401) {
      const path = window.location.pathname + window.location.search + window.location.hash;
      if (!path.startsWith('/login')) {
        const redirect = encodeURIComponent(path);
        window.location.assign(`/login?redirect=${redirect}`);
      }
    }
    attachParsedApiError(error);
    return Promise.reject(error);
  }
);

export default apiClient;
