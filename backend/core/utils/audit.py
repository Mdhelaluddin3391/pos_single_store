import logging

logger = logging.getLogger(__name__)


def _client_ip(request):
    if not request:
        return None
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def _safe_json(val):
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, dict):
        return {str(k): _safe_json(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_safe_json(v) for v in val]
    return str(val)


def record_audit_log(
    *,
    action,
    summary,
    request=None,
    actor=None,
    store=None,
    tenant=None,
    target_model='',
    target_id='',
    changes=None,
):
    """Best-effort immutable audit log writer (never breaks primary business transaction)."""
    try:
        from core.models import AuditLog
        from core.utils.stores import resolve_user_tenant_id

        user = actor or (getattr(request, 'user', None) if request else None)
        if user is not None and not getattr(user, 'is_authenticated', False):
            user = None

        resolved_store = store
        if resolved_store is None and user is not None:
            resolved_store = getattr(user, 'store', None)

        resolved_tenant_id = getattr(tenant, 'id', None) if tenant is not None else None
        if resolved_tenant_id is None and resolved_store is not None:
            resolved_tenant_id = getattr(resolved_store, 'tenant_id', None)
        if resolved_tenant_id is None and user is not None:
            resolved_tenant_id = resolve_user_tenant_id(user)

        actor_name = ''
        actor_role = ''
        if user is not None:
            actor_name = (getattr(user, 'name', '') or getattr(user, 'phone', '') or str(user.id))[:150]
            actor_role = (getattr(user, 'role', '') or '')[:30]

        AuditLog.objects.create(
            tenant_id=resolved_tenant_id,
            store=resolved_store,
            actor=user,
            actor_name=actor_name,
            actor_role=actor_role,
            action=str(action)[:60],
            target_model=str(target_model)[:60],
            target_id=str(target_id)[:64],
            summary=str(summary)[:255],
            changes=_safe_json(changes or {}),
            ip_address=_client_ip(request),
        )
    except Exception as exc:
        logger.warning('AuditLog write skipped for %s: %s', action, exc)
