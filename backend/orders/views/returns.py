import logging
import re
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

try:
    import razorpay
except ImportError:
    razorpay = None

from core.permissions import IsCashierOrAbove
from ..models import CustomerReturnExchange, Order, OrderItem, PayLaterLedger, PosCustomer, PosLoyaltyRedemption
from ..loyalty_service import find_loyalty_customer, sync_customer_loyalty_cache

logger = logging.getLogger(__name__)


class STORECustomerReturnLookupView(APIView):
    permission_classes = [IsCashierOrAbove]

    def get(self, request):
        query = request.query_params.get('query')
        q_clean = str(query or '').strip()
        # Strip full Digital E-Bill QR URLs (e.g. https://.../bill/BR-POS-123/ -> BR-POS-123)
        if '://' in q_clean or '/bill/' in q_clean.lower() or '/receipt/' in q_clean.lower():
            import re as _re
            m_url = _re.search(r'/(?:bill|receipt)/([^/?#]+)', q_clean, flags=_re.IGNORECASE)
            if m_url:
                q_clean = m_url.group(1).strip()
        if not q_clean:
            return Response({"error": "Query required"}, status=400)
        
        from django.db.models import Q
        order = Order.objects.filter(
            Q(invoice_number__iexact=q_clean) |
            Q(order_id__iexact=q_clean)
        ).first()
        if not order and q_clean.isdigit():
            order = Order.objects.filter(id=int(q_clean)).first()
            
        if not order:
            return Response({"error": f"Order '{q_clean}' not found"}, status=404)

        from core.utils.stores import resolve_authorized_store_id, user_can_access_store
        req_sid, err_resp = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err_resp:
            return err_resp
        if order.store_id:
            if not user_can_access_store(request.user, order.store_id):
                return Response({"error": "Order belongs to a different store."}, status=403)
            if req_sid and order.store_id != req_sid:
                return Response({"error": "Order belongs to a different store."}, status=403)
        if req_sid:
            from warehouse.models import Store as RetStore
            st_type = RetStore.objects.filter(id=req_sid).values_list('store_type', flat=True).first()
            if st_type in ('SUPER_STORE', 'RETAIL_STORE') and order.order_type != 'OFFLINE':
                return Response({"error": "Online orders cannot be returned at a walk-in POS Super Store counter."}, status=403)
            if st_type == 'DARK_STORE' and order.order_type != 'ONLINE':
                return Response({"error": "Walk-in POS bills cannot be returned at an Online Dark Store."}, status=403)
            
        if order.status not in ['DELIVERED', 'COMPLETED']:
            return Response({"error": f"Cannot return an order that is {order.status}. Only DELIVERED orders are eligible."}, status=400)
            
        now = timezone.now()
        items_data = []
        
        # Calculate proportional coupon discount (if any) against non-cancelled picked/delivered subtotal.
        order_items = list(order.items.filter(is_cancelled=False))
        subtotal = sum([
            float(i.price) * float(i.picked_quantity if i.picked_quantity is not None else i.quantity)
            for i in order_items
        ])
        coupon_factor = min(1.0, float(order.discount_amount or 0) / subtotal) if subtotal > 0 else 0
        
        from django.db.models import Sum
        for item in order_items:
            prod = item.product
            pos_it = getattr(item, 'pos_item', None)
            eff_qty = item.picked_quantity if item.picked_quantity is not None else item.quantity
            raw_window = getattr(prod, 'return_window_days', None) if prod else getattr(pos_it, 'return_window_days', None)
            window_days = raw_window if raw_window is not None else 7
            is_expired = False
            if order.created_at < (now - timedelta(days=window_days)):
                is_expired = True
                
            if getattr(item, 'is_free_gift', False):
                policy_type = 'FREE_GIFT'
            elif prod:
                policy_type = getattr(prod, 'policy_type', 'REPLACEMENT_ONLY' if item.is_exchangeable else 'NON_RETURNABLE')
            elif pos_it:
                policy_type = 'RETURN_OR_REPLACE' if getattr(pos_it, 'is_returnable', True) else 'NON_RETURNABLE'
            else:
                policy_type = 'REPLACEMENT_ONLY' if item.is_exchangeable else 'NON_RETURNABLE'

            is_returnable = False if getattr(item, 'is_free_gift', False) else (policy_type != 'NON_RETURNABLE')
            is_eligible = is_returnable and not is_expired
            
            refund_price = float(item.price) - (float(item.price) * coupon_factor)
            
            already_processed = item.customer_returns.aggregate(Sum('quantity'))['quantity__sum'] or 0
            
            item_barcode = prod.barcode if prod else (pos_it.barcode if pos_it else None)
            item_sku = (prod.sku or prod.barcode) if prod else (pos_it.barcode if pos_it else None)
            items_data.append({
                'id': item.id,
                'product_name': item.product_name,
                'sku': item_sku,
                'barcode': item_barcode,
                'parent_sku': item.product.parent_product.sku if (item.product and getattr(item.product, 'parent_product_id', None)) else None,
                'parent_barcode': item.product.parent_product.barcode if (item.product and getattr(item.product, 'parent_product_id', None)) else None,
                'quantity_purchased': eff_qty,
                'quantity_already_processed': already_processed,
                'price_paid_per_unit': round(refund_price, 2),
                'is_exchangeable': item.is_exchangeable,
                'policy_type': policy_type,
                'return_window_days': window_days,
                'is_expired': is_expired,
                'is_eligible': is_eligible and (eff_qty > already_processed)
            })
            
        return Response({
            'order_id': order.order_id,
            'invoice_number': order.invoice_number,
            'customer_phone': order.customer_phone or (order.user.phone if order.user else 'Walk-in'),
            'created_at': order.created_at,
            'items': items_data
        })


class STORECustomerReturnProcessView(APIView):
    permission_classes = [IsCashierOrAbove]

    @transaction.atomic
    def post(self, request):
        order_id = request.data.get('order_id')
        item_id = request.data.get('item_id')
        action = str(request.data.get('action') or '').strip().upper()
        condition = str(request.data.get('condition') or '').strip().upper()

        if action not in ['RETURN', 'EXCHANGE']:
            return Response({"error": "Invalid action. Must be RETURN or EXCHANGE."}, status=400)
        if condition not in ['GOOD', 'DAMAGED']:
            return Response({"error": "Invalid condition. Must be GOOD or DAMAGED."}, status=400)
        try:
            req_qty = int(request.data.get('quantity') or 1)
        except (TypeError, ValueError):
            return Response({"error": "Invalid quantity."}, status=400)
        if req_qty <= 0:
            return Response({"error": "Quantity must be positive."}, status=400)

        order_raw = str(order_id or '').strip()
        from django.db.models import Q, Sum
        order = Order.objects.select_for_update().filter(
            Q(order_id__iexact=order_raw) |
            Q(invoice_number__iexact=order_raw)
        ).first()
        if not order and order_raw.isdigit():
            order = Order.objects.select_for_update().filter(id=int(order_raw)).first()

        if not order:
            return Response({"error": "Order not found"}, status=404)

        from core.utils.stores import resolve_authorized_store_id, user_can_access_store
        req_sid, err_resp = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err_resp:
            return err_resp
        if order.store_id:
            if not user_can_access_store(request.user, order.store_id):
                return Response({"error": "Order belongs to a different store."}, status=403)
            if req_sid and order.store_id != req_sid:
                return Response({"error": "Order belongs to a different store."}, status=403)
        if req_sid:
            from warehouse.models import Store as RetStore
            st_type = RetStore.objects.filter(id=req_sid).values_list('store_type', flat=True).first()
            if st_type in ('SUPER_STORE', 'RETAIL_STORE') and order.order_type != 'OFFLINE':
                return Response({"error": "Online orders cannot be processed at a walk-in POS Super Store counter."}, status=403)
            if st_type == 'DARK_STORE' and order.order_type != 'ONLINE':
                return Response({"error": "Walk-in POS bills cannot be processed at an Online Dark Store."}, status=403)

        try:
            item = OrderItem.objects.select_for_update().get(id=item_id, order=order)
        except OrderItem.DoesNotExist:
            return Response({"error": "Item not found in order"}, status=404)

        if order.status not in ['DELIVERED', 'COMPLETED']:
            return Response({"error": f"Order is {order.status}. Only DELIVERED orders can be returned/exchanged."}, status=400)
        if item.is_cancelled:
            return Response({"error": "Cancelled items cannot be returned or exchanged."}, status=400)
        if getattr(item, 'is_free_gift', False):
            return Response({"error": "Free promotional gift items cannot be returned or refunded separately."}, status=400)

        prod = item.product
        pos_it = getattr(item, 'pos_item', None)
        if prod:
            policy_type = getattr(prod, 'policy_type', 'REPLACEMENT_ONLY' if item.is_exchangeable else 'NON_RETURNABLE')
            raw_window = getattr(prod, 'return_window_days', None)
            is_returnable = (policy_type != 'NON_RETURNABLE')
        elif pos_it:
            is_returnable = bool(getattr(pos_it, 'is_returnable', True))
            policy_type = 'RETURN_OR_REPLACE' if is_returnable else 'NON_RETURNABLE'
            raw_window = getattr(pos_it, 'return_window_days', None)
        else:
            policy_type = 'REPLACEMENT_ONLY' if item.is_exchangeable else 'NON_RETURNABLE'
            raw_window = None
            is_returnable = bool(item.is_exchangeable)
        window_days = raw_window if raw_window is not None else 7

        if not is_returnable:
            return Response({"error": "Item is non-returnable according to product policy."}, status=400)

        if action == 'RETURN' and policy_type == 'REPLACEMENT_ONLY':
            return Response({"error": "This item is Replacement / Exchange only. Direct cash refund is not permitted."}, status=400)

        if order.created_at < (timezone.now() - timedelta(days=window_days)):
            return Response({"error": f"Return window ({window_days} days) has expired for this product."}, status=400)

        eff_qty = item.picked_quantity if item.picked_quantity is not None else item.quantity
        already_processed = item.customer_returns.aggregate(Sum('quantity'))['quantity__sum'] or 0
        if (already_processed + req_qty) > eff_qty:
            remaining_qty = max(0, int(eff_qty) - int(already_processed))
            return Response({"error": f"Only {remaining_qty} unit(s) remaining eligible for return or exchange."}, status=400)

        subtotal = sum([
            float(i.price) * float(i.picked_quantity if i.picked_quantity is not None else i.quantity)
            for i in order.items.filter(is_cancelled=False)
        ])
        coupon_factor = min(1.0, float(order.discount_amount or 0) / subtotal) if subtotal > 0 else 0
        unit_refund_price = float(item.price) - (float(item.price) * coupon_factor)

        refund_amount = round(unit_refund_price * req_qty, 2) if action == 'RETURN' else 0

        CustomerReturnExchange.objects.create(
            order=order,
            order_item=item,
            processed_by=request.user,
            action=action,
            condition=condition,
            quantity=req_qty,
            refund_amount=refund_amount
        )

        product = item.product
        if product:
            from inventory.models import Inventory, StockMovement
            from inventory.services import get_product_weight_ratio, get_or_create_damaged_bin
            from warehouse.models import Store
            store = order.store or (Store.objects.filter(id=req_sid).first() if req_sid else None)
            if store:
                ratio, parent = get_product_weight_ratio(product)
                target_prod = parent if parent else product
                delta_qty = (Decimal(str(req_qty)) * ratio).quantize(Decimal('0.001'))

                if action == 'EXCHANGE':
                    today_date = timezone.now().date()
                    inv_qs = (
                        Inventory.objects.filter(product=target_prod, store=store)
                        .filter(Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_date))
                        .exclude(bin__shelf__rack__zone__code__iexact='DMG')
                    )
                    invs = list(inv_qs.select_for_update(of=('self',)).order_by('-on_hand'))
                    total_avail = sum((max(Decimal('0.000'), row.available) for row in invs), Decimal('0.000'))
                    if total_avail < delta_qty:
                        transaction.set_rollback(True)
                        return Response({"error": "System shows insufficient sellable stock. Cannot process exchange."}, status=400)
                    primary_inv = invs[0]
                    if condition == 'GOOD':
                        StockMovement.objects.create(inventory=primary_inv, movement_type='PUTAWAY', quantity=delta_qty, reference_id=f'EXC_RET_{order.order_id}', performed_by=request.user)
                        StockMovement.objects.create(inventory=primary_inv, movement_type='ADJUSTMENT', quantity=-delta_qty, reference_id=f'EXC_FRESH_{order.order_id}', performed_by=request.user)
                    else:
                        rem_ex = delta_qty
                        for row in invs:
                            if rem_ex <= Decimal('0.000'):
                                break
                            take = min(max(Decimal('0.000'), row.available), rem_ex)
                            if take > Decimal('0.000'):
                                row.on_hand -= take
                                row.save(update_fields=['on_hand'])
                                StockMovement.objects.create(inventory=row, movement_type='ADJUSTMENT', quantity=-take, reference_id=f'EXC_FRESH_{order.order_id}', performed_by=request.user)
                                rem_ex -= take
                        dmg_bin = get_or_create_damaged_bin(store)
                        dmg_inv = Inventory.objects.select_for_update().filter(store=store, product=target_prod, bin=dmg_bin).first()
                        if not dmg_inv:
                            dmg_inv = Inventory.objects.create(store=store, product=target_prod, bin=dmg_bin, on_hand=Decimal('0.000'), reserved=Decimal('0.000'), quarantined=Decimal('0.000'))
                        dmg_inv.on_hand += delta_qty
                        dmg_inv.quarantined += delta_qty
                        dmg_inv.save(update_fields=['on_hand', 'quarantined'])
                        StockMovement.objects.create(inventory=dmg_inv, movement_type='DAMAGE', quantity=delta_qty, reference_id=f'EXC_DMG_{order.order_id}', performed_by=request.user)
                elif condition == 'GOOD':
                    today_date = timezone.now().date()
                    inv = (
                        Inventory.objects.select_for_update(of=('self',))
                        .filter(product=target_prod, store=store)
                        .filter(Q(batch__isnull=True) | Q(batch__expiry_date__isnull=True) | Q(batch__expiry_date__gte=today_date))
                        .exclude(bin__shelf__rack__zone__code__iexact='DMG')
                        .order_by('-on_hand')
                        .first()
                    )
                    if not inv:
                        inv = Inventory.objects.create(product=target_prod, store=store, on_hand=Decimal('0.000'))
                    inv.on_hand += delta_qty
                    inv.save(update_fields=['on_hand'])
                    StockMovement.objects.create(inventory=inv, movement_type='PUTAWAY', quantity=delta_qty, reference_id=f'RET_{order.order_id}', performed_by=request.user)
                else:
                    dmg_bin = get_or_create_damaged_bin(store)
                    dmg_inv = Inventory.objects.select_for_update().filter(store=store, product=target_prod, bin=dmg_bin).first()
                    if not dmg_inv:
                        dmg_inv = Inventory.objects.create(store=store, product=target_prod, bin=dmg_bin, on_hand=Decimal('0.000'), reserved=Decimal('0.000'), quarantined=Decimal('0.000'))
                    dmg_inv.on_hand += delta_qty
                    dmg_inv.quarantined += delta_qty
                    dmg_inv.save(update_fields=['on_hand', 'quarantined'])
                    StockMovement.objects.create(inventory=dmg_inv, movement_type='DAMAGE', quantity=delta_qty, reference_id=f'RET_DMG_{order.order_id}', performed_by=request.user)

        elif item.pos_item_id:
            from pos.models import PosItem, PosItemBatch
            from pos.services import deduct_pos_item_stock
            pos_locked = PosItem.objects.select_for_update().filter(pk=item.pos_item_id).first()
            if pos_locked:
                ret_dec = Decimal(str(req_qty)).quantize(Decimal('0.001'))
                if action == 'EXCHANGE':
                    if condition == 'DAMAGED':
                        try:
                            deduct_pos_item_stock(pos_locked, ret_dec)
                        except ValueError:
                            transaction.set_rollback(True)
                            return Response({"error": "Insufficient POS counter stock for exchange."}, status=400)
                elif condition == 'GOOD':
                    pos_locked.stock_quantity = (pos_locked.stock_quantity or Decimal('0.000')) + ret_dec
                    pos_locked.save(update_fields=['stock_quantity'])
                    today_d = timezone.localdate()
                    latest_batch = (
                        PosItemBatch.objects.select_for_update()
                        .filter(pos_item=pos_locked)
                        .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today_d))
                        .order_by('-expiry_date', '-created_at')
                        .first()
                    )
                    if latest_batch:
                        latest_batch.quantity = (latest_batch.quantity or Decimal('0.000')) + ret_dec
                        latest_batch.save(update_fields=['quantity'])
                    else:
                        PosItemBatch.objects.create(
                            pos_item=pos_locked,
                            vendor=pos_locked.vendor,
                            batch_number=f"RET-{order.order_id}-{item.id}",
                            purchase_cost=pos_locked.purchase_cost or Decimal('0.00'),
                            mrp=pos_locked.mrp or pos_locked.selling_price,
                            expiry_date=pos_locked.expiry_date if (pos_locked.expiry_date and pos_locked.expiry_date >= today_d) else None,
                            quantity=ret_dec,
                        )

        if action == 'RETURN':
            from users.wallet_service import refund_order_to_wallet_if_applicable
            ref_dec_amt = Decimal(str(refund_amount))
            order.refund_amount = Decimal(str(order.refund_amount or 0)) + ref_dec_amt
            refund_mode = str(request.data.get('refund_mode') or '').strip().upper()
            credited_to_wallet = Decimal('0.00')
            if order.user_id and (refund_mode == 'WALLET' or Decimal(str(order.wallet_amount_used or 0)) > Decimal('0.00')):
                credited_to_wallet = refund_order_to_wallet_if_applicable(
                    order,
                    ref_dec_amt,
                    prior_order_status='DELIVERED',
                    category='RETURN_REFUND',
                    reference_id=f'RET_{order.order_id}_{item.id}_{int(req_qty)}',
                    description=f'Return refund ({req_qty}x {item.product_name})',
                    created_by=request.user,
                    allow_online_to_wallet=(refund_mode == 'WALLET' or str(order.payment_method or '').upper() == 'WALLET'),
                )
            order.refund_status = 'PROCESSED' if (ref_dec_amt > Decimal('0.00') and credited_to_wallet >= ref_dec_amt) else 'PENDING'
            order.save(update_fields=['refund_amount', 'refund_status'])

            # Reverse consignment vendor payout proportionally on returned consignment items
            if getattr(item, 'vendor_id', None) and getattr(item.vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER' and not getattr(item, 'is_vendor_settled', False):
                eff_q_dec = Decimal(str(eff_qty or 1))
                if eff_q_dec > Decimal('0'):
                    ratio_ret = min(Decimal('1.0000'), Decimal(str(req_qty)) / eff_q_dec)
                    item.commission_amount = max(Decimal('0.00'), (Decimal(str(item.commission_amount or 0)) * (Decimal('1.0000') - ratio_ret)).quantize(Decimal('0.01')))
                    item.vendor_payout = max(Decimal('0.00'), (Decimal(str(item.vendor_payout or 0)) * (Decimal('1.0000') - ratio_ret)).quantize(Decimal('0.01')))
                    item.save(update_fields=['commission_amount', 'vendor_payout'])

            # Reverse loyalty redemption if all non-gift items in the order have now been returned
            redemption = PosLoyaltyRedemption.objects.select_for_update().filter(order=order, status='APPLIED').first()
            if redemption:
                has_remaining_items = False
                for oi in order.items.filter(is_cancelled=False, is_free_gift=False).prefetch_related('customer_returns'):
                    oi_qty = oi.picked_quantity if oi.picked_quantity is not None else oi.quantity
                    oi_ret = sum(r.quantity for r in oi.customer_returns.all() if r.action == 'RETURN')
                    if oi_qty > oi_ret:
                        has_remaining_items = True
                        break
                if not has_remaining_items:
                    redemption.status = 'REVERSED'
                    redemption.save(update_fields=['status'])

            paylater_reversed = Decimal('0.00')
            from ..models import PosCustomer, PayLaterLedger
            debit_ledger = PayLaterLedger.objects.filter(order=order, type='DEBIT').select_related('customer').first()
            is_paylater_order = order.payment_method == 'PAY_LATER' or (order.payment_method == 'MIXED' and debit_ledger is not None)
            if is_paylater_order:
                customer = None
                remaining_pl_cap = None
                if debit_ledger:
                    customer = PosCustomer.objects.select_for_update().filter(id=debit_ledger.customer_id).first()
                    prior_credits = PayLaterLedger.objects.filter(order=order, type='CREDIT').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
                    remaining_pl_cap = max(Decimal('0.00'), Decimal(str(debit_ledger.amount or 0)) - Decimal(str(prior_credits)))
                elif order.customer_phone or order.customer_name:
                    clean_p = re.sub(r'[\s\-\(\)\+]', '', str(order.customer_phone or ''))
                    customer = PosCustomer.objects.select_for_update().filter(Q(phone=order.customer_phone) | Q(phone=clean_p)).first()
                    if not customer and order.customer_name:
                        clean_n = re.sub(r'[\s\-\(\)\+]', '', str(order.customer_name or ''))
                        customer = PosCustomer.objects.select_for_update().filter(Q(phone=order.customer_name) | Q(phone=clean_n)).first()
                    if not customer:
                        customer = PosCustomer.objects.select_for_update().filter(Q(name=order.customer_phone) | Q(name=clean_p)).first()

                if customer:
                    ref_dec = Decimal(str(refund_amount))
                    if remaining_pl_cap is not None:
                        ref_dec = min(ref_dec, remaining_pl_cap)
                    curr_due = Decimal(str(customer.total_due or 0))
                    ref_dec = min(ref_dec, max(Decimal('0.00'), curr_due))
                    if ref_dec > Decimal('0.00'):
                        paylater_reversed = ref_dec
                        customer.total_due = max(Decimal('0.00'), curr_due - ref_dec)
                        customer.save(update_fields=['total_due'])
                        PayLaterLedger.objects.create(
                            customer=customer,
                            order=order,
                            amount=ref_dec,
                            type='CREDIT',
                            description=f'Return/Refund ({req_qty}x) for Item: {item.product_name}'
                        )

            # Sync cash refund paid out from drawer to active POSShift (respect explicit refund_mode & counter_name)
            cash_refund_out = max(Decimal('0.00'), ref_dec_amt - credited_to_wallet - paylater_reversed)
            pm_upper = (order.payment_method or '').upper()
            is_bank_pm = (
                refund_mode in ('UPI', 'BANK', 'BANK_TRANSFER', 'CARD')
                or (refund_mode != 'CASH' and any(k in pm_upper for k in ('UPI', 'CARD', 'ONLINE', 'RAZORPAY', 'NET_BANKING')))
            )
            counter_name = str(request.data.get('counter_name') or getattr(order, 'counter_name', '') or '').strip() or None
            if cash_refund_out > Decimal('0.00') and not is_bank_pm and order.store_id:
                from core.accounting_services import record_shift_cash_movement
                record_shift_cash_movement(
                    store=order.store,
                    amount=cash_refund_out,
                    tx_type='CASH_OUT',
                    reason=f'Customer Return Cash Refund ({order.order_id or order.id}: {req_qty}x {item.product_name})',
                    user=request.user,
                    counter_name=counter_name,
                )

            loyalty_cust = (
                PosLoyaltyRedemption.objects.filter(order=order).select_related('customer').first().customer
                if PosLoyaltyRedemption.objects.filter(order=order).exists()
                else find_loyalty_customer(order.customer_phone, lock=True, tenant=order.store.tenant if order.store else None)
            )
            if loyalty_cust:
                sync_customer_loyalty_cache(loyalty_cust)

        return Response({
            "message": f"Successfully processed {action}",
            "quantity": req_qty,
            "refund_amount": refund_amount
        })
