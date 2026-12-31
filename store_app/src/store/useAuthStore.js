import { create } from 'zustand';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { setCachedToken, clearCachedToken } from '../api/tokenManager';

/**
 * Compute the exact next 01:00:00 AM local timestamp (ms).
 * Any Store App session started during the day (or before 1:00 AM) expires sharply at 1:00 AM.
 */
export function computeNext1AmMs(nowMs = Date.now()) {
  const d = new Date(nowMs);
  const cutoff = new Date(d.getFullYear(), d.getMonth(), d.getDate(), 1, 0, 0, 0);
  if (nowMs >= cutoff.getTime()) {
    cutoff.setDate(cutoff.getDate() + 1);
  }
  return cutoff.getTime();
}

function resolveSessionExpiryMs(serverExpiresIso = null) {
  const local1Am = computeNext1AmMs();
  if (serverExpiresIso) {
    const parsed = Date.parse(serverExpiresIso);
    if (Number.isFinite(parsed) && parsed > Date.now()) {
      return Math.min(parsed, local1Am);
    }
  }
  return local1Am;
}

const SESSION_STORAGE_KEYS = [
  'store_token',
  'store_refresh_token',
  'store_user',
  'store_paired_meta',
  'store_device_id',
  'store_pairing_session',
  'store_session_expires_at',
];

export const useAuthStore = create((set, get) => ({
  user: null,
  token: null,
  pairedStore: null,
  deviceId: null,
  pairingSession: null, // { terminal_id, session_id, cashier_name, counter_name }
  sessionExpiresAt: null, // epoch ms — daily 1:00 AM hard cutoff
  isCatalogUnlocked: false,
  isLoaded: false,

  init: async () => {
    try {
      const pairs = await AsyncStorage.multiGet([
        'store_token',
        'store_user',
        'store_paired_meta',
        'store_device_id',
        'store_pairing_session',
        'store_session_expires_at',
      ]);
      const token = pairs[0]?.[1] ?? null;
      const userStr = pairs[1]?.[1] ?? null;
      const pairedStr = pairs[2]?.[1] ?? null;
      const deviceId = pairs[3]?.[1] ?? null;
      const sessStr = pairs[4]?.[1] ?? null;
      const expStr = pairs[5]?.[1] ?? null;

      let user = null;
      let pairedStore = null;
      let pairingSession = null;
      if (userStr) {
        try {
          user = JSON.parse(userStr);
        } catch {
          await AsyncStorage.multiRemove(['store_user', 'store_token']);
        }
      }
      if (pairedStr) {
        try {
          pairedStore = JSON.parse(pairedStr);
        } catch {
          pairedStore = null;
        }
      }
      if (sessStr) {
        try {
          pairingSession = JSON.parse(sessStr);
        } catch {
          pairingSession = null;
        }
      }

      // Daily 1:00 AM security check immediately on cold app launch
      let sessionExpiresAt = expStr ? Number(expStr) : null;
      if (user && token) {
        if (Number.isFinite(sessionExpiresAt) && sessionExpiresAt > 0 && Date.now() >= sessionExpiresAt) {
          clearCachedToken();
          await AsyncStorage.multiRemove(SESSION_STORAGE_KEYS);
          set({
            token: null,
            user: null,
            pairedStore: null,
            deviceId: null,
            pairingSession: null,
            sessionExpiresAt: null,
            isCatalogUnlocked: false,
            isLoaded: true,
          });
          return;
        }
        if (!Number.isFinite(sessionExpiresAt) || sessionExpiresAt <= 0) {
          sessionExpiresAt = computeNext1AmMs();
          await AsyncStorage.setItem('store_session_expires_at', String(sessionExpiresAt)).catch(() => {});
        }
      } else {
        sessionExpiresAt = null;
      }

      const activeToken = user ? token : null;
      if (activeToken) {
        setCachedToken(activeToken);
      } else {
        clearCachedToken();
      }
      set({
        token: activeToken,
        user,
        pairedStore,
        deviceId,
        pairingSession,
        sessionExpiresAt,
        isLoaded: true,
      });
    } catch (e) {
      clearCachedToken();
      set({ isLoaded: true });
    }
  },

  login: async (user, token, refreshToken = null, pairedStore = null, deviceId = null, sessionExpiresAtIso = null) => {
    const expMs = resolveSessionExpiryMs(sessionExpiresAtIso);
    await AsyncStorage.setItem('store_token', token);
    if (refreshToken) await AsyncStorage.setItem('store_refresh_token', refreshToken);
    await AsyncStorage.setItem('store_user', JSON.stringify(user));
    await AsyncStorage.setItem('store_session_expires_at', String(expMs));
    if (pairedStore) await AsyncStorage.setItem('store_paired_meta', JSON.stringify(pairedStore));
    if (deviceId) await AsyncStorage.setItem('store_device_id', String(deviceId));
    setCachedToken(token);
    set({
      user,
      token,
      sessionExpiresAt: expMs,
      ...(pairedStore ? { pairedStore } : {}),
      ...(deviceId ? { deviceId: String(deviceId) } : {}),
    });
  },

  checkDailyAutoLogout: async () => {
    const state = get();
    if (!state.user || !state.token) return false;
    const expMs = state.sessionExpiresAt;
    if (Number.isFinite(expMs) && expMs > 0 && Date.now() >= expMs) {
      await get().logout();
      return true;
    }
    return false;
  },

  updateUser: async (freshUser) => {
    if (!freshUser?.id) return;
    await AsyncStorage.setItem('store_user', JSON.stringify(freshUser));
    set((state) => ({ user: { ...(state.user || {}), ...freshUser } }));
  },

  setPairedMeta: async (pairedStore, deviceId, pairingSession = undefined) => {
    if (pairedStore) await AsyncStorage.setItem('store_paired_meta', JSON.stringify(pairedStore));
    if (deviceId) await AsyncStorage.setItem('store_device_id', String(deviceId));
    if (pairingSession) await AsyncStorage.setItem('store_pairing_session', JSON.stringify(pairingSession));
    set((state) => ({
      pairedStore: pairedStore ?? state.pairedStore,
      deviceId: deviceId !== undefined ? (deviceId ? String(deviceId) : null) : state.deviceId,
      pairingSession: pairingSession !== undefined ? pairingSession : state.pairingSession,
    }));
  },

  clearPairing: async () => {
    await AsyncStorage.multiRemove(['store_device_id', 'store_pairing_session']);
    set({ deviceId: null, pairingSession: null });
  },

  logout: async () => {
    clearCachedToken();
    set({
      user: null,
      token: null,
      pairedStore: null,
      deviceId: null,
      pairingSession: null,
      sessionExpiresAt: null,
      isCatalogUnlocked: false,
    });
    await AsyncStorage.multiRemove(SESSION_STORAGE_KEYS);
  },

  unlockCatalog: () => {
    set({ isCatalogUnlocked: true });
  },

  lockCatalog: () => {
    set({ isCatalogUnlocked: false });
  },
}));
