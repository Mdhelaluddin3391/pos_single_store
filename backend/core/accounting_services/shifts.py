from decimal import Decimal

from django.utils import timezone


def record_shift_cash_movement(store, amount, tx_type, reason, user=None, counter_name=None):
    """
    Record a CASH_IN or CASH_OUT ShiftTransaction on the active OPEN POSShift for the store.
    Multi-counter safe: prefers explicit counter_name, then the user's own open shift,
    and only falls back to store-wide open shift when strictly 1 counter shift is open
    (never pollutes another counter's cash drawer in a 2–5 counter setup).
    """
    from orders.models import POSShift, ShiftTransaction

    amt = Decimal(str(amount or 0))
    if not store or amt <= Decimal('0.00') or tx_type not in ('CASH_IN', 'CASH_OUT'):
        return None

    shift = None
    if counter_name:
        shift = POSShift.objects.filter(
            store=store, status='OPEN', counter_name__iexact=str(counter_name).strip()
        ).order_by('-opening_time').first()
    if not shift and user and getattr(user, 'is_authenticated', False):
        shift = POSShift.objects.filter(store=store, cashier=user, status='OPEN').order_by('-opening_time').first()
    if not shift:
        open_shifts = list(POSShift.objects.filter(store=store, status='OPEN').order_by('-opening_time')[:2])
        if len(open_shifts) == 1:
            shift = open_shifts[0]
    if not shift:
        return None

    return ShiftTransaction.objects.create(
        shift=shift,
        transaction_type=tx_type,
        amount=amt.quantize(Decimal('0.01')),
        reason=(reason or '')[:254] or ('Cash added to drawer' if tx_type == 'CASH_IN' else 'Cash paid from drawer'),
    )


def sync_store_expense_to_shift(expense, user=None):
    """
    Sync or update a PAID cash-drawer/petty-cash StoreExpense for today into the active POS shift.
    Strictly skips ONLINE-only expenses so Online accounting never leaks into POS cash drawers.
    Uses [EXP#<id>] tag to update existing entries cleanly without duplicates.
    """
    from orders.models import ShiftTransaction

    if not expense or not expense.store_id:
        return None
    exp_channel = (getattr(expense, 'channel', 'SHARED') or 'SHARED').upper()
    if exp_channel == 'ONLINE':
        remove_expense_shift_tx(expense)
        return None

    tag = f"[EXP#{expense.id}]"
    existing_tx = ShiftTransaction.objects.filter(shift__store=expense.store, reason__contains=tag).first()

    if expense.payment_status not in ('PAID', 'PARTIAL') or expense.payment_mode != 'CASH_DRAWER':
        if existing_tx and existing_tx.shift.status == 'OPEN':
            existing_tx.delete()
        return None

    paid_amt = Decimal(str(expense.paid_amount or 0)).quantize(Decimal('0.01'))
    if paid_amt <= Decimal('0.00'):
        if existing_tx and existing_tx.shift.status == 'OPEN':
            existing_tx.delete()
        return None

    extra = dict(expense.extra_data or {})
    cat_name = expense.category.name if expense.category_id else 'Expense'
    reason = f"{tag} [{cat_name}] {expense.title}"[:254]

    if existing_tx:
        if existing_tx.shift.status == 'OPEN':
            existing_tx.amount = paid_amt
            existing_tx.reason = reason
            existing_tx.save(update_fields=['amount', 'reason'])
        return existing_tx

    if extra.get('synced_to_shift'):
        return None

    local_today = timezone.localtime(timezone.now()).date()
    effective_date = expense.paid_date or expense.expense_date
    if effective_date != local_today:
        return None

    tx = record_shift_cash_movement(
        store=expense.store,
        amount=paid_amt,
        tx_type='CASH_OUT',
        reason=reason,
        user=user,
    )
    if tx:
        extra['synced_to_shift'] = True
        expense.extra_data = extra
        expense.save(update_fields=['extra_data'])
    return tx


def remove_expense_shift_tx(expense):
    """Remove synced ShiftTransaction from an OPEN shift if a StoreExpense is deleted or switched out of cash."""
    if not expense or not expense.store_id:
        return
    from orders.models import ShiftTransaction
    tag = f"[EXP#{expense.id}]"
    ShiftTransaction.objects.filter(
        shift__store=expense.store,
        shift__status='OPEN',
        reason__contains=tag,
    ).delete()


def sync_transfer_to_shift(transfer, user=None):
    """
    Sync or update today's CashBankTransfer affecting the POS cash drawer into any open POSShift.
    Strictly skips ONLINE-only transfers so Online transfers never pollute the POS till drawer.
    """
    from orders.models import ShiftTransaction

    if not transfer or not transfer.store_id:
        return None
    tr_channel = (getattr(transfer, 'channel', 'SHARED') or 'SHARED').upper()
    if tr_channel == 'ONLINE':
        remove_transfer_shift_tx(transfer)
        return None

    tag = f"[TR#{transfer.id}]"
    existing_tx = ShiftTransaction.objects.filter(shift__store=transfer.store, reason__contains=tag).first()

    tx_type = None
    if transfer.transfer_type in ('CASH_TO_BANK', 'SAFE_DROP'):
        tx_type = 'CASH_OUT'
    elif transfer.transfer_type in ('BANK_TO_CASH', 'SAFE_TO_DRAWER'):
        tx_type = 'CASH_IN'
    elif transfer.transfer_type == 'OWNER_DRAWING' and transfer.account_mode == 'CASH_DRAWER':
        tx_type = 'CASH_OUT'
    elif transfer.transfer_type == 'CAPITAL_ADDED' and transfer.account_mode == 'CASH_DRAWER':
        tx_type = 'CASH_IN'
    # SAFE_TO_BANK, BANK_TO_SAFE, and STORE_SAFE drawings/capital affect Store Safe (1005), NOT the open POS counter drawer!

    if not tx_type:
        if existing_tx and existing_tx.shift.status == 'OPEN':
            existing_tx.delete()
        return None

    label = transfer.get_transfer_type_display()
    reason = (f"{tag} {label}" + (f" - {transfer.notes}" if transfer.notes else ''))[:254]
    amt = Decimal(str(transfer.amount or 0)).quantize(Decimal('0.01'))

    if existing_tx:
        if existing_tx.shift.status == 'OPEN':
            existing_tx.transaction_type = tx_type
            existing_tx.amount = amt
            existing_tx.reason = reason
            existing_tx.save(update_fields=['transaction_type', 'amount', 'reason'])
        return existing_tx

    local_today = timezone.localtime(timezone.now()).date()
    if transfer.transfer_date != local_today:
        return None

    return record_shift_cash_movement(
        store=transfer.store,
        amount=amt,
        tx_type=tx_type,
        reason=reason,
        user=user,
    )


def remove_transfer_shift_tx(transfer):
    """Remove synced ShiftTransaction from an OPEN shift when a CashBankTransfer is deleted."""
    if not transfer or not transfer.store_id:
        return
    from orders.models import ShiftTransaction
    tag = f"[TR#{transfer.id}]"
    ShiftTransaction.objects.filter(
        shift__store=transfer.store,
        shift__status='OPEN',
        reason__contains=tag,
    ).delete()


def sync_transport_expense_to_shift(transport_exp, user=None):
    """Sync today's CASH/PETTY_CASH inbound freight expense to the active open POS shift."""
    from orders.models import ShiftTransaction

    if not transport_exp or not transport_exp.store_id:
        return None
    tag = f"[FRT#{transport_exp.id}]"
    existing_tx = ShiftTransaction.objects.filter(shift__store=transport_exp.store, reason__contains=tag).first()
    pmode = str(getattr(transport_exp, 'payment_mode', '') or '').upper()
    amt = Decimal(str(transport_exp.amount or 0)).quantize(Decimal('0.01'))
    if pmode not in ('CASH', 'CASH_DRAWER') or amt <= Decimal('0.00'):
        if existing_tx and existing_tx.shift.status == 'OPEN':
            existing_tx.delete()
        return None
    reason = f"{tag} Inbound Freight ({transport_exp.vehicle_type or 'Transport'})"[:254]
    if existing_tx:
        if existing_tx.shift.status == 'OPEN':
            existing_tx.amount = amt
            existing_tx.reason = reason
            existing_tx.save(update_fields=['amount', 'reason'])
        return existing_tx
    if transport_exp.trip_date != timezone.localtime(timezone.now()).date():
        return None
    return record_shift_cash_movement(
        store=transport_exp.store,
        amount=amt,
        tx_type='CASH_OUT',
        reason=reason,
        user=user,
    )


def remove_transport_shift_tx(transport_exp):
    if not transport_exp or not transport_exp.store_id:
        return
    from orders.models import ShiftTransaction
    ShiftTransaction.objects.filter(
        shift__store=transport_exp.store,
        shift__status='OPEN',
        reason__contains=f"[FRT#{transport_exp.id}]",
    ).delete()


def sync_distributor_payment_to_shift(invoice, paid_delta, payment_method, user=None):
    """Record a today's cash supplier payment onto the active open POS shift drawer."""
    if not invoice or not invoice.store_id:
        return None
    if str(payment_method or '').upper() not in ('CASH', 'CASH_DRAWER'):
        return None
    amt = Decimal(str(paid_delta or 0)).quantize(Decimal('0.01'))
    if amt <= Decimal('0.00'):
        return None
    v_name = invoice.vendor.name if getattr(invoice, 'vendor_id', None) else 'Supplier'
    reason = f"[DINV#{invoice.id}] Supplier Payment {invoice.invoice_number} ({v_name})"[:254]
    return record_shift_cash_movement(
        store=invoice.store,
        amount=amt,
        tx_type='CASH_OUT',
        reason=reason,
        user=user,
    )
