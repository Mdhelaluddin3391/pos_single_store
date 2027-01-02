from decimal import Decimal
import logging
from zoneinfo import ZoneInfo

from django.db.models import Sum, F, Q, Count, DecimalField, Case, When, Value
from django.db.models.functions import TruncDate, Coalesce
from rest_framework import status
from rest_framework.response import Response

from core.models import StoreExpense, InboundTransportExpense
from inventory.models import Inventory
from orders.models import OrderPayment, PosCustomer, PosLoyaltyRedemption, CustomerReturnExchange

logger = logging.getLogger(__name__)

from .base import AnalyticsBaseAPIView


class AnalyticsOverviewView(AnalyticsBaseAPIView):
    """
    Executive P&L & Core Performance Metrics.
    Returns:
    - Gross Revenue, Net Realized Cash, Credit (Pay Later)
    - COGS (Cost of Goods Sold)
    - Gross Profit & Gross Margin %
    - Operating Expenses (Rent, Freight, Wages, Utilities)
    - Net Operating Profit (EBITDA)
    - Order counts, Average Order Value (AOV)
    - Daily Revenue / Profit Trendline for interactive charts
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        delivered_items = self.get_delivered_items(delivered_orders)

        total_orders = delivered_orders.count()
        gross_delivered_revenue = float(delivered_orders.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00'))
        ret_q = CustomerReturnExchange.objects.filter(action='RETURN')
        if store_id:
            ret_q = ret_q.filter(order__store_id=store_id)
        if channel == 'ONLINE':
            ret_q = ret_q.filter(order__order_type='ONLINE')
        elif channel in ('POS', 'OFFLINE'):
            ret_q = ret_q.filter(order__order_type='OFFLINE')
        if start_date:
            ret_q = ret_q.filter(created_at__gte=start_date)
        if end_date:
            ret_q = ret_q.filter(created_at__lte=end_date)
        ret_agg = ret_q.aggregate(refund_sum=Sum('refund_amount'), cnt=Count('id'))
        returns_refund_total = float(ret_agg['refund_sum'] or Decimal('0.00'))
        returns_count = int(ret_agg['cnt'] or 0)
        total_revenue = round(max(0.0, gross_delivered_revenue - returns_refund_total), 2)
        total_units_sold = round(float(delivered_items.aggregate(t=Sum('quantity'))['t'] or Decimal('0')), 3)
        aov = round((total_revenue / total_orders), 2) if total_orders > 0 else 0.0

        # Carry Bag & Discount Breakdown (Loyalty Milestones + POS Custom F2 + Online Coupons)
        carry_bag_revenue = float(delivered_orders.aggregate(t=Sum('handling_fee'))['t'] or Decimal('0.00'))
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
        gross_sales_before_discounts = round(total_revenue + total_discounts_granted, 2)
        discount_rate_pct = round((total_discounts_granted / gross_sales_before_discounts * 100), 2) if gross_sales_before_discounts > 0 else 0.0

        # Split items into Store Own Inventory (including Distributor/Wholesaler stock) vs Consignment Partner
        consignment_q = Q(vendor__vendor_type='CONSIGNMENT_PARTNER')
        store_items = delivered_items.filter(Q(vendor__isnull=True) | ~consignment_q)
        vendor_items = delivered_items.filter(consignment_q)

        # 1. Store Own Inventory Economics
        store_own_revenue = float(store_items.aggregate(
            t=Sum(F('quantity') * F('price'), output_field=DecimalField())
        )['t'] or Decimal('0.00'))

        store_cogs = float(store_items.aggregate(
            t=Sum(F('quantity') * F('cost_price'), output_field=DecimalField())
        )['t'] or Decimal('0.00'))
        store_own_profit_before_discounts = store_own_revenue - store_cogs
        store_own_profit = store_own_profit_before_discounts - total_discounts_granted

        # 2. Vendor Consignment Economics
        vendor_gross_sales = float(vendor_items.aggregate(
            t=Sum(F('quantity') * F('price'), output_field=DecimalField())
        )['t'] or Decimal('0.00'))

        vendor_commission_earned = float(vendor_items.aggregate(
            t=Sum('commission_amount')
        )['t'] or Decimal('0.00'))

        vendor_payout_total = float(vendor_items.aggregate(
            t=Sum('vendor_payout')
        )['t'] or Decimal('0.00'))

        vendor_payout_pending = float(vendor_items.filter(is_vendor_settled=False).aggregate(
            t=Sum('vendor_payout')
        )['t'] or Decimal('0.00'))

        vendor_payout_settled = float(vendor_items.filter(is_vendor_settled=True).aggregate(
            t=Sum('vendor_payout')
        )['t'] or Decimal('0.00'))

        # Total Gross Profit = Store Own Margin (net of discounts & returns) + Vendor Platform Commission + Carry Bag Fee
        gross_profit_before_discounts = store_own_profit_before_discounts + vendor_commission_earned + carry_bag_revenue
        gross_profit = round(store_own_profit + vendor_commission_earned + carry_bag_revenue - returns_refund_total, 2)
        gross_margin_pct = round((gross_profit / total_revenue * 100), 2) if total_revenue > 0 else 0.0

        # Operating Expenses (Store OpEx + Inbound Freight) matching accounting expense_date / trip_date
        expenses_q = StoreExpense.objects.filter(payment_status='PAID')
        transport_q = InboundTransportExpense.objects.all()

        if store_id:
            expenses_q = expenses_q.filter(store_id=store_id)
            transport_q = transport_q.filter(store_id=store_id)
        if start_date:
            s_d = start_date.date() if hasattr(start_date, 'date') else start_date
            expenses_q = expenses_q.filter(expense_date__gte=s_d)
            transport_q = transport_q.filter(trip_date__gte=s_d)
        if end_date:
            e_d = end_date.date() if hasattr(end_date, 'date') else end_date
            expenses_q = expenses_q.filter(expense_date__lte=e_d)
            transport_q = transport_q.filter(trip_date__lte=e_d)

        if channel in ('ONLINE', 'POS'):
            from core.accounting_services.passbook import expense_channel_weight
            total_store_opex = float(
                sum(
                    Decimal(str(exp.amount or 0)) * expense_channel_weight(exp, channel)
                    for exp in expenses_q
                )
            )
            total_transport_freight = 0.0
        else:
            total_store_opex = float(expenses_q.aggregate(t=Sum('amount'))['t'] or Decimal('0.00'))
            total_transport_freight = float(transport_q.aggregate(t=Sum('amount'))['t'] or Decimal('0.00'))
        total_operating_expenses = total_store_opex + total_transport_freight

        # Net Operating Profit (EBITDA)
        net_operating_profit = gross_profit - total_operating_expenses
        net_margin_pct = round((net_operating_profit / total_revenue * 100), 2) if total_revenue > 0 else 0.0

        # Payment Methods Bifurcation
        pay_methods = (
            OrderPayment.objects.filter(order__in=delivered_orders)
            .values('payment_method')
            .annotate(total=Sum('amount'), count=Count('id'))
        )
        payment_breakdown = {}
        for pm in pay_methods:
            method_key = pm['payment_method'] or 'OTHER'
            payment_breakdown[method_key] = {
                'amount': float(pm['total'] or 0.0),
                'count': pm['count']
            }

        # Daily Trendline Data for interactive charts (IST timezone boundaries)
        daily_trends = (
            delivered_orders.annotate(day=TruncDate('created_at', tzinfo=ZoneInfo('Asia/Kolkata')))
            .values('day')
            .annotate(
                revenue=Sum('total_amount'),
                orders_count=Count('id'),
                discount=Sum('discount_amount'),
                loyalty_discount=Sum('loyalty_discount_amount'),
                custom_discount=Sum(
                    Case(
                        When(order_type='OFFLINE', then=F('discount_amount') - F('loyalty_discount_amount')),
                        default=Value(Decimal('0.00')),
                        output_field=DecimalField(),
                    )
                ),
                coupon_discount=Sum(
                    Case(
                        When(order_type='ONLINE', then='discount_amount'),
                        default=Value(Decimal('0.00')),
                        output_field=DecimalField(),
                    )
                ),
            )
            .order_by('day')
        )
        timeline = []
        for d in daily_trends:
            timeline.append({
                'date': d['day'].strftime('%Y-%m-%d') if d['day'] else '',
                'label': d['day'].strftime('%d %b') if d['day'] else '',
                'revenue': float(d['revenue'] or 0.0),
                'orders': d['orders_count'],
                'discount': float(d['discount'] or 0.0),
                'loyalty_discount': float(d['loyalty_discount'] or 0.0),
                'custom_discount': max(0.0, float(d['custom_discount'] or 0.0)),
                'coupon_discount': max(0.0, float(d['coupon_discount'] or 0.0)),
            })

        return Response({
            'success': True,
            'filter': time_filter,
            'start_date': start_date.isoformat() if start_date else None,
            'end_date': end_date.isoformat() if end_date else None,
            'store_id': store_id,
            'overview': {
                'total_orders': total_orders,
                'total_revenue': total_revenue,
                'gross_delivered_revenue': gross_delivered_revenue,
                'returns_refund_total': returns_refund_total,
                'returns_count': returns_count,
                'gross_sales_before_discounts': gross_sales_before_discounts,
                'aov': aov,
                'total_units_sold': total_units_sold,
                'cogs': store_cogs,
                'gross_profit': gross_profit,
                'gross_profit_before_discounts': gross_profit_before_discounts,
                'gross_margin_pct': gross_margin_pct,
                'operating_expenses': total_operating_expenses,
                'store_opex': total_store_opex,
                'transport_freight': total_transport_freight,
                'net_operating_profit': net_operating_profit,
                'net_margin_pct': net_margin_pct,
                'carry_bag_revenue': carry_bag_revenue,
                'total_discounts_granted': total_discounts_granted,
                'loyalty_discounts_granted': loyalty_discounts_granted,
                'pos_custom_discounts_granted': pos_custom_discounts_granted,
                'online_coupon_discounts_granted': online_coupon_discounts_granted,
                'discounted_orders_count': discounted_orders_count,
                'discount_rate_pct': discount_rate_pct,
            },
            'inventory_split': {
                'store_own_revenue': store_own_revenue,
                'store_cogs': store_cogs,
                'store_own_profit_before_discounts': store_own_profit_before_discounts,
                'store_own_profit': store_own_profit,
                'vendor_gross_sales': vendor_gross_sales,
                'vendor_commission_earned': vendor_commission_earned,
                'vendor_payout_total': vendor_payout_total,
                'vendor_payout_pending': vendor_payout_pending,
                'vendor_payout_settled': vendor_payout_settled,
            },
            'payment_breakdown': payment_breakdown,
            'timeline': timeline,
        }, status=status.HTTP_200_OK)


class AnalyticsBrandsView(AnalyticsBaseAPIView):
    """
    Brand Performance & Unit Economics.
    Returns:
    - Brand name, Total revenue, Units sold
    - COGS, Gross Profit, Gross Margin %
    - SKU count in catalog, Market Share % of total sales
    - Top selling SKU per brand
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        delivered_items = self.get_delivered_items(delivered_orders)

        total_sales_sum = float(delivered_orders.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00'))

        # Aggregate by brand across both catalog Products and lean PosItems
        brand_rows = delivered_items.values(
            'product_id',
            'product__brand__id',
            'product__brand__name',
            'pos_item_id',
            'pos_item__brand__id',
            'pos_item__brand__name',
            'vendor__vendor_type',
            'commission_amount',
            'quantity',
            'price',
            'cost_price',
        )
        brand_acc = {}
        for row in brand_rows:
            pid = row['product_id']
            pos_id = row['pos_item_id']
            b_id = row['product__brand__id'] if pid else row['pos_item__brand__id']
            b_name = (row['product__brand__name'] if pid else row['pos_item__brand__name']) or 'Unbranded / Local'
            key = (b_id, b_name)
            entry = brand_acc.setdefault(key, {
                'brand_id': b_id,
                'brand_name': b_name,
                'revenue': 0.0,
                'cogs': 0.0,
                'profit': 0.0,
                'units': 0.0,
                'skus': set(),
            })
            qty = float(row['quantity'] or 0.0)
            line_rev = qty * float(row['price'] or 0.0)
            if row.get('vendor__vendor_type') == 'CONSIGNMENT_PARTNER':
                comm = float(row.get('commission_amount') or 0.0)
                line_cogs = max(0.0, line_rev - comm)
                line_prof = comm
            else:
                line_cogs = qty * float(row['cost_price'] or 0.0)
                line_prof = line_rev - line_cogs
            entry['revenue'] += line_rev
            entry['cogs'] += line_cogs
            entry['profit'] += line_prof
            entry['units'] += qty
            if pid is not None:
                entry['skus'].add(('p', pid))
            elif pos_id is not None:
                entry['skus'].add(('pos', pos_id))

        brands_list = []
        for entry in sorted(brand_acc.values(), key=lambda x: x['revenue'], reverse=True):
            rev = round(entry['revenue'], 2)
            cogs = round(entry['cogs'], 2)
            units = round(entry['units'], 3)
            profit = round(entry['profit'], 2)
            margin_pct = round((profit / rev * 100), 2) if rev > 0 else 0.0
            market_share_pct = round((rev / total_sales_sum * 100), 2) if total_sales_sum > 0 else 0.0

            brands_list.append({
                'brand_id': entry['brand_id'],
                'brand_name': entry['brand_name'],
                'revenue': rev,
                'cogs': cogs,
                'gross_profit': profit,
                'gross_margin_pct': margin_pct,
                'units_sold': units,
                'skus_count': len(entry['skus']),
                'market_share_pct': market_share_pct,
            })

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'total_brands': len(brands_list),
            'brands': brands_list,
        }, status=status.HTTP_200_OK)


class AnalyticsCategoriesView(AnalyticsBaseAPIView):
    """
    Category & Subcategory Margin Contribution.
    Returns:
    - Category name, Revenue, Units sold
    - COGS, Gross Profit, Gross Margin %
    - Category Sales Share %
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        delivered_items = self.get_delivered_items(delivered_orders)

        total_sales_sum = float(delivered_orders.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00'))

        cat_rows = delivered_items.values(
            'product_id',
            'product__category__id',
            'product__category__name',
            'pos_item_id',
            'pos_item__category__id',
            'pos_item__category__name',
            'vendor__vendor_type',
            'commission_amount',
            'quantity',
            'price',
            'cost_price',
        )
        cat_acc = {}
        for row in cat_rows:
            pid = row['product_id']
            pos_id = row['pos_item_id']
            c_id = row['product__category__id'] if pid else row['pos_item__category__id']
            c_name = (row['product__category__name'] if pid else row['pos_item__category__name']) or ('POS Counter' if pos_id and not pid else 'General / Uncategorized')
            key = (c_id, c_name)
            entry = cat_acc.setdefault(key, {
                'category_id': c_id,
                'category_name': c_name,
                'revenue': 0.0,
                'cogs': 0.0,
                'profit': 0.0,
                'units': 0.0,
                'skus': set(),
            })
            qty = float(row['quantity'] or 0.0)
            line_rev = qty * float(row['price'] or 0.0)
            if row.get('vendor__vendor_type') == 'CONSIGNMENT_PARTNER':
                comm = float(row.get('commission_amount') or 0.0)
                line_cogs = max(0.0, line_rev - comm)
                line_prof = comm
            else:
                line_cogs = qty * float(row['cost_price'] or 0.0)
                line_prof = line_rev - line_cogs
            entry['revenue'] += line_rev
            entry['cogs'] += line_cogs
            entry['profit'] += line_prof
            entry['units'] += qty
            if pid is not None:
                entry['skus'].add(('p', pid))
            elif pos_id is not None:
                entry['skus'].add(('pos', pos_id))

        categories_list = []
        for entry in sorted(cat_acc.values(), key=lambda x: x['revenue'], reverse=True):
            rev = round(entry['revenue'], 2)
            cogs = round(entry['cogs'], 2)
            units = round(entry['units'], 3)
            profit = round(entry['profit'], 2)
            margin_pct = round((profit / rev * 100), 2) if rev > 0 else 0.0
            share_pct = round((rev / total_sales_sum * 100), 2) if total_sales_sum > 0 else 0.0

            categories_list.append({
                'category_id': entry['category_id'],
                'category_name': entry['category_name'],
                'revenue': rev,
                'cogs': cogs,
                'gross_profit': profit,
                'gross_margin_pct': margin_pct,
                'units_sold': units,
                'skus_count': len(entry['skus']),
                'share_pct': share_pct,
            })

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'total_categories': len(categories_list),
            'categories': categories_list,
        }, status=status.HTTP_200_OK)


class AnalyticsSKUsView(AnalyticsBaseAPIView):
    """
    SKU Profitability, Sales Velocity & Inventory Aging.
    Returns:
    - Product name, SKU, Barcode, Category, Brand
    - Units sold, Gross Revenue, COGS, Unit Profit, Total Profit
    - Margin %
    - Current On-Hand Stock
    - Days of Inventory Remaining (DOI)
    - Velocity Class: FAST_MOVER / NORMAL / SLOW_MOVER / DEAD_STOCK
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        search_query = request.query_params.get('search', '').strip().lower()
        sort_by = request.query_params.get('sort_by', 'profit') # 'profit', 'revenue', 'units', 'velocity', 'stock'
        try:
            limit = max(1, min(1000, int(request.query_params.get('limit', 100))))
        except (ValueError, TypeError):
            limit = 100

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id)
        delivered_items = self.get_delivered_items(delivered_orders)

        # Days in chosen period for velocity calculation
        if start_date and end_date:
            days_count = max(1, (end_date.date() - start_date.date()).days + 1)
        else:
            days_count = 1

        sku_agg = (
            delivered_items.values(
                'product_id',
                'product__name',
                'product__barcode',
                'product__sku',
                'product__category__name',
                'product__brand__name',
                'product__mrp',
                'pos_item_id',
                'pos_item__name',
                'pos_item__barcode',
                'pos_item__category__name',
                'pos_item__brand__name',
                'pos_item__mrp',
                'pos_item__stock_quantity',
            )
            .annotate(
                total_units=Sum('quantity'),
                total_revenue=Sum(F('quantity') * F('price'), output_field=DecimalField()),
                total_cogs=Sum(F('quantity') * F('cost_price'), output_field=DecimalField()),
            )
        )

        # Fetch current stock mapping for these products
        prod_ids = [s['product_id'] for s in sku_agg if s['product_id']]
        inv_qs = Inventory.objects.filter(product_id__in=prod_ids)
        if store_id:
            inv_qs = inv_qs.filter(store_id=store_id)
        
        stock_map = {
            row['product_id']: float(row['stock'] or 0.0)
            for row in inv_qs.values('product_id').annotate(stock=Sum('on_hand'))
        }

        sku_list = []
        for s in sku_agg:
            pid = s['product_id']
            pos_id = s['pos_item_id']
            is_pos_only_row = (pid is None and pos_id is not None)
            p_name = (s['product__name'] if pid else s['pos_item__name']) or 'Item'
            barcode = (s['product__barcode'] if pid else s['pos_item__barcode']) or ''
            sku = (s['product__sku'] if pid else barcode) or barcode

            if search_query:
                if (search_query not in p_name.lower() and 
                    search_query not in barcode.lower() and 
                    search_query not in sku.lower()):
                    continue

            units = int(s['total_units'] or 0)
            rev = float(s['total_revenue'] or Decimal('0.00'))
            cogs = float(s['total_cogs'] or Decimal('0.00'))
            profit = rev - cogs
            margin_pct = round((profit / rev * 100), 2) if rev > 0 else 0.0
            
            curr_stock = float(s['pos_item__stock_quantity'] or 0.0) if is_pos_only_row else stock_map.get(pid, 0.0)
            daily_velocity = round(units / days_count, 2)
            
            # Days of Inventory Remaining
            if daily_velocity > 0:
                doi = round(curr_stock / daily_velocity, 1)
            else:
                doi = 999.0 if curr_stock > 0 else 0.0

            # Velocity Status
            if curr_stock <= 0:
                status_label = 'OUT_OF_STOCK'
            elif doi <= 3:
                status_label = 'CRITICAL_REORDER'
            elif doi <= 7:
                status_label = 'LOW_STOCK'
            elif daily_velocity >= 5:
                status_label = 'STAR_FAST_MOVER'
            elif daily_velocity >= 1:
                status_label = 'NORMAL'
            else:
                status_label = 'SLOW_MOVER'

            sku_list.append({
                'product_id': pid if pid is not None else f"pos_{pos_id}",
                'name': p_name,
                'barcode': barcode,
                'sku': sku,
                'category': (s['product__category__name'] if pid else s['pos_item__category__name']) or ('POS Counter' if is_pos_only_row else 'General'),
                'brand': (s['product__brand__name'] if pid else s['pos_item__brand__name']) or 'Unbranded',
                'mrp': float((s['product__mrp'] if pid else s['pos_item__mrp']) or 0.0),
                'units_sold': units,
                'revenue': rev,
                'cogs': cogs,
                'profit': profit,
                'margin_pct': margin_pct,
                'current_stock': curr_stock,
                'daily_velocity': daily_velocity,
                'doi_days': doi,
                'status': status_label,
            })

        # Sorting
        if sort_by == 'revenue':
            sku_list.sort(key=lambda x: x['revenue'], reverse=True)
        elif sort_by == 'units':
            sku_list.sort(key=lambda x: x['units_sold'], reverse=True)
        elif sort_by == 'margin':
            sku_list.sort(key=lambda x: x['margin_pct'], reverse=True)
        elif sort_by == 'velocity':
            sku_list.sort(key=lambda x: x['daily_velocity'], reverse=True)
        elif sort_by == 'stock':
            sku_list.sort(key=lambda x: x['current_stock'], reverse=True)
        else: # Default profit
            sku_list.sort(key=lambda x: x['profit'], reverse=True)

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'total_skus': len(sku_list),
            'skus': sku_list[:limit],
        }, status=status.HTTP_200_OK)


class AnalyticsDiscountsView(AnalyticsBaseAPIView):
    """
    Comprehensive Discounts & Customer Loyalty Intelligence.
    Breaks down every rupee of discount granted across POS Loyalty Milestones,
    POS Custom (F2) overrides, and Online Promo Coupons, alongside milestone redemptions
    and top loyalty customers.
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        total_orders = delivered_orders.count()
        gross_delivered_revenue = float(delivered_orders.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00'))
        ret_q = CustomerReturnExchange.objects.filter(action='RETURN')
        if store_id:
            ret_q = ret_q.filter(order__store_id=store_id)
        if channel == 'ONLINE':
            ret_q = ret_q.filter(order__order_type='ONLINE')
        elif channel in ('POS', 'OFFLINE'):
            ret_q = ret_q.filter(order__order_type='OFFLINE')
        if start_date:
            ret_q = ret_q.filter(created_at__gte=start_date)
        if end_date:
            ret_q = ret_q.filter(created_at__lte=end_date)
        ret_agg = ret_q.aggregate(refund_sum=Sum('refund_amount'), cnt=Count('id'))
        returns_refund_total = float(ret_agg['refund_sum'] or Decimal('0.00'))
        returns_count = int(ret_agg['cnt'] or 0)
        total_revenue = round(max(0.0, gross_delivered_revenue - returns_refund_total), 2)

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
            loyalty_cnt=Count('id', filter=Q(loyalty_discount_amount__gt=Decimal('0.00'))),
            custom_cnt=Count(
                'id',
                filter=Q(order_type='OFFLINE', discount_amount__gt=F('loyalty_discount_amount')),
            ),
            coupon_cnt=Count('id', filter=Q(order_type='ONLINE', discount_amount__gt=Decimal('0.00'))),
            free_gifts_cost=Sum('gift_cost_total', filter=Q(gift_campaign__isnull=False)),
            free_gifts_cnt=Count('id', filter=Q(gift_campaign__isnull=False)),
        )
        total_discounts = float(disc_agg['total_disc'] or Decimal('0.00'))
        loyalty_discounts = float(disc_agg['loyalty_disc'] or Decimal('0.00'))
        pos_custom_discounts = max(0.0, float(disc_agg['pos_custom_disc'] or Decimal('0.00')))
        online_coupon_discounts = max(0.0, float(disc_agg['online_coupon_disc'] or Decimal('0.00')))
        discounted_orders_count = int(disc_agg['discounted_cnt'] or 0)
        gross_sales_before_discounts = round(total_revenue + total_discounts, 2)
        discount_rate_pct = round((total_discounts / gross_sales_before_discounts * 100), 2) if gross_sales_before_discounts > 0 else 0.0
        avg_discount = round(total_discounts / discounted_orders_count, 2) if discounted_orders_count > 0 else 0.0

        # Redemptions within period/store (POS-only; zeroed when viewing ONLINE channel)
        redemp_qs = PosLoyaltyRedemption.objects.select_related('customer', 'order', 'milestone')
        if channel == 'ONLINE':
            redemp_qs = redemp_qs.none()
        if store_id:
            redemp_qs = redemp_qs.filter(order__store_id=store_id)
        if start_date:
            redemp_qs = redemp_qs.filter(created_at__gte=start_date)
        if end_date:
            redemp_qs = redemp_qs.filter(created_at__lte=end_date)

        applied_redemptions = redemp_qs.filter(status='APPLIED')
        reversed_redemptions = redemp_qs.filter(status='REVERSED')

        milestone_rows = (
            applied_redemptions.values('milestone_threshold', 'milestone__name')
            .annotate(
                redemptions_count=Count('id'),
                total_discount=Sum('discount_applied'),
            )
            .order_by('milestone_threshold')
        )
        milestone_breakdown = []
        for mr in milestone_rows:
            cnt = int(mr['redemptions_count'] or 0)
            tot_d = float(mr['total_discount'] or 0.0)
            milestone_breakdown.append({
                'threshold': float(mr['milestone_threshold'] or 0.0),
                'name': mr['milestone__name'] or f"₹{float(mr['milestone_threshold'] or 0):,.0f} Milestone",
                'redemptions_count': cnt,
                'total_discount': tot_d,
                'avg_discount': round(tot_d / cnt, 2) if cnt > 0 else 0.0,
            })

        # Daily discount trend
        daily_rows = (
            delivered_orders.annotate(day=TruncDate('created_at'))
            .values('day')
            .annotate(
                revenue=Sum('total_amount'),
                total_discount=Sum('discount_amount'),
                loyalty_discount=Sum('loyalty_discount_amount'),
                custom_discount=Sum(
                    Case(
                        When(order_type='OFFLINE', then=F('discount_amount') - F('loyalty_discount_amount')),
                        default=Value(Decimal('0.00')),
                        output_field=DecimalField(),
                    )
                ),
                coupon_discount=Sum(
                    Case(
                        When(order_type='ONLINE', then='discount_amount'),
                        default=Value(Decimal('0.00')),
                        output_field=DecimalField(),
                    )
                ),
                orders_count=Count('id'),
            )
            .order_by('day')
        )
        timeline = [
            {
                'date': r['day'].strftime('%Y-%m-%d') if r['day'] else '',
                'label': r['day'].strftime('%d %b') if r['day'] else '',
                'revenue': float(r['revenue'] or 0.0),
                'total_discount': float(r['total_discount'] or 0.0),
                'loyalty_discount': float(r['loyalty_discount'] or 0.0),
                'custom_discount': max(0.0, float(r['custom_discount'] or 0.0)),
                'coupon_discount': max(0.0, float(r['coupon_discount'] or 0.0)),
                'orders': int(r['orders_count'] or 0),
            }
            for r in daily_rows
        ]

        # Top loyalty customers (all-time lifetime standing, store-scoped when applicable)
        cust_qs = PosCustomer.objects.filter(
            Q(lifetime_eligible_spend__gt=Decimal('0.00')) | Q(loyalty_redemptions__isnull=False)
        ).distinct()
        if store_id:
            cust_qs = cust_qs.filter(
                Q(loyalty_redemptions__order__store_id=store_id) | Q(ledger__order__store_id=store_id)
            ).distinct()
        cust_qs = cust_qs.annotate(
            applied_redemptions_count=Count('loyalty_redemptions', filter=Q(loyalty_redemptions__status='APPLIED'))
        ).order_by('-lifetime_eligible_spend', '-lifetime_eligible_profit')[:25]

        top_loyalty_customers = [
            {
                'id': c.id,
                'name': c.name,
                'phone': c.phone,
                'lifetime_eligible_spend': float(c.lifetime_eligible_spend or 0.0),
                'lifetime_eligible_profit': float(c.lifetime_eligible_profit or 0.0),
                'last_milestone_claimed': float(c.last_milestone_claimed or 0.0),
                'total_due': float(c.total_due or 0.0),
                'redemptions_count': int(getattr(c, 'applied_redemptions_count', 0) or 0),
            }
            for c in cust_qs
        ]

        recent_redemptions = [
            {
                'id': r.id,
                'order_id': r.order.id,
                'order_code': r.order.order_id,
                'invoice_number': r.order.invoice_number,
                'customer_name': r.customer.name,
                'customer_phone': r.customer.phone,
                'milestone_name': r.milestone.name if r.milestone else f"₹{float(r.milestone_threshold):,.0f} Milestone",
                'milestone_threshold': float(r.milestone_threshold or 0.0),
                'discount_applied': float(r.discount_applied or 0.0),
                'profit_floor_pct_snapshot': float(r.profit_floor_pct_snapshot or 0.0),
                'lifetime_spend_snapshot': float(r.lifetime_spend_snapshot or 0.0),
                'lifetime_profit_kept_snapshot': float(r.lifetime_profit_kept_snapshot or 0.0),
                'status': r.status,
                'created_at': r.created_at.isoformat() if r.created_at else None,
            }
            for r in redemp_qs.order_by('-created_at')[:100]
        ]

        discounted_orders_qs = (
            delivered_orders.filter(discount_amount__gt=Decimal('0.00'))
            .select_related('cashier', 'coupon', 'loyalty_milestone', 'pos_discount_tier')
            .order_by('-created_at')[:100]
        )
        recent_discounted_orders = []
        for o in discounted_orders_qs:
            l_amt = float(getattr(o, 'loyalty_discount_amount', 0) or 0.0)
            d_amt = float(o.discount_amount or 0.0)
            if o.order_type == 'ONLINE':
                channel = f"Coupon ({o.coupon.code})" if o.coupon else 'Online Coupon'
            elif l_amt > 0 and (d_amt - l_amt) > 0.01:
                channel = 'Loyalty + POS Custom'
            elif l_amt > 0:
                channel = o.loyalty_milestone.name if o.loyalty_milestone else 'POS Loyalty Milestone'
            elif o.pos_discount_tier:
                channel = o.pos_discount_tier.name
            else:
                channel = 'POS Custom (F2)'

            recent_discounted_orders.append({
                'id': o.id,
                'order_id': o.order_id,
                'invoice_number': o.invoice_number,
                'order_type': o.order_type,
                'customer_name': o.customer_name or (o.user.name if o.user else 'Walk-in'),
                'customer_phone': o.customer_phone or (o.user.phone if o.user else ''),
                'cashier_name': o.cashier.name if o.cashier else None,
                'total_amount': float(o.total_amount or 0.0),
                'discount_amount': d_amt,
                'loyalty_discount_amount': l_amt,
                'channel': channel,
                'created_at': o.created_at.isoformat() if o.created_at else None,
            })

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'summary': {
                'total_discounts_granted': total_discounts,
                'loyalty_discounts_granted': loyalty_discounts,
                'pos_custom_discounts_granted': pos_custom_discounts,
                'online_coupon_discounts_granted': online_coupon_discounts,
                'discounted_orders_count': discounted_orders_count,
                'loyalty_orders_count': int(disc_agg['loyalty_cnt'] or 0),
                'custom_orders_count': int(disc_agg['custom_cnt'] or 0),
                'coupon_orders_count': int(disc_agg['coupon_cnt'] or 0),
                'total_orders': total_orders,
                'total_revenue': total_revenue,
                'gross_delivered_revenue': gross_delivered_revenue,
                'returns_refund_total': returns_refund_total,
                'returns_count': returns_count,
                'gross_sales_before_discounts': gross_sales_before_discounts,
                'discount_rate_pct': discount_rate_pct,
                'avg_discount_per_order': avg_discount,
                'loyalty_redemptions_applied': applied_redemptions.count(),
                'loyalty_redemptions_reversed': reversed_redemptions.count(),
                'free_gifts_orders_count': int(disc_agg.get('free_gifts_cnt') or 0),
                'free_gifts_cost': float(disc_agg.get('free_gifts_cost') or Decimal('0.00')),
            },
            'timeline': timeline,
            'milestone_breakdown': milestone_breakdown,
            'top_loyalty_customers': top_loyalty_customers,
            'recent_redemptions': recent_redemptions,
            'recent_discounted_orders': recent_discounted_orders,
        }, status=status.HTTP_200_OK)
