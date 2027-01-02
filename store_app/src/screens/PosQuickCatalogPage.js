import React, { useState, useEffect, useRef } from 'react';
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
  Switch,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import {
  Barcode,
  Plus,
  Save,
  CheckCircle2,
  AlertCircle,
  Search,
  ArrowLeft,
  Package,
} from 'lucide-react-native';
import UniversalScanner from '../components/UniversalScanner';
import { api, storeApi, getActiveStoreId } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import { playScanBeep, playScanError } from '../utils/soundService';
import { extractErrorMessage, safeTrim } from '../features/catalog/catalogOptions';
import SearchableTaxonomyPickerModal from '../features/catalog/SearchableTaxonomyPickerModal';
import { resolveStoreAppAccess } from '../config/rbac';

const UNITS = ['pcs', 'kg', 'g', 'pack', 'L', 'ml'];
const LOOSE_UNITS = new Set(['kg', 'g', 'L', 'ml']);
const GST_SLABS = ['0', '5', '12', '18', '28'];

export default function PosQuickCatalogPage({ navigation, route }) {
  const user = useAuthStore((s) => s.user);
  const pairedStore = useAuthStore((s) => s.pairedStore);
  const access = resolveStoreAppAccess(user);
  const showToast = useToastStore((s) => s.showToast);

  const activeStoreObj = Array.isArray(user?.registered_stores_details)
    ? user.registered_stores_details.find((s) => Number(s.id) === Number(user?.store))
    : null;
  const looseEnabled = Boolean(
    activeStoreObj?.terminal_config?.loose_items_enabled ?? pairedStore?.loose_items_enabled ?? false
  );
  const storeFeatures =
    activeStoreObj?.terminal_config?.features ||
    pairedStore?.features ||
    pairedStore?.terminal_config?.features ||
    {};
  const useCategories = storeFeatures.use_categories !== undefined ? Boolean(storeFeatures.use_categories) : true;
  const useBrands = storeFeatures.use_brands !== undefined ? Boolean(storeFeatures.use_brands) : true;

  const [scanQuery, setScanQuery] = useState('');
  const [lookingUp, setLookingUp] = useState(false);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);

  const [categories, setCategories] = useState([]);
  const [brands, setBrands] = useState([]);
  const [pickerModalMode, setPickerModalMode] = useState(null); // null | 'category' | 'brand'
  const [editingItem, setEditingItem] = useState(null);
  const [showForm, setShowForm] = useState(false);
  const [lastSaved, setLastSaved] = useState(null);

  // Pure Product Master fields (no inline stock/purchase/selling shortcut)
  const [name, setName] = useState('');
  const [barcode, setBarcode] = useState('');
  const [sku, setSku] = useState('');
  const [mrp, setMrp] = useState('');
  const [unit, setUnit] = useState('pcs');
  const [isLooseItem, setIsLooseItem] = useState(false);
  const [gstRate, setGstRate] = useState('0');
  const [hsnCode, setHsnCode] = useState('');
  const [categoryId, setCategoryId] = useState('');
  const [brandId, setBrandId] = useState('');
  const [searchKeywords, setSearchKeywords] = useState('');
  const [isReturnable, setIsReturnable] = useState(true);
  const [returnWindowDays, setReturnWindowDays] = useState('7');

  // Product Master Searchable Directory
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
    ]).then(([cats, brs]) => {
      setCategories(Array.isArray(cats) ? cats : cats?.results || []);
      setBrands(Array.isArray(brs) ? brs : brs?.results || []);
    });
  }, []);

  const handleCreateBrand = async (brandName) => {
    const created = await api.catalog.createBrand({ name: brandName });
    if (created && created.id) {
      setBrands((prev) =>
        prev.some((b) => String(b.id) === String(created.id))
          ? prev
          : [...prev, created].sort((a, b) => (a.name || '').localeCompare(b.name || ''))
      );
      showToast(`Brand "${created.name}" ready`, 'success');
    }
    return created;
  };

  const handleCreateCategory = async (catName, extra = {}) => {
    const created = await api.catalog.createCategory({ name: catName, ...extra });
    if (created && created.id) {
      setCategories((prev) =>
        prev.some((c) => String(c.id) === String(created.id)) ? prev : [...prev, created]
      );
      showToast(`Category "${created.name}" created`, 'success');
    }
    return created;
  };

  const resetForm = (seedBarcode = '') => {
    setLastSaved(null);
    setEditingItem(null);
    setName('');
    setBarcode(seedBarcode);
    setSku(seedBarcode);
    setMrp('');
    setUnit('pcs');
    setIsLooseItem(false);
    setGstRate('0');
    setHsnCode('');
    setCategoryId('');
    setBrandId('');
    setSearchKeywords('');
    setIsReturnable(true);
    setReturnWindowDays('7');
    setShowForm(true);
  };

  useEffect(() => {
    const prefill = safeTrim(route?.params?.prefillBarcode);
    if (prefill) {
      setScanQuery(prefill);
      resetForm(prefill);
    }
  }, [route?.params?.prefillBarcode]);

  const populateFromItem = (it) => {
    setEditingItem(it);
    setName(it.name || '');
    setBarcode(it.barcode || '');
    setSku(it.sku || it.barcode || '');
    setMrp(it.mrp ? String(it.mrp) : '');
    setUnit(it.unit || 'pcs');
    setIsLooseItem(Boolean(it.is_loose_item));
    setGstRate(it.gst_rate != null ? String(parseFloat(it.gst_rate)) : '0');
    setHsnCode(it.hsn_code || '');
    setCategoryId(it.category ? String(it.category) : (it.category_id ? String(it.category_id) : ''));
    setBrandId(it.brand ? String(it.brand) : (it.brand_id ? String(it.brand_id) : ''));
    setSearchKeywords(it.search_keywords || '');
    setIsReturnable(it.is_returnable !== false);
    setReturnWindowDays(String(it.return_window_days ?? 7));
    setLastSaved(null);
    setShowForm(true);
  };

  const handleBarcodeLookup = async (rawCode) => {
    const code = safeTrim(rawCode || scanQuery);
    if (!code) {
      showToast('Scan or enter a GTIN/SKU first', 'error');
      return;
    }
    setLookingUp(true);
    setEditingItem(null);
    setLastSaved(null);
    try {
      const storeId = getActiveStoreId() || user?.store || 1;
      const res = await storeApi.get('/pos/items/by_barcode/', {
        params: { store_id: storeId, barcode: code },
      });
      if (res?.data?.pos_item_id || res?.data?.id) {
        playScanBeep();
        populateFromItem(res.data);
        showToast(`Loaded product: ${res.data.name}`, 'info');
      }
    } catch (err) {
      if (err?.response?.status === 404) {
        playScanError();
        resetForm(code);
        showToast('Not registered yet — fill Product Master details', 'info');
      } else {
        showToast(extractErrorMessage(err, 'Lookup failed'), 'error');
      }
    } finally {
      setLookingUp(false);
    }
  };

  const handleSave = async () => {
    if (saving || savingRef.current) return;
    if (!safeTrim(name)) {
      showToast('Product name is required', 'error');
      return;
    }
    const mrpNum = parseFloat(mrp);
    if (!Number.isFinite(mrpNum) || mrpNum <= 0) {
      showToast('Enter a valid MRP greater than ₹0', 'error');
      return;
    }
    const rwNum = Math.max(0, parseInt(returnWindowDays || '7', 10) || 0);

    savingRef.current = true;
    setSaving(true);
    try {
      const editId = editingItem?.pos_item_id || (editingItem?.id && !String(editingItem.id).startsWith('pos_') ? editingItem.id : null);
      if (editId) {
        const res = await storeApi.patch(`/pos/items/${editId}/`, {
          name: safeTrim(name),
          sku: safeTrim(sku) || safeTrim(barcode),
          mrp: mrpNum.toFixed(2),
          unit,
          // Preserve existing loose-item flag if store toggle is hidden
          is_loose_item: looseEnabled ? Boolean(isLooseItem) : Boolean(editingItem?.is_loose_item),
          gst_rate: parseFloat(gstRate || '0') || 0,
          hsn_code: safeTrim(hsnCode),
          is_returnable: isReturnable,
          return_window_days: rwNum,
          category: categoryId ? Number(categoryId) : null,
          brand: brandId ? Number(brandId) : null,
          search_keywords: safeTrim(searchKeywords),
        });
        playScanBeep();
        showToast('Product master updated', 'success');
        setLastSaved({
          name: res?.data?.name || safeTrim(name),
          barcode: res?.data?.barcode || safeTrim(barcode),
          sku: res?.data?.sku || safeTrim(sku) || safeTrim(barcode),
        });
      } else {
        const payload = {
          name: safeTrim(name),
          barcode: safeTrim(barcode),
          sku: safeTrim(sku) || safeTrim(barcode),
          mrp: mrpNum.toFixed(2),
          selling_price: mrpNum.toFixed(2), // Default until adjusted in Store Pricing
          quantity: 0, // Stock is always received via Inbound / GRN
          unit,
          is_loose_item: looseEnabled ? Boolean(isLooseItem) : false,
          gst_rate: parseFloat(gstRate || '0') || 0,
          hsn_code: safeTrim(hsnCode),
          is_returnable: isReturnable,
          return_window_days: rwNum,
          category_id: categoryId || undefined,
          brand_id: brandId || undefined,
          search_keywords: safeTrim(searchKeywords),
          item_source: 'POS_ITEM',
        };
        const res = await api.inventory.quickPosOnboard(payload);
        playScanBeep();
        showToast('Product added to Master Catalog', 'success');
        setLastSaved({
          name: res?.product?.name || safeTrim(name),
          barcode: res?.barcode || res?.product?.barcode || safeTrim(barcode),
          sku: res?.product?.sku || safeTrim(sku) || res?.barcode || '',
        });
      }
      setScanQuery('');
      setEditingItem(null);
      setShowForm(false);
      fetchStorePosItems(posListQuery);
    } catch (err) {
      playScanError();
      showToast(extractErrorMessage(err, 'Could not save product'), 'error');
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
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
              <Package size={18} color="#60A5FA" />
              <Text style={styles.headerTitle}>Products</Text>
            </View>
            <Text style={styles.headerSub}>Product Master (GTIN, SKU, Category, MRP, GST, HSN)</Text>
          </View>
        </View>

        <TouchableOpacity onPress={() => resetForm('')} style={styles.headerAddBtn} activeOpacity={0.85}>
          <Plus size={16} color="#000" />
          <Text style={styles.headerAddBtnText}>Add Product</Text>
        </TouchableOpacity>
      </View>

      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <ScrollView style={{ flex: 1 }} contentContainerStyle={{ padding: 14, paddingBottom: 70 }} keyboardShouldPersistTaps="handled">
          <View style={{ marginBottom: 12 }}>
            <UniversalScanner
              value={scanQuery}
              onChangeText={setScanQuery}
              onSubmit={(code) => handleBarcodeLookup(code)}
              placeholder="Scan GTIN / SKU to edit or register product..."
              icon={Barcode}
              autoFocus={false}
            />
          </View>

          <View style={styles.workflowHint}>
            <Text style={styles.workflowHintText}>
              Step 1: Add product details here.  ·  Step 2: Receive stock, cost & expiry in Inbound / GRN.  ·  Step 3: Adjust Selling Price in Store Pricing.
            </Text>
          </View>

          {lookingUp && (
            <View style={styles.centerBox}>
              <ActivityIndicator size="large" color="#60A5FA" />
              <Text style={styles.loadingText}>Looking up product master...</Text>
            </View>
          )}

          {!lookingUp && !showForm && lastSaved && (
            <View style={styles.emptyCard}>
              <View style={styles.emptyIconBox}>
                <CheckCircle2 size={30} color="#4ADE80" />
              </View>
              <Text style={styles.emptyTitle}>{lastSaved.name}</Text>
              <Text style={styles.emptySub}>
                Saved to Product Master.{'\n'}GTIN: {lastSaved.barcode || '—'} · SKU: {lastSaved.sku || '—'}
              </Text>
              <TouchableOpacity
                onPress={() => resetForm('')}
                style={[styles.emptyBtn, { width: '100%', justifyContent: 'center' }]}
                activeOpacity={0.85}
              >
                <Plus size={16} color="#000" style={{ marginRight: 6 }} />
                <Text style={styles.emptyBtnText}>Add Another Product</Text>
              </TouchableOpacity>
            </View>
          )}

          {!lookingUp && !showForm && (
            <View style={{ marginTop: 10 }}>
              <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 }}>
                <Text style={{ color: '#F8FAFC', fontSize: 13.5, fontWeight: '700' }}>
                  Registered Products ({posItems.length})
                </Text>
                <TouchableOpacity onPress={() => fetchStorePosItems(posListQuery)}>
                  <Text style={{ color: '#60A5FA', fontSize: 12, fontWeight: '600' }}>Refresh</Text>
                </TouchableOpacity>
              </View>

              <TextInput
                style={styles.input}
                value={posListQuery}
                onChangeText={setPosListQuery}
                placeholder="Search by product name, keyword, GTIN or SKU..."
                placeholderTextColor="#64748B"
              />

              {posListLoading ? (
                <View style={{ paddingVertical: 20, alignItems: 'center' }}>
                  <ActivityIndicator size="small" color="#60A5FA" />
                </View>
              ) : posItems.length === 0 ? (
                <View style={[styles.formCard, { alignItems: 'center', paddingVertical: 24 }]}>
                  <Text style={{ color: '#94A3B8', fontSize: 12.5, textAlign: 'center' }}>
                    No products found. Scan a GTIN above or tap &quot;Add Product&quot;.
                  </Text>
                </View>
              ) : (
                posItems.map((it) => (
                  <TouchableOpacity
                    key={it.id}
                    onPress={() => populateFromItem(it)}
                    activeOpacity={0.8}
                    style={styles.productRow}
                  >
                    <View style={{ flex: 1, marginRight: 10 }}>
                      <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                        <Text style={{ color: '#F8FAFC', fontSize: 14, fontWeight: '700' }}>{it.name}</Text>
                        {it.is_loose_item ? (
                          <View style={{ backgroundColor: 'rgba(245,158,11,0.16)', paddingHorizontal: 6, paddingVertical: 2, borderRadius: 6 }}>
                            <Text style={{ color: '#FBBF24', fontSize: 10, fontWeight: '700' }}>LOOSE</Text>
                          </View>
                        ) : null}
                      </View>
                      <Text style={{ color: '#94A3B8', fontSize: 11, marginTop: 2 }}>
                        GTIN: {it.barcode} · SKU: {it.sku || it.barcode} · {it.unit || 'pcs'}
                      </Text>
                      <Text style={{ color: '#64748B', fontSize: 10.5, marginTop: 2 }}>
                        GST: {parseFloat(it.gst_rate || 0)}% · {it.is_returnable === false ? 'Non-Returnable' : `Returnable (${it.return_window_days ?? 7}d)`}
                      </Text>
                    </View>
                    <View style={{ alignItems: 'flex-end' }}>
                      <Text style={{ color: '#94A3B8', fontSize: 10 }}>MRP</Text>
                      <Text style={{ color: '#F8FAFC', fontSize: 13.5, fontWeight: '800' }}>₹{it.mrp}</Text>
                    </View>
                  </TouchableOpacity>
                ))
              )}
            </View>
          )}

          {!lookingUp && showForm && (
            <View style={styles.formCard}>
              <View style={styles.statusBanner}>
                {editingItem ? (
                  <CheckCircle2 size={18} color="#4ADE80" style={{ marginRight: 8 }} />
                ) : (
                  <AlertCircle size={18} color="#60A5FA" style={{ marginRight: 8 }} />
                )}
                <View style={{ flex: 1 }}>
                  <Text style={styles.bannerTitle}>
                    {editingItem ? 'Edit Product Master' : 'New Product Master'}
                  </Text>
                  <Text style={styles.bannerSub}>
                    Selling price is set in Store Pricing. Stock & batches are received in Inbound / GRN.
                  </Text>
                </View>
                <TouchableOpacity onPress={() => setShowForm(false)}>
                  <Text style={{ color: '#94A3B8', fontSize: 12, fontWeight: '700' }}>Cancel</Text>
                </TouchableOpacity>
              </View>

              <Text style={styles.label}>Product Name *</Text>
              <TextInput
                style={styles.input}
                value={name}
                onChangeText={setName}
                placeholder="Enter product name"
                placeholderTextColor="#64748B"
              />

              <View style={styles.row2}>
                <View style={{ flex: 1, marginRight: 6 }}>
                  <Text style={styles.label}>Primary GTIN</Text>
                  <TextInput
                    style={[styles.input, editingItem && { opacity: 0.65 }]}
                    value={barcode}
                    onChangeText={(t) => {
                      setBarcode(t);
                      if (!editingItem && (!sku || sku === barcode)) setSku(t);
                    }}
                    editable={!editingItem}
                    placeholder="Blank = auto"
                    placeholderTextColor="#64748B"
                  />
                </View>
                <View style={{ flex: 1, marginLeft: 6 }}>
                  <Text style={styles.label}>SKU ID (Editable)</Text>
                  <TextInput
                    style={styles.input}
                    value={sku}
                    onChangeText={setSku}
                    placeholder="Defaults to GTIN"
                    placeholderTextColor="#64748B"
                  />
                </View>
              </View>

              <View style={styles.row2}>
                <View style={{ flex: 1, marginRight: 6 }}>
                  <Text style={styles.label}>MRP (₹) *</Text>
                  <TextInput
                    style={styles.input}
                    value={mrp}
                    onChangeText={setMrp}
                    keyboardType="decimal-pad"
                    placeholder="e.g. 120.00"
                    placeholderTextColor="#64748B"
                  />
                </View>
                <View style={{ flex: 1, marginLeft: 6 }}>
                  <Text style={styles.label}>HSN Code</Text>
                  <TextInput
                    style={styles.input}
                    value={hsnCode}
                    onChangeText={setHsnCode}
                    placeholder="Optional"
                    placeholderTextColor="#64748B"
                  />
                </View>
              </View>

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
                        if (looseEnabled && LOOSE_UNITS.has(u)) setIsLooseItem(true);
                      }}
                    >
                      <Text style={[styles.chipText, active && styles.chipTextActive]}>{u}</Text>
                    </TouchableOpacity>
                  );
                })}
              </View>

              {looseEnabled && (
                <TouchableOpacity
                  activeOpacity={0.8}
                  onPress={() => setIsLooseItem((v) => !v)}
                  style={styles.toggleBox}
                >
                  <View style={{ flex: 1, paddingRight: 10 }}>
                    <Text style={{ color: '#F8FAFC', fontSize: 13, fontWeight: '600' }}>Loose / Weight-Based Item</Text>
                    <Text style={{ color: '#94A3B8', fontSize: 11, marginTop: 2 }}>
                      Enable weighed billing &amp; prefix-20 barcode sticker generation
                    </Text>
                  </View>
                  <Switch value={isLooseItem} onValueChange={setIsLooseItem} trackColor={{ false: '#334155', true: '#4ADE80' }} thumbColor="#FFFFFF" />
                </TouchableOpacity>
              )}

              <Text style={styles.label}>GST Rate (%)</Text>
              <View style={styles.chipsWrap}>
                {GST_SLABS.map((slab) => {
                  const active = String(parseFloat(gstRate || '0')) === slab;
                  return (
                    <TouchableOpacity key={slab} style={[styles.chip, active && styles.chipActive]} onPress={() => setGstRate(slab)}>
                      <Text style={[styles.chipText, active && styles.chipTextActive]}>{slab}%</Text>
                    </TouchableOpacity>
                  );
                })}
              </View>

              {(useCategories || useBrands) && (
                <View style={styles.row2}>
                  {useCategories && (
                    <View style={{ flex: 1, marginRight: useBrands ? 6 : 0 }}>
                      <Text style={styles.label}>Category ({categories.length})</Text>
                      <TouchableOpacity
                        onPress={() => setPickerModalMode('category')}
                        style={[styles.input, styles.pickerBtn]}
                      >
                        <Text style={{ color: categoryId ? '#F8FAFC' : '#64748B', fontSize: 13, flex: 1 }} numberOfLines={1}>
                          {categories.find((c) => String(c.id) === String(categoryId))?.full_path ||
                            categories.find((c) => String(c.id) === String(categoryId))?.name ||
                            'Default'}
                        </Text>
                        <Search size={14} color="#60A5FA" />
                      </TouchableOpacity>
                    </View>
                  )}

                  {useBrands && (
                    <View style={{ flex: 1, marginLeft: useCategories ? 6 : 0 }}>
                      <Text style={styles.label}>Brand ({brands.length})</Text>
                      <TouchableOpacity
                        onPress={() => setPickerModalMode('brand')}
                        style={[styles.input, styles.pickerBtn]}
                      >
                        <Text style={{ color: brandId ? '#F8FAFC' : '#64748B', fontSize: 13, flex: 1 }} numberOfLines={1}>
                          {brands.find((b) => String(b.id) === String(brandId))?.name || 'No Brand'}
                        </Text>
                        <Plus size={14} color="#60A5FA" />
                      </TouchableOpacity>
                    </View>
                  )}
                </View>
              )}

              <Text style={styles.label}>Search Keywords (Comma-separated)</Text>
              <TextInput
                style={styles.input}
                value={searchKeywords}
                onChangeText={setSearchKeywords}
                placeholder="e.g. sugar, white sugar, refined"
                placeholderTextColor="#64748B"
              />

              <View style={[styles.toggleBox, { marginBottom: 12 }]}>
                <View style={{ flex: 1, paddingRight: 10 }}>
                  <Text style={{ color: '#F8FAFC', fontSize: 13, fontWeight: '600' }}>Returnable Item</Text>
                  <Text style={{ color: '#94A3B8', fontSize: 11, marginTop: 2 }}>
                    Shown on receipt QR return check
                  </Text>
                </View>
                <Switch value={isReturnable} onValueChange={setIsReturnable} trackColor={{ false: '#334155', true: '#4ADE80' }} thumbColor="#FFFFFF" />
              </View>

              {isReturnable && (
                <View style={{ marginBottom: 10 }}>
                  <Text style={styles.label}>Return Window (Days)</Text>
                  <TextInput
                    style={styles.input}
                    value={returnWindowDays}
                    onChangeText={setReturnWindowDays}
                    keyboardType="number-pad"
                    placeholder="7"
                    placeholderTextColor="#64748B"
                  />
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
                      {editingItem ? 'Save Product Changes' : 'Save Product Master'}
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
        items={pickerModalMode === 'brand' ? brands : categories}
        selectedId={pickerModalMode === 'brand' ? brandId : categoryId}
        allowNone={true}
        noneLabel={pickerModalMode === 'brand' ? 'No Brand' : 'Auto Default'}
        onSelect={(id) => {
          if (pickerModalMode === 'brand') setBrandId(id);
          else setCategoryId(id);
        }}
        canCreate={access.canCreateTaxonomy}
        onCreateNew={pickerModalMode === 'brand' ? handleCreateBrand : handleCreateCategory}
        onClose={() => setPickerModalMode(null)}
      />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safeArea: { flex: 1, backgroundColor: '#0F172A' },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#334155',
    backgroundColor: '#1E293B',
  },
  backBtn: { marginRight: 10, padding: 4 },
  headerTitle: { fontSize: 17, fontWeight: '800', color: '#F8FAFC' },
  headerSub: { fontSize: 11, color: '#94A3B8', marginTop: 2 },
  headerAddBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#60A5FA',
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 10,
    gap: 4,
  },
  headerAddBtnText: { fontSize: 12, fontWeight: '800', color: '#000' },
  workflowHint: {
    backgroundColor: '#1E293B',
    borderWidth: 1,
    borderColor: '#334155',
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 8,
    marginBottom: 12,
  },
  workflowHintText: { color: '#94A3B8', fontSize: 11, lineHeight: 16 },
  centerBox: { paddingVertical: 40, alignItems: 'center' },
  loadingText: { color: '#94A3B8', marginTop: 10, fontSize: 13 },
  emptyCard: {
    backgroundColor: '#1E293B',
    borderRadius: 14,
    padding: 20,
    alignItems: 'center',
    borderWidth: 1,
    borderColor: '#334155',
    marginBottom: 14,
  },
  emptyIconBox: {
    width: 56,
    height: 56,
    borderRadius: 16,
    backgroundColor: 'rgba(74,222,128,0.12)',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 12,
  },
  emptyTitle: { fontSize: 16, fontWeight: '800', color: '#F8FAFC', marginBottom: 6 },
  emptySub: { fontSize: 12.5, color: '#94A3B8', textAlign: 'center', lineHeight: 18, marginBottom: 14 },
  emptyBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#60A5FA',
    paddingHorizontal: 16,
    paddingVertical: 11,
    borderRadius: 10,
  },
  emptyBtnText: { color: '#000', fontSize: 13, fontWeight: '800' },
  productRow: {
    backgroundColor: '#1E293B',
    borderRadius: 12,
    padding: 13,
    borderWidth: 1,
    borderColor: '#334155',
    marginBottom: 8,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  formCard: {
    backgroundColor: '#1E293B',
    borderRadius: 14,
    padding: 16,
    borderWidth: 1,
    borderColor: '#334155',
  },
  statusBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#162033',
    borderWidth: 1,
    borderColor: '#334155',
    borderRadius: 10,
    padding: 11,
    marginBottom: 14,
  },
  bannerTitle: { fontSize: 13, fontWeight: '800', color: '#F8FAFC' },
  bannerSub: { fontSize: 11, color: '#94A3B8', marginTop: 2 },
  label: { fontSize: 11.5, fontWeight: '700', color: '#CBD5E1', marginBottom: 5 },
  input: {
    backgroundColor: '#162033',
    borderWidth: 1,
    borderColor: '#334155',
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: '#F8FAFC',
    fontSize: 14,
    marginBottom: 11,
  },
  pickerBtn: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
  row2: { flexDirection: 'row' },
  chipsWrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginBottom: 12 },
  chip: {
    paddingHorizontal: 11,
    paddingVertical: 7,
    borderRadius: 8,
    backgroundColor: '#162033',
    borderWidth: 1,
    borderColor: '#334155',
  },
  chipActive: { backgroundColor: 'rgba(96,165,250,0.16)', borderColor: '#60A5FA' },
  chipText: { fontSize: 12, fontWeight: '700', color: '#94A3B8' },
  chipTextActive: { color: '#60A5FA' },
  toggleBox: {
    marginTop: 4,
    marginBottom: 12,
    padding: 12,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#334155',
    backgroundColor: '#162033',
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  saveBtn: {
    backgroundColor: '#4ADE80',
    borderRadius: 10,
    paddingVertical: 13,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 6,
  },
  saveBtnText: { color: '#000', fontSize: 14.5, fontWeight: '800' },
});
