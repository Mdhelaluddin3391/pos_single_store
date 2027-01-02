import React, { useState, useRef } from 'react';
import { View, Text, TouchableOpacity, ScrollView, TextInput, StyleSheet, Alert } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { RefreshCcw, Search, Package, CheckCircle2, ArrowLeft, XCircle, AlertCircle, ScanBarcode } from 'lucide-react-native';
import { storeApi as api } from '../api/client';
import { useToastStore } from '../store/useToastStore';
import UniversalScanner from '../components/UniversalScanner';
import { playScanBeep, playScanError } from '../utils/soundService';

export default function CustomerReturnPage({ navigation }) {
  const [searchInput, setSearchInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [orderData, setOrderData] = useState(null);
  
  // States for processing an item
  const [selectedItem, setSelectedItem] = useState(null);
  const [barcodeInput, setBarcodeInput] = useState('');
  const [isBarcodeVerified, setIsBarcodeVerified] = useState(false);
  const [itemCondition, setItemCondition] = useState(null); // 'GOOD' or 'DAMAGED'
  const [returnQty, setReturnQty] = useState(1);
  const [processing, setProcessing] = useState(false);
  
  const searchRef = useRef(null);
  const barcodeRef = useRef(null);
  const processingRef = useRef(false);
  const showToast = useToastStore(state => state.showToast);

  const handleSearch = async (scannedBarcode) => {
    let q = (typeof scannedBarcode === 'string' ? scannedBarcode : searchInput).trim();
    if (!q) return;
    const urlMatch = q.match(/\/(?:bill|receipt)\/([^/?#]+)/i);
    if (urlMatch && urlMatch[1]) {
      q = decodeURIComponent(urlMatch[1]).trim();
    }
    
    setLoading(true);
    try {
      const res = await api.get(`/orders/customer_returns/lookup/?query=${encodeURIComponent(q)}`);
      setOrderData(res.data);
      setSelectedItem(null);
      setIsBarcodeVerified(false);
      setSearchInput('');
    } catch (e) {
      showToast(e.response?.data?.error || 'Order not found', 'error');  // FIX: was showToast('error', msg) — arguments were swapped
      setOrderData(null);
    } finally {
      setLoading(false);
    }
  };

  const matchBarcodeOrSku = (targetCode, scannedCode) => {
    if (!targetCode || !scannedCode) return false;
    const t = String(targetCode).trim().toLowerCase();
    const s = String(scannedCode).trim().toLowerCase();
    if (t === s) return true;
    const tNoZero = t.replace(/^0+/, '');
    const sNoZero = s.replace(/^0+/, '');
    if (tNoZero && sNoZero && tNoZero === sNoZero) return true;
    if (t.includes('-') && t.split('-')[0] === s) return true;
    if (s.includes('-') && s.split('-')[0] === t) return true;
    return false;
  };

  const handleBarcodeSubmit = (scannedVal) => {
    const code = (typeof scannedVal === 'string' ? scannedVal : barcodeInput).trim();
    if (!code) return;
    setBarcodeInput('');
    
    if (!selectedItem) return;
    
    // Check if scanned code matches barcode or SKU (case-insensitive, includes leading zeros and parent commodity)
    const isMatch = (
      matchBarcodeOrSku(selectedItem.barcode, code) ||
      matchBarcodeOrSku(selectedItem.sku, code) ||
      matchBarcodeOrSku(selectedItem.parent_barcode, code) ||
      matchBarcodeOrSku(selectedItem.parent_sku, code)
    );

    if (!isMatch) {
      playScanError();
      showToast('Barcode/SKU mismatch! This is not the correct item.', 'error');
      setIsBarcodeVerified(false);
      return;
    }
    
    playScanBeep();
    setIsBarcodeVerified(true);
    showToast('Item barcode/SKU verified', 'success');
  };

  const executeReturnAction = async (action) => {
    if (!selectedItem || processingRef.current) return;
    processingRef.current = true;
    setProcessing(true);
    const qtyToProcess = Math.max(1, parseInt(returnQty, 10) || 1);
    try {
      const res = await api.post('/orders/customer_returns/process/', {
        order_id: orderData.order_id,
        item_id: selectedItem.id,
        action: action,
        condition: itemCondition,
        quantity: qtyToProcess,
      });
      
      playScanBeep();
      showToast(res.data.message, 'success');
      
      setOrderData(prev => {
        if (!prev || !Array.isArray(prev.items)) return prev;
        return {
          ...prev,
          items: prev.items.map(i => {
            if (i.id === selectedItem.id) {
              const nextProcessed = (parseInt(i.quantity_already_processed, 10) || 0) + qtyToProcess;
              const totalPurchased = parseInt(i.quantity_purchased, 10) || 0;
              return {
                ...i,
                quantity_already_processed: nextProcessed,
                is_eligible: nextProcessed < totalPurchased
              };
            }
            return i;
          })
        };
      });
      setSelectedItem(null);
      setIsBarcodeVerified(false);
      setItemCondition(null);
      setReturnQty(1);
      
    } catch (e) {
      playScanError();
      showToast(e.response?.data?.error || `Failed to process ${action}`, 'error');
    } finally {
      processingRef.current = false;
      setProcessing(false);
    }
  };

  const processAction = (action) => {
    if (!selectedItem || processingRef.current) return;
    if (!isBarcodeVerified) {
      showToast('Please scan and verify item barcode first', 'error');
      return;
    }
    if (!itemCondition) {
      showToast('Please select item condition first', 'error');
      return;
    }
    const qtyToProcess = Math.max(1, parseInt(returnQty, 10) || 1);
    const totalRefund = (Number(selectedItem.price_paid_per_unit || 0) * qtyToProcess).toFixed(2);
    const actionLabel = action === 'RETURN' ? `Refund ₹${totalRefund}` : 'Exchange Item';
    Alert.alert(
      `Confirm ${action === 'RETURN' ? 'Customer Refund' : 'Item Exchange'}`,
      `${selectedItem.product_name}\nQuantity: ${qtyToProcess}\nCondition: ${itemCondition}\nAction: ${actionLabel}`,
      [
        { text: 'Cancel', style: 'cancel' },
        { text: 'Confirm', style: action === 'RETURN' ? 'destructive' : 'default', onPress: () => executeReturnAction(action) },
      ]
    );
  };

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      {/* Header */}
      <View style={styles.header}>
        {orderData ? (
          <TouchableOpacity onPress={() => { setOrderData(null); setSelectedItem(null); }} style={styles.backBtn}>
            <ArrowLeft size={24} color="#FFF" />
          </TouchableOpacity>
        ) : (
          <TouchableOpacity onPress={() => navigation.goBack()} style={styles.backBtn}>
            <ArrowLeft size={24} color="#FFF" />
          </TouchableOpacity>
        )}
        <Text style={styles.headerTitle}>Customer Returns</Text>
        <View style={{ width: 44 }} />
      </View>

      {!orderData ? (
        <View style={styles.searchContainer}>
          <Text style={styles.searchLabel}>Scan Bill QR or Enter Invoice Number</Text>
          <UniversalScanner
            value={searchInput}
            onChange={(e) => setSearchInput(e?.target?.value || '')}
            onChangeText={(text) => setSearchInput(text)}
            onSubmit={handleSearch}
            placeholder="Scan receipt QR or enter invoice ID…"
            icon={Search}
          />
          <TouchableOpacity 
            style={[styles.searchBtn, !searchInput.trim() && {opacity: 0.5}]} 
            onPress={() => handleSearch(searchInput)}
            disabled={!searchInput.trim() || loading}
          >
            <Search size={20} color="#FFF" />
            <Text style={styles.searchBtnText}>{loading ? 'Searching...' : 'Search'}</Text>
          </TouchableOpacity>
        </View>
      ) : !selectedItem ? (
        <ScrollView contentContainerStyle={styles.orderContainer}>
          <View style={styles.orderSummary}>
            <Text style={styles.orderIdText}>{orderData.order_id}</Text>
            <Text style={styles.dateText}>Order Date: {(() => {
              if (!orderData.created_at) return 'N/A';
              const d = new Date(orderData.created_at);
              if (isNaN(d.getTime())) return String(orderData.created_at);
              const day = String(d.getDate()).padStart(2, '0');
              const month = String(d.getMonth() + 1).padStart(2, '0');
              const year = d.getFullYear();
              const time = d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: true });
              return `${day}-${month}-${year}, ${time}`;
            })()}</Text>
          </View>

          <Text style={styles.sectionTitle}>Select Item to Process</Text>
          
          {(Array.isArray(orderData?.items) ? orderData.items : []).map(item => (
            <TouchableOpacity 
              key={item.id} 
              style={[
                styles.itemCard, 
                (!item.is_eligible || item.quantity_already_processed >= item.quantity_purchased) && styles.itemCardDisabled
              ]}
              disabled={!item.is_eligible || item.quantity_already_processed >= item.quantity_purchased}
              onPress={() => {
                setSelectedItem(item);
                setIsBarcodeVerified(false);
                setItemCondition(null);
                setReturnQty(1);
              }}
            >
              <View style={styles.itemHeader}>
                <Text style={[
                  styles.itemName, 
                  (!item.is_eligible || item.quantity_already_processed >= item.quantity_purchased) && styles.textDisabled
                ]}>
                  {item.product_name}
                </Text>
              </View>
              
              <View style={styles.itemDetails}>
                <Text style={styles.itemDetailText}>Qty: {item.quantity_purchased}</Text>
                <Text style={styles.itemDetailText}>Processed: {item.quantity_already_processed}</Text>
                <Text style={styles.itemDetailText}>Refund Val: ₹{item.price_paid_per_unit}</Text>
              </View>

              {(!item.is_eligible || item.quantity_already_processed >= item.quantity_purchased) ? (
                <View style={styles.statusBadge}>
                  <Text style={styles.statusText}>
                    {item.policy_type === 'NON_RETURNABLE' || !item.is_exchangeable ? 'Non-Returnable' : 
                     item.is_expired ? `Expired (>${item.return_window_days || 7} Days)` : 
                     'Fully Processed'}
                  </Text>
                </View>
              ) : (
                <View style={[styles.statusBadge, { backgroundColor: '#0D3324', borderColor: '#16A34A', borderWidth: 1 }]}>
                  <Text style={[styles.statusText, { color: '#4ADE80' }]}>
                    Returnable · Tap to Process
                  </Text>
                </View>
              )}
            </TouchableOpacity>
          ))}
        </ScrollView>
      ) : (
        <ScrollView contentContainerStyle={styles.processContainer}>
          <View style={styles.selectedItemBox}>
            <Text style={styles.selectedItemName}>{selectedItem.product_name}</Text>
            <Text style={styles.refundValText}>
              Unit Value: ₹{selectedItem.price_paid_per_unit} · Total: ₹{(Number(selectedItem.price_paid_per_unit || 0) * returnQty).toFixed(2)}
            </Text>
            {(() => {
              const maxQty = Math.max(1, (parseInt(selectedItem.quantity_purchased, 10) || 1) - (parseInt(selectedItem.quantity_already_processed, 10) || 0));
              if (maxQty <= 1) return null;
              return (
                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 12, marginTop: 10 }}>
                  <Text style={{ color: '#CBD5E1', fontSize: 13, fontWeight: '700' }}>Return Qty (max {maxQty}):</Text>
                  <TouchableOpacity
                    onPress={() => setReturnQty((q) => Math.max(1, q - 1))}
                    style={{ width: 34, height: 34, borderRadius: 8, backgroundColor: '#1E293B', borderWidth: 1, borderColor: '#334155', alignItems: 'center', justifyContent: 'center' }}
                  >
                    <Text style={{ color: '#FFF', fontSize: 18, fontWeight: '800' }}>−</Text>
                  </TouchableOpacity>
                  <Text style={{ color: '#4ADE80', fontSize: 16, fontWeight: '800', minWidth: 24, textAlign: 'center' }}>{returnQty}</Text>
                  <TouchableOpacity
                    onPress={() => setReturnQty((q) => Math.min(maxQty, q + 1))}
                    style={{ width: 34, height: 34, borderRadius: 8, backgroundColor: '#1E293B', borderWidth: 1, borderColor: '#334155', alignItems: 'center', justifyContent: 'center' }}
                  >
                    <Text style={{ color: '#FFF', fontSize: 18, fontWeight: '800' }}>+</Text>
                  </TouchableOpacity>
                </View>
              );
            })()}
          </View>
          
          <View style={[styles.stepBox, isBarcodeVerified && {borderColor: '#10B981', borderWidth: 2}]}>
            <View style={{flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12}}>
              <Text style={styles.stepTitle}>1. Scan Product SKU</Text>
              {isBarcodeVerified && <CheckCircle2 size={20} color="#10B981" />}
            </View>
            <UniversalScanner 
              value={barcodeInput} 
              onChangeText={setBarcodeInput}
              onChange={(e) => setBarcodeInput(e?.target?.value ?? e)} 
              onSubmit={handleBarcodeSubmit} 
              placeholder="Scan product SKU..." 
              icon={ScanBarcode} 
            />
            <Text style={styles.barcodeHint}>
              {isBarcodeVerified ? 'SKU verified successfully.' : 'Scan the product SKU to verify.'}
            </Text>
          </View>

          <View style={styles.stepBox}>
            <Text style={styles.stepTitle}>2. Item Condition</Text>
            <View style={styles.conditionRow}>
              <TouchableOpacity 
                style={[styles.conditionBtn, itemCondition === 'GOOD' && styles.conditionBtnActiveGood]}
                onPress={() => setItemCondition('GOOD')}
              >
                <CheckCircle2 size={24} color={itemCondition === 'GOOD' ? '#FFF' : '#10B981'} />
                <Text style={[styles.conditionText, itemCondition === 'GOOD' && {color: '#FFF'}]}>Good (Restock)</Text>
              </TouchableOpacity>
              <TouchableOpacity 
                style={[styles.conditionBtn, itemCondition === 'DAMAGED' && styles.conditionBtnActiveDamaged]}
                onPress={() => setItemCondition('DAMAGED')}
              >
                <AlertCircle size={24} color={itemCondition === 'DAMAGED' ? '#FFF' : '#EF4444'} />
                <Text style={[styles.conditionText, itemCondition === 'DAMAGED' && {color: '#FFF'}]}>Damaged</Text>
              </TouchableOpacity>
            </View>
          </View>

          <View style={styles.actionBox}>
            <Text style={styles.stepTitle}>3. Process Action</Text>
            <TouchableOpacity 
              style={[styles.actionBtn, styles.exchangeBtn, (!itemCondition || !isBarcodeVerified || !selectedItem.is_eligible || processing) && {opacity: 0.5}]}
              onPress={() => processAction('EXCHANGE')}
              disabled={!itemCondition || !isBarcodeVerified || !selectedItem.is_eligible || processing}
            >
              <RefreshCcw size={20} color="#FFF" />
              <Text style={styles.actionBtnText}>{processing ? 'PROCESSING...' : `EXCHANGE ${returnQty > 1 ? `(${returnQty})` : 'ITEM'}`}</Text>
            </TouchableOpacity>
            
            {selectedItem.policy_type === 'REPLACEMENT_ONLY' ? (
              <View style={[styles.actionBtn, styles.returnBtn, {opacity: 0.45}]}>
                <Text style={styles.actionBtnText}>REFUND DISABLED (REPLACEMENT ONLY POLICY)</Text>
              </View>
            ) : (
              <TouchableOpacity 
                style={[styles.actionBtn, styles.returnBtn, (!itemCondition || !isBarcodeVerified || !selectedItem.is_eligible || processing) && {opacity: 0.5}]}
                onPress={() => processAction('RETURN')}
                disabled={!itemCondition || !isBarcodeVerified || !selectedItem.is_eligible || processing}
              >
                <Text style={styles.actionBtnText}>
                  {processing ? 'PROCESSING...' : `REFUND ₹${(Number(selectedItem.price_paid_per_unit || 0) * returnQty).toFixed(2)}`}
                </Text>
              </TouchableOpacity>
            )}
          </View>

          <TouchableOpacity style={styles.cancelBtn} onPress={() => {setSelectedItem(null); setItemCondition(null); setIsBarcodeVerified(false);}}>
            <Text style={styles.cancelBtnText}>Cancel</Text>
          </TouchableOpacity>
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#0A0F1D' },
  header: { 
    flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between',
    backgroundColor: '#161F30', paddingHorizontal: 16, paddingVertical: 16,
    borderBottomWidth: 1, borderBottomColor: '#1F293D'
  },
  backBtn: { padding: 4 },
  headerTitle: { fontSize: 18, fontWeight: '700', color: '#FFF' },
  
  searchContainer: { padding: 24, flex: 1, justifyContent: 'center' },
  searchLabel: { fontSize: 16, fontWeight: '700', color: '#E2E8F0', marginBottom: 12, textAlign: 'center' },
  searchBtn: { 
    backgroundColor: '#3B82F6', flexDirection: 'row', alignItems: 'center', 
    justifyContent: 'center', padding: 16, borderRadius: 12, gap: 8, marginTop: 12
  },
  searchBtnText: { color: '#FFF', fontSize: 16, fontWeight: '700' },

  orderContainer: { padding: 16, paddingBottom: 40 },
  orderSummary: { backgroundColor: '#161F30', padding: 16, borderRadius: 12, marginBottom: 20, borderWidth: 1, borderColor: '#1F293D' },
  orderIdText: { fontSize: 20, fontWeight: '800', color: '#FFF', marginBottom: 4 },
  dateText: { fontSize: 14, color: '#9CA3AF' },
  
  sectionTitle: { fontSize: 16, fontWeight: '700', color: '#E2E8F0', marginBottom: 12 },
  itemCard: { backgroundColor: '#161F30', padding: 16, borderRadius: 12, marginBottom: 12, borderWidth: 1, borderColor: '#1F293D' },
  itemCardDisabled: { backgroundColor: '#111827', opacity: 0.6 },
  itemHeader: { marginBottom: 8 },
  itemName: { fontSize: 16, fontWeight: '700', color: '#FFF' },
  textDisabled: { color: '#6B7280' },
  itemDetails: { flexDirection: 'row', justifyContent: 'space-between', marginTop: 4 },
  itemDetailText: { fontSize: 13, color: '#9CA3AF', fontWeight: '500' },
  statusBadge: { 
    marginTop: 12, alignSelf: 'flex-start', backgroundColor: '#1F293D', 
    paddingHorizontal: 8, paddingVertical: 4, borderRadius: 8 
  },
  statusText: { fontSize: 12, fontWeight: '600', color: '#F59E0B' },
  
  processContainer: { padding: 16, paddingBottom: 40 },
  selectedItemBox: { backgroundColor: '#161F30', padding: 16, borderRadius: 12, marginBottom: 20, alignItems: 'center', borderWidth: 2, borderColor: '#3B82F6' },
  selectedItemName: { fontSize: 18, fontWeight: '800', color: '#FFF', textAlign: 'center', marginBottom: 8 },
  refundValText: { fontSize: 16, fontWeight: '700', color: '#10B981' },
  
  stepBox: { backgroundColor: '#161F30', padding: 16, borderRadius: 12, marginBottom: 16, borderWidth: 1, borderColor: '#1F293D' },
  stepTitle: { fontSize: 15, fontWeight: '700', color: '#E2E8F0', marginBottom: 12 },
  barcodeHint: { fontSize: 12, color: '#9CA3AF', marginTop: 8 },
  
  conditionRow: { flexDirection: 'row', gap: 12 },
  conditionBtn: { flex: 1, flexDirection: 'row', alignItems: 'center', justifyContent: 'center', padding: 12, borderRadius: 8, borderWidth: 2, borderColor: '#334155', gap: 8, backgroundColor: '#0F172A' },
  conditionBtnActiveGood: { backgroundColor: '#10B981', borderColor: '#10B981' },
  conditionBtnActiveDamaged: { backgroundColor: '#EF4444', borderColor: '#EF4444' },
  conditionText: { fontWeight: '700', color: '#CBD5E1' },
  
  actionBox: { backgroundColor: '#161F30', padding: 16, borderRadius: 12, marginBottom: 16, borderWidth: 1, borderColor: '#1F293D' },
  actionBtn: { flexDirection: 'row', alignItems: 'center', justifyContent: 'center', padding: 16, borderRadius: 12, marginBottom: 12, gap: 8 },
  exchangeBtn: { backgroundColor: '#3B82F6' },
  returnBtn: { backgroundColor: '#10B981' },
  actionBtnText: { color: '#FFF', fontSize: 16, fontWeight: '800' },
  
  cancelBtn: { padding: 16, alignItems: 'center' },
  cancelBtnText: { color: '#9CA3AF', fontSize: 16, fontWeight: '700' }
});
