import logging
import re
from decimal import Decimal

from django.db import transaction
from django.db.models import Q

try:
    import razorpay
except ImportError:
    razorpay = None

from ..models import Coupon, Order, PickTask, PosCustomer

logger = logging.getLogger(__name__)


def _to_finite_decimal(val, default=None):
    """Parse val into a finite Decimal, returning default if blank or None, or None if invalid/non-finite."""
    if val is None or (isinstance(val, str) and not val.strip()):
        return default
    try:
        d = Decimal(str(val).strip() if isinstance(val, str) else str(val))
        if not d.is_finite():
            return None
        return d
    except (ValueError, TypeError, ArithmeticError):
        return None


def _parse_pos_int(val, default=None):
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _parse_pos_qty(val, default=None):
    """Parse integer or fractional loose-item quantity (e.g. 0.02 kg = 20g, 0.25 kg, 2) into Decimal(3dp)."""
    d = _to_finite_decimal(val, default=None)
    if d is None or d <= Decimal('0'):
        return default
    q = d.quantize(Decimal('0.001'))
    if q <= Decimal('0'):
        return default
    return q


def _finalize_item_mrp_and_commission(product, price, qty, cost_price, item_vendor, comm_rate, comm_amt, v_payout, batch_mrp):
    """Clamp selling price to printed batch/product MRP and keep consignment commission in sync."""
    effective_mrp = batch_mrp or (Decimal(str(product.mrp)) if product.mrp and product.mrp > Decimal('0.00') else price)
    final_price = price
    if final_price > effective_mrp:
        final_price = effective_mrp
        if item_vendor and getattr(item_vendor, 'vendor_type', 'CONSIGNMENT_PARTNER') == 'CONSIGNMENT_PARTNER':
            item_subtotal = Decimal(str(final_price)) * Decimal(str(qty))
            comm_amt = (item_subtotal * (Decimal(str(comm_rate)) / Decimal('100.00'))).quantize(Decimal('0.01'))
            v_payout = item_subtotal - comm_amt
    return final_price, effective_mrp, comm_amt, v_payout


def _find_pos_customer(customer_phone, clean_phone, customer_name, lock=False, tenant=None):
    """Resolve an existing PosCustomer safely scoped to the active tenant without colliding unrelated phones."""
    from ..models import PosCustomer
    qs = PosCustomer.objects.select_for_update() if lock else PosCustomer.objects.all()
    if tenant is not None:
        qs = qs.filter(tenant=tenant)
    cust = None
    if customer_phone:
        cust = qs.filter(Q(phone=customer_phone) | Q(phone=clean_phone)).first()
    if not cust and customer_name:
        if not customer_phone:
            cust = qs.filter(name__iexact=customer_name).first()
        else:
            synthetic_match = qs.filter(name__iexact=customer_name, phone__startswith='PL').first()
            cust = synthetic_match
    if not cust and customer_phone:
        swapped = qs.filter(Q(name=customer_phone) | Q(name=clean_phone)).first()
        if swapped and bool(re.search(r'[a-zA-Z\u0900-\u097F]', swapped.phone)):
            cust = swapped
    return cust


def _confirm_order_payment(order_id, razorpay_payment_id=None):
    """Transition a PAYMENT_PENDING order to PENDING inside an atomic lock with replay protection."""
    from ..models import PickTask, OrderPayment
    from ..realtime import broadcast_order_realtime

    with transaction.atomic():
        locked_order = Order.objects.select_for_update().get(pk=order_id)
        if locked_order.status != 'PAYMENT_PENDING':
            return False, 'Order is not in a payment pending state.', None

        clean_pid = str(razorpay_payment_id or '').strip()
        if clean_pid:
            if OrderPayment.objects.filter(transaction_id=clean_pid).exclude(order=locked_order).exists():
                return False, 'This payment transaction has already been applied to another order.', None

        locked_order.status = 'PENDING'
        locked_order.save(update_fields=['status'])

        if clean_pid:
            online_due = max(
                Decimal('0.00'),
                Decimal(str(locked_order.total_amount or 0)) - Decimal(str(locked_order.wallet_amount_used or 0)),
            )
            OrderPayment.objects.get_or_create(
                order=locked_order,
                transaction_id=clean_pid,
                defaults={
                    'amount': online_due,
                    'payment_method': 'RAZORPAY',
                },
            )

        PickTask.objects.get_or_create(order=locked_order)

        def _after_commit():
            broadcast_order_realtime(locked_order, 'NEW_ORDER')
            try:
                from core.tasks import send_order_bill_notification_task
                send_order_bill_notification_task.delay(locked_order.id, 'CONFIRMED')
            except Exception:
                pass

        transaction.on_commit(_after_commit)
        return True, 'Payment verified successfully. Order confirmed.', locked_order


def _resolve_coupon_discount(coupon_code, store, subtotal):
    """
    Validate and compute tenant-isolated coupon discount for `store` and `subtotal`.
    Clamps calculated discount to `subtotal`.
    Returns `(discount_amount: Decimal, coupon_obj_or_None, error_message_or_None)`.
    """
    from ..models import Coupon

    clean_code = str(coupon_code or '').strip()
    if not clean_code:
        return Decimal('0.00'), None, None
    qs = Coupon.objects.filter(code__iexact=clean_code)
    if store is not None:
        qs = qs.filter(Q(store=store) | Q(store__isnull=True, tenant_id=store.tenant_id))
    else:
        qs = qs.filter(store__isnull=True)
    coupon = qs.order_by('-store_id').first()
    if not coupon:
        return Decimal('0.00'), None, f"Coupon '{clean_code}' is invalid or not applicable for this store."
    if not coupon.is_valid():
        return Decimal('0.00'), None, f"Coupon '{coupon.code}' has expired or is inactive."
    sub_dec = Decimal(str(subtotal or '0.00'))
    if sub_dec < Decimal(str(coupon.min_order_amount or 0)):
        return Decimal('0.00'), None, f"Minimum order of ₹{coupon.min_order_amount} is required for coupon '{coupon.code}'."
    if coupon.discount_type == 'PERCENTAGE':
        calc = (sub_dec * Decimal(str(coupon.discount_value))) / Decimal('100')
        if coupon.max_discount_amount:
            calc = min(calc, Decimal(str(coupon.max_discount_amount)))
    else:
        calc = Decimal(str(coupon.discount_value))
    calc = max(Decimal('0.00'), min(sub_dec, calc)).quantize(Decimal('0.01'))
    return calc, coupon, None
