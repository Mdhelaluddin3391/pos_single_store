import React, { useState, useEffect, useCallback } from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  ScrollView,
  TextInput,
  ActivityIndicator,
  Modal,
  Switch,
  Image,
  Dimensions,
  StyleSheet,
  KeyboardAvoidingView,
  Platform
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import {
  Barcode,
  Camera,
  CheckCircle2,
  AlertTriangle,
  Plus,
  Save,
  X,
  Tag,
  Sparkles,
  FileText,
  Search,
  Trash2,
  RefreshCw,
  Info,
  ShieldCheck,
  Globe,
  Package,
  Layers,
  Check,
  Building2,
  Calendar,
  Clock,
  HelpCircle,
  AlertCircle,
  Apple,
  Leaf,
  Utensils,
  Salad,
  Wheat
} from 'lucide-react-native';
import UniversalScanner from '../components/UniversalScanner';
import ProductCameraModal from '../components/ProductCameraModal';
import { api, storeApi, getFullImageUrl } from '../api/client';
import { useAuthStore } from '../store/useAuthStore';
import { useToastStore } from '../store/useToastStore';
import { playScanBeep, playScanError } from '../utils/soundService';
import FssaiSymbol from '../features/catalog/FssaiSymbol';
import OperationalPolicyFields from '../features/catalog/OperationalPolicyFields';
import SearchableTaxonomyPickerModal from '../features/catalog/SearchableTaxonomyPickerModal';
import { resolveStoreAppAccess } from '../config/rbac';
import {
  DIETARY_CHOICES,
  normalizeMobileUnit,
  POLICY_TYPE_CHOICES,
  safeTrim,
  SKU_STATUS_CHOICES,
  SUB_TABS,
  TEMPERATURE_ZONE_CHOICES,
  UNIT_NORMALIZE_MAP,
  UNIT_OPTIONS,
  extractErrorMessage,
} from '../features/catalog/catalogOptions';

const { width } = Dimensions.get('window');

export default function CatalogPage() {
  const user = useAuthStore(state => state.user);
  const access = resolveStoreAppAccess(user);
  const storesList = Array.isArray(user?.registered_stores_details) ? user.registered_stores_details : [];
  const activeStoreObj = storesList.find((w) => Number(w.id) === Number(user?.store)) || null;
  const hasMegaHub = Boolean(user?.system_has_mega_store ?? storesList.some((w) => w.store_type === 'MEGA_STORE'));
  const isPrivileged = Boolean(user?.is_superuser || ['ADMIN', 'CEO'].includes(user?.role));
  const isCatalogLockedToHub = Boolean(!isPrivileged && hasMegaHub && activeStoreObj && activeStoreObj.store_type !== 'MEGA_STORE');
  const [searchBarcode, setSearchBarcode] = useState('');
  const [loading, setLoading] = useState(false);
  const [selectedProduct, setSelectedProduct] = useState(null);
  const [isNotFound, setIsNotFound] = useState(false);
  const [notFoundBarcode, setNotFoundBarcode] = useState('');
  const [activeSubTab, setActiveSubTab] = useState('photo');

  // Metadata dropdowns
  const [categories, setCategories] = useState([]);
  const [brands, setBrands] = useState([]);
  const [taxonomyPicker, setTaxonomyPicker] = useState(null); // { target: 'edit' | 'create', mode: 'category' | 'brand' }

  // Camera Studio Modal
  const [isCameraOpen, setIsCameraOpen] = useState(false);
  const [photoUploading, setPhotoUploading] = useState(false);

  // COMPLETE PRODUCT EDIT FORM STATE
  const [editForm, setEditForm] = useState({
    // Core
    name: '',
    barcode: '',
    sku: '',
    mrp: '',
    net_quantity: '',
    unit: 'g',
    category: '',
    brand: '',
    hsn_code: '',
    gst_rate: '0.00',
    variant_group: '',
    variant_label: '',
    // Classification (Food vs Non-Food + Dietary)
    is_food: true,
    is_veg: true,
    dietary_preference: 'Veg',
    fssai_license: '',
    ingredients: '',
    storage_instruction: '',
    allergens: '',
    // Shelf Life & Universal Specs
    shelf_life_value: '',
    shelf_life_unit: 'months',
    country_of_origin: 'India',
    manufacturer: '',
    custom_highlights: [], // Array of { key: '', value: '' }
    // SEO & Policies
    description: '',
    search_keywords: '',
    sku_status: 'DRAFT',
    temperature_zone: 'AMBIENT',
    policy_type: 'NON_RETURNABLE',
    return_window_days: '0',
    max_order_quantity: '',
    is_loose_item: false,
    is_exchangeable: false,
    is_active: false,
  });
  const [savingDetails, setSavingDetails] = useState(false);

  // NEW PRODUCT MODAL STATE
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [newPhotoUri, setNewPhotoUri] = useState(null);
  const [newPhotoCropAnchor, setNewPhotoCropAnchor] = useState('center');
  const [isNewProductCameraOpen, setIsNewProductCameraOpen] = useState(false);
  const [newProductForm, setNewProductForm] = useState({
    barcode: '',
    sku: '',
    name: '',
    mrp: '',
    net_quantity: '',
    unit: 'g',
    category: '',
    brand: '',
    hsn_code: '',
    gst_rate: '0.00',
    variant_group: '',
    variant_label: '',
    is_food: true,
    is_veg: true,
    dietary_preference: 'Veg',
    fssai_license: '',
    shelf_life_value: '',
    shelf_life_unit: 'months',
    ingredients: '',
    storage_instruction: '',
    allergens: '',
    country_of_origin: 'India',
    manufacturer: '',
    description: '',
    search_keywords: '',
    sku_status: 'DRAFT',
    temperature_zone: 'AMBIENT',
    policy_type: 'NON_RETURNABLE',
    return_window_days: '0',
    max_order_quantity: '',
    is_loose_item: false,
    is_exchangeable: false,
  });
  const [creatingProduct, setCreatingProduct] = useState(false);

  // Load Categories & Brands
  useFocusEffect(
    useCallback(() => {
      const loadRefData = async () => {
        try {
          const [catsData, brandsData] = await Promise.all([
            api.catalog.getAdminCategories().catch(() => api.catalog.getCategories()),
            api.catalog.getBrands().catch(() => [])
          ]);
          setCategories(Array.isArray(catsData) ? catsData : catsData?.results || []);
          setBrands(Array.isArray(brandsData) ? brandsData : brandsData?.results || []);
        } catch (err) {
          console.warn('Failed to load catalog metadata', err);
        }
      };
      loadRefData();
    }, [])
  );

  const handleCreateBrand = async (brandName) => {
    const created = await api.catalog.createBrand({ name: brandName });
    if (created && created.id) {
      setBrands((prev) => {
        const exists = prev.some((b) => String(b.id) === String(created.id));
        return exists ? prev : [...prev, created].sort((a, b) => (a.name || '').localeCompare(b.name || ''));
      });
      useToastStore.getState().showToast(`Brand "${created.name}" ready`, 'success');
    }
    return created;
  };

  const handleCreateCategory = async (catName, extra = {}) => {
    const created = await api.catalog.createCategory({ name: catName, ...extra });
    if (created && created.id) {
      setCategories((prev) => (prev.some((c) => String(c.id) === String(created.id)) ? prev : [...prev, created]));
      useToastStore.getState().showToast(`Category "${created.name}" created`, 'success');
    }
    return created;
  };

  // Search product by barcode (Fetches full AdminProductSerializer)
  const handleSearch = async (codeToSearch) => {
    const code = safeTrim(typeof codeToSearch === 'string' ? codeToSearch : searchBarcode);
    if (!code) return;

    setLoading(true);
    setIsNotFound(false);
    setSelectedProduct(null);

    try {
      let prod = null;

      try {
        prod = await api.catalog.getAdminProductByBarcode(code);
      } catch (_) {}

      if (!prod) {
        try {
          const scanRes = await api.catalog.scanProduct(code);
          if (scanRes && scanRes.id) {
            prod = scanRes;
            try {
              const fullAdmin = await storeApi.get(`/admin/products/${scanRes.id}/`);
              if (fullAdmin.data && fullAdmin.data.id) {
                prod = fullAdmin.data;
              }
            } catch {}
          }
        } catch (_) {}
      }

      if (!prod) {
        try {
          const searchRes = await api.catalog.searchCatalog(code);
          const list = Array.isArray(searchRes) ? searchRes : (searchRes?.results || []);
          if (list.length > 0) {
            prod = list[0];
          }
        } catch (_) {}
      }

      if (prod && prod.id) {
        playScanBeep();
        setSelectedProduct(prod);
        
        // Parse highlights dictionary safely
        let hl = prod.highlights || {};
        if (typeof hl === 'string') {
          try {
            hl = JSON.parse(hl);
          } catch (e) {
            hl = {};
          }
        }
        if (!hl || typeof hl !== 'object' || Array.isArray(hl)) {
          hl = {};
        }

        const predefinedKeys = ['fssai_license', 'dietary_preference', 'ingredients', 'storage_instruction', 'country_of_origin', 'manufacturer', 'allergen_info'];
        const customs = [];
        Object.keys(hl).forEach(k => {
          if (!predefinedKeys.includes(k) && hl[k] != null && safeTrim(hl[k])) {
            customs.push({ key: String(k), value: String(hl[k]) });
          }
        });

        const categoryVal = typeof prod.category === 'object' && prod.category !== null 
          ? String(prod.category.id) 
          : (prod.category ? String(prod.category) : '');
        const brandVal = typeof prod.brand === 'object' && prod.brand !== null 
          ? String(prod.brand.id) 
          : (prod.brand ? String(prod.brand) : '');

        const isFoodVal = Boolean(prod.is_food);
        let dietVal = hl.dietary_preference ? String(hl.dietary_preference) : '';
        if (isFoodVal && !dietVal) {
          dietVal = prod.is_veg ? 'Veg' : 'Non-Veg';
        }
        const isVegVal = isFoodVal
          ? (dietVal
            ? ['Veg', 'Vegan', 'Gluten-Free', 'Pure Veg', 'Vegetarian'].includes(dietVal)
            : Boolean(prod.is_veg))
          : false;

        setEditForm({
          name: prod.name || '',
          barcode: prod.barcode || code,
          sku: prod.sku || prod.barcode || code,
          mrp: String(prod.mrp ?? ''),
          net_quantity: String(prod.net_quantity ?? ''),
          unit: normalizeMobileUnit(prod.unit || 'g'),
          category: categoryVal,
          brand: brandVal,
          hsn_code: prod.hsn_code || '',
          gst_rate: prod.gst_rate != null ? String(prod.gst_rate) : '0.00',
          variant_group: prod.variant_group || '',
          variant_label: prod.variant_label || '',
          is_food: isFoodVal,
          is_veg: isVegVal,
          dietary_preference: dietVal,
          fssai_license: prod.fssai_license || (isFoodVal && hl.fssai_license ? String(hl.fssai_license) : ''),
          ingredients: isFoodVal && hl.ingredients ? String(hl.ingredients) : '',
          storage_instruction: hl.storage_instruction ? String(hl.storage_instruction) : '',
          allergens: prod.allergens || (hl.allergen_info ? String(hl.allergen_info) : ''),
          shelf_life_value: prod.shelf_life_value != null ? String(prod.shelf_life_value) : '',
          shelf_life_unit: prod.shelf_life_unit || 'months',
          country_of_origin: prod.country_of_origin || (hl.country_of_origin ? String(hl.country_of_origin) : 'India'),
          manufacturer: hl.manufacturer ? String(hl.manufacturer) : '',
          custom_highlights: customs,
          description: prod.description || '',
          search_keywords: prod.search_keywords || '',
          sku_status: prod.sku_status || 'DRAFT',
          temperature_zone: prod.temperature_zone || 'AMBIENT',
          policy_type: prod.policy_type || (prod.is_exchangeable ? 'REPLACEMENT_ONLY' : 'NON_RETURNABLE'),
          return_window_days: prod.return_window_days != null ? String(prod.return_window_days) : '0',
          max_order_quantity: prod.max_order_quantity != null ? String(prod.max_order_quantity) : '',
          is_loose_item: Boolean(prod.is_loose_item),
          is_exchangeable: Boolean(prod.is_exchangeable),
          is_active: prod.sku_status === 'LIVE' ? prod.is_active !== false : false,
        });
      } else {
        playScanError();
        setIsNotFound(true);
        setNotFoundBarcode(code);
        useToastStore.getState().showToast(`Barcode "${code}" was not found in the Master Catalog.`, "info");
      }
    } catch (err) {
      playScanError();
      setIsNotFound(true);
      setNotFoundBarcode(code);
      useToastStore.getState().showToast(`Barcode "${code}" was not found in the Master Catalog.`, "info");
    } finally {
      setLoading(false);
    }
  };

  // Upload Photo for Selected Product
  const handlePhotoCaptured = async (photo, cropAnchor = 'center') => {
    if (!selectedProduct) return;
    setPhotoUploading(true);
    try {
      const updated = await api.catalog.uploadProductImage(
        selectedProduct.id,
        photo,
        selectedProduct.barcode,
        cropAnchor
      );
      useToastStore.getState().showToast('Photo uploaded & saved as 1:1 WebP!', 'success');
      const rawImg = updated?.image || updated?.image_primary || updated?.image_url;
      if (rawImg) {
        const cacheBusted = rawImg.includes('?') ? `${rawImg}&t=${Date.now()}` : `${rawImg}?t=${Date.now()}`;
        setSelectedProduct(prev => ({
          ...prev,
          ...(updated || {}),
          image: cacheBusted,
          image_url: cacheBusted,
          image_primary: cacheBusted
        }));
      } else {
        handleSearch(selectedProduct.barcode);
      }
      return updated;
    } catch (err) {
      useToastStore.getState().showToast(extractErrorMessage(err, 'Failed to upload photo'), 'error');
      throw err;
    } finally {
      setPhotoUploading(false);
    }
  };

  // Toggle Food vs Non-Food with full state harmony
  const handleToggleFood = (isFoodVal) => {
    setEditForm(prev => {
      const next = { ...prev, is_food: isFoodVal };
      if (!isFoodVal) {
        // Non-food: Disable veg requirement & clear dietary
        next.is_veg = false;
        next.dietary_preference = '';
      } else {
        // Food: default to Veg if not set
        if (!next.dietary_preference) {
          next.dietary_preference = 'Veg';
          next.is_veg = true;
        } else {
          next.is_veg = ['Veg', 'Vegetarian', 'Vegan', 'Gluten-Free'].includes(next.dietary_preference);
        }
      }
      return next;
    });
  };

  // Select Dietary Preference
  const handleSelectDietary = (prefId) => {
    const choice = DIETARY_CHOICES.find(d => d.id === prefId);
    setEditForm(prev => ({
      ...prev,
      dietary_preference: prefId,
      is_veg: choice ? choice.isVeg : (prefId !== 'Non-Veg'),
    }));
  };

  // Custom highlights helpers
  const handleAddCustomHighlight = () => {
    setEditForm(prev => ({
      ...prev,
      custom_highlights: [...prev.custom_highlights, { key: '', value: '' }]
    }));
  };

  const handleUpdateCustomHighlight = (index, field, val) => {
    setEditForm(prev => {
      const next = [...prev.custom_highlights];
      next[index] = { ...next[index], [field]: val };
      return { ...prev, custom_highlights: next };
    });
  };

  const handleRemoveCustomHighlight = (index) => {
    setEditForm(prev => ({
      ...prev,
      custom_highlights: prev.custom_highlights.filter((_, i) => i !== index)
    }));
  };

  // CLEAR & READY FOR NEXT SCAN
  const handleClearProduct = () => {
    setSelectedProduct(null);
    setSearchBarcode('');
    setIsNotFound(false);
    setNotFoundBarcode('');
    setActiveSubTab('photo');
    setEditForm({
      name: '',
      barcode: '',
      sku: '',
      mrp: '',
      net_quantity: '',
      unit: 'g',
      category: '',
      brand: '',
      hsn_code: '',
      gst_rate: '0.00',
      variant_group: '',
      variant_label: '',
      is_food: true,
      is_veg: true,
      dietary_preference: 'Veg',
      fssai_license: '',
      ingredients: '',
      storage_instruction: '',
      allergens: '',
      shelf_life_value: '',
      shelf_life_unit: 'months',
      country_of_origin: 'India',
      manufacturer: '',
      custom_highlights: [],
      description: '',
      search_keywords: '',
      sku_status: 'DRAFT',
      temperature_zone: 'AMBIENT',
      policy_type: 'NON_RETURNABLE',
      return_window_days: '0',
      max_order_quantity: '',
      is_loose_item: false,
      is_exchangeable: false,
      is_active: false,
    });
  };

  // SAVE PRODUCT CHANGES TO BACKEND
  const handleSaveDetails = async () => {
    if (!selectedProduct) return;
    if (!safeTrim(editForm.name)) {
      useToastStore.getState().showToast('Product name cannot be empty', 'error');
      return;
    }
    if (!editForm.mrp || parseFloat(editForm.mrp) <= 0) {
      useToastStore.getState().showToast('Please enter a valid MRP', 'error');
      return;
    }

    setSavingDetails(true);
    try {
      const highlightsObj = {};
      if (editForm.is_food) {
        if (safeTrim(editForm.fssai_license)) highlightsObj.fssai_license = safeTrim(editForm.fssai_license);
        if (safeTrim(editForm.dietary_preference)) highlightsObj.dietary_preference = safeTrim(editForm.dietary_preference);
        if (safeTrim(editForm.ingredients)) highlightsObj.ingredients = safeTrim(editForm.ingredients);
        if (safeTrim(editForm.storage_instruction)) highlightsObj.storage_instruction = safeTrim(editForm.storage_instruction);
      }
      if (safeTrim(editForm.allergens)) highlightsObj.allergen_info = safeTrim(editForm.allergens);
      if (safeTrim(editForm.country_of_origin)) highlightsObj.country_of_origin = safeTrim(editForm.country_of_origin);
      if (safeTrim(editForm.manufacturer)) highlightsObj.manufacturer = safeTrim(editForm.manufacturer);
      highlightsObj.cold_chain = editForm.temperature_zone !== 'AMBIENT';
      
      // Append custom highlights
      (editForm.custom_highlights || []).forEach(ch => {
        if (ch && safeTrim(ch.key) && safeTrim(ch.value)) {
          highlightsObj[safeTrim(ch.key)] = safeTrim(ch.value);
        }
      });

      const isVegDerived = editForm.is_food 
        ? Boolean(['Veg', 'Vegetarian', 'Vegan', 'Gluten-Free', 'Pure Veg'].includes(editForm.dietary_preference))
        : false;

      const parsedMoq = safeTrim(editForm.max_order_quantity)
        ? parseInt(editForm.max_order_quantity, 10)
        : null;

      const payload = {
        name: safeTrim(editForm.name),
        sku: safeTrim(editForm.sku) || safeTrim(editForm.barcode),
        mrp: parseFloat(editForm.mrp) || 0,
        net_quantity: parseFloat(editForm.net_quantity) || 0,
        unit: normalizeMobileUnit(editForm.unit),
        hsn_code: safeTrim(editForm.hsn_code),
        gst_rate: parseFloat(editForm.gst_rate) || 0,
        variant_group: safeTrim(editForm.variant_group) || null,
        variant_label: safeTrim(editForm.variant_label) || null,
        fssai_license: safeTrim(editForm.fssai_license) || '',
        allergens: safeTrim(editForm.allergens) || '',
        country_of_origin: safeTrim(editForm.country_of_origin) || 'India',
        is_food: Boolean(editForm.is_food),
        is_veg: isVegDerived,
        is_loose_item: false,
        shelf_life_value: editForm.shelf_life_value ? parseInt(editForm.shelf_life_value, 10) : null,
        shelf_life_unit: editForm.shelf_life_unit,
        description: safeTrim(editForm.description),
        search_keywords: safeTrim(editForm.search_keywords),
        sku_status: editForm.sku_status || 'DRAFT',
        temperature_zone: editForm.temperature_zone || 'AMBIENT',
        policy_type: editForm.policy_type || 'NON_RETURNABLE',
        return_window_days: parseInt(editForm.return_window_days || '0', 10) || 0,
        max_order_quantity: Number.isNaN(parsedMoq) ? null : parsedMoq,
        is_exchangeable: Boolean(editForm.policy_type !== 'NON_RETURNABLE' || editForm.is_exchangeable),
        is_active: (editForm.sku_status || 'DRAFT') === 'LIVE' ? Boolean(editForm.is_active) : false,
        highlights: highlightsObj
      };

      if (editForm.category) payload.category = parseInt(editForm.category, 10);
      payload.brand = editForm.brand ? parseInt(editForm.brand, 10) : null;

      await api.catalog.updateProduct(selectedProduct.id, payload);
      useToastStore.getState().showToast('Product saved! Ready for next item.', 'success');
      handleClearProduct();
    } catch (err) {
      useToastStore.getState().showToast(extractErrorMessage(err, 'Failed to update product'), 'error');
    } finally {
      setSavingDetails(false);
    }
  };

  // Open Create Modal
  const openCreateModal = (presetBarcode = '') => {
    const cleanBarcode = typeof presetBarcode === 'string' ? presetBarcode : '';
    setNewProductForm({
      barcode: cleanBarcode,
      sku: cleanBarcode,
      name: '',
      mrp: '',
      net_quantity: '',
      unit: 'g',
      category: '',
      brand: '',
      hsn_code: '',
      gst_rate: '0.00',
      variant_group: '',
      variant_label: '',
      is_food: true,
      is_veg: true,
      dietary_preference: 'Veg',
      fssai_license: '',
      shelf_life_value: '',
      shelf_life_unit: 'months',
      ingredients: '',
      storage_instruction: '',
      allergens: '',
      country_of_origin: 'India',
      manufacturer: '',
      description: '',
      search_keywords: '',
      sku_status: 'DRAFT',
      temperature_zone: 'AMBIENT',
      policy_type: 'NON_RETURNABLE',
      return_window_days: '0',
      max_order_quantity: '',
      is_loose_item: false,
      is_exchangeable: false,
    });
    setNewPhotoUri(null);
    setNewPhotoCropAnchor('center');
    setIsCreateModalOpen(true);
  };

  // Create Product helper for Food toggle
  const handleNewProductToggleFood = (isFoodVal) => {
    setNewProductForm(prev => ({
      ...prev,
      is_food: isFoodVal,
      is_veg: isFoodVal ? (prev.dietary_preference !== 'Non-Veg') : false,
      dietary_preference: isFoodVal ? (prev.dietary_preference || 'Veg') : ''
    }));
  };

  const handleNewProductSelectDietary = (prefId) => {
    const choice = DIETARY_CHOICES.find(d => d.id === prefId);
    setNewProductForm(prev => ({
      ...prev,
      dietary_preference: prefId,
      is_veg: choice ? choice.isVeg : (prefId !== 'Non-Veg')
    }));
  };

  // Submit New Product (1-by-1)
  const handleCreateProduct = async () => {
    if (!safeTrim(newProductForm.barcode)) {
      useToastStore.getState().showToast('Barcode is required', 'error');
      return;
    }
    if (!safeTrim(newProductForm.name)) {
      useToastStore.getState().showToast('Product name is required', 'error');
      return;
    }
    if (!newProductForm.mrp || parseFloat(newProductForm.mrp) <= 0) {
      useToastStore.getState().showToast('Valid MRP is required', 'error');
      return;
    }
    if (!newProductForm.category) {
      useToastStore.getState().showToast('Please select a product category', 'error');
      return;
    }

    setCreatingProduct(true);
    try {
      const highlightsObj = {};
      if (newProductForm.is_food) {
        if (safeTrim(newProductForm.dietary_preference)) highlightsObj.dietary_preference = safeTrim(newProductForm.dietary_preference);
        if (safeTrim(newProductForm.fssai_license)) highlightsObj.fssai_license = safeTrim(newProductForm.fssai_license);
        if (safeTrim(newProductForm.ingredients)) highlightsObj.ingredients = safeTrim(newProductForm.ingredients);
        if (safeTrim(newProductForm.storage_instruction)) highlightsObj.storage_instruction = safeTrim(newProductForm.storage_instruction);
      }
      if (safeTrim(newProductForm.allergens)) highlightsObj.allergen_info = safeTrim(newProductForm.allergens);
      if (safeTrim(newProductForm.country_of_origin)) highlightsObj.country_of_origin = safeTrim(newProductForm.country_of_origin);
      if (safeTrim(newProductForm.manufacturer)) highlightsObj.manufacturer = safeTrim(newProductForm.manufacturer);
      highlightsObj.cold_chain = newProductForm.temperature_zone !== 'AMBIENT';

      const isVegDerived = newProductForm.is_food 
        ? Boolean(['Veg', 'Vegetarian', 'Vegan', 'Gluten-Free', 'Pure Veg'].includes(newProductForm.dietary_preference))
        : false;

      const formData = new FormData();
      formData.append('barcode', safeTrim(newProductForm.barcode));
      formData.append('sku', safeTrim(newProductForm.sku) || safeTrim(newProductForm.barcode));
      formData.append('name', safeTrim(newProductForm.name));
      formData.append('mrp', parseFloat(newProductForm.mrp) || 0);
      formData.append('net_quantity', parseFloat(newProductForm.net_quantity) || 1);
      formData.append('unit', normalizeMobileUnit(newProductForm.unit || 'g'));
      formData.append('hsn_code', safeTrim(newProductForm.hsn_code));
      formData.append('gst_rate', parseFloat(newProductForm.gst_rate) || 0);
      formData.append('fssai_license', safeTrim(newProductForm.fssai_license) || '');
      formData.append('allergens', safeTrim(newProductForm.allergens) || '');
      formData.append('country_of_origin', safeTrim(newProductForm.country_of_origin) || 'India');
      formData.append('is_food', Boolean(newProductForm.is_food));
      formData.append('is_veg', isVegDerived);
      formData.append('is_loose_item', false);
      formData.append('is_active', (newProductForm.sku_status || 'DRAFT') === 'LIVE');
      formData.append('sku_status', newProductForm.sku_status || 'DRAFT');
      formData.append('temperature_zone', newProductForm.temperature_zone || 'AMBIENT');
      formData.append('policy_type', newProductForm.policy_type || 'NON_RETURNABLE');
      formData.append('return_window_days', parseInt(newProductForm.return_window_days || '0', 10) || 0);
      formData.append('max_order_quantity', safeTrim(newProductForm.max_order_quantity) || '');
      formData.append('is_exchangeable', Boolean(newProductForm.policy_type !== 'NON_RETURNABLE' || newProductForm.is_exchangeable));
      formData.append('description', safeTrim(newProductForm.description));
      formData.append('search_keywords', safeTrim(newProductForm.search_keywords));
      if (newProductForm.variant_group) {
        formData.append('variant_group', safeTrim(newProductForm.variant_group));
      }
      if (newProductForm.variant_label) {
        formData.append('variant_label', safeTrim(newProductForm.variant_label));
      }
      formData.append('highlights', JSON.stringify(highlightsObj));

      if (newProductForm.category) {
        formData.append('category', newProductForm.category);
      }
      if (newProductForm.brand) {
        formData.append('brand', newProductForm.brand);
      }
      if (newProductForm.shelf_life_value) {
        formData.append('shelf_life_value', newProductForm.shelf_life_value);
        formData.append('shelf_life_unit', newProductForm.shelf_life_unit || 'months');
      }

      if (newPhotoUri) {
        const cleanUri = String(newPhotoUri || '').split('?')[0].split('#')[0];
        const normalizedUri = Platform.OS === 'android' && !cleanUri.startsWith('file://') && !cleanUri.startsWith('content://')
          ? `file://${cleanUri}`
          : cleanUri;
        const filename = normalizedUri.split('/').pop() || `packet_${newProductForm.barcode}.jpg`;
        const match = /\.(\w+)$/.exec(filename);
        const ext = match ? match[1].toLowerCase() : 'jpg';
        const mimeType = ext === 'png' ? 'image/png' : (ext === 'webp' ? 'image/webp' : 'image/jpeg');

        formData.append('image', {
          uri: normalizedUri,
          name: filename,
          type: mimeType
        });
        formData.append('image_primary', {
          uri: normalizedUri,
          name: filename,
          type: mimeType
        });
        formData.append('crop_anchor', newPhotoCropAnchor || 'center');
      }

      await api.catalog.addNewProduct(formData);
      useToastStore.getState().showToast('Product created successfully in Master Catalog!', 'success');
      setIsCreateModalOpen(false);
      handleSearch(newProductForm.barcode);
    } catch (err) {
      useToastStore.getState().showToast(extractErrorMessage(err, 'Failed to create product'), 'error');
    } finally {
      setCreatingProduct(false);
    }
  };

  const rawImage = selectedProduct?.image_primary || selectedProduct?.image || selectedProduct?.image_url;
  const currentImageUri = rawImage ? getFullImageUrl(rawImage) : null;

  if (isCatalogLockedToHub) {
    return (
      <SafeAreaView style={[styles.safeArea, { justifyContent: 'center', alignItems: 'center', padding: 24 }]}>
        <View style={{ backgroundColor: '#1E1E1E', borderWidth: 1, borderColor: '#374151', borderRadius: 16, padding: 24, alignItems: 'center', maxWidth: 340 }}>
          <Layers size={40} color="#FBBF24" style={{ marginBottom: 12 }} />
          <Text style={{ color: '#FFFFFF', fontSize: 18, fontWeight: 'bold', textAlign: 'center' }}>
            Managed at Mega Store Hub
          </Text>
          <Text style={{ color: '#9CA3AF', fontSize: 13, textAlign: 'center', marginTop: 8, lineHeight: 19 }}>
            Master Catalog & FMCG onboarding are centralized at the Mega Store Hub. Receive dispatch boxes in Inbound or scan inventory bins instead.
          </Text>
        </View>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.safeArea}>
      {/* TOP HEADER */}
      <View style={styles.header}>
        <View style={{ flex: 1, paddingRight: 10 }}>
          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
            <Layers size={20} color="#00E676" />
            <Text style={styles.headerTitle}>Master Catalog Studio</Text>
          </View>
          <Text style={styles.headerSub}>Manage product registry, packet photos & specifications</Text>
        </View>

        <TouchableOpacity
          onPress={() => openCreateModal()}
          style={styles.headerAddBtn}
          activeOpacity={0.8}
        >
          <Plus size={16} color="#000" />
          <Text style={styles.headerAddBtnText}>Add SKU</Text>
        </TouchableOpacity>
      </View>

      <ScrollView
        style={{ flex: 1 }}
        contentContainerStyle={{ padding: 14, paddingBottom: 60 }}
        keyboardShouldPersistTaps="handled"
      >
        {/* UNIVERSAL SCANNER & SEARCH BAR */}
        <View style={{ marginBottom: 14 }}>
          <UniversalScanner
            value={searchBarcode}
            onChangeText={(txt) => setSearchBarcode(txt)}
            onSubmit={(code) => handleSearch(code)}
            placeholder="Scan barcode or type SKU name to inspect..."
            icon={Barcode}
            autoFocus={false}
          />
        </View>

        {loading && (
          <View style={styles.centerLoading}>
            <ActivityIndicator size="large" color="#00E676" />
            <Text style={{ color: '#888', marginTop: 10, fontSize: 13, fontWeight: '600' }}>
              Fetching product attributes from Master Catalog...
            </Text>
          </View>
        )}

        {/* EMPTY / WELCOME STATE */}
        {!loading && !selectedProduct && !isNotFound && (
          <View style={styles.emptyGuideCard}>
            <View style={styles.emptyGuideIconBox}>
              <Barcode size={36} color="#00E676" />
            </View>
            <Text style={styles.emptyGuideTitle}>Scan or Search Any Product</Text>
            <Text style={styles.emptyGuideSub}>
              Scan a packet barcode or type a keyword to inspect its master attributes, take 1:1 camera photos, or update FSSAI/dietary specifications.
            </Text>
            
            <View style={styles.emptyGuideTipBox}>
              <Info size={16} color="#38BDF8" style={{ marginTop: 2, marginRight: 8 }} />
              <Text style={styles.emptyGuideTipText}>
                Master Catalog controls central SKU data, pack sizes, shelf life, and photos across customer app and POS.
              </Text>
            </View>

            <TouchableOpacity
              onPress={() => openCreateModal()}
              style={styles.emptyGuideCreateBtn}
              activeOpacity={0.8}
            >
              <Plus size={18} color="#000" style={{ marginRight: 6 }} />
              <Text style={styles.emptyGuideCreateBtnText}>Create New SKU Manually</Text>
            </TouchableOpacity>
          </View>
        )}

        {/* NOT FOUND STATE */}
        {!loading && isNotFound && (
          <View style={styles.notFoundCard}>
            <AlertTriangle size={40} color="#FF9100" style={{ marginBottom: 10 }} />
            <Text style={styles.notFoundTitle}>Barcode Not in Catalog</Text>
            <Text style={styles.notFoundSub}>
              Barcode <Text style={{ color: '#00E676', fontWeight: 'bold' }}>{notFoundBarcode}</Text> is not yet registered in the Master Catalog.
            </Text>
            <TouchableOpacity
              onPress={() => openCreateModal(notFoundBarcode)}
              style={styles.createNowBtn}
              activeOpacity={0.8}
            >
              <Plus size={18} color="#000" style={{ marginRight: 6 }} />
              <Text style={styles.createNowBtnText}>Register This SKU Now</Text>
            </TouchableOpacity>
          </View>
        )}

        {/* PRODUCT INSPECTOR & EDIT SUITE */}
        {!loading && selectedProduct && (
          <View>
            {/* Header Product Card */}
            <View style={styles.productBanner}>
              <View style={{ flex: 1, paddingRight: 10 }}>
                <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 2 }}>
                  <Text style={[styles.bannerName, { flex: 1, paddingRight: 8 }]} numberOfLines={2}>
                    {selectedProduct.name}
                  </Text>
                  <TouchableOpacity
                    onPress={handleClearProduct}
                    style={styles.bannerCloseBtn}
                    activeOpacity={0.7}
                    hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }}
                  >
                    <X size={15} color="#888" />
                  </TouchableOpacity>
                </View>
                
                <View style={{ flexDirection: 'row', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginTop: 6 }}>
                  <View style={styles.bannerBarcodePill}>
                    <Barcode size={12} color="#888" style={{ marginRight: 4 }} />
                    <Text style={styles.bannerBarcodeText}>#{selectedProduct.barcode}</Text>
                  </View>

                  <View style={styles.bannerMrpPill}>
                    <Text style={styles.bannerMrpText}>₹{selectedProduct.mrp}</Text>
                  </View>

                  {/* Food / Veg status pill */}
                  {editForm.is_food ? (
                    <View style={[
                      styles.bannerFoodBadge,
                      {
                        backgroundColor: editForm.dietary_preference === 'Non-Veg' ? '#EF444415' : '#00E67615',
                        borderColor: editForm.dietary_preference === 'Non-Veg' ? '#EF444450' : '#00E67650'
                      }
                    ]}>
                      <FssaiSymbol isVeg={editForm.dietary_preference !== 'Non-Veg'} size={12} />
                      <Text style={[
                        styles.bannerFoodBadgeText,
                        { color: editForm.dietary_preference === 'Non-Veg' ? '#EF4444' : '#00E676' }
                      ]}>
                        {editForm.dietary_preference === 'Non-Veg' ? 'Non-Veg' : 'Pure Veg'}
                      </Text>
                    </View>
                  ) : (
                    <View style={styles.bannerNonFoodBadge}>
                      <Package size={12} color="#38BDF8" style={{ marginRight: 4 }} />
                      <Text style={styles.bannerNonFoodBadgeText}>Non-Food</Text>
                    </View>
                  )}

                  {/* Active / Inactive pill */}
                  <View style={[
                    styles.bannerStatusPill,
                    {
                      backgroundColor: editForm.is_active ? '#00E67615' : '#44444420',
                      borderColor: editForm.is_active ? '#00E67640' : '#55555540'
                    }
                  ]}>
                    <View style={[styles.statusDot, { backgroundColor: editForm.is_active ? '#00E676' : '#777' }]} />
                    <Text style={[
                      styles.bannerStatusPillText,
                      { color: editForm.is_active ? '#00E676' : '#888' }
                    ]}>
                      {editForm.is_active ? 'Live' : 'Inactive'}
                    </Text>
                  </View>
                </View>
              </View>

              {/* Thumbnail with camera badge */}
              <TouchableOpacity
                onPress={() => setIsCameraOpen(true)}
                activeOpacity={0.8}
                style={styles.bannerThumbnailBox}
              >
                {currentImageUri ? (
                  <Image source={{ uri: currentImageUri }} style={styles.bannerThumbnail} resizeMode="cover" />
                ) : (
                  <View style={[styles.bannerThumbnail, styles.bannerThumbnailEmpty]}>
                    <Camera size={20} color="#666" />
                  </View>
                )}
                <View style={styles.bannerThumbnailCameraBadge}>
                  <Camera size={10} color="#000" />
                </View>
              </TouchableOpacity>
            </View>

            {/* 4 SUB-TABS SEGMENTED CONTROL */}
            <View style={styles.subTabsRow}>
              {SUB_TABS.map(tab => {
                const isCurrent = activeSubTab === tab.id;
                const IconComponent = tab.icon;
                return (
                  <TouchableOpacity
                    key={tab.id}
                    onPress={() => setActiveSubTab(tab.id)}
                    style={[styles.subTabItem, isCurrent && styles.subTabItemActive]}
                    activeOpacity={0.7}
                  >
                    <IconComponent
                      size={15}
                      color={isCurrent ? '#00E676' : '#888'}
                      style={{ marginRight: 5 }}
                    />
                    <Text
                      style={[styles.subTabItemText, isCurrent && styles.subTabItemTextActive]}
                      numberOfLines={1}
                    >
                      {tab.label}
                    </Text>
                  </TouchableOpacity>
                );
              })}
            </View>

            {/* TAB 1: PHOTO STUDIO */}
            {activeSubTab === 'photo' && (
              <View style={styles.card}>
                <View style={styles.cardHeader}>
                  <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                    <Camera size={18} color="#00E676" />
                    <Text style={styles.cardTitle}>Packet Photo Studio</Text>
                  </View>
                  <View style={styles.statusBadge}>
                    <Text style={styles.statusBadgeText}>1:1 WebP Auto-Crop</Text>
                  </View>
                </View>

                {/* Photo Preview Box */}
                <View style={styles.photoContainer}>
                  {photoUploading ? (
                    <View style={styles.photoLoadingOverlay}>
                      <ActivityIndicator size="large" color="#00E676" />
                      <Text style={{ color: '#FFF', marginTop: 12, fontWeight: 'bold', fontSize: 14 }}>
                        Uploading & Processing 1:1 WebP...
                      </Text>
                      <Text style={{ color: '#888', marginTop: 4, fontSize: 12 }}>
                        Optimizing for instant customer app loading
                      </Text>
                    </View>
                  ) : currentImageUri ? (
                    <TouchableOpacity
                      onPress={() => setIsCameraOpen(true)}
                      disabled={photoUploading}
                      style={{ width: '100%', height: 260, position: 'relative' }}
                      activeOpacity={0.8}
                    >
                      <Image
                        source={{ uri: currentImageUri }}
                        style={{ width: '100%', height: '100%', borderRadius: 12 }}
                        resizeMode="contain"
                      />
                      <View style={styles.photoAttachedBadge}>
                        <CheckCircle2 size={13} color="#000" style={{ marginRight: 4 }} />
                        <Text style={styles.photoAttachedText}>Photo Live on App</Text>
                      </View>
                    </TouchableOpacity>
                  ) : (
                    <TouchableOpacity
                      onPress={() => setIsCameraOpen(true)}
                      style={styles.emptyPhotoBox}
                      activeOpacity={0.7}
                    >
                      <View style={styles.cameraIconCircle}>
                        <Camera size={34} color="#00E676" />
                      </View>
                      <Text style={styles.emptyPhotoTitle}>No Packet Photo Attached</Text>
                      <Text style={styles.emptyPhotoSub}>
                        Hold packet straight in good lighting and tap below to photograph with camera
                      </Text>
                    </TouchableOpacity>
                  )}
                </View>

                <TouchableOpacity
                  onPress={() => setIsCameraOpen(true)}
                  disabled={photoUploading}
                  style={styles.snapPhotoBtn}
                  activeOpacity={0.8}
                >
                  <Camera size={18} color="#000" style={{ marginRight: 8 }} />
                  <Text style={styles.snapPhotoBtnText}>
                    {currentImageUri ? 'Retake / Change Packet Photo' : 'Snap Packet Photo with Camera'}
                  </Text>
                </TouchableOpacity>

                {currentImageUri && (
                  <TouchableOpacity
                    onPress={handleSaveDetails}
                    disabled={savingDetails || photoUploading}
                    style={styles.photoDoneNextBtn}
                    activeOpacity={0.8}
                  >
                    <CheckCircle2 size={16} color="#00E676" style={{ marginRight: 6 }} />
                    <Text style={styles.photoDoneNextBtnText}>Photo Ready! Save & Next SKU</Text>
                  </TouchableOpacity>
                )}

                <View style={styles.tipBox}>
                  <Info size={14} color="#888" style={{ marginTop: 2, marginRight: 6 }} />
                  <Text style={styles.tipBoxText}>
                    The studio automatically focuses, centers, and compresses the image to a square WebP format for fast delivery on slow mobile networks.
                  </Text>
                </View>
              </View>
            )}

            {/* TAB 2: BASIC & PRICING DETAILS */}
            {activeSubTab === 'core' && (
              <View style={styles.card}>
                <View style={styles.cardHeader}>
                  <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                    <Tag size={18} color="#60A5FA" />
                    <Text style={styles.cardTitle}>Basic & Pricing Details</Text>
                  </View>
                  <Text style={{ color: '#888', fontSize: 12, fontFamily: 'monospace' }}>
                    #{selectedProduct.barcode}
                  </Text>
                </View>

                {/* Product Name */}
                <View style={styles.inputGroup}>
                  <Text style={styles.label}>Product Name *</Text>
                  <TextInput
                    style={styles.textInput}
                    value={editForm.name}
                    onChangeText={(val) => setEditForm(prev => ({ ...prev, name: val }))}
                    placeholder="e.g. Aashirvaad Superior MP Atta 5kg"
                    placeholderTextColor="#666"
                  />
                </View>

                {/* Store SKU (Internal Identifier) */}
                <View style={styles.inputGroup}>
                  <Text style={styles.label}>Store SKU (Internal Stock Code)</Text>
                  <TextInput
                    style={[styles.textInput, { fontFamily: 'monospace' }]}
                    value={editForm.sku}
                    onChangeText={(val) => setEditForm(prev => ({ ...prev, sku: val }))}
                    placeholder="Defaults to Barcode"
                    placeholderTextColor="#666"
                    autoCapitalize="characters"
                  />
                  <Text style={{ color: '#888', fontSize: 11, marginTop: 4 }}>
                    Barcode: {selectedProduct.barcode || 'N/A'} (Physical package scan code)
                  </Text>
                </View>

                {/* MRP & Net Quantity */}
                <View style={styles.row}>
                  <View style={[styles.inputGroup, { flex: 1 }]}>
                    <Text style={styles.label}>MRP (₹) *</Text>
                    <TextInput
                      style={[styles.textInput, { fontFamily: 'monospace', fontWeight: 'bold', fontSize: 15 }]}
                      value={editForm.mrp}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, mrp: val }))}
                      keyboardType="numeric"
                      placeholder="250.00"
                      placeholderTextColor="#666"
                    />
                  </View>

                  <View style={[styles.inputGroup, { flex: 1.2 }]}>
                    <Text style={styles.label}>Pack Size / Weight *</Text>
                    <View style={{ flexDirection: 'row', gap: 6 }}>
                      <TextInput
                        style={[styles.textInput, { flex: 1, fontFamily: 'monospace', fontSize: 14 }]}
                        value={editForm.net_quantity}
                        onChangeText={(val) => setEditForm(prev => ({ ...prev, net_quantity: val }))}
                        keyboardType="numeric"
                        placeholder="5"
                        placeholderTextColor="#666"
                      />
                      <View style={styles.unitPickerBox}>
                        <Text style={{ color: '#00E676', fontWeight: 'bold' }}>{editForm.unit}</Text>
                      </View>
                    </View>
                  </View>
                </View>

                {/* Unit Selector Chips */}
                <View style={{ marginBottom: 14 }}>
                  <Text style={[styles.subLabel, { marginBottom: 6 }]}>Select Unit Measure:</Text>
                  <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6 }}>
                    {UNIT_OPTIONS.map(u => (
                      <TouchableOpacity
                        key={u}
                        onPress={() => setEditForm(prev => ({ ...prev, unit: u }))}
                        style={[
                          styles.unitPill,
                          editForm.unit === u && styles.unitPillActive
                        ]}
                      >
                        <Text style={[styles.unitPillText, editForm.unit === u && styles.unitPillTextActive]}>
                          {u}
                        </Text>
                      </TouchableOpacity>
                    ))}
                  </View>
                </View>

                {/* HSN Code & GST Tax Rate */}
                <View style={styles.row}>
                  <View style={[styles.inputGroup, { flex: 1.4 }]}>
                    <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                      <Text style={styles.label}>HSN Code</Text>
                      <Text style={{ color: '#666', fontSize: 11 }}>Optional</Text>
                    </View>
                    <TextInput
                      style={[styles.textInput, { fontFamily: 'monospace' }]}
                      value={editForm.hsn_code}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, hsn_code: val }))}
                      placeholder="e.g. 110100"
                      placeholderTextColor="#666"
                    />
                  </View>
                  <View style={[styles.inputGroup, { flex: 1 }]}>
                    <Text style={styles.label}>GST Rate (%)</Text>
                    <TextInput
                      style={[styles.textInput, { fontFamily: 'monospace' }]}
                      value={editForm.gst_rate}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, gst_rate: val }))}
                      placeholder="0.00"
                      placeholderTextColor="#666"
                      keyboardType="decimal-pad"
                    />
                  </View>
                </View>

                {/* Variant Family & Option Label */}
                <View style={styles.row}>
                  <View style={[styles.inputGroup, { flex: 1.2 }]}>
                    <Text style={styles.label}>Variant Group (Family)</Text>
                    <TextInput
                      style={[styles.textInput, { fontFamily: 'monospace', fontSize: 13 }]}
                      value={editForm.variant_group}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, variant_group: val }))}
                      placeholder="e.g. maggi-masala"
                      placeholderTextColor="#666"
                      autoCapitalize="none"
                    />
                  </View>
                  <View style={[styles.inputGroup, { flex: 1 }]}>
                    <Text style={styles.label}>Variant Label</Text>
                    <TextInput
                      style={[styles.textInput, { fontSize: 13 }]}
                      value={editForm.variant_label}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, variant_label: val }))}
                      placeholder="e.g. 140g / L / Red"
                      placeholderTextColor="#666"
                    />
                  </View>
                </View>

                {/* Category Selector (All Categories + Search + Create) */}
                <View style={styles.inputGroup}>
                  <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <Text style={styles.label}>Product Category ({categories.length})</Text>
                    <TouchableOpacity onPress={() => setTaxonomyPicker({ target: 'edit', mode: 'category' })}>
                      <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>Browse / + New</Text>
                    </TouchableOpacity>
                  </View>
                  <TouchableOpacity
                    onPress={() => setTaxonomyPicker({ target: 'edit', mode: 'category' })}
                    style={[styles.textInput, { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }]}
                  >
                    <Text style={{ color: editForm.category ? '#FFF' : '#666', fontSize: 13, flex: 1 }} numberOfLines={1}>
                      {categories.find((c) => String(c.id) === String(editForm.category))?.full_path ||
                        categories.find((c) => String(c.id) === String(editForm.category))?.name ||
                        'Select Category...'}
                    </Text>
                    <Search size={15} color="#00E676" />
                  </TouchableOpacity>
                </View>

                {/* Brand Selector (All Brands + Search + Create New Brand) */}
                <View style={styles.inputGroup}>
                  <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <Text style={styles.label}>Brand ({brands.length})</Text>
                    <TouchableOpacity onPress={() => setTaxonomyPicker({ target: 'edit', mode: 'brand' })}>
                      <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>+ Create Brand</Text>
                    </TouchableOpacity>
                  </View>
                  <TouchableOpacity
                    onPress={() => setTaxonomyPicker({ target: 'edit', mode: 'brand' })}
                    style={[styles.textInput, { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }]}
                  >
                    <Text style={{ color: editForm.brand ? '#FFF' : '#666', fontSize: 13, flex: 1 }} numberOfLines={1}>
                      {brands.find((b) => String(b.id) === String(editForm.brand))?.name || 'No Brand (Tap to select or create)'}
                    </Text>
                    <Plus size={15} color="#00E676" />
                  </TouchableOpacity>
                </View>
              </View>
            )}

            {/* TAB 3: FOOD CLASSIFICATION & SPECIFICATIONS */}
            {activeSubTab === 'specs' && (
              <View style={{ gap: 14 }}>
                {/* CARD 1: PRODUCT CLASSIFICATION (FOOD VS NON-FOOD) */}
                <View style={styles.card}>
                  <View style={styles.cardHeader}>
                    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                      <Sparkles size={18} color="#A855F7" />
                      <Text style={styles.cardTitle}>Product Classification</Text>
                    </View>
                    <View style={[
                      styles.statusBadge,
                      { backgroundColor: editForm.is_food ? '#00E67615' : '#38BDF815' }
                    ]}>
                      <Text style={[
                        styles.statusBadgeText,
                        { color: editForm.is_food ? '#00E676' : '#38BDF8' }
                      ]}>
                        {editForm.is_food ? 'Food Regulation Active' : 'General Item'}
                      </Text>
                    </View>
                  </View>

                  <Text style={styles.sectionExplain}>
                    Specify whether this item is an edible food product or a general non-food item.
                  </Text>

                  {/* 2-Option Classification Selector */}
                  <View style={styles.classificationGrid}>
                    <TouchableOpacity
                      onPress={() => handleToggleFood(true)}
                      style={[
                        styles.classCard,
                        editForm.is_food && styles.classCardActiveFood
                      ]}
                      activeOpacity={0.8}
                    >
                      <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                        <View style={[styles.classIconBox, editForm.is_food && styles.classIconBoxActiveFood]}>
                          <Apple size={20} color={editForm.is_food ? '#00E676' : '#888'} />
                        </View>
                        {editForm.is_food && (
                          <View style={styles.classCheckBadgeFood}>
                            <Check size={12} color="#000" />
                          </View>
                        )}
                      </View>
                      <Text style={[styles.classTitle, editForm.is_food && { color: '#00E676' }]}>
                        Food / Edible
                      </Text>
                      <Text style={styles.classSub}>
                        Groceries, snacks, dairy, drinks & edible items. FSSAI & Dietary symbols apply.
                      </Text>
                    </TouchableOpacity>

                    <TouchableOpacity
                      onPress={() => handleToggleFood(false)}
                      style={[
                        styles.classCard,
                        !editForm.is_food && styles.classCardActiveNonFood
                      ]}
                      activeOpacity={0.8}
                    >
                      <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                        <View style={[styles.classIconBox, !editForm.is_food && styles.classIconBoxActiveNonFood]}>
                          <Package size={20} color={!editForm.is_food ? '#38BDF8' : '#888'} />
                        </View>
                        {!editForm.is_food && (
                          <View style={styles.classCheckBadgeNonFood}>
                            <Check size={12} color="#000" />
                          </View>
                        )}
                      </View>
                      <Text style={[styles.classTitle, !editForm.is_food && { color: '#38BDF8' }]}>
                        Non-Food / General
                      </Text>
                      <Text style={styles.classSub}>
                        Toiletries, cleaning, stationery, hardware, electronics & home items.
                      </Text>
                    </TouchableOpacity>
                  </View>

                  {/* CONDITIONAL SECTION A: FOOD-SPECIFIC SETTINGS */}
                  {editForm.is_food ? (
                    <View style={styles.foodSectionWrapper}>
                      <View style={styles.foodSectionHeader}>
                        <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                          <ShieldCheck size={16} color="#00E676" />
                          <Text style={styles.foodSectionTitle}>Food Compliance & Dietary Settings</Text>
                        </View>
                      </View>

                      {/* DIETARY PREFERENCE SELECTOR (CONTROLS VEG/NON-VEG) */}
                      <View style={{ marginBottom: 14 }}>
                        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
                          <Text style={styles.label}>Dietary Preference (Customer App Symbol) *</Text>
                          <View style={{ flexDirection: 'row', alignItems: 'center', gap: 5 }}>
                            <FssaiSymbol isVeg={editForm.dietary_preference !== 'Non-Veg'} size={12} />
                            <Text style={{ color: editForm.dietary_preference === 'Non-Veg' ? '#EF4444' : '#00E676', fontSize: 11, fontWeight: 'bold' }}>
                              {editForm.dietary_preference === 'Non-Veg' ? 'Non-Veg Symbol' : 'Pure Veg Symbol'}
                            </Text>
                          </View>
                        </View>
                        <Text style={[styles.subLabel, { marginBottom: 8 }]}>
                          Selecting this automatically sets the green veg square or red non-veg dot on customer app & receipts.
                        </Text>

                        <View style={styles.dietaryGrid}>
                          {DIETARY_CHOICES.map(choice => {
                            const isSelected = editForm.dietary_preference === choice.id;
                            const IconComponent = choice.icon;
                            return (
                              <TouchableOpacity
                                key={choice.id}
                                onPress={() => handleSelectDietary(choice.id)}
                                style={[
                                  styles.dietaryCard,
                                  isSelected && { borderColor: choice.color, backgroundColor: `${choice.color}15` }
                                ]}
                                activeOpacity={0.8}
                              >
                                <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}>
                                  <FssaiSymbol isVeg={choice.isVeg} size={18} />
                                  {isSelected && (
                                    <View style={[styles.dietaryCheckCircle, { backgroundColor: choice.color }]}>
                                      <Check size={10} color="#000" />
                                    </View>
                                  )}
                                </View>
                                <Text style={[styles.dietaryCardTitle, isSelected && { color: choice.color, fontWeight: 'bold' }]}>
                                  {choice.label}
                                </Text>
                                <Text style={styles.dietaryCardSub}>{choice.sub}</Text>
                              </TouchableOpacity>
                            );
                          })}
                        </View>
                      </View>

                      {/* FSSAI LICENSE */}
                      <View style={styles.inputGroup}>
                        <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
                          <Text style={styles.label}>FSSAI License Number</Text>
                          <Text style={{ color: '#00E676', fontSize: 11 }}>14 Digits</Text>
                        </View>
                        <TextInput
                          style={[styles.textInput, { fontFamily: 'monospace', fontSize: 14 }]}
                          value={editForm.fssai_license}
                          onChangeText={(val) => setEditForm(prev => ({ ...prev, fssai_license: val }))}
                          placeholder="e.g. 10013022000123"
                          placeholderTextColor="#666"
                          keyboardType="numeric"
                          maxLength={14}
                        />
                        <Text style={styles.fieldGuideText}>
                          Government mandatory 14-digit FSSAI code printed on the packet back-label.
                        </Text>
                      </View>

                      {/* INGREDIENTS */}
                      <View style={styles.inputGroup}>
                        <Text style={styles.label}>Ingredients</Text>
                        <TextInput
                          style={[styles.textInput, { height: 65, textAlignVertical: 'top' }]}
                          value={editForm.ingredients}
                          onChangeText={(val) => setEditForm(prev => ({ ...prev, ingredients: val }))}
                          placeholder="e.g. Whole wheat flour (85%), Edible vegetable oil, Iodised salt, Spices..."
                          placeholderTextColor="#666"
                          multiline
                        />
                      </View>

                      {/* STORAGE INSTRUCTION */}
                      <View style={styles.inputGroup}>
                        <Text style={styles.label}>Storage Instructions</Text>
                        <TextInput
                          style={styles.textInput}
                          value={editForm.storage_instruction}
                          onChangeText={(val) => setEditForm(prev => ({ ...prev, storage_instruction: val }))}
                          placeholder="e.g. Store in a cool, dry & hygienic place away from direct sunlight"
                          placeholderTextColor="#666"
                        />
                      </View>
                    </View>
                  ) : (
                    /* ── CONDITIONAL SECTION B: NON-FOOD REASSURANCE ── */
                    <View style={styles.nonFoodNoticeBox}>
                      <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                        <Package size={18} color="#38BDF8" />
                        <Text style={styles.nonFoodNoticeTitle}>Non-Food Classification Active</Text>
                      </View>
                      <Text style={styles.nonFoodNoticeSub}>
                        FSSAI licensing, ingredients list, and dietary (Veg/Non-Veg) preferences are hidden and not required for this product.
                      </Text>
                    </View>
                  )}
                </View>

                {/* CARD 2: SHELF LIFE & EXPIRY CALCULATOR */}
                <View style={styles.card}>
                  <View style={styles.cardHeader}>
                    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                      <Calendar size={18} color="#00E676" />
                      <Text style={styles.cardTitle}>Default Shelf Life / Best Before</Text>
                    </View>
                    <View style={styles.statusBadge}>
                      <Text style={styles.statusBadgeText}>Auto-Expiry Inbound</Text>
                    </View>
                  </View>

                  <Text style={styles.fieldGuideText}>
                    During store delivery / inbound, when employees select the Manufacturing Date (MFD), the system automatically adds this period to compute batch expiry date.
                  </Text>

                  <View style={{ flexDirection: 'row', gap: 8, marginTop: 8 }}>
                    <TextInput
                      style={[styles.textInput, { flex: 1, fontFamily: 'monospace', fontSize: 14 }]}
                      value={editForm.shelf_life_value}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, shelf_life_value: val }))}
                      keyboardType="numeric"
                      placeholder="e.g. 6 (or leave blank)"
                      placeholderTextColor="#666"
                    />
                    <View style={{ flexDirection: 'row', gap: 4 }}>
                      {['days', 'months', 'years'].map(u => (
                        <TouchableOpacity
                          key={u}
                          onPress={() => setEditForm(prev => ({ ...prev, shelf_life_unit: u }))}
                          style={[
                            styles.unitPill,
                            editForm.shelf_life_unit === u && styles.unitPillActive
                          ]}
                        >
                          <Text style={[styles.unitPillText, editForm.shelf_life_unit === u && styles.unitPillTextActive]}>
                            {u}
                          </Text>
                        </TouchableOpacity>
                      ))}
                    </View>
                  </View>
                </View>

                {/* CARD 3: UNIVERSAL SPECIFICATIONS (ORIGIN, MANUFACTURER, CUSTOM) */}
                <View style={styles.card}>
                  <View style={styles.cardHeader}>
                    <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                      <Globe size={18} color="#38BDF8" />
                      <Text style={styles.cardTitle}>Universal Specifications</Text>
                    </View>
                    <Text style={{ color: '#888', fontSize: 11 }}>Applicable to all SKU types</Text>
                  </View>

                  {/* Country of Origin */}
                  <View style={styles.inputGroup}>
                    <Text style={styles.label}>Country of Origin</Text>
                    <TextInput
                      style={styles.textInput}
                      value={editForm.country_of_origin}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, country_of_origin: val }))}
                      placeholder="e.g. India"
                      placeholderTextColor="#666"
                    />
                  </View>

                  {/* Manufacturer / Packer */}
                  <View style={styles.inputGroup}>
                    <Text style={styles.label}>Manufacturer / Packer Details</Text>
                    <TextInput
                      style={[styles.textInput, { height: 60, textAlignVertical: 'top' }]}
                      value={editForm.manufacturer}
                      onChangeText={(val) => setEditForm(prev => ({ ...prev, manufacturer: val }))}
                      placeholder="e.g. ITC Limited, 37 J.L. Nehru Road, Kolkata - 700071"
                      placeholderTextColor="#666"
                      multiline
                    />
                  </View>

                  {/* Custom Highlights */}
                  <View style={{ marginTop: 10, paddingTop: 12, borderTopWidth: 1, borderTopColor: '#2C2C2C' }}>
                    <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                      <View>
                        <Text style={{ color: '#FFF', fontSize: 13, fontWeight: 'bold' }}>Custom Attribute Specs</Text>
                        <Text style={{ color: '#777', fontSize: 11 }}>e.g. Flavor, Material, Color, Warranty</Text>
                      </View>
                      <TouchableOpacity
                        onPress={handleAddCustomHighlight}
                        style={styles.addSpecBtn}
                        activeOpacity={0.8}
                      >
                        <Plus size={14} color="#00E676" />
                        <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>Add Spec</Text>
                      </TouchableOpacity>
                    </View>

                    {editForm.custom_highlights.map((ch, idx) => (
                      <View key={idx} style={{ flexDirection: 'row', gap: 6, marginBottom: 8, alignItems: 'center' }}>
                        <TextInput
                          style={[styles.textInput, { flex: 1, fontSize: 13 }]}
                          value={ch.key}
                          onChangeText={(k) => handleUpdateCustomHighlight(idx, 'key', k)}
                          placeholder="Key (e.g. Flavor)"
                          placeholderTextColor="#666"
                        />
                        <TextInput
                          style={[styles.textInput, { flex: 1.4, fontSize: 13 }]}
                          value={ch.value}
                          onChangeText={(v) => handleUpdateCustomHighlight(idx, 'value', v)}
                          placeholder="Value (e.g. Chatpata)"
                          placeholderTextColor="#666"
                        />
                        <TouchableOpacity
                          onPress={() => handleRemoveCustomHighlight(idx)}
                          style={styles.deleteSpecBtn}
                          activeOpacity={0.7}
                        >
                          <Trash2 size={16} color="#FF5252" />
                        </TouchableOpacity>
                      </View>
                    ))}

                    {editForm.custom_highlights.length === 0 && (
                      <Text style={{ color: '#666', fontSize: 12, fontStyle: 'italic', marginTop: 4 }}>
                        No custom attributes added. Tap "+ Add Spec" if packet has unique specifications.
                      </Text>
                    )}
                  </View>
                </View>
              </View>
            )}

            {/* TAB 4: SEO, DESCRIPTION & STORE POLICY */}
            {activeSubTab === 'seo' && (
              <View style={styles.card}>
                <View style={styles.cardHeader}>
                  <View style={{ flexDirection: 'row', alignItems: 'center', gap: 6 }}>
                    <Search size={18} color="#10B981" />
                    <Text style={styles.cardTitle}>SEO, Description & Store Policy</Text>
                  </View>
                  <Text style={{ color: '#888', fontSize: 11 }}>Customer app discovery</Text>
                </View>

                {/* Search Keywords */}
                <View style={styles.inputGroup}>
                  <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                    <Text style={styles.label}>Search Keywords (Internal SEO)</Text>
                    <Text style={{ color: '#00E676', fontSize: 11 }}>Boosts Search Speed</Text>
                  </View>
                  <TextInput
                    style={[styles.textInput, { height: 75, textAlignVertical: 'top', fontFamily: 'monospace', fontSize: 13 }]}
                    value={editForm.search_keywords}
                    onChangeText={(val) => setEditForm(prev => ({ ...prev, search_keywords: val }))}
                    placeholder="e.g. atta, gehu, wheat flour, chakki fresh, ashirvad (comma-separated)"
                    placeholderTextColor="#666"
                    multiline
                  />
                  <Text style={styles.fieldGuideText}>
                    Add misspellings, colloquial Hindi words, or regional terms separated by commas. Helps customers locate this SKU instantly even with typos.
                  </Text>
                </View>

                {/* Long Description */}
                <View style={styles.inputGroup}>
                  <Text style={styles.label}>Product Description (Customer App)</Text>
                  <TextInput
                    style={[styles.textInput, { height: 90, textAlignVertical: 'top' }]}
                    value={editForm.description}
                    onChangeText={(val) => setEditForm(prev => ({ ...prev, description: val }))}
                    placeholder="Detailed packet overview, benefits and cooking/usage instructions shown on product page..."
                    placeholderTextColor="#666"
                    multiline
                  />
                </View>

                <OperationalPolicyFields form={editForm} setForm={setEditForm} styles={styles} isPrivileged={isPrivileged} />

                {/* Exchangeable / Returnable */}
                <View style={styles.toggleRow}>
                  <View style={{ flex: 1, paddingRight: 12 }}>
                    <Text style={styles.toggleLabel}>Exchangeable / Returnable</Text>
                    <Text style={styles.toggleSub}>Allow customers & POS counter to exchange within 7 days of purchase</Text>
                  </View>
                  <Switch
                    value={editForm.is_exchangeable}
                    onValueChange={(val) => setEditForm(prev => ({ ...prev, is_exchangeable: val }))}
                    trackColor={{ false: '#333', true: '#00E67640' }}
                    thumbColor={editForm.is_exchangeable ? '#00E676' : '#777'}
                  />
                </View>

                {/* Active Switch */}
                <View style={styles.toggleRow}>
                  <View style={{ flex: 1, paddingRight: 12 }}>
                    <Text style={styles.toggleLabel}>Active (Live across Customer App & POS)</Text>
                    <Text style={styles.toggleSub}>
                      {editForm.sku_status !== 'LIVE'
                        ? 'Requires LIVE lifecycle status before activation'
                        : !isPrivileged && !editForm.is_active
                        ? 'Only ADMIN / CEO can activate a LIVE SKU'
                        : 'Global publish toggle. Turning off hides this product everywhere'}
                    </Text>
                  </View>
                  <Switch
                    value={editForm.sku_status === 'LIVE' ? editForm.is_active : false}
                    disabled={editForm.sku_status !== 'LIVE' || (!isPrivileged && !editForm.is_active)}
                    onValueChange={(val) => setEditForm(prev => ({ ...prev, is_active: val }))}
                    trackColor={{ false: '#333', true: '#00E67640' }}
                    thumbColor={editForm.sku_status === 'LIVE' && editForm.is_active ? '#00E676' : '#777'}
                  />
                </View>
              </View>
            )}

            {/* FOOTER ACTIONS (SAVE & NEXT / CLEAR) */}
            <View style={{ flexDirection: 'row', gap: 10, marginTop: 16, marginBottom: 40 }}>
              <TouchableOpacity
                onPress={handleClearProduct}
                disabled={savingDetails}
                style={styles.clearNextBtn}
                activeOpacity={0.8}
              >
                <X size={16} color="#888" style={{ marginRight: 6 }} />
                <Text style={styles.clearNextBtnText}>Clear / Next</Text>
              </TouchableOpacity>

              <TouchableOpacity
                onPress={handleSaveDetails}
                disabled={savingDetails}
                style={[styles.saveBtn, { flex: 1, marginTop: 0, marginBottom: 0 }]}
                activeOpacity={0.8}
              >
                {savingDetails ? (
                  <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
                    <ActivityIndicator size="small" color="#000" />
                    <Text style={styles.saveBtnText}>Saving to Master Catalog...</Text>
                  </View>
                ) : (
                  <>
                    <Save size={18} color="#000" style={{ marginRight: 6 }} />
                    <Text style={styles.saveBtnText}>Save & Next SKU</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          </View>
        )}
      </ScrollView>

      {/* PHOTO CAMERA MODAL (EXISTING PRODUCT) */}
      <ProductCameraModal
        isOpen={isCameraOpen}
        onClose={() => setIsCameraOpen(false)}
        onPhotoCaptured={handlePhotoCaptured}
        productName={selectedProduct?.name || 'Product'}
      />

      {/* PHOTO CAMERA MODAL (NEW PRODUCT) */}
      <ProductCameraModal
        isOpen={isNewProductCameraOpen}
        onClose={() => setIsNewProductCameraOpen(false)}
        onPhotoCaptured={(photo, cropAnchor) => {
          setNewPhotoUri(photo.uri);
          setNewPhotoCropAnchor(cropAnchor || 'center');
        }}
        productName={newProductForm.name || 'New Product'}
      />

      {/* CREATE NEW PRODUCT MODAL (FULL 16-FIELD HARMONIZED) */}
      <Modal
        visible={isCreateModalOpen}
        animationType="slide"
        transparent={false}
        onRequestClose={() => setIsCreateModalOpen(false)}
      >
        <SafeAreaView style={{ flex: 1, backgroundColor: '#121212' }}>
          <View style={styles.modalHeader}>
            <View>
              <Text style={styles.modalHeaderTitle}>Add New SKU to Catalog</Text>
              <Text style={styles.modalHeaderSub}>Master registry creation with packet photo & compliance</Text>
            </View>
            <TouchableOpacity onPress={() => setIsCreateModalOpen(false)} style={styles.iconCircle}>
              <X size={20} color="#FFF" />
            </TouchableOpacity>
          </View>

          <ScrollView style={{ flex: 1, padding: 16 }} keyboardShouldPersistTaps="handled">
            {/* Photo Box */}
            <View style={{ marginBottom: 14 }}>
              <Text style={styles.label}>Product Packet Photo</Text>
              {newPhotoUri ? (
                <View style={{ width: '100%', height: 180, position: 'relative' }}>
                  <Image
                    source={{ uri: newPhotoUri }}
                    style={{ width: '100%', height: '100%', borderRadius: 12 }}
                    resizeMode="contain"
                  />
                  <TouchableOpacity
                    onPress={() => setIsNewProductCameraOpen(true)}
                    style={styles.changeNewPhotoBtn}
                    activeOpacity={0.8}
                  >
                    <RefreshCw size={14} color="#000" style={{ marginRight: 4 }} />
                    <Text style={{ color: '#000', fontWeight: 'bold', fontSize: 12 }}>Change Photo</Text>
                  </TouchableOpacity>
                </View>
              ) : (
                <TouchableOpacity
                  onPress={() => setIsNewProductCameraOpen(true)}
                  style={styles.emptyNewPhotoBox}
                  activeOpacity={0.7}
                >
                  <Camera size={26} color="#00E676" style={{ marginBottom: 6 }} />
                  <Text style={{ color: '#FFF', fontWeight: 'bold' }}>Snap Photo with Camera</Text>
                  <Text style={{ color: '#777', fontSize: 12, marginTop: 2 }}>Hold packet in front of camera</Text>
                </TouchableOpacity>
              )}
            </View>

            {/* Barcode & Name */}
            <View style={styles.inputGroup}>
              <Text style={styles.label}>Barcode *</Text>
              <TextInput
                style={[styles.textInput, { fontFamily: 'monospace' }]}
                value={newProductForm.barcode}
                onChangeText={(val) => setNewProductForm(prev => ({ ...prev, barcode: val }))}
                placeholder="Scan or type barcode"
                placeholderTextColor="#666"
              />
            </View>

            <View style={styles.inputGroup}>
              <Text style={styles.label}>Product Name *</Text>
              <TextInput
                style={styles.textInput}
                value={newProductForm.name}
                onChangeText={(val) => setNewProductForm(prev => ({ ...prev, name: val }))}
                placeholder="e.g. Parle-G Gold 250g"
                placeholderTextColor="#666"
              />
            </View>

            {/* MRP & Net Quantity */}
            <View style={styles.row}>
              <View style={[styles.inputGroup, { flex: 1 }]}>
                <Text style={styles.label}>MRP (₹) *</Text>
                <TextInput
                  style={[styles.textInput, { fontFamily: 'monospace' }]}
                  value={newProductForm.mrp}
                  onChangeText={(val) => setNewProductForm(prev => ({ ...prev, mrp: val }))}
                  keyboardType="numeric"
                  placeholder="30.00"
                  placeholderTextColor="#666"
                />
              </View>

              <View style={[styles.inputGroup, { flex: 1 }]}>
                <Text style={styles.label}>Net Quantity *</Text>
                <View style={{ flexDirection: 'row', gap: 6 }}>
                  <TextInput
                    style={[styles.textInput, { flex: 1, fontFamily: 'monospace' }]}
                    value={newProductForm.net_quantity}
                    onChangeText={(val) => setNewProductForm(prev => ({ ...prev, net_quantity: val }))}
                    keyboardType="numeric"
                    placeholder="250"
                    placeholderTextColor="#666"
                  />
                  <View style={styles.unitPickerBox}>
                    <Text style={{ color: '#00E676', fontWeight: 'bold' }}>{newProductForm.unit}</Text>
                  </View>
                </View>
              </View>
            </View>

            {/* Unit Selector Pills */}
            <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginBottom: 12 }}>
              {UNIT_OPTIONS.map(u => (
                <TouchableOpacity
                  key={u}
                  onPress={() => setNewProductForm(prev => ({ ...prev, unit: u }))}
                  style={[
                    styles.unitPill,
                    newProductForm.unit === u && styles.unitPillActive
                  ]}
                >
                  <Text style={[styles.unitPillText, newProductForm.unit === u && styles.unitPillTextActive]}>
                    {u}
                  </Text>
                </TouchableOpacity>
              ))}
            </View>

            {/* HSN Code & GST Tax Rate */}
            <View style={styles.row}>
              <View style={[styles.inputGroup, { flex: 1.4 }]}>
                <Text style={styles.label}>HSN Code</Text>
                <TextInput
                  style={[styles.textInput, { fontFamily: 'monospace' }]}
                  value={newProductForm.hsn_code}
                  onChangeText={(val) => setNewProductForm(prev => ({ ...prev, hsn_code: val }))}
                  placeholder="e.g. 190531"
                  placeholderTextColor="#666"
                />
              </View>
              <View style={[styles.inputGroup, { flex: 1 }]}>
                <Text style={styles.label}>GST Rate (%)</Text>
                <TextInput
                  style={[styles.textInput, { fontFamily: 'monospace' }]}
                  value={newProductForm.gst_rate}
                  onChangeText={(val) => setNewProductForm(prev => ({ ...prev, gst_rate: val }))}
                  placeholder="0.00"
                  placeholderTextColor="#666"
                  keyboardType="decimal-pad"
                />
              </View>
            </View>

            {/* Category Selector (All Categories + Search + Create) */}
            <View style={styles.inputGroup}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                <Text style={styles.label}>Category * ({categories.length})</Text>
                <TouchableOpacity onPress={() => setTaxonomyPicker({ target: 'create', mode: 'category' })}>
                  <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>Browse / + New</Text>
                </TouchableOpacity>
              </View>
              <TouchableOpacity
                onPress={() => setTaxonomyPicker({ target: 'create', mode: 'category' })}
                style={[styles.textInput, { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }]}
              >
                <Text style={{ color: newProductForm.category ? '#FFF' : '#666', fontSize: 13, flex: 1 }} numberOfLines={1}>
                  {categories.find((c) => String(c.id) === String(newProductForm.category))?.full_path ||
                    categories.find((c) => String(c.id) === String(newProductForm.category))?.name ||
                    'Select Category...'}
                </Text>
                <Search size={15} color="#00E676" />
              </TouchableOpacity>
            </View>

            {/* Brand Selector (All Brands + Search + Create New Brand) */}
            <View style={styles.inputGroup}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                <Text style={styles.label}>Brand ({brands.length})</Text>
                <TouchableOpacity onPress={() => setTaxonomyPicker({ target: 'create', mode: 'brand' })}>
                  <Text style={{ color: '#00E676', fontSize: 11, fontWeight: 'bold' }}>+ Create Brand</Text>
                </TouchableOpacity>
              </View>
              <TouchableOpacity
                onPress={() => setTaxonomyPicker({ target: 'create', mode: 'brand' })}
                style={[styles.textInput, { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }]}
              >
                <Text style={{ color: newProductForm.brand ? '#FFF' : '#666', fontSize: 13, flex: 1 }} numberOfLines={1}>
                  {brands.find((b) => String(b.id) === String(newProductForm.brand))?.name || 'No Brand (Tap to select or create)'}
                </Text>
                <Plus size={15} color="#00E676" />
              </TouchableOpacity>
            </View>

            {/* Variant Family & Option Label */}
            <View style={styles.row}>
              <View style={[styles.inputGroup, { flex: 1.2 }]}>
                <Text style={styles.label}>Variant Group (Family)</Text>
                <TextInput
                  style={[styles.textInput, { fontFamily: 'monospace', fontSize: 13 }]}
                  value={newProductForm.variant_group}
                  onChangeText={(val) => setNewProductForm(prev => ({ ...prev, variant_group: val }))}
                  placeholder="e.g. maggi-masala"
                  placeholderTextColor="#666"
                  autoCapitalize="none"
                />
              </View>
              <View style={[styles.inputGroup, { flex: 1 }]}>
                <Text style={styles.label}>Variant Label</Text>
                <TextInput
                  style={[styles.textInput, { fontSize: 13 }]}
                  value={newProductForm.variant_label}
                  onChangeText={(val) => setNewProductForm(prev => ({ ...prev, variant_label: val }))}
                  placeholder="e.g. 140g / L / Red"
                  placeholderTextColor="#666"
                />
              </View>
            </View>

            {/* PRODUCT CLASSIFICATION (FOOD VS NON-FOOD) IN MODAL */}
            <View style={{ marginVertical: 8, padding: 12, backgroundColor: '#1C1C1C', borderRadius: 12, borderWidth: 1, borderColor: '#2E2E2E' }}>
              <Text style={{ color: '#FFF', fontWeight: 'bold', fontSize: 13, marginBottom: 8 }}>
                Product Classification
              </Text>
              <View style={{ flexDirection: 'row', gap: 8, marginBottom: 10 }}>
                <TouchableOpacity
                  onPress={() => handleNewProductToggleFood(true)}
                  style={[
                    styles.modalClassBtn,
                    newProductForm.is_food && styles.modalClassBtnActiveFood
                  ]}
                >
                  <Apple size={15} color={newProductForm.is_food ? '#00E676' : '#888'} />
                  <Text style={[styles.modalClassBtnText, newProductForm.is_food && { color: '#00E676', fontWeight: 'bold' }]}>
                    Food / Edible
                  </Text>
                </TouchableOpacity>

                <TouchableOpacity
                  onPress={() => handleNewProductToggleFood(false)}
                  style={[
                    styles.modalClassBtn,
                    !newProductForm.is_food && styles.modalClassBtnActiveNonFood
                  ]}
                >
                  <Package size={15} color={!newProductForm.is_food ? '#38BDF8' : '#888'} />
                  <Text style={[styles.modalClassBtnText, !newProductForm.is_food && { color: '#38BDF8', fontWeight: 'bold' }]}>
                    Non-Food / General
                  </Text>
                </TouchableOpacity>
              </View>

              {newProductForm.is_food ? (
                <View>
                  <Text style={[styles.label, { marginBottom: 6 }]}>Dietary Symbol (Customer App)</Text>
                  <View style={{ flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginBottom: 10 }}>
                    {DIETARY_CHOICES.map(c => {
                      const isSel = newProductForm.dietary_preference === c.id;
                      return (
                        <TouchableOpacity
                          key={c.id}
                          onPress={() => handleNewProductSelectDietary(c.id)}
                          style={[
                            styles.unitPill,
                            { flexDirection: 'row', alignItems: 'center', gap: 5 },
                            isSel && { borderColor: c.color, backgroundColor: `${c.color}20` }
                          ]}
                        >
                          <FssaiSymbol isVeg={c.isVeg} size={12} />
                          <Text style={[styles.unitPillText, isSel && { color: c.color, fontWeight: 'bold' }]}>
                            {c.label}
                          </Text>
                        </TouchableOpacity>
                      );
                    })}
                  </View>

                  <View style={styles.inputGroup}>
                    <Text style={styles.label}>FSSAI License (14-digit)</Text>
                    <TextInput
                      style={[styles.textInput, { fontFamily: 'monospace' }]}
                      value={newProductForm.fssai_license}
                      onChangeText={(val) => setNewProductForm(prev => ({ ...prev, fssai_license: val }))}
                      placeholder="e.g. 10013022000123"
                      placeholderTextColor="#666"
                      keyboardType="numeric"
                      maxLength={14}
                    />
                  </View>
                </View>
              ) : (
                <Text style={{ color: '#888', fontSize: 11, fontStyle: 'italic' }}>
                  FSSAI & dietary preferences are not applicable to non-food products.
                </Text>
              )}
            </View>

            {/* Shelf Life */}
            <View style={styles.shelfLifeBox}>
              <Text style={{ color: '#00E676', fontWeight: 'bold', fontSize: 13, marginBottom: 4 }}>
                Default Shelf Life (Auto-Expiry Calculation)
              </Text>
              <View style={{ flexDirection: 'row', gap: 8 }}>
                <TextInput
                  style={[styles.textInput, { flex: 1, fontFamily: 'monospace' }]}
                  value={newProductForm.shelf_life_value}
                  onChangeText={(val) => setNewProductForm(prev => ({ ...prev, shelf_life_value: val }))}
                  keyboardType="numeric"
                  placeholder="e.g. 6 (or leave blank)"
                  placeholderTextColor="#666"
                />
                <View style={{ flexDirection: 'row', gap: 4 }}>
                  {['days', 'months', 'years'].map(u => (
                    <TouchableOpacity
                      key={u}
                      onPress={() => setNewProductForm(prev => ({ ...prev, shelf_life_unit: u }))}
                      style={[
                        styles.unitPill,
                        newProductForm.shelf_life_unit === u && styles.unitPillActive
                      ]}
                    >
                      <Text style={[styles.unitPillText, newProductForm.shelf_life_unit === u && styles.unitPillTextActive]}>
                        {u}
                      </Text>
                    </TouchableOpacity>
                  ))}
                </View>
              </View>
            </View>

            {/* Search Keywords */}
            <View style={styles.inputGroup}>
              <Text style={styles.label}>Search Keywords (Internal SEO)</Text>
              <TextInput
                style={[styles.textInput, { height: 60, textAlignVertical: 'top', fontFamily: 'monospace' }]}
                value={newProductForm.search_keywords}
                onChangeText={(val) => setNewProductForm(prev => ({ ...prev, search_keywords: val }))}
                placeholder="e.g. biscuit, parle, glucose (comma-separated)"
                placeholderTextColor="#666"
                multiline
              />
            </View>

            {/* Description */}
            <View style={styles.inputGroup}>
              <Text style={styles.label}>Description</Text>
              <TextInput
                style={[styles.textInput, { height: 70, textAlignVertical: 'top' }]}
                value={newProductForm.description}
                onChangeText={(val) => setNewProductForm(prev => ({ ...prev, description: val }))}
                placeholder="Product description for customers..."
                placeholderTextColor="#666"
                multiline
              />
            </View>

            <OperationalPolicyFields form={newProductForm} setForm={setNewProductForm} styles={styles} isPrivileged={isPrivileged} />

            {/* Submit Button */}
            <TouchableOpacity
              onPress={handleCreateProduct}
              disabled={creatingProduct}
              style={[styles.saveBtn, { marginTop: 16, marginBottom: 50 }]}
              activeOpacity={0.8}
            >
              {creatingProduct ? (
                <View style={{ flexDirection: 'row', alignItems: 'center', gap: 8 }}>
                  <ActivityIndicator size="small" color="#000" />
                  <Text style={styles.saveBtnText}>Creating Product...</Text>
                </View>
              ) : (
                <>
                  <Plus size={20} color="#000" style={{ marginRight: 6 }} />
                  <Text style={styles.saveBtnText}>Save to Master Catalog</Text>
                </>
              )}
            </TouchableOpacity>
          </ScrollView>
        </SafeAreaView>
      </Modal>

      <SearchableTaxonomyPickerModal
        visible={Boolean(taxonomyPicker)}
        mode={taxonomyPicker?.mode || 'category'}
        items={taxonomyPicker?.mode === 'brand' ? brands : categories}
        selectedId={
          taxonomyPicker?.target === 'create'
            ? (taxonomyPicker?.mode === 'brand' ? newProductForm.brand : newProductForm.category)
            : (taxonomyPicker?.mode === 'brand' ? editForm.brand : editForm.category)
        }
        allowNone={taxonomyPicker?.mode === 'brand'}
        noneLabel="No Brand"
        onSelect={(val) => {
          if (!taxonomyPicker) return;
          const field = taxonomyPicker.mode === 'brand' ? 'brand' : 'category';
          if (taxonomyPicker.target === 'create') {
            setNewProductForm((prev) => ({ ...prev, [field]: val }));
          } else {
            setEditForm((prev) => ({ ...prev, [field]: val }));
          }
        }}
        canCreate={access.canCreateTaxonomy}
        onCreateNew={taxonomyPicker?.mode === 'brand' ? handleCreateBrand : handleCreateCategory}
        onClose={() => setTaxonomyPicker(null)}
      />
    </SafeAreaView>
  );
}

const styles = StyleSheet.create({
  safeArea: {
    flex: 1,
    backgroundColor: '#121212',
  },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#222',
    backgroundColor: '#181818',
  },
  headerTitle: {
    color: '#FFF',
    fontSize: 18,
    fontWeight: 'bold',
    letterSpacing: -0.3,
  },
  headerSub: {
    color: '#888',
    fontSize: 11,
    marginTop: 2,
  },
  headerAddBtn: {
    backgroundColor: '#00E676',
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 8,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  headerAddBtnText: {
    color: '#000',
    fontWeight: 'bold',
    fontSize: 12,
  },
  centerLoading: {
    paddingVertical: 40,
    alignItems: 'center',
    justifyContent: 'center',
  },
  emptyGuideCard: {
    backgroundColor: '#1A1A1A',
    borderRadius: 14,
    borderWidth: 1,
    borderColor: '#2A2A2A',
    padding: 24,
    alignItems: 'center',
    marginTop: 10,
  },
  emptyGuideIconBox: {
    width: 64,
    height: 64,
    borderRadius: 32,
    backgroundColor: '#00E67615',
    borderWidth: 1.5,
    borderColor: '#00E676',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 14,
  },
  emptyGuideTitle: {
    color: '#FFF',
    fontSize: 17,
    fontWeight: 'bold',
    marginBottom: 6,
  },
  emptyGuideSub: {
    color: '#999',
    fontSize: 13,
    textAlign: 'center',
    lineHeight: 18,
    maxWidth: 280,
    marginBottom: 16,
  },
  emptyGuideTipBox: {
    backgroundColor: '#38BDF810',
    borderWidth: 1,
    borderColor: '#38BDF830',
    borderRadius: 10,
    padding: 10,
    flexDirection: 'row',
    alignItems: 'flex-start',
    marginBottom: 18,
    maxWidth: 320,
  },
  emptyGuideTipText: {
    color: '#38BDF8',
    fontSize: 11,
    lineHeight: 16,
    flex: 1,
  },
  emptyGuideCreateBtn: {
    backgroundColor: '#00E676',
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 18,
    paddingVertical: 11,
    borderRadius: 10,
  },
  emptyGuideCreateBtnText: {
    color: '#000',
    fontWeight: 'bold',
    fontSize: 13,
  },
  notFoundCard: {
    backgroundColor: '#1E1E1E',
    borderRadius: 14,
    borderWidth: 1,
    borderColor: '#FF910040',
    padding: 24,
    alignItems: 'center',
    marginTop: 10,
  },
  notFoundTitle: {
    color: '#FFF',
    fontSize: 18,
    fontWeight: 'bold',
    marginBottom: 6,
  },
  notFoundSub: {
    color: '#AAA',
    fontSize: 13,
    textAlign: 'center',
    marginBottom: 16,
    lineHeight: 18,
  },
  createNowBtn: {
    backgroundColor: '#00E676',
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 18,
    paddingVertical: 12,
    borderRadius: 10,
  },
  createNowBtnText: {
    color: '#000',
    fontWeight: 'bold',
    fontSize: 14,
  },
  productBanner: {
    backgroundColor: '#1E1E1E',
    borderRadius: 14,
    padding: 14,
    borderWidth: 1,
    borderColor: '#2A2A2A',
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 12,
  },
  bannerName: {
    color: '#FFF',
    fontSize: 15,
    fontWeight: 'bold',
    lineHeight: 20,
  },
  bannerBarcodePill: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#141414',
    paddingHorizontal: 7,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: '#333',
  },
  bannerBarcodeText: {
    color: '#888',
    fontSize: 11,
    fontFamily: 'monospace',
  },
  bannerMrpPill: {
    backgroundColor: '#00E67615',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: '#00E67640',
  },
  bannerMrpText: {
    color: '#00E676',
    fontSize: 12,
    fontWeight: 'bold',
  },
  bannerFoodBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
  },
  bannerFoodBadgeText: {
    fontSize: 11,
    fontWeight: 'bold',
  },
  bannerNonFoodBadge: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#38BDF815',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: '#38BDF840',
  },
  bannerNonFoodBadgeText: {
    color: '#38BDF8',
    fontSize: 11,
    fontWeight: 'bold',
  },
  bannerStatusPill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    paddingHorizontal: 7,
    paddingVertical: 3,
    borderRadius: 6,
    borderWidth: 1,
  },
  statusDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
  },
  bannerStatusPillText: {
    fontSize: 11,
    fontWeight: 'bold',
  },
  bannerThumbnailBox: {
    position: 'relative',
    width: 58,
    height: 58,
  },
  bannerThumbnail: {
    width: 58,
    height: 58,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: '#383838',
  },
  bannerThumbnailEmpty: {
    backgroundColor: '#252525',
    alignItems: 'center',
    justifyContent: 'center',
  },
  bannerThumbnailCameraBadge: {
    position: 'absolute',
    bottom: -3,
    right: -3,
    backgroundColor: '#00E676',
    width: 18,
    height: 18,
    borderRadius: 9,
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 1.5,
    borderColor: '#1E1E1E',
  },
  subTabsRow: {
    flexDirection: 'row',
    backgroundColor: '#181818',
    borderRadius: 12,
    padding: 4,
    marginBottom: 12,
    borderWidth: 1,
    borderColor: '#262626',
  },
  subTabItem: {
    flex: 1,
    paddingVertical: 9,
    alignItems: 'center',
    justifyContent: 'center',
    borderRadius: 9,
    flexDirection: 'row',
  },
  subTabItemActive: {
    backgroundColor: '#262626',
    borderWidth: 1,
    borderColor: '#00E67660',
  },
  subTabItemText: {
    color: '#888',
    fontSize: 11,
    fontWeight: '600',
  },
  subTabItemTextActive: {
    color: '#00E676',
    fontWeight: 'bold',
  },
  card: {
    backgroundColor: '#1C1C1C',
    borderRadius: 14,
    borderWidth: 1,
    borderColor: '#2A2A2A',
    padding: 14,
  },
  cardHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 12,
    paddingBottom: 8,
    borderBottomWidth: 1,
    borderBottomColor: '#262626',
  },
  cardTitle: {
    color: '#FFF',
    fontSize: 15,
    fontWeight: 'bold',
  },
  statusBadge: {
    backgroundColor: '#00E67618',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 6,
  },
  statusBadgeText: {
    color: '#00E676',
    fontSize: 10,
    fontWeight: 'bold',
  },
  sectionExplain: {
    color: '#999',
    fontSize: 12,
    lineHeight: 16,
    marginBottom: 12,
  },
  classificationGrid: {
    flexDirection: 'row',
    gap: 10,
    marginBottom: 14,
  },
  classCard: {
    flex: 1,
    backgroundColor: '#222222',
    borderWidth: 1.5,
    borderColor: '#333333',
    borderRadius: 12,
    padding: 12,
  },
  classCardActiveFood: {
    borderColor: '#00E676',
    backgroundColor: '#00E67612',
  },
  classCardActiveNonFood: {
    borderColor: '#38BDF8',
    backgroundColor: '#38BDF812',
  },
  classIconBox: {
    width: 32,
    height: 32,
    borderRadius: 8,
    backgroundColor: '#2B2B2B',
    alignItems: 'center',
    justifyContent: 'center',
  },
  classIconBoxActiveFood: {
    backgroundColor: '#00E67618',
  },
  classIconBoxActiveNonFood: {
    backgroundColor: '#38BDF818',
  },
  classCheckBadgeFood: {
    width: 18,
    height: 18,
    borderRadius: 9,
    backgroundColor: '#00E676',
    alignItems: 'center',
    justifyContent: 'center',
  },
  classCheckBadgeNonFood: {
    width: 18,
    height: 18,
    borderRadius: 9,
    backgroundColor: '#38BDF8',
    alignItems: 'center',
    justifyContent: 'center',
  },
  classTitle: {
    color: '#FFF',
    fontSize: 14,
    fontWeight: 'bold',
    marginTop: 6,
    marginBottom: 4,
  },
  classSub: {
    color: '#888',
    fontSize: 11,
    lineHeight: 14,
  },
  foodSectionWrapper: {
    backgroundColor: '#181818',
    borderWidth: 1,
    borderColor: '#2E2E2E',
    borderRadius: 12,
    padding: 12,
    marginTop: 4,
  },
  foodSectionHeader: {
    marginBottom: 12,
    paddingBottom: 8,
    borderBottomWidth: 1,
    borderBottomColor: '#282828',
  },
  foodSectionTitle: {
    color: '#00E676',
    fontWeight: 'bold',
    fontSize: 13,
  },
  dietaryGrid: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  dietaryCard: {
    width: (width - 74) / 2,
    backgroundColor: '#202020',
    borderWidth: 1.5,
    borderColor: '#333333',
    borderRadius: 10,
    padding: 10,
  },
  dietaryCardTitle: {
    color: '#FFF',
    fontSize: 13,
    fontWeight: '600',
    marginTop: 6,
  },
  dietaryCardSub: {
    color: '#777',
    fontSize: 10,
    marginTop: 2,
  },
  dietaryCheckCircle: {
    width: 16,
    height: 16,
    borderRadius: 8,
    alignItems: 'center',
    justifyContent: 'center',
  },
  nonFoodNoticeBox: {
    backgroundColor: '#38BDF810',
    borderWidth: 1,
    borderColor: '#38BDF830',
    borderRadius: 12,
    padding: 14,
  },
  nonFoodNoticeTitle: {
    color: '#38BDF8',
    fontSize: 13,
    fontWeight: 'bold',
  },
  nonFoodNoticeSub: {
    color: '#AAA',
    fontSize: 11,
    lineHeight: 16,
  },
  photoContainer: {
    backgroundColor: '#141414',
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#333',
    alignItems: 'center',
    justifyContent: 'center',
    minHeight: 240,
    overflow: 'hidden',
    marginBottom: 12,
  },
  photoLoadingOverlay: {
    alignItems: 'center',
    justifyContent: 'center',
    padding: 20,
  },
  photoAttachedBadge: {
    position: 'absolute',
    top: 10,
    right: 10,
    backgroundColor: '#00E676',
    paddingHorizontal: 8,
    paddingVertical: 4,
    borderRadius: 6,
    flexDirection: 'row',
    alignItems: 'center',
  },
  photoAttachedText: {
    color: '#000',
    fontSize: 11,
    fontWeight: 'bold',
  },
  emptyPhotoBox: {
    alignItems: 'center',
    justifyContent: 'center',
    padding: 24,
  },
  cameraIconCircle: {
    width: 64,
    height: 64,
    borderRadius: 32,
    backgroundColor: '#00E67615',
    borderWidth: 1.5,
    borderColor: '#00E676',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 12,
  },
  emptyPhotoTitle: {
    color: '#FFF',
    fontSize: 16,
    fontWeight: 'bold',
    marginBottom: 4,
  },
  emptyPhotoSub: {
    color: '#777',
    fontSize: 12,
    textAlign: 'center',
    maxWidth: 240,
    lineHeight: 16,
  },
  snapPhotoBtn: {
    backgroundColor: '#00E676',
    borderRadius: 10,
    paddingVertical: 12,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
  },
  snapPhotoBtnText: {
    color: '#000',
    fontWeight: 'bold',
    fontSize: 14,
  },
  tipBox: {
    flexDirection: 'row',
    backgroundColor: '#161616',
    borderWidth: 1,
    borderColor: '#262626',
    borderRadius: 8,
    padding: 10,
    marginTop: 12,
  },
  tipBoxText: {
    color: '#888',
    fontSize: 11,
    lineHeight: 15,
    flex: 1,
  },
  inputGroup: {
    marginBottom: 12,
  },
  label: {
    color: '#BBB',
    fontSize: 12,
    fontWeight: '600',
    marginBottom: 4,
  },
  subLabel: {
    color: '#777',
    fontSize: 11,
  },
  fieldGuideText: {
    color: '#777',
    fontSize: 11,
    lineHeight: 15,
    marginTop: 4,
  },
  textInput: {
    backgroundColor: '#262626',
    borderWidth: 1,
    borderColor: '#383838',
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 9,
    color: '#FFF',
    fontSize: 14,
  },
  row: {
    flexDirection: 'row',
    gap: 10,
  },
  unitPickerBox: {
    backgroundColor: '#262626',
    borderWidth: 1,
    borderColor: '#383838',
    borderRadius: 8,
    paddingHorizontal: 12,
    alignItems: 'center',
    justifyContent: 'center',
  },
  unitPill: {
    backgroundColor: '#222',
    borderWidth: 1,
    borderColor: '#333',
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 6,
  },
  unitPillActive: {
    backgroundColor: '#00E67620',
    borderColor: '#00E676',
  },
  unitPillText: {
    color: '#888',
    fontSize: 11,
    fontWeight: '600',
  },
  unitPillTextActive: {
    color: '#00E676',
    fontWeight: 'bold',
  },
  catPill: {
    backgroundColor: '#222',
    borderWidth: 1,
    borderColor: '#333',
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 8,
    marginRight: 6,
  },
  catPillActive: {
    backgroundColor: '#00E67620',
    borderColor: '#00E676',
  },
  catPillText: {
    color: '#888',
    fontSize: 12,
    fontWeight: '600',
  },
  catPillTextActive: {
    color: '#00E676',
    fontWeight: 'bold',
  },
  shelfLifeBox: {
    backgroundColor: '#00E67610',
    borderWidth: 1,
    borderColor: '#00E67635',
    borderRadius: 10,
    padding: 12,
    marginBottom: 12,
  },
  toggleRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingVertical: 12,
    borderTopWidth: 1,
    borderTopColor: '#262626',
  },
  toggleLabel: {
    color: '#FFF',
    fontSize: 13,
    fontWeight: '600',
  },
  toggleSub: {
    color: '#777',
    fontSize: 11,
    marginTop: 2,
    lineHeight: 15,
  },
  addSpecBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
    backgroundColor: '#282828',
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 6,
    borderWidth: 1,
    borderColor: '#00E67640',
  },
  deleteSpecBtn: {
    padding: 8,
    backgroundColor: '#2A1818',
    borderRadius: 8,
    borderWidth: 1,
    borderColor: '#FF525230',
  },
  saveBtn: {
    backgroundColor: '#00E676',
    borderRadius: 12,
    paddingVertical: 14,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 16,
    marginBottom: 40,
    shadowColor: '#00E676',
    shadowOpacity: 0.35,
    shadowRadius: 10,
    elevation: 5,
  },
  saveBtnText: {
    color: '#000',
    fontWeight: 'bold',
    fontSize: 15,
  },
  clearNextBtn: {
    backgroundColor: '#262626',
    borderWidth: 1,
    borderColor: '#383838',
    borderRadius: 12,
    paddingVertical: 14,
    paddingHorizontal: 16,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
  },
  clearNextBtnText: {
    color: '#AAA',
    fontWeight: '600',
    fontSize: 14,
  },
  bannerCloseBtn: {
    width: 26,
    height: 26,
    borderRadius: 13,
    backgroundColor: '#262626',
    alignItems: 'center',
    justifyContent: 'center',
    borderWidth: 1,
    borderColor: '#383838',
  },
  photoDoneNextBtn: {
    backgroundColor: '#00E67615',
    borderWidth: 1.5,
    borderColor: '#00E676',
    borderRadius: 10,
    paddingVertical: 12,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 10,
  },
  photoDoneNextBtnText: {
    color: '#00E676',
    fontWeight: 'bold',
    fontSize: 13,
  },
  modalHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 16,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: '#2A2A2A',
    backgroundColor: '#1A1A1A',
  },
  modalHeaderTitle: {
    color: '#FFF',
    fontSize: 17,
    fontWeight: 'bold',
  },
  modalHeaderSub: {
    color: '#888',
    fontSize: 11,
    marginTop: 2,
  },
  iconCircle: {
    width: 36,
    height: 36,
    borderRadius: 18,
    backgroundColor: '#2A2A2A',
    alignItems: 'center',
    justifyContent: 'center',
  },
  emptyNewPhotoBox: {
    backgroundColor: '#1A1A1A',
    borderWidth: 1.5,
    borderStyle: 'dashed',
    borderColor: '#00E67660',
    borderRadius: 12,
    paddingVertical: 24,
    alignItems: 'center',
    justifyContent: 'center',
  },
  changeNewPhotoBtn: {
    position: 'absolute',
    bottom: 8,
    right: 8,
    backgroundColor: '#00E676',
    paddingHorizontal: 10,
    paddingVertical: 6,
    borderRadius: 8,
    flexDirection: 'row',
    alignItems: 'center',
  },
  modalClassBtn: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 6,
    paddingVertical: 10,
    backgroundColor: '#242424',
    borderWidth: 1,
    borderColor: '#383838',
    borderRadius: 8,
  },
  modalClassBtnActiveFood: {
    borderColor: '#00E676',
    backgroundColor: '#00E67618',
  },
  modalClassBtnActiveNonFood: {
    borderColor: '#38BDF8',
    backgroundColor: '#38BDF818',
  },
  modalClassBtnText: {
    color: '#AAA',
    fontSize: 12,
    fontWeight: '600',
  },
});
