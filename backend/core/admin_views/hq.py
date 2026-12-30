from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import IsManagerOrAdmin
from core.utils.stores import is_global_admin, resolve_user_tenant_id
from saas.entitlements import get_tenant_subscription, get_tenant_usage, serialize_subscription_summary
from warehouse.models import Store


def _require_hq_owner(request):
    """
    Strictly enforce HQ Admin Panel access:
    - Must be Tenant Owner (ADMIN / CEO) or platform superuser.
    - Non-platform owners must have allow_hq_panel=True (Multi-Branch or Lifetime plan).
    Returns (tenant_id, error_response).
    """
    user = request.user
    role = getattr(user, 'role', '')
    if role not in ('ADMIN', 'CEO') and not getattr(user, 'is_superuser', False):
        return None, Response(
            {'error': 'Access denied: The HQ Admin Panel is restricted to Company Owners and Admins.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    tid = resolve_user_tenant_id(user)
    if not tid and is_global_admin(user):
        from warehouse.models import Tenant
        req_tid = request.query_params.get('tenant_id')
        if req_tid and str(req_tid).isdigit():
            tid = int(req_tid)
        else:
            default_t = Tenant.objects.filter(slug='default').first() or Tenant.objects.first()
            tid = default_t.id if default_t else None
    if not tid:
        return None, Response({'error': 'No company workspace found for your account.'}, status=status.HTTP_404_NOT_FOUND)

    if not is_global_admin(user):
        sub = get_tenant_subscription(tid, auto_create=True)
        has_hq = bool(sub and (sub.plan.allow_hq_panel or sub.plan.max_mega_stores != 0))
        if not has_hq:
            return None, Response(
                {
                    'error': 'Your current single-store plan does not include the HQ Admin Panel. Upgrade to Offline Multi-Branch, Online Multi-Branch, or Lifetime License.',
                    'code': 'HQ_PANEL_LOCKED',
                },
                status=status.HTTP_403_FORBIDDEN,
            )
    return tid, None


class HqOverviewView(APIView):
    """
    Consolidated tenant-wide HQ Dashboard & Analytics (strictly isolated to owner's tenant).
    GET /api/admin/hq/overview/?days=30
    """
    permission_classes = [IsManagerOrAdmin]

    def get(self, request):
        tid, err = _require_hq_owner(request)
        if err:
            return err

        from core.models import StoreExpense
        from inventory.models import Inventory, StoreTransferOrder
        from orders.models import Order
        from warehouse.models import Tenant

        tenant = Tenant.objects.filter(id=tid).first()
        sub_summary = serialize_subscription_summary(tid)
        usage = get_tenant_usage(tid)

        try:
            days = max(7, min(90, int(request.query_params.get('days', 30))))
        except (TypeError, ValueError):
            days = 30

        now = timezone.localtime(timezone.now())
        today = now.date()
        month_start = today.replace(day=1)
        range_start = today - timedelta(days=days - 1)

        stores = list(
            Store.objects.filter(tenant_id=tid)
            .select_related('parent_hub')
            .annotate(_staff_count=Count('employees', filter=Q(employees__is_active=True), distinct=True))
            .order_by('id')
        )
        store_ids = [s.id for s in stores]

        valid_orders = (
            Order.objects.filter(store_id__in=store_ids)
            .exclude(status__in=('CANCELLED', 'DRAFT'))
        )
        today_agg = valid_orders.filter(created_at__date=today).aggregate(
            revenue=Sum('total_amount'),
            orders=Count('id'),
        )
        month_agg = valid_orders.filter(created_at__date__gte=month_start).aggregate(
            revenue=Sum('total_amount'),
            orders=Count('id'),
        )
        range_agg = valid_orders.filter(created_at__date__gte=range_start).aggregate(
            revenue=Sum('total_amount'),
            orders=Count('id'),
        )

        # Expenses (month)
        month_expenses = (
            StoreExpense.objects.filter(store_id__in=store_ids, expense_date__gte=month_start)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )

        # Pending transfers across hubs & branches
        pending_transfers = StoreTransferOrder.objects.filter(
            source_store_id__in=store_ids,
            status__in=('DRAFT', 'PACKING', 'DISPATCHED', 'IN_TRANSIT'),
        ).count()

        # Per-store metrics (today + month + stock units)
        store_month_map = {
            row['store_id']: row
            for row in (
                valid_orders.filter(created_at__date__gte=month_start)
                .values('store_id')
                .annotate(revenue=Sum('total_amount'), orders=Count('id'))
            )
        }
        store_today_map = {
            row['store_id']: row
            for row in (
                valid_orders.filter(created_at__date=today)
                .values('store_id')
                .annotate(revenue=Sum('total_amount'), orders=Count('id'))
            )
        }
        store_stock_map = {
            row['store_id']: row
            for row in (
                Inventory.objects.filter(store_id__in=store_ids)
                .values('store_id')
                .annotate(
                    total_units=Sum('on_hand'),
                    sku_count=Count('product_id', distinct=True),
                    low_stock=Count('id', filter=Q(on_hand__lte=5, on_hand__gt=0)),
                )
            )
        }
        store_exp_map = {
            row['store_id']: float(row['total'] or 0)
            for row in (
                StoreExpense.objects.filter(store_id__in=store_ids, expense_date__gte=month_start)
                .values('store_id')
                .annotate(total=Sum('amount'))
            )
        }

        branch_rows = []
        for s in stores:
            m_row = store_month_map.get(s.id, {})
            t_row = store_today_map.get(s.id, {})
            stk = store_stock_map.get(s.id, {})
            branch_rows.append({
                'id': s.id,
                'name': s.name,
                'short_code': s.short_code or '',
                'store_type': s.store_type,
                'is_active': s.is_active,
                'parent_hub_id': s.parent_hub_id,
                'parent_hub_name': s.parent_hub.name if s.parent_hub else None,
                'staff_count': int(s._staff_count or 0),
                'today_revenue': float(t_row.get('revenue') or 0),
                'today_orders': int(t_row.get('orders') or 0),
                'month_revenue': float(m_row.get('revenue') or 0),
                'month_orders': int(m_row.get('orders') or 0),
                'month_expenses': store_exp_map.get(s.id, 0.0),
                'stock_units': float(stk.get('total_units') or 0),
                'sku_count': int(stk.get('sku_count') or 0),
                'low_stock_items': int(stk.get('low_stock') or 0),
            })

        # Daily trend for chart
        trend_qs = (
            valid_orders.filter(created_at__date__gte=range_start)
            .annotate(day=TruncDate('created_at'))
            .values('day')
            .annotate(revenue=Sum('total_amount'), orders=Count('id'))
            .order_by('day')
        )
        trend_map = {str(r['day']): r for r in trend_qs}
        revenue_trend = []
        for i in range(days):
            d = range_start + timedelta(days=i)
            key = str(d)
            r = trend_map.get(key, {})
            revenue_trend.append({
                'date': key,
                'label': d.strftime('%d %b'),
                'revenue': float(r.get('revenue') or 0),
                'orders': int(r.get('orders') or 0),
            })

        total_low_stock = sum(b['low_stock_items'] for b in branch_rows)
        month_rev_f = float(month_agg.get('revenue') or 0)
        month_exp_f = float(month_expenses)

        return Response({
            'tenant': {
                'id': tenant.id,
                'name': tenant.name,
                'slug': tenant.slug,
            },
            'subscription': sub_summary,
            'usage': usage,
            'kpis': {
                'total_hubs': usage['mega_stores'],
                'total_branches': usage['super_stores'] + usage['dark_stores'],
                'pos_branches': usage['super_stores'],
                'dark_branches': usage['dark_stores'],
                'active_staff': usage['active_staff'],
                'today_revenue': float(today_agg.get('revenue') or 0),
                'today_orders': int(today_agg.get('orders') or 0),
                'month_revenue': month_rev_f,
                'month_orders': int(month_agg.get('orders') or 0),
                'month_expenses': month_exp_f,
                'month_net_cashflow': round(month_rev_f - month_exp_f, 2),
                'range_revenue': float(range_agg.get('revenue') or 0),
                'range_orders': int(range_agg.get('orders') or 0),
                'pending_transfers': pending_transfers,
                'low_stock_items': total_low_stock,
            },
            'branches': branch_rows,
            'revenue_trend': revenue_trend,
        })


class HqHierarchyView(APIView):
    """
    Full Mega Hub -> Linked Child Branch tree for the HQ Admin Panel.
    GET /api/admin/hq/hierarchy/
    """
    permission_classes = [IsManagerOrAdmin]

    def get(self, request):
        tid, err = _require_hq_owner(request)
        if err:
            return err

        from warehouse.models import Store
        from orders.models import Order

        today = timezone.localdate()
        month_start = today.replace(day=1)

        stores = list(
            Store.objects.filter(tenant_id=tid)
            .select_related('parent_hub')
            .annotate(
                _staff_count=Count('employees', filter=Q(employees__is_active=True), distinct=True),
                _zones_count=Count('delivery_zones', filter=Q(delivery_zones__is_active=True), distinct=True),
            )
            .order_by('id')
        )
        store_ids = [s.id for s in stores]
        month_map = {
            row['store_id']: row
            for row in (
                Order.objects.filter(store_id__in=store_ids, created_at__date__gte=month_start)
                .exclude(status__in=('CANCELLED', 'DRAFT'))
                .values('store_id')
                .annotate(revenue=Sum('total_amount'), orders=Count('id'))
            )
        }

        def _ser(s):
            mr = month_map.get(s.id, {})
            return {
                'id': s.id,
                'name': s.name,
                'short_code': s.short_code or '',
                'store_type': s.store_type,
                'address': s.address or '',
                'is_active': s.is_active,
                'parent_hub_id': s.parent_hub_id,
                'parent_hub_name': s.parent_hub.name if s.parent_hub else None,
                'staff_count': int(s._staff_count or 0),
                'delivery_zones_count': int(s._zones_count or 0),
                'bin_tracking_enabled': bool(s.bin_tracking_enabled),
                'business_profile': s.business_profile,
                'latitude': str(s.latitude) if s.latitude is not None else '',
                'longitude': str(s.longitude) if s.longitude is not None else '',
                'month_revenue': float(mr.get('revenue') or 0),
                'month_orders': int(mr.get('orders') or 0),
            }

        hubs = []
        hub_map = {}
        unlinked = []
        for s in stores:
            d = _ser(s)
            if s.store_type == 'MEGA_STORE':
                d['children'] = []
                hubs.append(d)
                hub_map[s.id] = d

        for s in stores:
            if s.store_type == 'MEGA_STORE':
                continue
            d = _ser(s)
            if s.parent_hub_id and s.parent_hub_id in hub_map:
                hub_map[s.parent_hub_id]['children'].append(d)
            else:
                unlinked.append(d)

        return Response({
            'hubs': hubs,
            'unlinked_branches': unlinked,
            'subscription': serialize_subscription_summary(tid),
        })


class HqStaffOverviewView(APIView):
    """
    Company-wide staff directory & store assignment overview for HQ Owners.
    GET /api/admin/hq/staff/
    """
    permission_classes = [IsManagerOrAdmin]

    def get(self, request):
        tid, err = _require_hq_owner(request)
        if err:
            return err

        from saas.entitlements import INTERNAL_STAFF_ROLES
        from users.models import User

        users = (
            User.objects.filter(role__in=INTERNAL_STAFF_ROLES)
            .filter(Q(tenant_id=tid) | Q(store__tenant_id=tid) | Q(registered_stores__tenant_id=tid))
            .select_related('store')
            .prefetch_related('registered_stores')
            .distinct()
            .order_by('role', 'name', 'id')
        )
        rows = []
        for u in users:
            rows.append({
                'id': u.id,
                'name': u.name or u.email or u.phone,
                'email': u.email or '',
                'phone': u.phone or '',
                'role': u.role,
                'designation': u.designation or '',
                'is_active': u.is_active,
                'store_id': u.store_id,
                'store_name': u.store.name if u.store else None,
                'store_type': u.store.store_type if u.store else None,
                'assigned_store_ids': [s.id for s in u.registered_stores.filter(tenant_id=tid)],
                'assigned_store_names': [s.name for s in u.registered_stores.filter(tenant_id=tid)],
            })
        return Response({'staff': rows, 'count': len(rows)})
