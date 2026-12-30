from django.db.models import Q
from rest_framework.exceptions import PermissionDenied

from core.utils.stores import is_global_admin, parse_store_id, resolve_user_tenant_id


def get_request_tenant_id(request):
    """
    Resolve effective tenant_id for request.
    - Platform global admins (superuser / CEO): None (all tenants) unless ?tenant_id= specified.
    - All other users: strictly their own tenant_id.
    """
    user = getattr(request, 'user', None)
    if is_global_admin(user):
        raw = None
        if hasattr(request, 'query_params'):
            raw = request.query_params.get('tenant_id') or request.query_params.get('tenant')
        return parse_store_id(raw)
    return resolve_user_tenant_id(user)


def filter_queryset_by_tenant(qs, request, *, allow_null_defaults=False):
    """Apply strict tenant_id isolation to any queryset with a `tenant` FK."""
    user = getattr(request, 'user', None)
    if is_global_admin(user):
        explicit_tid = get_request_tenant_id(request)
        if explicit_tid:
            return qs.filter(Q(tenant_id=explicit_tid) | Q(tenant__isnull=True)) if allow_null_defaults else qs.filter(tenant_id=explicit_tid)
        return qs
    tid = resolve_user_tenant_id(user)
    if tid is None:
        return qs.filter(tenant__isnull=True) if allow_null_defaults else qs.none()
    if allow_null_defaults:
        return qs.filter(Q(tenant_id=tid) | Q(tenant__isnull=True))
    return qs.filter(tenant_id=tid)


def resolve_create_tenant_id(request):
    """Return tenant_id to stamp on newly created records."""
    user = getattr(request, 'user', None)
    tid = resolve_user_tenant_id(user)
    if tid is not None:
        return tid
    if is_global_admin(user):
        from warehouse.models import Tenant
        raw = None
        if hasattr(request, 'data') and isinstance(request.data, dict):
            raw = request.data.get('tenant_id') or request.data.get('tenant')
        parsed = parse_store_id(raw)
        if parsed and Tenant.objects.filter(id=parsed).exists():
            return parsed
        default_t = Tenant.objects.filter(slug='default').first() or Tenant.objects.first()
        return default_t.id if default_t else None
    raise PermissionDenied('Your account is not linked to any tenant workspace.')


def resolve_create_tenant(request):
    """Return Tenant instance to stamp on newly created records."""
    from warehouse.models import Tenant
    tid = resolve_create_tenant_id(request)
    if tid is None:
        return None
    return Tenant.objects.filter(id=tid).first()
