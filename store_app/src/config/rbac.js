/**
 * Industry-Standard Store App RBAC & Facility-Type Isolation
 * Enforces strict separation between:
 *  - SUPER_STORE (Walk-in POS Store: POS Scan, POS Items & Loose Studio, Live QR, Returns, Store Inventory/Inward)
 *  - DARK_STORE  (Online Fulfillment Store: Pick & Pack, Box Inward & Putaway, Inventory & Bins, RTO Putaway, Returns)
 *  - MEGA_STORE  (Regional Hub: PO Dock Receiving, Hub Inventory & Bins, Box Dispatch)
 * Combined with role permissions (CASHIER, PICKER_PACKER, INVENTORY_MANAGER, STORE_SUPERVISOR, EMPLOYEE, MANAGER, ADMIN, CEO).
 */

export const STORE_APP_ALLOWED_ROLES = [
  'ADMIN',
  'CEO',
  'MANAGER',
  'STORE_SUPERVISOR',
  'INVENTORY_MANAGER',
  'PICKER_PACKER',
  'CASHIER',
  'EMPLOYEE',
];

export const WEB_ONLY_ROLES = ['ACCOUNTANT', 'CATALOG_MANAGER'];

export const ROLE_META = {
  CEO: { label: 'CEO', color: '#E2E8F0', bg: 'rgba(148,163,184,0.18)' },
  ADMIN: { label: 'Super Admin', color: '#FDA4AF', bg: 'rgba(244,63,94,0.18)' },
  MANAGER: { label: 'Store Manager', color: '#93C5FD', bg: 'rgba(59,130,246,0.18)' },
  STORE_SUPERVISOR: { label: 'Floor Supervisor', color: '#7DD3FC', bg: 'rgba(14,165,233,0.18)' },
  INVENTORY_MANAGER: { label: 'Inventory Mgr', color: '#67E8F9', bg: 'rgba(6,182,212,0.18)' },
  PICKER_PACKER: { label: 'Picker & Packer', color: '#A5B4FC', bg: 'rgba(99,102,241,0.18)' },
  CASHIER: { label: 'POS Cashier', color: '#FCD34D', bg: 'rgba(245,158,11,0.18)' },
  EMPLOYEE: { label: 'Store Associate', color: '#6EE7B7', bg: 'rgba(16,185,129,0.18)' },
  ACCOUNTANT: { label: 'Accountant (Web Only)', color: '#C4B5FD', bg: 'rgba(139,92,246,0.18)' },
  CATALOG_MANAGER: { label: 'Catalog Mgr (Web Only)', color: '#5EEAD4', bg: 'rgba(20,184,166,0.18)' },
};

export function getStoreAppRoleMeta(role) {
  const key = (role || '').toUpperCase();
  return ROLE_META[key] || { label: key || 'Staff', color: '#D1D5DB', bg: 'rgba(107,114,128,0.18)' };
}

export function isUserAllowedStoreApp(user) {
  if (!user) return false;
  const role = (user.role || '').toUpperCase();
  if (WEB_ONLY_ROLES.includes(role) && !user.is_superuser) return false;
  if (user.is_superuser || STORE_APP_ALLOWED_ROLES.includes(role)) return true;
  return Boolean(user.is_staff && !['CUSTOMER', 'RIDER', 'PARTNER'].includes(role));
}

export function resolveStoreAppAccess(user) {
  const stores = Array.isArray(user?.registered_stores_details) ? user.registered_stores_details : [];
  const activeStore = stores.find((w) => Number(w.id) === Number(user?.store)) || null;
  const rawType = (activeStore?.store_type || '').toUpperCase();

  const isMegaStore = rawType === 'MEGA_STORE';
  const isSuperStore = rawType === 'SUPER_STORE' || rawType === 'RETAIL_STORE';
  const isDarkStore = Boolean(activeStore && !isMegaStore && !isSuperStore);
  const storeType = isMegaStore ? 'MEGA_STORE' : isSuperStore ? 'SUPER_STORE' : isDarkStore ? 'DARK_STORE' : 'UNASSIGNED';

  const role = (user?.role || '').toUpperCase();
  const isSuperAdmin = Boolean(user?.is_superuser || role === 'ADMIN' || role === 'CEO');
  const isManagerOrAdmin = Boolean(isSuperAdmin || role === 'MANAGER');
  const isSupervisorOrAbove = Boolean(isManagerOrAdmin || role === 'STORE_SUPERVISOR');

  const isPosCashier = Boolean(isSupervisorOrAbove || role === 'CASHIER');
  const isWarehouseFloor = Boolean(isSupervisorOrAbove || role === 'EMPLOYEE');
  const isInventoryOp = Boolean(isSupervisorOrAbove || role === 'INVENTORY_MANAGER' || role === 'EMPLOYEE');
  const isFulfillmentOp = Boolean(isSupervisorOrAbove || role === 'PICKER_PACKER' || role === 'EMPLOYEE');

  const hasMegaHub = Boolean(
    user?.system_has_mega_store ?? stores.some((w) => w.store_type === 'MEGA_STORE')
  );

  // SaaS plan entitlements (if present on user profile)
  const sub = user?.subscription || null;
  const subSuspended = sub?.status === 'SUSPENDED';
  const planAllowsPos = sub ? sub.allow_pos !== false : true;
  const planAllowsOnline = sub ? sub.allow_online !== false : true;

  const canPickAndPack = Boolean(!subSuspended && planAllowsOnline && isDarkStore && isFulfillmentOp);
  const canRtoPutaway = Boolean(!subSuspended && planAllowsOnline && isDarkStore && (isFulfillmentOp || role === 'INVENTORY_MANAGER'));
  const canInbound = Boolean(!subSuspended && (isInventoryOp || role === 'PICKER_PACKER'));
  const canInventoryAudit = Boolean(!subSuspended && (isInventoryOp || role === 'PICKER_PACKER'));
  const canPosScan = Boolean(!subSuspended && planAllowsPos && isSuperStore && (isPosCashier || role === 'EMPLOYEE'));
  const canPosItems = Boolean(!subSuspended && planAllowsPos && isSuperStore && (isPosCashier || role === 'INVENTORY_MANAGER' || role === 'EMPLOYEE'));
  const canPosQrDisplay = Boolean(!subSuspended && planAllowsPos && isSuperStore && isPosCashier);
  const canCustomerReturn = Boolean(!subSuspended && !isMegaStore && (isPosCashier || role === 'EMPLOYEE'));
  const canHandleVendorPO = Boolean(!subSuspended && (isMegaStore || !hasMegaHub) && isInventoryOp);

  // Taxonomy (Category & Brand) RBAC — prefers server-computed flags when present
  const centralCatalogAllowed = !hasMegaHub || isMegaStore || isSuperAdmin;
  const fallbackCreateTaxonomy = Boolean(
    isSuperAdmin || (centralCatalogAllowed && ['MANAGER', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER', 'EMPLOYEE'].includes(role))
  );
  const fallbackManageTaxonomy = Boolean(
    isSuperAdmin || (centralCatalogAllowed && ['MANAGER', 'STORE_SUPERVISOR'].includes(role))
  );
  const canCreateTaxonomy =
    typeof user?.can_create_taxonomy === 'boolean' ? user.can_create_taxonomy : fallbackCreateTaxonomy;
  const canManageTaxonomy =
    typeof user?.can_manage_taxonomy === 'boolean' ? user.can_manage_taxonomy : fallbackManageTaxonomy;
  const canDeleteTaxonomy =
    typeof user?.can_delete_taxonomy === 'boolean' ? user.can_delete_taxonomy : isSuperAdmin;

  // Detect any facility mismatch (e.g., CASHIER assigned to DARK_STORE or PICKER_PACKER on SUPER_STORE)
  let facilityMismatchReason = null;
  if (subSuspended) {
    facilityMismatchReason = 'Your company subscription is currently suspended. Please contact your administrator.';
  } else if (activeStore) {
    if (role === 'CASHIER' && !isSuperStore) {
      facilityMismatchReason = 'POS Cashier accounts only operate on Walk-in Super Store (POS) facilities.';
    } else if (role === 'PICKER_PACKER' && isSuperStore) {
      facilityMismatchReason = 'Picker & Packer accounts only operate on Online Dark Stores or Mega Hubs.';
    } else if (isSuperStore && !planAllowsPos) {
      facilityMismatchReason = 'Your current plan does not include Walk-in POS features.';
    } else if (isDarkStore && !planAllowsOnline) {
      facilityMismatchReason = 'Your current plan does not include Online Dark Store delivery features.';
    }
  }

  return {
    role,
    roleMeta: getStoreAppRoleMeta(role),
    activeStore,
    stores,
    storeType,
    isMegaStore,
    isSuperStore,
    isDarkStore,
    hasMegaHub,
    isSuperAdmin,
    isManagerOrAdmin,
    isSupervisorOrAbove,
    isPosCashier,
    isWarehouseFloor,
    isInventoryOp,
    isFulfillmentOp,
    canPickAndPack,
    canRtoPutaway,
    canInbound,
    canInventoryAudit,
    canPosScan,
    canPosItems,
    canPosQrDisplay,
    canCustomerReturn,
    canHandleVendorPO,
    canCreateTaxonomy,
    canManageTaxonomy,
    canDeleteTaxonomy,
    facilityMismatchReason,
    isAllowedStoreApp: isUserAllowedStoreApp(user),
  };
}
