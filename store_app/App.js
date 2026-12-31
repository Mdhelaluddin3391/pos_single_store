/** @jsxImportSource react */
import React, { useEffect } from 'react';
import { AppState } from 'react-native';
import { StatusBar } from 'expo-status-bar';
import * as ExpoSplashScreen from 'expo-splash-screen';
import { NavigationContainer } from '@react-navigation/native';
import { createNativeStackNavigator } from '@react-navigation/native-stack';
import { SafeAreaProvider } from 'react-native-safe-area-context';

import { useAuthStore } from './src/store/useAuthStore';
import { useSettingsStore } from './src/store/useSettingsStore';
import LoginPage from './src/screens/LoginPage';
import TabNavigator from './src/navigation/TabNavigator';

import "./global.css"; // NativeWind CSS file

import SplashScreen from './src/screens/SplashScreen';
import Toast from './src/components/Toast';
import ServerMaintenanceModal from './src/components/ServerMaintenanceModal';
import GlobalPosQrModal from './src/components/GlobalPosQrModal';
import ErrorBoundary from './src/components/ErrorBoundary';
import { withStoreAccessGuard } from './src/components/RoleRestrictedScreen';
import { api } from './src/api/client';
import { usePosDisplayStore } from './src/store/usePosDisplayStore';
import { resolveStoreAppAccess } from './src/config/rbac';

ExpoSplashScreen.preventAutoHideAsync().catch(() => {});

const Stack = createNativeStackNavigator();

const GuardedPosScanner = withStoreAccessGuard(
  () => require('./src/screens/PosScannerPage').default,
  'canPosScan',
  'POS Scanner Restricted',
  'Live POS Scanner is only enabled for POS Counter Staff (Cashier / Supervisor / Manager) at Walk-in Super Stores.'
);
const GuardedPosQuickCatalog = withStoreAccessGuard(
  () => require('./src/screens/PosQuickCatalogPage').default,
  'canPosItems',
  'POS Quick Items Restricted',
  'POS Items & Loose Studio is only enabled on Walk-in Super Stores.'
);
const GuardedCustomerReturn = withStoreAccessGuard(
  () => require('./src/screens/CustomerReturnPage').default,
  'canCustomerReturn',
  'Customer Returns Restricted',
  'Customer Returns require Cashier, Store Associate, Supervisor, or Manager access on an active store.'
);
const GuardedPosQrDisplay = withStoreAccessGuard(
  () => require('./src/screens/PosQrDisplayPage').default,
  'canPosQrDisplay',
  'Counter QR Display Restricted',
  'Counter UPI QR Display requires Cashier, Supervisor, or Manager access.'
);
const GuardedStorePricing = withStoreAccessGuard(
  () => require('./src/screens/StorePricingPage').default,
  'canManagePricing',
  'Pricing Restricted',
  'Store Pricing requires Inventory Manager, Supervisor, or Manager access.'
);

function RootNavigator({ user }) {
  return (
    <Stack.Navigator
      key={user ? 'authenticated' : 'guest'}
      screenOptions={{ headerShown: false }}
    >
      {user ? (
        <>
          <Stack.Screen name="Main" component={TabNavigator} />
          <Stack.Screen name="Settings" getComponent={() => require('./src/screens/SettingsPage').default} />
          <Stack.Screen name="PosScanner" component={GuardedPosScanner} />
          <Stack.Screen name="PosQuickCatalog" component={GuardedPosQuickCatalog} />
          <Stack.Screen name="CustomerReturn" component={GuardedCustomerReturn} />
          <Stack.Screen name="PosQrDisplay" component={GuardedPosQrDisplay} />
          <Stack.Screen name="StorePricing" component={GuardedStorePricing} />
        </>
      ) : (
        <Stack.Screen name="Login" component={LoginPage} />
      )}
    </Stack.Navigator>
  );
}

export default function App() {
  const user = useAuthStore((s) => s.user);
  const userToken = useAuthStore((s) => s.token);
  const isAuthLoaded = useAuthStore((s) => s.isLoaded);
  const isSettingsLoaded = useSettingsStore((s) => s.isLoaded);

  useEffect(() => {
    useAuthStore.getState().init();
    useSettingsStore.getState().init();
  }, []);

  useEffect(() => {
    if (isAuthLoaded && isSettingsLoaded) {
      ExpoSplashScreen.hideAsync().catch(() => {});
    }
  }, [isAuthLoaded, isSettingsLoaded]);

  const userStoreId = user?.store;

  useEffect(() => {
    if (!userToken) return;
    let active = true;
    api.auth.me()
      .then((freshUser) => {
        if (active && freshUser?.id) {
          useAuthStore.getState().updateUser(freshUser);
        }
      })
      .catch(() => {});
    return () => { active = false; };
  }, [userToken]);

  // Daily 1:00 AM automatic security logout guard (on foreground resume + every 30s)
  useEffect(() => {
    if (!userToken) return;
    const enforceCutoff = async () => {
      const loggedOut = await useAuthStore.getState().checkDailyAutoLogout();
      if (loggedOut) {
        usePosDisplayStore.getState().stopSync();
        try {
          const { useToastStore } = require('./src/store/useToastStore');
          useToastStore.getState().showToast('Daily 1:00 AM security logout — please sign in again.', 'info');
        } catch {}
      }
    };
    enforceCutoff();
    const timer = setInterval(enforceCutoff, 30000);
    const sub = AppState.addEventListener('change', (nextState) => {
      if (nextState === 'active') {
        enforceCutoff();
      }
    });
    return () => {
      clearInterval(timer);
      sub?.remove?.();
    };
  }, [userToken]);

  useEffect(() => {
    const access = resolveStoreAppAccess(user);
    if (user && access.canPosQrDisplay) {
      usePosDisplayStore.getState().startSync();
    } else {
      usePosDisplayStore.getState().stopSync();
    }
    return () => {
      usePosDisplayStore.getState().stopSync();
    };
  }, [user, userStoreId]);

  if (!isAuthLoaded || !isSettingsLoaded) {
    return <SplashScreen />;
  }

  return (
    <ErrorBoundary>
      <SafeAreaProvider>
        <StatusBar style="light" />
        <NavigationContainer>
          <RootNavigator user={user} />
        </NavigationContainer>
        <Toast />
        <ServerMaintenanceModal />
        <GlobalPosQrModal />
      </SafeAreaProvider>
    </ErrorBoundary>
  );
}
