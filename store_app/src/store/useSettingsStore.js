import { create } from 'zustand';
import AsyncStorage from '@react-native-async-storage/async-storage';

export const useSettingsStore = create((set) => ({
  scannerMode: 'CAMERA', // 'CAMERA' | 'LASER'
  scanMethod: 'TRIGGER', // 'TRIGGER' (button click / tap to scan) by default | 'AUTO' (continuous)
  isFlashlightEnabled: false,
  isBeepEnabled: true,
  isLoaded: false,

  init: async () => {
    try {
      const pairs = await AsyncStorage.multiGet([
        'scannerMode',
        'scanMethod',
        'isFlashlightEnabled',
        'isBeepEnabled',
      ]);
      const storedMode = pairs[0]?.[1];
      const storedScanMethod = pairs[1]?.[1];
      const storedFlashlight = pairs[2]?.[1];
      const storedBeep = pairs[3]?.[1];
      
      const updates = {};
      if (storedMode) updates.scannerMode = storedMode;
      if (storedScanMethod) updates.scanMethod = storedScanMethod;
      if (storedFlashlight !== null) updates.isFlashlightEnabled = storedFlashlight === 'true';
      if (storedBeep !== null) updates.isBeepEnabled = storedBeep === 'true';
      
      if (Object.keys(updates).length > 0) {
        set(updates);
      }
    } catch (e) {
      console.error('Failed to load settings', e);
    } finally {
      set({ isLoaded: true });
    }
  },

  setScannerMode: async (mode) => {
    set({ scannerMode: mode });
    try {
      await AsyncStorage.setItem('scannerMode', mode);
    } catch (e) {
      console.error('Failed to save scanner mode', e);
    }
  },

  setScanMethod: async (method) => {
    set({ scanMethod: method });
    try {
      await AsyncStorage.setItem('scanMethod', method);
    } catch (e) {
      console.error('Failed to save scan method', e);
    }
  },

  toggleScanMethod: async () => {
    set((state) => {
      const next = state.scanMethod === 'AUTO' ? 'TRIGGER' : 'AUTO';
      AsyncStorage.setItem('scanMethod', next).catch(e => console.error('Failed to save scan method', e));
      return { scanMethod: next };
    });
  },

  toggleFlashlight: async () => {
    set((state) => {
      const newValue = !state.isFlashlightEnabled;
      AsyncStorage.setItem('isFlashlightEnabled', newValue.toString()).catch(e => console.error('Failed to save flashlight setting', e));
      return { isFlashlightEnabled: newValue };
    });
  },

  toggleBeep: async () => {
    set((state) => {
      const newValue = !state.isBeepEnabled;
      AsyncStorage.setItem('isBeepEnabled', newValue.toString()).catch(e => console.error('Failed to save beep setting', e));
      return { isBeepEnabled: newValue };
    });
  },
}));
