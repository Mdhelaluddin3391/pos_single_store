import { Camera, FileText, Leaf, Salad, Sparkles, Tag, Utensils, Wheat } from 'lucide-react-native';

export const safeTrim = (v) => (v == null ? '' : String(v).trim());

export const extractErrorMessage = (err, defaultMsg = 'An error occurred') => {
  if (!err) return defaultMsg;
  const resData = err.response?.data;
  if (!resData) return err.message || defaultMsg;
  if (typeof resData === 'string') return resData;
  if (resData.error && typeof resData.error === 'string') return resData.error;
  if (resData.detail && typeof resData.detail === 'string') return resData.detail;
  if (typeof resData === 'object') {
    const entries = Object.entries(resData);
    if (entries.length > 0) {
      const [field, val] = entries[0];
      const msg = Array.isArray(val) ? val[0] : typeof val === 'string' ? val : JSON.stringify(val);
      return `${field}: ${msg}`;
    }
  }
  return err.message || defaultMsg;
};

export const SUB_TABS = [
  { id: 'photo', label: 'Photo Studio', icon: Camera, short: 'Photo' },
  { id: 'core', label: 'Basic & MRP', icon: Tag, short: 'Basic' },
  { id: 'specs', label: 'Food & Specs', icon: Sparkles, short: 'Specs' },
  { id: 'seo', label: 'SEO & Policy', icon: FileText, short: 'SEO' },
];

export const DIETARY_CHOICES = [
  { id: 'Veg', label: 'Pure Veg', color: '#00E676', sub: 'FSSAI Green Symbol', isVeg: true, icon: Leaf },
  { id: 'Non-Veg', label: 'Non-Veg', color: '#EF4444', sub: 'FSSAI Red Symbol', isVeg: false, icon: Utensils },
  { id: 'Vegan', label: 'Vegan', color: '#10B981', sub: 'Plant-Based Veg', isVeg: true, icon: Salad },
  { id: 'Gluten-Free', label: 'Gluten-Free', color: '#F59E0B', sub: 'Gluten-Free Veg', isVeg: true, icon: Wheat },
];

export const UNIT_OPTIONS = ['g', 'kg', 'ml', 'L', 'pack', 'pcs', 'set', 'meter'];

export const UNIT_NORMALIZE_MAP = {
  g: 'g', gm: 'g', gms: 'g', gram: 'g', grams: 'g',
  kg: 'kg', kgs: 'kg', kilogram: 'kg', kilograms: 'kg',
  ml: 'ml', l: 'L', ltr: 'L', liter: 'L', liters: 'L', litre: 'L',
  pack: 'pack', packs: 'pack', pkt: 'pack', box: 'pack', pair: 'pack',
  pcs: 'pcs', pc: 'pcs', piece: 'pcs', pieces: 'pcs', unit: 'pcs', units: 'pcs',
  set: 'set', meter: 'meter', mtr: 'meter',
};

export const normalizeMobileUnit = (rawUnit) => {
  const clean = String(rawUnit || '').trim().toLowerCase();
  return UNIT_NORMALIZE_MAP[clean] || 'g';
};

export const SKU_STATUS_CHOICES = [
  { id: 'DRAFT', label: 'Draft' },
  { id: 'POS_ONLY', label: 'POS Counter Only' },
  { id: 'PENDING_VERIFICATION', label: 'Pending Verification' },
  { id: 'VERIFIED', label: 'Verified' },
  { id: 'LIVE', label: 'Live (Storefront)' },
  { id: 'REJECTED', label: 'Rejected' },
  { id: 'ARCHIVED', label: 'Archived' },
];

export const TEMPERATURE_ZONE_CHOICES = [
  { id: 'AMBIENT', label: 'Ambient' },
  { id: 'CHILLED', label: 'Chilled (2-8°C)' },
  { id: 'FROZEN', label: 'Frozen (-18°C)' },
];

export const POLICY_TYPE_CHOICES = [
  { id: 'NON_RETURNABLE', label: 'Non-Returnable' },
  { id: 'REPLACEMENT_ONLY', label: 'Replacement Only' },
  { id: 'RETURN_AND_REFUND', label: 'Return & Refund' },
];
