"""Dedicated 2nd-Screen / Mini Counter Customer Display Window (Live Cart, Dynamic UPI QR & Payment Thank-You).

Features:
  • Auto-detects 2nd HDMI/USB customer monitor and opens in clean Fullscreen Kiosk Mode
    (stays safely windowed on single-screen PCs so cashier is never blocked!)
  • 4 polished retail states: Standby Welcome, Live Billing, UPI/Split Active, and
    6-second Payment Received / Change Due Thank-You screen
  • F11 / top-right button toggles Fullscreen ↔ Windowed; Esc exits Fullscreen
"""
from __future__ import annotations

import io
from urllib.parse import quote

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import fmt_inr, load_config

_INSTANCE: "CustomerDisplayWindow | None" = None


def list_available_screens() -> list[tuple[str, str]]:
    """Returns [(key, friendly_label), ...] for Settings monitor selector."""
    screens = QApplication.screens() if QApplication.instance() else []
    opts: list[tuple[str, str]] = [
        ("auto", f"Auto — 2nd Monitor if connected ({len(screens)} screen{'s' if len(screens) != 1 else ''} detected)")
    ]
    for idx, sc in enumerate(screens):
        g = sc.geometry()
        nm = (sc.name() or f"Display {idx + 1}").strip()
        role = "Primary" if sc == QApplication.primaryScreen() else "Customer Screen"
        opts.append((str(idx), f"Screen {idx + 1} — {nm} ({g.width()}×{g.height()} · {role})"))
    return opts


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
    """High-contrast Midnight Slate customer-facing display for 2nd monitor / mini counter screen."""

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle("Customer Display — Live Bill & UPI QR")
        self.resize(900, 560)
        self.setMinimumSize(480, 420)
        self.setObjectName("CustDispRoot")
        self.setStyleSheet(
            "QWidget#CustDispRoot { background: #0B1220; color: #F8FAFC; }"
            "QLabel { background: transparent; color: #F8FAFC; border: none; }"
        )

        self._last_store_name = ""
        self._last_upi_id = ""
        self._last_counter_name = ""

        # Auto-reset timer after COMPLETED Thank-You celebration screen
        self._thankyou_timer = QTimer(self)
        self._thankyou_timer.setSingleShot(True)
        self._thankyou_timer.timeout.connect(self._reset_to_standby)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 20)
        root.setSpacing(14)

        # ── Top Brand Header ─────────────────────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        left_h = QVBoxLayout()
        left_h.setSpacing(2)
        self.store_lbl = QLabel("My Retail Store")
        self.store_lbl.setStyleSheet("font-size: 22px; font-weight: 800; color: #F8FAFC;")
        self.counter_lbl = QLabel("Counter 1 · Customer Display")
        self.counter_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #94A3B8;")
        left_h.addWidget(self.store_lbl)
        left_h.addWidget(self.counter_lbl)
        hdr.addLayout(left_h, 1)

        self.status_pill = QLabel("READY")
        self.status_pill.setStyleSheet(
            "background: #10241A; color: #4ADE80; border: 1px solid #1E4D31; "
            "border-radius: 12px; padding: 5px 14px; font-size: 11px; font-weight: 800;"
        )
        hdr.addWidget(self.status_pill)

        self.fs_btn = QPushButton("⛶ Fullscreen")
        self.fs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fs_btn.setToolTip("Toggle Fullscreen Kiosk Mode (F11)")
        self.fs_btn.setStyleSheet(
            "QPushButton { background: #162236; color: #CBD5E1; border: 1px solid #2A3F63; "
            "border-radius: 8px; padding: 5px 12px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #1E2E48; color: #F8FAFC; }"
        )
        self.fs_btn.clicked.connect(self.toggle_fullscreen)
        hdr.addWidget(self.fs_btn)
        root.addLayout(hdr)

        # ── Stacked Body: Page 0 = Live Billing/QR, Page 1 = Payment Thank-You ──
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # Page 0: Split Live Bill + Dynamic UPI QR
        page_live = QWidget()
        page_live.setStyleSheet("background: transparent;")
        body = QHBoxLayout(page_live)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(20)

        # Left panel: Cart items & total
        self.left_card = QFrame()
        self.left_card.setObjectName("CustLeftCard")
        self.left_card.setStyleSheet(
            "QFrame#CustLeftCard { background: #131E31; border: 1px solid #24344F; border-radius: 14px; }"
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
        self.savings_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #4ADE80;")
        self.savings_lbl.hide()
        ll.addWidget(self.savings_lbl)

        tot_div = QFrame()
        tot_div.setFixedHeight(1)
        tot_div.setStyleSheet("background: #24344F; border: none;")
        ll.addWidget(tot_div)

        tot_row = QHBoxLayout()
        tl = QLabel("Total Payable")
        tl.setStyleSheet("font-size: 16px; font-weight: 700; color: #CBD5E1;")
        self.total_lbl = QLabel("₹0.00")
        self.total_lbl.setStyleSheet("font-size: 34px; font-weight: 800; color: #F8FAFC;")
        tot_row.addWidget(tl)
        tot_row.addStretch()
        tot_row.addWidget(self.total_lbl)
        ll.addLayout(tot_row)
        body.addWidget(self.left_card, 3)

        # Right panel: Crisp white UPI QR card
        self.qr_panel = QFrame()
        self.qr_panel.setObjectName("CustQrCard")
        self.qr_panel.setStyleSheet(
            "QFrame#CustQrCard { background: #131E31; border: 1px solid #24344F; border-radius: 14px; }"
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
        self.qr_amt_lbl.setStyleSheet("font-size: 30px; font-weight: 800; color: #4ADE80;")
        ql.addWidget(self.qr_amt_lbl)

        white_box = QFrame()
        white_box.setObjectName("CustQrBox")
        white_box.setStyleSheet(
            "QFrame#CustQrBox { background: #FFFFFF; border-radius: 12px; border: 1px solid #E2E8F0; }"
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
        self.apps_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8;")
        ql.addWidget(self.apps_lbl)
        ql.addStretch(1)
        body.addWidget(self.qr_panel, 2)
        self.stack.addWidget(page_live)

        # Page 1: Payment Received & Change Thank-You Celebration Screen
        page_done = QFrame()
        page_done.setObjectName("CustDoneCard")
        page_done.setStyleSheet(
            "QFrame#CustDoneCard { background: #10201A; border: 1.5px solid #1E563B; border-radius: 16px; }"
        )
        dl = QVBoxLayout(page_done)
        dl.setContentsMargins(36, 32, 36, 32)
        dl.setSpacing(12)
        dl.addStretch(1)

        chk = QLabel("✓")
        chk.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chk.setFixedSize(76, 76)
        chk.setStyleSheet(
            "background: #16A34A; color: #FFFFFF; border-radius: 38px; "
            "font-size: 40px; font-weight: 900;"
        )
        dl.addWidget(chk, 0, Qt.AlignmentFlag.AlignCenter)

        self.done_title_lbl = QLabel("Payment Received")
        self.done_title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.done_title_lbl.setStyleSheet("font-size: 30px; font-weight: 800; color: #4ADE80;")
        dl.addWidget(self.done_title_lbl)

        self.done_amt_lbl = QLabel("₹0.00")
        self.done_amt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.done_amt_lbl.setStyleSheet("font-size: 44px; font-weight: 900; color: #F8FAFC;")
        dl.addWidget(self.done_amt_lbl)

        self.done_meta_lbl = QLabel("")
        self.done_meta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.done_meta_lbl.setStyleSheet("font-size: 14px; font-weight: 600; color: #CBD5E1;")
        dl.addWidget(self.done_meta_lbl)

        self.done_change_card = QFrame()
        self.done_change_card.setObjectName("CustChangeBox")
        self.done_change_card.setStyleSheet(
            "QFrame#CustChangeBox { background: #1E293B; border: 1px solid #F59E0B; border-radius: 12px; }"
        )
        cl = QHBoxLayout(self.done_change_card)
        cl.setContentsMargins(24, 12, 24, 12)
        cl.setSpacing(12)
        c_k = QLabel("Change to Return:")
        c_k.setStyleSheet("font-size: 18px; font-weight: 700; color: #FDE68A;")
        self.done_change_val = QLabel("₹0.00")
        self.done_change_val.setStyleSheet("font-size: 26px; font-weight: 900; color: #FBBF24;")
        cl.addWidget(c_k)
        cl.addWidget(self.done_change_val)
        self.done_change_card.hide()
        dl.addWidget(self.done_change_card, 0, Qt.AlignmentFlag.AlignCenter)

        self.done_thanks_lbl = QLabel("Thank you for shopping with us! Visit again.")
        self.done_thanks_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.done_thanks_lbl.setStyleSheet("font-size: 15px; font-weight: 600; color: #94A3B8; margin-top: 8px;")
        dl.addWidget(self.done_thanks_lbl)
        dl.addStretch(1)
        self.stack.addWidget(page_done)

        # Keyboard shortcuts for kiosk convenience
        QShortcut(QKeySequence("F11"), self, activated=self.toggle_fullscreen)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=self._exit_fullscreen)

        self.update_state(status="STANDBY")

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self._exit_fullscreen()
        else:
            self.showFullScreen()
            self.fs_btn.setText("❐ Windowed")

    def _exit_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self.fs_btn.setText("⛶ Fullscreen")

    def place_on_configured_screen(self):
        """Moves window cleanly onto configured monitor (Auto = 2nd monitor Fullscreen if available!)."""
        screens = QApplication.screens() if QApplication.instance() else []
        if not screens:
            self.show()
            return
        cfg = load_config()
        pref = str(cfg.get("customer_display_screen") or "auto").strip().lower()
        want_fs = bool(cfg.get("customer_display_fullscreen", True))
        primary = QApplication.primaryScreen()

        target_screen = None
        use_fullscreen = False
        if pref == "auto":
            secondary = [s for s in screens if s != primary]
            if secondary:
                target_screen = secondary[0]
                use_fullscreen = want_fs
            else:
                target_screen = primary
                use_fullscreen = False  # Never trap single-screen cashier in fullscreen!
        elif pref.isdigit() and 0 <= int(pref) < len(screens):
            target_screen = screens[int(pref)]
            # Allow fullscreen on explicit 2nd monitor, or if user explicitly checked it
            use_fullscreen = want_fs and (target_screen != primary or len(screens) == 1)
        else:
            target_screen = screens[-1] if len(screens) > 1 else primary
            use_fullscreen = want_fs and len(screens) > 1

        geom = target_screen.availableGeometry()
        if use_fullscreen:
            self.setGeometry(target_screen.geometry())
            self.showFullScreen()
            self.fs_btn.setText("❐ Windowed")
        else:
            self.showNormal()
            w = min(920, max(620, geom.width() - 80))
            h = min(580, max(460, geom.height() - 100))
            x = geom.x() + max(20, (geom.width() - w) // 2)
            y = geom.y() + max(20, (geom.height() - h) // 2)
            self.setGeometry(x, y, w, h)
            self.show()
            self.fs_btn.setText("⛶ Fullscreen")

    def show_payment_complete(
        self,
        paid_amount: float,
        change_due: float = 0.0,
        payment_method: str = "CASH",
        invoice_number: str = "",
        store_name: str = "",
        auto_reset_ms: int = 6000,
    ):
        """Displays a crisp 6-second Payment Received + Change Due celebration screen."""
        cfg = load_config()
        s_name = (store_name or self._last_store_name or cfg.get("receipt_header") or "Our Store").strip()
        self.store_lbl.setText(s_name)
        self.status_pill.setText("✓ PAID")
        self.status_pill.setStyleSheet(
            "background: #10241A; color: #4ADE80; border: 1px solid #16A34A; "
            "border-radius: 12px; padding: 5px 14px; font-size: 11px; font-weight: 800;"
        )
        pm = str(payment_method or "CASH").upper()
        self.done_title_lbl.setText("Payment Received" if pm != "PAY_LATER" else "Added to Pay Later Account")
        self.done_amt_lbl.setText(fmt_inr(float(paid_amount or 0.0)))
        meta_parts = [f"Mode: {pm}"]
        if invoice_number:
            meta_parts.append(f"Bill #{invoice_number}")
        self.done_meta_lbl.setText("   ·   ".join(meta_parts))

        chg = float(change_due or 0.0)
        if chg > 0.005:
            self.done_change_val.setText(fmt_inr(chg))
            self.done_change_card.show()
        else:
            self.done_change_card.hide()

        self.done_thanks_lbl.setText(f"Thank you for shopping at {s_name}! Visit again.")
        self.stack.setCurrentIndex(1)
        if self._thankyou_timer.isActive():
            self._thankyou_timer.stop()
        self._thankyou_timer.start(max(2500, int(auto_reset_ms)))

    def _reset_to_standby(self):
        self.stack.setCurrentIndex(0)
        self.update_state(
            status="STANDBY",
            store_name=self._last_store_name,
            upi_id=self._last_upi_id,
            counter_name=self._last_counter_name,
        )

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
        self._last_store_name = s_name
        self._last_upi_id = vpa
        self._last_counter_name = c_name

        # If a new bill starts while Thank-You celebration is showing, switch immediately to live cart!
        item_list = list(items or [])
        if item_list and self._thankyou_timer.isActive():
            self._thankyou_timer.stop()
            self.stack.setCurrentIndex(0)
        elif not item_list and self._thankyou_timer.isActive():
            # Keep showing Thank-You celebration until 6-second timer finishes!
            return
        else:
            self.stack.setCurrentIndex(0)

        self.store_lbl.setText(s_name)
        self.counter_lbl.setText(f"{c_name} · Customer Display")

        # Refresh cart rows
        while self._items_lay.count() > 1:
            it = self._items_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        if not item_list:
            empty = QLabel("Welcome!\nItems will appear here as they are scanned.")
            empty.setWordWrap(True)
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("font-size: 15px; color: #64748B; padding: 52px 18px;")
            self._items_lay.insertWidget(0, empty)
        else:
            for idx, row in enumerate(item_list[-40:]):
                rf = QFrame()
                is_top = (idx == 0)
                rf.setObjectName("CustTopItem" if is_top else "CustRowItem")
                rf.setStyleSheet(
                    "QFrame#CustTopItem { background: #162B26; border: 1px solid #1E4D31; border-radius: 8px; }"
                    if is_top
                    else "QFrame#CustRowItem { background: #1A263C; border-radius: 8px; border: none; }"
                )
                rl = QHBoxLayout(rf)
                rl.setContentsMargins(12, 8, 12, 8)
                nm = QLabel(str(row.get("name") or "Item"))
                nm.setWordWrap(True)
                nm.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #F8FAFC;")
                qty = float(row.get("quantity") or 1)
                price = float(row.get("price") or 0)
                q_str = f"{qty:g}"
                meta = QLabel(f"{q_str} × {fmt_inr(price)}")
                meta.setStyleSheet("font-size: 11.5px; color: #94A3B8;")
                col = QVBoxLayout()
                col.setSpacing(1)
                col.addWidget(nm)
                col.addWidget(meta)
                lt = QLabel(fmt_inr(qty * price))
                lt.setStyleSheet("font-size: 15px; font-weight: 800; color: #F8FAFC;")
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
                "background: #10241A; color: #4ADE80; border: 1px solid #16A34A; "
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
                "background: #17253D; color: #CBD5E1; border: 1px solid #2A3F63; "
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
    win.place_on_configured_screen()
    win.raise_()
    return win
