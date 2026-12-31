from datetime import datetime, timedelta, time
import logging

from django.utils import timezone
from rest_framework.views import APIView

from core.permissions import IsAccountantOrAdmin
from core.utils.dates import parse_indian_date
from core.utils.stores import is_global_admin, resolve_authorized_store_id
from orders.models import Order, OrderItem

logger = logging.getLogger(__name__)


class AnalyticsBaseAPIView(APIView):
    """
    Base view for enterprise retail analytics.
    Provides standardized date filtering in Asia/Kolkata timezone, store scoping,
    and base queryset resolution.
    """
    permission_classes = [IsAccountantOrAdmin]

    def resolve_filter_dates(self, request):
        time_filter = request.query_params.get('filter') or request.query_params.get('period') or 'today'
        start_date_str = request.query_params.get('start_date')
        end_date_str = request.query_params.get('end_date')

        now = timezone.now()
        local_now = timezone.localtime(now)
        today_date = local_now.date()

        start_date = None
        end_date = None

        if time_filter == 'today':
            start_date = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter == 'yesterday':
            yesterday_date = today_date - timedelta(days=1)
            start_date = timezone.make_aware(datetime.combine(yesterday_date, time.min))
            end_date = timezone.make_aware(datetime.combine(yesterday_date, time.max))
        elif time_filter in ('week', '7d'):
            start_date = (local_now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter in ('this_month', 'current_month'):
            start_date = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter in ('month', '30d'):
            start_date = (local_now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter in ('year', '365d'):
            start_date = (local_now - timedelta(days=364)).replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter == 'fy':
            # Indian Financial Year: April 1 to March 31
            curr_year = today_date.year
            if today_date.month >= 4:
                fy_start = datetime(curr_year, 4, 1, 0, 0, 0)
                fy_end = datetime(curr_year + 1, 3, 31, 23, 59, 59)
            else:
                fy_start = datetime(curr_year - 1, 4, 1, 0, 0, 0)
                fy_end = datetime(curr_year, 3, 31, 23, 59, 59)
            start_date = timezone.make_aware(fy_start)
            end_date = timezone.make_aware(fy_end)
        elif time_filter in ('all', 'all_time'):
            earliest = Order.objects.order_by('created_at').first()
            if earliest:
                start_date = timezone.localtime(earliest.created_at).replace(hour=0, minute=0, second=0, microsecond=0)
            else:
                start_date = (local_now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter == 'custom':
            d_start = parse_indian_date(start_date_str.strip()) if start_date_str else None
            d_end = parse_indian_date(end_date_str.strip()) if end_date_str else None

            if d_start and d_end and d_start > d_end:
                d_start, d_end = d_end, d_start

            if d_start:
                dt = datetime.combine(d_start, time.min)
                start_date = timezone.make_aware(dt) if timezone.is_naive(dt) else dt
            if d_end:
                dt = datetime.combine(d_end, time.max)
                end_date = timezone.make_aware(dt) if timezone.is_naive(dt) else dt
        else:
            # Fallback to today
            start_date = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)

        return start_date, end_date, time_filter

    def resolve_store_id(self, request):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.stores import resolve_authorized_store_id
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        return sid

    def get_delivered_orders(self, start_date, end_date, store_id, channel=None):
        orders_q = Order.objects.filter(status='DELIVERED')
        if store_id:
            orders_q = orders_q.filter(store_id=store_id)
        if channel:
            ch = str(channel).upper().strip()
            if ch == 'ONLINE':
                orders_q = orders_q.filter(order_type='ONLINE')
            elif ch in ('POS', 'OFFLINE'):
                orders_q = orders_q.filter(order_type='OFFLINE')
        if start_date:
            orders_q = orders_q.filter(created_at__gte=start_date)
        if end_date:
            orders_q = orders_q.filter(created_at__lte=end_date)
        return orders_q

    def get_delivered_items(self, orders_q):
        return OrderItem.objects.filter(order__in=orders_q, is_cancelled=False).select_related('product', 'pos_item', 'vendor')
