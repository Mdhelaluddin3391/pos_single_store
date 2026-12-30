import { create } from 'zustand';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { usePosDisplayStore } from './usePosDisplayStore';

export const useSettingsStore = create((set) => ({
  scannerMode: 'CAMERA', // 'CAMERA' | 'LASER'
  scanMethod: 'TRIGGER', // 'TRIGGER' (button click / tap to scan) by default | 'AUTO' (continuous)
  counterName: 'Counter 1', // Paired POS terminal name (matches Desktop Settings -> Counter Name)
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
        'counterName',
      ]);
      const storedMode = pairs[0]?.[1];
      const storedScanMethod = pairs[1]?.[1];
      const storedFlashlight = pairs[2]?.[1];
      const storedBeep = pairs[3]?.[1];
      const storedCounter = pairs[4]?.[1];
      
      const updates = {};
      if (storedMode) updates.scannerMode = storedMode;
      if (storedScanMethod) updates.scanMethod = storedScanMethod;
      if (storedFlashlight !== null) updates.isFlashlightEnabled = storedFlashlight === 'true';
      if (storedBeep !== null) updates.isBeepEnabled = storedBeep === 'true';
      if (storedCounter && storedCounter.trim()) {
        updates.counterName = storedCounter.trim();
        usePosDisplayStore.getState().setPairedCounterName(storedCounter.trim());
      } else {
        usePosDisplayStore.getState().setPairedCounterName('Counter 1');
      }
      
      if (Object.keys(updates).length > 0) {
        set(updates);
      }
    } catch (e) {
      console.error('Failed to load settings', e);
    } finally {
      set({ isLoaded: true });
    }
  },

  setCounterName: async (name) => {
    const clean = String(name || 'Counter 1').trim() || 'Counter 1';
    set({ counterName: clean });
    usePosDisplayStore.getState().setPairedCounterName(clean);
    try {
      await AsyncStorage.setItem('counterName', clean);
    } catch (e) {
      console.error('Failed to save counter name', e);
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
