import { create } from 'zustand';

export const useToastStore = create((set) => ({
  visible: false,
  message: '',
  type: 'info', // 'success', 'error', 'info'
  showToast: (message, type = 'info') => {
    set({ visible: true, message, type });
  },
  hideToast: () => set({ visible: false })
}));
