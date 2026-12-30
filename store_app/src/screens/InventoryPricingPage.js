import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { View, Text, TouchableOpacity, ScrollView, FlatList, TextInput, ActivityIndicator, Alert, Modal, Switch, Image } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect, useNavigation } from '@react-navigation/native';
import { Package, Search, Barcode, Box, AlertTriangle, XCircle, ThumbsDown, HelpCircle, RefreshCcw, Save, X, Layers, RotateCcw } from 'lucide-react-native';
import { api, getFullImageUrl } from '../api/client';
import UniversalScanner from '../components/UniversalScanner';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import { formatDateToIndian } from '../components/InlineDatePicker';
import { playScanBeep, playScanError } from '../utils/soundService';

export default function InventoryPricingPage({ navigation: propNavigation }) {
  let hookNav = null;
  try {
    hookNav = useNavigation();
  } catch (e) {
    // NavigationContext graceful fallback
  }
  const navigation = propNavigation || hookNav;
  const user = useAuthStore((s) => s.user);
  const activeStoreObj = Array.isArray(user?.registered_stores_details)
    ? user.registered_stores_details.find((s) => Number(s.id) === Number(user?.store))
    : null;
  const isGlobalAdminUser = user?.role === 'ADMIN' || user?.role === 'CEO' || user?.is_superuser;
  const isMegaStore = activeStoreObj?.store_type === 'MEGA_STORE';
  const isSuperStore = activeStoreObj?.store_type === 'SUPER_STORE' || activeStoreObj?.store_type === 'RETAIL_STORE';
  const hasMegaHub = Boolean(user?.system_has_mega_store ?? (Array.isArray(user?.registered_stores_details) && user.registered_stores_details.some((s) => s.store_type === 'MEGA_STORE')));
  const isDarkPriceLocked = !isGlobalAdminUser && hasMegaHub && (activeStoreObj?.store_type || 'DARK_STORE') !== 'MEGA_STORE';
  const [activeTab, setActiveTab] = useState('SKU'); // 'SKU', 'BIN', 'CYCLE'
  
  // Shared
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState([]); // Master pricing list for SKU tab
  
  // SKU Tab State
  const [skuBarcode, setSkuBarcode] = useState('');
  const [selectedSku, setSelectedSku] = useState(null);
  const [skuSearchQuery, setSkuSearchQuery] = useState('');
  
  // Manage Pricing Modal State
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [formData, setFormData] = useState({ price: '', discount: '', is_active: true });
  const [saveLoading, setSaveLoading] = useState(false);

  // Bin Tab State
  const [binBarcode, setBinBarcode] = useState('');
  const [binItems, setBinItems] = useState([]);

  // Cycle Count Tab State
  const [cycleBarcode, setCycleBarcode] = useState('');
  const [cycleItem, setCycleItem] = useState(null);
  const [selectedBinId, setSelectedBinId] = useState(null);
  const [adjustQty, setAdjustQty] = useState('');
  const [adjustAction, setAdjustAction] = useState('CYCLE_COUNT_EXACT');
  const [adjustBin, setAdjustBin] = useState('');

  // Move Modal State
  const [moveModalVisible, setMoveModalVisible] = useState(false);
  const [itemToMove, setItemToMove] = useState(null);
  const [moveQty, setMoveQty] = useState('');
  const [targetBin, setTargetBin] = useState('');

  const searchAbortRef = useRef(null);
  const searchQueryRef = useRef(skuSearchQuery);
  searchQueryRef.current = skuSearchQuery;
  const isFirstSearchMountRef = useRef(true);

  const loadData = useCallback(async (search = '') => {
    if (searchAbortRef.current) {
      try { searchAbortRef.current.abort(); } catch (_) {}
    }
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    searchAbortRef.current = controller;
    try {
      const params = { limit: 30, signal: controller?.signal };
      if (search && search.trim()) {
        params.search = search.trim();
      }
      const data = await api.pricing.getPricing(null, null, params);
      setItems(Array.isArray(data) ? data : (data?.results || []));
    } catch (err) {
      if (err?.name === 'CanceledError' || err?.name === 'AbortError' || err?.code === 'ERR_CANCELED') {
        return;
      }
      useToastStore.getState().showToast('Failed to load pricing data. Please check your connection.', 'error');
    }
  }, []);

  useFocusEffect(
    useCallback(() => {
      loadData(searchQueryRef.current);
      return () => {
        if (searchAbortRef.current) {
          try { searchAbortRef.current.abort(); } catch (_) {}
        }
      };
    }, [loadData])
  );

  useEffect(() => {
    if (isFirstSearchMountRef.current) {
      isFirstSearchMountRef.current = false;
      return;
    }
    const timer = setTimeout(() => {
      loadData(skuSearchQuery);
    }, 300);
    return () => clearTimeout(timer);
  }, [skuSearchQuery, loadData]);

  const handleOpenSkuModal = (item) => {
    if (!item) return;
    const merged = {
      ...item,
      product_image: item.product_image || item.image,
      product_weight: item.product_weight || item.weight,
      bins: item.bins || [],
      batches: item.batches || []
    };
    setSelectedSku(merged);
    setFormData({
      price: String(item.price || item.product_mrp || ''),
      discount: item.discount || '',
      is_active: item.is_active ?? true
    });
    setIsModalOpen(true);
  };

  // SKU TAB LOGIC
  const handleSkuSearch = async (scannedBarcode) => {
    const raw = typeof scannedBarcode === 'string' ? scannedBarcode : skuBarcode;
    const code = (typeof raw === 'string' ? raw : '').trim();
    if (!code) return;
    
    setLoading(true);
    try {
      let invData = null;
      try {
        invData = await api.inventory.checkBarcode(code);
      } catch (_) {}
      
      const safeItems = Array.isArray(items) ? items : (items?.results || []);
      const lowerCode = code.toLowerCase().trim();
      let found = safeItems.find(i => 
        (i?.product_sku && i.product_sku.toLowerCase() === lowerCode) ||
        (i?.product_barcode && i.product_barcode.toLowerCase() === lowerCode)
      );
      if (!found) {
        found = safeItems.find(i => 
          (i?.product_sku && i.product_sku.toLowerCase().includes(lowerCode)) ||
          (i?.product_barcode && i.product_barcode.toLowerCase().includes(lowerCode)) ||
          (i?.product_name && i.product_name.toLowerCase().includes(lowerCode)) ||
          (i?.brand_name && i.brand_name.toLowerCase().includes(lowerCode))
        );
      }
      if (!found) {
        try {
          const remotePricing = await api.pricing.getPricing(code);
          const rList = Array.isArray(remotePricing) ? remotePricing : (remotePricing?.results || []);
          if (rList.length > 0) {
            found = rList[0];
          }
        } catch (_) {}
      }

      // If still not found in store pricing, look up product in Master Catalog
      if (!found) {
        try {
          let catalogProd = null;
          try {
            catalogProd = await api.catalog.getAdminProductByBarcode(code);
          } catch {}
          if (!catalogProd) {
            try {
              catalogProd = await api.catalog.scanProduct(code);
            } catch {}
          }
          if (catalogProd && catalogProd.is_pos_item) {
            playScanBeep();
            useToastStore.getState().showToast(
              `POS Counter Item "${catalogProd.name}": Manage price & stock in POS Quick Catalog or Inbound.`,
              'info'
            );
            setLoading(false);
            return;
          }
          if (catalogProd && catalogProd.id) {
            found = {
              id: null,
              product: catalogProd.id,
              product_name: catalogProd.name,
              product_barcode: catalogProd.barcode,
              product_sku: catalogProd.sku || catalogProd.barcode,
              product_mrp: catalogProd.mrp,
              price: catalogProd.mrp,
              discount: '',
              is_active: catalogProd.sku_status === 'LIVE' ? (catalogProd.is_active ?? false) : false,
              sku_status: catalogProd.sku_status,
              batches: []
            };
          }
        } catch (_) {}
      }

      if (found) {
        // Merge inventory details with pricing details
        const merged = {
          ...found,
          product_image: invData?.product?.image || found.product_image || found.image,
          product_weight: invData?.product?.weight || found.product_weight || found.weight,
          bins: invData?.bins || (invData?.bin_barcode ? [{ bin_barcode: invData.bin_barcode, on_hand: invData.on_hand }] : []),
          batches: invData?.batches || found.batches || []
        };
        
        playScanBeep();
        setSelectedSku(merged);
        setFormData({
          price: String(found.price || found.product_mrp || ''),
          discount: found.discount || '',
          is_active: found.is_active ?? true
        });
        setIsModalOpen(true);
      } else {
        playScanError();
        Alert.alert(
          'Item Not Registered',
          isSuperStore
            ? `Barcode "${code}" was not found.\n\nFor counter / loose POS items, register quickly in POS Items.`
            : `Barcode "${code}" was not found in Online Catalog. Online SKUs are added from Admin Web.`,
          [
            { text: 'Close', style: 'cancel' },
            (navigation && isSuperStore) ? {
              text: 'Add POS Item',
              onPress: () => navigation.navigate('PosQuickCatalog', { prefillBarcode: code })
            } : null
          ].filter(Boolean)
        );
        useToastStore.getState().showToast(`Barcode "${code}" not found — add via POS Items or Admin Web.`, "error");
      }
    } catch (err) {
      useToastStore.getState().showToast("Failed to search SKU.", "error");
    } finally {
      setLoading(false);
    }
  };

  const handlePriceChange = (name, value, mrp) => {
    let updated = { ...formData, [name]: value };
    if (name === 'price' && mrp > 0) {
      const p = parseFloat(value);
      if (!isNaN(p)) {
        if (p > mrp) {
          useToastStore.getState().showToast(`Selling price cannot exceed MRP (₹${mrp})`, "error");
        } else {
          const off = ((mrp - p) / mrp) * 100;
          updated.discount = off > 0 ? `${Math.round(off)}% OFF` : '';
        }
      }
    }
    if (name === 'discount' && mrp > 0) {
      const numMatch = value.match(/\d+/);
      if (numMatch) {
        const offNum = parseFloat(numMatch[0]);
        if (!isNaN(offNum) && offNum >= 0 && offNum <= 100) {
          updated.price = (mrp - (mrp * (offNum / 100))).toFixed(2);
        }
      }
    }
    setFormData(updated);
  };

  const handleClearSku = () => {
    setIsModalOpen(false);
    setSelectedSku(null);
    setSkuBarcode('');
    setFormData({ price: '', discount: '', is_active: true });
  };

  const handleClearBin = () => {
    setBinBarcode('');
    setBinItems([]);
    useToastStore.getState().showToast('Bin cleared. Ready to scan next bin.', 'info');
  };

  const handleClearCycle = () => {
    setCycleBarcode('');
    setCycleItem(null);
    setSelectedBinId(null);
    setAdjustBin('');
    setAdjustQty('');
    useToastStore.getState().showToast('Item cleared. Ready for next scan.', 'info');
  };

  const saveSkuPricing = async () => {
    const p = parseFloat(formData.price) || 0;
    const mrp = parseFloat(selectedSku?.product_mrp) || 0;
    if (!isDarkPriceLocked) {
      if (mrp > 0 && p > mrp) {
        useToastStore.getState().showToast(`Selling price cannot exceed MRP (₹${mrp})`, "error");
        return;
      }
      if (p <= 0) {
        useToastStore.getState().showToast("Selling price must be greater than ₹0", "error");
        return;
      }
    }
    setSaveLoading(true);
    try {
      const payload = isDarkPriceLocked ? { is_active: formData.is_active } : formData;
      if (selectedSku?.id) {
        await api.pricing.updatePricing(selectedSku.id, payload);
      } else if (!isDarkPriceLocked) {
        await api.pricing.createPricing({ product: selectedSku?.product, ...payload });
      } else {
        useToastStore.getState().showToast("Store selling price must be initialized from Mega Store / Admin first.", "error");
        setSaveLoading(false);
        return;
      }
      useToastStore.getState().showToast("Updated! Ready for next SKU.", 'success');
      handleClearSku();
      loadData(skuSearchQuery);
    } catch (err) {
      const errMsg = err.response?.data?.error || err.response?.data?.price?.[0] || err.response?.data?.detail || err.message || "Failed to update pricing.";
      useToastStore.getState().showToast(errMsg, "error");
    } finally {
      setSaveLoading(false);
    }
  };

  // BIN TAB LOGIC
  const handleBinSearch = async (scannedBarcode) => {
    const code = typeof scannedBarcode === 'string' ? scannedBarcode : binBarcode;
    if (!code) return;
    setLoading(true);
    try {
      const res = await api.inventory.checkBin(code);
      playScanBeep();
      setBinItems(res.items || []);
      if (res.items.length === 0) useToastStore.getState().showToast("Bin is empty.", "info");
    } catch (err) {
      playScanError();
      const serverMsg = err.response?.data?.error || err.response?.data?.detail;
      Alert.alert(
        'Bin Not Found',
        `Bin barcode "${code}" does not exist in the warehouse system.\n\nPlease scan a valid warehouse shelf bin barcode.`,
        [{ text: 'OK', style: 'cancel' }]
      );
      useToastStore.getState().showToast(serverMsg || `Bin "${code}" was not found.`, "error");
      setBinItems([]);
    } finally {
      setLoading(false);
    }
  };

  // CYCLE COUNT LOGIC
  const handleCycleSearch = async (scannedBarcode) => {
    const code = typeof scannedBarcode === 'string' ? scannedBarcode : cycleBarcode;
    if (!code) return;
    setLoading(true);
    try {
      const res = await api.inventory.checkBarcode(code);
      playScanBeep();
      setCycleItem(res);
      if (res.bins && res.bins.length >= 1) {
        setSelectedBinId(res.bins[0].id);
        setAdjustBin(res.bins[0].bin_barcode === 'UNASSIGNED' ? '' : (res.bins[0].bin_barcode || ''));
      } else {
        setSelectedBinId(null);
        setAdjustBin('');
      }
      setAdjustQty('');
    } catch (err) {
      playScanError();
      const serverMsg = err.response?.data?.error || err.response?.data?.detail;
      Alert.alert(
        'Product Not Inbound',
        serverMsg || `No inventory found for barcode "${code}" in this store.\n\nPlease receive stock in the "Inbound" tab first with a Shelf Bin.`,
        [{ text: 'OK', style: 'cancel' }]
      );
      useToastStore.getState().showToast(serverMsg || `Barcode "${code}" was not found in inventory.`, "error");
      setCycleItem(null);
    } finally {
      setLoading(false);
    }
  };

  const performMove = async (scannedBarcode) => {
    const code = typeof scannedBarcode === 'string' ? scannedBarcode : targetBin;
    const qty = parseFloat(moveQty);
    if (isNaN(qty) || qty <= 0 || qty > (itemToMove?.on_hand || 0)) {
      useToastStore.getState().showToast("Please enter a valid quantity up to " + itemToMove?.on_hand, "error");
      return;
    }
    if (!code) {
      useToastStore.getState().showToast("Please enter the target bin.", "error");
      return;
    }
    setLoading(true);
    try {
      await api.inventory.adjustStock(itemToMove.id, { action: 'MOVE_BIN', quantity: qty, bin_barcode: code });
      useToastStore.getState().showToast("Item successfully moved to " + code, "success");
      setMoveModalVisible(false);
      handleBinSearch(); // Refresh bin items
    } catch (err) {
      useToastStore.getState().showToast(err.response?.data?.error || "Failed to move item.", "error");
    } finally {
      setLoading(false);
    }
  };

  const performAdjustment = async (actionCode) => {
    const qty = parseFloat(adjustQty);
    if (isNaN(qty) || qty < 0 || (qty === 0 && actionCode !== 'CYCLE_COUNT_EXACT')) {
      useToastStore.getState().showToast("Please enter a valid quantity.", "error");
      return;
    }
    if (!selectedBinId) {
      useToastStore.getState().showToast("Please select a bin first.", "error");
      return;
    }

    const currentBin = cycleItem?.bins?.find(b => b.id === selectedBinId);
    const currentOnHand = Number(currentBin?.on_hand ?? cycleItem?.on_hand ?? 0);
    const variance = qty - currentOnHand;

    if (actionCode === 'DAMAGE' && qty > currentOnHand) {
      useToastStore.getState().showToast(`Cannot mark more than ${currentOnHand} damaged units.`, "error");
      return;
    }

    const executeAdjustment = async () => {
      setLoading(true);
      try {
        const payload = { action: actionCode, quantity: qty };
        if (adjustBin && adjustBin.trim()) {
          payload.bin_barcode = adjustBin.trim();
        }
        await api.inventory.adjustStock(selectedBinId, payload);
        useToastStore.getState().showToast("Stock adjustment successful! Ready for next item.", "success");
        handleClearCycle();
      } catch (err) {
        useToastStore.getState().showToast(err.response?.data?.error || "Failed to adjust stock.", "error");
      } finally {
        setLoading(false);
      }
    };

    if (actionCode === 'CYCLE_COUNT_EXACT' && variance !== 0) {
      Alert.alert(
        "Confirm Stock Adjustment",
        `System Expected: ${currentOnHand}\nPhysical Counted: ${qty}\nDiscrepancy: ${variance > 0 ? '+' : ''}${variance}\n\nDo you want to confirm this adjustment?`,
        [
          { text: "Review", style: "cancel" },
          { text: "Confirm", style: "destructive", onPress: executeAdjustment }
        ]
      );
    } else {
      executeAdjustment();
    }
  };

  const safeItems = Array.isArray(items) ? items : (items?.results || []);

  const filteredSkuItems = useMemo(() => {
    if (!skuSearchQuery.trim()) return safeItems;
    const q = skuSearchQuery.trim().toLowerCase();
    return safeItems.filter(item => {
      const matchName = item?.product_name && item.product_name.toLowerCase().includes(q);
      const matchBarcode = item?.product_barcode && item.product_barcode.toLowerCase().includes(q);
      const matchSku = item?.product_sku && item.product_sku.toLowerCase().includes(q);
      const matchBrand = item?.brand_name && item.brand_name.toLowerCase().includes(q);
      return matchName || matchBarcode || matchSku || matchBrand;
    });
  }, [safeItems, skuSearchQuery]);

  const renderSkuItem = ({ item, index }) => {
    const qty = Number(item?.on_hand ?? 0);
    const isOos = qty <= 0;
    const isLow = qty > 0 && qty < 10;
    return (
      <TouchableOpacity
        key={item.id || index}
        onPress={() => handleOpenSkuModal(item)}
        activeOpacity={0.75}
        className={`bg-scanner-card p-3 rounded-xl border mb-2 flex-row items-center justify-between ${
          isOos ? 'border-red-900/60 bg-red-950/15' : 
          isLow ? 'border-amber-900/50 bg-amber-950/15' : 
          'border-gray-800'
        }`}
      >
        <View className="flex-row items-center flex-1 mr-2">
          <View className="w-12 h-12 rounded-lg bg-gray-800 border border-gray-700 mr-2.5 overflow-hidden justify-center items-center">
            {getFullImageUrl(item.product_image) ? (
              <Image source={{ uri: getFullImageUrl(item.product_image) }} className="w-full h-full" resizeMode="cover" fadeDuration={0} />
            ) : (
              <Box size={20} color="#9CA3AF" />
            )}
          </View>
          <View className="flex-1">
            <Text className="text-white font-bold text-xs mb-0.5" numberOfLines={1}>{item.product_name}</Text>
            <Text className="text-gray-400 font-medium text-[11px] mb-1">
              {item.product_weight ? `${item.product_weight} • ` : ''}SKU: {item.product_sku || item.product_barcode}
            </Text>
            <View className="flex-row items-center gap-2">
              <Text className="text-purple-400 font-bold text-xs font-mono">₹{item.price || item.product_mrp}</Text>
              {item.product_mrp && Number(item.product_mrp) > Number(item.price) && (
                <Text className="text-gray-500 line-through text-[10px] font-mono">₹{item.product_mrp}</Text>
              )}
              {item.discount ? (
                <Text className="text-emerald-400 text-[9px] font-bold bg-emerald-950 px-1 py-0.2 rounded border border-emerald-800">{item.discount}</Text>
              ) : null}
            </View>
          </View>
        </View>

        {/* Stock Status Badge */}
        <View className="items-end">
          {isOos ? (
            <View className="px-2 py-0.5 rounded bg-red-500/20 border border-red-500/70 flex-row items-center">
              <AlertTriangle size={10} color="#EF4444" className="mr-1" />
              <Text className="text-red-400 font-black text-[10px] uppercase">OUT OF STOCK</Text>
            </View>
          ) : isLow ? (
            <View className="px-2 py-0.5 rounded bg-amber-500/20 border border-amber-500/60">
              <Text className="text-amber-400 font-bold text-[10px] uppercase">LOW: {qty} LEFT</Text>
            </View>
          ) : (
            <View className="px-2 py-0.5 rounded bg-emerald-500/20 border border-emerald-500/60">
              <Text className="text-emerald-400 font-bold text-[10px] uppercase">IN STOCK: {qty}</Text>
            </View>
          )}
          <Text className="text-[9px] text-gray-500 mt-1 font-semibold">Tap to edit price</Text>
        </View>
      </TouchableOpacity>
    );
  };

  return (
    <SafeAreaView className="flex-1 bg-scanner-bg">
      
      {/* Header & Nested Tabs */}
      <View className="bg-scanner-card border-b border-gray-800 pt-5 pb-3 px-4">
        <View className="flex-row items-center justify-between mb-3.5">
          <View className="flex-row items-center gap-2.5">
            <View className="w-10 h-10 rounded-xl bg-purple-500/10 border border-purple-500/30 items-center justify-center">
              <Package size={22} color="#A855F7" />
            </View>
            <View>
              <Text className="text-white font-black text-lg tracking-tight">
                {isMegaStore ? 'Hub Inventory & Bins' : 'Inventory & Pricing'}
              </Text>
              <Text className="text-gray-400 text-[11px] font-medium">
                {isMegaStore ? 'Mega Hub batches, shelf bins & cycle counts' : 'Scan barcodes, audit bins & cycle counts'}
              </Text>
            </View>
          </View>
          {activeTab === 'CYCLE' && (
            <TouchableOpacity 
              onPress={() => setActiveTab('BIN')}
              className="px-2.5 py-1.5 rounded-lg bg-gray-800 border border-gray-700 flex-row items-center gap-1"
            >
              <RotateCcw size={12} color="#A855F7" />
              <Text className="text-purple-400 text-xs font-bold">To Bins</Text>
            </TouchableOpacity>
          )}
        </View>

        {/* Nested Segmented Tabs: 1 for SKU, 1 for Shelf Bins */}
        <View className="flex-row bg-[#101522] p-1 rounded-xl border border-gray-800">
          <TouchableOpacity 
            onPress={() => setActiveTab('SKU')}
            activeOpacity={0.8}
            className={`flex-1 py-2 rounded-lg flex-row items-center justify-center gap-1.5 ${activeTab === 'SKU' ? 'bg-purple-600 shadow-sm' : ''}`}
          >
            <Barcode size={15} color={activeTab === 'SKU' ? '#FFFFFF' : '#9CA3AF'} />
            <Text className={`font-bold text-xs ${activeTab === 'SKU' ? 'text-white' : 'text-gray-400'}`}>
              {isMegaStore ? 'Hub SKUs & Batches' : 'SKU & Pricing'}
            </Text>
          </TouchableOpacity>

          <TouchableOpacity 
            onPress={() => setActiveTab('BIN')}
            activeOpacity={0.8}
            className={`flex-1 py-2 rounded-lg flex-row items-center justify-center gap-1.5 ${activeTab === 'BIN' ? 'bg-purple-600 shadow-sm' : ''}`}
          >
            <Box size={15} color={activeTab === 'BIN' ? '#FFFFFF' : '#9CA3AF'} />
            <Text className={`font-bold text-xs ${activeTab === 'BIN' ? 'text-white' : 'text-gray-400'}`}>
              Shelf Bins & Count
            </Text>
          </TouchableOpacity>
        </View>
      </View>

      {/* SKU TAB: Virtualized FlatList (High Performance) */}
      {activeTab === 'SKU' && (
        <FlatList
          data={filteredSkuItems}
          keyExtractor={(item, idx) => String(item.id || idx)}
          renderItem={renderSkuItem}
          initialNumToRender={8}
          maxToRenderPerBatch={8}
          windowSize={5}
          removeClippedSubviews={true}
          contentContainerStyle={{ padding: 16, paddingBottom: 80 }}
          keyboardShouldPersistTaps="handled"
          ListHeaderComponent={
            <View>
              <View className="bg-scanner-card p-4 rounded-xl border border-gray-800 mb-3">
                <UniversalScanner 
                  value={skuBarcode} 
                  onChangeText={setSkuBarcode}
                  onChange={e => setSkuBarcode(e?.target?.value ?? e)} 
                  onSubmit={code => handleSkuSearch(code)} 
                  placeholder="Scan Item SKU or Barcode..." 
                  icon={Barcode} 
                />
                <TouchableOpacity onPress={() => handleSkuSearch(skuBarcode)} disabled={loading} className="mt-3 bg-purple-600 p-3.5 rounded-xl items-center active:opacity-80">
                  {loading ? <ActivityIndicator color="#FFF" /> : <Text className="text-white font-bold text-sm">Scan / Search Barcode</Text>}
                </TouchableOpacity>
              </View>

              {/* In-List Text Search Filter */}
              <View className="bg-scanner-card border border-gray-800 rounded-xl px-3 py-2 flex-row items-center mb-3">
                <Search size={15} color="#9CA3AF" className="mr-2" />
                <TextInput
                  value={skuSearchQuery}
                  onChangeText={setSkuSearchQuery}
                  onSubmitEditing={() => loadData(skuSearchQuery)}
                  placeholder="Search catalog by name, brand, barcode, SKU..."
                  placeholderTextColor="#666"
                  className="flex-1 text-white text-xs font-semibold py-0.5"
                  returnKeyType="search"
                />
                {skuSearchQuery ? (
                  <TouchableOpacity onPress={() => { setSkuSearchQuery(''); loadData(''); }} className="p-1">
                    <X size={14} color="#9CA3AF" />
                  </TouchableOpacity>
                ) : null}
              </View>

              {/* Header info */}
              <View className="flex-row justify-between items-center mb-2 px-1">
                <Text className="text-gray-400 text-xs font-bold uppercase tracking-wider">
                  Store Products ({filteredSkuItems.length})
                </Text>
              </View>
            </View>
          }
          ListEmptyComponent={
            <View className="bg-gray-900/50 p-6 rounded-xl border border-gray-800 border-dashed items-center justify-center my-2">
              <Package size={32} color="#666" className="mb-2" />
              <Text className="text-gray-400 font-bold text-xs text-center">No products found matching current filter.</Text>
              <Text className="text-gray-600 text-[11px] text-center mt-1">Try switching stock tabs or clear search.</Text>
            </View>
          }
        />
      )}

      {/* BIN & CYCLE TABS: Standard ScrollView */}
      {activeTab !== 'SKU' && (
        <ScrollView className="flex-1 p-4" keyboardShouldPersistTaps="handled" contentContainerStyle={{ paddingBottom: 60 }}>

        {/* BIN TAB */}
        {activeTab === 'BIN' && (
          <View>
            <View className="bg-scanner-card p-4 rounded-xl border border-gray-800 mb-4">
              <UniversalScanner 
                value={binBarcode} 
                onChangeText={setBinBarcode}
                onChange={e => setBinBarcode(e?.target?.value ?? e)} 
                onSubmit={code => handleBinSearch(code)} 
                placeholder="Scan Bin (e.g. SHELF-A1)" 
                icon={Box} 
              />
              <TouchableOpacity onPress={() => handleBinSearch(binBarcode)} disabled={loading} className="mt-3 bg-blue-600 p-4 rounded-xl items-center active:opacity-80">
                {loading ? <ActivityIndicator color="#FFF" /> : <Text className="text-white font-bold">Audit Bin</Text>}
              </TouchableOpacity>
            </View>

            {binItems.length > 0 && (
              <View className="flex-row justify-between items-center mb-3 px-1">
                <Text className="text-gray-400 font-bold text-xs uppercase">{binItems.length} SKUs in this Bin</Text>
                <TouchableOpacity onPress={handleClearBin} className="bg-gray-800 px-3 py-1.5 rounded-lg flex-row items-center border border-gray-700">
                  <RotateCcw size={13} color="#EF4444" className="mr-1" />
                  <Text className="text-red-400 text-xs font-bold">Clear / Next Bin</Text>
                </TouchableOpacity>
              </View>
            )}

            {binItems.map((item, idx) => (
              <View key={idx} className="bg-scanner-card p-4 rounded-xl border border-gray-800 mb-3 flex-row justify-between items-center">
                <View className="flex-row items-center flex-1 mr-2">
                  <View className="w-12 h-12 rounded-lg bg-gray-800 border border-gray-700 mr-3 overflow-hidden justify-center items-center">
                    {getFullImageUrl(item.product_image) ? (
                      <Image source={{ uri: getFullImageUrl(item.product_image) }} className="w-full h-full" resizeMode="cover" fadeDuration={0} />
                    ) : (
                      <Box size={20} color="#9CA3AF" />
                    )}
                  </View>
                  <View className="flex-1">
                    <Text className="text-white font-bold text-lg mb-1">{item.product_name}</Text>
                    <Text className="text-gray-300 font-bold text-xs mb-1">{item.product_weight}</Text>
                    <Text className="text-gray-400 text-xs">SKU: {item.product_sku || item.product_barcode}</Text>
                  </View>
                </View>
                <View className="flex-row items-center justify-end mt-2">
                  <View className={`px-4 py-2 rounded-lg border items-center mr-3 ${Number(item.on_hand) <= 0 ? 'bg-red-500/20 border-red-500/60' : 'bg-blue-500/20 border-blue-500/50'}`}>
                    <Text className={`text-xs font-bold uppercase mb-1 ${Number(item.on_hand) <= 0 ? 'text-red-400' : 'text-blue-400'}`}>
                      {Number(item.on_hand) <= 0 ? 'OUT OF STOCK' : 'On Hand'}
                    </Text>
                    <Text className={`font-black text-xl ${Number(item.on_hand) <= 0 ? 'text-red-400' : 'text-white'}`}>
                      {item.on_hand}
                    </Text>
                  </View>
                  <View className="flex-row items-center">
                    <TouchableOpacity 
                      onPress={() => {
                        setActiveTab('CYCLE');
                        const cCode = item.product_sku || item.product_barcode;
                        setCycleBarcode(cCode);
                        handleCycleSearch(cCode);
                      }}
                      className="px-3.5 py-3 rounded-lg flex-row items-center bg-green-600 mr-2"
                    >
                      <RefreshCcw size={14} color="#FFF" className="mr-1" />
                      <Text className="font-bold text-white text-xs">Count</Text>
                    </TouchableOpacity>
                    <TouchableOpacity 
                      disabled={Number(item.on_hand) <= 0}
                      onPress={() => { setItemToMove(item); setMoveQty(String(item.on_hand)); setTargetBin(''); setMoveModalVisible(true); }}
                      className={`px-4 py-3 rounded-lg flex-row items-center ${Number(item.on_hand) <= 0 ? 'bg-gray-800 opacity-50' : 'bg-purple-600'}`}
                    >
                      <Text className={`font-bold text-xs ${Number(item.on_hand) <= 0 ? 'text-gray-500' : 'text-white'}`}>Move</Text>
                    </TouchableOpacity>
                  </View>
                </View>
              </View>
            ))}
          </View>
        )}

        {/* CYCLE COUNT TAB */}
        {activeTab === 'CYCLE' && (
          <View>
            <View className="bg-scanner-card p-4 rounded-xl border border-gray-800 mb-4">
              <UniversalScanner 
                value={cycleBarcode} 
                onChangeText={setCycleBarcode}
                onChange={e => setCycleBarcode(e?.target?.value ?? e)} 
                onSubmit={code => handleCycleSearch(code)} 
                placeholder="Scan Item to Count..." 
                icon={RefreshCcw} 
              />
              <TouchableOpacity onPress={() => handleCycleSearch(cycleBarcode)} disabled={loading} className="mt-3 bg-green-600 p-4 rounded-xl items-center active:opacity-80">
                {loading ? <ActivityIndicator color="#FFF" /> : <Text className="text-white font-bold">Start Count</Text>}
              </TouchableOpacity>
            </View>

            {cycleItem && (
              <View className="bg-scanner-card border border-gray-800 rounded-xl p-4 mb-8">
                <View className="mb-4 pb-4 border-b border-gray-800 flex-row items-center justify-between">
                  <View className="flex-row items-center flex-1 mr-2">
                    <View className="w-16 h-16 rounded-xl bg-gray-800 border border-gray-700 mr-4 overflow-hidden justify-center items-center">
                      {getFullImageUrl(cycleItem.product?.image) ? (
                        <Image source={{ uri: getFullImageUrl(cycleItem.product.image) }} className="w-full h-full" resizeMode="cover" fadeDuration={0} />
                      ) : (
                        <Box size={24} color="#9CA3AF" />
                      )}
                    </View>
                    <View className="flex-1">
                      <Text className="text-white font-bold text-xl mb-1">{cycleItem.product?.name}</Text>
                      <Text className="text-gray-300 font-bold text-sm mb-1">{cycleItem.product?.weight}</Text>
                      <Text className="text-gray-400 text-sm">
                        System On Hand: <Text className={Number(cycleItem.on_hand) <= 0 ? "text-red-400 font-bold" : "text-white font-bold"}>{cycleItem.on_hand}</Text>
                        {Number(cycleItem.on_hand) <= 0 && (
                          <Text className="text-red-400 font-bold text-xs"> (OUT OF STOCK)</Text>
                        )}
                      </Text>
                    </View>
                  </View>
                  <TouchableOpacity onPress={handleClearCycle} className="bg-gray-800 px-3 py-1.5 rounded-lg flex-row items-center border border-gray-700 self-start">
                    <RotateCcw size={13} color="#EF4444" className="mr-1" />
                    <Text className="text-red-400 text-xs font-bold">Clear / Next</Text>
                  </TouchableOpacity>
                </View>

                {cycleItem.is_loose_variant && (
                  <View className="mb-4 bg-amber-500/10 border border-amber-500/30 p-3.5 rounded-xl flex-row items-center">
                    <Layers size={20} color="#F59E0B" className="mr-3" />
                    <View className="flex-1">
                      <Text className="text-amber-400 font-bold text-sm">Loose Bulk Commodity Variant</Text>
                      <Text className="text-gray-300 text-xs mt-0.5">
                        Backed by Master Bulk: <Text className="font-bold text-white">{cycleItem.parent_name} ({cycleItem.parent_weight})</Text>
                      </Text>
                    </View>
                  </View>
                )}

                {cycleItem.bins && cycleItem.bins.length === 1 && (
                  <View className="mb-4 bg-gray-900/60 p-3.5 rounded-xl border border-gray-700">
                    <Text className="text-gray-400 font-bold text-xs uppercase mb-1">Target Shelf Bin:</Text>
                    <View className="flex-row justify-between items-center">
                      <View className="flex-row items-center">
                        <Box size={18} color="#A855F7" className="mr-2" />
                        <Text className="text-white font-black text-base">{cycleItem.bins[0].bin_barcode || 'UNASSIGNED'}</Text>
                        {(!cycleItem.bins[0].bin_barcode || cycleItem.bins[0].bin_barcode === 'UNASSIGNED') && (
                          <View className="bg-amber-500/20 px-2 py-0.5 rounded ml-2 border border-amber-500/40">
                            <Text className="text-amber-400 font-bold text-[10px]">Unassigned</Text>
                          </View>
                        )}
                      </View>
                      <Text className="text-purple-400 font-bold text-sm">{cycleItem.bins[0].on_hand} in bin</Text>
                    </View>

                    {(!cycleItem.bins[0].bin_barcode || cycleItem.bins[0].bin_barcode === 'UNASSIGNED') && (
                      <View className="mt-3 pt-3 border-t border-gray-800">
                        <Text className="text-gray-400 text-xs mb-1 font-bold">Assign Shelf Bin Barcode:</Text>
                        <TextInput
                          value={adjustBin}
                          onChangeText={setAdjustBin}
                          placeholder="Scan or type Bin (e.g. SHELF-A1)"
                          placeholderTextColor="#666"
                          autoCapitalize="characters"
                          className="bg-black border border-gray-700 rounded-lg px-3 py-2 text-white font-bold text-sm"
                        />
                      </View>
                    )}
                  </View>
                )}

                {cycleItem.bins && cycleItem.bins.length > 1 && (
                  <View className="mb-4 bg-gray-900/50 p-3 rounded-xl border border-gray-800">
                    <Text className="text-gray-300 font-bold mb-2">Select Bin to Audit:</Text>
                    {cycleItem.bins.map(b => (
                      <TouchableOpacity 
                        key={b.id}
                        onPress={() => {
                          setSelectedBinId(b.id);
                          setAdjustBin(b.bin_barcode === 'UNASSIGNED' ? '' : (b.bin_barcode || ''));
                        }}
                        className={`p-3 rounded-lg border mb-2 flex-row justify-between items-center ${selectedBinId === b.id ? 'bg-purple-600/20 border-purple-500' : 'bg-black border-gray-700'}`}
                      >
                        <View className="flex-row items-center">
                          <Box size={16} color={selectedBinId === b.id ? "#A855F7" : "#9CA3AF"} className="mr-2" />
                          <Text className={`font-bold ${selectedBinId === b.id ? 'text-purple-400' : 'text-gray-300'}`}>{b.bin_barcode || 'UNASSIGNED'}</Text>
                          {Number(b.on_hand) <= 0 && (
                            <View className="bg-red-500/20 px-2 py-0.5 rounded ml-2 border border-red-500/50">
                              <Text className="text-red-400 font-bold text-[10px]">0 Qty</Text>
                            </View>
                          )}
                        </View>
                        <Text className={`font-bold ${Number(b.on_hand) <= 0 ? 'text-red-400' : 'text-white'}`}>{b.on_hand} units</Text>
                      </TouchableOpacity>
                    ))}
                  </View>
                )}

                {selectedBinId ? (
                  <>
                    <View className="flex-row flex-wrap gap-2 mb-4 mt-2">
                      {[
                        { id: 'CYCLE_COUNT_EXACT', label: 'Exact Count' },
                        { id: 'DAMAGE', label: 'Mark Damage & Expiry' }
                      ].map(act => (
                        <TouchableOpacity 
                          key={act.id}
                          onPress={() => setAdjustAction(act.id)}
                          className={`px-3 py-2 rounded-lg border ${adjustAction === act.id ? 'bg-purple-600 border-purple-500' : 'bg-gray-800 border-gray-700'}`}
                        >
                          <Text className="text-white font-bold">{act.label}</Text>
                        </TouchableOpacity>
                      ))}
                    </View>

                    {adjustAction === 'CYCLE_COUNT_EXACT' && <Text className="text-gray-300 font-bold mb-2">Physical Counted Quantity in Selected Bin</Text>}
                    {adjustAction === 'DAMAGE' && <Text className="text-gray-300 font-bold mb-2">Qty to Mark as Damaged/Expired from Selected Bin</Text>}

                    <TextInput 
                      value={adjustQty} 
                      onChangeText={setAdjustQty} 
                      placeholder="e.g. 50" 
                      keyboardType="numeric" 
                      className="bg-black border border-gray-700 rounded-xl p-4 text-white font-bold text-xl mb-4 text-center" 
                    />

                    <View className="flex-row gap-3">
                      <TouchableOpacity onPress={handleClearCycle} className="flex-1 bg-gray-800 border border-gray-700 p-4 rounded-xl items-center flex-row justify-center">
                        <RotateCcw size={18} color="#EF4444" className="mr-2" />
                        <Text className="text-red-400 font-bold text-base">Cancel</Text>
                      </TouchableOpacity>
                      <TouchableOpacity 
                        onPress={() => performAdjustment(adjustAction)} 
                        style={{ flex: 2 }}
                        className="bg-purple-600 p-4 rounded-xl items-center flex-row justify-center"
                      >
                        <RefreshCcw size={18} color="#FFF" className="mr-2" />
                        <Text className="text-white font-bold text-base">Save & Next</Text>
                      </TouchableOpacity>
                    </View>
                  </>
                ) : (
                  <View className="bg-yellow-500/10 p-4 rounded-xl border border-yellow-500/30 items-center">
                    <Text className="text-yellow-400 font-bold text-center">Please select a bin above to audit its stock.</Text>
                  </View>
                )}

              </View>
            )}
          </View>
        )}
        </ScrollView>
      )}

      {/* SKU PRICING & EXPIRY MODAL */}
      <Modal visible={isModalOpen} animationType="slide" transparent={true}>
        <View className="flex-1 justify-end bg-black/80">
          <View className="bg-scanner-card border-t border-gray-800 rounded-t-3xl p-5 pb-10">
            <View className="flex-row justify-between items-center mb-4">
              <View className="flex-1 mr-4">
                <Text className="text-xl font-bold text-purple-400 mb-1">Manage SKU Details</Text>
                <Text className="text-lg text-white font-bold mb-1">{selectedSku?.product_name}</Text>
                <Text className="text-sm text-gray-400 font-bold">{selectedSku?.product_weight}</Text>
              </View>
              {getFullImageUrl(selectedSku?.product_image) ? (
                <Image source={{ uri: getFullImageUrl(selectedSku.product_image) }} className="w-16 h-16 rounded-lg bg-gray-800 mr-2" fadeDuration={0} />
              ) : (
                <View className="w-16 h-16 rounded-lg bg-gray-800 mr-2 justify-center items-center">
                  <Package size={24} color="#666" />
                </View>
              )}
              <TouchableOpacity onPress={() => setIsModalOpen(false)} className="p-2 bg-gray-800 rounded-full self-start">
                <X size={20} color="#FFF" />
              </TouchableOpacity>
            </View>

            <View className="flex-row justify-between items-center bg-black p-4 rounded-xl border border-gray-800 mb-4">
              <Text className="text-gray-400 text-sm font-bold uppercase">Master MRP</Text>
              <Text className="text-lg font-bold text-gray-500 line-through">₹{selectedSku?.product_mrp || '0.00'}</Text>
            </View>
            
            {Number(selectedSku?.on_hand || 0) <= 0 ? (
              <View className="bg-red-500/15 p-3.5 rounded-xl border border-red-500/50 mb-4 flex-row items-center justify-between">
                <View className="flex-row items-center flex-1 mr-2">
                  <AlertTriangle size={20} color="#EF4444" className="mr-2.5" />
                  <View className="flex-1">
                    <Text className="text-red-400 font-black text-sm uppercase">OUT OF STOCK</Text>
                    <Text className="text-gray-400 text-xs mt-0.5">0 units available in this {isMegaStore ? 'Mega Store hub' : 'store'}</Text>
                  </View>
                </View>
                <TouchableOpacity 
                  onPress={() => {
                    setIsModalOpen(false);
                    navigation?.navigate('Inbound');
                  }}
                  className="bg-red-600 px-3 py-1.5 rounded-lg active:opacity-80"
                >
                  <Text className="text-white font-bold text-xs">Inbound Stock</Text>
                </TouchableOpacity>
              </View>
            ) : (
              <View className="bg-purple-900/20 p-3 rounded-xl border border-purple-500/30 mb-4 flex-row items-center justify-between">
                <Text className="text-purple-300 font-bold">Total System On Hand</Text>
                <Text className="text-white font-black text-xl">{selectedSku?.on_hand || 0} units</Text>
              </View>
            )}

            {selectedSku?.bins && selectedSku.bins.length > 0 && (
              <View className="bg-blue-900/10 p-3 rounded-xl border border-blue-500/20 mb-4">
                <Text className="text-blue-300 font-bold mb-2 text-xs uppercase">Bin Locations</Text>
                {selectedSku.bins.map((b, idx) => (
                  <View key={idx} className="flex-row justify-between items-center bg-black/40 p-2 rounded-lg mb-1">
                    <Text className="text-gray-300 font-mono">{b.bin_barcode}</Text>
                    <Text className="text-white font-bold">{b.on_hand} units</Text>
                  </View>
                ))}
              </View>
            )}

            {(() => {
              const activeBatches = (selectedSku?.batches || []).filter(b => (parseFloat(b.stock) || 0) > 0);
              if (activeBatches.length === 0) return null;
              return (
                <View className="bg-emerald-900/10 p-3 rounded-xl border border-emerald-500/20 mb-4">
                  <Text className="text-emerald-300 font-bold mb-2 text-xs uppercase">Active Batches In Stock</Text>
                  {activeBatches.map((batch, idx) => (
                    <View key={batch.id || idx} className="bg-black/50 p-2.5 rounded-lg mb-1.5 border border-gray-800">
                      <View className="flex-row justify-between items-center mb-1">
                        <Text className="text-white font-bold font-mono text-xs">{batch.batch_number}</Text>
                        <Text className="text-emerald-400 font-bold text-xs">{batch.stock} units</Text>
                      </View>
                      <View className="flex-row justify-between items-center">
                        <Text className="text-gray-400 text-xs">
                          MRP: <Text className="text-gray-200 font-bold">₹{batch.mrp || selectedSku.product_mrp}</Text> • Cost: <Text className="text-gray-200 font-bold">₹{batch.purchase_price}</Text>
                        </Text>
                        {batch.expiry_date ? (
                          <Text className="text-amber-400 font-bold text-xs">Exp: {formatDateToIndian(batch.expiry_date)}</Text>
                        ) : (
                          <Text className="text-gray-500 text-xs">No Expiry</Text>
                        )}
                      </View>
                    </View>
                  ))}
                </View>
              );
            })()}

            {isDarkPriceLocked && (
              <View className="bg-amber-900/20 border border-amber-500/40 rounded-xl p-3 mb-3">
                <Text className="text-amber-300 text-xs font-semibold">
                  Selling price is centrally controlled by Mega Store / HQ Admin for this Dark Store.
                </Text>
              </View>
            )}

            <View className="flex-row gap-3 mb-4">
              <View className="flex-1">
                <Text className="text-gray-300 font-bold mb-2">Selling Price (₹)</Text>
                <TextInput 
                  value={formData.price} 
                  editable={!isDarkPriceLocked}
                  onChangeText={(t) => handlePriceChange('price', t, selectedSku?.product_mrp)} 
                  keyboardType="numeric"
                  className={`bg-black border border-gray-700 rounded-xl py-3 px-4 text-lg ${isDarkPriceLocked ? 'text-gray-500 opacity-60' : 'text-white'}`} 
                />
              </View>
              <View className="flex-1">
                <Text className="text-gray-300 font-bold mb-2">Discount Label</Text>
                <TextInput 
                  value={formData.discount} 
                  editable={!isDarkPriceLocked}
                  onChangeText={(t) => handlePriceChange('discount', t, selectedSku?.product_mrp)} 
                  placeholder="10% OFF" 
                  placeholderTextColor="#666"
                  className={`bg-black border border-gray-700 rounded-xl py-3 px-4 font-bold text-lg ${isDarkPriceLocked ? 'text-gray-500 opacity-60' : 'text-green-400'}`} 
                />
              </View>
            </View>

            {/* Live Profit & Margin Indicator */}
            {(() => {
              const costPrice = parseFloat(selectedSku?.cost_price) || 0;
              const sellingPrice = parseFloat(formData.price) || 0;
              const profit = sellingPrice - costPrice;
              const marginPct = sellingPrice > 0 ? ((profit / sellingPrice) * 100).toFixed(1) : '0';
              const isLoss = costPrice > 0 && sellingPrice > 0 && sellingPrice < costPrice;

              return (
                <View style={{
                  padding: 12,
                  borderRadius: 12,
                  marginBottom: 16,
                  borderWidth: 1,
                  backgroundColor: isLoss ? 'rgba(239, 68, 68, 0.12)' : costPrice > 0 ? 'rgba(16, 185, 129, 0.1)' : '#1F2937',
                  borderColor: isLoss ? 'rgba(239, 68, 68, 0.45)' : costPrice > 0 ? 'rgba(16, 185, 129, 0.35)' : '#374151'
                }}>
                  <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                    <Text style={{ fontSize: 12, color: '#9CA3AF', fontWeight: 'bold' }}>
                      Purchase Cost (Est): <Text style={{ color: '#F3F4F6', fontFamily: 'monospace' }}>{costPrice > 0 ? `₹${costPrice.toFixed(2)}` : 'Not recorded'}</Text>
                    </Text>
                    {costPrice > 0 && sellingPrice > 0 && (
                      <View style={{
                        paddingHorizontal: 8,
                        paddingVertical: 2,
                        borderRadius: 9999,
                        backgroundColor: isLoss ? 'rgba(239, 68, 68, 0.25)' : 'rgba(16, 185, 129, 0.25)'
                      }}>
                        <Text style={{
                          fontSize: 11,
                          fontWeight: 'bold',
                          fontFamily: 'monospace',
                          color: isLoss ? '#F87171' : '#34D399'
                        }}>
                          {isLoss ? `Loss: -₹${Math.abs(profit).toFixed(2)} (${marginPct}%)` : `Profit: +₹${profit.toFixed(2)} (${marginPct}%)`}
                        </Text>
                      </View>
                    )}
                  </View>
                  {isLoss && (
                    <Text style={{ fontSize: 11, fontWeight: 'bold', color: '#F87171', marginTop: 6 }}>
                      Loss Alert: Selling price is less than purchase cost! You will make a loss on this item.
                    </Text>
                  )}
                </View>
              );
            })()}

            <View className="flex-row items-center justify-between p-4 bg-black rounded-xl border border-gray-800 mb-6">
              <View>
                <Text className="text-white font-bold">Active in Store</Text>
                <Text className="text-xs text-gray-500">Visible to customers</Text>
              </View>
              <Switch 
                value={formData.is_active} 
                onValueChange={(v) => setFormData(p => ({...p, is_active: v}))} 
                trackColor={{ false: "#333", true: "#A855F7" }}
                thumbColor={"#FFF"}
              />
            </View>

            <View className="flex-row gap-3">
              <TouchableOpacity 
                onPress={handleClearSku} 
                disabled={saveLoading} 
                className="flex-1 bg-gray-800 border border-gray-700 p-4 rounded-xl flex-row justify-center items-center"
              >
                <X size={18} color="#EF4444" className="mr-2" />
                <Text className="text-red-400 font-bold text-base">Discard</Text>
              </TouchableOpacity>

              <TouchableOpacity 
                onPress={saveSkuPricing} 
                disabled={saveLoading} 
                style={{ flex: 2 }}
                className={`p-4 rounded-xl flex-row justify-center items-center ${saveLoading ? 'bg-gray-700' : 'bg-purple-600'}`}
              >
                {saveLoading ? <ActivityIndicator color="#FFF" /> : (
                  <>
                    <Save size={18} color="#FFF" className="mr-2" />
                    <Text className="text-white font-bold text-base">Save & Next SKU</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>

      {/* MOVE BIN MODAL */}
      <Modal visible={moveModalVisible} animationType="slide" transparent={true}>
        <View className="flex-1 justify-end bg-black/80">
          <View className="bg-scanner-card border-t border-gray-800 rounded-t-3xl p-5 pb-10">
            <View className="flex-row justify-between items-center mb-6">
              <View>
                <Text className="text-xl font-bold text-white">Move Item to New Bin</Text>
                <Text className="text-sm text-gray-400">{itemToMove?.product_name}</Text>
              </View>
              <TouchableOpacity onPress={() => setMoveModalVisible(false)} className="p-2 bg-gray-800 rounded-full">
                <X size={20} color="#FFF" />
              </TouchableOpacity>
            </View>
            
            <View className="mb-4">
              <Text className="text-gray-300 font-bold mb-2">Quantity to Move (Max {itemToMove?.on_hand})</Text>
              <TextInput 
                value={moveQty} 
                onChangeText={setMoveQty} 
                keyboardType="numeric"
                className="bg-black border border-gray-700 rounded-xl py-4 px-4 text-white text-xl text-center font-bold" 
              />
            </View>

            <View className="mb-6">
              <Text className="text-gray-300 font-bold mb-2">Target Bin Barcode</Text>
              <UniversalScanner 
                value={targetBin} 
                onChangeText={setTargetBin}
                onChange={e => setTargetBin(e?.target?.value ?? e)} 
                onSubmit={performMove}
                placeholder="Scan or Enter Target Bin..." 
                icon={Box}
              />
            </View>

            <TouchableOpacity onPress={performMove} disabled={loading} className="bg-purple-600 p-4 rounded-xl items-center flex-row justify-center">
              {loading ? <ActivityIndicator color="#FFF" /> : <Text className="text-white font-bold text-lg">Confirm Move</Text>}
            </TouchableOpacity>
          </View>
        </View>
      </Modal>

    </SafeAreaView>
  );
}
