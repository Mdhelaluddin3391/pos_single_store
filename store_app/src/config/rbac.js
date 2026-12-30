/**
 * Clean Single-Store RBAC for ExiDash Store Companion App.
 * Roles:
 *  - CASHIER            : Paired-counter POS Scan, Live UPI QR, Own Shift & Cash Drawer, Returns Lookup
 *  - INVENTORY_MANAGER  : Products, Pricing, Inbound GRN, Inventory & Cycle Count, POS Scan
 *  - EMPLOYEE           : POS Scan, Inbound GRN, Inventory, Returns Lookup
 *  - STORE_SUPERVISOR / MANAGER / ADMIN / CEO : Full Store Management + All-Counters EOD Cash Audit + Switch Counter
 */

export const STORE_APP_ALLOWED_ROLES = [
  'ADMIN',
  'CEO',
  'MANAGER',
  'STORE_SUPERVISOR',
  'INVENTORY_MANAGER',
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
  CASHIER: { label: 'POS Cashier', color: '#FCD34D', bg: 'rgba(245,158,11,0.18)' },
  EMPLOYEE: { label: 'Store Associate', color: '#6EE7B7', bg: 'rgba(16,185,129,0.18)' },
  ACCOUNTANT: { label: 'Accountant (Desktop Only)', color: '#C4B5FD', bg: 'rgba(139,92,246,0.18)' },
  CATALOG_MANAGER: { label: 'Catalog Mgr (Desktop Only)', color: '#5EEAD4', bg: 'rgba(20,184,166,0.18)' },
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
  const activeStore = stores.find((w) => Number(w.id) === Number(user?.store)) || stores[0] || null;

  const role = (user?.role || '').toUpperCase();
  const isSuperAdmin = Boolean(user?.is_superuser || role === 'ADMIN' || role === 'CEO');
  const isManagerOrAdmin = Boolean(isSuperAdmin || role === 'MANAGER');
  const isSupervisorOrAbove = Boolean(isManagerOrAdmin || role === 'STORE_SUPERVISOR');

  const isPosCashier = Boolean(isSupervisorOrAbove || role === 'CASHIER');
  const isInventoryOp = Boolean(isSupervisorOrAbove || role === 'INVENTORY_MANAGER' || role === 'EMPLOYEE');

  const sub = user?.subscription || null;
  const subSuspended = sub?.status === 'SUSPENDED';

  const canInbound = Boolean(!subSuspended && isInventoryOp);
  const canInventoryAudit = Boolean(!subSuspended && isInventoryOp);
  const canPosScan = Boolean(!subSuspended && (isPosCashier || role === 'INVENTORY_MANAGER' || role === 'EMPLOYEE'));
  const canPosItems = Boolean(!subSuspended && (isSupervisorOrAbove || role === 'INVENTORY_MANAGER' || role === 'EMPLOYEE'));
  const canPosQrDisplay = Boolean(!subSuspended && isPosCashier);
  const canCustomerReturn = Boolean(!subSuspended && (isPosCashier || role === 'EMPLOYEE'));
  const canShiftAudit = Boolean(!subSuspended && (isPosCashier || isSupervisorOrAbove));
  const canViewAllCounters = Boolean(!subSuspended && isSupervisorOrAbove);
  const canSwitchCounter = Boolean(!subSuspended && isSupervisorOrAbove);
  const canHandleVendorPO = Boolean(!subSuspended && isInventoryOp);

  const canCreateTaxonomy = Boolean(isSuperAdmin || isSupervisorOrAbove || role === 'INVENTORY_MANAGER');
  const canManageTaxonomy = Boolean(isSuperAdmin || isSupervisorOrAbove);
  const canDeleteTaxonomy = Boolean(isSuperAdmin);

  return {
    role,
    roleMeta: getStoreAppRoleMeta(role),
    activeStore,
    stores,
    storeType: 'SUPER_STORE',
    isMegaStore: false,
    isSuperStore: true,
    isDarkStore: false,
    hasMegaHub: false,
    isSuperAdmin,
    isManagerOrAdmin,
    isSupervisorOrAbove,
    isPosCashier,
    isInventoryOp,
    canPickAndPack: false,
    canRtoPutaway: false,
    canInbound,
    canInventoryAudit,
    canPosScan,
    canPosItems,
    canPosQrDisplay,
    canCustomerReturn,
    canShiftAudit,
    canViewAllCounters,
    canSwitchCounter,
    canHandleVendorPO,
    canCreateTaxonomy,
    canManageTaxonomy,
    canDeleteTaxonomy,
    facilityMismatchReason: subSuspended
      ? 'Your store subscription is currently suspended. Contact your administrator.'
      : null,
    isAllowedStoreApp: isUserAllowedStoreApp(user),
  };
}
