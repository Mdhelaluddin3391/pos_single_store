/** @jsxImportSource react */
import React from 'react';
import { createBottomTabNavigator } from '@react-navigation/bottom-tabs';
import { LayoutDashboard, PackageSearch, PlusSquare, ScanBarcode, Camera, QrCode, RefreshCcw } from 'lucide-react-native';
import { useAuthStore } from '../store/useAuthStore';
import { resolveStoreAppAccess } from '../config/rbac';
import { withStoreAccessGuard } from '../components/RoleRestrictedScreen';

import DashboardPage from '../screens/DashboardPage';

const Tab = createBottomTabNavigator();

const GuardedPickTaskTab = withStoreAccessGuard(
  () => require('../screens/PickTaskPage').default,
  'canPickAndPack',
  'Pick & Pack Restricted',
  'Pick & Pack is restricted to Online Dark Store fulfillment staff (Picker & Packer, Associate, Supervisor, or Manager).'
);
const GuardedInboundTab = withStoreAccessGuard(
  () => require('../screens/InboundPage').default,
  'canInbound',
  'Inbound Restricted',
  'Inbound & Put-Away is restricted to Inventory, Fulfillment, Supervisor, or Manager staff.'
);
const GuardedInventoryTab = withStoreAccessGuard(
  () => require('../screens/InventoryPricingPage').default,
  'canInventoryAudit',
  'Inventory Restricted',
  'Inventory & Bin Audits are restricted to Inventory, Fulfillment, Supervisor, or Manager staff.'
);
const GuardedPosScannerTab = withStoreAccessGuard(
  () => require('../screens/PosScannerPage').default,
  'canPosScan',
  'POS Scanner Restricted',
  'Live POS Scanner is available only on Walk-in Super Stores for POS staff.'
);
const GuardedPosQuickTab = withStoreAccessGuard(
  () => require('../screens/PosQuickCatalogPage').default,
  'canPosItems',
  'POS Items Restricted',
  'POS Quick Catalog is available only on Walk-in Super Stores.'
);
const GuardedPosQrTab = withStoreAccessGuard(
  () => require('../screens/PosQrDisplayPage').default,
  'canPosQrDisplay',
  'Counter QR Restricted',
  'Counter UPI QR Display is available only on Walk-in Super Stores.'
);
const GuardedRtoReturnsTab = withStoreAccessGuard(
  () => require('../screens/ReturnTaskPage').default,
  'canRtoPutaway',
  'RTO Putaway Restricted',
  'RTO Putaway is restricted to Online Dark Store fulfillment & inventory staff.'
);

export default function TabNavigator() {
  const user = useAuthStore((s) => s.user);
  const access = resolveStoreAppAccess(user);

  return (
    <Tab.Navigator
      key={`${access.storeType}-${access.role}`}
      screenOptions={{
        headerShown: false,
        tabBarStyle: {
          backgroundColor: '#1E1E1E',
          borderTopColor: '#333',
          height: 65,
          paddingBottom: 10,
          paddingTop: 5,
        },
        tabBarActiveTintColor: '#00E676',
        tabBarInactiveTintColor: '#666',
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
      {access.canPickAndPack && (
        <Tab.Screen
          name="Picks"
          component={GuardedPickTaskTab}
          options={{
            tabBarLabel: 'Pick & Pack',
            tabBarIcon: ({ color, size }) => <PackageSearch color={color} size={size} />,
          }}
        />
      )}
      {access.canInbound && (
        <Tab.Screen
          name="Inbound"
          component={GuardedInboundTab}
          options={{
            tabBarLabel: 'Inbound',
            tabBarIcon: ({ color, size }) => <PlusSquare color={color} size={size} />,
          }}
        />
      )}
      {access.canInventoryAudit && (
        <Tab.Screen
          name="Inventory"
          component={GuardedInventoryTab}
          options={{
            tabBarLabel: 'Inventory',
            tabBarIcon: ({ color, size }) => <ScanBarcode color={color} size={size} />,
          }}
        />
      )}
      {access.canPosScan && (
        <Tab.Screen
          name="PosScannerTab"
          component={GuardedPosScannerTab}
          options={{
            tabBarLabel: 'POS Scan',
            tabBarIcon: ({ color, size }) => <Camera color={color} size={size} />,
          }}
        />
      )}
      {access.canPosItems && (
        <Tab.Screen
          name="PosQuickTab"
          component={GuardedPosQuickTab}
          options={{
            tabBarLabel: 'POS Items',
            tabBarIcon: ({ color, size }) => <PlusSquare color={color} size={size} />,
          }}
        />
      )}
      {access.canPosQrDisplay && (
        <Tab.Screen
          name="QRCode"
          component={GuardedPosQrTab}
          options={{
            tabBarLabel: 'QR Code',
            tabBarIcon: ({ color, size }) => <QrCode color={color} size={size} />,
          }}
        />
      )}
      {access.canRtoPutaway && (
        <Tab.Screen
          name="Returns"
          component={GuardedRtoReturnsTab}
          options={{
            tabBarLabel: 'Returns',
            tabBarIcon: ({ color, size }) => <RefreshCcw color={color} size={size} />,
          }}
        />
      )}
    </Tab.Navigator>
  );
}
