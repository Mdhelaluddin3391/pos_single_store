import React, { useState, useCallback } from 'react';
import { AppState, View, Text, ScrollView, TouchableOpacity } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  RefreshCw,
  Settings,
  ScanBarcode,
  ArrowRight,
  RefreshCcw,
  PlusSquare,
  QrCode,
  Wallet,
  PackagePlus,
  AlertTriangle,
  Boxes,
} from 'lucide-react-native';

import { api } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useSettingsStore } from '../store/useSettingsStore';
import { useToastStore } from '../store/useToastStore';
import { resolveStoreAppAccess } from '../config/rbac';

export default function DashboardPage({ navigation }) {
  const user = useAuthStore((state) => state.user);
  const pairedStore = useAuthStore((state) => state.pairedStore);
  const counterName = useSettingsStore((state) => state.counterName) || 'Counter 1';
  const access = resolveStoreAppAccess(user);

  const {
    activeStore,
    canInbound,
    canInventoryAudit,
    canPosScan,
    canPosItems,
    canPosQrDisplay,
    canCustomerReturn,
    canShiftAudit,
    roleMeta,
    facilityMismatchReason,
  } = access;

  const storeName = pairedStore?.name || activeStore?.name || 'Retail Store';
  const binEnabled = Boolean(pairedStore?.bin_tracking_enabled ?? activeStore?.bin_tracking_enabled ?? false);

  const [metrics, setMetrics] = useState({ pending_putaways: 0, open_pos: 0 });
  const [loading, setLoading] = useState(false);

  const fetchMetrics = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const [putawayRes, poList] = await Promise.all([
        canInbound && binEnabled
          ? api.procurement.getPutawayQueue().catch(() => ({ queue: [] }))
          : Promise.resolve({ queue: [] }),
        canInbound ? api.procurement.getRecentPOs().catch(() => []) : Promise.resolve([]),
      ]);
      const newPutaways = Array.isArray(putawayRes?.queue) ? putawayRes.queue.length : (putawayRes?.total_pending_items || 0);
      const newOpenPos = Array.isArray(poList) ? poList.filter((p) => p.status !== 'COMPLETED').length : 0;
      setMetrics({ pending_putaways: newPutaways, open_pos: newOpenPos });
    } catch {
      if (!silent) {
        useToastStore.getState().showToast('Could not refresh dashboard. Check connection.', 'error');
      }
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useFocusEffect(
    useCallback(() => {
      fetchMetrics(false);
      const interval = setInterval(() => {
        if (AppState.currentState === 'active') fetchMetrics(true);
      }, 20000);
      return () => clearInterval(interval);
    }, [canInbound, binEnabled])
  );

  const cards = [
    canPosScan && {
      key: 'scan',
      title: 'Live POS Scanner',
      sub: `Beam barcodes straight to ${counterName} billing PC`,
      color: '#4ADE80',
      border: '#1E4D31',
      icon: <ScanBarcode size={22} color="#4ADE80" />,
      onPress: () => navigation.navigate('PosScanner'),
    },
    canPosQrDisplay && {
      key: 'qr',
      title: 'Counter Live QR & Pay',
      sub: `Show dynamic UPI QR (exact / split) for ${counterName}`,
      color: '#34D399',
      border: '#1E4D31',
      icon: <QrCode size={22} color="#34D399" />,
      onPress: () => navigation.navigate('PosQrDisplay'),
    },
    canShiftAudit && {
      key: 'shift',
      title: 'Shift & Cash Drawer Audit',
      sub: access.canViewAllCounters
        ? 'Open/close drawer, cash in/out & all-counters EOD audit'
        : `Open/close ${counterName} drawer & record cash count`,
      color: '#FBBF24',
      border: '#593E12',
      icon: <Wallet size={22} color="#FBBF24" />,
      onPress: () => navigation.navigate('ShiftAudit'),
    },
    canPosItems && {
      key: 'products',
      title: 'Products & Pricing',
      sub: 'Add items, update MRP/selling price, barcodes & search tags',
      color: '#60A5FA',
      border: '#1E3A5F',
      icon: <PlusSquare size={22} color="#60A5FA" />,
      onPress: () => navigation.navigate('PosQuickCatalog'),
    },
    canInbound && {
      key: 'inbound',
      title: 'Inbound / GRN Receiving',
      sub: `Receive supplier deliveries & stock batches${metrics.open_pos > 0 ? ` (${metrics.open_pos} open POs)` : ''}`,
      color: '#93C5FD',
      border: '#1E3A5F',
      icon: <PackagePlus size={22} color="#93C5FD" />,
      onPress: () => navigation.navigate('Inbound'),
    },
    canInventoryAudit && {
      key: 'inventory',
      title: binEnabled ? 'Inventory & Bin Audit' : 'Inventory & Cycle Count',
      sub: 'Live stock quantities, expiry alerts & physical stock checks',
      color: '#C084FC',
      border: '#3B2560',
      icon: <Boxes size={22} color="#C084FC" />,
      onPress: () => navigation.navigate('Inventory'),
    },
    canCustomerReturn && {
      key: 'returns',
      title: 'Customer Returns',
      sub: 'Scan invoice QR to verify returnable items & process refunds',
      color: '#38BDF8',
      border: '#1E3A5F',
      icon: <RefreshCcw size={22} color="#38BDF8" />,
      onPress: () => navigation.navigate('CustomerReturn'),
    },
  ].filter(Boolean);

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: '#0E1116' }}>
      <View style={{ paddingHorizontal: 18, paddingVertical: 14, borderBottomWidth: 1, borderBottomColor: '#232936', flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
        <View style={{ flex: 1, marginRight: 12 }}>
          <Text style={{ fontSize: 19, fontWeight: '900', color: '#F8FAFC' }}>
            Exi<Text style={{ color: '#4ADE80' }}>Dash</Text> Store
          </Text>
          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, marginTop: 4, flexWrap: 'wrap' }}>
            <Text style={{ color: '#CBD5E1', fontSize: 12.5, fontWeight: '600' }}>
              {user?.name || user?.email || 'Staff'}
            </Text>
            <View style={{ backgroundColor: roleMeta.bg, paddingHorizontal: 7, paddingVertical: 2, borderRadius: 6 }}>
              <Text style={{ color: roleMeta.color, fontSize: 10, fontWeight: '800', textTransform: 'uppercase' }}>
                {roleMeta.label}
              </Text>
            </View>
          </View>
          <Text style={{ color: '#64748B', fontSize: 11.5, marginTop: 4 }} numberOfLines={1}>
            {storeName} · Paired: {counterName}
          </Text>
        </View>
        <View style={{ flexDirection: 'row', gap: 8 }}>
          <TouchableOpacity onPress={() => navigation.navigate('Settings')} style={{ padding: 9, backgroundColor: '#151921', borderRadius: 10, borderWidth: 1, borderColor: '#232936' }}>
            <Settings size={19} color="#CBD5E1" />
          </TouchableOpacity>
          <TouchableOpacity onPress={() => fetchMetrics(false)} disabled={loading} style={{ padding: 9, backgroundColor: '#151921', borderRadius: 10, borderWidth: 1, borderColor: '#232936' }}>
            <RefreshCw size={19} color={loading ? '#475569' : '#CBD5E1'} />
          </TouchableOpacity>
        </View>
      </View>

      <ScrollView contentContainerStyle={{ padding: 16, paddingBottom: 40 }}>
        {facilityMismatchReason && (
          <View style={{ backgroundColor: '#281D0D', borderWidth: 1, borderColor: '#593E12', padding: 12, borderRadius: 12, marginBottom: 14, flexDirection: 'row', alignItems: 'center', gap: 10 }}>
            <AlertTriangle size={18} color="#FBBF24" />
            <Text style={{ color: '#FDE68A', fontSize: 12, flex: 1 }}>{facilityMismatchReason}</Text>
          </View>
        )}

        {cards.map((c) => (
          <TouchableOpacity
            key={c.key}
            onPress={c.onPress}
            activeOpacity={0.82}
            style={{
              backgroundColor: '#151921',
              borderRadius: 14,
              padding: 16,
              marginBottom: 12,
              borderWidth: 1,
              borderColor: c.border,
              flexDirection: 'row',
              alignItems: 'center',
            }}
          >
            <View style={{ width: 44, height: 44, borderRadius: 12, backgroundColor: '#0C0F14', alignItems: 'center', justifyContent: 'center', marginRight: 14 }}>
              {c.icon}
            </View>
            <View style={{ flex: 1 }}>
              <Text style={{ color: '#F8FAFC', fontSize: 15.5, fontWeight: '800' }}>{c.title}</Text>
              <Text style={{ color: '#94A3B8', fontSize: 12, marginTop: 2 }}>{c.sub}</Text>
            </View>
            <ArrowRight size={19} color={c.color} />
          </TouchableOpacity>
        ))}
      </ScrollView>
    </SafeAreaView>
  );
}
