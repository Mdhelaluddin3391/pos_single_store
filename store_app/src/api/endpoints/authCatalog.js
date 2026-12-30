import AsyncStorage from '@react-native-async-storage/async-storage';
import { Platform } from 'react-native';

export function createAuthApi({ storeApi, setCachedToken, invalidateCache }) {
  return {
    login: async (phone) => {
      const res = await storeApi.post('/auth/login/', { phone, app_type: 'STORE' });
      return res.data;
    },
    verify: async (phone, otp) => {
      const res = await storeApi.post('/auth/verify/', { phone, otp, app_type: 'STORE' });
      const accessToken = res.data.token || res.data.access;
      if (accessToken) {
        setCachedToken(accessToken);
        await AsyncStorage.setItem('store_token', accessToken);
        if (res.data.refresh) {
          await AsyncStorage.setItem('store_refresh_token', res.data.refresh);
        }
        await AsyncStorage.setItem('store_user', JSON.stringify(res.data.user));
      }
      return res.data;
    },
    me: async () => {
      const res = await storeApi.get('/auth/me/');
      return res.data;
    },
    switchStore: async (storeId) => {
      invalidateCache();
      const res = await storeApi.post('/auth/switch-store/', { store_id: storeId });
      return res.data;
    },
  };
}

export function createCatalogApi({
  storeApi,
  cachedFetch,
  invalidateCache,
  authorizedFetchWithTimeout,
  getActiveStoreId,
}) {
  return {
    getCategories: async (force = false) => {
      if (force) invalidateCache('catalog:categories');
      return cachedFetch('catalog:categories', async () => {
        const res = await storeApi.get('/catalog/categories/');
        return res.data;
      });
    },
    getAdminCategories: async (force = false) => {
      if (force) invalidateCache('catalog:admin_categories');
      return cachedFetch('catalog:admin_categories', async () => {
        const res = await storeApi.get('/admin/categories/?paginate=false');
        return Array.isArray(res.data) ? res.data : (res.data?.results || []);
      });
    },
    getBrands: async (force = false) => {
      if (force) invalidateCache('catalog:brands');
      return cachedFetch('catalog:brands', async () => {
        const res = await storeApi.get('/admin/brands/?paginate=false');
        return Array.isArray(res.data) ? res.data : (res.data?.results || []);
      });
    },
    createBrand: async (payload) => {
      invalidateCache('catalog:brands');
      const res = await storeApi.post('/admin/brands/', payload);
      return res.data;
    },
    createCategory: async (payload) => {
      invalidateCache('catalog:admin_categories');
      invalidateCache('catalog:categories');
      const res = await storeApi.post('/admin/categories/', payload);
      return res.data;
    },
    addNewProduct: async (formData) => {
      invalidateCache('catalog');
      return authorizedFetchWithTimeout('/admin/products/', {
        method: 'POST',
        body: formData,
        timeoutMessage: 'Product creation timed out after 60s. Please check network connection.',
      });
    },
    updateProduct: async (id, data) => {
      const isFormData = typeof FormData !== 'undefined' && data instanceof FormData;
      if (isFormData) {
        return authorizedFetchWithTimeout(`/admin/products/${id}/`, {
          method: 'PATCH',
          body: data,
          timeoutMessage: 'Update timed out after 60s. Please check network connection.',
        });
      }
      const res = await storeApi.patch(`/admin/products/${id}/`, data);
      return res.data;
    },
    uploadProductImage: async (id, photoUri, barcode, cropAnchor = 'center') => {
      const finalUri = typeof photoUri === 'object' && photoUri?.uri ? photoUri.uri : photoUri;
      const base64Data = typeof photoUri === 'object' && photoUri?.base64
        ? `data:image/jpeg;base64,${photoUri.base64}`
        : (typeof finalUri === 'string' && finalUri.startsWith('data:image/') ? finalUri : null);

      if (base64Data) {
        return authorizedFetchWithTimeout(`/admin/products/${id}/`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            image_base64: base64Data,
            crop_anchor: cropAnchor || 'center',
          }),
          timeoutMessage: 'Upload timed out after 60s. Please check network connection.',
        });
      }

      const cleanUri = String(finalUri || '').split('?')[0].split('#')[0];
      const normalizedUri = Platform.OS === 'android' && !cleanUri.startsWith('file://') && !cleanUri.startsWith('content://')
        ? `file://${cleanUri}`
        : cleanUri;
      const filename = cleanUri.split('/').pop() || `product_${barcode || id}.jpg`;
      const cleanName = filename.includes('.') ? filename : `product_${barcode || id}.jpg`;

      let fileToSend;
      if (Platform.OS === 'web') {
        if (typeof photoUri === 'object' && (photoUri instanceof Blob || (typeof File !== 'undefined' && photoUri instanceof File))) {
          fileToSend = photoUri;
        } else if (typeof photoUri === 'object' && photoUri?.file) {
          fileToSend = photoUri.file;
        } else {
          try {
            const blobRes = await fetch(finalUri);
            const blob = await blobRes.blob();
            fileToSend = new File([blob], cleanName, { type: blob.type || 'image/jpeg' });
          } catch {
            fileToSend = { uri: finalUri, name: cleanName, type: 'image/jpeg' };
          }
        }
      } else {
        fileToSend = {
          uri: normalizedUri,
          name: cleanName,
          type: 'image/jpeg',
        };
      }

      const formData = new FormData();
      formData.append('image_primary', fileToSend);
      formData.append('image', fileToSend);
      formData.append('crop_anchor', cropAnchor || 'center');

      return authorizedFetchWithTimeout(`/admin/products/${id}/`, {
        method: 'PATCH',
        body: formData,
        timeoutMessage: 'Upload timed out after 60s. Please check network connection.',
      });
    },
    searchCatalog: async (query) => {
      const res = await storeApi.get(`/admin/products/?q=${encodeURIComponent(query)}`);
      return res.data;
    },
    getAdminProductByBarcode: async (barcode) => {
      const clean = (barcode || '').trim();
      const res = await storeApi.get(`/admin/products/?barcode=${encodeURIComponent(clean)}`);
      const list = Array.isArray(res.data) ? res.data : (res.data?.results || []);
      const exact = list.find(
        (p) => (p.sku && p.sku.toLowerCase() === clean.toLowerCase()) || (p.barcode && p.barcode.toLowerCase() === clean.toLowerCase())
      );
      return exact || list[0] || null;
    },
    scanProduct: async (barcode, storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/catalog/products/by_barcode/?barcode=${encodeURIComponent(barcode)}&store_id=${activeStore}`);
      return res.data;
    },
  };
}

export function createVendorsApi({ storeApi, cachedFetch, invalidateCache }) {
  return {
    getActive: async (force = false) => {
      if (force) invalidateCache('vendors:active');
      return cachedFetch('vendors:active', async () => {
        try {
          const res = await storeApi.get('/vendors/active/');
          return Array.isArray(res.data) ? res.data : [];
        } catch {
          try {
            const fallbackRes = await storeApi.get('/admin/vendors/active_list/');
            return Array.isArray(fallbackRes.data) ? fallbackRes.data : [];
          } catch {
            return [];
          }
        }
      });
    },
  };
}

export function createPricingApi({ storeApi, invalidateCache, getActiveStoreId }) {
  return {
    getSummary: async (storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/admin/pricing/summary/?store_id=${activeStore}`);
      return res.data;
    },
    getPricing: async (barcode = null, storeId = null, params = {}) => {
      const activeStore = storeId || getActiveStoreId();
      let url = barcode
        ? `/admin/pricing/?barcode=${encodeURIComponent(barcode)}&store_id=${activeStore}&include_uninbounded=true`
        : `/admin/pricing/?store_id=${activeStore}&include_uninbounded=true`;
      if (params.limit) {
        url += `&limit=${params.limit}`;
      }
      if (params.stock_status) {
        url += `&stock_status=${params.stock_status}`;
      }
      if (params.search) {
        url += `&search=${encodeURIComponent(params.search)}`;
      }
      const res = await storeApi.get(url, params.signal ? { signal: params.signal } : undefined);
      return res.data;
    },
    createPricing: async (data) => {
      invalidateCache('pricing');
      const activeStore = getActiveStoreId();
      const res = await storeApi.post('/admin/pricing/', { store: activeStore, ...data });
      return res.data;
    },
    updatePricing: async (id, data) => {
      invalidateCache('pricing');
      const activeStore = getActiveStoreId();
      if (!id) {
        const res = await storeApi.post('/admin/pricing/', { store: activeStore, ...data });
        return res.data;
      }
      const res = await storeApi.patch(`/admin/pricing/${id}/`, { store_id: activeStore, ...data });
      return res.data;
    },
  };
}
