import calendar
import re
from datetime import datetime
from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

CASH_EXPENSE_MODES = ('CASH_DRAWER', 'CASH', 'PETTY_CASH', 'STAFF_PAID')
SAFE_EXPENSE_MODES = ('STORE_SAFE',)
BANK_EXPENSE_MODES = ('BANK_TRANSFER', 'UPI', 'CHEQUE', 'ONLINE', 'OTHER')
ONLINE_ORDER_PAYMENT_KEYS = (
    'UPI', 'CARD', 'ONLINE', 'RAZORPAY', 'NET_BANKING', 'NETBANKING',
    'BANK_TRANSFER', 'NEFT', 'IMPS', 'RTGS', 'CHEQUE', 'GIFT_CARD',
)


def compute_opening_safe_balance(store, before_date, channel='CONSOLIDATED'):
    """Carry forward cumulative Store Safe (Cash Vault) balance strictly prior to `before_date`."""
    from core.models import CashBankTransfer, StoreExpense

    tr_qs = CashBankTransfer.objects.filter(transfer_date__lt=before_date)
    if store:
        tr_qs = tr_qs.filter(Q(store=store) | Q(store__isnull=True))
    bal = Decimal('0.00')
    for tr in tr_qs:
        amt = allocate_amount_for_channel(tr.amount, tr, channel)
        if amt <= Decimal('0.00'):
            continue
        if tr.transfer_type in ('SAFE_DROP', 'BANK_TO_SAFE'):
            bal += amt
        elif tr.transfer_type in ('SAFE_TO_BANK', 'SAFE_TO_DRAWER'):
            bal -= amt
        elif tr.transfer_type == 'CAPITAL_ADDED' and tr.account_mode == 'STORE_SAFE':
            bal += amt
        elif tr.transfer_type == 'OWNER_DRAWING' and tr.account_mode == 'STORE_SAFE':
            bal -= amt

    exp_qs = StoreExpense.objects.filter(
        payment_mode__in=SAFE_EXPENSE_MODES, paid_amount__gt=0
    ).filter(
        Q(paid_date__lt=before_date) | Q(paid_date__isnull=True, expense_date__lt=before_date)
    )
    if store:
        exp_qs = exp_qs.filter(Q(store=store) | Q(store__isnull=True))
    for exp in exp_qs:
        amt = allocate_amount_for_channel(exp.paid_amount, exp, channel)
        if amt > Decimal('0.00'):
            bal -= amt
    return bal.quantize(Decimal('0.01'))


def get_month_bounds(period):
    """Return (start_dt, end_date, next_start_dt) in the active timezone for YYYY-MM."""
    period_str = str(period or '').strip()
    if not re.fullmatch(r'\d{4}-\d{2}', period_str):
        raise ValueError(f"Invalid billing period '{period}'. Expected YYYY-MM.")
    y, m = map(int, period_str.split('-'))
    if not (1 <= m <= 12):
        raise ValueError(f"Invalid month '{m}' in billing period '{period}'.")
    _, last_day = calendar.monthrange(y, m)
    start_dt = timezone.make_aware(datetime(y, m, 1, 0, 0, 0))
    end_date = datetime(y, m, last_day).date()
    next_start_dt = timezone.make_aware(
        datetime(y + 1, 1, 1, 0, 0, 0) if m == 12 else datetime(y, m + 1, 1, 0, 0, 0)
    )
    return start_dt, end_date, next_start_dt


def allocate_amount_for_channel(amount, obj, book_channel='CONSOLIDATED'):
    """
    Exact channel allocation helper avoiding both falsy-zero bugs (0% online split)
    and rounding drift so ONLINE + POS == CONSOLIDATED for every rupee.
    """
    amt = Decimal(str(amount or 0)).quantize(Decimal('0.01'))
    if amt <= Decimal('0.00'):
        return Decimal('0.00')
    bc = (book_channel or 'CONSOLIDATED').upper()
    if bc == 'CONSOLIDATED':
        return amt
    obj_ch = (getattr(obj, 'channel', 'SHARED') or 'SHARED').upper()
    if obj_ch == bc:
        return amt
    if obj_ch in ('ONLINE', 'POS') and obj_ch != bc:
        return Decimal('0.00')
    # A single-channel store owns 100% of its own SHARED expenses/transfers/payroll (never drop 50% into a nonexistent channel)
    obj_store = getattr(obj, 'store', None)
    st_type = (getattr(obj_store, 'store_type', '') or '').upper() if obj_store else ''
    if bc == 'POS' and st_type in ('SUPER_STORE', 'RETAIL_STORE'):
        return amt
    if bc == 'ONLINE' and st_type == 'DARK_STORE':
        return amt
    raw_pct = getattr(obj, 'online_split_pct', None)
    split_pct = Decimal('50.00') if raw_pct is None else Decimal(str(raw_pct))
    split_pct = max(Decimal('0.00'), min(Decimal('100.00'), split_pct))
    online_part = (amt * split_pct / Decimal('100.00')).quantize(Decimal('0.01'))
    if bc == 'ONLINE':
        return online_part
    return (amt - online_part).quantize(Decimal('0.01'))


def expense_channel_weight(exp, book_channel='CONSOLIDATED'):
    """Return multiplier (0..1) for allocating a StoreExpense/Transfer/Payroll into ONLINE, POS, or CONSOLIDATED."""
    bc = (book_channel or 'CONSOLIDATED').upper()
    if bc == 'CONSOLIDATED':
        return Decimal('1.00')
    exp_ch = (getattr(exp, 'channel', 'SHARED') or 'SHARED').upper()
    if exp_ch == bc:
        return Decimal('1.00')
    if exp_ch in ('ONLINE', 'POS') and exp_ch != bc:
        return Decimal('0.00')
    exp_store = getattr(exp, 'store', None)
    st_type = (getattr(exp_store, 'store_type', '') or '').upper() if exp_store else ''
    if bc == 'POS' and st_type in ('SUPER_STORE', 'RETAIL_STORE'):
        return Decimal('1.00')
    if bc == 'ONLINE' and st_type == 'DARK_STORE':
        return Decimal('1.00')
    raw_pct = getattr(exp, 'online_split_pct', None)
    split_pct = Decimal('50.00') if raw_pct is None else Decimal(str(raw_pct))
    split_pct = max(Decimal('0.00'), min(Decimal('100.00'), split_pct))
    if bc == 'ONLINE':
        return (split_pct / Decimal('100.00')).quantize(Decimal('0.0001'))
    return ((Decimal('100.00') - split_pct) / Decimal('100.00')).quantize(Decimal('0.0001'))


def summarize_transfers(store, start_date, end_date, channel='CONSOLIDATED'):
    """Aggregate Contra Transfers, Safe Drops, Owner Drawings, and Capital Additions for a date window."""
    from core.models import CashBankTransfer

    qs = CashBankTransfer.objects.filter(transfer_date__gte=start_date, transfer_date__lte=end_date)
    if store:
        qs = qs.filter(Q(store=store) | Q(store__isnull=True))
    ch = (channel or 'CONSOLIDATED').upper()

    totals = {
        'cash_to_bank': Decimal('0.00'),
        'bank_to_cash': Decimal('0.00'),
        'safe_drops': Decimal('0.00'),
        'safe_to_bank': Decimal('0.00'),
        'safe_to_drawer': Decimal('0.00'),
        'bank_to_safe': Decimal('0.00'),
        'owner_drawings_cash': Decimal('0.00'),
        'owner_drawings_safe': Decimal('0.00'),
        'owner_drawings_bank': Decimal('0.00'),
        'owner_drawings_total': Decimal('0.00'),
        'capital_cash': Decimal('0.00'),
        'capital_safe': Decimal('0.00'),
        'capital_bank': Decimal('0.00'),
        'safe_net_change': Decimal('0.00'),
        'by_purpose': [],
    }
    purpose_map = {}

    for tr in qs:
        amt = allocate_amount_for_channel(tr.amount, tr, ch)
        if amt <= Decimal('0.00'):
            continue
        if tr.transfer_type == 'CASH_TO_BANK':
            totals['cash_to_bank'] += amt
        elif tr.transfer_type == 'BANK_TO_CASH':
            totals['bank_to_cash'] += amt
        elif tr.transfer_type == 'SAFE_DROP':
            totals['safe_drops'] += amt
        elif tr.transfer_type == 'SAFE_TO_BANK':
            totals['safe_to_bank'] += amt
        elif tr.transfer_type == 'SAFE_TO_DRAWER':
            totals['safe_to_drawer'] += amt
        elif tr.transfer_type == 'BANK_TO_SAFE':
            totals['bank_to_safe'] += amt
        elif tr.transfer_type == 'OWNER_DRAWING':
            if tr.account_mode == 'BANK':
                totals['owner_drawings_bank'] += amt
            elif tr.account_mode == 'STORE_SAFE':
                totals['owner_drawings_safe'] += amt
            else:
                totals['owner_drawings_cash'] += amt
        elif tr.transfer_type == 'CAPITAL_ADDED':
            if tr.account_mode == 'BANK':
                totals['capital_bank'] += amt
            elif tr.account_mode == 'STORE_SAFE':
                totals['capital_safe'] += amt
            else:
                totals['capital_cash'] += amt

        if tr.transfer_type in ('SAFE_DROP', 'SAFE_TO_BANK', 'SAFE_TO_DRAWER', 'BANK_TO_SAFE', 'OWNER_DRAWING', 'CASH_TO_BANK', 'BANK_TO_CASH'):
            pkey = tr.purpose_category or 'OTHER'
            if pkey not in purpose_map:
                purpose_map[pkey] = {
                    'purpose_category': pkey,
                    'purpose_label': tr.get_purpose_category_display(),
                    'total_amount': Decimal('0.00'),
                    'count': 0,
                }
            purpose_map[pkey]['total_amount'] += amt
            purpose_map[pkey]['count'] += 1

    totals['owner_drawings_total'] = (
        totals['owner_drawings_cash'] + totals['owner_drawings_safe'] + totals['owner_drawings_bank']
    )
    totals['safe_net_change'] = (
        totals['safe_drops']
        + totals['bank_to_safe']
        + totals['capital_safe']
        - totals['safe_to_bank']
        - totals['safe_to_drawer']
        - totals['owner_drawings_safe']
    )
    totals['by_purpose'] = [
        {
            'purpose_category': v['purpose_category'],
            'purpose_label': v['purpose_label'],
            'total_amount': float(v['total_amount']),
            'count': v['count'],
        }
        for v in sorted(purpose_map.values(), key=lambda x: x['total_amount'], reverse=True)
    ]
    return totals


def _to_local_sort_key(dt_or_date):
    if isinstance(dt_or_date, datetime):
        dt = timezone.localtime(dt_or_date) if timezone.is_aware(dt_or_date) else dt_or_date
        return dt.strftime('%Y-%m-%d %H:%M:%S')
    return f"{dt_or_date.strftime('%Y-%m-%d')} 00:00:00"


def build_monthly_passbook(recon, mode_filter='ALL'):
    """
    Build a chronological Cashbook & Bankbook passbook with running balances for the month.
    """
    from core.models import CashBankTransfer, InboundTransportExpense, StoreExpense
    from orders.models import CustomerReturnExchange, Order, OrderPayment, PayLaterLedger
    from vendors.models import DistributorInvoice, VendorSettlement

    store = recon.store
    period = recon.period
    channel = (getattr(recon, 'channel', 'CONSOLIDATED') or 'CONSOLIDATED').upper()
    start_dt, end_date, next_start_dt = get_month_bounds(period)
    entries = []

    # 1. Delivered Orders (Cash vs Online), filtered by channel when ONLINE or POS
    orders_q = Order.objects.filter(status='DELIVERED', created_at__gte=start_dt, created_at__lt=next_start_dt)
    if store:
        orders_q = orders_q.filter(store=store)
    if channel == 'ONLINE':
        orders_q = orders_q.filter(order_type='ONLINE')
    elif channel == 'POS':
        orders_q = orders_q.filter(order_type='OFFLINE')

    all_payments = OrderPayment.objects.filter(order__in=orders_q).select_related('order')
    processed_order_ids = set()
    paid_sum_by_order = {}
    for p in all_payments:
        processed_order_ids.add(p.order_id)
        amt = Decimal(str(p.amount or 0))
        if amt <= 0:
            continue
        paid_sum_by_order[p.order_id] = paid_sum_by_order.get(p.order_id, Decimal('0.00')) + amt
        pm = (p.payment_method or '').upper()
        is_cash = pm in ('CASH', 'COD')
        is_online = any(k in pm for k in ONLINE_ORDER_PAYMENT_KEYS)
        if not is_cash and not is_online:
            continue
        ord_label = p.order.order_id or p.order.invoice_number or f"#{p.order_id}"
        entries.append({
            'sort_key': _to_local_sort_key(p.order.created_at),
            'date': timezone.localtime(p.order.created_at).strftime('%Y-%m-%d'),
            'source': 'SALE',
            'title': f"Order {ord_label} ({pm})",
            'party': p.order.customer_name or p.order.customer_phone or 'Walk-in / Customer',
            'category': 'Delivered Sale',
            'cash_in': amt if is_cash else Decimal('0.00'),
            'cash_out': Decimal('0.00'),
            'bank_in': amt if is_online else Decimal('0.00'),
            'bank_out': Decimal('0.00'),
        })

    # Include remaining COD balance for split-wallet Online orders where only WALLET OrderPayment was logged
    for o in orders_q.filter(order_type='ONLINE', payment_method='MIXED', id__in=processed_order_ids):
        recorded = paid_sum_by_order.get(o.id, Decimal('0.00'))
        rem = (Decimal(str(o.total_amount or 0)) - recorded).quantize(Decimal('0.01'))
        if rem > Decimal('0.01'):
            ord_label = o.order_id or o.invoice_number or f"#{o.id}"
            entries.append({
                'sort_key': _to_local_sort_key(o.created_at),
                'date': timezone.localtime(o.created_at).strftime('%Y-%m-%d'),
                'source': 'SALE',
                'title': f"Order {ord_label} (COD balance)",
                'party': o.customer_name or o.customer_phone or 'Customer',
                'category': 'Delivered Sale',
                'cash_in': rem,
                'cash_out': Decimal('0.00'),
                'bank_in': Decimal('0.00'),
                'bank_out': Decimal('0.00'),
            })

    for o in orders_q.exclude(id__in=processed_order_ids):
        amt = Decimal(str(o.total_amount or 0))
        if amt <= 0:
            continue
        pm = (o.payment_method or '').upper()
        is_cash = pm in ('CASH', 'COD')
        is_online = any(k in pm for k in ONLINE_ORDER_PAYMENT_KEYS)
        if not is_cash and not is_online:
            continue
        ord_label = o.order_id or o.invoice_number or f"#{o.id}"
        entries.append({
            'sort_key': _to_local_sort_key(o.created_at),
            'date': timezone.localtime(o.created_at).strftime('%Y-%m-%d'),
            'source': 'SALE',
            'title': f"Order {ord_label} ({pm})",
            'party': o.customer_name or o.customer_phone or 'Walk-in / Customer',
            'category': 'Delivered Sale',
            'cash_in': amt if is_cash else Decimal('0.00'),
            'cash_out': Decimal('0.00'),
            'bank_in': amt if is_online else Decimal('0.00'),
            'bank_out': Decimal('0.00'),
        })

    # 2. Customer Credit Recoveries (POS Pay Later only; excluded in ONLINE-only book)
    if channel != 'ONLINE':
        ledger_credits = (
            PayLaterLedger.objects.filter(type='CREDIT', created_at__gte=start_dt, created_at__lt=next_start_dt)
            .exclude(description__istartswith='Return/Refund')
            .filter(Q(order__isnull=True) | Q(order__order_type='OFFLINE'))
            .select_related('customer', 'order')
        )
        if store:
            store_cust_ids = PayLaterLedger.objects.filter(
                type='DEBIT', order__store=store
            ).values_list('customer_id', flat=True).distinct()
            other_store_cust_ids = PayLaterLedger.objects.filter(
                type='DEBIT', order__isnull=False
            ).exclude(order__store=store).values_list('customer_id', flat=True).distinct()
            ledger_credits = ledger_credits.filter(
                Q(order__store=store)
                | (
                    Q(order__isnull=True)
                    & (Q(customer_id__in=store_cust_ids) | ~Q(customer_id__in=other_store_cust_ids))
                )
            )

        for c in ledger_credits:
            amt = Decimal(str(c.amount or 0))
            if amt <= 0:
                continue
            desc = (c.description or '').upper()
            is_bank = any(k in desc for k in ('UPI', 'BANK', 'ONLINE', 'NEFT', 'IMPS', 'CARD', 'QR'))
            entries.append({
                'sort_key': _to_local_sort_key(c.created_at),
                'date': timezone.localtime(c.created_at).strftime('%Y-%m-%d'),
                'source': 'CREDIT_RECOVERY',
                'title': c.description or 'Credit Payment Received',
                'party': c.customer.name if c.customer_id else 'Customer',
                'category': 'Credit Recovery',
                'channel': 'POS',
                'voucher_number': '',
                'cash_in': Decimal('0.00') if is_bank else amt,
                'cash_out': Decimal('0.00'),
                'bank_in': amt if is_bank else Decimal('0.00'),
                'bank_out': Decimal('0.00'),
            })

    # 3. Store Operating Expenses (channel-weighted; 3-tier: Cash Drawer / Store Safe / Bank)
    expenses_q = StoreExpense.objects.filter(billing_period=period, paid_amount__gt=0).select_related('category')
    if store:
        expenses_q = expenses_q.filter(Q(store=store) | Q(store__isnull=True))

    for exp in expenses_q:
        amt = allocate_amount_for_channel(exp.paid_amount, exp, channel)
        if amt <= Decimal('0.00'):
            continue
        weight = expense_channel_weight(exp, channel)
        is_cash = exp.payment_mode in CASH_EXPENSE_MODES
        is_safe = exp.payment_mode in SAFE_EXPENSE_MODES
        eff_date = exp.paid_date or exp.expense_date
        pct_str = f"{(weight * Decimal('100')).normalize():f}%"
        entries.append({
            'sort_key': _to_local_sort_key(eff_date),
            'date': eff_date.strftime('%Y-%m-%d'),
            'source': 'EXPENSE',
            'title': exp.title + (f" ({pct_str} split)" if weight < Decimal('1.00') else ''),
            'party': exp.payee_name or (exp.category.name if exp.category_id else 'OpEx'),
            'category': exp.category.name if exp.category_id else 'Operating Expense',
            'channel': getattr(exp, 'channel', 'SHARED'),
            'voucher_number': exp.bill_number or '',
            'cash_in': Decimal('0.00'),
            'cash_out': amt if is_cash else Decimal('0.00'),
            'safe_in': Decimal('0.00'),
            'safe_out': amt if is_safe else Decimal('0.00'),
            'bank_in': Decimal('0.00'),
            'bank_out': Decimal('0.00') if (is_cash or is_safe) else amt,
        })

    include_store_level_books = (
        channel == 'CONSOLIDATED'
        or bool(store and store.store_type in ('SUPER_STORE', 'RETAIL_STORE') and channel == 'POS')
        or bool(store and store.store_type == 'DARK_STORE' and channel == 'ONLINE')
    )

    # 4. Inbound Transport Freight
    if include_store_level_books:
        transport_q = InboundTransportExpense.objects.filter(trip_date__gte=start_dt.date(), trip_date__lte=end_date)
        if store:
            transport_q = transport_q.filter(store=store)
        for t in transport_q:
            amt = Decimal(str(t.amount or 0))
            is_cash = t.payment_mode in CASH_EXPENSE_MODES
            entries.append({
                'sort_key': _to_local_sort_key(t.trip_date),
                'date': t.trip_date.strftime('%Y-%m-%d'),
                'source': 'FREIGHT',
                'title': f"Inbound Freight ({t.vehicle_type or 'Transport'})",
                'party': t.driver_name or t.vehicle_number or 'Transporter',
                'category': 'Logistics & Freight',
                'channel': 'SHARED',
                'voucher_number': t.receipt_number or '',
                'cash_in': Decimal('0.00'),
                'cash_out': amt if is_cash else Decimal('0.00'),
                'bank_in': Decimal('0.00'),
                'bank_out': Decimal('0.00') if is_cash else amt,
            })

    # 5. Consignment Vendor Settlements & 6. Distributor Bill Payments
    if include_store_level_books:
        settlements_q = VendorSettlement.objects.filter(status='SETTLED', settled_at__gte=start_dt, settled_at__lt=next_start_dt).select_related('vendor')
        if store:
            settlements_q = settlements_q.filter(Q(store=store) | Q(store__isnull=True))
        for s in settlements_q:
            amt = Decimal(str(s.paid_amount or 0))
            is_cash = (s.payment_method or '').upper() == 'CASH'
            entries.append({
                'sort_key': _to_local_sort_key(s.settled_at),
                'date': timezone.localtime(s.settled_at).strftime('%Y-%m-%d'),
                'source': 'VENDOR_SETTLEMENT',
                'title': f"Settlement {s.settlement_number}",
                'party': s.vendor.name if s.vendor_id else 'Vendor',
                'category': 'Consignment Payout',
                'cash_in': Decimal('0.00'),
                'cash_out': amt if is_cash else Decimal('0.00'),
                'bank_in': Decimal('0.00'),
                'bank_out': Decimal('0.00') if is_cash else amt,
            })

        from orders.models import OrderItem
        legacy_settled_q = OrderItem.objects.filter(
            order__status='DELIVERED',
            vendor__vendor_type='CONSIGNMENT_PARTNER',
            is_vendor_settled=True,
            settlement__isnull=True,
            order__created_at__gte=start_dt,
            order__created_at__lt=next_start_dt,
        )
        if store:
            legacy_settled_q = legacy_settled_q.filter(order__store=store)
        legacy_val = legacy_settled_q.aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00')
        if legacy_val > 0:
            entries.append({
                'sort_key': _to_local_sort_key(start_dt),
                'date': start_dt.date().strftime('%Y-%m-%d'),
                'source': 'VENDOR_SETTLEMENT',
                'title': 'Consignment Payouts (Legacy Items)',
                'party': 'Consignment Partners',
                'category': 'Consignment Payout',
                'cash_in': Decimal('0.00'),
                'cash_out': Decimal('0.00'),
                'bank_in': Decimal('0.00'),
                'bank_out': legacy_val,
            })

        dist_paid_q = DistributorInvoice.objects.filter(paid_amount__gt=0).filter(
            Q(paid_at__gte=start_dt, paid_at__lt=next_start_dt) |
            Q(paid_at__isnull=True, invoice_date__gte=start_dt.date(), invoice_date__lte=end_date)
        ).select_related('vendor')
        if store:
            dist_paid_q = dist_paid_q.filter(store=store)
        for inv in dist_paid_q:
            amt = Decimal(str(inv.paid_amount or 0))
            is_cash = (inv.payment_method or '').upper() == 'CASH'
            dt_val = inv.paid_at or inv.invoice_date
            date_str = timezone.localtime(dt_val).strftime('%Y-%m-%d') if isinstance(dt_val, datetime) else dt_val.strftime('%Y-%m-%d')
            entries.append({
                'sort_key': _to_local_sort_key(dt_val),
                'date': date_str,
                'source': 'STOCK_PURCHASE',
                'title': f"Distributor Bill {inv.invoice_number}",
                'party': inv.vendor.name if inv.vendor_id else 'Distributor',
                'category': 'Stock Purchase',
                'cash_in': Decimal('0.00'),
                'cash_out': amt if is_cash else Decimal('0.00'),
                'bank_in': Decimal('0.00'),
                'bank_out': Decimal('0.00') if is_cash else amt,
            })

    # 7. Customer Return Refunds (channel-filtered)
    returns_q = CustomerReturnExchange.objects.filter(action='RETURN', created_at__gte=start_dt, created_at__lt=next_start_dt).select_related('order', 'order_item')
    if store:
        returns_q = returns_q.filter(order__store=store)
    if channel == 'ONLINE':
        returns_q = returns_q.filter(order__order_type='ONLINE')
    elif channel == 'POS':
        returns_q = returns_q.filter(order__order_type='OFFLINE')
    returns_list = list(returns_q)
    if returns_list:
        from users.models import WalletTransaction
        pl_revs = {}
        for row in PayLaterLedger.objects.filter(
            order_id__in=[r.order_id for r in returns_list],
            type='CREDIT',
            description__istartswith='Return/Refund',
            created_at__gte=start_dt,
            created_at__lt=next_start_dt,
        ).values('order_id').annotate(s=Sum('amount')):
            pl_revs[row['order_id']] = Decimal(str(row['s'] or 0))

        wallet_revs = {}
        for row in WalletTransaction.objects.filter(
            order_id__in=[r.order_id for r in returns_list],
            category='RETURN_REFUND',
            tx_type='CREDIT',
            created_at__gte=start_dt,
            created_at__lt=next_start_dt,
        ).values('order_id').annotate(s=Sum('amount')):
            wallet_revs[row['order_id']] = Decimal(str(row['s'] or 0))

        seen_orders = {}
        for r in returns_list:
            seen_orders.setdefault(r.order_id, []).append(r)
        for oid, r_items in seen_orders.items():
            tot_ret = sum(Decimal(str(x.refund_amount or 0)) for x in r_items)
            non_cash_revs = pl_revs.get(oid, Decimal('0.00')) + wallet_revs.get(oid, Decimal('0.00'))
            net_ref = max(Decimal('0.00'), tot_ret - non_cash_revs)
            if net_ref <= 0:
                continue
            ord_obj = r_items[0].order
            pm = (getattr(ord_obj, 'payment_method', '') or '').upper()
            cash_out_ref = Decimal('0.00')
            bank_out_ref = Decimal('0.00')
            if pm in ('MIXED', 'SPLIT'):
                pays = list(OrderPayment.objects.filter(order_id=oid))
                c_part = sum(Decimal(str(p.amount or 0)) for p in pays if (p.payment_method or '').upper() in ('CASH', 'COD'))
                b_part = sum(Decimal(str(p.amount or 0)) for p in pays if any(k in (p.payment_method or '').upper() for k in ONLINE_ORDER_PAYMENT_KEYS))
                denom = c_part + b_part
                if denom > Decimal('0.00'):
                    cash_out_ref = (net_ref * c_part / denom).quantize(Decimal('0.01'))
                    bank_out_ref = (net_ref - cash_out_ref).quantize(Decimal('0.01'))
                else:
                    cash_out_ref = net_ref
            elif any(k in pm for k in ONLINE_ORDER_PAYMENT_KEYS):
                bank_out_ref = net_ref
            elif pm in ('CASH', 'COD'):
                cash_out_ref = net_ref
            else:
                continue
            entries.append({
                'sort_key': _to_local_sort_key(r_items[0].created_at),
                'date': timezone.localtime(r_items[0].created_at).strftime('%Y-%m-%d'),
                'source': 'REFUND',
                'title': f"Refund for Order {ord_obj.order_id or oid}",
                'party': ord_obj.customer_name or ord_obj.customer_phone or 'Customer',
                'category': 'Customer Refund',
                'cash_in': Decimal('0.00'),
                'cash_out': cash_out_ref,
                'bank_in': Decimal('0.00'),
                'bank_out': bank_out_ref,
            })

    # 8. 3-Tier Treasury Transfers: Drawer <-> Safe <-> Bank / Owner Drawings / Capital
    transfers_q = CashBankTransfer.objects.filter(transfer_date__gte=start_dt.date(), transfer_date__lte=end_date)
    if store:
        transfers_q = transfers_q.filter(Q(store=store) | Q(store__isnull=True))
    for tr in transfers_q:
        amt = allocate_amount_for_channel(tr.amount, tr, channel)
        if amt <= Decimal('0.00'):
            continue
        cash_in = safe_in = bank_in = cash_out = safe_out = bank_out = Decimal('0.00')
        if tr.transfer_type == 'CASH_TO_BANK':
            cash_out = amt
            bank_in = amt
        elif tr.transfer_type == 'BANK_TO_CASH':
            bank_out = amt
            cash_in = amt
        elif tr.transfer_type == 'SAFE_DROP':
            cash_out = amt
            safe_in = amt
        elif tr.transfer_type == 'SAFE_TO_BANK':
            safe_out = amt
            bank_in = amt
        elif tr.transfer_type == 'SAFE_TO_DRAWER':
            safe_out = amt
            cash_in = amt
        elif tr.transfer_type == 'BANK_TO_SAFE':
            bank_out = amt
            safe_in = amt
        elif tr.transfer_type == 'OWNER_DRAWING':
            if tr.account_mode == 'BANK':
                bank_out = amt
            elif tr.account_mode == 'STORE_SAFE':
                safe_out = amt
            else:
                cash_out = amt
        elif tr.transfer_type == 'CAPITAL_ADDED':
            if tr.account_mode == 'BANK':
                bank_in = amt
            elif tr.account_mode == 'STORE_SAFE':
                safe_in = amt
            else:
                cash_in = amt

        purpose_lbl = tr.get_purpose_category_display() if getattr(tr, 'purpose_category', None) else ''
        vch = getattr(tr, 'voucher_number', '') or tr.reference_number or ''
        entries.append({
            'sort_key': _to_local_sort_key(tr.transfer_date),
            'date': tr.transfer_date.strftime('%Y-%m-%d'),
            'source': tr.transfer_type,
            'title': tr.get_transfer_type_display() + (f" [{purpose_lbl}]" if purpose_lbl else '') + (f" ({vch})" if vch else ''),
            'party': tr.payee_name or tr.notes or 'Internal / Owner',
            'category': purpose_lbl or 'Contra / Equity',
            'channel': getattr(tr, 'channel', 'SHARED'),
            'voucher_number': vch,
            'cash_in': cash_in,
            'cash_out': cash_out,
            'safe_in': safe_in,
            'safe_out': safe_out,
            'bank_in': bank_in,
            'bank_out': bank_out,
        })

    # 9. Manual Other Cash / Bank Deposits on Reconciliation record
    if (recon.inflow_other_cash or Decimal('0.00')) > 0 or (recon.inflow_other_bank or Decimal('0.00')) > 0:
        entries.append({
            'sort_key': _to_local_sort_key(start_dt.date()),
            'date': start_dt.date().strftime('%Y-%m-%d'),
            'source': 'OTHER_DEPOSIT',
            'title': 'Direct Capital / Other Deposit Adjustment',
            'party': 'Store Adjustment',
            'category': 'Capital / Deposit',
            'cash_in': Decimal(str(recon.inflow_other_cash or 0)),
            'cash_out': Decimal('0.00'),
            'bank_in': Decimal(str(recon.inflow_other_bank or 0)),
            'bank_out': Decimal('0.00'),
        })

    # Sort chronologically and compute 3-tier running balances (Drawer, Store Safe, Bank)
    entries.sort(key=lambda e: e['sort_key'])

    opening_safe = compute_opening_safe_balance(store, start_dt.date(), channel=channel)
    running_cash = Decimal(str(recon.opening_cash_drawer or 0))
    running_safe = opening_safe
    running_bank = Decimal(str(recon.opening_bank_balance or 0))
    mode = (mode_filter or 'ALL').upper()

    formatted_entries = []
    for idx, entry in enumerate(entries, start=1):
        s_in = entry.get('safe_in', Decimal('0.00'))
        s_out = entry.get('safe_out', Decimal('0.00'))
        running_cash += entry['cash_in'] - entry['cash_out']
        running_safe += s_in - s_out
        running_bank += entry['bank_in'] - entry['bank_out']
        if mode == 'CASH' and entry['cash_in'] == 0 and entry['cash_out'] == 0:
            continue
        if mode == 'SAFE' and s_in == 0 and s_out == 0:
            continue
        if mode == 'BANK' and entry['bank_in'] == 0 and entry['bank_out'] == 0:
            continue
        formatted_entries.append({
            'seq': idx,
            'date': entry['date'],
            'source': entry['source'],
            'title': entry['title'],
            'party': entry['party'],
            'category': entry['category'],
            'channel': entry.get('channel', channel),
            'voucher_number': entry.get('voucher_number', ''),
            'cash_in': float(entry['cash_in']),
            'cash_out': float(entry['cash_out']),
            'safe_in': float(s_in),
            'safe_out': float(s_out),
            'bank_in': float(entry['bank_in']),
            'bank_out': float(entry['bank_out']),
            'running_cash': float(running_cash),
            'running_safe': float(running_safe),
            'running_bank': float(running_bank),
        })

    tr_summary = summarize_transfers(store, start_dt.date(), end_date, channel=channel)
    return {
        'period': period,
        'channel': channel,
        'opening_cash': float(recon.opening_cash_drawer or 0),
        'opening_safe': float(opening_safe),
        'opening_bank': float(recon.opening_bank_balance or 0),
        'closing_cash': float(running_cash),
        'closing_safe': float(running_safe),
        'closing_bank': float(running_bank),
        'withdrawal_breakdown': tr_summary.get('by_purpose', []),
        'total_entries': len(formatted_entries),
        'entries': formatted_entries,
    }
