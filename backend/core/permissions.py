from rest_framework import permissions

STAFF_WEB_ROLES = {
    'EMPLOYEE',
    'STORE_SUPERVISOR',
    'INVENTORY_MANAGER',
    'PICKER_PACKER',
    'CASHIER',
    'MANAGER',
    'ACCOUNTANT',
    'CATALOG_MANAGER',
    'ADMIN',
    'CEO',
}

FLOOR_OPERATIONAL_ROLES = {
    'EMPLOYEE',
    'STORE_SUPERVISOR',
    'INVENTORY_MANAGER',
    'PICKER_PACKER',
    'MANAGER',
    'ADMIN',
    'CEO',
}


def _active_role(request):
    user = getattr(request, 'user', None)
    if not (user and user.is_authenticated and getattr(user, 'is_active', True)):
        return None, None
    return user, (getattr(user, 'role', '') or '').upper()


class IsEmployee(permissions.BasePermission):
    """
    Allows active operational floor staff (blocks CUSTOMER, RIDER, PARTNER, ACCOUNTANT, CATALOG_MANAGER).
    Also blocks pure Cashier when picking/online operational tasks run on non-POS endpoints.
    """
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        if user.is_superuser or role in FLOOR_OPERATIONAL_ROLES:
            return True
        return bool(user.is_staff and role not in ('ACCOUNTANT', 'CATALOG_MANAGER', 'CASHIER', 'CUSTOMER', 'RIDER', 'PARTNER'))


class IsEmployeeOrManager(permissions.BasePermission):
    """Allows active floor associates, supervisors, managers, admins, and CEO (blocks Cashier-only/Accountant)."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        return bool(user.is_superuser or role in ('EMPLOYEE', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO'))


class IsPosCashierOrAdmin(permissions.BasePermission):
    """Allows active Cashiers, Store Supervisors, Managers, Admins, and CEO on POS Till & Shift endpoints."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        return bool(user.is_superuser or role in ('CASHIER', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO'))


class IsEmployeeOrRider(permissions.BasePermission):
    """Allows active delivery dispatch staff, supervisors, managers, riders, and admins."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        if user.is_superuser or role in ('EMPLOYEE', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO', 'RIDER'):
            return True
        return bool(user.is_staff and role in STAFF_WEB_ROLES)


class IsAdmin(permissions.BasePermission):
    """Allows access only to authenticated users with ADMIN or CEO roles."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(user and (user.is_superuser or role in ('ADMIN', 'CEO')))


class IsPlatformAdmin(permissions.BasePermission):
    """Allows access only to platform-wide administrators."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(user and (user.is_superuser or role == 'CEO'))


class IsSuperAdminOrAdmin(permissions.BasePermission):
    """Allows full access exclusively for 'CEO', 'ADMIN', or Django superuser."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(user and (user.is_superuser or role in ('CEO', 'ADMIN')))


class IsStaffOrAdmin(permissions.BasePermission):
    """Allows access to any internal web/store staff (excludes CUSTOMER, RIDER, PARTNER)."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        if user.is_superuser or role in STAFF_WEB_ROLES or role == 'STAFF':
            return True
        return bool(user.is_staff and role not in ('CUSTOMER', 'RIDER', 'PARTNER'))


class IsManagerOrAdmin(permissions.BasePermission):
    """Allows access to Managers, Admins, and CEOs."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(user and (user.is_superuser or role in ('ADMIN', 'CEO', 'MANAGER')))


class IsSupervisorOrManagerOrAdmin(permissions.BasePermission):
    """Allows Store Supervisors, Store Managers, Admins, and CEOs for floor operational controls."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(user and (user.is_superuser or role in ('STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO')))


class IsCashierOrAbove(permissions.BasePermission):
    """
    Allows Cashiers, Store Associates, Store Supervisors, Managers, Admins, and CEOs on POS workflows.
    Blocks Picker/Packer, Inventory Manager, Accountant, and Catalog Manager from POS cash checkout.
    """
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        return bool(
            user.is_superuser
            or role in ('CASHIER', 'EMPLOYEE', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO')
        )


class IsAccountantOrAdmin(permissions.BasePermission):
    """Allows Chartered Accountants, Store Managers, Admins, and CEOs on Accounting, Expenses & Payroll."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(user and (user.is_superuser or role in ('ACCOUNTANT', 'MANAGER', 'ADMIN', 'CEO')))


class IsFinanceOrInventoryOrManager(permissions.BasePermission):
    """Allows Accountants, Inventory Managers, Store Supervisors, Managers, and Admins (e.g., Freight/Transport & Vendors)."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(
            user
            and (
                user.is_superuser
                or role in ('ACCOUNTANT', 'INVENTORY_MANAGER', 'STORE_SUPERVISOR', 'EMPLOYEE', 'MANAGER', 'ADMIN', 'CEO')
            )
        )


class IsInventoryOrAdmin(permissions.BasePermission):
    """Allows Inventory & Warehouse Managers, Supervisors, Managers, and Admins."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(
            user
            and (
                user.is_superuser
                or role in ('INVENTORY_MANAGER', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO')
            )
        )


class IsPickerOrWarehouse(permissions.BasePermission):
    """Allows Dark Store Pickers/Packers, Inventory Managers, Supervisors, Associates, Managers, and Admins."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        return bool(
            user
            and (
                user.is_superuser
                or role in ('PICKER_PACKER', 'INVENTORY_MANAGER', 'STORE_SUPERVISOR', 'EMPLOYEE', 'MANAGER', 'ADMIN', 'CEO')
            )
        )


class IsAccountantOrPosCashierReadOnly(permissions.BasePermission):
    """
    SAFE_METHODS allowed for Accountants, Cashiers, Store Supervisors, Managers, Admins, and CEOs.
    Writes (open/close till, cash drawer drops) restricted to POS Cashiers, Supervisors, Managers, Admins, CEO.
    """
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        if request.method in permissions.SAFE_METHODS:
            return bool(
                user.is_superuser
                or role in ('ACCOUNTANT', 'CASHIER', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO')
            )
        return bool(
            user.is_superuser
            or role in ('CASHIER', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO')
        )


class IsPosCatalogAccess(permissions.BasePermission):
    """
    Allows Cashiers, Floor Staff, Supervisors, Managers, and Admins full POS item operations;
    additionally allows Catalog Managers & Inventory Managers to view/inbound/maintain POS items without checkout.
    """
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        if user.is_superuser or role in ('CASHIER', 'EMPLOYEE', 'STORE_SUPERVISOR', 'MANAGER', 'ADMIN', 'CEO'):
            return True
        if role == 'INVENTORY_MANAGER':
            return request.method in permissions.SAFE_METHODS or getattr(view, 'action', None) in (
                'inbound', 'create', 'update', 'partial_update', 'quick_create', 'cycle_count', 'update_batch'
            )
        if role == 'CATALOG_MANAGER':
            return request.method in permissions.SAFE_METHODS or getattr(view, 'action', None) in ('create', 'update', 'partial_update', 'quick_create', 'promote_to_online')
        return False


class IsAdminOrReadOnly(permissions.BasePermission):
    """Allows read-only access for authenticated users, but write access only to Admin/CEO."""
    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        return bool(user.is_superuser or role in ('ADMIN', 'CEO'))


class IsAdminUserOrReadOnly(permissions.BasePermission):
    """
    Allows read-only access to management/audit staff (Admin, CEO, Manager, Store Supervisor, Accountant).
    Allows write operations strictly to 'ADMIN', 'CEO', or superusers.
    """
    message = "Only users with the Admin role have permission to perform this action."

    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        if request.method in permissions.SAFE_METHODS:
            return bool(user.is_superuser or role in ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'ACCOUNTANT'))
        return bool(user.is_superuser or role in ('ADMIN', 'CEO'))


def _is_central_catalog_write_allowed(user, allowed_roles):
    if not (user and user.is_authenticated and getattr(user, 'is_active', True)):
        return False
    role = (getattr(user, 'role', '') or '').upper()
    if getattr(user, 'is_superuser', False) or role in ('ADMIN', 'CEO'):
        return True
    if role == 'CATALOG_MANAGER':
        return True
    if role not in allowed_roles:
        return False
    from core.utils.stores import resolve_user_tenant_id, tenant_has_mega_store
    tid = resolve_user_tenant_id(user)
    if tid is not None and tenant_has_mega_store(tid):
        user_store = getattr(user, 'store', None)
        return bool(user_store and user_store.is_active and user_store.store_type == 'MEGA_STORE')
    return True


class IsCentralCatalogWriteOrReadOnly(permissions.BasePermission):
    """
    Reads allowed for internal staff. Writes require ADMIN/CEO, CATALOG_MANAGER,
    MEGA_STORE operational staff (when a Mega Hub exists), or standalone MANAGER/EMPLOYEE/SUPERVISOR.
    """
    message = "Master Catalog and FMCG edits are centralized at the Mega Store Hub / Catalog Manager / Admin level."

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return IsStaffOrAdmin().has_permission(request, view)
        return _is_central_catalog_write_allowed(request.user, {'MANAGER', 'EMPLOYEE', 'STORE_SUPERVISOR'})


class IsPromoManagerOrReadOnly(permissions.BasePermission):
    """
    Reads allowed for internal staff. Writes to store-scoped Free Gift Campaigns &
    POS Loyalty Milestones allowed for ADMIN/CEO, CATALOG_MANAGER, MANAGER, and STORE_SUPERVISOR
    (viewset enforces store scoping and restricts global rules to ADMIN/CEO).
    """
    message = "Managing gift campaigns or loyalty milestones requires Manager, Supervisor, Catalog Manager, or Admin access."

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return IsStaffOrAdmin().has_permission(request, view)
        user, role = _active_role(request)
        if not user:
            return False
        return bool(user.is_superuser or role in ('ADMIN', 'CEO', 'CATALOG_MANAGER', 'MANAGER', 'STORE_SUPERVISOR'))


class IsCentralCatalogManagerOrReadOnly(permissions.BasePermission):
    """
    Reads allowed for internal staff. Structural catalog writes (Categories, Brands, Bulk Imports,
    Verification Submissions, Marketing/Promos) require ADMIN/CEO, CATALOG_MANAGER, or MEGA_STORE MANAGER.
    """
    message = "Catalog administration requires Catalog Manager, Mega Store Hub Manager, or Super Admin access."

    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return IsStaffOrAdmin().has_permission(request, view)
        return _is_central_catalog_write_allowed(request.user, {'MANAGER', 'STORE_SUPERVISOR'})


TAXONOMY_CREATE_ROLES = {'MANAGER', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER', 'EMPLOYEE'}
TAXONOMY_MANAGE_ROLES = {'MANAGER', 'STORE_SUPERVISOR'}
TAXONOMY_DELETE_ROLES = {'ADMIN', 'CEO', 'CATALOG_MANAGER'}


def get_taxonomy_permissions_for_user(user):
    """Return canonical RBAC flags for Category & Brand create/manage/delete actions."""
    if not (user and user.is_authenticated and getattr(user, 'is_active', True)):
        return {
            'can_create_taxonomy': False,
            'can_manage_taxonomy': False,
            'can_delete_taxonomy': False,
        }
    role = (getattr(user, 'role', '') or '').upper()
    is_admin_or_cat = bool(getattr(user, 'is_superuser', False) or role in TAXONOMY_DELETE_ROLES)
    return {
        'can_create_taxonomy': is_admin_or_cat or _is_central_catalog_write_allowed(user, TAXONOMY_CREATE_ROLES),
        'can_manage_taxonomy': is_admin_or_cat or _is_central_catalog_write_allowed(user, TAXONOMY_MANAGE_ROLES),
        'can_delete_taxonomy': is_admin_or_cat,
    }


class IsTaxonomyCreateAllowed(permissions.BasePermission):
    """Allows creating Brands/Categories inline during item registration for authorized roles."""
    message = "Your role cannot create new brands or categories. Ask a Supervisor, Inventory Manager, or Admin."

    def has_permission(self, request, view):
        return _is_central_catalog_write_allowed(request.user, TAXONOMY_CREATE_ROLES)


class IsTaxonomyDeleteAllowed(permissions.BasePermission):
    """Strictly restricts Brand/Category deletion to Admin, CEO, or Catalog Manager."""
    message = "Only Admin, CEO, or Catalog Manager can delete categories or brands."

    def has_permission(self, request, view):
        user, role = _active_role(request)
        if not user:
            return False
        return bool(user.is_superuser or role in TAXONOMY_DELETE_ROLES)


def can_user_edit_selling_price(user, store=None):
    """
    Strict selling price governance:
    - ADMIN / CEO / superuser: always allowed
    - MANAGER: allowed on standalone stores or MEGA_STORE hub (blocked on child stores under a Mega Hub)
    - EMPLOYEE, INVENTORY_MANAGER, PICKER_PACKER, CASHIER, STORE_SUPERVISOR, ACCOUNTANT, CATALOG_MANAGER: NEVER allowed
    """
    if not (user and user.is_authenticated and getattr(user, 'is_active', True)):
        return False
    role = (getattr(user, 'role', '') or '').upper()
    if getattr(user, 'is_superuser', False) or role in ('ADMIN', 'CEO'):
        return True
    if role != 'MANAGER':
        return False
    from core.utils.stores import resolve_user_tenant_id, tenant_has_mega_store
    target_store = store or getattr(user, 'store', None)
    tid = getattr(target_store, 'tenant_id', None) or resolve_user_tenant_id(user)
    if tid is not None and tenant_has_mega_store(tid):
        return bool(target_store and getattr(target_store, 'store_type', '') == 'MEGA_STORE')
    return True


def can_user_view_cost(user):
    """Allows viewing purchase cost, profit, and margin only for ADMIN, CEO, MANAGER, ACCOUNTANT, or superuser."""
    if not (user and user.is_authenticated and getattr(user, 'is_active', True)):
        return False
    role = (getattr(user, 'role', '') or '').upper()
    return bool(getattr(user, 'is_superuser', False) or role in ('ADMIN', 'CEO', 'MANAGER', 'ACCOUNTANT'))
