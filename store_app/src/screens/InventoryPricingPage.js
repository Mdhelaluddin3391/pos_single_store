import React, { useState, useCallback, useRef } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  ScrollView,
  TextInput,
  ActivityIndicator,
  Alert,
  Modal,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  Package,
  Barcode,
  Box,
  RefreshCcw,
  RotateCcw,
  Calendar,
  Save,
  X,
  AlertTriangle,
} from 'lucide-react-native';
import { api } from '../api/client';
import UniversalScanner from '../components/UniversalScanner';
import InlineDatePicker, { formatDateToIndian } from '../components/InlineDatePicker';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import { playScanBeep, playScanError } from '../utils/soundService';

export default function InventoryPricingPage() {
  const user = useAuthStore((s) => s.user);
  const pairedStore = useAuthStore((s) => s.pairedStore);
  const showToast = useToastStore((s) => s.showToast);

  const activeStoreObj = Array.isArray(user?.registered_stores_details)
    ? user.registered_stores_details.find((s) => Number(s.id) === Number(user?.store))
    : null;
  const isBinTrackingEnabled = Boolean(
    pairedStore?.bin_tracking_enabled ?? activeStoreObj?.bin_tracking_enabled ?? false
  );

  // Default strictly to direct GTIN/SKU Cycle Count + FIFO Batches (Pricing lives in Store Pricing!)
  const [activeTab, setActiveTab] = useState('CYCLE'); // 'CYCLE' | 'BIN'
  const [loading, setLoading] = useState(false);

  // Cycle Count + FIFO Batch State
  const [cycleBarcode, setCycleBarcode] = useState('');
  const [cycleItem, setCycleItem] = useState(null);
  const [selectedBatch, setSelectedBatch] = useState(null);
  const [selectedBinId, setSelectedBinId] = useState(null);
  const [adjustAction, setAdjustAction] = useState('CYCLE_COUNT_EXACT'); // 'CYCLE_COUNT_EXACT' | 'DAMAGE'
  const [adjustQty, setAdjustQty] = useState('');
  const [adjustExpiry, setAdjustExpiry] = useState('');
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);

  // Bin Audit State (only when bin_tracking_enabled === true)
  const [binBarcode, setBinBarcode] = useState('');
  const [binItems, setBinItems] = useState([]);
  const [moveModalVisible, setMoveModalVisible] = useState(false);
  const [itemToMove, setItemToMove] = useState(null);
  const [moveQty, setMoveQty] = useState('');
  const [targetBin, setTargetBin] = useState('');

  const handleClearCycle = () => {
    setCycleBarcode('');
    setCycleItem(null);
    setSelectedBatch(null);
    setSelectedBinId(null);
    setAdjustQty('');
    setAdjustExpiry('');
    setAdjustAction('CYCLE_COUNT_EXACT');
  };

  const applySelectedBatch = (batch) => {
    setSelectedBatch(batch);
    if (batch) {
      setAdjustQty(String(batch.stock ?? 0));
      setAdjustExpiry(batch.expiry_date || '');
      const batchBinId = batch.inventory_id || batch.bin_inventory_id || batch.bin_id;
      if (batchBinId && Array.isArray(cycleItem?.bins)) {
        const matchedBin = cycleItem.bins.find(
          (b) => String(b.id) === String(batchBinId) || (batch.bin_barcode && b.bin_barcode === batch.bin_barcode)
        );
        if (matchedBin) setSelectedBinId(matchedBin.id);
      }
    } else if (cycleItem) {
      setAdjustQty(String(cycleItem.on_hand ?? 0));
      setAdjustExpiry(cycleItem.product?.expiry_date || '');
    }
  };

  const handleCycleSearch = useCallback(async (rawCode) => {
    const code = String(rawCode ?? cycleBarcode ?? '').trim();
    if (!code) {
      showToast('Scan a GTIN / SKU barcode first.', 'error');
      return;
    }
    setLoading(true);
    setSelectedBatch(null);
    setSelectedBinId(null);
    try {
      // 1. Check PosItem first (single-store retail items with FIFO PosItemBatch)
      let res = null;
      try {
        res = await api.inventory.checkPosItemBarcode(code);
      } catch (e) {
        if (e?.response?.status !== 404) throw e;
      }

      // 2. Fallback to catalog.Product / Inventory (warehouse bin items with FIFO InventoryBatch)
      if (!res) {
        res = await api.inventory.checkBarcode(code);
      }

      playScanBeep();
      setCycleItem(res);
      setCycleBarcode(code);
      if (Array.isArray(res.bins) && res.bins.length >= 1) {
        setSelectedBinId(res.bins[0].id);
      }
      if (Array.isArray(res.batches) && res.batches.length >= 1) {
        // Select FIFO #1 batch (backend already returns expiry_date ASC, oldest first)
        const first = res.batches[0];
        setSelectedBatch(first);
        setAdjustQty(String(first.stock ?? 0));
        setAdjustExpiry(first.expiry_date || '');
      } else {
        setSelectedBatch(null);
        setAdjustQty(String(res.on_hand ?? 0));
        setAdjustExpiry(res.product?.expiry_date || '');
      }
    } catch (err) {
      playScanError();
      setCycleItem(null);
      const serverMsg = err.response?.data?.error || err.response?.data?.detail;
      showToast(serverMsg || `No stock record found for "${code}".`, 'error');
    } finally {
      setLoading(false);
    }
  }, [cycleBarcode, showToast]);

  const handleSaveAdjustment = async () => {
    if (!cycleItem) return;
    const qty = parseFloat(adjustQty);
    if (Number.isNaN(qty) || qty < 0) {
      showToast('Enter a valid non-negative quantity.', 'error');
      return;
    }

    const executeSave = async () => {
      if (savingRef.current) return;
      savingRef.current = true;
      setSaving(true);
      try {
        if (cycleItem.is_pos_item) {
          const payload = {
            action: adjustAction,
            quantity: qty,
            expiry_date: adjustExpiry || '',
          };
          if (selectedBatch?.id || selectedBatch?.batch_id) {
            payload.batch_id = selectedBatch.batch_id || selectedBatch.id;
          }
          const r = await api.inventory.posItemCycleCount(cycleItem.pos_item_id || cycleItem.id, payload);
          playScanBeep();
          showToast(r?.message || 'Stock & expiry updated.', 'success');
          await handleCycleSearch(cycleItem.product?.barcode || cycleBarcode);
        } else {
          if (!selectedBinId) {
            showToast('Select a bin row first.', 'error');
            return;
          }
          await api.inventory.adjustStock(selectedBinId, { action: adjustAction, quantity: qty });
          if (selectedBatch?.id && adjustExpiry !== (selectedBatch.expiry_date || '')) {
            await api.inventory.updateInventoryBatch(selectedBatch.id, {
              expiry_date: adjustExpiry || null,
            });
          }
          playScanBeep();
          showToast('Inventory count & batch expiry updated.', 'success');
          await handleCycleSearch(cycleItem.product?.barcode || cycleBarcode);
        }
      } catch (err) {
        playScanError();
        showToast(err.response?.data?.error || err.message || 'Adjustment failed.', 'error');
      } finally {
        savingRef.current = false;
        setSaving(false);
      }
    };

    const currentQty = Number(selectedBatch ? selectedBatch.stock : cycleItem.on_hand) || 0;
    const diff = qty - currentQty;
    if (adjustAction === 'DAMAGE' && qty > currentQty) {
      showToast(`Cannot mark more than ${currentQty} damaged.`, 'error');
      return;
    }
    if (adjustAction === 'CYCLE_COUNT_EXACT' && diff !== 0) {
      Alert.alert(
        'Confirm Cycle Count',
        `System: ${currentQty}\nPhysical Count: ${qty}\nVariance: ${diff > 0 ? '+' : ''}${diff}${adjustExpiry ? `\nExpiry: ${adjustExpiry}` : ''}`,
        [
          { text: 'Cancel', style: 'cancel' },
          { text: 'Confirm', onPress: executeSave },
        ]
      );
    } else {
      executeSave();
    }
  };

  // Save expiry ONLY for a selected batch (quick FIFO date correction)
  const handleSaveExpiryOnly = async () => {
    if (!cycleItem || !selectedBatch) return;
    setSaving(true);
    try {
      if (cycleItem.is_pos_item) {
        await api.inventory.posItemUpdateBatch(cycleItem.pos_item_id || cycleItem.id, {
          batch_id: selectedBatch.batch_id || selectedBatch.id,
          expiry_date: adjustExpiry || '',
        });
      } else {
        await api.inventory.updateInventoryBatch(selectedBatch.id, {
          expiry_date: adjustExpiry || null,
        });
      }
      playScanBeep();
      showToast('Batch expiry date updated (FIFO re-sorted).', 'success');
      await handleCycleSearch(cycleItem.product?.barcode || cycleBarcode);
    } catch (err) {
      playScanError();
      showToast(err.response?.data?.error || 'Could not update expiry date.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleBinSearch = async (rawCode) => {
    const code = String(rawCode ?? binBarcode ?? '').trim();
    if (!code) return;
    setLoading(true);
    try {
      const res = await api.inventory.checkBin(code);
      playScanBeep();
      setBinItems(res.items || []);
      if (!res.items?.length) showToast('Bin is empty.', 'info');
    } catch (err) {
      playScanError();
      showToast(err.response?.data?.error || `Bin "${code}" not found.`, 'error');
      setBinItems([]);
    } finally {
      setLoading(false);
    }
  };

  const performMove = async (rawBin) => {
    const code = String(rawBin ?? targetBin ?? '').trim();
    const qty = parseFloat(moveQty);
    if (Number.isNaN(qty) || qty <= 0 || qty > (itemToMove?.on_hand || 0)) {
      showToast(`Enter valid quantity up to ${itemToMove?.on_hand}`, 'error');
      return;
    }
    if (!code) {
      showToast('Scan target bin barcode.', 'error');
      return;
    }
    setLoading(true);
    try {
      await api.inventory.adjustStock(itemToMove.id, { action: 'MOVE_BIN', quantity: qty, bin_barcode: code });
      playScanBeep();
      showToast(`Moved to ${code}`, 'success');
      setMoveModalVisible(false);
      handleBinSearch(binBarcode);
    } catch (err) {
      playScanError();
      showToast(err.response?.data?.error || 'Failed to move item.', 'error');
    } finally {
      setLoading(false);
    }
  };

  const isExpired = (iso) => {
    if (!iso) return false;
    return String(iso).slice(0, 10) < new Date().toISOString().slice(0, 10);
  };

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: '#0F172A' }}>
      {/* Header */}
      <View style={{ backgroundColor: '#1E293B', borderBottomWidth: 1, borderBottomColor: '#334155', paddingHorizontal: 16, paddingVertical: 14 }}>
        <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}>
          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 10 }}>
            <View style={{ width: 38, height: 38, borderRadius: 10, backgroundColor: 'rgba(192,132,252,0.14)', borderWidth: 1, borderColor: 'rgba(192,132,252,0.3)', alignItems: 'center', justifyContent: 'center' }}>
              <Package size={20} color="#C084FC" />
            </View>
            <View>
              <Text style={{ color: '#F8FAFC', fontSize: 17, fontWeight: '800' }}>
                {isBinTrackingEnabled ? 'Inventory & Bins' : 'Inventory & Cycle Count'}
              </Text>
              <Text style={{ color: '#94A3B8', fontSize: 11 }}>
                FIFO batches, expiry dates &amp; physical stock counts
              </Text>
            </View>
          </View>
          {cycleItem && activeTab === 'CYCLE' && (
            <TouchableOpacity onPress={handleClearCycle} style={{ flexDirection: 'row', alignItems: 'center', backgroundColor: '#162033', borderWidth: 1, borderColor: '#334155', paddingHorizontal: 10, paddingVertical: 6, borderRadius: 8, gap: 4 }}>
              <RotateCcw size={12} color="#F87171" />
              <Text style={{ color: '#F87171', fontSize: 11, fontWeight: '700' }}>Clear</Text>
            </TouchableOpacity>
          )}
        </View>

        {isBinTrackingEnabled && (
          <View style={{ flexDirection: 'row', backgroundColor: '#162033', padding: 4, borderRadius: 10, borderWidth: 1, borderColor: '#334155', marginTop: 12 }}>
            <TouchableOpacity
              onPress={() => setActiveTab('CYCLE')}
              style={{ flex: 1, paddingVertical: 8, borderRadius: 8, backgroundColor: activeTab === 'CYCLE' ? '#7E22CE' : 'transparent', flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 6 }}
            >
              <Barcode size={14} color={activeTab === 'CYCLE' ? '#FFF' : '#94A3B8'} />
              <Text style={{ color: activeTab === 'CYCLE' ? '#FFF' : '#94A3B8', fontSize: 12, fontWeight: '700' }}>Cycle Count &amp; FIFO</Text>
            </TouchableOpacity>
            <TouchableOpacity
              onPress={() => setActiveTab('BIN')}
              style={{ flex: 1, paddingVertical: 8, borderRadius: 8, backgroundColor: activeTab === 'BIN' ? '#7E22CE' : 'transparent', flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 6 }}
            >
              <Box size={14} color={activeTab === 'BIN' ? '#FFF' : '#94A3B8'} />
              <Text style={{ color: activeTab === 'BIN' ? '#FFF' : '#94A3B8', fontSize: 12, fontWeight: '700' }}>Shelf Bins Audit</Text>
            </TouchableOpacity>
          </View>
        )}
      </View>

      <ScrollView style={{ flex: 1 }} contentContainerStyle={{ padding: 16, paddingBottom: 70 }} keyboardShouldPersistTaps="handled">
        {activeTab === 'CYCLE' ? (
          <View>
            <View style={{ backgroundColor: '#1E293B', padding: 14, borderRadius: 14, borderWidth: 1, borderColor: '#334155', marginBottom: 14 }}>
              <UniversalScanner
                value={cycleBarcode}
                onChangeText={setCycleBarcode}
                onSubmit={(code) => handleCycleSearch(code)}
                placeholder="Scan product GTIN / SKU..."
                icon={RefreshCcw}
                title="Scan Item for Cycle Count"
                showCamera={true}
              />
              <TouchableOpacity
                onPress={() => handleCycleSearch(cycleBarcode)}
                disabled={loading}
                style={{ marginTop: 10, backgroundColor: '#7E22CE', paddingVertical: 12, borderRadius: 10, alignItems: 'center' }}
              >
                {loading ? <ActivityIndicator color="#FFF" /> : <Text style={{ color: '#FFF', fontWeight: '800', fontSize: 13.5 }}>Load Stock &amp; FIFO Batches</Text>}
              </TouchableOpacity>
            </View>

            {!cycleItem && !loading && (
              <View style={{ backgroundColor: '#1E293B', borderRadius: 14, padding: 24, borderWidth: 1, borderColor: '#334155', alignItems: 'center' }}>
                <RefreshCcw size={30} color="#C084FC" style={{ marginBottom: 10 }} />
                <Text style={{ color: '#F8FAFC', fontSize: 14.5, fontWeight: '800', marginBottom: 4 }}>Scan Any Item to Audit</Text>
                <Text style={{ color: '#64748B', fontSize: 12, textAlign: 'center', lineHeight: 18 }}>
                  Batches are ordered strictly FIFO (earliest expiry first). Update physical counts, mark damaged/expired units, or fix batch expiry dates directly.
                </Text>
              </View>
            )}

            {cycleItem && (
              <View style={{ backgroundColor: '#1E293B', borderRadius: 14, padding: 16, borderWidth: 1, borderColor: '#334155' }}>
                {/* Product Header */}
                <View style={{ borderBottomWidth: 1, borderBottomColor: '#334155', paddingBottom: 12, marginBottom: 14 }}>
                  <Text style={{ color: '#F8FAFC', fontSize: 16.5, fontWeight: '800' }}>{cycleItem.product?.name}</Text>
                  <Text style={{ color: '#94A3B8', fontSize: 11.5, marginTop: 2 }}>
                    GTIN: {cycleItem.product?.barcode || '—'} · SKU: {cycleItem.product?.sku || '—'}
                  </Text>
                  <View style={{ flexDirection: 'row', alignItems: 'center', gap: 10, marginTop: 8 }}>
                    <View style={{ backgroundColor: Number(cycleItem.on_hand) <= 0 ? 'rgba(248,113,113,0.16)' : 'rgba(74,222,128,0.14)', paddingHorizontal: 10, paddingVertical: 4, borderRadius: 8 }}>
                      <Text style={{ color: Number(cycleItem.on_hand) <= 0 ? '#F87171' : '#4ADE80', fontSize: 12, fontWeight: '800' }}>
                        System On Hand: {Number(cycleItem.on_hand || 0)} {cycleItem.stock_unit || 'pcs'}
                      </Text>
                    </View>
                    {cycleItem.product?.expiry_date && (
                      <Text style={{ color: isExpired(cycleItem.product.expiry_date) ? '#F87171' : '#FBBF24', fontSize: 11.5, fontWeight: '700' }}>
                        Next Exp: {formatDateToIndian(cycleItem.product.expiry_date)}
                      </Text>
                    )}
                  </View>
                </View>

                {/* FIFO Batches List */}
                <Text style={{ color: '#CBD5E1', fontSize: 12, fontWeight: '800', marginBottom: 8 }}>
                  FIFO Batches ({(cycleItem.batches || []).length}) — Earliest Expiry First
                </Text>

                {Array.isArray(cycleItem.batches) && cycleItem.batches.length > 0 ? (
                  <View style={{ marginBottom: 14 }}>
                    {cycleItem.batches.map((b, idx) => {
                      const active = selectedBatch && String(selectedBatch.id) === String(b.id);
                      const expBad = isExpired(b.expiry_date);
                      return (
                        <TouchableOpacity
                          key={b.id || idx}
                          onPress={() => applySelectedBatch(b)}
                          style={{
                            backgroundColor: active ? 'rgba(192,132,252,0.12)' : '#162033',
                            borderWidth: 1,
                            borderColor: active ? '#C084FC' : expBad ? '#7F1D1D' : '#334155',
                            borderRadius: 10,
                            padding: 11,
                            marginBottom: 8,
                          }}
                        >
                          <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                              <View style={{ backgroundColor: idx === 0 ? '#14532D' : '#1E293B', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 5 }}>
                                <Text style={{ color: idx === 0 ? '#4ADE80' : '#94A3B8', fontSize: 9.5, fontWeight: '800' }}>
                                  FIFO #{idx + 1}
                                </Text>
                              </View>
                              <Text style={{ color: '#F8FAFC', fontSize: 12.5, fontWeight: '700' }}>{b.batch_number}</Text>
                            </View>
                            <Text style={{ color: '#4ADE80', fontSize: 13, fontWeight: '800' }}>
                              {b.stock} {cycleItem.stock_unit || 'pcs'}
                            </Text>
                          </View>
                          <View style={{ flexDirection: 'row', justifyContent: 'space-between', marginTop: 6 }}>
                            <Text style={{ color: '#94A3B8', fontSize: 11 }}>
                              MRP ₹{b.mrp} · Cost ₹{b.purchase_price}{b.cost_pending ? ' (Pending)' : ''}
                            </Text>
                            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 4 }}>
                              {expBad && <AlertTriangle size={12} color="#F87171" />}
                              <Text style={{ color: expBad ? '#F87171' : b.expiry_date ? '#FBBF24' : '#64748B', fontSize: 11, fontWeight: '700' }}>
                                {b.expiry_date ? `Exp: ${formatDateToIndian(b.expiry_date)}` : 'No Expiry'}
                              </Text>
                            </View>
                          </View>
                        </TouchableOpacity>
                      );
                    })}
                    <TouchableOpacity
                      onPress={() => applySelectedBatch(null)}
                      style={{ alignSelf: 'flex-start', paddingVertical: 4 }}
                    >
                      <Text style={{ color: selectedBatch ? '#64748B' : '#C084FC', fontSize: 11.5, fontWeight: '700' }}>
                        {selectedBatch ? 'Switch to total stock count instead' : 'Counting total item stock'}
                      </Text>
                    </TouchableOpacity>
                  </View>
                ) : (
                  <View style={{ backgroundColor: '#162033', borderRadius: 10, padding: 10, borderWidth: 1, borderColor: '#334155', marginBottom: 14 }}>
                    <Text style={{ color: '#94A3B8', fontSize: 11.5 }}>
                      No separate batch records yet. Saving an Exact Count above 0 creates a tracked FIFO batch automatically.
                    </Text>
                  </View>
                )}

                {/* Adjustment Action Toggle */}
                <View style={{ flexDirection: 'row', gap: 8, marginBottom: 12 }}>
                  {[
                    { id: 'CYCLE_COUNT_EXACT', label: 'Exact Physical Count' },
                    { id: 'DAMAGE', label: 'Mark Damaged / Expired' },
                  ].map((act) => {
                    const active = adjustAction === act.id;
                    return (
                      <TouchableOpacity
                        key={act.id}
                        onPress={() => setAdjustAction(act.id)}
                        style={{ flex: 1, paddingVertical: 9, borderRadius: 9, borderWidth: 1, borderColor: active ? '#C084FC' : '#334155', backgroundColor: active ? 'rgba(192,132,252,0.16)' : '#162033', alignItems: 'center' }}
                      >
                        <Text style={{ color: active ? '#E9D5FF' : '#94A3B8', fontSize: 11.5, fontWeight: '700' }}>{act.label}</Text>
                      </TouchableOpacity>
                    );
                  })}
                </View>

                <Text style={{ color: '#CBD5E1', fontSize: 11.5, fontWeight: '700', marginBottom: 5 }}>
                  {adjustAction === 'DAMAGE'
                    ? `Qty to Remove (${selectedBatch ? selectedBatch.batch_number : 'Total'})`
                    : `Physical Counted Qty (${selectedBatch ? selectedBatch.batch_number : 'Total'})`}
                </Text>
                <TextInput
                  value={adjustQty}
                  onChangeText={setAdjustQty}
                  keyboardType="decimal-pad"
                  placeholder="0"
                  placeholderTextColor="#475569"
                  style={{ backgroundColor: '#162033', borderWidth: 1, borderColor: '#334155', borderRadius: 10, padding: 12, color: '#F8FAFC', fontSize: 19, fontWeight: '800', textAlign: 'center', marginBottom: 12 }}
                />

                {/* Batch / Item Expiry Date Picker */}
                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, marginBottom: 6 }}>
                  <Calendar size={14} color="#FBBF24" />
                  <Text style={{ color: '#CBD5E1', fontSize: 11.5, fontWeight: '700' }}>
                    {selectedBatch ? `Expiry Date for ${selectedBatch.batch_number}` : 'Expiry Date (Optional)'}
                  </Text>
                </View>
                <View style={{ marginBottom: 14 }}>
                  <InlineDatePicker
                    selectedDate={adjustExpiry}
                    onSelectDate={setAdjustExpiry}
                    onClear={() => setAdjustExpiry('')}
                    title="Select Expiry Date"
                  />
                </View>

                <View style={{ flexDirection: 'row', gap: 8 }}>
                  {selectedBatch && (
                    <TouchableOpacity
                      onPress={handleSaveExpiryOnly}
                      disabled={saving}
                      style={{ flex: 1, backgroundColor: '#1E293B', borderWidth: 1, borderColor: '#334155', borderRadius: 10, paddingVertical: 12, alignItems: 'center' }}
                    >
                      <Text style={{ color: '#FBBF24', fontSize: 12, fontWeight: '800' }}>Update Expiry Only</Text>
                    </TouchableOpacity>
                  )}
                  <TouchableOpacity
                    onPress={handleSaveAdjustment}
                    disabled={saving}
                    style={{ flex: 1.5, backgroundColor: '#7E22CE', borderRadius: 10, paddingVertical: 12, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', gap: 6 }}
                  >
                    {saving ? <ActivityIndicator color="#FFF" /> : (
                      <>
                        <Save size={16} color="#FFF" />
                        <Text style={{ color: '#FFF', fontSize: 13, fontWeight: '800' }}>Save Count &amp; FIFO</Text>
                      </>
                    )}
                  </TouchableOpacity>
                </View>
              </View>
            )}
          </View>
        ) : (
          <View>
            <View style={{ backgroundColor: '#1E293B', padding: 14, borderRadius: 14, borderWidth: 1, borderColor: '#334155', marginBottom: 14 }}>
              <UniversalScanner
                value={binBarcode}
                onChangeText={setBinBarcode}
                onSubmit={(code) => handleBinSearch(code)}
                placeholder="Scan Shelf Bin (e.g. SHELF-A1)"
                icon={Box}
                title="Scan Bin"
                showCamera={true}
              />
              <TouchableOpacity
                onPress={() => handleBinSearch(binBarcode)}
                disabled={loading}
                style={{ marginTop: 10, backgroundColor: '#2563EB', paddingVertical: 12, borderRadius: 10, alignItems: 'center' }}
              >
                {loading ? <ActivityIndicator color="#FFF" /> : <Text style={{ color: '#FFF', fontWeight: '800', fontSize: 13.5 }}>Audit Shelf Bin</Text>}
              </TouchableOpacity>
            </View>

            {binItems.map((item, idx) => (
              <View key={idx} style={{ backgroundColor: '#1E293B', padding: 14, borderRadius: 12, borderWidth: 1, borderColor: '#334155', marginBottom: 10, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                <View style={{ flex: 1, marginRight: 10 }}>
                  <Text style={{ color: '#F8FAFC', fontSize: 14, fontWeight: '700' }}>{item.product_name}</Text>
                  <Text style={{ color: '#94A3B8', fontSize: 11, marginTop: 2 }}>SKU: {item.product_sku || item.product_barcode}</Text>
                  <Text style={{ color: '#60A5FA', fontSize: 12.5, fontWeight: '800', marginTop: 4 }}>On Hand: {item.on_hand}</Text>
                </View>
                <View style={{ flexDirection: 'row', gap: 6 }}>
                  <TouchableOpacity
                    onPress={() => {
                      setActiveTab('CYCLE');
                      const code = item.product_sku || item.product_barcode;
                      setCycleBarcode(code);
                      handleCycleSearch(code);
                    }}
                    style={{ backgroundColor: '#16A34A', paddingHorizontal: 11, paddingVertical: 8, borderRadius: 8 }}
                  >
                    <Text style={{ color: '#FFF', fontSize: 11.5, fontWeight: '700' }}>Count</Text>
                  </TouchableOpacity>
                  <TouchableOpacity
                    disabled={Number(item.on_hand) <= 0}
                    onPress={() => { setItemToMove(item); setMoveQty(String(item.on_hand)); setTargetBin(''); setMoveModalVisible(true); }}
                    style={{ backgroundColor: Number(item.on_hand) <= 0 ? '#1E293B' : '#7E22CE', paddingHorizontal: 11, paddingVertical: 8, borderRadius: 8 }}
                  >
                    <Text style={{ color: '#FFF', fontSize: 11.5, fontWeight: '700' }}>Move</Text>
                  </TouchableOpacity>
                </View>
              </View>
            ))}
          </View>
        )}
      </ScrollView>

      {/* Move Bin Modal */}
      <Modal visible={moveModalVisible} animationType="slide" transparent onRequestClose={() => setMoveModalVisible(false)}>
        <View style={{ flex: 1, justifyContent: 'flex-end', backgroundColor: 'rgba(0,0,0,0.8)' }}>
          <View style={{ backgroundColor: '#1E293B', borderTopWidth: 1, borderTopColor: '#334155', borderTopLeftRadius: 20, borderTopRightRadius: 20, padding: 20, paddingBottom: 34 }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <View>
                <Text style={{ color: '#F8FAFC', fontSize: 16, fontWeight: '800' }}>Move Item to New Bin</Text>
                <Text style={{ color: '#94A3B8', fontSize: 12 }}>{itemToMove?.product_name}</Text>
              </View>
              <TouchableOpacity onPress={() => setMoveModalVisible(false)}><X size={20} color="#94A3B8" /></TouchableOpacity>
            </View>
            <Text style={{ color: '#CBD5E1', fontSize: 12, fontWeight: '700', marginBottom: 6 }}>Qty to Move (Max {itemToMove?.on_hand})</Text>
            <TextInput
              value={moveQty}
              onChangeText={setMoveQty}
              keyboardType="decimal-pad"
              style={{ backgroundColor: '#162033', borderWidth: 1, borderColor: '#334155', borderRadius: 10, padding: 12, color: '#F8FAFC', fontSize: 17, fontWeight: '800', textAlign: 'center', marginBottom: 14 }}
            />
            <Text style={{ color: '#CBD5E1', fontSize: 12, fontWeight: '700', marginBottom: 6 }}>Target Bin Barcode</Text>
            <UniversalScanner value={targetBin} onChangeText={setTargetBin} onSubmit={performMove} placeholder="Scan target bin..." icon={Box} />
            <TouchableOpacity onPress={() => performMove(targetBin)} disabled={loading} style={{ marginTop: 14, backgroundColor: '#7E22CE', borderRadius: 10, paddingVertical: 13, alignItems: 'center' }}>
              {loading ? <ActivityIndicator color="#FFF" /> : <Text style={{ color: '#FFF', fontSize: 14, fontWeight: '800' }}>Confirm Move</Text>}
            </TouchableOpacity>
          </View>
        </View>
      </Modal>
    </SafeAreaView>
  );
}
