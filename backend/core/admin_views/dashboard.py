from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Sum, Count, F, Q, Value, IntegerField, DecimalField, Case, When
from django.db.models.functions import TruncDate, Coalesce, Abs
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from users.models import User
from orders.models import Order, OrderItem, PayLaterLedger, OrderPayment, PosCustomer, PosLoyaltyRedemption, CustomerReturnExchange
from catalog.models import StoreProduct
from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement
from core.models import InboundTransportExpense, StoreExpense
from core.admin_serializers import AdminStockMovementSerializer
from core.permissions import IsAccountantOrAdmin
from core.utils.dates import parse_indian_date
from core.utils.stores import resolve_authorized_store_id


class AdminDashboardView(APIView):
    permission_classes = [IsAccountantOrAdmin]

    def get(self, request):
        from rest_framework.exceptions import PermissionDenied
        time_filter = request.query_params.get('filter') or request.query_params.get('period') or 'today'
        start_date_str = request.query_params.get('start_date')
        end_date_str = request.query_params.get('end_date')
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))

        now = timezone.now()
        local_now = timezone.localtime(now)
        
        # Determine date threshold in local timezone
        start_date = None
        end_date = None

        is_all_time = (time_filter in ('all', 'all_time'))
        if time_filter == 'today':
            start_date = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter == 'week':
            start_date = (local_now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter == 'month':
            start_date = (local_now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
        elif time_filter == 'custom':
            d_start = parse_indian_date(start_date_str.strip()) if start_date_str else None
            d_end = parse_indian_date(end_date_str.strip()) if end_date_str else None

            # If both start and end are provided, ensure d_start <= d_end
            if d_start and d_end and d_start > d_end:
                d_start, d_end = d_end, d_start

            if d_start:
                dt = datetime.combine(d_start, time.min)
                start_date = timezone.make_aware(dt) if timezone.is_naive(dt) else dt
            if d_end:
                dt = datetime.combine(d_end, time.max)
                end_date = timezone.make_aware(dt) if timezone.is_naive(dt) else dt
        else: # 'all' or 'all_time': resolve from the very first order to present day
            earliest_order_qs = Order.objects.all()
            if store_id:
                earliest_order_qs = earliest_order_qs.filter(store_id=store_id)
            earliest = earliest_order_qs.order_by('created_at').first()
            if earliest:
                start_date = timezone.localtime(earliest.created_at).replace(hour=0, minute=0, second=0, microsecond=0)
            else:
                start_date = (local_now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
            end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)

        users_q = User.objects.all()
        orders_q = Order.objects.all()
        scoped_channel = 'BOTH'
        if store_id:
            from warehouse.models import Store as ScopedStore
            st_type = ScopedStore.objects.filter(id=store_id).values_list('store_type', flat=True).first()
            if st_type in ('SUPER_STORE', 'RETAIL_STORE'):
                scoped_channel = 'OFFLINE'
            elif st_type == 'DARK_STORE':
                scoped_channel = 'ONLINE'
            orders_q = orders_q.filter(store_id=store_id)
            if scoped_channel in ('OFFLINE', 'ONLINE'):
                orders_q = orders_q.filter(order_type=scoped_channel)
            users_q = users_q.filter(orders__store_id=store_id).distinct()
        
        if not is_all_time:
            if start_date:
                users_q = users_q.filter(date_joined__gte=start_date)
                orders_q = orders_q.filter(created_at__gte=start_date)
            if end_date:
                users_q = users_q.filter(date_joined__lte=end_date)
                orders_q = orders_q.filter(created_at__lte=end_date)

        total_users = users_q.count()
        total_orders = orders_q.count()
        
        delivered_orders = orders_q.filter(status='DELIVERED')
        gross_delivered_rev = delivered_orders.aggregate(total=Sum('total_amount'))['total'] or Decimal('0.00')
        ret_q = CustomerReturnExchange.objects.filter(action='RETURN')
        if store_id:
            ret_q = ret_q.filter(order__store_id=store_id)
        if not is_all_time:
            if start_date:
                ret_q = ret_q.filter(created_at__gte=start_date)
            if end_date:
                ret_q = ret_q.filter(created_at__lte=end_date)
        returns_refund_total = ret_q.aggregate(total=Sum('refund_amount'))['total'] or Decimal('0.00')
        total_revenue = max(Decimal('0.00'), Decimal(str(gross_delivered_rev)) - Decimal(str(returns_refund_total)))

        delivered_items = OrderItem.objects.filter(order__in=delivered_orders, is_cancelled=False)
        total_items_sold = delivered_items.aggregate(total=Sum('quantity'))['total'] or 0

        inventory_q = Inventory.objects.all()
        if store_id:
            inventory_q = inventory_q.filter(store_id=store_id)

        # SKU-level stock counts so Dashboard metrics match Inventory Hub 1:1
        sp_q = StoreProduct.objects.filter(is_active=True)
        if store_id:
            sp_q = sp_q.filter(store_id=store_id)
            sp_annotated = sp_q.annotate(
                total_stock=Coalesce(
                    Sum('product__inventory__on_hand', filter=Q(product__inventory__store_id=store_id)),
                    Value(0),
                    output_field=IntegerField()
                )
            )
        else:
            sp_annotated = sp_q.annotate(
                total_stock=Coalesce(
                    Sum('product__inventory__on_hand', filter=Q(product__inventory__store=F('store'))),
                    Value(0),
                    output_field=IntegerField()
                )
            )

        out_of_stock_items = sp_annotated.filter(total_stock__lte=0).count()
        low_stock_items = sp_annotated.filter(total_stock__gt=0, total_stock__lte=10).count()

        # Expiry tracking: 15-day alert threshold & active in bin
        today_date = local_now.date()
        fifteen_days = today_date + timedelta(days=15)
        expiring_15d_items = inventory_q.filter(
            batch__expiry_date__gte=today_date,
            batch__expiry_date__lte=fifteen_days,
            on_hand__gt=F('quarantined')
        ).values('product_id').distinct().count()

        expired_items = inventory_q.filter(
            batch__expiry_date__lt=today_date,
            on_hand__gt=F('quarantined')
        ).values('product_id').distinct().count()

        # Include unlinked POS-only items & PosItemBatches so single-store retail alerts are accurate
        from pos.models import PosItem, PosItemBatch
        pos_q = PosItem.objects.filter(is_active=True, linked_online_product__isnull=True)
        pb_q = PosItemBatch.objects.filter(
            quantity__gt=0,
            pos_item__is_active=True,
            pos_item__linked_online_product__isnull=True,
        )
        if store_id:
            pos_q = pos_q.filter(store_id=store_id)
            pb_q = pb_q.filter(pos_item__store_id=store_id)
        out_of_stock_items += pos_q.filter(stock_quantity__lte=0).count()
        low_stock_items += pos_q.filter(stock_quantity__gt=0, stock_quantity__lte=10).count()
        expiring_15d_items += pb_q.filter(expiry_date__gte=today_date, expiry_date__lte=fifteen_days).values('pos_item_id').distinct().count()
        expired_items += pb_q.filter(expiry_date__lt=today_date).values('pos_item_id').distinct().count()

        # Profit Calculation — cleanly bifurcated into Store Own (including Distributor/Wholesaler stock) and Consignment Partner
        from django.db.models import DecimalField
        consignment_q = Q(vendor__vendor_type='CONSIGNMENT_PARTNER')
        store_items = delivered_items.filter(Q(vendor__isnull=True) | ~consignment_q)
        vendor_items = delivered_items.filter(consignment_q)

        # Discounts Granted Breakdown
        disc_agg = delivered_orders.aggregate(
            total_disc=Sum('discount_amount'),
            loyalty_disc=Sum('loyalty_discount_amount'),
            pos_custom_disc=Sum(
                Case(
                    When(order_type='OFFLINE', then=F('discount_amount') - F('loyalty_discount_amount')),
                    default=Value(Decimal('0.00')),
                    output_field=DecimalField(),
                )
            ),
            online_coupon_disc=Sum(
                Case(
                    When(order_type='ONLINE', then='discount_amount'),
                    default=Value(Decimal('0.00')),
                    output_field=DecimalField(),
                )
            ),
            discounted_cnt=Count('id', filter=Q(discount_amount__gt=Decimal('0.00'))),
        )
        total_discounts_granted = float(disc_agg['total_disc'] or Decimal('0.00'))
        loyalty_discounts_granted = float(disc_agg['loyalty_disc'] or Decimal('0.00'))
        pos_custom_discounts_granted = max(0.0, float(disc_agg['pos_custom_disc'] or Decimal('0.00')))
        online_coupon_discounts_granted = max(0.0, float(disc_agg['online_coupon_disc'] or Decimal('0.00')))
        discounted_orders_count = int(disc_agg['discounted_cnt'] or 0)

        redemp_q = PosLoyaltyRedemption.objects.filter(status='APPLIED')
        if store_id:
            redemp_q = redemp_q.filter(order__store_id=store_id)
        if not is_all_time:
            if start_date:
                redemp_q = redemp_q.filter(created_at__gte=start_date)
            if end_date:
                redemp_q = redemp_q.filter(created_at__lte=end_date)
        loyalty_redemptions_count = redemp_q.count()

        # 1. Store Own metrics (Selling Price - Frozen Purchase Cost Price - Discounts Granted)
        store_own_revenue = store_items.aggregate(
            t=Sum(F('quantity') * F('price'), output_field=DecimalField())
        )['t'] or Decimal('0.00')
        store_cogs = store_items.aggregate(
            t=Sum(F('quantity') * F('cost_price'), output_field=DecimalField())
        )['t'] or Decimal('0.00')
        store_own_profit = float(store_own_revenue) - float(store_cogs) - total_discounts_granted

        # 2. Vendor Consignment metrics (Our Commission Cut + Vendor Payable)
        vendor_gross_sales = vendor_items.aggregate(
            t=Sum(F('quantity') * F('price'), output_field=DecimalField())
        )['t'] or Decimal('0.00')
        vendor_commission_earned = vendor_items.aggregate(
            t=Sum('commission_amount')
        )['t'] or Decimal('0.00')
        vendor_payable_pending = vendor_items.filter(is_vendor_settled=False).aggregate(
            t=Sum('vendor_payout')
        )['t'] or Decimal('0.00')
        vendor_settled_amount = vendor_items.filter(is_vendor_settled=True).aggregate(
            t=Sum('vendor_payout')
        )['t'] or Decimal('0.00')

        # Total combined net profit (Store margin + Vendor platform commission - returns)
        gross_profit = store_own_profit + float(vendor_commission_earned) - float(returns_refund_total)
        gross_margin = round((gross_profit / float(total_revenue) * 100), 2) if total_revenue > 0 else 0.0

        # Pay Later & Realized Revenue/Profit Bifurcation
        pay_later_payments_sum = OrderPayment.objects.filter(
            order__in=delivered_orders,
            payment_method='PAY_LATER'
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

        fallback_pay_later_orders = delivered_orders.filter(
            payment_method='PAY_LATER'
        ).exclude(
            payments__payment_method='PAY_LATER'
        )
        fallback_pay_later_sum = fallback_pay_later_orders.aggregate(total=Sum('total_amount'))['total'] or Decimal('0.00')

        pay_later_sales = float(pay_later_payments_sum + fallback_pay_later_sum)
        pay_later_sales = min(pay_later_sales, float(total_revenue))
        realized_revenue = max(0.0, float(total_revenue) - pay_later_sales)

        pay_later_order_ids = set(
            OrderPayment.objects.filter(
                order__in=delivered_orders,
                payment_method='PAY_LATER'
            ).values_list('order_id', flat=True)
        )
        if fallback_pay_later_orders.exists():
            pay_later_order_ids.update(fallback_pay_later_orders.values_list('id', flat=True))

        pay_later_orders_count = len(pay_later_order_ids)

        # Proportional Profit Breakdown for Pay Later
        pay_later_profit = 0.0
        if pay_later_order_ids and gross_profit != 0:
            pl_store_profit_by_order = (
                OrderItem.objects.filter(order_id__in=pay_later_order_ids)
                .filter(Q(vendor__isnull=True) | ~consignment_q)
                .values('order_id')
                .annotate(
                    order_profit=Sum(F('quantity') * (F('price') - F('cost_price')), output_field=DecimalField())
                )
            )
            pl_vendor_profit_by_order = (
                OrderItem.objects.filter(order_id__in=pay_later_order_ids)
                .filter(consignment_q)
                .values('order_id')
                .annotate(
                    order_profit=Sum('commission_amount', output_field=DecimalField())
                )
            )

            order_profit_map = {}
            for row in pl_store_profit_by_order:
                order_profit_map[row['order_id']] = float(row['order_profit'] or 0)
            for row in pl_vendor_profit_by_order:
                order_profit_map[row['order_id']] = order_profit_map.get(row['order_id'], 0.0) + float(row['order_profit'] or 0)

            order_totals = {
                o.id: (float(o.total_amount or 0), float(o.discount_amount or 0))
                for o in delivered_orders.filter(id__in=pay_later_order_ids).only('id', 'total_amount', 'discount_amount')
            }

            order_pl_payments = (
                OrderPayment.objects.filter(order_id__in=pay_later_order_ids, payment_method='PAY_LATER')
                .values('order_id')
                .annotate(total_pl=Sum('amount'))
            )
            order_pl_map = {row['order_id']: float(row['total_pl'] or 0) for row in order_pl_payments}

            for oid in pay_later_order_ids:
                tot, o_disc = order_totals.get(oid, (0.0, 0.0))
                pl_amt = order_pl_map.get(oid, tot)
                ratio = (pl_amt / tot) if tot > 0 else 1.0
                ratio = max(0.0, min(1.0, ratio))
                prof = order_profit_map.get(oid, 0.0) - o_disc
                pay_later_profit += prof * ratio

        pay_later_profit = round(pay_later_profit, 2)
        realized_profit = round(gross_profit - pay_later_profit, 2)
        realized_margin = round((realized_profit / realized_revenue * 100), 2) if realized_revenue > 0 else 0.0
        pay_later_margin = round((pay_later_profit / pay_later_sales * 100), 2) if pay_later_sales > 0 else 0.0

        # Pay Later Ledger Collections & Total Market Due
        collections_q = PayLaterLedger.objects.filter(type='CREDIT')
        if start_date:
            collections_q = collections_q.filter(created_at__gte=start_date)
        if end_date:
            collections_q = collections_q.filter(created_at__lte=end_date)

        from core.utils.tenant_scope import filter_queryset_by_tenant
        market_due_q = filter_queryset_by_tenant(PosCustomer.objects.all(), request)
        collections_q = collections_q.filter(customer__in=market_due_q)
        if store_id:
            store_customer_ids = market_due_q.filter(
                ledger__order__store_id=store_id
            ).values_list('id', flat=True).distinct()
            collections_q = collections_q.filter(customer_id__in=store_customer_ids)
            market_due_q = market_due_q.filter(id__in=store_customer_ids)

        collections_recovered = float(collections_q.aggregate(total=Sum('amount'))['total'] or 0)
        collections_count = collections_q.count()
        total_market_due = float(market_due_q.aggregate(total=Sum('total_due'))['total'] or 0)
        customers_with_due_count = market_due_q.filter(total_due__gt=0).count()
        total_credit_customers_count = market_due_q.count()

        # Flag: if any delivered items have cost_price=0 on store-owned stock, profit may be understated
        missing_cost_count = store_items.filter(cost_price=0).values('product').distinct().count()
        
        delivered_items_with_cost = delivered_items

        # Trend Data
        trend_days = 7
        trend_start = None
        trend_end = now

        if time_filter == 'month':
            trend_days = 30
            trend_start = (local_now - timedelta(days=trend_days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
            trend_end = local_now
        elif time_filter == 'today':
            trend_days = 1
            trend_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
            trend_end = local_now
        elif time_filter == 'week':
            trend_days = 7
            trend_start = (local_now - timedelta(days=trend_days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
            trend_end = local_now
        elif time_filter == 'custom':
            if start_date and end_date:
                trend_start = start_date
                trend_end = end_date
                trend_days = (trend_end.date() - trend_start.date()).days + 1
            elif start_date:
                trend_start = start_date
                trend_end = local_now
                trend_days = (trend_end.date() - trend_start.date()).days + 1
            elif end_date:
                trend_end = end_date
                trend_days = 30
                trend_start = trend_end - timedelta(days=trend_days - 1)
            else:
                trend_days = 30
                trend_start = local_now - timedelta(days=trend_days - 1)
                trend_end = local_now
        else: # 'all' or 'all_time': plot full timeline from first order to present day
            if start_date:
                trend_start = start_date
                trend_end = local_now
                trend_days = (trend_end.date() - trend_start.date()).days + 1
            else:
                trend_days = 30
                trend_start = local_now - timedelta(days=trend_days - 1)
                trend_end = local_now

        if trend_days < 1:
            trend_days = 1
        trend_end_actual = trend_end or local_now
        
        trend_orders = Order.objects.filter(status='DELIVERED', created_at__gte=trend_start, created_at__lte=trend_end_actual)
        if store_id:
            trend_orders = trend_orders.filter(store_id=store_id)
        if scoped_channel in ('OFFLINE', 'ONLINE'):
            trend_orders = trend_orders.filter(order_type=scoped_channel)

        trend_pl_payments = OrderPayment.objects.filter(
            order__in=trend_orders,
            payment_method='PAY_LATER'
        )
        
        if trend_days == 1:
            # Hourly checkpoints for single day (e.g. 00:00, 03:00, 06:00, 09:00, 12:00, 15:00, 18:00, 21:00, 23:59)
            from django.db.models.functions import TruncHour
            hourly_data = (
                trend_orders
                .annotate(hour=TruncHour('created_at'))
                .values('hour')
                .annotate(revenue=Sum('total_amount'))
                .order_by('hour')
            )
            hour_rev_map = {}
            for item in hourly_data:
                h_dt = timezone.localtime(item['hour'])
                hour_rev_map[h_dt.hour] = item['revenue']

            hourly_pl_data = (
                trend_pl_payments
                .annotate(hour=TruncHour('created_at'))
                .values('hour')
                .annotate(pl_sales=Sum('amount'))
                .order_by('hour')
            )
            hour_pl_map = {}
            for item in hourly_pl_data:
                h_dt = timezone.localtime(item['hour'])
                hour_pl_map[h_dt.hour] = item['pl_sales']
            
            checkpoint_bins = [
                ("00:00", [0, 1], "12:00 AM - 02:00 AM"),
                ("02:00", [2, 3], "02:00 AM - 04:00 AM"),
                ("04:00", [4, 5], "04:00 AM - 06:00 AM"),
                ("06:00", [6, 7], "06:00 AM - 08:00 AM"),
                ("08:00", [8, 9], "08:00 AM - 10:00 AM"),
                ("10:00", [10, 11], "10:00 AM - 12:00 PM"),
                ("12:00", [12, 13], "12:00 PM - 02:00 PM"),
                ("14:00", [14, 15], "02:00 PM - 04:00 PM"),
                ("16:00", [16, 17], "04:00 PM - 06:00 PM"),
                ("18:00", [18, 19], "06:00 PM - 08:00 PM"),
                ("20:00", [20, 21], "08:00 PM - 10:00 PM"),
                ("22:00", [22, 23], "10:00 PM - 12:00 AM"),
            ]
            formatted_trend = []
            for label, hours, slot_desc in checkpoint_bins:
                rev_in_bucket = sum(float(hour_rev_map.get(hr, 0)) for hr in hours)
                pl_in_bucket = sum(float(hour_pl_map.get(hr, 0)) for hr in hours)
                real_in_bucket = max(0.0, rev_in_bucket - pl_in_bucket)
                formatted_trend.append({
                    'name': label,
                    'slot': slot_desc,
                    'revenue': float(rev_in_bucket),
                    'realized_revenue': float(real_in_bucket),
                    'pay_later_sales': float(pl_in_bucket),
                })
        else:
            trend_data = (
                trend_orders
                .annotate(date=TruncDate('created_at'))
                .values('date')
                .annotate(revenue=Sum('total_amount'))
                .order_by('date')
            )
            trend_revenue_map = {item['date']: item['revenue'] for item in trend_data}

            trend_pl_data = (
                trend_pl_payments
                .annotate(date=TruncDate('created_at'))
                .values('date')
                .annotate(pl_sales=Sum('amount'))
                .order_by('date')
            )
            trend_pl_map = {item['date']: item['pl_sales'] for item in trend_pl_data}

            formatted_trend = []
            for i in range(trend_days):
                d = (trend_start + timedelta(days=i)).date()
                revenue = float(trend_revenue_map.get(d, 0) or 0)
                pl_sales = float(trend_pl_map.get(d, 0) or 0)
                real_revenue = max(0.0, revenue - pl_sales)
                formatted_trend.append({
                    'name': d.strftime('%b %d'),
                    'date': d.strftime('%Y-%m-%d'),
                    'revenue': revenue,
                    'realized_revenue': real_revenue,
                    'pay_later_sales': pl_sales,
                })
            
        # Order Status Breakdown
        order_status_counts = list(orders_q.values('status').annotate(count=Count('id')))
        status_breakdown = {item['status']: item['count'] for item in order_status_counts}

        # Top Products
        top_products = list(
            delivered_items_with_cost
            .values('product_name')
            .annotate(
                total_sold=Sum('quantity'),
                revenue=Sum(F('quantity') * F('price'), output_field=DecimalField()),
                profit=Sum(F('quantity') * F('price'), output_field=DecimalField()) - Sum(F('quantity') * F('cost_price'), output_field=DecimalField())
            )
            .order_by('-revenue')[:5]
        )

        # Category Performance (Parent category if available)
        category_performance = list(
            delivered_items_with_cost
            .annotate(
                cat_name=Case(
                    When(product__category__parent__isnull=False, then=F('product__category__parent__name')),
                    default=F('product__category__name')
                )
            )
            .values('cat_name')
            .annotate(
                total_sold=Sum('quantity'),
                total_revenue=Sum(F('quantity') * F('price'), output_field=DecimalField()),
                total_profit=Sum(F('quantity') * F('price'), output_field=DecimalField()) - Sum(F('quantity') * F('cost_price'), output_field=DecimalField())
            )
            .order_by('-total_revenue')
        )

        # Stock Operations & Adjustments Metrics (Warehouse Health)
        from ..admin_serializers import AdminStockMovementSerializer
        movements_qs = StockMovement.objects.all().select_related(
            'inventory__product',
            'inventory__store',
            'inventory__bin',
            'inventory__batch',
            'performed_by'
        )
        if store_id:
            movements_qs = movements_qs.filter(inventory__store_id=store_id)
        
        # Apply time filtering if set
        if start_date:
            movements_qs = movements_qs.filter(timestamp__gte=start_date)
        if end_date:
            movements_qs = movements_qs.filter(timestamp__lte=end_date)

        total_movements_count = movements_qs.count()
        cycle_count_qs = movements_qs.filter(reference_id__icontains='CYCLE_COUNT')
        damage_expired_qs = movements_qs.filter(
            Q(movement_type='DAMAGE') | Q(reference_id__icontains='DAMAGE') | Q(reference_id__icontains='EXPIRE')
        )
        adjust_qs = movements_qs.filter(movement_type='ADJUSTMENT').exclude(
            Q(reference_id__icontains='CYCLE_COUNT') |
            Q(reference_id__icontains='RESERVE') |
            Q(reference_id__icontains='RELEASE') |
            Q(reference_id__icontains='MOVE') |
            Q(reference_id__icontains='EXC_FRESH')
        )
        inbound_mov_qs = movements_qs.filter(Q(movement_type='INBOUND') | Q(reference_id__icontains='INBOUND'))
        picking_mov_qs = movements_qs.filter(Q(movement_type='PICKING') | Q(reference_id__icontains='PICK'))

        # Live Stock in Store (real-time snapshot)
        total_units_on_hand = float(inventory_q.aggregate(total=Sum('on_hand'))['total'] or 0)
        total_units_reserved = float(inventory_q.aggregate(total=Sum('reserved'))['total'] or 0)
        total_units_quarantined = float(inventory_q.aggregate(total=Sum('quarantined'))['total'] or 0)
        total_units_available = max(0.0, total_units_on_hand - total_units_reserved - total_units_quarantined)

        inv_quarantine_qs = Inventory.objects.filter(quarantined__gt=0)
        if store_id:
            inv_quarantine_qs = inv_quarantine_qs.filter(store_id=store_id)
        live_quarantined_skus = inv_quarantine_qs.values('product_id').distinct().count()

        # Calculate Adjustment Financial Impact at Purchase Price
        from inventory.models import InventoryBatch
        from inventory.services import get_product_weight_ratio

        batch_price_map = {}
        for b in InventoryBatch.objects.filter(purchase_price__gt=0).order_by('id').values('product_id', 'purchase_price'):
            batch_price_map[b['product_id']] = Decimal(str(b['purchase_price']))
        for inb in InboundLog.objects.filter(per_piece_price__gt=0).order_by('id').values('product_id', 'per_piece_price'):
            if inb['product_id'] not in batch_price_map:
                batch_price_map[inb['product_id']] = Decimal(str(inb['per_piece_price']))

        total_adjustment_loss_cost = Decimal('0.00')
        damage_loss_cost = Decimal('0.00')
        cycle_count_loss_cost = Decimal('0.00')
        manual_reduction_loss_cost = Decimal('0.00')
        total_adjustment_gain_cost = Decimal('0.00')
        total_adjusted_units_abs = Decimal('0.000')

        # Filter strictly for physical stock loss & adjustment events:
        # Cycle count variance, Damaged stock, Expired sweeps, and Manual shrinkage write-offs.
        # Explicitly excludes all customer sales, picking, inbounds, putaways, fresh exchange fulfillment, reservations, and bin moves.
        adj_movements = movements_qs.exclude(
            Q(movement_type__in=['INBOUND', 'PUTAWAY', 'PICKING']) |
            Q(reference_id__icontains='INBOUND') |
            Q(reference_id__icontains='PICK') |
            Q(reference_id__icontains='RESERVE') |
            Q(reference_id__icontains='RELEASE') |
            Q(reference_id__icontains='MOVE_OUT') |
            Q(reference_id__icontains='MOVE_IN') |
            Q(reference_id__icontains='RELOCAT') |
            Q(reference_id__icontains='EXC_FRESH') |
            Q(reference_id__icontains='ORDER') |
            Q(reference_id__icontains='SALE') |
            Q(reference_id__icontains='DISPATCH') |
            Q(reference_id__icontains='FULFILL')
        )

        for m in adj_movements:
            qty = m.quantity or Decimal('0.000')
            if qty == Decimal('0.000'):
                continue
            inv = m.inventory
            pp = Decimal('0.00')
            if inv and inv.batch and inv.batch.purchase_price:
                pp = Decimal(str(inv.batch.purchase_price))
            elif inv and inv.product_id:
                p_id = inv.product_id
                target_p_id = getattr(inv.product, 'parent_product_id', None) or p_id
                pp = batch_price_map.get(target_p_id, Decimal('0.00'))
                if pp > Decimal('0.00') and target_p_id != p_id:
                    ratio, _ = get_product_weight_ratio(inv.product)
                    pp = (pp * ratio).quantize(Decimal('0.01'))

            cost = abs(qty) * pp
            total_adjusted_units_abs += abs(qty)
            m_type = (m.movement_type or '').upper()
            ref = (m.reference_id or '').upper()

            if qty < 0:
                total_adjustment_loss_cost += cost
                if 'DAMAGE' in m_type or 'DAMAGE' in ref or 'EXPIRE' in ref or 'SHORT_PICK' in ref:
                    damage_loss_cost += cost
                elif 'CYCLE_COUNT' in ref or 'COUNT' in ref:
                    cycle_count_loss_cost += cost
                else:
                    manual_reduction_loss_cost += cost
            else:
                total_adjustment_gain_cost += cost

        total_adjustment_loss_val = float(total_adjustment_loss_cost)
        net_adjusted_revenue = round(float(total_revenue) - total_adjustment_loss_val, 2)

        # Multi-Tier Physical Inventory Asset Valuation
        # Tier 1: Store-Owned Stock (Mandi & Wholesaler self-purchased, 100% store capital asset)
        # Tier 2: Company Distributor Stock (Credit invoice delivered, store liability asset)
        # Tier 3: Consignment Partner Stock (Held in custody, vendor owned, commission only - NOT a store capital asset)
        store_owned_asset_val = Decimal('0.00')
        distributor_asset_val = Decimal('0.00')
        consignment_asset_val = Decimal('0.00')

        store_owned_units = Decimal('0.00')
        distributor_units = Decimal('0.00')
        consignment_units = Decimal('0.00')

        active_inventories = inventory_q.filter(on_hand__gt=0).select_related('product', 'batch', 'vendor')
        for inv in active_inventories:
            pp = Decimal('0.00')
            if inv.batch and inv.batch.purchase_price:
                pp = Decimal(str(inv.batch.purchase_price))
            elif inv.product_id:
                target_p_id = getattr(inv.product, 'parent_product_id', None) or inv.product_id
                pp = batch_price_map.get(target_p_id, Decimal('0.00'))
                if pp > Decimal('0.00') and target_p_id != inv.product_id:
                    ratio, _ = get_product_weight_ratio(inv.product)
                    pp = (pp * ratio).quantize(Decimal('0.01'))
            
            qty = inv.on_hand or Decimal('0')
            val = qty * pp

            v_type = getattr(inv.vendor, 'vendor_type', None)
            if v_type == 'CONSIGNMENT_PARTNER':
                consignment_asset_val += val
                consignment_units += qty
            elif v_type == 'COMPANY_DISTRIBUTOR':
                distributor_asset_val += val
                distributor_units += qty
            else:
                store_owned_asset_val += val
                store_owned_units += qty

        # Net working capital equity = Store Owned + Distributor Stock
        net_store_working_capital = store_owned_asset_val + distributor_asset_val
        total_physical_floor_val = net_store_working_capital + consignment_asset_val

        total_store_asset_val = float(net_store_working_capital.quantize(Decimal('0.01')))

        store_asset_breakdown = {
            'net_working_capital': total_store_asset_val,
            'store_owned_value': float(store_owned_asset_val.quantize(Decimal('0.01'))),
            'distributor_value': float(distributor_asset_val.quantize(Decimal('0.01'))),
            'consignment_value': float(consignment_asset_val.quantize(Decimal('0.01'))),
            'total_floor_value': float(total_physical_floor_val.quantize(Decimal('0.01'))),
            'store_owned_units': float(store_owned_units),
            'distributor_units': float(distributor_units),
            'consignment_units': float(consignment_units),
            'total_floor_units': float(store_owned_units + distributor_units + consignment_units),
        }

        # Recent physical adjustments pool (top 50 purely physical adjustments, excluding customer sales/pickings)
        recent_movements = adj_movements.order_by('-timestamp')[:50]
        recent_movements_data = AdminStockMovementSerializer(
            recent_movements, many=True, context={'request': request}
        ).data

        stock_operations = {
            'total_movements': total_movements_count,
            'cycle_counts': cycle_count_qs.count(),
            'damage_expired_count': damage_expired_qs.count(),
            'damage_expired_qty': float(damage_expired_qs.aggregate(total=Sum(Abs('quantity')))['total'] or 0),
            'manual_adjustments': adjust_qs.count(),
            'inbound_count': inbound_mov_qs.count(),
            'inbound_qty': float(inbound_mov_qs.aggregate(total=Sum(Abs('quantity')))['total'] or 0),
            'picking_count': picking_mov_qs.count(),
            'picking_qty': float(picking_mov_qs.aggregate(total=Sum(Abs('quantity')))['total'] or 0),
            'total_units_on_hand': total_units_on_hand,
            'total_units_reserved': total_units_reserved,
            'total_units_available': total_units_available,
            'live_quarantined_qty': total_units_quarantined,
            'live_quarantined_skus': live_quarantined_skus,
            'total_adjustment_loss_cost': total_adjustment_loss_val,
            'total_store_asset_value': total_store_asset_val,
            'store_asset_breakdown': store_asset_breakdown,
            'net_adjusted_revenue': net_adjusted_revenue,
            'damage_loss_cost': float(damage_loss_cost),
            'cycle_count_loss_cost': float(cycle_count_loss_cost),
            'manual_reduction_loss_cost': float(manual_reduction_loss_cost),
            'total_adjustment_gain_cost': float(total_adjustment_gain_cost),
            'total_adjusted_units': float(total_adjusted_units_abs),
            'recent_movements': recent_movements_data,
        }

        # Inbound Transportation / Freight Expense Aggregation
        from core.models import (
            InboundTransportExpense,
            StoreExpense,
            ExpenseCategory,
            MonthlyAccountReconciliation
        )
        transport_q = InboundTransportExpense.objects.all()
        if store_id:
            transport_q = transport_q.filter(store_id=store_id)
        if start_date:
            transport_q = transport_q.filter(trip_date__gte=start_date.date())
        if end_date:
            transport_q = transport_q.filter(trip_date__lte=end_date.date())

        transport_agg = transport_q.aggregate(
            total_amount=Sum('amount'),
            total_trips=Count('id')
        )
        total_transport_cost = float(transport_agg['total_amount'] or 0)
        total_transport_trips = int(transport_agg['total_trips'] or 0)
        avg_transport_cost = round(total_transport_cost / total_transport_trips, 2) if total_transport_trips > 0 else 0.0

        # General Operating Expenses (OpEx: Room Rent, Electricity, Delivery Fleet/Vehicles, Staff, Packaging, etc.)
        opex_q = StoreExpense.objects.all()
        if store_id:
            opex_q = opex_q.filter(Q(store_id=store_id) | Q(store__isnull=True))
        elif request.user.store and getattr(request.user, 'role', '') not in ['ADMIN', 'CEO'] and not request.user.is_superuser:
            opex_q = opex_q.filter(Q(store=request.user.store) | Q(store__isnull=True))

        if time_filter == 'month':
            current_billing_period = local_now.strftime('%Y-%m')
            opex_q = opex_q.filter(
                Q(billing_period=current_billing_period) |
                Q(expense_date__gte=start_date.date(), expense_date__lte=end_date.date())
            )
        else:
            if start_date:
                opex_q = opex_q.filter(expense_date__gte=start_date.date())
            if end_date:
                opex_q = opex_q.filter(expense_date__lte=end_date.date())

        opex_agg = opex_q.aggregate(
            total_amount=Sum('amount'),
            paid_amount=Sum('paid_amount'),
            total_count=Count('id')
        )
        total_opex = float(opex_agg['total_amount'] or 0.0)
        total_opex_paid = float(opex_agg['paid_amount'] or 0.0)
        total_opex_pending = max(0.0, round(total_opex - total_opex_paid, 2))

        # Categorized OpEx Breakdown (Rent, Electricity, Fleet, etc.)
        opex_breakdown = list(opex_q.values(
            'category__code', 'category__name', 'category__icon_name', 'category__color_code'
        ).annotate(
            total=Sum('amount'),
            count=Count('id')
        ).order_by('-total'))

        # Standard Multi-tier Accounting:
        # Tier 1: Normal Gross Profit = store_own_profit + vendor_commission_earned
        # Tier 2: Total Operating Overhead = total_opex + total_transport_cost
        # Tier 3: Real Net Operating Profit = Gross Profit - OpEx - Transport - Discrepancy/Damage Loss
        total_operating_overhead = round(total_opex + total_transport_cost, 2)
        real_net_profit = round(float(gross_profit) - total_operating_overhead - float(damage_loss_cost), 2)
        real_net_margin = round((real_net_profit / float(total_revenue) * 100), 2) if total_revenue > 0 else 0.0

        # Keep net_operating_profit for backwards compatibility
        net_operating_profit = real_net_profit
        net_operating_margin = real_net_margin

        # --- NEW EXECUTIVE TELEMETRY (All-in-One Dashboard) ---
        # 1. Previous-period comparison deltas (for hero KPI trend pills)
        prev_revenue = 0.0
        prev_orders_count = 0
        comp_label = 'vs previous period'
        if not is_all_time and start_date and end_date:
            span = (end_date - start_date)
            if time_filter == 'today':
                prev_end = start_date - timedelta(microseconds=1)
                prev_start = (start_date - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                comp_label = 'vs yesterday'
            elif time_filter == 'week':
                prev_end = start_date - timedelta(microseconds=1)
                prev_start = start_date - timedelta(days=7)
                comp_label = 'vs prior 7 days'
            elif time_filter == 'month':
                prev_end = start_date - timedelta(microseconds=1)
                prev_start = start_date - timedelta(days=30)
                comp_label = 'vs prior 30 days'
            else:
                prev_end = start_date - timedelta(microseconds=1)
                prev_start = prev_end - span
                comp_label = 'vs prior period'
            prev_q = Order.objects.filter(created_at__gte=prev_start, created_at__lte=prev_end)
            if store_id:
                prev_q = prev_q.filter(store_id=store_id)
            if scoped_channel in ('OFFLINE', 'ONLINE'):
                prev_q = prev_q.filter(order_type=scoped_channel)
            prev_orders_count = prev_q.count()
            prev_revenue = float(prev_q.filter(status='DELIVERED').aggregate(t=Sum('total_amount'))['t'] or 0)

        def _pct_delta(curr, prev):
            curr_f = float(curr or 0)
            prev_f = float(prev or 0)
            if prev_f <= 0:
                return 100.0 if curr_f > 0 else 0.0
            return round(((curr_f - prev_f) / prev_f) * 100, 1)

        delivered_count = delivered_orders.count()
        avg_order_value = round(float(total_revenue) / delivered_count, 2) if delivered_count > 0 else 0.0
        prev_delivered_count = 0
        if not is_all_time and start_date and end_date:
            prev_delivered_count = prev_q.filter(status='DELIVERED').count()
        prev_aov = round(prev_revenue / prev_delivered_count, 2) if prev_delivered_count > 0 else 0.0

        comparison = {
            'label': comp_label,
            'prev_revenue': round(prev_revenue, 2),
            'prev_orders': prev_orders_count,
            'prev_aov': prev_aov,
            'revenue_delta_pct': _pct_delta(total_revenue, prev_revenue) if not is_all_time else None,
            'orders_delta_pct': _pct_delta(total_orders, prev_orders_count) if not is_all_time else None,
            'aov_delta_pct': _pct_delta(avg_order_value, prev_aov) if not is_all_time else None,
        }

        # 2. Channel Breakdown (POS Walk-in vs Online Delivery)
        ch_rows = {
            r['order_type']: r
            for r in delivered_orders.values('order_type').annotate(
                orders=Count('id'),
                revenue=Sum('total_amount'),
            )
        }
        pos_rev = float((ch_rows.get('OFFLINE') or {}).get('revenue') or 0)
        pos_cnt = int((ch_rows.get('OFFLINE') or {}).get('orders') or 0)
        onl_rev = float((ch_rows.get('ONLINE') or {}).get('revenue') or 0)
        onl_cnt = int((ch_rows.get('ONLINE') or {}).get('orders') or 0)
        tot_rev_f = float(total_revenue or 0)
        channel_breakdown = {
            'pos': {
                'orders': pos_cnt,
                'revenue': round(pos_rev, 2),
                'aov': round(pos_rev / pos_cnt, 2) if pos_cnt > 0 else 0.0,
                'share_pct': round((pos_rev / tot_rev_f) * 100, 1) if tot_rev_f > 0 else 0.0,
            },
            'online': {
                'orders': onl_cnt,
                'revenue': round(onl_rev, 2),
                'aov': round(onl_rev / onl_cnt, 2) if onl_cnt > 0 else 0.0,
                'share_pct': round((onl_rev / tot_rev_f) * 100, 1) if tot_rev_f > 0 else 0.0,
            },
        }

        # 3. Payment Method Breakdown (all 11 canonical codes)
        pm_totals = {}
        pm_counts = {}
        split_order_ids = set()
        for row in (
            OrderPayment.objects.filter(order__in=delivered_orders)
            .values('payment_method')
            .annotate(amt=Sum('amount'), cnt=Count('order_id', distinct=True))
        ):
            code = str(row['payment_method'] or 'CASH').upper()
            pm_totals[code] = pm_totals.get(code, 0.0) + float(row['amt'] or 0)
            pm_counts[code] = pm_counts.get(code, 0) + int(row['cnt'] or 0)
        split_order_ids.update(
            OrderPayment.objects.filter(order__in=delivered_orders).values_list('order_id', flat=True).distinct()
        )
        fallback_pm_orders = delivered_orders.exclude(id__in=split_order_ids) if split_order_ids else delivered_orders
        for row in (
            fallback_pm_orders.values('payment_method')
            .annotate(amt=Sum('total_amount'), cnt=Count('id'))
        ):
            code = str(row['payment_method'] or 'CASH').upper()
            pm_totals[code] = pm_totals.get(code, 0.0) + float(row['amt'] or 0)
            pm_counts[code] = pm_counts.get(code, 0) + int(row['cnt'] or 0)
        payment_total_sum = sum(pm_totals.values())
        payment_breakdown = [
            {
                'method': k,
                'amount': round(v, 2),
                'count': pm_counts.get(k, 0),
                'share_pct': round((v / payment_total_sum) * 100, 1) if payment_total_sum > 0 else 0.0,
            }
            for k, v in sorted(pm_totals.items(), key=lambda x: x[1], reverse=True)
            if v > 0
        ]

        # 4. Live Operational Pulse (real-time, independent of date range filter)
        from orders.models import POSShift
        from inventory.models import PurchaseOrder
        from delivery.models import RiderProfile
        from warehouse.models import Store as WhStore

        live_orders_q = Order.objects.all()
        live_shifts_q = POSShift.objects.filter(status='OPEN')
        live_po_q = PurchaseOrder.objects.exclude(status__in=['COMPLETED', 'CANCELLED'])
        live_staff_q = User.objects.filter(is_active=True).exclude(role__in=['CUSTOMER', 'RIDER', 'PARTNER'])
        if store_id:
            live_orders_q = live_orders_q.filter(store_id=store_id)
            if scoped_channel in ('OFFLINE', 'ONLINE'):
                live_orders_q = live_orders_q.filter(order_type=scoped_channel)
            live_shifts_q = live_shifts_q.filter(store_id=store_id)
            live_po_q = live_po_q.filter(store_id=store_id)
            live_staff_q = live_staff_q.filter(Q(store_id=store_id) | Q(registered_stores__id=store_id)).distinct()

        today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        live_ops = {
            'pending_orders': live_orders_q.filter(status__in=['PENDING', 'PLACED', 'CONFIRMED']).count(),
            'preparing_orders': live_orders_q.filter(status__in=['PICKING', 'PACKING', 'PACKED', 'PREPARING', 'READY']).count(),
            'out_for_delivery': live_orders_q.filter(status__in=['OUT_FOR_DELIVERY', 'SHIPPED']).count(),
            'cancelled_today': live_orders_q.filter(status='CANCELLED', created_at__gte=today_start).count(),
            'open_shifts': live_shifts_q.count(),
            'open_purchase_orders': live_po_q.count(),
            'active_riders': RiderProfile.objects.filter(is_online=True).count(),
            'total_active_skus': sp_q.count(),
            'total_staff_count': live_staff_q.count(),
        }

        # 5. Lean POS Catalog Health (Super Store / all-store overview)
        pos_items_summary = {'total_active': 0, 'low_stock': 0, 'expiring_15d': 0, 'out_of_stock': 0}
        try:
            from pos.models import PosItem
            pi_q = PosItem.objects.filter(is_active=True)
            if store_id:
                pi_q = pi_q.filter(store_id=store_id)
            pos_items_summary = {
                'total_active': pi_q.count(),
                'out_of_stock': pi_q.filter(stock_quantity__lte=0).count(),
                'low_stock': pi_q.filter(stock_quantity__gt=0, stock_quantity__lte=10).count(),
                'expiring_15d': pi_q.filter(expiry_date__gte=today_date, expiry_date__lte=fifteen_days).count(),
            }
        except Exception:
            pass

        # 6. Recent Orders Feed (latest 8)
        recent_orders_qs = Order.objects.select_related('store', 'user').order_by('-created_at')
        if store_id:
            recent_orders_qs = recent_orders_qs.filter(store_id=store_id)
        if scoped_channel in ('OFFLINE', 'ONLINE'):
            recent_orders_qs = recent_orders_qs.filter(order_type=scoped_channel)
        recent_orders = [
            {
                'id': o.id,
                'order_id': o.order_id or f'ED-{o.id}',
                'invoice_number': o.invoice_number or o.order_id or f'ED-{o.id}',
                'order_type': o.order_type,
                'store_name': o.store.name if o.store_id else '',
                'customer_name': o.customer_name or (o.user.name if o.user_id and o.user.name else 'Walk-in'),
                'payment_method': o.payment_method or 'CASH',
                'status': o.status,
                'total_amount': float(o.total_amount or 0),
                'created_at': o.created_at.isoformat(),
            }
            for o in recent_orders_qs[:8]
        ]

        # 7. Multi-Branch Summary (strictly tenant-scoped for All Branches / Mega Hub HQ view)
        branch_summary = []
        if not store_id:
            from core.utils.stores import resolve_user_tenant_id
            user_tid = resolve_user_tenant_id(request.user)
            stores_qs = WhStore.objects.filter(is_active=True).order_by('id')
            if user_tid is not None:
                stores_qs = stores_qs.filter(tenant_id=user_tid)

            branch_rev_map = {
                r['store_id']: (
                    float(r['rev'] or 0),
                    int(r['cnt'] or 0),
                    float(r['pos_rev'] or 0),
                    float(r['online_rev'] or 0),
                )
                for r in delivered_orders.values('store_id').annotate(
                    rev=Sum('total_amount'),
                    cnt=Count('id'),
                    pos_rev=Sum('total_amount', filter=Q(order_type='OFFLINE')),
                    online_rev=Sum('total_amount', filter=Q(order_type='ONLINE')),
                )
            }

            exp_branch_qs = StoreExpense.objects.all()
            if not is_all_time:
                if start_date:
                    exp_branch_qs = exp_branch_qs.filter(expense_date__gte=timezone.localtime(start_date).date())
                if end_date:
                    exp_branch_qs = exp_branch_qs.filter(expense_date__lte=timezone.localtime(end_date).date())
            branch_exp_map = {
                r['store_id']: float(r['exp'] or 0)
                for r in exp_branch_qs.values('store_id').annotate(exp=Sum('amount'))
            }

            inv_branch_map = {}
            for r in Inventory.objects.values('store_id').annotate(units=Sum('on_hand')):
                inv_branch_map[r['store_id']] = float(r['units'] or 0)

            sp_branch_health = {}
            for r in (
                StoreProduct.objects.filter(is_active=True)
                .annotate(
                    total_stock=Coalesce(
                        Sum('product__inventory__on_hand', filter=Q(product__inventory__store=F('store'))),
                        Value(0),
                        output_field=IntegerField(),
                    )
                )
                .values_list('store_id', 'total_stock')
            ):
                sid_k, stk_v = r
                entry = sp_branch_health.setdefault(sid_k, {'oos': 0, 'low': 0, 'skus': 0})
                entry['skus'] += 1
                if stk_v <= 0:
                    entry['oos'] += 1
                elif stk_v <= 10:
                    entry['low'] += 1

            total_all_rev = sum(v[0] for v in branch_rev_map.values())
            for st in stores_qs:
                rev_v, cnt_v, pos_rev_v, online_rev_v = branch_rev_map.get(st.id, (0.0, 0, 0.0, 0.0))
                exp_v = branch_exp_map.get(st.id, 0.0)
                health = sp_branch_health.get(st.id, {})
                share_pct = round((rev_v / total_all_rev * 100.0), 1) if total_all_rev > 0 else 0.0
                branch_summary.append({
                    'id': st.id,
                    'name': st.name,
                    'short_code': st.short_code or '',
                    'store_type': st.store_type,
                    'orders': cnt_v,
                    'revenue': round(rev_v, 2),
                    'pos_revenue': round(pos_rev_v, 2),
                    'online_revenue': round(online_rev_v, 2),
                    'expenses': round(exp_v, 2),
                    'net_after_expenses': round(rev_v - exp_v, 2),
                    'share_pct': share_pct,
                    'stock_units': round(inv_branch_map.get(st.id, 0.0), 2),
                    'active_skus': int(health.get('skus') or 0),
                    'low_stock': int(health.get('low') or 0),
                    'out_of_stock': int(health.get('oos') or 0),
                })

        return Response({
            'selected_store_id': int(store_id) if store_id else None,
            'scoped_channel': scoped_channel,
            'total_users': total_users,
            'total_orders': total_orders,
            'delivered_orders_count': delivered_count,
            'avg_order_value': avg_order_value,
            'comparison': comparison,
            'channel_breakdown': channel_breakdown,
            'payment_breakdown': payment_breakdown,
            'live_ops': live_ops,
            'pos_items_summary': pos_items_summary,
            'recent_orders': recent_orders,
            'branch_summary': branch_summary,
            'total_revenue': total_revenue,
            'realized_revenue': realized_revenue,
            'pay_later_sales': pay_later_sales,
            'total_adjustment_loss_cost': total_adjustment_loss_val,
            'total_store_asset_value': total_store_asset_val,
            'store_asset_breakdown': store_asset_breakdown,
            'net_adjusted_revenue': net_adjusted_revenue,
            'damage_loss_cost': float(damage_loss_cost),
            'cycle_count_loss_cost': float(cycle_count_loss_cost),
            'manual_reduction_loss_cost': float(manual_reduction_loss_cost),
            'total_adjusted_units': float(total_adjusted_units_abs),
            'gross_profit': gross_profit,
            'normal_profit': gross_profit,
            'gross_margin': gross_margin,
            'total_discounts_granted': total_discounts_granted,
            'loyalty_discounts_granted': loyalty_discounts_granted,
            'pos_custom_discounts_granted': pos_custom_discounts_granted,
            'online_coupon_discounts_granted': online_coupon_discounts_granted,
            'discounted_orders_count': discounted_orders_count,
            'loyalty_redemptions_count': loyalty_redemptions_count,
            'total_transport_cost': total_transport_cost,
            'total_transport_trips': total_transport_trips,
            'avg_transport_cost': avg_transport_cost,
            # Operating Expenses & Real Net Operating Profit
            'total_opex': total_opex,
            'total_opex_paid': total_opex_paid,
            'total_opex_pending': total_opex_pending,
            'total_operating_overhead': total_operating_overhead,
            'opex_breakdown': opex_breakdown,
            'real_net_profit': real_net_profit,
            'real_net_margin': real_net_margin,
            'net_operating_profit': net_operating_profit,
            'net_operating_margin': net_operating_margin,
            'realized_profit': realized_profit,
            'pay_later_profit': pay_later_profit,
            'realized_margin': realized_margin,
            'pay_later_margin': pay_later_margin,
            'pay_later_stats': {
                'credit_sales': pay_later_sales,
                'credit_profit': pay_later_profit,
                'realized_sales': realized_revenue,
                'realized_profit': realized_profit,
                'realized_margin': realized_margin,
                'pay_later_margin': pay_later_margin,
                'collections_recovered': collections_recovered,
                'collections_count': collections_count,
                'total_market_due': total_market_due,
                'customers_with_due_count': customers_with_due_count,
                'total_credit_customers_count': total_credit_customers_count,
                'pay_later_orders_count': pay_later_orders_count,
            },
            # Vendor & Store Own Profit Bifurcation
            'store_own_revenue': float(store_own_revenue),
            'store_own_profit': float(store_own_profit),
            'vendor_gross_sales': float(vendor_gross_sales),
            'vendor_commission_earned': float(vendor_commission_earned),
            'vendor_payable_pending': float(vendor_payable_pending),
            'vendor_settled_amount': float(vendor_settled_amount),
            'total_items_sold': total_items_sold,
            'out_of_stock_items': out_of_stock_items,
            'low_stock_items': low_stock_items,
            'expiring_15d_items': expiring_15d_items,
            'expired_items': expired_items,
            'status_breakdown': status_breakdown,
            'trend_data': formatted_trend,
            'top_products': top_products,
            'category_performance': [c for c in category_performance if c['cat_name'] is not None],
            'time_filter': time_filter,
            'start_date': start_date.strftime('%Y-%m-%d') if start_date else None,
            'end_date': end_date.strftime('%Y-%m-%d') if end_date else None,
            'missing_cost_count': missing_cost_count,  # Number of SKUs with no cost_price data (old orders)
            'stock_operations': stock_operations,
        })
