"""
Dedicated Standalone Digital Receipt View.
Independent of customer_app and store_app.
Publicly accessible via Cloudflare tunnel: https://exidash.feroxtimes.com/bill/<invoice_id>/
"""

import io
import logging
from decimal import Decimal
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

from django.http import HttpResponse
from django.shortcuts import render
from django.utils.safestring import mark_safe
from django.conf import settings

try:
    import qrcode
    import qrcode.image.svg
    HAS_QRCODE = True
except ImportError:
    HAS_QRCODE = False
    qrcode = None

from orders.models import Order
from orders.discount_utils import compute_order_discount_metrics


def generate_qr_svg(text):
    """
    Generate pure vector SVG QR code server-side for zero-delay instant rendering.
    """
    if not HAS_QRCODE or not qrcode:
        return ""
    try:
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=1,
        )
        qr.add_data(str(text))
        qr.make(fit=True)
        factory = qrcode.image.svg.SvgPathImage
        img = qr.make_image(image_factory=factory)
        with io.BytesIO() as stream:
            img.save(stream)
            svg_xml = stream.getvalue().decode('utf-8')
        if '<svg' in svg_xml:
            svg_xml = svg_xml[svg_xml.find('<svg'):]
        return svg_xml
    except Exception as e:
        logger.warning(f"QR SVG generation error: {e}")
        return ""


def qr_image_view(request, invoice_id):
    """
    Serves a PNG image of the QR code for WhatsApp Open Graph link previews (og:image).
    """
    if not HAS_QRCODE or not qrcode:
        return HttpResponse(b"", content_type="image/png", status=503)
    invoice_id = str(invoice_id).strip()
    order = (
        Order.objects.filter(invoice_number__iexact=invoice_id).first()
        or Order.objects.filter(order_id__iexact=invoice_id).first()
    )
    if not order:
        return HttpResponse(b"", content_type="image/png", status=404)

    raw_val = order.invoice_number or order.order_id or invoice_id

    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(str(raw_val))
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    with io.BytesIO() as stream:
        img.save(stream, format="PNG")
        png_bytes = stream.getvalue()
    return HttpResponse(png_bytes, content_type="image/png")


def digital_receipt_view(request, invoice_id):
    """
    Renders a public, mobile-first, high-performance digital receipt slip with QR code.
    Accessible without requiring user login so customers can view it instantly.
    """
    invoice_id = str(invoice_id).strip()
    
    # 1. Exact order lookup by invoice_number or order_id (no sequential numeric ID / substring enumeration)
    order = (
        Order.objects.filter(invoice_number__iexact=invoice_id).select_related('store', 'user', 'cashier').first()
        or Order.objects.filter(order_id__iexact=invoice_id).select_related('store', 'user', 'cashier').first()
    )

    if not order:
        return render(
            request, 
            'digital_receipt/not_found.html', 
            {'invoice_id': invoice_id},
            status=404
        )

    # 2. Extract Store Details
    store = order.store
    pos_brand = getattr(store, 'pos_display_name', '') if store else ''
    online_brand = getattr(store, 'name', '') if store else ''
    display_store_name = (
        (pos_brand or online_brand or "STORE").upper()
    ) if order.order_type == 'OFFLINE' else (online_brand or pos_brand or "STORE").upper()

    store_address = (getattr(store, 'address', '') or '') if store else ""
    store_gstin = str(getattr(store, 'gstin', '') or '').strip() if store else ""
    has_store_gstin = bool(store_gstin)
    store_phone = (getattr(store, 'support_phone', '') or '') if store else ""
    store_trade_name = (getattr(store, 'pos_display_name', '') or getattr(store, 'name', '') or '') if store else ""
    store_email = (getattr(store, 'support_email', '') or '') if store else ""
    store_website = (getattr(store, 'website_url', '') or '') if store else ""
    store_logo_url = ""
    if store and getattr(store, 'logo', None):
        try:
            store_logo_url = request.build_absolute_uri(store.logo.url)
        except Exception:
            try:
                store_logo_url = store.logo.url
            except Exception:
                store_logo_url = ""

    # 3. Customer & Cashier Info
    user = order.user
    customer_name = order.customer_name or (getattr(user, 'name', None) if user else None) or "Valued Customer"
    customer_phone = order.customer_phone or (getattr(user, 'phone', '') if user else "")

    # Swap phone/name if transposed
    clean_cust_name = ''.join(c for c in str(customer_name) if c.isdigit())
    if len(clean_cust_name) >= 10 and not any(c.isdigit() for c in str(customer_phone)):
        customer_name, customer_phone = customer_phone or "Valued Customer", customer_name

    cashier_name = ""
    if order.cashier:
        cashier_name = getattr(order.cashier, 'name', None) or getattr(order.cashier, 'phone', '') or ''

    # 4. Formatted Date & Time (IST)
    ist = ZoneInfo('Asia/Kolkata')
    order_time_ist = order.created_at.astimezone(ist)
    formatted_date_time = order_time_ist.strftime('%d %b %Y, %I:%M %p')

    # 5. Process Active Items & Return Policy (Preloaded to eliminate N+1 queries)
    raw_items = order.items.filter(is_cancelled=False).select_related('product', 'product__parent_product', 'pos_item')
    processed_items = []
    total_qty = 0
    subtotal = Decimal('0.00')

    exchangeable_count = 0
    non_exchangeable_count = 0

    for idx, item in enumerate(raw_items, 1):
        qty = item.quantity if order.order_type == 'OFFLINE' else (item.picked_quantity or item.quantity)
        qty = qty or 1
        price = Decimal(str(item.price or 0))
        line_total = price * qty
        subtotal += line_total
        total_qty += qty

        prod = getattr(item, 'product', None)
        parent_prod = getattr(prod, 'parent_product', None) if prod else None
        is_exch = bool(
            item.is_exchangeable
            or (getattr(item, 'pos_item_id', None) is not None)
            or (prod and (
                prod.is_exchangeable
                or (prod.policy_type and prod.policy_type != 'NON_RETURNABLE')
                or (prod.return_window_days and prod.return_window_days > 0)
            ))
            or (parent_prod and (
                parent_prod.is_exchangeable
                or (parent_prod.policy_type and parent_prod.policy_type != 'NON_RETURNABLE')
                or (parent_prod.return_window_days and parent_prod.return_window_days > 0)
            ))
        )
        is_gift = bool(getattr(item, 'is_free_gift', False) or price <= Decimal('0.00'))
        if not is_gift:
            if is_exch:
                exchangeable_count += 1
            else:
                non_exchangeable_count += 1

        processed_items.append({
            'idx': idx,
            'name': item.product_name,
            'quantity': qty,
            'price': price,
            'line_total': line_total,
            'is_exchangeable': is_exch,
            'is_free_gift': is_gift,
        })

    total_items = len(processed_items)
    is_mixed = (exchangeable_count > 0 and non_exchangeable_count > 0)

    # Dynamic Return Policy Determination
    if total_items == 0:
        policy_header = "RETAIL TAX INVOICE" if has_store_gstin else "RETAIL BILL / RECEIPT"
        policy_text = "Please retain this original receipt for eligible returns/exchanges within 7 days."
        qr_note = ""
    elif exchangeable_count == 0 and non_exchangeable_count > 0:
        policy_header = "ALL ITEMS FINAL SALE"
        policy_text = "Perishable, grocery & hygiene items on this receipt are strictly non-returnable once accepted."
        qr_note = ""
    elif is_mixed:
        policy_header = "CONDITIONAL RETURN POLICY"
        policy_text = "7-day exchange applicable ONLY on items without (*) with original receipt. Perishables and items marked (*) are strictly final sale."
        qr_note = ""
    else:
        policy_header = "7-DAY EXCHANGE AVAILABLE"
        custom_policy = getattr(store, 'return_policy_text', None) if store else None
        if custom_policy and 'packaged grocery' not in custom_policy.lower():
            policy_text = custom_policy
        else:
            receipt_term = "tax invoice" if has_store_gstin else "bill/receipt"
            policy_text = f"7-day exchange available on eligible sealed packaged goods with original {receipt_term}. Perishables strictly excluded once accepted."
        qr_note = ""

    # Mark asterisk for non-returnable paid items if mixed cart
    for item in processed_items:
        item['show_asterisk'] = is_mixed and not item['is_exchangeable'] and not item.get('is_free_gift')

    # 6. Payment Modes & Pay Later Ledger (POS Offline only)
    payments = list(order.payments.all())
    invoice_number = order.invoice_number or order.order_id or (
        f"ED-POS-{order.id}" if order.order_type == 'OFFLINE' else f"ED-INV-{order.id}"
    )

    pay_later_details = None
    if order.order_type == 'OFFLINE':
        try:
            from orders.passbook import get_order_pay_later_details
            pay_later_details = get_order_pay_later_details(order)
        except Exception as e:
            logger.debug("PayLater extraction note: %s", e)

    is_pay_later = (
        order.order_type == 'OFFLINE' and (
            str(order.payment_method).upper() == 'PAY_LATER'
            or any(str(p.payment_method).upper() == 'PAY_LATER' for p in payments)
            or bool(pay_later_details)
        )
    )

    # 7. GST Tax Analysis & HSN/Slab-wise Breakdown (Inclusive MRP Retail Tax Standard)
    from orders.gst_utils import compute_order_gst_breakdown
    gst_breakdown = compute_order_gst_breakdown(order)
    gst_slabs = {}
    for s in gst_breakdown.get('slabs', []):
        key = f"{s['hsn_code']}_{s['gst_rate']}"
        gst_slabs[key] = {
            'hsn_code': s['hsn_code'],
            'rate': s['gst_rate'],
            'cgst_rate': s['cgst_rate'],
            'sgst_rate': s['sgst_rate'],
            'taxable_amount': Decimal(str(s['taxable_value'])),
            'cgst_amount': Decimal(str(s['cgst_amount'])),
            'sgst_amount': Decimal(str(s['sgst_amount'])),
            'total_tax': Decimal(str(s['total_tax'])),
        }

    total_taxable_value = Decimal(str(gst_breakdown.get('total_taxable', 0)))
    total_gst_amount = Decimal(str(gst_breakdown.get('total_gst', 0)))
    has_order_tax = bool(order.tax and order.tax > Decimal('0.00'))
    has_active_gst = bool(gst_breakdown.get('gst_enabled')) and (
        total_gst_amount > Decimal('0.00') or (has_store_gstin and len(gst_slabs) > 0)
    )

    if not has_active_gst and has_order_tax:
        has_active_gst = True
        total_gst_amount = order.tax

    # 8. Generate Server-Side SVG QR Code (Direct embedded, zero client delay)
    qr_svg = ""
    try:
        qr_svg = mark_safe(generate_qr_svg(invoice_number))
    except Exception as e:
        logger.error("QR SVG generation error: %s", e)

    site_url = getattr(settings, 'SITE_URL', 'http://localhost:8000').rstrip('/')
    bill_url = f"{site_url}/bill/{invoice_number}/"
    og_image_url = f"{site_url}/bill/{invoice_number}/qr.png"

    expected_total = (subtotal + (order.delivery_fee or Decimal('0.00')) + (order.handling_fee or Decimal('0.00')) + (order.delivery_tip or Decimal('0.00')) + (order.tax or Decimal('0.00')) - (order.discount_amount or Decimal('0.00'))).quantize(Decimal('0.01'))
    round_off_amount = ((order.total_amount or Decimal('0.00')) - expected_total).quantize(Decimal('0.01'))

    default_bill_config = {
        'show_logo_mark': True,
        'show_address': True,
        'show_phone': True,
        'show_email_website': False,
        'show_gstin': True,
        'show_tax_breakdown': True,
        'show_cashier': True,
        'show_customer': True,
        'show_item_sku': False,
        'show_item_mrp': True,
        'show_savings_banner': True,
        'show_payment_breakdown': True,
        'show_qr_code': True,
        'show_return_policy': True,
        'header_tagline': '',
        'footer_message': 'Thank you for shopping with us! Visit again.',
    }
    raw_bill_cfg = getattr(store, 'bill_config', None) if store else None
    if isinstance(raw_bill_cfg, dict):
        bill_config = {**default_bill_config, **raw_bill_cfg}
    else:
        bill_config = dict(default_bill_config)
    bill_template = (getattr(store, 'bill_template', None) or 'CLASSIC_THERMAL') if store else 'CLASSIC_THERMAL'

    context = {
        'order': order,
        'order_type': order.order_type,
        'bill_template': bill_template,
        'bill_config': bill_config,
        'invoice_number': invoice_number,
        'bill_url': bill_url,
        'display_store_name': display_store_name,
        'store_trade_name': store_trade_name,
        'store_address': store_address,
        'store_gstin': store_gstin,
        'has_store_gstin': has_store_gstin,
        'store_phone': store_phone,
        'store_email': store_email,
        'store_website': store_website,
        'store_logo_url': store_logo_url,
        'customer_name': customer_name,
        'customer_phone': customer_phone,
        'delivery_address': order.address_text if order.order_type == 'ONLINE' else '',
        'cashier_name': cashier_name,
        'formatted_date_time': formatted_date_time,
        'items': processed_items,
        'total_items': total_items,
        'total_qty': total_qty,
        'subtotal': subtotal,
        'delivery_fee': order.delivery_fee or Decimal('0.00'),
        'handling_fee': order.handling_fee or Decimal('0.00'),
        'round_off': round_off_amount,
        'delivery_tip': order.delivery_tip or Decimal('0.00'),
        'tax': order.tax or Decimal('0.00'),
        'discount_amount': order.discount_amount or Decimal('0.00'),
        'pos_discount_tier_name': getattr(order.pos_discount_tier, 'name', None) if getattr(order, 'pos_discount_tier', None) else None,
        'savings_amount': order.savings_amount or Decimal('0.00'),
        'discount_metrics': compute_order_discount_metrics(order, explicit_subtotal=subtotal),
        'total_amount': order.total_amount or Decimal('0.00'),
        'payment_method': order.payment_method or 'CASH',
        'payments': payments,
        'has_split_payments': len(payments) > 1,
        'is_pay_later': is_pay_later,
        'pay_later_details': pay_later_details,
        'has_active_gst': has_active_gst,
        'gst_slabs': gst_slabs,
        'total_taxable_value': total_taxable_value,
        'total_gst_amount': total_gst_amount,
        'policy_header': policy_header,
        'policy_text': policy_text,
        'qr_note': qr_note,
        'is_mixed': is_mixed,
        'qr_svg': qr_svg,
        'og_image_url': og_image_url,
    }

    return render(request, 'digital_receipt/bill.html', context)


def a4_gst_invoice_view(request, invoice_id):
    """Printable A4 B2B/B2C GST Tax Invoice with HSN/CGST/SGST breakdown & QR code."""
    from html import escape
    from django.db.models import Q
    order = Order.objects.select_related('store').prefetch_related('items', 'payments').filter(
        Q(invoice_number__iexact=invoice_id) | Q(order_id__iexact=invoice_id)
    ).first()
    if not order and str(invoice_id).isdigit():
        order = Order.objects.select_related('store').prefetch_related('items', 'payments').filter(id=int(invoice_id)).first()
    if not order:
        return HttpResponse("<h2>Invoice not found</h2>", status=404)

    store = order.store
    store_name = escape(getattr(store, 'name', '') or 'Retail Store')
    store_addr = escape(getattr(store, 'address', '') or '')
    raw_store_gst = str(getattr(store, 'gstin', '') or getattr(store, 'gst_number', '') or '').strip()
    has_store_gst = bool(raw_store_gst)
    store_gst_html = f"<div style='font-size:12px;margin-top:2px;'><b>GSTIN:</b> {escape(raw_store_gst)}</div>" if has_store_gst else ""
    doc_title = "TAX INVOICE" if has_store_gst else "RETAIL INVOICE"
    inv_no = escape(order.invoice_number or order.order_id or str(order.id))
    dt = order.created_at.strftime('%d-%b-%Y %H:%M') if order.created_at else ''
    cust = escape(order.customer_name or 'Walk-in Customer')
    phone = escape(order.customer_phone or '—')
    qr_svg = generate_qr_svg(inv_no)

    rows_html = []
    tot_taxable = Decimal('0.00')
    tot_gst = Decimal('0.00')
    for idx, it in enumerate(order.items.all(), start=1):
        qty = Decimal(str(it.quantity or 0))
        rate = Decimal(str(it.price or 0))
        line_gross = (qty * rate).quantize(Decimal('0.01'))
        raw_gst = getattr(it, 'gst_rate', None)
        if raw_gst is None:
            prod = getattr(it, 'product', None)
            pos_it = getattr(it, 'pos_item', None)
            raw_gst = getattr(prod, 'gst_rate', None) if (prod and getattr(prod, 'gst_rate', None) is not None) else getattr(pos_it, 'gst_rate', 0)
        gst_rate = Decimal(str(raw_gst or 0))
        if gst_rate > 0:
            taxable = (line_gross / (Decimal('1') + gst_rate / Decimal('100'))).quantize(Decimal('0.01'))
            gst_amt = line_gross - taxable
        else:
            taxable = line_gross
            gst_amt = Decimal('0.00')
        half = (gst_amt / Decimal('2')).quantize(Decimal('0.01'))
        tot_taxable += taxable
        tot_gst += gst_amt
        raw_hsn = (getattr(it, 'hsn_code', None) or '').strip()
        if not raw_hsn:
            prod = getattr(it, 'product', None)
            pos_it = getattr(it, 'pos_item', None)
            raw_hsn = (getattr(prod, 'hsn_code', None) or '').strip() or (getattr(pos_it, 'hsn_code', None) or '').strip()
        hsn = escape(raw_hsn or '—')
        rows_html.append(
            f"<tr><td>{idx}</td><td><b>{escape(it.product_name)}</b></td><td>{hsn}</td>"
            f"<td class='r'>{qty:g}</td><td class='r'>₹{rate:.2f}</td><td class='r'>₹{taxable:.2f}</td>"
            f"<td class='r'>{gst_rate:g}%</td><td class='r'>₹{half:.2f}</td><td class='r'>₹{gst_amt-half:.2f}</td>"
            f"<td class='r'><b>₹{line_gross:.2f}</b></td></tr>"
        )

    pays_html = ", ".join(f"{escape(p.payment_method)}: ₹{Decimal(str(p.amount)):.2f}" for p in order.payments.all()) or escape(order.payment_method or 'CASH')
    html = f"""<!doctype html><html><head><meta charset='utf-8'><title>{doc_title} {inv_no}</title>
<style>
@page {{ size: A4; margin: 14mm; }}
body {{ font-family: Arial, sans-serif; color: #172B4D; margin: 0; padding: 20px; background: #fff; }}
.box {{ max-width: 820px; margin: auto; border: 1px solid #cbd5e1; padding: 24px; border-radius: 6px; }}
.top {{ display: flex; justify-content: space-between; border-bottom: 2px solid #172B4D; padding-bottom: 14px; }}
.badge {{ background: #172B4D; color: #fff; padding: 4px 10px; border-radius: 4px; font-size: 12px; font-weight: bold; display: inline-block; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 16px; font-size: 12px; }}
th, td {{ border: 1px solid #cbd5e1; padding: 7px 8px; }}
th {{ background: #f1f5f9; text-align: left; }}
.r {{ text-align: right; }}
.tot {{ margin-top: 14px; display: flex; justify-content: space-between; align-items: flex-start; }}
.qr svg {{ width: 88px; height: 88px; }}
.btn {{ margin: 12px auto; display: block; padding: 8px 18px; background: #16A34A; color: #fff; border: none; border-radius: 6px; cursor: pointer; font-weight: bold; }}
@media print {{ .btn {{ display: none; }} .box {{ border: none; padding: 0; }} }}
</style></head><body>
<button class='btn' onclick='window.print()'>Print / Save as A4 PDF</button>
<div class='box'>
  <div class='top'>
    <div>
      <span class='badge'>{doc_title}</span>
      <h2 style='margin:8px 0 4px;'>{store_name}</h2>
      <div style='font-size:12px;color:#475569;'>{store_addr}</div>
      {store_gst_html}
    </div>
    <div style='text-align:right;font-size:12px;'>
      <div><b>Invoice No:</b> {inv_no}</div>
      <div><b>Date:</b> {dt}</div>
      <div style='margin-top:8px;'><b>Bill To:</b> {cust}</div>
      <div><b>Phone:</b> {phone}</div>
    </div>
  </div>
  <table>
    <thead><tr><th>#</th><th>Item Description</th><th>HSN</th><th class='r'>Qty</th><th class='r'>Rate</th><th class='r'>Taxable</th><th class='r'>GST%</th><th class='r'>CGST</th><th class='r'>SGST</th><th class='r'>Amount</th></tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table>
  <div class='tot'>
    <div style='font-size:12px;'>
      <div class='qr'>{qr_svg}</div>
      <div style='margin-top:6px;'><b>Payment:</b> {pays_html}</div>
    </div>
    <table style='width:290px;margin-top:0;'>
      <tr><td>Taxable Value</td><td class='r'>₹{tot_taxable:.2f}</td></tr>
      <tr><td>CGST Total</td><td class='r'>₹{(tot_gst/Decimal('2')):.2f}</td></tr>
      <tr><td>SGST Total</td><td class='r'>₹{(tot_gst - (tot_gst/Decimal('2'))):.2f}</td></tr>
      <tr><td>Discount</td><td class='r'>−₹{Decimal(str(order.discount_amount or 0)):.2f}</td></tr>
      <tr style='background:#172B4D;color:#fff;font-size:15px;'><td><b>Grand Total</b></td><td class='r'><b>₹{Decimal(str(order.total_amount or 0)):.2f}</b></td></tr>
    </table>
  </div>
  <div style='margin-top:26px;font-size:11px;color:#64748b;display:flex;justify-content:space-between;'>
    <span>Subject to local jurisdiction. Goods once sold can be returned per store policy.</span>
    <span><b>Authorized Signatory</b></span>
  </div>
</div></body></html>"""
    return HttpResponse(html, content_type='text/html; charset=utf-8')
