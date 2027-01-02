import axios from 'axios';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { useAuthStore } from '../store/useAuthStore';
import { useServerStatusStore } from '../store/useServerStatusStore';
import { setCachedToken, getCachedToken, clearCachedToken } from './tokenManager';
import { createAuthApi, createCatalogApi, createVendorsApi, createPricingApi } from './endpoints/authCatalog';
import { createInventoryApi, createProcurementApi, createOperationsApi } from './endpoints/warehouseOps';

export { setCachedToken, getCachedToken, clearCachedToken };

export const DEFAULT_API_URL = process.env.EXPO_PUBLIC_API_URL || 'https://exidash.feroxtimes.com/api';
export let API_URL = DEFAULT_API_URL;

export const storeApi = axios.create({
  baseURL: DEFAULT_API_URL,
  timeout: 30000,
});

let cachedCustomApiUrl = null;

// Load any custom API URL and token saved in AsyncStorage into memory on launch
AsyncStorage.getItem('custom_api_url').then((saved) => {
  if (saved) {
    cachedCustomApiUrl = saved;
    API_URL = saved;
    storeApi.defaults.baseURL = saved;
  }
}).catch(() => {});

AsyncStorage.getItem('store_token').then((saved) => {
  if (saved) {
    setCachedToken(saved);
  }
}).catch(() => {});

// High-speed In-Memory Cache (5-minute TTL) for reference data (categories, brands, vendors, bins)
const memoryCache = new Map();
const DEFAULT_CACHE_TTL = 5 * 60 * 1000;

export const cachedFetch = async (key, fetcher, ttlMs = DEFAULT_CACHE_TTL) => {
  const cached = memoryCache.get(key);
  if (cached && (Date.now() - cached.timestamp < ttlMs)) {
    return cached.data;
  }
  const data = await fetcher();
  memoryCache.set(key, { data, timestamp: Date.now() });
  return data;
};

export const invalidateCache = (prefix = null) => {
  if (!prefix) {
    memoryCache.clear();
  } else {
    for (const key of memoryCache.keys()) {
      if (key.startsWith(prefix)) {
        memoryCache.delete(key);
      }
    }
  }
};

export const getActiveApiUrl = async () => {
  if (cachedCustomApiUrl) return cachedCustomApiUrl;
  try {
    const saved = await AsyncStorage.getItem('custom_api_url');
    if (saved) cachedCustomApiUrl = saved;
    return saved || DEFAULT_API_URL;
  } catch {
    return DEFAULT_API_URL;
  }
};

export const getNormalizedApiUrl = async () => {
  try {
    const raw = cachedCustomApiUrl || (await getActiveApiUrl());
    let clean = (raw || storeApi.defaults.baseURL || DEFAULT_API_URL || '').trim().replace(/\/+$/, '');
    if (!clean.startsWith('http://') && !clean.startsWith('https://')) {
      clean = 'http://' + clean;
    }
    if (!clean.endsWith('/api')) {
      clean = `${clean}/api`;
    }
    return clean;
  } catch {
    return DEFAULT_API_URL;
  }
};

export const getFullImageUrl = (url) => {
  if (!url) return null;
  if (typeof url !== 'string') return null;
  const rawBase = (storeApi.defaults.baseURL || API_URL || DEFAULT_API_URL || '').trim();
  const base = rawBase.replace(/\/+$/, '').replace(/\/api$/, '');

  // If url points to localhost or 127.0.0.1, rewrite to the active base host
  if (url.startsWith('http://') || url.startsWith('https://')) {
    if (url.includes('localhost') || url.includes('127.0.0.1')) {
      try {
        const parsed = new URL(url);
        return `${base}${parsed.pathname}${parsed.search}`;
      } catch {
        return url.replace(/^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?/, base);
      }
    }
    return url;
  }
  return `${base}${url.startsWith('/') ? '' : '/'}${url}`;
};

export const updateApiUrl = async (newUrl) => {
  let cleanUrl = (newUrl || '').trim();
  if (cleanUrl) {
    if (!cleanUrl.startsWith('http://') && !cleanUrl.startsWith('https://')) {
      cleanUrl = 'http://' + cleanUrl;
    }
    if (!cleanUrl.endsWith('/api')) {
      cleanUrl = cleanUrl.replace(/\/+$/, '') + '/api';
    }
    await AsyncStorage.setItem('custom_api_url', cleanUrl);
    cachedCustomApiUrl = cleanUrl;
    API_URL = cleanUrl;
    storeApi.defaults.baseURL = cleanUrl;
    return cleanUrl;
  } else {
    await AsyncStorage.removeItem('custom_api_url');
    cachedCustomApiUrl = null;
    API_URL = DEFAULT_API_URL;
    storeApi.defaults.baseURL = DEFAULT_API_URL;
    return DEFAULT_API_URL;
  }
};

export const testApiConnection = async (testUrl) => {
  let cleanUrl = (testUrl || '').trim();
  if (!cleanUrl.startsWith('http://') && !cleanUrl.startsWith('https://')) {
    cleanUrl = 'http://' + cleanUrl;
  }
  if (!cleanUrl.endsWith('/api')) {
    cleanUrl = cleanUrl.replace(/\/+$/, '') + '/api';
  }
  const testClient = axios.create({ baseURL: cleanUrl, timeout: 6000 });
  const res = await testClient.get('/core/health/');
  return res.status >= 200 && res.status < 300;
};

/**
 * Fast dedicated health check probe to backend server
 */
export const checkServerHealth = async (overrideUrl = null) => {
  try {
    let base = overrideUrl || (await getNormalizedApiUrl());
    base = (base || '').trim().replace(/\/+$/, '');
    if (!base.startsWith('http://') && !base.startsWith('https://')) {
      base = 'http://' + base;
    }
    if (!base.endsWith('/api')) {
      base = `${base}/api`;
    }
    const healthUrl = `${base}/core/health/`;
    const testClient = axios.create({ timeout: 8000 });
    const res = await testClient.get(healthUrl);
    if (res.status >= 200 && res.status < 300) {
      useServerStatusStore.getState().setServerOnline();
      return true;
    }
    return false;
  } catch (e) {
    return false;
  }
};

export const getActiveStoreId = () => {
  try {
    const user = useAuthStore.getState().user;
    if (user?.store) return user.store;
    if (Array.isArray(user?.registered_stores_details) && user.registered_stores_details.length > 0) {
      return user.registered_stores_details[0].id;
    }
    if (Array.isArray(user?.registered_stores) && user.registered_stores.length > 0) {
      return user.registered_stores[0];
    }
    return null;
  } catch {
    return null;
  }
};

storeApi.interceptors.request.use(async (config) => {
  try {
    const activeBase = cachedCustomApiUrl || storeApi.defaults.baseURL || DEFAULT_API_URL;
    if (activeBase && config.baseURL !== activeBase) {
      config.baseURL = activeBase;
    }
    const authUser = useAuthStore.getState().user;
    if (!authUser) {
      clearCachedToken();
    }
    let token = getCachedToken() || useAuthStore.getState().token;
    if (!token && authUser) {
      token = await AsyncStorage.getItem('store_token').catch(() => null);
      if (token) setCachedToken(token);
    }
    if (token) {
      if (config.headers && typeof config.headers.set === 'function') {
        config.headers.set('Authorization', `Bearer ${token}`);
      } else {
        config.headers.Authorization = `Bearer ${token}`;
      }
    }
    const storeId = getActiveStoreId();
    if (storeId) {
      if (config.headers && typeof config.headers.set === 'function') {
        config.headers.set('X-Store-Id', String(storeId));
      } else {
        config.headers['X-Store-Id'] = String(storeId);
      }
    }
  } catch (error) {}
  return config;
});


let storeRefreshPromise = null;

const refreshStoreToken = async () => {
  if (storeRefreshPromise) return storeRefreshPromise;
  storeRefreshPromise = (async () => {
    const refreshToken = await AsyncStorage.getItem('store_refresh_token');
    if (!refreshToken) return null;
    try {
      const apiUrl = await getNormalizedApiUrl();
      const res = await axios.post(`${apiUrl}/auth/token/refresh/`, { refresh: refreshToken }, { timeout: 10000 });
      const newAccess = res.data?.access;
      if (!newAccess) return null;
      setCachedToken(newAccess);
      await AsyncStorage.setItem('store_token', newAccess);
      if (res.data?.refresh) {
        await AsyncStorage.setItem('store_refresh_token', res.data.refresh);
      }
      // Keep Zustand auth store in sync with rotated access token
      try {
        useAuthStore.setState({ token: newAccess });
      } catch {}
      return newAccess;
    } catch (err) {
      // Distinguish transient Wi-Fi/network failure from real 401 refresh rejection
      if (!err?.response) {
        err._networkFailure = true;
        throw err;
      }
      return null;
    }
  })().finally(() => {
    storeRefreshPromise = null;
  });
  return storeRefreshPromise;
};

const handleStoreSessionExpired = async () => {
  const hadToken = Boolean(useAuthStore.getState().token || getCachedToken());
  clearCachedToken();
  invalidateCache();
  await useAuthStore.getState().logout();
  if (hadToken) {
    const useToastStore = require('../store/useToastStore').useToastStore;
    useToastStore.getState().showToast('Session expired. Please log in again.', 'error');
  }
};

const authorizedFetchWithTimeout = async (path, { method = 'GET', headers = {}, body, timeoutMs = 60000, timeoutMessage = 'Request timed out after 60s. Please check network connection.' } = {}, _retry = false) => {
  const apiUrl = await getNormalizedApiUrl();
  const token = useAuthStore.getState().token || getCachedToken() || await AsyncStorage.getItem('store_token');
  const activeStore = getActiveStoreId();
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const response = await fetch(`${apiUrl}${path}`, {
      method,
      headers: {
        'Accept': 'application/json',
        ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
        ...(activeStore ? { 'X-Store-Id': String(activeStore) } : {}),
        ...headers
      },
      body,
      signal: controller.signal
    });
    clearTimeout(timeoutId);

    if (response.status === 503) {
      useServerStatusStore.getState().setServerOffline('maintenance', path, true);
    } else if (response.status === 502 || response.status === 504) {
      useServerStatusStore.getState().setServerOffline('gateway_error', path, false);
    } else if (response.status < 500) {
      useServerStatusStore.getState().setServerOnline();
    }

    if (response.status === 401) {
      if (!_retry) {
        try {
          const newAccess = await refreshStoreToken();
          if (newAccess) {
            return authorizedFetchWithTimeout(path, { method, headers, body, timeoutMs, timeoutMessage }, true);
          }
        } catch (refreshErr) {
          if (refreshErr?._networkFailure) {
            useServerStatusStore.getState().setServerOffline('network_error', path, false);
            throw new Error('Network unreachable while refreshing session. Please retry.');
          }
        }
      }
      await handleStoreSessionExpired();
      const err = new Error('Session expired. Please log in again.');
      err.response = { data: { detail: 'Session expired' }, status: 401 };
      throw err;
    }

    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      const errorMsg = data.detail || data.error || (typeof data === 'object' ? Object.values(data)[0] : null) || `Request failed (${response.status})`;
      const err = new Error(Array.isArray(errorMsg) ? errorMsg[0] : String(errorMsg));
      err.response = { data, status: response.status };
      throw err;
    }
    return data;
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.name === 'AbortError') {
      throw new Error(timeoutMessage);
    }
    throw err;
  }
};

storeApi.interceptors.response.use(
  (response) => {
    // Only mark online if response status is actually healthy (< 500)
    if (response.status < 500) {
      useServerStatusStore.getState().setServerOnline();
    } else if (response.status === 503) {
      useServerStatusStore.getState().setServerOffline('maintenance', null, true);
    }
    return response;
  },
  async (error) => {
    // Ignore canceled requests (e.g. navigation aborts or unmounted screens)
    if (axios.isCancel(error) || error.code === 'ERR_CANCELED') {
      return Promise.reject(error);
    }

    // Mark offline on 503 maintenance, 502/504 gateway errors, or total network timeout/drop
    const isMaintenance503 = error.response && error.response.status === 503;
    const isGatewayError = error.response && (error.response.status === 502 || error.response.status === 504);
    const isNetworkDrop = !error.response && (error.code === 'ECONNABORTED' || error.code === 'ERR_NETWORK' || /network|timeout/i.test(error.message || ''));

    if (isMaintenance503) {
      const targetUrl = error.config?.url || storeApi.defaults.baseURL;
      useServerStatusStore.getState().setServerOffline('maintenance', targetUrl, true);
    } else if (isGatewayError) {
      const targetUrl = error.config?.url || storeApi.defaults.baseURL;
      useServerStatusStore.getState().setServerOffline('gateway_error', targetUrl, false);
    } else if (isNetworkDrop) {
      const targetUrl = error.config?.url || storeApi.defaults.baseURL;
      useServerStatusStore.getState().setServerOffline('network_error', targetUrl, false);
    } else if (error.response && error.response.status < 500) {
      // Server responded with HTTP status (e.g., 200, 400, 401, 403, 404), which confirms the server is alive
      useServerStatusStore.getState().setServerOnline();
    }

    const originalRequest = error.config || {};
    const url = originalRequest.url || '';
    const isAuthEndpoint = url.includes('/auth/login/') || url.includes('/auth/verify/') || url.includes('/auth/token/refresh/');

    if (error.response && error.response.status === 402) {
      const lockMsg =
        error.response.data?.error ||
        'Store subscription has expired or is paused. Please renew on Desktop POS → Settings → Plan & Billing.';
      error.message = lockMsg;
      try {
        const { useToastStore } = require('../store/useToastStore');
        useToastStore.getState().showToast(lockMsg, 'error');
      } catch {}
    } else if (error.response && error.response.status === 401 && !isAuthEndpoint) {
      if (!originalRequest._retry) {
        originalRequest._retry = true;
        try {
          const newAccess = await refreshStoreToken();
          if (newAccess) {
            originalRequest.headers = { ...(originalRequest.headers || {}), Authorization: `Bearer ${newAccess}` };
            return storeApi(originalRequest);
          }
        } catch (refreshErr) {
          if (refreshErr?._networkFailure) {
            useServerStatusStore.getState().setServerOffline('network_error', url, false);
            return Promise.reject(error);
          }
        }
      }
      await handleStoreSessionExpired();
    } else if (error.response && error.response.data) {
      // Extract DRF Validation errors so components get clean messages instead of "Request failed with status code 400"
      let message = error.response.data.error || error.response.data.detail;
      if (!message && typeof error.response.data === 'object') {
        const values = Object.values(error.response.data);
        if (values.length > 0) {
          if (Array.isArray(values[0])) message = values[0][0];
          else if (typeof values[0] === 'string') message = values[0];
        }
      }
      if (message) {
        error.message = message;
        // Also attach it to a custom property just in case components check error.response.data.error explicitly
        if (!error.response.data.error) error.response.data.error = message;
      }
    }
    return Promise.reject(error);
  }
);

export const api = {
  core: {
    checkHealth: checkServerHealth,
  },
  auth: createAuthApi({ storeApi, setCachedToken, invalidateCache }),
  catalog: createCatalogApi({ storeApi, cachedFetch, invalidateCache, authorizedFetchWithTimeout, getActiveStoreId }),
  inventory: createInventoryApi({ storeApi, invalidateCache, getActiveStoreId }),
  procurement: createProcurementApi({ storeApi, getActiveStoreId }),
  vendors: createVendorsApi({ storeApi, cachedFetch, invalidateCache }),
  pricing: createPricingApi({ storeApi, invalidateCache, getActiveStoreId }),
  operations: createOperationsApi({ storeApi, cachedFetch, invalidateCache, getActiveStoreId }),
};
