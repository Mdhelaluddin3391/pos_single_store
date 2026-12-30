import React, { useState, useCallback } from 'react';
import { AppState, View, Text, ScrollView, TouchableOpacity } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import {
  PackageSearch,
  RefreshCw,
  Settings,
  ScanBarcode,
  ArrowRight,
  RefreshCcw,
  PlusSquare,
  PackageX,
  QrCode,
  AlertTriangle,
} from 'lucide-react-native';
import { api } from '../api/client';
import { resolveStoreAppAccess } from '../config/rbac';

export default function DashboardPage({ navigation }) {
  const user = useAuthStore((state) => state.user);
  const access = resolveStoreAppAccess(user);
  const {
    activeStore: activeStoreObj,
    isMegaStore,
    isSuperStore,
    isDarkStore,
    hasMegaHub,
    canPickAndPack,
    canRtoPutaway,
    canInbound,
    canInventoryAudit,
    canPosScan,
    canPosItems,
    canPosQrDisplay,
    canCustomerReturn,
    canHandleVendorPO,
    roleMeta,
    facilityMismatchReason,
  } = access;

  const [metrics, setMetrics] = useState({ pending_picks: 0, pending_dispatches: 0, pending_putaways: 0, open_pos: 0 });
  const [loading, setLoading] = useState(false);

  const fetchMetrics = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const [data, putawayRes, poList] = await Promise.all([
        canPickAndPack ? api.operations.getDashboardStats() : Promise.resolve({ pending_picks: 0, pending_dispatches: 0 }),
        canInbound ? api.procurement.getPutawayQueue().catch(() => ({ queue: [] })) : Promise.resolve({ queue: [] }),
        canHandleVendorPO ? api.procurement.getRecentPOs().catch(() => []) : Promise.resolve([]),
      ]);
      const newPicks = data?.pending_picks || 0;
      const newDispatches = data?.pending_dispatches || 0;
      const newPutaways = Array.isArray(putawayRes?.queue) ? putawayRes.queue.length : (putawayRes?.total_pending_items || 0);
      const newOpenPos = Array.isArray(poList) ? poList.filter((p) => p.status !== 'COMPLETED').length : 0;
      setMetrics((prev) => {
        if (prev.pending_picks === newPicks && prev.pending_dispatches === newDispatches && prev.pending_putaways === newPutaways && prev.open_pos === newOpenPos) {
          return prev;
        }
        return { pending_picks: newPicks, pending_dispatches: newDispatches, pending_putaways: newPutaways, open_pos: newOpenPos };
      });
    } catch (err) {
      if (!silent) {
        useToastStore.getState().showToast('Failed to refresh dashboard. Check connection.', 'error');
      }
    } finally {
      if (!silent) setLoading(false);
    }
  };

  useFocusEffect(
    useCallback(() => {
      fetchMetrics(false);
      const interval = setInterval(() => {
        if (AppState.currentState === 'active') {
          fetchMetrics(true);
        }
      }, 15000);
      return () => clearInterval(interval);
    }, [isMegaStore, isDarkStore, hasMegaHub, access.role, canPickAndPack, canInbound, canHandleVendorPO])
  );

  return (
    <SafeAreaView className="flex-1 bg-scanner-bg">
      <View className="p-4 border-b border-gray-800 flex-row justify-between items-center">
        <View className="flex-1 mr-3">
          <Text className="text-xl font-bold">
            <Text style={{ color: '#FFFFFF' }}>Exi</Text>
            <Text style={{ color: '#10B981' }}>Dash</Text>{' '}
            <Text className="text-white">{isMegaStore ? 'Mega Hub' : isSuperStore ? 'Super Store' : 'Dark Store'}</Text>
          </Text>
          <View className="flex-row items-center gap-2 mt-0.5 flex-wrap">
            <Text className="text-scanner-accent text-sm">Hi, {user?.name || user?.phone || 'Staff'}</Text>
            <View style={{ backgroundColor: roleMeta.bg, paddingHorizontal: 7, paddingVertical: 2, borderRadius: 6 }}>
              <Text style={{ color: roleMeta.color, fontSize: 10, fontWeight: '800', textTransform: 'uppercase' }}>
                {roleMeta.label}
              </Text>
            </View>
          </View>
          {activeStoreObj && (
            <View className="flex-row items-center gap-2 mt-1.5">
              <View className={`px-2 py-0.5 rounded border ${isMegaStore ? 'bg-amber-500/15 border-amber-400/40' : isSuperStore ? 'bg-sky-500/15 border-sky-400/40' : 'bg-emerald-500/15 border-emerald-400/40'}`}>
                <Text className={`text-[10px] font-bold uppercase ${isMegaStore ? 'text-amber-300' : isSuperStore ? 'text-sky-300' : 'text-emerald-300'}`}>
                  {isMegaStore ? 'MEGA STORE HUB' : isSuperStore ? 'SUPER STORE · POS ONLY' : 'DARK STORE · ONLINE ONLY'}
                </Text>
              </View>
              <Text className="text-gray-400 text-xs font-medium" numberOfLines={1}>
                {activeStoreObj.name}
              </Text>
            </View>
          )}
        </View>
        <View className="flex-row gap-2">
          <TouchableOpacity onPress={() => navigation.navigate('Settings')} className="p-2 bg-gray-800 rounded-full">
            <Settings size={20} color="#FFF" />
          </TouchableOpacity>
          <TouchableOpacity onPress={() => fetchMetrics(false)} className="p-2 bg-gray-800 rounded-full" disabled={loading}>
            <RefreshCw size={20} color={loading ? "#666" : "#FFF"} />
          </TouchableOpacity>
        </View>
      </View>

      <ScrollView className="flex-1 p-4" contentContainerStyle={{ paddingBottom: 40 }}>
        {facilityMismatchReason && (
          <View className="bg-amber-500/10 border border-amber-500/40 p-4 rounded-xl mb-4 flex-row items-start gap-3">
            <AlertTriangle size={20} color="#F59E0B" />
            <View className="flex-1">
              <Text className="text-amber-300 font-bold text-sm">Facility & Role Mismatch</Text>
              <Text className="text-gray-300 text-xs mt-1">{facilityMismatchReason}</Text>
            </View>
          </View>
        )}

        {/* 1. Pick & Pack Module (Online Dark Store fulfillment only) */}
        {canPickAndPack && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-scanner-accent/30 flex-row items-center justify-between"
            onPress={() => navigation.navigate('Picks')}
          >
            <View className="flex-1">
              <View className="flex-row items-center mb-2">
                <View className="bg-scanner-accent/10 p-2 rounded-lg mr-3"><PackageSearch size={24} color="#00E676" /></View>
                <Text className="text-white text-3xl font-black">{metrics.pending_picks}</Text>
              </View>
              <Text className="text-white font-bold text-xl mt-1">Pick &amp; Pack</Text>
              <Text className="text-gray-400 text-sm mt-1">Orders waiting to be picked &amp; packed</Text>
            </View>
            <ArrowRight size={24} color="#00E676" />
          </TouchableOpacity>
        )}

        {/* 2. Inbound Module (Mega Hub PO Dock vs Store Box/PO Inward) */}
        {canInbound && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-blue-400/30"
            onPress={() => navigation.navigate('Inbound')}
          >
            <View className="flex-row items-center justify-between mb-2">
              <View className="flex-row items-center gap-2">
                <View className="bg-blue-400/10 p-2 rounded-lg"><PlusSquare size={24} color="#60A5FA" /></View>
                {canHandleVendorPO && metrics.open_pos > 0 && (
                  <View className="bg-blue-500/20 border border-blue-400/40 px-2.5 py-0.5 rounded-full">
                    <Text className="text-blue-300 text-xs font-bold">{metrics.open_pos} open POs</Text>
                  </View>
                )}
                {metrics.pending_putaways > 0 && (
                  <View className="bg-amber-500/20 border border-amber-400/40 px-2.5 py-0.5 rounded-full">
                    <Text className="text-amber-300 text-xs font-bold">{metrics.pending_putaways} waiting putaway</Text>
                  </View>
                )}
              </View>
              <ArrowRight size={20} color="#60A5FA" />
            </View>
            <Text className="text-white font-bold text-xl mt-2">
              {isMegaStore ? 'PO Dock & Hub Put-Away' : !hasMegaHub ? 'PO Dock & Store Inward' : 'Box Inward & Put-Away'}
            </Text>
            <Text className="text-gray-400 text-sm mt-1">
              {isMegaStore
                ? 'Scan Vendor PO QR, receive deliveries & shelve into Hub bins'
                : !hasMegaHub
                  ? 'Scan Vendor PO QR, receive bills & shelve onto store bins'
                  : 'Scan Mega Store boxes, verify quantities & shelve onto bins'}
            </Text>
          </TouchableOpacity>
        )}

        {/* 3. Inventory & Pricing Module */}
        {canInventoryAudit && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-purple-500/30"
            onPress={() => navigation.navigate('Inventory')}
          >
            <View className="flex-row items-center justify-between mb-2">
              <View className="bg-purple-500/10 p-2 rounded-lg"><PackageSearch size={24} color="#A855F7" /></View>
              <ArrowRight size={20} color="#A855F7" />
            </View>
            <Text className="text-white font-bold text-xl mt-2">
              {isMegaStore ? 'Hub Inventory & Bins' : activeStore?.bin_tracking_enabled === false ? 'Inventory & Prices' : 'Inventory & Bins'}
            </Text>
            <Text className="text-gray-400 text-sm mt-1">
              {isMegaStore ? 'Hub bin audit, expiry batches & cycle counts' : activeStore?.bin_tracking_enabled === false ? 'Stock quantities, expiry dates & price updates' : 'Cycle counts, bin moves & shelf audits'}
            </Text>
          </TouchableOpacity>
        )}

        {/* 4. Live POS Scanner Module (Super Store POS only) */}
        {canPosScan && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-green-500/30"
            onPress={() => navigation.navigate('PosScanner')}
          >
            <View className="flex-row items-center justify-between mb-2">
              <View className="bg-green-500/10 p-2 rounded-lg"><ScanBarcode size={24} color="#00E676" /></View>
              <ArrowRight size={20} color="#00E676" />
            </View>
            <Text className="text-white font-bold text-xl mt-2">Live POS Scanner</Text>
            <Text className="text-gray-400 text-sm mt-1">Use phone to scan barcodes to PC counter register</Text>
          </TouchableOpacity>
        )}

        {/* 5. POS Items & Loose Studio (Super Store Walk-in / Counter Only) */}
        {canPosItems && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-sky-500/30"
            onPress={() => navigation.navigate('PosQuickCatalog')}
          >
            <View className="flex-row items-center justify-between mb-2">
              <View className="bg-sky-500/10 p-2 rounded-lg"><ScanBarcode size={24} color="#38BDF8" /></View>
              <ArrowRight size={20} color="#38BDF8" />
            </View>
            <Text className="text-white font-bold text-xl mt-2">POS Items &amp; Loose Studio</Text>
            <Text className="text-gray-400 text-sm mt-1">Add counter &amp; loose items (auto name, barcode, price &amp; keywords) — Super Store POS</Text>
          </TouchableOpacity>
        )}

        {/* 6. Counter Live QR Code & Payment Module (Super Store POS only) */}
        {canPosQrDisplay && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-emerald-500/40"
            onPress={() => navigation.navigate('PosQrDisplay')}
          >
            <View className="flex-row items-center justify-between mb-2">
              <View className="bg-emerald-500/10 p-2 rounded-lg">
                <QrCode size={24} color="#00E676" />
              </View>
              <ArrowRight size={20} color="#00E676" />
            </View>
            <Text className="text-white font-bold text-xl mt-2">Counter Live QR &amp; Pay</Text>
            <Text className="text-gray-400 text-sm mt-1">Show dynamic UPI QR to customer when billing on PC</Text>
          </TouchableOpacity>
        )}

        {/* 7. Customer Returns Module (Super Store & Dark Store) */}
        {canCustomerReturn && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-blue-500/30"
            onPress={() => navigation.navigate('CustomerReturn')}
          >
            <View className="flex-row items-center justify-between mb-2">
              <View className="bg-blue-500/10 p-2 rounded-lg"><RefreshCcw size={24} color="#3B82F6" /></View>
              <ArrowRight size={20} color="#3B82F6" />
            </View>
            <Text className="text-white font-bold text-xl mt-2">Customer Returns</Text>
            <Text className="text-gray-400 text-sm mt-1">Process order exchanges &amp; refunds</Text>
          </TouchableOpacity>
        )}

        {/* 8. RTO & Returns Putaway Module (Online Dark Store only) */}
        {canRtoPutaway && (
          <TouchableOpacity
            className="bg-scanner-card p-4 rounded-xl mb-4 border border-amber-500/30"
            onPress={() => navigation.navigate('Returns')}
          >
            <View className="flex-row items-center justify-between mb-2">
              <View className="bg-amber-500/10 p-2 rounded-lg"><PackageX size={24} color="#F59E0B" /></View>
              <ArrowRight size={20} color="#F59E0B" />
            </View>
            <Text className="text-white font-bold text-xl mt-2">RTO Putaway</Text>
            <Text className="text-gray-400 text-sm mt-1">Putaway undelivered &amp; returned parcels</Text>
          </TouchableOpacity>
        )}

      </ScrollView>
    </SafeAreaView>
  );
}
