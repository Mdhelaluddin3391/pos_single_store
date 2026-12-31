from datetime import timedelta
from decimal import Decimal
from django.db.models import Sum, Count, F, Q, Max, Min, Value, DecimalField
from django.db.models.functions import TruncHour, Coalesce
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from catalog.models import StoreProduct
from inventory.models import Inventory
from orders.models import Order, OrderItem, POSShift, PosCustomer, CustomerReturnExchange
from .base import AnalyticsBaseAPIView


class AnalyticsGstReportView(AnalyticsBaseAPIView):
    """
    GST / Tax Filing Report (GSTR-1 Ready Summary).
    Computes exact HSN/Slab breakup (taxable, CGST, SGST, total GST),
    exempt/0% turnover, channel split, and recent tax invoice register.
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        delivered_items = (
            self.get_delivered_items(delivered_orders)
            .select_related('product', 'pos_item', 'order')
        )

        slab_map = {}
        exempt_sales = Decimal('0.00')
        total_taxable = Decimal('0.00')
        total_gst = Decimal('0.00')
        total_gross = Decimal('0.00')

        for it in delivered_items:
            qty = Decimal(str(it.quantity or 0))
            price = Decimal(str(it.price or 0))
            line_gross = (qty * price).quantize(Decimal('0.01'))
            if line_gross <= Decimal('0.00'):
                continue
            total_gross += line_gross

            # Prefer frozen sale-time HSN & GST rate snapshot on OrderItem so historical GST never drifts!
            hsn = (getattr(it, 'hsn_code', None) or '').strip()
            raw_rate = getattr(it, 'gst_rate', None)
            if raw_rate is None:
                if it.product_id:
                    raw_rate = it.product.gst_rate
                elif it.pos_item_id:
                    raw_rate = it.pos_item.gst_rate
            if not hsn:
                if it.product_id:
                    hsn = (it.product.hsn_code or '').strip()
                elif it.pos_item_id:
                    hsn = (it.pos_item.hsn_code or '').strip()
            rate = Decimal(str(raw_rate or 0))

            if rate <= Decimal('0.00'):
                exempt_sales += line_gross
                key = (hsn or 'EXEMPT', Decimal('0.00'))
                row = slab_map.setdefault(key, {
                    'hsn_code': hsn or 'EXEMPT',
                    'gst_rate': 0.0,
                    'taxable_value': Decimal('0.00'),
                    'cgst_amount': Decimal('0.00'),
                    'sgst_amount': Decimal('0.00'),
                    'total_gst': Decimal('0.00'),
                    'gross_value': Decimal('0.00'),
                    'qty': Decimal('0.00'),
                })
                row['taxable_value'] += line_gross
                row['gross_value'] += line_gross
                row['qty'] += qty
                total_taxable += line_gross
            else:
                divisor = Decimal('1.00') + (rate / Decimal('100.00'))
                taxable = (line_gross / divisor).quantize(Decimal('0.01'))
                gst_amt = (line_gross - taxable).quantize(Decimal('0.01'))
                cgst = (gst_amt / Decimal('2.00')).quantize(Decimal('0.01'))
                sgst = gst_amt - cgst

                key = (hsn or 'MISC', rate.quantize(Decimal('0.01')))
                row = slab_map.setdefault(key, {
                    'hsn_code': hsn or 'MISC',
                    'gst_rate': float(rate),
                    'taxable_value': Decimal('0.00'),
                    'cgst_amount': Decimal('0.00'),
                    'sgst_amount': Decimal('0.00'),
                    'total_gst': Decimal('0.00'),
                    'gross_value': Decimal('0.00'),
                    'qty': Decimal('0.00'),
                })
                row['taxable_value'] += taxable
                row['cgst_amount'] += cgst
                row['sgst_amount'] += sgst
                row['total_gst'] += gst_amt
                row['gross_value'] += line_gross
                row['qty'] += qty
                total_taxable += taxable
                total_gst += gst_amt

        hsn_slabs = [
            {
                'hsn_code': v['hsn_code'],
                'gst_rate': v['gst_rate'],
                'qty': float(v['qty']),
                'taxable_value': float(v['taxable_value']),
                'cgst_amount': float(v['cgst_amount']),
                'sgst_amount': float(v['sgst_amount']),
                'total_gst': float(v['total_gst']),
                'gross_value': float(v['gross_value']),
            }
            for v in sorted(slab_map.values(), key=lambda x: (-float(x['gross_value']), x['hsn_code']))
        ]

        tax_register = []
        for o in delivered_orders.select_related('store', 'user').order_by('-created_at')[:100]:
            tot = float(o.total_amount or 0)
            tx = float(o.tax or 0)
            tax_register.append({
                'id': o.id,
                'invoice_number': o.invoice_number or o.order_id or f'ED-{o.id}',
                'date': o.created_at.isoformat(),
                'channel': 'POS' if o.order_type == 'OFFLINE' else 'ONLINE',
                'customer_name': o.customer_name or (o.user.name if o.user_id and o.user.name else 'Walk-in'),
                'customer_phone': o.customer_phone or (o.user.phone if o.user_id else ''),
                'payment_method': o.payment_method or 'CASH',
                'taxable_value': round(max(0.0, tot - tx), 2),
                'tax_amount': round(tx, 2),
                'cgst_amount': round(tx / 2.0, 2),
                'sgst_amount': round(tx / 2.0, 2),
                'total_amount': round(tot, 2),
            })

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'summary': {
                'invoices_count': delivered_orders.count(),
                'gross_sales': float(total_gross),
                'taxable_value': float(total_taxable),
                'exempt_sales': float(exempt_sales),
                'total_gst': float(total_gst),
                'cgst_total': round(float(total_gst) / 2.0, 2),
                'sgst_total': round(float(total_gst) - round(float(total_gst) / 2.0, 2), 2),
            },
            'hsn_slabs': hsn_slabs,
            'invoice_register': tax_register,
        }, status=status.HTTP_200_OK)


class AnalyticsCustomersReportView(AnalyticsBaseAPIView):
    """
    Customer Retention, Top Buyers & Pay Later Due Aging Report.
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)

        buyer_map = {}
        walkin_orders = 0
        walkin_revenue = 0.0
        for o in delivered_orders.select_related('user').only(
            'id', 'user_id', 'user__name', 'user__phone',
            'customer_name', 'customer_phone', 'total_amount', 'created_at'
        ):
            phone = (o.customer_phone or (o.user.phone if o.user_id else '') or '').strip()
            name = (o.customer_name or (o.user.name if o.user_id else '') or '').strip()
            amt = float(o.total_amount or 0)
            if not phone or phone == '0000000000':
                walkin_orders += 1
                walkin_revenue += amt
                continue
            entry = buyer_map.setdefault(phone, {
                'phone': phone,
                'name': name or phone,
                'orders': 0,
                'total_spend': 0.0,
                'first_order': o.created_at,
                'last_order': o.created_at,
            })
            if name and (entry['name'] == phone or entry['name'].lower() == 'walk-in'):
                entry['name'] = name
            entry['orders'] += 1
            entry['total_spend'] += amt
            if o.created_at < entry['first_order']:
                entry['first_order'] = o.created_at
            if o.created_at > entry['last_order']:
                entry['last_order'] = o.created_at

        total_identified = len(buyer_map)
        repeat_buyers = sum(1 for b in buyer_map.values() if b['orders'] > 1)
        new_or_single = total_identified - repeat_buyers
        repeat_rate = round((repeat_buyers / total_identified) * 100, 1) if total_identified > 0 else 0.0

        top_customers = [
            {
                'phone': b['phone'],
                'name': b['name'],
                'orders': b['orders'],
                'total_spend': round(b['total_spend'], 2),
                'aov': round(b['total_spend'] / b['orders'], 2) if b['orders'] > 0 else 0.0,
                'last_order': b['last_order'].isoformat(),
            }
            for b in sorted(buyer_map.values(), key=lambda x: x['total_spend'], reverse=True)[:50]
        ]

        # Pay Later Due Aging Buckets
        now = timezone.now()
        due_qs = PosCustomer.objects.filter(total_due__gt=0)
        if store_id:
            due_ids = PosCustomer.objects.filter(ledger__order__store_id=store_id).values_list('id', flat=True).distinct()
            due_qs = due_qs.filter(id__in=due_ids)

        buckets = {'0_7d': 0.0, '8_30d': 0.0, '31_60d': 0.0, '60_plus': 0.0}
        bucket_counts = {'0_7d': 0, '8_30d': 0, '31_60d': 0, '60_plus': 0}
        for c in due_qs.annotate(last_tx=Max('ledger__created_at')):
            due = float(c.total_due or 0)
            age_days = (now - c.last_tx).days if c.last_tx else 999
            if age_days <= 7:
                k = '0_7d'
            elif age_days <= 30:
                k = '8_30d'
            elif age_days <= 60:
                k = '31_60d'
            else:
                k = '60_plus'
            buckets[k] = round(buckets[k] + due, 2)
            bucket_counts[k] += 1

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'summary': {
                'identified_buyers': total_identified,
                'repeat_buyers': repeat_buyers,
                'single_order_buyers': new_or_single,
                'repeat_rate_pct': repeat_rate,
                'walkin_orders': walkin_orders,
                'walkin_revenue': round(walkin_revenue, 2),
                'total_due_outstanding': round(sum(buckets.values()), 2),
                'due_customers_count': sum(bucket_counts.values()),
            },
            'due_aging': [
                {'bucket': '0–7 days', 'amount': buckets['0_7d'], 'count': bucket_counts['0_7d']},
                {'bucket': '8–30 days', 'amount': buckets['8_30d'], 'count': bucket_counts['8_30d']},
                {'bucket': '31–60 days', 'amount': buckets['31_60d'], 'count': bucket_counts['31_60d']},
                {'bucket': '60+ days', 'amount': buckets['60_plus'], 'count': bucket_counts['60_plus']},
            ],
            'top_customers': top_customers,
        }, status=status.HTTP_200_OK)


class AnalyticsInventoryHealthView(AnalyticsBaseAPIView):
    """
    Inventory Valuation, Expiry Buckets (Expired/15/30/60d) & Dead Stock Report.
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        today = timezone.localtime(timezone.now()).date()
        d15 = today + timedelta(days=15)
        d30 = today + timedelta(days=30)
        d60 = today + timedelta(days=60)

        inv_q = Inventory.objects.filter(on_hand__gt=0).select_related('product', 'batch', 'store')
        sp_q = StoreProduct.objects.filter(is_active=True).select_related('product')
        if store_id:
            inv_q = inv_q.filter(store_id=store_id)
            sp_q = sp_q.filter(store_id=store_id)

        total_cost_val = 0.0
        total_mrp_val = 0.0
        stock_by_product = {}
        expiry_buckets = {
            'expired': {'count': 0, 'qty': 0.0, 'value': 0.0},
            '0_15d': {'count': 0, 'qty': 0.0, 'value': 0.0},
            '16_30d': {'count': 0, 'qty': 0.0, 'value': 0.0},
            '31_60d': {'count': 0, 'qty': 0.0, 'value': 0.0},
        }
        expiring_items = []

        for inv in inv_q:
            qty = float(max(Decimal('0'), (inv.on_hand or Decimal('0')) - (inv.quarantined or Decimal('0'))))
            if qty <= 0:
                continue
            cost = float(inv.batch.purchase_price or 0) if inv.batch_id else 0.0
            mrp = float(inv.batch.mrp or 0) if inv.batch_id else float(inv.product.mrp or 0)
            if cost <= 0 and mrp > 0:
                cost = round(mrp * 0.80, 2)
            val = qty * cost
            total_cost_val += val
            total_mrp_val += qty * mrp

            p_entry = stock_by_product.setdefault(inv.product_id, {
                'product_id': inv.product_id,
                'name': inv.product.name,
                'sku': inv.product.sku or inv.product.barcode or '',
                'on_hand': 0.0,
                'stock_value': 0.0,
            })
            p_entry['on_hand'] += qty
            p_entry['stock_value'] += val

            exp = inv.batch.expiry_date if inv.batch_id else None
            if exp:
                bkey = None
                if exp < today:
                    bkey = 'expired'
                elif exp <= d15:
                    bkey = '0_15d'
                elif exp <= d30:
                    bkey = '16_30d'
                elif exp <= d60:
                    bkey = '31_60d'
                if bkey:
                    expiry_buckets[bkey]['count'] += 1
                    expiry_buckets[bkey]['qty'] += qty
                    expiry_buckets[bkey]['value'] += val
                    expiring_items.append({
                        'product_name': inv.product.name,
                        'batch_number': inv.batch.batch_number or '-',
                        'expiry_date': str(exp),
                        'bucket': bkey,
                        'qty': round(qty, 2),
                        'value': round(val, 2),
                    })

        # Also include single-store POS Items & PosItemBatches so Dead Stock & Expiry work 100% on POS-only stores!
        from pos.models import PosItem, PosItemBatch
        pos_q = PosItem.objects.filter(is_active=True, stock_quantity__gt=0)
        if store_id:
            pos_q = pos_q.filter(store_id=store_id)
        pos_stock_map = {}
        for pi in pos_q.values('id', 'name', 'sku', 'barcode', 'stock_quantity', 'purchase_cost', 'selling_price', 'mrp', 'expiry_date'):
            qty = float(pi['stock_quantity'] or 0)
            if qty <= 0:
                continue
            mrp = float(pi['mrp'] or pi['selling_price'] or 0)
            cost = float(pi['purchase_cost'] or 0) or round(mrp * 0.75, 2)
            val = qty * cost
            total_cost_val += val
            total_mrp_val += qty * mrp
            pos_stock_map[pi['id']] = {
                'pos_item_id': pi['id'],
                'name': pi['name'],
                'sku': pi['sku'] or pi['barcode'] or '',
                'on_hand': qty,
                'stock_value': val,
            }
            exp = pi.get('expiry_date')
            if exp:
                bkey = 'expired' if exp < today else ('0_15d' if exp <= d15 else ('16_30d' if exp <= d30 else ('31_60d' if exp <= d60 else None)))
                if bkey:
                    expiry_buckets[bkey]['count'] += 1
                    expiry_buckets[bkey]['qty'] += qty
                    expiry_buckets[bkey]['value'] += val
                    expiring_items.append({
                        'product_name': pi['name'],
                        'batch_number': 'POS-STOCK',
                        'expiry_date': str(exp),
                        'bucket': bkey,
                        'qty': round(qty, 2),
                        'value': round(val, 2),
                    })

        pb_q = PosItemBatch.objects.filter(quantity__gt=0, expiry_date__isnull=False).select_related('pos_item')
        if store_id:
            pb_q = pb_q.filter(pos_item__store_id=store_id)
        for pb in pb_q:
            exp = pb.expiry_date
            bkey = 'expired' if exp < today else ('0_15d' if exp <= d15 else ('16_30d' if exp <= d30 else ('31_60d' if exp <= d60 else None)))
            if bkey:
                qty = float(pb.quantity or 0)
                val = qty * float(pb.purchase_cost or pb.pos_item.purchase_cost or 0)
                expiry_buckets[bkey]['count'] += 1
                expiry_buckets[bkey]['qty'] += qty
                expiry_buckets[bkey]['value'] += val
                expiring_items.append({
                    'product_name': pb.pos_item.name,
                    'batch_number': pb.batch_number or 'BATCH',
                    'expiry_date': str(exp),
                    'bucket': bkey,
                    'qty': round(qty, 2),
                    'value': round(val, 2),
                })

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)
        deliv_items_qs = self.get_delivered_items(delivered_orders)
        sold_product_ids = set(
            deliv_items_qs.exclude(product_id__isnull=True).values_list('product_id', flat=True).distinct()
        )
        sold_pos_item_ids = set(
            deliv_items_qs.exclude(pos_item_id__isnull=True).values_list('pos_item_id', flat=True).distinct()
        )

        dead_stock = [
            {
                'product_id': p['product_id'],
                'name': p['name'],
                'sku': p['sku'],
                'on_hand': round(p['on_hand'], 2),
                'tied_up_value': round(p['stock_value'], 2),
            }
            for pid, p in stock_by_product.items()
            if pid not in sold_product_ids
        ]
        for pid, p in pos_stock_map.items():
            if pid not in sold_pos_item_ids:
                dead_stock.append({
                    'pos_item_id': pid,
                    'name': p['name'],
                    'sku': p['sku'],
                    'on_hand': round(p['on_hand'], 2),
                    'tied_up_value': round(p['stock_value'], 2),
                })
        dead_stock.sort(key=lambda x: x['tied_up_value'], reverse=True)
        expiring_items.sort(key=lambda x: x['expiry_date'])

        low_stock_skus = sum(1 for p in stock_by_product.values() if 0 < p['on_hand'] <= 10)
        total_active_sp = sp_q.count()
        out_of_stock_skus = max(0, total_active_sp - len(stock_by_product))

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'summary': {
                'total_cost_valuation': round(total_cost_val, 2),
                'total_mrp_valuation': round(total_mrp_val, 2),
                'potential_margin_value': round(max(0.0, total_mrp_val - total_cost_val), 2),
                'active_skus': total_active_sp,
                'in_stock_skus': len(stock_by_product),
                'out_of_stock_skus': out_of_stock_skus,
                'low_stock_skus': low_stock_skus,
                'dead_stock_skus': len(dead_stock),
                'dead_stock_value': round(sum(d['tied_up_value'] for d in dead_stock), 2),
            },
            'expiry_buckets': [
                {'label': 'Expired', 'key': 'expired', 'count': expiry_buckets['expired']['count'], 'qty': round(expiry_buckets['expired']['qty'], 2), 'value': round(expiry_buckets['expired']['value'], 2)},
                {'label': '0–15 days', 'key': '0_15d', 'count': expiry_buckets['0_15d']['count'], 'qty': round(expiry_buckets['0_15d']['qty'], 2), 'value': round(expiry_buckets['0_15d']['value'], 2)},
                {'label': '16–30 days', 'key': '16_30d', 'count': expiry_buckets['16_30d']['count'], 'qty': round(expiry_buckets['16_30d']['qty'], 2), 'value': round(expiry_buckets['16_30d']['value'], 2)},
                {'label': '31–60 days', 'key': '31_60d', 'count': expiry_buckets['31_60d']['count'], 'qty': round(expiry_buckets['31_60d']['qty'], 2), 'value': round(expiry_buckets['31_60d']['value'], 2)},
            ],
            'dead_stock': dead_stock[:50],
            'expiring_items': expiring_items[:50],
        }, status=status.HTTP_200_OK)


class AnalyticsOperationsView(AnalyticsBaseAPIView):
    """
    Staff/Cashier Performance, 24-Hour Peak Hours & Returns/Cancellations Report.
    """
    def get(self, request):
        start_date, end_date, time_filter = self.resolve_filter_dates(request)
        store_id = self.resolve_store_id(request)
        channel = (request.query_params.get('channel') or 'ALL').upper().strip()

        delivered_orders = self.get_delivered_orders(start_date, end_date, store_id, channel=channel)

        # 24-hour peak analysis
        hour_map = {h: {'orders': 0, 'revenue': 0.0} for h in range(24)}
        for row in (
            delivered_orders.annotate(hr=TruncHour('created_at'))
            .values('hr')
            .annotate(cnt=Count('id'), rev=Sum('total_amount'))
        ):
            if not row['hr']:
                continue
            lh = timezone.localtime(row['hr']).hour
            hour_map[lh]['orders'] += int(row['cnt'] or 0)
            hour_map[lh]['revenue'] += float(row['rev'] or 0)

        peak_hours = [
            {
                'hour': f'{h:02d}:00',
                'orders': hour_map[h]['orders'],
                'revenue': round(hour_map[h]['revenue'], 2),
            }
            for h in range(24)
        ]

        # Cashier performance
        cashier_rows = (
            delivered_orders.exclude(cashier__isnull=True)
            .values('cashier_id', 'cashier__name', 'cashier__phone')
            .annotate(
                bills=Count('id'),
                revenue=Sum('total_amount'),
                discounts=Sum('discount_amount'),
            )
            .order_by('-revenue')
        )
        shift_q = POSShift.objects.all()
        if store_id:
            shift_q = shift_q.filter(store_id=store_id)
        if start_date:
            shift_q = shift_q.filter(opening_time__gte=start_date)
        if end_date:
            shift_q = shift_q.filter(opening_time__lte=end_date)
        shift_counts = {
            r['cashier_id']: r['cnt']
            for r in shift_q.values('cashier_id').annotate(cnt=Count('id'))
        }
        cashier_performance = [
            {
                'cashier_id': r['cashier_id'],
                'name': r['cashier__name'] or r['cashier__phone'] or f"Staff #{r['cashier_id']}",
                'bills': int(r['bills'] or 0),
                'revenue': round(float(r['revenue'] or 0), 2),
                'discounts': round(float(r['discounts'] or 0), 2),
                'aov': round(float(r['revenue'] or 0) / int(r['bills'] or 1), 2),
                'shifts': int(shift_counts.get(r['cashier_id'], 0)),
            }
            for r in cashier_rows
        ]

        # Cancelled orders & Returns summary
        all_orders_q = Order.objects.all()
        ret_q = CustomerReturnExchange.objects.all()
        if store_id:
            all_orders_q = all_orders_q.filter(store_id=store_id)
            ret_q = ret_q.filter(order__store_id=store_id)
        if start_date:
            all_orders_q = all_orders_q.filter(created_at__gte=start_date)
            ret_q = ret_q.filter(created_at__gte=start_date)
        if end_date:
            all_orders_q = all_orders_q.filter(created_at__lte=end_date)
            ret_q = ret_q.filter(created_at__lte=end_date)

        cancelled_agg = all_orders_q.filter(status='CANCELLED').aggregate(
            cnt=Count('id'), val=Sum('total_amount')
        )
        ret_count = ret_q.count()
        ret_refund_total = float(ret_q.aggregate(t=Sum('refund_amount'))['t'] or 0)

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'peak_hours': peak_hours,
            'cashier_performance': cashier_performance,
            'returns_summary': {
                'cancelled_orders': int(cancelled_agg['cnt'] or 0),
                'cancelled_value': round(float(cancelled_agg['val'] or 0), 2),
                'returns_count': ret_count,
                'refunds_amount': round(ret_refund_total, 2),
            },
        }, status=status.HTTP_200_OK)
