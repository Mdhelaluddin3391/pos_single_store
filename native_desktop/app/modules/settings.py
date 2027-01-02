"""Clean, Intuitive 8-Section Settings Control Center (Linear / macOS System Settings style).

Grouped Left Sidebar + Instant Settings Search + Single Context-Aware Top-Right Save Button:
  STORE
    0. Store Profile      — Shop identity, business type, GSTIN, UPI, contact, hours, country/currency
    1. Features & POS     — Checkout rules, Customer UPI QR display, store modules & vertical tools
    2. Bills & Receipts   — Logo, template, round-off, policy, field visibility + Live Thermal Preview
  DEVICES & ALERTS
    3. Printers & Scanner — 58/80mm bill printer, mobile QR scanner, sticker printer, A4 office printer
    4. WhatsApp Alerts    — Master switch, API credentials, auto digital bills & monthly Pay Later schedule
  SYSTEM & ACCOUNT
    5. Backup & System    — Daily cloud backups, local offline SQLite backup & server connection
    6. Account & Security — Logged-in profile, change password & manager override PIN
    7. Plan & Billing     — Subscription KPIs, website billing portal, Stripe & invoice history
"""
from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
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
from ..hardware import (
    discover_printers,
    extract_printer_target,
    get_offline_stats,
    get_printer_connection_status,
    list_printers,
    open_cash_drawer,
    print_test_label,
    print_test_receipt,
    test_pole_display,
)
from ..widgets.customer_display import list_available_screens, open_customer_display_window
from ..icons import svg_icon
from ..theme import build_qss
from ..widgets.animations import attach_smooth_stack, enable_smooth_scroll
from ..widgets.common import (
    make_btn,
    make_kpi_card,
    make_table,
    prompt_text,
    set_cell,
    show_error,
    show_info,
)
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

# Section keys mapped to exact tab indices (0..7)
SECTION_INDEX = {
    "store": 0,
    "features": 1,
    "receipts": 2,
    "printers": 3,
    "whatsapp": 4,
    "backup": 5,
    "account": 6,
    "billing": 7,
}

# Feature keys grouped cleanly for shopkeeper readability
_CHECKOUT_FEAT_KEYS = (
    "require_customer_phone",
    "require_customer_name",
    "pay_later_credit",
    "pos_cheque",
    "loyalty_offers",
)
_CORE_MODULE_FEAT_KEYS = (
    "loose_items",
    "weighing_scale_prefix",
    "batch_expiry",
    "bin_tracking",
    "use_categories",
    "use_brands",
    "auto_reorder",
    "consignment_partners",
)
_OTHER_VERTICAL_FEAT_KEYS = (
    "apparel_hang_tags",
    "size_color_variants",
    "pharmacy_rx",
    "serial_warranty",
)
_FEAT_MAP = {k: (lbl, desc) for k, lbl, desc in FEATURE_DEFS}


class _SettingsScroll(QScrollArea):
    """Full-width responsive scroll area with smooth pixel wheel scrolling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._body = QWidget()
        self._body.setStyleSheet("background: transparent;")
        self._body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.body_layout = QVBoxLayout(self._body)
        self.body_layout.setContentsMargins(24, 18, 24, 24)
        self.body_layout.setSpacing(16)
        self.setWidget(self._body)
        enable_smooth_scroll(self, duration_ms=130)

    def _fit_viewport(self):
        vw = self.viewport().width()
        if vw > 0:
            self._body.setFixedWidth(max(340, vw))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_viewport()

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_viewport()
        QTimer.singleShot(0, self._fit_viewport)


def _make_card(title: str, subtitle: str = "", right_widget: QWidget | None = None) -> tuple[QFrame, QVBoxLayout]:
    """Clean borderless Midnight Slate setting card (replaces heavy numbered QGroupBoxes)."""
    card = QFrame()
    card.setObjectName("SetCard")
    card.setStyleSheet(
        "QFrame#SetCard { background-color: #131E31; border: 1px solid #24344F; border-radius: 11px; }"
    )
    outer = QVBoxLayout(card)
    outer.setContentsMargins(18, 15, 18, 16)
    outer.setSpacing(12)

    hdr = QHBoxLayout()
    hdr.setSpacing(10)
    txt_col = QVBoxLayout()
    txt_col.setSpacing(2)
    t_lbl = QLabel(title)
    t_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #F1F5F9; background: transparent; border: none;")
    txt_col.addWidget(t_lbl)
    if subtitle:
        s_lbl = QLabel(subtitle)
        s_lbl.setWordWrap(True)
        s_lbl.setStyleSheet("font-size: 11.5px; color: #8B95A6; background: transparent; border: none;")
        txt_col.addWidget(s_lbl)
    hdr.addLayout(txt_col, 1)
    if right_widget is not None:
        hdr.addWidget(right_widget, 0, Qt.AlignmentFlag.AlignVCenter)
    outer.addLayout(hdr)

    div = QFrame()
    div.setFixedHeight(1)
    div.setStyleSheet("background-color: rgba(255, 255, 255, 16); border: none;")
    outer.addWidget(div)

    body = QVBoxLayout()
    body.setContentsMargins(0, 0, 0, 0)
    body.setSpacing(10)
    outer.addLayout(body)
    return card, body


def _make_field(label: str, widget_or_layout) -> QWidget:
    box = QWidget()
    box.setStyleSheet("background: transparent;")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    lb = QLabel(label)
    lb.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #94A3B8; background: transparent;")
    lay.addWidget(lb)
    if isinstance(widget_or_layout, QWidget):
        lay.addWidget(widget_or_layout)
    else:
        lay.addLayout(widget_or_layout)
    return box


def _make_toggle_row(label: str, desc: str = "") -> tuple[QWidget, QCheckBox]:
    row = QWidget()
    row.setStyleSheet("background: transparent;")
    lay = QVBoxLayout(row)
    lay.setContentsMargins(0, 2, 0, 2)
    lay.setSpacing(2)
    cb = QCheckBox(label.replace("&", "&&"))
    cb.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #E2E8F0; background: transparent;")
    lay.addWidget(cb)
    if desc:
        dl = QLabel(desc)
        dl.setWordWrap(True)
        dl.setStyleSheet("font-size: 11.2px; color: #64748B; padding-left: 24px; background: transparent;")
        lay.addWidget(dl)
    return row, cb


def _hairline() -> QFrame:
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet("background-color: rgba(255, 255, 255, 12); border: none;")
    return f


class _GroupedSettingsNav(QWidget):
    """Grouped left sidebar navigation with live Settings Search + smooth stacked right pages.
    Drop-in compatible with QTabWidget's setCurrentIndex / currentIndex / widget API.
    """

    def __init__(self, on_page_changed=None, parent=None):
        super().__init__(parent)
        self._on_page_changed = on_page_changed
        self._entries: list[dict] = []
        self._group_headers: list[tuple[QLabel, list[int]]] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._nav = QFrame()
        self._nav.setFixedWidth(226)
        self._nav.setStyleSheet(
            "QFrame { background-color: #0B1220; border-right: 1px solid #24344F; }"
        )
        self._nav_lay = QVBoxLayout(self._nav)
        self._nav_lay.setContentsMargins(12, 12, 12, 12)
        self._nav_lay.setSpacing(4)

        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Search settings…")
        self.search_in.setClearButtonEnabled(True)
        self.search_in.setFixedHeight(32)
        self.search_in.setStyleSheet(
            "QLineEdit { background: #131E31; border: 1px solid #26354D; border-radius: 7px; "
            "padding: 4px 8px; font-size: 12px; color: #E2E8F0; }"
            "QLineEdit:focus { border-color: #16A34A; }"
        )
        self.search_in.textChanged.connect(self._filter_nav)
        self.search_in.returnPressed.connect(self._jump_first_visible)
        self._nav_lay.addWidget(self.search_in)
        self._nav_lay.addSpacing(6)

        self._nav_end_added = False
        root.addWidget(self._nav)

        self._stack = QStackedWidget()
        self._stack.setStyleSheet("QStackedWidget { background-color: #0F172A; border: none; }")
        attach_smooth_stack(self._stack, duration_ms=140)
        root.addWidget(self._stack, 1)

    def add_group(self, title: str):
        lbl = QLabel(title)
        lbl.setStyleSheet(
            "font-size: 10px; font-weight: 700; color: #64748B; letter-spacing: 0.9px; "
            "padding: 10px 8px 3px 8px; background: transparent; border: none;"
        )
        self._nav_lay.addWidget(lbl)
        self._group_headers.append((lbl, []))

    def add_section(self, key: str, label: str, icon_name: str, widget: QWidget, keywords: str = "") -> int:
        idx = self._stack.addWidget(widget)
        btn = QPushButton(f"  {label}")
        btn.setObjectName("NavBtn")
        btn.setIcon(svg_icon(icon_name, "#8B95A6", 15))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(34)
        btn.clicked.connect(lambda _c=False, i=idx: self.setCurrentIndex(i))
        self._nav_lay.addWidget(btn)
        self._entries.append({
            "idx": idx,
            "key": key,
            "label": label,
            "icon": icon_name,
            "btn": btn,
            "keywords": f"{label} {keywords}".lower(),
        })
        if self._group_headers:
            self._group_headers[-1][1].append(idx)
        if idx == 0:
            self.setCurrentIndex(0)
        return idx

    def finish_nav(self):
        if not self._nav_end_added:
            self._nav_end_added = True
            self._nav_lay.addStretch(1)

    def _filter_nav(self, text: str):
        q = text.strip().lower()
        vis_indices = set()
        for e in self._entries:
            match = (not q) or (q in e["keywords"])
            e["btn"].setVisible(match)
            if match:
                vis_indices.add(e["idx"])
        for lbl, member_idxs in self._group_headers:
            lbl.setVisible(any(i in vis_indices for i in member_idxs))

    def _jump_first_visible(self):
        for e in self._entries:
            if e["btn"].isVisible():
                self.setCurrentIndex(e["idx"])
                break

    def setCurrentIndex(self, idx: int):
        if not (0 <= idx < len(self._entries)):
            return
        self._stack.setCurrentIndex(idx)
        for i, e in enumerate(self._entries):
            active = i == idx
            b = e["btn"]
            b.setProperty("active", "true" if active else "false")
            b.setIcon(svg_icon(e["icon"], "#4ADE80" if active else "#8B95A6", 15))
            b.style().unpolish(b)
            b.style().polish(b)
        if callable(self._on_page_changed):
            self._on_page_changed(idx)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._nav.setFixedWidth(182 if self.width() < 960 else 226)

    def currentIndex(self) -> int:
        return self._stack.currentIndex()

    def widget(self, idx: int):
        return self._stack.widget(idx)


class SettingsModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._sub_data: dict = {}
        self._bill_checks: dict[str, QCheckBox] = {}
        self._feat_checks: dict[str, QCheckBox] = {}
        self._store_raw: dict = {}
        self._loading_store_profile = False
        self._detected_printers: list[str] = []

        # Per-section top header metadata: (title, subtitle, save_label_or_None, save_callback_or_None)
        self._section_meta: dict[int, tuple[str, str, str | None, object]] = {
            0: ("Store Profile", "Shop name, business type, GSTIN, UPI ID, contact & regional currency", "Save Store Profile", self._save_store),
            1: ("Features & POS", "Checkout rules, Customer UPI QR display & store modules", "Save Features && POS", self._save_features_and_qr),
            2: ("Bills & Receipts", "Logo, thermal template, round-off rules & live paper preview", "Save Receipt Settings", self._save_receipt_settings),
            3: ("Printers & Scanner", "Driver & driverless USB/LAN/BT bill printers, barcode labelers & office document printers", "Save Printer Settings", self._save_local),
            4: ("WhatsApp Alerts", "Automatic digital bills & monthly Pay Later payment reminders", "Save WhatsApp Settings", self._save_whatsapp),
            5: ("Backup & System", "Daily automatic cloud backups, local offline database & server URL", "Save Server Settings", self._save_local),
            6: ("Account & Security", "Your login profile, account password & manager override PIN", None, None),
            7: ("Plan & Billing", "Active subscription status, website billing portal & past invoices", None, None),
        }

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Clean Context-Aware Top Bar (ONE smart Save button per section!) ──
        top_bar = QFrame()
        top_bar.setObjectName("SettingsTopBar")
        top_bar.setStyleSheet("QFrame#SettingsTopBar { background: #0B1220; border-bottom: 1px solid #24344F; }")
        tb_l = QHBoxLayout(top_bar)
        tb_l.setContentsMargins(20, 12, 20, 12)
        tb_l.setSpacing(12)

        title_v = QVBoxLayout()
        title_v.setSpacing(2)
        self._hdr_title = QLabel("Store Profile")
        self._hdr_title.setStyleSheet("font-size: 16px; font-weight: 700; color: #F8FAFC; background: transparent;")
        self._hdr_sub = QLabel("Shop name, business type, GSTIN, UPI ID, contact & regional currency")
        self._hdr_sub.setStyleSheet("font-size: 11.5px; color: #8B95A6; background: transparent;")
        title_v.addWidget(self._hdr_title)
        title_v.addWidget(self._hdr_sub)
        tb_l.addLayout(title_v, 1)

        self._save_btn = make_btn("Save Store Profile", "PrimaryBtn", self._on_context_save)
        self._save_btn.setFixedHeight(34)
        tb_l.addWidget(self._save_btn)

        refresh_btn = make_btn("Refresh", "", self.on_show, icon_name="refresh")
        refresh_btn.setFixedHeight(34)
        tb_l.addWidget(refresh_btn)
        root.addWidget(top_bar)

        self.tabs = _GroupedSettingsNav(on_page_changed=self._on_section_changed)
        root.addWidget(self.tabs, 1)

        # Hidden legacy terminal name input (managed via Multi-POS Counter Manager in taskbar)
        self.terminal_in = QLineEdit("Counter 1")
        self.terminal_in.setVisible(False)

        # Build all 8 clean sections
        store_page = self._build_store_profile_page()
        features_page = self._build_features_pos_page()
        receipts_page = self._build_receipts_page()
        printers_page = self._build_printers_page()
        whatsapp_page = self._build_whatsapp_page()
        backup_page = self._build_backup_system_page()
        account_page = self._build_account_page()
        billing_page = self._build_billing_page()

        self.tabs.add_group("STORE")
        self.tabs.add_section(
            "store", "Store Profile", "home", store_page,
            "name brand gstin upi address phone email hours country currency dial code language business type",
        )
        self.tabs.add_section(
            "features", "Features && POS", "grid", features_page,
            "modules loose weight scale bin rack expiry category brand pay later credit cheque loyalty qr display customer display mobile required",
        )
        self.tabs.add_section(
            "receipts", "Bills && Receipts", "receipt", receipts_page,
            "logo template invoice prefix round off paise footer return policy thermal preview print",
        )

        self.tabs.add_group("DEVICES & ALERTS")
        self.tabs.add_section(
            "printers", "Printers && Scanner", "printer", printers_page,
            "bill thermal 58mm 80mm cash drawer beep auto print sticker label tspl zpl epl2 cpcl star raster driverless usb lan wifi bluetooth serial com document office xerox hp canon epson brother a4 a5 letter statement invoice mobile qr scanner customer display monitor screen fullscreen pole vfd cd5220 touch touchscreen keyboard numpad",
        )
        self.tabs.add_section(
            "whatsapp", "WhatsApp Alerts", "bell", whatsapp_page,
            "whatsapp meta api token digital bill pay later monthly reminder schedule",
        )

        self.tabs.add_group("SYSTEM & ACCOUNT")
        self.tabs.add_section(
            "backup", "Backup && System", "inbox", backup_page,
            "cloud daily backup download sqlite offline database server url address",
        )
        self.tabs.add_section(
            "account", "Account && Security", "shield", account_page,
            "password manager override pin profile login user",
        )
        self.tabs.add_section(
            "billing", "Plan && Billing", "card", billing_page,
            "subscription trial renew razorpay stripe invoice portal website",
        )
        self.tabs.finish_nav()

        # Wire live thermal receipt preview updates now that both Store Profile & Receipts inputs exist
        self.bill_tpl_cb.currentIndexChanged.connect(lambda _: self._update_receipt_preview())
        self.round_off_cb.toggled.connect(lambda _: self._update_receipt_preview())
        for inp in (self.st_name, self.st_brand, self.st_addr, self.st_phone, self.st_gst, self.st_code, self.st_prefix, self.st_footer):
            inp.textChanged.connect(self._update_receipt_preview)
        self.st_policy.textChanged.connect(self._update_receipt_preview)
        for cb in self._bill_checks.values():
            cb.toggled.connect(lambda _: self._update_receipt_preview())
        self._update_receipt_preview()

        # Unsaved-changes (_dirty) tracker across Store/Receipts/Compliance edits
        self._dirty = False
        self._last_section_idx = 0
        for _w in (
            self.st_name, self.st_brand, self.st_code, self.st_gst, self.st_upi,
            self.st_phone, self.st_email, self.st_web, self.st_addr, self.st_prefix,
            self.st_footer, self.st_fssai, self.st_drug_lic,
        ):
            _w.textChanged.connect(self._mark_dirty)
        self.st_policy.textChanged.connect(self._mark_dirty)
        self.fy_start_cb.currentIndexChanged.connect(lambda _: (self._update_invoice_series_preview(), self._mark_dirty()))
        self.st_prefix.textChanged.connect(lambda _: self._update_invoice_series_preview())
        self.st_code.textChanged.connect(lambda _: self._update_invoice_series_preview())
        self._update_invoice_series_preview()

        self._on_section_changed(0)

    def _mark_dirty(self):
        if getattr(self, "_loading_store_profile", False):
            return
        if not self._dirty:
            self._dirty = True
            txt = self._save_btn.text()
            if txt and not txt.endswith(" •"):
                self._save_btn.setText(txt + " •")

    def _clear_dirty(self):
        self._dirty = False
        txt = self._save_btn.text()
        if txt.endswith(" •"):
            self._save_btn.setText(txt[:-2])

    def _update_invoice_series_preview(self):
        if not hasattr(self, "fy_preview_lbl"):
            return
        from datetime import date as _d
        today = _d.today()
        fy_m = int(self.fy_start_cb.currentData() or 4)
        pref = (self.st_prefix.text().strip() or self.st_code.text().strip() or "STR").upper()[:6]
        if fy_m == 4:
            yr1 = today.year if today.month >= 4 else today.year - 1
            fy_tag = f"{str(yr1)[-2:]}{str(yr1 + 1)[-2:]}"
        else:
            fy_tag = str(today.year)
        self.fy_preview_lbl.setText(f"Next Invoice Series Preview:  {pref}-{fy_tag}-000001")

    # ── Navigation Helpers (Supports Named Keys & Legacy Indices Cleanly) ────
    def open_section(self, key: str):
        idx = SECTION_INDEX.get(str(key or "").lower().strip(), 0)
        self.tabs.setCurrentIndex(idx)
        if idx == SECTION_INDEX["billing"]:
            self._load_subscription()

    def open_billing_tab(self):
        self.open_section("billing")

    def _on_section_changed(self, idx: int):
        prev = getattr(self, "_last_section_idx", idx)
        if getattr(self, "_dirty", False) and prev != idx and not getattr(self, "_loading_store_profile", False):
            from ..widgets.common import confirm
            if not confirm(self, "Unsaved Changes", "You have unsaved changes on this settings page. Discard them and switch section?"):
                self.tabs.blockSignals(True)
                self.tabs.setCurrentIndex(prev)
                self.tabs.blockSignals(False)
                return
            self._dirty = False
        self._last_section_idx = idx
        title, sub, save_lbl, _cb = self._section_meta.get(idx, ("Settings", "", None, None))
        self._hdr_title.setText(title)
        self._hdr_sub.setText(sub)
        if save_lbl:
            self._save_btn.setText(save_lbl)
            self._save_btn.show()
        else:
            self._save_btn.hide()

    def _on_context_save(self):
        idx = self.tabs.currentIndex()
        meta = self._section_meta.get(idx)
        if meta and callable(meta[3]):
            meta[3]()

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 0: STORE PROFILE (Clean Identity, Tax, Contact & Regional Setup)
    # ══════════════════════════════════════════════════════════════════════════
    def _build_store_profile_page(self) -> QWidget:
        sc = _SettingsScroll()
        lay = sc.body_layout

        # Card 1: Shop Identity & Payments
        c1, b1 = _make_card(
            "Shop Identity & Payments",
            "Printed on customer bills, digital invoices, and Dynamic UPI QR codes.",
        )
        g1 = QGridLayout()
        g1.setHorizontalSpacing(14)
        g1.setVerticalSpacing(12)

        self.st_name = QLineEdit()
        self.st_name.setPlaceholderText("e.g. Sharma Super Mart")
        self.st_brand = QLineEdit()
        self.st_brand.setPlaceholderText("Brand name shown on top of receipts")
        self.st_code = QLineEdit()
        self.st_code.setPlaceholderText("e.g. SSM1")
        self.st_profile_cb = QComboBox()
        for code, lbl in BUSINESS_PROFILES:
            self.st_profile_cb.addItem(lbl, code)
        self.st_gst = QLineEdit()
        self.st_gst.setPlaceholderText("Optional — leave blank if not GST registered")
        self.st_upi = QLineEdit()
        self.st_upi.setPlaceholderText("e.g. yourshop@okicici (used for Dynamic UPI QR)")

        g1.addWidget(_make_field("Store Name *", self.st_name), 0, 0)
        g1.addWidget(_make_field("Receipt Brand Name", self.st_brand), 0, 1)
        g1.addWidget(_make_field("Store Business Type", self.st_profile_cb), 1, 0)
        g1.addWidget(_make_field("Store Short Code", self.st_code), 1, 1)
        g1.addWidget(_make_field("GSTIN (Optional)", self.st_gst), 2, 0)
        g1.addWidget(_make_field("Store UPI ID (for POS QR)", self.st_upi), 2, 1)
        g1.setColumnStretch(0, 1)
        g1.setColumnStretch(1, 1)
        b1.addLayout(g1)
        lay.addWidget(c1)

        # Card 2: Contact, Address & Hours
        c2, b2 = _make_card(
            "Contact Details & Store Hours",
            "Customer helpline and address shown on receipts and PDFs.",
        )
        g2 = QGridLayout()
        g2.setHorizontalSpacing(14)
        g2.setVerticalSpacing(12)

        self.st_phone = QLineEdit()
        self.st_phone.setPlaceholderText("Support helpline phone number")
        self.st_email = QLineEdit()
        self.st_email.setPlaceholderText("support@yourstore.com")
        self.st_web = QLineEdit()
        self.st_web.setPlaceholderText("https://yourstore.com")
        hrs_row = QHBoxLayout()
        hrs_row.setSpacing(8)
        self.st_open = QLineEdit()
        self.st_open.setPlaceholderText("09:00")
        self.st_close = QLineEdit()
        self.st_close.setPlaceholderText("22:00")
        hrs_row.addWidget(self.st_open, 1)
        to_lbl = QLabel("to")
        to_lbl.setStyleSheet("color: #64748B; background: transparent;")
        hrs_row.addWidget(to_lbl)
        hrs_row.addWidget(self.st_close, 1)
        self.st_addr = QLineEdit()
        self.st_addr.setPlaceholderText("Full shop street address & city")

        g2.addWidget(_make_field("Support Phone", self.st_phone), 0, 0)
        g2.addWidget(_make_field("Support Email", self.st_email), 0, 1)
        g2.addWidget(_make_field("Website URL", self.st_web), 1, 0)
        g2.addWidget(_make_field("Operating Hours", hrs_row), 1, 1)
        g2.addWidget(_make_field("Shop Address *", self.st_addr), 2, 0, 1, 2)
        g2.setColumnStretch(0, 1)
        g2.setColumnStretch(1, 1)
        b2.addLayout(g2)
        lay.addWidget(c2)

        # Card 3: Country, Phone Code, Currency & Language
        c3, b3 = _make_card(
            "Country, Currency & Regional Format",
            "Sets default phone dial code, currency symbol, and billing formats across your store.",
        )
        g3 = QGridLayout()
        g3.setHorizontalSpacing(14)
        g3.setVerticalSpacing(12)

        self.st_country_cb = QComboBox()
        for iso, lbl, _dial, _sym, _cur, _md in COUNTRY_PRESETS:
            self.st_country_cb.addItem(lbl, iso)
        self.st_country_cb.currentIndexChanged.connect(self._on_country_changed)

        self.st_dial_in = QLineEdit("+91")
        self.st_dial_in.setPlaceholderText("+91 / +971 / +1")
        self.st_phone_min_spin = QSpinBox()
        self.st_phone_min_spin.setRange(7, 12)
        self.st_phone_min_spin.setValue(10)
        self.st_phone_min_spin.setSuffix(" digits")
        dial_row = QHBoxLayout()
        dial_row.setSpacing(8)
        dial_row.addWidget(self.st_dial_in, 1)
        dial_row.addWidget(self.st_phone_min_spin, 1)

        self.st_curr_sym_in = QLineEdit("₹")
        self.st_curr_sym_in.setPlaceholderText("₹ / $ / £ / AED ")
        self.st_lang_cb = QComboBox()
        for lcode, llbl in LANGUAGE_OPTIONS:
            self.st_lang_cb.addItem(llbl, lcode)
        self.st_lang_cb.setToolTip("English is currently the default language; more languages coming soon.")
        curr_row = QHBoxLayout()
        curr_row.setSpacing(8)
        curr_row.addWidget(self.st_curr_sym_in, 1)
        curr_row.addWidget(self.st_lang_cb, 2)

        g3.addWidget(_make_field("Country / Region", self.st_country_cb), 0, 0)
        g3.addWidget(_make_field("Default Phone Dial Code & Min Digits", dial_row), 0, 1)
        g3.addWidget(_make_field("Currency Symbol & App Language", curr_row), 1, 0, 1, 2)
        g3.setColumnStretch(0, 1)
        g3.setColumnStretch(1, 1)
        b3.addLayout(g3)
        lay.addWidget(c3)

        # Card 4: Licenses, Timezone & Counter Security Policies (Zero-DB-Migration JSONField)
        c4, b4 = _make_card(
            "Statutory Licenses, Timezone & Counter Security",
            "Optional FSSAI / Drug License numbers printed on bills, plus shift & idle-lock counter rules.",
        )
        g4 = QGridLayout()
        g4.setHorizontalSpacing(14)
        g4.setVerticalSpacing(12)
        self.st_fssai = QLineEdit()
        self.st_fssai.setPlaceholderText("14-digit FSSAI License (Grocery / Bakery / Cafe)")
        self.st_drug_lic = QLineEdit()
        self.st_drug_lic.setPlaceholderText("Drug License 20B / 21B (Pharmacy)")
        self.st_tz_cb = QComboBox()
        for tz in ("Asia/Kolkata", "Asia/Dubai", "Asia/Singapore", "Europe/London", "America/New_York", "UTC"):
            self.st_tz_cb.addItem(tz, tz)
        self.st_idle_lock_spin = QSpinBox()
        self.st_idle_lock_spin.setRange(0, 120)
        self.st_idle_lock_spin.setValue(0)
        self.st_idle_lock_spin.setSuffix(" min (0 = Off)")
        self.st_req_shift_cb = QCheckBox("Require Cashier to Open Cash Shift Before Billing")
        self.st_req_shift_cb.setStyleSheet("font-weight: 600;")

        g4.addWidget(_make_field("FSSAI License No.", self.st_fssai), 0, 0)
        g4.addWidget(_make_field("Drug License No. (20B/21B)", self.st_drug_lic), 0, 1)
        g4.addWidget(_make_field("Store Timezone", self.st_tz_cb), 1, 0)
        g4.addWidget(_make_field("Idle Auto-Lock Timeout", self.st_idle_lock_spin), 1, 1)
        g4.addWidget(self.st_req_shift_cb, 2, 0, 1, 2)
        g4.setColumnStretch(0, 1)
        g4.setColumnStretch(1, 1)
        b4.addLayout(g4)
        lay.addWidget(c4)

        lay.addStretch(1)
        return sc

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 1: FEATURES & POS (Grouped Modules, Checkout Rules & QR Display)
    # ══════════════════════════════════════════════════════════════════════════
    def _build_features_pos_page(self) -> QWidget:
        sc = _SettingsScroll()
        lay = sc.body_layout

        # Top Store-Type Preset Bar
        preset_bar = QFrame()
        preset_bar.setObjectName("PresetStrip")
        preset_bar.setStyleSheet(
            "QFrame#PresetStrip { background: #10241A; border: 1px solid #1E4D31; border-radius: 10px; }"
        )
        pl = QHBoxLayout(preset_bar)
        pl.setContentsMargins(16, 10, 14, 10)
        pl.setSpacing(12)
        self.feat_preset_note = QLabel(
            "Features automatically match your Store Business Type. Turn any toggle ON or OFF below."
        )
        self.feat_preset_note.setWordWrap(True)
        self.feat_preset_note.setStyleSheet("font-size: 12px; font-weight: 600; color: #86EFAC; background: transparent;")
        pl.addWidget(self.feat_preset_note, 1)
        pl.addWidget(make_btn("Reset to Store Defaults", "", self._apply_business_preset))
        lay.addWidget(preset_bar)

        def _add_feature_grid(body_lay: QVBoxLayout, keys: tuple[str, ...]):
            grid = QGridLayout()
            grid.setHorizontalSpacing(22)
            grid.setVerticalSpacing(10)
            for idx, fkey in enumerate(keys):
                if fkey not in _FEAT_MAP:
                    continue
                flabel, fdesc = _FEAT_MAP[fkey]
                row_w, cb = _make_toggle_row(flabel, fdesc)
                self._feat_checks[fkey] = cb
                grid.addWidget(row_w, idx // 2, idx % 2)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            body_lay.addLayout(grid)

        # Card 1: Counter & Checkout Rules
        c_chk, b_chk = _make_card(
            "Counter & Checkout Rules",
            "Control mandatory customer info, payment modes, and loyalty rewards during POS billing.",
        )
        _add_feature_grid(b_chk, _CHECKOUT_FEAT_KEYS)
        lay.addWidget(c_chk)

        # Card 2: Customer UPI QR Display (moved here from Printers where it belongs!)
        open_disp_btn = make_btn("Open Customer Display", "", self._open_customer_display)
        c_qr, b_qr = _make_card(
            "Customer UPI QR Display",
            "Choose where the Dynamic UPI QR code appears so customers can scan exact bill amounts.",
            right_widget=open_disp_btn,
        )
        qr_grid = QGridLayout()
        qr_grid.setHorizontalSpacing(22)
        qr_grid.setVerticalSpacing(8)
        r1, self.qr_pos_popup_cb = _make_toggle_row("Show UPI QR popup on POS screen", "Displays a scannable QR card right on the billing counter screen")
        r2, self.qr_store_app_cb = _make_toggle_row("Push live bill & QR to paired Store App", "Shows live cart & UPI QR on a customer-facing counter phone/tablet")
        r3, self.qr_cust_win_cb = _make_toggle_row("Auto-open 2nd-screen Customer Display", "Opens dedicated second-monitor display automatically when POS launches")
        r4, self.qr_split_auto_cb = _make_toggle_row("Auto-show QR on Split UPI bills", "Pops up Dynamic QR automatically whenever Split payment includes UPI")
        qr_grid.addWidget(r1, 0, 0)
        qr_grid.addWidget(r2, 0, 1)
        qr_grid.addWidget(r3, 1, 0)
        qr_grid.addWidget(r4, 1, 1)
        qr_grid.setColumnStretch(0, 1)
        qr_grid.setColumnStretch(1, 1)
        b_qr.addLayout(qr_grid)
        lay.addWidget(c_qr)

        # Card 3: Inventory & Catalog Modules
        c_mod, b_mod = _make_card(
            "Inventory & Catalog Modules",
            "Enable only the inventory tools your shop uses — turning OFF unused modules keeps every screen cleaner.",
        )
        _add_feature_grid(b_mod, _CORE_MODULE_FEAT_KEYS)
        b_mod.addWidget(_hairline())

        self.st_wt_prefix_in = QLineEdit("20")
        self.st_wt_prefix_in.setMaxLength(2)
        self.st_wt_prefix_in.setFixedWidth(72)
        self.st_wt_prefix_in.setPlaceholderText("20")
        self.st_wt_prefix_in.setToolTip("2-digit prefix printed by your weighing scale (default: 20)")
        self.st_wt_prefix_in.setEnabled(False)
        pfx_row = QHBoxLayout()
        pfx_row.setSpacing(10)
        pfx_lbl = QLabel("Weighing Scale Barcode Prefix (2 digits):")
        pfx_lbl.setStyleSheet("font-size: 12px; color: #94A3B8; font-weight: 600; background: transparent;")
        pfx_row.addWidget(pfx_lbl)
        pfx_row.addWidget(self.st_wt_prefix_in)
        pfx_row.addStretch()
        b_mod.addLayout(pfx_row)
        lay.addWidget(c_mod)

        # Card 4: Other Store-Type Tools (Collapsible so Grocery shops don't see Apparel/Pharmacy clutter!)
        self._vert_toggle_btn = make_btn("▸ Show Apparel / Pharmacy / Electronics Tools", "", self._toggle_other_verticals)
        self._vert_toggle_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #94A3B8; font-size: 12px; "
            "font-weight: 600; text-align: left; padding: 4px 2px; }"
            "QPushButton:hover { color: #F8FAFC; }"
        )
        lay.addWidget(self._vert_toggle_btn)

        self._other_vert_card, b_vert = _make_card(
            "Specialized Store-Type Tools",
            "Apparel hang-tags, Pharmacy Rx notes, and Electronics serial/IMEI modes (auto-enabled by Store Type).",
        )
        _add_feature_grid(b_vert, _OTHER_VERTICAL_FEAT_KEYS)
        self._other_vert_card.hide()
        lay.addWidget(self._other_vert_card)

        # Legacy aliases + signal wiring
        self.st_bins_cb = self._feat_checks["bin_tracking"]
        self.st_loose_cb = self._feat_checks["loose_items"]
        self._feat_checks["weighing_scale_prefix"].toggled.connect(self.st_wt_prefix_in.setEnabled)
        self.st_loose_cb.toggled.connect(
            lambda on: self._feat_checks["weighing_scale_prefix"].setChecked(False) if not on else None
        )
        self.st_profile_cb.currentIndexChanged.connect(self._on_business_profile_changed)

        lay.addStretch(1)
        return sc

    def _toggle_other_verticals(self):
        vis = not self._other_vert_card.isVisible()
        self._other_vert_card.setVisible(vis)
        self._vert_toggle_btn.setText(
            "▾ Hide Apparel / Pharmacy / Electronics Tools"
            if vis
            else "▸ Show Apparel / Pharmacy / Electronics Tools"
        )

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 2: BILLS & RECEIPTS (Clean Left Controls + Live Thermal Paper Preview)
    # ══════════════════════════════════════════════════════════════════════════
    def _build_receipts_page(self) -> QWidget:
        rc_tab = QWidget()
        rc_outer = QHBoxLayout(rc_tab)
        rc_outer.setContentsMargins(0, 0, 0, 0)
        rc_outer.setSpacing(0)

        rc_sc = _SettingsScroll()
        rc_lay = rc_sc.body_layout

        # Card 1: Branding, Template & Round-Off
        c_tpl, b_tpl = _make_card(
            "Invoice Numbering, Logo & Layout",
            "Customize how printed 58mm/80mm receipts and digital bills look.",
        )
        g_rc = QGridLayout()
        g_rc.setHorizontalSpacing(14)
        g_rc.setVerticalSpacing(12)

        self.st_prefix = QLineEdit()
        self.st_prefix.setPlaceholderText("Auto from store name (e.g. BRS)")
        self.bill_tpl_cb = QComboBox()
        for code, lbl in BILL_TEMPLATES:
            self.bill_tpl_cb.addItem(lbl, code)

        g_rc.addWidget(_make_field("Invoice Prefix", self.st_prefix), 0, 0)
        g_rc.addWidget(_make_field("Thermal Receipt Template", self.bill_tpl_cb), 0, 1)

        # Indian Financial Year Invoice Series selector + live preview
        self.fy_start_cb = QComboBox()
        self.fy_start_cb.addItem("April — Indian Financial Year (FY 26-27)", 4)
        self.fy_start_cb.addItem("January — Calendar Year (2026)", 1)
        self.fy_preview_lbl = QLabel("Next Invoice Series Preview: STR-2627-000001")
        self.fy_preview_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #38BDF8; padding: 6px 10px; background: #102033; border: 1px solid #1E3A5F; border-radius: 6px;")
        g_rc.addWidget(_make_field("Financial Year Series Reset", self.fy_start_cb), 5, 0)
        g_rc.addWidget(_make_field("FY Series Preview", self.fy_preview_lbl), 5, 1)

        # Logo picker row
        logo_row = QHBoxLayout()
        logo_row.setSpacing(10)
        self.logo_preview = QLabel("No logo")
        self.logo_preview.setFixedSize(92, 42)
        self.logo_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.logo_preview.setStyleSheet(
            "background: #FFFFFF; color: #64748B; border: 1px dashed #64748B; border-radius: 6px; font-size: 10px;"
        )
        self.logo_path_lbl = QLabel("Optional PNG / JPG (auto B&W on thermal)")
        self.logo_path_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8; background: transparent;")
        logo_row.addWidget(self.logo_preview)
        logo_row.addWidget(self.logo_path_lbl, 1)
        logo_row.addWidget(make_btn("Choose Logo…", "", self._pick_logo))
        logo_row.addWidget(make_btn("Remove", "", self._clear_logo))
        self._refresh_logo_preview(load_config().get("receipt_logo_path") or "")
        g_rc.addWidget(_make_field("Top Store Logo", logo_row), 1, 0, 1, 2)

        # Round-off rule
        ro_row = QHBoxLayout()
        ro_row.setSpacing(10)
        self.round_off_cb = QCheckBox("Round cash bills to whole ₹")
        self.round_off_cb.setChecked(True)
        self.round_off_cb.setStyleSheet("font-weight: 600;")
        self.round_mode_cb = QComboBox()
        self.round_mode_cb.addItem("Nearest ₹1 (₹19.50 → ₹20)", "NEAREST")
        self.round_mode_cb.addItem("Always Down (₹19.85 → ₹19)", "FLOOR")
        self.round_mode_cb.addItem("Always Up (₹19.15 → ₹20)", "CEIL")
        self.round_off_cb.toggled.connect(self.round_mode_cb.setEnabled)
        ro_row.addWidget(self.round_off_cb)
        ro_row.addWidget(self.round_mode_cb, 1)
        g_rc.addWidget(_make_field("Cash Coin Round-Off", ro_row), 2, 0, 1, 2)

        self.st_footer = QLineEdit()
        self.st_footer.setPlaceholderText("Thank you for shopping with us!")
        self.st_policy = QPlainTextEdit()
        self.st_policy.setFixedHeight(64)
        self.st_policy.setPlaceholderText("e.g. 7-day exchange on sealed goods with original receipt.")
        g_rc.addWidget(_make_field("Receipt Footer Message", self.st_footer), 3, 0, 1, 2)
        g_rc.addWidget(_make_field("Return / Exchange Policy Text", self.st_policy), 4, 0, 1, 2)
        g_rc.setColumnStretch(0, 1)
        g_rc.setColumnStretch(1, 1)
        b_tpl.addLayout(g_rc)
        rc_lay.addWidget(c_tpl)

        # Card 2: Receipt Field Visibility
        c_vis, b_vis = _make_card(
            "What Appears on Printed Bills",
            "Toggle fields ON or OFF — see changes live in the white thermal preview on the right.",
        )
        vg = QGridLayout()
        vg.setHorizontalSpacing(22)
        vg.setVerticalSpacing(8)
        for idx, (key, lbl) in enumerate(BILL_CONFIG_FLAGS):
            cb = QCheckBox(lbl)
            cb.setChecked(True)
            cb.setStyleSheet("font-size: 12.2px; font-weight: 500;")
            self._bill_checks[key] = cb
            vg.addWidget(cb, idx // 2, idx % 2)
        vg.setColumnStretch(0, 1)
        vg.setColumnStretch(1, 1)
        b_vis.addLayout(vg)
        rc_lay.addWidget(c_vis)

        rc_lay.addStretch(1)
        rc_outer.addWidget(rc_sc, 1)

        rc_div = QFrame()
        rc_div.setObjectName("HairlineV")
        rc_outer.addWidget(rc_div)

        # Right Column: Live Thermal Paper Preview
        pv_scroll = QScrollArea()
        pv_scroll.setWidgetResizable(True)
        pv_scroll.setFrameShape(QFrame.Shape.NoFrame)
        pv_scroll.setFixedWidth(346)
        enable_smooth_scroll(pv_scroll, duration_ms=130)
        pv_host = QFrame()
        pv_host.setObjectName("FlatPaneAlt")
        pv_lay = QVBoxLayout(pv_host)
        pv_lay.setContentsMargins(14, 14, 14, 16)
        pv_lay.setSpacing(10)
        pv_hdr = QLabel("Live Thermal Bill Preview")
        pv_hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pv_hdr.setStyleSheet("font-size: 13px; font-weight: 700; color: #F1F5F9; background: transparent;")
        pv_sub = QLabel("Updates instantly as you change template, logo or toggles")
        pv_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pv_sub.setWordWrap(True)
        pv_sub.setStyleSheet("font-size: 10.5px; color: #94A3B8; background: transparent;")
        pv_lay.addWidget(pv_hdr)
        pv_lay.addWidget(pv_sub)
        self.rc_preview = ThermalReceiptPreview()
        pv_lay.addWidget(self.rc_preview, 0, Qt.AlignmentFlag.AlignHCenter)
        pv_lay.addWidget(make_btn("Test Print This Template", "SuccessBtn", self._test_receipt_template, icon_name="printer"))
        pv_lay.addStretch()
        pv_scroll.setWidget(pv_host)
        rc_outer.addWidget(pv_scroll)
        return rc_tab

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 3: PRINTERS & SCANNER (Pure Hardware — Zero Server/Backup Clutter!)
    # ══════════════════════════════════════════════════════════════════════════
    def _build_printers_page(self) -> QWidget:
        sc = _SettingsScroll()
        lay = sc.body_layout

        def _status_pill() -> QLabel:
            lbl = QLabel("Not checked")
            lbl.setStyleSheet(
                "background: #17253D; color: #94A3B8; border: 1px solid #2A3F63; "
                "border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 600;"
            )
            return lbl

        # Top printer detection strip
        pr_bar = QHBoxLayout()
        pr_bar.setSpacing(8)
        self.pr_count_lbl = QLabel("Checking OS drivers, Direct USB (driverless), Bluetooth/Serial & Office printers…")
        self.pr_count_lbl.setWordWrap(True)
        self.pr_count_lbl.setStyleSheet("font-size: 12px; color: #94A3B8; font-weight: 600;")
        pr_bar.addWidget(self.pr_count_lbl, 1)
        self.lan_scan_btn = make_btn("Scan LAN Printers", "", self._scan_lan_printers, icon_name="search")
        pr_bar.addWidget(self.lan_scan_btn)
        pr_bar.addWidget(make_btn("Refresh", "", lambda: self._load_printers(force=True), icon_name="refresh"))
        lay.addLayout(pr_bar)

        # Card 1: Customer Bill / Thermal Printer
        self.rcp_status_lbl = _status_pill()
        c_rcp, b_rcp = _make_card(
            "Customer Bill Printer (58mm / 80mm Thermal)",
            "Works with OS drivers OR driverless Direct USB, Network LAN (tcp://IP:9100), and Bluetooth/Serial COM.",
            right_widget=self.rcp_status_lbl,
        )
        g_rcp = QGridLayout()
        g_rcp.setHorizontalSpacing(14)
        g_rcp.setVerticalSpacing(10)
        self.printer_cb = QComboBox()
        self.printer_cb.setEditable(True)
        self.printer_cb.setPlaceholderText("Select driver/Direct USB printer or type tcp://192.168.1.50:9100 or serial://COM4")
        self.paper_cb = QComboBox()
        self.paper_cb.addItems(["58mm", "80mm"])
        self.receipt_proto_cb = QComboBox()
        self.receipt_proto_cb.addItem("Auto-detect (Recommended)", "auto")
        self.receipt_proto_cb.addItem("Universal ESC/POS (Epson / TVS / Xprinter / ATPOS / Rugtek)", "escpos")
        self.receipt_proto_cb.addItem("Star Micronics (StarPRNT / TSP100 / TSP143)", "star")
        self.receipt_proto_cb.addItem("Universal Image / Raster Mode (Fixes ₹ / generic printers)", "raster")
        g_rcp.addWidget(_make_field("Bill Printer", self.printer_cb), 0, 0, 1, 2)
        g_rcp.addWidget(_make_field("Paper Roll Size", self.paper_cb), 1, 0)
        g_rcp.addWidget(_make_field("Printer Mode", self.receipt_proto_cb), 1, 1)
        g_rcp.setColumnStretch(0, 1)
        g_rcp.setColumnStretch(1, 2)
        b_rcp.addLayout(g_rcp)

        t_row = QHBoxLayout()
        t_row.setSpacing(24)
        self.auto_print_cb = QCheckBox("Print customer bill automatically after every sale")
        self.sound_cb = QCheckBox("Play a beep sound when a barcode is scanned")
        t_row.addWidget(self.auto_print_cb)
        t_row.addWidget(self.sound_cb)
        t_row.addStretch()
        b_rcp.addLayout(t_row)

        rcp_btns = QHBoxLayout()
        rcp_btns.setSpacing(8)
        rcp_btns.addWidget(make_btn("Print Test Bill", "", self._test_receipt, icon_name="printer"))
        rcp_btns.addWidget(make_btn("Test Cash Drawer", "", self._test_drawer, icon_name="cash"))
        rcp_btns.addStretch()
        b_rcp.addLayout(rcp_btns)
        lay.addWidget(c_rcp)

        # Card 2: Mobile Barcode Scanner
        pair_btn = make_btn("Connect Phone Scanner (QR)", "PrimaryBtn", lambda: MobilePairingDialog(self).exec())
        c_mob, b_mob = _make_card(
            "Mobile Barcode Scanner (FinovaPOS Store App)",
            "Turn any employee Android phone into a live wireless barcode gun — USB/Bluetooth guns work automatically.",
            right_widget=pair_btn,
        )
        self.pair_badge = QLabel(
            "Open FinovaPOS Store App on your phone and scan the QR code to pair it with this counter."
        )
        self.pair_badge.setWordWrap(True)
        self.pair_badge.setStyleSheet("font-size: 12px; color: #CBD5E1; background: transparent;")
        b_mob.addWidget(self.pair_badge)
        lay.addWidget(c_mob)

        # Card 3: Sticker / Label Printer
        self.lbl_status_lbl = _status_pill()
        c_lbl, b_lbl = _make_card(
            "Barcode Sticker & Garment Hang-Tag Printer",
            "Supports TSPL, ZPL II, EPL2, CPCL & ESC/POS via OS drivers or driverless USB/LAN/Bluetooth (blank = Bill Printer).",
            right_widget=self.lbl_status_lbl,
        )
        g_lbl = QGridLayout()
        g_lbl.setHorizontalSpacing(14)
        g_lbl.setVerticalSpacing(10)
        self.label_printer_cb = QComboBox()
        self.label_printer_cb.setEditable(True)
        self.label_printer_cb.setPlaceholderText("Blank = use Bill Printer")
        self.label_proto_cb = QComboBox()
        self.label_proto_cb.addItem("Auto-detect (Recommended)", "auto")
        self.label_proto_cb.addItem("TSC / TVS / Xprinter / Godex / Argox (TSPL)", "tspl")
        self.label_proto_cb.addItem("Zebra Label Printer (ZPL II)", "zpl")
        self.label_proto_cb.addItem("Zebra Legacy / Eltron LP2844 (EPL2)", "epl2")
        self.label_proto_cb.addItem("Portable Bluetooth Labeler (CPCL)", "cpcl")
        self.label_proto_cb.addItem("Normal Receipt Printer (ESC/POS)", "escpos")
        g_lbl.addWidget(_make_field("Sticker Printer", self.label_printer_cb), 0, 0)
        g_lbl.addWidget(_make_field("Printer Language", self.label_proto_cb), 0, 1)
        g_lbl.setColumnStretch(0, 1)
        g_lbl.setColumnStretch(1, 1)
        b_lbl.addLayout(g_lbl)
        lbl_btns = QHBoxLayout()
        lbl_btns.addWidget(make_btn("Print Test Sticker", "", self._test_label, icon_name="barcode"))
        lbl_btns.addStretch()
        b_lbl.addLayout(lbl_btns)
        lay.addWidget(c_lbl)

        # Card 4: Document & Office Printer (Xerox, HP, Canon, Epson, Brother — Invoices, Statements & Sticker Sheets)
        self.a4_status_lbl = _status_pill()
        c_a4, b_a4 = _make_card(
            "Document & Office Printer (Invoices, Statements & Sticker Sheets)",
            "Any Xerox, HP, Canon, Epson, Brother, or Ricoh laser/inkjet printer for formal tax invoices, customer statements, POs & sticker sheets.",
            right_widget=self.a4_status_lbl,
        )
        g_doc = QGridLayout()
        g_doc.setHorizontalSpacing(14)
        g_doc.setVerticalSpacing(10)
        self.a4_printer_cb = QComboBox()
        self.a4_printer_cb.setEditable(True)
        self.a4_printer_cb.setPlaceholderText("Select office / Xerox printer (optional — PDF always available)")
        self.doc_paper_cb = QComboBox()
        self.doc_paper_cb.addItems(["A4", "A5", "Letter", "Legal"])
        g_doc.addWidget(_make_field("Document Printer", self.a4_printer_cb), 0, 0)
        g_doc.addWidget(_make_field("Default Paper Size", self.doc_paper_cb), 0, 1)
        g_doc.setColumnStretch(0, 3)
        g_doc.setColumnStretch(1, 1)
        b_a4.addLayout(g_doc)

        doc_btns = QHBoxLayout()
        doc_btns.setSpacing(8)
        doc_btns.addWidget(make_btn("Print Test Document", "", self._test_document_printer, icon_name="printer"))
        doc_btns.addWidget(make_btn("Preview / Save PDF", "", self._preview_document_printer, icon_name="receipt"))
        doc_btns.addStretch()
        b_a4.addLayout(doc_btns)
        lay.addWidget(c_a4)

        # Card 5: Customer Display (2nd Monitor Fullscreen) & Hardware VFD 2x20 Pole Display
        open_cd_btn = make_btn("Open Customer Display", "PrimaryBtn", self._open_customer_display)
        c_disp, b_disp = _make_card(
            "Customer Display & VFD Pole Screen (Optional)",
            "Show live bill, savings, dynamic UPI QR & Payment Thank-You on a 2nd monitor, or drive a 2×20 USB/Serial VFD pole display.",
            right_widget=open_cd_btn,
        )
        g_cd = QGridLayout()
        g_cd.setHorizontalSpacing(14)
        g_cd.setVerticalSpacing(10)
        self.cd_screen_cb = QComboBox()
        for skey, slbl in list_available_screens():
            self.cd_screen_cb.addItem(slbl, skey)
        self.cd_fullscreen_cb = QCheckBox("Open in Fullscreen Kiosk Mode on 2nd monitor (F11 to toggle)")
        g_cd.addWidget(_make_field("Customer Monitor", self.cd_screen_cb), 0, 0, 1, 2)
        g_cd.addWidget(self.cd_fullscreen_cb, 1, 0, 1, 2)

        pole_div = QFrame()
        pole_div.setFixedHeight(1)
        pole_div.setStyleSheet("background: #24344F; border: none;")
        g_cd.addWidget(pole_div, 2, 0, 1, 2)

        self.pole_enabled_cb = QCheckBox("Enable Hardware VFD 2×20 Pole Display (USB / RS-232 COM)")
        g_cd.addWidget(self.pole_enabled_cb, 3, 0, 1, 2)

        self.pole_port_cb = QComboBox()
        self.pole_port_cb.setEditable(True)
        self.pole_port_cb.setPlaceholderText("e.g. COM4 (Windows) or /dev/ttyUSB0 (Linux)")
        self.pole_proto_cb = QComboBox()
        self.pole_proto_cb.addItem("ESC/POS (Epson DM-D110 / TVS CD-220 / Posiflex)", "escpos")
        self.pole_proto_cb.addItem("CD5220 (Partner Tech / Generic USB VFD)", "cd5220")
        self.pole_proto_cb.addItem("UTC (Logic Controls)", "utc")
        g_cd.addWidget(_make_field("Pole COM / USB Port", self.pole_port_cb), 4, 0)
        g_cd.addWidget(_make_field("Pole Protocol", self.pole_proto_cb), 4, 1)
        g_cd.setColumnStretch(0, 1)
        g_cd.setColumnStretch(1, 1)
        b_disp.addLayout(g_cd)

        pole_btns = QHBoxLayout()
        pole_btns.setSpacing(8)
        pole_btns.addWidget(make_btn("Test Pole Display", "", self._test_pole_display))
        pole_btns.addStretch()
        b_disp.addLayout(pole_btns)
        lay.addWidget(c_disp)

        # Card 6: Touchscreen Mode & On-Screen Keyboard
        kb_open_btn = make_btn("Open Touch Keyboard", "", self._open_touch_keyboard)
        kb_open_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        c_touch, b_touch = _make_card(
            "Touchscreen & On-Screen Keyboard",
            "Finger-friendly sizing, swipe scrolling & non-blocking QWERTY/Numpad. Physical keyboard & barcode guns always work simultaneously.",
            right_widget=kb_open_btn,
        )
        self.touch_mode_cb = QCheckBox("Enable Touchscreen Mode (larger buttons, inputs && touch scrollbars)")
        b_touch.addWidget(self.touch_mode_cb)

        self.touch_kb_mode_cb = QComboBox()
        self.touch_kb_mode_cb.addItem("Manual only — Open via taskbar ⌨ button (Never auto-popup)", "manual")
        self.touch_kb_mode_cb.addItem("Smart Touch — Auto on main screens, NEVER auto-popup inside dialogs", "auto_main_only")
        self.touch_kb_mode_cb.addItem("Full Kiosk Touch — Auto on all inputs (for keyboard-less counters)", "auto_all")
        b_touch.addWidget(_make_field("On-Screen Keyboard Behavior", self.touch_kb_mode_cb))
        lay.addWidget(c_touch)

        for cb in (self.printer_cb, self.label_printer_cb, self.a4_printer_cb):
            cb.currentTextChanged.connect(lambda _: self._update_printer_status_pills())

        lay.addStretch(1)
        return sc

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 4: WHATSAPP ALERTS (Clean Master Toggle + Schedule)
    # ══════════════════════════════════════════════════════════════════════════
    def _build_whatsapp_page(self) -> QWidget:
        sc = _SettingsScroll()
        lay = sc.body_layout

        # Master Enable Bar
        master_card = QFrame()
        master_card.setObjectName("WaMaster")
        master_card.setStyleSheet(
            "QFrame#WaMaster { background: #131E31; border: 1px solid #24344F; border-radius: 11px; }"
        )
        ml = QHBoxLayout(master_card)
        ml.setContentsMargins(18, 14, 18, 14)
        self.wa_enabled_cb = QCheckBox("Enable WhatsApp Auto-Bills && Pay Later Reminders")
        self.wa_enabled_cb.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #F8FAFC; background: transparent;")
        ml.addWidget(self.wa_enabled_cb, 1)
        ml.addWidget(make_btn("Send Test Message", "", self._test_whatsapp))
        lay.addWidget(master_card)

        self._wa_body_wrap = QWidget()
        self._wa_body_wrap.setStyleSheet("background: transparent;")
        wb = QVBoxLayout(self._wa_body_wrap)
        wb.setContentsMargins(0, 0, 0, 0)
        wb.setSpacing(16)

        # Card 1: API Credentials & Digital Bills
        c_wa, b_wa = _make_card(
            "WhatsApp API Credentials & Digital Bills",
            "Connect Meta Cloud API, Interakt, or custom webhook to auto-send customer bills on checkout.",
        )
        g_wa = QGridLayout()
        g_wa.setHorizontalSpacing(14)
        g_wa.setVerticalSpacing(10)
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
        self.wa_tok_status.setStyleSheet("font-size: 11px; color: #64748B; background: transparent;")
        self.wa_bill_cb = QCheckBox("Auto-send digital bill link on POS checkout")
        self.wa_bill_cb.setStyleSheet("font-weight: 600;")
        self.wa_bill_tpl = QLineEdit()
        self.wa_bill_tpl.setPlaceholderText("Approved bill template name (optional)")

        g_wa.addWidget(_make_field("Provider", self.wa_provider_cb), 0, 0)
        g_wa.addWidget(_make_field("API Base URL", self.wa_url_in), 0, 1)
        g_wa.addWidget(_make_field("Phone Number ID", self.wa_phone_id_in), 1, 0)
        g_wa.addWidget(_make_field("API Access Token", self.wa_tok_in), 1, 1)
        g_wa.addWidget(self.wa_tok_status, 2, 1)
        g_wa.addWidget(self.wa_bill_cb, 3, 0)
        g_wa.addWidget(_make_field("Bill Template Name", self.wa_bill_tpl), 3, 1)
        g_wa.setColumnStretch(0, 1)
        g_wa.setColumnStretch(1, 1)
        b_wa.addLayout(g_wa)
        wb.addWidget(c_wa)

        # Card 2: Monthly Pay Later Reminder Schedule
        c_pl, b_pl = _make_card(
            "Monthly Pay Later Due Reminders",
            "Automatically remind credit customers of pending dues during your chosen monthly window.",
        )
        self.pl_alert_cb = QCheckBox("Auto-send monthly Pay Later reminders via WhatsApp")
        self.pl_alert_cb.setStyleSheet("font-weight: 600;")
        b_pl.addWidget(self.pl_alert_cb)

        g_pl = QGridLayout()
        g_pl.setHorizontalSpacing(14)
        g_pl.setVerticalSpacing(10)
        day_row = QHBoxLayout()
        day_row.setSpacing(6)
        self.pl_day_start = QSpinBox(); self.pl_day_start.setRange(1, 31); self.pl_day_start.setValue(25)
        self.pl_day_end = QSpinBox(); self.pl_day_end.setRange(1, 31); self.pl_day_end.setValue(30)
        day_row.addWidget(QLabel("Day"))
        day_row.addWidget(self.pl_day_start)
        day_row.addWidget(QLabel("to"))
        day_row.addWidget(self.pl_day_end)
        day_row.addStretch()

        time_row = QHBoxLayout()
        time_row.setSpacing(6)
        self.pl_time_start = QLineEdit("09:00"); self.pl_time_start.setFixedWidth(84)
        self.pl_time_end = QLineEdit("20:00"); self.pl_time_end.setFixedWidth(84)
        time_row.addWidget(self.pl_time_start)
        time_row.addWidget(QLabel("to"))
        time_row.addWidget(self.pl_time_end)
        time_row.addStretch()

        self.pl_tpl = QLineEdit()
        self.pl_tpl.setPlaceholderText("Approved reminder template name (optional)")
        g_pl.addWidget(_make_field("Alert Days of Month", day_row), 0, 0)
        g_pl.addWidget(_make_field("Daily Time Window (IST)", time_row), 0, 1)
        g_pl.addWidget(_make_field("Reminder Template Name", self.pl_tpl), 1, 0, 1, 2)
        g_pl.setColumnStretch(0, 1)
        g_pl.setColumnStretch(1, 1)
        b_pl.addLayout(g_pl)
        wb.addWidget(c_pl)

        lay.addWidget(self._wa_body_wrap)
        self.wa_enabled_cb.toggled.connect(self._wa_body_wrap.setEnabled)
        self._wa_body_wrap.setEnabled(False)

        lay.addStretch(1)
        return sc

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 5: BACKUP & SYSTEM (Cloud Backups, Local Offline DB & Server URL)
    # ══════════════════════════════════════════════════════════════════════════
    def _build_backup_system_page(self) -> QWidget:
        sc = _SettingsScroll()
        lay = sc.body_layout

        # Card 1: Automatic Cloud Database Backups
        c_cb, b_cb = _make_card(
            "Automatic Cloud Database Backups",
            "Your entire store database is backed up daily on the server with automatic rolling cleanup.",
        )
        self.backup_status_lbl = QLabel("Auto Backup: Daily 2:30 AM IST (checking latest snapshot…)")
        self.backup_status_lbl.setWordWrap(True)
        self.backup_status_lbl.setStyleSheet(
            "background: #0D2219; color: #86EFAC; border: 1px solid #166534; "
            "border-radius: 8px; padding: 9px 12px; font-size: 12px; font-weight: 600;"
        )
        b_cb.addWidget(self.backup_status_lbl)

        cb_btns = QHBoxLayout()
        cb_btns.setSpacing(10)
        self.btn_dl_cloud_bkp = make_btn("Download Full Store Backup (.json.gz)", "PrimaryBtn", self._download_cloud_backup)
        self.btn_run_srv_bkp = make_btn("Run Server Backup Now", "", self._run_server_backup_now)
        cb_btns.addWidget(self.btn_dl_cloud_bkp)
        cb_btns.addWidget(self.btn_run_srv_bkp)
        cb_btns.addStretch()
        b_cb.addLayout(cb_btns)
        lay.addWidget(c_cb)

        # Card 2: Local Offline POS Engine (SQLite)
        c_loc, b_loc = _make_card(
            "Local Offline Database (This PC)",
            "Keeps POS billing working even when internet goes down, then auto-syncs pending bills.",
        )
        self.off_lbl = QLabel("Checking local cache…")
        self.off_lbl.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #E2E8F0; background: transparent;")
        self.db_path_lbl = QLabel(str(get_offline_db_path()))
        self.db_path_lbl.setWordWrap(True)
        self.db_path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.db_path_lbl.setStyleSheet("font-size: 11px; color: #64748B; font-family: monospace; background: transparent;")
        b_loc.addWidget(self.off_lbl)
        b_loc.addWidget(self.db_path_lbl)
        loc_btns = QHBoxLayout()
        loc_btns.setSpacing(10)
        self.btn_save_local_db = make_btn("Export Local Offline DB (.db)", "", self._backup_local_sqlite)
        self.btn_restore_local_db = make_btn("Restore Local DB (.db)…", "", self._restore_local_sqlite)
        loc_btns.addWidget(self.btn_save_local_db)
        loc_btns.addWidget(self.btn_restore_local_db)
        loc_btns.addStretch()
        b_loc.addLayout(loc_btns)
        lay.addWidget(c_loc)

        # Card 3: Server Connection
        c_srv, b_srv = _make_card(
            "Server Connection",
            "Cloud or local server address used by this desktop POS counter.",
        )
        srv_row = QHBoxLayout()
        srv_row.setSpacing(8)
        self.server_in = QLineEdit()
        self.server_in.setPlaceholderText("https://exidash.feroxtimes.com")
        self.btn_test_srv = make_btn("Test Connection", "", self._test_server_connection)
        srv_row.addWidget(self.server_in, 1)
        srv_row.addWidget(self.btn_test_srv)
        b_srv.addWidget(_make_field("Server Address", srv_row))
        lay.addWidget(c_srv)

        # Card 4: App Updates & Support Diagnostics
        from .. import APP_VERSION
        c_upd, b_upd = _make_card(
            f"Software Updates & Diagnostics (v{APP_VERSION})",
            "Check GitHub Releases for newer Windows/Linux POS builds or bundle sanitized logs for support.",
        )
        upd_btns = QHBoxLayout()
        upd_btns.setSpacing(10)
        self.btn_check_upd = make_btn("Check for App Updates", "PrimaryBtn", self._check_for_updates)
        self.btn_diag_zip = make_btn("Export Support Diagnostics (.zip)", "", self._export_diagnostics_zip)
        upd_btns.addWidget(self.btn_check_upd)
        upd_btns.addWidget(self.btn_diag_zip)
        upd_btns.addStretch()
        b_upd.addLayout(upd_btns)
        lay.addWidget(c_upd)

        lay.addStretch(1)
        return sc

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 6: ACCOUNT & SECURITY (Profile, Password & Manager PIN)
    # ══════════════════════════════════════════════════════════════════════════
    def _build_account_page(self) -> QWidget:
        sc = _SettingsScroll()
        lay = sc.body_layout

        # Logged-in summary banner
        self.acct_card = QFrame()
        self.acct_card.setObjectName("SetCard")
        self.acct_card.setStyleSheet(
            "QFrame#SetCard { background-color: #131E31; border: 1px solid #24344F; border-radius: 11px; }"
        )
        al = QVBoxLayout(self.acct_card)
        al.setContentsMargins(18, 14, 18, 14)
        al.setSpacing(4)
        self.acct_title = QLabel("Logged-in Account")
        self.acct_title.setStyleSheet("font-size: 15px; font-weight: 700; color: #F8FAFC; background: transparent;")
        self.acct_meta = QLabel("")
        self.acct_meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.acct_meta.setStyleSheet("font-size: 12px; color: #94A3B8; background: transparent;")
        al.addWidget(self.acct_title)
        al.addWidget(self.acct_meta)
        lay.addWidget(self.acct_card)

        cols = QHBoxLayout()
        cols.setSpacing(16)

        # Change Password Card
        c_pw, b_pw = _make_card("Change Password", "Update your login password (minimum 8 characters).")
        self.pw_old = QLineEdit(); self.pw_old.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_new = QLineEdit(); self.pw_new.setEchoMode(QLineEdit.EchoMode.Password)
        self.pw_new2 = QLineEdit(); self.pw_new2.setEchoMode(QLineEdit.EchoMode.Password)
        b_pw.addWidget(_make_field("Current Password", self.pw_old))
        b_pw.addWidget(_make_field("New Password", self.pw_new))
        b_pw.addWidget(_make_field("Confirm New Password", self.pw_new2))
        pw_r = QHBoxLayout()
        pw_r.addStretch()
        pw_r.addWidget(make_btn("Update Password", "PrimaryBtn", self._change_password))
        b_pw.addLayout(pw_r)
        b_pw.addStretch()
        cols.addWidget(c_pw, 1)

        # Manager Override PIN Card
        c_pin, b_pin = _make_card("Manager Override PIN", "4 to 6 digit PIN used to authorize refunds, discounts & overrides.")
        self.pin_in = QLineEdit()
        self.pin_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin_in.setPlaceholderText("4 to 6 numeric digits")
        b_pin.addWidget(_make_field("New Override PIN", self.pin_in))
        pin_r = QHBoxLayout()
        pin_r.addStretch()
        pin_r.addWidget(make_btn("Save Override PIN", "PrimaryBtn", self._save_pin, icon_name="shield"))
        b_pin.addLayout(pin_r)
        b_pin.addStretch()
        cols.addWidget(c_pin, 1)

        lay.addLayout(cols)
        lay.addStretch(1)
        return sc

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION 7: PLAN & BILLING
    # ══════════════════════════════════════════════════════════════════════════
    def _build_billing_page(self) -> QWidget:
        bill_tab = QWidget()
        b_lay = QVBoxLayout(bill_tab)
        b_lay.setContentsMargins(24, 18, 24, 20)
        b_lay.setSpacing(14)

        kr = QHBoxLayout()
        kr.setSpacing(12)
        c1, self.k_plan, self.k_plan_sub = make_kpi_card("Current Plan", "—", icon_name="shield", icon_bg="#EFF6FF", icon_fg="#2563EB")
        c2, self.k_status, self.k_status_sub = make_kpi_card("Status", "—", icon_name="check", icon_bg="#ECFDF5", icon_fg="#059669")
        c3, self.k_days, self.k_days_sub = make_kpi_card("Days Left", "—", icon_name="card", icon_bg="#FFFBEB", icon_fg="#D97706")
        for c in (c1, c2, c3):
            kr.addWidget(c, 1)
        b_lay.addLayout(kr)

        c_pay, b_pay = _make_card(
            "Renew or Manage Subscription",
            "Payments open securely on your billing website (Razorpay UPI/Cards or Stripe). Access unlocks automatically.",
        )
        opt = QHBoxLayout()
        opt.setSpacing(10)
        opt.addWidget(QLabel("Billing Cycle:"))
        self.cycle_cb = QComboBox(); self.cycle_cb.addItems(["MONTHLY", "YEARLY"]); opt.addWidget(self.cycle_cb)
        opt.addSpacing(8)
        opt.addWidget(QLabel("Currency:"))
        self.curr_cb = QComboBox(); self.curr_cb.addItems(["INR", "USD"]); opt.addWidget(self.curr_cb)
        opt.addStretch()
        b_pay.addLayout(opt)

        br = QHBoxLayout()
        br.setSpacing(8)
        br.addWidget(make_btn("Manage && Pay on Website", "PrimaryBtn", self._open_billing_portal, icon_name="card"))
        self.stripe_btn = make_btn("Pay via Stripe", "DarkBtn", self._pay_stripe)
        br.addWidget(self.stripe_btn)
        br.addWidget(make_btn("Refresh Status", "", self._load_subscription, icon_name="refresh"))
        br.addStretch()
        b_pay.addLayout(br)

        self.sub_msg = QLabel("")
        self.sub_msg.setWordWrap(True)
        self.sub_msg.setStyleSheet("font-size: 11.5px; color: #8B95A6; background: transparent;")
        b_pay.addWidget(self.sub_msg)
        b_lay.addWidget(c_pay)

        self.inv_tbl = make_table(["Invoice No.", "Date", "Cycle", "Gateway", "Period End", "Amount", "Status"], stretch_cols=[0])
        b_lay.addWidget(self.inv_tbl, 1)
        return bill_tab

    # ══════════════════════════════════════════════════════════════════════════
    # LIFECYCLE, DATA LOADING & SAVE HANDLERS (100% API Backwards-Compatible!)
    # ══════════════════════════════════════════════════════════════════════════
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
        rp_idx = self.receipt_proto_cb.findData(cfg.get("receipt_protocol") or "auto")
        if rp_idx >= 0:
            self.receipt_proto_cb.setCurrentIndex(rp_idx)
        lp_idx = self.label_proto_cb.findData(cfg.get("label_protocol") or "auto")
        if lp_idx >= 0:
            self.label_proto_cb.setCurrentIndex(lp_idx)
        self.doc_paper_cb.setCurrentText(str(cfg.get("document_paper_size") or "A4"))
        # Refresh live monitor list & Customer Display / Pole settings
        self.cd_screen_cb.blockSignals(True)
        self.cd_screen_cb.clear()
        for skey, slbl in list_available_screens():
            self.cd_screen_cb.addItem(slbl, skey)
        cd_idx = self.cd_screen_cb.findData(str(cfg.get("customer_display_screen") or "auto"))
        if cd_idx >= 0:
            self.cd_screen_cb.setCurrentIndex(cd_idx)
        self.cd_screen_cb.blockSignals(False)
        self.cd_fullscreen_cb.setChecked(bool(cfg.get("customer_display_fullscreen", True)))
        self.pole_enabled_cb.setChecked(bool(cfg.get("pole_display_enabled", False)))
        pp_idx = self.pole_proto_cb.findData(str(cfg.get("pole_display_protocol") or "escpos"))
        if pp_idx >= 0:
            self.pole_proto_cb.setCurrentIndex(pp_idx)
        self.pole_port_cb.setCurrentText(str(cfg.get("pole_display_port") or ""))
        self.touch_mode_cb.setChecked(bool(cfg.get("touch_mode", False)))
        tk_idx = self.touch_kb_mode_cb.findData(str(cfg.get("touch_keyboard_mode") or "manual"))
        if tk_idx >= 0:
            self.touch_kb_mode_cb.setCurrentIndex(tk_idx)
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
            f"Synced bills: {int(st.get('synced_bills') or 0)}"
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
                f"Active Store Type: {get_profile_label(profile_code)} — toggle any module below and click Save Features & POS."
            )

            # Auto-expand specialized vertical tools only if relevant to this store
            has_specialized = any(bool(feats.get(k, False)) for k in _OTHER_VERTICAL_FEAT_KEYS) or profile_code in ("CLOTHING_APPAREL", "PHARMACY", "ELECTRONICS")
            self._other_vert_card.setVisible(has_specialized)
            self._vert_toggle_btn.setText(
                "▾ Hide Apparel / Pharmacy / Electronics Tools"
                if has_specialized
                else "▸ Show Apparel / Pharmacy / Electronics Tools"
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

        comp = tcfg.get("compliance") if isinstance(tcfg.get("compliance"), dict) else {}
        inv_ser = tcfg.get("invoice_series") if isinstance(tcfg.get("invoice_series"), dict) else {}
        self._loading_store_profile = True
        try:
            self.st_fssai.setText(str(comp.get("fssai_license") or cfg_now.get("fssai_license") or ""))
            self.st_drug_lic.setText(str(comp.get("drug_license") or cfg_now.get("drug_license") or ""))
            tzi = self.st_tz_cb.findData(str(comp.get("timezone") or cfg_now.get("store_timezone") or "Asia/Kolkata"))
            if tzi >= 0:
                self.st_tz_cb.setCurrentIndex(tzi)
            self.st_idle_lock_spin.setValue(int(comp.get("idle_lock_minutes") or cfg_now.get("idle_lock_minutes") or 0))
            self.st_req_shift_cb.setChecked(bool(comp.get("require_open_shift", cfg_now.get("require_open_shift", False))))
            fyi = self.fy_start_cb.findData(int(inv_ser.get("fy_start_month") or cfg_now.get("fy_start_month") or 4))
            if fyi >= 0:
                self.fy_start_cb.setCurrentIndex(fyi)
            self._update_invoice_series_preview()
        finally:
            self._loading_store_profile = False
            self._clear_dirty()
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

        wa_on = bool(d.get("whatsapp_api_enabled", False))
        self.wa_enabled_cb.setChecked(wa_on)
        self._wa_body_wrap.setEnabled(wa_on)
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

    def _patch_store(self, payload: dict, ok_msg: str, local_updates: dict | None = None, after_ok=None):
        sid = load_config().get("active_store_id")
        if not sid:
            show_error(self, "No Store", "No active store selected.")
            return

        def _on_ok(r):
            if local_updates:
                save_config(local_updates)
            if isinstance(r, dict):
                save_config({"active_store": r})
                self._on_store_loaded(r)
            notify_settings_changed(r if isinstance(r, dict) else None)
            if callable(after_ok):
                after_ok()
            show_info(self, "Saved", ok_msg)

        run_async(
            api.patch,
            on_success=_on_ok,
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
            f"Defaults applied for {get_profile_label(code)} — click Save Features & POS (or Save Store Profile) to apply."
        )

    def _open_customer_display(self):
        open_customer_display_window(
            store_name=self.st_brand.text().strip() or self.st_name.text().strip(),
            upi_id=self.st_upi.text().strip(),
            counter_name=self.terminal_in.text().strip() or "Counter 1",
        )

    def _save_features_and_qr(self):
        """Unified save for Features & POS tab (all feature toggles + weighing prefix + UPI QR display rules)."""
        feats = {fkey: cb.isChecked() for fkey, cb in self._feat_checks.items()}
        loose_en = bool(feats.get("loose_items", False))
        loose_mode = "PREPACK_BARCODE" if loose_en else "OFF"
        wt_pref = "".join(ch for ch in self.st_wt_prefix_in.text().strip() if ch.isdigit())[:2].zfill(2)
        if wt_pref == "00":
            wt_pref = "20"
        qr_cfg = {
            "qr_show_pos_popup": self.qr_pos_popup_cb.isChecked(),
            "qr_push_store_app": self.qr_store_app_cb.isChecked(),
            "qr_show_customer_window": self.qr_cust_win_cb.isChecked(),
            "qr_auto_on_split": self.qr_split_auto_cb.isChecked(),
        }
        tcfg = dict((self._store_raw or {}).get("terminal_config") or {})
        tcfg["features"] = feats
        tcfg["loose_items_enabled"] = loose_en
        tcfg["loose_billing_mode"] = loose_mode
        tcfg["weight_barcode_prefix"] = wt_pref
        tcfg["qr_display"] = qr_cfg
        local_updates = {
            "store_features": feats,
            "loose_items_enabled": loose_en,
            "loose_billing_mode": loose_mode,
            "weight_barcode_prefix": wt_pref,
            **qr_cfg,
        }
        self._patch_store(
            {
                "bin_tracking_enabled": bool(feats.get("bin_tracking", False)),
                "pos_loyalty_enabled": bool(feats.get("loyalty_offers", True)),
                "terminal_config": tcfg,
            },
            "Store features, checkout rules & UPI QR display settings saved.",
            local_updates=local_updates,
            after_ok=(self._open_customer_display if qr_cfg["qr_show_customer_window"] else None),
        )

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
        tcfg["compliance"] = {
            "fssai_license": self.st_fssai.text().strip(),
            "drug_license": self.st_drug_lic.text().strip(),
            "timezone": str(self.st_tz_cb.currentData() or "Asia/Kolkata"),
            "idle_lock_minutes": int(self.st_idle_lock_spin.value()),
            "require_open_shift": self.st_req_shift_cb.isChecked(),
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
        local_updates = {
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
            "fssai_license": tcfg["compliance"]["fssai_license"],
            "drug_license": tcfg["compliance"]["drug_license"],
            "store_timezone": tcfg["compliance"]["timezone"],
            "idle_lock_minutes": tcfg["compliance"]["idle_lock_minutes"],
            "require_open_shift": tcfg["compliance"]["require_open_shift"],
            **tcfg["qr_display"],
        }
        self._patch_store(
            payload,
            f"Store profile saved ({get_profile_label(profile_code)}). All open modules updated.",
            local_updates=local_updates,
        )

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

        # Sync optimized logo to backend so multi-counter PCs & Digital E-Bills share it
        sid = load_config().get("active_store_id")
        if sid:
            def _upload_logo():
                with open(saved_path, "rb") as fh:
                    return api.post_multipart(
                        f"/admin/stores/{sid}/logo/",
                        files={"logo": ("store_logo.png", fh.read(), "image/png")},
                    )
            run_async(_upload_logo, on_success=lambda _: None, on_error=lambda _: None)

        show_info(
            self,
            "Logo Optimized & Saved",
            "Logo auto-cropped, optimized for 58mm/80mm thermal printing, and synced to your store profile.\nIt will now appear on Bill Preview, printed receipts & digital E-Bills.",
        )

    def _clear_logo(self):
        from .. import hardware as _hw
        save_config({"receipt_logo_path": ""})
        if _hw.thermal and hasattr(_hw.thermal, "_LOGO_CACHE"):
            _hw.thermal._LOGO_CACHE.clear()
        self._refresh_logo_preview("")
        self._update_receipt_preview()
        notify_settings_changed()
        sid = load_config().get("active_store_id")
        if sid:
            run_async(api.delete, on_success=lambda _: None, on_error=lambda _: None, path=f"/admin/stores/{sid}/logo/")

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
        pref = (
            self.st_prefix.text().strip().upper()
            or self.st_code.text().strip().upper()
            or ("".join(w[0] for w in words[:4])[:6] if len(words) >= 2 else (words[0][:4] if words else "STR"))
        )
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
        printer_nm = extract_printer_target(self.printer_cb.currentText()) or None
        proto = str(self.receipt_proto_cb.currentData() or "auto")
        run_async(
            lambda: print_receipt_direct(order, store=store, paper_width=paper_w, printer_name=printer_nm, protocol=proto),
            on_success=lambda r: show_info(self, "Test Print", r[1]) if r[0] else show_error(self, "Print Failed", r[1]),
            on_error=lambda m: show_error(self, "Print Error", m),
        )

    def _refresh_logo_preview(self, path: str):
        import os
        if path and os.path.isfile(path):
            pm = QPixmap(path)
            if not pm.isNull():
                self.logo_preview.setPixmap(
                    pm.scaled(86, 36, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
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
        tcfg["invoice_series"] = {
            "fy_start_month": int(self.fy_start_cb.currentData() or 4),
            "prefix": self.st_prefix.text().strip().upper(),
        }
        tpl_code = str(self.bill_tpl_cb.currentData() or "CLASSIC_THERMAL")
        pol_txt = self.st_policy.toPlainText().strip()
        local_updates = {
            "receipt_footer": footer,
            "round_off_enabled": ro_en,
            "round_off_mode": ro_mode,
            "fy_start_month": int(self.fy_start_cb.currentData() or 4),
            "bill_template": tpl_code,
            "bill_config": bcfg,
            "return_policy_text": pol_txt,
        }
        self._patch_store(
            {
                "invoice_prefix": self.st_prefix.text().strip().upper() or "",
                "bill_template": tpl_code,
                "return_policy_text": pol_txt,
                "bill_config": bcfg,
                "terminal_config": tcfg,
            },
            "Receipt layout, round-off & field settings saved.",
            local_updates=local_updates,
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
        self._patch_store(payload, "WhatsApp alert settings saved.")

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
        def _on_pw_ok(res):
            if isinstance(res, dict):
                tok_updates = {}
                if res.get("access") or res.get("token"):
                    tok_updates["access_token"] = res.get("access") or res.get("token")
                if res.get("refresh"):
                    tok_updates["refresh_token"] = res.get("refresh")
                if tok_updates:
                    save_config(tok_updates)
            self.pw_old.clear()
            self.pw_new.clear()
            self.pw_new2.clear()
            show_info(self, "Password Updated", "Your password has been changed and your active session remains signed in.")

        run_async(
            api.post,
            on_success=_on_pw_ok,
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
        run_async(
            api.get,
            on_success=self._on_sub_loaded,
            on_error=lambda m: self.sub_msg.setText(f"Could not load subscription: {m}"),
            path="/saas/my-subscription/",
        )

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
        self.k_status.setStyleSheet(f"color: {col}; font-size: 20px; font-weight: 700; border: none; background: transparent;")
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
            "Open FinovaPOS Store App on your phone and scan the QR code to connect it as your wireless barcode scanner."
        )

    def _update_printer_status_pills(self):
        if not hasattr(self, "_pill_debounce"):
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
                        "border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 500;"
                    )
                elif state == "connected":
                    pill.setText("● Connected")
                    pill.setToolTip(msg)
                    pill.setStyleSheet(
                        "background: #10241A; color: #4ADE80; border: 1px solid #1E4D31; "
                        "border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 600;"
                    )
                else:
                    pill.setText("● Offline / Unplugged")
                    pill.setToolTip(msg)
                    pill.setStyleSheet(
                        "background: #281D0D; color: #FDE68A; border: 1px solid #593E12; "
                        "border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 600;"
                    )

        run_async(_probe, on_success=_apply, on_error=lambda _: None)

    def _load_printers(self, force: bool = False, include_lan: bool = False):
        def _apply(catalog):
            from ..document_printer import list_os_document_printers
            cfg = load_config()
            entries = list(catalog or [])
            self._detected_printers = entries
            n_os = sum(1 for e in entries if e.get("transport") == "os")
            n_usb = sum(1 for e in entries if e.get("transport") == "usb_direct")
            n_lan = sum(1 for e in entries if e.get("transport") == "lan_tcp")
            n_ser = sum(1 for e in entries if e.get("transport") == "serial")
            if entries:
                parts = []
                if n_os:
                    parts.append(f"{n_os} OS driver")
                if n_usb:
                    parts.append(f"{n_usb} Direct USB (driverless)")
                if n_lan:
                    parts.append(f"{n_lan} Network LAN")
                if n_ser:
                    parts.append(f"{n_ser} Serial/BT")
                self.pr_count_lbl.setText(f"Detected {len(entries)} printer(s): " + " · ".join(parts))
            else:
                self.pr_count_lbl.setText(
                    "No printers detected right now. Plug in any USB printer (driverless supported) or type tcp://192.168.1.50:9100."
                )

            default_p = entries[0]["target"] if entries else ""
            doc_printers = list_os_document_printers() or [e["target"] for e in entries if e.get("transport") == "os"]

            # Thermal & Label dropdowns: show ALL OS + Driverless USB + LAN + Serial printers
            for cb, saved in (
                (self.printer_cb, cfg.get("printer_name") or default_p or ""),
                (self.label_printer_cb, cfg.get("label_printer_name") or ""),
            ):
                cb.blockSignals(True)
                cb.clear()
                for e in entries:
                    cb.addItem(e.get("display") or e.get("target") or "", e.get("target"))
                if saved:
                    clean_s = extract_printer_target(saved)
                    matched = False
                    for idx in range(cb.count()):
                        if extract_printer_target(cb.itemData(idx) or cb.itemText(idx)) == clean_s:
                            cb.setCurrentIndex(idx)
                            matched = True
                            break
                    if not matched:
                        cb.setCurrentText(clean_s)
                cb.blockSignals(False)

            # Document & Office Printer dropdown: show OS printers (Xerox, HP, Canon, Epson, Brother, etc.)
            saved_doc = extract_printer_target(cfg.get("a4_printer_name") or "")
            self.a4_printer_cb.blockSignals(True)
            self.a4_printer_cb.clear()
            for dp in doc_printers:
                self.a4_printer_cb.addItem(dp, dp)
            if saved_doc:
                self.a4_printer_cb.setCurrentText(saved_doc)
            self.a4_printer_cb.blockSignals(False)

            # Populate Pole Display COM / USB serial port list
            if hasattr(self, "pole_port_cb"):
                saved_pole = str(cfg.get("pole_display_port") or "")
                self.pole_port_cb.blockSignals(True)
                self.pole_port_cb.clear()
                for e in entries:
                    if e.get("transport") == "serial":
                        dev = e.get("device_path") or extract_printer_target(e.get("target") or "")
                        self.pole_port_cb.addItem(e.get("display") or dev, dev)
                if saved_pole:
                    self.pole_port_cb.setCurrentText(saved_pole)
                self.pole_port_cb.blockSignals(False)

            if hasattr(self, "lan_scan_btn"):
                self.lan_scan_btn.setEnabled(True)
                self.lan_scan_btn.setText("Scan LAN Printers")
            self._update_printer_status_pills()

        run_async(
            discover_printers,
            on_success=_apply,
            on_error=lambda _: (
                self.lan_scan_btn.setEnabled(True) if hasattr(self, "lan_scan_btn") else None
            ),
            force=bool(force),
            include_lan=bool(include_lan),
        )

    def _scan_lan_printers(self):
        self.lan_scan_btn.setEnabled(False)
        self.lan_scan_btn.setText("Scanning LAN…")
        self.pr_count_lbl.setText("Scanning local network (TCP port 9100) for Wi-Fi / Ethernet printers…")
        self._load_printers(force=True, include_lan=True)

    def _save_local(self):
        prev_url = (load_config().get("server_url") or "").rstrip("/")
        url = self.server_in.text().strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            show_error(self, "Validation", "Server Address must start with http:// or https://")
            return
        new_url = url or prev_url
        save_config({
            "theme": "dark",
            "printer_name": extract_printer_target(self.printer_cb.currentText()),
            "paper_width": self.paper_cb.currentText(),
            "receipt_protocol": str(self.receipt_proto_cb.currentData() or "auto"),
            "label_printer_name": extract_printer_target(self.label_printer_cb.currentText()),
            "a4_printer_name": extract_printer_target(self.a4_printer_cb.currentText()),
            "document_paper_size": self.doc_paper_cb.currentText() or "A4",
            "label_protocol": str(self.label_proto_cb.currentData() or "auto"),
            "auto_print": self.auto_print_cb.isChecked(),
            "sound_enabled": self.sound_cb.isChecked(),
            "server_url": new_url,
            "qr_show_pos_popup": self.qr_pos_popup_cb.isChecked(),
            "qr_push_store_app": self.qr_store_app_cb.isChecked(),
            "qr_show_customer_window": self.qr_cust_win_cb.isChecked(),
            "qr_auto_on_split": self.qr_split_auto_cb.isChecked(),
            "customer_display_screen": str(self.cd_screen_cb.currentData() or "auto"),
            "customer_display_fullscreen": self.cd_fullscreen_cb.isChecked(),
            "pole_display_enabled": self.pole_enabled_cb.isChecked(),
            "pole_display_port": extract_printer_target(self.pole_port_cb.currentText()),
            "pole_display_protocol": str(self.pole_proto_cb.currentData() or "escpos"),
            "touch_mode": self.touch_mode_cb.isChecked(),
            "touch_keyboard_mode": str(self.touch_kb_mode_cb.currentData() or "manual"),
        })
        if new_url != prev_url:
            api.close()
        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.setStyleSheet(build_qss("dark", touch_mode=self.touch_mode_cb.isChecked()))
        notify_settings_changed()
        self._update_pair_badge()
        self._update_printer_status_pills()
        label = "Server settings saved." if self.tabs.currentIndex() == SECTION_INDEX["backup"] else "Printer & counter settings saved."
        show_info(self, "Saved", label)

    def _test_receipt(self):
        run_async(
            print_test_receipt,
            on_success=lambda r: show_info(self, "Test Bill Sent", r[1]) if r[0] else show_error(self, "Bill Print Failed", r[1]),
            printer_name=extract_printer_target(self.printer_cb.currentText()) or None,
            paper_width=self.paper_cb.currentText(),
            protocol=str(self.receipt_proto_cb.currentData() or "auto"),
        )

    def _test_label(self):
        run_async(
            print_test_label,
            on_success=lambda r: show_info(self, "Test Sticker Sent", r[1]) if r[0] else show_error(self, "Sticker Print Failed", r[1]),
            printer_name=extract_printer_target(self.label_printer_cb.currentText()) or extract_printer_target(self.printer_cb.currentText()) or None,
            protocol=str(self.label_proto_cb.currentData() or "auto"),
        )

    def _test_drawer(self):
        run_async(
            open_cash_drawer,
            on_success=lambda r: show_info(self, "Cash Drawer", r[1]) if r[0] else show_error(self, "Drawer Failed", r[1]),
            printer_name=extract_printer_target(self.printer_cb.currentText()) or None,
        )

    def _test_document_printer(self):
        from ..document_printer import print_document_test_page
        ok, msg = print_document_test_page(
            printer_name=extract_printer_target(self.a4_printer_cb.currentText()) or None,
            paper_size=self.doc_paper_cb.currentText() or "A4",
            parent=self,
        )
        if ok:
            show_info(self, "Document Printer", msg)
        else:
            show_error(self, "Document Print Failed", msg)

    def _preview_document_printer(self):
        from ..document_printer import print_document_test_page
        print_document_test_page(printer_name=None, paper_size=self.doc_paper_cb.currentText() or "A4", parent=self)

    def _open_touch_keyboard(self):
        from ..widgets.touch_keyboard import toggle_touch_keyboard
        toggle_touch_keyboard()

    def _test_pole_display(self):
        port = extract_printer_target(self.pole_port_cb.currentText())
        if not port:
            show_error(self, "Select Port", "Enter or select a COM / USB serial port (e.g. COM4 or /dev/ttyUSB0) first.")
            return
        proto = str(self.pole_proto_cb.currentData() or "escpos")
        run_async(
            test_pole_display,
            on_success=lambda r: show_info(self, "Pole Display", r[1]) if r[0] else show_error(self, "Pole Display Failed", r[1]),
            port=port,
            protocol=proto,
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
                    f"Auto: {sched} ({ret}d rolling)  ·  Last Snapshot: {latest['filename']} ({kb} KB · {ts})"
                )
            else:
                self.backup_status_lbl.setText(
                    f"Auto: {sched} ({ret}d rolling)  ·  No server dump yet — click 'Run Server Backup Now' to create one."
                )

        run_async(fetch, on_success=on_ok, on_error=lambda _: None)

    def _download_cloud_backup(self):
        from datetime import datetime
        from pathlib import Path

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = str(Path.home() / f"finovapos_store_backup_{stamp}.json.gz")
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
        default_name = str(Path.home() / f"finovapos_offline_db_{stamp}.db")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Local Offline SQLite Backup",
            default_name,
            "SQLite Database (*.db);;All Files (*)",
        )
        if not out_path:
            return
        self.btn_save_local_db.setEnabled(False)

        def _do_copy():
            with sqlite3.connect(str(src)) as src_conn, sqlite3.connect(out_path) as dst_conn:
                src_conn.backup(dst_conn)
            return max(1, Path(out_path).stat().st_size // 1024)

        run_async(
            _do_copy,
            on_success=lambda kb: (
                self.btn_save_local_db.setEnabled(True),
                show_info(self, "Local DB Backup Saved", f"Atomic SQLite backup saved ({kb} KB):\n{out_path}"),
            ),
            on_error=lambda m: (self.btn_save_local_db.setEnabled(True), show_error(self, "Local Backup Failed", m)),
        )

    def _restore_local_sqlite(self):
        import sqlite3
        from datetime import datetime
        from pathlib import Path
        from ..widgets.common import confirm

        src_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Local Offline DB Backup to Restore",
            str(Path.home()),
            "SQLite Database (*.db);;All Files (*)",
        )
        if not src_path:
            return
        if not confirm(
            self,
            "Restore Local Offline Database",
            f"Replace this PC's offline POS cache with:\n{src_path}\n\n"
            "A safety backup of your current offline database will be saved automatically first.",
        ):
            return
        dst = get_offline_db_path()
        self.btn_restore_local_db.setEnabled(False)

        def _do_restore():
            # Verify integrity of backup DB first
            with sqlite3.connect(src_path) as test_conn:
                res = test_conn.execute("PRAGMA integrity_check").fetchone()
                if not res or str(res[0]).lower() != "ok":
                    raise RuntimeError("Selected file failed SQLite integrity check.")
            if dst.exists():
                safety = dst.with_name(f"pos_offline_pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db")
                with sqlite3.connect(str(dst)) as c_cur, sqlite3.connect(str(safety)) as c_bak:
                    c_cur.backup(c_bak)
            with sqlite3.connect(src_path) as s_conn, sqlite3.connect(str(dst)) as d_conn:
                s_conn.backup(d_conn)
            return True

        run_async(
            _do_restore,
            on_success=lambda _: (
                self.btn_restore_local_db.setEnabled(True),
                self.on_show(),
                show_info(self, "Local DB Restored", "Offline SQLite database restored cleanly."),
            ),
            on_error=lambda m: (self.btn_restore_local_db.setEnabled(True), show_error(self, "Restore Failed", m)),
        )

    def _test_server_connection(self):
        import httpx
        url = self.server_in.text().strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            show_error(self, "Invalid URL", "Server Address must start with http:// or https://")
            return
        api_url = url if url.endswith("/api") else f"{url}/api"
        self.btn_test_srv.setEnabled(False)
        self.btn_test_srv.setText("Testing…")

        def _probe():
            r = httpx.get(f"{api_url}/core/health/", timeout=6.0, follow_redirects=True)
            if r.status_code >= 400:
                r = httpx.get(f"{api_url}/health/", timeout=6.0, follow_redirects=True)
            return r.status_code

        def _ok(code):
            self.btn_test_srv.setEnabled(True)
            self.btn_test_srv.setText("Test Connection")
            if 200 <= code < 300:
                show_info(self, "Server Reachable", f"Connected cleanly to:\n{url}\n(HTTP {code})")
            else:
                show_error(self, "Server Error", f"Server responded with HTTP {code}.")

        def _err(m):
            self.btn_test_srv.setEnabled(True)
            self.btn_test_srv.setText("Test Connection")
            show_error(self, "Connection Failed", f"Could not reach {url}:\n{m}")

        run_async(_probe, on_success=_ok, on_error=_err)

    def _check_for_updates(self):
        from ..updater import check_for_updates
        from ..widgets.common import confirm

        self.btn_check_upd.setEnabled(False)
        self.btn_check_upd.setText("Checking…")

        def _ok(info):
            self.btn_check_upd.setEnabled(True)
            self.btn_check_upd.setText("Check for App Updates")
            if info.get("update_available"):
                notes = info.get("release_notes") or "Includes bug fixes and performance upgrades."
                if confirm(
                    self,
                    f"Update Available — v{info['latest_version']}",
                    f"Current version: v{info['current_version']}\n"
                    f"Latest version:  v{info['latest_version']}\n\n"
                    f"{notes[:420]}\n\n"
                    "Open the download page in your browser now?",
                ):
                    QDesktopServices.openUrl(QUrl(info["download_url"]))
            else:
                show_info(
                    self,
                    "Up to Date",
                    f"You are running the latest version of FinovaPOS (v{info['current_version']}).",
                )

        def _err(m):
            self.btn_check_upd.setEnabled(True)
            self.btn_check_upd.setText("Check for App Updates")
            show_error(self, "Update Check Failed", str(m))

        run_async(check_for_updates, on_success=_ok, on_error=_err)

    def _export_diagnostics_zip(self):
        import json as _json
        import platform as _plat
        import zipfile
        from datetime import datetime
        from pathlib import Path
        from .. import APP_VERSION
        from ..config import get_app_data_dir

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Support Diagnostics Bundle",
            str(Path.home() / f"finovapos_diagnostics_{stamp}.zip"),
            "ZIP Archive (*.zip)",
        )
        if not out_path:
            return
        try:
            cfg = dict(load_config())
            for secret_key in ("access_token", "refresh_token", "whatsapp_api_token"):
                if cfg.get(secret_key):
                    cfg[secret_key] = "<REDACTED>"
            sys_info = {
                "app_version": APP_VERSION,
                "os": _plat.platform(),
                "python": _plat.python_version(),
                "offline_stats": get_offline_stats(),
                "exported_at": datetime.now().isoformat(),
            }
            app_dir = get_app_data_dir()
            with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("system_info.json", _json.dumps(sys_info, indent=2))
                zf.writestr("config_sanitized.json", _json.dumps(cfg, indent=2, default=str))
                for log_file in sorted(app_dir.glob("crash.log*")):
                    if log_file.is_file():
                        zf.write(str(log_file), arcname=log_file.name)
            show_info(self, "Diagnostics Exported", f"Sanitized support diagnostics bundle saved:\n{out_path}")
        except Exception as exc:
            show_error(self, "Diagnostics Error", str(exc))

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
