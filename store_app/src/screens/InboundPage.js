import React, { useState, useEffect } from 'react';
import { View, Text, TouchableOpacity, ScrollView, TextInput, ActivityIndicator, Image, Alert } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Package, ScanBarcode, ArrowLeft, Save, Info, Box, RotateCcw, ChevronDown, Check, Search, X, Store, Handshake, Building, Truck } from 'lucide-react-native';
import { api, getFullImageUrl } from '../api/client';
import UniversalScanner from '../components/UniversalScanner';
import InlineDatePicker, { formatDateToISO, formatReadableDate, formatDateToIndian } from '../components/InlineDatePicker';
import { VendorSelectorModal } from '../features/inbound/VendorSelectorModal';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import { playScanBeep, playScanError } from '../utils/soundService';

export default function InboundPage({ navigation, route }) {
  const user = useAuthStore((s) => s.user);
  const pairedStore = useAuthStore((s) => s.pairedStore);
  const storesList = Array.isArray(user?.registered_stores_details) ? user.registered_stores_details : [];
  const activeStoreObj = storesList.find((w) => Number(w.id) === Number(user?.store)) || null;
  const isMegaStore = activeStoreObj?.store_type === 'MEGA_STORE';
  const isSuperStore = activeStoreObj?.store_type === 'SUPER_STORE' || activeStoreObj?.store_type === 'RETAIL_STORE';
  const isBinTrackingEnabled = isMegaStore ? true : Boolean(pairedStore?.bin_tracking_enabled ?? activeStoreObj?.bin_tracking_enabled ?? false);
  const hasMegaHub = Boolean(user?.system_has_mega_store ?? storesList.some((w) => w.store_type === 'MEGA_STORE'));
  const canHandleVendorPO = Boolean(isMegaStore || !hasMegaHub);

  const [barcode, setBarcode] = useState('');
  const [loading, setLoading] = useState(false);
  const [productData, setProductData] = useState(null);
  const [submitLoading, setSubmitLoading] = useState(false);

  // PO Checklist State (Mega Store Hub PO Dock Receiving)
  const [openPOs, setOpenPOs] = useState([]);
  const [activePo, setActivePo] = useState(null);

  // Box Inward State (Dark Store Replenishment & Mega Store Reverse Return Check)
  const [boxBarcode, setBoxBarcode] = useState('');
  const [boxManifest, setBoxManifest] = useState(null);
  const [loadingBox, setLoadingBox] = useState(false);
  const [boxItemInputs, setBoxItemInputs] = useState({});
  const [boxItemScan, setBoxItemScan] = useState('');
  const [submittingBox, setSubmittingBox] = useState(false);
  const [incomingBoxes, setIncomingBoxes] = useState([]);

  const fetchIncomingBoxes = async () => {
    try {
      const res = await api.procurement.getTransferBoxes();
      setIncomingBoxes(Array.isArray(res?.incoming_boxes) ? res.incoming_boxes : []);
    } catch {
      setIncomingBoxes([]);
    }
  };

  // Vendor Selection (null = Store Direct Wholesale / Self Stock)
  const [vendorsList, setVendorsList] = useState([]);
  const [selectedVendorId, setSelectedVendorId] = useState(null);
  const [showVendorModal, setShowVendorModal] = useState(false);
  const [vendorSearch, setVendorSearch] = useState('');

  const selectedVendor = vendorsList.find(v => String(v.id) === String(selectedVendorId));

  // Grouped and filtered vendors
  const filteredVendors = vendorsList.filter(v => {
    if (!vendorSearch.trim()) return true;
    const q = vendorSearch.trim().toLowerCase();
    return (v.name && v.name.toLowerCase().includes(q)) || 
           (v.phone && v.phone.includes(q));
  });

  const partnersList = filteredVendors.filter(v => v.vendor_type === 'CONSIGNMENT_PARTNER');
  const distributorsList = (isMegaStore || !hasMegaHub) ? filteredVendors.filter(v => v.vendor_type === 'COMPANY_DISTRIBUTOR') : [];
  const wholesalersList = filteredVendors.filter(v => (v.vendor_type === 'WHOLESALER_STOCKIST' || v.vendor_type === 'LOCAL_PRODUCE') && !v.name?.toLowerCase().includes('direct wholesale') && !v.name?.toLowerCase().includes('self purchase'));

  const fetchOpenPOs = async () => {
    if (!isMegaStore && hasMegaHub) {
      setOpenPOs([]);
      return;
    }
    try {
      const list = await api.procurement.getRecentPOs();
      setOpenPOs(Array.isArray(list) ? list.filter((p) => p.status !== 'COMPLETED') : []);
    } catch {
      setOpenPOs([]);
    }
  };

  useEffect(() => {
    let isMounted = true;
    api.vendors.getActive().then(data => {
      if (isMounted && Array.isArray(data)) {
        setVendorsList(data);
      }
    }).catch(() => {});
    fetchOpenPOs();
    fetchIncomingBoxes();
    return () => { isMounted = false; };
  }, [isMegaStore]);

  // Store-Aware WMS Mode State
  const defaultMode = (isMegaStore || !hasMegaHub) ? 'GATE_INWARD' : 'BOX_INWARD';
  const [wmsMode, setWmsMode] = useState(defaultMode);
  const [putawayQueue, setPutawayQueue] = useState([]);
  const [loadingPutaway, setLoadingPutaway] = useState(false);
  const [activePutawayItem, setActivePutawayItem] = useState(null);
  const [putawayBinBarcode, setPutawayBinBarcode] = useState('');
  const [putawayQuantity, setPutawayQuantity] = useState('');
  const [putawayItemSearch, setPutawayItemSearch] = useState('');
  const [executingPutaway, setExecutingPutaway] = useState(false);
  const [quarantiningPutaway, setQuarantiningPutaway] = useState(false);
  const [distributorInvoiceNumber, setDistributorInvoiceNumber] = useState('');

  useEffect(() => {
    setWmsMode((isMegaStore || !hasMegaHub) ? 'GATE_INWARD' : 'BOX_INWARD');
  }, [isMegaStore, hasMegaHub]);

  const fetchPutawayQueue = async () => {
    setLoadingPutaway(true);
    try {
      const data = await api.procurement.getPutawayQueue();
      setPutawayQueue(data?.queue || []);
    } catch (_) {
    } finally {
      setLoadingPutaway(false);
    }
  };

  useEffect(() => {
    fetchPutawayQueue();
  }, [wmsMode]);

  const handleScanPutawayItem = (scannedCode) => {
    const raw = typeof scannedCode === 'string' ? scannedCode : putawayItemSearch;
    const cleanCode = (typeof raw === 'string' ? raw : '').trim().toLowerCase();
    if (!cleanCode) return;
    setPutawayItemSearch('');

    const matchCode = (target, query) => {
      if (!target || !query) return false;
      const t = String(target).trim().toLowerCase();
      const q = String(query).trim().toLowerCase();
      if (t === q) return true;
      if (t.replace(/^0+/, '') === q.replace(/^0+/, '')) return true;
      return false;
    };

    const found = putawayQueue.find(item => 
      matchCode(item.product_barcode, cleanCode) ||
      matchCode(item.product_sku, cleanCode) ||
      matchCode(item.product_name, cleanCode)
    );

    if (found) {
      playScanBeep();
      setActivePutawayItem(found);
      setPutawayQuantity(String(found.remaining_quantity));
      setPutawayBinBarcode(found.suggested_bin?.barcode || '');
      useToastStore.getState().showToast(`Matched: ${found.product_name} (${found.remaining_quantity} units)`, 'success');
    } else {
      playScanError();
      useToastStore.getState().showToast(`Item "${cleanCode}" not in pending putaway queue`, 'error');
    }
  };

  const handleConfirmPutaway = async () => {
    if (!activePutawayItem) return;
    if (isBinTrackingEnabled && !putawayBinBarcode.trim()) {
      Alert.alert("Bin Barcode Required", "Please scan or enter the target shelf bin barcode.");
      return;
    }
    const targetQty = parseFloat(putawayQuantity) || activePutawayItem.remaining_quantity;
    if (targetQty <= 0) {
      Alert.alert("Invalid Quantity", "Put-away quantity must be greater than 0.");
      return;
    }
    if (targetQty > activePutawayItem.remaining_quantity) {
      Alert.alert("Quantity Exceeded", `Cannot put away ${targetQty} units. Only ${activePutawayItem.remaining_quantity} units remain staged.`);
      return;
    }

    setExecutingPutaway(true);
    try {
      const res = await api.procurement.executePutaway({
        grn_item_id: activePutawayItem.grn_item_id,
        bin_barcode: putawayBinBarcode.trim(),
        quantity: targetQty
      });
      playScanBeep();
      useToastStore.getState().showToast(res.message || `Put away ${targetQty} units into Bin ${putawayBinBarcode}! Stock is LIVE.`, "success");
      setActivePutawayItem(null);
      setPutawayBinBarcode('');
      setPutawayQuantity('');
      fetchPutawayQueue();
    } catch (err) {
      playScanError();
      Alert.alert("Put-Away Failed", err.response?.data?.error || err.message || "Failed to put away stock.");
    } finally {
      setExecutingPutaway(false);
    }
  };

  const handleQuarantinePutaway = async (reason = 'DAMAGED') => {
    if (!activePutawayItem) return;
    const targetQty = parseFloat(putawayQuantity) || activePutawayItem.remaining_quantity;
    if (targetQty <= 0 || targetQty > activePutawayItem.remaining_quantity) {
      Alert.alert("Invalid Quantity", `Quarantine quantity must be between 1 and ${activePutawayItem.remaining_quantity}.`);
      return;
    }
    Alert.alert(
      `Mark ${reason === 'EXPIRED' ? 'Expired' : 'Damaged'}?`,
      `Move ${targetQty} unit(s) of "${activePutawayItem.product_name}" directly to Damaged Quarantine Bin?`,
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Quarantine',
          style: 'destructive',
          onPress: async () => {
            setQuarantiningPutaway(true);
            try {
              const res = await api.procurement.quarantineStagedItem({
                grn_item_id: activePutawayItem.grn_item_id,
                quantity: targetQty,
                reason,
              });
              playScanBeep();
              useToastStore.getState().showToast(res.message || `Moved ${targetQty} units to Quarantine Bin`, 'success');
              setActivePutawayItem(null);
              setPutawayBinBarcode('');
              setPutawayQuantity('');
              fetchPutawayQueue();
            } catch (err) {
              playScanError();
              Alert.alert("Quarantine Failed", err.response?.data?.error || err.message || "Failed to quarantine staged item.");
            } finally {
              setQuarantiningPutaway(false);
            }
          }
        }
      ]
    );
  };

  const handleFetchBoxManifest = async (rawCode) => {
    const clean = String(rawCode || boxBarcode || '').trim().toUpperCase();
    if (!clean) return;
    setLoadingBox(true);
    try {
      const data = await api.procurement.getBoxManifest(clean);
      playScanBeep();
      setBoxBarcode(clean);
      setBoxManifest(data);
      const init = {};
      (data?.items || []).forEach((it) => {
        init[it.box_item_id] = { verified_quantity: 0, damaged_quantity: 0 };
      });
      setBoxItemInputs(init);
      useToastStore.getState().showToast(`Loaded Box ${data.box_barcode} (${data.total_items} SKUs)`, 'success');
    } catch (err) {
      playScanError();
      setBoxManifest(null);
      Alert.alert("Box Lookup Failed", err.response?.data?.error || err.message || `Could not find box "${clean}".`);
    } finally {
      setLoadingBox(false);
    }
  };

  const handleScanBoxItem = (rawScan) => {
    const clean = String(rawScan || boxItemScan || '').trim().toLowerCase();
    if (!clean || !boxManifest?.items) return;
    setBoxItemScan('');
    const match = boxManifest.items.find((it) => {
      const bc = String(it.product_barcode || '').trim().toLowerCase();
      const sku = String(it.product_sku || '').trim().toLowerCase();
      return (bc && (bc === clean || bc.replace(/^0+/, '') === clean.replace(/^0+/, ''))) || (sku && sku === clean);
    });
    if (!match) {
      playScanError();
      useToastStore.getState().showToast(`Item "${clean}" is not in Box ${boxManifest.box_barcode}`, 'error');
      return;
    }
    playScanBeep();
    setBoxItemInputs((prev) => {
      const cur = prev[match.box_item_id] || { verified_quantity: 0, damaged_quantity: 0 };
      return {
        ...prev,
        [match.box_item_id]: { ...cur, verified_quantity: (Number(cur.verified_quantity) || 0) + 1 },
      };
    });
    useToastStore.getState().showToast(`Verified +1 ${match.product_name}`, 'success');
  };

  const handleConfirmBoxInward = async (quickAll = false) => {
    const clean = String(boxManifest?.box_barcode || boxBarcode || '').trim().toUpperCase();
    if (!clean) return;
    setSubmittingBox(true);
    try {
      const payload = { box_barcode: clean };
      if (!quickAll && boxManifest?.items) {
        payload.verified_items = boxManifest.items.map((it) => {
          const v = boxItemInputs[it.box_item_id] || { verified_quantity: 0, damaged_quantity: 0 };
          return {
            box_item_id: it.box_item_id,
            product_id: it.product_id,
            verified_quantity: Number(v.verified_quantity || 0),
            damaged_quantity: Number(v.damaged_quantity || 0),
          };
        });
      }
      const res = await api.procurement.confirmBoxInward(payload);
      playScanBeep();
      Alert.alert(
        res.already_received ? "Already Received" : "Box Received to Dock",
        res.message || `Box ${clean} received successfully.`,
        [
          {
            text: "Go to Shelf Put-Away",
            onPress: () => {
              setBoxManifest(null);
              setBoxBarcode('');
              setBoxItemInputs({});
              setWmsMode('SHELF_PUTAWAY');
              fetchPutawayQueue();
              fetchIncomingBoxes();
            }
          }
        ]
      );
      useToastStore.getState().showToast(res.message || `Box ${clean} received!`, 'success');
    } catch (err) {
      playScanError();
      Alert.alert("Box Receive Failed", err.response?.data?.error || err.message || "Failed to receive box.");
    } finally {
      setSubmittingBox(false);
    }
  };

  // Form Fields
  const [totalQuantity, setTotalQuantity] = useState('');
  const [damagedQuantity, setDamagedQuantity] = useState('');
  const [totalPrice, setTotalPrice] = useState('');
  const [costPending, setCostPending] = useState(false);
  const [mrp, setMrp] = useState('');
  const [expiryDate, setExpiryDate] = useState('');
  const [binLocation, setBinLocation] = useState('');
  const [directPutawayEnabled, setDirectPutawayEnabled] = useState(false);

  // Dual Expiry Mode: 'direct' (Direct Expiry Date) or 'mfg' (Mfg Date + Shelf Life)
  const [expiryMode, setExpiryMode] = useState('direct');
  const [mfgDate, setMfgDate] = useState('');
  const [shelfLifeValue, setShelfLifeValue] = useState('');
  const [shelfLifeUnit, setShelfLifeUnit] = useState('months'); // 'months', 'days', 'years'

  const calculateExpiryFromMfg = (mfgStr, val, unit = 'months') => {
    if (!mfgStr || !val) return '';
    const num = parseInt(val, 10);
    if (isNaN(num) || num <= 0) return '';
    try {
      const parts = mfgStr.split('-').map(Number);
      const date = new Date(parts[0], parts[1] - 1, parts[2]);
      if (unit === 'days') {
        date.setDate(date.getDate() + num);
      } else if (unit === 'years') {
        date.setFullYear(date.getFullYear() + num);
      } else {
        date.setMonth(date.getMonth() + num);
      }
      return formatDateToISO(date);
    } catch (e) {
      return '';
    }
  };

  const handleSelectMfgDate = (date) => {
    setMfgDate(date);
    if (shelfLifeValue) {
      const calc = calculateExpiryFromMfg(date, shelfLifeValue, shelfLifeUnit);
      setExpiryDate(calc);
    }
  };

  const handleSelectShelfLife = (val, unit = 'months') => {
    const valStr = String(val);
    setShelfLifeValue(valStr);
    setShelfLifeUnit(unit);
    if (mfgDate) {
      const calc = calculateExpiryFromMfg(mfgDate, valStr, unit);
      setExpiryDate(calc);
    }
  };

  const handleBackToScan = () => {
    setProductData(null);
    setBarcode('');
    setTotalQuantity('');
    setDamagedQuantity('');
    setTotalPrice('');
    setCostPending(false);
    setMrp('');
    setExpiryDate('');
    setMfgDate('');
    setShelfLifeValue('');
    setShelfLifeUnit('months');
    setExpiryMode('direct');
    setBinLocation('');
    setDirectPutawayEnabled(false);
  };

  const handleLoadPoByNumber = async (poNum) => {
    setLoading(true);
    try {
      const poData = await api.procurement.getPO(poNum);
      playScanBeep();
      if (poData?.po) {
        const po = poData.po;
        setActivePo(po);
        if (po.vendor?.id) {
          setSelectedVendorId(po.vendor.id);
        }
        if (po.po_number) {
          setDistributorInvoiceNumber(`INV-${po.po_number}`);
        }
        const itemCount = po.items?.length || 0;
        useToastStore.getState().showToast(`Loaded PO ${po.po_number} (${itemCount} SKUs)`, 'success');
        setBarcode('');
      } else {
        Alert.alert("PO Not Found", `Purchase order "${poNum}" was not found.`);
      }
    } catch (err) {
      playScanError();
      Alert.alert("PO Lookup Error", err.response?.data?.error || `Failed to lookup PO "${poNum}".`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    const prefill = String(route?.params?.prefillBarcode || '').trim();
    if (prefill) {
      setWmsMode('GATE_INWARD');
      setBarcode(prefill);
      handleScan(prefill);
    }
  }, [route?.params?.prefillBarcode]);

  const handleScan = async (scannedCode, prefillPoItem = null) => {
    const raw = typeof scannedCode === 'string' ? scannedCode : barcode;
    const cleanCode = (typeof raw === 'string' ? raw : '').trim();
    if (!cleanCode) return;

    const upperCode = cleanCode.toUpperCase();
    // Auto-route Box/Tote QR scans straight into Box Verification
    if (upperCode.startsWith('BOX-')) {
      setWmsMode('BOX_INWARD');
      setBarcode('');
      await handleFetchBoxManifest(upperCode);
      return;
    }

    // Check if scanned code is a Purchase Order QR Code (e.g. PO-202611-0002 or PO:PO-...)
    if (upperCode.startsWith('PO-') || upperCode.startsWith('PO:')) {
      if (!isMegaStore && hasMegaHub) {
        playScanError();
        Alert.alert("Mega Hub Only", "Vendor Purchase Orders are received at the Mega Store Hub. Scan your dispatch Box QR (BOX-...) in Box Inward mode.");
        return;
      }
      const poNum = upperCode.startsWith('PO:') ? cleanCode.slice(3).trim() : cleanCode.trim();
      await handleLoadPoByNumber(poNum);
      return;
    }

    setLoading(true);
    try {
      let data = null;
      try {
        data = await api.catalog.scanProduct(cleanCode);
      } catch (_) {}
      if (!data) {
        try {
          data = await api.catalog.getAdminProductByBarcode(cleanCode);
        } catch (_) {}
      }

      if (!data) {
        const notFoundErr = new Error(`Barcode "${cleanCode}" is not registered in Master Catalog.`);
        notFoundErr.response = { status: 404, data: { error: `Barcode "${cleanCode}" not found in catalog` } };
        throw notFoundErr;
      }

      const matchedPoItem = prefillPoItem || (activePo?.items || []).find(
        (it) => it.product_id === data.id || (it.barcode && it.barcode === (data.barcode || cleanCode))
      );
      const pendingPoQty = matchedPoItem
        ? Math.max(0, (parseFloat(matchedPoItem.quantity_ordered) || 0) - (parseFloat(matchedPoItem.quantity_received) || 0))
        : 0;
      const defaultUnitCost = matchedPoItem ? (parseFloat(matchedPoItem.estimated_unit_cost) || 0) : 0;

      playScanBeep();
      setProductData(data);
      if (data?.vendor_id && !selectedVendorId) {
        setSelectedVendorId(String(data.vendor_id));
      }
      setTotalQuantity(pendingPoQty > 0 ? String(pendingPoQty) : '');
      setDamagedQuantity('');
      setTotalPrice(pendingPoQty > 0 && defaultUnitCost > 0 ? String((pendingPoQty * defaultUnitCost).toFixed(2)) : '');
      setMrp(data.mrp_list && data.mrp_list.length > 0 ? String(data.mrp_list[0]) : String(data.mrp || ''));
      setExpiryDate('');
      setMfgDate('');
      
      // If product has a predefined standard shelf life, auto-switch to MFD mode and pre-fill!
      if (data.shelf_life_value) {
        setShelfLifeValue(String(data.shelf_life_value));
        setShelfLifeUnit(data.shelf_life_unit || 'months');
        setExpiryMode('mfg');
      } else {
        setShelfLifeValue('');
        setShelfLifeUnit('months');
        setExpiryMode('direct');
      }
      
      // Keep Gate Inward (Dock) strictly 2-stage by default; only use bin if worker toggles Direct Putaway
      setDirectPutawayEnabled(false);
      setBinLocation('');
    } catch (error) {
      playScanError();
      const serverMsg = error.response?.data?.error || error.response?.data?.detail;
      const isNotFound = error.response?.status === 404;

      if (isNotFound) {
        Alert.alert(
          'Item Not Found',
          isSuperStore
            ? `Barcode "${cleanCode}" is not registered yet.\n\nFor counter / loose POS items, add it via POS Items.`
            : `Barcode "${cleanCode}" is not registered in Online SKUs yet. Add Online SKUs from Admin Web.`,
          [
            { text: 'Cancel', style: 'cancel' },
            (navigation && isSuperStore) ? {
              text: 'Add POS Item',
              onPress: () => navigation.navigate('PosQuickCatalog', { prefillBarcode: cleanCode })
            } : null
          ].filter(Boolean)
        );
        useToastStore.getState().showToast('Item not found — register POS Item or add SKU in Admin Web', 'error');
      } else {
        const msg = serverMsg || error.message || 'Failed to scan product.';
        useToastStore.getState().showToast(msg, 'error');
      }
    } finally {
      setLoading(false);
    }
  };

  const calculatePerPiece = () => {
    const qty = parseFloat(totalQuantity) || 0;
    const price = parseFloat(totalPrice) || 0;
    if (qty > 0 && price > 0) {
      return (price / qty).toFixed(2);
    }
    return '0.00';
  };

  const applyQuickExpiry = (days) => {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    d.setDate(d.getDate() + days);
    setExpiryDate(formatDateToISO(d));
  };

  const handleSubmit = async () => {
    const parsedTotal = parseFloat(totalQuantity);
    if (isNaN(parsedTotal) || parsedTotal <= 0) {
      Alert.alert("Error", "Please enter valid total quantity.");
      return;
    }
    const parsedDamaged = parseFloat(damagedQuantity) || 0;
    if (parsedDamaged < 0) {
      Alert.alert("Error", "Damaged quantity cannot be negative.");
      return;
    }
    if (parsedDamaged > parsedTotal) {
      Alert.alert("Error", `Damaged quantity (${parsedDamaged}) cannot exceed total delivered quantity (${parsedTotal}).`);
      return;
    }
    const goodQty = parsedTotal - parsedDamaged;

    const isConsignmentVendor = selectedVendor?.vendor_type === 'CONSIGNMENT_PARTNER';
    const isCostSkipped = isConsignmentVendor || costPending;
    if (!isCostSkipped && (!totalPrice || parseFloat(totalPrice) <= 0)) {
      Alert.alert(
        "Purchase Price Required",
        "Purchase price daalein, ya agar abhi bill rate available nahi hai to 'Challan / Price Pending' switch ON karein."
      );
      return;
    }
    if (productData?.is_food && !expiryDate) {
      Alert.alert("Error", "Expiry date (or Mfg Date + Shelf Life) is mandatory for food items.");
      return;
    }
    
    // Strict date format validation (supports DD-MM-YYYY or YYYY-MM-DD) and past date check
    let finalExpiry = expiryDate;
    if (finalExpiry) {
      const m = String(finalExpiry).trim().match(/^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$/);
      if (m) {
        finalExpiry = `${m[3]}-${m[2].padStart(2, '0')}-${m[1].padStart(2, '0')}`;
      }
      if (!/^\d{4}-\d{2}-\d{2}$/.test(finalExpiry)) {
        Alert.alert("Error", "Please select Expiry Date in DD-MM-YYYY or YYYY-MM-DD format.");
        return;
      }
      const todayISO = formatDateToISO(new Date());
      if (finalExpiry < todayISO) {
        Alert.alert("Invalid Expiry Date", "Calculated expiry date cannot be in the past. Please check Manufacturing Date and Shelf Life.");
        return;
      }
    }

    let finalMfg = mfgDate;
    if (finalMfg) {
      const m = String(finalMfg).trim().match(/^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$/);
      if (m) {
        finalMfg = `${m[3]}-${m[2].padStart(2, '0')}-${m[1].padStart(2, '0')}`;
      }
    }

    if (mrp && (isNaN(parseFloat(mrp)) || parseFloat(mrp) < 0)) {
      Alert.alert("Error", "Please enter a valid MRP.");
      return;
    }

    const isPosItem = Boolean(productData?.is_pos_item || String(productData?.id || '').startsWith('pos_'));
    const resolvedPosItemId = productData?.pos_item_id || (isPosItem ? String(productData.id).replace(/^pos_/, '') : null);
    if (isPosItem && resolvedPosItemId) {
      setSubmitLoading(true);
      try {
        const parsedMrp = parseFloat(mrp);
        const posPayload = {
          total_quantity: parsedTotal,
          damaged_quantity: parsedDamaged,
          total_price: isCostSkipped ? 0 : (parseFloat(totalPrice) || 0),
          cost_pending: isConsignmentVendor ? false : Boolean(costPending),
          mrp: !isNaN(parsedMrp) && parsedMrp >= 0 ? parsedMrp : (parseFloat(productData.mrp) || 0),
          expiry_date: finalExpiry || null,
          vendor_id: selectedVendorId || null,
          distributor_invoice_number: distributorInvoiceNumber.trim() || null,
        };
        const posRes = await api.inventory.posItemInbound(resolvedPosItemId, posPayload);
        playScanBeep();
        useToastStore.getState().showToast(
          posRes?.message || `POS Counter Stock updated (+${goodQty} ${productData.unit || 'pcs'}).`,
          'success'
        );
        handleBackToScan();
      } catch (error) {
        playScanError();
        const serverMsg = error.response?.data?.error || error.response?.data?.detail || error.message || 'Failed to inbound POS item.';
        Alert.alert("POS Inbound Error", serverMsg);
        useToastStore.getState().showToast(serverMsg, 'error');
      } finally {
        setSubmitLoading(false);
      }
      return;
    }

    if (!directPutawayEnabled) {
      // Stage 1: Dock Gate Inward (GRN) - Received into Staging Area
      setSubmitLoading(true);
      try {
        const parsedMrp = parseFloat(mrp);
        const invPayload = {
          po_id: activePo?.id || null,
          vendor_id: selectedVendorId || 'self',
          distributor_invoice_number: distributorInvoiceNumber.trim() || (selectedVendor ? `DOCK-${Date.now().toString().slice(-6)}` : `CASH-MEMO-${Date.now().toString().slice(-6)}`),
          distributor_bill_amount: isCostSkipped ? 0 : (parseFloat(totalPrice) || 0),
          credit_period_days: selectedVendor ? (selectedVendor.credit_period_days || 15) : 0,
          items: [{
            product_id: productData.id,
            total_quantity: parsedTotal,
            received_quantity: goodQty,
            damaged_quantity: parsedDamaged,
            batch_number: `B-${new Date().toISOString().slice(2, 10).replace(/-/g, '')}-${Math.floor(100 + Math.random() * 900)}`,
            mrp: !isNaN(parsedMrp) && parsedMrp >= 0 ? parsedMrp : (parseFloat(productData.mrp) || 0),
            purchase_price: isCostSkipped ? 0 : (parseFloat(calculatePerPiece()) || 0),
            cost_pending: isConsignmentVendor ? false : Boolean(costPending),
            manufacture_date: expiryMode === 'mfg' && finalMfg ? finalMfg : null,
            expiry_date: finalExpiry || null
          }]
        };
        const res = await api.procurement.dockReceiving(invPayload);
        playScanBeep();
        const resData = res?.data || res || {};
        const dmgBin = resData?.damaged_bin || 'BRS-DMG-BIN';
        let alertMsg = `Received ${goodQty} sound units into Dock Staging Area for Shelf Put-Away.`;
        if (parsedDamaged > 0) {
          alertMsg += `\n\n[Damaged Alert] ${parsedDamaged} damaged unit(s) moved directly to Dedicated Damaged Bin: [${dmgBin}].\n(Ye put-away queue me nahi aayega aur na customer app par sell hoga).`;
        }
        alertMsg += `\n\nPlease execute Shelf Put-Away to place sound stock on bins.`;
        Alert.alert("Gate Inward Received (Staged)", alertMsg);
        useToastStore.getState().showToast(
          parsedDamaged > 0 
            ? `Staged: ${goodQty} sound | Damaged Bin: ${dmgBin}` 
            : "Received into Dock Staging (Pending Put-Away)", 
          "success"
        );
        handleBackToScan();
        fetchPutawayQueue();
        if (activePo?.po_number) {
          api.procurement.getPO(activePo.po_number).then((d) => {
            if (d?.po) setActivePo(d.po);
          }).catch(() => {});
          fetchOpenPOs();
        }
      } catch (error) {
        playScanError();
        const serverMsg = error.response?.data?.error || error.message || 'Failed to submit dock receiving.';
        Alert.alert("Receiving Error", serverMsg);
      } finally {
        setSubmitLoading(false);
      }
      return;
    }

    if (isBinTrackingEnabled && (!binLocation || !binLocation.trim())) {
      Alert.alert("Bin Barcode Required", "Please scan or select a shelf bin barcode for Direct Putaway, or switch off Instant Shelf Putaway.");
      return;
    }

    setSubmitLoading(true);
    try {
      const parsedMrp = parseFloat(mrp);
      const payload = {
        product_id: productData.id,
        vendor_id: selectedVendorId || null,
        distributor_invoice_number: distributorInvoiceNumber.trim() || null,
        credit_period_days: selectedVendor ? (selectedVendor.credit_period_days ?? 15) : 0,
        total_quantity: parsedTotal,
        damaged_quantity: parsedDamaged,
        total_price: isCostSkipped ? 0 : (parseFloat(totalPrice) || 0),
        cost_pending: isConsignmentVendor ? false : Boolean(costPending),
        mrp: !isNaN(parsedMrp) && parsedMrp >= 0 ? parsedMrp : (parseFloat(productData.mrp) || 0),
        manufacture_date: expiryMode === 'mfg' && finalMfg ? finalMfg : null,
        shelf_life_value: expiryMode === 'mfg' && shelfLifeValue ? parseInt(shelfLifeValue, 10) : null,
        shelf_life_unit: expiryMode === 'mfg' ? shelfLifeUnit : null,
        expiry_date: finalExpiry || null,
        bin_location: binLocation ? binLocation.trim().toUpperCase() : null,
      };

      const directRes = await api.inventory.inbound(payload);
      playScanBeep();
      useToastStore.getState().showToast(
        parsedDamaged > 0
          ? `Shelf updated (${goodQty} live, ${parsedDamaged} damaged -> ${directRes?.damaged_bin || 'DMG'})`
          : 'Direct putaway complete. Stock is live on shelf.',
        'success'
      );
      handleBackToScan();
    } catch (error) {
      playScanError();
      const serverMsg = error.response?.data?.error || error.response?.data?.detail || error.message || 'Failed to submit inbound.';
      Alert.alert("Inbound Error", serverMsg);
      useToastStore.getState().showToast(serverMsg, 'error');
    } finally {
      setSubmitLoading(false);
    }
  };

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: '#121212' }}>
      <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', padding: 15, borderBottomWidth: 1, borderBottomColor: '#333' }}>
        <View style={{ flexDirection: 'row', alignItems: 'center' }}>
          {productData ? (
            <TouchableOpacity onPress={handleBackToScan} style={{ marginRight: 15 }}>
              <ArrowLeft color="#00E676" size={24} />
            </TouchableOpacity>
          ) : (
            <Package color="#00E676" size={24} style={{ marginRight: 15 }} />
          )}
          <View>
            <Text style={{ color: 'white', fontSize: 19, fontWeight: 'bold' }}>
              {productData ? 'Inbound Item' : isMegaStore ? 'Mega Hub Dock & Put-Away' : !hasMegaHub ? 'Inbound / GRN Receiving' : 'Store Box Inward & Put-Away'}
            </Text>
            {activeStoreObj && (
              <Text style={{ color: isMegaStore ? '#FBBF24' : '#4ADE80', fontSize: 11, fontWeight: '700' }}>
                {isMegaStore ? 'MEGA HUB' : !hasMegaHub ? 'STORE GRN' : isSuperStore ? 'SUPER STORE' : 'ONLINE STORE'} · {pairedStore?.name || activeStoreObj.name}
              </Text>
            )}
          </View>
        </View>

        {productData && (
          <TouchableOpacity 
            onPress={handleBackToScan} 
            style={{ 
              flexDirection: 'row', 
              alignItems: 'center', 
              backgroundColor: '#2A2A2A', 
              paddingHorizontal: 12, 
              paddingVertical: 6, 
              borderRadius: 20,
              borderWidth: 1,
              borderColor: '#444'
            }}
          >
            <RotateCcw size={13} color="#EF4444" style={{ marginRight: 5 }} />
            <Text style={{ color: '#EF4444', fontSize: 12, fontWeight: 'bold' }}>Clear / Next</Text>
          </TouchableOpacity>
        )}
      </View>

      {/* Store-Aware WMS Switcher (Single-store without bins hides extra put-away step unless queue has items) */}
      {(isMegaStore || hasMegaHub || isBinTrackingEnabled || putawayQueue.length > 0) && (
      <View style={{ flexDirection: 'row', backgroundColor: '#1E1E1E', padding: 4, marginHorizontal: 15, marginTop: 10, borderRadius: 14, borderWidth: 1, borderColor: '#333' }}>
        {(isMegaStore
          ? [
              { id: 'GATE_INWARD', label: 'PO Dock', icon: Truck },
              { id: 'BOX_INWARD', label: 'Return Box', icon: Package },
              { id: 'SHELF_PUTAWAY', label: 'Put-Away', icon: Box, count: putawayQueue.length },
            ]
          : !hasMegaHub
            ? [
                { id: 'GATE_INWARD', label: 'GRN Receiving', icon: Truck },
                { id: 'SHELF_PUTAWAY', label: 'Put-Away', icon: Box, count: putawayQueue.length },
              ]
            : [
                { id: 'BOX_INWARD', label: 'Box Inward', icon: Package },
                { id: 'SHELF_PUTAWAY', label: 'Put-Away', icon: Box, count: putawayQueue.length },
                { id: 'GATE_INWARD', label: 'Local Bill', icon: Truck },
              ]
        ).map((tab) => {
          const IconComp = tab.icon;
          const active = wmsMode === tab.id;
          return (
            <TouchableOpacity
              key={tab.id}
              onPress={() => {
                setWmsMode(tab.id);
                handleBackToScan();
                if (tab.id === 'SHELF_PUTAWAY') fetchPutawayQueue();
              }}
              style={{
                flex: 1,
                flexDirection: 'row',
                alignItems: 'center',
                justifyContent: 'center',
                paddingVertical: 8,
                borderRadius: 10,
                backgroundColor: active ? '#00E676' : 'transparent',
                gap: 5
              }}
            >
              <IconComp size={13} color={active ? '#000' : '#888'} />
              <Text style={{ fontSize: 11, fontWeight: 'bold', color: active ? '#000' : '#888' }}>
                {tab.label}
              </Text>
              {tab.count > 0 && (
                <View style={{ backgroundColor: '#EF4444', borderRadius: 8, paddingHorizontal: 5, paddingVertical: 1 }}>
                  <Text style={{ color: '#fff', fontSize: 9, fontWeight: 'bold' }}>{tab.count}</Text>
                </View>
              )}
            </TouchableOpacity>
          );
        })}
      </View>
      )}

      {/* Box Inward Verification Mode (Mini Store Replenishment + Mega Store Reverse Return Check) */}
      {wmsMode === 'BOX_INWARD' ? (
        <ScrollView contentContainerStyle={{ padding: 15, paddingBottom: 60 }} keyboardShouldPersistTaps="handled">
          <View style={{ backgroundColor: 'rgba(0, 230, 118, 0.08)', borderWidth: 1, borderColor: '#059669', borderRadius: 12, padding: 12, marginBottom: 12 }}>
            <Text style={{ color: '#34D399', fontSize: 13, fontWeight: 'bold', marginBottom: 2 }}>
              {isMegaStore ? 'Reverse Return Box Receiving (From Mini Store)' : 'Mega Store Box Inward & Manifest Check'}
            </Text>
            <Text style={{ color: '#9CA3AF', fontSize: 11, lineHeight: 16 }}>
              {isMegaStore
                ? 'Scan returning Tote QR (BOX-...) sent by Dark Stores, verify items/shortages, and stage back to Hub Put-Away.'
                : 'Scan dispatch Tote QR (BOX-...) from Mega Store, verify item counts, mark any damage/shortage, and confirm to dock.'}
            </Text>
          </View>

          <View style={{ backgroundColor: '#1E1E1E', borderRadius: 12, padding: 12, marginBottom: 14, borderWidth: 1, borderColor: '#2A2A2A' }}>
            <Text style={{ color: '#aaa', fontSize: 11, fontWeight: '700', textTransform: 'uppercase', marginBottom: 6 }}>
              Scan Tote / Box Barcode
            </Text>
            <UniversalScanner
              value={boxBarcode}
              onChangeText={(v) => setBoxBarcode(String(v || '').toUpperCase())}
              onChange={(e) => setBoxBarcode(String(e?.target?.value ?? e ?? '').toUpperCase())}
              onSubmit={(code) => handleFetchBoxManifest(code)}
              placeholder="Scan or type BOX-..."
              icon={Package}
              title="Scan Box QR"
              showCamera={true}
            />
            <View style={{ flexDirection: 'row', gap: 8, marginTop: 10 }}>
              <TouchableOpacity
                onPress={() => handleFetchBoxManifest(boxBarcode)}
                disabled={loadingBox || !boxBarcode.trim()}
                style={{ flex: 2, backgroundColor: '#2563EB', paddingVertical: 10, borderRadius: 10, alignItems: 'center', opacity: loadingBox || !boxBarcode.trim() ? 0.5 : 1 }}
              >
                <Text style={{ color: '#fff', fontSize: 12, fontWeight: 'bold' }}>
                  {loadingBox ? 'Loading...' : 'Open Box & Verify'}
                </Text>
              </TouchableOpacity>
              <TouchableOpacity
                onPress={() => handleConfirmBoxInward(true)}
                disabled={submittingBox || !boxBarcode.trim()}
                style={{ flex: 1, backgroundColor: '#00E676', paddingVertical: 10, borderRadius: 10, alignItems: 'center', opacity: submittingBox || !boxBarcode.trim() ? 0.5 : 1 }}
              >
                <Text style={{ color: '#000', fontSize: 12, fontWeight: 'bold' }}>
                  {submittingBox ? '...' : '1-Scan All'}
                </Text>
              </TouchableOpacity>
            </View>
          </View>

          {boxManifest && (
            <View style={{ backgroundColor: '#1E1E1E', borderRadius: 14, padding: 14, borderWidth: 1, borderColor: '#3B82F6', gap: 10 }}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                <View style={{ flex: 1 }}>
                  <Text style={{ color: '#fff', fontSize: 14, fontWeight: 'bold' }}>
                    {boxManifest.box_barcode} · From {boxManifest.source_store_name}
                  </Text>
                  <Text style={{ color: '#93C5FD', fontSize: 11 }}>
                    {boxManifest.transfer_number || 'Direct'} · {boxManifest.total_items} SKU(s) · {boxManifest.status}
                  </Text>
                </View>
                {!boxManifest.already_received && (
                  <TouchableOpacity
                    onPress={() => {
                      const allMatched = {};
                      (boxManifest.items || []).forEach((it) => {
                        allMatched[it.box_item_id] = {
                          verified_quantity: it.expected_quantity,
                          damaged_quantity: boxItemInputs[it.box_item_id]?.damaged_quantity || 0,
                        };
                      });
                      setBoxItemInputs(allMatched);
                    }}
                    style={{ backgroundColor: '#2A2A2A', borderColor: '#3B82F6', borderWidth: 1, paddingHorizontal: 10, paddingVertical: 6, borderRadius: 8 }}
                  >
                    <Text style={{ color: '#60A5FA', fontSize: 11, fontWeight: 'bold' }}>Match All</Text>
                  </TouchableOpacity>
                )}
              </View>

              {!boxManifest.already_received && (
                <UniversalScanner
                  value={boxItemScan}
                  onChangeText={setBoxItemScan}
                  onChange={(e) => setBoxItemScan(e?.target?.value ?? e)}
                  onSubmit={(code) => handleScanBoxItem(code)}
                  placeholder="Scan item inside box to verify +1..."
                  icon={ScanBarcode}
                  title="Scan Packed Item"
                  showCamera={true}
                />
              )}

              {(boxManifest.items || []).map((it) => {
                const rowVal = boxItemInputs[it.box_item_id] || { verified_quantity: 0, damaged_quantity: 0 };
                const shortQty = Math.max(0, Number(it.expected_quantity || 0) - Number(rowVal.verified_quantity || 0) - Number(rowVal.damaged_quantity || 0));
                return (
                  <View key={it.box_item_id} style={{ backgroundColor: '#141414', borderRadius: 10, padding: 10, borderWidth: 1, borderColor: '#2A2A2A' }}>
                    <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                      <View style={{ flex: 1, marginRight: 8 }}>
                        <Text style={{ color: '#fff', fontSize: 13, fontWeight: 'bold' }}>{it.product_name}</Text>
                        <Text style={{ color: '#888', fontSize: 10 }}>{it.product_barcode || it.product_sku} · Exp: {it.expiry_date || 'N/A'}</Text>
                      </View>
                      <Text style={{ color: '#60A5FA', fontSize: 11, fontWeight: 'bold' }}>Expected: {it.expected_quantity}</Text>
                    </View>
                    <View style={{ flexDirection: 'row', gap: 8, alignItems: 'center' }}>
                      <View style={{ flex: 1 }}>
                        <Text style={{ color: '#00E676', fontSize: 10, fontWeight: 'bold', marginBottom: 3 }}>Good Qty</Text>
                        <TextInput
                          keyboardType="numeric"
                          value={String(rowVal.verified_quantity ?? 0)}
                          onChangeText={(txt) => setBoxItemInputs((p) => ({
                            ...p,
                            [it.box_item_id]: { ...rowVal, verified_quantity: Math.max(0, parseFloat(txt) || 0) },
                          }))}
                          style={{ backgroundColor: '#222', color: '#00E676', padding: 8, borderRadius: 8, textAlign: 'center', fontWeight: 'bold' }}
                        />
                      </View>
                      <View style={{ flex: 1 }}>
                        <Text style={{ color: '#F87171', fontSize: 10, fontWeight: 'bold', marginBottom: 3 }}>Damaged</Text>
                        <TextInput
                          keyboardType="numeric"
                          value={String(rowVal.damaged_quantity ?? 0)}
                          onChangeText={(txt) => setBoxItemInputs((p) => ({
                            ...p,
                            [it.box_item_id]: { ...rowVal, damaged_quantity: Math.max(0, parseFloat(txt) || 0) },
                          }))}
                          style={{ backgroundColor: '#222', color: '#F87171', padding: 8, borderRadius: 8, textAlign: 'center', fontWeight: 'bold' }}
                        />
                      </View>
                      <View style={{ width: 65, alignItems: 'center' }}>
                        <Text style={{ color: '#FBBF24', fontSize: 10, fontWeight: 'bold' }}>Short</Text>
                        <Text style={{ color: shortQty > 0 ? '#FBBF24' : '#666', fontSize: 15, fontWeight: 'bold', marginTop: 6 }}>{shortQty}</Text>
                      </View>
                    </View>
                  </View>
                );
              })}

              {!boxManifest.already_received && (
                <TouchableOpacity
                  onPress={() => handleConfirmBoxInward(false)}
                  disabled={submittingBox}
                  style={{ backgroundColor: '#00E676', paddingVertical: 12, borderRadius: 10, alignItems: 'center', opacity: submittingBox ? 0.5 : 1 }}
                >
                  <Text style={{ color: '#000', fontSize: 13, fontWeight: 'bold' }}>
                    {submittingBox ? 'Confirming...' : 'Confirm Verified Box & Stage'}
                  </Text>
                </TouchableOpacity>
              )}
            </View>
          )}

          {!boxManifest && incomingBoxes.length > 0 && (
            <View style={{ backgroundColor: '#1A1D24', borderRadius: 12, padding: 12, borderWidth: 1, borderColor: '#2A2A2A', marginTop: 12 }}>
              <Text style={{ color: '#9CA3AF', fontSize: 11, fontWeight: 'bold', textTransform: 'uppercase', marginBottom: 8 }}>
                Pending Incoming Boxes ({incomingBoxes.length})
              </Text>
              {incomingBoxes.map((b) => (
                <TouchableOpacity
                  key={b.id}
                  onPress={() => handleFetchBoxManifest(b.box_barcode)}
                  style={{ backgroundColor: '#141414', borderRadius: 10, padding: 11, marginBottom: 8, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', borderWidth: 1, borderColor: '#27272A' }}
                >
                  <View style={{ flex: 1, marginRight: 8 }}>
                    <Text style={{ color: '#60A5FA', fontSize: 13, fontWeight: 'bold' }}>{b.box_barcode}</Text>
                    <Text style={{ color: '#ccc', fontSize: 11 }}>
                      From {b.source_store_name} · {b.total_items} SKUs ({b.total_units} units)
                    </Text>
                  </View>
                  <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>Open &amp; Verify →</Text>
                </TouchableOpacity>
              ))}
            </View>
          )}
        </ScrollView>
      ) : wmsMode === 'SHELF_PUTAWAY' ? (
        <ScrollView contentContainerStyle={{ padding: 15, paddingBottom: 60 }} keyboardShouldPersistTaps="handled">
          <View style={{ backgroundColor: 'rgba(59, 130, 246, 0.1)', borderWidth: 1, borderColor: '#3B82F6', borderRadius: 12, padding: 12, marginBottom: 12 }}>
            <Text style={{ color: '#60A5FA', fontSize: 13, fontWeight: 'bold', marginBottom: 2 }}>
              Stage 2: Guided Shelf Bin Put-Away
            </Text>
            <Text style={{ color: '#93C5FD', fontSize: 11, lineHeight: 16 }}>
              Scan the product to select it from dock staging, then scan the shelf bin barcode. Stock becomes LIVE immediately upon put-away!
            </Text>
          </View>

          {/* Quick Item Barcode Scanner for Put-Away Queue */}
          <View style={{ backgroundColor: '#1E1E1E', borderRadius: 12, padding: 12, marginBottom: 14, borderWidth: 1, borderColor: '#2A2A2A' }}>
            <Text style={{ color: '#aaa', fontSize: 11, fontWeight: '700', textTransform: 'uppercase', marginBottom: 6 }}>
              Scan Staged Product to Select
            </Text>
            <UniversalScanner
              value={putawayItemSearch}
              onChangeText={setPutawayItemSearch}
              onChange={(e) => setPutawayItemSearch(e?.target?.value ?? e)}
              onSubmit={(code) => handleScanPutawayItem(code)}
              placeholder="Scan item barcode to select..."
              icon={ScanBarcode}
              title="Scan Staged Item"
              showCamera={true}
            />
          </View>

          {loadingPutaway ? (
            <View style={{ alignItems: 'center', paddingVertical: 40 }}>
              <ActivityIndicator size="large" color="#00E676" />
              <Text style={{ color: '#aaa', marginTop: 10, fontSize: 12 }}>Loading Staged Items Queue...</Text>
            </View>
          ) : putawayQueue.length === 0 ? (
            <View style={{ alignItems: 'center', paddingVertical: 50, borderWidth: 1, borderStyle: 'dashed', borderColor: '#333', borderRadius: 16, paddingHorizontal: 20 }}>
              <Check size={40} color="#00E676" style={{ marginBottom: 10 }} />
              <Text style={{ color: '#fff', fontSize: 15, fontWeight: 'bold', textAlign: 'center' }}>All Goods Put Away!</Text>
              <Text style={{ color: '#888', fontSize: 12, textAlign: 'center', marginTop: 4 }}>
                No stock is pending at the receiving dock. Everything is placed on shelves.
              </Text>
            </View>
          ) : (
            <View style={{ gap: 12 }}>
              {putawayQueue.map(item => {
                const isSelected = activePutawayItem?.grn_item_id === item.grn_item_id;
                return (
                  <View 
                    key={item.grn_item_id} 
                    style={{ 
                      backgroundColor: '#1E1E1E', 
                      borderRadius: 14, 
                      padding: 14, 
                      borderWidth: 1, 
                      borderColor: isSelected ? '#00E676' : '#2A2A2A' 
                    }}
                  >
                    <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 6 }}>
                      <View style={{ flex: 1, marginRight: 8 }}>
                        <Text style={{ color: '#fff', fontSize: 14, fontWeight: 'bold' }}>{item.product_name}</Text>
                        <Text style={{ color: '#888', fontSize: 11, fontFamily: 'monospace' }}>Barcode: {item.product_barcode}</Text>
                        <Text style={{ color: '#3B82F6', fontSize: 10, fontWeight: 'bold', marginTop: 2 }}>
                          GRN #{item.grn_number} (Bill #{item.distributor_bill_number})
                        </Text>
                      </View>
                      <View style={{ alignItems: 'flex-end' }}>
                        <View style={{ backgroundColor: 'rgba(59, 130, 246, 0.15)', paddingHorizontal: 8, paddingVertical: 2, borderRadius: 6, marginBottom: 4, borderWidth: 1, borderColor: 'rgba(59, 130, 246, 0.4)' }}>
                          <Text style={{ color: '#60A5FA', fontSize: 10, fontWeight: 'bold' }}>
                            Received: {item.received_quantity}
                          </Text>
                        </View>
                        <View style={{ backgroundColor: 'rgba(234, 179, 8, 0.2)', paddingHorizontal: 8, paddingVertical: 3, borderRadius: 6, borderWidth: 1, borderColor: 'rgba(234, 179, 8, 0.5)' }}>
                          <Text style={{ color: '#FACC15', fontSize: 11, fontWeight: 'bold' }}>
                            To Put Away: {item.remaining_quantity}
                          </Text>
                        </View>
                      </View>
                    </View>

                    <View style={{ flexDirection: 'row', backgroundColor: '#141414', borderRadius: 8, padding: 8, marginVertical: 6, justifyContent: 'space-between' }}>
                      <Text style={{ color: '#aaa', fontSize: 11 }}>Batch MRP: <Text style={{ color: '#fff', fontWeight: 'bold' }}>₹{item.mrp}</Text></Text>
                      <Text style={{ color: '#aaa', fontSize: 11 }}>Cost: <Text style={{ color: '#fff', fontWeight: 'bold' }}>₹{item.purchase_price}</Text></Text>
                      <Text style={{ color: '#aaa', fontSize: 11 }}>Exp: <Text style={{ color: '#fff', fontWeight: 'bold' }}>{item.expiry_date || 'N/A'}</Text></Text>
                    </View>

                    {isSelected ? (
                      <View style={{ marginTop: 8, paddingTop: 8, borderTopWidth: 1, borderTopColor: '#333' }}>
                        {/* Put-Away Quantity Prompt */}
                        <View style={{ backgroundColor: '#141414', padding: 10, borderRadius: 8, marginBottom: 10, borderWidth: 1, borderColor: '#2A2A2A' }}>
                          <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                            <Text style={{ color: '#aaa', fontSize: 12, fontWeight: '600' }}>
                              Quantity to Put Away into Shelf Bin:
                            </Text>
                            <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>
                              (Max: {item.remaining_quantity} units)
                            </Text>
                          </View>
                          <TextInput
                            style={{ backgroundColor: '#222', color: '#00E676', padding: 10, borderRadius: 8, fontSize: 16, fontWeight: 'bold', marginTop: 6 }}
                            keyboardType="numeric"
                            value={putawayQuantity}
                            onChangeText={setPutawayQuantity}
                            placeholder={String(item.remaining_quantity)}
                            placeholderTextColor="#555"
                          />
                          <Text style={{ color: '#888', fontSize: 10, marginTop: 4 }}>
                            Default: {item.remaining_quantity} units (Full received quantity will be placed on shelf).
                          </Text>
                        </View>

                        <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold', marginBottom: 6 }}>
                          Scan Target Shelf Bin Barcode:
                        </Text>
                        <UniversalScanner
                          value={putawayBinBarcode}
                          onChangeText={setPutawayBinBarcode}
                          onChange={(e) => setPutawayBinBarcode(e?.target?.value ?? e)}
                          onSubmit={() => handleConfirmPutaway()}
                          placeholder={item.suggested_bin?.barcode ? `Suggested: ${item.suggested_bin.barcode}` : "Scan shelf bin barcode"}
                          icon={ScanBarcode}
                          title="Scan Shelf Bin"
                          showCamera={true}
                          autoFocus={true}
                        />
                        <View style={{ flexDirection: 'row', gap: 8, marginTop: 10 }}>
                          <TouchableOpacity
                            onPress={() => setActivePutawayItem(null)}
                            style={{ flex: 1, backgroundColor: '#333', paddingVertical: 10, borderRadius: 10, alignItems: 'center' }}
                          >
                            <Text style={{ color: '#fff', fontSize: 12, fontWeight: 'bold' }}>Cancel</Text>
                          </TouchableOpacity>
                          <TouchableOpacity
                            onPress={() => handleQuarantinePutaway('DAMAGED')}
                            disabled={quarantiningPutaway || executingPutaway}
                            style={{ flex: 1, backgroundColor: '#7F1D1D', borderWidth: 1, borderColor: '#EF4444', paddingVertical: 10, borderRadius: 10, alignItems: 'center', opacity: quarantiningPutaway ? 0.5 : 1 }}
                          >
                            <Text style={{ color: '#FCA5A5', fontSize: 11, fontWeight: 'bold' }}>
                              {quarantiningPutaway ? '...' : 'Dmg/Exp'}
                            </Text>
                          </TouchableOpacity>
                          <TouchableOpacity
                            onPress={handleConfirmPutaway}
                            disabled={executingPutaway || (isBinTrackingEnabled && !putawayBinBarcode.trim())}
                            style={{ flex: 2, backgroundColor: '#00E676', paddingVertical: 10, borderRadius: 10, alignItems: 'center', opacity: executingPutaway || (isBinTrackingEnabled && !putawayBinBarcode.trim()) ? 0.5 : 1 }}
                          >
                            <Text style={{ color: '#000', fontSize: 12, fontWeight: 'bold' }}>
                              {executingPutaway
                                ? 'Saving...'
                                : isBinTrackingEnabled
                                  ? `Confirm Put-Away (${putawayQuantity || item.remaining_quantity})`
                                  : `Save & Make Live (${putawayQuantity || item.remaining_quantity})`}
                            </Text>
                          </TouchableOpacity>
                        </View>
                      </View>
                    ) : (
                      <TouchableOpacity
                        onPress={() => {
                          setActivePutawayItem(item);
                          setPutawayQuantity(String(item.remaining_quantity));
                          setPutawayBinBarcode(item.suggested_bin?.barcode || '');
                        }}
                        style={{ backgroundColor: '#2A2A2A', paddingVertical: 8, borderRadius: 8, alignItems: 'center', marginTop: 4 }}
                      >
                        <Text style={{ color: '#00E676', fontSize: 12, fontWeight: 'bold' }}>
                          Select to Put-Away {item.remaining_quantity} Units ({item.suggested_bin?.barcode ? `Suggested: ${item.suggested_bin.barcode}` : 'Scan Shelf Bin'})
                        </Text>
                      </TouchableOpacity>
                    )}
                  </View>
                );
              })}
            </View>
          )}
        </ScrollView>
      ) : !productData ? (
        <ScrollView contentContainerStyle={{ padding: 20, paddingBottom: 60 }} keyboardShouldPersistTaps="handled">
          {/* Active Sourcing Source Banner */}
          <TouchableOpacity
            activeOpacity={0.7}
            onPress={() => setShowVendorModal(true)}
            style={{
              backgroundColor: '#1E1E1E',
              borderWidth: 1,
              borderColor: selectedVendor 
                ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? '#EAB308' : '#3B82F6') 
                : '#333',
              borderRadius: 12,
              padding: 12,
              marginBottom: 16,
              flexDirection: 'row',
              alignItems: 'center',
              justifyContent: 'space-between'
            }}
          >
            <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1, marginRight: 8 }}>
              <View style={{
                width: 34,
                height: 34,
                borderRadius: 8,
                backgroundColor: selectedVendor 
                  ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? 'rgba(234, 179, 8, 0.2)' : 'rgba(59, 130, 246, 0.2)') 
                  : 'rgba(0, 230, 118, 0.15)',
                justifyContent: 'center',
                alignItems: 'center',
                marginRight: 10
              }}>
                {selectedVendor ? (
                  selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? (
                    <Handshake size={18} color="#FACC15" />
                  ) : selectedVendor.vendor_type === 'COMPANY_DISTRIBUTOR' ? (
                    <Building size={18} color="#60A5FA" />
                  ) : (
                    <Truck size={18} color="#34D399" />
                  )
                ) : (
                  <Store size={18} color="#00E676" />
                )}
              </View>
              <View style={{ flex: 1 }}>
                <Text style={{ color: '#888', fontSize: 10, fontWeight: 'bold', textTransform: 'uppercase' }}>
                  Inbound Source / Supplier
                </Text>
                <Text style={{ color: '#fff', fontSize: 13, fontWeight: 'bold' }} numberOfLines={1}>
                  {selectedVendor ? selectedVendor.name : 'Self Purchase (Store Owned)'}
                </Text>
              </View>
            </View>
            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 4, backgroundColor: '#2A2A2A', paddingHorizontal: 8, paddingVertical: 4, borderRadius: 6 }}>
              <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>Change</Text>
              <ChevronDown size={14} color="#00E676" />
            </View>
          </TouchableOpacity>

          <Text style={{ color: '#aaa', marginBottom: 10 }}>
            {canHandleVendorPO
              ? 'Scan PO QR (PO-...), Box QR (BOX-...), or Product Barcode'
              : 'Scan Product Barcode or Box QR (BOX-...)'}
          </Text>
          <View style={{ marginBottom: 20 }}>
            <UniversalScanner
              value={barcode}
              onChangeText={setBarcode}
              onChange={(e) => setBarcode(e?.target?.value ?? e)}
              onSubmit={(val) => handleScan(val)}
              placeholder={canHandleVendorPO ? 'Scan PO QR or Item Barcode' : 'Scan SKU or BOX-... QR'}
              icon={ScanBarcode}
              title="Scan Barcode / QR"
              showCamera={true}
              autoFocus={true}
            />
          </View>

          {canHandleVendorPO && activePo && (
            <View style={{ backgroundColor: '#1E1E1E', borderWidth: 1, borderColor: '#3B82F6', borderRadius: 14, padding: 14, marginBottom: 16 }}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <View>
                  <Text style={{ color: '#60A5FA', fontSize: 13, fontWeight: 'bold' }}>{activePo.po_number}</Text>
                  <Text style={{ color: '#ccc', fontSize: 11 }}>{activePo.vendor?.name || 'Distributor'}</Text>
                </View>
                <TouchableOpacity onPress={() => setActivePo(null)} style={{ backgroundColor: '#2A2A2A', paddingHorizontal: 10, paddingVertical: 4, borderRadius: 6 }}>
                  <Text style={{ color: '#EF4444', fontSize: 11, fontWeight: 'bold' }}>Clear PO</Text>
                </TouchableOpacity>
              </View>
              {(activePo.items || []).map((poIt) => {
                const pending = Math.max(0, (parseFloat(poIt.quantity_ordered) || 0) - (parseFloat(poIt.quantity_received) || 0));
                return (
                  <TouchableOpacity
                    key={poIt.id}
                    disabled={pending <= 0}
                    onPress={() => handleScan(poIt.barcode || poIt.sku || String(poIt.product_id), poIt)}
                    style={{ backgroundColor: '#141414', borderRadius: 8, padding: 10, marginTop: 6, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', opacity: pending <= 0 ? 0.5 : 1 }}
                  >
                    <View style={{ flex: 1, marginRight: 8 }}>
                      <Text style={{ color: '#fff', fontSize: 12, fontWeight: 'bold' }}>{poIt.product_name}</Text>
                      <Text style={{ color: '#888', fontSize: 10 }}>{poIt.barcode || poIt.sku}</Text>
                    </View>
                    <View style={{ alignItems: 'flex-end' }}>
                      <Text style={{ color: pending > 0 ? '#00E676' : '#888', fontSize: 11, fontWeight: 'bold' }}>
                        {pending > 0 ? `Tap: ${pending} due` : 'Received'}
                      </Text>
                      <Text style={{ color: '#666', fontSize: 10 }}>
                        {poIt.quantity_received}/{poIt.quantity_ordered}
                      </Text>
                    </View>
                  </TouchableOpacity>
                );
              })}
            </View>
          )}

          {canHandleVendorPO && !activePo && openPOs.length > 0 && (
            <View style={{ backgroundColor: '#1A1D24', borderWidth: 1, borderColor: '#2A2A2A', borderRadius: 12, padding: 12, marginBottom: 16 }}>
              <Text style={{ color: '#9CA3AF', fontSize: 11, fontWeight: 'bold', textTransform: 'uppercase', marginBottom: 8 }}>
                Open Purchase Orders ({openPOs.length})
              </Text>
              {openPOs.slice(0, 5).map((po) => (
                <TouchableOpacity
                  key={po.id}
                  onPress={() => handleLoadPoByNumber(po.po_number)}
                  style={{ backgroundColor: '#141414', borderRadius: 8, padding: 10, marginBottom: 6, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', borderWidth: 1, borderColor: '#27272A' }}
                >
                  <View style={{ flex: 1 }}>
                    <Text style={{ color: '#60A5FA', fontSize: 12, fontWeight: 'bold' }}>{po.po_number}</Text>
                    <Text style={{ color: '#ccc', fontSize: 11 }} numberOfLines={1}>{po.vendor_name}</Text>
                  </View>
                  <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>{po.items_count} SKUs →</Text>
                </TouchableOpacity>
              ))}
            </View>
          )}
          {loading && (
            <View style={{ alignItems: 'center', marginTop: 20 }}>
              <ActivityIndicator size="large" color="#00E676" />
              <Text style={{ color: '#aaa', marginTop: 10 }}>Fetching product details...</Text>
            </View>
          )}
        </ScrollView>
      ) : (
        <ScrollView contentContainerStyle={{ padding: 20, paddingBottom: 50 }} keyboardShouldPersistTaps="handled">
          <View style={{ flexDirection: 'row', backgroundColor: '#1E1E1E', padding: 15, borderRadius: 15, marginBottom: 20 }}>
            {getFullImageUrl(productData.image_url || productData.image_primary || productData.image) ? (
              <Image source={{ uri: getFullImageUrl(productData.image_url || productData.image_primary || productData.image) }} style={{ width: 80, height: 80, borderRadius: 10, marginRight: 15 }} fadeDuration={0} />
            ) : (
              <View style={{ width: 80, height: 80, borderRadius: 10, backgroundColor: '#333', justifyContent: 'center', alignItems: 'center', marginRight: 15 }}>
                <Package color="#666" size={30} />
              </View>
            )}
            <View style={{ flex: 1, justifyContent: 'center' }}>
              <Text style={{ color: 'white', fontSize: 16, fontWeight: 'bold' }}>{productData.name}</Text>
              {(productData.is_pos_item || String(productData.id || '').startsWith('pos_') || productData.is_loose_item) ? (
                <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginTop: 4 }}>
                  {(productData.is_pos_item || String(productData.id || '').startsWith('pos_')) && (
                    <View style={{ backgroundColor: 'rgba(16,185,129,0.2)', paddingHorizontal: 7, paddingVertical: 2, borderRadius: 6, borderWidth: 1, borderColor: '#10B981' }}>
                      <Text style={{ color: '#34D399', fontSize: 10, fontWeight: 'bold' }}>POS COUNTER ITEM</Text>
                    </View>
                  )}
                  {productData.is_loose_item && (
                    <View style={{ backgroundColor: 'rgba(245,158,11,0.2)', paddingHorizontal: 7, paddingVertical: 2, borderRadius: 6, borderWidth: 1, borderColor: '#F59E0B' }}>
                      <Text style={{ color: '#FBBF24', fontSize: 10, fontWeight: 'bold' }}>LOOSE POS ONLY ({String(productData.unit || 'kg').toUpperCase()})</Text>
                    </View>
                  )}
                </View>
              ) : null}
              <Text style={{ color: '#aaa', fontSize: 12, marginTop: 5 }}>
                SKU: {productData.sku || productData.barcode}
              </Text>
              <Text style={{ color: '#aaa', fontSize: 12 }}>
                {productData.variant_label ? `Variant: ${productData.variant_label} • ` : ''}{productData.weight ? `Weight: ${productData.weight}` : `Unit: ${productData.unit || 'pcs'}`}
              </Text>
            </View>
          </View>

          <View style={{ backgroundColor: '#1E1E1E', padding: 20, borderRadius: 15, gap: 18 }}>
            {/* Sourcing / Supplier Selection Card */}
            <View>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <Text style={{ color: '#aaa', fontSize: 13, fontWeight: 'bold' }}>Procurement / Sourcing Source</Text>
                <View style={{
                  backgroundColor: selectedVendor 
                    ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? 'rgba(234, 179, 8, 0.15)' : 'rgba(59, 130, 246, 0.15)') 
                    : 'rgba(0, 230, 118, 0.15)',
                  paddingHorizontal: 8,
                  paddingVertical: 3,
                  borderRadius: 6,
                  borderWidth: 1,
                  borderColor: selectedVendor 
                    ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? '#EAB308' : '#3B82F6') 
                    : '#00E676'
                }}>
                  <Text style={{
                    fontSize: 10,
                    fontWeight: 'bold',
                    color: selectedVendor 
                      ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? '#FACC15' : '#60A5FA') 
                      : '#00E676'
                  }}>
                    {selectedVendor 
                      ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? 'PARTNER' : selectedVendor.vendor_type === 'COMPANY_DISTRIBUTOR' ? 'DISTRIBUTOR' : 'WHOLESALER') 
                      : 'DIRECT WHOLESALE'}
                  </Text>
                </View>
              </View>

              <TouchableOpacity
                activeOpacity={0.7}
                onPress={() => setShowVendorModal(true)}
                style={{
                  backgroundColor: '#262626',
                  borderRadius: 12,
                  borderWidth: 1,
                  borderColor: selectedVendor ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? '#EAB308' : '#3B82F6') : '#404040',
                  padding: 14,
                  flexDirection: 'row',
                  alignItems: 'center',
                  justifyContent: 'space-between'
                }}
              >
                <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1, marginRight: 10 }}>
                  <View style={{
                    width: 42,
                    height: 42,
                    borderRadius: 10,
                    backgroundColor: selectedVendor 
                      ? (selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? 'rgba(234, 179, 8, 0.2)' : 'rgba(59, 130, 246, 0.2)') 
                      : 'rgba(0, 230, 118, 0.15)',
                    justifyContent: 'center',
                    alignItems: 'center',
                    marginRight: 12
                  }}>
                    {selectedVendor ? (
                      selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER' ? (
                        <Handshake size={22} color="#FACC15" />
                      ) : selectedVendor.vendor_type === 'COMPANY_DISTRIBUTOR' ? (
                        <Building size={22} color="#60A5FA" />
                      ) : (
                        <Truck size={22} color="#34D399" />
                      )
                    ) : (
                      <Store size={22} color="#00E676" />
                    )}
                  </View>

                  <View style={{ flex: 1 }}>
                    <Text style={{ color: '#fff', fontSize: 15, fontWeight: 'bold' }}>
                      {selectedVendor ? selectedVendor.name : 'Direct Wholesale / Store Purchase'}
                    </Text>
                    <Text style={{ color: '#888', fontSize: 11, marginTop: 2 }}>
                      {selectedVendor ? (
                        selectedVendor.vendor_type === 'CONSIGNMENT_PARTNER'
                          ? `Consignment • ${parseFloat(selectedVendor.default_commission_percentage || 0)}% Platform Commission`
                          : selectedVendor.vendor_type === 'COMPANY_DISTRIBUTOR'
                            ? `Company Distributor • ${selectedVendor.credit_period_days || 15} Days Credit Terms`
                            : 'Wholesale Stockist • 100% Store Owned Stock'
                      ) : (
                        'Self Purchase (100% Store-Owned Stock)'
                      )}
                    </Text>
                  </View>
                </View>

                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                  <Text style={{ color: '#00E676', fontSize: 12, fontWeight: '600' }}>Change</Text>
                  <ChevronDown size={18} color="#00E676" />
                </View>
              </TouchableOpacity>
            </View>

            <View>
              <Text style={{ color: '#aaa', marginBottom: 5 }}>
                Total Delivered Quantity {productData?.is_loose_item && !productData?.parent_product ? `(in ${productData?.unit?.toUpperCase() || 'KG'})` : productData?.parent_product ? `(in ${productData?.weight || 'Packs'})` : '(Units / Pcs)'}
              </Text>
              <TextInput
                style={{ backgroundColor: '#2A2A2A', color: 'white', padding: 12, borderRadius: 8, fontSize: 16 }}
                keyboardType="numeric"
                value={totalQuantity}
                onChangeText={setTotalQuantity}
                placeholder={productData?.is_loose_item && !productData?.parent_product ? "e.g. 50 (for 50 kg sack)" : "e.g. 100"}
                placeholderTextColor="#555"
              />
              {productData?.is_loose_item && !productData?.parent_product ? (
                <Text style={{ color: '#00E676', marginTop: 4, fontSize: 11 }}>
                  Bulk commodity: Inbounding {totalQuantity || 'X'} {productData?.unit || 'kg'} shares stock to all pack sizes (50g, 100g, 250g, 500g, 1kg).
                </Text>
              ) : null}
            </View>

            {/* Damaged / Rejected on Delivery Field */}
            <View style={{ backgroundColor: '#1A1414', padding: 12, borderRadius: 10, borderWidth: 1, borderColor: '#3A1E1E' }}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                <Text style={{ color: '#F87171', fontSize: 13, fontWeight: 'bold' }}>
                  Damaged / Broken on Arrival?
                </Text>
                {damagedQuantity && parseFloat(damagedQuantity) > 0 ? (
                  <View style={{ backgroundColor: 'rgba(239, 68, 68, 0.25)', paddingHorizontal: 8, paddingVertical: 2, borderRadius: 6, borderWidth: 1, borderColor: '#EF4444' }}>
                    <Text style={{ color: '#F87171', fontSize: 11, fontWeight: 'bold' }}>
                      {damagedQuantity} Damaged
                    </Text>
                  </View>
                ) : null}
              </View>
              <Text style={{ color: '#94A3B8', fontSize: 11, marginBottom: 8, lineHeight: 15 }}>
                Delivery ke waqt agar koi packet toota ya damaged nikla, to quantity yahan daalein. Damaged stock alag quarantine mein move ho jayega aur shelf par put-away nahi hoga.
              </Text>
              <TextInput
                style={{ backgroundColor: '#2A2A2A', color: '#F87171', padding: 10, borderRadius: 8, fontSize: 15, fontWeight: 'bold' }}
                keyboardType="numeric"
                value={damagedQuantity}
                onChangeText={setDamagedQuantity}
                placeholder="0 (agar koi packet damaged nahi hai)"
                placeholderTextColor="#666"
              />
              {totalQuantity && parseFloat(totalQuantity) > 0 ? (
                <View style={{ marginTop: 8, flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                  <Text style={{ color: '#00E676', fontSize: 12, fontWeight: 'bold' }}>
                    Sound Stock to Put Away: {Math.max(0, (parseFloat(totalQuantity) || 0) - (parseFloat(damagedQuantity) || 0))} units
                  </Text>
                  {parseFloat(damagedQuantity) > 0 ? (
                    <Text style={{ color: '#F87171', fontSize: 11, fontWeight: '600' }}>
                      ({damagedQuantity} in Damaged Bin)
                    </Text>
                  ) : null}
                </View>
              ) : null}
              {parseFloat(damagedQuantity) > 0 ? (
                <View style={{ marginTop: 8, padding: 8, backgroundColor: 'rgba(239, 68, 68, 0.12)', borderRadius: 6, borderWidth: 1, borderColor: '#7F1D1D' }}>
                  <Text style={{ color: '#FCA5A5', fontSize: 11, lineHeight: 16 }}>
                    <Text style={{ fontWeight: 'bold' }}>Action Required:</Text> {damagedQuantity} damaged packet ko direct Store ke <Text style={{ fontWeight: 'bold', color: '#FFF' }}>Damaged Bin (BRS-DMG-BIN)</Text> me drop karein. Ye Put-Away queue me show nahi hoga aur na sale me aayega.
                  </Text>
                </View>
              ) : null}
            </View>

            {selectedVendor?.vendor_type === 'CONSIGNMENT_PARTNER' ? (
              <View style={{ backgroundColor: 'rgba(234, 179, 8, 0.1)', padding: 12, borderRadius: 10, borderWidth: 1, borderColor: 'rgba(234, 179, 8, 0.4)' }}>
                <Text style={{ color: '#FACC15', fontSize: 13, fontWeight: 'bold', marginBottom: 4 }}>
                  Consignment Partner Stock (No Upfront Purchase Price)
                </Text>
                <Text style={{ color: '#D4D4D8', fontSize: 11, lineHeight: 16 }}>
                  {selectedVendor.name} commission ({parseFloat(selectedVendor.default_commission_percentage || 0)}%) settles after sale — no upfront purchase cost required.
                </Text>
              </View>
            ) : (
              <View>
                <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <Text style={{ color: '#aaa' }}>Total Purchase Price (₹)</Text>
                  <TouchableOpacity
                    onPress={() => {
                      const next = !costPending;
                      setCostPending(next);
                      if (next) setTotalPrice('');
                    }}
                    style={{
                      paddingHorizontal: 10,
                      paddingVertical: 4,
                      borderRadius: 8,
                      backgroundColor: costPending ? 'rgba(59, 130, 246, 0.2)' : '#2A2A2A',
                      borderWidth: 1,
                      borderColor: costPending ? '#60A5FA' : '#444',
                    }}
                  >
                    <Text style={{ color: costPending ? '#60A5FA' : '#94A3B8', fontSize: 11, fontWeight: 'bold' }}>
                      {costPending ? 'Challan / Price Pending ON' : 'Skip Cost (Challan Only)'}
                    </Text>
                  </TouchableOpacity>
                </View>
                {costPending ? (
                  <View style={{ backgroundColor: '#1E293B', padding: 10, borderRadius: 8, borderWidth: 1, borderColor: '#334155' }}>
                    <Text style={{ color: '#93C5FD', fontSize: 11 }}>
                      Stock receive ho jayega bina rate ke; Admin/Manager baad me Vendor Invoice se purchase price update kar sakte hain.
                    </Text>
                  </View>
                ) : (
                  <>
                    <TextInput
                      style={{ backgroundColor: '#2A2A2A', color: 'white', padding: 12, borderRadius: 8, fontSize: 16 }}
                      keyboardType="numeric"
                      value={totalPrice}
                      onChangeText={setTotalPrice}
                      placeholder="e.g. 5000"
                      placeholderTextColor="#555"
                    />
                    {totalQuantity && totalPrice ? (
                      <Text style={{ color: '#00E676', marginTop: 5, fontSize: 12 }}>
                        Calculated Cost: ₹{calculatePerPiece()} / {productData?.is_loose_item && !productData?.parent_product ? (productData?.unit || 'kg') : 'piece'}
                      </Text>
                    ) : null}
                  </>
                )}
              </View>
            )}

            <View>
              <Text style={{ color: '#aaa', marginBottom: 5 }}>MRP (₹)</Text>
              <TextInput
                style={{ backgroundColor: '#2A2A2A', color: 'white', padding: 12, borderRadius: 8, fontSize: 16 }}
                keyboardType="numeric"
                value={mrp}
                onChangeText={setMrp}
                placeholder="Enter MRP"
                placeholderTextColor="#555"
              />
              {mrp && !costPending && selectedVendor?.vendor_type !== 'CONSIGNMENT_PARTNER' && parseFloat(calculatePerPiece()) > 0 && parseFloat(mrp) < parseFloat(calculatePerPiece()) ? (
                <Text style={{ color: '#F44336', marginTop: 5, fontSize: 12, fontWeight: 'bold' }}>
                  Loss Alert: Entered MRP (₹{mrp}) is less than purchase cost per piece (₹{calculatePerPiece()})!
                </Text>
              ) : null}
            </View>

            {/* DUAL-MODE EXPIRY / SHELF-LIFE SYSTEM */}
            <View style={{ backgroundColor: '#1E1E1E', borderRadius: 10, padding: 14, borderWidth: 1, borderColor: '#333' }}>
              {/* Section Header */}
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                <Text style={{ color: '#fff', fontSize: 15, fontWeight: '700' }}>
                  Expiry / Shelf Life {productData.is_food ? <Text style={{ color: '#F44336' }}>* (Mandatory)</Text> : <Text style={{ color: '#888' }}>(Optional)</Text>}
                </Text>
                {(expiryDate || mfgDate) ? (
                  <TouchableOpacity 
                    onPress={() => {
                      setExpiryDate('');
                      setMfgDate('');
                      setShelfLifeValue('');
                    }} 
                    style={{ paddingHorizontal: 8, paddingVertical: 2, backgroundColor: '#2A2A2A', borderRadius: 4, borderWidth: 1, borderColor: '#444' }}
                  >
                    <Text style={{ color: '#aaa', fontSize: 11 }}>Clear</Text>
                  </TouchableOpacity>
                ) : null}
              </View>

              {/* Mode Switcher Tabs */}
              <View style={{ flexDirection: 'row', backgroundColor: '#141414', borderRadius: 8, padding: 3, marginBottom: 12 }}>
                <TouchableOpacity
                  onPress={() => setExpiryMode('direct')}
                  style={{
                    flex: 1,
                    paddingVertical: 8,
                    borderRadius: 6,
                    alignItems: 'center',
                    backgroundColor: expiryMode === 'direct' ? '#00E676' : 'transparent',
                  }}
                >
                  <Text style={{
                    color: expiryMode === 'direct' ? '#000' : '#888',
                    fontWeight: 'bold',
                    fontSize: 13,
                  }}>
                    Direct Expiry
                  </Text>
                </TouchableOpacity>

                <TouchableOpacity
                  onPress={() => setExpiryMode('mfg')}
                  style={{
                    flex: 1,
                    paddingVertical: 8,
                    borderRadius: 6,
                    alignItems: 'center',
                    backgroundColor: expiryMode === 'mfg' ? '#00E676' : 'transparent',
                  }}
                >
                  <Text style={{
                    color: expiryMode === 'mfg' ? '#000' : '#888',
                    fontWeight: 'bold',
                    fontSize: 13,
                  }}>
                    MFD + Best Before
                  </Text>
                </TouchableOpacity>
              </View>

              {/* MODE 1: DIRECT EXPIRY */}
              {expiryMode === 'direct' ? (
                <InlineDatePicker
                  selectedDate={expiryDate}
                  onSelectDate={(d) => setExpiryDate(d)}
                  isMfgMode={false}
                  title="Direct Product Expiry Date"
                  allowClear={!productData?.is_food}
                  onClear={() => setExpiryDate('')}
                />
              ) : (
                /* --- MODE 2: MFD + BEST BEFORE --- */
                <View>
                  {/* 1. MFD Inline Picker */}
                  <InlineDatePicker
                    selectedDate={mfgDate}
                    onSelectDate={(d) => handleSelectMfgDate(d)}
                    isMfgMode={true}
                    title="Step 1: Manufacturing Date (MFD / PKD)"
                    allowClear={true}
                    onClear={() => {
                      setMfgDate('');
                      setExpiryDate('');
                    }}
                  />

                  {/* 2. Shelf Life / Best Before Value */}
                  <Text style={{ color: '#aaa', fontSize: 12, fontWeight: '600', marginTop: 10, marginBottom: 6 }}>
                    Step 2: Best Before Period (Shelf Life)
                  </Text>
                  <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginBottom: 8 }}>
                    {[
                      { label: '1 Month', val: 1, unit: 'months' },
                      { label: '3 Months', val: 3, unit: 'months' },
                      { label: '6 Months', val: 6, unit: 'months' },
                      { label: '9 Months', val: 9, unit: 'months' },
                      { label: '12 Months', val: 12, unit: 'months' },
                      { label: '24 Months', val: 24, unit: 'months' },
                      { label: '30 Days', val: 30, unit: 'days' },
                      { label: '45 Days', val: 45, unit: 'days' },
                    ].map((item) => {
                      const isSelected = String(shelfLifeValue) === String(item.val) && shelfLifeUnit === item.unit;
                      return (
                        <TouchableOpacity
                          key={item.label}
                          onPress={() => handleSelectShelfLife(item.val, item.unit)}
                          style={{
                            backgroundColor: isSelected ? '#00E67625' : '#252525',
                            borderColor: isSelected ? '#00E676' : '#444',
                            borderWidth: 1,
                            paddingHorizontal: 10,
                            paddingVertical: 6,
                            borderRadius: 6
                          }}
                        >
                          <Text style={{ color: isSelected ? '#00E676' : '#bbb', fontSize: 12, fontWeight: isSelected ? 'bold' : '600' }}>
                            {item.label}
                          </Text>
                        </TouchableOpacity>
                      );
                    })}
                  </View>

                  {/* Custom Shelf Life Input */}
                  <View style={{ flexDirection: 'row', gap: 8, alignItems: 'center', marginTop: 4 }}>
                    <TextInput
                      style={{
                        flex: 1,
                        backgroundColor: '#2A2A2A',
                        color: 'white',
                        padding: 10,
                        borderRadius: 8,
                        fontSize: 14,
                        borderWidth: 1,
                        borderColor: '#444'
                      }}
                      keyboardType="numeric"
                      placeholder="Custom period (e.g. 6)"
                      placeholderTextColor="#555"
                      value={shelfLifeValue}
                      onChangeText={(v) => handleSelectShelfLife(v, shelfLifeUnit)}
                    />
                    <View style={{ flexDirection: 'row', gap: 4 }}>
                      {['months', 'days', 'years'].map((u) => (
                        <TouchableOpacity
                          key={u}
                          onPress={() => handleSelectShelfLife(shelfLifeValue, u)}
                          style={{
                            backgroundColor: shelfLifeUnit === u ? '#00E67625' : '#2A2A2A',
                            borderColor: shelfLifeUnit === u ? '#00E676' : '#444',
                            borderWidth: 1,
                            paddingHorizontal: 8,
                            paddingVertical: 10,
                            borderRadius: 8
                          }}
                        >
                          <Text style={{ color: shelfLifeUnit === u ? '#00E676' : '#888', fontSize: 12, fontWeight: 'bold' }}>
                            {u.slice(0, 2).toUpperCase()}
                          </Text>
                        </TouchableOpacity>
                      ))}
                    </View>
                  </View>

                  {/* 3. Automatic Expiry Calculation Result Banner */}
                  {expiryDate ? (
                    <View style={{ backgroundColor: '#00E67615', borderColor: '#00E676', borderWidth: 1, borderRadius: 8, padding: 12, marginTop: 12 }}>
                      <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                        <View style={{ width: 8, height: 8, borderRadius: 4, backgroundColor: '#00E676' }} />
                        <Text style={{ color: '#00E676', fontSize: 14, fontWeight: 'bold' }}>
                          Auto-Calculated Expiry: {formatReadableDate(expiryDate)} ({formatDateToIndian(expiryDate)})
                        </Text>
                      </View>
                      <Text style={{ color: '#bbb', fontSize: 12, marginTop: 3 }}>
                        Formula: MFD ({formatDateToIndian(mfgDate)}) + {shelfLifeValue} {shelfLifeUnit} = Expiry ({formatDateToIndian(expiryDate)})
                      </Text>
                    </View>
                  ) : (
                    <View style={{ backgroundColor: '#252525', borderRadius: 8, padding: 10, marginTop: 10 }}>
                      <Text style={{ color: '#888', fontSize: 11, textAlign: 'center' }}>
                        Select Manufacturing Date and Shelf Life to calculate Expiry Date automatically.
                      </Text>
                    </View>
                  )}
                </View>
              )}
            </View>

            {/* RECEIVING DESTINATION: POS COUNTER DIRECT vs STAGE 1 DOCK vs INSTANT PUTAWAY */}
            {(productData?.is_pos_item || String(productData?.id || '').startsWith('pos_')) ? (
              <View style={{ backgroundColor: 'rgba(16,185,129,0.1)', borderRadius: 12, padding: 12, borderWidth: 1, borderColor: '#10B981' }}>
                <Text style={{ color: '#34D399', fontSize: 13, fontWeight: '700' }}>
                  POS Counter Stock (Direct POS Inventory)
                </Text>
                <Text style={{ color: '#A7F3D0', fontSize: 11, marginTop: 3 }}>
                  Stock sidha POS Counter Inventory aur FIFO batch me add hoga (warehouse Bin scan ki zaroorat nahi). Loose items bhi POS counter par seedha sell honge.
                </Text>
              </View>
            ) : (
            <View style={{ backgroundColor: '#1E1E1E', borderRadius: 12, padding: 12, borderWidth: 1, borderColor: directPutawayEnabled ? '#00E676' : '#333' }}>
              <TouchableOpacity
                activeOpacity={0.8}
                onPress={() => {
                  const next = !directPutawayEnabled;
                  setDirectPutawayEnabled(next);
                  if (!next) {
                    setBinLocation('');
                  } else if (!binLocation && productData.suggested_bin) {
                    setBinLocation(productData.suggested_bin);
                  }
                }}
                style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: directPutawayEnabled ? 10 : 6 }}
              >
                <View style={{ flex: 1, marginRight: 10 }}>
                  <Text style={{ color: '#fff', fontSize: 13, fontWeight: '700' }}>
                    {directPutawayEnabled ? 'Instant Putaway to Shelf (Direct)' : 'Stage 1: Receive into Dock Staging (Default)'}
                  </Text>
                  <Text style={{ color: '#aaa', fontSize: 11, marginTop: 2 }}>
                    {directPutawayEnabled
                      ? 'Skips Dock queue and makes stock live immediately in the scanned bin.'
                      : 'Logs GRN + bill in Dock Staging first; shelve in Shelf Put-Away tab.'}
                  </Text>
                </View>
                <View style={{
                  paddingHorizontal: 10,
                  paddingVertical: 5,
                  borderRadius: 8,
                  backgroundColor: directPutawayEnabled ? '#00E676' : '#2A2A2A',
                  borderWidth: 1,
                  borderColor: directPutawayEnabled ? '#00E676' : '#444'
                }}>
                  <Text style={{ color: directPutawayEnabled ? '#000' : '#ccc', fontSize: 11, fontWeight: 'bold' }}>
                    {directPutawayEnabled ? 'Direct ON' : 'Use Direct'}
                  </Text>
                </View>
              </TouchableOpacity>

              {directPutawayEnabled ? (
                !isBinTrackingEnabled ? (
                  <View style={{ backgroundColor: 'rgba(0, 230, 118, 0.12)', borderColor: 'rgba(0, 230, 118, 0.35)', borderWidth: 1, borderRadius: 10, padding: 12 }}>
                    <Text style={{ color: '#00E676', fontSize: 12, fontWeight: 'bold' }}>Auto-Live Floor Mode (No Bin Scan Required)</Text>
                    <Text style={{ color: '#cbd5e1', fontSize: 11, marginTop: 3 }}>
                      Rack/bin tracking is turned OFF for this store. Received stock goes straight onto the store floor and is immediately sellable.
                    </Text>
                  </View>
                ) : (
                <>
                  <UniversalScanner
                    value={binLocation}
                    onChangeText={(val) => setBinLocation(val.toUpperCase())}
                    onChange={(e) => setBinLocation((e?.target?.value ?? e).toUpperCase())}
                    onSubmit={(val) => {
                      const code = (typeof val === 'string' ? val : binLocation).trim().toUpperCase();
                      setBinLocation(code);
                    }}
                    placeholder="Scan Bin Barcode (e.g. BRS-A-1-A-1)"
                    icon={Box}
                    title="Scan Bin Location Barcode"
                    showCamera={true}
                    autoCapitalize="characters"
                    id="inbound-bin-scanner"
                  />

                  <View style={{ flexDirection: 'row', alignItems: 'flex-start', marginTop: 8 }}>
                    <Info size={14} color={productData.suggested_bin ? '#00E676' : '#FF9800'} style={{ marginTop: 2 }} />
                    <View style={{ marginLeft: 6, flex: 1 }}>
                      <Text style={{ color: '#ccc', fontSize: 12 }}>
                        {productData.suggested_bin
                          ? `Previous Shelf Bin: ${productData.suggested_bin}. Scan any secondary bin if full.`
                          : 'Scan or enter a target shelf bin barcode (e.g. BRS-A-1-A-1).'}
                      </Text>
                      {productData.suggested_bin && binLocation !== productData.suggested_bin && (
                        <TouchableOpacity
                          onPress={() => setBinLocation(productData.suggested_bin)}
                          style={{ marginTop: 4, alignSelf: 'flex-start' }}
                        >
                          <Text style={{ color: '#00E676', fontSize: 12, fontWeight: 'bold', textDecorationLine: 'underline' }}>
                            Tap to use suggested bin ({productData.suggested_bin})
                          </Text>
                        </TouchableOpacity>
                      )}
                    </View>
                  </View>
                </>
                )
              ) : (
                productData.suggested_bin ? (
                  <Text style={{ color: '#888', fontSize: 11, marginTop: 2 }}>
                    Stage 2 suggested shelf bin: {productData.suggested_bin}
                  </Text>
                ) : null
              )}
            </View>
            )}

            <View style={{ flexDirection: 'row', gap: 10, marginTop: 10 }}>
              <TouchableOpacity
                style={{
                  flex: 1,
                  backgroundColor: '#2A2A2A',
                  borderWidth: 1,
                  borderColor: '#444',
                  flexDirection: 'row',
                  justifyContent: 'center',
                  alignItems: 'center',
                  padding: 15,
                  borderRadius: 10
                }}
                onPress={handleBackToScan}
                disabled={submitLoading}
              >
                <RotateCcw color="#EF4444" size={18} style={{ marginRight: 8 }} />
                <Text style={{ color: '#EF4444', fontSize: 14, fontWeight: 'bold' }}>Clear / Next</Text>
              </TouchableOpacity>

              <TouchableOpacity
                style={{
                  flex: 2,
                  backgroundColor: '#00E676',
                  flexDirection: 'row',
                  justifyContent: 'center',
                  alignItems: 'center',
                  padding: 15,
                  borderRadius: 10
                }}
                onPress={handleSubmit}
                disabled={submitLoading}
              >
                {submitLoading ? <ActivityIndicator color="black" /> : (
                  <>
                    <Save color="black" size={20} style={{ marginRight: 8 }} />
                    <Text style={{ color: 'black', fontSize: 15, fontWeight: 'bold' }}>Save & Next SKU</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          </View>
        </ScrollView>
      )}

      <VendorSelectorModal
        visible={showVendorModal}
        onClose={() => setShowVendorModal(false)}
        vendorSearch={vendorSearch}
        onVendorSearchChange={setVendorSearch}
        partnersList={partnersList}
        distributorsList={distributorsList}
        wholesalersList={wholesalersList}
        canHandleVendorPO={canHandleVendorPO}
        selectedVendorId={selectedVendorId}
        onSelectVendor={setSelectedVendorId}
      />
    </SafeAreaView>
  );
}
