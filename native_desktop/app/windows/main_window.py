"""TRUE Native Desktop GUI Software Shell for ExiDash Store POS.
ZERO web-admin sidebar! Feels like a real installed Desktop OS / Retail Suite:
  - Full-screen Desktop wallpaper canvas with clean centered squircle App Icons
  - Clicking an icon opens that module in its OWN draggable, resizable,
    minimizable, maximizable GUI Window (POS, Inventory, Products, Labels, etc.)
  - Bottom native Taskbar with Start Menu button, open window pills,
    live Printer status, Offline queue count, Theme toggle & System Clock
  - Tile / Cascade / Maximize / Restore window management built in!
"""
from datetime import datetime
import socket
import time
from PySide6.QtCore import QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QKeySequence, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMdiArea,
    QMdiSubWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..api_client import api
from ..config import clear_session, load_config, save_config
from ..hardware import get_offline_stats, get_printer_connection_status, list_printers
from ..icons import svg_icon, svg_pixmap
from ..modules.barcodes import BarcodesModule
from ..modules.customers import CustomersModule
from ..modules.offers import OffersModule
from ..modules.finance import FinanceModule
from ..modules.inventory import InventoryModule
from ..modules.pos_billing import PosBillingModule
from ..modules.products import ProductsModule
from ..modules.reports import ReportsModule
from ..modules.sales_history import SalesHistoryModule
from ..modules.settings import SettingsModule
from ..modules.staff import StaffModule
from ..modules.suppliers import SuppliersModule
from ..theme import build_qss
from ..widgets.common import FreeDialog, make_btn
from ..workers import run_async

# (id, label, icon_name, tile_gradient_start, tile_gradient_end, shortcut, cls, start_maximized)
DESKTOP_APPS = [
    ("pos", "POS Billing", "pos", "#16A34A", "#15803D", "Ctrl+2", PosBillingModule, True),
    ("inventory", "Inventory & GRN", "inbox", "#2563EB", "#1D4ED8", "Ctrl+3", InventoryModule, False),
    ("products", "Products", "box", "#3B82F6", "#2563EB", "Ctrl+4", ProductsModule, False),
    ("barcodes", "Barcode Labels", "barcode", "#475569", "#334155", "Ctrl+5", BarcodesModule, False),
    ("sales", "Bills & Returns", "receipt", "#4F46E5", "#4338CA", "Ctrl+6", SalesHistoryModule, False),
    ("suppliers", "Suppliers & POs", "truck", "#0284C7", "#0369A1", "Ctrl+7", SuppliersModule, False),
    ("customers", "Customers & Pay Later", "wallet", "#15803D", "#166534", "Ctrl+8", CustomersModule, False),
    ("offers", "Offers & Loyalty", "tag", "#D97706", "#B45309", "", OffersModule, False),
    ("finance", "Cash & Accounts", "ledger", "#0D9488", "#0F766E", "Ctrl+9", FinanceModule, False),
    ("reports", "Reports", "chart", "#6366F1", "#4F46E5", "", ReportsModule, False),
    ("staff", "Team & Roles", "users", "#475569", "#334155", "", StaffModule, False),
    ("settings", "Settings", "settings", "#64748B", "#475569", "", SettingsModule, False),
]

APP_MAP = {a[0]: a for a in DESKTOP_APPS}

ROLE_ALLOWED_APPS = {
    "CASHIER": {"pos", "sales", "customers", "finance"},
    "EMPLOYEE": {"pos", "sales", "customers", "inventory", "products"},
    "INVENTORY_MANAGER": {"inventory", "products", "barcodes", "suppliers", "reports"},
    "ACCOUNTANT": {"finance", "reports", "sales", "customers", "suppliers"},
    "STORE_SUPERVISOR": {"pos", "sales", "customers", "offers", "inventory", "products", "barcodes", "finance", "reports"},
}


def get_allowed_apps_for_user(user: dict | None) -> list:
    if not user or user.get("is_superuser"):
        return DESKTOP_APPS
    role = str(user.get("role") or "ADMIN").upper()
    if role in ("ADMIN", "CEO", "MANAGER"):
        return DESKTOP_APPS
    allowed = ROLE_ALLOWED_APPS.get(role)
    if not allowed:
        return DESKTOP_APPS
    return [a for a in DESKTOP_APPS if a[0] in allowed]


class _DesktopIcon(QFrame):
    launched = Signal(str)

    def __init__(self, app_id: str, label: str, icon_name: str, c1: str, c2: str, shortcut: str = ""):
        super().__init__()
        self.app_id = app_id
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setFixedSize(164, 116)
        if shortcut:
            self.setToolTip(shortcut)
        # Clean borderless icon tile — subtle hover tint only (NO nested box clutter!)
        self.setStyleSheet(
            "QFrame { background: transparent; border-radius: 14px; border: none; }"
            "QFrame:hover { background: rgba(255, 255, 255, 0.07); }"
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 14, 6, 10)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)

        # Crisp flat squircle — ZERO neon glow, ZERO chalky white border
        icon_sq = QLabel()
        icon_sq.setFixedSize(58, 58)
        icon_sq.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_sq.setStyleSheet(
            f"background: {c1}; border-radius: 15px; border: 1px solid rgba(255, 255, 255, 0.10);"
        )
        icon_sq.setPixmap(svg_pixmap(icon_name, "#FFFFFF", 26))
        lay.addWidget(icon_sq, 0, Qt.AlignmentFlag.AlignHCenter)

        self.name_lbl = QLabel(label)
        self.name_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.name_lbl.setWordWrap(False)
        self.name_lbl.setFixedHeight(20)
        self.name_lbl.setStyleSheet("font-size: 12px; font-weight: 500; color: #E2E8F0; background: transparent; border: none;")
        lay.addWidget(self.name_lbl, 0, Qt.AlignmentFlag.AlignHCenter)

    def set_text_color(self, color: str):
        self.name_lbl.setStyleSheet(f"font-size: 12px; font-weight: 500; color: {color}; background: transparent; border: none;")

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.launched.emit(self.app_id)
        super().mouseReleaseEvent(event)


class _DesktopCanvas(QWidget):
    """Ambient aurora/mesh wallpaper with frosted-glass app launcher dock & live store corner pills."""
    app_clicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme = "dark"
        self.icons: list[_DesktopIcon] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(36, 26, 36, 26)
        outer.setSpacing(12)

        # Top glass header strip on desktop
        top_row = QHBoxLayout()
        self.identity_card = QFrame()
        self.identity_card.setObjectName("IdentityCard")
        ic_lay = QHBoxLayout(self.identity_card)
        ic_lay.setContentsMargins(16, 10, 18, 10)
        ic_lay.setSpacing(12)
        badge = QLabel("E")
        badge.setFixedSize(36, 36)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #172B4D, stop:1 #16A34A); "
            "color: #FFFFFF; border-radius: 10px; font-size: 18px; font-weight: 800;"
        )
        ic_lay.addWidget(badge)
        tl = QVBoxLayout()
        tl.setSpacing(1)
        self.store_title = QLabel("My Retail Store")
        self.store_sub = QLabel("ExiDash Desktop")
        tl.addWidget(self.store_title)
        tl.addWidget(self.store_sub)
        ic_lay.addLayout(tl)
        top_row.addWidget(self.identity_card)
        top_row.addStretch()
        outer.addLayout(top_row)

        outer.addStretch(1)

        # Subtle, quiet frosted glass panel (NO heavy borders, NO capsule header cliché)
        grid_wrap = QHBoxLayout()
        grid_wrap.addStretch(1)
        self.glass_panel = QFrame()
        self.glass_panel.setObjectName("GlassPanel")
        gp_shadow = QGraphicsDropShadowEffect(self.glass_panel)
        gp_shadow.setBlurRadius(36)
        gp_shadow.setOffset(0, 12)
        gp_shadow.setColor(QColor(0, 0, 0, 110))
        self.glass_panel.setGraphicsEffect(gp_shadow)

        gp_lay = QVBoxLayout(self.glass_panel)
        gp_lay.setContentsMargins(32, 26, 32, 26)
        gp_lay.setSpacing(10)

        visible_apps = get_allowed_apps_for_user(load_config().get("user"))
        self.panel_title = QLabel("Applications")
        self.panel_title.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.panel_title.setContentsMargins(10, 0, 0, 4)
        gp_lay.addWidget(self.panel_title)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(12)
        for idx, (aid, label, icon_name, c1, c2, sc, _cls, _max) in enumerate(visible_apps):
            icon_w = _DesktopIcon(aid, label, icon_name, c1, c2, sc)
            icon_w.launched.connect(self.app_clicked.emit)
            self.icons.append(icon_w)
            grid.addWidget(icon_w, idx // 4, idx % 4)
        gp_lay.addLayout(grid)
        grid_wrap.addWidget(self.glass_panel)
        grid_wrap.addStretch(1)
        outer.addLayout(grid_wrap)

        # Compact 1-Click Quick Shortcuts Bar (Zero-hunting everyday actions)
        qa_wrap = QHBoxLayout()
        qa_wrap.addStretch(1)
        self.qa_bar = QFrame()
        self.qa_bar.setStyleSheet(
            "QFrame { background: rgba(15, 23, 42, 0.56); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 12px; }"
        )
        qa_lay = QHBoxLayout(self.qa_bar)
        qa_lay.setContentsMargins(10, 7, 10, 7)
        qa_lay.setSpacing(6)
        qa_lbl = QLabel("Quick:")
        qa_lbl.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 700; border: none; padding: 0 4px;")
        qa_lay.addWidget(qa_lbl)

        allowed_ids = {a[0] for a in visible_apps}
        for label, target in (
            ("New Bill", "pos"),
            ("Mobile Scanner", "_pair"),
            ("Receive GRN", "inventory"),
            ("Add Product", "products"),
            ("Cash Shift", "finance"),
            ("Counters", "_terminals"),
        ):
            if target not in ("_pair", "_terminals") and target not in allowed_ids:
                continue
            if target == "_terminals" and "settings" not in allowed_ids:
                continue
            b = QPushButton(label)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                "QPushButton { background: rgba(30, 41, 59, 0.72); color: #CBD5E1; border: 1px solid rgba(148,163,184,0.16); "
                "border-radius: 8px; padding: 5px 12px; font-size: 11.5px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(34, 197, 94, 0.18); color: #86EFAC; border-color: rgba(74,222,128,0.45); }"
            )
            if target == "_pair":
                def _open_pair():
                    from ..widgets.mobile_pairing_dialog import MobilePairingDialog
                    MobilePairingDialog(self.window()).exec()
                b.clicked.connect(_open_pair)
            elif target == "_terminals":
                def _open_terms():
                    mw = self.window()
                    if hasattr(mw, "open_app"):
                        mw.open_app("settings")
                        win = getattr(mw, "_windows", {}).get("settings")
                        if win and hasattr(win.widget(), "tabs"):
                            win.widget().tabs.setCurrentIndex(6)
                b.clicked.connect(_open_terms)
            else:
                b.clicked.connect(lambda _=False, aid=target: self.app_clicked.emit(aid))
            qa_lay.addWidget(b)
        qa_wrap.addWidget(self.qa_bar)
        qa_wrap.addStretch(1)
        outer.addSpacing(10)
        outer.addLayout(qa_wrap)

        outer.addStretch(1)

        # Quiet bottom hint
        hint_row = QHBoxLayout()
        hint_row.addStretch()
        self.hint_lbl = QLabel("Ctrl+T Tile  ·  Ctrl+M Desktop  ·  F11 Fullscreen")
        self.hint_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint_row.addWidget(self.hint_lbl)
        hint_row.addStretch()
        outer.addLayout(hint_row)

    def set_theme(self, theme_name: str):
        self._theme = "dark"
        self.identity_card.setStyleSheet(
            "QFrame#IdentityCard { background: rgba(15, 23, 42, 0.56); border: 1px solid rgba(255, 255, 255, 0.09); border-radius: 12px; }"
        )
        self.glass_panel.setStyleSheet(
            "QFrame#GlassPanel { background: rgba(15, 23, 42, 0.58); border: 1px solid rgba(255, 255, 255, 0.09); border-radius: 20px; }"
        )
        self.panel_title.setStyleSheet(
            "font-size: 12px; font-weight: 600; color: #94A3B8; background: transparent; border: none;"
        )
        self.store_title.setStyleSheet("font-size: 15px; font-weight: 700; color: #F1F5F9; background: transparent; border: none;")
        self.store_sub.setStyleSheet("font-size: 11px; color: #94A3B8; background: transparent; border: none;")
        self.hint_lbl.setStyleSheet(
            "background: transparent; color: rgba(148, 163, 184, 0.72); border: none; font-size: 11px;"
        )
        for ic in self.icons:
            ic.set_text_color("#E2E8F0")
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        # Calm, refined dark slate-navy canvas (zero noisy dots / neon rainbow!)
        base = QLinearGradient(0, 0, w, h)
        base.setColorAt(0.0, QColor("#090F1D"))
        base.setColorAt(0.55, QColor("#0E1729"))
        base.setColorAt(1.0, QColor("#122038"))
        painter.fillRect(self.rect(), base)

        # Two very restrained ambient washes for subtle depth behind glass
        for rx, ry, rr, col in (
            (0.18, 0.14, 0.55, QColor(23, 43, 77, 130)),
            (0.84, 0.88, 0.48, QColor(22, 163, 74, 34)),
        ):
            rad = QRadialGradient(QPointF(w * rx, h * ry), max(w, h) * rr)
            rad.setColorAt(0.0, col)
            rad.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
            painter.fillRect(self.rect(), rad)

        super().paintEvent(event)


class _AppTitleBar(QFrame):
    """Sleek modern draggable titlebar replacing Qt's legacy Windows-95 MDI chrome."""
    def __init__(self, sub: QMdiSubWindow, label: str, icon_name: str, accent: str, dark: bool, on_back):
        super().__init__()
        self._sub = sub
        self._dark = dark
        self._drag_offset = None
        self.setFixedHeight(32)
        self.setStyleSheet(
            "QFrame { background: #11151C; border-bottom: 1px solid #232936; }"
            if dark
            else "QFrame { background: #FFFFFF; border-bottom: 1px solid #E2E8F0; }"
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 0, 6, 0)
        lay.setSpacing(6)

        back_btn = QPushButton("← Desktop")
        back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        back_btn.setFixedHeight(22)
        back_btn.setStyleSheet(
            "QPushButton { background: #1C222D; color: #E2E8F0; border: 1px solid #2E3646; "
            "border-radius: 6px; font-size: 11px; font-weight: 600; padding: 0 9px; }"
            "QPushButton:hover { background: #252D3B; }"
        )
        back_btn.clicked.connect(on_back)
        lay.addWidget(back_btn)

        ico_lbl = QLabel()
        ico_lbl.setFixedSize(18, 18)
        ico_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ico_lbl.setStyleSheet(f"background: {accent}; border-radius: 5px; border: none;")
        ico_lbl.setPixmap(svg_pixmap(icon_name, "#FFFFFF", 11))
        lay.addWidget(ico_lbl)

        win_title = QLabel(label)
        win_title.setStyleSheet(
            f"font-size: 12px; font-weight: 700; color: {'#E2E8F0' if dark else '#172B4D'}; border: none;"
        )
        lay.addWidget(win_title)
        lay.addStretch()

        fg = "#CBD5E1" if dark else "#475569"
        hover_bg = "#213A63" if dark else "#EEF2F6"
        ctrl_css = (
            f"QPushButton {{ background: transparent; border: none; border-radius: 6px; }}"
            f"QPushButton:hover {{ background: {hover_bg}; }}"
        )

        min_btn = QPushButton()
        min_btn.setFixedSize(30, 28)
        min_btn.setIcon(svg_icon("minus", fg, 14))
        min_btn.setToolTip("Minimize")
        min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        min_btn.setStyleSheet(ctrl_css)
        min_btn.clicked.connect(sub.showMinimized)
        lay.addWidget(min_btn)

        self.max_btn = QPushButton()
        self.max_btn.setFixedSize(30, 28)
        self.max_btn.setIcon(svg_icon("square", fg, 13))
        self.max_btn.setToolTip("Maximize / Restore")
        self.max_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.max_btn.setStyleSheet(ctrl_css)
        self.max_btn.clicked.connect(self._toggle_max)
        lay.addWidget(self.max_btn)

        cls_btn = QPushButton()
        cls_btn.setFixedSize(30, 28)
        cls_btn.setIcon(svg_icon("close", fg, 14))
        cls_btn.setToolTip("Close")
        cls_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cls_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 6px; }"
            "QPushButton:hover { background: #DC2626; }"
        )
        cls_btn.clicked.connect(sub.close)
        lay.addWidget(cls_btn)
        self._win_title = win_title
        self._min_btn = min_btn
        self._cls_btn = cls_btn
        self._set_chrome(dark)

    def _set_chrome(self, dark: bool):
        self._dark = dark
        self.setStyleSheet(
            "QFrame { background: #121D30; border-bottom: 1px solid #24344F; }"
            if dark
            else "QFrame { background: #FFFFFF; border-bottom: 1px solid #E2E8F0; }"
        )
        self._win_title.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {'#F8FAFC' if dark else '#172B4D'}; border: none;"
        )
        fg = "#CBD5E1" if dark else "#475569"
        hover_bg = "#213A63" if dark else "#EEF2F6"
        ctrl_css = f"QPushButton {{ background: transparent; border: none; border-radius: 6px; }} QPushButton:hover {{ background: {hover_bg}; }}"
        self._min_btn.setIcon(svg_icon("minus", fg, 14))
        self._min_btn.setStyleSheet(ctrl_css)
        self.max_btn.setIcon(svg_icon("restore" if self._sub.isMaximized() else "square", fg, 13))
        self.max_btn.setStyleSheet(ctrl_css)
        self._cls_btn.setIcon(svg_icon("close", fg, 14))

    def _toggle_max(self):
        fg = "#CBD5E1" if self._dark else "#475569"
        if self._sub.isMaximized():
            self._sub.showNormal()
            self.max_btn.setIcon(svg_icon("square", fg, 13))
        else:
            self._sub.showMaximized()
            self.max_btn.setIcon(svg_icon("restore", fg, 13))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self._sub.isMaximized():
            self._drag_offset = event.globalPosition().toPoint() - self._sub.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton) and not self._sub.isMaximized():
            self._sub.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        self._toggle_max()
        super().mouseDoubleClickEvent(event)


class _SystemHealthDialog(FreeDialog):
    """Live diagnostic popup checking Laptop SQLite, Internet, Backend API, DB, Redis & Printer."""
    def __init__(self, parent, probe_fn, last_report: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("System Health & Connection Status")
        self.setMinimumWidth(460)
        self._probe_fn = probe_fn

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        hdr = QLabel("Live System Health")
        hdr.setStyleSheet("font-size: 16px; font-weight: 800; color: #F1F5F9;")
        lay.addWidget(hdr)

        self.summary_lbl = QLabel("Checking all connections...")
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setStyleSheet(
            "background: #17253D; color: #CBD5E1; border: 1px solid #2A3F63; "
            "border-radius: 8px; padding: 8px 12px; font-size: 12px; font-weight: 600;"
        )
        lay.addWidget(self.summary_lbl)

        self.rows_card = QFrame()
        self.rows_card.setObjectName("SurfaceCard")
        self.rows_lay = QVBoxLayout(self.rows_card)
        self.rows_lay.setContentsMargins(14, 12, 14, 12)
        self.rows_lay.setSpacing(8)
        lay.addWidget(self.rows_card)

        self.ts_lbl = QLabel("")
        self.ts_lbl.setStyleSheet("font-size: 11px; color: #94A3B8;")
        lay.addWidget(self.ts_lbl)

        btns = QHBoxLayout()
        self.recheck_btn = make_btn("Check Now", "PrimaryBtn", self._recheck, icon_name="refresh")
        btns.addWidget(self.recheck_btn)
        btns.addStretch()
        btns.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(btns)

        if last_report:
            self._render(last_report)
        else:
            self._recheck()

    def _recheck(self):
        self.recheck_btn.setEnabled(False)
        self.recheck_btn.setText("Checking...")
        run_async(
            self._probe_fn,
            on_success=lambda rep: (self._render(rep), self.recheck_btn.setEnabled(True), self.recheck_btn.setText("Check Now")),
            on_error=lambda _e: (self.recheck_btn.setEnabled(True), self.recheck_btn.setText("Check Now")),
        )

    def _render(self, rep: dict):
        while self.rows_lay.count():
            it = self.rows_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        overall = rep.get("overall", "warn")
        if overall == "ok":
            self.summary_lbl.setText("● All systems are healthy and ready for billing.")
            self.summary_lbl.setStyleSheet(
                "background: #0D2E20; color: #86EFAC; border: 1px solid #16A34A; "
                "border-radius: 8px; padding: 8px 12px; font-size: 12px; font-weight: 700;"
            )
        elif overall == "warn":
            self.summary_lbl.setText("● Minor warning detected — billing works normally.")
            self.summary_lbl.setStyleSheet(
                "background: #3B2606; color: #FDE68A; border: 1px solid #D97706; "
                "border-radius: 8px; padding: 8px 12px; font-size: 12px; font-weight: 700;"
            )
        else:
            self.summary_lbl.setText("● Backend offline — POS continues safely using local SQLite backup.")
            self.summary_lbl.setStyleSheet(
                "background: #450A0A; color: #FCA5A5; border: 1px solid #DC2626; "
                "border-radius: 8px; padding: 8px 12px; font-size: 12px; font-weight: 700;"
            )

        dot_colors = {"ok": "#4ADE80", "warn": "#FBBF24", "err": "#F87171"}
        for name, state, detail in rep.get("checks", []):
            row = QHBoxLayout()
            col = dot_colors.get(state, "#94A3B8")
            nl = QLabel(f"●  {name}")
            nl.setStyleSheet(f"font-size: 12.5px; font-weight: 700; color: {col}; background: transparent;")
            dl = QLabel(str(detail))
            dl.setStyleSheet("font-size: 12px; color: #E2E8F0; background: transparent;")
            dl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(nl)
            row.addStretch()
            row.addWidget(dl)
            w = QWidget()
            w.setLayout(row)
            self.rows_lay.addWidget(w)

        self.ts_lbl.setText(f"Last checked: {rep.get('checked_at', '—')}  ·  Auto-checks every 20s")


class MainWindow(QMainWindow):
    logout_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME}")
        scr = QApplication.primaryScreen()
        if scr is not None:
            ag = scr.availableGeometry()
            init_w = min(max(int(ag.width() * 0.90), 1024), 1520)
            init_h = min(max(int(ag.height() * 0.88), 640), 920)
            self.resize(init_w, init_h)
            self.move(ag.x() + (ag.width() - init_w) // 2, ag.y() + (ag.height() - init_h) // 2)
        else:
            self.resize(1360, 820)
        self.setMinimumSize(1024, 640)

        self._theme_name = "dark"
        self._open_windows: dict[str, QMdiSubWindow] = {}
        self._task_btns: dict[str, QPushButton] = {}
        self._sub_win_seq = 0

        api.set_unauthorized_handler(lambda: self.logout_requested.emit())

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Subscription alert strip (only when expiring soon / locked)
        self.sub_banner = QFrame()
        sb_lay = QHBoxLayout(self.sub_banner)
        sb_lay.setContentsMargins(16, 6, 16, 6)
        self.sub_banner_lbl = QLabel("")
        sb_lay.addWidget(self.sub_banner_lbl, 1)
        pay_btn = QPushButton("Open Plan && Billing")
        pay_btn.setStyleSheet("QPushButton { background: #2563EB; color: #FFFFFF; border: none; border-radius: 6px; padding: 5px 12px; font-weight: 700; }")
        pay_btn.clicked.connect(lambda: self.open_app("billing"))
        sb_lay.addWidget(pay_btn)
        self.sub_banner.hide()
        root.addWidget(self.sub_banner)

        # Full-screen Desktop Workspace Area (Icons layer + floating native MDI app windows)
        self.mdi_area = QMdiArea()
        self.mdi_area.setViewMode(QMdiArea.ViewMode.SubWindowView)
        self.mdi_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.mdi_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.mdi_area.setBackground(Qt.GlobalColor.transparent)
        self.mdi_area.subWindowActivated.connect(self._on_subwindow_activated)

        # Parent directly to viewport() so icons sit cleanly behind all floating windows
        self.desktop_canvas = _DesktopCanvas(self.mdi_area.viewport())
        self.desktop_canvas.app_clicked.connect(self.open_app)
        self.desktop_canvas.show()
        self.mdi_area.viewport().installEventFilter(self)
        root.addWidget(self.mdi_area, 1)

        # Bottom Native OS Taskbar / Dock Strip (48px)
        self.taskbar = QFrame()
        self.taskbar.setFixedHeight(48)
        tb = QHBoxLayout(self.taskbar)
        tb.setContentsMargins(10, 0, 14, 0)
        tb.setSpacing(6)

        # Start / ExiDash Button
        self.start_btn = QPushButton("  ExiDash")
        self.start_btn.setIcon(svg_icon("grid", "#FFFFFF", 16))
        self.start_btn.setIconSize(QSize(16, 16))
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.setFixedHeight(34)
        self.start_btn.setStyleSheet(
            "QPushButton { background: #16A34A; color: #FFFFFF; border: none; border-radius: 8px; "
            "font-weight: 700; font-size: 12.5px; padding: 0 14px; }"
            "QPushButton:hover { background: #15803D; }"
        )
        self.start_btn.clicked.connect(self._show_start_menu)
        tb.addWidget(self.start_btn)

        # Show Desktop Button
        self.desk_btn = QPushButton()
        self.desk_btn.setIcon(svg_icon("home", "#CBD5E1", 16))
        self.desk_btn.setToolTip("Show Desktop (Ctrl+M)")
        self.desk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.desk_btn.setFixedSize(34, 34)
        self.desk_btn.clicked.connect(self._show_desktop)
        tb.addWidget(self.desk_btn)

        sep = QFrame()
        sep.setFixedSize(1, 24)
        sep.setStyleSheet("background: rgba(148,163,184,0.3); margin: 0 4px;")
        tb.addWidget(sep)

        # Open App Taskbar Pills
        self.task_strip = QHBoxLayout()
        self.task_strip.setSpacing(5)
        tb.addLayout(self.task_strip)
        tb.addStretch()

        # Right System Tray
        self._last_health: dict | None = None
        self.health_btn = QPushButton("● Checking...")
        self.health_btn.setToolTip("Live system status (Backend, Internet, Local DB, Redis, Printer) — click for details")
        self.health_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.health_btn.setFixedHeight(30)
        self.health_btn.setStyleSheet(
            "QPushButton { background: #17253D; color: #CBD5E1; border: 1px solid #2A3F63; "
            "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 700; }"
        )
        self.health_btn.clicked.connect(self._open_health_dialog)
        tb.addWidget(self.health_btn)

        self.printer_btn = QPushButton(" Printer")
        self.printer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.printer_btn.setFixedHeight(30)
        self.printer_btn.clicked.connect(lambda: self.open_app("settings"))
        tb.addWidget(self.printer_btn)

        self.clock_lbl = QLabel("")
        self.clock_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tb.addWidget(self.clock_lbl)

        self.user_btn = QPushButton("Account")
        self.user_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.user_btn.setFixedHeight(30)
        self.user_btn.clicked.connect(self._show_user_menu)
        tb.addWidget(self.user_btn)

        root.addWidget(self.taskbar)

        self._build_menu()
        self._apply_shell_theme()
        self._refresh_meta()
        self._update_printer_tray()
        self._check_subscription_banner()
        self._tick_clock()

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._tick_clock)
        self._clock_timer.start(15000)

        self._hw_timer = QTimer(self)
        self._hw_timer.timeout.connect(self._update_printer_tray)
        self._hw_timer.start(25000)

        self._health_timer = QTimer(self)
        self._health_timer.timeout.connect(self._check_system_health)
        self._health_timer.start(20000)
        QTimer.singleShot(800, self._check_system_health)

    def eventFilter(self, obj, event):
        if obj is self.mdi_area.viewport() and event.type() == event.Type.Resize:
            self.desktop_canvas.setGeometry(self.mdi_area.viewport().rect())
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        self.desktop_canvas.setGeometry(self.mdi_area.viewport().rect())
        self.desktop_canvas.show()
        self.desktop_canvas.lower()

    def _build_menu(self):
        # Hide redundant File/Apps/Window/Help bar — all actions live in Start Menu & desktop icons.
        # Keep key shortcuts registered directly on MainWindow so Ctrl+M / Ctrl+Q / F11 / Ctrl+2..9 work.
        mb = self.menuBar()
        mb.setVisible(False)
        fm = mb.addMenu("File")
        a_desk = QAction("Show Desktop", self)
        a_desk.setShortcut(QKeySequence("Ctrl+M"))
        a_desk.triggered.connect(self._show_desktop)
        self.addAction(a_desk)
        fm.addAction(a_desk)
        fm.addSeparator()
        a_out = QAction("Sign Out", self)
        a_out.triggered.connect(self._sign_out)
        fm.addAction(a_out)
        a_quit = QAction("Quit", self)
        a_quit.setShortcut(QKeySequence("Ctrl+Q"))
        a_quit.triggered.connect(self.close)
        self.addAction(a_quit)
        fm.addAction(a_quit)

        am = mb.addMenu("Apps")
        for aid, label, icon_name, _c1, _c2, sc, _cls, _mx in get_allowed_apps_for_user(load_config().get("user")):
            act = QAction(label, self)
            act.setIcon(svg_icon(icon_name, "#334155", 15))
            if sc:
                act.setShortcut(QKeySequence(sc))
            act.triggered.connect(lambda checked=False, m=aid: self.open_app(m))
            am.addAction(act)

        wm = mb.addMenu("Window")
        a_tile = QAction("Tile Side-by-Side", self)
        a_tile.setShortcut(QKeySequence("Ctrl+T"))
        a_tile.triggered.connect(self.mdi_area.tileSubWindows)
        wm.addAction(a_tile)
        a_cas = QAction("Cascade Windows", self)
        a_cas.triggered.connect(self.mdi_area.cascadeSubWindows)
        wm.addAction(a_cas)
        a_cl = QAction("Close All Windows", self)
        a_cl.triggered.connect(self.mdi_area.closeAllSubWindows)
        wm.addAction(a_cl)
        wm.addSeparator()
        a_fs = QAction("Toggle Fullscreen", self)
        a_fs.setShortcut(QKeySequence("F11"))
        a_fs.triggered.connect(lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())
        wm.addAction(a_fs)

        hm = mb.addMenu("Help")
        a_ab = QAction(f"About {APP_NAME}", self)
        a_ab.triggered.connect(
            lambda: QMessageBox.about(
                self,
                APP_NAME,
                f"<b>{APP_NAME} v{__version__}</b><br><br>"
                "Standalone Desktop Retail Software — click any desktop icon to launch "
                "POS Billing, Inventory & GRN, Products, Barcode Labels, Suppliers, "
                "Customers & Pay Later, Cash & Accounts, Reports, Team, and Billing.<br><br>"
                f"Server: {load_config().get('server_url', '')}",
            )
        )
        hm.addAction(a_ab)

    def _apply_shell_theme(self):
        self._theme_name = "dark"
        self.desktop_canvas.set_theme("dark")
        self.taskbar.setStyleSheet("QFrame { background: #0B0D12; border-top: 1px solid #232936; }")
        self.desk_btn.setStyleSheet("QPushButton { background: #1C222D; border: 1px solid #2E3646; border-radius: 7px; } QPushButton:hover { background: #252D3B; }")
        self.desk_btn.setIcon(svg_icon("home", "#EEF2F6", 16))
        self.clock_lbl.setStyleSheet("color: #A6B0BF; font-size: 11.5px; font-weight: 500; padding: 0 8px;")
        self.user_btn.setStyleSheet("QPushButton { background: #1C222D; color: #EEF2F6; border: 1px solid #2E3646; border-radius: 7px; padding: 0 10px; font-size: 11.5px; font-weight: 500; }")

    def _refresh_meta(self):
        cfg = load_config()
        user = cfg.get("user") or {}
        stores = user.get("registered_stores_details") or []
        sid = cfg.get("active_store_id") or user.get("store")
        active = next((s for s in stores if str(s.get("id")) == str(sid)), None)
        st_name = active.get("name") if active else "My Retail Store"
        self.desktop_canvas.store_title.setText(st_name)
        self.desktop_canvas.store_sub.setText(f"{user.get('name') or 'Owner'} · {user.get('role') or 'ADMIN'}  ·  Click any app icon to open")
        self.user_btn.setText(f"  {(user.get('name') or 'Account').split()[0]}")
        self.user_btn.setIcon(svg_icon("users", "#CBD5E1", 14))

    def _tick_clock(self):
        self.clock_lbl.setText(datetime.now().strftime("%H:%M  ·  %d %b"))

    def _update_printer_tray(self):
        if getattr(self, "_printer_probe_busy", False):
            return
        self._printer_probe_busy = True

        def _probe():
            printers, default_p = list_printers()
            off = get_offline_stats()
            pend = int(off.get("pending_bills") or 0)
            pname = (load_config().get("printer_name") or default_p or (printers[0] if printers else "")).strip()
            p_state, _p_msg = get_printer_connection_status(pname)
            return pname, p_state, pend

        def _apply(res):
            pname, p_state, pend = res
            q_sfx = f" · {pend}Q" if pend else ""
            if p_state == "connected":
                short = pname[:14]
                self.printer_btn.setText(f"  {short}{q_sfx}")
                self.printer_btn.setIcon(svg_icon("printer", "#34D399", 14))
                self.printer_btn.setStyleSheet(
                    "QPushButton { background: #10241A; color: #86EFAC; border: 1px solid #1E4D31; "
                    "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 500; }"
                )
            elif p_state == "disconnected" and pname:
                short = pname[:12]
                self.printer_btn.setText(f"  {short} (Offline){q_sfx}")
                self.printer_btn.setIcon(svg_icon("printer", "#FBBF24", 14))
                self.printer_btn.setStyleSheet(
                    "QPushButton { background: #281D0D; color: #FDE68A; border: 1px solid #593E12; "
                    "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 500; }"
                )
            else:
                self.printer_btn.setText(f"  No Printer{q_sfx}")
                self.printer_btn.setIcon(svg_icon("printer", "#FBBF24", 14))
                self.printer_btn.setStyleSheet(
                    "QPushButton { background: #281D0D; color: #FDE68A; border: 1px solid #593E12; "
                    "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 500; }"
                )

        run_async(
            _probe,
            on_success=_apply,
            on_finished=lambda: setattr(self, "_printer_probe_busy", False),
        )

    def _probe_system_health(self) -> dict:
        checks: list[tuple[str, str, str]] = []
        # 1. Backend /api/health/
        backend_ok = False
        db_ok = False
        cache_ok = False
        latency_ms = 0
        try:
            t0 = time.perf_counter()
            res = api.get("/health/", timeout=4.0)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if isinstance(res, dict) and str(res.get("status", "")).lower() in ("healthy", "ok"):
                backend_ok = True
                comps = res.get("components") or {}
                db_ok = str(comps.get("database", "connected")).lower() == "connected"
                cache_ok = str(comps.get("cache", "connected")).lower() == "connected"
                checks.append(("Backend Server", "ok", f"Online · {latency_ms} ms"))
                checks.append(("Database", "ok" if db_ok else "err", comps.get("database", "connected")))
                checks.append(("Redis Cache", "ok" if cache_ok else "warn", comps.get("cache", "connected")))
            else:
                checks.append(("Backend Server", "warn", "Unexpected response"))
        except Exception:
            checks.append(("Backend Server", "err", "Unreachable (Offline Mode)"))

        # 2. Internet connectivity (non-blocking quick socket probe)
        net_ok = False
        try:
            with socket.create_connection(("1.1.1.1", 443), timeout=1.5):
                net_ok = True
        except OSError:
            net_ok = False
        checks.append(("Internet", "ok" if net_ok else "warn", "Connected" if net_ok else "No Internet (LAN/Local only)"))

        # 3. Local SQLite Offline DB
        pend = 0
        try:
            off = get_offline_stats()
            pend = int(off.get("pending_bills") or 0)
            if pend > 0:
                checks.append(("Local PC Storage", "warn", f"SQLite OK · {pend} bill(s) waiting sync"))
            else:
                checks.append(("Local PC Storage", "ok", "SQLite OK · All synced"))
        except Exception:
            checks.append(("Local PC Storage", "err", "SQLite error"))

        # 4. Bill Printer (checks ACTUAL live USB/LAN hardware, not just saved CUPS queue!)
        try:
            printers, default_p = list_printers()
            pname = (load_config().get("printer_name") or default_p or (printers[0] if printers else "")).strip()
            p_state, p_msg = get_printer_connection_status(pname)
            checks.append(("Bill Printer", "ok" if p_state == "connected" else "warn", p_msg))
        except Exception:
            checks.append(("Bill Printer", "warn", "Check failed"))

        if not backend_ok or (backend_ok and not db_ok):
            overall = "err"
        elif any(st != "ok" for _, st, _ in checks):
            overall = "warn"
        else:
            overall = "ok"

        return {"overall": overall, "checks": checks, "checked_at": datetime.now().strftime("%H:%M:%S")}

    def _apply_health_badge(self, rep: dict):
        self._last_health = rep
        ov = rep.get("overall", "warn")
        if ov == "ok":
            self.health_btn.setText("● All OK")
            self.health_btn.setStyleSheet(
                "QPushButton { background: #0D3324; color: #86EFAC; border: 1px solid #16A34A; "
                "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 700; }"
                "QPushButton:hover { background: #14532D; color: #FFFFFF; }"
            )
        elif ov == "warn":
            self.health_btn.setText("● Check")
            self.health_btn.setStyleSheet(
                "QPushButton { background: #3B2606; color: #FDE68A; border: 1px solid #D97706; "
                "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 700; }"
                "QPushButton:hover { background: #4E3308; color: #FFFFFF; }"
            )
        else:
            self.health_btn.setText("● Offline")
            self.health_btn.setStyleSheet(
                "QPushButton { background: #450A0A; color: #FCA5A5; border: 1px solid #DC2626; "
                "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 700; }"
                "QPushButton:hover { background: #7F1D1D; color: #FFFFFF; }"
            )

    def _check_system_health(self):
        run_async(self._probe_system_health, on_success=self._apply_health_badge, on_error=lambda _e: None)
        cfg = load_config()
        sid = cfg.get("active_store_id")
        if sid and cfg.get("access_token"):
            import socket
            run_async(
                api.post,
                on_success=lambda _r: None,
                on_error=lambda _e: None,
                path="/orders/terminals/heartbeat/",
                json_body={
                    "store_id": sid,
                    "terminal_id": cfg.get("terminal_id") or "",
                    "counter_name": cfg.get("terminal_name") or "Counter 1",
                    "device_fingerprint": socket.gethostname(),
                },
            )

    def _open_health_dialog(self):
        dlg = _SystemHealthDialog(self, self._probe_system_health, last_report=self._last_health)
        dlg.exec()
        self._check_system_health()

    def _check_subscription_banner(self):
        sub = (load_config().get("user") or {}).get("subscription") or {}
        if not sub:
            self.sub_banner.hide()
            return
        if sub.get("is_locked"):
            self.sub_banner.setStyleSheet("background: #450A0A; border-bottom: 1px solid #991B1B;")
            self.sub_banner_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #FCA5A5;")
            self.sub_banner_lbl.setText("Workspace paused — renew your plan to continue billing.")
            self.sub_banner.show()
        elif sub.get("is_expiring_soon"):
            days = max(0, int(sub.get("days_left") or 0))
            self.sub_banner.setStyleSheet("background: #3B2606; border-bottom: 1px solid #92400E;")
            self.sub_banner_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #FDE68A;")
            self.sub_banner_lbl.setText(f"Trial/plan ends in {days} day(s) — zero auto-charge.")
            self.sub_banner.show()
        else:
            self.sub_banner.hide()

    # ── Multi-Window App Launcher Logic ──────────────────────────────────────
    def open_app(self, app_id: str, settings_tab: int | None = None):
        if app_id == "billing":
            app_id = "settings"
            settings_tab = 5
        if app_id not in APP_MAP:
            return
        allowed_ids = {a[0] for a in get_allowed_apps_for_user(load_config().get("user"))}
        if app_id not in allowed_ids:
            QMessageBox.warning(self, "Access Restricted", "Your role does not have permission to open this application.")
            return
        # If already open, restore & focus!
        existing = self._open_windows.get(app_id)
        if existing is not None:
            if existing.isMinimized():
                existing.showNormal()
            self.mdi_area.setActiveSubWindow(existing)
            existing.raise_()
            w = existing.widget()
            sm = w.findChild(SettingsModule) if w else None
            if sm and settings_tab is not None:
                sm.open_billing_tab() if settings_tab == 5 else sm.tabs.setCurrentIndex(settings_tab)
            pos_w = w.findChild(PosBillingModule) if w else None
            if pos_w and hasattr(pos_w, "on_show"):
                pos_w.on_show()
            return

        _id, label, icon_name, c1, _c2, _sc, cls, start_max = APP_MAP[app_id]
        inner_widget = cls()

        # Frameless modern subwindow (removes ugly legacy Qt _/□/× titlebar buttons!)
        sub = QMdiSubWindow()
        sub.setWindowFlags(Qt.WindowType.SubWindow | Qt.WindowType.FramelessWindowHint)
        sub.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        sub.setMinimumSize(580, 420)
        sub.setWindowTitle(label)
        sub.setWindowIcon(svg_icon(icon_name, c1, 16))

        shell_w = QWidget()
        shell_w.setObjectName("AppWinShell")
        shell_w.setStyleSheet(
            "QWidget#AppWinShell { background-color: #0E1116; border: 1px solid #232936; }"
            if self._theme_name == "dark"
            else "QWidget#AppWinShell { background-color: #F5F7FA; border: 1px solid #CBD5E1; }"
        )
        sw_lay = QVBoxLayout(shell_w)
        sw_lay.setContentsMargins(0, 0, 0, 0)
        sw_lay.setSpacing(0)

        win_bar = _AppTitleBar(
            sub,
            label,
            icon_name,
            c1,
            self._theme_name == "dark",
            on_back=lambda: (sub.showMinimized(), self._show_desktop()),
        )
        sw_lay.addWidget(win_bar)
        sw_lay.addWidget(inner_widget, 1)
        sub.setWidget(shell_w)

        # Smart responsive sizing clamped cleanly inside desktop viewport
        area = self.mdi_area.viewport().rect()
        avail_w = max(area.width() - 32, 600)
        avail_h = max(area.height() - 28, 440)
        w_sz = min(avail_w, max(900, int(area.width() * 0.92)), 1380)
        h_sz = min(avail_h, max(540, int(area.height() * 0.90)), 840)
        sub.resize(w_sz, h_sz)
        offset = (self._sub_win_seq % 5) * 28
        self._sub_win_seq += 1
        sub.move(max(12, (area.width() - w_sz) // 2 + offset - 40), max(10, (area.height() - h_sz) // 2 + offset - 20))

        self.mdi_area.addSubWindow(sub)
        self._open_windows[app_id] = sub
        self._add_taskbar_pill(app_id, label, icon_name, sub)

        sub.destroyed.connect(lambda: self._cleanup_window(app_id))
        if start_max:
            sub.showMaximized()
        else:
            sub.show()
        self.mdi_area.setActiveSubWindow(sub)

        if hasattr(inner_widget, "on_show"):
            inner_widget.on_show()
        if settings_tab is not None and isinstance(inner_widget, SettingsModule):
            inner_widget.open_billing_tab() if settings_tab == 5 else inner_widget.tabs.setCurrentIndex(settings_tab)

    # Keep backwards-compatible alias used elsewhere
    def switch_module(self, mod_id: str):
        if mod_id == "launcher":
            self._show_desktop()
        else:
            self.open_app(mod_id)

    def _add_taskbar_pill(self, app_id: str, label: str, icon_name: str, sub: QMdiSubWindow):
        pill = QFrame()
        pill.setFixedHeight(32)
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(6, 0, 4, 0)
        pl.setSpacing(2)

        btn = QPushButton(f" {label.replace('&', '&&')}")
        btn.setIcon(svg_icon(icon_name, "#FFFFFF", 14))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(28)
        btn.setStyleSheet(
            "QPushButton { background: transparent; color: #F1F5F9; border: none; "
            "padding: 0 4px 0 4px; font-size: 11.5px; font-weight: 600; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        btn.clicked.connect(lambda: self._toggle_taskbar_window(sub))

        close_b = QPushButton("×")
        close_b.setToolTip(f"Close {label}")
        close_b.setCursor(Qt.CursorShape.PointingHandCursor)
        close_b.setFixedSize(20, 20)
        close_b.setStyleSheet(
            "QPushButton { background: transparent; color: #CBD5E1; "
            "border: none; border-radius: 5px; font-size: 13px; font-weight: 700; padding: 0; }"
            "QPushButton:hover { background: rgba(239,68,68,0.55); color: #FFFFFF; }"
        )
        close_b.clicked.connect(lambda: self._close_taskbar_window(app_id, sub))

        pl.addWidget(btn)
        pl.addWidget(close_b)
        self._task_btns[app_id] = pill
        self.task_strip.addWidget(pill)
        self._style_task_pills(app_id)

    def _auto_hold_pos_bill(self, reason: str = "Auto-saved on close"):
        sub = self._open_windows.get("pos")
        if sub is None:
            return
        try:
            w = sub.widget()
            pos = w if isinstance(w, PosBillingModule) else (w.findChild(PosBillingModule) if w else None)
            if pos is not None and hasattr(pos, "auto_hold_if_needed"):
                pos.auto_hold_if_needed(reason)
        except RuntimeError:
            pass

    def _close_taskbar_window(self, app_id: str, sub: QMdiSubWindow):
        if app_id == "pos":
            self._auto_hold_pos_bill("Auto-saved when POS closed")
        try:
            sub.close()
        except RuntimeError:
            pass
        self._cleanup_window(app_id)

    def _toggle_taskbar_window(self, sub: QMdiSubWindow):
        if self.mdi_area.activeSubWindow() is sub and not sub.isMinimized():
            sub.showMinimized()
        else:
            if sub.isMinimized():
                sub.showNormal()
            self.mdi_area.setActiveSubWindow(sub)
            sub.raise_()

    def _on_subwindow_activated(self, sub):
        active_id = None
        for aid, sw in self._open_windows.items():
            if sw is sub:
                active_id = aid
                break
        self._style_task_pills(active_id)

    def _style_task_pills(self, active_id: str | None):
        for aid, pill in self._task_btns.items():
            btns = pill.findChildren(QPushButton)
            main_b = btns[0] if btns else None
            close_b = btns[1] if len(btns) > 1 else None
            if aid == active_id:
                pill.setStyleSheet(
                    "QFrame { background: #0D3324; border: 1px solid #4ADE80; "
                    "border-bottom: 2px solid #4ADE80; border-radius: 8px; }"
                )
                if main_b:
                    main_b.setStyleSheet(
                        "QPushButton { background: transparent; color: #FFFFFF; border: none; "
                        "padding: 0 4px 0 4px; font-size: 11.5px; font-weight: 700; }"
                    )
                if close_b:
                    close_b.setStyleSheet(
                        "QPushButton { background: transparent; color: #A7F3D0; border: none; "
                        "border-radius: 5px; font-size: 13px; font-weight: 700; padding: 0; }"
                        "QPushButton:hover { background: rgba(239,68,68,0.65); color: #FFFFFF; }"
                    )
            else:
                pill.setStyleSheet(
                    "QFrame { background: #1C222D; border: 1px solid #2E3646; border-radius: 8px; }"
                    "QFrame:hover { background: #252D3B; border-color: #3D4759; }"
                )
                if main_b:
                    main_b.setStyleSheet(
                        "QPushButton { background: transparent; color: #E2E8F0; border: none; "
                        "padding: 0 4px 0 4px; font-size: 11.5px; font-weight: 600; }"
                        "QPushButton:hover { color: #FFFFFF; }"
                    )
                if close_b:
                    close_b.setStyleSheet(
                        "QPushButton { background: transparent; color: #94A3B8; border: none; "
                        "border-radius: 5px; font-size: 13px; font-weight: 700; padding: 0; }"
                        "QPushButton:hover { background: rgba(239,68,68,0.65); color: #FFFFFF; }"
                    )

    def _cleanup_window(self, app_id: str):
        self._open_windows.pop(app_id, None)
        pill = self._task_btns.pop(app_id, None)
        if pill is not None:
            pill.hide()
            self.task_strip.removeWidget(pill)
            pill.setParent(None)
            pill.deleteLater()

    def _show_desktop(self):
        for sw in self._open_windows.values():
            sw.showMinimized()
        self.mdi_area.setActiveSubWindow(None)
        self._style_task_pills(None)

    def _show_start_menu(self):
        menu = QMenu(self)
        for aid, label, icon_name, _c1, _c2, _sc, _cls, _mx in get_allowed_apps_for_user(load_config().get("user")):
            act = menu.addAction(svg_icon(icon_name, "#94A3B8", 15), label.replace("&", "&&"))
            act.triggered.connect(lambda checked=False, m=aid: self.open_app(m))
        menu.addSeparator()
        menu.addAction("Tile Open Windows", self.mdi_area.tileSubWindows)
        menu.addAction("Show Desktop", self._show_desktop)
        menu.addAction("Close All Open Tabs", self.mdi_area.closeAllSubWindows)
        menu.addSeparator()
        menu.addAction("Sign Out", self._sign_out)
        menu.addAction("Quit ExiDash", self.close)
        pos = self.start_btn.mapToGlobal(self.start_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)

    def _show_user_menu(self):
        menu = QMenu(self)
        menu.addAction("Account && Security", lambda: self.open_app("settings", settings_tab=4))
        menu.addAction("Plan && Billing", lambda: self.open_app("settings", settings_tab=5))
        menu.addSeparator()
        menu.addAction("Sign Out", self._sign_out)
        pos = self.user_btn.mapToGlobal(self.user_btn.rect().topRight())
        pos.setX(pos.x() - menu.sizeHint().width())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)

    def closeEvent(self, event):
        self._auto_hold_pos_bill("Auto-saved when app closed")
        try:
            from ..api_client import api
            api.close()
        except Exception:
            pass
        super().closeEvent(event)

    def _sign_out(self):
        self._auto_hold_pos_bill("Auto-saved on sign out")
        clear_session()
        self.mdi_area.closeAllSubWindows()
        self.logout_requested.emit()
