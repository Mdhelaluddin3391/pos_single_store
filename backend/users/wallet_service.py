from decimal import Decimal
from django.db import transaction
from django.db.models import Sum

from .models import CustomerWallet, WalletTransaction


class WalletError(Exception):
    """Domain error raised when a wallet mutation violates balance, freeze, or input rules."""


def _parse_positive_amount(amount):
    """Parse amount into a finite Decimal > 0 rounded to 2 decimal places."""
    try:
        dec = Decimal(str(amount).strip() if isinstance(amount, str) else str(amount))
    except Exception as exc:
        raise WalletError('Invalid amount specified.') from exc
    if not dec.is_finite():
        raise WalletError('Amount must be finite.')
    dec = dec.quantize(Decimal('0.01'))
    if dec <= Decimal('0.00'):
        raise WalletError('Amount must be greater than zero.')
    return dec


def get_or_create_wallet(user, lock=False):
    """Return the user's CustomerWallet, optionally acquiring a SELECT FOR UPDATE row lock."""
    wallet, _ = CustomerWallet.objects.get_or_create(user=user)
    if lock:
        wallet = CustomerWallet.objects.select_for_update().get(pk=wallet.pk)
    return wallet


def credit_wallet(
    user,
    amount,
    *,
    category='TOPUP_RAZORPAY',
    description='',
    order=None,
    reference_id='',
    created_by=None,
    allow_frozen=False,
):
    """Atomically credit funds into user's wallet and append an immutable WalletTransaction."""
    amt = _parse_positive_amount(amount)
    with transaction.atomic():
        wallet = get_or_create_wallet(user, lock=True)
        if wallet.is_frozen and not allow_frozen:
            raise WalletError('Wallet is frozen. Please contact support.')
        new_balance = (Decimal(str(wallet.balance)) + amt).quantize(Decimal('0.01'))
        wallet.balance = new_balance
        wallet.total_credited = (Decimal(str(wallet.total_credited)) + amt).quantize(Decimal('0.01'))
        wallet.save(update_fields=['balance', 'total_credited', 'updated_at'])

        tx = WalletTransaction.objects.create(
            wallet=wallet,
            tx_type='CREDIT',
            category=category,
            amount=amt,
            balance_after=new_balance,
            order=order,
            reference_id=str(reference_id or '')[:120],
            description=str(description or '')[:255],
            created_by=created_by,
        )
        return wallet, tx


def debit_wallet(
    user,
    amount,
    *,
    category='ORDER_PAYMENT',
    description='',
    order=None,
    reference_id='',
    created_by=None,
):
    """Atomically debit funds from user's wallet after verifying balance and freeze state."""
    amt = _parse_positive_amount(amount)
    with transaction.atomic():
        wallet = get_or_create_wallet(user, lock=True)
        if wallet.is_frozen:
            raise WalletError('Wallet is currently frozen.')
        curr_balance = Decimal(str(wallet.balance))
        if curr_balance < amt:
            raise WalletError(f'Insufficient wallet balance (Available: ₹{curr_balance:.2f}).')
        new_balance = (curr_balance - amt).quantize(Decimal('0.01'))
        wallet.balance = new_balance
        wallet.total_debited = (Decimal(str(wallet.total_debited)) + amt).quantize(Decimal('0.01'))
        wallet.save(update_fields=['balance', 'total_debited', 'updated_at'])

        tx = WalletTransaction.objects.create(
            wallet=wallet,
            tx_type='DEBIT',
            category=category,
            amount=amt,
            balance_after=new_balance,
            order=order,
            reference_id=str(reference_id or '')[:120],
            description=str(description or '')[:255],
            created_by=created_by,
        )
        return wallet, tx


def get_order_already_wallet_refunded(order):
    """Total amount already credited back into CustomerWallet for this order."""
    if not order or not order.user_id:
        return Decimal('0.00')
    total = (
        WalletTransaction.objects.filter(
            order=order,
            tx_type='CREDIT',
            category__in=['ORDER_REFUND', 'RETURN_REFUND'],
        ).aggregate(total=Sum('amount'))['total']
        or Decimal('0.00')
    )
    return Decimal(str(total)).quantize(Decimal('0.01'))


def refund_order_to_wallet_if_applicable(
    order,
    requested_refund_amount,
    *,
    prior_order_status=None,
    category='ORDER_REFUND',
    reference_id='',
    description='',
    created_by=None,
    allow_online_to_wallet=True,
):
    """
    Refund eligible portions of an order back to CustomerWallet idempotently.

    Priority 1: Un-refunded wallet_amount_used is always returned to Wallet.
    Priority 2: Paid Razorpay/online portion when allow_online_to_wallet=True.
    Returns Decimal amount credited to CustomerWallet.
    """
    if not order or not order.user_id:
        return Decimal('0.00')

    target = Decimal(str(requested_refund_amount or 0)).quantize(Decimal('0.01'))
    if target <= Decimal('0.00'):
        return Decimal('0.00')

    ref_key = str(reference_id or '')[:120]
    with transaction.atomic():
        wallet = get_or_create_wallet(order.user, lock=True)
        if ref_key and WalletTransaction.objects.filter(
            wallet=wallet,
            order=order,
            tx_type='CREDIT',
            category=category,
            reference_id=ref_key,
        ).exists():
            return Decimal('0.00')

        already_refunded = get_order_already_wallet_refunded(order)
        wallet_paid = Decimal(str(order.wallet_amount_used or 0)).quantize(Decimal('0.01'))
        unrefunded_wallet = max(Decimal('0.00'), wallet_paid - already_refunded)

        pm = str(order.payment_method or '').strip().upper()
        if prior_order_status == 'PAYMENT_PENDING' or pm in ('CASH', 'COD', 'PAY_LATER', 'WALLET'):
            online_paid = Decimal('0.00')
        elif pm == 'MIXED':
            from django.db.models import Sum
            from orders.models import OrderPayment
            online_paid = (
                OrderPayment.objects.filter(
                    order=order,
                    payment_method__in=('UPI', 'CARD', 'RAZORPAY', 'ONLINE'),
                ).aggregate(t=Sum('amount'))['t']
                or Decimal('0.00')
            )
            online_paid = Decimal(str(online_paid)).quantize(Decimal('0.01'))
        else:
            order_total = Decimal(str(order.total_amount or 0)).quantize(Decimal('0.01'))
            online_paid = max(Decimal('0.00'), order_total - wallet_paid)

        already_online_refunded = max(Decimal('0.00'), already_refunded - wallet_paid)
        unrefunded_online = max(Decimal('0.00'), online_paid - already_online_refunded)

        wallet_portion = min(target, unrefunded_wallet)
        remaining = max(Decimal('0.00'), target - wallet_portion)
        online_portion = min(remaining, unrefunded_online) if allow_online_to_wallet else Decimal('0.00')
        credit_amount = (wallet_portion + online_portion).quantize(Decimal('0.01'))

        if credit_amount <= Decimal('0.00'):
            return Decimal('0.00')

        desc = description or f'Refund for Order #{order.order_id or order.id}'
        credit_wallet(
            order.user,
            credit_amount,
            category=category,
            description=desc,
            order=order,
            reference_id=ref_key,
            created_by=created_by,
            allow_frozen=True,
        )
        return credit_amount
