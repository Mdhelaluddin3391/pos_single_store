import re
from decimal import Decimal, ROUND_HALF_UP
from django.db.models import Q, Sum

from .models import (
    Order,
    PayLaterLedger,
    PosCustomer,
    PosLoyaltyMilestone,
    PosLoyaltyRedemption,
)


def _q2(val):
    return Decimal(str(val or '0.00')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def normalize_phone(raw_phone):
    """Strip formatting characters and return digits-only phone if valid (>=7 digits), else ''."""
    if not raw_phone:
        return ''
    raw_str = str(raw_phone).strip()
    if re.search(r'[a-zA-Z\u0900-\u097F]', raw_str):
        return ''
    digits = re.sub(r'[\s\-\(\)\+]', '', raw_str)
    if digits.isdigit() and len(digits) >= 7:
        return digits
    return ''


def is_consignment_vendor(vendor):
    """
    Store-owned stock (vendor is None, WHOLESALER_STOCKIST, COMPANY_DISTRIBUTOR, LOCAL_PRODUCE)
    is eligible for loyalty milestones & gross profit pool.
    Consignment vendor items (CONSIGNMENT_PARTNER) are strictly excluded.
    """
    if not vendor:
        return False
    return getattr(vendor, 'vendor_type', 'CONSIGNMENT_PARTNER') == 'CONSIGNMENT_PARTNER'


def find_loyalty_customer(customer_phone, customer_name=None, lock=False, tenant=None):
    """Find PosCustomer by exact or normalized phone number scoped to tenant (never cross-tenant)."""
    clean_phone = normalize_phone(customer_phone)
    if not clean_phone:
        return None
    qs = PosCustomer.objects.select_for_update() if lock else PosCustomer.objects.all()
    if tenant is not None:
        tid = tenant.id if hasattr(tenant, 'id') else tenant
        qs = qs.filter(tenant_id=tid)
    raw_trimmed = str(customer_phone or '').strip()
    cust = qs.filter(Q(phone=raw_trimmed) | Q(phone=clean_phone)).first()
    if not cust and len(clean_phone) > 10 and clean_phone.startswith('91'):
        cust = qs.filter(phone=clean_phone[-10:]).first()
    return cust


def compute_customer_realized_history(customer, phone=None, tenant=None):
    """
    Compute a customer's realized store-owned lifetime spend, gross profit, and discounts given.

    Rules enforced:
    1. Only OFFLINE (POS) non-cancelled orders linked to this customer/phone count.
    2. Consignment vendor items (vendor_type == 'CONSIGNMENT_PARTNER') are excluded.
    3. Returned item quantities (CustomerReturnExchange action='RETURN') are subtracted.
    4. Pay Later (udhar) portions count ONLY as PayLaterLedger CREDIT payments are realized (FIFO).
    5. Missing/zero item cost_price is treated conservatively as cost = selling_price (0 phantom profit).
    """
    clean_phone = normalize_phone(phone or (customer.phone if customer else ''))
    if not customer and not clean_phone:
        return {
            'realized_spend': Decimal('0.00'),
            'realized_pre_discount_selling': Decimal('0.00'),
            'realized_gross_profit': Decimal('0.00'),
            'realized_discounts_given': Decimal('0.00'),
            'realized_net_profit': Decimal('0.00'),
            'unpaid_pay_later_spend': Decimal('0.00'),
            'orders_count': 0,
            'max_claimed_threshold': Decimal('0.00'),
        }

    phone_variants = set()
    if customer and customer.phone:
        phone_variants.add(str(customer.phone).strip())
        norm_cp = normalize_phone(customer.phone)
        if norm_cp:
            phone_variants.add(norm_cp)
    if clean_phone:
        phone_variants.add(clean_phone)
        if len(clean_phone) > 10 and clean_phone.startswith('91'):
            phone_variants.add(clean_phone[-10:])

    linked_order_ids = set()
    if customer:
        linked_order_ids.update(
            PayLaterLedger.objects.filter(customer=customer, order_id__isnull=False)
            .values_list('order_id', flat=True)
        )
        linked_order_ids.update(
            PosLoyaltyRedemption.objects.filter(customer=customer)
            .values_list('order_id', flat=True)
        )

    phone_list = list(phone_variants)
    if phone_list and linked_order_ids:
        order_q = Q(customer_phone__in=phone_list) | Q(id__in=list(linked_order_ids))
    elif phone_list:
        order_q = Q(customer_phone__in=phone_list)
    elif linked_order_ids:
        order_q = Q(id__in=list(linked_order_ids))
    else:
        order_q = Q(pk__in=[])

    orders_qs = (
        Order.objects.filter(order_q, order_type='OFFLINE')
        .exclude(status='CANCELLED')
    )
    eff_tid = getattr(customer, 'tenant_id', None) or (tenant.id if hasattr(tenant, 'id') else tenant)
    if eff_tid:
        orders_qs = orders_qs.filter(Q(tenant_id=eff_tid) | Q(store__tenant_id=eff_tid))
    orders = list(
        orders_qs.order_by('created_at', 'id')
        .prefetch_related('items__vendor', 'items__customer_returns', 'payments')
    )

    # FIFO Pay Later cash credit pool
    remaining_cash_credits = Decimal('0.00')
    order_return_credits_map = {}
    if customer:
        manual_debits = (
            PayLaterLedger.objects.filter(customer=customer, type='DEBIT', order__isnull=True)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )
        cash_credits = (
            PayLaterLedger.objects.filter(customer=customer, type='CREDIT', order__isnull=True)
            .aggregate(total=Sum('amount'))['total']
            or Decimal('0.00')
        )
        remaining_cash_credits = max(Decimal('0.00'), Decimal(str(cash_credits)) - Decimal(str(manual_debits)))

        for row in (
            PayLaterLedger.objects.filter(customer=customer, type='CREDIT', order__isnull=False)
            .values('order_id')
            .annotate(total=Sum('amount'))
        ):
            order_return_credits_map[row['order_id']] = Decimal(str(row['total'] or '0.00'))

    realized_spend = Decimal('0.00')
    realized_pre_discount_selling = Decimal('0.00')
    realized_gross_profit = Decimal('0.00')
    realized_discounts_given = Decimal('0.00')
    unpaid_pay_later_spend = Decimal('0.00')

    for order in orders:
        payments = list(order.payments.all())
        if payments:
            upfront_paid = sum(
                (Decimal(str(p.amount or 0)) for p in payments if p.payment_method != 'PAY_LATER'),
                Decimal('0.00'),
            )
            order_pl_debit = sum(
                (Decimal(str(p.amount or 0)) for p in payments if p.payment_method == 'PAY_LATER'),
                Decimal('0.00'),
            )
        else:
            # Fallback if OrderPayment rows are absent
            if order.payment_method == 'PAY_LATER':
                upfront_paid = Decimal('0.00')
                order_pl_debit = Decimal(str(order.total_amount or 0))
            else:
                upfront_paid = Decimal(str(order.total_amount or 0))
                order_pl_debit = Decimal('0.00')

        order_ret_credits = order_return_credits_map.get(order.id, Decimal('0.00'))
        net_pl_debit = max(Decimal('0.00'), order_pl_debit - order_ret_credits)
        settled_pl = min(net_pl_debit, remaining_cash_credits)
        remaining_cash_credits -= settled_pl

        net_order_payable = max(Decimal('0.00'), Decimal(str(order.total_amount or 0)) - Decimal(str(order.refund_amount or 0)))
        if net_order_payable <= Decimal('0.00'):
            paid_ratio = Decimal('1.00') if net_pl_debit <= Decimal('0.00') else Decimal('0.00')
        else:
            paid_ratio = min(Decimal('1.00'), (upfront_paid + settled_pl) / net_order_payable)

        elig_selling = Decimal('0.00')
        elig_cost = Decimal('0.00')
        all_kept_selling = Decimal('0.00')

        for oi in order.items.all():
            if oi.is_cancelled:
                continue
            eff_qty = Decimal(str(oi.picked_quantity if oi.picked_quantity is not None else oi.quantity))
            returned_qty = sum(
                (Decimal(str(r.quantity or 0)) for r in oi.customer_returns.all() if r.action == 'RETURN'),
                Decimal('0.00'),
            )
            kept_qty = max(Decimal('0.00'), eff_qty - returned_qty)
            if kept_qty <= Decimal('0.00'):
                continue

            unit_price = Decimal(str(oi.price or 0))
            line_selling = unit_price * kept_qty
            all_kept_selling += line_selling

            if is_consignment_vendor(oi.vendor):
                continue

            unit_cost = Decimal(str(oi.cost_price or 0))
            if unit_cost <= Decimal('0.00'):
                unit_cost = unit_price  # Conservative: no fake profit on missing cost_price

            elig_selling += line_selling
            elig_cost += unit_cost * kept_qty

        if elig_selling <= Decimal('0.00'):
            continue

        order_disc = Decimal(str(order.discount_amount or 0))
        loyalty_disc = Decimal(str(getattr(order, 'loyalty_discount_amount', 0) or 0))
        other_disc = max(Decimal('0.00'), order_disc - loyalty_disc)
        elig_loyalty_disc = min(elig_selling, loyalty_disc)
        elig_other_disc = (
            (other_disc * (elig_selling / all_kept_selling))
            if all_kept_selling > Decimal('0.00')
            else Decimal('0.00')
        )
        total_elig_disc = min(elig_selling, elig_loyalty_disc + elig_other_disc)
        net_elig_spend = max(Decimal('0.00'), elig_selling - total_elig_disc)
        elig_gross_profit = max(Decimal('0.00'), elig_selling - elig_cost)

        realized_spend += net_elig_spend * paid_ratio
        realized_pre_discount_selling += elig_selling * paid_ratio
        realized_gross_profit += elig_gross_profit * paid_ratio
        realized_discounts_given += total_elig_disc * paid_ratio
        if paid_ratio < Decimal('1.00'):
            unpaid_pay_later_spend += net_elig_spend * (Decimal('1.00') - paid_ratio)

    max_claimed = Decimal('0.00')
    if customer:
        redemp_max = (
            PosLoyaltyRedemption.objects.filter(customer=customer, status='APPLIED')
            .order_by('-milestone_threshold')
            .values_list('milestone_threshold', flat=True)
            .first()
        )
        if redemp_max is not None:
            max_claimed = Decimal(str(redemp_max))
        elif PosLoyaltyRedemption.objects.filter(customer=customer).exists():
            max_claimed = Decimal('0.00')
        elif customer.last_milestone_claimed:
            max_claimed = Decimal(str(customer.last_milestone_claimed))

    realized_net_profit = realized_gross_profit - realized_discounts_given

    return {
        'realized_spend': _q2(realized_spend),
        'realized_pre_discount_selling': _q2(realized_pre_discount_selling),
        'realized_gross_profit': _q2(realized_gross_profit),
        'realized_discounts_given': _q2(realized_discounts_given),
        'realized_net_profit': _q2(realized_net_profit),
        'unpaid_pay_later_spend': _q2(unpaid_pay_later_spend),
        'orders_count': len(orders),
        'max_claimed_threshold': _q2(max_claimed),
    }


def sync_customer_loyalty_cache(customer):
    """Recompute and persist cached lifetime spend/profit/claimed fields on PosCustomer."""
    if not customer:
        return None
    hist = compute_customer_realized_history(customer)
    customer.lifetime_eligible_spend = hist['realized_spend']
    customer.lifetime_eligible_profit = hist['realized_net_profit']
    customer.last_milestone_claimed = hist['max_claimed_threshold']
    customer.save(update_fields=[
        'lifetime_eligible_spend',
        'lifetime_eligible_profit',
        'last_milestone_claimed',
        'updated_at',
    ])
    return hist


def get_store_milestones(store):
    """Fetch active milestones for this store (or tenant-scoped global null-store milestones), ordered ascending."""
    qs = PosLoyaltyMilestone.objects.filter(is_active=True)
    if store:
        qs = qs.filter(Q(store=store) | Q(store__isnull=True, tenant_id=store.tenant_id))
    else:
        qs = qs.filter(store__isnull=True)
    return list(qs.order_by('spend_threshold', 'id'))


def evaluate_pos_loyalty(
    *,
    store,
    customer_phone,
    customer_name=None,
    cart_items_resolved=None,
    current_paid_ratio=Decimal('1.00'),
    requested_milestone_id=None,
):
    """
    Evaluate cumulative loyalty milestone eligibility and profit-floor-protected discount suggestion.

    `cart_items_resolved` is a list of dicts:
        {'subtotal': Decimal, 'cost': Decimal, 'is_consignment': bool}

    Returns a rich dict used by both `pos_loyalty_preview` API and `pos_checkout`.
    """
    clean_phone = normalize_phone(customer_phone)
    loyalty_enabled = bool(getattr(store, 'pos_loyalty_enabled', True)) if store else False
    floor_pct = Decimal(str(getattr(store, 'min_profit_floor_pct', Decimal('8.00')) or Decimal('8.00')))
    floor_amount = max(Decimal('0.00'), Decimal(str(getattr(store, 'min_profit_floor_amount', Decimal('0.00')) or Decimal('0.00'))))
    require_zero_due = bool(getattr(store, 'loyalty_require_zero_due', False)) if store else False

    if not clean_phone or not loyalty_enabled:
        return {
            'eligible': False,
            'phone_selected': bool(clean_phone),
            'loyalty_enabled': loyalty_enabled,
            'min_profit_floor_pct': float(floor_pct),
            'min_profit_floor_amount': float(floor_amount),
            'reason': 'Select customer phone number to check milestone benefits.' if not clean_phone else 'Loyalty program disabled for this store.',
            'customer_id': None,
            'customer_due': 0.0,
            'history_spend': 0.0,
            'cart_eligible_subtotal': 0.0,
            'cart_excluded_consignment_subtotal': 0.0,
            'combined_spend': 0.0,
            'unpaid_pay_later_spend': 0.0,
            'lifetime_gross_profit': 0.0,
            'lifetime_discounts_given': 0.0,
            'lifetime_net_profit': 0.0,
            'min_profit_required': 0.0,
            'excess_profit_pool': 0.0,
            'max_safe_discount': 0.0,
            'suggested_discount': 0.0,
            'profit_kept_after_suggested': 0.0,
            'unlocked_milestone': None,
            'next_milestone': None,
            'milestones_roadmap': [],
        }

    customer = find_loyalty_customer(customer_phone, customer_name=customer_name, lock=False)
    hist = compute_customer_realized_history(customer, phone=clean_phone)
    customer_due = _q2(customer.total_due) if customer and customer.total_due is not None else Decimal('0.00')

    cart_items_resolved = cart_items_resolved or []
    cart_elig_subtotal = Decimal('0.00')
    cart_elig_cost = Decimal('0.00')
    cart_consignment_subtotal = Decimal('0.00')

    for item in cart_items_resolved:
        sub = Decimal(str(item.get('subtotal') or '0.00'))
        if item.get('is_consignment'):
            cart_consignment_subtotal += sub
            continue
        cost = Decimal(str(item.get('cost') or '0.00'))
        if cost <= Decimal('0.00') and sub > Decimal('0.00'):
            cost = sub
        cart_elig_subtotal += sub
        cart_elig_cost += cost

    cart_elig_gross_profit = max(Decimal('0.00'), cart_elig_subtotal - cart_elig_cost)
    paid_ratio = max(Decimal('0.00'), min(Decimal('1.00'), Decimal(str(current_paid_ratio))))

    combined_spend = _q2(hist['realized_spend'] + (cart_elig_subtotal * paid_ratio))
    total_pre_disc_selling = hist['realized_pre_discount_selling'] + (cart_elig_subtotal * paid_ratio)
    total_gross_profit = hist['realized_gross_profit'] + (cart_elig_gross_profit * paid_ratio)
    net_profit_before_today = total_gross_profit - hist['realized_discounts_given']

    min_profit_by_pct = _q2(total_pre_disc_selling * (floor_pct / Decimal('100.00')))
    min_profit_required = _q2(max(min_profit_by_pct, floor_amount))
    excess_profit_pool = max(Decimal('0.00'), _q2(net_profit_before_today - min_profit_required))
    max_safe_discount = min(excess_profit_pool, cart_elig_subtotal)
    max_safe_discount = max(Decimal('0.00'), _q2(max_safe_discount))

    milestones = get_store_milestones(store)
    max_claimed = hist['max_claimed_threshold']

    unlocked_candidates = [
        m for m in milestones
        if m.spend_threshold > max_claimed and combined_spend >= m.spend_threshold
    ]

    selected_milestone = None
    if requested_milestone_id:
        for m in unlocked_candidates:
            if m.id == int(requested_milestone_id):
                selected_milestone = m
                break
    elif unlocked_candidates:
        # Highest unlocked unclaimed milestone
        selected_milestone = unlocked_candidates[-1]

    effective_floor_pct = floor_pct
    effective_min_profit_amt = floor_amount
    if selected_milestone:
        m_pct = getattr(selected_milestone, 'min_profit_margin_pct', None)
        if m_pct is not None:
            effective_floor_pct = max(floor_pct, Decimal(str(m_pct)))
        m_amt = getattr(selected_milestone, 'min_profit_amount', None)
        if m_amt is not None and Decimal(str(m_amt)) > Decimal('0.00'):
            effective_min_profit_amt = max(floor_amount, Decimal(str(m_amt)))
        min_profit_by_pct = _q2(total_pre_disc_selling * (effective_floor_pct / Decimal('100.00')))
        min_profit_required = _q2(max(min_profit_by_pct, effective_min_profit_amt))
        excess_profit_pool = max(Decimal('0.00'), _q2(net_profit_before_today - min_profit_required))
        max_safe_discount = max(Decimal('0.00'), _q2(min(excess_profit_pool, cart_elig_subtotal)))

    next_milestone = None
    for m in milestones:
        if m.spend_threshold > max_claimed and (not selected_milestone or m.spend_threshold > selected_milestone.spend_threshold):
            if combined_spend < m.spend_threshold:
                next_milestone = m
                break
    if not next_milestone and selected_milestone:
        # Next target AFTER redeeming selected_milestone
        for m in milestones:
            if m.spend_threshold > selected_milestone.spend_threshold:
                next_milestone = m
                break

    suggested_discount = Decimal('0.00')
    blocked_reason = None

    if require_zero_due and customer_due > Decimal('0.00'):
        blocked_reason = f"Pending credit balance of ₹{customer_due:.2f}. Clear outstanding receivable to redeem milestone discount."
    elif paid_ratio == Decimal('0.00') and cart_elig_subtotal > Decimal('0.00'):
        blocked_reason = "Pay Later bills cannot earn or redeem milestones until paid."
    elif selected_milestone:
        min_cart_req = max(Decimal('0.00'), Decimal(str(getattr(selected_milestone, 'min_cart_amount', 0) or 0)))
        if cart_elig_subtotal <= Decimal('0.00'):
            blocked_reason = "Add store-owned items to apply milestone discount (consignment vendor items excluded)."
        elif min_cart_req > Decimal('0.00') and cart_elig_subtotal < min_cart_req:
            short = _q2(min_cart_req - cart_elig_subtotal)
            blocked_reason = f"Minimum eligible bill of ₹{min_cart_req:.0f} required to redeem {selected_milestone.name} (add ₹{short:.2f} more)."
        elif max_safe_discount <= Decimal('0.00'):
            if min_profit_required == effective_min_profit_amt and effective_min_profit_amt > Decimal('0.00'):
                blocked_reason = f"Lifetime profit (₹{net_profit_before_today:.2f}) is below the ₹{effective_min_profit_amt:.0f} minimum profit floor. Add higher-margin items to unlock discount."
            else:
                blocked_reason = f"Lifetime profit is within the {effective_floor_pct:.0f}% store profit floor. Add higher-margin items to unlock discount."
        else:
            share_pct = Decimal(str(selected_milestone.profit_pool_share_pct or Decimal('100.00')))
            raw_sugg = _q2(excess_profit_pool * (share_pct / Decimal('100.00')))
            if selected_milestone.max_discount_cap is not None:
                raw_sugg = min(raw_sugg, Decimal(str(selected_milestone.max_discount_cap)))
            suggested_discount = min(raw_sugg, max_safe_discount)
            suggested_discount = max(Decimal('0.00'), _q2(suggested_discount))

    roadmap = []
    for m in milestones:
        if m.spend_threshold <= max_claimed:
            m_status = 'CLAIMED'
        elif combined_spend >= m.spend_threshold:
            m_status = 'UNLOCKED'
        else:
            m_status = 'LOCKED'
        roadmap.append({
            'id': m.id,
            'name': m.name,
            'spend_threshold': float(m.spend_threshold),
            'min_cart_amount': float(getattr(m, 'min_cart_amount', 0) or 0),
            'min_profit_margin_pct': float(m.min_profit_margin_pct) if getattr(m, 'min_profit_margin_pct', None) is not None else None,
            'min_profit_amount': float(getattr(m, 'min_profit_amount', 0) or 0),
            'profit_pool_share_pct': float(m.profit_pool_share_pct),
            'max_discount_cap': float(m.max_discount_cap) if m.max_discount_cap is not None else None,
            'status': m_status,
            'remaining_to_unlock': float(max(Decimal('0.00'), _q2(m.spend_threshold - combined_spend))),
        })

    return {
        'eligible': bool(selected_milestone and suggested_discount > Decimal('0.00') and not blocked_reason),
        'phone_selected': True,
        'loyalty_enabled': True,
        'min_profit_floor_pct': float(effective_floor_pct),
        'min_profit_floor_amount': float(effective_min_profit_amt),
        'require_zero_due': require_zero_due,
        'reason': blocked_reason,
        'customer_id': customer.id if customer else None,
        'customer_name': customer.name if customer else (customer_name or ''),
        'customer_due': float(customer_due),
        'history_spend': float(hist['realized_spend']),
        'history_orders_count': hist['orders_count'],
        'unpaid_pay_later_spend': float(hist['unpaid_pay_later_spend']),
        'cart_eligible_subtotal': float(_q2(cart_elig_subtotal)),
        'cart_excluded_consignment_subtotal': float(_q2(cart_consignment_subtotal)),
        'combined_spend': float(combined_spend),
        'lifetime_gross_profit': float(_q2(total_gross_profit)),
        'lifetime_discounts_given': float(_q2(hist['realized_discounts_given'])),
        'lifetime_net_profit': float(_q2(net_profit_before_today)),
        'min_profit_required': float(min_profit_required),
        'excess_profit_pool': float(excess_profit_pool),
        'max_safe_discount': float(max_safe_discount) if not (require_zero_due and customer_due > 0) else 0.0,
        'suggested_discount': float(suggested_discount),
        'profit_kept_after_suggested': float(_q2(net_profit_before_today - suggested_discount)),
        'last_milestone_claimed': float(max_claimed),
        'unlocked_milestone': {
            'id': selected_milestone.id,
            'name': selected_milestone.name,
            'spend_threshold': float(selected_milestone.spend_threshold),
            'min_cart_amount': float(getattr(selected_milestone, 'min_cart_amount', 0) or 0),
            'min_profit_margin_pct': float(selected_milestone.min_profit_margin_pct) if getattr(selected_milestone, 'min_profit_margin_pct', None) is not None else None,
            'min_profit_amount': float(getattr(selected_milestone, 'min_profit_amount', 0) or 0),
            'profit_pool_share_pct': float(selected_milestone.profit_pool_share_pct),
            'max_discount_cap': float(selected_milestone.max_discount_cap) if selected_milestone.max_discount_cap is not None else None,
        } if selected_milestone else None,
        'next_milestone': {
            'id': next_milestone.id,
            'name': next_milestone.name,
            'spend_threshold': float(next_milestone.spend_threshold),
            'remaining_to_unlock': float(max(Decimal('0.00'), _q2(next_milestone.spend_threshold - combined_spend))),
        } if next_milestone else None,
        'milestones_roadmap': roadmap,
    }
