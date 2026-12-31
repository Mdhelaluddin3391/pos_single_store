"""Refined executive App Launcher Home with crisp SVG icons, KPI strip & quick actions."""
from datetime import datetime
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config
from ..hardware import get_offline_stats, list_printers
from ..icons import svg_icon, svg_pixmap
from ..widgets.common import make_btn, make_kpi_card
from ..workers import run_async

# (id, title, subtitle, shortcut, icon_name, icon_bg, icon_fg, primary)
LAUNCHER_GROUPS = [
    ("Operations", [
        ("pos", "Point of Sale", "Fast billing, quick-pick grid, split pay, thermal print & offline sync", "Ctrl+2", "pos", "#EFF6FF", "#2563EB", True),
        ("sales", "Bills & Returns", "Past invoices, thermal reprint, exchanges & refunds", "Ctrl+6", "receipt", "#F1F5F9", "#334155", False),
        ("customers", "Customers & Pay Later", "Customer profiles, credit limits & due collection", "Ctrl+8", "wallet", "#ECFDF5", "#059669", False),
    ]),
    ("Stock, Inbound & Catalog", [
        ("inventory", "Inventory & Inbound", "Stock levels, GRN receiving, put-away queue & movements", "Ctrl+3", "inbox", "#EEF2FF", "#4F46E5", False),
        ("products", "Products & Items", "Add/edit items, MRP, cost, GST, HSN & loose weights", "Ctrl+4", "box", "#ECFEFF", "#0E7490", False),
        ("barcodes", "Barcodes & Labels", "Direct TSPL2, ZPL II & ESC/POS sticker printing", "Ctrl+5", "barcode", "#F1F5F9", "#0F172A", False),
        ("suppliers", "Suppliers & POs", "Vendors, create purchase orders & track inward bills", "Ctrl+7", "truck", "#F0F9FF", "#0369A1", False),
    ]),
    ("Finance & System", [
        ("finance", "Cash & Accounts", "Daily register, expenses, shifts & monthly summary", "Ctrl+9", "ledger", "#ECFDF5", "#047857", False),
        ("reports", "Reports & Export", "Revenue, margins, top products & CSV export", "", "chart", "#F5F3FF", "#6D28D9", False),
        ("staff", "Team & Roles", "Cashiers, managers, accountants & access control", "", "users", "#F1F5F9", "#334155", False),
        ("settings", "Settings & Billing", "Store profile, printers, password, theme & subscription", "", "settings", "#F1F5F9", "#475569", False),
    ]),
]


class _ModuleTile(QFrame):
    clicked = Signal(str)
    popout = Signal(str)

    def __init__(self, mod_id: str, title: str, subtitle: str, shortcut: str, icon_name: str, icon_bg: str, icon_fg: str, primary: bool = False):
        super().__init__()
        self.mod_id = mod_id
        self.setObjectName("ModuleTilePrimary" if primary else "ModuleTile")
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setMinimumHeight(124)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 15, 16, 15)
        lay.setSpacing(10)

        top = QHBoxLayout()
        icon_box = QLabel()
        icon_box.setFixedSize(38, 38)
        icon_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_box.setStyleSheet(f"background-color: {icon_bg}; border-radius: 10px;")
        icon_box.setPixmap(svg_pixmap(icon_name, icon_fg, 19))
        top.addWidget(icon_box)
        top.addStretch()

        if shortcut:
            kbd = QLabel(shortcut)
            kbd.setObjectName("ShortcutChip")
            top.addWidget(kbd)

        pop_btn = make_btn("", "GhostBtn", lambda: self.popout.emit(self.mod_id), "Open in separate window", icon_name="popout", icon_color="#64748B")
        pop_btn.setFixedSize(28, 28)
        top.addWidget(pop_btn)
        lay.addLayout(top)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(3)
        t_lbl = QLabel(title)
        t_lbl.setStyleSheet("font-size: 14px; font-weight: 700;")
        txt_col.addWidget(t_lbl)
        s_lbl = QLabel(subtitle)
        s_lbl.setWordWrap(True)
        s_lbl.setObjectName("MutedLabel")
        txt_col.addWidget(s_lbl)
        lay.addLayout(txt_col)
        lay.addStretch()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.mod_id)
        super().mouseReleaseEvent(event)


class AppLauncherModule(QWidget):
    open_module = Signal(str)
    popout_module = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(26, 22, 26, 26)
        lay.setSpacing(20)
        scroll.setWidget(body)

        # Clean Greeting & Quick Actions Row (no heavy dark block!)
        hdr = QHBoxLayout()
        hdr_left = QVBoxLayout()
        hdr_left.setSpacing(3)
        self.greet_lbl = QLabel("Store Overview")
        self.greet_lbl.setStyleSheet("font-size: 24px; font-weight: 700;")
        self.meta_lbl = QLabel("Single-Store Retail POS")
        self.meta_lbl.setObjectName("MutedLabel")
        hdr_left.addWidget(self.greet_lbl)
        hdr_left.addWidget(self.meta_lbl)
        hdr.addLayout(hdr_left)
        hdr.addStretch()

        hdr.addWidget(make_btn("New Bill (POS)", "PrimaryBtn", lambda: self.open_module.emit("pos"), icon_name="plus"))
        hdr.addWidget(make_btn("Receive Stock (GRN)", "", lambda: self.open_module.emit("inventory"), icon_name="inbox"))
        hdr.addWidget(make_btn("Add Product", "", lambda: self.open_module.emit("products"), icon_name="box"))
        hdr.addWidget(make_btn("Pop-Out POS", "DarkBtn", lambda: self.popout_module.emit("pos"), icon_name="popout"))
        lay.addLayout(hdr)

        # KPI Strip with crisp SVG icon badges
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(14)
        c1, self.kpi_sales, self.kpi_sales_sub = make_kpi_card("Today's Sales", "—", "Cash, UPI, Card & Credit", icon_name="cash", icon_bg="#EFF6FF", icon_fg="#2563EB")
        c2, self.kpi_bills, self.kpi_bills_sub = make_kpi_card("Bills Issued", "—", "Completed bills today", icon_name="receipt", icon_bg="#F1F5F9", icon_fg="#334155")
        c3, self.kpi_due, self.kpi_due_sub = make_kpi_card("Pending Credit (Pay Later)", "—", "Total receivable", icon_name="wallet", icon_bg="#FEF2F2", icon_fg="#DC2626")
        c4, self.kpi_hw, self.kpi_hw_sub = make_kpi_card("Hardware & Sync", "—", "Printers & offline queue", icon_name="printer", icon_bg="#ECFDF5", icon_fg="#059669")
        for c in (c1, c2, c3, c4):
            kpi_row.addWidget(c, 1)
        lay.addLayout(kpi_row)

        # Module Grid Sections
        for group_title, items in LAUNCHER_GROUPS:
            gt = QLabel(group_title)
            gt.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #94A3B8;")
            lay.addWidget(gt)
            grid = QGridLayout()
            grid.setSpacing(14)
            for idx, args in enumerate(items):
                tile = _ModuleTile(*args)
                tile.clicked.connect(self.open_module.emit)
                tile.popout.connect(self.popout_module.emit)
                grid.addWidget(tile, idx // 4, idx % 4)
            lay.addLayout(grid)

        lay.addStretch()

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._update_meta)
        self._clock.start(30000)

    def _update_meta(self):
        cfg = load_config()
        user = cfg.get("user") or {}
        name = (user.get("name") or "Admin").split()[0]
        self.greet_lbl.setText(f"{name}")
        stores = user.get("registered_stores_details") or []
        sid = cfg.get("active_store_id") or user.get("store")
        active = next((s for s in stores if str(s.get("id")) == str(sid)), None)
        st_name = active.get("name") if active else "My Store"
        now_str = datetime.now().strftime("%a, %d %b %Y  ·  %H:%M")
        self.meta_lbl.setText(f"{st_name}  ·  {user.get('role', 'ADMIN')}  ·  {now_str}")

    def on_show(self):
        self._update_meta()

        def _probe_hw():
            printers, default_p = list_printers()
            off = get_offline_stats()
            return printers, default_p, off

        def _apply_hw(res):
            printers, default_p, off = res
            pend = int(off.get("pending_bills") or 0)
            cached = int(off.get("cached_items") or 0)
            if printers:
                self.kpi_hw.setText(f"{len(printers)} Ready")
                self.kpi_hw.setStyleSheet("color: #4ADE80; font-size: 20px; font-weight: 700;")
                self.kpi_hw_sub.setText(f"{default_p or printers[0]} · {pend} pending sync")
            else:
                self.kpi_hw.setText("Offline Ready")
                self.kpi_hw.setStyleSheet("color: #D97706; font-size: 20px; font-weight: 700;")
                self.kpi_hw_sub.setText(f"{cached} cached items · {pend} pending sync")

        run_async(_probe_hw, on_success=_apply_hw, on_error=lambda _: None)

        sid = load_config().get("active_store_id")
        params = {"filter": "today"}
        if sid:
            params["store_id"] = sid

        def on_ok(data):
            if not isinstance(data, dict):
                return
            sales = float(data.get("realized_revenue") or 0) + float(data.get("pay_later_sales") or 0)
            orders = int(data.get("total_orders") or 0)
            avg = float(data.get("avg_order_value") or 0)
            due = float((data.get("pay_later_stats") or {}).get("total_market_due") or 0)
            self.kpi_sales.setText(fmt_inr(sales, 0))
            self.kpi_bills.setText(f"{orders:,}")
            self.kpi_bills_sub.setText(f"Avg bill {fmt_inr(avg, 0)}" if avg else "Completed bills today")
            self.kpi_due.setText(fmt_inr(due, 0))

        run_async(api.get, on_success=on_ok, on_error=lambda _: None, path="/admin/dashboard/", params=params)
