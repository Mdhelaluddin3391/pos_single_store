import { create } from 'zustand';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { setCachedToken, clearCachedToken } from '../api/tokenManager';

export const useAuthStore = create((set) => ({
  user: null,
  token: null,
  pairedStore: null,
  deviceId: null,
  pairingSession: null, // { terminal_id, session_id, cashier_name, counter_name }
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
      ]);
      const token = pairs[0]?.[1] ?? null;
      const userStr = pairs[1]?.[1] ?? null;
      const pairedStr = pairs[2]?.[1] ?? null;
      const deviceId = pairs[3]?.[1] ?? null;
      const sessStr = pairs[4]?.[1] ?? null;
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
        isLoaded: true,
      });
    } catch (e) {
      clearCachedToken();
      set({ isLoaded: true });
    }
  },

  login: async (user, token, refreshToken = null, pairedStore = null, deviceId = null) => {
    await AsyncStorage.setItem('store_token', token);
    if (refreshToken) await AsyncStorage.setItem('store_refresh_token', refreshToken);
    await AsyncStorage.setItem('store_user', JSON.stringify(user));
    if (pairedStore) await AsyncStorage.setItem('store_paired_meta', JSON.stringify(pairedStore));
    if (deviceId) await AsyncStorage.setItem('store_device_id', String(deviceId));
    setCachedToken(token);
    set({
      user,
      token,
      ...(pairedStore ? { pairedStore } : {}),
      ...(deviceId ? { deviceId: String(deviceId) } : {}),
    });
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
    set({ user: null, token: null, pairedStore: null, deviceId: null, pairingSession: null, isCatalogUnlocked: false });
    await AsyncStorage.multiRemove([
      'store_token',
      'store_refresh_token',
      'store_user',
      'store_paired_meta',
      'store_device_id',
      'store_pairing_session',
    ]);
  },

  unlockCatalog: () => {
    set({ isCatalogUnlocked: true });
  },

  lockCatalog: () => {
    set({ isCatalogUnlocked: false });
  },
}));
