import logging
from rest_framework import status
from rest_framework.response import Response
from warehouse.models import Store

logger = logging.getLogger(__name__)


def parse_store_id(raw_store):
    """
    Safely parse store_id from query parameters or request body.
    Returns int if valid numeric store ID, otherwise returns None.
    Handles 'all', '', 'null', 'undefined', None gracefully.
    """
    if raw_store is None:
        return None
    val = str(raw_store).strip().lower()
    if val in ['', 'all', 'none', 'null', 'undefined']:
        return None
    if val.isdigit():
        return int(val)
    return None


def is_global_admin(user):
    """True only for platform-wide administrators (never tenant-scoped CEOs)."""
    if not (user and getattr(user, 'is_authenticated', False)):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    role = (getattr(user, 'role', '') or '').upper()
    return bool(role == 'CEO' and getattr(user, 'tenant_id', None) is None)


def resolve_user_tenant_id(user):
    """Best-effort tenant ID for an authenticated user (returns None if unset)."""
    if not (user and getattr(user, 'is_authenticated', False)):
        return None
    direct_tid = getattr(user, 'tenant_id', None)
    if direct_tid:
        return direct_tid
    user_store = getattr(user, 'store', None)
    if user_store and getattr(user_store, 'tenant_id', None):
        return user_store.tenant_id
    try:
        reg_tids = list(
            user.registered_stores.filter(tenant__is_active=True)
            .values_list('tenant_id', flat=True).distinct()[:2]
        )
        if len(reg_tids) == 1:
            return reg_tids[0]
    except (AttributeError, TypeError):
        pass
    return None


def tenant_has_store_type(tenant_id, store_types):
    """Tenant-scoped check whether active store(s) of given type(s) exist."""
    if isinstance(store_types, str):
        store_types = (store_types,)
    qs = Store.objects.filter(is_active=True, store_type__in=store_types)
    if tenant_id is not None:
        qs = qs.filter(tenant_id=tenant_id)
    return qs.exists()


def tenant_has_mega_store(tenant_id):
    """True only if THIS tenant has an active MEGA_STORE hub (never leaks across tenants)."""
    if tenant_id is None:
        return False
    from django.core.cache import cache
    key = f'tenant_has_mega_store_v1_{tenant_id}'
    cached = cache.get(key)
    if cached is not None:
        return cached
    exists = Store.objects.filter(tenant_id=tenant_id, is_active=True, store_type='MEGA_STORE').exists()
    cache.set(key, exists, timeout=300)
    return exists


def tenant_has_super_store(tenant_id):
    """True only if THIS tenant has an active SUPER_STORE / RETAIL_STORE."""
    if tenant_id is None:
        return False
    from django.core.cache import cache
    key = f'tenant_has_super_store_v1_{tenant_id}'
    cached = cache.get(key)
    if cached is not None:
        return cached
    exists = Store.objects.filter(
        tenant_id=tenant_id, is_active=True, store_type__in=('SUPER_STORE', 'RETAIL_STORE')
    ).exists()
    cache.set(key, exists, timeout=300)
    return exists


def tenant_has_dark_store(tenant_id):
    """True only if THIS tenant has an active online DARK_STORE."""
    if tenant_id is None:
        return False
    from django.core.cache import cache
    key = f'tenant_has_dark_store_v1_{tenant_id}'
    cached = cache.get(key)
    if cached is not None:
        return cached
    exists = Store.objects.filter(tenant_id=tenant_id, is_active=True, store_type='DARK_STORE').exists()
    cache.set(key, exists, timeout=300)
    return exists


def is_mega_store_manager(user):
    """True for active MANAGER/ADMIN/CEO assigned to a MEGA_STORE hub facility."""
    if not (user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', True)):
        return False
    if is_global_admin(user):
        return True
    if getattr(user, 'role', '') != 'MANAGER':
        return False
    store = getattr(user, 'store', None)
    return bool(store and getattr(store, 'store_type', '') == 'MEGA_STORE')


def is_hq_cross_store_specialist(user):
    """True when a finance/catalog specialist has a store that defines their tenant."""
    if not (user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', True)):
        return False
    if getattr(user, 'role', '') not in ('ACCOUNTANT', 'CATALOG_MANAGER'):
        return False
    return bool(getattr(user, 'store_id', None))


def get_user_allowed_store_ids(user):
    """
    Returns None only for platform administrators. Tenant admins and designated
    tenant-wide specialists are limited to stores owned by their tenant.
    """
    if not (user and getattr(user, 'is_authenticated', False)):
        return set()
    if is_global_admin(user):
        return None

    role = getattr(user, 'role', '')
    user_store = getattr(user, 'store', None)
    tenant_id = getattr(user, 'tenant_id', None) or getattr(user_store, 'tenant_id', None)
    registered_ids = set()
    registered_tenant_ids = set()
    try:
        registrations = user.registered_stores.values_list('id', 'tenant_id')
        for store_id, registered_tenant_id in registrations:
            registered_ids.add(store_id)
            registered_tenant_ids.add(registered_tenant_id)
    except (AttributeError, TypeError):
        pass

    tenant_wide_roles = {'ADMIN', 'ACCOUNTANT', 'CATALOG_MANAGER'}
    if role == 'MANAGER' and user_store and user_store.store_type == 'MEGA_STORE':
        tenant_wide_roles.add('MANAGER')

    if role in tenant_wide_roles:
        if tenant_id is None and len(registered_tenant_ids) == 1:
            tenant_id = next(iter(registered_tenant_ids))
        if tenant_id is not None:
            return set(
                Store.objects.filter(tenant_id=tenant_id, tenant__is_active=True)
                .values_list('id', flat=True)
            )
        # Never fall back to another tenant's stores when tenant_id is unset
        return set()

    allowed = set()
    effective_tid = tenant_id
    if user_store and (effective_tid is None or user_store.tenant_id == effective_tid):
        effective_tid = user_store.tenant_id
        if user_store.tenant.is_active:
            allowed.add(user_store.id)
    if effective_tid is not None:
        registered_ids = set(
            Store.objects.filter(
                id__in=registered_ids,
                tenant_id=effective_tid,
                tenant__is_active=True,
            ).values_list('id', flat=True)
        )
    else:
        registered_ids = set(
            Store.objects.filter(id__in=registered_ids, tenant__is_active=True)
            .values_list('id', flat=True)
        )
    allowed.update(registered_ids)
    return allowed


def user_can_access_store(user, store_id):
    """Checks whether an authenticated user may operate on store_id."""
    if not (user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_active', True)):
        return False
    if is_global_admin(user):
        return True
    sid = parse_store_id(store_id)
    if not sid:
        return False
    allowed = get_user_allowed_store_ids(user)
    return sid in allowed


def resolve_authorized_store_id(request, raw_store_id=None, allow_global_for_admin=False, allow_mega_cross_store=False):
    """
    Strict store resolver for authenticated staff/admin views.
    Returns (store_id_or_None, error_response_or_None).
    Tenant staff cannot spoof ?store_id=/X-Store-Id for another store and
    cannot escape into cross-store global queries when user.store is unset.
    When allow_global_for_admin=True and caller explicitly passes store_id=ALL/GLOBAL,
    only platform administrators get (None, None).
    """
    user = getattr(request, 'user', None)
    if not (user and getattr(user, 'is_authenticated', False)):
        return None, Response({'error': 'Authentication required.'}, status=status.HTTP_401_UNAUTHORIZED)

    candidate = raw_store_id
    if candidate is None and hasattr(request, 'query_params'):
        candidate = request.query_params.get('store_id') or request.query_params.get('store')
    if candidate is None and hasattr(request, 'data') and isinstance(request.data, dict):
        candidate = request.data.get('store_id') or request.data.get('store')
    if candidate is None and hasattr(request, 'headers'):
        candidate = request.headers.get('X-Store-Id') or request.headers.get('x-store-id')

    is_explicit_all = candidate is not None and str(candidate).strip().lower() in ('all', 'global')
    requested_id = parse_store_id(candidate)
    can_cross_store = is_global_admin(user)

    if can_cross_store:
        if allow_global_for_admin and is_explicit_all:
            return None, None
        if requested_id:
            return requested_id, None
        if getattr(user, 'store_id', None):
            return user.store_id, None
        if allow_global_for_admin:
            return None, None
        first_store = Store.objects.filter(is_active=True, tenant__is_active=True).first()
        if first_store:
            return first_store.id, None
        return None, Response({'error': 'No active store configured.'}, status=status.HTTP_400_BAD_REQUEST)

    allowed = get_user_allowed_store_ids(user)
    if requested_id is not None:
        if requested_id not in allowed:
            return None, Response(
                {'error': 'Permission denied: You are not authorized for this store.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return requested_id, None

    if getattr(user, 'store_id', None) in allowed:
        return user.store_id, None
    if allowed:
        return sorted(allowed)[0], None
    return None, Response(
        {'error': 'No store assigned to your account. Contact Admin.'},
        status=status.HTTP_403_FORBIDDEN,
    )


def save_store_for_user(serializer, user):
    """Persist a store without allowing tenant admins to create or move cross-tenant stores."""
    from rest_framework.exceptions import PermissionDenied

    requested_tenant = serializer.validated_data.get('tenant')
    raw_req_tenant_id = requested_tenant.pk if hasattr(requested_tenant, 'pk') else requested_tenant
    tenant_explicitly_set = bool(
        hasattr(serializer, 'initial_data')
        and isinstance(serializer.initial_data, dict)
        and serializer.initial_data.get('tenant') not in (None, '', 'null')
    )
    if is_global_admin(user):
        if serializer.instance is None and requested_tenant is None:
            from warehouse.models import Tenant
            requested_tenant, _ = Tenant.objects.get_or_create(slug='default', defaults={'name': 'ExiDash'})
            raw_req_tenant_id = requested_tenant.pk
        if hasattr(requested_tenant, 'is_active') and not requested_tenant.is_active:
            raise PermissionDenied('Stores cannot be assigned to an inactive tenant.')
        if serializer.instance and raw_req_tenant_id and int(raw_req_tenant_id) != serializer.instance.tenant_id:
            raise PermissionDenied('Stores cannot be moved between tenants.')
        serializer.save()
        return

    user_store = getattr(user, 'store', None)
    tenant = user_store.tenant if user_store else getattr(user, 'tenant', None)
    if tenant is None:
        raise PermissionDenied('You must be assigned to a tenant workspace or store to manage stores.')
    if not tenant.is_active:
        raise PermissionDenied('This tenant is inactive.')
    if tenant_explicitly_set and raw_req_tenant_id and int(raw_req_tenant_id) != tenant.pk:
        raise PermissionDenied('You can only manage stores in your tenant.')
    if serializer.instance and serializer.instance.tenant_id != tenant.pk:
        raise PermissionDenied('You can only manage stores in your tenant.')
    if serializer.instance is None and getattr(user, 'role', '') != 'ADMIN':
        raise PermissionDenied('Only tenant admins can create stores.')
    serializer.save(tenant=tenant)


def resolve_request_store(request, explicit_store_id=None, exclude_mega_for_customers=False):
    """
    Resolves the Store for API requests with staff store-isolation enforcement.
    For authenticated internal staff, requested store_id is
    honored ONLY if authorized; unauthorized store overrides are ignored.
    Anonymous / Customer storefront requests can pass store_id and fall back
    to the primary active fulfillment store (excluding MEGA_STORE when asked).
    """
    raw_id = explicit_store_id
    if not raw_id and hasattr(request, 'query_params'):
        raw_id = request.query_params.get('store_id') or request.query_params.get('store')
    if not raw_id and hasattr(request, 'data') and isinstance(request.data, dict):
        raw_id = request.data.get('store_id') or request.data.get('store')
    if not raw_id and hasattr(request, 'headers'):
        raw_id = request.headers.get('X-Store-Id') or request.headers.get('x-store-id')

    parsed_id = parse_store_id(raw_id)
    user = getattr(request, 'user', None)
    is_authed = bool(user and getattr(user, 'is_authenticated', False))
    staff_roles = {
        'ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER',
        'PICKER_PACKER', 'ACCOUNTANT', 'CATALOG_MANAGER', 'EMPLOYEE', 'CASHIER',
    }
    is_staff_user = is_authed and (
        getattr(user, 'is_superuser', False)
        or getattr(user, 'is_staff', False)
        or getattr(user, 'role', '') in staff_roles
    )

    if is_staff_user:
        if parsed_id and user_can_access_store(user, parsed_id):
            store = Store.objects.filter(id=parsed_id).first()
            if store:
                return store
        if getattr(user, 'store', None) and user_can_access_store(user, user.store_id):
            return user.store
        if hasattr(user, 'registered_stores'):
            allowed = get_user_allowed_store_ids(user)
            store = user.registered_stores.filter(id__in=allowed).first() if allowed else None
            if store:
                return store
        if is_global_admin(user):
            return (
                Store.objects.filter(is_active=True, tenant__is_active=True).first()
                or Store.objects.filter(tenant__is_active=True).first()
            )
        return None

    # Customer / Anonymous browsing: exclusively online Dark Stores (exclude Mega Hub & Walk-in Super Stores)
    if parsed_id:
        qs = Store.objects.filter(id=parsed_id, is_active=True, tenant__is_active=True)
        if exclude_mega_for_customers:
            qs = qs.filter(store_type='DARK_STORE')
        store = qs.first()
        if store:
            return store

    qs = Store.objects.filter(is_active=True, tenant__is_active=True)
    if exclude_mega_for_customers:
        qs = qs.filter(store_type='DARK_STORE')
    return qs.first() or (None if exclude_mega_for_customers else Store.objects.first())
