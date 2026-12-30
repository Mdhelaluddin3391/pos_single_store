"""Pure native Qt 6 receipt preview, thermal print & cash drawer dialog."""
import io
import os
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..config import fmt_inr, load_config
from ..hardware import open_cash_drawer, print_receipt_direct
from .common import FreeDialog, make_btn, show_error, show_info


def _make_qr_pixmap(data: str, size_px: int = 112) -> QPixmap | None:
    try:
        import qrcode
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=4, border=2)
        qr.add_data(str(data or "POS-BILL"))
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        pm = QPixmap()
        pm.loadFromData(buf.getvalue(), "PNG")
        if not pm.isNull():
            return pm.scaled(size_px, size_px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
    except Exception:
        pass
    return None


def _make_bw_logo_pixmap(logo_path: str, max_w: int = 150, max_h: int = 56) -> QPixmap | None:
    if not logo_path or not os.path.isfile(logo_path):
        return None
    try:
        from PIL import Image
        img = Image.open(logo_path)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            img = Image.alpha_composite(bg, rgba).convert("L")
        else:
            img = img.convert("L")
        img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        bw = img.point(lambda p: 0 if p < 165 else 255, mode="L")
        buf = io.BytesIO()
        bw.save(buf, format="PNG")
        pm = QPixmap()
        pm.loadFromData(buf.getvalue(), "PNG")
        return pm if not pm.isNull() else None
    except Exception:
        return None


def _derive_prefix(store_name: str, short_code: str = "", inv_prefix: str = "") -> str:
    raw = (inv_prefix or short_code or "").strip().upper()
    cleaned = "".join(ch for ch in raw if ch.isalnum())[:12]
    if cleaned and cleaned not in ("EXI", "ED"):
        return cleaned
    words = ["".join(c for c in w if c.isalnum()) for w in (store_name or "").upper().split() if w]
    if len(words) >= 2:
        return "".join(w[0] for w in words[:4])[:6]
    if len(words) == 1:
        return words[0][:4]
    return "STR"


class ThermalReceiptPreview(QFrame):
    """Live white thermal paper preview reflecting exact template, logo, GSTIN rules & QR code."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(296)
        self.setStyleSheet(
            "QFrame#ReceiptPaper { background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; }"
            "QFrame#ReceiptPaper QLabel { background: transparent; color: #0F172A; border: none; }"
        )
        self.setObjectName("ReceiptPaper")
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(16, 14, 16, 16)
        self._lay.setSpacing(3)

    def _clear(self):
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def render_preview(
        self,
        template: str = "CLASSIC_THERMAL",
        store_name: str = "My Retail Store",
        address: str = "Main Market Road",
        phone: str = "+91 9876543210",
        gstin: str = "",
        short_code: str = "",
        invoice_prefix: str = "",
        logo_path: str = "",
        footer: str = "Thank you for shopping with us!",
        policy: str = "7-day exchange on sealed goods with bill.",
        round_off_on: bool = True,
        flags: dict | None = None,
    ):
        self._clear()
        tpl = str(template or "CLASSIC_THERMAL").upper()
        is_modern = tpl == "MODERN_CLEAN"
        is_compact = tpl == "COMPACT_MINI"
        f = {
            "show_logo": True,
            "show_gstin": True,
            "show_cashier": True,
            "show_customer": True,
            "show_sku": False,
            "show_mrp": True,
            "show_savings": True,
            "show_qr": True,
            "show_policy": True,
            "show_footer": True,
            **(flags or {}),
        }

        mono = "font-family: 'Consolas', 'DejaVu Sans Mono', 'Menlo', 'Courier New', monospace;"
        fs = "9.5px" if is_compact else "10px"
        self._lay.setContentsMargins(14, 10 if is_compact else 14, 14, 12 if is_compact else 16)
        self._lay.setSpacing(1 if is_compact else 3)

        def _lbl(text: str, css: str = "", center: bool = False, wrap: bool = False):
            l = QLabel(text)
            if center:
                l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if wrap:
                l.setWordWrap(True)
            l.setStyleSheet(f"{mono} font-size: {fs}; color: #0F172A; {css}")
            self._lay.addWidget(l)
            return l

        def _sep(char: str = "-"):
            _lbl(char * 34, "color: #64748B; font-size: 9px;", center=True)

        # Optional Top Logo (rendered in crisp B&W just like ESC/POS thermal!)
        if f["show_logo"] and logo_path:
            pm = _make_bw_logo_pixmap(logo_path, max_w=138, max_h=46 if is_compact else 56)
            if pm:
                pic = QLabel()
                pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                pic.setPixmap(pm)
                self._lay.addWidget(pic)

        has_gst = bool(str(gstin or "").strip())
        hdr_title = "RETAIL TAX INVOICE" if has_gst else "RETAIL BILL / RECEIPT"
        _lbl(f"*** {hdr_title} ***", "font-weight: 700; font-size: 9.5px;", center=True)
        _lbl((store_name or "My Retail Store").upper(), "font-weight: 800; font-size: 13px;", center=True, wrap=True)
        if address:
            _lbl(address, "color: #334155; font-size: 9px;", center=True, wrap=True)
        if phone:
            _lbl(f"Ph: {phone}", "color: #334155; font-size: 9px;", center=True)
        if f["show_gstin"] and has_gst:
            _lbl(f"GSTIN: {gstin.strip().upper()}", "font-weight: 700; font-size: 9.5px;", center=True)

        _sep("=" if is_modern else "-")

        pref = _derive_prefix(store_name, short_code, invoice_prefix)
        inv = f"{pref}-POS-20261230-A1B2C3"
        _lbl(f"Invoice : {inv}")
        _lbl("Date    : 30-12-2026 03:20 PM")
        if f["show_cashier"]:
            _lbl("Cashier : Counter 1")
        if f["show_customer"]:
            _lbl("Customer: Walk-in")

        _sep("-")
        _lbl("Item             Qty     Total", "font-weight: 700;")
        _sep("-")

        sample = [
            ("Tata Salt 1 kg", "8904043901015", "2", 30.0, 28.0, 56.0, False),
            ("Fresh Milk 1L*", "8901262150112", "1", 62.0, 62.0, 62.0, True),
            ("Biscuit Pack", "8901719110023", "1", 40.5, 36.5, 36.5, False),
        ]
        for name, sku, qty, mrp, rate, tot, non_ret in sample:
            _lbl(f"{name:<17}{qty:>3}  {tot:>8.2f}")
            subs = []
            if f["show_sku"]:
                subs.append(f"SKU:{sku}")
            if f["show_mrp"] and mrp > rate:
                subs.append(f"MRP {mrp:.2f} Rate {rate:.2f}")
            if subs:
                _lbl("  " + " | ".join(subs), "color: #475569; font-size: 8.5px;")

        _sep("-")
        _lbl(f"{'Items Subtotal:':<21}{154.50:>9.2f}")
        if round_off_on:
            _lbl(f"{'Round-Off:':<21}{'+0.50':>9}")
            grand = 155.00
        else:
            grand = 154.50
        if f["show_savings"]:
            _lbl(f"{'Total Savings:':<21}{8.00:>9.2f}", "color: #15803D; font-weight: 700;")

        if is_modern:
            bar = QFrame()
            bar.setStyleSheet("QFrame { background: #0F172A; border-radius: 3px; }")
            bl = QHBoxLayout(bar)
            bl.setContentsMargins(8, 5, 8, 5)
            tl = QLabel("TOTAL:")
            tl.setStyleSheet(f"{mono} font-size: 11px; font-weight: 800; color: #FFFFFF; background: transparent;")
            tr = QLabel(f"Rs. {grand:.2f}")
            tr.setStyleSheet(f"{mono} font-size: 11.5px; font-weight: 800; color: #FFFFFF; background: transparent;")
            bl.addWidget(tl); bl.addStretch(); bl.addWidget(tr)
            self._lay.addWidget(bar)
        else:
            _sep("=" if tpl == "CLASSIC_THERMAL" else "-")
            _lbl(f"{'TOTAL:':<17}{'Rs. ' + f'{grand:.2f}':>13}", "font-weight: 800; font-size: 11px;")
            _sep("=" if tpl == "CLASSIC_THERMAL" else "-")

        _lbl(f"{'Payment Mode:':<21}{'CASH':>9}")

        if f["show_gstin"] and has_gst:
            _sep("-")
            _lbl("GST BREAKUP (INCLUSIVE)", "font-weight: 700; font-size: 8.5px;")
            _lbl("5%    Taxable 147.62  CGST 3.69 SGST 3.69", "font-size: 8px; color: #334155;")

        if f["show_footer"] and footer:
            _sep("-")
            _lbl(footer, "font-size: 9px; font-weight: 600;", center=True, wrap=True)

        if f["show_policy"]:
            _lbl("* = Non-returnable perishable item.", "font-size: 8px; color: #475569;", center=True, wrap=True)
            if policy:
                _lbl(policy, "font-size: 8px; color: #475569;", center=True, wrap=True)

        if f["show_qr"]:
            qr_pm = _make_qr_pixmap(inv, 84 if is_compact else 102)
            if qr_pm:
                ql = QLabel()
                ql.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ql.setPixmap(qr_pm)
                self._lay.addWidget(ql)
            _lbl(inv, "font-size: 8.5px; font-weight: 700;", center=True)
            _lbl("Scan for returns & bill lookup", "font-size: 8px; color: #475569;", center=True)


def format_receipt_text(order: dict, store: dict | None = None) -> str:
    cfg = load_config()
    store_name = (store or {}).get("name") or cfg.get("receipt_header") or "ExiDash Store"
    addr = (store or {}).get("address") or ""
    gstin = (store or {}).get("gstin") or ""
    inv = order.get("invoice_number") or order.get("order_number") or order.get("id") or "BILL"
    created = str(order.get("created_at") or "")[:19].replace("T", " ")
    cust = order.get("customer_name") or "Walk-in Customer"
    phone = order.get("customer_phone") or ""
    pm = order.get("payment_method") or "CASH"

    lines = [
        "=" * 42,
        store_name.center(42),
    ]
    if addr:
        lines.append(addr[:42].center(42))
    if gstin:
        lines.append(f"GSTIN: {gstin}".center(42))
    lines.extend([
        "=" * 42,
        f"Invoice : {inv}",
        f"Date    : {created}",
        f"Customer: {cust}{(' (' + phone + ')') if phone else ''}",
        f"Payment : {pm}",
        "-" * 42,
        f"{'Item':<22}{'Qty':>6}{'Amt':>14}",
        "-" * 42,
    ])
    for it in order.get("items") or []:
        name = str(it.get("product_name") or it.get("name") or "Item")[:21]
        qty = it.get("quantity") or 1
        total = float(it.get("total_price") or (float(it.get("unit_price") or it.get("price") or 0) * float(qty)))
        lines.append(f"{name:<22}{str(qty):>6}{fmt_inr(total):>14}")
    lines.append("-" * 42)
    subtotal = float(order.get("subtotal") or order.get("total_amount") or 0)
    disc = float(order.get("discount_amount") or 0)
    bag = float(order.get("handling_fee") or 0)
    total = float(order.get("total_amount") or subtotal - disc + bag)
    lines.append(f"{'Subtotal':<28}{fmt_inr(subtotal):>14}")
    if disc > 0:
        lines.append(f"{'Discount':<28}{('-' + fmt_inr(disc)):>14}")
    if bag > 0:
        lines.append(f"{'Carry Bag':<28}{fmt_inr(bag):>14}")
    lines.append("=" * 42)
    lines.append(f"{'GRAND TOTAL':<28}{fmt_inr(total):>14}")
    lines.append("=" * 42)
    pld = order.get("pay_later_details")
    if isinstance(pld, dict):
        lines.append("PAY LATER ACCOUNT (AS OF BILL DATE)".center(42))
        lines.append(f"{'Previous Due':<28}{fmt_inr(pld.get('previous_due') or 0):>14}")
        lines.append(f"{'Added on This Bill':<28}{fmt_inr(pld.get('current_bill') or 0):>14}")
        lines.append(f"{'Total Due (at sale time)':<28}{fmt_inr(pld.get('total_due') or 0):>14}")
        if pld.get("credit_limit") is not None:
            lines.append(f"{'Credit Limit':<28}{fmt_inr(pld.get('credit_limit')):>14}")
            lines.append(f"{'Available Credit':<28}{fmt_inr(pld.get('available_credit') or 0):>14}")
        lines.append("-" * 42)
    footer = (store or {}).get("receipt_footer") or cfg.get("receipt_footer") or "Thank you for shopping with us!"
    lines.append(footer[:42].center(42))
    lines.append("")
    lines.append(f"[ QR: {inv} ]".center(42))
    lines.append("Scan at counter for returns & lookup".center(42))
    return "\n".join(lines)


class ReceiptDialog(FreeDialog):
    def __init__(self, parent, order: dict, store: dict | None = None):
        super().__init__(parent)
        self.order = order
        self.store = store or {}
        inv = order.get("invoice_number") or order.get("order_number") or "Receipt"
        self.setWindowTitle(f"Bill Preview — {inv}")
        self.resize(440, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        hdr = QLabel(f"Invoice {inv}")
        hdr.setStyleSheet("font-size: 16px; font-weight: 700; color: #F8FAFC;")
        root.addWidget(hdr)

        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        mono = QFont()
        mono.setFamilies(["Consolas", "DejaVu Sans Mono", "Menlo", "Courier New"])
        mono.setPointSize(10)
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.preview.setFont(mono)
        self.preview.setPlainText(format_receipt_text(order, store))
        root.addWidget(self.preview, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(make_btn("Print Thermal", "PrimaryBtn", self._on_print))
        row.addWidget(make_btn("Open Drawer", "", self._on_drawer))
        row.addWidget(make_btn("Copy Text", "", self._on_copy))
        row.addStretch()
        row.addWidget(make_btn("Close", "DarkBtn", self.accept))
        root.addLayout(row)

    def _on_print(self):
        ok, msg = print_receipt_direct(self.order, store=self.store)
        if ok:
            show_info(self, "Receipt Printed", msg)
        else:
            show_error(self, "Print Failed", msg)

    def _on_drawer(self):
        ok, msg = open_cash_drawer()
        if ok:
            show_info(self, "Cash Drawer", msg)
        else:
            show_error(self, "Cash Drawer Error", msg)

    def _on_copy(self):
        QApplication.clipboard().setText(self.preview.toPlainText())
        show_info(self, "Copied", "Receipt text copied to clipboard.")
