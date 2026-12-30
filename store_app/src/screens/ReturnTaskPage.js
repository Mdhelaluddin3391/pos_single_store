import React, { useState, useEffect, useRef, useCallback } from 'react';
import { View, Text, TouchableOpacity, ScrollView, TextInput, StyleSheet } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { PackageX, CheckCircle, RefreshCcw, Box, ArrowLeft, X, ScanBarcode } from 'lucide-react-native';
import { storeApi as api } from '../api/client';
import { useToastStore } from '../store/useToastStore';
import UniversalScanner from '../components/UniversalScanner';
import { useFocusEffect } from '@react-navigation/native';
import { playScanBeep, playScanError } from '../utils/soundService';

export default function ReturnTaskPage() {
  const [tasks, setTasks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [activeTask, setActiveTask] = useState(null);
  
  const [barcodeInput, setBarcodeInput] = useState('');
  const [binInput, setBinInput] = useState('');
  const [scannedItem, setScannedItem] = useState(null); // The item currently being putaway

  const barcodeRef = useRef(null);
  const binRef = useRef(null);
  const showToast = useToastStore(state => state.showToast);

  useFocusEffect(
    useCallback(() => {
      fetchTasks();
    }, [])
  );

  const fetchTasks = async () => {
    setLoading(true);
    try {
      const res = await api.get('/orders/returns/?status=PENDING,IN_PROGRESS');
      const data = Array.isArray(res.data) ? res.data : (res.data?.results || []);
      setTasks(data);
    } catch (e) {
      const errMsg = e.response?.data?.error || e.response?.data?.detail || e.message || 'Failed to load return tasks';
      showToast(errMsg, 'error');
      setTasks([]);
    } finally {
      setLoading(false);
    }
  };

  const handleBarcodeSubmit = (code) => {
    const parsedCode = (typeof code === 'string' ? code : barcodeInput).trim().toLowerCase();
    if (!parsedCode) return;
    setBarcodeInput('');

    if (!activeTask) return;

    // Find if the item exists in the task (match either variant barcode/sku or parent barcode/sku)
    const taskItems = Array.isArray(activeTask.items) ? activeTask.items : [];
    const item = taskItems.find(i =>
      (i.barcode && String(i.barcode).trim().toLowerCase() === parsedCode) ||
      (i.sku && String(i.sku).trim().toLowerCase() === parsedCode) ||
      (i.parent_barcode && String(i.parent_barcode).trim().toLowerCase() === parsedCode) ||
      (i.parent_sku && String(i.parent_sku).trim().toLowerCase() === parsedCode)
    );
    if (!item) {
      playScanError();
      showToast('Item not found in this return task', 'error');
      return;
    }
    
    if (item.quantity_returned >= item.quantity_to_return) {
      playScanError();
      showToast('This item is already fully returned', 'error');
      return;
    }

    playScanBeep();
    setScannedItem(item);
  };

  const handleBinSubmit = async (binCode) => {
    const parsedBin = (typeof binCode === 'string' ? binCode : binInput).trim();
    if (!parsedBin) return;
    if (!scannedItem || !activeTask) return;

    try {
      // Use scannedItem's SKU (primary identifier) or barcode as fallback
      const itemCode = scannedItem.sku || scannedItem.barcode;
      const res = await api.post(`/orders/returns/${activeTask.id}/putaway/`, {
        barcode: itemCode,
        bin_barcode: parsedBin
      });
      
      playScanBeep();
      showToast(res.data.message || 'Item putaway successful', 'success');
      setBinInput('');
      setScannedItem(null);
      
      if (res.data.task_completed) {
        setActiveTask(null);
        fetchTasks();
      } else if (res.data.task) {
        setActiveTask(res.data.task);
      }
      
    } catch (e) {
      playScanError();
      const errMsg = e.response?.data?.error || e.response?.data?.detail || e.message || 'Failed to putaway item';
      showToast(errMsg, 'error');
      setBinInput('');
    }
  };

  if (activeTask) {
    return (
      <SafeAreaView style={styles.safeArea}>
        <View style={styles.header}>
          <TouchableOpacity onPress={() => { setActiveTask(null); setScannedItem(null); fetchTasks(); }} style={styles.backBtn}>
            <ArrowLeft color="#FFFFFF" size={24} />
          </TouchableOpacity>
          <View>
            <Text style={styles.headerTitle}>Task #{activeTask.order_display_id || activeTask.order_id || activeTask.id}</Text>
            <Text style={styles.headerSub}>RTO Putaway</Text>
          </View>
        </View>

        <View style={styles.scannerContainer}>
          {!scannedItem ? (
            <View style={styles.scanBox}>
              <PackageX color="#F59E0B" size={32} />
              <Text style={styles.scanLabel}>Scan returned item SKU</Text>
              <View style={{ width: '100%', marginTop: 20 }}>
                <UniversalScanner
                  id="barcode-input"
                  value={barcodeInput}
                  onChangeText={setBarcodeInput}
                  onSubmit={handleBarcodeSubmit}
                  placeholder="Scan product SKU..."
                  icon={ScanBarcode}
                  autoFocus={true}
                />
              </View>
            </View>
          ) : (
            <View style={styles.scanBoxBlue}>
              <Box color="#3B82F6" size={32} />
              <Text style={styles.scanItemName}>{scannedItem.product_name}</Text>
              <Text style={styles.scanLabel}>Scan destination BIN barcode</Text>
              <View style={{ width: '100%', marginTop: 20 }}>
                <UniversalScanner
                  id="bin-input"
                  value={binInput}
                  onChangeText={setBinInput}
                  onSubmit={handleBinSubmit}
                  placeholder="Scan BIN barcode..."
                  icon={ScanBarcode}
                  autoFocus={true}
                />
              </View>
              <TouchableOpacity onPress={() => setScannedItem(null)} style={styles.cancelBtn}>
                <Text style={styles.cancelBtnText}>Cancel</Text>
              </TouchableOpacity>
            </View>
          )}
        </View>

        <ScrollView style={styles.listContainer}>
          <Text style={styles.sectionTitle}>Items to Putaway</Text>
          {(Array.isArray(activeTask.items) ? activeTask.items : []).map((item, idx) => {
            const isComplete = item.quantity_returned >= item.quantity_to_return;
            return (
              <View key={idx} style={[styles.taskCard, isComplete && styles.taskCardComplete]}>
                <View style={{ flex: 1 }}>
                  <Text style={[styles.taskCardTitle, isComplete && styles.textMuted]} numberOfLines={1}>{item.product_name}</Text>
                  <Text style={styles.taskCardSub}>
                    SKU: {item.sku || item.barcode}{item.suggested_bin && item.suggested_bin !== 'UNASSIGNED' ? ` • Bin: ${item.suggested_bin}` : ''}
                  </Text>
                </View>
                <View style={styles.badge}>
                  <Text style={styles.badgeText}>{item.quantity_returned} / {item.quantity_to_return}</Text>
                </View>
                {isComplete && <CheckCircle color="#10B981" size={20} style={{ marginLeft: 10 }} />}
              </View>
            );
          })}
        </ScrollView>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.safeArea}>
      <View style={styles.headerMain}>
        <View>
          <Text style={styles.headerTitle}>RTO & Failed Orders</Text>
          <Text style={styles.headerSub}>Putaway returned items to bins</Text>
        </View>
        <TouchableOpacity onPress={fetchTasks} style={styles.refreshBtn}>
          <RefreshCcw color="#fff" size={20} />
        </TouchableOpacity>
      </View>

      <ScrollView style={styles.listContainer} contentContainerStyle={{ paddingBottom: 20 }}>
        {loading ? (
          <Text style={styles.emptyText}>Loading...</Text>
        ) : (Array.isArray(tasks) ? tasks : []).length === 0 ? (
          <Text style={styles.emptyText}>No pending RTO tasks</Text>
        ) : (
          (Array.isArray(tasks) ? tasks : []).map(task => {
            if (!task) return null;
            if (task.status === 'COMPLETED') return null; // Hide completed tasks from list
            const safeItems = Array.isArray(task.items) ? task.items : [];
            return (
              <TouchableOpacity key={task.id} style={styles.taskCardMain} onPress={() => setActiveTask(task)}>
                <View style={styles.taskHeader}>
                  <Text style={styles.taskTitle}>Order #{task.order_display_id || task.order_id || task.id}</Text>
                  <View style={styles.statusBadge}>
                    <Text style={styles.statusText}>{task.status}</Text>
                  </View>
                </View>
                <Text style={styles.taskSub}>
                  {safeItems.reduce((acc, i) => acc + (i.quantity_to_return || 0), 0)} Items Total
                </Text>
              </TouchableOpacity>
            );
          })
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: '#0A0F1D' },
  headerMain: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', padding: 20, backgroundColor: '#161F30', borderBottomWidth: 1, borderColor: '#1F293D' },
  header: { flexDirection: 'row', alignItems: 'center', padding: 20, backgroundColor: '#161F30', borderBottomWidth: 1, borderColor: '#1F293D' },
  backBtn: { marginRight: 15, padding: 5 },
  headerTitle: { fontSize: 20, fontWeight: '900', color: '#FFFFFF' },
  headerSub: { fontSize: 13, color: '#9CA3AF', marginTop: 2 },
  refreshBtn: { backgroundColor: '#1F293D', borderRadius: 10, width: 40, height: 40, justifyContent: 'center', alignItems: 'center', borderWidth: 1, borderColor: '#374151' },
  
  scannerContainer: { padding: 20, backgroundColor: '#161F30', borderBottomWidth: 1, borderColor: '#1F293D' },
  scanBox: { backgroundColor: 'rgba(245, 158, 11, 0.1)', borderColor: '#F59E0B', borderWidth: 2, borderStyle: 'dashed', borderRadius: 12, padding: 24, alignItems: 'center' },
  scanBoxBlue: { backgroundColor: 'rgba(59, 130, 246, 0.1)', borderColor: '#3B82F6', borderWidth: 2, borderStyle: 'dashed', borderRadius: 12, padding: 24, alignItems: 'center' },
  scanLabel: { fontSize: 16, fontWeight: '700', color: '#E2E8F0', marginTop: 10 },
  scanItemName: { fontSize: 18, fontWeight: '900', color: '#60A5FA', marginTop: 10, textAlign: 'center' },
  cancelBtn: { marginTop: 15, padding: 10 },
  cancelBtnText: { color: '#EF4444', fontWeight: 'bold' },

  listContainer: { flex: 1, padding: 20 },
  sectionTitle: { fontSize: 16, fontWeight: 'bold', color: '#E2E8F0', marginBottom: 15 },
  
  taskCardMain: { backgroundColor: '#161F30', padding: 16, borderRadius: 12, marginBottom: 15, borderWidth: 1, borderColor: '#1F293D' },
  taskHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 5 },
  taskTitle: { fontSize: 18, fontWeight: '900', color: '#FFFFFF' },
  statusBadge: { backgroundColor: 'rgba(245, 158, 11, 0.2)', paddingHorizontal: 8, paddingVertical: 4, borderRadius: 6 },
  statusText: { fontSize: 10, fontWeight: 'bold', color: '#FBBF24' },
  taskSub: { fontSize: 13, color: '#9CA3AF' },

  taskCard: { flexDirection: 'row', alignItems: 'center', backgroundColor: '#161F30', padding: 15, borderRadius: 12, marginBottom: 10, borderWidth: 1, borderColor: '#1F293D' },
  taskCardComplete: { backgroundColor: '#111827', opacity: 0.6 },
  taskCardTitle: { fontSize: 15, fontWeight: 'bold', color: '#FFFFFF' },
  textMuted: { color: '#6B7280' },
  taskCardSub: { fontSize: 12, color: '#9CA3AF', marginTop: 2 },
  badge: { backgroundColor: '#1F293D', paddingHorizontal: 10, paddingVertical: 5, borderRadius: 20 },
  badgeText: { fontSize: 12, fontWeight: 'bold', color: '#00E676' },
  
  emptyText: { textAlign: 'center', color: '#9CA3AF', marginTop: 40, fontSize: 16 }
});
