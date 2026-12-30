import { AppState } from 'react-native';
import { create } from 'zustand';
import { storeApi, getActiveStoreId, API_URL } from '../api/client';
import { useAuthStore } from './useAuthStore';

let wsInstance = null;
let reconnectTimer = null;
let pollTimer = null;
let pingInterval = null;
let appStateSub = null;
let isSyncActive = false;
let isAppActive = AppState.currentState === 'active';

function slugCounter(name) {
  return String(name || '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 40);
}

function isDisplayPayloadSame(prev, next) {
  if (!prev || !next) return false;
  return (
    prev.status === next.status &&
    Number(prev.total_amount || 0) === Number(next.total_amount || 0) &&
    Number(prev.qr_amount || 0) === Number(next.qr_amount || 0) &&
    String(prev.counter_slug || '') === String(next.counter_slug || '') &&
    prev.payment_method === next.payment_method &&
    prev.upi_url === next.upi_url &&
    (prev.items_count || 0) === (next.items_count || 0)
  );
}

const UPI_ACTIVE_METHODS = new Set(['UPI', 'UPI/CARD', 'MIXED', 'SPLIT']);

export const usePosDisplayStore = create((set, get) => ({
  displayData: null,
  isModalVisible: false,
  dismissedBillKey: null,
  wsConnected: false,
  pairedCounterName: '',

  setPairedCounterName: (name) => set({ pairedCounterName: String(name || '').trim() }),

  openModal: () => set({ isModalVisible: true }),

  closeModal: () => {
    const { displayData } = get();
    const amt = Number(displayData?.qr_amount || displayData?.total_amount || 0);
    const billKey = displayData
      ? `${amt}_${displayData.items_count || (displayData.items ? displayData.items.length : 0)}`
      : 'dismissed';
    set({ isModalVisible: false, dismissedBillKey: billKey });
  },

  updateDisplayState: (newData) => {
    if (!newData) return;
    const { dismissedBillKey, displayData, pairedCounterName } = get();
    const pairedSlug = slugCounter(pairedCounterName);
    const incomingSlug = slugCounter(newData.counter_slug || newData.counter_name);
    if (pairedSlug && incomingSlug && pairedSlug !== incomingSlug) {
      return;
    }
    if (isDisplayPayloadSame(displayData, newData)) {
      return;
    }

    const pm = String(newData.payment_method || '').toUpperCase();
    const qrAmt = Number(newData.qr_amount || newData.total_amount || 0);
    const isOnlineUpiActive =
      newData.status === 'ACTIVE' &&
      qrAmt > 0 &&
      UPI_ACTIVE_METHODS.has(pm) &&
      Boolean(newData.upi_url || newData.qr_base64);

    if (isOnlineUpiActive) {
      const currentBillKey = `${qrAmt}_${newData.items_count || (newData.items ? newData.items.length : 0)}`;
      const shouldAutoOpen = dismissedBillKey !== currentBillKey;
      set({
        displayData: newData,
        isModalVisible: shouldAutoOpen ? true : get().isModalVisible,
      });
    } else {
      set({
        displayData: newData,
        isModalVisible: false,
        dismissedBillKey: null,
      });
    }
  },

  fetchLatestState: async () => {
    if (!isAppActive) return;
    try {
      const user = useAuthStore.getState().user;
      const token = useAuthStore.getState().token;
      if (!user || !token) return;
      const storeId = getActiveStoreId() || user?.store || 1;
      const counter = get().pairedCounterName;
      const cq = counter ? `&counter_name=${encodeURIComponent(counter)}` : '';
      const res = await storeApi.get(`/orders/pos_display_sync/?store_id=${storeId}${cq}`);
      if (res.data) {
        get().updateDisplayState(res.data);
      }
    } catch (_) {}
  },

  startSync: () => {
    const user = useAuthStore.getState().user;
    const token = useAuthStore.getState().token;
    if (!user || !token) return;

    isSyncActive = true;
    if (wsInstance && wsInstance.readyState === WebSocket.OPEN) return;

    const storeId = getActiveStoreId() || user?.store || 1;

    get().fetchLatestState();

    const connectWs = () => {
      if (!isSyncActive || !isAppActive) return;
      try {
        const activeUser = useAuthStore.getState().user;
        const activeToken = useAuthStore.getState().token;
        if (!activeUser || !activeToken) return;

        const cleanBase = (API_URL || 'https://exidash.feroxtimes.com/api')
          .replace(/\/api\/?$/, '')
          .replace(/^http:\/\//, 'ws://')
          .replace(/^https:\/\//, 'wss://')
          .replace(/\/+$/, '');

        const ws = new WebSocket(`${cleanBase}/ws/pos_scanner/?store_id=${storeId}&token=${encodeURIComponent(activeToken)}`);
        wsInstance = ws;

        ws.onopen = () => {
          set({ wsConnected: true });
          clearInterval(pingInterval);
          pingInterval = setInterval(() => {
            if (ws.readyState === WebSocket.OPEN) {
              try {
                ws.send(JSON.stringify({ type: 'ping' }));
              } catch (_) {}
            }
          }, 15000);
        };

        ws.onmessage = (event) => {
          try {
            const msg = JSON.parse(event.data);
            if (msg.type === 'display_update' && msg.data) {
              get().updateDisplayState(msg.data);
            }
          } catch (_) {}
        };

        ws.onclose = () => {
          set({ wsConnected: false });
          clearInterval(pingInterval);
          clearTimeout(reconnectTimer);
          if (isSyncActive && isAppActive) {
            reconnectTimer = setTimeout(connectWs, 5000);
          }
        };

        ws.onerror = () => {
          set({ wsConnected: false });
        };
      } catch (_) {
        set({ wsConnected: false });
        clearTimeout(reconnectTimer);
        if (isSyncActive && isAppActive) {
          reconnectTimer = setTimeout(connectWs, 5000);
        }
      }
    };

    connectWs();

    // Fallback poll ONLY when WebSocket is disconnected and app is foregrounded
    clearInterval(pollTimer);
    pollTimer = setInterval(() => {
      if (isAppActive && !get().wsConnected) {
        get().fetchLatestState();
      }
    }, 10000);

    if (!appStateSub) {
      appStateSub = AppState.addEventListener('change', (nextState) => {
        isAppActive = nextState === 'active';
        if (!isSyncActive) return;
        if (isAppActive) {
          get().fetchLatestState();
          if (!wsInstance || wsInstance.readyState !== WebSocket.OPEN) {
            connectWs();
          }
        } else {
          clearTimeout(reconnectTimer);
          clearInterval(pingInterval);
          if (wsInstance) {
            try { wsInstance.close(); } catch (_) {}
            wsInstance = null;
          }
          set({ wsConnected: false });
        }
      });
    }
  },

  stopSync: () => {
    isSyncActive = false;
    clearTimeout(reconnectTimer);
    clearInterval(pollTimer);
    clearInterval(pingInterval);
    if (appStateSub) {
      try { appStateSub.remove(); } catch (_) {}
      appStateSub = null;
    }
    if (wsInstance) {
      try {
        wsInstance.close();
      } catch (_) {}
      wsInstance = null;
    }
    set({ wsConnected: false });
  },
}));
