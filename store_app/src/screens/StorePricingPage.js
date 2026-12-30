import React, { useState, useCallback } from 'react';
import {
  View,
  Text,
  FlatList,
  TextInput,
  TouchableOpacity,
  Modal,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import { IndianRupee, Search, RefreshCw, X, Check } from 'lucide-react-native';

import { storeApi, getActiveStoreId } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';

const fmt = (v) => `₹${Number(v || 0).toFixed(2)}`;

export default function StorePricingPage() {
  const user = useAuthStore((s) => s.user);
  const showToast = useToastStore((s) => s.showToast);

  const [items, setItems] = useState([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  // Edit modal
  const [editing, setEditing] = useState(null);
  const [mrpIn, setMrpIn] = useState('');
  const [costIn, setCostIn] = useState('');
  const [spIn, setSpIn] = useState('');
  const [saving, setSaving] = useState(false);

  const loadItems = useCallback(async (isPull = false) => {
    if (isPull) setRefreshing(true);
    else setLoading(true);
    try {
      const storeId = getActiveStoreId() || user?.store || 1;
      const res = await storeApi.get('/pos/items/', {
        params: { store: storeId, page_size: 250 },
      });
      const rows = Array.isArray(res?.data) ? res.data : (res?.data?.results || []);
      setItems(rows);
    } catch {
      showToast('Could not load store pricing.', 'error');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [user?.store, showToast]);

  useFocusEffect(
    useCallback(() => {
      loadItems(false);
    }, [loadItems])
  );

  const openEditor = (item) => {
    setEditing(item);
    setMrpIn(String(item.mrp ?? item.selling_price ?? 0));
    setCostIn(String(item.purchase_cost ?? 0));
    setSpIn(String(item.selling_price ?? item.mrp ?? 0));
  };

  const savePrice = async () => {
    if (!editing) return;
    const mrp = parseFloat(mrpIn);
    const cost = parseFloat(costIn);
    const sp = parseFloat(spIn);
    if ([mrp, cost, sp].some((n) => Number.isNaN(n) || n < 0)) {
      showToast('Enter valid non-negative price values.', 'error');
      return;
    }
    setSaving(true);
    try {
      await storeApi.patch(`/pos/items/${editing.id}/`, {
        mrp,
        purchase_cost: cost,
        selling_price: sp,
      });
      showToast(`Updated pricing for ${editing.name}`, 'success');
      setItems((prev) =>
        prev.map((it) =>
          it.id === editing.id
            ? { ...it, mrp, purchase_cost: cost, selling_price: sp }
            : it
        )
      );
      setEditing(null);
    } catch (e) {
      showToast(e.response?.data?.error || 'Failed to update price.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const qLow = query.trim().toLowerCase();
  const filtered = qLow
    ? items.filter(
        (it) =>
          String(it.name || '').toLowerCase().includes(qLow) ||
          String(it.barcode || '').toLowerCase().includes(qLow) ||
          String(it.sku || '').toLowerCase().includes(qLow) ||
          String(it.search_keywords || '').toLowerCase().includes(qLow)
      )
    : items;

  const previewCost = parseFloat(costIn) || 0;
  const previewSp = parseFloat(spIn) || 0;
  const previewMargin = previewSp - previewCost;
  const previewPct = previewSp > 0 ? (previewMargin / previewSp) * 100 : 0;

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: '#0E1116' }}>
      {/* Header */}
      <View style={{ paddingHorizontal: 18, paddingVertical: 14, borderBottomWidth: 1, borderBottomColor: '#232936', flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}>
        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
          <IndianRupee size={20} color="#4ADE80" />
          <View style={{ marginLeft: 10 }}>
            <Text style={{ fontSize: 17, fontWeight: '800', color: '#F8FAFC' }}>Store Pricing</Text>
            <Text style={{ fontSize: 11.5, color: '#94A3B8' }}>MRP, Purchase Cost, Selling Price & Margins</Text>
          </View>
        </View>
        <TouchableOpacity onPress={() => loadItems(true)} style={{ padding: 8, backgroundColor: '#151921', borderRadius: 10 }}>
          <RefreshCw size={17} color="#94A3B8" />
        </TouchableOpacity>
      </View>

      {/* Search */}
      <View style={{ paddingHorizontal: 16, paddingTop: 12, paddingBottom: 6 }}>
        <View style={{ backgroundColor: '#151921', borderRadius: 10, borderWidth: 1, borderColor: '#232936', flexDirection: 'row', alignItems: 'center', paddingHorizontal: 12 }}>
          <Search size={16} color="#64748B" />
          <TextInput
            value={query}
            onChangeText={setQuery}
            placeholder="Search by product name, GTIN, SKU, or keyword…"
            placeholderTextColor="#475569"
            style={{ flex: 1, color: '#F8FAFC', fontSize: 13.5, paddingVertical: 10, marginLeft: 8 }}
          />
          {query ? (
            <TouchableOpacity onPress={() => setQuery('')}>
              <X size={15} color="#94A3B8" />
            </TouchableOpacity>
          ) : null}
        </View>
      </View>

      {loading ? (
        <ActivityIndicator size="large" color="#4ADE80" style={{ marginTop: 40 }} />
      ) : (
        <FlatList
          data={filtered}
          keyExtractor={(item, idx) => String(item.id || idx)}
          contentContainerStyle={{ padding: 16, paddingBottom: 40 }}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={() => loadItems(true)} tintColor="#4ADE80" />}
          ListEmptyComponent={
            <Text style={{ color: '#64748B', textAlign: 'center', marginTop: 32, fontSize: 13 }}>
              No products found.
            </Text>
          }
          renderItem={({ item }) => {
            const mrp = Number(item.mrp || 0);
            const cost = Number(item.purchase_cost || 0);
            const sp = Number(item.selling_price || 0);
            const margin = sp - cost;
            const pct = sp > 0 && cost > 0 ? (margin / sp) * 100 : null;
            return (
              <TouchableOpacity
                onPress={() => openEditor(item)}
                activeOpacity={0.82}
                style={{ backgroundColor: '#151921', borderRadius: 12, padding: 14, borderWidth: 1, borderColor: '#232936', marginBottom: 10 }}
              >
                <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 8 }}>
                  <View style={{ flex: 1, marginRight: 10 }}>
                    <Text style={{ color: '#F8FAFC', fontSize: 14.5, fontWeight: '700' }} numberOfLines={2}>
                      {item.name}
                    </Text>
                    <Text style={{ color: '#64748B', fontSize: 11, marginTop: 2 }}>
                      GTIN: {item.barcode || '—'} · SKU: {item.sku || item.barcode || '—'}
                    </Text>
                  </View>
                  <Text style={{ color: '#4ADE80', fontSize: 16, fontWeight: '900' }}>{fmt(sp)}</Text>
                </View>

                <View style={{ flexDirection: 'row', justifyContent: 'space-between', paddingTop: 6, borderTopWidth: 1, borderTopColor: '#232936' }}>
                  <Text style={{ color: '#94A3B8', fontSize: 11.5 }}>MRP: {fmt(mrp)}</Text>
                  <Text style={{ color: '#94A3B8', fontSize: 11.5 }}>Cost: {fmt(cost)}</Text>
                  <Text style={{ color: pct === null ? '#64748B' : margin >= 0 ? '#4ADE80' : '#F87171', fontSize: 11.5, fontWeight: '700' }}>
                    {pct === null ? 'Margin: —' : `Margin: ${fmt(margin)} (${pct.toFixed(1)}%)`}
                  </Text>
                </View>
              </TouchableOpacity>
            );
          }}
        />
      )}

      {/* Edit Price Modal */}
      <Modal visible={Boolean(editing)} transparent animationType="fade" onRequestClose={() => setEditing(null)}>
        <View style={{ flex: 1, backgroundColor: 'rgba(0,0,0,0.75)', justifyContent: 'center', padding: 20 }}>
          <View style={{ backgroundColor: '#151921', borderRadius: 16, padding: 20, borderWidth: 1, borderColor: '#232936' }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
              <Text style={{ color: '#F8FAFC', fontSize: 16, fontWeight: '800', flex: 1 }} numberOfLines={2}>
                {editing?.name}
              </Text>
              <TouchableOpacity onPress={() => setEditing(null)} style={{ marginLeft: 8 }}>
                <X size={20} color="#94A3B8" />
              </TouchableOpacity>
            </View>
            <Text style={{ color: '#64748B', fontSize: 11.5, marginBottom: 14 }}>
              GTIN: {editing?.barcode || '—'} · SKU: {editing?.sku || '—'}
            </Text>

            {[
              ['MRP (₹)', mrpIn, setMrpIn],
              ['Purchase Cost (₹)', costIn, setCostIn],
              ['Selling Price (₹)', spIn, setSpIn],
            ].map(([lbl, val, setter]) => (
              <View key={lbl} style={{ marginBottom: 10 }}>
                <Text style={{ color: '#94A3B8', fontSize: 11.5, fontWeight: '700', marginBottom: 4 }}>{lbl}</Text>
                <TextInput
                  value={val}
                  onChangeText={setter}
                  keyboardType="decimal-pad"
                  style={{ backgroundColor: '#0C0F14', borderWidth: 1, borderColor: '#232936', borderRadius: 10, padding: 11, color: '#F8FAFC', fontSize: 16, fontWeight: '700' }}
                />
              </View>
            ))}

            <View style={{ backgroundColor: '#0C0F14', borderRadius: 10, padding: 10, flexDirection: 'row', justifyContent: 'space-between', marginBottom: 16 }}>
              <Text style={{ color: '#94A3B8', fontSize: 12 }}>Estimated Margin</Text>
              <Text style={{ color: previewMargin >= 0 ? '#4ADE80' : '#F87171', fontSize: 13, fontWeight: '800' }}>
                {fmt(previewMargin)} ({previewPct.toFixed(1)}%)
              </Text>
            </View>

            <TouchableOpacity
              onPress={savePrice}
              disabled={saving}
              style={{ backgroundColor: '#16A34A', borderRadius: 10, paddingVertical: 13, alignItems: 'center', flexDirection: 'row', justifyContent: 'center' }}
            >
              {saving ? (
                <ActivityIndicator color="#FFFFFF" />
              ) : (
                <>
                  <Check size={17} color="#FFFFFF" />
                  <Text style={{ color: '#FFFFFF', fontSize: 14, fontWeight: '800', marginLeft: 6 }}>Save Store Price</Text>
                </>
              )}
            </TouchableOpacity>
          </View>
        </View>
      </Modal>
    </SafeAreaView>
  );
}
