import io
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from inventory.models import Store

def get_order_pay_later_details(order):
    """
    Computes exact historical customer credit ledger details at the time of this order.
    Guarantees that re-printing an old bill prints the exact dues as of that moment,
    rather than today's live/dynamic customer total_due.
    """
    try:
        if getattr(order, 'order_type', 'OFFLINE') != 'OFFLINE':
            return None
        pm = str(getattr(order, 'payment_method', '') or '').upper()
        if pm not in ('PAY_LATER', 'MIXED', 'SPLIT', ''):
            prefetched = getattr(order, '_prefetched_objects_cache', {})
            if 'payments' in prefetched:
                if not any(str(p.payment_method).upper() == 'PAY_LATER' for p in prefetched['payments']):
                    return None
            else:
                return None

        from orders.models import PayLaterLedger
        from django.db.models import Q, Sum

        ledger = PayLaterLedger.objects.filter(order=order, type='DEBIT').select_related('customer').first()
        if not ledger or not ledger.customer:
            return None

        cust = ledger.customer
        current_bill = float(ledger.amount or 0.0)

        # Net balance of all customer transactions strictly before this order's debit entry
        entries_before = PayLaterLedger.objects.filter(customer=cust).filter(
            Q(created_at__lt=ledger.created_at) | Q(created_at=ledger.created_at, id__lt=ledger.id)
        )
        dr_before = entries_before.filter(type='DEBIT').aggregate(s=Sum('amount'))['s'] or 0
        cr_before = entries_before.filter(type='CREDIT').aggregate(s=Sum('amount'))['s'] or 0

        previous_due = max(0.0, round(float(dr_before - cr_before), 2))
        total_due_at_time = round(previous_due + current_bill, 2)

        cred_lim = float(cust.credit_limit) if cust.credit_limit is not None else None
        avail_cred = max(0.0, round(cred_lim - total_due_at_time, 2)) if cred_lim is not None else None

        return {
            'previous_due': previous_due,
            'current_bill': current_bill,
            'total_due': total_due_at_time,
            'credit_limit': cred_lim,
            'available_credit': avail_cred,
            'current_live_due': float(cust.total_due or 0.0),
            'customer_name': cust.name,
            'customer_phone': cust.phone
        }
    except Exception as e:
        return None

def generate_customer_passbook_pdf(customer, store=None):
    """
    Generate an authentic 2-column bank passbook style A4 PDF for PosCustomer.
    Returns bytes of the compiled PDF.
    """
    if store is None:
        last_debit = customer.ledger.filter(order__store__isnull=False).select_related('order__store').order_by('-created_at').first()
        if last_debit and last_debit.order:
            store = last_debit.order.store
        else:
            st_qs = Store.objects.filter(is_active=True)
            if getattr(customer, 'tenant_id', None):
                st_qs = st_qs.filter(tenant_id=customer.tenant_id)
            store = st_qs.first() or Store.objects.filter(tenant_id=getattr(customer, 'tenant_id', None)).first()
    ist = ZoneInfo("Asia/Kolkata")

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=20,
        leftMargin=20,
        topMargin=20,
        bottomMargin=20
    )
    elements = []

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("Title", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=16, alignment=1, spaceAfter=2)
    sub_style = ParagraphStyle("Sub", parent=styles["Normal"], fontName="Helvetica", fontSize=8.5, alignment=1, textColor=colors.HexColor("#475569"), spaceAfter=4)
    badge_style = ParagraphStyle("Badge", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=9, alignment=1, textColor=colors.white)

    cell_style = ParagraphStyle("Cell", parent=styles["Normal"], fontName="Helvetica", fontSize=7.5, leading=9)
    cell_bold = ParagraphStyle("CellB", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=9)
    cell_red = ParagraphStyle("CellR", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=9, textColor=colors.HexColor("#b91c1c"))
    cell_green = ParagraphStyle("CellG", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=9, textColor=colors.HexColor("#15803d"))
    th_style = ParagraphStyle("TH", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=7.5, leading=9, textColor=colors.white)

    # Store Header
    s_name = (getattr(store, 'pos_display_name', '') or getattr(store, 'name', '')) if store else "Store"
    s_addr = (store.address or "") if store else ""
    s_phone = (getattr(store, 'support_phone', '') or '') if store else ""
    elements.append(Paragraph(xml_escape(s_name.upper()), title_style))
    contact_suffix = f" | Contact: {xml_escape(s_phone)}" if s_phone else ""
    elements.append(Paragraph(f"{xml_escape(s_addr)}{contact_suffix}", sub_style))

    # Badge Bar
    badge_tbl = Table([[Paragraph("CUSTOMER ACCOUNT PASSBOOK &amp; LEDGER STATEMENT (A4)", badge_style)]], colWidths=[555], rowHeights=[18])
    badge_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#1e293b")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    elements.append(badge_tbl)
    elements.append(Spacer(1, 6))

    # Customer Profile Box (use Rs. instead of ₹ because built-in Helvetica lacks the Rupee glyph)
    due_val = f"Rs. {customer.total_due:,.2f}" if customer.total_due else "Rs. 0.00"
    limit_val = f"Rs. {customer.credit_limit:,.2f}" if customer.credit_limit else "Not Set"
    cust_name_safe = xml_escape(str(customer.name or ""))
    cust_phone_safe = xml_escape(str(customer.phone or ""))
    cust_data = [
        [Paragraph(f"<b>Customer Name:</b> {cust_name_safe}", cell_style), Paragraph("<b>Account Type:</b> PayLater / Store Credit", cell_style)],
        [Paragraph(f"<b>Mobile Number:</b> +91 {cust_phone_safe}", cell_style), Paragraph(f"<b>Credit Limit:</b> {limit_val}", cell_style)],
        [Paragraph(f"<b>Customer ID:</b> CUST-{customer.id:04d}", cell_style), Paragraph(f"<b>Current Balance Outstanding:</b> <font color=\"#b91c1c\"><b>{due_val} (Due)</b></font>", cell_style)],
    ]
    cust_tbl = Table(cust_data, colWidths=[277, 278])
    cust_tbl.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    elements.append(cust_tbl)
    elements.append(Spacer(1, 8))

    # Table of transactions (Rs. used instead of ₹ so ReportLab Helvetica renders cleanly)
    table_data = [
        [
            Paragraph("#", th_style),
            Paragraph("Date &amp; Time", th_style),
            Paragraph("Particulars / Description", th_style),
            Paragraph("Reference", th_style),
            Paragraph("Debit (+)", th_style),
            Paragraph("Credit (-)", th_style),
            Paragraph("Balance (Rs.)", th_style),
        ]
    ]

    from decimal import Decimal
    entries = customer.ledger.all().order_by("created_at", "id")
    bal = Decimal("0.00")
    total_dr = Decimal("0.00")
    total_cr = Decimal("0.00")

    for idx, e in enumerate(entries, 1):
        amt = Decimal(str(e.amount or "0.00")).quantize(Decimal("0.01"))
        if e.type == "DEBIT":
            bal += amt
            total_dr += amt
            dr_p = Paragraph(f"Rs. {amt:,.2f}", cell_red)
            cr_p = Paragraph("-", cell_style)
        else:
            bal -= amt
            total_cr += amt
            dr_p = Paragraph("-", cell_style)
            cr_p = Paragraph(f"Rs. {amt:,.2f}", cell_green)

        dt = e.created_at.astimezone(ist).strftime("%d-%m-%Y %I:%M %p")
        ref = f"Order #{e.order_id}" if e.order_id else "-"
        bal_p = Paragraph(f"<b>Rs. {bal:,.2f}</b>", cell_bold)

        table_data.append([
            Paragraph(str(idx), cell_style),
            Paragraph(dt, cell_style),
            Paragraph(xml_escape(str(e.description or "-")), cell_style),
            Paragraph(xml_escape(ref), cell_style),
            dr_p,
            cr_p,
            bal_p,
        ])

    col_widths = [22, 95, 178, 65, 60, 60, 75]
    ledger_tbl = Table(table_data, colWidths=col_widths, repeatRows=1)

    t_style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("ALIGN", (3, 0), (3, -1), "CENTER"),
        ("ALIGN", (4, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    for i in range(1, len(table_data)):
        if i % 2 == 0:
            t_style.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#f8fafc")))
        t_style.append(("BACKGROUND", (6, i), (6, i), colors.HexColor("#f1f5f9")))

    ledger_tbl.setStyle(TableStyle(t_style))
    elements.append(ledger_tbl)
    elements.append(Spacer(1, 10))

    # Summary Box
    sum_data = [
        [
            Paragraph(f"<b>TOTAL PURCHASES / DEBITS</b><br/><font size=\"10\"><b>Rs. {total_dr:,.2f}</b></font>", cell_style),
            Paragraph(f"<b>TOTAL PAYMENTS / CREDITS</b><br/><font size=\"10\" color=\"#15803d\"><b>Rs. {total_cr:,.2f}</b></font>", cell_style),
            Paragraph(f"<b>NET CLOSING BALANCE DUE</b><br/><font size=\"11\" color=\"#b91c1c\"><b>Rs. {(total_dr - total_cr):,.2f}</b></font>", cell_style),
        ]
    ]
    sum_tbl = Table(sum_data, colWidths=[185, 185, 185])
    sum_tbl.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.5, colors.HexColor("#1e293b")),
        ("INNERGRID", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("BACKGROUND", (2, 0), (2, 0), colors.HexColor("#fef2f2")),
    ]))

    elements.append(KeepTogether([
        sum_tbl,
        Spacer(1, 25),
        Table([
            [Paragraph("-------------------------------------<br/><b>Customer Signature</b>", cell_style),
             Paragraph("-------------------------------------<br/><b>Authorized Signatory / Store Stamp</b>", cell_style)]
        ], colWidths=[277, 278]),
        Spacer(1, 10),
        Paragraph("Computer-generated statement for account verification &bull; ExiDash Store Management", sub_style)
    ]))

    doc.build(elements)
    return buffer.getvalue()
