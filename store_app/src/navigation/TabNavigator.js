/** @jsxImportSource react */
import React from 'react';
import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { LayoutDashboard, ScanBarcode, PlusSquare, Camera, QrCode, IndianRupee, PackagePlus } from 'lucide-react-native';
import { useAuthStore } from '../store/useAuthStore';
import { resolveStoreAppAccess } from '../config/rbac';
import { withStoreAccessGuard } from '../components/RoleRestrictedScreen';

import DashboardPage from '../screens/DashboardPage';

const Tab = createBottomTabNavigator();

const GuardedInboundTab = withStoreAccessGuard(
  () => require('../screens/InboundPage').default,
  'canInbound',
  'Inbound Restricted',
  'Inbound & GRN Receiving requires Inventory Manager, Associate, Supervisor, or Manager access.'
);
const GuardedInventoryTab = withStoreAccessGuard(
  () => require('../screens/InventoryPricingPage').default,
  'canInventoryAudit',
  'Inventory Restricted',
  'Inventory & Cycle Counts require Inventory Manager, Associate, Supervisor, or Manager access.'
);
const GuardedPosScannerTab = withStoreAccessGuard(
  () => require('../screens/PosScannerPage').default,
  'canPosScan',
  'POS Scanner Restricted',
  'Live POS Scanner requires Cashier or Store Staff access.'
);
const GuardedPosQuickTab = withStoreAccessGuard(
  () => require('../screens/PosQuickCatalogPage').default,
  'canPosItems',
  'Products Restricted',
  'Product management requires Inventory Manager, Supervisor, or Manager access.'
);
const GuardedPricingTab = withStoreAccessGuard(
  () => require('../screens/StorePricingPage').default,
  'canManagePricing',
  'Pricing Restricted',
  'Store Pricing requires Inventory Manager, Supervisor, or Manager access.'
);
const GuardedPosQrTab = withStoreAccessGuard(
  () => require('../screens/PosQrDisplayPage').default,
  'canPosQrDisplay',
  'Counter QR Restricted',
  'Counter UPI QR Display requires Cashier, Supervisor, or Manager access.'
);

export default function TabNavigator() {
  const user = useAuthStore((s) => s.user);
  const access = resolveStoreAppAccess(user);

  return (
    <Tab.Navigator
      key={`single-${access.role}`}
      screenOptions={{
        headerShown: false,
        tabBarStyle: {
          backgroundColor: '#11151C',
          borderTopColor: '#232936',
          height: 64,
          paddingBottom: 9,
          paddingTop: 5,
        },
        tabBarActiveTintColor: '#4ADE80',
        tabBarInactiveTintColor: '#64748B',
        tabBarLabelStyle: {
          fontSize: 10,
          fontWeight: '600',
        },
      }}
    >
      <Tab.Screen
        name="Home"
        component={DashboardPage}
        options={{
          tabBarLabel: 'Home',
          tabBarIcon: ({ color, size }) => <LayoutDashboard color={color} size={size} />,
        }}
      />
      {access.canPosScan && (
        <Tab.Screen
          name="PosScannerTab"
          component={GuardedPosScannerTab}
          options={{
            tabBarLabel: 'Scan',
            tabBarIcon: ({ color, size }) => <Camera color={color} size={size} />,
          }}
        />
      )}
      {access.canPosQrDisplay && (
        <Tab.Screen
          name="QRCode"
          component={GuardedPosQrTab}
          options={{
            tabBarLabel: 'QR Pay',
            tabBarIcon: ({ color, size }) => <QrCode color={color} size={size} />,
          }}
        />
      )}
      {access.canPosItems && (
        <Tab.Screen
          name="PosQuickTab"
          component={GuardedPosQuickTab}
          options={{
            tabBarLabel: 'Products',
            tabBarIcon: ({ color, size }) => <PlusSquare color={color} size={size} />,
          }}
        />
      )}
      {access.canManagePricing && (
        <Tab.Screen
          name="PricingTab"
          component={GuardedPricingTab}
          options={{
            tabBarLabel: 'Pricing',
            tabBarIcon: ({ color, size }) => <IndianRupee color={color} size={size} />,
          }}
        />
      )}
      {access.canInbound && (
        <Tab.Screen
          name="Inbound"
          component={GuardedInboundTab}
          options={{
            tabBarLabel: 'GRN',
            tabBarIcon: ({ color, size }) => <PackagePlus color={color} size={size} />,
          }}
        />
      )}
      {access.canInventoryAudit && (
        <Tab.Screen
          name="Inventory"
          component={GuardedInventoryTab}
          options={{
            tabBarLabel: 'Stock',
            tabBarIcon: ({ color, size }) => <ScanBarcode color={color} size={size} />,
          }}
        />
      )}
    </Tab.Navigator>
  );
}
