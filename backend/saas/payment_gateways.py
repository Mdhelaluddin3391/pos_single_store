import hashlib
import hmac
import logging
import time
import uuid
from datetime import timedelta
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


def generate_invoice_number(prefix='EXI-SUB'):
    stamp = timezone.localtime(timezone.now()).strftime('%Y%m')
    return f'{prefix}-{stamp}-{uuid.uuid4().hex[:6].upper()}'


def _is_real_credential(val):
    v = (val or '').strip().lower()
    if not v or len(v) < 8:
        return False
    bad_tokens = ('placeholder', 'replace-', 'replace_', 'your_', 'your-', 'change-me', 'changeme', 'dummy', 'example')
    return not any(tok in v for tok in bad_tokens)


def get_razorpay_keys():
    key_id = (getattr(settings, 'RAZORPAY_KEY_ID', '') or '').strip()
    key_secret = (getattr(settings, 'RAZORPAY_KEY_SECRET', '') or '').strip()
    webhook_secret = (getattr(settings, 'RAZORPAY_WEBHOOK_SECRET', '') or '').strip()
    return key_id, key_secret, webhook_secret


def get_stripe_keys():
    secret = (getattr(settings, 'STRIPE_SECRET_KEY', '') or '').strip()
    publishable = (getattr(settings, 'STRIPE_PUBLISHABLE_KEY', '') or '').strip()
    webhook_secret = (getattr(settings, 'STRIPE_WEBHOOK_SECRET', '') or '').strip()
    return secret, publishable, webhook_secret


def get_gateway_availability():
    """Honest runtime payment gateway detection (never returns any secret value)."""
    from saas.models import PlatformWebsiteConfig

    rzp_id, rzp_secret, rzp_wh = get_razorpay_keys()
    rzp_ready = _is_real_credential(rzp_id) and _is_real_credential(rzp_secret)
    stripe_secret, stripe_pub, stripe_wh = get_stripe_keys()
    stripe_ready = _is_real_credential(stripe_secret)
    cfg = PlatformWebsiteConfig.get_solo()

    manual_upi_ready = bool((cfg.company_upi_id or '').strip())
    manual_bank_ready = bool((cfg.bank_account_number or '').strip() and (cfg.bank_ifsc or '').strip())
    email_backend = (getattr(settings, 'EMAIL_BACKEND', '') or '').lower()
    smtp_ready = 'smtp' in email_backend and bool((getattr(settings, 'EMAIL_HOST_USER', '') or '').strip())

    return {
        'razorpay': {
            'enabled': rzp_ready,
            'webhook_configured': _is_real_credential(rzp_wh),
            'mode': ('live' if rzp_id.startswith('rzp_live_') else ('test' if rzp_id.startswith('rzp_test_') else 'unconfigured')) if rzp_ready else 'unconfigured',
            'currencies': ['INR'],
            'methods': ['UPI', 'RuPay', 'Visa / Mastercard', 'Netbanking', 'Wallets'],
        },
        'stripe': {
            'enabled': stripe_ready,
            'publishable_key_configured': _is_real_credential(stripe_pub),
            'webhook_configured': _is_real_credential(stripe_wh),
            'mode': ('live' if stripe_secret.startswith('sk_live_') else ('test' if stripe_secret.startswith('sk_test_') else 'unconfigured')) if stripe_ready else 'unconfigured',
            'currencies': ['INR', 'USD'],
            'methods': ['International Cards', 'Visa', 'Mastercard', 'Amex', 'Apple Pay / Google Pay'],
        },
        'manual_transfer': {
            'enabled': True,
            'upi_configured': manual_upi_ready,
            'bank_configured': manual_bank_ready,
            'company_upi_id': (cfg.company_upi_id or '').strip(),
            'bank_name': (cfg.bank_name or '').strip(),
            'bank_account_name': (cfg.bank_account_name or '').strip(),
            'bank_account_number': (cfg.bank_account_number or '').strip(),
            'bank_ifsc': (cfg.bank_ifsc or '').strip(),
            'instructions': (cfg.payment_instructions or '').strip(),
        },
        'smtp_alerts_configured': smtp_ready,
    }


def create_razorpay_order(invoice, tenant, user):
    import razorpay

    key_id, key_secret, _ = get_razorpay_keys()
    if not key_id or not key_secret:
        raise RuntimeError('Razorpay keys are not configured in backend environment.')

    amount_paise = int((Decimal(str(invoice.amount)) * 100).quantize(Decimal('1')))
    if amount_paise <= 0:
        raise ValueError('Invoice amount must be greater than zero.')

    client = razorpay.Client(auth=(key_id, key_secret))
    rzp_order = client.order.create({
        'amount': amount_paise,
        'currency': 'INR',
        'receipt': invoice.invoice_number,
        'notes': {
            'invoice_id': str(invoice.id),
            'invoice_number': invoice.invoice_number,
            'tenant_id': str(tenant.id),
            'plan_code': invoice.plan.code if invoice.plan else '',
            'billing_cycle': invoice.billing_cycle,
        },
    })
    return {
        'key_id': key_id,
        'order_id': rzp_order['id'],
        'amount': amount_paise,
        'amount_display': float(invoice.amount),
        'currency': 'INR',
        'prefill': {
            'name': getattr(user, 'name', '') or '',
            'email': getattr(user, 'email', '') or '',
            'contact': getattr(user, 'phone', '') or '',
        },
    }


def verify_razorpay_signature(order_id, payment_id, signature):
    _, key_secret, _ = get_razorpay_keys()
    if not key_secret or not order_id or not payment_id or not signature:
        return False
    expected = hmac.new(
        key_secret.encode('utf-8'),
        f'{order_id}|{payment_id}'.encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_razorpay_webhook_signature(raw_body, signature):
    _, _, webhook_secret = get_razorpay_keys()
    if not webhook_secret or not signature:
        return False
    expected = hmac.new(webhook_secret.encode('utf-8'), raw_body or b'', hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def fetch_razorpay_payment(payment_id):
    """Fetch authoritative Razorpay payment details from Razorpay API for server-side verification."""
    key_id, key_secret, _ = get_razorpay_keys()
    if not key_id or not key_secret or not payment_id:
        return None
    resp = requests.get(
        f'https://api.razorpay.com/v1/payments/{payment_id}',
        auth=(key_id, key_secret),
        timeout=15,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f'Razorpay payment lookup failed ({resp.status_code}).')
    return resp.json()


def create_stripe_checkout_session(invoice, tenant, user, success_url, cancel_url):
    """
    Create a Stripe Hosted Checkout Session via official REST API v1.
    Supports international & domestic Visa/Mastercard/Amex cards in INR or USD.
    """
    stripe_secret, _, _ = get_stripe_keys()
    if not stripe_secret:
        raise RuntimeError('Stripe secret key is not configured in backend environment.')

    currency = str(invoice.currency or 'INR').lower()
    unit_amount = int((Decimal(str(invoice.amount)) * 100).quantize(Decimal('1')))
    if unit_amount <= 0:
        raise ValueError('Invoice amount must be greater than zero.')

    plan_name = invoice.plan.name if invoice.plan else 'ExiDash Subscription'
    cycle_label = 'Lifetime (One-Time)' if invoice.billing_cycle == 'LIFETIME' else ('Yearly' if invoice.billing_cycle == 'YEARLY' else 'Monthly')
    payload = {
        'mode': 'payment',
        'success_url': success_url,
        'cancel_url': cancel_url,
        'client_reference_id': invoice.invoice_number,
        'customer_email': getattr(user, 'email', '') or '',
        'metadata[invoice_id]': str(invoice.id),
        'metadata[invoice_number]': invoice.invoice_number,
        'metadata[tenant_id]': str(tenant.id),
        'metadata[plan_code]': invoice.plan.code if invoice.plan else '',
        'metadata[billing_cycle]': invoice.billing_cycle,
        'line_items[0][quantity]': '1',
        'line_items[0][price_data][currency]': currency,
        'line_items[0][price_data][unit_amount]': str(unit_amount),
        'line_items[0][price_data][product_data][name]': f'ExiDash — {plan_name} ({cycle_label})',
        'line_items[0][price_data][product_data][description]': f'Workspace: {tenant.name} · Invoice {invoice.invoice_number}',
    }

    resp = requests.post(
        'https://api.stripe.com/v1/checkout/sessions',
        data=payload,
        auth=(stripe_secret, ''),
        timeout=20,
    )
    if resp.status_code >= 400:
        try:
            err_msg = (resp.json().get('error') or {}).get('message') or resp.text[:240]
        except Exception:
            err_msg = resp.text[:240]
        raise RuntimeError(f'Stripe checkout creation failed: {err_msg}')
    data = resp.json()
    return {
        'session_id': data['id'],
        'checkout_url': data.get('url') or '',
        'currency': invoice.currency,
        'amount_display': float(invoice.amount),
    }


def retrieve_stripe_session(session_id):
    stripe_secret, _, _ = get_stripe_keys()
    if not stripe_secret:
        raise RuntimeError('Stripe secret key is not configured in backend environment.')
    resp = requests.get(
        f'https://api.stripe.com/v1/checkout/sessions/{session_id}',
        auth=(stripe_secret, ''),
        timeout=20,
    )
    if resp.status_code >= 400:
        raise RuntimeError('Could not retrieve Stripe checkout session.')
    return resp.json()


def verify_stripe_webhook_signature(raw_body, sig_header, tolerance_seconds=300):
    """Verify official Stripe-Signature header (`t=...,v1=...`) with replay protection."""
    _, _, webhook_secret = get_stripe_keys()
    if not webhook_secret or not sig_header:
        return False
    parts = {}
    v1_sigs = []
    for item in sig_header.split(','):
        if '=' not in item:
            continue
        k, v = item.split('=', 1)
        k = k.strip()
        v = v.strip()
        if k == 'v1':
            v1_sigs.append(v)
        else:
            parts[k] = v
    ts_raw = parts.get('t', '')
    if not ts_raw.isdigit() or not v1_sigs:
        return False
    ts = int(ts_raw)
    if abs(time.time() - ts) > tolerance_seconds:
        return False

    signed_payload = f'{ts}.'.encode('utf-8') + (raw_body or b'')
    expected = hmac.new(webhook_secret.encode('utf-8'), signed_payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in v1_sigs)


def activate_invoice_payment(invoice_id, *, payment_ref='', gateway_payment_id='', approved_by=None, source_note=''):
    """
    Idempotently mark a TenantInvoice as PAID and activate ONLY the billed invoice.plan
    and invoice.billing_cycle (never trusting client request parameters).
    """
    from saas.entitlements import get_tenant_subscription
    from saas.models import TenantInvoice
    from saas.notifications import create_platform_event_notification

    now = timezone.now()
    with transaction.atomic():
        inv = (
            TenantInvoice.objects.select_for_update(of=('self',))
            .select_related('tenant', 'subscription', 'plan')
            .filter(id=invoice_id)
            .first()
        )
        if not inv:
            return None, False

        if inv.status == 'PAID':
            return inv, False
        if inv.status == 'VOID':
            logger.warning(f'Refusing to activate VOID invoice {inv.invoice_number} (id={inv.id})')
            return inv, False

        sub = inv.subscription or get_tenant_subscription(inv.tenant_id, auto_create=True)
        billed_plan = inv.plan or sub.plan
        billed_cycle = inv.billing_cycle if inv.billing_cycle in ('MONTHLY', 'YEARLY') else 'MONTHLY'
        days = 365 if billed_cycle == 'YEARLY' else 30
        if sub.status == 'ACTIVE' and sub.current_period_end and sub.current_period_end > now:
            base = sub.current_period_end
        else:
            base = now
        sub.plan = billed_plan
        sub.billing_cycle = billed_cycle
        sub.preferred_currency = inv.currency if inv.currency in ('INR', 'USD') else sub.preferred_currency
        sub.status = 'ACTIVE'
        sub.current_period_end = base + timedelta(days=days)
        sub.paused_at = None
        sub.purge_warning_sent_at = None
        sub.save(update_fields=[
            'plan', 'billing_cycle', 'preferred_currency', 'status',
            'current_period_end', 'paused_at', 'purge_warning_sent_at', 'updated_at',
        ])
        period_start_date = timezone.localtime(base).date()
        period_end_date = timezone.localtime(sub.current_period_end).date()
        expiry_label = timezone.localtime(sub.current_period_end).strftime('%d %b %Y')

        inv.tenant.license_plan = billed_plan.code
        inv.tenant.is_active = True
        inv.tenant.save(update_fields=['license_plan', 'is_active', 'updated_at'])

        inv.status = 'PAID'
        inv.paid_at = now
        inv.period_start = period_start_date
        inv.period_end = period_end_date
        if payment_ref:
            inv.payment_ref = str(payment_ref)[:140]
        if gateway_payment_id:
            inv.gateway_payment_id = str(gateway_payment_id)[:140]
        if approved_by:
            inv.approved_by = approved_by
        if source_note:
            inv.notes = (f'{inv.notes}\n{source_note}'.strip() if inv.notes else source_note)[:1000]
        inv.save()

    try:
        create_platform_event_notification(
            tenant=inv.tenant,
            subscription=sub,
            notif_type='PAYMENT_RECEIVED',
            severity='INFO',
            title=f'Payment received — {inv.tenant.name} ({inv.currency} {inv.amount})',
            message=f'Invoice {inv.invoice_number} paid via {inv.gateway}. Plan "{billed_plan.name}" ({billed_cycle}) active: {expiry_label}. Ref: {inv.payment_ref or inv.gateway_payment_id or "-"}',
            dedup_key=f'payment_paid:{inv.id}',
        )
    except Exception as exc:
        logger.warning(f'Could not create payment notification for invoice {inv.id}: {exc}')

    try:
        from saas.notifications import send_tenant_welcome_download_email
        send_tenant_welcome_download_email(inv.tenant, sub, trigger='PAYMENT')
    except Exception as exc:
        logger.warning(f'Could not send welcome/download email for invoice {inv.id}: {exc}')

    return inv, True
