from datetime import datetime
from decimal import Decimal, InvalidOperation
import uuid

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.models import Product, StoreProduct
from core.permissions import IsStaffOrAdmin
from core.utils.audit import record_audit_log
from core.utils.stores import resolve_authorized_store_id
from inventory.models import Inventory
from orders.models import Order, OrderItem, OrderPayment
from pos.models import PosItem
from warehouse.models import Store


def _dec(val, default='0.00'):
    try:
        if val in (None, ''):
            return Decimal(default)
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


class PosOfflineCatalogView(APIView):
    """
    Lightweight snapshot of POS items & store products for Desktop POS local SQLite caching.
    Supports optional ?since=<ISO8601> for incremental delta sync.
    """
    permission_classes = [IsStaffOrAdmin]

    def get(self, request):
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=False)
        if err:
            return err
        store = Store.objects.filter(id=store_id, is_active=True).first()
        if not store:
            return Response({'error': 'Active store not found.'}, status=status.HTTP_404_NOT_FOUND)

        since_raw = (request.query_params.get('since') or '').strip()
        since_dt = parse_datetime(since_raw) if since_raw else None

        pos_qs = (
            PosItem.objects.filter(store_id=store.id, is_active=True)
            .select_related('category', 'brand')
            .order_by('id')
        )
        if since_dt:
            pos_qs = pos_qs.filter(updated_at__gte=since_dt)

        pos_items_list = list(pos_qs)
        extra_gtins_map: dict[int, list[str]] = {}
        if pos_items_list:
            try:
                from accounting.models import ProductBarcode
                for pid, code in (
                    ProductBarcode.objects.filter(
                        pos_item_id__in=[pi.id for pi in pos_items_list],
                        is_active=True,
                    ).values_list('pos_item_id', 'barcode')
                ):
                    if pid and code:
                        extra_gtins_map.setdefault(pid, []).append(str(code).strip())
            except Exception:
                pass

        items = []
        seen_barcodes = set()
        for pi in pos_items_list:
            bc = (pi.barcode or '').strip()
            if bc:
                seen_barcodes.add(bc)
            items.append({
                'id': pi.id,
                'source': 'POS_ITEM',
                'pos_item_id': pi.id,
                'product_id': pi.linked_online_product_id,
                'name': pi.name,
                'barcode': bc,
                'extra_gtins': extra_gtins_map.get(pi.id, []),
                'sku': (pi.sku or bc),
                'category': pi.category_id,
                'category_name': pi.category.name if pi.category_id else '',
                'brand': pi.brand_id,
                'brand_name': pi.brand.name if pi.brand_id else '',
                'selling_price': float(pi.selling_price or 0),
                'mrp': float(pi.mrp or pi.selling_price or 0),
                'purchase_cost': float(pi.purchase_cost or 0),
                'stock_quantity': float(pi.stock_quantity or 0),
                'unit': pi.unit or 'pcs',
                'is_loose_item': bool(pi.is_loose_item),
                'is_returnable': bool(getattr(pi, 'is_returnable', True)),
                'return_window_days': int(getattr(pi, 'return_window_days', 7) or 0),
                'gst_rate': float(pi.gst_rate or 0),
                'hsn_code': pi.hsn_code or '',
                'search_keywords': pi.search_keywords or '',
                'updated_at': pi.updated_at.isoformat() if pi.updated_at else None,
            })

        sp_qs = (
            StoreProduct.objects.filter(store_id=store.id, is_active=True)
            .select_related('product')
            .order_by('id')
        )
        for sp in sp_qs:
            prod = sp.product
            if not prod:
                continue
            bc = (prod.barcode or '').strip()
            if bc and bc in seen_barcodes:
                continue
            items.append({
                'source': 'SKU',
                'pos_item_id': None,
                'product_id': prod.id,
                'name': prod.name,
                'barcode': bc,
                'sku': prod.sku or '',
                'selling_price': float(sp.price or prod.mrp or 0),
                'mrp': float(prod.mrp or sp.price or 0),
                'purchase_cost': float(sp.purchase_price or 0),
                'stock_quantity': 0.0,
                'unit': getattr(prod, 'unit', None) or 'pcs',
                'is_loose_item': False,
                'gst_rate': float(getattr(prod, 'gst_rate', 0) or 0),
                'hsn_code': getattr(prod, 'hsn_code', '') or '',
                'search_keywords': getattr(prod, 'search_keywords', '') or '',
                'updated_at': None,
            })

        return Response({
            'store': {
                'id': store.id,
                'name': store.name,
                'short_code': store.short_code or '',
                'store_type': store.store_type,
                'pos_display_name': store.pos_display_name or store.name,
                'gstin': store.gstin or '',
                'upi_id': store.upi_id or '',
            },
            'count': len(items),
            'synced_at': timezone.now().isoformat(),
            'items': items,
        })


class PosOfflineSyncView(APIView):
    """
    Batch idempotent offline bill sync endpoint for Desktop POS.
    Keyed strictly by (tenant, client_bill_id) so network retries never duplicate bills.
    """
    permission_classes = [IsStaffOrAdmin]

    def post(self, request):
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=False)
        if err:
            return err
        store = Store.objects.select_related('tenant').filter(id=store_id, is_active=True).first()
        if not store:
            return Response({'error': 'Active store not found.'}, status=status.HTTP_404_NOT_FOUND)
        if store.store_type not in ('SUPER_STORE', 'RETAIL_STORE'):
            return Response(
                {'error': 'Offline POS billing sync is only enabled for Walk-in Super Stores.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        terminal_code = str(request.data.get('terminal_code') or 'POS1').strip()[:40]
        bills = request.data.get('bills')
        if not isinstance(bills, list) or not bills:
            return Response({'error': 'bills must be a non-empty list.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(bills) > 200:
            return Response({'error': 'Maximum 200 bills per sync batch.'}, status=status.HTTP_400_BAD_REQUEST)

        results = []
        synced_count = 0
        dup_count = 0
        error_count = 0

        for raw_bill in bills:
            if not isinstance(raw_bill, dict):
                error_count += 1
                results.append({'client_bill_id': None, 'status': 'ERROR', 'error': 'Invalid bill object.'})
                continue

            client_bill_id = str(raw_bill.get('client_bill_id') or '').strip()[:80]
            if not client_bill_id:
                error_count += 1
                results.append({'client_bill_id': None, 'status': 'ERROR', 'error': 'client_bill_id is required.'})
                continue

            # Idempotency check (tenant + client_bill_id)
            existing = Order.objects.filter(tenant_id=store.tenant_id, client_bill_id=client_bill_id).first()
            if existing:
                dup_count += 1
                results.append({
                    'client_bill_id': client_bill_id,
                    'status': 'DUPLICATE_SKIPPED',
                    'order_id': existing.order_id,
                    'invoice_number': existing.invoice_number,
                })
                continue

            raw_items = raw_bill.get('items')
            if not isinstance(raw_items, list) or not raw_items:
                error_count += 1
                results.append({'client_bill_id': client_bill_id, 'status': 'ERROR', 'error': 'Bill has no items.'})
                continue

            try:
                with transaction.atomic():
                    total_amount = max(Decimal('0.00'), _dec(raw_bill.get('total_amount')))
                    discount_amount = max(Decimal('0.00'), _dec(raw_bill.get('discount_amount')))
                    tax_amount = max(Decimal('0.00'), _dec(raw_bill.get('tax')))
                    payment_method = str(raw_bill.get('payment_method') or 'CASH').upper()[:50]
                    customer_name = str(raw_bill.get('customer_name') or '').strip()[:255] or None
                    customer_phone = str(raw_bill.get('customer_phone') or '').strip()[:20] or None
                    bill_term = str(raw_bill.get('terminal_code') or terminal_code).strip()[:40]
                    counter_name = str(raw_bill.get('counter_name') or raw_bill.get('terminal_name') or bill_term or 'Counter 1').strip()[:50]

                    from orders.models import POSShift
                    active_shift = (
                        POSShift.objects.filter(store=store, status='OPEN', counter_name__iexact=counter_name)
                        .order_by('-opening_time')
                        .first()
                    )
                    if active_shift is None:
                        active_shift = (
                            POSShift.objects.filter(store=store, status='OPEN', cashier=request.user)
                            .order_by('-opening_time')
                            .first()
                        )

                    order_id = f"ED-OFF-{uuid.uuid4().hex[:6].upper()}"
                    inv_no = str(raw_bill.get('local_invoice_number') or '').strip()[:50] or None
                    if not inv_no or Order.objects.filter(tenant_id=store.tenant_id, invoice_number=inv_no).exists():
                        inv_no = store.generate_next_invoice_number(channel='POS')

                    order = Order.objects.create(
                        tenant=store.tenant,
                        store=store,
                        cashier=request.user,
                        counter_name=counter_name,
                        pos_shift=active_shift,
                        order_type='OFFLINE',
                        status='DELIVERED',
                        order_id=order_id,
                        invoice_number=inv_no,
                        client_bill_id=client_bill_id,
                        terminal_code=bill_term,
                        synced_from_offline=True,
                        customer_name=customer_name,
                        customer_phone=customer_phone,
                        payment_method=payment_method,
                        total_amount=total_amount,
                        discount_amount=discount_amount,
                        tax=tax_amount,
                        address_text=f"Offline POS ({counter_name}) — {store.name}",
                        delivered_at=parse_datetime(str(raw_bill.get('created_at') or '')) or timezone.now(),
                    )

                    from django.db.models import F as DbF
                    from pos.models import PosItemBatch

                    for it in raw_items:
                        qty_dec = max(Decimal('0.001'), _dec(it.get('quantity'), '1'))
                        # OrderItem.quantity is integer; for fractional loose weights (<1), store qty=1 with line total in price
                        is_fractional = (qty_dec != qty_dec.to_integral_value())
                        qty_int = 1 if is_fractional else max(1, int(qty_dec))
                        unit_price = max(Decimal('0.00'), _dec(it.get('price')))
                        stored_price = (unit_price * qty_dec).quantize(Decimal('0.01')) if is_fractional else unit_price
                        cost = max(Decimal('0.00'), _dec(it.get('cost_price')))
                        pos_item = None
                        prod = None
                        if it.get('pos_item_id'):
                            pos_item = PosItem.objects.select_for_update().filter(id=it['pos_item_id'], store=store).first()
                        if it.get('product_id'):
                            prod = Product.objects.filter(id=it['product_id'], tenant_id=store.tenant_id).first()
                        if not pos_item and not prod and it.get('barcode'):
                            bc = str(it['barcode']).strip()
                            pos_item = PosItem.objects.select_for_update().filter(barcode=bc, store=store).first()
                            if not pos_item:
                                prod = Product.objects.filter(barcode=bc, tenant_id=store.tenant_id).first()

                        raw_name = str(it.get('product_name') or it.get('name') or (pos_item.name if pos_item else (prod.name if prod else 'Offline Item')))
                        if is_fractional and f"({qty_dec.normalize()}" not in raw_name:
                            unit_lbl = (pos_item.unit if pos_item else str(it.get('unit') or 'kg'))
                            raw_name = f"{raw_name} ({qty_dec.normalize()} {unit_lbl})"
                        name = raw_name[:200]
                        OrderItem.objects.create(
                            order=order,
                            pos_item=pos_item,
                            product=prod,
                            product_name=name,
                            price=stored_price,
                            cost_price=cost,
                            quantity=qty_int,
                            picked_quantity=qty_int,
                        )
                        # Concurrency-safe stock & FEFO batch deduction (clamped at 0; never blocks completed offline sales)
                        if pos_item:
                            rem = qty_dec
                            for b in (
                                PosItemBatch.objects.select_for_update()
                                .filter(pos_item=pos_item, quantity__gt=0)
                                .order_by(DbF('expiry_date').asc(nulls_last=True), 'created_at')
                            ):
                                if rem <= Decimal('0.000'):
                                    break
                                take = min(b.quantity, rem)
                                b.quantity = max(Decimal('0.000'), b.quantity - take)
                                b.save(update_fields=['quantity'])
                                rem -= take
                            new_qty = max(Decimal('0.000'), Decimal(str(pos_item.stock_quantity or 0)) - qty_dec)
                            pos_item.stock_quantity = new_qty
                            pos_item.save(update_fields=['stock_quantity', 'updated_at'])
                        elif prod:
                            inv = Inventory.objects.select_for_update().filter(store=store, product=prod, on_hand__gt=0).order_by('id').first()
                            if inv:
                                inv.on_hand = max(Decimal('0.000'), Decimal(str(inv.on_hand)) - qty_dec)
                                inv.save(update_fields=['on_hand'])

                    raw_payments = raw_bill.get('payments')
                    if isinstance(raw_payments, list) and raw_payments:
                        for pay in raw_payments:
                            p_amt = max(Decimal('0.00'), _dec(pay.get('amount')))
                            if p_amt <= 0:
                                continue
                            OrderPayment.objects.create(
                                order=order,
                                payment_method=str(pay.get('payment_method') or payment_method).upper()[:30],
                                amount=p_amt,
                                reference_id=str(pay.get('reference_id') or '')[:100] or None,
                            )
                    elif total_amount > 0:
                        OrderPayment.objects.create(
                            order=order,
                            payment_method=payment_method[:30],
                            amount=total_amount,
                        )

                    synced_count += 1
                    results.append({
                        'client_bill_id': client_bill_id,
                        'status': 'SYNCED',
                        'order_id': order.order_id,
                        'invoice_number': order.invoice_number,
                    })
            except Exception as exc:
                error_count += 1
                results.append({'client_bill_id': client_bill_id, 'status': 'ERROR', 'error': str(exc)})

        if synced_count > 0:
            record_audit_log(
                action='ORDER_UPDATE',
                summary=f'Synced {synced_count} offline POS bill(s) from {terminal_code} ({dup_count} duplicate skipped, {error_count} error)',
                request=request,
                store=store,
                target_model='Order',
                target_id=terminal_code,
                changes={'synced': synced_count, 'duplicates': dup_count, 'errors': error_count},
            )

        return Response({
            'terminal_code': terminal_code,
            'synced_count': synced_count,
            'duplicate_count': dup_count,
            'error_count': error_count,
            'results': results,
        }, status=status.HTTP_200_OK)
