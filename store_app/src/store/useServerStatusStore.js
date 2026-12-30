import { create } from 'zustand';

let pendingOfflineTimer = null;
let consecutiveFailures = 0;

export const useServerStatusStore = create((set, get) => ({
  isServerOffline: false,
  offlineReason: null, // 'network_error' | 'gateway_error' | 'timeout'
  lastChecked: null,
  retryCount: 0,
  isChecking: false,
  offlineUrl: null,

  setServerOffline: (reason = 'network_error', url = null, immediate = false) => {
    const current = get();
    consecutiveFailures += 1;

    // If already offline, simply refresh timestamp and details
    if (current.isServerOffline) {
      set({
        offlineReason: reason,
        offlineUrl: url,
        lastChecked: Date.now(),
      });
      return;
    }

    // If immediate is explicitly requested or we have 3+ consecutive confirmed failures
    if (immediate || consecutiveFailures >= 3) {
      if (pendingOfflineTimer) {
        clearTimeout(pendingOfflineTimer);
        pendingOfflineTimer = null;
      }
      set({
        isServerOffline: true,
        offlineReason: reason,
        offlineUrl: url,
        retryCount: 0,
        lastChecked: Date.now(),
      });
      return;
    }

    // 1st/2nd failure: Debounce 5s to absorb Cloudflare SSL handshake / Wi-Fi channel switches.
    // If another request succeeds within 5s, the timer is cleared and the modal is NEVER shown!
    if (!pendingOfflineTimer) {
      pendingOfflineTimer = setTimeout(() => {
        pendingOfflineTimer = null;
        const nowCurrent = get();
        if (!nowCurrent.isServerOffline && consecutiveFailures >= 2) {
          set({
            isServerOffline: true,
            offlineReason: reason,
            offlineUrl: url,
            retryCount: 0,
            lastChecked: Date.now(),
          });
        }
      }, 5000);
    }
  },

  setServerOnline: () => {
    // Clear any pending debounce timer
    if (pendingOfflineTimer) {
      clearTimeout(pendingOfflineTimer);
      pendingOfflineTimer = null;
    }
    consecutiveFailures = 0;

    const current = get();
    if (current.isServerOffline || current.isChecking) {
      set({
        isServerOffline: false,
        offlineReason: null,
        offlineUrl: null,
        retryCount: 0,
        isChecking: false,
        lastChecked: Date.now(),
      });
    }
  },

  setChecking: (isChecking) => set({ isChecking }),

  incrementRetry: () => set((state) => ({ 
    retryCount: state.retryCount + 1,
    lastChecked: Date.now() 
  })),
}));

