"""Pure native Qt 6 receipt preview, thermal print & cash drawer dialog."""
import io
import os
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..config import fmt_inr, load_config
from ..hardware import open_cash_drawer, print_receipt_direct
from .common import FreeDialog, copy_to_clipboard, make_btn, show_error, show_info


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


def _make_bw_logo_pixmap(logo_path: str, max_w: int = 160, max_h: int = 58) -> QPixmap | None:
    if not logo_path or not os.path.isfile(logo_path):
        return None
    try:
        from PIL import Image, ImageOps
        img = Image.open(logo_path)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            img = Image.alpha_composite(bg, rgba).convert("L")
        else:
            img = img.convert("L")
        img = ImageOps.autocontrast(img, cutoff=1)
        inv = ImageOps.invert(img)
        bbox = inv.point(lambda p: 255 if p > 22 else 0).getbbox()
        if bbox:
            img = img.crop(bbox)
        img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        bw = img.point(lambda p: 0 if p < 175 else 255, mode="L")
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
        footer: str = "Thank you for shopping with us.",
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
            l.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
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

    def render_order(self, order: dict, store: dict | None = None, paper_width: int | None = None):
        """Render an actual completed POS bill onto crisp white thermal paper synced 100% with Settings template & flags."""
        self._clear()
        cfg = load_config()
        st = store or {}
        tcfg = st.get("terminal_config") if isinstance(st.get("terminal_config"), dict) else {}
        roll_mm = str(cfg.get("paper_width") or "58mm").lower()
        effective_px = paper_width if paper_width else (346 if roll_mm == "58mm" else 408)
        self.setFixedWidth(effective_px)

        bill_template = str(
            st.get("bill_template") or cfg.get("bill_template") or "CLASSIC_THERMAL"
        ).upper()
        is_modern = bill_template == "MODERN_CLEAN"
        is_compact = bill_template == "COMPACT_MINI"

        self._lay.setContentsMargins(16 if is_compact else 18, 10 if is_compact else 14, 16 if is_compact else 18, 12 if is_compact else 14)
        self._lay.setSpacing(1 if is_compact else 3)

        raw_flags = (
            st.get("bill_config")
            if isinstance(st.get("bill_config"), dict) and st.get("bill_config")
            else (cfg.get("bill_config") if isinstance(cfg.get("bill_config"), dict) else (tcfg.get("bill_config") if isinstance(tcfg.get("bill_config"), dict) else {}))
        )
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
            **raw_flags,
        }

        store_name = st.get("pos_display_name") or st.get("name") or cfg.get("receipt_header") or "FinovaPOS Store"
        addr = st.get("address") or ""
        phone = st.get("support_phone") or ""
        gstin = (st.get("gstin") or "").strip().upper()
        inv = str(order.get("invoice_number") or order.get("order_number") or order.get("id") or "BILL")
        created = str(order.get("created_at") or "")[:19].replace("T", " ")
        cust = order.get("customer_name") or "Walk-in Customer"
        cust_phone = order.get("customer_phone") or ""
        pm = str(order.get("payment_method") or "CASH").upper()
        cashier = order.get("cashier_name") or ((cfg.get("user") or {}).get("name")) or cfg.get("terminal_name") or "Counter 1"
        counter_name = order.get("counter_name") or cfg.get("terminal_name") or "Counter 1"

        sans = "font-family: 'Segoe UI', 'Inter', 'Ubuntu', 'Noto Sans', sans-serif;"
        mono = "font-family: 'Consolas', 'DejaVu Sans Mono', 'Menlo', 'Courier New', monospace;"
        body_fs = 10 if is_compact else 11

        def _lbl(text: str, css: str = "", center: bool = False, wrap: bool = False):
            l = QLabel(text)
            if center:
                l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if wrap:
                l.setWordWrap(True)
            l.setStyleSheet(f"{sans} font-size: {body_fs}px; color: #0F172A; {css}")
            self._lay.addWidget(l)
            return l

        def _divider(thick: bool = False):
            line = QFrame()
            line.setFixedHeight(2 if thick else 1)
            line.setStyleSheet(
                f"background: {'#0F172A' if thick else '#CBD5E1'}; border: none; margin: 2px 0px;"
            )
            self._lay.addWidget(line)

        def _kv(left_txt: str, right_txt: str, bold: bool = False, color: str = "#0F172A", size: int = 11):
            row_w = QWidget()
            row_w.setStyleSheet("background: transparent;")
            hl = QHBoxLayout(row_w)
            hl.setContentsMargins(0, 0 if is_compact else 1, 0, 0 if is_compact else 1)
            hl.setSpacing(6)
            fw = "700" if bold else "500"
            adj_size = max(9, size - 1) if is_compact else size
            l1 = QLabel(left_txt)
            l1.setStyleSheet(f"{sans} font-size: {adj_size}px; font-weight: {fw}; color: {color};")
            l2 = QLabel(right_txt)
            l2.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            l2.setStyleSheet(f"{mono} font-size: {adj_size}px; font-weight: {'800' if bold else '600'}; color: {color};")
            hl.addWidget(l1, 1)
            hl.addWidget(l2)
            self._lay.addWidget(row_w)

        # Optional B&W Store Logo (auto-cropped & synced with Settings)
        logo_path = st.get("logo") or cfg.get("receipt_logo_path") or ""
        if f.get("show_logo") and logo_path:
            pm_logo = _make_bw_logo_pixmap(logo_path, max_w=150 if roll_mm == "58mm" else 180, max_h=48 if is_compact else 60)
            if pm_logo:
                pic = QLabel()
                pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                pic.setPixmap(pm_logo)
                self._lay.addWidget(pic)

        if order.get("is_reprint"):
            _lbl("*** DUPLICATE / REPRINT ***", "font-size: 9.5px; font-weight: 900; color: #B91C1C; letter-spacing: 0.8px;", center=True)

        _lbl("RETAIL TAX INVOICE" if gstin else "RETAIL BILL / RECEIPT", "font-size: 9px; font-weight: 800; color: #475569; letter-spacing: 1px;", center=True)
        _lbl(store_name.upper(), f"font-size: {14 if is_compact else 16}px; font-weight: 900; color: #0F172A;", center=True, wrap=True)
        if addr:
            _lbl(addr, "font-size: 9.5px; color: #475569;", center=True, wrap=True)
        if phone:
            _lbl(f"Ph: {phone}", "font-size: 9.5px; color: #475569;", center=True)
        if f.get("show_gstin") and gstin:
            _lbl(f"GSTIN: {gstin}", "font-size: 10px; font-weight: 700; color: #0F172A;", center=True)

        _divider(thick=True)

        _kv("Invoice No.", inv, bold=True, size=10.5)
        if created:
            _kv("Date & Time", created, color="#334155", size=10)
        if f.get("show_cashier"):
            _kv("Counter / Staff", f"{counter_name} · {cashier}", color="#334155", size=10)
        if f.get("show_customer"):
            cust_disp = f"{cust} ({cust_phone})" if cust_phone else cust
            _kv("Customer", cust_disp, color="#334155", size=10)

        _divider()

        # Crisp 4-column Items Table
        grid_w = QWidget()
        grid_w.setStyleSheet("background: transparent;")
        gl = QGridLayout(grid_w)
        gl.setContentsMargins(0, 2, 0, 2)
        gl.setHorizontalSpacing(8)
        gl.setVerticalSpacing(2 if is_compact else 4)
        for col, (title, align) in enumerate([
            ("ITEM", Qt.AlignmentFlag.AlignLeft),
            ("QTY", Qt.AlignmentFlag.AlignRight),
            ("RATE", Qt.AlignmentFlag.AlignRight),
            ("AMOUNT", Qt.AlignmentFlag.AlignRight),
        ]):
            hlbl = QLabel(title)
            hlbl.setAlignment(align | Qt.AlignmentFlag.AlignVCenter)
            hlbl.setStyleSheet(f"{sans} font-size: 9px; font-weight: 800; color: #475569;")
            gl.addWidget(hlbl, 0, col)

        items = order.get("items") or []
        total_qty = 0.0
        mrp_savings = 0.0
        row_idx = 1
        for it in items:
            name = str(it.get("product_name") or it.get("name") or "Item")
            sku = str(it.get("sku") or it.get("barcode") or "").strip()
            qty = float(it.get("quantity") or 1)
            unit_price = float(it.get("unit_price") or it.get("price") or 0)
            mrp = float(it.get("mrp") or unit_price)
            line_total = float(it.get("total_price") or it.get("line_total") or (unit_price * qty))
            total_qty += qty
            if mrp > unit_price:
                mrp_savings += (mrp - unit_price) * qty

            qty_str = str(int(qty)) if qty.is_integer() else f"{round(qty, 3):g}"
            nm_lbl = QLabel(name)
            nm_lbl.setWordWrap(True)
            nm_lbl.setStyleSheet(f"{sans} font-size: {body_fs}px; font-weight: 600; color: #0F172A;")
            q_lbl = QLabel(qty_str)
            q_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            q_lbl.setStyleSheet(f"{mono} font-size: {body_fs - 0.5}px; color: #334155;")
            r_lbl = QLabel(f"{unit_price:.2f}")
            r_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            r_lbl.setStyleSheet(f"{mono} font-size: {body_fs - 0.5}px; color: #334155;")
            t_lbl = QLabel(f"₹{line_total:.2f}")
            t_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            t_lbl.setStyleSheet(f"{mono} font-size: {body_fs}px; font-weight: 700; color: #0F172A;")
            gl.addWidget(nm_lbl, row_idx, 0)
            gl.addWidget(q_lbl, row_idx, 1)
            gl.addWidget(r_lbl, row_idx, 2)
            gl.addWidget(t_lbl, row_idx, 3)
            row_idx += 1

            sub_parts = []
            if f.get("show_sku") and sku:
                sub_parts.append(f"SKU: {sku}")
            if f.get("show_mrp") and mrp > unit_price:
                sub_parts.append(f"MRP ₹{mrp:.2f}")
            if sub_parts:
                sub_lbl = QLabel("  " + " · ".join(sub_parts))
                sub_lbl.setStyleSheet(f"{mono} font-size: 8.5px; color: #64748B;")
                gl.addWidget(sub_lbl, row_idx, 0, 1, 4)
                row_idx += 1

        gl.setColumnStretch(0, 4)
        gl.setColumnStretch(1, 1)
        gl.setColumnStretch(2, 2)
        gl.setColumnStretch(3, 2)
        self._lay.addWidget(grid_w)

        _divider()

        subtotal = float(order.get("subtotal") or order.get("total_amount") or 0)
        disc = float(order.get("discount_amount") or 0)
        bag = float(order.get("handling_fee") or 0)
        tax_amt = float(order.get("tax_amount") or order.get("tax") or 0)
        round_off = float(order.get("round_off") or 0)
        total = float(order.get("total_amount") or (subtotal - disc + bag))
        tot_qty_s = str(int(total_qty)) if total_qty.is_integer() else f"{round(total_qty, 3):g}"

        _kv(f"Items ({len(items)}) · Qty ({tot_qty_s})", fmt_inr(subtotal), color="#334155", size=10.5)
        if disc > 0:
            _kv("Bill / Item Discount", f"-{fmt_inr(disc)}", color="#B45309", size=10.5)
        if bag > 0:
            _kv("Carry Bag", fmt_inr(bag), color="#334155", size=10.5)
        if f.get("show_gstin") and tax_amt > 0:
            _kv("GST (Included)", fmt_inr(tax_amt), color="#475569", size=10)
        if abs(round_off) >= 0.005:
            sign = "+" if round_off > 0 else "-"
            _kv("Round-Off", f"{sign}₹{abs(round_off):.2f}", color="#475569", size=10)

        # Template-aware Grand Total Section (Modern Bold Bar vs Classic/Compact Lines)
        if is_modern:
            bar = QFrame()
            bar.setStyleSheet("QFrame { background: #0F172A; border-radius: 6px; margin: 4px 0px; }")
            bl = QHBoxLayout(bar)
            bl.setContentsMargins(12, 8, 12, 8)
            tl = QLabel("GRAND TOTAL")
            tl.setStyleSheet(f"{sans} font-size: 12px; font-weight: 800; color: #E2E8F0; background: transparent;")
            tr = QLabel(fmt_inr(total))
            tr.setStyleSheet(f"{mono} font-size: 16px; font-weight: 900; color: #4ADE80; background: transparent;")
            bl.addWidget(tl)
            bl.addStretch()
            bl.addWidget(tr)
            self._lay.addWidget(bar)
        else:
            _divider(thick=not is_compact)
            _kv("GRAND TOTAL", fmt_inr(total), bold=True, color="#0F172A", size=13 if is_compact else 14)
            _divider(thick=not is_compact)

        total_saved = mrp_savings + disc
        if f.get("show_savings") and total_saved > 0.01:
            sav = QLabel(f"You saved {fmt_inr(total_saved)} on this bill!")
            sav.setAlignment(Qt.AlignmentFlag.AlignCenter)
            sav.setStyleSheet(
                f"{sans} background: #ECFDF5; color: #15803D; border: 1px solid #BBF7D0; "
                "border-radius: 5px; padding: 4px 8px; font-size: 10px; font-weight: 700;"
            )
            self._lay.addWidget(sav)

        _kv("Payment Mode", pm, bold=True, color="#0F172A", size=10.5)
        tendered = float(order.get("cash_tendered") or 0)
        if pm == "CASH" and tendered > 0:
            change = max(0.0, tendered - total)
            _kv("Cash Received", fmt_inr(tendered), color="#334155", size=10)
            _kv("Change Returned", fmt_inr(change), bold=True, color="#15803D", size=10)

        pld = order.get("pay_later_details")
        if isinstance(pld, dict):
            _divider()
            _lbl("PAY LATER ACCOUNT SUMMARY", "font-size: 9.5px; font-weight: 800; color: #475569;", center=True)
            _kv("Previous Due", fmt_inr(pld.get("previous_due") or 0), size=10)
            _kv("Added on This Bill", fmt_inr(pld.get("current_bill") or 0), size=10)
            _kv("Total Due", fmt_inr(pld.get("total_due") or 0), bold=True, color="#B91C1C", size=10.5)
            if pld.get("credit_limit") is not None:
                _kv("Available Credit", fmt_inr(pld.get("available_credit") or 0), color="#15803D", size=10)

        footer = st.get("receipt_footer") or cfg.get("receipt_footer") or "Thank you for shopping with us!"
        policy = st.get("return_policy_text") or st.get("return_policy") or cfg.get("return_policy_text") or ""
        if f.get("show_footer") and footer:
            _divider()
            _lbl(footer, "font-size: 10px; font-weight: 700; color: #1E293B;", center=True, wrap=True)
        if f.get("show_policy") and policy:
            _lbl(policy, "font-size: 9px; color: #64748B;", center=True, wrap=True)

        if f.get("show_qr"):
            qr_pm = _make_qr_pixmap(inv, 80 if is_compact else 92)
            if qr_pm:
                ql = QLabel()
                ql.setAlignment(Qt.AlignmentFlag.AlignCenter)
                ql.setPixmap(qr_pm)
                ql.setStyleSheet("padding-top: 4px;")
                self._lay.addWidget(ql)
            _lbl(inv, f"{mono} font-size: 9.5px; font-weight: 700; color: #0F172A;", center=True)
            _lbl("Scan at counter for returns & lookup", "font-size: 8.5px; color: #64748B;", center=True)


def format_receipt_text(order: dict, store: dict | None = None) -> str:
    cfg = load_config()
    store_name = (store or {}).get("name") or cfg.get("receipt_header") or "FinovaPOS Store"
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
    footer = (store or {}).get("receipt_footer") or cfg.get("receipt_footer") or "Thank you for shopping with us."
    lines.append(footer[:42].center(42))
    lines.append("")
    lines.append(f"[ QR: {inv} ]".center(42))
    lines.append("Scan at counter for returns & lookup".center(42))
    return "\n".join(lines)


class ReceiptDialog(FreeDialog):
    def __init__(
        self,
        parent,
        order: dict,
        store: dict | None = None,
        auto_printed: bool = False,
        print_msg: str = "",
        printing_in_bg: bool = False,
        is_reprint: bool = False,
    ):
        super().__init__(parent)
        self.order = dict(order or {})
        if is_reprint:
            self.order["is_reprint"] = True
        self.store = dict(store or {})
        self._plain_text = format_receipt_text(self.order, self.store)
        inv = self.order.get("invoice_number") or self.order.get("order_number") or "Receipt"
        self.setWindowTitle(f"Bill Preview — {inv}" + (" (Reprint)" if self.order.get("is_reprint") else ""))
        screen = QApplication.primaryScreen()
        max_h = int(screen.availableGeometry().height() * 0.90) if screen else 780
        self.resize(520, min(800, max(600, max_h)))
        self.setMinimumSize(490, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        top_row = QHBoxLayout()
        hdr = QLabel(f"Invoice  {inv}")
        hdr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hdr.setStyleSheet("font-size: 16px; font-weight: 800; color: #F8FAFC;")
        top_row.addWidget(hdr, 1)
        copy_id_btn = make_btn("Copy ID", "", lambda _c=False, v=str(inv): copy_to_clipboard(self, v))
        copy_id_btn.setFixedHeight(28)
        copy_id_btn.setToolTip(f"Copy {inv} to clipboard")
        top_row.addWidget(copy_id_btn)
        self.status_pill = QLabel()
        top_row.addWidget(self.status_pill)
        root.addLayout(top_row)

        self.print_note_lbl = QLabel("")
        self.print_note_lbl.setWordWrap(True)
        self.print_note_lbl.setStyleSheet("color: #FBBF24; font-size: 11px;")
        self.print_note_lbl.hide()
        root.addWidget(self.print_note_lbl)

        if printing_in_bg:
            self.status_pill.setText("Printing…")
            self.status_pill.setStyleSheet(
                "background: #3B2606; color: #FDE68A; border: 1px solid #92400E; "
                "border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
        elif auto_printed:
            self.set_print_status(True, print_msg)
        else:
            self.status_pill.setText("Duplicate Reprint" if self.order.get("is_reprint") else "Ready to Print")
            self.status_pill.setStyleSheet(
                "background: #17253D; color: #93C5FD; border: 1px solid #2A3F63; "
                "border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
            if print_msg:
                self.print_note_lbl.setText(print_msg)
                self.print_note_lbl.show()

        # Clean scrollable stage displaying crisp white Thermal Paper Receipt centered
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.scroll.setStyleSheet(
            "QScrollArea { background: #162033; border: 1px solid #334155; border-radius: 10px; }"
        )
        stage = QWidget()
        stage.setStyleSheet("background: #162033;")
        sl = QVBoxLayout(stage)
        sl.setContentsMargins(14, 14, 14, 14)
        sl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)

        self.paper = ThermalReceiptPreview()
        self.paper.render_order(self.order, store=self.store)
        sl.addWidget(self.paper, 0, Qt.AlignmentFlag.AlignHCenter)
        sl.addStretch(1)
        self.scroll.setWidget(stage)
        self.scroll.verticalScrollBar().setValue(0)
        root.addWidget(self.scroll, 1)

        hint = QLabel("Shortcuts:  Press  [P]  to Print   ·   Press  [Space]  for New Sale")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet("color: #94A3B8; font-size: 11.5px; font-weight: 600;")
        root.addWidget(hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.print_btn = make_btn("Print (P)", "DarkBtn", self._on_print)
        row.addWidget(self.print_btn)
        row.addWidget(make_btn("Print Invoice", "", self._on_document_print, icon_name="receipt"))
        row.addWidget(make_btn("Drawer", "", self._on_drawer))
        row.addWidget(make_btn("Copy", "", self._on_copy))
        pm_up = str(self.order.get("payment_method") or "").upper()
        has_pl_pay = pm_up == "PAY_LATER" or any(
            str(p.get("payment_method") or "").upper() == "PAY_LATER"
            for p in (self.order.get("payments") or [])
            if isinstance(p, dict)
        )
        if has_pl_pay and self.order.get("id"):
            row.addWidget(make_btn("Wrong Customer? Reassign / Undo", "", self._on_reassign_pay_later))
        row.addStretch()
        close_lbl = "Close (Space)" if getattr(self, "is_reprint", False) else "New Sale (Space)"
        self.new_sale_btn = make_btn(close_lbl, "PrimaryBtn", self.accept)
        self.new_sale_btn.setDefault(True)
        row.addWidget(self.new_sale_btn)
        root.addLayout(row)

        # Fast cashier keyboard shortcuts: P = Print, Space / Enter = New Sale
        QShortcut(QKeySequence("P"), self, activated=self._on_print)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self.accept)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self, activated=self.accept)
        self.new_sale_btn.setFocus()

    def set_print_status(self, ok: bool, msg: str = ""):
        """Update the header pill once background printing finishes."""
        try:
            import shiboken6
            if not shiboken6.isValid(self) or not shiboken6.isValid(self.status_pill):
                return
        except Exception:
            pass
        if ok:
            self.status_pill.setText("✓ Auto-Printed")
            self.status_pill.setStyleSheet(
                "background: #0D2E20; color: #4ADE80; border: 1px solid #166534; "
                "border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
            self.print_note_lbl.hide()
        else:
            self.status_pill.setText("⚠ Print Failed")
            self.status_pill.setStyleSheet(
                "background: #3B161B; color: #FCA5A5; border: 1px solid #DC2626; "
                "border-radius: 6px; padding: 4px 10px; font-size: 11px; font-weight: 700;"
            )
            if msg:
                self.print_note_lbl.setText(msg)
                self.print_note_lbl.show()

    def _on_reassign_pay_later(self):
        from .common import prompt_text, unwrap_list
        from ..api_client import api
        from ..workers import run_async

        oid = self.order.get("id")
        if not oid:
            return
        new_phone, ok = prompt_text(
            self,
            "Reassign or Undo Pay Later Bill",
            "Enter the CORRECT customer's mobile number to reassign this Pay Later debit,\n"
            "OR type  CASH  /  UPI  /  CARD  to convert this bill out of Pay Later:",
        )
        if not ok or not new_phone.strip():
            return
        raw_val = new_phone.strip()
        val_up = raw_val.upper()
        pld = self.order.get("pay_later_details") or {}
        wrong_cid = self.order.get("pos_customer_id") or pld.get("customer_id")
        wrong_phone = str(self.order.get("customer_phone") or pld.get("phone") or "").strip()

        def _exec():
            cid = wrong_cid
            if not cid and wrong_phone:
                res = api.get("/orders/pos_customers/", params={"search": wrong_phone})
                rows = unwrap_list(res)
                if rows:
                    cid = rows[0].get("id")
            if not cid:
                raise RuntimeError("Could not locate the Pay Later customer for this bill. Use Customers & Pay Later app to adjust.")

            # Find exact DEBIT ledger entry linked to this order
            led_res = api.get(f"/orders/pos_customers/{cid}/ledger/")
            entries = led_res.get("ledger") if isinstance(led_res, dict) else unwrap_list(led_res)
            ledger_id = None
            for e in (entries or []):
                if str(e.get("type") or "").upper() == "DEBIT" and (
                    str(e.get("order_id") or e.get("order") or "") == str(oid)
                    or str(e.get("invoice_number") or "") == str(self.order.get("invoice_number") or "")
                ):
                    ledger_id = e.get("id")
                    break
            if not ledger_id:
                raise RuntimeError("Could not locate the Pay Later debit ledger entry for this bill.")

            if val_up in ("CASH", "UPI", "CARD", "CHEQUE"):
                return api.post(
                    f"/orders/pos_customers/{cid}/undo_debit/",
                    json_body={
                        "ledger_id": ledger_id,
                        "settled_via": val_up,
                        "reason": f"Converted from Receipt Dialog to {val_up}",
                    },
                )

            # Lookup target customer by mobile number
            t_res = api.get("/orders/pos_customers/", params={"search": raw_val})
            t_rows = unwrap_list(t_res)
            target = next((c for c in t_rows if raw_val[-10:] in str(c.get("phone") or "")), t_rows[0] if t_rows else None)
            if not target or not target.get("id"):
                raise RuntimeError(f"No Pay Later customer found matching '{raw_val}'. Create their account first in Customers & Pay Later.")
            return api.post(
                f"/orders/pos_customers/{cid}/reassign_debit/",
                json_body={
                    "ledger_id": ledger_id,
                    "target_customer_id": target["id"],
                    "reason": "Reassigned from Receipt Dialog",
                },
            )

        run_async(
            _exec,
            on_success=lambda r: show_info(
                self,
                "Pay Later Updated",
                (r or {}).get("message") or (f"Converted Pay Later bill to {val_up}." if val_up in ("CASH", "UPI", "CARD", "CHEQUE") else f"Pay Later debit reassigned to {raw_val}."),
            ),
            on_error=lambda m: show_error(self, "Pay Later Update Failed", m),
        )

    def _on_print(self):
        from ..workers import run_async
        self.print_btn.setEnabled(False)
        self.print_btn.setText("Printing…")

        def _done(res):
            self.print_btn.setEnabled(True)
            self.print_btn.setText("Print (P)")
            ok, msg = res
            self.set_print_status(ok, msg)
            if ok:
                show_info(self, "Receipt Printed", msg)
            else:
                show_error(self, "Print Failed", msg)

        run_async(
            print_receipt_direct,
            on_success=_done,
            on_error=lambda m: _done((False, m)),
            order=self.order,
            store=self.store,
        )

    def _on_document_print(self):
        from ..document_printer import open_invoice_document_dialog
        open_invoice_document_dialog(self.order, store=self.store, parent=self)

    def _on_drawer(self):
        from ..workers import run_async
        run_async(
            open_cash_drawer,
            on_success=lambda r: show_info(self, "Cash Drawer", r[1]) if r[0] else show_error(self, "Cash Drawer Error", r[1]),
            on_error=lambda m: show_error(self, "Cash Drawer Error", m),
        )

    def _on_copy(self):
        copy_to_clipboard(self, self._plain_text, "Full receipt text")
