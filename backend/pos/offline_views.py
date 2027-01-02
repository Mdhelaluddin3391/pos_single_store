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

        from pos.models import PosItemBatch
        from inventory.services import get_available_stock, get_pos_cost_map

        pos_items_list = list(pos_qs)
        extra_gtins_map: dict[int, list[str]] = {}
        pos_batches_map: dict[int, list[dict]] = {}
        today_d = timezone.localdate()
        if pos_items_list:
            pos_ids = [pi.id for pi in pos_items_list]
            try:
                from accounting.models import ProductBarcode
                for pid, code in (
                    ProductBarcode.objects.filter(
                        pos_item_id__in=pos_ids,
                        is_active=True,
                    ).values_list('pos_item_id', 'barcode')
                ):
                    if pid and code:
                        extra_gtins_map.setdefault(pid, []).append(str(code).strip())
            except Exception:
                pass
            for b in (
                PosItemBatch.objects.filter(pos_item_id__in=pos_ids, quantity__gt=0)
                .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today_d))
                .order_by('expiry_date', 'created_at')
            ):
                pos_batches_map.setdefault(b.pos_item_id, []).append({
                    'batch_id': b.id,
                    'batch_number': b.batch_number or '',
                    'mrp': float(b.mrp or 0),
                    'cost_price': float(b.purchase_cost or 0),
                    'stock': float(b.quantity or 0),
                    'expiry_date': b.expiry_date.isoformat() if b.expiry_date else None,
                })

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
                'cost_batches': pos_batches_map.get(pi.id, []),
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

        sp_list = list(
            StoreProduct.objects.filter(store_id=store.id, is_active=True)
            .select_related('product', 'product__category', 'product__brand')
            .order_by('id')
        )
        sku_products = [sp.product for sp in sp_list if sp.product and not ((sp.product.barcode or '').strip() in seen_barcodes)]
        sku_extra_gtins: dict[int, list[str]] = {}
        if sku_products:
            try:
                from accounting.models import ProductBarcode
                for pid, code in (
                    ProductBarcode.objects.filter(
                        product_id__in=[p.id for p in sku_products],
                        is_active=True,
                    ).values_list('product_id', 'barcode')
                ):
                    if pid and code:
                        sku_extra_gtins.setdefault(pid, []).append(str(code).strip())
            except Exception:
                pass
        price_lookup = {sp.product_id: float(sp.price or sp.product.mrp or 0) for sp in sp_list if sp.product}
        cost_map, sku_batches_map = get_pos_cost_map(sku_products, price_lookup, store=store, return_batches=True)

        for sp in sp_list:
            prod = sp.product
            if not prod:
                continue
            bc = (prod.barcode or '').strip()
            if bc and bc in seen_barcodes:
                continue
            avail_qty = float(get_available_stock(prod, store=store, lock=False))
            items.append({
                'id': prod.id,
                'source': 'SKU',
                'pos_item_id': None,
                'product_id': prod.id,
                'name': prod.name,
                'barcode': bc,
                'extra_gtins': sku_extra_gtins.get(prod.id, []),
                'cost_batches': sku_batches_map.get(prod.id, []),
                'sku': prod.sku or '',
                'category': prod.category_id,
                'category_name': prod.category.name if prod.category_id else '',
                'brand': prod.brand_id,
                'brand_name': prod.brand.name if prod.brand_id else '',
                'selling_price': float(sp.price or prod.mrp or 0),
                'mrp': float(prod.mrp or sp.price or 0),
                'purchase_cost': float(cost_map.get(prod.id) or sp.purchase_price or 0),
                'stock_quantity': avail_qty,
                'unit': getattr(prod, 'unit', None) or 'pcs',
                'is_loose_item': bool(getattr(prod, 'is_loose_item', False)),
                'gst_rate': float(getattr(prod, 'gst_rate', 0) or 0),
                'hsn_code': getattr(prod, 'hsn_code', '') or '',
                'search_keywords': getattr(prod, 'search_keywords', '') or '',
                'updated_at': None,
            })

        deactivated_ids = []
        if since_dt:
            deactivated_ids = list(
                PosItem.objects.filter(store_id=store.id, is_active=False, updated_at__gte=since_dt)
                .values_list('id', flat=True)
            )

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
            'deactivated_ids': deactivated_ids,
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
                    handling_fee = max(Decimal('0.00'), _dec(raw_bill.get('handling_fee')))
                    tax_amount = max(Decimal('0.00'), _dec(raw_bill.get('tax')))
                    payment_method = str(raw_bill.get('payment_method') or 'CASH').upper()[:50]
                    customer_name = str(raw_bill.get('customer_name') or '').strip()[:255] or None
                    customer_phone = str(raw_bill.get('customer_phone') or '').strip()[:20] or None
                    bill_term = str(raw_bill.get('terminal_code') or terminal_code).strip()[:40]
                    counter_name = str(raw_bill.get('counter_name') or raw_bill.get('terminal_name') or bill_term or 'Counter 1').strip()[:50]

                    from orders.models import POSShift, PosCustomer, PayLaterLedger
                    from inventory.models import StockMovement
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
                    inv_no = str(raw_bill.get('local_invoice_number') or raw_bill.get('invoice_number') or '').strip()[:50] or None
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
                        handling_fee=handling_fee,
                        discount_amount=discount_amount,
                        tax=tax_amount,
                        address_text=f"Offline POS ({counter_name}) — {store.name}",
                        delivered_at=parse_datetime(str(raw_bill.get('created_at') or '')) or timezone.now(),
                    )

                    from django.db.models import F as DbF
                    from pos.models import PosItemBatch

                    # Deterministic lock ordering to prevent deadlocks across concurrent counter syncs
                    sorted_items = sorted(
                        [x for x in raw_items if isinstance(x, dict)],
                        key=lambda x: (int(x.get('pos_item_id') or 0), int(x.get('product_id') or 0), str(x.get('barcode') or '')),
                    )
                    today_d = timezone.localdate()

                    for it in sorted_items:
                        qty_dec = max(Decimal('0.001'), _dec(it.get('quantity'), '1')).quantize(Decimal('0.001'))
                        unit_price = max(Decimal('0.00'), _dec(it.get('price'))).quantize(Decimal('0.01'))
                        cost = max(Decimal('0.00'), _dec(it.get('cost_price'))).quantize(Decimal('0.01'))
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

                        if cost <= Decimal('0.00') and pos_item and pos_item.purchase_cost:
                            cost = Decimal(str(pos_item.purchase_cost)).quantize(Decimal('0.01'))

                        raw_name = str(it.get('product_name') or it.get('name') or (pos_item.name if pos_item else (prod.name if prod else 'Offline Item')))
                        name = raw_name[:200]
                        OrderItem.objects.create(
                            order=order,
                            pos_item=pos_item,
                            product=prod,
                            product_name=name,
                            price=unit_price,
                            cost_price=cost,
                            quantity=qty_dec,
                            picked_quantity=qty_dec,
                        )
                        # Concurrency-safe FEFO stock deduction (clamped at 0; never blocks completed offline sales)
                        if pos_item:
                            rem = qty_dec
                            for b in (
                                PosItemBatch.objects.select_for_update()
                                .filter(pos_item=pos_item, quantity__gt=0)
                                .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today_d))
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
                            rem = qty_dec
                            for inv in (
                                Inventory.objects.select_for_update(of=('self',))
                                .filter(store=store, product=prod, on_hand__gt=0)
                                .filter(Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_d))
                                .exclude(bin__shelf__rack__zone__code__iexact='DMG')
                                .order_by(DbF('batch__expiry_date').asc(nulls_last=True), 'id')
                            ):
                                if rem <= Decimal('0.000'):
                                    break
                                take = min(Decimal(str(inv.on_hand)), rem)
                                inv.on_hand = max(Decimal('0.000'), Decimal(str(inv.on_hand)) - take)
                                inv.save(update_fields=['on_hand'])
                                StockMovement.objects.create(
                                    inventory=inv,
                                    movement_type='PICKING',
                                    quantity=-take,
                                    reference_id=f'OFFLINE_{order.invoice_number}',
                                    performed_by=request.user,
                                )
                                rem -= take

                    pay_later_amt = Decimal('0.00')
                    raw_payments = raw_bill.get('payments')
                    if isinstance(raw_payments, list) and raw_payments:
                        for pay in raw_payments:
                            p_amt = max(Decimal('0.00'), _dec(pay.get('amount'))).quantize(Decimal('0.01'))
                            if p_amt <= 0:
                                continue
                            pm_clean = str(pay.get('payment_method') or pay.get('method') or payment_method).upper().strip()[:20]
                            tx_ref = str(pay.get('transaction_id') or pay.get('reference_id') or '').strip()[:100] or None
                            OrderPayment.objects.create(
                                order=order,
                                payment_method=pm_clean,
                                amount=p_amt,
                                transaction_id=tx_ref,
                            )
                            if pm_clean == 'PAY_LATER':
                                pay_later_amt += p_amt
                    elif total_amount > 0:
                        pm_clean = payment_method[:20]
                        OrderPayment.objects.create(
                            order=order,
                            payment_method=pm_clean,
                            amount=total_amount,
                        )
                        if pm_clean == 'PAY_LATER':
                            pay_later_amt = total_amount

                    # Record Pay Later DEBIT ledger & update PosCustomer.total_due so offline credit bills are never lost!
                    if pay_later_amt > Decimal('0.00') and (customer_phone or customer_name):
                        import re as _re
                        clean_p = _re.sub(r'[\s\-\(\)\+]', '', str(customer_phone or ''))
                        cust = None
                        if clean_p:
                            cust = PosCustomer.objects.select_for_update().filter(
                                tenant_id=store.tenant_id
                            ).filter(Q(phone=customer_phone) | Q(phone=clean_p)).first()
                        if not cust and customer_name:
                            cust = PosCustomer.objects.select_for_update().filter(
                                tenant_id=store.tenant_id, name__iexact=customer_name
                            ).first()
                        if not cust:
                            cust = PosCustomer.objects.create(
                                tenant=store.tenant,
                                phone=clean_p or f"PL{int(timezone.now().timestamp()) % 10000000000:010d}",
                                name=customer_name or f"Customer {(clean_p or '0000')[-4:]}",
                                total_due=Decimal('0.00'),
                            )
                        cust.total_due = (Decimal(str(cust.total_due or 0)) + pay_later_amt).quantize(Decimal('0.01'))
                        cust.save(update_fields=['total_due', 'updated_at'])
                        PayLaterLedger.objects.create(
                            customer=cust,
                            order=order,
                            amount=pay_later_amt,
                            type='DEBIT',
                            description=f'Offline POS Bill - {order.invoice_number}',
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
