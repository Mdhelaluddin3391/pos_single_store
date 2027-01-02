"""
Dedicated Digital Receipt Service for POS & Online Orders.
Generates clean, emoji-free WhatsApp and SMS bill receipts.
Completely decoupled from models and can be removed or disabled at any time without database changes.
"""
import hashlib
import hmac
import urllib.parse
from decimal import Decimal
from django.conf import settings
from orders.discount_utils import compute_order_discount_metrics


def make_receipt_token(invoice_num: str) -> str:
    """Stateless 16-char HMAC-SHA256 signature for public e-bill URLs (zero DB change)."""
    clean = str(invoice_num or "").strip().upper()
    if not clean:
        return ""
    secret = str(getattr(settings, "SECRET_KEY", "exidash-receipt-key")).encode("utf-8")
    return hmac.new(secret, f"ebill:{clean}".encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def verify_receipt_token(invoice_num: str, token: str) -> bool:
    if not invoice_num or not token:
        return False
    expected = make_receipt_token(invoice_num)
    return bool(expected) and hmac.compare_digest(expected, str(token).strip().lower())


def build_signed_bill_url(order, site_url: str | None = None) -> str:
    invoice_num = getattr(order, "invoice_number", None) or getattr(order, "order_id", None) or f"INV-{order.id}"
    base = (site_url or getattr(settings, "SITE_URL", "http://localhost:8000")).rstrip("/")
    tok = make_receipt_token(invoice_num)
    return f"{base}/bill/{invoice_num}/?t={tok}"


def mask_phone_pii(phone: str) -> str:
    digits = "".join(c for c in str(phone or "") if c.isdigit())
    if len(digits) < 4:
        return ""
    return f"{'*' * max(4, len(digits) - 4)}{digits[-4:]}"


def clean_phone_number(phone):
    """Normalize phone to international format without plus or symbols."""
    if not phone:
        return ""
    digits = "".join(filter(str.isdigit, str(phone)))
    if len(digits) == 10:
        return "91" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        return "91" + digits[1:]
    return digits


def format_whatsapp_bill_text(order, store=None):
    """
    Format a warm, cheerful, emoji-free digital receipt message containing the live tunnel e-bill link.
    """
    if not order:
        return ""

    store_obj = store or getattr(order, 'store', None)
    store_name = getattr(store_obj, 'pos_display_name', None) or getattr(store_obj, 'name', None) or 'Our Store'
    invoice_num = getattr(order, 'invoice_number', None) or getattr(order, 'order_id', None) or f"INV-{order.id}"

    total_amount = Decimal(str(getattr(order, 'total_amount', 0.00) or getattr(order, 'payable_amount', 0.00)))
    savings = Decimal(str(getattr(order, 'savings_amount', 0.00) or 0.00))
    discount_amt = Decimal(str(getattr(order, 'discount_amount', 0.00) or 0.00))
    metrics = compute_order_discount_metrics(order)
    disc_pct_suffix = f" ({metrics['discount_pct_label']} OFF)" if metrics['discount_pct_label'] else ""
    sav_pct_suffix = f" ({metrics['savings_pct_label']} OFF)" if metrics['savings_pct_label'] else ""
    payment_method = str(getattr(order, 'payment_method', 'CASH')).upper()
    is_pay_later = payment_method == 'PAY_LATER'
    pm_label = {'PAY_LATER': 'Pay Later', 'CASH': 'Cash', 'UPI': 'UPI', 'CARD': 'Card', 'CHEQUE': 'Cheque', 'MIXED': 'Split Payment'}.get(payment_method, payment_method)

    site_url = getattr(settings, 'SITE_URL', 'http://localhost:8000').rstrip('/')
    bill_url = build_signed_bill_url(order, site_url=site_url)

    msg = f"Greetings from *{store_name}*!\n\n"
    msg += f"Thank you for shopping with us today. We look forward to serving you again!\n\n"
    msg += f"Your digital invoice and verified QR receipt are available here:\n{bill_url}\n\n"
    msg += f"*Bill Summary:*\n"
    msg += f"- Invoice No: #{invoice_num}\n"
    msg += f"- Total Amount: Rs.{total_amount:.2f}\n"
    if discount_amt > 0:
        msg += f"- Discount Applied: Rs.{discount_amt:.2f}{disc_pct_suffix}\n"
    msg += f"- Payment Mode: {pm_label} {'(Due)' if is_pay_later else '(Paid)'}\n"
    if savings > 0:
        msg += f"- Total Savings: Rs.{savings:.2f}{sav_pct_suffix}\n"
    msg += f"\nWishing you a wonderful day ahead!"

    return msg


def format_sms_bill_text(order, store=None):
    """Format short emoji-free SMS text message."""
    store_obj = store or getattr(order, 'store', None)
    store_name = getattr(store_obj, 'pos_display_name', None) or getattr(store_obj, 'name', None) or 'Our Store'
    invoice_num = getattr(order, 'invoice_number', None) or getattr(order, 'order_id', None) or f"INV-{order.id}"
    total = getattr(order, 'total_amount', 0.00) or getattr(order, 'payable_amount', 0.00)
    payment_method = str(getattr(order, 'payment_method', 'CASH')).upper()
    pm_label = {'PAY_LATER': 'Pay Later', 'CASH': 'Cash', 'UPI': 'UPI', 'CARD': 'Card', 'CHEQUE': 'Cheque', 'MIXED': 'Split Payment'}.get(payment_method, payment_method)
    status_phrase = "recorded on your Pay Later account" if payment_method == 'PAY_LATER' else f"paid via {pm_label}"
    return f"Dear Customer, thank you for shopping at {store_name}! Your invoice #{invoice_num} for Rs.{float(total):.2f} is {status_phrase}. Retain this SMS as invoice proof."

