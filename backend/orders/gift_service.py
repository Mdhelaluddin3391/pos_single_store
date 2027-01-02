from decimal import Decimal
from django.db.models import F, Q
from django.utils import timezone

from .loyalty_service import is_consignment_vendor
from .models import PromotionalGiftCampaign


def _dec(val, default='0.00'):
    try:
        if val is None or val == '':
            return Decimal(default)
        d = Decimal(str(val))
        return d if d.is_finite() else Decimal(default)
    except Exception:
        return Decimal(default)


def _compute_order_economics(cart_items_resolved, discount_amount=Decimal('0.00')):
    """
    Compute exact pre-gift subtotal, store gross profit (store own margin + consignment commission),
    net payable revenue after discounts, and net profit before gift deduction.
    """
    paid_subtotal = Decimal('0.00')
    paid_profit = Decimal('0.00')

    for item in (cart_items_resolved or []):
        sub = _dec(item.get('subtotal'), '0.00')
        paid_subtotal += sub
        if item.get('is_consignment'):
            paid_profit += _dec(item.get('commission_amount'), '0.00')
        else:
            cost = _dec(item.get('cost'), '0.00')
            paid_profit += (sub - cost)

    disc = max(Decimal('0.00'), _dec(discount_amount, '0.00'))
    net_bill_revenue = max(Decimal('0.00'), paid_subtotal - disc).quantize(Decimal('0.01'))
    net_profit_before_gift = (paid_profit - disc).quantize(Decimal('0.01'))
    return paid_subtotal.quantize(Decimal('0.01')), net_bill_revenue, net_profit_before_gift


def _build_product_image_url(product, request=None):
    if not product:
        return None
    img = getattr(product, 'effective_image', None) or getattr(product, 'image_primary', None)
    if img:
        return request.build_absolute_uri(img.url) if request else img.url
    return None


def _resolve_gift_products_meta(campaigns, store, request=None):
    """Bulk-resolve stock, store price/MRP, and cost price for candidate gift products."""
    from catalog.pricing_services import resolve_store_product_and_price
    from inventory.services import get_available_stock, get_pos_cost_map

    products = [c.gift_product for c in campaigns if getattr(c, 'gift_product', None) is not None]
    if not products:
        return {}

    selling_map = {}
    stock_map = {}
    mrp_map = {}
    for p in products:
        _, eff_price, _ = resolve_store_product_and_price(
            p, store=store, fallback_any_store=True, create_child_if_live=False
        )
        mrp_val = _dec(getattr(p, 'mrp', 0), '0.00')
        ref_price = _dec(eff_price, '0.00') or mrp_val
        selling_map[p.id] = float(ref_price)
        mrp_map[p.id] = mrp_val if mrp_val > Decimal('0.00') else ref_price
        stock_map[p.id] = get_available_stock(p, store=store, lock=False)

    cost_map = get_pos_cost_map(products, selling_map, store=store, return_batches=False)

    meta = {}
    for p in products:
        unit_cost = _dec(cost_map.get(p.id), '0.00')
        if unit_cost <= Decimal('0.00'):
            ref_p = _dec(selling_map.get(p.id), '0.00')
            unit_cost = (ref_p * Decimal('0.80')).quantize(Decimal('0.01'))
        meta[p.id] = {
            'unit_cost': unit_cost.quantize(Decimal('0.01')),
            'mrp': mrp_map.get(p.id, Decimal('0.00')).quantize(Decimal('0.01')),
            'available_stock': stock_map.get(p.id, Decimal('0.000')),
            'image_url': _build_product_image_url(p, request=request),
        }
    return meta


def evaluate_promotional_gifts(
    *,
    store,
    channel,
    cart_items_resolved,
    discount_amount=Decimal('0.00'),
    requested_campaign_id=None,
    subtract_cart_stock=True,
    request=None,
):
    """
    Evaluate all active PromotionalGiftCampaigns for a store & channel ('ONLINE' or 'OFFLINE')
    with strict per-order profit-margin floor enforcement AFTER discounts and gift cost.
    """
    ch = str(channel or 'OFFLINE').strip().upper()
    if ch not in ('ONLINE', 'OFFLINE'):
        ch = 'OFFLINE'

    paid_subtotal, net_bill_revenue, net_profit_before_gift = _compute_order_economics(
        cart_items_resolved, discount_amount=discount_amount
    )

    now = timezone.now()
    qs = (
        PromotionalGiftCampaign.objects.filter(
            is_active=True,
            channel__in=[ch, 'BOTH'],
            valid_from__lte=now,
        )
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=now))
        .filter(Q(max_redemptions_total__isnull=True) | Q(times_redeemed__lt=F('max_redemptions_total')))
        .select_related('gift_product', 'store')
        .order_by('-priority', '-id')
    )
    if store is not None:
        if hasattr(PromotionalGiftCampaign, 'tenant_id') and getattr(store, 'tenant_id', None):
            qs = qs.filter(Q(store_id=store.id) | Q(store__isnull=True, tenant_id=store.tenant_id))
        else:
            qs = qs.filter(Q(store_id=store.id) | Q(store__isnull=True, gift_product__tenant_id=store.tenant_id))
    else:
        qs = qs.filter(store__isnull=True)

    campaigns = list(qs)
    if not campaigns:
        return {
            'eligible_gifts': [],
            'best_gift': None,
            'near_miss_gift': None,
            'blocked_gifts': [],
            'paid_subtotal': float(paid_subtotal),
            'net_bill_revenue': float(net_bill_revenue),
            'net_profit_before_gift': float(net_profit_before_gift),
        }

    allowed_statuses = ('LIVE', 'POS_ONLY') if ch == 'OFFLINE' else ('LIVE',)
    meta_map = _resolve_gift_products_meta(campaigns, store, request=request)

    cart_qty_by_pid = {}
    if subtract_cart_stock:
        for row in (cart_items_resolved or []):
            r_pid = row.get('product_id')
            if r_pid:
                cart_qty_by_pid[r_pid] = cart_qty_by_pid.get(r_pid, Decimal('0.000')) + _dec(row.get('quantity'), '0.000')

    eligible_gifts = []
    blocked_gifts = []
    requested_match = None

    for c in campaigns:
        prod = c.gift_product
        if not prod or not prod.is_active or prod.sku_status not in allowed_statuses:
            continue
        if ch == 'ONLINE' and getattr(prod, 'is_loose_item', False):
            continue

        pmeta = meta_map.get(prod.id, {})
        avail_stock = _dec(pmeta.get('available_stock'), '0.000') - cart_qty_by_pid.get(prod.id, Decimal('0.000'))
        if avail_stock < Decimal('0.000'):
            avail_stock = Decimal('0.000')
        gift_qty = int(c.gift_quantity or 1)
        unit_cost = _dec(pmeta.get('unit_cost'), '0.00')
        gift_mrp = _dec(pmeta.get('mrp'), '0.00')
        gift_total_cost = (unit_cost * Decimal(gift_qty)).quantize(Decimal('0.01'))

        min_order = _dec(c.min_order_amount, '0.00')
        target_pct = max(Decimal('0.00'), _dec(c.target_profit_margin_pct, '0.00'))
        min_profit_amt = max(Decimal('0.00'), _dec(getattr(c, 'min_profit_amount', 0), '0.00'))

        remaining_profit = (net_profit_before_gift - gift_total_cost).quantize(Decimal('0.01'))
        required_profit_by_pct = (net_bill_revenue * (target_pct / Decimal('100.00'))).quantize(Decimal('0.01'))
        required_profit = max(required_profit_by_pct, min_profit_amt).quantize(Decimal('0.01'))
        projected_margin_pct = (
            round(float((remaining_profit / net_bill_revenue) * Decimal('100.00')), 2)
            if net_bill_revenue > Decimal('0.00')
            else 0.0
        )

        in_stock = avail_stock >= Decimal(gift_qty)
        meets_min_order = paid_subtotal >= min_order
        meets_margin_pct = remaining_profit >= required_profit_by_pct
        meets_min_profit_amt = remaining_profit >= min_profit_amt
        meets_margin = (
            net_bill_revenue > Decimal('0.00')
            and remaining_profit > Decimal('0.00')
            and meets_margin_pct
            and meets_min_profit_amt
        )

        profit_shortfall = max(Decimal('0.00'), (required_profit - remaining_profit).quantize(Decimal('0.01')))
        min_order_shortfall = max(Decimal('0.00'), (min_order - paid_subtotal).quantize(Decimal('0.01')))

        blocked_reason = None
        if not in_stock:
            blocked_reason = f"Gift item '{prod.name}' is currently out of stock."
        elif not meets_min_order:
            blocked_reason = f"Add ₹{min_order_shortfall:.2f} more to reach ₹{min_order:.0f} minimum order for '{c.name}'."
        elif not meets_min_profit_amt and (required_profit == min_profit_amt or remaining_profit < min_profit_amt):
            blocked_reason = (
                f"Profit after gift (₹{remaining_profit:.2f}) is below minimum ₹{min_profit_amt:.0f} profit floor "
                f"(need ₹{profit_shortfall:.2f} more profit)."
            )
        elif not meets_margin:
            blocked_reason = (
                f"Profit margin after gift ({projected_margin_pct:.1f}%) is below "
                f"{target_pct:.1f}% target margin (need ₹{profit_shortfall:.2f} more profit)."
            )

        entry = {
            'campaign_id': c.id,
            'campaign_name': c.name,
            'description': c.description or '',
            'channel': c.channel,
            'auto_apply': bool(c.auto_apply),
            'priority': int(c.priority or 0),
            'gift_product_id': prod.id,
            'gift_product_name': prod.name,
            'gift_product_sku': prod.sku or prod.barcode,
            'gift_quantity': gift_qty,
            'gift_mrp': float(gift_mrp),
            'gift_total_value': float((gift_mrp * Decimal(gift_qty)).quantize(Decimal('0.01'))),
            'gift_unit_cost': float(unit_cost),
            'gift_total_cost': float(gift_total_cost),
            'gift_image': pmeta.get('image_url'),
            'min_order_amount': float(min_order),
            'target_profit_margin_pct': float(target_pct),
            'min_profit_amount': float(min_profit_amt),
            'required_profit_by_pct': float(required_profit_by_pct),
            'projected_margin_pct': projected_margin_pct,
            'remaining_profit': float(remaining_profit),
            'required_profit': float(required_profit),
            'profit_shortfall': float(profit_shortfall),
            'min_order_shortfall': float(min_order_shortfall),
            'in_stock': in_stock,
            'eligible': bool(in_stock and meets_min_order and meets_margin),
            'blocked_reason': blocked_reason,
        }

        if requested_campaign_id and int(c.id) == int(requested_campaign_id):
            requested_match = entry

        if entry['eligible']:
            eligible_gifts.append(entry)
        else:
            blocked_gifts.append(entry)

    # Sort best gift by priority desc, then highest customer value
    eligible_gifts.sort(key=lambda g: (g['priority'], g['gift_total_value']), reverse=True)
    best_gift = eligible_gifts[0] if eligible_gifts else None

    near_miss = None
    in_stock_blocked = [g for g in blocked_gifts if g['in_stock']]
    if not best_gift and in_stock_blocked:
        in_stock_blocked.sort(key=lambda g: (g['min_order_shortfall'] + g['profit_shortfall']))
        near_miss = in_stock_blocked[0]

    return {
        'eligible_gifts': eligible_gifts,
        'best_gift': best_gift,
        'near_miss_gift': near_miss,
        'blocked_gifts': blocked_gifts,
        'requested_match': requested_match,
        'paid_subtotal': float(paid_subtotal),
        'net_bill_revenue': float(net_bill_revenue),
        'net_profit_before_gift': float(net_profit_before_gift),
    }


def resolve_and_apply_order_gift(
    *,
    store,
    channel,
    cart_items_resolved,
    discount_amount=Decimal('0.00'),
    requested_campaign_id=None,
    apply_free_gift=True,
    is_pos=False,
):
    """
    Atomically validate, lock campaign & gift stock, reserve/deduct gift inventory, and build the ₹0.00
    OrderItem payload inside an active transaction.atomic() block.

    Returns: (gift_order_item_dict_or_None, locked_campaign_or_None, gift_cost_total, gift_mrp_savings, error_message_or_None)
    """
    from catalog.models import Product
    from inventory.services import get_available_stock, get_pos_cost_map, handle_pick_adjustment, reserve_stock

    if not apply_free_gift and not requested_campaign_id:
        return None, None, Decimal('0.00'), Decimal('0.00'), None

    eval_res = evaluate_promotional_gifts(
        store=store,
        channel=channel,
        cart_items_resolved=cart_items_resolved,
        discount_amount=discount_amount,
        requested_campaign_id=requested_campaign_id,
        subtract_cart_stock=False,
    )

    chosen = None
    if requested_campaign_id:
        chosen = eval_res.get('requested_match')
        if not chosen:
            return None, None, Decimal('0.00'), Decimal('0.00'), 'Selected promotional free gift campaign is inactive or unavailable.'
        if not chosen.get('eligible'):
            return None, None, Decimal('0.00'), Decimal('0.00'), chosen.get('blocked_reason') or 'Order does not meet target margin for selected free gift.'
    else:
        auto_eligible = [g for g in eval_res.get('eligible_gifts', []) if g.get('auto_apply')]
        chosen = auto_eligible[0] if auto_eligible else None

    if not chosen:
        return None, None, Decimal('0.00'), Decimal('0.00'), None

    now = timezone.now()
    campaign = (
        PromotionalGiftCampaign.objects.select_for_update()
        .select_related('gift_product')
        .filter(id=chosen['campaign_id'], is_active=True, valid_from__lte=now)
        .filter(Q(valid_to__isnull=True) | Q(valid_to__gte=now))
        .first()
    )
    if not campaign:
        if requested_campaign_id:
            return None, None, Decimal('0.00'), Decimal('0.00'), 'Promotional gift campaign is no longer active.'
        return None, None, Decimal('0.00'), Decimal('0.00'), None

    if campaign.max_redemptions_total is not None and campaign.times_redeemed >= campaign.max_redemptions_total:
        if requested_campaign_id:
            return None, None, Decimal('0.00'), Decimal('0.00'), 'Promotional gift campaign redemption limit has been reached.'
        return None, None, Decimal('0.00'), Decimal('0.00'), None

    gift_prod = Product.objects.get(id=campaign.gift_product_id)
    gift_qty = int(campaign.gift_quantity or 1)
    avail = get_available_stock(gift_prod, store=store, lock=True)
    if avail < gift_qty:
        if requested_campaign_id:
            return None, None, Decimal('0.00'), Decimal('0.00'), f"Free gift '{gift_prod.name}' just went out of stock."
        return None, None, Decimal('0.00'), Decimal('0.00'), None

    gift_unit_cost = _dec(chosen.get('gift_unit_cost'), '0.00').quantize(Decimal('0.01'))
    gift_mrp = _dec(chosen.get('gift_mrp'), '0.00').quantize(Decimal('0.01'))
    gift_cost_total = (gift_unit_cost * Decimal(gift_qty)).quantize(Decimal('0.01'))
    gift_mrp_savings = (gift_mrp * Decimal(gift_qty)).quantize(Decimal('0.01'))

    # Re-verify profit margin % AND rupee profit floor under locked state BEFORE reserving stock!
    _, net_bill_revenue, net_profit_before_gift = _compute_order_economics(
        cart_items_resolved, discount_amount=discount_amount
    )
    target_pct = max(Decimal('0.00'), _dec(campaign.target_profit_margin_pct, '0.00'))
    min_profit_amt = max(Decimal('0.00'), _dec(getattr(campaign, 'min_profit_amount', 0), '0.00'))
    remaining_profit = (net_profit_before_gift - gift_cost_total).quantize(Decimal('0.01'))
    required_profit_by_pct = (net_bill_revenue * (target_pct / Decimal('100.00'))).quantize(Decimal('0.01'))
    required_profit = max(required_profit_by_pct, min_profit_amt).quantize(Decimal('0.01'))
    if net_bill_revenue <= Decimal('0.00') or remaining_profit <= Decimal('0.00') or remaining_profit < required_profit:
        if requested_campaign_id:
            if remaining_profit < min_profit_amt:
                msg = f"Order profit (₹{remaining_profit:.2f}) falls below the ₹{min_profit_amt:.0f} minimum profit floor after deducting gift cost."
            else:
                msg = f"Order profit falls below the {target_pct:.1f}% target margin floor after deducting gift cost."
            return None, None, Decimal('0.00'), Decimal('0.00'), msg
        return None, None, Decimal('0.00'), Decimal('0.00'), None

    reserve_stock(gift_prod, gift_qty, store=store)
    if is_pos:
        handle_pick_adjustment(gift_prod, gift_qty, store=store)

    campaign.times_redeemed = int(campaign.times_redeemed or 0) + 1
    campaign.save(update_fields=['times_redeemed'])

    gift_oi = {
        'product': gift_prod,
        'product_name': gift_prod.name,
        'price': Decimal('0.00'),
        'cost_price': gift_unit_cost,
        'quantity': gift_qty,
        **({'picked_quantity': gift_qty} if is_pos else {}),
        'is_exchangeable': False,
        'is_free_gift': True,
        'vendor': None,
        'commission_rate': Decimal('0.00'),
        'commission_amount': Decimal('0.00'),
        'vendor_payout': Decimal('0.00'),
        'is_vendor_settled': False,
    }
    return gift_oi, campaign, gift_cost_total, gift_mrp_savings, None
