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
    // Single-store POS: Mega Hub box transfers are disabled (safe no-op stubs)
    getBoxManifest: async () => ({ items: [] }),
    getTransferBoxes: async () => ({ incoming_boxes: [] }),
    confirmBoxInward: async () => ({ status: 'disabled_single_store' }),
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

export function createOperationsApi() {
  // Single-store POS does not run online dark-store pick/pack/rider fulfillment
  return {
    getDashboardStats: async () => ({ pending_picks: 0, pending_dispatches: 0 }),
    getStagingBins: async () => [],
    getPickTasks: async () => [],
    completePickTask: async () => ({ status: 'disabled_single_store' }),
    getPackages: async () => [],
    stagePackage: async () => ({ status: 'disabled_single_store' }),
    dispatchPackage: async () => ({ status: 'disabled_single_store' }),
  };
}
