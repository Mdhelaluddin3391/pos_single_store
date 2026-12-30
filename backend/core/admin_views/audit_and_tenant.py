from django.db.models import Q
from rest_framework import serializers, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import AuditLog
from core.permissions import IsManagerOrAdmin, IsStaffOrAdmin
from core.utils.audit import record_audit_log
from core.utils.stores import (
    get_user_allowed_store_ids,
    is_global_admin,
    parse_store_id,
    resolve_user_tenant_id,
)
from exidash_backend.pagination import AdminPagination
from warehouse.models import Tenant


class AuditLogSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default=None)

    class Meta:
        model = AuditLog
        fields = [
            'id', 'tenant', 'store', 'store_name', 'actor', 'actor_name',
            'actor_role', 'action', 'target_model', 'target_id',
            'summary', 'changes', 'ip_address', 'created_at',
        ]
        read_only_fields = fields


class AdminAuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsManagerOrAdmin]
    serializer_class = AuditLogSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        qs = AuditLog.objects.select_related('store', 'actor').order_by('-created_at', '-id')
        user = self.request.user
        if not is_global_admin(user):
            allowed = get_user_allowed_store_ids(user)
            tid = resolve_user_tenant_id(user)
            if not allowed and tid is None:
                return AuditLog.objects.none()
            scope_q = Q()
            if allowed:
                scope_q |= Q(store_id__in=allowed)
            if tid is not None and getattr(user, 'role', '') in ('ADMIN', 'CEO'):
                scope_q |= Q(tenant_id=tid)
            qs = qs.filter(scope_q)

        params = self.request.query_params
        store_id = parse_store_id(params.get('store_id') or params.get('store'))
        if store_id:
            qs = qs.filter(store_id=store_id)
        action_val = (params.get('action') or '').strip().upper()
        if action_val:
            qs = qs.filter(action=action_val)
        search = (params.get('search') or params.get('q') or '').strip()
        if search:
            qs = qs.filter(
                Q(summary__icontains=search)
                | Q(actor_name__icontains=search)
                | Q(action__icontains=search)
                | Q(target_id__icontains=search)
            )
        return qs


def _mask_secret(raw):
    s = str(raw or '').strip()
    if not s:
        return ''
    if len(s) <= 6:
        return '••••••'
    return f'••••{s[-4:]}'


class TenantSettingsView(APIView):
    """Per-tenant settings (private GS1 / DataKart API configuration & branding)."""
    permission_classes = [IsManagerOrAdmin]

    def _resolve_tenant(self, request):
        tid = resolve_user_tenant_id(request.user)
        if tid:
            t = Tenant.objects.filter(id=tid).first()
            if t:
                return t
        if is_global_admin(request.user):
            return Tenant.objects.filter(slug='default').first() or Tenant.objects.first()
        return None

    def get(self, request):
        tenant = self._resolve_tenant(request)
        if not tenant:
            return Response({'error': 'Tenant not found for your account.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({
            'id': tenant.id,
            'name': tenant.name,
            'slug': tenant.slug,
            'license_plan': tenant.license_plan,
            'gs1_api_enabled': bool(tenant.gs1_api_enabled),
            'gs1_api_provider': tenant.gs1_api_provider,
            'gs1_api_url': tenant.gs1_api_url or '',
            'gs1_api_key_configured': bool((tenant.gs1_api_key or '').strip()),
            'gs1_api_key_masked': _mask_secret(tenant.gs1_api_key),
        })

    def patch(self, request):
        if getattr(request.user, 'role', '') not in ('ADMIN', 'CEO') and not request.user.is_superuser:
            return Response(
                {'error': 'Only Tenant Admins or CEOs can update company API settings.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        tenant = self._resolve_tenant(request)
        if not tenant:
            return Response({'error': 'Tenant not found.'}, status=status.HTTP_404_NOT_FOUND)

        data = request.data
        changes = {}
        for field in ('gs1_api_enabled', 'gs1_api_provider', 'gs1_api_url'):
            if field in data:
                old_val = getattr(tenant, field)
                new_val = bool(data[field]) if field == 'gs1_api_enabled' else str(data[field] or '').strip()
                if old_val != new_val:
                    changes[field] = {'old': old_val, 'new': new_val}
                    setattr(tenant, field, new_val)

        if 'gs1_api_key' in data:
            raw_key = str(data.get('gs1_api_key') or '').strip()
            if raw_key and not raw_key.startswith('••••'):
                tenant.gs1_api_key = raw_key
                changes['gs1_api_key'] = {'old': '***', 'new': '***updated***'}
            elif data.get('clear_gs1_api_key') is True:
                tenant.gs1_api_key = ''
                changes['gs1_api_key'] = {'old': '***', 'new': ''}

        if 'name' in data and str(data['name'] or '').strip():
            new_name = str(data['name']).strip()
            if tenant.name != new_name:
                changes['name'] = {'old': tenant.name, 'new': new_name}
                tenant.name = new_name

        tenant.save()
        if changes:
            record_audit_log(
                action='GS1_SETTINGS_UPDATE' if any(k.startswith('gs1_') for k in changes) else 'TENANT_UPDATE',
                summary=f'Updated tenant settings for {tenant.name}',
                request=request,
                tenant=tenant,
                target_model='Tenant',
                target_id=str(tenant.id),
                changes=changes,
            )
        return self.get(request)


class AdminClientConfigView(APIView):
    """
    Runtime config served strictly to authenticated staff from backend .env.
    Eliminates hardcoded tokens (like POS_API_TOKEN) from frontend JS bundles.
    """
    permission_classes = [IsStaffOrAdmin]

    def get(self, request):
        from django.conf import settings as django_settings
        return Response({
            'pos_api_token': (getattr(django_settings, 'POS_API_TOKEN', '') or '').strip(),
            'razorpay_configured': bool((getattr(django_settings, 'RAZORPAY_KEY_ID', '') or '').strip()),
            'stripe_configured': bool((getattr(django_settings, 'STRIPE_SECRET_KEY', '') or '').strip()),
        })
