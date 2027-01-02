from decimal import Decimal

from django.db.models import F, Q, Sum
from django.utils import timezone

from .passbook import allocate_amount_for_channel, get_month_bounds


def build_month_end_checklist(recon):
    """Build channel-aware operational pre-lock readiness checks for Month-End Reconciliation."""
    from core.models import StoreExpense
    from orders.models import Order, OrderPayment, POSShift
    from vendors.models import DistributorInvoice

    store = recon.store
    period = recon.period
    book_channel = (getattr(recon, 'channel', 'CONSOLIDATED') or 'CONSOLIDATED').upper()
    start_dt, _, next_start_dt = get_month_bounds(period)

    # 1. POS Shifts (only relevant for POS or CONSOLIDATED books)
    open_shifts_count = 0
    closed_shifts_count = 0
    shift_expected_total = Decimal('0.00')
    shift_actual_total = Decimal('0.00')
    if book_channel != 'ONLINE':
        open_shifts_q = POSShift.objects.filter(status='OPEN')
        if store:
            open_shifts_q = open_shifts_q.filter(store=store)
        open_shifts_count = open_shifts_q.count()

        closed_agg = POSShift.objects.filter(
            opening_time__gte=start_dt,
            opening_time__lt=next_start_dt,
            actual_closing_cash__isnull=False,
            **({'store': store} if store else {}),
        ).aggregate(
            cnt=Sum(F('actual_closing_cash') - F('actual_closing_cash') + 1),
            exp=Sum('expected_closing_cash'),
            act=Sum('actual_closing_cash'),
        )
        closed_shifts_count = POSShift.objects.filter(
            opening_time__gte=start_dt,
            opening_time__lt=next_start_dt,
            actual_closing_cash__isnull=False,
            **({'store': store} if store else {}),
        ).count()
        shift_expected_total = Decimal(str(closed_agg['exp'] or 0))
        shift_actual_total = Decimal(str(closed_agg['act'] or 0))

    # 2. Pending / Partial Operating Expenses (sum unpaid balance, NOT full amount on PARTIAL bills!)
    pending_exp_q = StoreExpense.objects.filter(billing_period=period).exclude(payment_status='PAID')
    if store:
        pending_exp_q = pending_exp_q.filter(Q(store=store) | Q(store__isnull=True))
    pending_exp_count = 0
    pending_exp_amount = Decimal('0.00')
    for exp in pending_exp_q:
        unpaid = max(Decimal('0.00'), Decimal(str(exp.amount or 0)) - Decimal(str(exp.paid_amount or 0)))
        alloc = allocate_amount_for_channel(unpaid, exp, book_channel)
        if alloc > Decimal('0.00'):
            pending_exp_count += 1
            pending_exp_amount += alloc

    # 3. Online COD orders delivered this month without CASH settlement (includes split-wallet MIXED COD)
    unsettled_cod_count = 0
    unsettled_cod_amount = Decimal('0.00')
    if book_channel != 'POS':
        cod_orders_q = Order.objects.filter(
            order_type='ONLINE',
            status='DELIVERED',
            payment_method__in=['COD', 'MIXED'],
            created_at__gte=start_dt,
            created_at__lt=next_start_dt,
        )
        if store:
            cod_orders_q = cod_orders_q.filter(store=store)
        settled_cod_ids = set(
            OrderPayment.objects.filter(order__in=cod_orders_q, payment_method='CASH').values_list('order_id', flat=True)
        )
        for o in cod_orders_q.exclude(id__in=settled_cod_ids):
            if o.payment_method == 'MIXED':
                rem = max(Decimal('0.00'), Decimal(str(o.total_amount or 0)) - Decimal(str(o.wallet_amount_used or 0)))
            else:
                rem = max(Decimal('0.00'), Decimal(str(o.total_amount or 0)) - Decimal(str(o.wallet_amount_used or 0)))
            if rem > Decimal('0.01'):
                unsettled_cod_count += 1
                unsettled_cod_amount += rem

    today = timezone.localtime(timezone.now()).date()
    overdue_dist_count = 0
    if book_channel == 'CONSOLIDATED':
        overdue_dist_q = DistributorInvoice.objects.exclude(status='PAID').filter(due_date__lt=today)
        if store:
            overdue_dist_q = overdue_dist_q.filter(store=store)
        overdue_dist_count = overdue_dist_q.count()

    counts_ready = recon.actual_closing_cash is not None and recon.actual_closing_bank is not None

    return {
        'period': period,
        'channel': book_channel,
        'open_pos_shifts': open_shifts_count,
        'closed_pos_shifts': closed_shifts_count,
        'shift_total_variance': float(shift_actual_total - shift_expected_total) if closed_shifts_count > 0 else 0.0,
        'pending_expenses_count': pending_exp_count,
        'pending_expenses_amount': float(pending_exp_amount.quantize(Decimal('0.01'))),
        'unsettled_cod_count': unsettled_cod_count,
        'unsettled_cod_amount': float(unsettled_cod_amount.quantize(Decimal('0.01'))),
        'overdue_distributor_bills': overdue_dist_count,
        'physical_counts_entered': counts_ready,
        'ready_to_lock': counts_ready and open_shifts_count == 0 and pending_exp_count == 0,
    }
