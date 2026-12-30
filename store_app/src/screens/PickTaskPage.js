import React, { useEffect, useState, useCallback, useRef } from 'react';
import { View, Text, ScrollView, TouchableOpacity, ActivityIndicator, Alert, TextInput, Image, RefreshControl } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { api, getFullImageUrl, API_URL, getActiveStoreId } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { PackageSearch, ArrowLeft, CheckCircle2, Box, ScanLine, RefreshCcw } from 'lucide-react-native';
import UniversalScanner from '../components/UniversalScanner';
import { useToastStore } from '../store/useToastStore';
import { useFocusEffect } from '@react-navigation/native';
import { playScanBeep, playScanError } from '../utils/soundService';

export default function PickTaskPage({ navigation }) {
  const [tasks, setTasks] = useState([]);
  const [loading, setLoading] = useState(true);

  const [selectedTask, setSelectedTask] = useState(null);
  const selectedTaskRef = useRef(null);
  selectedTaskRef.current = selectedTask;
  const [pickedItems, setPickedItems] = useState({});
  const [pickedBins, setPickedBins] = useState({});
  const [fcItems, setFcItems] = useState({});
  const [completeLoading, setCompleteLoading] = useState(false);
  const [binBarcode, setBinBarcode] = useState('');
  const [stagingBinsList, setStagingBinsList] = useState([]);
  const [pickingQueue, setPickingQueue] = useState([]);
  const [showSummary, setShowSummary] = useState(false);
  const [scanValue, setScanValue] = useState('');
  const [isAdvancing, setIsAdvancing] = useState(false);

  useEffect(() => {
    let isMounted = true;
    api.operations.getStagingBins().then(bins => {
      const activeBins = Array.isArray(bins) ? bins.filter(b => b?.is_active !== false) : [];
      if (isMounted && activeBins.length > 0) {
        setStagingBinsList(activeBins);
        setBinBarcode(prev => prev || activeBins[0].barcode);
      }
    }).catch(() => { });
    return () => { isMounted = false; };
  }, []);

  const fetchTasks = async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const data = await api.operations.getPickTasks();
      const taskList = Array.isArray(data) ? data : (data?.results || []);
      const terminal = ['DELIVERED', 'COMPLETED', 'CANCELLED', 'RETURNED', 'FAILED'];
      let pending = taskList.filter(t => (t?.status === 'PENDING' || t?.status === 'PICKING') && !terminal.includes(t?.order?.status));
      const sorted = pending.sort((a, b) => (b?.id || 0) - (a?.id || 0));
      setTasks(prev => {
        if (
          prev.length === sorted.length &&
          prev.every((t, i) => t?.id === sorted[i]?.id && t?.status === sorted[i]?.status && t?.order?.order_id === sorted[i]?.order?.order_id)
        ) {
          return prev;
        }
        return sorted;
      });
    } catch (err) {
      if (!silent) {
        useToastStore.getState().showToast('Failed to load pick tasks. Please refresh.', 'error');
      }
    } finally {
      if (!silent) setLoading(false);
    }
  };

  const onRefresh = useCallback(() => {
    fetchTasks(false);
  }, []);

  useFocusEffect(
    useCallback(() => {
      fetchTasks(false);

      // Live Store Orders WebSocket (instant order chime + queue refresh) + fallback poll when WS is down
      let isMounted = true;
      let ws;
      let pingTimer;
      let reconnectTimer;
      let wsOpen = false;

      const connectStoreWs = () => {
        try {
          const token = useAuthStore.getState().token;
          const user = useAuthStore.getState().user;
          const stores = Array.isArray(user?.registered_stores_details) ? user.registered_stores_details : [];
          const activeStore = stores.find((s) => Number(s.id) === Number(user?.store));
          const storeId = getActiveStoreId() || user?.store || 1;
          if (!token || !isMounted || activeStore?.store_type === 'MEGA_STORE') return;
          const wsBase = (API_URL || 'https://exidash.feroxtimes.com/api')
            .replace(/\/api\/?$/, '')
            .replace(/^http:\/\//, 'ws://')
            .replace(/^https:\/\//, 'wss://')
            .replace(/\/+$/, '');
          ws = new WebSocket(`${wsBase}/ws/store_orders/?store_id=${storeId}&token=${encodeURIComponent(token)}`);
          ws.onopen = () => {
            wsOpen = true;
            clearInterval(pingTimer);
            pingTimer = setInterval(() => {
              if (ws.readyState === WebSocket.OPEN) {
                try { ws.send(JSON.stringify({ type: 'ping' })); } catch (_) { }
              }
            }, 20000);
          };
          ws.onmessage = (evt) => {
            try {
              const msg = JSON.parse(evt.data);
              if (msg.type === 'pong') return;
              if (msg.type === 'NEW_ORDER') {
                playScanBeep();
                useToastStore.getState().showToast(`New Order #${msg.order_code || msg.order_id} received!`, 'success');
              }
              if (!selectedTaskRef.current) fetchTasks(true);
            } catch (_) { }
          };
          ws.onclose = () => {
            wsOpen = false;
            clearInterval(pingTimer);
            if (isMounted) reconnectTimer = setTimeout(connectStoreWs, 5000);
          };
          ws.onerror = () => {
            wsOpen = false;
          };
        } catch (_) { }
      };
      connectStoreWs();

      const interval = setInterval(() => {
        if (!selectedTaskRef.current && !wsOpen) {
          fetchTasks(true);
        }
      }, 15000);

      return () => {
        isMounted = false;
        clearInterval(interval);
        clearInterval(pingTimer);
        clearTimeout(reconnectTimer);
        try { ws?.close(); } catch (_) { }
      };
    }, [])
  );

  useEffect(() => {
    if (selectedTask) {
      const defaults = {};
      const items = Array.isArray(selectedTask?.order?.items) ? selectedTask.order.items : [];
      items.forEach(item => {
        if (item?.id) {
          defaults[item.id] = 0;
        }
      });
      setPickedItems(defaults);
      setFcItems({});
      setPickingQueue(items.map((_, idx) => idx));
      setShowSummary(items.length === 0);
    }
  }, [selectedTask]);

  const handleNext = () => {
    if (isAdvancing) return; // Prevent manual click if already auto-advancing
    setPickingQueue(prev => {
      const newQ = prev.slice(1);
      if (newQ.length === 0) {
        setShowSummary(true);
      }
      return newQ;
    });
  };

  const handleSkip = () => {
    setPickingQueue(prev => {
      if (prev.length <= 1) return prev;
      const queue = [...prev];
      const current = queue.shift();
      queue.push(current);
      return queue;
    });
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

  const handleProductScan = (val) => {
    const code = (typeof val === 'string' ? val : scanValue).trim();
    if (!code) return;
    setScanValue('');
    const items = selectedTask?.order?.items || [];
    const currentIdx = pickingQueue[0];
    const item = items[currentIdx];

    const isMatch = (
      matchBarcodeOrSku(item?.product_sku, code) ||
      matchBarcodeOrSku(item?.product_barcode, code) ||
      matchBarcodeOrSku(item?.parent_sku, code) ||
      matchBarcodeOrSku(item?.parent_barcode, code)
    );

    if (isMatch) {
      playScanBeep();
      handlePick(item.id, item.quantity);
      const currentPicked = pickedItems[item.id] || 0;
      if (currentPicked + 1 >= item.quantity) {
        setIsAdvancing(true);
        setTimeout(() => {
          setPickingQueue(prev => {
            const newQ = prev.slice(1);
            if (newQ.length === 0) setShowSummary(true);
            return newQ;
          });
          setIsAdvancing(false);
        }, 500);
      }
    } else {
      playScanError();
      useToastStore.getState().showToast('The scanned SKU/code does not match this item.', 'error');
    }
  };

  const handleSummaryProductScan = (val) => {
    const code = (typeof val === 'string' ? val : scanValue).trim();
    if (!code) return;
    setScanValue('');
    const items = selectedTask?.order?.items || [];
    const item = items.find(i =>
      matchBarcodeOrSku(i?.product_sku, code) ||
      matchBarcodeOrSku(i?.product_barcode, code) ||
      matchBarcodeOrSku(i?.parent_sku, code) ||
      matchBarcodeOrSku(i?.parent_barcode, code)
    );

    if (item) {
      const picked = pickedItems[item.id] || 0;
      if (picked < item.quantity) {
        playScanBeep();
        handlePick(item.id, item.quantity);
        if (fcItems[item.id]) {
          setFcItems(prev => ({ ...prev, [item.id]: false }));
        }
        useToastStore.getState().showToast(`Added 1x ${item.product_name} to picked list.`, 'success');
      } else {
        useToastStore.getState().showToast('This item is already fully picked.', 'info');
      }
    } else {
      playScanError();
      useToastStore.getState().showToast('The scanned SKU/code does not match any item in this order.', 'error');
    }
  };

  const handlePick = (itemId, maxQty) => {
    setPickedItems(prev => {
      const current = prev[itemId] || 0;
      if (current < maxQty) return { ...prev, [itemId]: current + 1 };
      return prev;
    });
  };

  const handleUnpick = (itemId) => {
    setPickedItems(prev => {
      const current = prev[itemId] || 0;
      if (current > 0) return { ...prev, [itemId]: current - 1 };
      return prev;
    });
  };

  const handleCompleteTask = async (scannedBin = null) => {
    setCompleteLoading(true);
    try {
      const payload = Object.keys(pickedItems).map(id => ({
        item_id: parseInt(id),
        picked_qty: pickedItems[id],
        picked_from_bin: pickedBins[id] || null
      }));

      const candidateBin = scannedBin && typeof scannedBin === 'string' ? scannedBin : binBarcode;
      const finalBin = candidateBin || (stagingBinsList.length > 0 ? stagingBinsList[0].barcode : '');
      await api.operations.completePickTask(selectedTask.id, payload, finalBin);
      useToastStore.getState().showToast('Task Completed & Dispatched!', 'success');
      setSelectedTask(null);
      setPickedItems({});
      setBinBarcode(stagingBinsList.length > 0 ? stagingBinsList[0].barcode : '');
      fetchTasks();
    } catch (err) {
      useToastStore.getState().showToast('Error completing task: ' + (err.response?.data?.error || err.message), 'error');
    } finally {
      setCompleteLoading(false);
    }
  };

  if (selectedTask && !showSummary) {
    const items = Array.isArray(selectedTask?.order?.items) ? selectedTask.order.items : [];
    const currentIdx = pickingQueue[0];
    const item = items[currentIdx];

    if (!item) {
      // Fallback safety if queue is empty
      return (
        <SafeAreaView className="flex-1 bg-scanner-bg justify-center items-center p-6">
          <Text className="text-white text-lg font-bold mb-4">No items remaining in queue</Text>
          <TouchableOpacity onPress={() => setShowSummary(true)} className="px-6 py-3 bg-emerald-600 rounded-xl">
            <Text className="text-white font-bold">Review Summary</Text>
          </TouchableOpacity>
        </SafeAreaView>
      );
    }

    const picked = pickedItems[item.id] || 0;
    const isFullyPicked = picked === item.quantity;

    const locations = item.bin_location ? item.bin_location.split(', ') : ['UNASSIGNED'];
    const currentPickedBin = pickedBins[item.id] || locations[0];

    return (
      <SafeAreaView className="flex-1 bg-scanner-bg">
        <View className="bg-scanner-card border-b border-gray-800 p-4 flex-row items-center gap-3">
          <TouchableOpacity onPress={() => setSelectedTask(null)}>
            <ArrowLeft size={24} color="#FFF" />
          </TouchableOpacity>
          <View>
            <View className="flex-row items-center gap-2">
              <PackageSearch size={20} color="#34D399" />
              <Text className="text-emerald-400 font-bold text-xl">
                Item {items.length - pickingQueue.length + 1} of {items.length}
              </Text>
            </View>
            <Text className="text-gray-400 text-xs">Order #{selectedTask.order.order_id}</Text>
          </View>
        </View>

        <View className="flex-1 p-6 justify-center items-center">
          <View className="bg-gray-800 w-32 h-32 rounded-2xl justify-center items-center mb-6 shadow-lg border border-gray-700 overflow-hidden">
            {getFullImageUrl(item.product_image) ? (
              <Image source={{ uri: getFullImageUrl(item.product_image) }} className="w-full h-full" resizeMode="cover" fadeDuration={0} />
            ) : (
              <Box size={48} color="#9CA3AF" />
            )}
          </View>

          <Text className="text-white text-2xl font-bold text-center mb-1">{item.product_name}</Text>
          <Text className="text-gray-300 font-bold text-md mb-1">{item.variant_label || item.product_weight}</Text>
          <View className="mb-3 items-center flex-row justify-center gap-2">
            <Text className="text-xs font-mono text-emerald-400 bg-emerald-950/60 border border-emerald-500/30 px-2.5 py-0.5 rounded-full">
              SKU: {item.product_sku || item.product_barcode}
            </Text>
            {item.variant_label ? (
              <Text className="text-xs font-medium text-purple-300 bg-purple-950/60 border border-purple-500/30 px-2.5 py-0.5 rounded-full">
                {item.variant_label}
              </Text>
            ) : null}
          </View>

          <View className="mb-4 items-center">
            <Text className="text-gray-400 font-bold mb-2">Select Pick Location:</Text>
            <View className="flex-row flex-wrap justify-center gap-2">
              {locations.map(loc => (
                <TouchableOpacity
                  key={loc}
                  onPress={() => setPickedBins(p => ({ ...p, [item.id]: loc }))}
                  className={`px-4 py-2 rounded-full border ${currentPickedBin === loc ? 'bg-scanner-accent/20 border-scanner-accent' : 'bg-gray-800 border-gray-700'}`}
                >
                  <Text className={currentPickedBin === loc ? 'text-scanner-accent font-bold' : 'text-gray-400 font-bold'}>{loc}</Text>
                </TouchableOpacity>
              ))}
            </View>
          </View>

          <Text className="text-gray-400 text-lg mb-8">Ordered Qty: {item.quantity}</Text>

          <View className="flex-row items-center justify-center gap-6 mb-10 bg-scanner-card p-6 rounded-3xl border border-gray-800">
            <TouchableOpacity
              onPress={() => handleUnpick(item.id)}
              disabled={picked === 0}
              className={`w-16 h-16 rounded-full justify-center items-center ${picked === 0 ? 'bg-gray-800' : 'bg-gray-700'}`}
            >
              <Text className={`text-4xl font-bold ${picked === 0 ? 'text-gray-600' : 'text-white'}`}>-</Text>
            </TouchableOpacity>

            <View className="min-w-[60px] items-center">
              <Text className="text-emerald-400 font-mono text-5xl font-bold">{picked}</Text>
            </View>

            <TouchableOpacity
              onPress={() => handlePick(item.id, item.quantity)}
              disabled={isFullyPicked}
              className={`w-16 h-16 rounded-full justify-center items-center ${isFullyPicked ? 'bg-emerald-500/50' : 'bg-emerald-500'}`}
            >
              <Text className="text-white text-4xl font-bold">+</Text>
            </TouchableOpacity>
          </View>

          <View className="w-full px-6 mb-8">
            <UniversalScanner
              value={scanValue}
              onChangeText={setScanValue}
              onChange={(e) => setScanValue(e?.target?.value ?? e)}
              onSubmit={handleProductScan}
              placeholder="Scan item SKU or barcode to pick..."
              icon={ScanLine}
              autoFocus={true}
              id={`scan-${item.id}`}
            />
          </View>
        </View>

        <View className="p-4 bg-scanner-card border-t border-gray-800 flex-row gap-4">
          {pickingQueue.length > 1 && (
            <TouchableOpacity
              onPress={handleSkip}
              className="flex-1 py-4 rounded-xl items-center border border-gray-600 bg-gray-800"
            >
              <Text className="text-gray-300 font-bold text-lg">Skip for Now</Text>
            </TouchableOpacity>
          )}

          <TouchableOpacity
            onPress={handleNext}
            disabled={isAdvancing}
            className={`flex-[2] py-4 rounded-xl items-center ${isAdvancing ? 'bg-gray-600' : picked === 0 ? 'bg-red-500' : picked < item.quantity ? 'bg-orange-500' : 'bg-blue-600'}`}
          >
            <Text className="text-white font-bold text-lg">
              {picked === 0 ? 'Mark Missing & Next' : picked < item.quantity ? 'Confirm Partial & Next' : 'Confirm Full Pick'}
            </Text>
          </TouchableOpacity>
        </View>
      </SafeAreaView>
    );
  }

  if (selectedTask && showSummary) {
    const items = Array.isArray(selectedTask?.order?.items) ? selectedTask.order.items : [];
    const totalItemsToPick = items.reduce((sum, item) => sum + (Number(item?.quantity) || 0), 0);
    const totalPicked = Object.values(pickedItems).reduce((sum, qty) => sum + (Number(qty) || 0), 0);

    const hasPendingShortPicks = items.some(item => {
      if (!item) return false;
      const picked = pickedItems[item.id] || 0;
      return picked < (Number(item.quantity) || 0) && !fcItems[item.id];
    });

    return (
      <SafeAreaView className="flex-1 bg-scanner-bg">
        <View className="bg-scanner-card border-b border-gray-800 p-4 flex-row items-center gap-3">
          <TouchableOpacity onPress={() => setShowSummary(false) || setPickingQueue([0])}>
            <ArrowLeft size={24} color="#FFF" />
          </TouchableOpacity>
          <View>
            <View className="flex-row items-center gap-2">
              <CheckCircle2 size={20} color="#60A5FA" />
              <Text className="text-blue-400 font-bold text-xl">Summary & Dispatch</Text>
            </View>
            <Text className="text-gray-400 text-xs">{totalPicked}/{totalItemsToPick} Items Picked Total</Text>
          </View>
        </View>

        {hasPendingShortPicks ? (
          <View className="p-4 bg-scanner-card border-b border-gray-800">
            <UniversalScanner
              value={scanValue}
              onChangeText={setScanValue}
              onChange={(e) => setScanValue(e?.target?.value ?? e)}
              onSubmit={handleSummaryProductScan}
              placeholder="Scan missing item SKU or barcode..."
              icon={ScanLine}
              id="summary-scanner"
            />
          </View>
        ) : (
          <View className="p-4 bg-scanner-card border-b border-emerald-500/50 bg-emerald-900/20">
            <View className="flex-row items-center justify-center gap-2 mb-2">
              <CheckCircle2 size={18} color="#34D399" />
              <Text className="text-emerald-400 font-bold text-lg">Order Auto Packed!</Text>
            </View>
            <UniversalScanner
              value={binBarcode}
              onChangeText={setBinBarcode}
              onChange={(e) => setBinBarcode(e?.target?.value ?? e)}
              onSubmit={(val) => {
                const code = (typeof val === 'string' ? val : binBarcode).trim();
                if (!code) return;
                setBinBarcode(code);
                handleCompleteTask(code);
              }}
              placeholder="Scan Stage Bin to Complete..."
              icon={Box}
              id="stage-scanner"
            />
          </View>
        )}

        <ScrollView className="flex-1 p-4">
          <Text className="text-gray-400 text-xs font-bold mb-3 tracking-widest uppercase">Pick Summary</Text>
          {items.filter(Boolean).map(item => {
            const picked = pickedItems[item.id] || 0;
            const isShort = picked < item.quantity;
            const isFC = fcItems[item.id];

            return (
              <View key={item.id} className={`bg-scanner-card border p-4 rounded-xl mb-3 ${isShort ? (isFC ? 'border-red-500/50 bg-red-500/10' : 'border-orange-500/50 bg-orange-500/10') : 'border-emerald-500/30'}`}>
                <View className="flex-row justify-between items-start mb-2">
                  <View className="flex-1 mr-4">
                    <Text className="text-white font-bold text-sm mb-1">{item.product_name}</Text>
                    {isShort ? (
                      <Text className={`${isFC ? 'text-red-400' : 'text-orange-400'} text-xs font-bold`}>
                        {isFC ? `Force Cancelled: ${item.quantity - picked} missing` : `Missing: ${item.quantity - picked} (Action Required)`}
                      </Text>
                    ) : (
                      <Text className="text-emerald-400 text-xs font-bold">Fully Picked</Text>
                    )}
                  </View>
                  <View className="items-center bg-gray-900 px-3 py-2 rounded-lg">
                    <Text className="text-white font-mono font-bold text-lg">{picked} <Text className="text-gray-500 text-sm">/ {item.quantity}</Text></Text>
                  </View>
                </View>

                {isShort && !isFC && (
                  <View className="flex-row justify-end mt-2">
                    <TouchableOpacity
                      onPress={() => setFcItems(prev => ({ ...prev, [item.id]: true }))}
                      className="bg-red-500 px-4 py-2 rounded-lg flex-row items-center"
                    >
                      <Text className="text-white font-bold text-xs uppercase tracking-wider">FC (Force Cancel Missing)</Text>
                    </TouchableOpacity>
                  </View>
                )}
              </View>
            );
          })}
        </ScrollView>

        <View className="p-4 bg-scanner-card border-t border-gray-800">
          {!hasPendingShortPicks && (
            <View className="mb-4">
              {stagingBinsList.length > 0 && (
                <View className="mb-2">
                  <Text className="text-xs text-gray-400 font-bold mb-1.5">Select Staging Bin:</Text>
                  <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={{ gap: 8 }}>
                    {stagingBinsList.map(sb => {
                      const isSelected = (binBarcode || '').toUpperCase() === sb.barcode.toUpperCase();
                      return (
                        <TouchableOpacity
                          key={sb.id || sb.barcode}
                          onPress={() => setBinBarcode(sb.barcode)}
                          className={`px-3 py-1.5 rounded-lg border flex-row items-center gap-1.5 ${isSelected ? 'bg-emerald-500/20 border-emerald-500' : 'bg-gray-800 border-gray-700'}`}
                        >
                          <Box size={14} color={isSelected ? '#10B981' : '#9CA3AF'} />
                          <Text className={`text-xs font-mono font-bold ${isSelected ? 'text-emerald-400' : 'text-gray-300'}`}>
                            {sb.barcode}
                          </Text>
                        </TouchableOpacity>
                      );
                    })}
                  </ScrollView>
                </View>
              )}
              <Text className="text-xs text-green-200 font-bold ml-1 mb-1 block">Manual Staging Bin Entry (Or Scanner)</Text>
              <View className="bg-gray-900 rounded-xl px-4 py-3 border border-gray-700">
                <TextInput
                  value={binBarcode}
                  onChangeText={setBinBarcode}
                  placeholder={stagingBinsList.length > 0 ? `e.g. ${stagingBinsList[0].barcode}` : "e.g. BRS-STG_1"}
                  placeholderTextColor="#666"
                  className="text-white text-base font-mono"
                />
              </View>
            </View>
          )}
          <TouchableOpacity
            onPress={() => handleCompleteTask(binBarcode)}
            disabled={completeLoading || hasPendingShortPicks}
            className={`p-4 rounded-xl items-center flex-row justify-center ${completeLoading || hasPendingShortPicks ? 'bg-gray-700' : 'bg-emerald-500'}`}
          >
            {completeLoading ? <ActivityIndicator color="#FFF" /> : <Text className="text-white font-bold text-lg">{hasPendingShortPicks ? 'Resolve Missing Items' : 'Complete Flow'}</Text>}
          </TouchableOpacity>
        </View>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView className="flex-1 bg-scanner-bg">
      <View className="bg-scanner-card border-b border-gray-800 p-4 flex-row items-center justify-between">
        <View className="flex-row items-center">
          <PackageSearch size={24} color="#00E676" className="mr-3" />
          <View>
            <Text className="text-emerald-400 font-bold text-xl">Pending Picks</Text>
            <Text className="text-gray-400 text-xs">{tasks.length} tasks waiting</Text>
          </View>
        </View>
        <TouchableOpacity onPress={() => fetchTasks(false)} className="p-2 bg-gray-800 rounded-full" disabled={loading}>
          <RefreshCcw size={20} color={loading ? "#666" : "#00E676"} />
        </TouchableOpacity>
      </View>

      <ScrollView
        className="flex-1 p-4"
        refreshControl={
          <RefreshControl refreshing={loading} onRefresh={onRefresh} tintColor="#00E676" />
        }
      >
        {loading && tasks.length === 0 ? (
          <View className="py-10"><ActivityIndicator size="large" color="#00E676" /></View>
        ) : tasks.length === 0 ? (
          <View className="py-10 border border-gray-800 border-dashed rounded-xl items-center justify-center">
            <Text className="text-gray-500 font-bold">No pending pick tasks! Great job!</Text>
          </View>
        ) : (
          tasks.map(task => (
            <View key={task.id} className="bg-scanner-card border border-gray-800 p-4 rounded-xl flex-row justify-between items-center mb-3">
              <View>
                <Text className="font-bold text-white text-lg mb-1">Order #{task.order.order_id}</Text>
                <Text className="text-sm text-gray-400">{task.order.items?.length || 0} unique items</Text>
              </View>
              <TouchableOpacity
                onPress={() => {
                  const sortedTask = {
                    ...task,
                    order: {
                      ...task.order,
                      items: [...(task.order.items || [])].sort((a, b) => (a.bin_location || '').localeCompare(b.bin_location || ''))
                    }
                  };
                  setSelectedTask(sortedTask);
                }}
                className="bg-emerald-500/20 px-4 py-2 rounded-lg"
              >
                <Text className="text-emerald-400 font-bold">Start Pick</Text>
              </TouchableOpacity>
            </View>
          ))
        )}
      </ScrollView>
    </SafeAreaView>
  );
}
