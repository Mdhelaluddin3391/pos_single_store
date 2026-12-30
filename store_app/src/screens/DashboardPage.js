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
  IndianRupee,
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
  const deviceId = useAuthStore((state) => state.deviceId);
  const counterName = useSettingsStore((state) => state.counterName) || 'Counter 1';
  const setCounters = useSettingsStore((state) => state.setCounters);
  const isPaired = Boolean(deviceId);
  const access = resolveStoreAppAccess(user);

  const {
    activeStore,
    canInbound,
    canInventoryAudit,
    canPosScan,
    canPosItems,
    canManagePricing,
    canPosQrDisplay,
    canCustomerReturn,
    roleMeta,
    facilityMismatchReason,
  } = access;

  const storeName = pairedStore?.name || activeStore?.name || 'Retail Store';
  const binEnabled = Boolean(pairedStore?.bin_tracking_enabled ?? activeStore?.bin_tracking_enabled ?? false);

  const [openPos, setOpenPos] = useState(0);
  const [loading, setLoading] = useState(false);

  const fetchMetrics = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const { storeApi, getActiveStoreId } = require('../api/client');
      const sid = getActiveStoreId() || user?.store || 1;
      const [poList, ctrRes] = await Promise.all([
        canInbound ? api.procurement.getRecentPOs().catch(() => []) : Promise.resolve([]),
        storeApi.get('/auth/store-app/counters/', { params: { store_id: sid } }).catch(() => null),
      ]);
      setOpenPos(Array.isArray(poList) ? poList.filter((p) => p.status !== 'COMPLETED').length : 0);
      if (Array.isArray(ctrRes?.data?.counters) && ctrRes.data.counters.length > 0) {
        setCounters(ctrRes.data.counters);
      }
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
    }, [canInbound])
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
    canPosItems && {
      key: 'products',
      title: 'Products',
      sub: 'Add & edit Product Master (Name, GTIN, SKU, GST, HSN)',
      color: '#60A5FA',
      border: '#1E3A5F',
      icon: <PlusSquare size={22} color="#60A5FA" />,
      onPress: () => navigation.navigate('PosQuickCatalog'),
    },
    canManagePricing && {
      key: 'pricing',
      title: 'Store Pricing',
      sub: 'Update MRP, Purchase Cost, Selling Price & Margins',
      color: '#4ADE80',
      border: '#1E4D31',
      icon: <IndianRupee size={22} color="#4ADE80" />,
      onPress: () => navigation.navigate('StorePricing'),
    },
    canInbound && {
      key: 'inbound',
      title: 'Inbound / GRN Receiving',
      sub: `Receive Self Purchase, Supplier or Partner stock${openPos > 0 ? ` (${openPos} open POs)` : ''}`,
      color: '#93C5FD',
      border: '#1E3A5F',
      icon: <PackagePlus size={22} color="#93C5FD" />,
      onPress: () => navigation.navigate('Inbound'),
    },
    canInventoryAudit && {
      key: 'inventory',
      title: binEnabled ? 'Inventory & Bin Audit' : 'Inventory & Cycle Count',
      sub: binEnabled
        ? 'Scan bins or SKUs for stock checks & cycle counts'
        : 'Scan product GTIN/SKU directly for stock & cycle count',
      color: '#C084FC',
      border: '#3B2560',
      icon: <Boxes size={22} color="#C084FC" />,
      onPress: () => navigation.navigate('Inventory'),
    },
    canCustomerReturn && {
      key: 'returns',
      title: 'Customer Returns',
      sub: 'Scan bill QR to check returnable items & process refunds',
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
          <Text style={{ color: isPaired ? '#4ADE80' : '#FBBF24', fontSize: 11.5, fontWeight: '700', marginTop: 4 }} numberOfLines={1}>
            {storeName} · {isPaired ? `Paired: ${counterName}` : 'Counter Not Paired'}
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
        {/* Prominent Counter Pairing Banner */}
        {canPosScan && (
          <TouchableOpacity
            onPress={() => navigation.navigate('PosScanner', { pairMode: true })}
            activeOpacity={0.85}
            style={{
              backgroundColor: isPaired ? '#0F241A' : '#261C0A',
              borderWidth: 1,
              borderColor: isPaired ? '#1E4D31' : '#92400E',
              borderRadius: 14,
              padding: 14,
              marginBottom: 14,
              flexDirection: 'row',
              alignItems: 'center',
              justifyContent: 'space-between',
            }}
          >
            <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1, marginRight: 10 }}>
              <View style={{ width: 38, height: 38, borderRadius: 10, backgroundColor: isPaired ? 'rgba(74,222,128,0.14)' : 'rgba(251,191,36,0.14)', alignItems: 'center', justifyContent: 'center', marginRight: 12 }}>
                <QrCode size={20} color={isPaired ? '#4ADE80' : '#FBBF24'} />
              </View>
              <View style={{ flex: 1 }}>
                <Text style={{ color: isPaired ? '#BBF7D0' : '#FDE68A', fontSize: 13.5, fontWeight: '800' }}>
                  {isPaired ? `Locked to ${counterName}` : 'Pair Phone with POS Counter'}
                </Text>
                <Text style={{ color: '#94A3B8', fontSize: 11.5, marginTop: 2 }}>
                  {isPaired
                    ? 'Tap to re-scan Pairing QR from another counter PC'
                    : 'Scan the Pairing QR shown in Desktop Settings → Pair Store App'}
                </Text>
              </View>
            </View>
            <View style={{ backgroundColor: isPaired ? '#14532D' : '#B45309', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 8 }}>
              <Text style={{ color: '#FFFFFF', fontSize: 11, fontWeight: '800' }}>
                {isPaired ? 'Re-pair' : 'Scan QR'}
              </Text>
            </View>
          </TouchableOpacity>
        )}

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
