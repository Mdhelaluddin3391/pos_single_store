export function createInventoryApi({ storeApi, invalidateCache, getActiveStoreId }) {
  return {
    checkBarcode: async (barcode, storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/inventory/inventory/check_barcode/?barcode=${encodeURIComponent(barcode)}&store_id=${activeStore}`);
      return res.data;
    },
    checkBin: async (binBarcode, storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/inventory/inventory/check_bin/?bin_barcode=${encodeURIComponent(binBarcode)}&store_id=${activeStore}`);
      return res.data;
    },
    adjustStock: async (inventoryId, payload) => {
      const activeStore = getActiveStoreId();
      const res = await storeApi.post(`/inventory/inventory/${inventoryId}/adjust/`, { store_id: activeStore, ...payload });
      return res.data;
    },
    onboard: async (data) => {
      const activeStore = getActiveStoreId();
      const res = await storeApi.post('/inventory/inventory/onboard/', { store_id: activeStore, ...data });
      return res.data;
    },
    inbound: async (data) => {
      invalidateCache('pricing');
      invalidateCache('inventory');
      const activeStore = getActiveStoreId();
      const res = await storeApi.post('/inventory/inventory/inbound/', { store_id: activeStore, ...data });
      return res.data;
    },
    posItemInbound: async (posItemId, data) => {
      invalidateCache('pricing');
      invalidateCache('inventory');
      invalidateCache('catalog');
      const activeStore = getActiveStoreId();
      const res = await storeApi.post(`/pos/items/${posItemId}/inbound/`, { store_id: activeStore, ...data });
      return res.data;
    },
    quickPosOnboard: async (data) => {
      invalidateCache('pricing');
      invalidateCache('inventory');
      invalidateCache('catalog');
      const activeStore = getActiveStoreId();
      const useLegacyOnline = data?.item_source === 'ONLINE_SKU' || (data?.allow_existing && !data?.is_pos_item && data?.product_id && !String(data.product_id).startsWith('pos_'));
      const endpoint = useLegacyOnline ? '/inventory/inventory/quick_pos_onboard/' : '/pos/items/quick_create/';
      const res = await storeApi.post(endpoint, { store_id: activeStore, ...data });
      return res.data;
    },
    getPosBarcodeDetails: async (barcode) => {
      const activeStore = getActiveStoreId();
      const res = await storeApi.get(`/catalog/products/by_barcode/?barcode=${encodeURIComponent(barcode)}&store_id=${activeStore}`);
      return res.data;
    },
    getPosItems: async (q = '') => {
      const activeStore = getActiveStoreId();
      const params = [`page_size=25`];
      if (activeStore) params.push(`store_id=${activeStore}`);
      if (q && q.trim()) params.push(`q=${encodeURIComponent(q.trim())}`);
      const res = await storeApi.get(`/pos/items/?${params.join('&')}`);
      return Array.isArray(res.data) ? res.data : (res.data?.results || []);
    },
    checkPosItemBarcode: async (barcode, storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/pos/items/check_barcode/?barcode=${encodeURIComponent(barcode)}&store_id=${activeStore}`);
      return res.data;
    },
    posItemCycleCount: async (posItemId, payload) => {
      invalidateCache('pricing');
      invalidateCache('inventory');
      const activeStore = getActiveStoreId();
      const res = await storeApi.post(`/pos/items/${posItemId}/cycle_count/`, { store_id: activeStore, ...payload });
      return res.data;
    },
    posItemUpdateBatch: async (posItemId, payload) => {
      invalidateCache('pricing');
      invalidateCache('inventory');
      const activeStore = getActiveStoreId();
      const res = await storeApi.patch(`/pos/items/${posItemId}/update_batch/`, { store_id: activeStore, ...payload });
      return res.data;
    },
    updateInventoryBatch: async (batchId, payload) => {
      invalidateCache('inventory');
      const res = await storeApi.patch(`/inventory/batches/${batchId}/`, payload);
      return res.data;
    },
  };
}

export function createProcurementApi({ storeApi, getActiveStoreId }) {
  return {
    getPO: async (poIdOrNumber) => {
      const res = await storeApi.get(`/inventory/procurement/po/${encodeURIComponent(poIdOrNumber)}/`);
      return res.data;
    },
    getRecentPOs: async (storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/inventory/procurement/po/${activeStore ? `?store_id=${activeStore}` : ''}`);
      return res.data?.results || [];
    },
    getPutawayQueue: async (storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/inventory/procurement/putaway-queue/${activeStore ? `?store_id=${activeStore}` : ''}`);
      return res.data;
    },
    executePutaway: async (data) => {
      const activeStore = getActiveStoreId();
      const res = await storeApi.post('/inventory/procurement/execute-putaway/', { store_id: activeStore, ...data });
      return res.data;
    },
    quarantineStagedItem: async (data) => {
      const activeStore = getActiveStoreId();
      const res = await storeApi.post('/inventory/procurement/quarantine-staged-grn-item/', { store_id: activeStore, ...data });
      return res.data;
    },
    getBoxManifest: async (boxBarcode, storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/inventory/procurement/receive-box/?box_barcode=${encodeURIComponent(boxBarcode)}${activeStore ? `&store_id=${activeStore}` : ''}`);
      return res.data;
    },
    getTransferBoxes: async (storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/inventory/procurement/outbound-transfer/${activeStore ? `?store_id=${activeStore}` : ''}`);
      return res.data;
    },
    confirmBoxInward: async (data) => {
      const activeStore = getActiveStoreId();
      const res = await storeApi.post('/inventory/procurement/receive-box/', { store_id: activeStore, ...data });
      return res.data;
    },
    dockReceiving: async (data) => {
      const activeStore = getActiveStoreId();
      const res = await storeApi.post('/inventory/procurement/receive-dock/', { store_id: activeStore, ...data });
      return res.data;
    },
    getProductBatches: async (productId, storeId = null) => {
      const activeStore = storeId || getActiveStoreId();
      const res = await storeApi.get(`/inventory/procurement/product-batches/?product_id=${productId}&store_id=${activeStore || ''}`);
      return res.data;
    },
  };
}

export function createOperationsApi({ storeApi, cachedFetch, invalidateCache, getActiveStoreId }) {
  return {
    getDashboardStats: async () => {
      try {
        const res = await storeApi.get('/orders/picktasks/summary_counts/');
        return res.data;
      } catch {
        const picksRes = await storeApi.get('/orders/picktasks/').catch(() => ({ data: [] }));
        const packagesRes = await storeApi.get('/orders/packages/').catch(() => ({ data: [] }));
        const picks = Array.isArray(picksRes.data) ? picksRes.data : (picksRes.data?.results || []);
        const packages = Array.isArray(packagesRes.data) ? packagesRes.data : (packagesRes.data?.results || []);
        const terminalStatuses = ['DELIVERED', 'COMPLETED', 'CANCELLED', 'RETURNED', 'FAILED'];
        const pendingPicks = picks.filter(
          (t) => (t.status === 'PENDING' || t.status === 'PICKING') && !terminalStatuses.includes(t.order?.status)
        ).length;
        const pendingDispatches = packages.filter(
          (p) => p.order_status === 'PACKING' && !terminalStatuses.includes(p.order_status)
        ).length;
        return { pending_picks: pendingPicks, pending_dispatches: pendingDispatches };
      }
    },
    getStagingBins: async (force = false) => {
      const storeId = getActiveStoreId();
      const cacheKey = `staging_bins:${storeId || 'default'}`;
      if (force) invalidateCache(cacheKey);
      return cachedFetch(cacheKey, async () => {
        try {
          const url = storeId ? `/store/staging-bins/?store_id=${storeId}` : '/store/staging-bins/';
          const res = await storeApi.get(url);
          return Array.isArray(res.data) ? res.data : (res.data?.results || []);
        } catch {
          return [];
        }
      }, 60000);
    },
    getPickTasks: async () => {
      const res = await storeApi.get('/orders/picktasks/');
      return Array.isArray(res.data) ? res.data : (res.data?.results || []);
    },
    completePickTask: async (taskId, pickedItems, binBarcode) => {
      const res = await storeApi.post(`/orders/picktasks/${taskId}/complete_pick/`, {
        picked_items: pickedItems,
        bin_barcode: binBarcode,
      });
      return res.data;
    },
    getPackages: async () => {
      const res = await storeApi.get('/orders/packages/');
      return Array.isArray(res.data) ? res.data : (res.data?.results || []);
    },
    stagePackage: async (packageId, binBarcode) => {
      const res = await storeApi.post(`/orders/packages/${packageId}/stage_package/`, { bin_barcode: binBarcode });
      return res.data;
    },
    dispatchPackage: async (packageId) => {
      const res = await storeApi.post(`/orders/packages/${packageId}/dispatch_package/`);
      return res.data;
    },
  };
}
