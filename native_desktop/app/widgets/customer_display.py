"""Dedicated 2nd-Screen / Mini Counter Customer Display Window (Live Cart + Dynamic UPI QR)."""
import io
from urllib.parse import quote

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..config import fmt_inr, load_config

_INSTANCE: "CustomerDisplayWindow | None" = None


def _build_qr(uri: str, size: int = 260) -> QPixmap | None:
    if not uri:
        return None
    try:
        import qrcode
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
        qr.add_data(uri)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#0F172A", back_color="#FFFFFF").convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        qimg = QImage.fromData(buf.getvalue(), "PNG")
        pm = QPixmap.fromImage(qimg)
        return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    except Exception:
        return None


class CustomerDisplayWindow(QWidget):
    """Movable high-contrast dark customer-facing display for a second monitor / mini counter screen."""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Customer Display — Live Bill & UPI QR")
        self.resize(820, 540)
        self.setMinimumSize(460, 420)
        self.setStyleSheet(
            "QWidget#CustDispRoot { background: #0B0F14; color: #F1F5F9; }"
            "QLabel { background: transparent; color: #F1F5F9; border: none; }"
        )
        self.setObjectName("CustDispRoot")

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        # Header
        hdr = QHBoxLayout()
        left_h = QVBoxLayout()
        left_h.setSpacing(2)
        self.store_lbl = QLabel("My Retail Store")
        self.store_lbl.setStyleSheet("font-size: 20px; font-weight: 800; color: #F8FAFC;")
        self.counter_lbl = QLabel("Counter 1 · Customer Display")
        self.counter_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #64748B;")
        left_h.addWidget(self.store_lbl)
        left_h.addWidget(self.counter_lbl)
        hdr.addLayout(left_h, 1)

        self.status_pill = QLabel("READY")
        self.status_pill.setStyleSheet(
            "background: #0D3324; color: #4ADE80; border: 1px solid #16A34A; "
            "border-radius: 12px; padding: 5px 14px; font-size: 11px; font-weight: 800;"
        )
        hdr.addWidget(self.status_pill)
        root.addLayout(hdr)

        # Body split: Left live bill items, Right dynamic UPI QR
        body = QHBoxLayout()
        body.setSpacing(20)

        # Left panel: Cart items & total
        self.left_card = QFrame()
        self.left_card.setStyleSheet(
            "QFrame { background: #141922; border: 1px solid #232B38; border-radius: 14px; }"
        )
        ll = QVBoxLayout(self.left_card)
        ll.setContentsMargins(18, 16, 18, 16)
        ll.setSpacing(10)

        bill_hdr = QLabel("Current Bill")
        bill_hdr.setStyleSheet("font-size: 13px; font-weight: 700; color: #94A3B8;")
        ll.addWidget(bill_hdr)

        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._items_host = QWidget()
        self._items_host.setStyleSheet("background: transparent;")
        self._items_lay = QVBoxLayout(self._items_host)
        self._items_lay.setContentsMargins(0, 0, 0, 0)
        self._items_lay.setSpacing(8)
        self._items_lay.addStretch(1)
        sc.setWidget(self._items_host)
        ll.addWidget(sc, 1)

        self.savings_lbl = QLabel("")
        self.savings_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #4ADE80;")
        self.savings_lbl.hide()
        ll.addWidget(self.savings_lbl)

        tot_row = QHBoxLayout()
        tl = QLabel("Total Payable")
        tl.setStyleSheet("font-size: 15px; font-weight: 700; color: #CBD5E1;")
        self.total_lbl = QLabel("₹0.00")
        self.total_lbl.setStyleSheet("font-size: 32px; font-weight: 800; color: #F8FAFC;")
        tot_row.addWidget(tl)
        tot_row.addStretch()
        tot_row.addWidget(self.total_lbl)
        ll.addLayout(tot_row)
        body.addWidget(self.left_card, 3)

        # Right panel: Crisp white UPI QR card
        self.qr_panel = QFrame()
        self.qr_panel.setStyleSheet(
            "QFrame { background: #141922; border: 1px solid #232B38; border-radius: 14px; }"
        )
        ql = QVBoxLayout(self.qr_panel)
        ql.setContentsMargins(20, 18, 20, 18)
        ql.setSpacing(10)

        self.qr_title_lbl = QLabel("Scan to Pay via UPI")
        self.qr_title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_title_lbl.setStyleSheet("font-size: 14px; font-weight: 800; color: #F1F5F9;")
        ql.addWidget(self.qr_title_lbl)

        self.qr_amt_lbl = QLabel("Welcome")
        self.qr_amt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_amt_lbl.setStyleSheet("font-size: 28px; font-weight: 800; color: #4ADE80;")
        ql.addWidget(self.qr_amt_lbl)

        white_box = QFrame()
        white_box.setStyleSheet(
            "QFrame { background: #FFFFFF; border-radius: 12px; border: 1px solid #E2E8F0; }"
        )
        wl = QVBoxLayout(white_box)
        wl.setContentsMargins(14, 14, 14, 12)
        wl.setSpacing(6)
        self.qr_pic = QLabel("Configure UPI ID in\nSettings → Store Profile")
        self.qr_pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_pic.setMinimumSize(220, 220)
        self.qr_pic.setStyleSheet("color: #64748B; font-size: 12px; font-weight: 600; background: transparent;")
        wl.addWidget(self.qr_pic, 0, Qt.AlignmentFlag.AlignCenter)
        self.vpa_lbl = QLabel("")
        self.vpa_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.vpa_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #334155; background: transparent;")
        wl.addWidget(self.vpa_lbl)
        ql.addWidget(white_box, 0, Qt.AlignmentFlag.AlignCenter)

        self.apps_lbl = QLabel("GPay · PhonePe · Paytm · BHIM")
        self.apps_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.apps_lbl.setStyleSheet("font-size: 11px; color: #94A3B8;")
        ql.addWidget(self.apps_lbl)
        ql.addStretch(1)
        body.addWidget(self.qr_panel, 2)

        root.addLayout(body, 1)
        self.update_state(status="STANDBY")

    def update_state(
        self,
        status: str = "STANDBY",
        store_name: str = "",
        upi_id: str = "",
        counter_name: str = "",
        items: list[dict] | None = None,
        total_amount: float = 0.0,
        qr_amount: float = 0.0,
        savings: float = 0.0,
        payment_method: str = "",
    ):
        cfg = load_config()
        s_name = (store_name or cfg.get("receipt_header") or "My Retail Store").strip()
        vpa = (upi_id or cfg.get("upi_id") or "").strip()
        c_name = (counter_name or cfg.get("terminal_name") or "Counter 1").strip()

        self.store_lbl.setText(s_name)
        self.counter_lbl.setText(f"{c_name} · Customer Display")

        # Refresh cart rows
        while self._items_lay.count() > 1:
            it = self._items_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        item_list = list(items or [])
        if not item_list:
            empty = QLabel("Thank you for visiting.\nItems will appear here as they are scanned.")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("font-size: 14px; color: #64748B; padding: 48px 16px;")
            self._items_lay.insertWidget(0, empty)
        else:
            for row in item_list[-40:]:
                rf = QFrame()
                rf.setStyleSheet("QFrame { background: #1A212E; border-radius: 8px; border: none; }")
                rl = QHBoxLayout(rf)
                rl.setContentsMargins(12, 8, 12, 8)
                nm = QLabel(str(row.get("name") or "Item"))
                nm.setWordWrap(True)
                nm.setStyleSheet("font-size: 13px; font-weight: 600; color: #F1F5F9;")
                qty = float(row.get("quantity") or 1)
                price = float(row.get("price") or 0)
                q_str = f"{qty:g}"
                meta = QLabel(f"{q_str} × {fmt_inr(price)}")
                meta.setStyleSheet("font-size: 11px; color: #94A3B8;")
                col = QVBoxLayout()
                col.setSpacing(1)
                col.addWidget(nm)
                col.addWidget(meta)
                lt = QLabel(fmt_inr(qty * price))
                lt.setStyleSheet("font-size: 14px; font-weight: 700; color: #F8FAFC;")
                rl.addLayout(col, 1)
                rl.addWidget(lt)
                self._items_lay.insertWidget(self._items_lay.count() - 1, rf)

        tot = float(total_amount or 0.0)
        qamt = float(qr_amount or 0.0)
        self.total_lbl.setText(fmt_inr(tot))
        if savings and savings > 0:
            self.savings_lbl.setText(f"You save {fmt_inr(savings)} on this bill")
            self.savings_lbl.show()
        else:
            self.savings_lbl.hide()

        pm = str(payment_method or "").upper()
        is_active = str(status).upper() == "ACTIVE" and (qamt > 0 or tot > 0)
        is_split = tot > 0 and qamt > 0 and abs(qamt - tot) > 0.01

        if is_active and pm in ("UPI", "MIXED", "SPLIT", "UPI/CARD") and qamt > 0:
            self.status_pill.setText("UPI PAYMENT ACTIVE")
            self.status_pill.setStyleSheet(
                "background: #0D3324; color: #4ADE80; border: 1px solid #16A34A; "
                "border-radius: 12px; padding: 5px 14px; font-size: 11px; font-weight: 800;"
            )
            self.qr_title_lbl.setText("UPI Split Amount" if is_split else "Scan to Pay via UPI")
            self.qr_amt_lbl.setText(fmt_inr(qamt))
            uri = f"upi://pay?pa={vpa}&pn={quote(s_name[:40], safe='')}&am={qamt:.2f}&cu=INR&tn=POS%20Bill" if vpa and "@" in vpa else ""
        elif is_active:
            self.status_pill.setText("BILLING IN PROGRESS")
            self.status_pill.setStyleSheet(
                "background: #17253D; color: #93C5FD; border: 1px solid #2563EB; "
                "border-radius: 12px; padding: 5px 14px; font-size: 11px; font-weight: 800;"
            )
            self.qr_title_lbl.setText("Pay via UPI")
            self.qr_amt_lbl.setText(fmt_inr(tot))
            uri = f"upi://pay?pa={vpa}&pn={quote(s_name[:40], safe='')}&am={tot:.2f}&cu=INR&tn=POS%20Bill" if vpa and "@" in vpa else ""
        else:
            self.status_pill.setText("READY")
            self.status_pill.setStyleSheet(
                "background: #273549; color: #CBD5E1; border: 1px solid #334155; "
                "border-radius: 12px; padding: 5px 14px; font-size: 11px; font-weight: 800;"
            )
            self.qr_title_lbl.setText("Counter UPI QR")
            self.qr_amt_lbl.setText("Welcome")
            uri = f"upi://pay?pa={vpa}&pn={quote(s_name[:40], safe='')}&cu=INR" if vpa and "@" in vpa else ""

        pm_qr = _build_qr(uri, size=240)
        if pm_qr:
            self.qr_pic.setPixmap(pm_qr)
            self.vpa_lbl.setText(f"{s_name}  ·  {vpa}")
        else:
            self.qr_pic.clear()
            self.qr_pic.setText("Configure UPI ID in\nSettings → Store Profile")
            self.vpa_lbl.setText("")


def get_customer_display_window(create: bool = False) -> CustomerDisplayWindow | None:
    global _INSTANCE
    if _INSTANCE is not None:
        try:
            import shiboken6
            if not shiboken6.isValid(_INSTANCE):
                _INSTANCE = None
        except Exception:
            pass
    if _INSTANCE is None and create:
        _INSTANCE = CustomerDisplayWindow()
    return _INSTANCE


def close_customer_display_window() -> None:
    global _INSTANCE
    win = get_customer_display_window(create=False)
    if win is not None:
        try:
            win.close()
        except Exception:
            pass
    _INSTANCE = None


def open_customer_display_window(store_name: str = "", upi_id: str = "", counter_name: str = "") -> CustomerDisplayWindow:
    win = get_customer_display_window(create=True)
    win.update_state(status="STANDBY", store_name=store_name, upi_id=upi_id, counter_name=counter_name)
    win.show()
    win.raise_()
    win.activateWindow()
    return win
