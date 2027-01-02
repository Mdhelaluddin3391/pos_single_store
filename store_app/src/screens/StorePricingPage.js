import React, { useState, useRef } from 'react';
import {
  View,
  Text,
  FlatList,
  TextInput,
  TouchableOpacity,
  Modal,
  ActivityIndicator,
  Alert,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { IndianRupee, ScanBarcode, X, Check, RotateCcw } from 'lucide-react-native';

import UniversalScanner from '../components/UniversalScanner';
import { storeApi, getActiveStoreId } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import { playScanBeep, playScanError } from '../utils/soundService';

const fmt = (v) => `₹${Number(v || 0).toFixed(2)}`;

export default function StorePricingPage() {
  const user = useAuthStore((s) => s.user);
  const showToast = useToastStore((s) => s.showToast);

  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState([]);
  const [hasSearched, setHasSearched] = useState(false);
  const [searching, setSearching] = useState(false);

  // Edit modal
  const [editing, setEditing] = useState(null);
  const [mrpIn, setMrpIn] = useState('');
  const [costIn, setCostIn] = useState('');
  const [spIn, setSpIn] = useState('');
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);

  const openEditor = (item) => {
    setEditing(item);
    setMrpIn(String(item.mrp ?? item.selling_price ?? 0));
    setCostIn(String(item.purchase_cost ?? 0));
    setSpIn(String(item.selling_price ?? item.mrp ?? 0));
  };

  const handleScanOrSearch = async (rawCode) => {
    const q = String(rawCode ?? query ?? '').trim();
    if (!q) {
      showToast('Scan a barcode or enter product name/SKU.', 'error');
      return;
    }
    setSearching(true);
    setHasSearched(true);
    try {
      const storeId = getActiveStoreId() || user?.store || 1;
      const res = await storeApi.get('/pos/items/', {
        params: { store_id: storeId, q, page_size: 25 },
      });
      const rows = Array.isArray(res?.data) ? res.data : (res?.data?.results || []);
      setMatches(rows);

      if (rows.length === 0) {
        playScanError();
        showToast(`No product found for "${q}".`, 'error');
      } else if (rows.length === 1) {
        playScanBeep();
        openEditor(rows[0]);
      } else {
        // Exact GTIN/SKU match auto-opens immediately even if multiple partial matches exist
        const qLow = q.toLowerCase();
        const exact = rows.find(
          (r) =>
            String(r.barcode || '').toLowerCase() === qLow ||
            String(r.sku || '').toLowerCase() === qLow
        );
        if (exact) {
          playScanBeep();
          openEditor(exact);
        } else {
          playScanBeep();
        }
      }
    } catch {
      playScanError();
      showToast('Could not look up product pricing.', 'error');
    } finally {
      setSearching(false);
    }
  };

  const handleClear = () => {
    setQuery('');
    setMatches([]);
    setHasSearched(false);
    setEditing(null);
  };

  const executeSavePrice = async (mrp, cost, sp) => {
    if (!editing || savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    try {
      await storeApi.patch(`/pos/items/${editing.id}/`, {
        mrp,
        purchase_cost: cost,
        selling_price: sp,
      });
      playScanBeep();
      showToast(`Updated pricing for ${editing.name}`, 'success');
      setMatches((prev) =>
        prev.map((it) =>
          it.id === editing.id
            ? { ...it, mrp, purchase_cost: cost, selling_price: sp }
            : it
        )
      );
      setEditing(null);
      setQuery('');
    } catch (e) {
      playScanError();
      showToast(e.response?.data?.error || e.response?.data?.detail || 'Failed to update price.', 'error');
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  const savePrice = async () => {
    if (!editing || savingRef.current) return;
    const mrp = parseFloat(mrpIn);
    const cost = parseFloat(costIn);
    const sp = parseFloat(spIn);
    if ([mrp, cost, sp].some((n) => Number.isNaN(n) || n < 0)) {
      showToast('Enter valid non-negative price values.', 'error');
      return;
    }
    if (sp <= 0) {
      showToast('Selling price must be greater than ₹0.', 'error');
      return;
    }
    if (mrp > 0 && sp > mrp) {
      showToast(`Selling price cannot exceed MRP (${fmt(mrp)}).`, 'error');
      return;
    }
    if (cost > 0 && sp < cost) {
      Alert.alert(
        'Selling Below Purchase Cost',
        `Selling Price (${fmt(sp)}) is below Purchase Cost (${fmt(cost)}). Save anyway?`,
        [
          { text: 'Cancel', style: 'cancel' },
          { text: 'Save Below Cost', style: 'destructive', onPress: () => executeSavePrice(mrp, cost, sp) },
        ]
      );
      return;
    }
    await executeSavePrice(mrp, cost, sp);
  };

  const previewCost = parseFloat(costIn) || 0;
  const previewSp = parseFloat(spIn) || 0;
  const previewMargin = previewSp - previewCost;
  const previewPct = previewSp > 0 ? (previewMargin / previewSp) * 100 : 0;

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: '#0F172A' }}>
      {/* Header */}
      <View style={{ paddingHorizontal: 18, paddingVertical: 14, borderBottomWidth: 1, borderBottomColor: '#334155', flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}>
        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
          <IndianRupee size={20} color="#4ADE80" />
          <View style={{ marginLeft: 10 }}>
            <Text style={{ fontSize: 17, fontWeight: '800', color: '#F8FAFC' }}>Store Pricing</Text>
            <Text style={{ fontSize: 11.5, color: '#94A3B8' }}>Scan GTIN/SKU to edit MRP, Cost & Selling Price</Text>
          </View>
        </View>
        {hasSearched && (
          <TouchableOpacity onPress={handleClear} style={{ paddingHorizontal: 10, paddingVertical: 6, backgroundColor: '#1E293B', borderRadius: 10, borderWidth: 1, borderColor: '#334155', flexDirection: 'row', alignItems: 'center', gap: 4 }}>
            <RotateCcw size={13} color="#94A3B8" />
            <Text style={{ color: '#CBD5E1', fontSize: 11, fontWeight: '700' }}>Clear</Text>
          </TouchableOpacity>
        )}
      </View>

      {/* Scan-First Bar */}
      <View style={{ padding: 16, paddingBottom: 8 }}>
        <UniversalScanner
          value={query}
          onChangeText={setQuery}
          onSubmit={(code) => handleScanOrSearch(code)}
          placeholder="Scan barcode or search name / SKU..."
          icon={ScanBarcode}
          title="Scan Item for Pricing"
          showCamera={true}
          autoFocus={false}
        />
        <TouchableOpacity
          onPress={() => handleScanOrSearch(query)}
          disabled={searching}
          style={{ marginTop: 10, backgroundColor: '#16A34A', borderRadius: 10, paddingVertical: 12, alignItems: 'center' }}
        >
          {searching ? (
            <ActivityIndicator color="#FFFFFF" />
          ) : (
            <Text style={{ color: '#FFFFFF', fontSize: 13.5, fontWeight: '800' }}>Look Up Item Price</Text>
          )}
        </TouchableOpacity>
      </View>

      {!hasSearched ? (
        <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 32 }}>
          <View style={{ width: 64, height: 64, borderRadius: 18, backgroundColor: '#1E293B', borderWidth: 1, borderColor: '#334155', alignItems: 'center', justifyContent: 'center', marginBottom: 14 }}>
            <ScanBarcode size={30} color="#4ADE80" />
          </View>
          <Text style={{ color: '#F8FAFC', fontSize: 15.5, fontWeight: '800', textAlign: 'center', marginBottom: 6 }}>
            Scan a Product to Update Pricing
          </Text>
          <Text style={{ color: '#64748B', fontSize: 12.5, textAlign: 'center', lineHeight: 18 }}>
            Scan a barcode or search by product name / SKU above to inspect and edit MRP, Purchase Cost, Selling Price, and Margin.
          </Text>
        </View>
      ) : searching ? (
        <ActivityIndicator size="large" color="#4ADE80" style={{ marginTop: 40 }} />
      ) : (
        <FlatList
          data={matches}
          keyExtractor={(item, idx) => String(item.id || idx)}
          contentContainerStyle={{ padding: 16, paddingBottom: 40 }}
          ListEmptyComponent={
            <View style={{ backgroundColor: '#1E293B', borderRadius: 12, padding: 20, borderWidth: 1, borderColor: '#334155', alignItems: 'center' }}>
              <Text style={{ color: '#94A3B8', fontSize: 13, fontWeight: '700' }}>No matching products found.</Text>
              <Text style={{ color: '#64748B', fontSize: 11.5, marginTop: 4, textAlign: 'center' }}>
                Register new products in the Products screen first.
              </Text>
            </View>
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
                style={{ backgroundColor: '#1E293B', borderRadius: 12, padding: 14, borderWidth: 1, borderColor: '#334155', marginBottom: 10 }}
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

                <View style={{ flexDirection: 'row', justifyContent: 'space-between', paddingTop: 6, borderTopWidth: 1, borderTopColor: '#334155' }}>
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
        <View style={{ flex: 1, backgroundColor: 'rgba(0,0,0,0.78)', justifyContent: 'center', padding: 20 }}>
          <View style={{ backgroundColor: '#1E293B', borderRadius: 16, padding: 20, borderWidth: 1, borderColor: '#334155' }}>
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
                  style={{ backgroundColor: '#162033', borderWidth: 1, borderColor: '#334155', borderRadius: 10, padding: 11, color: '#F8FAFC', fontSize: 16, fontWeight: '700' }}
                />
              </View>
            ))}

            <View style={{ backgroundColor: '#162033', borderRadius: 10, padding: 10, flexDirection: 'row', justifyContent: 'space-between', marginBottom: 16 }}>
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
