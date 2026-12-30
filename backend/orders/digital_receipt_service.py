"""
Dedicated Digital Receipt Service for POS & Online Orders.
Generates clean, emoji-free WhatsApp and SMS bill receipts.
Completely decoupled from models and can be removed or disabled at any time without database changes.
"""
import urllib.parse
from decimal import Decimal
from django.conf import settings
from orders.discount_utils import compute_order_discount_metrics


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
    store_name = getattr(store_obj, 'pos_display_name', None) or getattr(store_obj, 'name', None) or 'ExiDash Store'
    invoice_num = getattr(order, 'invoice_number', None) or getattr(order, 'order_id', None) or f"ED-POS-{order.id}"

    total_amount = Decimal(str(getattr(order, 'total_amount', 0.00) or getattr(order, 'payable_amount', 0.00)))
    savings = Decimal(str(getattr(order, 'savings_amount', 0.00) or 0.00))
    discount_amt = Decimal(str(getattr(order, 'discount_amount', 0.00) or 0.00))
    metrics = compute_order_discount_metrics(order)
    disc_pct_suffix = f" ({metrics['discount_pct_label']} OFF)" if metrics['discount_pct_label'] else ""
    sav_pct_suffix = f" ({metrics['savings_pct_label']} OFF)" if metrics['savings_pct_label'] else ""
    payment_method = str(getattr(order, 'payment_method', 'CASH')).upper()
    is_pay_later = payment_method == 'PAY_LATER'

    site_url = getattr(settings, 'SITE_URL', 'http://localhost:8000').rstrip('/')
    bill_url = f"{site_url}/bill/{invoice_num}/"

    msg = f"Greetings from *{store_name}*!\n\n"
    msg += f"Thank you so much for shopping with us today. It was a pleasure serving you, and we look forward to seeing you again soon!\n\n"
    msg += f"Your digital cash bill and verified QR code receipt are available here:\n{bill_url}\n\n"
    msg += f"*Bill Summary:*\n"
    msg += f"- Bill No: #{invoice_num}\n"
    msg += f"- Total Amount: Rs.{total_amount:.2f}\n"
    if discount_amt > 0:
        msg += f"- Discount Applied: Rs.{discount_amt:.2f}{disc_pct_suffix}\n"
    msg += f"- Payment Mode: {payment_method} {'(DUE)' if is_pay_later else '(PAID)'}\n"
    if savings > 0:
        msg += f"- Total Savings: Rs.{savings:.2f}{sav_pct_suffix}\n"
    msg += f"\nWishing you a wonderful day ahead!"

    return msg


def format_sms_bill_text(order, store=None):
    """Format short emoji-free SMS text message."""
    store_obj = store or getattr(order, 'store', None)
    store_name = getattr(store_obj, 'pos_display_name', None) or getattr(store_obj, 'name', None) or 'ExiDash Store'
    invoice_num = getattr(order, 'invoice_number', None) or getattr(order, 'order_id', None) or f"ED-POS-{order.id}"
    total = getattr(order, 'total_amount', 0.00) or getattr(order, 'payable_amount', 0.00)
    payment_method = str(getattr(order, 'payment_method', 'CASH')).upper()
    return f"Dear Customer, thank you for shopping at {store_name}! Your bill #{invoice_num} for Rs.{float(total):.2f} is paid via {payment_method}. Retain this SMS as invoice proof. Have a great day!"

