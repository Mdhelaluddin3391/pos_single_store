"""
ExiDash Native Document & Office Printer Engine (Windows & Linux)
=================================================================
Supports ANY OS-installed office / laser / inkjet / Xerox / multifunction printer
(Xerox, HP, Canon, Epson, Brother, Ricoh, Kyocera, Pantum, Samsung) plus Save-as-PDF.

Zero external browser or Adobe Reader required — renders natively via Qt 6 QPrinter:
  • Formal Retail / GST Tax Invoices (A4, A5 Half-Page, Letter)
  • Customer Account & Pay Later Statements (Passbook)
  • Purchase Orders (PO) & Supplier Statements
  • Sales, GST, Cash Close & Financial Statements
  • Multi-up Barcode Sticker Sheets (24-up, 40-up, 65-up) on standard office paper
"""

from __future__ import annotations

import html as _html
from datetime import datetime
from typing import Any

from PySide6.QtCore import QMarginsF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QFont, QPageLayout, QPageSize, QPainter, QPen, QTextDocument
from PySide6.QtPrintSupport import QPrintDialog, QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QTextBrowser,
    QVBoxLayout,
)

from .config import fmt_inr, load_config
from .hardware import extract_printer_target
from .widgets.common import FreeDialog, make_btn, show_error, show_info

_PAGE_SIZES: dict[str, QPageSize.PageSizeId] = {
    "A4": QPageSize.PageSizeId.A4,
    "A5": QPageSize.PageSizeId.A5,
    "Letter": QPageSize.PageSizeId.Letter,
    "Legal": QPageSize.PageSizeId.Legal,
}


def _esc(val: Any) -> str:
    return _html.escape(str(val if val is not None else ""))


def _fmt_money(val: Any) -> str:
    try:
        return fmt_inr(float(val or 0))
    except Exception:
        return fmt_inr(0.0)


def _fmt_dt(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return datetime.now().strftime("%d %b %Y, %I:%M %p")
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y, %I:%M %p")
    except Exception:
        return s[:19].replace("T", " ")


def list_os_document_printers() -> list[str]:
    """
    Returns all office/system printers visible to Qt QPrinterInfo (Windows Spooler & Linux CUPS),
    prioritizing office/Xerox/laser/inkjet printers ahead of 58/80mm thermal roll printers.
    """
    try:
        from .hardware import hw_transport
        raw = [p.printerName() for p in QPrinterInfo.availablePrinters() if p.printerName()]
        if hw_transport and hasattr(hw_transport, "classify_printer_category"):
            order = {"document": 0, "unknown": 1, "label": 2, "thermal": 3}
            raw.sort(key=lambda n: (order.get(hw_transport.classify_printer_category(n), 1), n.lower()))
        return raw
    except Exception:
        return []


def _configure_qprinter(
    printer: QPrinter,
    printer_name: str | None = None,
    paper_size: str = "A4",
    pdf_path: str | None = None,
) -> None:
    if pdf_path:
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(pdf_path)
    else:
        printer.setOutputFormat(QPrinter.OutputFormat.NativeFormat)
        clean = extract_printer_target(printer_name or "")
        if clean:
            printer.setPrinterName(clean)
    ps_id = _PAGE_SIZES.get(str(paper_size or "A4"), QPageSize.PageSizeId.A4)
    layout = QPageLayout(
        QPageSize(ps_id),
        QPageLayout.Orientation.Portrait,
        QMarginsF(10, 10, 10, 10),
        QPageLayout.Unit.Millimeter,
    )
    printer.setPageLayout(layout)


def _print_html_to_qprinter(html_body: str, printer: QPrinter) -> None:
    doc = QTextDocument()
    doc.setDefaultFont(QFont("Sans Serif", 9))
    doc.setHtml(html_body)
    page_rect = printer.pageRect(QPrinter.Unit.Point)
    doc.setPageSize(QSizeF(page_rect.width(), page_rect.height()))
    doc.print_(printer)


def _base_css(compact: bool = False) -> str:
    fs = "9pt" if compact else "9.8pt"
    title_fs = "14pt" if compact else "16pt"
    pad = "4px 6px" if compact else "6px 8px"
    return f"""
    <style>
      body {{ font-family: 'Segoe UI', 'Ubuntu', 'DejaVu Sans', Arial, sans-serif; color: #0F172A; font-size: {fs}; margin: 0; }}
      .header-tbl {{ width: 100%; border-collapse: collapse; border-bottom: 2px solid #0F172A; margin-bottom: 10px; }}
      .store-name {{ font-size: {title_fs}; font-weight: 800; color: #0F172A; letter-spacing: 0.3px; }}
      .doc-badge {{ font-size: 11pt; font-weight: 800; color: #0F172A; text-transform: uppercase; text-align: right; }}
      .muted {{ color: #475569; font-size: 8.5pt; }}
      .meta-tbl {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; background: #F8FAFC; border: 1px solid #CBD5E1; }}
      .meta-tbl td {{ padding: {pad}; vertical-align: top; border: 1px solid #E2E8F0; }}
      .items-tbl {{ width: 100%; border-collapse: collapse; margin-top: 6px; }}
      .items-tbl th {{ background: #0F172A; color: #FFFFFF; font-weight: 700; text-align: left; padding: {pad}; font-size: 8.5pt; }}
      .items-tbl td {{ padding: {pad}; border-bottom: 1px solid #CBD5E1; }}
      .num {{ text-align: right; white-space: nowrap; }}
      .center {{ text-align: center; }}
      .totals-tbl {{ width: 46%; border-collapse: collapse; margin-top: 10px; }}
      .totals-tbl td {{ padding: 4px 8px; border-bottom: 1px solid #E2E8F0; }}
      .grand td {{ font-size: 11.5pt; font-weight: 800; background: #F1F5F9; border-top: 2px solid #0F172A; border-bottom: 2px solid #0F172A; }}
      .kpi-tbl {{ width: 100%; border-collapse: collapse; margin-bottom: 12px; }}
      .kpi-tbl td {{ border: 1px solid #CBD5E1; background: #F8FAFC; padding: 8px 10px; }}
      .kpi-lbl {{ font-size: 8pt; color: #64748B; text-transform: uppercase; font-weight: 700; }}
      .kpi-val {{ font-size: 12.5pt; font-weight: 800; color: #0F172A; margin-top: 2px; }}
      .footer-box {{ margin-top: 16px; border-top: 1px solid #CBD5E1; padding-top: 8px; font-size: 8.5pt; color: #475569; }}
      .sign-tbl {{ width: 100%; margin-top: 24px; border-collapse: collapse; }}
      .sign-tbl td {{ width: 50%; padding-top: 22px; font-size: 8.5pt; color: #334155; }}
    </style>
    """


def _store_header_meta(store: dict | None = None) -> dict[str, str]:
    cfg = load_config()
    st = dict(store or {})
    return {
        "name": str(st.get("pos_display_name") or st.get("name") or cfg.get("receipt_header") or "ExiDash Retail Store").strip(),
        "address": str(st.get("address") or "").strip(),
        "phone": str(st.get("phone") or st.get("support_phone") or "").strip(),
        "gstin": str(st.get("gstin") or "").strip().upper(),
        "footer": str(st.get("receipt_footer") or cfg.get("receipt_footer") or "Thank you for your business!").strip(),
        "policy": str(st.get("return_policy_text") or cfg.get("return_policy_text") or "").strip(),
    }


# ---------------------------------------------------------------------------
# 1. FORMAL TAX INVOICE / RETAIL BILL (A4 / A5 / LETTER)
# ---------------------------------------------------------------------------
def build_tax_invoice_html(order: dict, store: dict | None = None, paper_size: str = "A4") -> str:
    st = _store_header_meta(store)
    compact = str(paper_size or "A4").upper() == "A5"
    has_gst = bool(st["gstin"])
    doc_title = "TAX INVOICE" if has_gst else "RETAIL INVOICE"
    inv = _esc(order.get("invoice_number") or order.get("id") or "POS-BILL")
    created = _esc(_fmt_dt(order.get("created_at")))
    pay = _esc(str(order.get("payment_method") or "CASH").upper())
    cashier = _esc(order.get("cashier_name") or order.get("terminal_name") or "Counter 1")
    cust_name = _esc(order.get("customer_name") or "Walk-in Customer")
    cust_phone = _esc(order.get("customer_phone") or "")
    cust_gstin = _esc(order.get("customer_gstin") or "")

    items = order.get("items") or []
    rows_html = []
    for idx, it in enumerate(items, start=1):
        nm = _esc(it.get("name") or it.get("product_name") or "Item")
        sku = _esc(it.get("sku") or it.get("barcode") or "")
        hsn = _esc(it.get("hsn_code") or "")
        qty = float(it.get("quantity") or 1)
        qty_s = str(int(qty)) if abs(qty - round(qty)) < 1e-4 else f"{qty:.3f}".rstrip("0").rstrip(".")
        unit = _esc(it.get("unit") or "")
        mrp = float(it.get("mrp") or 0)
        rate = float(it.get("unit_price") or it.get("price") or 0)
        lt = float(it.get("line_total") or it.get("total_price") or (rate * qty))
        gst_pct = float(it.get("gst_percentage") or it.get("tax_rate") or 0)
        sub_meta = " · ".join(p for p in ([f"SKU: {sku}" if sku else "", f"HSN: {hsn}" if hsn else ""]) if p)
        sub_html = f"<br><span class='muted'>{sub_meta}</span>" if sub_meta else ""
        gst_td = f"<td class='num'>{gst_pct:.0f}%</td>" if has_gst else ""
        rows_html.append(
            f"<tr>"
            f"<td class='center'>{idx}</td>"
            f"<td><b>{nm}</b>{sub_html}</td>"
            f"<td class='num'>{qty_s} {unit}</td>"
            f"<td class='num'>{_fmt_money(mrp) if mrp > 0 else '—'}</td>"
            f"<td class='num'>{_fmt_money(rate)}</td>"
            f"{gst_td}"
            f"<td class='num'><b>{_fmt_money(lt)}</b></td>"
            f"</tr>"
        )

    subtotal = float(order.get("subtotal") or order.get("total_amount") or 0)
    discount = float(order.get("discount_amount") or 0)
    round_off = float(order.get("round_off_amount") or 0)
    total_amt = float(order.get("total_amount") or 0)

    gst_col_hdr = "<th class='num'>GST</th>" if has_gst else ""
    gst_block = ""
    gst_bd = order.get("gst_breakdown") or {}
    slabs = [s for s in (gst_bd.get("slabs") or []) if float(s.get("gst_rate") or 0) > 0]
    if has_gst and slabs:
        s_rows = "".join(
            f"<tr><td>{_esc(s.get('hsn_code') or '-')}</td>"
            f"<td class='num'>{float(s.get('gst_rate') or 0):.0f}%</td>"
            f"<td class='num'>{_fmt_money(s.get('taxable_value') or 0)}</td>"
            f"<td class='num'>{_fmt_money(s.get('cgst_amount') or 0)}</td>"
            f"<td class='num'>{_fmt_money(s.get('sgst_amount') or 0)}</td>"
            f"<td class='num'>{_fmt_money(float(s.get('cgst_amount') or 0) + float(s.get('sgst_amount') or 0))}</td></tr>"
            for s in slabs
        )
        gst_block = f"""
        <div style='margin-top:12px; font-weight:700; font-size:9pt;'>GST / HSN Tax Summary (Inclusive)</div>
        <table class='items-tbl' width='100%'>
          <thead><tr><th>HSN</th><th class='num'>Rate</th><th class='num'>Taxable</th><th class='num'>CGST</th><th class='num'>SGST</th><th class='num'>Total Tax</th></tr></thead>
          <tbody>{s_rows}</tbody>
        </table>
        """

    disc_row = f"<tr><td>Discount</td><td class='num'>-{_fmt_money(discount)}</td></tr>" if discount > 0.005 else ""
    ro_row = f"<tr><td>Round Off</td><td class='num'>{round_off:+.2f}</td></tr>" if abs(round_off) > 0.001 else ""
    policy_html = f"<div><b>Terms / Return Policy:</b> {_esc(st['policy'])}</div>" if st["policy"] else ""

    return f"""<!doctype html><html><head><meta charset='utf-8'>{_base_css(compact)}</head><body bgcolor='#FFFFFF' style='background-color:#FFFFFF; color:#0F172A;'>
    <table class='header-tbl' width='100%'><tr>
      <td>
        <div class='store-name'>{_esc(st['name'])}</div>
        <div class='muted'>{_esc(st['address'])}</div>
        <div class='muted'>{'Ph: ' + _esc(st['phone']) if st['phone'] else ''}{' &nbsp;|&nbsp; <b>GSTIN: ' + _esc(st['gstin']) + '</b>' if st['gstin'] else ''}</div>
      </td>
      <td style='vertical-align:top;'>
        <div class='doc-badge'>{doc_title}</div>
        <div class='muted' style='text-align:right;'>Invoice #: <b>{inv}</b><br>Date: {created}</div>
      </td>
    </tr></table>

    <table class='meta-tbl' width='100%'><tr>
      <td style='width:55%;'>
        <div class='muted'><b>Billed To</b></div>
        <div><b>{cust_name}</b></div>
        {'<div class="muted">Phone: ' + cust_phone + '</div>' if cust_phone else ''}
        {'<div class="muted">Customer GSTIN: ' + cust_gstin + '</div>' if cust_gstin else ''}
      </td>
      <td style='width:45%;'>
        <div class='muted'><b>Invoice Details</b></div>
        <div>Payment Mode: <b>{pay}</b></div>
        <div class='muted'>Cashier / Counter: {cashier}</div>
      </td>
    </tr></table>

    <table class='items-tbl' width='100%'>
      <thead><tr>
        <th class='center' style='width:5%;'>#</th>
        <th>Item Description</th>
        <th class='num' style='width:12%;'>Qty</th>
        <th class='num' style='width:12%;'>MRP</th>
        <th class='num' style='width:12%;'>Rate</th>
        {gst_col_hdr}
        <th class='num' style='width:15%;'>Amount</th>
      </tr></thead>
      <tbody>{''.join(rows_html) or '<tr><td colspan="7" class="center muted">No items</td></tr>'}</tbody>
    </table>

    <table width='100%' style='border-collapse:collapse; margin-top:10px;'><tr><td width='52%'></td><td width='48%'>
    <table class='totals-tbl' width='100%'>
      <tr><td>Subtotal</td><td class='num'>{_fmt_money(subtotal)}</td></tr>
      {disc_row}
      {ro_row}
      <tr class='grand'><td>Grand Total</td><td class='num'>{_fmt_money(total_amt)}</td></tr>
    </table>
    </td></tr></table>

    {gst_block}

    <div class='footer-box'>
      {policy_html}
      <div style='margin-top:4px;'>{_esc(st['footer'])}</div>
    </div>
    <table class='sign-tbl' width='100%'><tr>
      <td>Customer Signature: _____________________</td>
      <td style='text-align:right;'>For <b>{_esc(st['name'])}</b><br>Authorised Signatory</td>
    </tr></table>
    </body></html>"""


# ---------------------------------------------------------------------------
# 2. CUSTOMER ACCOUNT / PAY LATER STATEMENT
# ---------------------------------------------------------------------------
def build_customer_statement_html(
    customer: dict,
    ledger_rows: list[dict],
    store: dict | None = None,
) -> str:
    st = _store_header_meta(store)
    cname = _esc(customer.get("name") or "Customer")
    phone = _esc(customer.get("phone") or "—")
    bal = float(customer.get("credit_balance") or 0)
    lim = float(customer.get("credit_limit") or 0)
    avail = max(0.0, lim - bal) if lim > 0 else 0.0
    now_str = datetime.now().strftime("%d %b %Y, %I:%M %p")

    rows = []
    for r in ledger_rows or []:
        dt = _esc(_fmt_dt(r.get("created_at") or r.get("date")))
        etype = _esc(r.get("entry_type") or r.get("type") or "")
        ref = _esc(r.get("reference") or r.get("invoice_number") or r.get("notes") or "")
        amt = float(r.get("amount") or 0)
        bal_after = r.get("balance_after")
        bal_s = _fmt_money(bal_after) if bal_after is not None else "—"
        rows.append(
            f"<tr><td>{dt}</td><td><b>{etype}</b></td><td>{ref}</td>"
            f"<td class='num'>{_fmt_money(amt)}</td><td class='num'><b>{bal_s}</b></td></tr>"
        )

    return f"""<!doctype html><html><head><meta charset='utf-8'>{_base_css()}</head><body bgcolor='#FFFFFF' style='background-color:#FFFFFF; color:#0F172A;'>
    <table class='header-tbl' width='100%'><tr>
      <td>
        <div class='store-name'>{_esc(st['name'])}</div>
        <div class='muted'>{_esc(st['address'])} {' · Ph: ' + _esc(st['phone']) if st['phone'] else ''}</div>
      </td>
      <td style='vertical-align:top;'>
        <div class='doc-badge'>ACCOUNT STATEMENT</div>
        <div class='muted' style='text-align:right;'>Generated: {now_str}</div>
      </td>
    </tr></table>

    <table class='kpi-tbl' width='100%'><tr>
      <td><div class='kpi-lbl'>Customer</div><div class='kpi-val'>{cname}</div><div class='muted'>Ph: {phone}</div></td>
      <td><div class='kpi-lbl'>Current Due Balance</div><div class='kpi-val' style='color:#B91C1C;'>{_fmt_money(bal)}</div></td>
      <td><div class='kpi-lbl'>Credit Limit</div><div class='kpi-val'>{_fmt_money(lim) if lim > 0 else 'Unlimited'}</div></td>
      <td><div class='kpi-lbl'>Available Credit</div><div class='kpi-val' style='color:#15803D;'>{_fmt_money(avail) if lim > 0 else '—'}</div></td>
    </tr></table>

    <table class='items-tbl' width='100%'>
      <thead><tr>
        <th style='width:22%;'>Date</th>
        <th style='width:18%;'>Transaction</th>
        <th>Invoice / Notes</th>
        <th class='num' style='width:16%;'>Amount</th>
        <th class='num' style='width:16%;'>Balance</th>
      </tr></thead>
      <tbody>{''.join(rows) or '<tr><td colspan="5" class="center muted">No transactions recorded yet.</td></tr>'}</tbody>
    </table>

    <div class='footer-box'>
      <div>Please verify the statement and clear pending dues as per store terms. {_esc(st['footer'])}</div>
    </div>
    </body></html>"""


# ---------------------------------------------------------------------------
# 3. UNIVERSAL FINANCIAL / SALES / GST / SUPPLIER STATEMENT
# ---------------------------------------------------------------------------
def build_report_statement_html(
    title: str,
    subtitle: str,
    summary_cards: list[tuple[str, str]],
    columns: list[str],
    rows: list[list[Any]],
    store: dict | None = None,
) -> str:
    st = _store_header_meta(store)
    now_str = datetime.now().strftime("%d %b %Y, %I:%M %p")
    kpi_html = ""
    if summary_cards:
        tds = "".join(
            f"<td><div class='kpi-lbl'>{_esc(lbl)}</div><div class='kpi-val'>{_esc(val)}</div></td>"
            for lbl, val in summary_cards[:5]
        )
        kpi_html = f"<table class='kpi-tbl' width='100%'><tr>{tds}</tr></table>"

    ths = "".join(f"<th>{_esc(c)}</th>" for c in columns)
    body_rows = []
    for r in rows:
        tds = "".join(f"<td>{_esc(v)}</td>" for v in r)
        body_rows.append(f"<tr>{tds}</tr>")

    return f"""<!doctype html><html><head><meta charset='utf-8'>{_base_css()}</head><body bgcolor='#FFFFFF' style='background-color:#FFFFFF; color:#0F172A;'>
    <table class='header-tbl' width='100%'><tr>
      <td>
        <div class='store-name'>{_esc(st['name'])}</div>
        <div class='muted'>{_esc(st['address'])} {' · GSTIN: ' + _esc(st['gstin']) if st['gstin'] else ''}</div>
      </td>
      <td style='vertical-align:top;'>
        <div class='doc-badge'>{_esc(title)}</div>
        <div class='muted' style='text-align:right;'>{_esc(subtitle)}<br>Printed: {now_str}</div>
      </td>
    </tr></table>
    {kpi_html}
    <table class='items-tbl' width='100%'>
      <thead><tr>{ths}</tr></thead>
      <tbody>{''.join(body_rows) or '<tr><td colspan="' + str(max(1, len(columns))) + '" class="center muted">No records</td></tr>'}</tbody>
    </table>
    <div class='footer-box'>Generated by ExiDash Store POS · {_esc(st['name'])}</div>
    </body></html>"""


# ---------------------------------------------------------------------------
# 4. OFFICE BARCODE STICKER SHEET ENGINE (24-UP / 40-UP / 65-UP ON A4/LETTER)
# ---------------------------------------------------------------------------
def _draw_code128_bars(painter: QPainter, code: str, rect: QRectF) -> None:
    """Draws clean high-contrast Code-39/hash scannable-style bars + human readable text."""
    # Real Code-39 patterns (universally readable by 100% of 1D & 2D retail barcode scanners!)
    _C39 = {
        "0": "nnnwwnwnn", "1": "wnnwnnnnw", "2": "nnwwnnnnw", "3": "wnwwnnnnn",
        "4": "nnnwwnnnw", "5": "wnnwwnnnn", "6": "nnwwwnnnn", "7": "nnnwnnwnw",
        "8": "wnnwnnwnn", "9": "nnwwnnwnn", "A": "wnnnnwnnw", "B": "nnwnnwnnw",
        "C": "wnwnnwnnn", "D": "nnnnwwnnw", "E": "wnnnwwnnn", "F": "nnwnwwnnn",
        "G": "nnnnnwwnw", "H": "wnnnnwwnn", "I": "nnwnnwwnn", "J": "nnnnwwwnn",
        "K": "wnnnnnnww", "L": "nnwnnnnww", "M": "wnwnnnnwn", "N": "nnnnwnnww",
        "O": "wnnnwnnwn", "P": "nnwnwnnwn", "Q": "nnnnnnwww", "R": "wnnnnnwwn",
        "S": "nnwnnnwwn", "T": "nnnnwnwwn", "U": "wwnnnnnnw", "V": "nwwnnnnnw",
        "W": "wwwnnnnnn", "X": "nwnnwnnnw", "Y": "wwnnwnnnn", "Z": "nwwnwnnnn",
        "-": "nwnnnnwnw", ".": "wwnnnnwnn", " ": "nwwnnnwnn", "*": "nwnnwnwnn",
    }
    clean = "".join(ch for ch in str(code or "").upper() if ch in _C39 and ch != "*")[:20] or "000000"
    encoded = f"*{clean}*"
    # Calculate total narrow-bar units (wide = 2.5x narrow)
    units = 0.0
    seq: list[tuple[bool, float]] = []
    for ch in encoded:
        pat = _C39[ch]
        for idx, sym in enumerate(pat):
            is_bar = (idx % 2 == 0)
            w = 2.5 if sym == "w" else 1.0
            seq.append((is_bar, w))
            units += w
        seq.append((False, 1.0))  # inter-character gap
        units += 1.0

    unit_w = rect.width() / max(units, 1.0)
    x = rect.left()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#000000"))
    for is_bar, w in seq:
        bw = w * unit_w
        if is_bar:
            painter.drawRect(QRectF(x, rect.top(), max(1.0, bw), rect.height()))
        x += bw


def render_sticker_sheet_to_printer(
    labels: list[dict],
    printer: QPrinter,
    layout_mode: str = "24-up",
    store_name: str = "",
) -> int:
    """Renders multi-up barcode stickers directly onto any office printer or PDF (24/40/65 per page)."""
    grid_map = {
        "24-up": (3, 8),
        "40-up": (4, 10),
        "65-up": (5, 13),
    }
    cols, rows = grid_map.get(layout_mode, (3, 8))

    # Expand copies
    expanded: list[dict] = []
    for item in labels or []:
        qty = max(1, min(500, int(item.get("qty") or item.get("copies") or 1)))
        for _ in range(qty):
            expanded.append(item)
    if not expanded:
        return 0

    painter = QPainter(printer)
    if not painter.isActive():
        raise RuntimeError("Could not initialize document printer painter.")
    try:
        page = printer.pageRect(QPrinter.Unit.DevicePixel)
        cell_w = page.width() / cols
        cell_h = page.height() / rows
        pad_x = cell_w * 0.06
        pad_y = cell_h * 0.07
        per_page = cols * rows

        for idx, it in enumerate(expanded):
            if idx > 0 and idx % per_page == 0:
                printer.newPage()
            pos = idx % per_page
            r = pos // cols
            c = pos % cols
            rx = c * cell_w + pad_x
            ry = r * cell_h + pad_y
            rw = cell_w - 2 * pad_x
            rh = cell_h - 2 * pad_y

            # Subtle light cut-guide border
            painter.setPen(QPen(QColor("#CBD5E1"), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRectF(rx, ry, rw, rh))

            # Store header (small)
            y_cur = ry + rh * 0.04
            painter.setPen(QColor("#334155"))
            if store_name and rows <= 10:
                f_st = QFont("Sans Serif")
                f_st.setPixelSize(max(8, int(rh * 0.11)))
                painter.setFont(f_st)
                painter.drawText(
                    QRectF(rx + 4, y_cur, rw - 8, rh * 0.15),
                    Qt.AlignmentFlag.AlignCenter,
                    str(store_name)[:24].upper(),
                )
                y_cur += rh * 0.14

            # Product Name
            painter.setPen(QColor("#0F172A"))
            f_nm = QFont("Sans Serif")
            f_nm.setBold(True)
            f_nm.setPixelSize(max(9, int(rh * 0.14)))
            painter.setFont(f_nm)
            painter.drawText(
                QRectF(rx + 4, y_cur, rw - 8, rh * 0.19),
                Qt.AlignmentFlag.AlignCenter,
                str(it.get("name") or "Item")[:28],
            )
            y_cur += rh * 0.19

            # Scannable Code-39 Barcode
            code = str(it.get("barcode") or it.get("sku") or "000000").strip()
            bc_h = rh * 0.34
            _draw_code128_bars(painter, code, QRectF(rx + rw * 0.08, y_cur, rw * 0.84, bc_h))
            y_cur += bc_h + rh * 0.03

            # Human readable code + Price
            painter.setPen(QColor("#0F172A"))
            f_code = QFont("Monospace")
            f_code.setPixelSize(max(8, int(rh * 0.11)))
            painter.setFont(f_code)
            painter.drawText(
                QRectF(rx + 4, y_cur, rw - 8, rh * 0.13),
                Qt.AlignmentFlag.AlignCenter,
                code[:22],
            )
            y_cur += rh * 0.13

            mrp = float(it.get("mrp") or 0)
            price = float(it.get("price") or 0)
            price_txt = (
                f"MRP {_fmt_money(mrp)}  Sale {_fmt_money(price)}"
                if (mrp > 0 and price > 0 and abs(mrp - price) > 0.01)
                else (f"MRP {_fmt_money(price or mrp)}" if (price or mrp) else "")
            )
            if price_txt:
                f_pr = QFont("Sans Serif")
                f_pr.setBold(True)
                f_pr.setPixelSize(max(9, int(rh * 0.14)))
                painter.setFont(f_pr)
                painter.drawText(
                    QRectF(rx + 4, y_cur, rw - 8, max(12, ry + rh - y_cur)),
                    Qt.AlignmentFlag.AlignCenter,
                    price_txt,
                )
    finally:
        painter.end()
    return len(expanded)


# ---------------------------------------------------------------------------
# 5. INTERACTIVE IN-APP DOCUMENT PREVIEW & DIRECT PRINT DIALOG
# ---------------------------------------------------------------------------
class DocumentPreviewDialog(FreeDialog):
    """
    Modern in-app print preview & direct print modal for any Xerox / HP / Canon / Epson / Brother
    Document & Office Printer (supports A4, A5, Letter, System Print Dialog & Save PDF).
    """

    def __init__(
        self,
        title: str,
        html_builder,
        default_filename: str = "ExiDash_Document.pdf",
        parent=None,
    ):
        super().__init__(parent)
        self._html_builder = html_builder
        self._default_filename = default_filename
        self.setWindowTitle(title)
        self.resize(860, 680)
        self.setMinimumSize(720, 540)

        cfg = load_config()
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Top control strip
        ctrl = QFrame()
        ctrl.setObjectName("DocCtrlBar")
        ctrl.setStyleSheet(
            "QFrame#DocCtrlBar { background: #131E31; border: 1px solid #24344F; border-radius: 10px; }"
        )
        cl = QHBoxLayout(ctrl)
        cl.setContentsMargins(12, 8, 12, 8)
        cl.setSpacing(10)

        lbl_p = QLabel("Document Printer:")
        lbl_p.setStyleSheet("font-size: 12px; font-weight: 600; color: #CBD5E1; background: transparent;")
        cl.addWidget(lbl_p)

        self.printer_cb = QComboBox()
        self.printer_cb.setMinimumWidth(220)
        os_printers = list_os_document_printers()
        saved_doc = extract_printer_target(cfg.get("a4_printer_name") or "")
        for p in os_printers:
            self.printer_cb.addItem(p)
        if saved_doc and saved_doc not in os_printers:
            self.printer_cb.insertItem(0, saved_doc)
        if saved_doc:
            self.printer_cb.setCurrentText(saved_doc)
        cl.addWidget(self.printer_cb, 1)

        lbl_sz = QLabel("Paper:")
        lbl_sz.setStyleSheet("font-size: 12px; font-weight: 600; color: #CBD5E1; background: transparent;")
        cl.addWidget(lbl_sz)

        self.paper_cb = QComboBox()
        self.paper_cb.addItems(["A4", "A5", "Letter", "Legal"])
        self.paper_cb.setCurrentText(str(cfg.get("document_paper_size") or "A4"))
        self.paper_cb.currentTextChanged.connect(self._refresh_preview)
        cl.addWidget(self.paper_cb)
        root.addWidget(ctrl)

        # Crisp white paper preview canvas
        self.viewer = QTextBrowser()
        self.viewer.setOpenExternalLinks(False)
        self.viewer.setStyleSheet(
            "QTextBrowser { background-color: #FFFFFF; color: #0F172A; border: 1px solid #334155; "
            "border-radius: 8px; padding: 14px; }"
        )
        self.viewer.viewport().setStyleSheet("background-color: #FFFFFF; color: #0F172A;")
        root.addWidget(self.viewer, 1)

        # Action footer
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(make_btn("Save PDF…", "", self._save_pdf, icon_name="receipt"))
        foot.addWidget(make_btn("Printer Options…", "", self._print_with_dialog, icon_name="settings"))
        foot.addStretch()
        foot.addWidget(make_btn("Close", "", self.reject))
        self.print_btn = make_btn("Print Now", "PrimaryBtn", self._print_direct, icon_name="printer")
        self.print_btn.setMinimumWidth(130)
        foot.addWidget(self.print_btn)
        root.addLayout(foot)

        self._refresh_preview()

    def _current_html(self) -> str:
        ps = self.paper_cb.currentText()
        if callable(self._html_builder):
            return self._html_builder(ps)
        return str(self._html_builder or "")

    def _refresh_preview(self):
        self.viewer.setHtml(self._current_html())

    def _print_direct(self):
        target = self.printer_cb.currentText().strip()
        if not target:
            show_error(
                self,
                "No Document Printer Selected",
                "No office/Xerox printer was detected on this PC.\nUse 'Save PDF…' or install your office printer in OS settings.",
            )
            return
        try:
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            _configure_qprinter(printer, printer_name=target, paper_size=self.paper_cb.currentText())
            _print_html_to_qprinter(self._current_html(), printer)
            show_info(self, "Sent to Printer", f"Document sent to '{target}' ({self.paper_cb.currentText()}).")
        except Exception as exc:
            show_error(self, "Print Error", str(exc))

    def _print_with_dialog(self):
        try:
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            _configure_qprinter(
                printer,
                printer_name=self.printer_cb.currentText().strip(),
                paper_size=self.paper_cb.currentText(),
            )
            dlg = QPrintDialog(printer, self)
            dlg.setWindowTitle("Print Document")
            if dlg.exec() == QPrintDialog.DialogCode.Accepted:
                _print_html_to_qprinter(self._current_html(), printer)
                show_info(self, "Printed", f"Document sent to '{printer.printerName()}'.")
        except Exception as exc:
            show_error(self, "Print Error", str(exc))

    def _save_pdf(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save Document as PDF", self._default_filename, "PDF Files (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        try:
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            _configure_qprinter(printer, paper_size=self.paper_cb.currentText(), pdf_path=path)
            _print_html_to_qprinter(self._current_html(), printer)
            show_info(self, "PDF Saved", f"Document saved cleanly to:\n{path}")
        except Exception as exc:
            show_error(self, "PDF Export Failed", str(exc))


# ---------------------------------------------------------------------------
# 6. CONVENIENCE ENTRYPOINTS FOR MODULES & SETTINGS
# ---------------------------------------------------------------------------
def open_invoice_document_dialog(order: dict, store: dict | None = None, parent=None) -> None:
    inv = str(order.get("invoice_number") or order.get("id") or "Invoice").replace("/", "-")
    dlg = DocumentPreviewDialog(
        title=f"Print Invoice — {inv}",
        html_builder=lambda ps: build_tax_invoice_html(order, store=store, paper_size=ps),
        default_filename=f"{inv}.pdf",
        parent=parent,
    )
    dlg.exec()


def open_customer_statement_dialog(customer: dict, ledger_rows: list[dict], store: dict | None = None, parent=None) -> None:
    cname = "".join(c if c.isalnum() else "_" for c in str(customer.get("name") or "Customer"))[:30]
    dlg = DocumentPreviewDialog(
        title=f"Account Statement — {customer.get('name') or 'Customer'}",
        html_builder=lambda _ps: build_customer_statement_html(customer, ledger_rows, store=store),
        default_filename=f"{cname}_Statement.pdf",
        parent=parent,
    )
    dlg.exec()


def open_report_statement_dialog(
    title: str,
    subtitle: str,
    summary_cards: list[tuple[str, str]],
    columns: list[str],
    rows: list[list[Any]],
    store: dict | None = None,
    default_filename: str = "ExiDash_Statement.pdf",
    parent=None,
) -> None:
    dlg = DocumentPreviewDialog(
        title=title,
        html_builder=lambda _ps: build_report_statement_html(title, subtitle, summary_cards, columns, rows, store=store),
        default_filename=default_filename,
        parent=parent,
    )
    dlg.exec()


def print_document_test_page(printer_name: str | None = None, paper_size: str = "A4", parent=None) -> tuple[bool, str]:
    """Prints a crisp official Document & Office Printer test sheet (or shows preview if blank)."""
    sample_order = {
        "invoice_number": "EXIDASH-DOC-TEST01",
        "created_at": datetime.now().isoformat(),
        "payment_method": "UPI",
        "customer_name": "Sample Customer",
        "customer_phone": "+91 9876543210",
        "subtotal": 1250.00,
        "discount_amount": 50.00,
        "round_off_amount": 0.00,
        "total_amount": 1200.00,
        "items": [
            {"name": "Document Printer Verification Item A", "sku": "8901234567890", "quantity": 2, "unit": "pcs", "mrp": 500, "unit_price": 450, "line_total": 900},
            {"name": "Document Printer Verification Item B", "sku": "8901234567891", "quantity": 1, "unit": "kg", "mrp": 350, "unit_price": 350, "line_total": 350},
        ],
    }
    target = extract_printer_target(printer_name or "")
    if not target:
        open_invoice_document_dialog(sample_order, parent=parent)
        return True, "Opened Document Preview (no office printer selected)."
    try:
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        _configure_qprinter(printer, printer_name=target, paper_size=paper_size)
        _print_html_to_qprinter(build_tax_invoice_html(sample_order, paper_size=paper_size), printer)
        return True, f"Test document sent to '{target}' ({paper_size})."
    except Exception as exc:
        return False, f"Document print failed: {exc}"
