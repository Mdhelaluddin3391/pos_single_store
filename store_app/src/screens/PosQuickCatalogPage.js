import React, { useState, useEffect } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  ScrollView,
  TextInput,
  ActivityIndicator,
  StyleSheet,
  KeyboardAvoidingView,
  Platform,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  Barcode,
  Plus,
  Save,
  CheckCircle2,
  AlertCircle,
  Tag,
  Calendar,
  Search,
  RefreshCw,
  ArrowLeft,
  Package,
  Sparkles,
} from 'lucide-react-native';
import UniversalScanner from '../components/UniversalScanner';
import InlineDatePicker, { formatDateToISO } from '../components/InlineDatePicker';
import { api } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import { playScanBeep, playScanError } from '../utils/soundService';
import { extractErrorMessage, safeTrim } from '../features/catalog/catalogOptions';
import SearchableTaxonomyPickerModal from '../features/catalog/SearchableTaxonomyPickerModal';
import { resolveStoreAppAccess } from '../config/rbac';

const UNITS = ['pcs', 'kg', 'g', 'pack', 'L', 'ml'];
const LOOSE_UNITS = new Set(['kg', 'g', 'L', 'ml']);
const GST_SLABS = ['0', '5', '12', '18'];

const LOOSE_PRESETS = [
  { label: 'Rice / Chawal', name: 'Basmati Rice', unit: 'kg', keywords: 'basmati, rice, chawal, loose, kg' },
  { label: 'Atta', name: 'Chakki Fresh Atta', unit: 'kg', keywords: 'atta, wheat, flour, gehu, loose, kg' },
  { label: 'Toor Dal', name: 'Arhar Toor Dal', unit: 'kg', keywords: 'dal, arhar, toor, pulses, loose, kg' },
  { label: 'Sugar / Cheeni', name: 'Refined Sugar', unit: 'kg', keywords: 'sugar, cheeni, chini, sakkar, loose, kg' },
  { label: 'Oil / Tel', name: 'Mustard Oil', unit: 'L', keywords: 'oil, tel, mustard, sarson, loose, liter' },
  { label: 'Paneer', name: 'Fresh Malai Paneer', unit: 'kg', keywords: 'paneer, dairy, fresh, loose, kg' },
];

const formatLooseItemTitle = (rawName, targetUnit) => {
  const clean = safeTrim(rawName).replace(/\s*\(loose[^)]*\)\s*/gi, '').trim();
  if (!clean) return '';
  return `${clean} (Loose / ${targetUnit || 'kg'})`;
};

const generatePosKeywords = (rawName, targetUnit, looseFlag) => {
  const synMap = {
    rice: ['chawal', 'basmati'],
    atta: ['flour', 'gehu', 'wheat'],
    dal: ['pulses', 'arhar', 'toor'],
    sugar: ['cheeni', 'chini'],
    oil: ['tel'],
    jaggery: ['gud', 'gur'],
    milk: ['doodh'],
  };
  const words = [rawName, looseFlag ? 'loose' : '', targetUnit]
    .filter(Boolean)
    .join(' ')
    .toLowerCase()
    .split(/[\s,()/-]+/)
    .map((w) => w.trim())
    .filter((w) => w.length >= 2);
  const out = [];
  const seen = new Set();
  words.forEach((w) => {
    if (!seen.has(w)) {
      seen.add(w);
      out.push(w);
    }
    (synMap[w] || []).forEach((s) => {
      if (!seen.has(s)) {
        seen.add(s);
        out.push(s);
      }
    });
  });
  return out.slice(0, 12).join(', ');
};

const getFutureDateStr = (months) => {
  const d = new Date();
  d.setMonth(d.getMonth() + months);
  return d.toISOString().slice(0, 10);
};

export default function PosQuickCatalogPage({ navigation, route }) {
  const user = useAuthStore((s) => s.user);
  const access = resolveStoreAppAccess(user);
  const showToast = useToastStore((s) => s.showToast);

  const [scanQuery, setScanQuery] = useState('');
  const [lookingUp, setLookingUp] = useState(false);
  const [saving, setSaving] = useState(false);

  const [categories, setCategories] = useState([]);
  const [brands, setBrands] = useState([]);
  const [vendors, setVendors] = useState([]);
  const [pickerModalMode, setPickerModalMode] = useState(null); // null | 'category' | 'brand' | 'vendor'
  const [foundItem, setFoundItem] = useState(null);
  const [showForm, setShowForm] = useState(false);
  const [addStockNow, setAddStockNow] = useState(false);
  const [lastSaved, setLastSaved] = useState(null);

  const [name, setName] = useState('');
  const [barcode, setBarcode] = useState('');
  const [purchasePrice, setPurchasePrice] = useState('');
  const [sellingPrice, setSellingPrice] = useState('');
  const [mrp, setMrp] = useState('');
  const [quantity, setQuantity] = useState('1');
  const [unit, setUnit] = useState('pcs');
  const [isLooseItem, setIsLooseItem] = useState(false);
  const [expiryDate, setExpiryDate] = useState('');
  const [gstRate, setGstRate] = useState('0');
  const [categoryId, setCategoryId] = useState('');
  const [brandId, setBrandId] = useState('');
  const [vendorId, setVendorId] = useState('');
  const [searchKeywords, setSearchKeywords] = useState('');

  // Store POS Items Searchable Directory
  const [posItems, setPosItems] = useState([]);
  const [posListLoading, setPosListLoading] = useState(false);
  const [posListQuery, setPosListQuery] = useState('');

  const fetchStorePosItems = async (q = posListQuery) => {
    setPosListLoading(true);
    try {
      const rows = await api.inventory.getPosItems(q);
      setPosItems(Array.isArray(rows) ? rows : []);
    } catch {
      setPosItems([]);
    } finally {
      setPosListLoading(false);
    }
  };

  useEffect(() => {
    const t = setTimeout(() => {
      fetchStorePosItems(posListQuery);
    }, 220);
    return () => clearTimeout(t);
  }, [posListQuery]);

  useEffect(() => {
    Promise.all([
      api.catalog.getAdminCategories().catch(() => []),
      api.catalog.getBrands().catch(() => []),
      api.vendors.getActive().catch(() => []),
    ]).then(([cats, brs, vends]) => {
      setCategories(Array.isArray(cats) ? cats : cats?.results || []);
      setBrands(Array.isArray(brs) ? brs : brs?.results || []);
      setVendors(Array.isArray(vends) ? vends : vends?.results || []);
    });
  }, []);

  const handleCreateBrand = async (brandName) => {
    const created = await api.catalog.createBrand({ name: brandName });
    if (created && created.id) {
      setBrands((prev) => {
        const exists = prev.some((b) => String(b.id) === String(created.id));
        return exists ? prev : [...prev, created].sort((a, b) => (a.name || '').localeCompare(b.name || ''));
      });
      showToast(`Brand "${created.name}" ready`, 'success');
    }
    return created;
  };

  const handleCreateCategory = async (catName, extra = {}) => {
    const created = await api.catalog.createCategory({ name: catName, ...extra });
    if (created && created.id) {
      setCategories((prev) => (prev.some((c) => String(c.id) === String(created.id)) ? prev : [...prev, created]));
      showToast(`Category "${created.name}" created`, 'success');
    }
    return created;
  };

  const applyAutoLooseHelper = (baseTitle = null, targetUnit = null, presetKw = null) => {
    const u = targetUnit || (LOOSE_UNITS.has(unit) ? unit : 'kg');
    const cleanBase = safeTrim(baseTitle ?? name) || 'Counter Loose Item';
    setUnit(u);
    setIsLooseItem(true);
    setName(formatLooseItemTitle(cleanBase, u));
    setSearchKeywords(presetKw || generatePosKeywords(cleanBase, u, true));
  };

  const resetForm = (seedBarcode = '') => {
    setLastSaved(null);
    setFoundItem(null);
    setAddStockNow(false);
    setName('');
    setBarcode(seedBarcode);
    setPurchasePrice('');
    setSellingPrice('');
    setMrp('');
    setQuantity('1');
    setUnit('pcs');
    setIsLooseItem(false);
    setExpiryDate('');
    setGstRate('0');
    setCategoryId('');
    setBrandId('');
    setVendorId('');
    setSearchKeywords('');
    setShowForm(true);
  };

  useEffect(() => {
    const prefill = safeTrim(route?.params?.prefillBarcode);
    if (prefill) {
      setScanQuery(prefill);
      resetForm(prefill);
    }
  }, [route?.params?.prefillBarcode]);

  const handleBarcodeLookup = async (rawCode) => {
    const code = safeTrim(rawCode || scanQuery);
    if (!code) {
      showToast('Scan or enter a barcode first', 'error');
      return;
    }

    setLookingUp(true);
    setFoundItem(null);
    setLastSaved(null);
    try {
      const data = await api.inventory.getPosBarcodeDetails(code);
      if (data && data.id) {
        playScanBeep();
        setFoundItem(data);
        setAddStockNow(true);
        setName(data.name || '');
        setBarcode(data.barcode || code);
        setPurchasePrice(data.cost_price ? String(data.cost_price) : '');
        setSellingPrice(data.store_price || data.price ? String(data.store_price || data.price) : '');
        setMrp(data.mrp ? String(data.mrp) : '');
        setQuantity('1');
        setUnit(data.unit || 'pcs');
        setIsLooseItem(Boolean(data.is_loose_item));
        setGstRate(data.gst_rate != null ? String(parseFloat(data.gst_rate)) : '0');
        setVendorId(data.vendor_id ? String(data.vendor_id) : '');
        setSearchKeywords(data.search_keywords || '');
        setExpiryDate('');
        setShowForm(true);
        showToast(`Found in catalog: ${data.name}`, 'info');
      }
    } catch (err) {
      if (err?.response?.status === 404) {
        playScanError();
        resetForm(code);
        showToast('Not in catalog — fill quick POS details to add', 'info');
      } else {
        showToast(extractErrorMessage(err, 'Lookup failed'), 'error');
      }
    } finally {
      setLookingUp(false);
    }
  };

  const handleSave = async () => {
    if (saving) return;
    if (!foundItem && !safeTrim(name)) {
      showToast('Product name is required', 'error');
      return;
    }
    const spNum = parseFloat(sellingPrice);
    const ppNum = addStockNow ? parseFloat(purchasePrice || '0') : 0;
    const qtyNum = addStockNow ? parseFloat(quantity || '0') : 0;
    const mrpNum = safeTrim(mrp) ? parseFloat(mrp) : spNum;

    if (!Number.isFinite(spNum) || spNum <= 0) {
      showToast('Enter a valid selling price (> ₹0)', 'error');
      return;
    }
    if (!Number.isFinite(mrpNum) || mrpNum < 0) {
      showToast('Enter a valid MRP', 'error');
      return;
    }
    if (addStockNow && (!Number.isFinite(ppNum) || ppNum < 0)) {
      showToast('Enter a valid purchase price', 'error');
      return;
    }
    if (addStockNow && (!Number.isFinite(qtyNum) || qtyNum < 0)) {
      showToast('Quantity cannot be negative', 'error');
      return;
    }

    setSaving(true);
    try {
      const payload = {
        name: safeTrim(name),
        barcode: safeTrim(barcode),
        purchase_price: ppNum.toFixed(2),
        selling_price: spNum.toFixed(2),
        mrp: mrpNum.toFixed(2),
        quantity: qtyNum,
        unit,
        is_loose_item: Boolean(isLooseItem),
        gst_rate: parseFloat(gstRate || '0') || 0,
        expiry_date: addStockNow && safeTrim(expiryDate) ? safeTrim(expiryDate) : undefined,
        category_id: categoryId || undefined,
        brand_id: brandId || undefined,
        vendor_id: vendorId || undefined,
        search_keywords: safeTrim(searchKeywords),
        allow_existing: Boolean(foundItem),
        is_pos_item: Boolean(foundItem?.is_pos_item),
        item_source: foundItem?.item_source || 'POS_ITEM',
        product_id: foundItem?.product_id || foundItem?.id,
      };

      const res = await api.inventory.quickPosOnboard(payload);
      playScanBeep();
      showToast(res?.message || 'POS item saved', 'success');
      setLastSaved({
        name: res?.product?.name || safeTrim(name),
        barcode: res?.barcode || res?.product?.barcode || safeTrim(barcode),
        stockAdded: addStockNow && qtyNum > 0,
        message: res?.message,
      });
      setScanQuery('');
      setFoundItem(null);
      setShowForm(false);
      fetchStorePosItems(posListQuery);
    } catch (err) {
      playScanError();
      showToast(extractErrorMessage(err, 'Could not save POS item'), 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleEditPosItem = (item) => {
    if (!item) return;
    setFoundItem({
      id: `pos_${item.id}`,
      pos_item_id: item.id,
      is_pos_item: true,
      item_source: 'POS_ITEM',
      name: item.name,
      barcode: item.barcode,
      available_stock: item.stock_quantity,
      unit: item.unit || 'pcs',
      sku_status: 'POS_ONLY',
    });
    setAddStockNow(false);
    setName(item.name || '');
    setBarcode(item.barcode || '');
    setPurchasePrice(item.purchase_cost ? String(item.purchase_cost) : '');
    setSellingPrice(item.selling_price ? String(item.selling_price) : '');
    setMrp(item.mrp ? String(item.mrp) : '');
    setQuantity('1');
    setUnit(item.unit || 'pcs');
    setIsLooseItem(Boolean(item.is_loose_item));
    setGstRate(item.gst_rate != null ? String(parseFloat(item.gst_rate)) : '0');
    setCategoryId(item.category ? String(item.category) : '');
    setBrandId(item.brand ? String(item.brand) : '');
    setVendorId(item.vendor ? String(item.vendor) : '');
    setSearchKeywords(item.search_keywords || '');
    setExpiryDate('');
    setLastSaved(null);
    setShowForm(true);
  };

  return (
    <SafeAreaView style={styles.safeArea}>
      <View style={styles.header}>
        <View style={{ flexDirection: 'row', alignItems: 'center', flex: 1 }}>
          {navigation.canGoBack() && (
            <TouchableOpacity onPress={() => navigation.goBack()} style={styles.backBtn}>
              <ArrowLeft size={20} color="#E2E8F0" />
            </TouchableOpacity>
          )}
          <View style={{ flex: 1 }}>
            <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
              <Tag size={18} color="#00E676" />
              <Text style={styles.headerTitle}>POS Quick Studio</Text>
            </View>
            <Text style={styles.headerSub}>Scan unknown items, add price, expiry &amp; keywords for instant billing</Text>
          </View>
        </View>

        <TouchableOpacity
          onPress={() => resetForm('')}
          style={styles.headerAddBtn}
          activeOpacity={0.85}
        >
          <Plus size={16} color="#000" />
          <Text style={styles.headerAddBtnText}>Quick Add</Text>
        </TouchableOpacity>
      </View>

      <KeyboardAvoidingView
        style={{ flex: 1 }}
        behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      >
        <ScrollView
          style={{ flex: 1 }}
          contentContainerStyle={{ padding: 14, paddingBottom: 70 }}
          keyboardShouldPersistTaps="handled"
        >
          <View style={{ marginBottom: 14 }}>
            <UniversalScanner
              value={scanQuery}
              onChangeText={setScanQuery}
              onSubmit={(code) => handleBarcodeLookup(code)}
              placeholder="Scan barcode to check or quick-add POS item..."
              icon={Barcode}
              autoFocus={false}
            />
          </View>

          {lookingUp && (
            <View style={styles.centerBox}>
              <ActivityIndicator size="large" color="#00E676" />
              <Text style={styles.loadingText}>Checking store catalog &amp; stock...</Text>
            </View>
          )}

          {!lookingUp && !showForm && lastSaved && (
            <View style={styles.emptyCard}>
              <View style={styles.emptyIconBox}>
                <CheckCircle2 size={32} color="#00E676" />
              </View>
              <Text style={styles.emptyTitle}>{lastSaved.name}</Text>
              <Text style={styles.emptySub}>
                {lastSaved.message || 'POS item saved.'}
                {lastSaved.barcode ? `\nBarcode: ${lastSaved.barcode}` : ''}
              </Text>
              {lastSaved.barcode ? (
                <TouchableOpacity
                  onPress={() =>
                    navigation.navigate('Main', {
                      screen: 'Inbound',
                      params: { prefillBarcode: lastSaved.barcode },
                    })
                  }
                  style={[styles.emptyBtn, { width: '100%', justifyContent: 'center', marginBottom: 10 }]}
                  activeOpacity={0.85}
                >
                  <Package size={16} color="#000" style={{ marginRight: 6 }} />
                  <Text style={styles.emptyBtnText}>Inbound Now (Purchase, Stock &amp; Expiry)</Text>
                </TouchableOpacity>
              ) : null}
              <TouchableOpacity
                onPress={() => resetForm('')}
                style={[styles.emptyBtn, { backgroundColor: '#1E293B', borderWidth: 1, borderColor: '#334155', width: '100%', justifyContent: 'center' }]}
                activeOpacity={0.85}
              >
                <Plus size={16} color="#F8FAFC" style={{ marginRight: 6 }} />
                <Text style={[styles.emptyBtnText, { color: '#F8FAFC' }]}>Register Another POS Item</Text>
              </TouchableOpacity>
            </View>
          )}

          {!lookingUp && !showForm && !lastSaved && (
            <View style={styles.emptyCard}>
              <View style={styles.emptyIconBox}>
                <Package size={32} color="#00E676" />
              </View>
              <Text style={styles.emptyTitle}>Fast Counter Item Entry</Text>
              <Text style={styles.emptySub}>
                Pehle item register karein (Name, Selling Price &amp; Keywords), phir baad me Inbound tab se Purchase Price, Stock aur Expiry Date add kar sakte hain — online customer app par show nahi hoga.
              </Text>
              <TouchableOpacity
                onPress={() => resetForm('')}
                style={styles.emptyBtn}
                activeOpacity={0.85}
              >
                <Plus size={16} color="#000" style={{ marginRight: 6 }} />
                <Text style={styles.emptyBtnText}>Register New POS Item</Text>
              </TouchableOpacity>
            </View>
          )}

          {!lookingUp && !showForm && (
            <View style={{ marginTop: 14 }}>
              <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 }}>
                <Text style={{ color: '#F8FAFC', fontSize: 14, fontWeight: '700' }}>
                  Store POS &amp; Loose Items ({posItems.length})
                </Text>
                <TouchableOpacity onPress={() => fetchStorePosItems(posListQuery)}>
                  <Text style={{ color: '#00E676', fontSize: 12, fontWeight: '600' }}>Refresh</Text>
                </TouchableOpacity>
              </View>

              <TextInput
                style={styles.input}
                value={posListQuery}
                onChangeText={setPosListQuery}
                placeholder="Search POS items by name, keyword (e.g. chawal) or barcode..."
                placeholderTextColor="#64748B"
              />

              {posListLoading ? (
                <View style={{ paddingVertical: 20, alignItems: 'center' }}>
                  <ActivityIndicator size="small" color="#00E676" />
                </View>
              ) : posItems.length === 0 ? (
                <View style={[styles.formCard, { alignItems: 'center', paddingVertical: 20 }]}>
                  <Text style={{ color: '#94A3B8', fontSize: 12, textAlign: 'center' }}>
                    No new POS-only items added yet. Scan any existing store barcode above to restock/update it, or tap &quot;+ Add New&quot; for a new counter/loose item.
                  </Text>
                </View>
              ) : (
                posItems.map((it) => (
                  <View
                    key={it.id}
                    style={{
                      backgroundColor: '#1E1E1E',
                      borderRadius: 12,
                      padding: 12,
                      borderWidth: 1,
                      borderColor: '#2D2D2D',
                      marginBottom: 10,
                    }}
                  >
                    <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                      <View style={{ flex: 1 }}>
                        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                          <Text style={{ color: '#FFFFFF', fontSize: 14, fontWeight: '700' }}>{it.name}</Text>
                          {it.is_loose_item ? (
                            <View style={{ backgroundColor: 'rgba(245,158,11,0.16)', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 6 }}>
                              <Text style={{ color: '#FBBF24', fontSize: 10, fontWeight: '700' }}>LOOSE</Text>
                            </View>
                          ) : null}
                        </View>
                        <Text style={{ color: '#94A3B8', fontSize: 11, marginTop: 2 }}>
                          Barcode: {it.barcode} · Stock: {parseFloat(it.stock_quantity || 0)} {it.unit || 'pcs'}
                        </Text>
                        {it.search_keywords ? (
                          <Text style={{ color: '#64748B', fontSize: 10, marginTop: 2 }} numberOfLines={1}>
                            Keywords: {it.search_keywords}
                          </Text>
                        ) : null}
                      </View>
                      <Text style={{ color: '#00E676', fontSize: 14, fontWeight: '800' }}>
                        ₹{it.selling_price}
                      </Text>
                    </View>

                    <View style={{ flexDirection: 'row', gap: 8, marginTop: 10 }}>
                      <TouchableOpacity
                        onPress={() => handleEditPosItem(it)}
                        style={{
                          flex: 1,
                          paddingVertical: 8,
                          borderRadius: 8,
                          backgroundColor: '#141414',
                          borderWidth: 1,
                          borderColor: '#334155',
                          alignItems: 'center',
                        }}
                      >
                        <Text style={{ color: '#E2E8F0', fontSize: 12, fontWeight: '700' }}>Edit / Price</Text>
                      </TouchableOpacity>
                      <TouchableOpacity
                        onPress={() =>
                          navigation.navigate('Main', {
                            screen: 'Inbound',
                            params: { prefillBarcode: it.barcode },
                          })
                        }
                        style={{
                          flex: 1,
                          paddingVertical: 8,
                          borderRadius: 8,
                          backgroundColor: 'rgba(0,230,118,0.16)',
                          borderWidth: 1,
                          borderColor: '#00E676',
                          alignItems: 'center',
                        }}
                      >
                        <Text style={{ color: '#00E676', fontSize: 12, fontWeight: '700' }}>+ Inbound Stock</Text>
                      </TouchableOpacity>
                    </View>
                  </View>
                ))
              )}
            </View>
          )}

          {!lookingUp && showForm && (
            <View style={styles.formCard}>
              {/* Status Header */}
              <View style={styles.statusBanner}>
                {foundItem ? (
                  <>
                    <CheckCircle2 size={18} color="#00E676" style={{ marginRight: 8 }} />
                    <View style={{ flex: 1 }}>
                      <Text style={styles.bannerTitle}>Existing Item — Restock / Update Price</Text>
                      <Text style={styles.bannerSub}>
                        Current stock: {foundItem.available_stock ?? 0} {foundItem.unit || 'pcs'} • Status: {foundItem.sku_status || 'LIVE'}
                      </Text>
                    </View>
                  </>
                ) : (
                  <>
                    <AlertCircle size={18} color="#38BDF8" style={{ marginRight: 8 }} />
                    <View style={{ flex: 1 }}>
                      <Text style={styles.bannerTitle}>New POS-Only Counter Item</Text>
                      <Text style={styles.bannerSub}>
                        Instant POS billing &amp; P&amp;L ready • Hidden from Online Customer App
                      </Text>
                    </View>
                  </>
                )}
              </View>

              {/* Barcode */}
              <Text style={styles.label}>Barcode (Leave blank to auto-generate)</Text>
              <TextInput
                style={styles.input}
                value={barcode}
                onChangeText={setBarcode}
                editable={!foundItem}
                placeholder="Scanned barcode or leave blank"
                placeholderTextColor="#64748B"
              />

              {/* Quick Loose Presets (Auto-format name, unit & keywords) */}
              {!foundItem && (
                <View style={{ marginBottom: 8 }}>
                  <Text style={styles.label}>Quick Loose Presets (Auto Name &amp; Keywords)</Text>
                  <View style={styles.chipsWrap}>
                    {LOOSE_PRESETS.map((preset) => (
                      <TouchableOpacity
                        key={preset.label}
                        style={styles.chip}
                        onPress={() => applyAutoLooseHelper(preset.name, preset.unit, preset.keywords)}
                      >
                        <Sparkles size={11} color="#00E676" style={{ marginRight: 4 }} />
                        <Text style={styles.chipText}>{preset.label}</Text>
                      </TouchableOpacity>
                    ))}
                  </View>
                </View>
              )}

              {/* Name */}
              <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}>
                <Text style={styles.label}>Product Name *</Text>
                <TouchableOpacity onPress={() => applyAutoLooseHelper()}>
                  <Text style={{ color: '#00E676', fontSize: 11, fontWeight: '700' }}>
                    Auto-Format Loose Name
                  </Text>
                </TouchableOpacity>
              </View>
              <TextInput
                style={styles.input}
                value={name}
                onChangeText={setName}
                placeholder="e.g. Basmati Rice (Loose / kg)"
                placeholderTextColor="#64748B"
              />

              {/* Selling Price & MRP */}
              <View style={styles.row2}>
                <View style={{ flex: 1, marginRight: 8 }}>
                  <Text style={styles.label}>Selling Price (₹) *</Text>
                  <TextInput
                    style={styles.input}
                    value={sellingPrice}
                    onChangeText={setSellingPrice}
                    keyboardType="decimal-pad"
                    placeholder="Bill rate"
                    placeholderTextColor="#64748B"
                  />
                </View>
                <View style={{ flex: 1, marginLeft: 8 }}>
                  <Text style={styles.label}>MRP (₹) (Optional)</Text>
                  <TextInput
                    style={styles.input}
                    value={mrp}
                    onChangeText={setMrp}
                    keyboardType="decimal-pad"
                    placeholder="Same as selling"
                    placeholderTextColor="#64748B"
                  />
                </View>
              </View>

              {/* Mode Switch: Register Only vs Add Stock Now */}
              <View style={styles.modeToggleWrap}>
                <TouchableOpacity
                  style={[styles.modeBtn, !addStockNow && styles.modeBtnActive]}
                  onPress={() => setAddStockNow(false)}
                >
                  <Text style={[styles.modeBtnText, !addStockNow && styles.modeBtnTextActive]}>
                    Register Only (Inbound Later)
                  </Text>
                </TouchableOpacity>
                <TouchableOpacity
                  style={[styles.modeBtn, addStockNow && styles.modeBtnActive]}
                  onPress={() => setAddStockNow(true)}
                >
                  <Text style={[styles.modeBtnText, addStockNow && styles.modeBtnTextActive]}>
                    Add Stock + Expiry Now
                  </Text>
                </TouchableOpacity>
              </View>

              {!addStockNow ? (
                <Text style={styles.modeHint}>
                  Sirf item register hoga (0 stock). Baad me normal Inbound tab me scan karke Purchase Price, Qty aur Expiry Date dal sakte hain.
                </Text>
              ) : (
                <>
                  {/* Purchase Price & Stock Qty */}
                  <View style={styles.row2}>
                    <View style={{ flex: 1, marginRight: 8 }}>
                      <Text style={styles.label}>Purchase Price (₹)</Text>
                      <TextInput
                        style={styles.input}
                        value={purchasePrice}
                        onChangeText={setPurchasePrice}
                        keyboardType="decimal-pad"
                        placeholder="Cost / unit"
                        placeholderTextColor="#64748B"
                      />
                    </View>
                    <View style={{ flex: 1, marginLeft: 8 }}>
                      <Text style={styles.label}>Add Stock Qty</Text>
                      <TextInput
                        style={styles.input}
                        value={quantity}
                        onChangeText={setQuantity}
                        keyboardType="decimal-pad"
                        placeholder="1"
                        placeholderTextColor="#64748B"
                      />
                    </View>
                  </View>

                  {/* Visual Calendar Expiry Picker + Quick Presets */}
                  <Text style={styles.label}>Expiry Date (Optional — Select from Calendar)</Text>
                  <View style={{ marginBottom: 10 }}>
                    <InlineDatePicker
                      selectedDate={expiryDate}
                      onSelectDate={setExpiryDate}
                      onClear={() => setExpiryDate('')}
                      minDate={formatDateToISO(new Date())}
                      title="Select Batch Expiry Date"
                    />
                  </View>
                  <View style={styles.chipsWrap}>
                    {[
                      { label: '+3 Months', m: 3 },
                      { label: '+6 Months', m: 6 },
                      { label: '+1 Year', m: 12 },
                    ].map((preset) => (
                      <TouchableOpacity
                        key={preset.label}
                        style={styles.chip}
                        onPress={() => setExpiryDate(getFutureDateStr(preset.m))}
                      >
                        <Calendar size={11} color="#94A3B8" style={{ marginRight: 4 }} />
                        <Text style={styles.chipText}>{preset.label}</Text>
                      </TouchableOpacity>
                    ))}
                  </View>
                </>
              )}

              {/* Unit Pills */}
              <Text style={styles.label}>Unit</Text>
              <View style={styles.chipsWrap}>
                {UNITS.map((u) => {
                  const active = unit === u;
                  return (
                    <TouchableOpacity
                      key={u}
                      style={[styles.chip, active && styles.chipActive]}
                      onPress={() => {
                        setUnit(u);
                        setIsLooseItem(LOOSE_UNITS.has(u));
                      }}
                    >
                      <Text style={[styles.chipText, active && styles.chipTextActive]}>{u}</Text>
                    </TouchableOpacity>
                  );
                })}
              </View>

              <TouchableOpacity
                activeOpacity={0.8}
                onPress={() => setIsLooseItem((v) => !v)}
                style={{
                  marginTop: 10,
                  marginBottom: 4,
                  padding: 12,
                  borderRadius: 10,
                  borderWidth: 1,
                  borderColor: isLooseItem ? '#00E676' : '#334155',
                  backgroundColor: isLooseItem ? 'rgba(0,230,118,0.1)' : '#1E293B',
                  flexDirection: 'row',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                }}
              >
                <View style={{ flex: 1, paddingRight: 10 }}>
                  <Text style={{ color: '#F8FAFC', fontSize: 13, fontWeight: '600' }}>
                    Loose / Weight Item (POS Only)
                  </Text>
                  <Text style={{ color: '#94A3B8', fontSize: 11, marginTop: 2 }}>
                    Counter billing only — loose dal, rice, vegetables are hidden from online app
                  </Text>
                </View>
                <View style={{
                  paddingHorizontal: 10,
                  paddingVertical: 4,
                  borderRadius: 6,
                  backgroundColor: isLooseItem ? '#00E676' : '#334155',
                }}>
                  <Text style={{ color: isLooseItem ? '#000' : '#CBD5E1', fontSize: 11, fontWeight: 'bold' }}>
                    {isLooseItem ? 'LOOSE' : 'STD'}
                  </Text>
                </View>
              </TouchableOpacity>

              {/* GST % */}
              <Text style={styles.label}>GST Rate (%)</Text>
              <View style={styles.chipsWrap}>
                {GST_SLABS.map((slab) => {
                  const active = String(parseFloat(gstRate || '0')) === slab;
                  return (
                    <TouchableOpacity
                      key={slab}
                      style={[styles.chip, active && styles.chipActive]}
                      onPress={() => setGstRate(slab)}
                    >
                      <Text style={[styles.chipText, active && styles.chipTextActive]}>{slab}%</Text>
                    </TouchableOpacity>
                  );
                })}
              </View>

              {/* Search Keywords for POS */}
              <Text style={styles.label}>POS Search Keywords (Comma-separated)</Text>
              <TextInput
                style={styles.input}
                value={searchKeywords}
                onChangeText={setSearchKeywords}
                placeholder="e.g. chini, sugar, sakkar, mithas"
                placeholderTextColor="#64748B"
              />

              {/* Category & Brand searchable pickers (all categories + create new brand/category) */}
              {!foundItem && (
                <View style={styles.row2}>
                  <View style={{ flex: 1, marginRight: 6 }}>
                    <Text style={styles.label}>Category ({categories.length})</Text>
                    <TouchableOpacity
                      onPress={() => setPickerModalMode('category')}
                      style={[styles.input, { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }]}
                    >
                      <Text style={{ color: categoryId ? '#F8FAFC' : '#64748B', fontSize: 13, flex: 1 }} numberOfLines={1}>
                        {categories.find((c) => String(c.id) === String(categoryId))?.full_path ||
                          categories.find((c) => String(c.id) === String(categoryId))?.name ||
                          'Auto Default'}
                      </Text>
                      <Search size={14} color="#00E676" />
                    </TouchableOpacity>
                  </View>

                  <View style={{ flex: 1, marginLeft: 6 }}>
                    <Text style={styles.label}>Brand ({brands.length})</Text>
                    <TouchableOpacity
                      onPress={() => setPickerModalMode('brand')}
                      style={[styles.input, { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }]}
                    >
                      <Text style={{ color: brandId ? '#F8FAFC' : '#64748B', fontSize: 13, flex: 1 }} numberOfLines={1}>
                        {brands.find((b) => String(b.id) === String(brandId))?.name || 'No Brand'}
                      </Text>
                      <Plus size={14} color="#00E676" />
                    </TouchableOpacity>
                  </View>
                </View>
              )}

              {vendors.length > 0 && (
                <View style={{ marginBottom: 10 }}>
                  <Text style={styles.label}>Vendor / Supplier (Optional — {vendors.length} Active)</Text>
                  <TouchableOpacity
                    onPress={() => setPickerModalMode('vendor')}
                    style={[styles.input, { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }]}
                  >
                    <Text style={{ color: vendorId ? '#F8FAFC' : '#64748B', fontSize: 13, flex: 1 }} numberOfLines={1}>
                      {(() => {
                        const v = vendors.find((x) => String(x.id) === String(vendorId));
                        if (!v) return 'Direct Store Purchase (No Vendor)';
                        return v.vendor_type === 'CONSIGNMENT_PARTNER' ? `${v.name} (Consignment)` : v.name;
                      })()}
                    </Text>
                    <Search size={14} color="#00E676" />
                  </TouchableOpacity>
                </View>
              )}

              <TouchableOpacity
                style={[styles.saveBtn, saving && { opacity: 0.65 }]}
                onPress={handleSave}
                disabled={saving}
                activeOpacity={0.85}
              >
                {saving ? (
                  <ActivityIndicator size="small" color="#000" />
                ) : (
                  <View style={{ flexDirection: 'row', alignItems: 'center' }}>
                    <Save size={18} color="#000" style={{ marginRight: 8 }} />
                    <Text style={styles.saveBtnText}>
                      {foundItem
                        ? addStockNow
                          ? 'Update Stock & Price'
                          : 'Update POS Details'
                        : addStockNow
                          ? 'Save POS Item & Stock'
                          : 'Register POS Item (Inbound Later)'}
                    </Text>
                  </View>
                )}
              </TouchableOpacity>
            </View>
          )}
        </ScrollView>
      </KeyboardAvoidingView>
      <SearchableTaxonomyPickerModal
        visible={Boolean(pickerModalMode)}
        mode={pickerModalMode || 'category'}
        items={
          pickerModalMode === 'vendor'
            ? vendors.map((v) => ({
                ...v,
                full_path: v.vendor_type === 'CONSIGNMENT_PARTNER' ? `${v.name} (Consignment)` : v.name,
              }))
            : pickerModalMode === 'brand'
              ? brands
              : categories
        }
        selectedId={pickerModalMode === 'vendor' ? vendorId : pickerModalMode === 'brand' ? brandId : categoryId}
        allowNone={true}
        noneLabel={
          pickerModalMode === 'vendor'
            ? 'Direct Store Purchase (No Vendor)'
            : pickerModalMode === 'brand'
              ? 'No Brand'
              : 'Auto Default (General & Counter)'
        }
        onSelect={(id) => {
          if (pickerModalMode === 'vendor') setVendorId(id);
          else if (pickerModalMode === 'brand') setBrandId(id);
          else setCategoryId(id);
        }}
        canCreate={pickerModalMode !== 'vendor' && access.canCreateTaxonomy}
        onCreateNew={
          pickerModalMode === 'vendor'
            ? null
            : pickerModalMode === 'brand'
              ? handleCreateBrand
              : handleCreateCategory
        }
        onClose={() => setPickerModalMode(null)}
      />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: '#121212' },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#262626',
    backgroundColor: '#181818',
  },
  backBtn: { marginRight: 10, padding: 4 },
  headerTitle: { fontSize: 17, fontWeight: '700', color: '#FFFFFF' },
  headerSub: { fontSize: 11, color: '#94A3B8', marginTop: 2 },
  headerAddBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#00E676',
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 10,
    gap: 4,
  },
  headerAddBtnText: { fontSize: 12, fontWeight: '700', color: '#000' },
  centerBox: { paddingVertical: 48, alignItems: 'center' },
  loadingText: { color: '#94A3B8', marginTop: 10, fontSize: 13 },
  emptyCard: {
    backgroundColor: '#1E1E1E',
    borderRadius: 16,
    padding: 24,
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#2D2D2D',
  },
  emptyIconBox: {
    width: 64,
    height: 64,
    borderRadius: 18,
    backgroundColor: 'rgba(0,230,118,0.12)',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 14,
  },
  emptyTitle: { fontSize: 17, fontWeight: '700', color: '#FFFFFF', marginBottom: 8 },
  emptySub: { fontSize: 13, color: '#94A3B8', textAlign: 'center', lineHeight: 19, marginBottom: 18 },
  emptyBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#00E676',
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderRadius: 12,
  },
  emptyBtnText: { color: '#000', fontSize: 13, fontWeight: '700' },
  formCard: {
    backgroundColor: '#1E1E1E',
    borderRadius: 16,
    padding: 16,
    borderWidth: 1,
    borderColor: '#2D2D2D',
  },
  statusBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#161B22',
    borderWidth: 1,
    borderColor: '#2D3748',
    borderRadius: 12,
    padding: 12,
    marginBottom: 14,
  },
  bannerTitle: { fontSize: 13, fontWeight: '700', color: '#F8FAFC' },
  bannerSub: { fontSize: 11, color: '#94A3B8', marginTop: 2 },
  label: { fontSize: 12, fontWeight: '600', color: '#CBD5E1', marginBottom: 6 },
  input: {
    backgroundColor: '#141414',
    borderWidth: 1,
    borderColor: '#334155',
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: '#FFFFFF',
    fontSize: 14,
    marginBottom: 12,
  },
  row2: { flexDirection: 'row' },
  modeToggleWrap: {
    flexDirection: 'row',
    backgroundColor: '#141414',
    borderRadius: 10,
    padding: 4,
    borderWidth: 1,
    borderColor: '#334155',
    marginBottom: 8,
    gap: 6,
  },
  modeBtn: {
    flex: 1,
    paddingVertical: 8,
    paddingHorizontal: 8,
    borderRadius: 7,
    alignItems: 'center',
  },
  modeBtnActive: {
    backgroundColor: 'rgba(0,230,118,0.18)',
    borderWidth: 1,
    borderColor: '#00E676',
  },
  modeBtnText: { fontSize: 11, fontWeight: '700', color: '#94A3B8' },
  modeBtnTextActive: { color: '#00E676' },
  modeHint: { fontSize: 11, color: '#38BDF8', marginBottom: 12, lineHeight: 16 },
  chipsWrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginBottom: 12 },
  chip: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 11,
    paddingVertical: 7,
    borderRadius: 8,
    backgroundColor: '#141414',
    borderWidth: 1,
    borderColor: '#334155',
  },
  chipActive: { backgroundColor: 'rgba(0,230,118,0.16)', borderColor: '#00E676' },
  chipText: { fontSize: 12, fontWeight: '600', color: '#94A3B8' },
  chipTextActive: { color: '#00E676' },
  saveBtn: {
    backgroundColor: '#00E676',
    borderRadius: 12,
    paddingVertical: 14,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 6,
  },
  saveBtnText: { color: '#000', fontSize: 15, fontWeight: '800' },
});
