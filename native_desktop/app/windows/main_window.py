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
from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QKeySequence, QLinearGradient, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMdiArea,
    QMdiSubWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__, get_app_icon_path
from ..api_client import api
from ..config import clear_session, load_config, save_config, update_offline_lease
from ..hardware import get_offline_stats, get_printer_connection_status, list_printers
from ..widgets.mobile_pairing_dialog import MobilePairingDialog
from ..widgets.terminal_manager import TerminalManagerDialog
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
from ..widgets.animations import (
    animate_subwindow_close,
    animate_subwindow_open,
    fade_in_widget,
    install_smooth_transitions,
    is_valid_widget,
    prime_hidden_fade,
)
from ..widgets.common import FreeDialog, make_btn, show_error, show_info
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
    "INVENTORY_MANAGER": {"inventory", "products", "barcodes", "suppliers"},
    "ACCOUNTANT": {"finance", "reports", "sales", "customers", "suppliers"},
    "STORE_SUPERVISOR": {"pos", "sales", "customers", "offers", "inventory", "products", "barcodes", "finance"},
    "CATALOG_MANAGER": {"products", "barcodes", "offers"},
}


def get_allowed_apps_for_user(user: dict | None) -> list:
    if not user:
        return []
    if user.get("is_superuser"):
        return DESKTOP_APPS
    role = str(user.get("role") or "").upper().strip()
    if role in ("ADMIN", "CEO", "MANAGER"):
        return DESKTOP_APPS
    allowed = ROLE_ALLOWED_APPS.get(role)
    if not allowed:
        # Fail-closed: unknown/unmapped roles never inherit ADMIN access
        return []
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
        badge = QLabel()
        badge.setFixedSize(36, 36)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_path = get_app_icon_path()
        if icon_path:
            badge.setPixmap(
                QPixmap(str(icon_path)).scaled(
                    36, 36, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
            badge.setStyleSheet("background: transparent; border: none;")
        else:
            badge.setText("F")
            badge.setStyleSheet(
                "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0F172A, stop:1 #16A34A); "
                "color: #FFFFFF; border-radius: 10px; font-size: 18px; font-weight: 800;"
            )
        ic_lay.addWidget(badge)
        tl = QVBoxLayout()
        tl.setSpacing(1)
        self.store_title = QLabel("My Retail Store")
        self.store_sub = QLabel("FinovaPOS Desktop")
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

        gp_lay = QVBoxLayout(self.glass_panel)
        gp_lay.setContentsMargins(32, 26, 32, 26)
        gp_lay.setSpacing(10)

        visible_apps = get_allowed_apps_for_user(load_config().get("user"))
        self.panel_title = QLabel("Applications")
        self.panel_title.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.panel_title.setContentsMargins(10, 0, 0, 4)
        gp_lay.addWidget(self.panel_title)

        self._icon_grid = QGridLayout()
        self._icon_grid.setHorizontalSpacing(14)
        self._icon_grid.setVerticalSpacing(12)
        gp_lay.addLayout(self._icon_grid)
        self.refresh_apps()
        grid_wrap.addWidget(self.glass_panel)
        grid_wrap.addStretch(1)
        outer.addLayout(grid_wrap)

        outer.addStretch(1)

        # Quiet bottom hint
        hint_row = QHBoxLayout()
        hint_row.addStretch()
        self.hint_lbl = QLabel("Ctrl+T Tile  ·  Ctrl+M Desktop  ·  F11 Fullscreen")
        self.hint_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint_row.addWidget(self.hint_lbl)
        hint_row.addStretch()
        outer.addLayout(hint_row)

    def refresh_apps(self):
        """Rebuild desktop app tiles cleanly for the currently signed-in staff role (used on startup & Ctrl+L switch)."""
        while self._icon_grid.count():
            item = self._icon_grid.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self.icons.clear()
        visible_apps = get_allowed_apps_for_user(load_config().get("user"))
        for idx, (aid, label, icon_name, c1, c2, sc, _cls, _max) in enumerate(visible_apps):
            icon_w = _DesktopIcon(aid, label, icon_name, c1, c2, sc)
            icon_w.launched.connect(self.app_clicked.emit)
            icon_w.set_text_color("#E2E8F0")
            self.icons.append(icon_w)
            self._icon_grid.addWidget(icon_w, idx // 4, idx % 4)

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

        # Midnight Slate Navy canvas (calm charcoal-blue depth with restrained emerald wash)
        base = QLinearGradient(0, 0, w, h)
        base.setColorAt(0.0, QColor("#0B1220"))
        base.setColorAt(0.55, QColor("#0F172A"))
        base.setColorAt(1.0, QColor("#17253D"))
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
    def __init__(self, sub: QMdiSubWindow, label: str, icon_name: str, accent: str, dark: bool, on_back, on_minimize=None, on_close=None):
        super().__init__()
        self._sub = sub
        self._dark = dark
        self._drag_offset = None
        self.setFixedHeight(32)
        self.setStyleSheet(
            "QFrame { background: #0B1220; border-bottom: 1px solid #334155; }"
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
            "QPushButton { background: #1E293B; color: #F8FAFC; border: 1px solid #334155; "
            "border-radius: 6px; font-size: 11px; font-weight: 600; padding: 0 9px; }"
            "QPushButton:hover { background: #273549; border-color: #475569; }"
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
        min_btn.clicked.connect(on_minimize or sub.hide)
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
        cls_btn.clicked.connect(on_close or sub.close)
        lay.addWidget(cls_btn)
        self._win_title = win_title
        self._min_btn = min_btn
        self._cls_btn = cls_btn
        self._set_chrome(dark)

    def _set_chrome(self, dark: bool):
        self._dark = dark
        self.setStyleSheet(
            "QFrame { background: #0B1220; border-bottom: 1px solid #334155; }"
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
            self.summary_lbl.setText("● Cloud offline — POS continues safely using local offline storage.")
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


class _MainWindowTitleBar(QFrame):
    """Sleek 36px frameless Midnight Slate titlebar matching the Welcome/Login screen.
    Supports native OS drag (startSystemMove on Windows/X11/Wayland), double-click maximize/restore,
    and clean Minimize / Maximize / Close controls.
    """

    def __init__(self, win: QMainWindow):
        super().__init__(win)
        self._win = win
        self._drag_offset: QPoint | None = None
        self.setObjectName("MainTitleBar")
        self.setFixedHeight(36)
        self.setStyleSheet(
            "QFrame#MainTitleBar { background-color: #09101C; border-bottom: 1px solid rgba(255, 255, 255, 16); }"
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 8, 0)
        lay.setSpacing(8)

        ico = QLabel()
        ico.setFixedSize(18, 18)
        icon_path = get_app_icon_path()
        if icon_path:
            ico.setPixmap(
                QPixmap(str(icon_path)).scaled(
                    18, 18, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
            ico.setStyleSheet("background: transparent; border: none;")
        else:
            ico.setText("F")
            ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ico.setStyleSheet("background: #16A34A; color: #FFF; border-radius: 4px; font-size: 11px; font-weight: 700;")
        lay.addWidget(ico)

        brand_lbl = QLabel(APP_NAME)
        brand_lbl.setStyleSheet("color: #F1F5F9; font-size: 12.2px; font-weight: 600; background: transparent; border: none;")
        lay.addWidget(brand_lbl)

        self._store_lbl = QLabel("")
        self._store_lbl.setStyleSheet("color: #64748B; font-size: 11.8px; font-weight: 500; background: transparent; border: none;")
        lay.addWidget(self._store_lbl)

        lay.addStretch(1)

        ctrl_css = (
            "QPushButton { background: transparent; color: #94A3B8; border: none; border-radius: 6px; "
            "font-size: 13px; font-weight: 600; padding: 0; }"
            "QPushButton:hover { background: #1E293B; color: #F8FAFC; }"
        )

        min_btn = QPushButton("—")
        min_btn.setToolTip("Minimize")
        min_btn.setFixedSize(30, 26)
        min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        min_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        min_btn.setStyleSheet(ctrl_css)
        min_btn.clicked.connect(win.showMinimized)
        lay.addWidget(min_btn)

        self.max_btn = QPushButton()
        self.max_btn.setToolTip("Maximize / Restore")
        self.max_btn.setFixedSize(30, 26)
        self.max_btn.setIcon(svg_icon("square", "#94A3B8", 12))
        self.max_btn.setIconSize(QSize(12, 12))
        self.max_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.max_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.max_btn.setStyleSheet(ctrl_css)
        self.max_btn.clicked.connect(self.toggle_maximize)
        lay.addWidget(self.max_btn)

        close_btn = QPushButton("×")
        close_btn.setToolTip("Close FinovaPOS")
        close_btn.setFixedSize(30, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; border-radius: 6px; "
            "font-size: 16px; font-weight: 600; padding: 0; }"
            "QPushButton:hover { background: #DC2626; color: #FFFFFF; }"
        )
        close_btn.clicked.connect(win.close)
        lay.addWidget(close_btn)

    def set_store_name(self, name: str):
        clean = str(name or "").strip()
        self._store_lbl.setText(f"·  {clean}" if clean else "")

    def sync_max_icon(self):
        is_max = self._win.isMaximized() or self._win.isFullScreen()
        self.max_btn.setIcon(svg_icon("restore" if is_max else "square", "#94A3B8", 12))

    def toggle_maximize(self):
        if self._win.isFullScreen():
            self._win.showNormal()
        elif self._win.isMaximized():
            self._win.showNormal()
        else:
            self._win.showMaximized()
        self.sync_max_icon()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            wh = self._win.windowHandle()
            if wh is not None and wh.startSystemMove():
                event.accept()
                return
            if not self._win.isMaximized() and not self._win.isFullScreen():
                self._drag_offset = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._win.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    logout_requested = Signal()
    _RESIZE_MARGIN = 6

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME}")
        # Frameless native desktop window with matching Midnight Slate custom titlebar
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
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
        self._sub_lock_shown = False

        api.set_unauthorized_handler(lambda: self.logout_requested.emit())
        api.set_subscription_locked_handler(lambda msg, _data: self._handle_subscription_locked(msg))

        central = QWidget()
        central.setObjectName("MainWindowFrame")
        central.setStyleSheet("QWidget#MainWindowFrame { background-color: #09101C; border: 1px solid #2A3B55; }")
        self._central_frame = central
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)
        self._root_lay = root

        # Sleek 36px Midnight Slate Custom Titlebar (matches Welcome/Login screen!)
        self._main_titlebar = _MainWindowTitleBar(self)
        root.addWidget(self._main_titlebar)

        # Subscription alert strip (only when expiring soon / locked)
        self.sub_banner = QFrame()
        sb_lay = QHBoxLayout(self.sub_banner)
        sb_lay.setContentsMargins(16, 6, 16, 6)
        self.sub_banner_lbl = QLabel("")
        sb_lay.addWidget(self.sub_banner_lbl, 1)
        pay_btn = QPushButton("Open Plan && Billing")
        pay_btn.setStyleSheet("QPushButton { background: #2563EB; color: #FFFFFF; border: none; border-radius: 6px; padding: 5px 12px; font-weight: 700; }")
        pay_btn.clicked.connect(lambda: self.open_app("settings", settings_tab="billing"))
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

        # Start / FinovaPOS Button
        self.start_btn = QPushButton("  FinovaPOS")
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

        self.counter_btn = QPushButton(f" {load_config().get('terminal_name') or 'Counter 1'}")
        self.counter_btn.setToolTip("Billing Counter (Multi-POS) — click to switch or manage counters (up to 5 PCs)")
        self.counter_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.counter_btn.setFixedHeight(30)
        self.counter_btn.setStyleSheet(
            "QPushButton { background: #17253D; color: #93C5FD; border: 1px solid #2A3F63; "
            "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #1F3354; }"
        )
        self.counter_btn.clicked.connect(self._open_terminal_manager)
        tb.addWidget(self.counter_btn)

        self.scanner_btn = QPushButton(" Scanner")
        self.scanner_btn.setIcon(svg_icon("barcode", "#4ADE80", 14))
        self.scanner_btn.setToolTip("Barcode Gun, Focus Lock & Store App Wireless Scanner — click to manage")
        self.scanner_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scanner_btn.setFixedHeight(30)
        self.scanner_btn.setStyleSheet(
            "QPushButton { background: #0D2E20; color: #86EFAC; border: 1px solid #166534; "
            "border-radius: 7px; padding: 0 9px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #144330; }"
        )
        self.scanner_btn.clicked.connect(self._show_scanner_tray_menu)
        tb.addWidget(self.scanner_btn)

        self.printer_btn = QPushButton(" Printer")
        self.printer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.printer_btn.setFixedHeight(30)
        self.printer_btn.clicked.connect(lambda: self.open_app("settings", settings_tab="printers"))
        tb.addWidget(self.printer_btn)

        self.kb_btn = QPushButton(" Keyboard")
        self.kb_btn.setIcon(svg_icon("keyboard", "#93C5FD", 15))
        self.kb_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.kb_btn.setToolTip("Open / Hide Touch Keyboard & Numpad (physical keyboard always works)")
        self.kb_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.kb_btn.setFixedHeight(30)
        self.kb_btn.setStyleSheet(
            "QPushButton { background: #17253D; color: #E2E8F0; border: 1px solid #2A3F63; "
            "border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: #1F3354; color: #FFFFFF; }"
        )
        self.kb_btn.clicked.connect(self._toggle_touch_keyboard)
        tb.addWidget(self.kb_btn)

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
        self._clock_timer.start(30000)

        self._hw_timer = QTimer(self)
        self._hw_timer.timeout.connect(self._update_printer_tray)
        self._hw_timer.start(60000)

        self._health_timer = QTimer(self)
        self._health_timer.timeout.connect(self._check_system_health)
        self._health_timer.start(60000)
        QTimer.singleShot(1200, self._check_system_health)

        self._heartbeat_timer = QTimer(self)
        self._heartbeat_timer.timeout.connect(self._send_terminal_heartbeat)
        self._heartbeat_timer.start(45000)
        QTimer.singleShot(1800, self._send_terminal_heartbeat)

        if load_config().get("show_quick_setup_guide"):
            QTimer.singleShot(900, self._open_quick_setup_guide)

    def _open_quick_setup_guide(self):
        import re as _re
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        save_config({"show_quick_setup_guide": False})
        cfg = load_config()
        guide_url = str(cfg.get("setup_guide_url") or f"{api.server_root().rstrip('/')}/setup-guide")
        wa_raw = str(cfg.get("support_whatsapp") or cfg.get("support_phone") or "")
        phone_raw = str(cfg.get("support_phone") or "")
        email_raw = str(cfg.get("support_email") or "")
        hours_raw = str(cfg.get("support_hours") or "Mon–Sat, 9:00 AM – 8:00 PM IST")

        dlg = FreeDialog(self)
        dlg.setWindowTitle("Quick Store Setup Guide & Live Video-Call Help")
        dlg.setFixedWidth(560)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        intro = QLabel(
            "Welcome aboard! Follow these quick steps to get your counter ready in under 5 minutes, "
            "or contact our team for a free live video-call setup."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("font-size: 12.5px; color: #CBD5E1;")
        lay.addWidget(intro)

        def _jump(app_id: str, tab_idx: int | None = None):
            dlg.accept()
            self.open_app(app_id, settings_tab=tab_idx)

        steps_data = [
            ("1. Store Profile, Business Type & Country", "Set Store Name, Type, Country/Dial Code, Currency, GSTIN & UPI ID", "Open Store Profile", lambda: _jump("settings", "store")),
            ("2. Bill Printer & Mobile Barcode Scanner", "Pick 58/80mm printer & pair Android Store App wireless scanner via QR", "Open Printers", lambda: _jump("settings", "printers")),
            ("3. Add Products & Opening Stock", "Scan barcodes or add loose items with MRP, cost & stock", "Open Products", lambda: _jump("products")),
        ]
        for st_title, st_desc, btn_txt, cb in steps_data:
            row_f = QFrame()
            row_f.setStyleSheet("QFrame { background: #162033; border: 1px solid #2A3B57; border-radius: 10px; }")
            rl = QHBoxLayout(row_f)
            rl.setContentsMargins(14, 10, 12, 10)
            vl = QVBoxLayout()
            vl.setSpacing(2)
            t = QLabel(st_title); t.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #F8FAFC; background: transparent; border: none;")
            d = QLabel(st_desc); d.setWordWrap(True); d.setStyleSheet("font-size: 11.5px; color: #94A3B8; background: transparent; border: none;")
            vl.addWidget(t); vl.addWidget(d)
            rl.addLayout(vl, 1)
            rl.addWidget(make_btn(btn_txt, "DarkBtn", cb))
            lay.addWidget(row_f)

        help_box = QFrame()
        help_box.setStyleSheet("QFrame { background: #0D261E; border: 1px solid #166534; border-radius: 10px; }")
        hl = QVBoxLayout(help_box)
        hl.setContentsMargins(14, 12, 14, 12)
        hl.setSpacing(6)
        ht = QLabel("Need Help? Free Live Video-Call Setup!")
        ht.setStyleSheet("font-size: 13px; font-weight: 700; color: #86EFAC; background: transparent; border: none;")
        hm = QLabel(
            "Unable to configure Settings or printers yourself? Reach out and our team will set up your entire shop live on video call."
        )
        hm.setWordWrap(True)
        hm.setStyleSheet("font-size: 11.5px; color: #D1FAE5; background: transparent; border: none;")
        c_parts = [p for p in (
            f"Phone: {phone_raw}" if phone_raw else "",
            f"WhatsApp: {wa_raw}" if wa_raw else "",
            f"Email: {email_raw}" if email_raw else "",
            f"Hours: {hours_raw}",
        ) if p]
        hc = QLabel("  ·  ".join(c_parts))
        hc.setWordWrap(True)
        hc.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #E2E8F0; background: transparent; border: none;")
        hl.addWidget(ht); hl.addWidget(hm); hl.addWidget(hc)

        hb = QHBoxLayout(); hb.setSpacing(8)
        hb.addWidget(make_btn("Open Website Setup Guide ↗", "DarkBtn", lambda: QDesktopServices.openUrl(QUrl(guide_url))))

        def _open_wa():
            digits = _re.sub(r"\D+", "", wa_raw)
            if digits:
                QDesktopServices.openUrl(QUrl(f"https://wa.me/{digits}?text=Hi%20FinovaPOS%20Team%2C%20please%20help%20me%20with%20live%20video-call%20setup."))
            else:
                QDesktopServices.openUrl(QUrl(guide_url))

        hb.addWidget(make_btn("Contact for Video Setup ↗", "PrimaryBtn", _open_wa))
        hl.addLayout(hb)
        lay.addWidget(help_box)

        foot = QHBoxLayout()
        foot.addStretch()
        foot.addWidget(make_btn("Got it — Go to Desktop", "DarkBtn", dlg.accept))
        lay.addLayout(foot)
        dlg.exec()

    def _handle_subscription_locked(self, message: str):
        self.sub_banner_lbl.setText(f"⚠ {message or 'Subscription expired or suspended. Renew to continue billing.'}")
        self.sub_banner.setStyleSheet("QFrame { background: #7F1D1D; color: #FEE2E2; }")
        self.sub_banner.show()
        if not self._sub_lock_shown:
            self._sub_lock_shown = True
            self.open_app("settings", settings_tab="billing")

    def _show_scanner_tray_menu(self):
        """Quick taskbar tray menu for Barcode Gun, Focus Lock, and Mobile Scanner Pairing."""
        menu = QMenu(self)
        pos_w = None
        sub = self._open_windows.get("pos")
        if sub is not None:
            w = sub.widget()
            pos_w = w if isinstance(w, PosBillingModule) else (w.findChild(PosBillingModule) if w else None)

        if pos_w is not None:
            focus_on = bool(pos_w.focus_mode_btn.isChecked())
            act_f = menu.addAction(f"{'✓ ' if focus_on else '○ '}Auto-Focus Scan Box ({'ON' if focus_on else 'OFF'})")
            act_f.triggered.connect(lambda: pos_w._set_focus_mode(not focus_on))
            gun_txt = pos_w.gun_pill.text() or "Gun: Ready"
            app_txt = pos_w.store_app_pill.text() or "App: Ready"
            menu.addAction(f"{gun_txt}  ·  {app_txt}", pos_w._open_scanner_dialog)
            menu.addSeparator()

        menu.addAction("Pair Mobile Scanner (QR / OTP)", lambda: MobilePairingDialog(self).exec())
        menu.addAction("Hardware & Printer Settings", lambda: self.open_app("settings", settings_tab="printers"))
        pos = self.scanner_btn.mapToGlobal(self.scanner_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)

    def _open_terminal_manager(self):
        dlg = TerminalManagerDialog(self)
        dlg.terminal_changed.connect(
            lambda t: self.counter_btn.setText(f" {t.get('name') or 'Counter 1'}")
        )
        dlg.exec()
        self.counter_btn.setText(f" {load_config().get('terminal_name') or 'Counter 1'}")

    def _send_terminal_heartbeat(self):
        cfg = load_config()
        if not cfg.get("access_token"):
            return

        def ping():
            return api.post(
                "/orders/terminals/heartbeat/",
                json_body={
                    "terminal_id": cfg.get("terminal_id") or "POS-001",
                    "counter_name": cfg.get("terminal_name") or "Counter 1",
                    "device_fingerprint": cfg.get("device_id") or "",
                },
                timeout=8.0,
            )

        def on_ok(res):
            if not isinstance(res, dict):
                return
            if res.get("locked_out") or res.get("force_logout"):
                msg = res.get("detail") or res.get("message") or "This terminal session was locked or logged out by an administrator."
                show_error(self, "Terminal Session Locked", str(msg))
                self._sign_out()
                return
            if res.get("session_conflict"):
                msg = res.get("detail") or "Another device took over this billing counter. Please select or re-bind your counter."
                show_error(self, "Counter Session Conflict", str(msg))
                self._open_terminal_manager()
                return
            term = res.get("terminal") or {}
            if term.get("name"):
                self.counter_btn.setText(f" {term['name']}")
                if term.get("terminal_id"):
                    save_config({"terminal_id": term["terminal_id"], "terminal_name": term["name"]})
            if res.get("offline_lease"):
                update_offline_lease(res["offline_lease"])
            # Auto-sync queued or transiently failed offline bills as soon as server is reachable
            off_st = get_offline_stats()
            if (int(off_st.get("pending_bills") or 0) + int(off_st.get("failed_bills") or 0)) > 0:
                from ..hardware import sync_pending_offline_bills
                tok = load_config().get("access_token") or ""
                if tok:
                    run_async(sync_pending_offline_bills, on_success=lambda _r: self._update_printer_tray(), on_error=lambda _e: None, api_base_url=api.base_url(), jwt_token=tok)

        run_async(ping, on_success=on_ok, on_error=lambda _e: None)

    def _resize_edges_at(self, pos: QPoint) -> Qt.Edge:
        if self.isMaximized() or self.isFullScreen():
            return Qt.Edge(0)
        m = self._RESIZE_MARGIN
        edges = Qt.Edge(0)
        if pos.x() <= m:
            edges |= Qt.Edge.LeftEdge
        elif pos.x() >= self.width() - m:
            edges |= Qt.Edge.RightEdge
        if pos.y() <= m:
            edges |= Qt.Edge.TopEdge
        elif pos.y() >= self.height() - m:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _update_resize_cursor(self, edges: Qt.Edge):
        if edges in (Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edges in (Qt.Edge.RightEdge | Qt.Edge.TopEdge, Qt.Edge.LeftEdge | Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()

    def event(self, ev):
        et = ev.type()
        if et == QEvent.Type.HoverMove:
            self._update_resize_cursor(self._resize_edges_at(ev.position().toPoint()))
        elif et == QEvent.Type.MouseButtonPress and ev.button() == Qt.MouseButton.LeftButton:
            edges = self._resize_edges_at(ev.position().toPoint())
            if edges:
                wh = self.windowHandle()
                if wh is not None and wh.startSystemResize(edges):
                    ev.accept()
                    return True
        return super().event(ev)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange:
            is_edge = self.isMaximized() or self.isFullScreen()
            if hasattr(self, "_root_lay"):
                m = 0 if is_edge else 1
                self._root_lay.setContentsMargins(m, m, m, m)
            if hasattr(self, "_central_frame"):
                self._central_frame.setStyleSheet(
                    "QWidget#MainWindowFrame { background-color: #09101C; border: none; }"
                    if is_edge
                    else "QWidget#MainWindowFrame { background-color: #09101C; border: 1px solid #2A3B55; }"
                )
            if hasattr(self, "_main_titlebar"):
                self._main_titlebar.sync_max_icon()
        super().changeEvent(event)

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
        a_lock = QAction("Quick Switch Cashier / Lock", self)
        a_lock.setShortcut(QKeySequence("Ctrl+L"))
        a_lock.triggered.connect(self._open_quick_switch_lock)
        self.addAction(a_lock)
        fm.addAction(a_lock)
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
            self.addAction(act)
            am.addAction(act)

        wm = mb.addMenu("Window")
        a_tile = QAction("Tile Side-by-Side", self)
        a_tile.setShortcut(QKeySequence("Ctrl+T"))
        a_tile.triggered.connect(self.mdi_area.tileSubWindows)
        self.addAction(a_tile)
        wm.addAction(a_tile)
        a_cas = QAction("Cascade Windows", self)
        a_cas.triggered.connect(self.mdi_area.cascadeSubWindows)
        wm.addAction(a_cas)
        a_cl = QAction("Close All Windows", self)
        a_cl.triggered.connect(self._close_all_windows)
        wm.addAction(a_cl)
        wm.addSeparator()
        a_fs = QAction("Toggle Fullscreen", self)
        a_fs.setShortcut(QKeySequence("F11"))
        a_fs.triggered.connect(lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())
        self.addAction(a_fs)
        wm.addAction(a_fs)

        hm = mb.addMenu("Help")
        a_ab = QAction(f"About {APP_NAME}", self)
        a_ab.triggered.connect(
            lambda: show_info(
                self,
                f"About {APP_NAME}",
                f"{APP_NAME} v{__version__}\n\n"
                "Standalone Desktop Retail Software — click any desktop icon to launch "
                "POS Billing, Inventory & GRN, Products, Barcode Labels, Suppliers, "
                "Customers & Pay Later, Cash & Accounts, Reports, Team, and Billing.\n\n"
                f"Server: {load_config().get('server_url', '')}",
            )
        )
        hm.addAction(a_ab)

    def _apply_shell_theme(self):
        self._theme_name = "dark"
        self.desktop_canvas.set_theme("dark")
        self.taskbar.setStyleSheet("QFrame { background: #0B1220; border-top: 1px solid #334155; }")
        self.desk_btn.setStyleSheet("QPushButton { background: #1E293B; border: 1px solid #334155; border-radius: 7px; } QPushButton:hover { background: #273549; border-color: #475569; }")
        self.desk_btn.setIcon(svg_icon("home", "#F8FAFC", 16))
        self.clock_lbl.setStyleSheet("color: #CBD5E1; font-size: 11.5px; font-weight: 500; padding: 0 8px;")
        self.user_btn.setStyleSheet("QPushButton { background: #1E293B; color: #F8FAFC; border: 1px solid #334155; border-radius: 7px; padding: 0 10px; font-size: 11.5px; font-weight: 500; } QPushButton:hover { background: #273549; }")

    def _refresh_meta(self):
        cfg = load_config()
        user = cfg.get("user") or {}
        stores = user.get("registered_stores_details") or []
        sid = cfg.get("active_store_id") or user.get("store")
        active = next((s for s in stores if str(s.get("id")) == str(sid)), None)
        st_name = active.get("name") if active else "My Retail Store"
        self.desktop_canvas.store_title.setText(st_name)
        if hasattr(self, "_main_titlebar"):
            self._main_titlebar.set_store_name(st_name)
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
    def open_app(self, app_id: str, settings_tab: int | str | None = None):
        if app_id == "billing":
            app_id = "settings"
            settings_tab = "billing"
        if app_id not in APP_MAP:
            return
        allowed_ids = {a[0] for a in get_allowed_apps_for_user(load_config().get("user"))}
        if app_id not in allowed_ids:
            show_error(self, "Access Restricted", "Your role does not have permission to open this application.")
            return

        def _apply_settings_tab(sm_obj: SettingsModule, tab_sel):
            if tab_sel is None:
                return
            if isinstance(tab_sel, str):
                sm_obj.open_section(tab_sel)
            elif tab_sel == 5:
                sm_obj.open_billing_tab()
            else:
                sm_obj.tabs.setCurrentIndex(int(tab_sel))

        # If already open, restore & focus!
        existing = self._open_windows.get(app_id)
        if existing is not None:
            self._restore_window(existing)
            w = existing.widget()
            sm = w.findChild(SettingsModule) if w else None
            if sm and settings_tab is not None:
                _apply_settings_tab(sm, settings_tab)
            pos_w = w.findChild(PosBillingModule) if w else None
            if pos_w and hasattr(pos_w, "on_show"):
                pos_w.on_show()
            return

        _id, label, icon_name, c1, _c2, _sc, cls, start_max = APP_MAP[app_id]
        inner_widget = cls()
        install_smooth_transitions(inner_widget)

        # Pre-select requested Settings section before showing so it never flashes Tab 0 first
        if settings_tab is not None and isinstance(inner_widget, SettingsModule):
            _apply_settings_tab(inner_widget, settings_tab)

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
            "QWidget#AppWinShell { background-color: #0F172A; border: 1px solid #334155; }"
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
            on_back=lambda _checked=False: self._show_desktop(),
            on_minimize=lambda _checked=False, s=sub: self._minimize_window(s),
            on_close=lambda _checked=False, a=app_id, s=sub: self._close_taskbar_window(a, s),
        )
        sw_lay.addWidget(win_bar)
        sw_lay.addWidget(inner_widget, 1)
        sub.setWidget(shell_w)
        sub._title_bar = win_bar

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

        sub.destroyed.connect(lambda _obj=None, a=app_id, s=sub: self._cleanup_window(a, s))
        # Prime opacity=0 BEFORE show() so newly opening windows NEVER blink bright on frame 1!
        prime_hidden_fade(shell_w)
        if start_max:
            sub.showMaximized()
            sub.setProperty("_was_maximized", True)
            win_bar.max_btn.setIcon(svg_icon("restore", "#CBD5E1" if self._theme_name == "dark" else "#475569", 13))
        else:
            sub.show()
            sub.setProperty("_was_maximized", False)
        self.mdi_area.setActiveSubWindow(sub)
        animate_subwindow_open(sub, duration_ms=220, slide_px=18)

        # Defer heavy on_show() slightly so the open glide starts smoothly at 60 FPS
        if hasattr(inner_widget, "on_show"):
            def _run_on_show(w=inner_widget):
                if is_valid_widget(w):
                    w.on_show()
            QTimer.singleShot(45, _run_on_show)

    # Keep backwards-compatible alias used elsewhere
    def switch_module(self, mod_id: str):
        if mod_id == "launcher":
            self._show_desktop()
        else:
            self.open_app(mod_id)

    def _add_taskbar_pill(self, app_id: str, label: str, icon_name: str, sub: QMdiSubWindow):
        """Clean Icon-Only Dock Tile (tooltip shows full name; right-click closes)."""
        pill = QFrame()
        pill.setFixedSize(40, 34)
        pill.setToolTip(f"{label}  (Right-click to close)")
        pill.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        pill.customContextMenuRequested.connect(
            lambda pt, a=app_id, l=label, s=sub, p=pill: self._show_task_pill_menu(a, l, s, p, pt)
        )
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)

        btn = QPushButton()
        btn.setIcon(svg_icon(icon_name, "#FFFFFF", 18))
        btn.setIconSize(QSize(18, 18))
        btn.setToolTip(f"{label}  (Right-click to close)")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedSize(38, 32)
        btn.setStyleSheet("QPushButton { background: transparent; border: none; padding: 0; }")
        btn.clicked.connect(lambda: self._toggle_taskbar_window(sub))

        pl.addWidget(btn, 0, Qt.AlignmentFlag.AlignCenter)
        self._task_btns[app_id] = pill
        self.task_strip.addWidget(pill)
        self._style_task_pills(app_id)

    def _show_task_pill_menu(self, app_id: str, label: str, sub: QMdiSubWindow, pill: QFrame, pt):
        menu = QMenu(self)
        menu.addAction(f"Focus {label}", lambda: self._toggle_taskbar_window(sub))
        menu.addAction(f"Close {label}", lambda: self._close_taskbar_window(app_id, sub))
        menu.exec(pill.mapToGlobal(pt))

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

        def _finish_close():
            try:
                if is_valid_widget(sub):
                    sub.close()
            except RuntimeError:
                pass
            self._cleanup_window(app_id, sub)

        animate_subwindow_close(sub, duration_ms=165, slide_px=14, on_done=_finish_close)

    def _minimize_window(self, sub: QMdiSubWindow):
        """Smoothly fade-minimize MDI window to taskbar (avoids broken frameless minimized stubs in QMdiArea)."""
        try:
            sub.setProperty("_was_maximized", bool(sub.isMaximized()))
        except RuntimeError:
            return

        def _finish_min():
            try:
                if is_valid_widget(sub):
                    sub.hide()
            except RuntimeError:
                pass
            # Activate next visible window if any, else clear highlight
            next_active = None
            for aid, sw in self._open_windows.items():
                try:
                    if sw is not sub and is_valid_widget(sw) and sw.isVisible():
                        next_active = (aid, sw)
                        break
                except RuntimeError:
                    continue
            if next_active:
                self.mdi_area.setActiveSubWindow(next_active[1])
                self._style_task_pills(next_active[0])
            else:
                self.mdi_area.setActiveSubWindow(None)
                self._style_task_pills(None)

        animate_subwindow_close(sub, duration_ms=155, slide_px=16, on_done=_finish_min)

    def _restore_window(self, sub: QMdiSubWindow):
        try:
            was_hidden = not sub.isVisible()
            was_max = bool(sub.property("_was_maximized"))
            if was_hidden and sub.widget() is not None:
                prime_hidden_fade(sub.widget())
            if was_max:
                sub.showMaximized()
            else:
                sub.showNormal()
            sub.raise_()
            self.mdi_area.setActiveSubWindow(sub)
            if was_hidden:
                animate_subwindow_open(sub, duration_ms=200, slide_px=16)
        except RuntimeError:
            pass

    def _toggle_taskbar_window(self, sub: QMdiSubWindow):
        try:
            if sub.isVisible() and self.mdi_area.activeSubWindow() is sub:
                self._minimize_window(sub)
            else:
                self._restore_window(sub)
        except RuntimeError:
            pass

    def _on_subwindow_activated(self, sub):
        active_id = None
        for aid, sw in self._open_windows.items():
            if sw is sub:
                active_id = aid
                break
        self._style_task_pills(active_id)

    def _style_task_pills(self, active_id: str | None):
        for aid, pill in self._task_btns.items():
            if aid == active_id:
                pill.setStyleSheet(
                    "QFrame { background: #0D3324; border: 1px solid #4ADE80; "
                    "border-bottom: 3px solid #4ADE80; border-radius: 9px; }"
                )
            else:
                pill.setStyleSheet(
                    "QFrame { background: #1E293B; border: 1px solid #334155; border-radius: 9px; }"
                    "QFrame:hover { background: #273549; border-color: #475569; }"
                )

    def _cleanup_window(self, app_id: str, sub: QMdiSubWindow | None = None):
        curr = self._open_windows.get(app_id)
        if sub is not None and curr is not None and curr is not sub:
            return
        self._open_windows.pop(app_id, None)
        pill = self._task_btns.pop(app_id, None)
        if pill is not None:
            try:
                pill.hide()
                self.task_strip.removeWidget(pill)
                pill.setParent(None)
                pill.deleteLater()
            except RuntimeError:
                pass

    def _close_all_windows(self):
        self._auto_hold_pos_bill("Auto-saved when closing all tabs")
        self.mdi_area.closeAllSubWindows()

    def _show_desktop(self):
        visible_subs = []
        for sw in self._open_windows.values():
            try:
                if is_valid_widget(sw) and sw.isVisible():
                    sw.setProperty("_was_maximized", bool(sw.isMaximized()))
                    visible_subs.append(sw)
            except RuntimeError:
                pass
        if not visible_subs:
            self.mdi_area.setActiveSubWindow(None)
            self._style_task_pills(None)
            return

        # Animate the top active window fading smoothly out, hide background ones cleanly
        top_sub = self.mdi_area.activeSubWindow()
        if top_sub not in visible_subs:
            top_sub = visible_subs[-1]
        for sw in visible_subs:
            if sw is not top_sub:
                try:
                    sw.hide()
                except RuntimeError:
                    pass

        def _after_hide():
            try:
                if is_valid_widget(top_sub):
                    top_sub.hide()
            except RuntimeError:
                pass
            self.mdi_area.setActiveSubWindow(None)
            self._style_task_pills(None)
            if hasattr(self, "desktop_canvas"):
                fade_in_widget(self.desktop_canvas, duration_ms=180, start_opacity=0.25)

        animate_subwindow_close(top_sub, duration_ms=155, slide_px=14, on_done=_after_hide)

    def _show_start_menu(self):
        menu = QMenu(self)
        for aid, label, icon_name, _c1, _c2, _sc, _cls, _mx in get_allowed_apps_for_user(load_config().get("user")):
            act = menu.addAction(svg_icon(icon_name, "#94A3B8", 15), label.replace("&", "&&"))
            act.triggered.connect(lambda checked=False, m=aid: self.open_app(m))
        menu.addSeparator()
        menu.addAction("Billing Counters (Multi-POS)", self._open_terminal_manager)
        menu.addAction("Pair Mobile Scanner (QR)", lambda: MobilePairingDialog(self).exec())
        menu.addAction("Quick Setup Guide && Video Support", self._open_quick_setup_guide)
        menu.addSeparator()
        menu.addAction("Tile Open Windows", self.mdi_area.tileSubWindows)
        menu.addAction("Show Desktop", self._show_desktop)
        menu.addAction("Close All Open Tabs", self._close_all_windows)
        menu.addSeparator()
        menu.addAction("Quick Switch Cashier (Ctrl+L)", self._open_quick_switch_lock)
        menu.addAction("My Account && Local Printer", self._open_my_account)
        menu.addAction("Sign Out", self._sign_out)
        menu.addAction("Quit FinovaPOS", self.close)
        pos = self.start_btn.mapToGlobal(self.start_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)

    def _show_user_menu(self):
        allowed_ids = {a[0] for a in get_allowed_apps_for_user(load_config().get("user"))}
        menu = QMenu(self)
        menu.addAction("My Account && Local Printer", self._open_my_account)
        menu.addAction("Quick Switch Cashier (Ctrl+L)", self._open_quick_switch_lock)
        menu.addSeparator()
        menu.addAction("Quick Setup Guide && Video Support", self._open_quick_setup_guide)
        if "settings" in allowed_ids:
            menu.addAction("Account && Security", lambda: self.open_app("settings", settings_tab="account"))
            menu.addAction("Plan && Billing", lambda: self.open_app("settings", settings_tab="billing"))
        menu.addSeparator()
        menu.addAction("Sign Out", self._sign_out)
        pos = self.user_btn.mapToGlobal(self.user_btn.rect().topRight())
        pos.setX(pos.x() - menu.sizeHint().width())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)

    def _open_quick_switch_lock(self):
        """Fast Ctrl+L cashier switch / screen lock without closing ExiDash."""
        self._auto_hold_pos_bill("Auto-saved before cashier switch")
        cfg = load_config()
        cur_user = cfg.get("user") or {}
        dlg = FreeDialog(self)
        dlg.setWindowTitle("Quick Switch Cashier / Lock Counter")
        dlg.setFixedWidth(420)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        cur_lbl = QLabel(
            f"Counter: {cfg.get('terminal_name') or 'Counter 1'}\n"
            f"Current Operator: {cur_user.get('name') or cur_user.get('email') or 'Staff'} ({cur_user.get('role') or 'STAFF'})"
        )
        cur_lbl.setStyleSheet("font-size: 12px; color: #94A3B8; background: #131E31; border: 1px solid #24344F; border-radius: 8px; padding: 10px;")
        lay.addWidget(cur_lbl)

        form = QFormLayout()
        form.setSpacing(8)
        id_in = QLineEdit()
        id_in.setPlaceholderText("Next cashier email or mobile")
        pw_in = QLineEdit()
        pw_in.setEchoMode(QLineEdit.EchoMode.Password)
        pw_in.setPlaceholderText("Password")
        form.addRow("Email / Mobile:", id_in)
        form.addRow("Password:", pw_in)
        lay.addLayout(form)

        err_lbl = QLabel("")
        err_lbl.setStyleSheet("font-size: 11.5px; color: #F87171;")
        err_lbl.setVisible(False)
        lay.addWidget(err_lbl)

        def _do_switch():
            ident = id_in.text().strip()
            pwd = pw_in.text()
            if not (ident and pwd):
                err_lbl.setText("Enter email/mobile and password to switch operator.")
                err_lbl.setVisible(True)
                return
            sw_btn.setEnabled(False)
            err_lbl.setVisible(False)

            def _ok(res):
                new_u = (res or {}).get("user") or load_config().get("user") or {}
                self.mdi_area.closeAllSubWindows()
                if hasattr(self, "desktop_canvas") and hasattr(self.desktop_canvas, "refresh_apps"):
                    self.desktop_canvas.refresh_apps()
                uname = (new_u.get("name") or new_u.get("email") or "Staff").split()[0]
                if hasattr(self, "user_btn"):
                    self.user_btn.setText(f" {uname}")
                self._send_terminal_heartbeat()
                dlg.accept()
                show_info(self, "Operator Switched", f"Signed in as {new_u.get('name') or ident} ({new_u.get('role') or 'STAFF'}).")

            def _err(m):
                sw_btn.setEnabled(True)
                err_lbl.setText(str(m))
                err_lbl.setVisible(True)

            run_async(api.login, on_success=_ok, on_error=_err, email=ident, password=pwd)

        pw_in.returnPressed.connect(_do_switch)
        br = QHBoxLayout()
        br.addWidget(make_btn("Resume Current", "", dlg.reject))
        br.addStretch()
        sw_btn = make_btn("Switch Cashier", "PrimaryBtn", _do_switch)
        br.addWidget(sw_btn)
        lay.addLayout(br)
        dlg.exec()

    def _open_my_account(self):
        """Self-service Account, Password, Override PIN & Local Counter Printer dialog for ALL roles."""
        cfg = load_config()
        u = cfg.get("user") or {}
        dlg = FreeDialog(self)
        dlg.setWindowTitle("My Account & Local Counter Printer")
        dlg.setFixedWidth(480)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        info = QLabel(
            f"<b>{u.get('name') or 'Staff User'}</b>  ·  {u.get('role') or 'STAFF'}<br>"
            f"<span style='color:#94A3B8;'>{u.get('email') or '—'}  ·  {u.get('phone') or '—'}</span>"
        )
        info.setStyleSheet("font-size: 12.5px; background: #131E31; border: 1px solid #24344F; border-radius: 8px; padding: 10px;")
        lay.addWidget(info)

        # Local bill printer selector
        p_form = QFormLayout()
        p_form.setSpacing(8)
        pr_cb = QComboBox()
        pr_cb.addItem("(System Default Printer)", "")
        for pname in (list_printers() or []):
            pr_cb.addItem(str(pname), str(pname))
        cur_p = str(cfg.get("receipt_printer") or "")
        pi = pr_cb.findData(cur_p)
        if pi >= 0:
            pr_cb.setCurrentIndex(pi)
        p_form.addRow("My Counter Bill Printer:", pr_cb)
        lay.addLayout(p_form)

        def _save_printer():
            save_config({"receipt_printer": str(pr_cb.currentData() or "")})
            self._update_printer_tray()
            show_info(dlg, "Printer Saved", "Local counter bill printer updated.")

        pr_row = QHBoxLayout()
        pr_row.addStretch()
        pr_row.addWidget(make_btn("Save Local Printer", "", _save_printer))
        lay.addLayout(pr_row)

        # Change own password
        pw_form = QFormLayout()
        pw_form.setSpacing(8)
        pw_old = QLineEdit(); pw_old.setEchoMode(QLineEdit.EchoMode.Password)
        pw_new = QLineEdit(); pw_new.setEchoMode(QLineEdit.EchoMode.Password); pw_new.setPlaceholderText("Min 8 characters")
        pw_new2 = QLineEdit(); pw_new2.setEchoMode(QLineEdit.EchoMode.Password)
        pw_form.addRow("Current Password:", pw_old)
        pw_form.addRow("New Password:", pw_new)
        pw_form.addRow("Confirm Password:", pw_new2)
        lay.addLayout(pw_form)

        def _chg_pw():
            o, n1, n2 = pw_old.text(), pw_new.text(), pw_new2.text()
            if not o or len(n1) < 8 or n1 != n2:
                show_error(dlg, "Validation", "Enter current password and matching new passwords (min 8 chars).")
                return

            def _pw_ok(res):
                if isinstance(res, dict):
                    upd = {}
                    if res.get("access") or res.get("token"):
                        upd["access_token"] = res.get("access") or res.get("token")
                    if res.get("refresh"):
                        upd["refresh_token"] = res.get("refresh")
                    if upd:
                        save_config(upd)
                pw_old.clear(); pw_new.clear(); pw_new2.clear()
                show_info(dlg, "Password Updated", "Password changed cleanly without signing you out.")

            run_async(
                api.post,
                on_success=_pw_ok,
                on_error=lambda m: show_error(dlg, "Password Error", m),
                path="/auth/change-password/",
                json_body={"old_password": o, "current_password": o, "new_password": n1, "confirm_password": n2},
            )

        # Own Manager PIN
        pin_row = QHBoxLayout()
        pin_in = QLineEdit()
        pin_in.setEchoMode(QLineEdit.EchoMode.Password)
        pin_in.setPlaceholderText("4–6 digit Override PIN (Managers/Supervisors)")
        pin_row.addWidget(pin_in, 1)

        def _set_own_pin():
            p = pin_in.text().strip()
            if not p.isdigit() or not (4 <= len(p) <= 6):
                show_error(dlg, "Validation", "PIN must be 4–6 numeric digits.")
                return
            run_async(
                api.post,
                on_success=lambda _: (pin_in.clear(), show_info(dlg, "PIN Saved", "Your Override PIN has been updated.")),
                on_error=lambda m: show_error(dlg, "PIN Error", m),
                path="/accounting/security/set-pin/",
                json_body={"pin": p},
            )

        pin_row.addWidget(make_btn("Update PIN", "", _set_own_pin))
        lay.addLayout(pin_row)

        foot = QHBoxLayout()
        foot.addWidget(make_btn("Change Password", "PrimaryBtn", _chg_pw))
        foot.addStretch()
        foot.addWidget(make_btn("Close", "", dlg.accept))
        lay.addLayout(foot)
        dlg.exec()

    def closeEvent(self, event):
        self._auto_hold_pos_bill("Auto-saved when app closed")
        for t in ("_clock_timer", "_hw_timer", "_health_timer", "_heartbeat_timer"):
            tmr = getattr(self, t, None)
            if tmr is not None:
                try:
                    tmr.stop()
                except RuntimeError:
                    pass
        try:
            from ..widgets.customer_display import close_customer_display_window
            from ..widgets.touch_keyboard import hide_touch_keyboard
            close_customer_display_window()
            hide_touch_keyboard()
        except Exception:
            pass
        try:
            api.set_unauthorized_handler(None)
            api.set_subscription_locked_handler(None)
            api.close()
        except Exception:
            pass
        super().closeEvent(event)

    def _toggle_touch_keyboard(self):
        from ..widgets.touch_keyboard import toggle_touch_keyboard
        toggle_touch_keyboard()

    def _sign_out(self):
        self._auto_hold_pos_bill("Auto-saved on sign out")
        try:
            from ..widgets.customer_display import close_customer_display_window
            from ..widgets.touch_keyboard import hide_touch_keyboard
            close_customer_display_window()
            hide_touch_keyboard()
        except Exception:
            pass
        clear_session()
        self.mdi_area.closeAllSubWindows()
        self.logout_requested.emit()
