import { create } from 'zustand';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { usePosDisplayStore } from './usePosDisplayStore';

export const useSettingsStore = create((set) => ({
  scannerMode: 'CAMERA', // 'CAMERA' | 'LASER'
  scanMethod: 'TRIGGER', // 'TRIGGER' (button click / tap to scan) by default | 'AUTO' (continuous)
  counterName: 'Counter 1', // Paired POS terminal name (matches Desktop Settings -> Counter Name)
  counters: ['Counter 1'], // Dynamic list of store counters synced from backend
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
        'storeCounters',
      ]);
      const storedMode = pairs[0]?.[1];
      const storedScanMethod = pairs[1]?.[1];
      const storedFlashlight = pairs[2]?.[1];
      const storedBeep = pairs[3]?.[1];
      const storedCounter = pairs[4]?.[1];
      const storedCountersRaw = pairs[5]?.[1];
      
      const updates = {};
      if (storedMode) updates.scannerMode = storedMode;
      if (storedScanMethod) updates.scanMethod = storedScanMethod;
      if (storedFlashlight !== null) updates.isFlashlightEnabled = storedFlashlight === 'true';
      if (storedBeep !== null) updates.isBeepEnabled = storedBeep === 'true';
      if (storedCountersRaw) {
        try {
          const parsed = JSON.parse(storedCountersRaw);
          if (Array.isArray(parsed) && parsed.length > 0) {
            updates.counters = parsed.map((c) => String(c || '').trim()).filter(Boolean);
          }
        } catch {}
      }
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

  setCounters: async (list) => {
    if (!Array.isArray(list)) return;
    const clean = [];
    const seen = new Set();
    for (const c of list) {
      const nm = String(c || '').trim().slice(0, 40);
      if (nm && !seen.has(nm.toLowerCase())) {
        seen.add(nm.toLowerCase());
        clean.push(nm);
      }
    }
    if (clean.length === 0) clean.push('Counter 1');
    set({ counters: clean });
    try {
      await AsyncStorage.setItem('storeCounters', JSON.stringify(clean));
    } catch (e) {
      console.error('Failed to save store counters', e);
    }
  },

  setCounterName: async (name) => {
    const clean = String(name || 'Counter 1').trim() || 'Counter 1';
    set({ counterName: clean });
    const disp = usePosDisplayStore.getState();
    disp.setPairedCounterName(clean);
    if (typeof disp.fetchLatestState === 'function') {
      disp.fetchLatestState();
    }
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
