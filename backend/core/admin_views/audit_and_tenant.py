import csv
from django.db.models import Q
from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from core.models import AuditLog
from core.permissions import CANONICAL_ROLE_CAPABILITIES, IsAdmin, IsManagerOrAdmin, IsStaffOrAdmin
from core.utils.audit import record_audit_log
from core.utils.security import sanitize_csv_row, validate_safe_external_url
from core.utils.stores import (
    get_user_allowed_store_ids,
    is_global_admin,
    parse_store_id,
    resolve_authorized_store_id,
    resolve_user_tenant_id,
)
from exidash_backend.pagination import AdminPagination
from warehouse.models import Store, Tenant


class _Echo:
    def write(self, value):
        return value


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


class AuditLogPagination(AdminPagination):
    """Force pagination on audit logs (never allow ?paginate=false dump)."""
    def paginate_queryset(self, queryset, request, view=None):
        return super(AdminPagination, self).paginate_queryset(queryset, request, view=view)


class AdminAuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsManagerOrAdmin]
    serializer_class = AuditLogSerializer
    pagination_class = AuditLogPagination

    def get_queryset(self):
        qs = AuditLog.objects.select_related('store', 'actor').order_by('-created_at', '-id')
        user = self.request.user
        allowed = None
        if not is_global_admin(user):
            allowed = get_user_allowed_store_ids(user)
            tid = resolve_user_tenant_id(user)
            scope_q = Q()
            has_scope = False
            if allowed:
                scope_q |= Q(store_id__in=allowed)
                has_scope = True
            if tid is not None and getattr(user, 'role', '') in ('ADMIN', 'CEO'):
                scope_q |= Q(tenant_id=tid)
                has_scope = True
            if not has_scope:
                return AuditLog.objects.none()
            qs = qs.filter(scope_q)

        params = self.request.query_params
        store_id = parse_store_id(params.get('store_id') or params.get('store'))
        if store_id:
            if allowed is not None and store_id not in allowed:
                return AuditLog.objects.none()
            qs = qs.filter(store_id=store_id)
        action_val = (params.get('action') or '').strip().upper()
        if action_val:
            qs = qs.filter(action=action_val)
        actor_id = params.get('actor_id') or params.get('user_id')
        if actor_id and str(actor_id).isdigit():
            qs = qs.filter(actor_id=int(actor_id))
        actor_role = (params.get('actor_role') or '').strip().upper()
        if actor_role:
            qs = qs.filter(actor_role__iexact=actor_role)
        target_model = (params.get('target_model') or '').strip()
        if target_model:
            qs = qs.filter(target_model__iexact=target_model)
        start_date = (params.get('start_date') or params.get('from_date') or '').strip()
        end_date = (params.get('end_date') or params.get('to_date') or '').strip()
        if start_date:
            qs = qs.filter(created_at__date__gte=start_date)
        if end_date:
            qs = qs.filter(created_at__date__lte=end_date)
        search = (params.get('search') or params.get('q') or '').strip()
        if search:
            qs = qs.filter(
                Q(summary__icontains=search)
                | Q(actor_name__icontains=search)
                | Q(action__icontains=search)
                | Q(target_model__icontains=search)
                | Q(target_id__icontains=search)
            )
        return qs

    @action(detail=False, methods=['get'], permission_classes=[IsAdmin])
    def export_csv(self, request):
        qs = self.get_queryset()
        record_audit_log(
            action='AUDIT_LOG_EXPORT',
            summary='Exported Audit Logs CSV',
            request=request,
            target_model='AuditLog',
        )

        def row_iter():
            writer = csv.writer(_Echo())
            yield '\ufeff'
            yield writer.writerow(['Timestamp (IST)', 'Actor', 'Role', 'Action', 'Module', 'Target ID', 'Store', 'Summary', 'IP'])
            for log in qs.iterator(chunk_size=500):
                ts = timezone.localtime(log.created_at).strftime('%Y-%m-%d %H:%M:%S') if log.created_at else ''
                yield writer.writerow(sanitize_csv_row([
                    ts,
                    log.actor_name or '',
                    log.actor_role or '',
                    log.action or '',
                    log.target_model or '',
                    log.target_id or '',
                    log.store.name if log.store else '',
                    log.summary or '',
                    log.ip_address or '',
                ]))

        resp = StreamingHttpResponse(row_iter(), content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="audit_logs_{timezone.localdate()}.csv"'
        return resp


class AdminRbacPolicyView(APIView):
    """Per-store configurable granular RBAC role & per-user capability overrides stored in Store.terminal_config."""
    permission_classes = [IsAdmin]

    DEFAULT_GUARDRAILS = {
        'cashier_max_discount_pct': 10.0,
        'stock_writeoff_pin_threshold': 500,
        'require_pin_bill_void': True,
        'require_pin_below_cost': True,
        'require_pin_credit_override': True,
        'hide_cost_from_cashier': True,
    }

    def _build_guardrails(self, policy: dict) -> dict:
        gr = dict(self.DEFAULT_GUARDRAILS)
        saved = policy.get('guardrails') if isinstance(policy.get('guardrails'), dict) else {}
        for k in self.DEFAULT_GUARDRAILS:
            if k in saved:
                gr[k] = saved[k]
            elif k in policy:
                gr[k] = policy[k]
        return gr

    def get(self, request):
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=404)
        tcfg = dict(store.terminal_config or {}) if isinstance(store.terminal_config, dict) else {}
        policy = tcfg.get('rbac_policy') if isinstance(tcfg.get('rbac_policy'), dict) else {'roles': {}, 'users': {}}
        guardrails = self._build_guardrails(policy)
        return Response({
            'store_id': store.id,
            'defaults': CANONICAL_ROLE_CAPABILITIES,
            'policy': guardrails,
            **guardrails,
            'rbac_policy': {
                'roles': policy.get('roles') or {},
                'users': policy.get('users') or {},
                'guardrails': guardrails,
            },
        })

    def patch(self, request):
        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=404)
        data = request.data if isinstance(request.data, dict) else {}
        tcfg = dict(store.terminal_config or {}) if isinstance(store.terminal_config, dict) else {}
        old_policy = tcfg.get('rbac_policy') if isinstance(tcfg.get('rbac_policy'), dict) else {}

        incoming = data.get('rbac_policy') if isinstance(data.get('rbac_policy'), dict) else None
        flat_guardrails = {k: data[k] for k in self.DEFAULT_GUARDRAILS if k in data}
        if incoming is None and not flat_guardrails:
            return Response({'error': 'rbac_policy dict or guardrail fields required.'}, status=400)

        allowed_keys = set(CANONICAL_ROLE_CAPABILITIES['CASHIER'].keys())
        clean_roles = dict(old_policy.get('roles') or {})
        clean_users = dict(old_policy.get('users') or {})
        guardrails = self._build_guardrails(old_policy)

        if isinstance(incoming, dict):
            if 'roles' in incoming and isinstance(incoming.get('roles'), dict):
                clean_roles = {}
                for role_k, rvals in incoming['roles'].items():
                    rk = str(role_k).upper().strip()
                    if rk not in CANONICAL_ROLE_CAPABILITIES or not isinstance(rvals, dict):
                        continue
                    clean_roles[rk] = {k: v for k, v in rvals.items() if k in allowed_keys}
            if 'users' in incoming and isinstance(incoming.get('users'), dict):
                clean_users = {}
                for uid_k, uvals in incoming['users'].items():
                    if not str(uid_k).isdigit() or not isinstance(uvals, dict):
                        continue
                    clean_users[str(uid_k)] = {k: v for k, v in uvals.items() if k in allowed_keys}
            inc_gr = incoming.get('guardrails') if isinstance(incoming.get('guardrails'), dict) else incoming
            for k in self.DEFAULT_GUARDRAILS:
                if k in inc_gr:
                    guardrails[k] = inc_gr[k]

        for k, v in flat_guardrails.items():
            guardrails[k] = v

        # Keep Cashier role capability overrides aligned with store guardrails
        cashier_ovr = dict(clean_roles.get('CASHIER') or {})
        cashier_ovr['max_discount_pct'] = float(guardrails.get('cashier_max_discount_pct') or 10.0)
        cashier_ovr['allow_void_bill'] = not bool(guardrails.get('require_pin_bill_void', True))
        cashier_ovr['allow_credit_limit_override'] = not bool(guardrails.get('require_pin_credit_override', True))
        clean_roles['CASHIER'] = cashier_ovr

        new_policy = {'roles': clean_roles, 'users': clean_users, 'guardrails': guardrails}
        tcfg['rbac_policy'] = new_policy
        store.terminal_config = tcfg
        store.save(update_fields=['terminal_config'])

        record_audit_log(
            action='RBAC_POLICY_UPDATE',
            summary=f'Updated RBAC permissions policy for {store.name}',
            request=request,
            tenant=store.tenant,
            store=store,
            target_model='Store',
            target_id=str(store.id),
            changes={'old': old_policy, 'new': new_policy},
        )
        return Response({'store_id': store.id, 'policy': guardrails, **guardrails, 'rbac_policy': new_policy})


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
        if 'gs1_api_url' in data and str(data.get('gs1_api_url') or '').strip():
            ok, reason = validate_safe_external_url(str(data['gs1_api_url']), require_https=True)
            if not ok:
                return Response({'error': f'Invalid gs1_api_url: {reason}'}, status=status.HTTP_400_BAD_REQUEST)
        if 'gs1_api_provider' in data and str(data.get('gs1_api_provider') or '').strip():
            valid_providers = dict(getattr(Tenant, 'GS1_PROVIDER_CHOICES', ()))
            if valid_providers and str(data['gs1_api_provider']).strip() not in valid_providers:
                return Response({'error': 'Invalid gs1_api_provider choice.'}, status=status.HTTP_400_BAD_REQUEST)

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
