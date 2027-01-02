import logging
import re
import time
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models as django_models, transaction
from django.utils import timezone
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

try:
    import razorpay
except ImportError:
    razorpay = None

from catalog.models import Product
from exidash_backend.pagination import StandardResultsSetPagination
from inventory.services import (
    get_available_stock,
    get_product_weight_ratio,
    handle_pick_adjustment,
    release_stock,
    reserve_stock,
    resolve_product_batch_cost,
)
from ..models import Order, OrderItem, PayLaterLedger, PickTask, PosCustomer, PosLoyaltyMilestone, PosLoyaltyRedemption, PromotionalGiftCampaign
from ..serializers import OrderSerializer
from ..gift_service import evaluate_promotional_gifts, resolve_and_apply_order_gift
from ..loyalty_service import (
    evaluate_pos_loyalty,
    find_loyalty_customer,
    is_consignment_vendor,
    normalize_phone,
    sync_customer_loyalty_cache,
)

logger = logging.getLogger(__name__)

from .helpers import (
    _confirm_order_payment,
    _finalize_item_mrp_and_commission,
    _find_pos_customer,
    _parse_pos_int,
    _parse_pos_qty,
    _resolve_coupon_discount,
    _to_finite_decimal,
)


class OrderViewSet(mixins.CreateModelMixin, mixins.RetrieveModelMixin, mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardResultsSetPagination

    def _build_resolved_cart_economics(self, order_items):
        rows = []
        for oi in order_items:
            unit_p = Decimal(str(oi['price']))
            qty_dec = Decimal(str(oi['quantity']))
            c_p_val = oi.get('cost_price')
            unit_c = Decimal(str(c_p_val)) if (c_p_val and Decimal(str(c_p_val)) > Decimal('0.00')) else unit_p
            rows.append({
                'product_id': oi['product'].id if oi.get('product') else None,
                'quantity': qty_dec,
                'subtotal': (unit_p * qty_dec).quantize(Decimal('0.01')),
                'cost': (unit_c * qty_dec).quantize(Decimal('0.01')),
                'is_consignment': is_consignment_vendor(oi.get('vendor')),
                'commission_amount': Decimal(str(oi.get('commission_amount') or '0.00')),
            })
        return rows

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).select_related(
            'user', 'cashier', 'store', 'pos_discount_tier'
        ).prefetch_related(
            'items', 'items__product', 'items__product__parent_product', 'items__vendor',
            'payments', 'packages__delivery__rider__user'
        ).order_by('-created_at')

    @staticmethod
    def _resolve_item_cost_and_commission(product, price, qty, store, batch_id=None):
        """
        Resolve live batch cost_price and vendor consignment commission for an order line item.
        Also resolves the exact printed batch MRP (Legal Metrology compliant).
        """
        cost_price, store_inv, latest_batch = resolve_product_batch_cost(product, store=store, batch_id=batch_id, qty=qty)

        item_vendor = None
        if store_inv:
            item_vendor = store_inv.vendor or (store_inv.batch.vendor if store_inv.batch else None)
        elif latest_batch and getattr(latest_batch, 'vendor', None):
            item_vendor = latest_batch.vendor

        comm_rate = Decimal('0.00')
        comm_amt = Decimal('0.00')
        v_payout = Decimal('0.00')
        if item_vendor and getattr(item_vendor, 'vendor_type', 'CONSIGNMENT_PARTNER') == 'CONSIGNMENT_PARTNER':
            try:
                from vendors.models import resolve_effective_commission
                comm_rate, _source = resolve_effective_commission(item_vendor, product=product, category=getattr(product, 'category', None))
            except Exception:
                comm_rate = Decimal(str(item_vendor.default_commission_percentage or 10.00))

            item_subtotal = Decimal(str(price)) * Decimal(str(qty))
            comm_amt = (item_subtotal * (comm_rate / Decimal('100.00'))).quantize(Decimal('0.01'))
            v_payout = item_subtotal - comm_amt

        # Resolve exact physical package MRP from the active batch (if available)
        resolved_batch_mrp = None
        target_batch = (store_inv.batch if store_inv and store_inv.batch else latest_batch)
        if target_batch and target_batch.mrp and target_batch.mrp > Decimal('0.00'):
            raw_b_mrp = Decimal(str(target_batch.mrp))
            # If batch belongs to parent product (loose commodity variant), scale by weight ratio
            is_parent_batch = (
                (store_inv and store_inv.product_id != product.id)
                or (latest_batch and getattr(latest_batch, 'product_id', None) != product.id)
            )
            if is_parent_batch:
                ratio, _ = get_product_weight_ratio(product)
                resolved_batch_mrp = (raw_b_mrp * ratio).quantize(Decimal('0.01'))
            else:
                resolved_batch_mrp = raw_b_mrp

        return cost_price, item_vendor, comm_rate, comm_amt, v_payout, resolved_batch_mrp

    def create(self, request, *args, **kwargs):
        # Expected data: { "items": [{"product_id": 1, "quantity": 2}], "payment_method": "UPI", "address_text": "..." }
        items_data = request.data.get('items', [])
        if not items_data or not isinstance(items_data, list):
            return Response({'error': 'Cart is empty'}, status=status.HTTP_400_BAD_REQUEST)

        # Filter out malformed item entries
        items_data = [i for i in items_data if isinstance(i, dict) and i.get('product_id') is not None]
        if not items_data:
            return Response({'error': 'No valid items found in cart'}, status=status.HTTP_400_BAD_REQUEST)

        # Sort items by product_id to prevent database deadlocks when reserving stock concurrently
        try:
            items_data = sorted(items_data, key=lambda x: int(x.get('product_id')))
        except (ValueError, TypeError):
            return Response({'error': 'Invalid product_id in cart items'}, status=status.HTTP_400_BAD_REQUEST)

        total_amount = 0
        total_savings = 0
        order_items = []
        try:
            with transaction.atomic():
                from users.services import get_user_address
                address_id = _parse_pos_int(request.data.get('address_id'))
                if not address_id:
                    raise serializers.ValidationError({'error': 'Valid delivery address is required'})

                address = get_user_address(request.user, address_id)
                if not address:
                    raise serializers.ValidationError({'error': 'Invalid address'})

                from core.utils.delivery import calculate_delivery_info
                info_check = calculate_delivery_info(address.latitude, address.longitude, 0)
                servicing_store = info_check.get('closest_store')

                if not servicing_store or not address.latitude or not address.longitude:
                    raise serializers.ValidationError({'error': 'Delivery is unavailable at this location. We will be there soon!'})
                if getattr(servicing_store, 'store_type', 'DARK_STORE') != 'DARK_STORE':
                    raise serializers.ValidationError({'error': 'Online customer delivery is fulfilled exclusively from Dark Stores.'})

                # FIX: store and address_text must be derived INSIDE the atomic block
                store = servicing_store
                if address.nearest_store_id != servicing_store.id:
                    address.nearest_store = servicing_store
                    address.save(update_fields=['nearest_store'])

                from core.utils.delivery import get_store_operational_status
                store_op = get_store_operational_status(store)
                if store_op.get('is_closed', False):
                    raise serializers.ValidationError({'error': store_op.get('subtitle') or 'Store is currently closed for deliveries.'})

                address_text = f"{address.name} - {address.phone}\n{address.house_no}, {address.street}\n{address.city} - {address.pincode}"

                from catalog.models import StoreProduct
                
                # Sort items by product_id to ensure consistent locking order and prevent Postgres deadlocks
                items_data = sorted(items_data, key=lambda x: int(x['product_id']))
                
                for item in items_data:
                    pid = _parse_pos_int(item.get('product_id'))
                    if not pid:
                        raise serializers.ValidationError({'error': 'Invalid product ID in cart items.'})
                    try:
                        product = Product.objects.get(id=pid)
                    except Product.DoesNotExist:
                        raise serializers.ValidationError({'error': 'An item in your cart is no longer available.'})

                    qty = _parse_pos_int(item.get('quantity'))
                    if qty is None:
                        raise serializers.ValidationError({'error': f'Invalid quantity for {product.name}.'})

                    # Validate quantity is positive to prevent cart total manipulation
                    if qty <= 0:
                        raise serializers.ValidationError({'error': f'Invalid quantity for {product.name}. Quantity must be positive.'})

                    max_limit = getattr(product, 'max_order_quantity', None)
                    if max_limit and max_limit > 0 and qty > max_limit:
                        raise serializers.ValidationError({'error': f'Maximum order limit for {product.name} is {max_limit} units per order.'})

                    # Enforce LIVE SKU governance and resolve store listing BEFORE locking/reserving stock
                    if product.sku_status != 'LIVE' or not product.is_active:
                        raise serializers.ValidationError({'error': f'{product.name} is not available at your selected delivery location.'})
                    if getattr(product, 'is_loose_item', False):
                        raise serializers.ValidationError({'error': f'{product.name} is a loose POS-only item and cannot be ordered online.'})

                    from catalog.pricing_services import resolve_store_product_and_price
                    wp, price, sp_active = resolve_store_product_and_price(
                        product, store=store, fallback_any_store=(store is None), create_child_if_live=True
                    )
                    if not wp or not sp_active:
                        raise serializers.ValidationError({'error': f'{product.name} is not available at your selected delivery location.'})

                    # Check Stock Availability via service layer with row-level locking
                    available_stock = get_available_stock(product, store=store, lock=True)
                    if available_stock < qty:
                        raise serializers.ValidationError({'error': f'Out of stock: {product.name}. Only {available_stock} available.'})

                    # Reserve stock via service layer
                    try:
                        reserve_stock(product, qty, store=store)
                    except ValueError as stock_err:
                        raise serializers.ValidationError({'error': str(stock_err)})

                    # Freeze cost_price from the store batch (or latest unexpired batch) at time of sale
                    item_batch_id = _parse_pos_int(item.get('batch_id'))
                    cost_price, item_vendor, comm_rate, comm_amt, v_payout, batch_mrp = self._resolve_item_cost_and_commission(
                        product, price, qty, store, batch_id=item_batch_id
                    )

                    price, effective_mrp, comm_amt, v_payout = _finalize_item_mrp_and_commission(
                        product, price, qty, cost_price, item_vendor, comm_rate, comm_amt, v_payout, batch_mrp
                    )

                    if effective_mrp > price:
                        total_savings += (effective_mrp - price) * qty

                    total_amount += (price * qty)
                    is_item_exchangeable = bool(
                        product.is_exchangeable
                        or (product.policy_type and product.policy_type != 'NON_RETURNABLE')
                        or (product.return_window_days and product.return_window_days > 0)
                        or (product.parent_product and (
                            product.parent_product.is_exchangeable
                            or (product.parent_product.policy_type and product.parent_product.policy_type != 'NON_RETURNABLE')
                            or (product.parent_product.return_window_days and product.parent_product.return_window_days > 0)
                        ))
                    )
                    order_items.append({
                        'product': product,
                        'product_name': product.name,
                        'price': price,
                        'cost_price': cost_price,
                        'quantity': qty,
                        'is_exchangeable': is_item_exchangeable,
                        'vendor': item_vendor,
                        'commission_rate': comm_rate,
                        'commission_amount': comm_amt,
                        'vendor_payout': v_payout,
                        'is_vendor_settled': False
                    })

                from core.utils.delivery import calculate_delivery_info
                info = calculate_delivery_info(address.latitude, address.longitude, total_amount)
                delivery_fee = info['delivery_fee']

                # Handling Fee
                closest_store = info['closest_store']
                handling_fee = closest_store.handling_fee if closest_store else 5.00

                # Delivery Tip (must be finite and non-negative)
                delivery_tip = _to_finite_decimal(request.data.get('delivery_tip'), default=Decimal('0.00'))
                if delivery_tip is None:
                    raise serializers.ValidationError({'error': 'Invalid delivery tip amount.'})
                if delivery_tip < Decimal('0'):
                    raise serializers.ValidationError({'error': 'Delivery tip cannot be negative.'})

                # Coupon Logic
                coupon_code = request.data.get('coupon_code')
                discount_amount, applied_coupon, coupon_error = _resolve_coupon_discount(
                    coupon_code, closest_store or store, total_amount
                )
                if coupon_error:
                    raise serializers.ValidationError({'error': coupon_error})

                # Evaluate & reserve Promotional Free Gift (Target Profit Margin Floor Protected)
                apply_free_gift_flag = str(request.data.get('apply_free_gift', 'true')).lower() not in ('false', '0', 'no')
                req_gift_campaign_id = _parse_pos_int(request.data.get('gift_campaign_id'))
                online_econ_rows = self._build_resolved_cart_economics(order_items)
                gift_oi, applied_gift_campaign, gift_cost_total, gift_mrp_savings, gift_err = resolve_and_apply_order_gift(
                    store=closest_store or store,
                    channel='ONLINE',
                    cart_items_resolved=online_econ_rows,
                    discount_amount=discount_amount,
                    requested_campaign_id=req_gift_campaign_id,
                    apply_free_gift=apply_free_gift_flag,
                    is_pos=False,
                )
                if gift_err:
                    raise serializers.ValidationError({'error': gift_err})
                if gift_oi:
                    order_items.append(gift_oi)
                    total_savings += gift_mrp_savings

                final_total = total_amount + Decimal(str(delivery_fee)) + Decimal(str(handling_fee)) + delivery_tip - discount_amount
                if final_total < 0:
                    final_total = Decimal('0')

                from users.wallet_service import get_or_create_wallet, debit_wallet, WalletError
                from ..models import OrderPayment

                raw_pm = str(request.data.get('payment_method', 'COD') or 'COD').strip()
                requested_pm = raw_pm.upper()
                if requested_pm in ('PAY_LATER', 'STORE_CREDIT'):
                    raise serializers.ValidationError({'error': 'Store credit billing is only available for in-store POS checkout.'})
                use_wallet_flag = str(request.data.get('use_wallet', '')).lower() in ('true', '1', 'yes') or bool(request.data.get('use_wallet') is True)
                use_wallet = (use_wallet_flag or requested_pm == 'WALLET')

                wallet_used = Decimal('0.00')
                remaining_due = final_total
                effective_pm = 'COD' if requested_pm == 'COD' else raw_pm

                if use_wallet and final_total > Decimal('0.00'):
                    wallet = get_or_create_wallet(request.user, lock=True)
                    if wallet.is_frozen:
                        raise serializers.ValidationError({'error': 'Your ExiDash Wallet is currently frozen. Please choose another payment method.'})
                    avail_balance = Decimal(str(wallet.balance or 0)).quantize(Decimal('0.01'))
                    if requested_pm == 'WALLET' and avail_balance < final_total:
                        raise serializers.ValidationError({'error': f'Insufficient wallet balance. Available ₹{avail_balance:.2f}, required ₹{final_total:.2f}.'})
                    wallet_used = min(avail_balance, final_total).quantize(Decimal('0.01'))
                    remaining_due = max(Decimal('0.00'), (final_total - wallet_used).quantize(Decimal('0.01')))
                    if remaining_due == Decimal('0.00'):
                        effective_pm = 'WALLET'
                    elif requested_pm == 'WALLET':
                        effective_pm = 'razorpay'

                order_status = 'PENDING' if (remaining_due == Decimal('0.00') or str(effective_pm).upper() == 'COD') else 'PAYMENT_PENDING'

                # Delivery Time Estimate
                delivery_time_estimate = info['delivery_time_estimate']

                # Generate Unique Invoice Number and Order ID
                import uuid
                today = timezone.localtime(timezone.now())
                uid_short = uuid.uuid4().hex[:6].upper()
                invoice_number = f"ED-INV-{today.strftime('%Y%m%d')}-{uid_short}"
                order_id = f"ED-ORD-{uid_short}"

                order = Order.objects.create(
                    user=request.user,
                    store=store,
                    total_amount=final_total,
                    wallet_amount_used=wallet_used,
                    delivery_fee=delivery_fee,
                    handling_fee=handling_fee,
                    delivery_tip=delivery_tip,
                    discount_amount=discount_amount,
                    savings_amount=total_savings,
                    coupon=applied_coupon,
                    gift_campaign=applied_gift_campaign,
                    gift_cost_total=gift_cost_total,
                    payment_method=effective_pm,
                    address_text=address_text,
                    delivery_lat=address.latitude,
                    delivery_lng=address.longitude,
                    delivery_time_estimate=delivery_time_estimate,
                    status=order_status,
                    invoice_number=invoice_number,
                    order_id=order_id
                )

                for oi in order_items:
                    OrderItem.objects.create(order=order, **oi)

                if wallet_used > Decimal('0.00'):
                    try:
                        debit_wallet(
                            request.user,
                            wallet_used,
                            category='ORDER_PAYMENT',
                            order=order,
                            reference_id=f'ORD_{order.order_id}',
                            description=f'Paid via ExiDash Wallet for Order #{order.order_id}',
                        )
                    except WalletError as werr:
                        raise serializers.ValidationError({'error': str(werr)})
                    OrderPayment.objects.create(
                        order=order,
                        amount=wallet_used,
                        payment_method='WALLET',
                        transaction_id=f'WAL_{order.order_id}',
                    )

                # Trigger STORE workflow: Create PickTask only if payment is complete
                if order.status == 'PENDING':
                    from ..models import PickTask
                    from ..realtime import broadcast_order_realtime
                    PickTask.objects.get_or_create(order=order)
                    def _on_order_created(o=order):
                        broadcast_order_realtime(o, 'NEW_ORDER')
                        try:
                            from core.tasks import send_order_bill_notification_task
                            send_order_bill_notification_task.delay(o.id, 'CONFIRMED')
                        except Exception:
                            pass
                    transaction.on_commit(_on_order_created)

        except serializers.ValidationError as e:
            # Re-raise standard validation errors so DRF handles them automatically
            raise e
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        response_data = OrderSerializer(order).data

        # If Razorpay remainder exists, create a razorpay order ID for only the remaining payable amount
        payable_online = max(Decimal('0.00'), Decimal(str(order.total_amount or 0)) - Decimal(str(order.wallet_amount_used or 0)))
        response_data['payable_online_amount'] = float(payable_online)
        if str(order.payment_method).lower() == 'razorpay' and payable_online > Decimal('0.00'):
            rzp_key = getattr(settings, 'RAZORPAY_KEY_ID', '').strip()
            if not rzp_key:
                return Response(
                    {'error': 'Online payment gateway is not configured on the server (set RAZORPAY_KEY_ID in backend .env).'},
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )
            response_data['razorpay_key'] = rzp_key
            response_data['amount_paise'] = int((payable_online * 100).quantize(Decimal('1')))

            if razorpay and getattr(settings, 'RAZORPAY_KEY_SECRET', '') not in ('placeholder_secret', ''):
                try:
                    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
                    razorpay_order = client.order.create({
                        "amount": response_data['amount_paise'],
                        "currency": "INR",
                        "receipt": order.order_id,
                        "payment_capture": "1"
                    })
                    response_data['razorpay_order_id'] = razorpay_order['id']
                except Exception as e:
                    logger.warning(f"Razorpay order creation fallback (test mode / secret pending): {e}")
                    response_data['razorpay_order_id'] = f"order_{order.order_id}"
            else:
                response_data['razorpay_order_id'] = f"order_{order.order_id}"
        
        return Response(response_data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def verify_payment(self, request, pk=None):
        order = self.get_object()
        
        if order.status != 'PAYMENT_PENDING':
            return Response({'error': 'Order is not in a payment pending state.'}, status=status.HTTP_400_BAD_REQUEST)
        
        razorpay_payment_id = request.data.get('razorpay_payment_id')
        razorpay_order_id = request.data.get('razorpay_order_id')
        razorpay_signature = request.data.get('razorpay_signature')
        override = request.data.get('override') == 'true'
        
        allow_dev_bypass = bool(settings.DEBUG or getattr(settings, 'TEST_MODE', False))
        is_test_mode = allow_dev_bypass and (
            getattr(settings, 'RAZORPAY_KEY_ID', '').startswith('rzp_test_')
            or getattr(settings, 'RAZORPAY_KEY_SECRET', '') in ('placeholder_secret', '')
            or override
        )

        if is_test_mode:
            ok, msg, _ = _confirm_order_payment(order.id, razorpay_payment_id)
            if not ok:
                return Response({'error': msg}, status=status.HTTP_400_BAD_REQUEST)
            return Response({'message': msg})

        if not razorpay_payment_id or not razorpay_signature or not razorpay_order_id:
            return Response(
                {'error': 'razorpay_order_id, razorpay_payment_id, and razorpay_signature are required.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            if razorpay is None:
                return Response({'error': 'Razorpay SDK is not installed. Run pip install razorpay.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

            client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
            client.utility.verify_payment_signature({
                'razorpay_order_id': razorpay_order_id,
                'razorpay_payment_id': razorpay_payment_id,
                'razorpay_signature': razorpay_signature
            })

            ok, msg, _ = _confirm_order_payment(order.id, razorpay_payment_id)
            if not ok:
                return Response({'error': msg}, status=status.HTTP_400_BAD_REQUEST)
            return Response({'message': msg})
        except Exception as e:
            if razorpay and isinstance(e, razorpay.errors.SignatureVerificationError):
                return Response({'error': 'Invalid payment signature'}, status=status.HTTP_400_BAD_REQUEST)
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=False, methods=['post'])
    def checkout_preview(self, request):
        # Preview totals without creating order
        items_data = request.data.get('items', [])
        if not items_data:
            return Response({'error': 'Cart is empty'}, status=status.HTTP_400_BAD_REQUEST)

        from users.services import get_user_address
        address_id = request.data.get('address_id')
        store_id = request.data.get('store_id')
        address = None
        store = None
        
        from warehouse.models import Store
        
        if address_id:
            address = get_user_address(request.user, address_id)
            if address and address.is_serviceable:
                store = address.nearest_store
        elif store_id:
            store = Store.objects.filter(id=store_id, is_active=True, store_type='DARK_STORE').first()

        total_mrp = Decimal('0.00')
        total_price = Decimal('0.00')
        online_preview_econ = []

        for item in items_data:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item['product_id'])
                qty = int(item['quantity'])
                product = Product.objects.get(id=pid)
            except (KeyError, TypeError, ValueError, Product.DoesNotExist):
                return Response({'error': 'Invalid product_id or quantity in preview cart.'}, status=status.HTTP_400_BAD_REQUEST)
            if qty <= 0:
                continue
            if product.sku_status != 'LIVE' or not product.is_active or getattr(product, 'is_loose_item', False):
                return Response({'error': f'{product.name} is not available for online checkout.'}, status=status.HTTP_400_BAD_REQUEST)

            price = Decimal(str(product.mrp or 0))
            item_cost = Decimal('0.00')
            item_vendor = None
            comm_amt = Decimal('0.00')
            if store:
                from catalog.pricing_services import resolve_store_product_and_price
                wp, eff_price, sp_active = resolve_store_product_and_price(
                    product, store=store, fallback_any_store=False, create_child_if_live=False
                )
                if wp and sp_active and eff_price and eff_price > 0:
                    price = eff_price
                c_p, item_vendor, c_rate, comm_amt, v_pay, b_mrp = self._resolve_item_cost_and_commission(
                    product, price, qty, store
                )
                price, effective_mrp, comm_amt, _ = _finalize_item_mrp_and_commission(
                    product, price, qty, c_p, item_vendor, c_rate, comm_amt, v_pay, b_mrp
                )
                item_cost = c_p
                mrp = effective_mrp
            else:
                mrp = Decimal(str(product.mrp or price))
                item_cost = (Decimal(str(price)) * Decimal('0.85')).quantize(Decimal('0.01'))

            total_mrp += (mrp * qty)
            total_price += (price * qty)
            online_preview_econ.append({
                'product_id': product.id,
                'quantity': Decimal(str(qty)),
                'subtotal': (Decimal(str(price)) * Decimal(str(qty))).quantize(Decimal('0.01')),
                'cost': (Decimal(str(item_cost or price)) * Decimal(str(qty))).quantize(Decimal('0.01')),
                'is_consignment': is_consignment_vendor(item_vendor),
                'commission_amount': comm_amt,
            })

        from core.utils.delivery import calculate_delivery_info
        info = calculate_delivery_info(address.latitude if address else None, address.longitude if address else None, total_price)
        delivery_fee = info['delivery_fee']
        delivery_time_estimate = info['delivery_time_estimate']

        # Base fee structures
        closest_store = info['closest_store'] or store
        handling_fee = closest_store.handling_fee if closest_store else Decimal('0.00')
        try:
            delivery_tip = Decimal(str(request.data.get('delivery_tip') or 0))
        except Exception:
            return Response({'error': 'Invalid delivery tip amount.'}, status=status.HTTP_400_BAD_REQUEST)
        if delivery_tip < Decimal('0'):
            return Response({'error': 'Delivery tip cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)

        # Coupon Logic
        coupon_code = request.data.get('coupon_code')
        discount_amount, applied_coupon, coupon_error = _resolve_coupon_discount(
            coupon_code, closest_store or store, total_price
        )
        applied_coupon_code = applied_coupon.code if applied_coupon else None

        gift_eval = evaluate_promotional_gifts(
            store=closest_store,
            channel='ONLINE',
            cart_items_resolved=online_preview_econ,
            discount_amount=discount_amount,
            requested_campaign_id=_parse_pos_int(request.data.get('gift_campaign_id')),
            request=request,
        ) if closest_store else {'eligible_gifts': [], 'best_gift': None, 'near_miss_gift': None}

        final_total = total_price + Decimal(str(handling_fee)) + Decimal(str(delivery_fee)) + delivery_tip - discount_amount
        if final_total < 0:
            final_total = Decimal('0')

        return Response({
            'total_mrp': total_mrp,
            'item_discount': total_mrp - total_price,
            'subtotal': total_price,
            'handling_fee': handling_fee,
            'delivery_fee': info['base_delivery_fee'],
            'surge_fee': info['surge_fee'],
            'delivery_tip': float(delivery_tip),
            'coupon_discount': float(discount_amount),
            'applied_coupon': applied_coupon_code,
            'coupon_error': coupon_error,
            'eligible_gifts': gift_eval['eligible_gifts'],
            'best_gift': gift_eval['best_gift'],
            'near_miss_gift': gift_eval['near_miss_gift'],
            'final_total': final_total,
            'delivery_time_estimate': delivery_time_estimate,
            'free_delivery_threshold': info.get('free_delivery_threshold'),
            'is_serviceable': closest_store is not None and not info.get('is_store_closed', False) and delivery_time_estimate != 'Unavailable',
            'is_store_closed': info.get('is_store_closed', False),
            'closure_info': info.get('closure_info')
        })

    def _split_pos_preview_items(self, items_data, store):
        """Parse mixed Product IDs and lean PosItem IDs ('pos_<id>') with optional unit_discount for gift/loyalty previews."""
        parsed_items = []
        pos_item_rows = []
        pids = set()
        pos_ids = set()
        if isinstance(items_data, list):
            for item in items_data:
                if not isinstance(item, dict):
                    continue
                qty = _parse_pos_qty(item.get('quantity'))
                if not qty or qty <= 0:
                    continue
                raw_ud = item.get('unit_discount')
                unit_disc = _to_finite_decimal(raw_ud, default=Decimal('0.00')) if raw_ud not in (None, '') else Decimal('0.00')
                if unit_disc is None or unit_disc < Decimal('0.00'):
                    unit_disc = Decimal('0.00')
                raw_pid = item.get('product_id') or item.get('id')
                pos_id = _parse_pos_int(item.get('pos_item_id'))
                if not pos_id and isinstance(raw_pid, str) and raw_pid.startswith('pos_'):
                    pos_id = _parse_pos_int(raw_pid[4:])
                if pos_id:
                    pos_ids.add(pos_id)
                    pos_item_rows.append((pos_id, qty, unit_disc))
                    continue
                pid = _parse_pos_int(raw_pid)
                if pid:
                    pids.add(pid)
                    parsed_items.append((pid, qty, _parse_pos_int(item.get('batch_id')), unit_disc))

        pos_map = {}
        if pos_ids:
            from pos.models import PosItem
            pos_map = PosItem.objects.filter(store=store, is_active=True).select_related('vendor').in_bulk(pos_ids)
        return parsed_items, pids, pos_item_rows, pos_map

    @staticmethod
    def _apply_preview_unit_discount(unit_sp, unit_cost, req_ud):
        """Clamp per-item discount above purchase cost floor to mirror pos_checkout."""
        if req_ud <= Decimal('0.00'):
            return unit_sp
        if unit_cost > Decimal('0.00'):
            if unit_sp <= unit_cost:
                return unit_sp
            max_ud = unit_sp - unit_cost
            return (unit_sp - min(req_ud, max_ud)).quantize(Decimal('0.01'))
        return (unit_sp - min(req_ud, unit_sp)).quantize(Decimal('0.01'))

    @action(detail=False, methods=['post'], url_path='pos_gift_preview')
    def pos_gift_preview(self, request):
        """Preview eligible margin-protected free gift campaigns for an offline POS cart."""
        allowed_roles = ['EMPLOYEE', 'ADMIN', 'MANAGER', 'STORE_SUPERVISOR', 'CEO', 'CASHIER']
        if request.user.role not in allowed_roles and not request.user.is_superuser:
            return Response({'error': 'Only authorized store staff can preview POS gifts.'}, status=status.HTTP_403_FORBIDDEN)

        from core.utils.stores import resolve_authorized_store_id
        from warehouse.models import Store
        store_id, err_resp = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err_resp:
            return err_resp

        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Active store is required.'}, status=status.HTTP_400_BAD_REQUEST)

        items_data = request.data.get('items', []) or []
        pos_econ_rows = []
        if isinstance(items_data, list) and items_data:
            from catalog.pricing_services import resolve_store_product_and_price
            parsed_items, pids, pos_item_rows, pos_map = self._split_pos_preview_items(items_data, store)
            for pos_id, qty, req_ud in pos_item_rows:
                pit = pos_map.get(pos_id)
                if not pit:
                    continue
                unit_sp = Decimal(str(pit.selling_price or 0)).quantize(Decimal('0.01'))
                raw_cost = Decimal(str(pit.purchase_cost or 0)).quantize(Decimal('0.01'))
                unit_sp = self._apply_preview_unit_discount(unit_sp, raw_cost, req_ud)
                unit_c = raw_cost if raw_cost > Decimal('0.00') else unit_sp
                pos_econ_rows.append({
                    'product_id': f'pos_{pit.id}',
                    'quantity': Decimal(str(qty)),
                    'subtotal': (unit_sp * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'cost': (unit_c * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'is_consignment': is_consignment_vendor(getattr(pit, 'vendor', None)),
                    'commission_amount': Decimal('0.00'),
                })

            products_map = Product.objects.select_related('parent_product', 'category').in_bulk(pids) if pids else {}
            for pid, qty, item_batch_id, req_ud in parsed_items:
                product = products_map.get(pid)
                if not product:
                    continue
                wp, price, sp_active = resolve_store_product_and_price(
                    product, store=store, fallback_any_store=True, create_child_if_live=False
                )
                if not wp or not sp_active:
                    continue
                c_p, item_vendor, c_rate, comm_amt, v_pay, b_mrp = self._resolve_item_cost_and_commission(
                    product, price, qty, store, batch_id=item_batch_id
                )
                price, _, comm_amt, _ = _finalize_item_mrp_and_commission(
                    product, price, qty, c_p, item_vendor, c_rate, comm_amt, v_pay, b_mrp
                )
                raw_cost = Decimal(str(c_p or 0)).quantize(Decimal('0.01'))
                eff_price = self._apply_preview_unit_discount(Decimal(str(price)).quantize(Decimal('0.01')), raw_cost, req_ud)
                if req_ud > Decimal('0.00') and is_consignment_vendor(item_vendor):
                    line_sub = eff_price * Decimal(str(qty))
                    comm_amt = (line_sub * (Decimal(str(c_rate or 0)) / Decimal('100.00'))).quantize(Decimal('0.01'))
                unit_c = raw_cost if raw_cost > Decimal('0.00') else eff_price
                pos_econ_rows.append({
                    'product_id': product.id,
                    'quantity': Decimal(str(qty)),
                    'subtotal': (eff_price * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'cost': (unit_c * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'is_consignment': is_consignment_vendor(item_vendor),
                    'commission_amount': comm_amt,
                })

        disc = _to_finite_decimal(request.data.get('discount_amount'), default=Decimal('0.00')) or Decimal('0.00')
        res = evaluate_promotional_gifts(
            store=store,
            channel='OFFLINE',
            cart_items_resolved=pos_econ_rows,
            discount_amount=max(Decimal('0.00'), disc),
            requested_campaign_id=_parse_pos_int(request.data.get('requested_campaign_id')),
            request=request,
        )
        return Response(res)

    @action(detail=False, methods=['get'], url_path='pos_discount_tiers')
    def pos_discount_tiers(self, request):
        """Fetch active discount tiers for POS cashiers with margin protection rules."""
        allowed_roles = ['EMPLOYEE', 'ADMIN', 'MANAGER', 'STORE_SUPERVISOR', 'CEO', 'CASHIER']
        if request.user.role not in allowed_roles and not request.user.is_superuser:
            return Response({'error': 'Only authorized store staff can access POS discount tiers.'}, status=status.HTTP_403_FORBIDDEN)
        from core.utils.stores import resolve_authorized_store_id
        store_id, err_resp = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err_resp:
            return err_resp
        from ..models import PosDiscountTier
        qs = PosDiscountTier.objects.filter(is_active=True).order_by('min_order_amount')
        if store_id:
            qs = qs.filter(django_models.Q(store_id=store_id) | django_models.Q(store__isnull=True))
        from core.admin_serializers import AdminPosDiscountTierSerializer
        serializer = AdminPosDiscountTierSerializer(qs, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='pos_loyalty_preview')
    def pos_loyalty_preview(self, request):
        """
        Preview cumulative milestone eligibility and profit-floor-protected discount suggestion
        for a POS cart when a customer phone number is selected.
        """
        allowed_roles = ['EMPLOYEE', 'ADMIN', 'MANAGER', 'STORE_SUPERVISOR', 'CEO', 'CASHIER']
        if request.user.role not in allowed_roles and not request.user.is_superuser:
            return Response({'error': 'Only authorized store staff can access POS loyalty preview.'}, status=status.HTTP_403_FORBIDDEN)

        from core.utils.stores import resolve_authorized_store_id
        from warehouse.models import Store
        store_id, err_resp = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err_resp:
            return err_resp

        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Active store is required.'}, status=status.HTTP_400_BAD_REQUEST)

        customer_phone = str(request.data.get('customer_phone') or '').strip()
        customer_name = str(request.data.get('customer_name') or '').strip() or None
        clean_phone = normalize_phone(customer_phone)

        if not clean_phone:
            return Response(evaluate_pos_loyalty(store=store, customer_phone=''))

        # Prevent cashier self-dealing on their own phone number
        if normalize_phone(getattr(request.user, 'phone', '')) == clean_phone:
            res = evaluate_pos_loyalty(store=store, customer_phone=customer_phone, customer_name=customer_name)
            res['eligible'] = False
            res['suggested_discount'] = 0.0
            res['max_safe_discount'] = 0.0
            res['reason'] = 'Cashier cannot redeem milestone discounts on their own phone number.'
            return Response(res)

        items_data = request.data.get('items', []) or []
        cart_items_resolved = []
        if isinstance(items_data, list) and items_data:
            from catalog.pricing_services import resolve_store_product_and_price
            parsed_items, pids, pos_item_rows, pos_map = self._split_pos_preview_items(items_data, store)
            for pos_id, qty, req_ud in pos_item_rows:
                pit = pos_map.get(pos_id)
                if not pit:
                    continue
                unit_sp = Decimal(str(pit.selling_price or 0)).quantize(Decimal('0.01'))
                raw_cost = Decimal(str(pit.purchase_cost or 0)).quantize(Decimal('0.01'))
                unit_sp = self._apply_preview_unit_discount(unit_sp, raw_cost, req_ud)
                unit_c = raw_cost if raw_cost > Decimal('0.00') else unit_sp
                cart_items_resolved.append({
                    'subtotal': (unit_sp * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'cost': (unit_c * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'is_consignment': is_consignment_vendor(getattr(pit, 'vendor', None)),
                })

            products_map = Product.objects.select_related('parent_product', 'category').in_bulk(pids) if pids else {}
            for pid, qty, item_batch_id, req_ud in parsed_items:
                product = products_map.get(pid)
                if not product:
                    continue
                wp, price, sp_active = resolve_store_product_and_price(
                    product, store=store, fallback_any_store=True, create_child_if_live=False
                )
                if not wp or not sp_active:
                    continue
                cost_price, item_vendor, comm_rate, comm_amt, v_payout, batch_mrp = self._resolve_item_cost_and_commission(
                    product, price, qty, store, batch_id=item_batch_id
                )
                price, _, _, _ = _finalize_item_mrp_and_commission(
                    product, price, qty, cost_price, item_vendor, comm_rate, comm_amt, v_payout, batch_mrp
                )
                raw_cost = Decimal(str(cost_price or 0)).quantize(Decimal('0.01'))
                eff_price = self._apply_preview_unit_discount(Decimal(str(price)).quantize(Decimal('0.01')), raw_cost, req_ud)
                c_p = raw_cost if raw_cost > Decimal('0.00') else eff_price
                cart_items_resolved.append({
                    'subtotal': (eff_price * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'cost': (c_p * Decimal(str(qty))).quantize(Decimal('0.01')),
                    'is_consignment': is_consignment_vendor(item_vendor),
                })

        payment_method = str(request.data.get('payment_method') or 'CASH').strip().upper()
        payments_data = request.data.get('payments') or []
        current_paid_ratio = Decimal('1.00')
        if isinstance(payments_data, list) and payments_data:
            tot_p = Decimal('0.00')
            pl_p = Decimal('0.00')
            for p in payments_data:
                if isinstance(p, dict):
                    amt = _to_finite_decimal(p.get('amount'), default=Decimal('0.00')) or Decimal('0.00')
                    if amt > Decimal('0.00'):
                        tot_p += amt
                        if str(p.get('method') or '').upper() == 'PAY_LATER':
                            pl_p += amt
            if tot_p > Decimal('0.00'):
                current_paid_ratio = max(Decimal('0.00'), min(Decimal('1.00'), (tot_p - pl_p) / tot_p))
        elif payment_method == 'PAY_LATER':
            current_paid_ratio = Decimal('0.00')

        result = evaluate_pos_loyalty(
            store=store,
            customer_phone=customer_phone,
            customer_name=customer_name,
            cart_items_resolved=cart_items_resolved,
            current_paid_ratio=current_paid_ratio,
            requested_milestone_id=_parse_pos_int(request.data.get('requested_milestone_id')),
        )
        return Response(result)

    @action(detail=False, methods=['post'])
    def pos_checkout(self, request):
        allowed_roles = ['EMPLOYEE', 'STORE_SUPERVISOR', 'ADMIN', 'MANAGER', 'CEO', 'CASHIER']
        if request.user.role not in allowed_roles and not request.user.is_superuser:
            return Response({'error': 'Only authorized store staff can process POS checkout.'}, status=status.HTTP_403_FORBIDDEN)

        from core.utils.stores import resolve_authorized_store_id
        from warehouse.models import Store
        store_id, err_resp = resolve_authorized_store_id(request, raw_store_id=request.data.get('store_id'))
        if err_resp:
            return err_resp

        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Active Store / Dark Store counter is required for POS checkout. Please select a store counter.'}, status=status.HTTP_400_BAD_REQUEST)
        if store.store_type == 'MEGA_STORE':
            return Response({'error': 'POS billing is disabled on Mega Store Hubs. Use a Super Store counter.'}, status=status.HTTP_403_FORBIDDEN)
        if store.store_type == 'DARK_STORE' and Store.objects.filter(is_active=True, store_type__in=['SUPER_STORE', 'RETAIL_STORE']).exists():
            return Response(
                {'error': 'Walk-in POS billing is disabled on Online Dark Stores. Select a Super Store counter.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Idempotency check for online & offline POS checkout (client_bill_id + invoice_number)
        client_bill_id = str(request.data.get('client_bill_id') or '').strip()[:80] or None
        passed_inv = request.data.get('invoice_number') or request.data.get('offline_id')
        if client_bill_id:
            existing_order = Order.objects.filter(tenant_id=store.tenant_id, client_bill_id=client_bill_id).first()
            if existing_order:
                resp = OrderSerializer(existing_order).data
                resp['is_already_synced'] = True
                return Response(resp, status=status.HTTP_200_OK)
        if passed_inv and str(passed_inv).strip():
            clean_inv = str(passed_inv).strip()[:50]
            existing_order = Order.objects.filter(invoice_number=clean_inv, store=store).first()
            if existing_order:
                resp = OrderSerializer(existing_order).data
                resp['is_already_synced'] = True
                return Response(resp, status=status.HTTP_200_OK)
            
        items_data = request.data.get('items', [])
        if not isinstance(items_data, list) or not items_data:
            return Response({'error': 'Cart is empty'}, status=status.HTTP_400_BAD_REQUEST)
            
        payment_method = request.data.get('payment_method')
        payments_data = request.data.get('payments', [])
        if not payment_method and not payments_data:
            return Response({'error': 'Payment method is required. Please select Cash, UPI, or Pay Later.'}, status=status.HTTP_400_BAD_REQUEST)
        customer_name = request.data.get('customer_name', None)
        customer_phone = request.data.get('customer_phone', None)
        if customer_name:
            customer_name = str(customer_name).strip()
        if customer_phone:
            customer_phone = str(customer_phone).strip()

        # Guard: Check if customer_name and customer_phone were swapped accidentally or single field provided
        import re
        clean_phone = re.sub(r'[\s\-\(\)\+]', '', str(customer_phone or ''))
        if customer_name and customer_phone:
            clean_name = re.sub(r'[\s\-\(\)\+]', '', customer_name)
            name_is_phone = clean_name.isdigit() and len(clean_name) >= 7
            phone_has_letters = bool(re.search(r'[a-zA-Z\u0900-\u097F]', customer_phone))
            if name_is_phone and phone_has_letters:
                customer_name, customer_phone = customer_phone, customer_name
                clean_phone = re.sub(r'[\s\-\(\)\+]', '', str(customer_phone or ''))
        elif customer_name and not customer_phone:
            clean_name = re.sub(r'[\s\-\(\)\+]', '', customer_name)
            if clean_name.isdigit() and len(clean_name) >= 7:
                customer_phone = customer_name
                clean_phone = clean_name
                customer_name = None
        elif customer_phone and not customer_name:
            phone_has_letters = bool(re.search(r'[a-zA-Z\u0900-\u097F]', customer_phone))
            if phone_has_letters and not customer_phone.isdigit():
                customer_name = customer_phone
                customer_phone = None
                clean_phone = ''

        store = store or request.user.store
        total_amount = 0
        savings_amount = 0
        order_items = []
        
        # Validate PAY_LATER requirements (either Customer Name OR Phone Number is accepted)
        has_pay_later = payment_method == 'PAY_LATER' or any(p.get('method') == 'PAY_LATER' for p in payments_data)
        if has_pay_later:
            if not customer_phone and not customer_name:
                return Response({'error': 'Customer Name or Phone Number is required for Pay Later.'}, status=status.HTTP_400_BAD_REQUEST)
            if customer_phone and not (clean_phone.isdigit() and len(clean_phone) >= 7):
                return Response({'error': 'A valid customer phone number is required for Pay Later.'}, status=status.HTTP_400_BAD_REQUEST)

            # Check optional Manager PIN override token (single-use HMAC from /accounting/security/verify-pin/)
            override_token = str(request.data.get('override_token') or '').strip()
            credit_override_approved = False
            if override_token and has_pay_later:
                try:
                    from accounting.views import consume_manager_override_token
                    ok_tok, _mgr = consume_manager_override_token(override_token, store.id, action='CREDIT_LIMIT_OVERRIDE')
                    credit_override_approved = bool(ok_tok)
                except Exception:
                    credit_override_approved = False

            # Fast pre-check: if customer already reached or exceeded credit limit, reject unless Manager PIN override granted
            pre_cust = _find_pos_customer(customer_phone, clean_phone, customer_name, lock=False, tenant=store.tenant)

            if pre_cust and pre_cust.credit_limit is not None and not credit_override_approved:
                curr_due = pre_cust.total_due if pre_cust.total_due is not None else Decimal('0.00')
                if curr_due >= pre_cust.credit_limit:
                    return Response({
                        'error': f"Credit limit reached for {pre_cust.name}. Limit is ₹{pre_cust.credit_limit:.2f} and current outstanding due is ₹{curr_due:.2f}. Request Manager PIN override to proceed.",
                        'code': 'CREDIT_LIMIT_EXCEEDED',
                    }, status=status.HTTP_400_BAD_REQUEST)
        else:
            credit_override_approved = False

        with transaction.atomic():
            if client_bill_id:
                existing_locked = Order.objects.filter(tenant_id=store.tenant_id, client_bill_id=client_bill_id).first()
                if existing_locked:
                    resp = OrderSerializer(existing_locked).data
                    resp['is_already_synced'] = True
                    return Response(resp, status=status.HTTP_200_OK)
            from catalog.models import StoreProduct
            
            # Normalize product_id or pos_item_id from id/barcode
            from pos.models import PosItem
            from pos.services import deduct_pos_item_stock, find_pos_item_by_barcode
            for item in items_data:
                raw_id = item.get('id')
                raw_pid = item.get('product_id')
                if not item.get('pos_item_id'):
                    for candidate in (raw_id, raw_pid):
                        if isinstance(candidate, str) and candidate.startswith('pos_'):
                            parsed_pos_id = _parse_pos_int(candidate[4:])
                            if parsed_pos_id:
                                item['pos_item_id'] = parsed_pos_id
                                if candidate is raw_pid:
                                    item.pop('product_id', None)
                                break
                if not item.get('pos_item_id') and not item.get('product_id'):
                    if raw_id and str(raw_id).isdigit():
                        item['product_id'] = int(raw_id)
                    elif ('sku' in item and item['sku']) or ('barcode' in item and item['barcode']):
                        code = str(item.get('sku') or item.get('barcode')).strip()
                        pos_match = find_pos_item_by_barcode(store, code)
                        if pos_match:
                            item['pos_item_id'] = pos_match.id
                        else:
                            from catalog.barcode_services import find_product_by_barcode
                            p = find_product_by_barcode(code)
                            if p:
                                item['product_id'] = p.id
                            else:
                                transaction.set_rollback(True)
                                return Response({'error': f"Product with SKU/barcode '{code}' not found."}, status=status.HTTP_400_BAD_REQUEST)

            # Sort items deterministically to prevent Postgres deadlocks
            items_data = [i for i in items_data if isinstance(i, dict)]
            if not items_data:
                transaction.set_rollback(True)
                return Response({'error': 'No valid items provided in cart.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                items_data = sorted(items_data, key=lambda x: (0 if x.get('pos_item_id') else 1, int(x.get('pos_item_id') or x.get('product_id'))))
            except (ValueError, TypeError):
                transaction.set_rollback(True)
                return Response({'error': 'Invalid product_id in POS cart items.'}, status=status.HTTP_400_BAD_REQUEST)
            
            for item in items_data:
                pos_item_id = _parse_pos_int(item.get('pos_item_id'))
                if pos_item_id:
                    pos_item_obj = PosItem.objects.filter(id=pos_item_id, store=store, is_active=True).first()
                    if not pos_item_obj:
                        transaction.set_rollback(True)
                        return Response({'error': f"POS Item ID {pos_item_id} not found for this store."}, status=status.HTTP_404_NOT_FOUND)
                    qty = _parse_pos_qty(item.get('quantity'))
                    if qty is None or qty <= 0:
                        transaction.set_rollback(True)
                        return Response({'error': f'Invalid quantity for {pos_item_obj.name}. Quantity must be greater than zero.'}, status=status.HTTP_400_BAD_REQUEST)
                    try:
                        cost_price, item_vendor = deduct_pos_item_stock(pos_item_obj, qty)
                    except ValueError as stock_err:
                        transaction.set_rollback(True)
                        return Response({'error': str(stock_err)}, status=status.HTTP_400_BAD_REQUEST)

                    price = Decimal(str(pos_item_obj.selling_price)).quantize(Decimal('0.01'))
                    effective_mrp = Decimal(str(pos_item_obj.mrp or price)).quantize(Decimal('0.01'))

                    # Optional per-item unit discount — strictly blocked below purchase cost
                    raw_ud = item.get('unit_discount')
                    req_ud = _to_finite_decimal(raw_ud, Decimal('0.00')) if raw_ud not in (None, '') else Decimal('0.00')
                    if req_ud < Decimal('0.00'):
                        req_ud = Decimal('0.00')
                    unit_disc = Decimal('0.00')
                    if req_ud > Decimal('0.00'):
                        unit_cost_floor = Decimal(str(cost_price or 0)).quantize(Decimal('0.01'))
                        if unit_cost_floor > Decimal('0.00'):
                            if price <= unit_cost_floor:
                                transaction.set_rollback(True)
                                return Response(
                                    {'error': f'Discount not allowed on {pos_item_obj.name}: selling price (₹{price}) is already at or below purchase cost (₹{unit_cost_floor}).'},
                                    status=status.HTTP_400_BAD_REQUEST,
                                )
                            max_ud = price - unit_cost_floor
                            if req_ud > max_ud + Decimal('0.01'):
                                transaction.set_rollback(True)
                                return Response(
                                    {'error': f'Discount on {pos_item_obj.name} cannot exceed ₹{max_ud:.2f}/unit (purchase cost floor ₹{unit_cost_floor:.2f}).'},
                                    status=status.HTTP_400_BAD_REQUEST,
                                )
                            unit_disc = min(req_ud, max_ud).quantize(Decimal('0.01'))
                        else:
                            unit_disc = min(req_ud, price).quantize(Decimal('0.01'))
                        price = (price - unit_disc).quantize(Decimal('0.01'))

                    if effective_mrp > price:
                        savings_amount += ((effective_mrp - price) * qty).quantize(Decimal('0.01'))
                    total_amount += (price * qty).quantize(Decimal('0.01'))

                    comm_rate = Decimal('0.00')
                    comm_amt = Decimal('0.00')
                    v_payout = Decimal('0.00')
                    if item_vendor and getattr(item_vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER':
                        try:
                            from vendors.models import resolve_effective_commission
                            comm_rate, _ = resolve_effective_commission(
                                item_vendor,
                                product=pos_item_obj.linked_online_product,
                                category=getattr(pos_item_obj, 'category', None),
                            )
                        except Exception:
                            comm_rate = Decimal(str(item_vendor.default_commission_percentage or '10.00'))
                        line_sub = price * Decimal(str(qty))
                        comm_amt = (line_sub * (comm_rate / Decimal('100.00'))).quantize(Decimal('0.01'))
                        v_payout = line_sub - comm_amt

                    order_items.append({
                        'product': pos_item_obj.linked_online_product,
                        'pos_item': pos_item_obj,
                        'product_name': pos_item_obj.name,
                        'price': price,
                        'cost_price': cost_price,
                        'quantity': qty,
                        'picked_quantity': qty,
                        'is_exchangeable': False,
                        'vendor': item_vendor,
                        'commission_rate': comm_rate,
                        'commission_amount': comm_amt,
                        'vendor_payout': v_payout,
                        'is_vendor_settled': False,
                    })
                    continue

                pid = _parse_pos_int(item.get('product_id'))
                if not pid:
                    transaction.set_rollback(True)
                    return Response({'error': 'Invalid product_id in POS cart items.'}, status=status.HTTP_400_BAD_REQUEST)
                try:
                    product = Product.objects.get(id=pid)
                except Product.DoesNotExist:
                    transaction.set_rollback(True)
                    return Response({'error': f"Product ID {item.get('product_id')} no longer exists."}, status=status.HTTP_400_BAD_REQUEST)

                qty = _parse_pos_qty(item.get('quantity'))
                if qty is None or qty <= 0:
                    transaction.set_rollback(True)
                    return Response({'error': f'Invalid quantity for {product.name}. Quantity must be greater than zero.'}, status=status.HTTP_400_BAD_REQUEST)

                if product.sku_status not in ('LIVE', 'POS_ONLY') or not product.is_active:
                    transaction.set_rollback(True)
                    return Response({'error': f'{product.name} is not available at this store.'}, status=status.HTTP_400_BAD_REQUEST)

                from catalog.pricing_services import resolve_store_product_and_price
                wp, price, sp_active = resolve_store_product_and_price(
                    product, store=store, fallback_any_store=True, create_child_if_live=True
                )
                if not wp or not sp_active:
                    transaction.set_rollback(True)
                    return Response({'error': f'{product.name} is not available at this store.'}, status=status.HTTP_400_BAD_REQUEST)

                available_stock = get_available_stock(product, store=store, lock=True, allow_fractional=True)
                if Decimal(str(available_stock)) < Decimal(str(qty)):
                    transaction.set_rollback(True)
                    return Response({'error': f'Out of stock: {product.name}. Only {available_stock} available.'}, status=status.HTTP_400_BAD_REQUEST)

                # Resolve batch cost, vendor & MRP BEFORE deducting Inventory so depleting the last batch never misses cost!
                item_batch_id = _parse_pos_int(item.get('batch_id'))
                cost_price, item_vendor, comm_rate, comm_amt, v_payout, batch_mrp = self._resolve_item_cost_and_commission(
                    product, price, qty, store, batch_id=item_batch_id
                )

                try:
                    reserve_stock(product, qty, store=store, batch_id=item_batch_id)
                except ValueError as stock_err:
                    transaction.set_rollback(True)
                    return Response({'error': str(stock_err)}, status=status.HTTP_400_BAD_REQUEST)
                handle_pick_adjustment(product, qty, store=store, batch_id=item_batch_id)

                price, effective_mrp, comm_amt, v_payout = _finalize_item_mrp_and_commission(
                    product, price, qty, cost_price, item_vendor, comm_rate, comm_amt, v_payout, batch_mrp
                )

                # Optional per-item unit discount — strictly blocked below purchase cost
                raw_ud = item.get('unit_discount')
                req_ud = _to_finite_decimal(raw_ud, Decimal('0.00')) if raw_ud not in (None, '') else Decimal('0.00')
                if req_ud < Decimal('0.00'):
                    req_ud = Decimal('0.00')
                if req_ud > Decimal('0.00'):
                    unit_cost_floor = Decimal(str(cost_price or 0)).quantize(Decimal('0.01'))
                    if unit_cost_floor > Decimal('0.00'):
                        if price <= unit_cost_floor:
                            transaction.set_rollback(True)
                            return Response(
                                {'error': f'Discount not allowed on {product.name}: selling price (₹{price}) is already at or below purchase cost (₹{unit_cost_floor}).'},
                                status=status.HTTP_400_BAD_REQUEST,
                            )
                        max_ud = price - unit_cost_floor
                        if req_ud > max_ud + Decimal('0.01'):
                            transaction.set_rollback(True)
                            return Response(
                                {'error': f'Discount on {product.name} cannot exceed ₹{max_ud:.2f}/unit (purchase cost floor ₹{unit_cost_floor:.2f}).'},
                                status=status.HTTP_400_BAD_REQUEST,
                            )
                        unit_disc = min(req_ud, max_ud).quantize(Decimal('0.01'))
                    else:
                        unit_disc = min(req_ud, price).quantize(Decimal('0.01'))
                    price = (price - unit_disc).quantize(Decimal('0.01'))
                    if item_vendor and getattr(item_vendor, 'vendor_type', '') == 'CONSIGNMENT_PARTNER':
                        line_sub = price * Decimal(str(qty))
                        comm_amt = (line_sub * (comm_rate / Decimal('100.00'))).quantize(Decimal('0.01'))
                        v_payout = line_sub - comm_amt

                if effective_mrp > price:
                    savings_amount += ((effective_mrp - price) * qty).quantize(Decimal('0.01'))
                    
                total_amount += (price * qty).quantize(Decimal('0.01'))
                is_item_exchangeable = bool(
                    product.is_exchangeable
                    or (product.policy_type and product.policy_type != 'NON_RETURNABLE')
                    or (product.return_window_days and product.return_window_days > 0)
                    or (product.parent_product and (
                        product.parent_product.is_exchangeable
                        or (product.parent_product.policy_type and product.parent_product.policy_type != 'NON_RETURNABLE')
                        or (product.parent_product.return_window_days and product.parent_product.return_window_days > 0)
                    ))
                )
                order_items.append({
                    'product': product,
                    'product_name': product.name,
                    'price': price,
                    'cost_price': cost_price,
                    'quantity': qty,
                    'picked_quantity': qty,
                    'is_exchangeable': is_item_exchangeable,
                    'vendor': item_vendor,
                    'commission_rate': comm_rate,
                    'commission_amount': comm_amt,
                    'vendor_payout': v_payout,
                    'is_vendor_settled': False
                })
                
            # Generate sequential GST-compliant invoice number (Rule 46 CGST Rules)
            today = timezone.localtime(timezone.now())
            uid_short = uuid.uuid4().hex[:6].upper()
            store_prefix = store.get_effective_invoice_prefix() if hasattr(store, 'get_effective_invoice_prefix') else 'STR'
            if passed_inv and str(passed_inv).strip():
                invoice_number = str(passed_inv).strip()[:50]
                order_id = f"{store_prefix}-POS-{uid_short}"
            else:
                invoice_number = store.generate_next_invoice_number(channel='POS')
                order_id = f"{store_prefix}-POS-{uid_short}"

            # Calculate Cart Subtotal, Conservative Cost & True Store Profit (consignment = commission only!)
            cart_subtotal = Decimal(str(total_amount)).quantize(Decimal('0.01'))
            total_cart_cost = Decimal('0.00')
            cart_gross_profit = Decimal('0.00')
            for oi in order_items:
                qty_d = Decimal(str(oi['quantity']))
                price_d = Decimal(str(oi['price']))
                line_sub = (price_d * qty_d).quantize(Decimal('0.01'))
                if is_consignment_vendor(oi.get('vendor')):
                    comm_d = Decimal(str(oi.get('commission_amount') or '0.00'))
                    cart_gross_profit += comm_d
                    total_cart_cost += max(Decimal('0.00'), line_sub - comm_d)
                else:
                    c_p = oi.get('cost_price')
                    # Conservative cost floor: missing cost_price treated as cost = selling_price (zero phantom profit)
                    unit_c = Decimal(str(c_p)) if (c_p and Decimal(str(c_p)) > Decimal('0.00')) else price_d
                    line_cost = (unit_c * qty_d).quantize(Decimal('0.01'))
                    total_cart_cost += line_cost
                    cart_gross_profit += max(Decimal('0.00'), line_sub - line_cost)

            cart_gross_profit = max(Decimal('0.00'), cart_gross_profit).quantize(Decimal('0.01'))

            # Optional Coupon Code on POS Checkout (margin-floor protected!)
            pos_coupon_code = str(request.data.get('coupon_code') or '').strip()
            applied_pos_coupon = None
            coupon_discount_pos = Decimal('0.00')
            if pos_coupon_code:
                c_disc, c_obj, c_err = _resolve_coupon_discount(pos_coupon_code, store, cart_subtotal)
                if c_err:
                    transaction.set_rollback(True)
                    return Response({'error': c_err}, status=status.HTTP_400_BAD_REQUEST)
                coupon_discount_pos = min(c_disc, cart_gross_profit).quantize(Decimal('0.01'))
                applied_pos_coupon = c_obj

            # Evaluate POS Discount Tier & Margin Protection Guarantee (Zero Loss Rule)
            applied_tier = None
            pos_discount = coupon_discount_pos
            req_tier_id = request.data.get('pos_discount_tier_id')
            req_discount_amt = request.data.get('discount_amount')

            from ..models import PosDiscountTier
            if req_tier_id:
                try:
                    applied_tier = PosDiscountTier.objects.filter(
                        id=int(req_tier_id), is_active=True
                    ).filter(
                        django_models.Q(store_id=store.id) | django_models.Q(store__isnull=True, tenant_id=store.tenant_id)
                    ).first()
                except (ValueError, TypeError):
                    applied_tier = None

            if applied_tier:
                if applied_tier.store and applied_tier.store_id != store.id:
                    applied_tier = None
                elif cart_subtotal < applied_tier.min_order_amount:
                    applied_tier = None

            if applied_tier:
                if applied_tier.discount_type == 'PERCENTAGE':
                    raw_disc = (cart_subtotal * (applied_tier.discount_value / Decimal('100.00'))).quantize(Decimal('0.01'))
                    if applied_tier.max_discount_amount:
                        raw_disc = min(raw_disc, applied_tier.max_discount_amount)
                else:
                    raw_disc = Decimal(str(applied_tier.discount_value))

                rem_profit_for_tier = max(Decimal('0.00'), cart_gross_profit - pos_discount)
                if rem_profit_for_tier < applied_tier.min_profit_required:
                    safe_discount = Decimal('0.00')
                else:
                    max_by_share = (rem_profit_for_tier * (applied_tier.max_profit_share_pct / Decimal('100.00'))).quantize(Decimal('0.01'))
                    max_by_min_profit = rem_profit_for_tier - applied_tier.min_profit_required
                    safe_discount = min(raw_disc, max_by_share, max_by_min_profit, rem_profit_for_tier)
                    safe_discount = max(Decimal('0.00'), safe_discount).quantize(Decimal('0.01'))

                pos_discount = (pos_discount + safe_discount).quantize(Decimal('0.01'))

            # Evaluate Customer Phone Cumulative Milestone Loyalty Suggestion (Profit-Floor Protected)
            loyalty_milestone_id = _parse_pos_int(request.data.get('loyalty_milestone_id'))
            req_loyalty_disc = _to_finite_decimal(request.data.get('loyalty_discount_amount'))
            applied_loyalty_milestone = None
            loyalty_discount = Decimal('0.00')
            loyalty_eval = None
            if loyalty_milestone_id:
                loyalty_phone = normalize_phone(customer_phone)
                if not loyalty_phone:
                    transaction.set_rollback(True)
                    return Response({'error': 'A valid customer phone number is required to apply a loyalty milestone discount.'}, status=status.HTTP_400_BAD_REQUEST)
                if normalize_phone(getattr(request.user, 'phone', '')) == loyalty_phone:
                    transaction.set_rollback(True)
                    return Response({'error': 'Cashier cannot redeem loyalty milestones on their own phone number.'}, status=status.HTTP_400_BAD_REQUEST)

                # Determine upfront paid ratio for today's bill (Pay Later does not count until paid)
                preview_paid_ratio = Decimal('1.00')
                if isinstance(payments_data, list) and payments_data:
                    tot_p_pre = Decimal('0.00')
                    pl_p_pre = Decimal('0.00')
                    for p in payments_data:
                        if isinstance(p, dict):
                            p_a = _to_finite_decimal(p.get('amount'), default=Decimal('0.00')) or Decimal('0.00')
                            if p_a > Decimal('0.00'):
                                tot_p_pre += p_a
                                if str(p.get('method') or '').upper() == 'PAY_LATER':
                                    pl_p_pre += p_a
                    if tot_p_pre > Decimal('0.00'):
                        preview_paid_ratio = max(Decimal('0.00'), min(Decimal('1.00'), (tot_p_pre - pl_p_pre) / tot_p_pre))
                elif str(payment_method or '').upper() == 'PAY_LATER':
                    preview_paid_ratio = Decimal('0.00')

                cart_items_resolved = []
                for oi in order_items:
                    unit_p = Decimal(str(oi['price']))
                    qty_dec = Decimal(str(oi['quantity']))
                    c_p_val = oi.get('cost_price')
                    unit_c = Decimal(str(c_p_val)) if (c_p_val and Decimal(str(c_p_val)) > Decimal('0.00')) else unit_p
                    cart_items_resolved.append({
                        'subtotal': (unit_p * qty_dec).quantize(Decimal('0.01')),
                        'cost': (unit_c * qty_dec).quantize(Decimal('0.01')),
                        'is_consignment': is_consignment_vendor(oi.get('vendor')),
                    })

                # Lock customer row before evaluating loyalty to prevent concurrent double-claim of the same milestone
                find_loyalty_customer(customer_phone, lock=True, tenant=store.tenant)

                loyalty_eval = evaluate_pos_loyalty(
                    store=store,
                    customer_phone=customer_phone,
                    customer_name=customer_name,
                    cart_items_resolved=cart_items_resolved,
                    current_paid_ratio=preview_paid_ratio,
                    requested_milestone_id=loyalty_milestone_id,
                )

                if not loyalty_eval.get('unlocked_milestone') or loyalty_eval.get('reason'):
                    transaction.set_rollback(True)
                    return Response(
                        {'error': loyalty_eval.get('reason') or 'Selected loyalty milestone is not unlocked for this customer.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                max_loyalty_safe = max(
                    Decimal('0.00'),
                    Decimal(str(loyalty_eval.get('max_safe_discount') or '0.00')) - pos_discount,
                ).quantize(Decimal('0.01'))
                sugg_loyalty_disc = Decimal(str(loyalty_eval.get('suggested_discount') or '0.00')).quantize(Decimal('0.01'))
                if req_loyalty_disc is not None:
                    if req_loyalty_disc < Decimal('0.00'):
                        transaction.set_rollback(True)
                        return Response({'error': 'Invalid loyalty discount amount.'}, status=status.HTTP_400_BAD_REQUEST)
                    loyalty_discount = min(req_loyalty_disc, max_loyalty_safe).quantize(Decimal('0.01'))
                else:
                    loyalty_discount = min(sugg_loyalty_disc, max_loyalty_safe).quantize(Decimal('0.01'))

                if loyalty_discount <= Decimal('0.00'):
                    transaction.set_rollback(True)
                    return Response({'error': 'Loyalty discount cannot be applied while preserving store minimum profit floor.'}, status=status.HTTP_400_BAD_REQUEST)

                applied_loyalty_milestone = PosLoyaltyMilestone.objects.filter(id=loyalty_eval['unlocked_milestone']['id']).first()
                pos_discount = (pos_discount + loyalty_discount).quantize(Decimal('0.01'))

            # Optional Carry Bag / Packaging Handling Fee
            handling_fee = _to_finite_decimal(request.data.get('handling_fee'), default=Decimal('0.00'))
            if handling_fee is None or handling_fee < Decimal('0.00'):
                transaction.set_rollback(True)
                return Response({'error': 'Invalid handling fee amount.'}, status=status.HTTP_400_BAD_REQUEST)
            handling_fee = handling_fee.quantize(Decimal('0.01'))

            # Optional Cashier Custom Discount (strictly enforce cost-profit floor unless Manager PIN override granted)
            if req_discount_amt is not None and str(req_discount_amt).strip() != '':
                raw_custom = _to_finite_decimal(req_discount_amt)
                if raw_custom is None or raw_custom < Decimal('0.00'):
                    transaction.set_rollback(True)
                    return Response({'error': 'Invalid custom discount amount.'}, status=status.HTTP_400_BAD_REQUEST)
                raw_custom = raw_custom.quantize(Decimal('0.01'))
                if raw_custom > Decimal('0.00'):
                    if applied_loyalty_milestone and loyalty_eval is not None:
                        max_allowed = max(
                            Decimal('0.00'),
                            Decimal(str(loyalty_eval.get('max_safe_discount') or '0.00')) - pos_discount,
                        )
                    else:
                        max_allowed = max(Decimal('0.00'), cart_gross_profit - pos_discount)
                    if raw_custom > max_allowed + Decimal('0.01'):
                        disc_override_ok = False
                        if override_token:
                            try:
                                from accounting.views import consume_manager_override_token
                                ok_d, _ = consume_manager_override_token(override_token, store.id, action='DISCOUNT_OVERRIDE')
                                disc_override_ok = bool(ok_d)
                            except Exception:
                                disc_override_ok = False
                        if disc_override_ok:
                            pos_discount = min(cart_subtotal, pos_discount + raw_custom).quantize(Decimal('0.01'))
                        else:
                            transaction.set_rollback(True)
                            return Response(
                                {
                                    'error': f'Custom discount ₹{raw_custom:.2f} exceeds safe profit margin floor (max allowed: ₹{max_allowed:.2f}). Reduce discount or authorize with Manager PIN.',
                                    'max_safe_discount': float(max_allowed),
                                    'code': 'DISCOUNT_EXCEEDS_MARGIN_FLOOR',
                                },
                                status=status.HTTP_400_BAD_REQUEST,
                            )
                    else:
                        pos_discount = (pos_discount + min(raw_custom, max_allowed)).quantize(Decimal('0.01'))

            # Optional Round-Off Adjustment (strictly finite and bounded)
            round_off = _to_finite_decimal(request.data.get('round_off'), default=Decimal('0.00'))
            if round_off is None or abs(round_off) > Decimal('10.00'):
                transaction.set_rollback(True)
                return Response({'error': 'Invalid round-off adjustment (must be finite and within ₹10.00).'}, status=status.HTTP_400_BAD_REQUEST)
            round_off = round_off.quantize(Decimal('0.01'))

            final_total_amount = max(Decimal('0.00'), cart_subtotal + handling_fee + round_off - pos_discount).quantize(Decimal('0.01'))

            # Evaluate & attach margin-protected Free Promotional Gift for POS walk-in
            apply_pos_gift = str(request.data.get('apply_free_gift', 'true')).lower() not in ('false', '0', 'no')
            req_pos_gift_id = _parse_pos_int(request.data.get('gift_campaign_id'))
            pos_econ_rows = self._build_resolved_cart_economics(order_items)
            pos_gift_oi, applied_pos_gift_camp, pos_gift_cost_total, pos_gift_mrp_savings, pos_gift_err = resolve_and_apply_order_gift(
                store=store,
                channel='OFFLINE',
                cart_items_resolved=pos_econ_rows,
                discount_amount=pos_discount,
                requested_campaign_id=req_pos_gift_id,
                apply_free_gift=apply_pos_gift,
                is_pos=True,
            )
            if pos_gift_err:
                transaction.set_rollback(True)
                return Response({'error': pos_gift_err}, status=status.HTTP_400_BAD_REQUEST)
            if pos_gift_oi:
                order_items.append(pos_gift_oi)
                savings_amount = Decimal(str(savings_amount)) + pos_gift_mrp_savings
                
            ALLOWED_POS_METHODS = {'CASH', 'UPI', 'CARD', 'CHEQUE', 'PAY_LATER'}
            if payments_data:
                if not isinstance(payments_data, list):
                    transaction.set_rollback(True)
                    return Response({'error': 'Invalid payments format.'}, status=status.HTTP_400_BAD_REQUEST)
                sum_payments = Decimal('0.00')
                normalized_payments = []
                for p in payments_data:
                    if not isinstance(p, dict):
                        transaction.set_rollback(True)
                        return Response({'error': 'Invalid payment entry provided.'}, status=status.HTTP_400_BAD_REQUEST)
                    p_amt = _to_finite_decimal(p.get('amount'), default=Decimal('0.00'))
                    if p_amt is None or p_amt < Decimal('0.00') or (final_total_amount > Decimal('0.00') and p_amt <= Decimal('0.00')):
                        transaction.set_rollback(True)
                        return Response({'error': 'Each split payment amount must be a positive finite number.'}, status=status.HTTP_400_BAD_REQUEST)
                    pm_clean = str(p.get('method') or 'CASH').strip().upper()
                    if pm_clean not in ALLOWED_POS_METHODS:
                        transaction.set_rollback(True)
                        return Response({'error': f"Unsupported payment method '{pm_clean}'."}, status=status.HTTP_400_BAD_REQUEST)
                    sum_payments += p_amt
                    normalized_payments.append({
                        'method': pm_clean,
                        'amount': p_amt.quantize(Decimal('0.01')),
                        'transaction_id': p.get('transaction_id'),
                    })
                if abs(sum_payments - final_total_amount) > Decimal('0.05'):
                    transaction.set_rollback(True)
                    return Response({'error': f'Payment sum (₹{sum_payments:.2f}) does not match final payable amount (₹{final_total_amount:.2f}).'}, status=status.HTTP_400_BAD_REQUEST)
                payments_data = normalized_payments
                payment_method_str = 'MIXED' if len(payments_data) > 1 else payments_data[0]['method']
            else:
                pm_clean = str(payment_method or 'CASH').strip().upper()
                if pm_clean not in ALLOWED_POS_METHODS:
                    transaction.set_rollback(True)
                    return Response({'error': f"Unsupported payment method '{pm_clean}'."}, status=status.HTTP_400_BAD_REQUEST)
                payment_method_str = pm_clean
                payments_data = [{'method': pm_clean, 'amount': final_total_amount}]

            # Pre-calculate pay later amount to validate customer credit limit before order creation
            pay_later_amount = Decimal('0.00')
            for p in payments_data:
                meth = p.get('method', 'CASH')
                if meth == 'PAY_LATER':
                    raw_amt = p.get('amount')
                    amt = _to_finite_decimal(raw_amt, default=final_total_amount) or Decimal('0.00')
                    pay_later_amount += amt

            customer_check = None
            if customer_phone or customer_name:
                customer_check = _find_pos_customer(customer_phone, clean_phone, customer_name, lock=False, tenant=store.tenant)

            if pay_later_amount > 0:
                if len(clean_phone) < 7:
                    transaction.set_rollback(True)
                    return Response({
                        'error': 'Valid customer mobile number (at least 7 digits) is required for Pay Later billing (including Split payments with Pay Later).'
                    }, status=status.HTTP_400_BAD_REQUEST)
                if customer_check and customer_check.credit_limit is not None and not credit_override_approved:
                    curr_due = customer_check.total_due if customer_check.total_due is not None else Decimal('0.00')
                    new_due = curr_due + Decimal(str(pay_later_amount))
                    if new_due > customer_check.credit_limit:
                        transaction.set_rollback(True)
                        avail = max(Decimal('0.00'), customer_check.credit_limit - curr_due)
                        return Response({
                            'error': (
                                f"Credit limit exceeded for {customer_check.name}! "
                                f"Credit Limit: ₹{customer_check.credit_limit:.2f}, "
                                f"Current Due: ₹{curr_due:.2f}, "
                                f"New Bill: ₹{pay_later_amount:.2f}. "
                                f"Available Credit Remaining: ₹{avail:.2f}."
                            ),
                            'code': 'CREDIT_LIMIT_EXCEEDED',
                        }, status=status.HTTP_400_BAD_REQUEST)

            final_order_name = customer_name or (customer_check.name if customer_check else (f"Customer {clean_phone[-4:]}" if clean_phone else "Walk-in Customer"))
            norm_p = normalize_phone(customer_phone)
            final_order_phone = norm_p or customer_phone or (customer_check.phone if customer_check else None)

            from ..models import POSShift, PosTerminal
            raw_counter = str(request.data.get('counter_name') or request.data.get('terminal_name') or '').strip()[:50]
            raw_tid = str(request.data.get('terminal_id') or '').strip().upper()
            term_obj = None
            if raw_tid:
                term_obj = PosTerminal.objects.filter(store=store, terminal_id__iexact=raw_tid).first()
            if term_obj is None and raw_counter:
                term_obj = PosTerminal.objects.filter(store=store, name__iexact=raw_counter).first()
            if term_obj is not None:
                if not term_obj.is_active:
                    transaction.set_rollback(True)
                    return Response(
                        {'error': f'Counter "{term_obj.name}" ({term_obj.terminal_id}) is disabled by Admin.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                if (
                    term_obj.lock_to_assigned_cashier
                    and term_obj.assigned_cashier_id
                    and not getattr(request.user, 'is_superuser', False)
                    and str(getattr(request.user, 'role', '')).upper() not in ('ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR')
                    and request.user.id != term_obj.assigned_cashier_id
                ):
                    transaction.set_rollback(True)
                    return Response(
                        {'error': f'Counter "{term_obj.name}" is locked to another cashier.'},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                if not raw_counter:
                    raw_counter = term_obj.name
            active_shift = None
            if raw_counter:
                active_shift = (
                    POSShift.objects.filter(store=store, status='OPEN', counter_name__iexact=raw_counter)
                    .order_by('-opening_time')
                    .first()
                )
            if active_shift is None and getattr(request.user, 'is_authenticated', False):
                active_shift = (
                    POSShift.objects.filter(store=store, status='OPEN', cashier=request.user)
                    .order_by('-opening_time')
                    .first()
                )
            eff_counter = raw_counter or (active_shift.counter_name if active_shift else '')
            if term_obj and term_obj.invoice_prefix_override and not passed_inv:
                invoice_number = f"{term_obj.invoice_prefix_override}-{today.strftime('%Y%m%d')}-{uid_short}"

            order = Order.objects.create(
                tenant=store.tenant,
                user=None,
                cashier=request.user,
                store=store,
                counter_name=eff_counter,
                pos_shift=active_shift,
                order_type='OFFLINE',
                client_bill_id=client_bill_id,
                coupon=applied_pos_coupon,
                customer_name=final_order_name,
                customer_phone=final_order_phone,
                total_amount=final_total_amount,
                handling_fee=handling_fee,
                discount_amount=pos_discount,
                pos_discount_tier=applied_tier if pos_discount > 0 else None,
                loyalty_milestone=applied_loyalty_milestone if loyalty_discount > 0 else None,
                loyalty_discount_amount=loyalty_discount if loyalty_discount > 0 else Decimal('0.00'),
                gift_campaign=applied_pos_gift_camp,
                gift_cost_total=pos_gift_cost_total,
                savings_amount=(Decimal(str(savings_amount)) + pos_discount).quantize(Decimal('0.01')),
                delivery_fee=0,
                payment_method=payment_method_str,
                address_text="Store Walk-in",
                status='DELIVERED',
                delivered_at=timezone.now(),
                invoice_number=invoice_number,
                order_id=order_id
            )
            
            for oi in order_items:
                OrderItem.objects.create(order=order, **oi)
                
            from ..models import OrderPayment
            for p in payments_data:
                raw_amt = p.get('amount')
                amt = float(raw_amt) if raw_amt is not None else float(final_total_amount)
                meth = p.get('method', 'CASH')
                OrderPayment.objects.create(
                    order=order,
                    amount=amt,
                    payment_method=meth,
                    transaction_id=p.get('transaction_id')
                )
                
            previous_due = 0
            customer = None
            loyalty_phone_normalized = normalize_phone(final_order_phone or customer_phone)
            if pay_later_amount > 0 or loyalty_phone_normalized:
                from ..models import PosCustomer, PayLaterLedger
                import time, random
                # Use select_for_update to prevent concurrent PAY_LATER orders exceeding credit limit
                customer = None
                if customer_check and customer_check.id:
                    customer = PosCustomer.objects.select_for_update().filter(id=customer_check.id).first()
                if not customer:
                    customer = _find_pos_customer(customer_phone, clean_phone, customer_name, lock=True, tenant=store.tenant)
                    if customer and customer_phone and bool(re.search(r'[a-zA-Z\u0900-\u097F]', customer.phone)):
                        customer.phone = customer_phone
                        customer.name = customer_name or customer.name
                        customer.save()

                # Re-check credit limit inside atomic block with locked row to prevent race condition
                if pay_later_amount > 0 and customer and customer.credit_limit is not None:
                    curr_due_locked = customer.total_due if customer.total_due is not None else Decimal('0.00')
                    new_due_locked = curr_due_locked + Decimal(str(pay_later_amount))
                    if new_due_locked > customer.credit_limit and not credit_override_approved:
                        avail = max(Decimal('0.00'), customer.credit_limit - curr_due_locked)
                        transaction.set_rollback(True)
                        return Response({
                            'error': (
                                f"Credit limit exceeded for {customer.name}! "
                                f"Credit Limit: ₹{customer.credit_limit:.2f}, "
                                f"Current Due: ₹{curr_due_locked:.2f}, "
                                f"New Bill: ₹{pay_later_amount:.2f}. "
                                f"Available Credit Remaining: ₹{avail:.2f}."
                            ),
                            'code': 'CREDIT_LIMIT_EXCEEDED',
                        }, status=status.HTTP_400_BAD_REQUEST)

                if not customer:
                    if pay_later_amount > 0:
                        transaction.set_rollback(True)
                        return Response(
                            {
                                'error': (
                                    'No registered Pay Later account found for this mobile number. '
                                    'Please create the customer account with full details and credit limit in Customers & Pay Later first.'
                                ),
                                'code': 'PAY_LATER_ACCOUNT_REQUIRED',
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    final_p = clean_phone or customer_phone
                    if not final_p:
                        final_p = f"PL{int(time.time() * 1000) % 10000000000:010d}"
                    final_n = customer_name
                    if not final_n:
                        final_n = f"Customer {final_p[-4:] if len(final_p) >= 4 else final_p}"

                    customer = PosCustomer.objects.create(
                        tenant=store.tenant,
                        phone=final_p,
                        name=final_n
                    )
                else:
                    # Protect master PosCustomer.name from casual POS checkout typos; only fill if blank or auto-generated placeholder
                    existing_nm = str(customer.name or '').strip()
                    if customer_name and (not existing_nm or existing_nm.startswith('Customer ')):
                        customer.name = customer_name
                    if customer_phone and str(customer.phone).startswith('PL') and clean_phone:
                        if not PosCustomer.objects.filter(tenant_id=store.tenant_id, phone=clean_phone).exclude(id=customer.id).exists():
                            customer.phone = clean_phone

                if 'credit_limit' in request.data and (
                    getattr(request.user, 'is_superuser', False)
                    or getattr(request.user, 'role', '') in ['ADMIN', 'CEO', 'MANAGER']
                ):
                    raw_limit = request.data.get('credit_limit')
                    if raw_limit is not None and str(raw_limit).strip() != '' and str(raw_limit).strip().lower() not in ('null', 'none'):
                        limit_dec = _to_finite_decimal(raw_limit)
                        if limit_dec is not None and limit_dec >= Decimal('0.00'):
                            customer.credit_limit = limit_dec

                previous_due = customer.total_due if customer.total_due is not None else Decimal('0.00')
                if pay_later_amount > 0:
                    customer.total_due = previous_due + Decimal(str(pay_later_amount))
                customer.save()

                if pay_later_amount > 0:
                    PayLaterLedger.objects.create(
                        customer=customer,
                        order=order,
                        amount=pay_later_amount,
                        type='DEBIT',
                        description=f'Purchase from POS - Invoice {invoice_number}'
                    )

                if applied_loyalty_milestone and loyalty_discount > Decimal('0.00') and loyalty_eval is not None:
                    net_kept = max(
                        Decimal('0.00'),
                        Decimal(str(loyalty_eval.get('lifetime_net_profit') or '0.00')) - loyalty_discount,
                    )
                    PosLoyaltyRedemption.objects.create(
                        customer=customer,
                        order=order,
                        milestone=applied_loyalty_milestone,
                        milestone_threshold=applied_loyalty_milestone.spend_threshold,
                        discount_applied=loyalty_discount,
                        profit_floor_pct_snapshot=Decimal(str(loyalty_eval.get('min_profit_floor_pct') or '8.00')),
                        lifetime_spend_snapshot=Decimal(str(loyalty_eval.get('combined_spend') or '0.00')),
                        lifetime_profit_kept_snapshot=net_kept,
                        status='APPLIED',
                    )

                sync_customer_loyalty_cache(customer)

        # Auto-dispatch digital bill via server-side WhatsApp Business API (if enabled in Store Settings)
        try:
            if (
                order.store
                and getattr(order.store, 'whatsapp_api_enabled', False)
                and getattr(order.store, 'whatsapp_bill_enabled', False)
                and getattr(order, 'customer_phone', '')
            ):
                from core.tasks import send_order_bill_notification_task
                send_order_bill_notification_task.delay(order.id, 'DELIVERED')
        except Exception:
            pass

        response_data = OrderSerializer(order).data
        response_data['pos_discount_applied'] = float(pos_discount)
        response_data['loyalty_discount_applied'] = float(loyalty_discount)
        if applied_tier and pos_discount > 0:
            response_data['pos_discount_tier_name'] = applied_tier.name
        if applied_loyalty_milestone and loyalty_discount > 0:
            response_data['loyalty_milestone_name'] = applied_loyalty_milestone.name
        if applied_pos_gift_camp and pos_gift_oi:
            response_data['free_gift_applied'] = {
                'campaign_id': applied_pos_gift_camp.id,
                'campaign_name': applied_pos_gift_camp.name,
                'product_id': pos_gift_oi['product'].id,
                'product_name': pos_gift_oi['product_name'],
                'quantity': pos_gift_oi['quantity'],
                'gift_cost_total': float(pos_gift_cost_total),
            }
        if customer:
            response_data['customer_loyalty'] = {
                'lifetime_eligible_spend': float(customer.lifetime_eligible_spend or 0),
                'lifetime_eligible_profit': float(customer.lifetime_eligible_profit or 0),
                'last_milestone_claimed': float(customer.last_milestone_claimed or 0),
            }
        if pay_later_amount > 0 and customer:
            response_data['pay_later_details'] = {
                'previous_due': float(previous_due),
                'current_bill': float(pay_later_amount),
                'total_due': float(previous_due + Decimal(str(pay_later_amount))),
                'credit_limit': float(customer.credit_limit) if customer.credit_limit is not None else None,
                'available_credit': float(customer.available_credit) if customer.available_credit is not None else None,
                'is_credit_exceeded': customer.is_credit_exceeded
            }
        return Response(response_data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='pos_bulk_sync')
    def pos_bulk_sync(self, request):
        """
        Industry-standard offline POS bulk sync endpoint.
        Processes batches of offline orders created during internet outages.
        Guarantees idempotency via unique offline invoice numbers.
        """
        allowed_roles = ['EMPLOYEE', 'STORE_SUPERVISOR', 'ADMIN', 'MANAGER', 'CEO', 'CASHIER']
        if request.user.role not in allowed_roles and not request.user.is_superuser:
            return Response({'error': 'Only authorized store staff can sync offline POS orders.'}, status=status.HTTP_403_FORBIDDEN)

        orders_list = request.data.get('orders', [])
        if not isinstance(orders_list, list) or not orders_list:
            return Response({'error': 'Orders list is required for bulk sync.'}, status=status.HTTP_400_BAD_REQUEST)

        synced = []
        already_synced = []
        failed = []

        for raw_order in orders_list:
            if not isinstance(raw_order, dict):
                continue

            inv_key = raw_order.get('invoice_number') or raw_order.get('offline_id')
            if inv_key:
                from core.utils.stores import parse_store_id
                sync_sid = parse_store_id(raw_order.get('store_id')) or getattr(request.user, 'store_id', None)
                clean_inv_key = str(inv_key).strip()[:50]
                inv_qs = Order.objects.filter(invoice_number=clean_inv_key)
                if sync_sid:
                    inv_qs = inv_qs.filter(store_id=sync_sid)
                existing = inv_qs.first()
                if existing:
                    already_synced.append({
                        'invoice_number': existing.invoice_number,
                        'order_id': existing.id,
                        'total_amount': float(existing.total_amount),
                        'status': 'ALREADY_SYNCED'
                    })
                    continue

            try:
                # Wrap single order payload in a synthetic request and process checkout
                mock_request = type('MockRequest', (), {
                    'user': request.user,
                    'data': raw_order,
                    'method': 'POST'
                })()
                res = self.pos_checkout(mock_request)
                if res.status_code in (200, 201):
                    synced.append({
                        'invoice_number': res.data.get('invoice_number') or inv_key,
                        'order_id': res.data.get('id'),
                        'total_amount': float(res.data.get('total_amount') or 0.0),
                        'status': 'SYNCED'
                    })
                else:
                    err_msg = res.data.get('error') if isinstance(res.data, dict) else 'Checkout rejected'
                    failed.append({
                        'invoice_number': inv_key,
                        'error': err_msg,
                        'status': 'FAILED'
                    })
            except Exception as exc:
                failed.append({
                    'invoice_number': inv_key,
                    'error': str(exc),
                    'status': 'FAILED'
                })

        return Response({
            'total_received': len(orders_list),
            'synced_count': len(synced),
            'already_synced_count': len(already_synced),
            'failed_count': len(failed),
            'synced': synced,
            'already_synced': already_synced,
            'failed': failed
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='employee-verify-payment')
    def employee_verify_payment(self, request, pk=None):
        """POS employee manual payment verification / override endpoint."""
        allowed_roles = ['ADMIN', 'MANAGER', 'CASHIER', 'CEO', 'EMPLOYEE']
        if request.user.role not in allowed_roles and not request.user.is_superuser:
            return Response({'error': 'Only authorized store staff can verify payments.'}, status=status.HTTP_403_FORBIDDEN)

        order = Order.objects.filter(pk=pk).first()
        if not order:
            return Response({'error': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        from core.utils.stores import user_can_access_store
        if order.store_id and not user_can_access_store(request.user, order.store_id):
            return Response({'error': 'You do not have access to this store order.'}, status=status.HTTP_403_FORBIDDEN)
        if order.status != 'PAYMENT_PENDING':
            return Response({'error': 'Order is not awaiting payment.'}, status=status.HTTP_400_BAD_REQUEST)

        razorpay_payment_id = request.data.get('razorpay_payment_id')
        razorpay_order_id = request.data.get('razorpay_order_id')
        razorpay_signature = request.data.get('razorpay_signature')

        # Employee override check for POS
        is_employee_override = request.user.role in allowed_roles and str(request.data.get('override')).lower() == 'true'

        if not is_employee_override:
            if not all([razorpay_payment_id, razorpay_order_id, razorpay_signature]):
                if settings.RAZORPAY_KEY_ID != 'rzp_test_placeholder':
                    return Response({'error': 'Missing payment verification details or unauthorized override'}, status=status.HTTP_400_BAD_REQUEST)

            if settings.RAZORPAY_KEY_ID != 'rzp_test_placeholder':
                if razorpay is None:
                    return Response({'error': 'Razorpay SDK is not installed.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
                try:
                    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
                    client.utility.verify_payment_signature({
                        'razorpay_order_id': razorpay_order_id,
                        'razorpay_payment_id': razorpay_payment_id,
                        'razorpay_signature': razorpay_signature
                    })
                except Exception:
                    return Response({'error': 'Invalid payment signature'}, status=status.HTTP_400_BAD_REQUEST)

        ok, msg, _ = _confirm_order_payment(order.id, razorpay_payment_id)
        if not ok:
            return Response({'error': msg}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'message': 'Payment verified successfully. Order sent to store.'})

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        order_obj = self.get_object()
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_obj.pk)
            if order.status not in ['PENDING', 'PAYMENT_PENDING']:
                return Response({'error': 'Cannot cancel order at this stage'}, status=status.HTTP_400_BAD_REQUEST)

            from users.wallet_service import refund_order_to_wallet_if_applicable

            prior_status = order.status
            pm = str(order.payment_method or '').strip().upper()
            wallet_used = Decimal(str(order.wallet_amount_used or 0))
            online_paid = (prior_status != 'PAYMENT_PENDING') and (pm not in ('COD', 'PAY_LATER', 'WALLET'))

            expected_refund = Decimal('0.00')
            if pm == 'WALLET' or online_paid:
                expected_refund = Decimal(str(order.total_amount or 0))
            elif wallet_used > Decimal('0.00'):
                # Wallet + COD / abandoned Wallet + Razorpay: refund wallet portion immediately
                expected_refund = wallet_used

            allow_online_wallet = str(request.data.get('refund_to_wallet', 'true')).lower() not in ('false', '0', 'no')
            order.status = 'CANCELLED'
            if expected_refund > Decimal('0.00'):
                credited = refund_order_to_wallet_if_applicable(
                    order,
                    expected_refund,
                    prior_order_status=prior_status,
                    category='ORDER_REFUND',
                    reference_id=f'CANCEL_{order.order_id}',
                    description=f'Instant refund for cancelled Order #{order.order_id}',
                    created_by=request.user,
                    allow_online_to_wallet=allow_online_wallet,
                )
                order.refund_amount = expected_refund
                order.refund_status = 'PROCESSED' if credited >= expected_refund else 'PENDING'
            order.save()

            # Rollback reserved inventory via service layer
            for item in order.items.all():
                release_stock(item.product, item.quantity, store=order.store)

            if order.gift_campaign_id:
                gift_camp = PromotionalGiftCampaign.objects.select_for_update().filter(id=order.gift_campaign_id).first()
                if gift_camp and gift_camp.times_redeemed > 0:
                    gift_camp.times_redeemed -= 1
                    gift_camp.save(update_fields=['times_redeemed'])
            
            # Cancel PickTask if exists
            if hasattr(order, 'pick_task'):
                order.pick_task.status = 'CANCELLED'
                order.pick_task.save()
            from ..realtime import broadcast_order_realtime
            transaction.on_commit(lambda o=order: broadcast_order_realtime(o, 'ORDER_CANCELLED'))
                
        return Response({'message': 'Order cancelled and inventory released.'})
