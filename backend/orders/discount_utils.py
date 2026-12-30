"""
Shared discount & savings percentage utilities for POS, receipts, digital bills, and serializers.
"""

from decimal import Decimal


def _to_decimal(val, default=Decimal('0.00')):
    if val is None or val == '':
        return default
    try:
        return Decimal(str(val))
    except Exception:
        return default


def _get_field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def calc_pct(amount, base):
    """Return percentage `(amount / base) * 100` rounded to 1 decimal, clamped to [0, 100]."""
    amt = _to_decimal(amount)
    denom = _to_decimal(base)
    if amt <= Decimal('0') or denom <= Decimal('0'):
        return 0.0
    pct = float((amt / denom) * Decimal('100'))
    pct = min(100.0, round(pct, 1))
    return pct if pct > 0 else 0.0


def format_pct(pct):
    """Format a percentage cleanly without trailing `.0` (e.g. `5%` or `3.5%`)."""
    val = round(float(pct or 0), 1)
    if val <= 0:
        return ""
    if val.is_integer():
        return f"{int(val)}%"
    return f"{val:.1f}%"


def compute_order_discount_metrics(order, explicit_subtotal=None, explicit_total_mrp=None):
    """
    Compute effective discount and total savings percentages for an Order (or serialized dict).
    Never issues extra DB queries; uses prefetched items only if already cached.
    """
    if not order:
        return {
            'discount_pct': 0.0,
            'discount_pct_label': '',
            'savings_pct': 0.0,
            'savings_pct_label': '',
        }

    discount_amt = _to_decimal(_get_field(order, 'discount_amount', 0))
    savings_amt = _to_decimal(_get_field(order, 'savings_amount', 0))
    total_amt = _to_decimal(
        _get_field(order, 'total_amount', None)
        if _get_field(order, 'total_amount', None) is not None
        else _get_field(order, 'payable_amount', 0)
    )
    fees = (
        _to_decimal(_get_field(order, 'delivery_fee', 0))
        + _to_decimal(_get_field(order, 'handling_fee', 0))
        + _to_decimal(_get_field(order, 'delivery_tip', 0))
        + _to_decimal(_get_field(order, 'tax', 0))
    )

    items_subtotal = None
    items_mrp = None

    # Use prefetched items if already loaded in memory to avoid any N+1 queries
    prefetched = getattr(order, '_prefetched_objects_cache', None)
    if isinstance(order, dict) and isinstance(order.get('items'), list):
        active_items = [it for it in order['items'] if not it.get('is_cancelled')]
        if active_items:
            items_subtotal = sum(
                (_to_decimal(it.get('price')) * _to_decimal(it.get('quantity', 1), Decimal('1')) for it in active_items),
                Decimal('0.00'),
            )
            items_mrp = sum(
                (
                    _to_decimal(it.get('mrp') or it.get('price'))
                    * _to_decimal(it.get('quantity', 1), Decimal('1'))
                    for it in active_items
                ),
                Decimal('0.00'),
            )
    elif prefetched and 'items' in prefetched:
        active_items = [it for it in prefetched['items'] if not getattr(it, 'is_cancelled', False)]
        if active_items:
            items_subtotal = sum(
                (_to_decimal(getattr(it, 'price', 0)) * _to_decimal(getattr(it, 'quantity', 1), Decimal('1')) for it in active_items),
                Decimal('0.00'),
            )
            items_mrp = Decimal('0.00')
            for it in active_items:
                qty = _to_decimal(getattr(it, 'quantity', 1), Decimal('1'))
                prod = getattr(it, 'product', None)
                mrp_val = getattr(it, 'mrp', None) or (getattr(prod, 'mrp', None) if prod else None) or getattr(it, 'price', 0)
                items_mrp += _to_decimal(mrp_val) * qty

    if explicit_subtotal is not None:
        pre_discount_subtotal = max(Decimal('0.00'), _to_decimal(explicit_subtotal))
    elif items_subtotal is not None and items_subtotal > Decimal('0.00'):
        pre_discount_subtotal = items_subtotal
    else:
        pre_discount_subtotal = max(Decimal('0.00'), total_amt - fees + discount_amt)

    if explicit_total_mrp is not None:
        total_mrp_base = max(pre_discount_subtotal, _to_decimal(explicit_total_mrp))
    elif items_mrp is not None and items_mrp > Decimal('0.00'):
        total_mrp_base = max(pre_discount_subtotal, items_mrp)
    else:
        total_mrp_base = max(pre_discount_subtotal, total_amt - fees + savings_amt)

    discount_pct = calc_pct(discount_amt, pre_discount_subtotal)
    savings_pct = calc_pct(savings_amt, total_mrp_base)

    return {
        'discount_pct': discount_pct,
        'discount_pct_label': format_pct(discount_pct),
        'savings_pct': savings_pct,
        'savings_pct_label': format_pct(savings_pct),
    }


def apply_order_discount_metrics(data, instance):
    """Attach computed discount and savings percentage fields onto serialized order data."""
    metrics = compute_order_discount_metrics(instance)
    data['discount_percentage'] = metrics['discount_pct']
    data['savings_percentage'] = metrics['savings_pct']
    return data
