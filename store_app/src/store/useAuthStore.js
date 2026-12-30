import { create } from 'zustand';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { setCachedToken, clearCachedToken } from '../api/tokenManager';

export const useAuthStore = create((set) => ({
  user: null,
  token: null,
  isCatalogUnlocked: false,
  isLoaded: false,

  init: async () => {
    try {
      const pairs = await AsyncStorage.multiGet(['store_token', 'store_user']);
      const token = pairs[0]?.[1] ?? null;
      const userStr = pairs[1]?.[1] ?? null;
      let user = null;
      if (userStr) {
        try {
          user = JSON.parse(userStr);
        } catch {
          await AsyncStorage.multiRemove(['store_user', 'store_token']);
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
        isLoaded: true
      });
    } catch (e) {
      clearCachedToken();
      set({ isLoaded: true });
    }
  },

  login: async (user, token, refreshToken = null) => {
    await AsyncStorage.setItem('store_token', token);
    if (refreshToken) await AsyncStorage.setItem('store_refresh_token', refreshToken);
    await AsyncStorage.setItem('store_user', JSON.stringify(user));
    setCachedToken(token);
    set({ user, token });
  },

  updateUser: async (freshUser) => {
    if (!freshUser?.id) return;
    await AsyncStorage.setItem('store_user', JSON.stringify(freshUser));
    set((state) => ({ user: { ...(state.user || {}), ...freshUser } }));
  },

  logout: async () => {
    clearCachedToken();
    set({ user: null, token: null, isCatalogUnlocked: false });
    await AsyncStorage.multiRemove(['store_token', 'store_refresh_token', 'store_user']);
  },

  unlockCatalog: () => {
    set({ isCatalogUnlocked: true });
  },

  lockCatalog: () => {
    set({ isCatalogUnlocked: false });
  }
}));
