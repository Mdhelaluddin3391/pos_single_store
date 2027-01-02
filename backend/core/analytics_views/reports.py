from datetime import timedelta
from decimal import Decimal
from django.db.models import Sum, Count, F, Q, Max, Min, Value, DecimalField, Case, When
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
        from orders.gst_utils import compute_order_gst_breakdown
        try:
            reg_limit = max(1, min(5000, int(request.query_params.get('limit', 500))))
        except (ValueError, TypeError):
            reg_limit = 500

        slab_map = {}
        exempt_sales = Decimal('0.00')
        total_taxable = Decimal('0.00')
        total_gst = Decimal('0.00')
        total_cgst = Decimal('0.00')
        total_sgst = Decimal('0.00')
        total_gross = Decimal('0.00')
        tax_register = []

        orders_qs = delivered_orders.select_related('store', 'user').prefetch_related(
            'items__product', 'items__pos_item'
        ).order_by('-created_at')
        invoices_count = 0

        for o in orders_qs:
            invoices_count += 1
            bd = compute_order_gst_breakdown(o)
            o_taxable = Decimal(str(bd.get('total_taxable') or 0)).quantize(Decimal('0.01'))
            o_gst = Decimal(str(bd.get('total_gst') or 0)).quantize(Decimal('0.01'))
            o_cgst = Decimal(str(bd.get('total_cgst') or 0)).quantize(Decimal('0.01'))
            o_sgst = Decimal(str(bd.get('total_sgst') or 0)).quantize(Decimal('0.01'))
            o_gross = Decimal(str(o.total_amount or 0)).quantize(Decimal('0.01'))
            total_gross += o_gross
            total_taxable += o_taxable
            total_gst += o_gst
            total_cgst += o_cgst
            total_sgst += o_sgst

            for s in bd.get('slabs') or []:
                rate_dec = Decimal(str(s.get('gst_rate') or 0)).quantize(Decimal('0.01'))
                hsn_lbl = (s.get('hsn_code') or ('EXEMPT' if rate_dec <= 0 else 'MISC')).strip()
                s_taxable = Decimal(str(s.get('taxable_value') or 0))
                s_cgst = Decimal(str(s.get('cgst_amount') or 0))
                s_sgst = Decimal(str(s.get('sgst_amount') or 0))
                s_gst = Decimal(str(s.get('total_tax') or 0))
                s_gross = s_taxable + s_gst
                if rate_dec <= Decimal('0.00'):
                    exempt_sales += s_gross
                key = (hsn_lbl, rate_dec)
                row = slab_map.setdefault(key, {
                    'hsn_code': hsn_lbl,
                    'gst_rate': float(rate_dec),
                    'taxable_value': Decimal('0.00'),
                    'cgst_amount': Decimal('0.00'),
                    'sgst_amount': Decimal('0.00'),
                    'total_gst': Decimal('0.00'),
                    'gross_value': Decimal('0.00'),
                    'qty': Decimal('0.00'),
                })
                row['taxable_value'] += s_taxable
                row['cgst_amount'] += s_cgst
                row['sgst_amount'] += s_sgst
                row['total_gst'] += s_gst
                row['gross_value'] += s_gross
                row['qty'] += Decimal(str(s.get('qty') or 0))

            if len(tax_register) < reg_limit:
                tax_register.append({
                    'id': o.id,
                    'invoice_number': o.invoice_number or o.order_id or f'ED-{o.id}',
                    'date': o.created_at.isoformat(),
                    'channel': 'POS' if o.order_type == 'OFFLINE' else 'ONLINE',
                    'customer_name': o.customer_name or (o.user.name if o.user_id and o.user.name else 'Walk-in'),
                    'customer_phone': o.customer_phone or (o.user.phone if o.user_id else ''),
                    'payment_method': o.payment_method or 'CASH',
                    'taxable_value': float(o_taxable),
                    'tax_amount': float(o_gst),
                    'cgst_amount': float(o_cgst),
                    'sgst_amount': float(o_sgst),
                    'total_amount': float(o_gross),
                })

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

        b2cs_map = {}
        for v in slab_map.values():
            rkey = round(float(v['gst_rate']), 2)
            br = b2cs_map.setdefault(rkey, {
                'gst_rate': rkey,
                'taxable_value': Decimal('0.00'),
                'cgst_amount': Decimal('0.00'),
                'sgst_amount': Decimal('0.00'),
                'total_gst': Decimal('0.00'),
                'gross_value': Decimal('0.00'),
            })
            br['taxable_value'] += v['taxable_value']
            br['cgst_amount'] += v['cgst_amount']
            br['sgst_amount'] += v['sgst_amount']
            br['total_gst'] += v['total_gst']
            br['gross_value'] += v['gross_value']
        b2cs_slabs = [
            {
                'gst_rate': r['gst_rate'],
                'taxable_value': float(r['taxable_value']),
                'cgst_amount': float(r['cgst_amount']),
                'sgst_amount': float(r['sgst_amount']),
                'total_gst': float(r['total_gst']),
                'gross_value': float(r['gross_value']),
            }
            for r in sorted(b2cs_map.values(), key=lambda x: x['gst_rate'])
        ]

        # GSTR-1 Table 13: Document Issued Series Summary
        all_period_orders = Order.objects.all()
        if store_id:
            all_period_orders = all_period_orders.filter(store_id=store_id)
        if channel == 'ONLINE':
            all_period_orders = all_period_orders.filter(order_type='ONLINE')
        elif channel in ('POS', 'OFFLINE'):
            all_period_orders = all_period_orders.filter(order_type='OFFLINE')
        if start_date:
            all_period_orders = all_period_orders.filter(created_at__gte=start_date)
        if end_date:
            all_period_orders = all_period_orders.filter(created_at__lte=end_date)
        inv_nums = list(
            all_period_orders.order_by('created_at', 'id').values_list('invoice_number', 'order_id', 'status')
        )
        non_empty = [r[0] or r[1] for r in inv_nums if (r[0] or r[1])]
        cancelled_cnt = sum(1 for r in inv_nums if str(r[2] or '').upper() == 'CANCELLED')
        document_summary = {
            'from_invoice': non_empty[0] if non_empty else '—',
            'to_invoice': non_empty[-1] if non_empty else '—',
            'total_issued': len(inv_nums),
            'cancelled': cancelled_cnt,
            'net_issued': max(0, len(inv_nums) - cancelled_cnt),
        }

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'summary': {
                'invoices_count': invoices_count,
                'gross_sales': float(total_gross),
                'taxable_value': float(total_taxable),
                'exempt_sales': float(exempt_sales),
                'total_gst': float(total_gst),
                'cgst_total': float(total_cgst),
                'sgst_total': float(total_sgst),
            },
            'hsn_slabs': hsn_slabs,
            'b2cs_slabs': b2cs_slabs,
            'document_summary': document_summary,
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

        # Pay Later Due Aging Buckets + Complete Pay Later Statement (Opening / Granted / Recovered Cash vs UPI-Bank / Live Closing)
        from orders.models import PayLaterLedger
        from warehouse.models import Store as _StoreModel
        now = timezone.now()
        due_qs = PosCustomer.objects.filter(total_due__gt=0)
        pl_ledger_qs = PayLaterLedger.objects.select_related('customer', 'order')
        if store_id:
            st_obj = _StoreModel.objects.filter(id=store_id).only('id', 'tenant_id').first()
            if st_obj and st_obj.tenant_id:
                other_store_only_ids = (
                    PayLaterLedger.objects.filter(order__isnull=False)
                    .exclude(order__store_id=store_id)
                    .values_list('customer_id', flat=True)
                    .distinct()
                )
                this_store_ids = (
                    PayLaterLedger.objects.filter(order__store_id=store_id)
                    .values_list('customer_id', flat=True)
                    .distinct()
                )
                due_qs = due_qs.filter(tenant_id=st_obj.tenant_id).exclude(
                    Q(id__in=other_store_only_ids) & ~Q(id__in=this_store_ids)
                )
                pl_ledger_qs = pl_ledger_qs.filter(customer__tenant_id=st_obj.tenant_id).exclude(
                    Q(customer_id__in=other_store_only_ids) & ~Q(customer_id__in=this_store_ids)
                )
            else:
                due_ids = PosCustomer.objects.filter(ledger__order__store_id=store_id).values_list('id', flat=True).distinct()
                due_qs = due_qs.filter(id__in=due_ids)
                pl_ledger_qs = pl_ledger_qs.filter(customer_id__in=due_ids)

        opening_due = 0.0
        if start_date:
            op_agg = pl_ledger_qs.filter(created_at__lt=start_date).aggregate(
                deb=Sum(Case(When(type='DEBIT', then='amount'), default=Value(0), output_field=DecimalField())),
                cred=Sum(Case(When(type='CREDIT', then='amount'), default=Value(0), output_field=DecimalField())),
            )
            opening_due = max(0.0, float((op_agg['deb'] or 0) - (op_agg['cred'] or 0)))

        period_pl_qs = pl_ledger_qs
        if start_date:
            period_pl_qs = period_pl_qs.filter(created_at__gte=start_date)
        if end_date:
            period_pl_qs = period_pl_qs.filter(created_at__lte=end_date)

        new_credit_given = float(
            period_pl_qs.filter(type='DEBIT').aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        )
        recovered_total = 0.0
        recovered_cash = 0.0
        recovered_upi_bank = 0.0
        recent_collections = []
        for rec in period_pl_qs.filter(type='CREDIT').order_by('-created_at')[:300]:
            amt = float(rec.amount or 0)
            desc = str(rec.description or '')
            du = desc.upper()
            if any(tok in du for tok in ('UPI', 'CARD', 'BANK', 'NEFT', 'IMPS', 'CHEQUE', 'ONLINE', 'RAZORPAY')):
                mode = 'UPI/BANK'
                recovered_upi_bank += amt
            else:
                mode = 'CASH'
                recovered_cash += amt
            recovered_total += amt
            if len(recent_collections) < 50:
                recent_collections.append({
                    'id': rec.id,
                    'date': rec.created_at.isoformat() if rec.created_at else '',
                    'customer_name': rec.customer.name if rec.customer_id else 'Customer',
                    'phone': rec.customer.phone if rec.customer_id else '',
                    'amount': round(amt, 2),
                    'mode': mode,
                    'description': desc,
                })

        buckets = {'0_7d': 0.0, '8_30d': 0.0, '31_60d': 0.0, '60_plus': 0.0}
        bucket_counts = {'0_7d': 0, '8_30d': 0, '31_60d': 0, '60_plus': 0}
        pay_later_customers = []
        for c in due_qs.annotate(last_tx=Max('ledger__created_at')).order_by('-total_due'):
            due = float(c.total_due or 0)
            lim = float(c.credit_limit) if c.credit_limit is not None else None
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
            if len(pay_later_customers) < 150:
                pay_later_customers.append({
                    'id': c.id,
                    'name': c.name or c.phone or 'Customer',
                    'phone': c.phone or '',
                    'total_due': round(due, 2),
                    'credit_limit': round(lim, 2) if lim is not None else None,
                    'utilized_pct': round((due / lim) * 100.0, 1) if (lim and lim > 0) else None,
                    'age_days': age_days if age_days < 999 else None,
                    'last_activity': c.last_tx.isoformat() if c.last_tx else '',
                })

        closing_live_due = round(sum(buckets.values()), 2)
        denom = opening_due + new_credit_given
        collection_rate_pct = round((recovered_total / denom) * 100.0, 1) if denom > 0 else 0.0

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
                'total_due_outstanding': closing_live_due,
                'due_customers_count': sum(bucket_counts.values()),
            },
            'pay_later_summary': {
                'opening_due': round(opening_due, 2),
                'new_credit_given': round(new_credit_given, 2),
                'recovered_total': round(recovered_total, 2),
                'recovered_cash': round(recovered_cash, 2),
                'recovered_upi_bank': round(recovered_upi_bank, 2),
                'closing_live_due': closing_live_due,
                'due_customers_count': sum(bucket_counts.values()),
                'collection_rate_pct': collection_rate_pct,
            },
            'pay_later_customers': pay_later_customers,
            'recent_pay_later_collections': recent_collections,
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

        inv_q = Inventory.objects.filter(on_hand__gt=0).select_related('product', 'batch', 'vendor', 'batch__vendor', 'store')
        sp_q = StoreProduct.objects.filter(is_active=True).select_related('product')
        if store_id:
            inv_q = inv_q.filter(store_id=store_id)
            sp_q = sp_q.filter(store_id=store_id)

        total_cost_val = 0.0
        total_mrp_val = 0.0
        stock_by_product = {}
        ownership_buckets = {}

        def _add_ownership(vendor_obj, sku_key, qty_v, cost_val_v, retail_val_v):
            if vendor_obj is None:
                okey = 'STORE_DIRECT'
                otype = 'STORE_DIRECT'
                olabel = 'Store Direct (Own Stock)'
                oname = 'Store Direct (No Vendor)'
                comm_pct = 0.0
                vid = None
            elif getattr(vendor_obj, 'vendor_type', '') == 'CONSIGNMENT_PARTNER':
                okey = f'V_{vendor_obj.id}'
                otype = 'CONSIGNMENT_PARTNER'
                olabel = 'Commission Partner (Partner Stock)'
                oname = vendor_obj.name or f'Partner #{vendor_obj.id}'
                comm_pct = float(getattr(vendor_obj, 'default_commission_percentage', 0) or 0)
                vid = vendor_obj.id
            else:
                okey = f'V_{vendor_obj.id}'
                otype = 'DISTRIBUTOR_OWNED'
                olabel = 'Distributor Purchased (Store-Owned)'
                oname = vendor_obj.name or f'Distributor #{vendor_obj.id}'
                comm_pct = 0.0
                vid = vendor_obj.id

            ent = ownership_buckets.setdefault(okey, {
                'vendor_id': vid,
                'owner_name': oname,
                'owner_type': otype,
                'owner_label': olabel,
                'commission_rate_pct': round(comm_pct, 2),
                '_skus': set(),
                'units_on_shelf': 0.0,
                'cost_value': 0.0,
                'retail_value': 0.0,
                'period_sales': 0.0,
                'commission_earned': 0.0,
                'pending_payable': 0.0,
            })
            ent['_skus'].add(sku_key)
            ent['units_on_shelf'] += qty_v
            ent['cost_value'] += cost_val_v
            ent['retail_value'] += retail_val_v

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
            rval = qty * mrp
            total_cost_val += val
            total_mrp_val += rval

            v_obj = inv.vendor if inv.vendor_id else (inv.batch.vendor if (inv.batch_id and inv.batch.vendor_id) else None)
            _add_ownership(v_obj, f'P_{inv.product_id}', qty, val, rval)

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

        # Also include unlinked single-store POS Items & PosItemBatches (avoid 2x valuation & expiry double-counting)
        from pos.models import PosItem, PosItemBatch
        pos_all_q = PosItem.objects.filter(is_active=True, linked_online_product__isnull=True)
        if store_id:
            pos_all_q = pos_all_q.filter(store_id=store_id)
        total_active_pos = pos_all_q.count()
        pos_q = pos_all_q.filter(stock_quantity__gt=0)

        pb_q = PosItemBatch.objects.filter(
            quantity__gt=0,
            pos_item__is_active=True,
            pos_item__linked_online_product__isnull=True,
        ).select_related('pos_item')
        if store_id:
            pb_q = pb_q.filter(pos_item__store_id=store_id)
        batched_pos_ids = set()
        for pb in pb_q:
            batched_pos_ids.add(pb.pos_item_id)
            exp = pb.expiry_date
            if not exp:
                continue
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

        pos_stock_map = {}
        for pi in pos_q.select_related('vendor'):
            qty = float(pi.stock_quantity or 0)
            if qty <= 0:
                continue
            mrp = float(pi.mrp or pi.selling_price or 0)
            cost = float(pi.purchase_cost or 0) or round(mrp * 0.75, 2)
            val = qty * cost
            rval = qty * mrp
            total_cost_val += val
            total_mrp_val += rval
            _add_ownership(pi.vendor if pi.vendor_id else None, f'POS_{pi.id}', qty, val, rval)
            pos_stock_map[pi.id] = {
                'pos_item_id': pi.id,
                'name': pi.name,
                'sku': pi.sku or pi.barcode or '',
                'on_hand': qty,
                'stock_value': val,
            }
            # Only count parent PosItem expiry if no granular PosItemBatch rows exist for it
            exp = pi.expiry_date
            if exp and pi.id not in batched_pos_ids:
                bkey = 'expired' if exp < today else ('0_15d' if exp <= d15 else ('16_30d' if exp <= d30 else ('31_60d' if exp <= d60 else None)))
                if bkey:
                    expiry_buckets[bkey]['count'] += 1
                    expiry_buckets[bkey]['qty'] += qty
                    expiry_buckets[bkey]['value'] += val
                    expiring_items.append({
                        'product_name': pi.name,
                        'batch_number': 'POS-STOCK',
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

        low_stock_skus = (
            sum(1 for p in stock_by_product.values() if 0 < p['on_hand'] <= 10)
            + sum(1 for p in pos_stock_map.values() if 0 < p['on_hand'] <= 10)
        )
        total_active_sp = sp_q.count() + total_active_pos
        total_in_stock = len(stock_by_product) + len(pos_stock_map)
        out_of_stock_skus = max(0, total_active_sp - total_in_stock)

        # ABC / Pareto Inventory Revenue Classification (Class A = top 80%, B = next 15%, C = bottom 5%)
        rev_by_sku = {}
        for row in deliv_items_qs.values('product_name', 'quantity', 'price'):
            nm = row['product_name'] or 'Unknown'
            rev_by_sku[nm] = rev_by_sku.get(nm, 0.0) + float(row['quantity'] or 0) * float(row['price'] or 0)
        tot_abc_rev = sum(rev_by_sku.values())
        abc_classification = []
        cum = 0.0
        for nm, rval in sorted(rev_by_sku.items(), key=lambda x: -x[1])[:200]:
            pct = (rval / tot_abc_rev * 100.0) if tot_abc_rev > 0 else 0.0
            cum += pct
            cls = 'A' if cum <= 80.0 else ('B' if cum <= 95.0 else 'C')
            abc_classification.append({
                'name': nm,
                'revenue': round(rval, 2),
                'share_pct': round(pct, 2),
                'cumulative_pct': round(min(100.0, cum), 2),
                'abc_class': cls,
            })

        # Enrich ownership buckets with period sales, commission earned & live pending payables (Partner Payout + Distributor AP)
        from vendors.models import DistributorInvoice
        for row in (
            deliv_items_qs.values('vendor_id', 'vendor__name', 'vendor__vendor_type', 'vendor__default_commission_percentage')
            .annotate(
                sales=Sum(F('quantity') * F('price'), output_field=DecimalField()),
                comm=Sum('commission_amount'),
                pend=Sum(Case(When(is_vendor_settled=False, then='vendor_payout'), default=Value(0), output_field=DecimalField())),
            )
        ):
            vid = row['vendor_id']
            vtype = row.get('vendor__vendor_type') or ''
            okey = 'STORE_DIRECT' if not vid else f'V_{vid}'
            if okey not in ownership_buckets:
                ownership_buckets[okey] = {
                    'vendor_id': vid,
                    'owner_name': row.get('vendor__name') or 'Store Direct (No Vendor)',
                    'owner_type': 'STORE_DIRECT' if not vid else ('CONSIGNMENT_PARTNER' if vtype == 'CONSIGNMENT_PARTNER' else 'DISTRIBUTOR_OWNED'),
                    'owner_label': 'Store Direct (Own Stock)' if not vid else ('Commission Partner (Partner Stock)' if vtype == 'CONSIGNMENT_PARTNER' else 'Distributor Purchased (Store-Owned)'),
                    'commission_rate_pct': round(float(row.get('vendor__default_commission_percentage') or 0), 2) if vtype == 'CONSIGNMENT_PARTNER' else 0.0,
                    '_skus': set(),
                    'units_on_shelf': 0.0,
                    'cost_value': 0.0,
                    'retail_value': 0.0,
                    'period_sales': 0.0,
                    'commission_earned': 0.0,
                    'pending_payable': 0.0,
                }
            ownership_buckets[okey]['period_sales'] += float(row['sales'] or 0)
            if ownership_buckets[okey]['owner_type'] == 'CONSIGNMENT_PARTNER':
                ownership_buckets[okey]['commission_earned'] += float(row['comm'] or 0)
                ownership_buckets[okey]['pending_payable'] += float(row['pend'] or 0)

        # Add unpaid Distributor Invoice AP balances per distributor
        dist_inv_qs = DistributorInvoice.objects.exclude(status='PAID').select_related('vendor')
        if store_id:
            dist_inv_qs = dist_inv_qs.filter(store_id=store_id)
        for dinv in dist_inv_qs:
            rem = float(max(Decimal('0.00'), (dinv.total_amount or Decimal('0.00')) - (dinv.paid_amount or Decimal('0.00'))))
            if rem <= 0:
                continue
            okey = f'V_{dinv.vendor_id}'
            if okey not in ownership_buckets:
                ownership_buckets[okey] = {
                    'vendor_id': dinv.vendor_id,
                    'owner_name': dinv.vendor.name if dinv.vendor_id else f'Distributor #{dinv.vendor_id}',
                    'owner_type': 'DISTRIBUTOR_OWNED',
                    'owner_label': 'Distributor Purchased (Store-Owned)',
                    'commission_rate_pct': 0.0,
                    '_skus': set(),
                    'units_on_shelf': 0.0,
                    'cost_value': 0.0,
                    'retail_value': 0.0,
                    'period_sales': 0.0,
                    'commission_earned': 0.0,
                    'pending_payable': 0.0,
                }
            ownership_buckets[okey]['pending_payable'] += rem

        stock_ownership_by_vendor = []
        s_dir_cost = s_dir_ret = s_dir_units = 0.0
        s_dist_cost = s_dist_ret = s_dist_units = 0.0
        s_part_cost = s_part_ret = s_part_units = 0.0
        tot_comm_earned = tot_part_pend = tot_dist_pend = 0.0
        for ent in sorted(ownership_buckets.values(), key=lambda x: (-x['cost_value'], -x['period_sales'])):
            c_v = round(ent['cost_value'], 2)
            r_v = round(ent['retail_value'], 2)
            u_v = round(ent['units_on_shelf'], 2)
            sh = round((c_v / total_cost_val) * 100.0, 1) if total_cost_val > 0 else 0.0
            ot = ent['owner_type']
            if ot == 'STORE_DIRECT':
                s_dir_cost += c_v; s_dir_ret += r_v; s_dir_units += u_v
            elif ot == 'DISTRIBUTOR_OWNED':
                s_dist_cost += c_v; s_dist_ret += r_v; s_dist_units += u_v
                tot_dist_pend += ent['pending_payable']
            else:
                s_part_cost += c_v; s_part_ret += r_v; s_part_units += u_v
                tot_comm_earned += ent['commission_earned']
                tot_part_pend += ent['pending_payable']
            stock_ownership_by_vendor.append({
                'vendor_id': ent['vendor_id'],
                'owner_name': ent['owner_name'],
                'owner_type': ot,
                'owner_label': ent['owner_label'],
                'commission_rate_pct': ent['commission_rate_pct'],
                'sku_count': len(ent['_skus']),
                'units_on_shelf': u_v,
                'cost_value': c_v,
                'retail_value': r_v,
                'share_pct': sh,
                'period_sales': round(ent['period_sales'], 2),
                'commission_earned': round(ent['commission_earned'], 2),
                'pending_payable': round(ent['pending_payable'], 2),
            })

        store_owned_tot_cost = round(s_dir_cost + s_dist_cost, 2)
        store_owned_tot_ret = round(s_dir_ret + s_dist_ret, 2)
        stock_ownership_summary = {
            'store_direct_cost': round(s_dir_cost, 2),
            'store_direct_retail': round(s_dir_ret, 2),
            'store_direct_units': round(s_dir_units, 2),
            'distributor_owned_cost': round(s_dist_cost, 2),
            'distributor_owned_retail': round(s_dist_ret, 2),
            'distributor_owned_units': round(s_dist_units, 2),
            'store_owned_total_cost': store_owned_tot_cost,
            'store_owned_total_retail': store_owned_tot_ret,
            'store_owned_share_pct': round((store_owned_tot_cost / total_cost_val) * 100.0, 1) if total_cost_val > 0 else 0.0,
            'consignment_partner_cost': round(s_part_cost, 2),
            'consignment_partner_retail': round(s_part_ret, 2),
            'consignment_partner_units': round(s_part_units, 2),
            'consignment_share_pct': round((s_part_cost / total_cost_val) * 100.0, 1) if total_cost_val > 0 else 0.0,
            'grand_total_cost': round(total_cost_val, 2),
            'grand_total_retail': round(total_mrp_val, 2),
            'total_commission_earned': round(tot_comm_earned, 2),
            'total_partner_payout_pending': round(tot_part_pend, 2),
            'total_distributor_ap_pending': round(tot_dist_pend, 2),
        }

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'summary': {
                'total_cost_valuation': round(total_cost_val, 2),
                'total_mrp_valuation': round(total_mrp_val, 2),
                'potential_margin_value': round(max(0.0, total_mrp_val - total_cost_val), 2),
                'store_owned_cost_valuation': store_owned_tot_cost,
                'distributor_owned_cost_valuation': round(s_dist_cost, 2),
                'consignment_partner_cost_valuation': round(s_part_cost, 2),
                'active_skus': total_active_sp,
                'in_stock_skus': total_in_stock,
                'out_of_stock_skus': out_of_stock_skus,
                'low_stock_skus': low_stock_skus,
                'dead_stock_skus': len(dead_stock),
                'dead_stock_value': round(sum(d['tied_up_value'] for d in dead_stock), 2),
            },
            'stock_ownership_summary': stock_ownership_summary,
            'stock_ownership_by_vendor': stock_ownership_by_vendor,
            'expiry_buckets': [
                {'label': 'Expired', 'key': 'expired', 'count': expiry_buckets['expired']['count'], 'qty': round(expiry_buckets['expired']['qty'], 2), 'value': round(expiry_buckets['expired']['value'], 2)},
                {'label': '0–15 days', 'key': '0_15d', 'count': expiry_buckets['0_15d']['count'], 'qty': round(expiry_buckets['0_15d']['qty'], 2), 'value': round(expiry_buckets['0_15d']['value'], 2)},
                {'label': '16–30 days', 'key': '16_30d', 'count': expiry_buckets['16_30d']['count'], 'qty': round(expiry_buckets['16_30d']['qty'], 2), 'value': round(expiry_buckets['16_30d']['value'], 2)},
                {'label': '31–60 days', 'key': '31_60d', 'count': expiry_buckets['31_60d']['count'], 'qty': round(expiry_buckets['31_60d']['qty'], 2), 'value': round(expiry_buckets['31_60d']['value'], 2)},
            ],
            'dead_stock': dead_stock[:50],
            'expiring_items': expiring_items[:50],
            'abc_classification': abc_classification,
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

        best_hr = max(peak_hours, key=lambda x: (x['orders'], x['revenue']), default=None)
        peak_hour_label = best_hr['hour'] if (best_hr and best_hr['orders'] > 0) else '—'

        return Response({
            'success': True,
            'filter': time_filter,
            'store_id': store_id,
            'summary': {
                'peak_hour_label': peak_hour_label,
                'active_cashiers': len(cashier_performance),
                'cancelled_orders': int(cancelled_agg['cnt'] or 0),
                'cancelled_value': round(float(cancelled_agg['val'] or 0), 2),
                'returns_count': ret_count,
                'refunds_amount': round(ret_refund_total, 2),
            },
            'peak_hours': peak_hours,
            'cashier_performance': cashier_performance,
            'returns_summary': {
                'cancelled_orders': int(cancelled_agg['cnt'] or 0),
                'cancelled_value': round(float(cancelled_agg['val'] or 0), 2),
                'returns_count': ret_count,
                'refunds_amount': round(ret_refund_total, 2),
            },
        }, status=status.HTTP_200_OK)
