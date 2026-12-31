"""Complete 6-Tab Enterprise Settings & Billing Control Center:
  1. Hardware & Theme (Counter/Terminal Name, Printers, 58/80mm, Labels, Drawer, Server, Offline SQLite)
  2. Store Profile (Name, Short Code, Vertical Preset, Address, GSTIN, UPI, Support Phone/Email/Website, Hours, Bin toggle)
  3. Bills & Receipts (Invoice Prefix, Visual Template, Field Visibility Toggles, Return Policy, Footer)
  4. WhatsApp API (Provider, URL, Phone Number ID, Masked Token, Auto Bills, Pay Later Monthly Alert Window, Test Send)
  5. Account & Security (User summary card, Change Password, Manager Override PIN)
  6. Plan & Billing (Live subscription KPIs, Razorpay/Stripe checkout, Invoice history)
"""
from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import (
    COUNTRY_PRESETS,
    LANGUAGE_OPTIONS,
    fmt_inr,
    get_country_dial_code,
    get_offline_db_path,
    load_config,
    save_config,
)
from ..feature_flags import (
    BUSINESS_PROFILES,
    FEATURE_DEFS,
    get_profile_label,
    get_profile_preset,
    get_qr_display_config,
    notify_settings_changed,
    persist_store_features_locally,
    resolve_features,
)
from ..hardware import get_offline_stats, get_printer_connection_status, list_printers, open_cash_drawer, print_test_label, print_test_receipt
from ..theme import build_qss
from ..widgets.animations import attach_smooth_stack, enable_smooth_scroll
from ..widgets.common import make_btn, make_kpi_card, make_page_header, make_table, prompt_text, set_cell, show_error, show_info
from ..widgets.customer_display import open_customer_display_window
from ..widgets.mobile_pairing_dialog import MobilePairingDialog
from ..widgets.receipt_dialog import ThermalReceiptPreview
from ..workers import run_async

BILL_TEMPLATES = (
    ("CLASSIC_THERMAL", "Classic Retail (Clean Standard Thermal)"),
    ("MODERN_CLEAN", "Modern Clean (Bold Black Total Bar)"),
    ("COMPACT_MINI", "Compact Saver (Low Paper Usage)"),
)

BILL_CONFIG_FLAGS = (
    ("show_logo", "Store Logo"),
    ("show_gstin", "GSTIN && Tax Breakdown"),
    ("show_cashier", "Cashier Name"),
    ("show_customer", "Customer Name && Mobile"),
    ("show_sku", "SKU / Barcode"),
    ("show_mrp", "MRP Column"),
    ("show_savings", "Customer Savings Total"),
    ("show_qr", "Order ID QR Code (Returns)"),
    ("show_policy", "Return Policy"),
    ("show_footer", "Footer Message"),
)

WA_PROVIDERS = (
    ("META_CLOUD", "Meta WhatsApp Cloud API"),
    ("INTERAKT", "Interakt WhatsApp API"),
    ("GENERIC_WEBHOOK", "Custom HTTP Webhook API"),
)


class _CenteredScroll(QScrollArea):
    """Full-width responsive QScrollArea — fills 100% edge-to-edge on wide screens and shrinks cleanly on small windows."""
    def __init__(self, max_width: int = 0, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body = QWidget()
        self._body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.body_layout = QVBoxLayout(self._body)
        self.body_layout.setContentsMargins(20, 14, 20, 18)
        self.body_layout.setSpacing(14)
        self.setWidget(self._body)
        enable_smooth_scroll(self, duration_ms=135)

    def _fit_viewport(self):
        vw = self.viewport().width()
        if vw > 0:
            self._body.setFixedWidth(max(320, vw))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_viewport()

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_viewport()
        QTimer.singleShot(0, self._fit_viewport)


def _scroll_tab(max_width: int = 0) -> tuple[QScrollArea, QVBoxLayout]:
    sc = _CenteredScroll(max_width=max_width)
    return sc, sc.body_layout


class _ResponsiveGrid(QWidget):
    """Automatically lays out cards in 2 side-by-side columns on wide screens, 1 column on narrow screens."""
    def __init__(self, cards: list[tuple[QWidget, bool]], breakpoint: int = 980, spacing: int = 12, parent=None):
        super().__init__(parent)
        self._cards = cards  # (widget, span_full_width)
        self._bp = breakpoint
        self._cols = -1
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(spacing)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._relayout(2)

    def minimumSizeHint(self):
        return QSize(360, self._calc_height(self._cols if self._cols > 0 else 1))

    def _calc_height(self, cols: int) -> int:
        sp = self._grid.spacing()
        total = 0
        row_h = 0
        col_i = 0
        rows = 0
        for w, full in self._cards:
            wh = max(w.sizeHint().height(), w.minimumSizeHint().height())
            if cols == 1 or full:
                if col_i != 0:
                    total += row_h
                    rows += 1
                    row_h = 0
                    col_i = 0
                total += wh
                rows += 1
            else:
                row_h = max(row_h, wh)
                col_i += 1
                if col_i >= 2:
                    total += row_h
                    rows += 1
                    row_h = 0
                    col_i = 0
        if col_i != 0:
            total += row_h
            rows += 1
        return total + max(0, rows - 1) * sp

    def _sync_height(self):
        h = max(self._calc_height(self._cols), self._grid.totalMinimumSize().height())
        self.setMinimumHeight(h)
        self.setMaximumHeight(max(h, 16777215))
        self.updateGeometry()
        p = self.parentWidget()
        while p is not None and not isinstance(p, QScrollArea):
            p.updateGeometry()
            p = p.parentWidget()

    def _relayout(self, cols: int):
        if cols == self._cols:
            return
        self._cols = cols
        while self._grid.count():
            self._grid.takeAt(0)
        r, c = 0, 0
        for w, full in self._cards:
            if cols == 1 or full:
                if c != 0:
                    r += 1
                    c = 0
                self._grid.addWidget(w, r, 0, 1, 2 if cols == 2 else 1)
                r += 1
            else:
                self._grid.addWidget(w, r, c, 1, 1)
                c += 1
                if c >= 2:
                    c = 0
                    r += 1
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, 1 if cols == 2 else 0)
        self._grid.activate()
        self._sync_height()
        QTimer.singleShot(0, self._sync_height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout(2 if self.width() >= self._bp else 1)


class _SettingsSidebarTabs(QWidget):
    """Linear / macOS System Settings style left navigation + borderless right page stack.
    Drop-in compatible with QTabWidget's addTab / setCurrentIndex / currentIndex / widget API.
    """
    _ICONS = ("printer", "home", "receipt", "bell", "shield", "card")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._btns: list[QPushButton] = []
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._nav = QFrame()
        self._nav.setFixedWidth(212)
        self._nav.setStyleSheet(
            "QFrame { background-color: #0B1220; border-right: 1px solid #334155; }"
        )
        self._nav_lay = QVBoxLayout(self._nav)
        self._nav_lay.setContentsMargins(12, 14, 12, 14)
        self._nav_lay.setSpacing(4)
        self._nav_end_added = False
        root.addWidget(self._nav)

        self._stack = QStackedWidget()
        self._stack.setStyleSheet("QStackedWidget { background-color: #0F172A; border: none; }")
        attach_smooth_stack(self._stack, duration_ms=130)
        root.addWidget(self._stack, 1)

    def addTab(self, widget: QWidget, label: str) -> int:
        from ..icons import svg_icon
        idx = self._stack.addWidget(widget)
        btn = QPushButton(f"  {label}")
        btn.setObjectName("NavBtn")
        ic_name = self._ICONS[idx % len(self._ICONS)]
        btn.setIcon(svg_icon(ic_name, "#8B95A6", 15))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(36)
        btn.clicked.connect(lambda _c=False, i=idx: self.setCurrentIndex(i))
        self._btns.append(btn)
        self._nav_lay.addWidget(btn)
        if idx == 0:
            self.setCurrentIndex(0)
        return idx

    def finish_nav(self):
        if not self._nav_end_added:
            self._nav_end_added = True
            self._nav_lay.addStretch(1)

    def setCurrentIndex(self, idx: int):
        from ..icons import svg_icon
        if not (0 <= idx < len(self._btns)):
            return
        self._stack.setCurrentIndex(idx)
        for i, b in enumerate(self._btns):
            active = i == idx
            b.setProperty("active", "true" if active else "false")
            b.setIcon(svg_icon(self._ICONS[i % len(self._ICONS)], "#4ADE80" if active else "#8B95A6", 15))
            b.style().unpolish(b)
            b.style().polish(b)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w = self.width()
        self._nav.setFixedWidth(168 if w < 960 else 208)

    def currentIndex(self) -> int:
        return self._stack.currentIndex()

    def widget(self, idx: int):
        return self._stack.widget(idx)


class SettingsModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._sub_data: dict = {}
        self._bill_checks: dict[str, QCheckBox] = {}
        self._store_raw: dict = {}
        self._loading_store_profile = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        top_bar = QFrame()
        top_bar.setStyleSheet("QFrame { background: #0B1220; border-bottom: 1px solid #334155; }")
        tb_l = QVBoxLayout(top_bar)
        tb_l.setContentsMargins(20, 14, 20, 12)
        hdr, actions = make_page_header(
            "Settings",
            "Printers, store profile, receipts, WhatsApp, security & plan",
        )
        actions.addWidget(make_btn("Save local", "PrimaryBtn", self._save_local))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        tb_l.addLayout(hdr)
        root.addWidget(top_bar)

        self.tabs = _SettingsSidebarTabs()
        root.addWidget(self.tabs, 1)

        # ── Tab 1: Printers & Counter (Responsive 2-Col Wide / 1-Col Narrow) ───
        hw_sc, hw_lay = _scroll_tab(max_width=1200)

        # Top quick action bar for checking printers
        pr_bar = QHBoxLayout()
        self.pr_count_lbl = QLabel("Click Refresh Printers to check connected USB, Office & Network printers.")
        self.pr_count_lbl.setWordWrap(True)
        self.pr_count_lbl.setStyleSheet("font-size: 12px; color: #94A3B8; font-weight: 600;")
        pr_bar.addWidget(self.pr_count_lbl, 1)
        pr_bar.addWidget(make_btn("Refresh Connected Printers", "", self._load_printers, icon_name="refresh"))
        hw_lay.addLayout(pr_bar)

        # Card 1: Mobile Scanner Pairing (Simple Single-Store Flow)
        g_ui = QGroupBox("1. Mobile Barcode Scanner")
        f_ui = QFormLayout(g_ui)
        f_ui.setSpacing(8)
        self.terminal_in = QLineEdit("Counter 1")
        self.terminal_in.setVisible(False)
        self.pair_badge = QLabel("Connect any employee phone running ExiDash Store App by scanning a QR code.")
        self.pair_badge.setWordWrap(True)
        self.pair_badge.setStyleSheet(
            "background: #0F243D; color: #93C5FD; border: 1px solid #2563EB; "
            "border-radius: 7px; padding: 6px 10px; font-size: 11.5px; font-weight: 600;"
        )
        f_ui.addRow(self.pair_badge)
        pair_btn_row = QHBoxLayout()
        pair_btn_row.addWidget(make_btn("Connect Mobile Scanner (QR)", "PrimaryBtn", lambda: MobilePairingDialog(self).exec()))
        pair_btn_row.addStretch()
        f_ui.addRow(pair_btn_row)

        def _status_pill() -> QLabel:
            lbl = QLabel("Not checked")
            lbl.setStyleSheet(
                "background: #17253D; color: #94A3B8; border: 1px solid #2A3F63; "
                "border-radius: 10px; padding: 2px 10px; font-size: 11px; font-weight: 700;"
            )
            return lbl

        # Card 2: Receipt / Bill Printer (58mm / 80mm Thermal)
        g_rcp = QGroupBox("2. Customer Bill / Receipt Printer (58mm / 80mm)")
        f_rcp = QFormLayout(g_rcp)
        f_rcp.setSpacing(8)
        rcp_row = QHBoxLayout()
        self.printer_cb = QComboBox(); self.printer_cb.setEditable(True)
        self.printer_cb.setPlaceholderText("Select bill printer or tcp://IP:9100")
        self.rcp_status_lbl = _status_pill()
        rcp_row.addWidget(self.printer_cb, 1)
        rcp_row.addWidget(self.rcp_status_lbl)
        self.paper_cb = QComboBox(); self.paper_cb.addItems(["58mm", "80mm"])
        self.auto_print_cb = QCheckBox("Print customer bill automatically after every sale")
        self.sound_cb = QCheckBox("Play a beep sound when a barcode is scanned")
        rcp_btns = QHBoxLayout()
        rcp_btns.addWidget(make_btn("Print Test Bill", "", self._test_receipt, icon_name="printer"))
        rcp_btns.addWidget(make_btn("Test Cash Drawer", "", self._test_drawer, icon_name="cash"))
        rcp_btns.addStretch()
        f_rcp.addRow("Bill Printer:", rcp_row)
        f_rcp.addRow("Paper Roll Size:", self.paper_cb)
        f_rcp.addRow("", self.auto_print_cb)
        f_rcp.addRow("", self.sound_cb)
        f_rcp.addRow("Quick Test:", rcp_btns)

        # Card 3: Barcode & Weight Sticker Printer
        g_lbl = QGroupBox("3. Barcode && Weight Sticker Printer")
        f_lbl = QFormLayout(g_lbl)
        f_lbl.setSpacing(8)
        lbl_row = QHBoxLayout()
        self.label_printer_cb = QComboBox(); self.label_printer_cb.setEditable(True)
        self.label_printer_cb.setPlaceholderText("Blank = use Bill Printer")
        self.lbl_status_lbl = _status_pill()
        lbl_row.addWidget(self.label_printer_cb, 1)
        lbl_row.addWidget(self.lbl_status_lbl)
        self.label_proto_cb = QComboBox()
        self.label_proto_cb.addItem("Auto-detect (Recommended)", "auto")
        self.label_proto_cb.addItem("TSC / TVS / Xprinter / Godex (TSPL)", "tspl")
        self.label_proto_cb.addItem("Zebra Label Printer (ZPL)", "zpl")
        self.label_proto_cb.addItem("Normal Receipt Printer (ESC/POS)", "escpos")
        lbl_btns = QHBoxLayout()
        lbl_btns.addWidget(make_btn("Print Test Sticker", "", self._test_label, icon_name="barcode"))
        lbl_btns.addStretch()
        f_lbl.addRow("Sticker Printer:", lbl_row)
        f_lbl.addRow("Printer Type:", self.label_proto_cb)
        f_lbl.addRow("Quick Test:", lbl_btns)

        # Card 4: A4 / GST Invoice Printer
        g_a4 = QGroupBox("4. A4 / GST Invoice Printer (Office Printer)")
        f_a4 = QFormLayout(g_a4)
        f_a4.setSpacing(8)
        a4_row = QHBoxLayout()
        self.a4_printer_cb = QComboBox(); self.a4_printer_cb.setEditable(True)
        self.a4_printer_cb.setPlaceholderText("Optional — HP / Canon / Epson office printer")
        self.a4_status_lbl = _status_pill()
        a4_row.addWidget(self.a4_printer_cb, 1)
        a4_row.addWidget(self.a4_status_lbl)
        a4_hint = QLabel("Used when printing full A4 B2B / GST invoices from Bills & Returns.")
        a4_hint.setWordWrap(True)
        a4_hint.setObjectName("MutedLabel")
        f_a4.addRow("A4 Printer:", a4_row)
        f_a4.addRow("", a4_hint)

        # Card 5: Server, Auto Cloud Backup & Local PC Backup
        g_srv = QGroupBox("5. Cloud / Local Server && Database Backups")
        f_srv = QFormLayout(g_srv)
        f_srv.setSpacing(8)
        self.server_in = QLineEdit()
        self.off_lbl = QLabel(""); self.off_lbl.setObjectName("MutedLabel")
        self.db_path_lbl = QLabel(str(get_offline_db_path())); self.db_path_lbl.setObjectName("MutedLabel")
        self.db_path_lbl.setWordWrap(True)
        self.backup_status_lbl = QLabel("Auto Backup: Daily 2:30 AM IST (checking latest snapshot...)")
        self.backup_status_lbl.setWordWrap(True)
        self.backup_status_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8; font-weight: 600;")
        bkp_btns = QGridLayout()
        bkp_btns.setContentsMargins(0, 0, 0, 0)
        bkp_btns.setSpacing(8)
        self.btn_dl_cloud_bkp = make_btn("Download Backup (.json.gz)", "PrimaryBtn", self._download_cloud_backup)
        self.btn_save_local_db = make_btn("Local Offline DB (.db)", "", self._backup_local_sqlite)
        self.btn_run_srv_bkp = make_btn("Run Server Backup Now", "", self._run_server_backup_now)
        bkp_btns.addWidget(self.btn_dl_cloud_bkp, 0, 0)
        bkp_btns.addWidget(self.btn_save_local_db, 0, 1)
        bkp_btns.addWidget(self.btn_run_srv_bkp, 1, 0, 1, 2)
        f_srv.addRow("Server Address:", self.server_in)
        f_srv.addRow("Offline Queue:", self.off_lbl)
        f_srv.addRow("Local DB File:", self.db_path_lbl)
        f_srv.addRow("Auto Backup:", self.backup_status_lbl)
        f_srv.addRow("Backup Actions:", bkp_btns)

        # Card 6: Dynamic UPI QR Display Targets
        g_qr = QGroupBox("6. Dynamic UPI QR Display Targets")
        f_qr = QVBoxLayout(g_qr)
        f_qr.setSpacing(8)
        self.qr_pos_popup_cb = QCheckBox("Show Dynamic UPI QR popup on this POS screen during checkout")
        self.qr_store_app_cb = QCheckBox("Push live bill && Dynamic QR to paired Store App / counter device")
        self.qr_cust_win_cb = QCheckBox("Auto-open 2nd-screen Customer Display window on POS launch")
        self.qr_split_auto_cb = QCheckBox("Auto-show Dynamic QR when Split payment has UPI > 0")
        qr_hint = QLabel(
            "Scanning a Dynamic UPI QR pre-fills the exact payable or split amount in GPay, PhonePe, Paytm & BHIM. "
            "Cashier still confirms receipt after checking payment (unless a payment gateway webhook is connected)."
        )
        qr_hint.setWordWrap(True)
        qr_hint.setObjectName("MutedLabel")
        qr_btns = QHBoxLayout()
        qr_btns.addWidget(make_btn("Open Customer Display", "", self._open_customer_display))
        qr_btns.addWidget(make_btn("Save Display Rules", "PrimaryBtn", self._save_qr_display_rules))
        qr_btns.addStretch()
        f_qr.addWidget(self.qr_pos_popup_cb)
        f_qr.addWidget(self.qr_store_app_cb)
        f_qr.addWidget(self.qr_cust_win_cb)
        f_qr.addWidget(self.qr_split_auto_cb)
        f_qr.addWidget(qr_hint)
        f_qr.addLayout(qr_btns)

        hw_lay.addWidget(_ResponsiveGrid([
            (g_ui, False),
            (g_rcp, False),
            (g_lbl, False),
            (g_a4, False),
            (g_srv, False),
            (g_qr, False),
        ], breakpoint=920, spacing=18))

        sv_row = QHBoxLayout()
        sv_row.addStretch()
        sv_row.addWidget(make_btn("Save Printers && Counter Settings", "", self._save_local))
        hw_lay.addLayout(sv_row)
        hw_lay.addStretch()

        for cb in (self.printer_cb, self.label_printer_cb, self.a4_printer_cb):
            cb.currentTextChanged.connect(lambda _: self._update_printer_status_pills())

        self.tabs.addTab(hw_sc, "Printers && Counter")

        # ── Tab 2: Store Profile (Centered + Compact Paired Fields) ──────────
        st_sc, st_lay = _scroll_tab(max_width=1060)
        g_st = QGroupBox("Store Identity, Contact && Operating Hours (Synced to Server)")
        f_st_grid = QGridLayout(g_st)
        f_st_grid.setSpacing(10)
        f_st_grid.setContentsMargins(16, 16, 16, 16)
        self.st_name = QLineEdit()
        self.st_code = QLineEdit(); self.st_code.setPlaceholderText("e.g. SS01")
        self.st_brand = QLineEdit()
        self.st_profile_cb = QComboBox()
        for code, lbl in BUSINESS_PROFILES:
            self.st_profile_cb.addItem(lbl, code)
        self.st_addr = QLineEdit()
        self.st_gst = QLineEdit()
        self.st_gst.setPlaceholderText("Optional — blank hides GSTIN line")
        self.st_upi = QLineEdit()
        self.st_upi.setPlaceholderText("e.g. storename@upi")
        self.st_phone = QLineEdit(); self.st_phone.setPlaceholderText("Support helpline on receipts")
        self.st_email = QLineEdit(); self.st_email.setPlaceholderText("support@yourstore.com")
        self.st_web = QLineEdit(); self.st_web.setPlaceholderText("https://yourstore.com")
        hrs_row = QHBoxLayout()
        self.st_open = QLineEdit(); self.st_open.setPlaceholderText("09:00")
        self.st_close = QLineEdit(); self.st_close.setPlaceholderText("22:00")
        hrs_row.addWidget(self.st_open, 1)
        hrs_row.addWidget(QLabel("to"))
        hrs_row.addWidget(self.st_close, 1)

        # Country / Region, Phone Dial Code, Currency & Language (Multi-Country Ready!)
        self.st_country_cb = QComboBox()
        for iso, lbl, _dial, _sym, _cur, _md in COUNTRY_PRESETS:
            self.st_country_cb.addItem(lbl, iso)
        self.st_country_cb.currentIndexChanged.connect(self._on_country_changed)
        self.st_dial_in = QLineEdit("+91")
        self.st_dial_in.setPlaceholderText("+91 / +971 / +1 / +44")
        self.st_curr_sym_in = QLineEdit("₹")
        self.st_curr_sym_in.setPlaceholderText("₹ / $ / £ / AED ")
        self.st_phone_min_spin = QSpinBox()
        self.st_phone_min_spin.setRange(7, 12)
        self.st_phone_min_spin.setValue(10)
        self.st_phone_min_spin.setSuffix(" digits")
        self.st_lang_cb = QComboBox()
        for lcode, llbl in LANGUAGE_OPTIONS:
            self.st_lang_cb.addItem(llbl, lcode)
        self.st_lang_cb.setToolTip("Currently English only; more languages will be added in future updates.")
        reg_dial_row = QHBoxLayout()
        reg_dial_row.setSpacing(6)
        reg_dial_row.addWidget(self.st_dial_in, 1)
        reg_dial_row.addWidget(self.st_phone_min_spin, 1)
        reg_curr_row = QHBoxLayout()
        reg_curr_row.setSpacing(6)
        reg_curr_row.addWidget(self.st_curr_sym_in, 1)
        reg_curr_row.addWidget(self.st_lang_cb, 2)
        self.st_wt_prefix_in = QLineEdit("20")
        self.st_wt_prefix_in.setMaxLength(2)
        self.st_wt_prefix_in.setFixedWidth(72)
        self.st_wt_prefix_in.setPlaceholderText("20")
        self.st_wt_prefix_in.setToolTip("2-digit prefix printed by your weighing scale (default: 20)")
        self.st_wt_prefix_in.setEnabled(False)
        self._feat_checks: dict[str, QCheckBox] = {}
        self._loading_store_profile = False

        def _field_box(title: str, widget_or_layout) -> QWidget:
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            bl.setSpacing(4)
            lb = QLabel(title)
            lb.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #94A3B8;")
            bl.addWidget(lb)
            if isinstance(widget_or_layout, QWidget):
                bl.addWidget(widget_or_layout)
            else:
                bl.addLayout(widget_or_layout)
            return box

        f_st_grid.addWidget(_field_box("Store Name *", self.st_name), 0, 0)
        f_st_grid.addWidget(_field_box("Short Code", self.st_code), 0, 1)
        f_st_grid.addWidget(_field_box("Receipt Brand Name", self.st_brand), 1, 0)
        f_st_grid.addWidget(_field_box("Business Type (auto-presets features)", self.st_profile_cb), 1, 1)
        f_st_grid.addWidget(_field_box("GSTIN", self.st_gst), 2, 0)
        f_st_grid.addWidget(_field_box("UPI ID (for POS QR)", self.st_upi), 2, 1)
        f_st_grid.addWidget(_field_box("Support Phone", self.st_phone), 3, 0)
        f_st_grid.addWidget(_field_box("Support Email", self.st_email), 3, 1)
        f_st_grid.addWidget(_field_box("Website URL", self.st_web), 4, 0)
        f_st_grid.addWidget(_field_box("Operating Hours", hrs_row), 4, 1)
        f_st_grid.addWidget(_field_box("Country / Region", self.st_country_cb), 5, 0)
        f_st_grid.addWidget(_field_box("Default Phone Dial Code && Min Digits", reg_dial_row), 5, 1)
        f_st_grid.addWidget(_field_box("Currency Symbol && App Language", reg_curr_row), 6, 0)
        f_st_grid.addWidget(_field_box("Address *", self.st_addr), 6, 1)
        f_st_grid.setColumnStretch(0, 1)
        f_st_grid.setColumnStretch(1, 1)
        st_lay.addWidget(g_st)

        # Business-Type Feature Matrix Card (Auto-preset by Store Type + Manual Override)
        g_ft = QGroupBox("Store Type Modules && Feature Toggles")
        ft_v = QVBoxLayout(g_ft)
        ft_v.setContentsMargins(16, 16, 16, 16)
        ft_v.setSpacing(10)

        ft_top = QHBoxLayout()
        self.feat_preset_note = QLabel(
            "Changing Business Type automatically enables only the tabs, labels, and checkout tools suited for your store. "
            "You can also override any individual toggle below."
        )
        self.feat_preset_note.setWordWrap(True)
        self.feat_preset_note.setObjectName("MutedLabel")
        ft_top.addWidget(self.feat_preset_note, 1)
        ft_top.addWidget(make_btn("Reset to Preset", "", self._apply_business_preset))
        ft_v.addLayout(ft_top)

        ft_grid = QGridLayout()
        ft_grid.setHorizontalSpacing(24)
        ft_grid.setVerticalSpacing(10)
        for idx, (fkey, flabel, fdesc) in enumerate(FEATURE_DEFS):
            wrap = QWidget()
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setSpacing(1)
            cb = QCheckBox(flabel.replace("&", "&&"))
            cb.setStyleSheet("font-weight: 600;")
            ds = QLabel(fdesc)
            ds.setWordWrap(True)
            ds.setStyleSheet("font-size: 11px; color: #64748B; padding-left: 24px;")
            wl.addWidget(cb)
            wl.addWidget(ds)
            self._feat_checks[fkey] = cb
            ft_grid.addWidget(wrap, idx // 2, idx % 2)
        ft_grid.setColumnStretch(0, 1)
        ft_grid.setColumnStretch(1, 1)
        ft_v.addLayout(ft_grid)

        # Keep legacy attributes pointing to the unified checkboxes inside Store Type Feature Matrix
        self.st_bins_cb = self._feat_checks["bin_tracking"]
        self.st_loose_cb = self._feat_checks["loose_items"]

        pfx_row = QHBoxLayout()
        pfx_lbl = QLabel("Weighing Scale Barcode Prefix (2 digits):")
        pfx_lbl.setStyleSheet("font-size: 12px; color: #94A3B8; font-weight: 600;")
        pfx_row.addWidget(pfx_lbl)
        pfx_row.addWidget(self.st_wt_prefix_in)
        pfx_row.addStretch()
        ft_v.addLayout(pfx_row)

        self._feat_checks["weighing_scale_prefix"].toggled.connect(self.st_wt_prefix_in.setEnabled)
        self.st_loose_cb.toggled.connect(
            lambda on: (
                self._feat_checks["weighing_scale_prefix"].setChecked(False)
                if not on
                else None
            )
        )
        self.st_profile_cb.currentIndexChanged.connect(self._on_business_profile_changed)
        st_lay.addWidget(g_ft)

        st_btns = QHBoxLayout()
        st_btns.addStretch()
        st_btns.addWidget(make_btn("Save Store Profile", "PrimaryBtn", self._save_store))
        st_lay.addLayout(st_btns)
        st_lay.addStretch()
        self.tabs.addTab(st_sc, "Store Profile")

        # ── Tab 3: Bills & Receipts (Controls + Live Visual Template Preview) ──
        rc_tab = QWidget()
        rc_outer = QHBoxLayout(rc_tab)
        rc_outer.setContentsMargins(0, 0, 0, 0)
        rc_outer.setSpacing(0)

        rc_sc, rc_lay = _scroll_tab()
        g_rc = QGroupBox("Invoice Numbering && Receipt Layout")
        f_rc = QFormLayout(g_rc)
        f_rc.setSpacing(10)
        self.st_prefix = QLineEdit(); self.st_prefix.setPlaceholderText("Auto from store name (e.g. RS01, MRS)")
        self.bill_tpl_cb = QComboBox()
        for code, lbl in BILL_TEMPLATES:
            self.bill_tpl_cb.addItem(lbl, code)

        # Optional Top Store Logo Image Picker (monochrome raster printed on thermal bills)
        logo_row = QHBoxLayout()
        self.logo_preview = QLabel("No logo")
        self.logo_preview.setFixedSize(96, 44)
        self.logo_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.logo_preview.setStyleSheet(
            "background: #FFFFFF; color: #64748B; border: 1px dashed #64748B; border-radius: 6px; font-size: 10px;"
        )
        self.logo_path_lbl = QLabel("No image selected")
        self.logo_path_lbl.setStyleSheet("font-size: 11px; color: #94A3B8;")
        logo_row.addWidget(self.logo_preview)
        logo_row.addWidget(self.logo_path_lbl, 1)
        logo_row.addWidget(make_btn("Choose Logo…", "", self._pick_logo))
        logo_row.addWidget(make_btn("Remove", "", self._clear_logo))
        self._refresh_logo_preview(load_config().get("receipt_logo_path") or "")

        self.round_off_cb = QCheckBox("Enable Bill Round-Off (round paise to whole ₹)")
        self.round_off_cb.setChecked(True)
        self.round_mode_cb = QComboBox()
        self.round_mode_cb.addItem("Nearest ₹1 (₹19.50 → ₹20, ₹19.49 → ₹19)", "NEAREST")
        self.round_mode_cb.addItem("Always Down / Floor (₹19.85 → ₹19)", "FLOOR")
        self.round_mode_cb.addItem("Always Up / Ceil (₹19.15 → ₹20)", "CEIL")
        self.round_off_cb.toggled.connect(lambda on: self.round_mode_cb.setEnabled(on))
        self.st_footer = QLineEdit()
        self.st_policy = QPlainTextEdit()
        self.st_policy.setFixedHeight(68)
        f_rc.addRow("Invoice Prefix:", self.st_prefix)
        f_rc.addRow("Bill Template:", self.bill_tpl_cb)
        f_rc.addRow("Top Store Logo:", logo_row)
        f_rc.addRow("Paise Round-Off:", self.round_off_cb)
        f_rc.addRow("Round-Off Rule:", self.round_mode_cb)
        f_rc.addRow("Receipt Footer:", self.st_footer)
        f_rc.addRow("Return Policy Text:", self.st_policy)
        rc_lay.addWidget(g_rc)

        g_vis = QGroupBox("Receipt Field Visibility")
        vg = QGridLayout(g_vis)
        vg.setHorizontalSpacing(24)
        vg.setVerticalSpacing(8)
        for idx, (key, lbl) in enumerate(BILL_CONFIG_FLAGS):
            cb = QCheckBox(lbl)
            cb.setChecked(True)
            self._bill_checks[key] = cb
            vg.addWidget(cb, idx // 2, idx % 2)
        rc_lay.addWidget(g_vis)

        # Dedicated Checkout Customer Rules (synced live with Store Profile & POS Billing)
        g_cust_rules = QGroupBox("Checkout Customer Rules (Cash / UPI / Card / Cheque)")
        cr_v = QVBoxLayout(g_cust_rules)
        cr_v.setSpacing(6)
        self.rc_req_phone_cb = QCheckBox("Require Customer Mobile Number (10 digits) on all bills")
        self.rc_req_phone_cb.setStyleSheet("font-weight: 600;")
        self.rc_req_name_cb = QCheckBox("Require Customer Name on all bills")
        self.rc_req_name_cb.setStyleSheet("font-weight: 600;")
        cr_note = QLabel("Note: Registered Pay Later account + mobile number is always mandatory for Pay Later / Split Pay Later.")
        cr_note.setWordWrap(True)
        cr_note.setStyleSheet("font-size: 11px; color: #94A3B8;")
        cr_v.addWidget(self.rc_req_phone_cb)
        cr_v.addWidget(self.rc_req_name_cb)
        cr_v.addWidget(cr_note)
        rc_lay.addWidget(g_cust_rules)

        # Keep Store Profile & Bills/Receipts checkboxes bidirectionally in sync
        if "require_customer_phone" in self._feat_checks:
            self._feat_checks["require_customer_phone"].toggled.connect(self.rc_req_phone_cb.setChecked)
            self.rc_req_phone_cb.toggled.connect(self._feat_checks["require_customer_phone"].setChecked)
        if "require_customer_name" in self._feat_checks:
            self._feat_checks["require_customer_name"].toggled.connect(self.rc_req_name_cb.setChecked)
            self.rc_req_name_cb.toggled.connect(self._feat_checks["require_customer_name"].setChecked)

        rc_btns = QHBoxLayout()
        rc_btns.addStretch()
        rc_btns.addWidget(make_btn("Save Receipt Settings", "PrimaryBtn", self._save_receipt_settings))
        rc_lay.addLayout(rc_btns)
        rc_lay.addStretch()
        rc_outer.addWidget(rc_sc, 1)

        rc_div = QFrame()
        rc_div.setObjectName("HairlineV")
        rc_outer.addWidget(rc_div)

        # Right Column: Live Thermal Receipt Template Preview
        pv_scroll = QScrollArea()
        pv_scroll.setWidgetResizable(True)
        pv_scroll.setFrameShape(QFrame.Shape.NoFrame)
        pv_scroll.setFixedWidth(346)
        pv_host = QFrame()
        pv_host.setObjectName("FlatPaneAlt")
        pv_lay = QVBoxLayout(pv_host)
        pv_lay.setContentsMargins(10, 8, 10, 12)
        pv_lay.setSpacing(10)
        pv_hdr = QLabel("Live Thermal Bill Preview")
        pv_hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pv_hdr.setStyleSheet("font-size: 13px; font-weight: 700; color: #F1F5F9;")
        pv_sub = QLabel("Updates instantly as you change template, logo or toggles")
        pv_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pv_sub.setWordWrap(True)
        pv_sub.setStyleSheet("font-size: 10.5px; color: #94A3B8;")
        pv_lay.addWidget(pv_hdr)
        pv_lay.addWidget(pv_sub)
        self.rc_preview = ThermalReceiptPreview()
        pv_lay.addWidget(self.rc_preview, 0, Qt.AlignmentFlag.AlignHCenter)
        pv_lay.addWidget(make_btn("Test Print This Template", "SuccessBtn", self._test_receipt_template, icon_name="printer"))
        pv_lay.addStretch()
        pv_scroll.setWidget(pv_host)
        rc_outer.addWidget(pv_scroll)

        # Hook live preview signals
        self.bill_tpl_cb.currentIndexChanged.connect(lambda _: self._update_receipt_preview())
        self.round_off_cb.toggled.connect(lambda _: self._update_receipt_preview())
        for inp in (self.st_name, self.st_brand, self.st_addr, self.st_phone, self.st_gst, self.st_code, self.st_prefix, self.st_footer):
            inp.textChanged.connect(self._update_receipt_preview)
        self.st_policy.textChanged.connect(self._update_receipt_preview)
        for cb in self._bill_checks.values():
            cb.toggled.connect(lambda _: self._update_receipt_preview())
        self._update_receipt_preview()

        self.tabs.addTab(rc_tab, "Bills && Receipts")

        # ── Tab 4: WhatsApp Business API ─────────────────────────────────────
        wa_sc, wa_lay = _scroll_tab(max_width=1180)
        g_wa = QGroupBox("Server-Side WhatsApp Business API (Zero Manual Forwarding)")
        f_wa = QFormLayout(g_wa)
        f_wa.setSpacing(10)
        self.wa_enabled_cb = QCheckBox("Enable WhatsApp Business API integration")
        self.wa_provider_cb = QComboBox()
        for code, lbl in WA_PROVIDERS:
            self.wa_provider_cb.addItem(lbl, code)
        self.wa_url_in = QLineEdit()
        self.wa_url_in.setPlaceholderText("https://graph.facebook.com/v20.0")
        self.wa_phone_id_in = QLineEdit()
        self.wa_phone_id_in.setPlaceholderText("Meta Phone Number ID")
        self.wa_tok_in = QLineEdit()
        self.wa_tok_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.wa_tok_in.setPlaceholderText("Paste new API token (leave blank to keep existing)")
        self.wa_tok_status = QLabel("Token: Not configured")
        self.wa_tok_status.setObjectName("MutedLabel")
        self.wa_bill_cb = QCheckBox("Auto-send digital bill link on POS checkout")
        self.wa_bill_tpl = QLineEdit(); self.wa_bill_tpl.setPlaceholderText("Approved bill template name (optional)")
        f_wa.addRow("", self.wa_enabled_cb)
        f_wa.addRow("Provider:", self.wa_provider_cb)
        f_wa.addRow("API Base URL:", self.wa_url_in)
        f_wa.addRow("Phone Number ID:", self.wa_phone_id_in)
        f_wa.addRow("API Access Token:", self.wa_tok_in)
        f_wa.addRow("", self.wa_tok_status)
        f_wa.addRow("", self.wa_bill_cb)
        f_wa.addRow("Bill Template Name:", self.wa_bill_tpl)

        g_pl = QGroupBox("Monthly Pay Later Due Reminder Schedule")
        f_pl = QFormLayout(g_pl)
        f_pl.setSpacing(10)
        self.pl_alert_cb = QCheckBox("Auto-send monthly Pay Later due reminders via WhatsApp API")
        day_row = QHBoxLayout()
        self.pl_day_start = QSpinBox(); self.pl_day_start.setRange(1, 31); self.pl_day_start.setValue(25)
        self.pl_day_end = QSpinBox(); self.pl_day_end.setRange(1, 31); self.pl_day_end.setValue(30)
        day_row.addWidget(QLabel("Day"))
        day_row.addWidget(self.pl_day_start)
        day_row.addWidget(QLabel("to"))
        day_row.addWidget(self.pl_day_end)
        day_row.addStretch()
        time_row = QHBoxLayout()
        self.pl_time_start = QLineEdit("09:00"); self.pl_time_start.setFixedWidth(90)
        self.pl_time_end = QLineEdit("20:00"); self.pl_time_end.setFixedWidth(90)
        time_row.addWidget(self.pl_time_start)
        time_row.addWidget(QLabel("to"))
        time_row.addWidget(self.pl_time_end)
        time_row.addStretch()
        self.pl_tpl = QLineEdit(); self.pl_tpl.setPlaceholderText("Approved reminder template name (optional)")
        f_pl.addRow("", self.pl_alert_cb)
        f_pl.addRow("Alert Days of Month:", day_row)
        f_pl.addRow("Daily Time Window (IST):", time_row)
        f_pl.addRow("Reminder Template:", self.pl_tpl)
        wa_lay.addWidget(_ResponsiveGrid([(g_wa, False), (g_pl, False)], breakpoint=960, spacing=12))

        wa_btns = QHBoxLayout()
        wa_btns.addWidget(make_btn("Send Test Message", "", self._test_whatsapp))
        wa_btns.addStretch()
        wa_btns.addWidget(make_btn("Save WhatsApp Settings", "PrimaryBtn", self._save_whatsapp))
        wa_lay.addLayout(wa_btns)
        wa_lay.addStretch()
        self.tabs.addTab(wa_sc, "WhatsApp API")

        # ── Tab 5: Account & Security ────────────────────────────────────────
        ac_sc, ac_lay = _scroll_tab(max_width=1080)
        self.acct_card = QFrame()
        self.acct_card.setObjectName("SurfaceCard")
        al = QVBoxLayout(self.acct_card)
        al.setContentsMargins(16, 14, 16, 14)
        al.setSpacing(4)
        self.acct_title = QLabel("Logged-in Account")
        self.acct_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        self.acct_meta = QLabel("")
        self.acct_meta.setObjectName("MutedLabel")
        al.addWidget(self.acct_title)
        al.addWidget(self.acct_meta)
        ac_lay.addWidget(self.acct_card)

        g_pw = QGroupBox("Change Account Password")
        f_pw = QFormLayout(g_pw); f_pw.setSpacing(10)
        self.pw_old = QLineEdit(); self.pw_old.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_new = QLineEdit(); self.pw_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_new2 = QLineEdit(); self.pw_new2.setEchoMode(QLineEdit.EchoMode.Password)
        f_pw.addRow("Current Password:", self.pw_old)
        f_pw.addRow("New Password (min 8 chars):", self.pw_new)
        f_pw.addRow("Confirm New Password:", self.pw_new2)
        pw_row = QHBoxLayout()
        pw_row.addStretch()
        pw_row.addWidget(make_btn("Update Password", "PrimaryBtn", self._change_password))
        f_pw.addRow("", pw_row)

        g_pin = QGroupBox("Manager Override PIN (Refunds, Price && Discount Overrides)")
        f_pin = QFormLayout(g_pin); f_pin.setSpacing(10)
        self.pin_in = QLineEdit(); self.pin_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin_in.setPlaceholderText("4 to 6 numeric digits")
        f_pin.addRow("New Override PIN:", self.pin_in)
        pin_row = QHBoxLayout()
        pin_row.addStretch()
        pin_row.addWidget(make_btn("Save Override PIN", "PrimaryBtn", self._save_pin, icon_name="shield"))
        f_pin.addRow("", pin_row)
        ac_lay.addWidget(_ResponsiveGrid([(g_pw, False), (g_pin, False)], breakpoint=900, spacing=12))
        ac_lay.addStretch()
        self.tabs.addTab(ac_sc, "Account && Security")

        # ── Tab 6: Plan & Monthly Billing ────────────────────────────────────
        bill_tab = QWidget()
        b_lay = QVBoxLayout(bill_tab); b_lay.setContentsMargins(16, 16, 16, 16); b_lay.setSpacing(12)
        kr = QHBoxLayout(); kr.setSpacing(12)
        c1, self.k_plan, self.k_plan_sub = make_kpi_card("Current Plan", "—", icon_name="shield", icon_bg="#EFF6FF", icon_fg="#2563EB")
        c2, self.k_status, self.k_status_sub = make_kpi_card("Status", "—", icon_name="check", icon_bg="#ECFDF5", icon_fg="#059669")
        c3, self.k_days, self.k_days_sub = make_kpi_card("Days Left", "—", icon_name="card", icon_bg="#FFFBEB", icon_fg="#D97706")
        for c in (c1, c2, c3):
            kr.addWidget(c, 1)
        b_lay.addLayout(kr)

        pay_card = QFrame(); pay_card.setObjectName("SurfaceCard")
        pl = QVBoxLayout(pay_card); pl.setContentsMargins(16, 14, 16, 14); pl.setSpacing(10)
        pt = QLabel("Renew or Upgrade Subscription"); pt.setStyleSheet("font-size: 14px; font-weight: 700;")
        pl.addWidget(pt)
        pd = QLabel("Payments open securely in your browser (Razorpay UPI/Cards/Netbanking or Stripe International). Workspaces unlock automatically after payment.")
        pd.setWordWrap(True); pd.setObjectName("MutedLabel"); pl.addWidget(pd)

        opt = QHBoxLayout(); opt.setSpacing(10)
        opt.addWidget(QLabel("Cycle:"))
        self.cycle_cb = QComboBox(); self.cycle_cb.addItems(["MONTHLY", "YEARLY"]); opt.addWidget(self.cycle_cb)
        opt.addWidget(QLabel("Currency:"))
        self.curr_cb = QComboBox(); self.curr_cb.addItems(["INR", "USD"]); opt.addWidget(self.curr_cb)
        opt.addStretch(); pl.addLayout(opt)

        br = QHBoxLayout(); br.setSpacing(8)
        br.addWidget(make_btn("Manage && Pay on Website", "PrimaryBtn", self._open_billing_portal, icon_name="card"))
        self.stripe_btn = make_btn("Pay via Stripe", "DarkBtn", self._pay_stripe)
        br.addWidget(self.stripe_btn)
        br.addWidget(make_btn("Refresh Status", "", self._load_subscription, icon_name="refresh"))
        br.addStretch(); pl.addLayout(br)
        self.sub_msg = QLabel(""); self.sub_msg.setWordWrap(True); self.sub_msg.setObjectName("MutedLabel")
        pl.addWidget(self.sub_msg)
        b_lay.addWidget(pay_card)

        self.inv_tbl = make_table(["Invoice No.", "Date", "Cycle", "Gateway", "Period End", "Amount", "Status"], stretch_cols=[0])
        b_lay.addWidget(self.inv_tbl, 1)
        self.tabs.addTab(bill_tab, "Plan && Billing")
        self.tabs.finish_nav()

    def open_billing_tab(self):
        self.tabs.setCurrentIndex(5)
        self._load_subscription()

    def _apply_theme_preview(self, theme_name: str):
        app = QApplication.instance()
        if app:
            app.setStyleSheet(build_qss(theme_name))
        save_config({"theme": theme_name})

    def on_show(self):
        cfg = load_config()
        self.terminal_in.setText(str(cfg.get("terminal_name") or "Counter 1"))
        self._update_pair_badge()
        self._load_printers()
        self.paper_cb.setCurrentText(cfg.get("paper_width") or "80mm")
        lp_idx = self.label_proto_cb.findData(cfg.get("label_protocol") or "auto")
        if lp_idx >= 0:
            self.label_proto_cb.setCurrentIndex(lp_idx)
        self.auto_print_cb.setChecked(bool(cfg.get("auto_print", True)))
        self.sound_cb.setChecked(bool(cfg.get("sound_enabled", True)))
        self.server_in.setText(cfg.get("server_url") or "")
        qr_cfg = get_qr_display_config(cfg=cfg)
        self.qr_pos_popup_cb.setChecked(qr_cfg["qr_show_pos_popup"])
        self.qr_store_app_cb.setChecked(qr_cfg["qr_push_store_app"])
        self.qr_cust_win_cb.setChecked(qr_cfg["qr_show_customer_window"])
        self.qr_split_auto_cb.setChecked(qr_cfg["qr_auto_on_split"])
        st = get_offline_stats()
        self.off_lbl.setText(
            f"Cached items: {int(st.get('cached_items') or 0)}  ·  "
            f"Pending bills: {int(st.get('pending_bills') or 0)}  ·  "
            f"Synced: {int(st.get('synced_bills') or 0)}"
        )
        u = cfg.get("user") or {}
        self.acct_title.setText(f"{u.get('name') or 'User'} ({u.get('role') or 'ADMIN'})")
        self.acct_meta.setText(
            f"Email: {u.get('email') or '—'}  ·  Mobile: {u.get('phone') or '—'}  ·  "
            f"Code: {u.get('user_code') or '—'}  ·  Counter: {cfg.get('terminal_name') or 'Counter 1'}"
        )
        self._load_store()
        self._load_subscription()
        self._load_backup_status()

    def _load_store(self):
        sid = load_config().get("active_store_id")
        if not sid:
            return
        run_async(api.get, on_success=self._on_store_loaded, on_error=lambda _: None, path=f"/admin/stores/{sid}/")

    def _on_store_loaded(self, d):
        if not isinstance(d, dict):
            return
        self._store_raw = d
        self._loading_store_profile = True
        try:
            self.st_name.setText(str(d.get("name") or ""))
            self.st_code.setText(str(d.get("short_code") or ""))
            self.st_brand.setText(str(d.get("pos_display_name") or d.get("name") or ""))
            profile_code = str(d.get("business_profile") or "GENERAL_GROCERY").upper()
            pidx = self.st_profile_cb.findData(profile_code)
            if pidx >= 0:
                self.st_profile_cb.setCurrentIndex(pidx)
            self.st_addr.setText(str(d.get("address") or ""))
            self.st_gst.setText(str(d.get("gstin") or ""))
            self.st_upi.setText(str(d.get("upi_id") or ""))
            self.st_phone.setText(str(d.get("support_phone") or ""))
            self.st_email.setText(str(d.get("support_email") or ""))
            self.st_web.setText(str(d.get("website_url") or ""))
            self.st_open.setText(str(d.get("opening_time") or "09:00")[:5])
            self.st_close.setText(str(d.get("closing_time") or "22:00")[:5])

            tcfg = d.get("terminal_config") or {}
            feats = resolve_features(d, cfg={})
            for fkey, cb in self._feat_checks.items():
                cb.setChecked(bool(feats.get(fkey, False)))
            wt_pref = "".join(ch for ch in str(tcfg.get("weight_barcode_prefix") or "20") if ch.isdigit())[:2] or "20"
            self.st_wt_prefix_in.setText(wt_pref)
            self.st_wt_prefix_in.setEnabled(bool(feats.get("weighing_scale_prefix", False)))
            self.feat_preset_note.setText(
                f"Active profile: {get_profile_label(profile_code)}. Override any toggle below and click Save Store Profile."
            )

            qr_cfg = get_qr_display_config(d, cfg=load_config())
            self.qr_pos_popup_cb.setChecked(qr_cfg["qr_show_pos_popup"])
            self.qr_store_app_cb.setChecked(qr_cfg["qr_push_store_app"])
            self.qr_cust_win_cb.setChecked(qr_cfg["qr_show_customer_window"])
            self.qr_split_auto_cb.setChecked(qr_cfg["qr_auto_on_split"])
        finally:
            self._loading_store_profile = False

        self.st_prefix.setText(str(d.get("invoice_prefix") or ""))
        tidx = self.bill_tpl_cb.findData(d.get("bill_template") or "CLASSIC_THERMAL")
        if tidx >= 0:
            self.bill_tpl_cb.setCurrentIndex(tidx)
        self.st_footer.setText(str(load_config().get("receipt_footer") or "Thank you for shopping with us!"))
        self.st_policy.setPlainText(str(d.get("return_policy_text") or ""))
        bcfg = d.get("bill_config") or {}
        for k, cb in self._bill_checks.items():
            cb.setChecked(bool(bcfg.get(k, True)))

        tcfg = d.get("terminal_config") or {}
        reg = tcfg.get("regional") if isinstance(tcfg.get("regional"), dict) else {}
        cfg_now = load_config()
        c_iso = str(reg.get("country_code") or cfg_now.get("country_code") or "IN").upper()
        c_dial = str(reg.get("phone_dial_code") or cfg_now.get("phone_dial_code") or "+91")
        c_sym = str(reg.get("currency_symbol") or cfg_now.get("currency_symbol") or "₹")
        c_min = int(reg.get("phone_min_digits") or cfg_now.get("phone_min_digits") or 10)
        c_lang = str(reg.get("language") or cfg_now.get("language") or "en")
        self._loading_store_profile = True
        try:
            ci = self.st_country_cb.findData(c_iso)
            if ci >= 0:
                self.st_country_cb.setCurrentIndex(ci)
            self.st_dial_in.setText(c_dial)
            self.st_curr_sym_in.setText(c_sym)
            self.st_phone_min_spin.setValue(max(7, min(12, c_min)))
            li = self.st_lang_cb.findData(c_lang)
            if li >= 0:
                self.st_lang_cb.setCurrentIndex(li)
        finally:
            self._loading_store_profile = False

        ro_en = bool(tcfg.get("round_off_enabled", cfg_now.get("round_off_enabled", True)))
        ro_mode = str(tcfg.get("round_off_mode") or cfg_now.get("round_off_mode") or "NEAREST").upper()
        self.round_off_cb.setChecked(ro_en)
        self.round_mode_cb.setEnabled(ro_en)
        rm_idx = self.round_mode_cb.findData(ro_mode)
        if rm_idx >= 0:
            self.round_mode_cb.setCurrentIndex(rm_idx)
        save_config({
            "round_off_enabled": ro_en,
            "round_off_mode": ro_mode,
            "bill_template": str(d.get("bill_template") or "CLASSIC_THERMAL"),
            "bill_config": bcfg,
            "return_policy_text": str(d.get("return_policy_text") or ""),
            "country_code": c_iso,
            "phone_dial_code": c_dial,
            "phone_min_digits": c_min,
            "currency_symbol": c_sym,
            "language": c_lang,
        })
        persist_store_features_locally(d)

        self.wa_enabled_cb.setChecked(bool(d.get("whatsapp_api_enabled", False)))
        widx = self.wa_provider_cb.findData(d.get("whatsapp_provider") or "META_CLOUD")
        if widx >= 0:
            self.wa_provider_cb.setCurrentIndex(widx)
        self.wa_url_in.setText(str(d.get("whatsapp_api_url") or "https://graph.facebook.com/v20.0"))
        self.wa_phone_id_in.setText(str(d.get("whatsapp_phone_number_id") or ""))
        tok_cfg = bool(d.get("whatsapp_api_token_configured"))
        self.wa_tok_status.setText(
            f"Token: Configured ({d.get('whatsapp_api_token_masked') or '••••'})" if tok_cfg else "Token: Not configured"
        )
        self.wa_bill_cb.setChecked(bool(d.get("whatsapp_bill_enabled", False)))
        self.wa_bill_tpl.setText(str(d.get("whatsapp_bill_template") or ""))
        self.pl_alert_cb.setChecked(bool(d.get("paylater_alert_enabled", False)))
        self.pl_day_start.setValue(int(d.get("paylater_alert_start_day") or 25))
        self.pl_day_end.setValue(int(d.get("paylater_alert_end_day") or 30))
        self.pl_time_start.setText(str(d.get("paylater_alert_start_time") or "09:00")[:5])
        self.pl_time_end.setText(str(d.get("paylater_alert_end_time") or "20:00")[:5])
        self.pl_tpl.setText(str(d.get("paylater_alert_template") or ""))

    def _patch_store(self, payload: dict, ok_msg: str):
        sid = load_config().get("active_store_id")
        if not sid:
            show_error(self, "No Store", "No active store selected.")
            return
        run_async(
            api.patch,
            on_success=lambda r: (self._on_store_loaded(r) if isinstance(r, dict) else None, show_info(self, "Saved", ok_msg)),
            on_error=lambda m: show_error(self, "Save Failed", m),
            path=f"/admin/stores/{sid}/",
            json_body=payload,
        )

    def _on_country_changed(self, _idx: int):
        if self._loading_store_profile:
            return
        iso = str(self.st_country_cb.currentData() or "IN").upper()
        for code, _lbl, dial, sym, _cur, min_d in COUNTRY_PRESETS:
            if code == iso and code != "OTHER":
                self.st_dial_in.setText(dial)
                self.st_curr_sym_in.setText(sym)
                self.st_phone_min_spin.setValue(min_d)
                break

    def _on_business_profile_changed(self, _idx: int):
        if self._loading_store_profile:
            return
        self._apply_business_preset()

    def _apply_business_preset(self):
        code = str(self.st_profile_cb.currentData() or "GENERAL_GROCERY").upper()
        preset = get_profile_preset(code)
        for fkey, cb in self._feat_checks.items():
            cb.blockSignals(True)
            cb.setChecked(bool(preset.get(fkey, False)))
            cb.blockSignals(False)
        self.st_wt_prefix_in.setEnabled(bool(preset.get("weighing_scale_prefix", False)))
        self.feat_preset_note.setText(
            f"Preset applied for {get_profile_label(code)}. Customize any toggle below and click Save Store Profile."
        )

    def _open_customer_display(self):
        open_customer_display_window(
            store_name=self.st_brand.text().strip() or self.st_name.text().strip(),
            upi_id=self.st_upi.text().strip(),
            counter_name=self.terminal_in.text().strip() or "Counter 1",
        )

    def _save_qr_display_rules(self):
        qr_cfg = {
            "qr_show_pos_popup": self.qr_pos_popup_cb.isChecked(),
            "qr_push_store_app": self.qr_store_app_cb.isChecked(),
            "qr_show_customer_window": self.qr_cust_win_cb.isChecked(),
            "qr_auto_on_split": self.qr_split_auto_cb.isChecked(),
        }
        tcfg = dict((self._store_raw or {}).get("terminal_config") or {})
        tcfg["qr_display"] = qr_cfg
        save_config(qr_cfg)
        notify_settings_changed()
        if qr_cfg["qr_show_customer_window"]:
            self._open_customer_display()
        self._patch_store({"terminal_config": tcfg}, "Dynamic UPI QR display rules saved.")

    def _save_store(self):
        feats = {fkey: cb.isChecked() for fkey, cb in self._feat_checks.items()}
        loose_en = bool(feats.get("loose_items", False))
        loose_mode = "PREPACK_BARCODE" if loose_en else "OFF"
        wt_pref = "".join(ch for ch in self.st_wt_prefix_in.text().strip() if ch.isdigit())[:2].zfill(2)
        if wt_pref == "00":
            wt_pref = "20"
        profile_code = str(self.st_profile_cb.currentData() or "GENERAL_GROCERY").upper()
        tcfg = dict((self._store_raw or {}).get("terminal_config") or {})
        tcfg["features"] = feats
        tcfg["loose_items_enabled"] = loose_en
        tcfg["loose_billing_mode"] = loose_mode
        tcfg["weight_barcode_prefix"] = wt_pref
        c_iso = str(self.st_country_cb.currentData() or "IN").upper()
        c_dial = self.st_dial_in.text().strip() or "+91"
        if not c_dial.startswith("+"):
            c_dial = "+" + c_dial
        c_sym = self.st_curr_sym_in.text() or "₹"
        c_min = int(self.st_phone_min_spin.value())
        c_lang = str(self.st_lang_cb.currentData() or "en")
        c_code = next((cur for iso, _l, _d, _s, cur, _m in COUNTRY_PRESETS if iso == c_iso), "INR")

        tcfg["regional"] = {
            "country_code": c_iso,
            "phone_dial_code": c_dial,
            "phone_min_digits": c_min,
            "currency_symbol": c_sym,
            "currency_code": c_code,
            "language": c_lang,
        }
        tcfg["qr_display"] = {
            "qr_show_pos_popup": self.qr_pos_popup_cb.isChecked(),
            "qr_push_store_app": self.qr_store_app_cb.isChecked(),
            "qr_show_customer_window": self.qr_cust_win_cb.isChecked(),
            "qr_auto_on_split": self.qr_split_auto_cb.isChecked(),
        }
        payload = {
            "name": self.st_name.text().strip(),
            "short_code": self.st_code.text().strip().upper() or None,
            "pos_display_name": self.st_brand.text().strip(),
            "business_profile": profile_code,
            "address": self.st_addr.text().strip(),
            "gstin": self.st_gst.text().strip().upper(),
            "upi_id": self.st_upi.text().strip(),
            "support_phone": self.st_phone.text().strip(),
            "support_email": self.st_email.text().strip() or None,
            "website_url": self.st_web.text().strip() or None,
            "opening_time": self.st_open.text().strip() or "09:00",
            "closing_time": self.st_close.text().strip() or "22:00",
            "bin_tracking_enabled": bool(feats.get("bin_tracking", False)),
            "pos_loyalty_enabled": bool(feats.get("loyalty_offers", True)),
            "terminal_config": tcfg,
        }
        save_config({
            "receipt_header": payload["pos_display_name"] or payload["name"],
            "upi_id": payload["upi_id"],
            "business_profile": profile_code,
            "store_features": feats,
            "loose_items_enabled": loose_en,
            "loose_billing_mode": loose_mode,
            "weight_barcode_prefix": wt_pref,
            "country_code": c_iso,
            "phone_dial_code": c_dial,
            "phone_min_digits": c_min,
            "currency_symbol": c_sym,
            "currency_code": c_code,
            "language": c_lang,
            **tcfg["qr_display"],
        })
        self._patch_store(payload, f"Store profile saved ({get_profile_label(profile_code)}). All open modules updated.")
        notify_settings_changed()

    def _pick_logo(self):
        from PIL import Image, ImageOps
        from ..config import get_app_data_dir
        from .. import hardware as _hw

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Store Logo Image (PNG / JPG)",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not path:
            return
        try:
            # Copy & optimize logo into app data folder so it never breaks if original file is moved/deleted
            img = Image.open(path)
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
            img.thumbnail((384, 140), Image.Resampling.LANCZOS)
            dest = get_app_data_dir() / "store_logo.png"
            dest.parent.mkdir(parents=True, exist_ok=True)
            img.save(str(dest), format="PNG", optimize=True)
            saved_path = str(dest)
            if _hw.thermal and hasattr(_hw.thermal, "_LOGO_CACHE"):
                _hw.thermal._LOGO_CACHE.clear()
        except Exception as exc:
            show_error(self, "Invalid Logo Image", f"Could not process image:\n{exc}")
            return

        save_config({"receipt_logo_path": saved_path})
        self._refresh_logo_preview(saved_path)
        self._update_receipt_preview()
        notify_settings_changed()
        show_info(
            self,
            "Logo Optimized & Saved",
            "Logo auto-cropped & optimized for 58mm/80mm thermal printing.\nIt will now appear on both Bill Preview and printed thermal receipts.",
        )

    def _clear_logo(self):
        from .. import hardware as _hw
        save_config({"receipt_logo_path": ""})
        if _hw.thermal and hasattr(_hw.thermal, "_LOGO_CACHE"):
            _hw.thermal._LOGO_CACHE.clear()
        self._refresh_logo_preview("")
        self._update_receipt_preview()
        notify_settings_changed()

    def _update_receipt_preview(self):
        if not hasattr(self, "rc_preview"):
            return
        flags = {k: cb.isChecked() for k, cb in self._bill_checks.items()}
        self.rc_preview.render_preview(
            template=str(self.bill_tpl_cb.currentData() or "CLASSIC_THERMAL"),
            store_name=self.st_brand.text().strip() or self.st_name.text().strip() or "My Retail Store",
            address=self.st_addr.text().strip(),
            phone=self.st_phone.text().strip(),
            gstin=self.st_gst.text().strip(),
            short_code=self.st_code.text().strip(),
            invoice_prefix=self.st_prefix.text().strip(),
            logo_path=load_config().get("receipt_logo_path") or "",
            footer=self.st_footer.text().strip() or "Thank you for shopping with us!",
            policy=self.st_policy.toPlainText().strip() or "7-day exchange on sealed goods with bill.",
            round_off_on=self.round_off_cb.isChecked(),
            flags=flags,
        )

    def _test_receipt_template(self):
        from ..hardware import print_receipt_direct
        store_name = self.st_brand.text().strip() or self.st_name.text().strip() or "My Retail Store"
        words = ["".join(c for c in w if c.isalnum()) for w in store_name.upper().split() if w]
        pref = (self.st_prefix.text().strip().upper() or self.st_code.text().strip().upper()
                or ("".join(w[0] for w in words[:4])[:6] if len(words) >= 2 else (words[0][:4] if words else "STR")))
        order = {
            "invoice_number": f"{pref}-POS-TEST01",
            "created_at": "2026-12-30T15:25:00+05:30",
            "payment_method": "CASH",
            "total_amount": 155.00 if self.round_off_cb.isChecked() else 154.50,
            "subtotal": 154.50,
            "items": [
                {"name": "Tata Salt 1 kg", "sku": "8904043901015", "quantity": 2, "mrp": 30.0, "price": 28.0, "line_total": 56.0, "is_exchangeable": True},
                {"name": "Fresh Milk 1L", "sku": "8901262150112", "quantity": 1, "mrp": 62.0, "price": 62.0, "line_total": 62.0, "is_exchangeable": False},
                {"name": "Biscuit Pack", "sku": "8901719110023", "quantity": 1, "mrp": 40.5, "price": 36.5, "line_total": 36.5, "is_exchangeable": True},
            ],
        }
        store = {
            "name": store_name,
            "address": self.st_addr.text().strip(),
            "support_phone": self.st_phone.text().strip(),
            "gstin": self.st_gst.text().strip(),
            "short_code": self.st_code.text().strip(),
            "invoice_prefix": self.st_prefix.text().strip(),
            "logo": load_config().get("receipt_logo_path") or "",
            "bill_template": str(self.bill_tpl_cb.currentData() or "CLASSIC_THERMAL"),
            "bill_config": {k: cb.isChecked() for k, cb in self._bill_checks.items()},
            "receipt_footer": self.st_footer.text().strip() or "Thank you for shopping with us!",
            "return_policy_text": self.st_policy.toPlainText().strip(),
        }
        paper_w = self.paper_cb.currentText() or load_config().get("paper_width") or "58mm"
        printer_nm = self.printer_cb.currentText().strip() or None
        run_async(
            lambda: print_receipt_direct(order, store=store, paper_width=paper_w, printer_name=printer_nm),
            on_success=lambda r: show_info(self, "Test Print", r[1]) if r[0] else show_error(self, "Print Failed", r[1]),
            on_error=lambda m: show_error(self, "Print Error", m),
        )

    def _refresh_logo_preview(self, path: str):
        import os
        if path and os.path.isfile(path):
            pm = QPixmap(path)
            if not pm.isNull():
                self.logo_preview.setPixmap(
                    pm.scaled(90, 38, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
                self.logo_path_lbl.setText(os.path.basename(path))
                return
        self.logo_preview.clear()
        self.logo_preview.setText("No logo")
        self.logo_path_lbl.setText("Optional PNG / JPG (auto B&W on thermal)")

    def _save_receipt_settings(self):
        bcfg = {k: cb.isChecked() for k, cb in self._bill_checks.items()}
        footer = self.st_footer.text().strip()
        ro_en = self.round_off_cb.isChecked()
        ro_mode = str(self.round_mode_cb.currentData() or "NEAREST")
        tcfg = dict((self._store_raw or {}).get("terminal_config") or {})
        tcfg["round_off_enabled"] = ro_en
        tcfg["round_off_mode"] = ro_mode
        feats = dict(tcfg.get("features") or resolve_features(self._store_raw))
        feats["require_customer_phone"] = self.rc_req_phone_cb.isChecked()
        feats["require_customer_name"] = self.rc_req_name_cb.isChecked()
        tcfg["features"] = feats
        tpl_code = str(self.bill_tpl_cb.currentData() or "CLASSIC_THERMAL")
        pol_txt = self.st_policy.toPlainText().strip()
        save_config({
            "receipt_footer": footer,
            "round_off_enabled": ro_en,
            "round_off_mode": ro_mode,
            "store_features": feats,
            "bill_template": tpl_code,
            "bill_config": bcfg,
            "return_policy_text": pol_txt,
        })
        notify_settings_changed()
        self._patch_store(
            {
                "invoice_prefix": self.st_prefix.text().strip().upper() or "",
                "bill_template": tpl_code,
                "return_policy_text": pol_txt,
                "bill_config": bcfg,
                "terminal_config": tcfg,
            },
            "Receipt template, round-off & checkout customer rules saved.",
        )

    def _save_whatsapp(self):
        payload = {
            "whatsapp_api_enabled": self.wa_enabled_cb.isChecked(),
            "whatsapp_provider": self.wa_provider_cb.currentData(),
            "whatsapp_api_url": self.wa_url_in.text().strip(),
            "whatsapp_phone_number_id": self.wa_phone_id_in.text().strip(),
            "whatsapp_bill_enabled": self.wa_bill_cb.isChecked(),
            "whatsapp_bill_template": self.wa_bill_tpl.text().strip(),
            "paylater_alert_enabled": self.pl_alert_cb.isChecked(),
            "paylater_alert_start_day": int(self.pl_day_start.value()),
            "paylater_alert_end_day": int(self.pl_day_end.value()),
            "paylater_alert_start_time": self.pl_time_start.text().strip() or "09:00",
            "paylater_alert_end_time": self.pl_time_end.text().strip() or "20:00",
            "paylater_alert_template": self.pl_tpl.text().strip(),
        }
        tok = self.wa_tok_in.text().strip()
        if tok:
            payload["whatsapp_api_token"] = tok
            self.wa_tok_in.clear()
        self._patch_store(payload, "WhatsApp Business API settings saved.")

    def _test_whatsapp(self):
        sid = load_config().get("active_store_id")
        if not sid:
            return
        dial = get_country_dial_code()
        phone, ok = prompt_text(self, "Send Test WhatsApp", f"Enter mobile number (with or without {dial}):")
        if not ok or not phone.strip():
            return
        run_async(
            api.post,
            on_success=lambda r: show_info(self, "WhatsApp Test", (r or {}).get("message") or "Test message sent!"),
            on_error=lambda m: show_error(self, "WhatsApp Test Failed", m),
            path=f"/admin/stores/{sid}/test-whatsapp/",
            json_body={"phone": phone.strip()},
        )

    def _change_password(self):
        old, p1, p2 = self.pw_old.text(), self.pw_new.text(), self.pw_new2.text()
        if not old or len(p1) < 8 or p1 != p2:
            show_error(self, "Validation", "Enter current password and matching new passwords (min 8 chars).")
            return
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Password Updated", "Your password has been changed."), self.pw_old.clear(), self.pw_new.clear(), self.pw_new2.clear()),
            on_error=lambda m: show_error(self, "Update Failed", m),
            path="/auth/change-password/",
            json_body={"old_password": old, "current_password": old, "new_password": p1, "confirm_password": p2},
        )

    def _save_pin(self):
        pin = self.pin_in.text().strip()
        if not pin.isdigit() or not (4 <= len(pin) <= 6):
            show_error(self, "Validation", "PIN must be 4 to 6 numeric digits.")
            return
        run_async(
            api.post,
            on_success=lambda _: (self.pin_in.clear(), show_info(self, "PIN Saved", "Manager Override PIN saved securely.")),
            on_error=lambda m: show_error(self, "PIN Error", m),
            path="/accounting/security/set-pin/",
            json_body={"pin": pin},
        )

    def _load_subscription(self):
        run_async(api.get, on_success=self._on_sub_loaded, on_error=lambda m: self.sub_msg.setText(f"Could not load subscription: {m}"), path="/saas/my-subscription/")

    def _on_sub_loaded(self, data):
        if not isinstance(data, dict):
            return
        self._sub_data = data
        sub = data.get("subscription") or {}
        plan = sub.get("plan") or {}
        st_str = str(sub.get("status") or "UNKNOWN").upper()
        days = sub.get("days_left")
        locked = bool(sub.get("is_locked"))
        pend = str(sub.get("current_period_end") or sub.get("trial_ends_at") or "")[:10]

        self.k_plan.setText(plan.get("name") or plan.get("code") or "Retail POS")
        mo = float(plan.get("price_monthly") or 0)
        yr = float(plan.get("price_yearly") or 0)
        self.k_plan_sub.setText(f"{fmt_inr(mo, 0)}/mo · {fmt_inr(yr, 0)}/yr" if mo else "")
        col = "#DC2626" if locked else ("#D97706" if st_str == "TRIAL" else "#059669")
        self.k_status.setText(st_str)
        self.k_status.setStyleSheet(f"color: {col}; font-size: 20px; font-weight: 700;")
        self.k_status_sub.setText("Paused — renew to continue" if locked else "Full access active")
        self.k_days.setText("—" if days is None else str(max(0, int(days))))
        self.k_days_sub.setText(f"Until {pend}" if pend else "")
        gw = data.get("payment_gateways") or {}
        self.stripe_btn.setEnabled(bool((gw.get("stripe") or {}).get("enabled")))
        self.sub_msg.setText(
            f"Razorpay: {'Ready' if (gw.get('razorpay') or {}).get('enabled') else 'Not configured'}  ·  "
            f"Stripe: {'Ready' if (gw.get('stripe') or {}).get('enabled') else 'Not configured'}"
        )

        invs = data.get("invoices") or []
        self.inv_tbl.setRowCount(len(invs))
        for i, inv in enumerate(invs):
            ist = str(inv.get("status") or "").upper()
            curr = inv.get("currency") or "INR"
            amt = float(inv.get("amount") or 0)
            set_cell(self.inv_tbl, i, 0, inv.get("invoice_number") or f"INV-{inv.get('id')}", bold=True)
            set_cell(self.inv_tbl, i, 1, str(inv.get("created_at") or "")[:10])
            set_cell(self.inv_tbl, i, 2, inv.get("billing_cycle") or "—")
            set_cell(self.inv_tbl, i, 3, inv.get("gateway") or "—")
            set_cell(self.inv_tbl, i, 4, str(inv.get("period_end") or "—")[:10])
            set_cell(self.inv_tbl, i, 5, f"${amt:,.2f}" if curr == "USD" else fmt_inr(amt), align_right=True, bold=True)
            set_cell(self.inv_tbl, i, 6, ist, color="#059669" if ist == "PAID" else "#D97706", bold=True)

    def _open_billing_portal(self):
        portal_url = str((self._sub_data or {}).get("billing_portal_url") or "").strip()
        if not portal_url:
            base = (load_config().get("server_url") or "http://localhost:8010").rstrip("/")
            if base.endswith("/api"):
                base = base[:-4]
            portal_url = f"{base}/billing"
        QDesktopServices.openUrl(QUrl(portal_url))
        show_info(
            self,
            "Billing Website Opened",
            f"Opened your subscription portal in browser:\n{portal_url}\n\nAfter payment, click 'Refresh Status' here to unlock immediately.",
        )

    def _pay_stripe(self):
        sub = self._sub_data.get("subscription") or {}
        payload = {
            "plan_code": (sub.get("plan") or {}).get("code") or "OFFLINE_POS",
            "billing_cycle": self.cycle_cb.currentText(),
            "currency": self.curr_cb.currentText(),
        }
        self.stripe_btn.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda r: (
                self.stripe_btn.setEnabled(True),
                QDesktopServices.openUrl(QUrl(r.get("checkout_url") or r.get("url") or ""))
                if (r.get("checkout_url") or r.get("url"))
                else show_error(self, "Stripe", "No checkout URL returned."),
            ),
            on_error=lambda m: (self.stripe_btn.setEnabled(True), show_error(self, "Stripe", m)),
            path="/saas/my-subscription/stripe/create-checkout/",
            json_body=payload,
        )

    def _update_pair_badge(self):
        self.pair_badge.setText(
            "Open ExiDash Store App on your phone and scan the QR code to connect it as your wireless barcode scanner."
        )

    def _update_printer_status_pills(self):
        if not hasattr(self, "_pill_debounce"):
            from PySide6.QtCore import QTimer
            self._pill_debounce = QTimer(self)
            self._pill_debounce.setSingleShot(True)
            self._pill_debounce.setInterval(350)
            self._pill_debounce.timeout.connect(self._run_printer_status_probe)
        self._pill_debounce.start()

    def _run_printer_status_probe(self):
        vals = (
            self.printer_cb.currentText().strip(),
            self.label_printer_cb.currentText().strip(),
            self.a4_printer_cb.currentText().strip(),
        )
        req_id = getattr(self, "_pill_probe_seq", 0) + 1
        self._pill_probe_seq = req_id

        def _probe():
            out = []
            for v in vals:
                if not v:
                    out.append(("not_selected", "Not Selected"))
                else:
                    out.append(get_printer_connection_status(v))
            return req_id, out

        def _apply(res):
            rid, results = res
            if rid != getattr(self, "_pill_probe_seq", 0):
                return
            for pill, (state, msg) in zip((self.rcp_status_lbl, self.lbl_status_lbl, self.a4_status_lbl), results):
                if state == "not_selected":
                    pill.setText("Not Selected")
                    pill.setStyleSheet(
                        "background: #273549; color: #94A3B8; border: 1px solid #334155; "
                        "border-radius: 10px; padding: 2px 10px; font-size: 11px; font-weight: 500;"
                    )
                elif state == "connected":
                    pill.setText("Connected")
                    pill.setToolTip(msg)
                    pill.setStyleSheet(
                        "background: #10241A; color: #4ADE80; border: 1px solid #1E4D31; "
                        "border-radius: 10px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
                    )
                else:
                    pill.setText("Unplugged / Offline")
                    pill.setToolTip(msg)
                    pill.setStyleSheet(
                        "background: #281D0D; color: #FDE68A; border: 1px solid #593E12; "
                        "border-radius: 10px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
                    )

        run_async(_probe, on_success=_apply, on_error=lambda _: None)

    def _load_printers(self, force: bool = False):
        def _apply(res):
            printers, default_p = res
            cfg = load_config()
            self._detected_printers = list(printers or [])
            self.pr_count_lbl.setText(
                f"Found {len(self._detected_printers)} connected printer(s) on this PC."
                if self._detected_printers else
                "No USB/office printers detected right now. You can also type a LAN printer address like tcp://192.168.1.50:9100"
            )
            for cb, saved in (
                (self.printer_cb, cfg.get("printer_name") or default_p or ""),
                (self.label_printer_cb, cfg.get("label_printer_name") or ""),
                (self.a4_printer_cb, cfg.get("a4_printer_name") or ""),
            ):
                cb.blockSignals(True)
                cb.clear()
                for p in printers:
                    cb.addItem(p)
                if saved:
                    cb.setCurrentText(saved)
                cb.blockSignals(False)
            self._update_printer_status_pills()

        run_async(list_printers, on_success=_apply, on_error=lambda _: None, force=bool(force))

    def _save_local(self):
        url = self.server_in.text().strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            show_error(self, "Validation", "Server Address must start with http:// or https://")
            return
        save_config({
            "theme": "dark",
            "terminal_name": self.terminal_in.text().strip() or "Counter 1",
            "printer_name": self.printer_cb.currentText().strip(),
            "paper_width": self.paper_cb.currentText(),
            "label_printer_name": self.label_printer_cb.currentText().strip(),
            "a4_printer_name": self.a4_printer_cb.currentText().strip(),
            "label_protocol": str(self.label_proto_cb.currentData() or "auto"),
            "auto_print": self.auto_print_cb.isChecked(),
            "sound_enabled": self.sound_cb.isChecked(),
            "server_url": url or load_config().get("server_url"),
            "qr_show_pos_popup": self.qr_pos_popup_cb.isChecked(),
            "qr_push_store_app": self.qr_store_app_cb.isChecked(),
            "qr_show_customer_window": self.qr_cust_win_cb.isChecked(),
            "qr_auto_on_split": self.qr_split_auto_cb.isChecked(),
        })
        notify_settings_changed()
        self._update_pair_badge()
        self._update_printer_status_pills()
        show_info(self, "Settings Saved", "Printers, counter name & server settings saved.")

    def _test_receipt(self):
        run_async(
            print_test_receipt,
            on_success=lambda r: show_info(self, "Test Bill Sent", r[1]) if r[0] else show_error(self, "Bill Print Failed", r[1]),
            printer_name=self.printer_cb.currentText().strip() or None,
            paper_width=self.paper_cb.currentText(),
        )

    def _test_label(self):
        run_async(
            print_test_label,
            on_success=lambda r: show_info(self, "Test Sticker Sent", r[1]) if r[0] else show_error(self, "Sticker Print Failed", r[1]),
            printer_name=self.label_printer_cb.currentText().strip() or self.printer_cb.currentText().strip() or None,
            protocol=str(self.label_proto_cb.currentData() or "auto"),
        )

    def _test_drawer(self):
        run_async(
            open_cash_drawer,
            on_success=lambda r: show_info(self, "Cash Drawer", r[1]) if r[0] else show_error(self, "Drawer Failed", r[1]),
            printer_name=self.printer_cb.currentText().strip() or None,
        )

    def _load_backup_status(self):
        def fetch():
            return api.get("/admin/backups/status/", timeout=10.0)

        def on_ok(d):
            if not isinstance(d, dict):
                return
            sched = d.get("auto_schedule") or "Daily 02:30 AM IST"
            ret = int(d.get("retention_days") or 14)
            latest = d.get("latest_server_backup") or {}
            if latest.get("filename"):
                kb = max(1, int(latest.get("size_bytes") or 0) // 1024)
                ts = str(latest.get("created_at") or "")[:19].replace("T", " ")
                self.backup_status_lbl.setText(
                    f"Auto: {sched} ({ret}d rolling)  ·  Last Server DB: {latest['filename']} ({kb} KB · {ts})"
                )
            else:
                self.backup_status_lbl.setText(
                    f"Auto: {sched} ({ret}d rolling)  ·  No server DB dump yet — click 'Run Server Backup Now' to create one."
                )

        run_async(fetch, on_success=on_ok, on_error=lambda _: None)

    def _download_cloud_backup(self):
        from datetime import datetime
        from pathlib import Path

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = str(Path.home() / f"exidash_store_backup_{stamp}.json.gz")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Full Store Backup",
            default_name,
            "Compressed Backup (*.json.gz);;All Files (*)",
        )
        if not out_path:
            return
        self.btn_dl_cloud_bkp.setEnabled(False)

        def fetch_and_save():
            raw = api.download_bytes("/admin/backups/download/", timeout=60.0)
            Path(out_path).write_bytes(raw)
            return len(raw)

        def on_ok(nbytes):
            self.btn_dl_cloud_bkp.setEnabled(True)
            self._load_backup_status()
            kb = max(1, int(nbytes or 0) // 1024)
            show_info(self, "Store Backup Saved", f"Full store backup downloaded successfully ({kb} KB):\n{out_path}")

        def on_err(msg):
            self.btn_dl_cloud_bkp.setEnabled(True)
            show_error(self, "Backup Download Failed", str(msg))

        run_async(fetch_and_save, on_success=on_ok, on_error=on_err)

    def _backup_local_sqlite(self):
        import sqlite3
        from datetime import datetime
        from pathlib import Path

        src = get_offline_db_path()
        if not src.exists():
            show_error(self, "Local DB Not Found", f"No local offline database found at:\n{src}")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = str(Path.home() / f"exidash_offline_db_{stamp}.db")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Local Offline SQLite Backup",
            default_name,
            "SQLite Database (*.db);;All Files (*)",
        )
        if not out_path:
            return
        try:
            with sqlite3.connect(str(src)) as src_conn, sqlite3.connect(out_path) as dst_conn:
                src_conn.backup(dst_conn)
            kb = max(1, Path(out_path).stat().st_size // 1024)
            show_info(self, "Local DB Backup Saved", f"Atomic SQLite backup saved ({kb} KB):\n{out_path}")
        except Exception as exc:
            show_error(self, "Local Backup Failed", str(exc))

    def _run_server_backup_now(self):
        self.btn_run_srv_bkp.setEnabled(False)

        def trigger():
            return api.post("/admin/backups/run-now/", timeout=90.0)

        def on_ok(res):
            self.btn_run_srv_bkp.setEnabled(True)
            self._load_backup_status()
            pg = (res or {}).get("postgres_backup") or {}
            snap = (res or {}).get("store_snapshot") or {}
            parts = []
            if pg.get("filename"):
                parts.append(f"PostgreSQL DB: {pg['filename']} ({max(1, int(pg.get('size_bytes') or 0) // 1024)} KB)")
            if snap.get("filename"):
                parts.append(f"Store Snapshot: {snap['filename']} ({max(1, int(snap.get('size_bytes') or 0) // 1024)} KB)")
            if (res or {}).get("postgres_warning"):
                parts.append(f"Note: {res['postgres_warning']}")
            show_info(self, "Server Backup Complete", "\n".join(parts) or "Backup completed successfully.")

        def on_err(msg):
            self.btn_run_srv_bkp.setEnabled(True)
            show_error(self, "Server Backup Failed", str(msg))

        run_async(trigger, on_success=on_ok, on_error=on_err)
