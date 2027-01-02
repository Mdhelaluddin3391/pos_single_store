"""Enterprise Graphical P&L, Reports, GST/HSN & Business Analytics Hub (Pure Native Qt 6).
Connects all live /api/admin/analytics/* endpoints with custom antialiased QPainter charts:
  P&L Overview (Revenue & Discount Trend, Store vs Vendor Split, Payment Mix) ·
  GST & HSN · SKUs & Margins · Brands & Categories ·
  Customers & Aging · Inventory Health · Discounts & Vendors · Accounting Snapshot.
"""
import csv
from datetime import date, timedelta
from PySide6.QtCore import QDate, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config
from ..feature_flags import resolve_features, subscribe_settings_change
from ..theme import get_tokens
from ..widgets.common import (
    make_btn,
    make_page_header,
    make_table,
    set_cell,
    show_error,
    show_info,
)
from ..workers import run_async


def _safe_csv_cell(v):
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _export_table_csv(parent: QWidget, tbl: QTableWidget, default_name: str):
    path, _ = QFileDialog.getSaveFileName(parent, "Export CSV", default_name, "CSV Files (*.csv)")
    if not path:
        return
    try:
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            headers = [_safe_csv_cell(tbl.horizontalHeaderItem(c).text() if tbl.horizontalHeaderItem(c) else "") for c in range(tbl.columnCount())]
            w.writerow(headers)
            for r in range(tbl.rowCount()):
                if tbl.isRowHidden(r):
                    continue
                w.writerow([_safe_csv_cell(tbl.item(r, c).text() if tbl.item(r, c) else "") for c in range(tbl.columnCount())])
        show_info(parent, "Exported", f"CSV saved to:\n{path}")
    except Exception as exc:
        show_error(parent, "Export Error", str(exc))


class _MiniKpi(QFrame):
    """Compact high-density P&L KPI card fitting 7 metrics cleanly on one row."""

    def __init__(self, title: str, value: str = "—", sub: str = "", value_color: str | None = None):
        super().__init__()
        self.setObjectName("SurfaceCard")
        self._val_color = value_color
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(2)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet("font-size: 11px; font-weight: 600; color: #64748B;")
        self.lbl_val = QLabel(value)
        self.lbl_val.setStyleSheet(f"font-size: 16px; font-weight: 800;" + (f" color: {value_color};" if value_color else ""))
        self.lbl_sub = QLabel(sub)
        self.lbl_sub.setStyleSheet("font-size: 10.5px; color: #94A3B8;")
        lay.addWidget(self.lbl_title)
        lay.addWidget(self.lbl_val)
        lay.addWidget(self.lbl_sub)

    def set_data(self, value: str, sub: str, color: str | None = None):
        self.lbl_val.setText(value)
        self.lbl_sub.setText(sub)
        c = color or self._val_color
        self.lbl_val.setStyleSheet(f"font-size: 16px; font-weight: 800;" + (f" color: {c};" if c else ""))


class RevenueDiscountChart(QWidget):
    """Native antialiased QPainter area/bar chart for daily Net Revenue & Discounts with hover tooltip."""

    def __init__(self):
        super().__init__()
        self._points: list[dict] = []
        self._hover_idx: int = -1
        self._hit_xs: list[float] = []
        self.setMinimumHeight(250)
        self.setMouseTracking(True)

    def set_points(self, points: list[dict]):
        self._points = list(points or [])
        self._hover_idx = -1
        self.update()

    def mouseMoveEvent(self, event):
        if not self._hit_xs:
            return
        mx = event.position().x()
        best_i = min(range(len(self._hit_xs)), key=lambda i: abs(self._hit_xs[i] - mx))
        if best_i != self._hover_idx:
            self._hover_idx = best_i
            self.update()

    def leaveEvent(self, event):
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        t = get_tokens("dark" if dark else "light")
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h = self.width(), self.height()
        ml, mr, mt, mb = 64, 24, 18, 34
        pw, ph = max(10, w - ml - mr), max(10, h - mt - mb)

        # Background empty state
        if not self._points:
            p.setPen(QColor(t["text_muted"]))
            f = p.font()
            f.setPointSize(11)
            p.setFont(f)
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, "No sales recorded in this period yet.")
            return

        max_val = max(
            [max(float(pt.get("revenue") or 0), float(pt.get("discount") or 0)) for pt in self._points] + [100.0]
        )
        # Round up cleanly for Y-axis ticks
        steps = 4
        raw_step = max_val / steps
        mag = 10 ** max(0, len(str(int(raw_step))) - 1) if raw_step >= 10 else 10
        nice_step = max(25.0, (int(raw_step / mag) + 1) * mag)
        y_max = nice_step * steps

        # Draw grid lines & Y labels
        grid_col = QColor(t["border"])
        txt_col = QColor(t["text_muted"])
        f = p.font()
        f.setPointSize(9)
        p.setFont(f)
        for i in range(steps + 1):
            val = i * nice_step
            yy = mt + ph - (val / y_max) * ph
            pen = QPen(grid_col, 1, Qt.PenStyle.DashLine if i > 0 else Qt.PenStyle.SolidLine)
            p.setPen(pen)
            p.drawLine(QPointF(ml, yy), QPointF(ml + pw, yy))
            p.setPen(txt_col)
            lbl = f"₹{int(val):,}" if val < 100000 else f"₹{val/1000:.0f}k"
            p.drawText(QRectF(0, yy - 9, ml - 8, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, lbl)

        n = len(self._points)
        xs: list[float] = []
        ys_rev: list[float] = []
        ys_disc: list[float] = []
        if n == 1:
            xs = [ml + pw * 0.5]
        else:
            xs = [ml + (i / (n - 1)) * pw for i in range(n)]
        self._hit_xs = xs

        for pt in self._points:
            rv = max(0.0, float(pt.get("revenue") or 0))
            dv = max(0.0, float(pt.get("discount") or 0))
            ys_rev.append(mt + ph - (rv / y_max) * ph)
            ys_disc.append(mt + ph - (dv / y_max) * ph)

        # Draw Revenue bars when <= 10 points or smooth area curve when > 1 point
        rev_col = QColor("#16A34A")
        disc_col = QColor("#F59E0B")
        base_y = mt + ph

        if n <= 3:
            bw = min(56.0, max(24.0, pw / (n * 3.0)))
            for i in range(n):
                r_rect = QRectF(xs[i] - bw / 2 - 4, ys_rev[i], bw, max(2.0, base_y - ys_rev[i]))
                grad = QLinearGradient(0, ys_rev[i], 0, base_y)
                grad.setColorAt(0.0, QColor("#22C55E") if dark else QColor("#16A34A"))
                grad.setColorAt(1.0, QColor(22, 163, 74, 80))
                p.setBrush(QBrush(grad))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(r_rect, 6, 6)

                dv = float(self._points[i].get("discount") or 0)
                if dv > 0:
                    d_rect = QRectF(xs[i] + bw / 2 - 2, ys_disc[i], min(22.0, bw * 0.45), max(3.0, base_y - ys_disc[i]))
                    p.setBrush(QBrush(disc_col))
                    p.drawRoundedRect(d_rect, 4, 4)
        else:
            # Smooth area fill for Revenue
            path = QPainterPath()
            path.moveTo(xs[0], ys_rev[0])
            for i in range(1, n):
                path.lineTo(xs[i], ys_rev[i])
            area = QPainterPath(path)
            area.lineTo(xs[-1], base_y)
            area.lineTo(xs[0], base_y)
            area.closeSubpath()
            grad = QLinearGradient(0, mt, 0, base_y)
            grad.setColorAt(0.0, QColor(22, 163, 74, 110 if dark else 85))
            grad.setColorAt(1.0, QColor(22, 163, 74, 8))
            p.setBrush(QBrush(grad))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPath(area)

            p.setPen(QPen(rev_col, 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

            # Discount line
            dpath = QPainterPath()
            dpath.moveTo(xs[0], ys_disc[0])
            for i in range(1, n):
                dpath.lineTo(xs[i], ys_disc[i])
            p.setPen(QPen(disc_col, 2.0, Qt.PenStyle.SolidLine))
            p.drawPath(dpath)

        # Points & X-axis labels
        step_lbl = max(1, n // 10)
        for i in range(n):
            p.setBrush(QBrush(rev_col))
            p.setPen(QPen(QColor(t["surface"]), 1.5))
            r_rad = 5.5 if i == self._hover_idx else 3.5
            p.drawEllipse(QPointF(xs[i], ys_rev[i]), r_rad, r_rad)
            if float(self._points[i].get("discount") or 0) > 0:
                p.setBrush(QBrush(disc_col))
                p.drawEllipse(QPointF(xs[i], ys_disc[i]), 4.5 if i == self._hover_idx else 3.0, 4.5 if i == self._hover_idx else 3.0)
            if i % step_lbl == 0 or i == n - 1:
                p.setPen(txt_col)
                lbl = str(self._points[i].get("label") or self._points[i].get("date") or "")[-6:]
                p.drawText(QRectF(xs[i] - 28, base_y + 8, 56, 18), Qt.AlignmentFlag.AlignCenter, lbl)

        # Interactive hover vertical guide + tooltip box
        if 0 <= self._hover_idx < n:
            hi = self._hover_idx
            pt = self._points[hi]
            hx = xs[hi]
            p.setPen(QPen(QColor(t["border_strong"]), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(hx, mt), QPointF(hx, base_y))

            tip_w, tip_h = 186, 68
            tx = hx + 12 if hx + 12 + tip_w < w else hx - tip_w - 12
            ty = max(mt, min(ys_rev[hi] - 24, base_y - tip_h))
            tip_rect = QRectF(tx, ty, tip_w, tip_h)
            p.setBrush(QBrush(QColor("#0F172A" if dark else "#FFFFFF")))
            p.setPen(QPen(QColor(t["border_strong"]), 1))
            p.drawRoundedRect(tip_rect, 8, 8)

            tf = p.font()
            tf.setBold(True)
            tf.setPointSize(9)
            p.setFont(tf)
            p.setPen(QColor(t["text"]))
            date_lbl = str(pt.get("label") or pt.get("date") or "")
            orders = int(pt.get("orders") or 0)
            p.drawText(QRectF(tx + 10, ty + 6, tip_w - 20, 18), Qt.AlignmentFlag.AlignLeft, f"{date_lbl}  ({orders} bills)")

            tf.setBold(False)
            p.setFont(tf)
            p.setPen(QColor("#4ADE80" if dark else "#15803D"))
            p.drawText(QRectF(tx + 10, ty + 26, tip_w - 20, 18), Qt.AlignmentFlag.AlignLeft, f"Net Revenue: {fmt_inr(pt.get('revenue') or 0)}")
            p.setPen(QColor("#FBBF24" if dark else "#B45309"))
            p.drawText(QRectF(tx + 10, ty + 44, tip_w - 20, 18), Qt.AlignmentFlag.AlignLeft, f"Discounts:   {fmt_inr(pt.get('discount') or 0)}")


class PaymentMixBar(QWidget):
    """Crisp horizontal stacked bar showing CASH / UPI / CARD / PAY LATER share."""

    PALETTE = {
        "CASH": "#16A34A",
        "UPI": "#2563EB",
        "CARD": "#7C3AED",
        "PAY_LATER": "#D97706",
        "SPLIT": "#0891B2",
    }

    def __init__(self):
        super().__init__()
        self._items: list[tuple[str, float, int]] = []
        self.setMinimumHeight(42)

    def set_breakdown(self, breakdown: dict):
        self._items = [
            (str(k).upper(), float((v or {}).get("amount") or 0), int((v or {}).get("count") or 0))
            for k, v in (breakdown or {}).items()
            if float((v or {}).get("amount") or 0) > 0
        ]
        self.update()

    def paintEvent(self, event):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        t = get_tokens("dark" if dark else "light")
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        total = sum(a for _, a, _ in self._items)
        if total <= 0:
            p.setPen(QColor(t["text_muted"]))
            p.drawText(QRectF(0, 0, w, 24), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "No payment breakdown data.")
            return

        bar_h = 12
        x = 0.0
        for name, amt, _cnt in self._items:
            seg_w = max(4.0, (amt / total) * w)
            col = QColor(self.PALETTE.get(name, "#64748B"))
            p.setBrush(QBrush(col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(x, 2, seg_w - 2, bar_h), 4, 4)
            x += seg_w

        # Legend row below
        lx = 0.0
        f = p.font()
        f.setPointSize(9)
        f.setBold(True)
        p.setFont(f)
        for name, amt, cnt in self._items:
            pct = (amt / total) * 100
            col = QColor(self.PALETTE.get(name, "#64748B"))
            p.setBrush(QBrush(col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(lx + 4, 29), 4, 4)
            p.setPen(QColor(t["text_sub"]))
            txt = f"{name.replace('_', ' ')}: {fmt_inr(amt, 0)} ({pct:.0f}% · {cnt})"
            p.drawText(QRectF(lx + 12, 20, 220, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, txt)
            lx += max(150, len(txt) * 6.5 + 22)


def _split_card(title: str, badge_text: str, badge_color: str) -> tuple[QFrame, QLabel, list[tuple[QLabel, QLabel]]]:
    card = QFrame()
    card.setObjectName("SurfaceCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(8)
    top = QHBoxLayout()
    tl = QLabel(title)
    tl.setStyleSheet("font-size: 13.5px; font-weight: 700;")
    badge = QLabel(badge_text)
    badge.setStyleSheet(f"font-size: 11.5px; font-weight: 700; color: {badge_color}; background: rgba(22,163,74,0.12); padding: 3px 9px; border-radius: 10px;")
    top.addWidget(tl)
    top.addStretch()
    top.addWidget(badge)
    lay.addLayout(top)
    pairs = []
    for _ in range(4):
        r = QHBoxLayout()
        kl = QLabel("")
        kl.setStyleSheet("font-size: 12px; color: #64748B;")
        vl = QLabel("—")
        vl.setStyleSheet("font-size: 12.5px; font-weight: 700;")
        vl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        r.addWidget(kl)
        r.addStretch()
        r.addWidget(vl)
        lay.addLayout(r)
        pairs.append((kl, vl))
    return card, badge, pairs


class ReportsModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._tab_primary_table: dict[int, QTableWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "Analytics & Accounting Hub",
            "Financial P&L, revenue trend charts, brand margins, SKU velocity, GST/HSN & vendor supply",
        )
        self.period_cb = QComboBox()
        self.period_cb.addItem("Today", "today")
        self.period_cb.addItem("Yesterday", "yesterday")
        self.period_cb.addItem("7D", "7d")
        self.period_cb.addItem("30D", "30d")
        self.period_cb.addItem("This Month", "this_month")
        self.period_cb.addItem("Financial Year", "fy")
        self.period_cb.addItem("All Time", "all_time")
        self.period_cb.addItem("Custom Range…", "custom")
        self.period_cb.setCurrentIndex(3)
        self.period_cb.currentIndexChanged.connect(self._on_period_changed)

        self.start_dt = QDateEdit(QDate.currentDate().addDays(-29))
        self.start_dt.setCalendarPopup(True)
        self.start_dt.setDisplayFormat("yyyy-MM-dd")
        self.start_dt.setVisible(False)
        self.end_dt = QDateEdit(QDate.currentDate())
        self.end_dt.setCalendarPopup(True)
        self.end_dt.setDisplayFormat("yyyy-MM-dd")
        self.end_dt.setVisible(False)
        self.apply_custom_btn = make_btn("Apply", "PrimaryBtn", self.on_show)
        self.apply_custom_btn.setVisible(False)

        self.channel_cb = QComboBox()
        self.channel_cb.addItem("All Channels", "ALL")
        self.channel_cb.addItem("POS Counter", "POS")
        self.channel_cb.addItem("Online", "ONLINE")
        self.channel_cb.currentIndexChanged.connect(lambda _: self.on_show())

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._filter_active_tables)
        self.global_search_in = QLineEdit()
        self.global_search_in.setPlaceholderText("Search active report tab…")
        self.global_search_in.setClearButtonEnabled(True)
        self.global_search_in.setFixedWidth(210)
        self.global_search_in.textChanged.connect(lambda _: self._search_timer.start())
        actions.addWidget(self.global_search_in)
        actions.addWidget(self.channel_cb)
        actions.addWidget(self.period_cb)
        actions.addWidget(self.start_dt)
        actions.addWidget(self.end_dt)
        actions.addWidget(self.apply_custom_btn)
        actions.addWidget(make_btn("Print Report", "", self._print_active_report, icon_name="printer"))
        actions.addWidget(make_btn("Export CSV…", "", self._export_active))
        actions.addWidget(make_btn("Refresh", "PrimaryBtn", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        self.error_banner = QLabel("")
        self.error_banner.setVisible(False)
        self.error_banner.setWordWrap(True)
        self.error_banner.setStyleSheet(
            "font-size: 12px; font-weight: 700; color: #FCA5A5; padding: 7px 12px; "
            "background: rgba(220,38,38,0.14); border: 1px solid rgba(220,38,38,0.45); border-radius: 7px;"
        )
        root.addWidget(self.error_banner)

        # 7-Card Executive P&L Strip (matching web Analytics & Accounting Hub)
        k_row = QHBoxLayout()
        k_row.setSpacing(8)
        self.k_turnover = _MiniKpi("Net Turnover", "—", "0 bills")
        self.k_cogs = _MiniKpi("Cost of Goods (COGS)", "—", "Purchase cost")
        self.k_disc = _MiniKpi("Discounts Granted", "—", "0.00% · 0 bills", "#D97706")
        self.k_gp = _MiniKpi("Gross Profit", "—", "0.00% margin", "#16A34A")
        self.k_opex = _MiniKpi("Operating OpEx", "—", "Rent, freight, staff", "#DC2626")
        self.k_np = _MiniKpi("Net Profit (EBITDA)", "—", "0.00% net", "#16A34A")
        self.k_aov = _MiniKpi("Avg Order Value", "—", "0 units sold")
        for c in (self.k_turnover, self.k_cogs, self.k_disc, self.k_gp, self.k_opex, self.k_np, self.k_aov):
            k_row.addWidget(c, 1)
        root.addLayout(k_row)

        # 10-Report Enterprise Analytics Hub with Left Categorized Report Sidebar
        hub_row = QHBoxLayout()
        hub_row.setSpacing(10)

        self.report_nav = QListWidget()
        self.report_nav.setFixedWidth(186)
        self.report_nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.report_nav.setStyleSheet(
            "QListWidget { background: #101929; border: 1px solid #24344F; border-radius: 10px; padding: 6px; font-size: 12px; }"
            "QListWidget::item { padding: 8px 10px; border-radius: 6px; color: #CBD5E1; margin-bottom: 2px; }"
            "QListWidget::item:selected { background: #1D4ED8; color: #FFFFFF; font-weight: 700; }"
            "QListWidget::item:hover:!selected { background: #1B2840; }"
        )
        hub_row.addWidget(self.report_nav)

        self.tabs = QTabWidget()
        self.tabs.tabBar().setVisible(False)
        self.tabs.currentChanged.connect(self._on_report_tab_changed)
        self.report_nav.currentRowChanged.connect(self._on_report_nav_clicked)
        hub_row.addWidget(self.tabs, 1)
        root.addLayout(hub_row, 1)

        # 1. Graphical P&L Overview
        ov_scroll = QScrollArea()
        ov_scroll.setWidgetResizable(True)
        ov_scroll.setFrameShape(QFrame.Shape.NoFrame)
        ov_body = QWidget()
        ov_l = QVBoxLayout(ov_body)
        ov_l.setContentsMargins(10, 10, 10, 10)
        ov_l.setSpacing(10)
        ov_scroll.setWidget(ov_body)

        # Chart card
        chart_card = QFrame()
        chart_card.setObjectName("SurfaceCard")
        cl = QVBoxLayout(chart_card)
        cl.setContentsMargins(16, 12, 16, 12)
        cl.setSpacing(6)
        ch_top = QHBoxLayout()
        ct_l = QVBoxLayout()
        ct_l.setSpacing(1)
        ch_title = QLabel("Revenue & Discount Trend")
        ch_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        ch_sub = QLabel("Daily net sales alongside discounts granted  ·  Hover any point for details")
        ch_sub.setStyleSheet("font-size: 11px; color: #64748B;")
        ct_l.addWidget(ch_title)
        ct_l.addWidget(ch_sub)
        ch_top.addLayout(ct_l)
        ch_top.addStretch()
        self.pill_loy = QLabel("Loyalty: ₹0.00")
        self.pill_cus = QLabel("Custom: ₹0.00")
        self.pill_cpn = QLabel("Coupons: ₹0.00")
        for pl, col in ((self.pill_loy, "#16A34A"), (self.pill_cus, "#D97706"), (self.pill_cpn, "#2563EB")):
            pl.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {col}; background: rgba(148,163,184,0.14); padding: 4px 9px; border-radius: 9px;")
            ch_top.addWidget(pl)
        cl.addLayout(ch_top)

        self.rev_chart = RevenueDiscountChart()
        cl.addWidget(self.rev_chart)

        leg = QHBoxLayout()
        leg.addStretch()
        for dot_c, ltxt in (("#16A34A", "Net revenue"), ("#F59E0B", "Discounts")):
            dl = QLabel(f"● {ltxt}")
            dl.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {dot_c}; margin-left: 10px;")
            leg.addWidget(dl)
        leg.addStretch()
        cl.addLayout(leg)
        ov_l.addWidget(chart_card)

        # Store-Owned vs Vendor Consignment Split Cards
        sp_row = QHBoxLayout()
        sp_row.setSpacing(10)
        self.own_card, self.own_badge, self.own_rows = _split_card("Store-Owned Inventory", "Net profit ₹0.00", "#16A34A")
        self.vnd_card, self.vnd_badge, self.vnd_rows = _split_card("Vendor Consignment Revenue", "Commission ₹0.00", "#2563EB")
        sp_row.addWidget(self.own_card, 1)
        sp_row.addWidget(self.vnd_card, 1)
        ov_l.addLayout(sp_row)

        # Payment Mix card
        pay_card = QFrame()
        pay_card.setObjectName("SurfaceCard")
        pyl = QVBoxLayout(pay_card)
        pyl.setContentsMargins(16, 12, 16, 12)
        pyl.setSpacing(6)
        py_title = QLabel("Payment Mode Mix")
        py_title.setStyleSheet("font-size: 13px; font-weight: 700;")
        pyl.addWidget(py_title)
        self.pay_bar = PaymentMixBar()
        pyl.addWidget(self.pay_bar)
        ov_l.addWidget(pay_card)

        # Detailed P&L table (for CSV export too)
        self.ov_tbl = make_table(["P&L Line Item", "Amount / Value", "Notes"], stretch_cols=[0, 2], row_height=32)
        self.ov_tbl.setMinimumHeight(240)
        ov_l.addWidget(self.ov_tbl)

        idx = self.tabs.addTab(ov_scroll, "P&&L Overview")
        self._tab_primary_table[idx] = self.ov_tbl

        # 2. GST & HSN Report (HSN Slabs + GSTR-1 B2CS Rate Summary + Invoice Register)
        gst_w = QWidget()
        gst_l = QVBoxLayout(gst_w)
        gst_l.setContentsMargins(10, 10, 10, 10)
        gst_l.setSpacing(8)
        self.gst_sum_lbl = QLabel("Loading GST summary…")
        self.gst_sum_lbl.setWordWrap(True)
        gst_l.addWidget(self.gst_sum_lbl)
        g_split = QSplitter(Qt.Orientation.Vertical)
        g_split.setHandleWidth(1)
        g_top = QSplitter(Qt.Orientation.Horizontal)
        g_top.setHandleWidth(1)
        self.hsn_tbl = make_table(["HSN Code", "GST %", "Qty", "Taxable Value", "CGST", "SGST", "Total GST", "Gross Value"], stretch_cols=[0], row_height=32)
        self.gst_b2cs_tbl = make_table(["B2CS Rate", "Taxable", "CGST", "SGST", "Total GST"], stretch_cols=[0], row_height=32)
        g_top.addWidget(self.hsn_tbl)
        g_top.addWidget(self.gst_b2cs_tbl)
        g_top.setStretchFactor(0, 3)
        g_top.setStretchFactor(1, 2)
        self.gst_inv_tbl = make_table(["Invoice #", "Date", "Channel", "Customer", "Taxable", "GST", "Total"], stretch_cols=[0, 3], row_height=32)
        g_split.addWidget(g_top)
        g_split.addWidget(self.gst_inv_tbl)
        gst_l.addWidget(g_split, 1)
        idx = self.tabs.addTab(gst_w, "GST && HSN")
        self._tab_primary_table[idx] = self.hsn_tbl

        # 3. SKUs & Margins
        sku_w = QWidget()
        sku_l = QVBoxLayout(sku_w)
        sku_l.setContentsMargins(10, 10, 10, 10)
        self.sku_tbl = make_table(
            ["Product", "Barcode", "Units", "Revenue", "COGS", "Profit", "Margin %", "Stock", "DOI Days", "Status"],
            stretch_cols=[0], row_height=34,
        )
        sku_l.addWidget(self.sku_tbl, 1)
        idx = self.tabs.addTab(sku_w, "SKU Velocity")
        self._tab_primary_table[idx] = self.sku_tbl

        # 4. Brands & Categories (auto-controlled by Settings -> Store Profile toggles)
        bc_w = QWidget()
        self._bc_tab = bc_w
        bc_l = QHBoxLayout(bc_w)
        bc_l.setContentsMargins(0, 6, 0, 0)
        bc_l.setSpacing(0)
        self.brand_tbl = make_table(["Brand", "Units", "Revenue", "Profit", "Margin %"], stretch_cols=[0], row_height=32)
        self.cat_tbl = make_table(["Category", "Units", "Revenue", "Profit", "Margin %"], stretch_cols=[0], row_height=32)
        bc_l.addWidget(self.brand_tbl, 1)
        bc_div = QFrame(); bc_div.setObjectName("HairlineV")
        bc_l.addWidget(bc_div)
        bc_l.addWidget(self.cat_tbl, 1)
        idx = self.tabs.addTab(bc_w, "Brands && Categories")
        self._tab_primary_table[idx] = self.brand_tbl

        # 5. Customers, Pay Later Statement & Receivable Aging
        cu_w = QWidget()
        cu_l = QVBoxLayout(cu_w)
        cu_l.setContentsMargins(10, 10, 10, 10)
        cu_l.setSpacing(8)
        self.cu_sum_lbl = QLabel("")
        self.cu_sum_lbl.setWordWrap(True)
        cu_l.addWidget(self.cu_sum_lbl)
        cu_vsp = QSplitter(Qt.Orientation.Vertical)
        cu_vsp.setHandleWidth(1)
        cu_sp = QSplitter(Qt.Orientation.Horizontal)
        cu_sp.setHandleWidth(1)
        self.aging_tbl = make_table(["Aging Bucket", "Customers", "Outstanding"], stretch_cols=[0], row_height=32)
        self.pl_due_tbl = make_table(["Pay Later Customer", "Mobile", "Live Due", "Credit Limit", "Used %"], stretch_cols=[0], row_height=32)
        cu_sp.addWidget(self.aging_tbl)
        cu_sp.addWidget(self.pl_due_tbl)
        cu_sp.setStretchFactor(0, 2)
        cu_sp.setStretchFactor(1, 3)
        self.top_cust_tbl = make_table(["Top Buyer", "Mobile", "Bills", "Total Spend", "AOV"], stretch_cols=[0], row_height=30)
        cu_vsp.addWidget(cu_sp)
        cu_vsp.addWidget(self.top_cust_tbl)
        cu_vsp.setStretchFactor(0, 3)
        cu_vsp.setStretchFactor(1, 2)
        cu_l.addWidget(cu_vsp, 1)
        idx = self.tabs.addTab(cu_w, "Customers && Pay Later")
        self._tab_primary_table[idx] = self.pl_due_tbl

        # 5b. Stock Ownership & Partner/Distributor Valuation (Store Direct vs Distributor vs Commission Partner)
        own_w = QWidget()
        own_l = QVBoxLayout(own_w)
        own_l.setContentsMargins(10, 10, 10, 10)
        own_l.setSpacing(8)
        self.own_sum_lbl = QLabel("Loading stock ownership breakdown…")
        self.own_sum_lbl.setWordWrap(True)
        own_l.addWidget(self.own_sum_lbl)
        self.owner_tbl = make_table(
            ["Owner / Vendor", "Ownership Type", "SKUs", "Units", "Cost Value", "Retail Value", "Share %", "Comm %", "Period Sales", "Comm Earned", "Pending Payable"],
            stretch_cols=[0, 1],
            row_height=34,
        )
        own_l.addWidget(self.owner_tbl, 1)
        idx = self.tabs.addTab(own_w, "Stock Ownership")
        self._tab_primary_table[idx] = self.owner_tbl

        # 6. Inventory Health, Expiry & ABC Pareto Classification
        in_w = QWidget()
        in_l = QVBoxLayout(in_w)
        in_l.setContentsMargins(10, 10, 10, 10)
        in_l.setSpacing(8)
        self.inv_sum_lbl = QLabel("")
        self.inv_sum_lbl.setWordWrap(True)
        in_l.addWidget(self.inv_sum_lbl)
        in_vsp = QSplitter(Qt.Orientation.Vertical)
        in_vsp.setHandleWidth(1)
        in_sp = QSplitter(Qt.Orientation.Horizontal)
        in_sp.setHandleWidth(1)
        self.exp_bkt_tbl = make_table(["Expiry Bucket", "Items", "Qty", "Value"], stretch_cols=[0], row_height=32)
        self.exp_item_tbl = make_table(["Expiring Item", "Batch", "Expiry", "Qty", "Value"], stretch_cols=[0], row_height=32)
        self.dead_stock_tbl = make_table(["Dead Stock Item", "SKU", "Stock", "Tied-Up Value"], stretch_cols=[0], row_height=32)
        in_sp.addWidget(self.exp_bkt_tbl)
        in_sp.addWidget(self.exp_item_tbl)
        in_sp.addWidget(self.dead_stock_tbl)
        self.abc_tbl = make_table(["ABC Class", "Product", "SKU", "Revenue", "Share %", "Cumulative %"], stretch_cols=[1], row_height=30)
        in_vsp.addWidget(in_sp)
        in_vsp.addWidget(self.abc_tbl)
        in_vsp.setStretchFactor(0, 3)
        in_vsp.setStretchFactor(1, 2)
        in_l.addWidget(in_vsp, 1)
        idx = self.tabs.addTab(in_w, "Inventory Health")
        self._tab_primary_table[idx] = self.dead_stock_tbl

        # 7. Discounts & Vendors
        dv_w = QWidget()
        dv_l = QHBoxLayout(dv_w)
        dv_l.setContentsMargins(0, 6, 0, 0)
        dv_l.setSpacing(0)
        self.disc_tbl = make_table(["Discount Metric", "Value"], stretch_cols=[0], row_height=32)
        self.vend_tbl = make_table(["Vendor", "Sales", "Commission", "Payable"], stretch_cols=[0], row_height=32)
        dv_l.addWidget(self.disc_tbl, 1)
        dv_div = QFrame(); dv_div.setObjectName("HairlineV")
        dv_l.addWidget(dv_div)
        dv_l.addWidget(self.vend_tbl, 1)
        idx = self.tabs.addTab(dv_w, "Discounts && Vendors")
        self._tab_primary_table[idx] = self.disc_tbl

        # 8. Accounting Snapshot
        ac_w = QWidget()
        ac_l = QVBoxLayout(ac_w)
        ac_l.setContentsMargins(10, 10, 10, 10)
        self.acc_tbl = make_table(["Category", "Account Line", "Amount"], stretch_cols=[1], row_height=34)
        ac_l.addWidget(self.acc_tbl, 1)
        idx = self.tabs.addTab(ac_w, "Double-Entry Snapshot")
        self._tab_primary_table[idx] = self.acc_tbl

        # 9. Operations: Peak Hours (24h) & Cashier Performance
        op_w = QWidget()
        op_l = QVBoxLayout(op_w)
        op_l.setContentsMargins(10, 10, 10, 10)
        op_l.setSpacing(8)
        self.op_sum_lbl = QLabel("")
        op_l.addWidget(self.op_sum_lbl)
        op_sp = QSplitter(Qt.Orientation.Horizontal)
        op_sp.setHandleWidth(1)
        self.cashier_tbl = make_table(["Cashier", "Bills", "Revenue", "Discounts", "Avg Bill"], stretch_cols=[0], row_height=32)
        self.hourly_tbl = make_table(["Hour", "Bills", "Sales Revenue"], stretch_cols=[0], row_height=30)
        op_sp.addWidget(self.cashier_tbl)
        op_sp.addWidget(self.hourly_tbl)
        op_l.addWidget(op_sp, 1)
        idx = self.tabs.addTab(op_w, "Operations && Cashiers")
        self._tab_primary_table[idx] = self.cashier_tbl

        # 10. Full Enterprise Report Catalog (CA Exports, Trial Balance, Daybook, Cash Flow, Stock, GST)
        cat_w = QWidget()
        cat_l = QVBoxLayout(cat_w)
        cat_l.setContentsMargins(10, 10, 10, 10)
        cat_l.setSpacing(8)
        cat_hdr = QLabel("One-click server-generated CA audit exports, GSTR-1 registers & operational CSV packs for the selected date range:")
        cat_hdr.setStyleSheet("font-size: 12px; color: #94A3B8;")
        cat_l.addWidget(cat_hdr)
        self.report_catalog_tbl = make_table(
            ["Domain", "Report Name", "Description", "Export Type"],
            stretch_cols=[1, 2],
            row_height=34,
        )
        catalog_rows = [
            ("CA Audit Bundle", "Multi-Sheet CA Audit Pack (Excel .xlsx)", "All P&L, GST, HSN, SKUs, Inventory & Ledger tabs in one workbook", "ca_excel"),
            ("Tally Integration", "Tally Prime Accounting Vouchers (.xml)", "Ready-to-import Sales, Purchase & Receipt vouchers for Tally Prime", "tally_xml"),
            ("P&L & Finance", "Profit & Loss Statement (EBITDA)", "Gross sales, returns, discounts, COGS, OpEx & net margin", "pnl"),
            ("P&L & Finance", "Accounting Ledger & Balance Snapshot", "Cash in till, Bank/UPI, AR, AP, Inventory valuation & GST liability", "accounting"),
            ("Tax & Compliance", "GSTR-1 HSN & Slab Summary", "Discount-prorated taxable value, CGST, SGST & exempt turnover", "gst"),
            ("Tax & Compliance", "GSTR-1 B2CS Rate-Wise Summary", "Rate-wise taxable value, CGST, SGST & document series counts", "gstr1_b2cs"),
            ("Sales & Catalog", "SKU Velocity & Margin Economics", "Per-SKU units, revenue, COGS, margin %, stock on hand & DOI days", "skus"),
            ("Sales & Catalog", "Brand Performance & Market Share", "Brand-wise revenue, COGS, profit, margin % & share", "brands"),
            ("Sales & Catalog", "Category Margin Contribution", "Category-wise sales, profit, margin % & unique SKUs", "categories"),
            ("Customers & Credit", "Pay Later & Customer Credit Statement", "Opening due, new credit granted, Cash/UPI recoveries & live customer dues", "pay_later"),
            ("Customers & Credit", "Top Buyers & Retention Report", "Identified buyers, repeat rate, total spend & AOV", "customers"),
            ("Inventory & Ownership", "Stock Ownership & Partner Valuation", "Store Direct vs Distributor (Store-Owned) vs Commission Partner shelf value", "stock_ownership"),
            ("Inventory & Expiry", "Dead Stock & Expiry Audit Pack", "Zero-sale tied-up capital + expired / 15d / 30d / 60d batches", "inventory"),
            ("Inventory & Expiry", "ABC Pareto Inventory Classification", "Class A (80% rev), Class B (15%), Class C (5%) stock prioritization", "abc"),
            ("Offers & Leakage", "Discounts, Loyalty & Gifts Audit", "Every discounted bill, manual override, loyalty milestone & gift cost", "discounts"),
            ("Suppliers & AP", "Consignment Vendor Settlement & STR", "Inward units, sell-through rate %, commission & pending payout", "vendors"),
            ("Operations & Staff", "Cashier Productivity & Shift Audit", "Cashier-wise bills, revenue, discounts, AOV & shifts", "operations"),
        ]
        self.report_catalog_tbl.setRowCount(len(catalog_rows))
        for ri, (dom, rname, rdesc, rtype) in enumerate(catalog_rows):
            set_cell(self.report_catalog_tbl, ri, 0, dom, bold=True, user_data=rtype)
            set_cell(self.report_catalog_tbl, ri, 1, rname, bold=True)
            set_cell(self.report_catalog_tbl, ri, 2, rdesc)
            set_cell(self.report_catalog_tbl, ri, 3, rtype.upper())
        self.report_catalog_tbl.doubleClicked.connect(lambda _: self._download_selected_ca_report())
        cat_l.addWidget(self.report_catalog_tbl, 1)
        cat_bar = QHBoxLayout()
        cat_bar.addWidget(make_btn("Excel CA Audit Pack (.xlsx)", "PrimaryBtn", lambda: self._download_ca_report_type("ca_excel")))
        cat_bar.addWidget(make_btn("Tally Prime XML (.xml)", "", lambda: self._download_ca_report_type("tally_xml")))
        cat_bar.addStretch()
        cat_bar.addWidget(make_btn("Download Selected Report…", "SuccessBtn", self._download_selected_ca_report))
        cat_l.addLayout(cat_bar)
        idx = self.tabs.addTab(cat_w, "CA Export Hub")
        self._tab_primary_table[idx] = self.report_catalog_tbl

        # Populate Categorized Report Sidebar
        nav_labels = [
            "P&L Overview",
            "GST, HSN & B2CS",
            "SKU Velocity",
            "Brands & Categories",
            "Customers & Pay Later",
            "Stock Ownership",
            "Inventory & ABC",
            "Discounts & Vendors",
            "Double-Entry Books",
            "Operations & Cashiers",
            "CA / Excel / Tally Hub",
        ]
        for i_nav, lbl in enumerate(nav_labels):
            it = QListWidgetItem(lbl)
            it.setData(Qt.ItemDataRole.UserRole, i_nav)
            self.report_nav.addItem(it)
        self.report_nav.setCurrentRow(0)

        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)

    def _on_report_nav_clicked(self, row: int):
        if 0 <= row < self.tabs.count() and self.tabs.currentIndex() != row:
            self.tabs.setCurrentIndex(row)

    def _on_report_tab_changed(self, idx: int):
        if hasattr(self, "report_nav") and 0 <= idx < self.report_nav.count():
            if self.report_nav.currentRow() != idx:
                self.report_nav.blockSignals(True)
                self.report_nav.setCurrentRow(idx)
                self.report_nav.blockSignals(False)
        self._filter_active_tables()

    def _on_period_changed(self):
        is_custom = (self.period_cb.currentData() == "custom")
        self.start_dt.setVisible(is_custom)
        self.end_dt.setVisible(is_custom)
        self.apply_custom_btn.setVisible(is_custom)
        if not is_custom:
            self.on_show()

    def _current_query_params(self) -> dict:
        flt = self.period_cb.currentData() or "30d"
        sid = load_config().get("active_store_id")
        ch = self.channel_cb.currentData() or "ALL"
        params = {"filter": flt, "channel": ch}
        if sid:
            params["store_id"] = sid
        if flt == "custom":
            params["start_date"] = self.start_dt.date().toString("yyyy-MM-dd")
            params["end_date"] = self.end_dt.date().toString("yyyy-MM-dd")
        return params

    def _apply_feature_flags(self, store_data: dict | None = None):
        feats = resolve_features(store_data)
        cats_on = bool(feats.get("use_categories", True))
        brands_on = bool(feats.get("use_brands", True))
        bc_idx = self.tabs.indexOf(self._bc_tab)
        bc_vis = cats_on or brands_on
        self.tabs.setTabVisible(bc_idx, bc_vis)
        self.brand_tbl.setVisible(brands_on)
        self.cat_tbl.setVisible(cats_on)
        if brands_on and cats_on:
            self.tabs.setTabText(bc_idx, "Brands && Categories")
            bc_nav_lbl = "Brands & Categories"
        elif brands_on:
            self.tabs.setTabText(bc_idx, "Brands")
            bc_nav_lbl = "Brands"
        elif cats_on:
            self.tabs.setTabText(bc_idx, "Categories")
            bc_nav_lbl = "Categories"
        else:
            bc_nav_lbl = "Brands & Categories"
        if hasattr(self, "report_nav") and 0 <= bc_idx < self.report_nav.count():
            nav_it = self.report_nav.item(bc_idx)
            if nav_it is not None:
                nav_it.setHidden(not bc_vis)
                nav_it.setText(bc_nav_lbl)
        if not self.tabs.isTabVisible(self.tabs.currentIndex()):
            self.tabs.setCurrentIndex(0)

    def on_show(self):
        self._apply_feature_flags()
        feats = resolve_features()
        params = self._current_query_params()
        self.error_banner.setVisible(False)

        endpoints = ["overview", "gst", "skus", "customers", "inventory", "discounts", "vendors", "accounting", "operations"]
        if feats.get("use_brands", True):
            endpoints.append("brands")
        if feats.get("use_categories", True):
            endpoints.append("categories")

        def fetch_all():
            from concurrent.futures import ThreadPoolExecutor
            out = {}
            failed = []

            def _one(ep):
                try:
                    return ep, api.get(f"/admin/analytics/{ep}/", params=params, timeout=12.0), None
                except Exception as exc:
                    return ep, {}, str(exc)

            with ThreadPoolExecutor(max_workers=6) as pool:
                for ep, res, err in pool.map(_one, endpoints):
                    out[ep] = res
                    if err:
                        failed.append(f"{ep}: {err}")
            out["_failed_endpoints"] = failed
            return out

        run_async(
            fetch_all,
            on_success=self._populate_all,
            on_error=lambda m: (self.error_banner.setText(f"Could not load reports: {m}"), self.error_banner.setVisible(True)),
        )

    def _populate_all(self, data: dict):
        self.tabs.setUpdatesEnabled(False)
        try:
            self._populate_all_body(data)
        finally:
            self.tabs.setUpdatesEnabled(True)

    def _populate_all_body(self, data: dict):
        failed = data.get("_failed_endpoints") or []
        if failed:
            self.error_banner.setText(f"Partial load warning ({len(failed)} report section(s) failed): " + " | ".join(failed[:3]))
            self.error_banner.setVisible(True)
        else:
            self.error_banner.setVisible(False)

        dark = (load_config().get("theme") or "dark").lower() == "dark"
        banner_css = (
            "font-size: 12px; font-weight: 700; color: #E2E8F0; padding: 7px 10px; "
            "background: #17253D; border: 1px solid #24344F; border-radius: 7px;"
            if dark
            else "font-size: 12px; font-weight: 700; color: #172B4D; padding: 7px 10px; "
            "background: #F1F5F9; border: 1px solid #E2E8F0; border-radius: 7px;"
        )
        for lbl in (self.gst_sum_lbl, self.cu_sum_lbl, self.own_sum_lbl, self.inv_sum_lbl, self.op_sum_lbl):
            lbl.setStyleSheet(banner_css)

        ov_wrap = data.get("overview") or {}
        ov = ov_wrap.get("overview") or {}
        split = ov_wrap.get("inventory_split") or {}
        timeline = ov_wrap.get("timeline") or []
        pay_bd = ov_wrap.get("payment_breakdown") or {}

        rev = float(ov.get("total_revenue") or 0)
        cogs = float(ov.get("cogs") or 0)
        disc = float(ov.get("total_discounts_granted") or 0)
        gp = float(ov.get("gross_profit") or 0)
        opex = float(ov.get("operating_expenses") or 0)
        np_val = float(ov.get("net_operating_profit") or 0)
        orders = int(ov.get("total_orders") or 0)
        units = float(ov.get("total_units_sold") or 0)
        units_lbl = f"{units:,.0f}" if units == int(units) else f"{units:,.2f}"

        green = "#4ADE80" if dark else "#15803D"
        red = "#F87171" if dark else "#DC2626"
        amber = "#FBBF24" if dark else "#D97706"

        self.k_turnover.set_data(fmt_inr(rev), f"{orders:,} bills")
        self.k_cogs.set_data(fmt_inr(cogs), "Purchase cost")
        self.k_disc.set_data(f"-{fmt_inr(disc)}", f"{float(ov.get('discount_rate_pct') or 0):.2f}% · {int(ov.get('discounted_orders_count') or 0)} bills", amber)
        self.k_gp.set_data(fmt_inr(gp), f"{float(ov.get('gross_margin_pct') or 0):.2f}% margin", green if gp >= 0 else red)
        self.k_opex.set_data(fmt_inr(opex), "Rent, freight, staff", red)
        self.k_np.set_data(fmt_inr(np_val), f"{float(ov.get('net_margin_pct') or 0):.2f}% net", green if np_val >= 0 else red)
        self.k_aov.set_data(fmt_inr(ov.get("aov") or 0), f"{units_lbl} units sold")

        # Trend pills + charts
        self.pill_loy.setText(f"Loyalty: {fmt_inr(ov.get('loyalty_discounts_granted') or 0)}")
        self.pill_cus.setText(f"Custom: {fmt_inr(ov.get('pos_custom_discounts_granted') or 0)}")
        self.pill_cpn.setText(f"Coupons: {fmt_inr(ov.get('online_coupon_discounts_granted') or 0)}")
        self.rev_chart.set_points(timeline)
        self.pay_bar.set_breakdown(pay_bd)

        # Store-Owned Inventory card
        own_rev = float(split.get("store_own_revenue") or 0)
        own_cogs = float(split.get("store_cogs") or 0)
        own_prof = float(split.get("store_own_profit") or 0)
        own_margin = (own_prof / own_rev * 100) if own_rev > 0 else 0.0
        self.own_badge.setText(f"Net profit {fmt_inr(own_prof)}")
        own_data = [
            ("Gross retail value (before discounts)", fmt_inr(own_rev), None),
            ("Purchase cost (COGS)", f"-{fmt_inr(own_cogs)}", red),
            ("Less discounts granted", f"-{fmt_inr(disc)}", amber),
            ("Store net gross margin", f"{own_margin:.1f}%", green if own_margin >= 0 else red),
        ]
        for (kl, vl), (k, v, c) in zip(self.own_rows, own_data):
            kl.setText(k)
            vl.setText(v)
            vl.setStyleSheet(f"font-size: 12.5px; font-weight: 700;" + (f" color: {c};" if c else ""))

        # Vendor Consignment Revenue card
        v_gross = float(split.get("vendor_gross_sales") or 0)
        v_comm = float(split.get("vendor_commission_earned") or 0)
        v_pend = float(split.get("vendor_payout_pending") or 0)
        v_paid = float(split.get("vendor_payout_settled") or 0)
        self.vnd_badge.setText(f"Commission {fmt_inr(v_comm)}")
        self.vnd_badge.setStyleSheet(
            f"font-size: 11.5px; font-weight: 700; color: {'#60A5FA' if dark else '#1D4ED8'}; "
            "background: rgba(37,99,235,0.14); padding: 3px 9px; border-radius: 10px;"
        )
        vnd_data = [
            ("Total vendor gross sales", fmt_inr(v_gross), None),
            ("Vendor payable pending", fmt_inr(v_pend), amber if v_pend > 0 else None),
            ("Vendor settled / paid", fmt_inr(v_paid), green if v_paid > 0 else None),
            ("Own revenue share", f"{100.0 if (own_rev + v_gross) == 0 else (own_rev / (own_rev + v_gross) * 100):.1f}%", None),
        ]
        for (kl, vl), (k, v, c) in zip(self.vnd_rows, vnd_data):
            kl.setText(k)
            vl.setText(v)
            vl.setStyleSheet(f"font-size: 12.5px; font-weight: 700;" + (f" color: {c};" if c else ""))

        # P&L table
        ov_rows = [
            ("Gross Sales (before discounts)", fmt_inr(ov.get("gross_sales_before_discounts") or 0), "MRP/rate billed total"),
            ("Total Discounts Granted", fmt_inr(disc), f"Rate: {float(ov.get('discount_rate_pct') or 0):.2f}%  ({int(ov.get('discounted_orders_count') or 0)} bills)"),
            ("  • POS Custom Discounts", fmt_inr(ov.get("pos_custom_discounts_granted") or 0), "Manual counter discounts"),
            ("  • Loyalty Discounts", fmt_inr(ov.get("loyalty_discounts_granted") or 0), "Milestone redemptions"),
            ("  • Online Coupons", fmt_inr(ov.get('online_coupon_discounts_granted') or 0), "Promotional codes"),
            ("Carry Bag Revenue", fmt_inr(ov.get("carry_bag_revenue") or 0), "Handling / bag charges"),
            ("Net Turnover", fmt_inr(rev), "Actual realized sales"),
            ("Cost of Goods Sold (COGS)", fmt_inr(cogs), "Purchase cost of sold units"),
            ("Gross Profit", fmt_inr(gp), f"Margin: {float(ov.get('gross_margin_pct') or 0):.2f}%"),
            ("Operating Expenses", fmt_inr(ov.get("store_opex") or 0), "Rent, salary, utilities"),
            ("Transport / Freight", fmt_inr(ov.get("transport_freight") or 0), "Inbound freight"),
            ("Net Profit (EBITDA)", fmt_inr(np_val), f"Net margin: {float(ov.get('net_margin_pct') or 0):.2f}%"),
        ]
        self.ov_tbl.setRowCount(len(ov_rows))
        for i, (m, val, note) in enumerate(ov_rows):
            is_prof = "Profit" in m
            p_col = None
            if is_prof:
                p_col = red if (str(val).startswith("-") or (m.startswith("Net Profit") and np_val < 0) or (m.startswith("Gross Profit") and gp < 0)) else green
            set_cell(self.ov_tbl, i, 0, m, bold=("Net" in m or "Gross Profit" in m))
            set_cell(self.ov_tbl, i, 1, val, align_right=True, bold=True, color=p_col)
            set_cell(self.ov_tbl, i, 2, note, color="#94A3B8" if dark else "#64748B")

        # 2. GST & HSN + GSTR-1 B2CS & Table 13 Doc Summary
        gst = data.get("gst") or {}
        gs = gst.get("summary") or {}
        ds13 = gst.get("document_summary") or {}
        doc_part = ""
        if ds13.get("from_invoice"):
            doc_part = (
                f"\nGSTR-1 Table 13 Series: {ds13.get('from_invoice')} → {ds13.get('to_invoice')}   ·   "
                f"Issued: {int(ds13.get('total_issued') or 0)}   ·   Cancelled: {int(ds13.get('cancelled_count') or 0)}   ·   "
                f"Net Valid: {int(ds13.get('net_issued') or 0)}"
            )
        self.gst_sum_lbl.setText(
            f"Invoices: {int(gs.get('invoices_count') or 0)}   ·   Taxable: {fmt_inr(gs.get('taxable_value') or 0)}   ·   "
            f"Exempt: {fmt_inr(gs.get('exempt_sales') or 0)}   ·   CGST: {fmt_inr(gs.get('cgst_total') or 0)}   ·   "
            f"SGST: {fmt_inr(gs.get('sgst_total') or 0)}   ·   Total GST: {fmt_inr(gs.get('total_gst') or 0)}{doc_part}"
        )
        slabs = gst.get("hsn_slabs") or []
        self.hsn_tbl.setRowCount(len(slabs))
        for i, s in enumerate(slabs):
            set_cell(self.hsn_tbl, i, 0, s.get("hsn_code") or "—", bold=True)
            set_cell(self.hsn_tbl, i, 1, f"{float(s.get('gst_rate') or 0):g}%", align_right=True)
            set_cell(self.hsn_tbl, i, 2, f"{float(s.get('qty') or 0):g}", align_right=True)
            set_cell(self.hsn_tbl, i, 3, fmt_inr(s.get("taxable_value") or 0), align_right=True)
            set_cell(self.hsn_tbl, i, 4, fmt_inr(s.get("cgst_amount") or 0), align_right=True)
            set_cell(self.hsn_tbl, i, 5, fmt_inr(s.get("sgst_amount") or 0), align_right=True)
            set_cell(self.hsn_tbl, i, 6, fmt_inr(s.get("total_gst") or 0), align_right=True, bold=True)
            set_cell(self.hsn_tbl, i, 7, fmt_inr(s.get("gross_value") or 0), align_right=True, bold=True)

        b2cs = gst.get("b2cs_slabs") or []
        self.gst_b2cs_tbl.setRowCount(len(b2cs))
        for i, b in enumerate(b2cs):
            set_cell(self.gst_b2cs_tbl, i, 0, f"{float(b.get('gst_rate') or 0):g}%", bold=True)
            set_cell(self.gst_b2cs_tbl, i, 1, fmt_inr(b.get("taxable_value") or 0), align_right=True)
            set_cell(self.gst_b2cs_tbl, i, 2, fmt_inr(b.get("cgst_amount") or 0), align_right=True)
            set_cell(self.gst_b2cs_tbl, i, 3, fmt_inr(b.get("sgst_amount") or 0), align_right=True)
            set_cell(self.gst_b2cs_tbl, i, 4, fmt_inr(b.get("total_gst") or 0), align_right=True, bold=True)

        invs = gst.get("invoice_register") or []
        self.gst_inv_tbl.setUpdatesEnabled(False)
        try:
            self.gst_inv_tbl.setRowCount(len(invs))
            for i, iv in enumerate(invs):
                gst_val = iv.get("tax_amount") if iv.get("tax_amount") is not None else (iv.get("total_gst") or 0)
                set_cell(self.gst_inv_tbl, i, 0, iv.get("invoice_number") or "—", bold=True)
                set_cell(self.gst_inv_tbl, i, 1, str(iv.get("date") or "")[:10])
                set_cell(self.gst_inv_tbl, i, 2, iv.get("channel") or "POS")
                set_cell(self.gst_inv_tbl, i, 3, iv.get("customer_name") or "Walk-in")
                set_cell(self.gst_inv_tbl, i, 4, fmt_inr(iv.get("taxable_value") or 0), align_right=True)
                set_cell(self.gst_inv_tbl, i, 5, fmt_inr(gst_val), align_right=True)
                set_cell(self.gst_inv_tbl, i, 6, fmt_inr(iv.get("total_amount") or iv.get("gross_value") or 0), align_right=True, bold=True)
        finally:
            self.gst_inv_tbl.setUpdatesEnabled(True)

        # 3. SKUs & Margins
        skus = (data.get("skus") or {}).get("skus") or []
        self.sku_tbl.setUpdatesEnabled(False)
        try:
            self.sku_tbl.setRowCount(len(skus))
            for i, s in enumerate(skus):
                st = str(s.get("status") or "NORMAL")
                set_cell(self.sku_tbl, i, 0, s.get("name") or "—", bold=True)
                set_cell(self.sku_tbl, i, 1, s.get("barcode") or "—")
                set_cell(self.sku_tbl, i, 2, str(s.get("units_sold") or 0), align_right=True)
                set_cell(self.sku_tbl, i, 3, fmt_inr(s.get("revenue") or 0), align_right=True)
                set_cell(self.sku_tbl, i, 4, fmt_inr(s.get("cogs") or 0), align_right=True)
                prof_v = float(s.get("profit") or 0)
                set_cell(self.sku_tbl, i, 5, fmt_inr(prof_v), align_right=True, bold=True, color=green if prof_v >= 0 else red)
                set_cell(self.sku_tbl, i, 6, f"{float(s.get('margin_pct') or 0):.1f}%", align_right=True)
                set_cell(self.sku_tbl, i, 7, f"{float(s.get('current_stock') or 0):g}", align_right=True)
                set_cell(self.sku_tbl, i, 8, f"{float(s.get('doi_days') or 0):.1f}", align_right=True)
                set_cell(self.sku_tbl, i, 9, st.replace("_", " "), color=red if "CRIT" in st or "OUT" in st else None, bold=("CRIT" in st))
        finally:
            self.sku_tbl.setUpdatesEnabled(True)

        # 4. Brands & Categories
        brands = (data.get("brands") or {}).get("brands") or []
        self.brand_tbl.setRowCount(len(brands))
        for i, b in enumerate(brands):
            set_cell(self.brand_tbl, i, 0, b.get("brand_name") or "Unbranded", bold=True)
            set_cell(self.brand_tbl, i, 1, str(b.get("units_sold") or 0), align_right=True)
            set_cell(self.brand_tbl, i, 2, fmt_inr(b.get("revenue") or 0), align_right=True)
            b_prof = float(b.get("gross_profit") or 0)
            set_cell(self.brand_tbl, i, 3, fmt_inr(b_prof), align_right=True, color=green if b_prof >= 0 else red)
            set_cell(self.brand_tbl, i, 4, f"{float(b.get('gross_margin_pct') or 0):.1f}%", align_right=True)

        cats = (data.get("categories") or {}).get("categories") or []
        self.cat_tbl.setRowCount(len(cats))
        for i, c in enumerate(cats):
            set_cell(self.cat_tbl, i, 0, c.get("category_name") or "Other", bold=True)
            set_cell(self.cat_tbl, i, 1, str(c.get("units_sold") or 0), align_right=True)
            set_cell(self.cat_tbl, i, 2, fmt_inr(c.get("revenue") or 0), align_right=True)
            c_prof = float(c.get("gross_profit") or 0)
            set_cell(self.cat_tbl, i, 3, fmt_inr(c_prof), align_right=True, color=green if c_prof >= 0 else red)
            set_cell(self.cat_tbl, i, 4, f"{float(c.get('gross_margin_pct') or 0):.1f}%", align_right=True)

        # 5. Customers, Pay Later Statement & Aging
        cu = data.get("customers") or {}
        cs = cu.get("summary") or {}
        pls = cu.get("pay_later_summary") or {}
        self.cu_sum_lbl.setText(
            f"Pay Later Opening Due: {fmt_inr(pls.get('opening_due') or 0)}   ·   "
            f"New Credit Given: {fmt_inr(pls.get('new_credit_given') or 0)}   ·   "
            f"Recovered: {fmt_inr(pls.get('recovered_total') or 0)} "
            f"(Cash {fmt_inr(pls.get('recovered_cash') or 0)} + UPI/Bank {fmt_inr(pls.get('recovered_upi_bank') or 0)})   ·   "
            f"Live Closing Due: {fmt_inr(pls.get('closing_live_due') or cs.get('total_due_outstanding') or 0)} "
            f"({int(pls.get('due_customers_count') or cs.get('due_customers_count') or 0)} customers)\n"
            f"Identified Buyers: {int(cs.get('identified_buyers') or 0)}   ·   Repeat Buyers: {int(cs.get('repeat_buyers') or 0)} "
            f"({float(cs.get('repeat_rate_pct') or 0):.1f}%)   ·   Collection Rate: {float(pls.get('collection_rate_pct') or 0):.1f}%"
        )
        ag = cu.get("due_aging") or []
        self.aging_tbl.setRowCount(len(ag))
        for i, a in enumerate(ag):
            set_cell(self.aging_tbl, i, 0, a.get("bucket") or "—", bold=True)
            set_cell(self.aging_tbl, i, 1, str(a.get("count") or 0), align_right=True)
            set_cell(self.aging_tbl, i, 2, fmt_inr(a.get("amount") or 0), align_right=True, bold=True, color=red if float(a.get("amount") or 0) > 0 else None)

        pl_custs = cu.get("pay_later_customers") or []
        self.pl_due_tbl.setRowCount(len(pl_custs))
        for i, c in enumerate(pl_custs):
            lim = c.get("credit_limit")
            used = c.get("utilized_pct")
            set_cell(self.pl_due_tbl, i, 0, c.get("name") or "Customer", bold=True)
            set_cell(self.pl_due_tbl, i, 1, c.get("phone") or "—")
            set_cell(self.pl_due_tbl, i, 2, fmt_inr(c.get("total_due") or 0), align_right=True, bold=True, color=red)
            set_cell(self.pl_due_tbl, i, 3, fmt_inr(lim) if lim is not None else "No Limit", align_right=True)
            set_cell(self.pl_due_tbl, i, 4, f"{float(used):.0f}%" if used is not None else "—", align_right=True, color=amber if (used and float(used) >= 80) else None)

        tc = cu.get("top_customers") or []
        self.top_cust_tbl.setRowCount(len(tc))
        for i, c in enumerate(tc):
            set_cell(self.top_cust_tbl, i, 0, c.get("name") or "Walk-in", bold=True)
            set_cell(self.top_cust_tbl, i, 1, c.get("phone") or "—")
            set_cell(self.top_cust_tbl, i, 2, str(c.get("orders") or 0), align_right=True)
            set_cell(self.top_cust_tbl, i, 3, fmt_inr(c.get("total_spend") or 0), align_right=True, bold=True)
            set_cell(self.top_cust_tbl, i, 4, fmt_inr(c.get("aov") or 0), align_right=True)

        # 5b. Stock Ownership & Partner/Distributor Valuation
        inv = data.get("inventory") or {}
        os_sum = inv.get("stock_ownership_summary") or {}
        self.own_sum_lbl.setText(
            f"Total Store Shelf Stock (Cost): {fmt_inr(os_sum.get('grand_total_cost') or 0)}  (Retail: {fmt_inr(os_sum.get('grand_total_retail') or 0)})\n"
            f"Store-Owned Total: {fmt_inr(os_sum.get('store_owned_total_cost') or 0)} ({float(os_sum.get('store_owned_share_pct') or 0):.1f}%) "
            f"[Direct: {fmt_inr(os_sum.get('store_direct_cost') or 0)} + Distributor Purchased: {fmt_inr(os_sum.get('distributor_owned_cost') or 0)}]   ·   "
            f"Commission Partner Stock: {fmt_inr(os_sum.get('consignment_partner_cost') or 0)} ({float(os_sum.get('consignment_share_pct') or 0):.1f}%)   ·   "
            f"Comm Earned: {fmt_inr(os_sum.get('total_commission_earned') or 0)}   ·   "
            f"Pending Payables: Partner {fmt_inr(os_sum.get('total_partner_payout_pending') or 0)} + Distributor AP {fmt_inr(os_sum.get('total_distributor_ap_pending') or 0)}"
        )
        own_rows = inv.get("stock_ownership_by_vendor") or []
        self.owner_tbl.setRowCount(len(own_rows))
        for i, r in enumerate(own_rows):
            ot = str(r.get("owner_type") or "")
            ot_col = green if ot in ("STORE_DIRECT", "DISTRIBUTOR_OWNED") else "#60A5FA"
            set_cell(self.owner_tbl, i, 0, r.get("owner_name") or "—", bold=True)
            set_cell(self.owner_tbl, i, 1, r.get("owner_label") or ot, bold=True, color=ot_col)
            set_cell(self.owner_tbl, i, 2, str(int(r.get("sku_count") or 0)), align_right=True)
            set_cell(self.owner_tbl, i, 3, f"{float(r.get('units_on_shelf') or 0):g}", align_right=True)
            set_cell(self.owner_tbl, i, 4, fmt_inr(r.get("cost_value") or 0), align_right=True, bold=True)
            set_cell(self.owner_tbl, i, 5, fmt_inr(r.get("retail_value") or 0), align_right=True)
            set_cell(self.owner_tbl, i, 6, f"{float(r.get('share_pct') or 0):.1f}%", align_right=True)
            set_cell(self.owner_tbl, i, 7, f"{float(r.get('commission_rate_pct') or 0):g}%" if ot == "CONSIGNMENT_PARTNER" else "—", align_right=True)
            set_cell(self.owner_tbl, i, 8, fmt_inr(r.get("period_sales") or 0), align_right=True)
            set_cell(self.owner_tbl, i, 9, fmt_inr(r.get("commission_earned") or 0) if ot == "CONSIGNMENT_PARTNER" else "—", align_right=True, color=green if float(r.get("commission_earned") or 0) > 0 else None)
            set_cell(self.owner_tbl, i, 10, fmt_inr(r.get("pending_payable") or 0), align_right=True, bold=True, color=red if float(r.get("pending_payable") or 0) > 0 else None)

        # 6. Inventory Health
        isum = inv.get("summary") or {}
        self.inv_sum_lbl.setText(
            f"Active SKUs: {int(isum.get('active_skus') or 0)}   ·   Low Stock: {int(isum.get('low_stock_skus') or 0)}   ·   "
            f"Out of Stock: {int(isum.get('out_of_stock_skus') or 0)}   ·   Dead Stock: {int(isum.get('dead_stock_skus') or 0)} "
            f"({fmt_inr(isum.get('dead_stock_value') or 0)})   ·   Cost Val: {fmt_inr(isum.get('total_cost_valuation') or 0)}"
        )
        bkts = inv.get("expiry_buckets") or []
        self.exp_bkt_tbl.setRowCount(len(bkts))
        for i, b in enumerate(bkts):
            set_cell(self.exp_bkt_tbl, i, 0, b.get("label") or "—", bold=True)
            set_cell(self.exp_bkt_tbl, i, 1, str(b.get("count") or 0), align_right=True)
            set_cell(self.exp_bkt_tbl, i, 2, f"{float(b.get('qty') or 0):g}", align_right=True)
            set_cell(self.exp_bkt_tbl, i, 3, fmt_inr(b.get("value") or 0), align_right=True, color=red if b.get("key") == "expired" and float(b.get("value") or 0) > 0 else None)

        eitems = inv.get("expiring_items") or []
        self.exp_item_tbl.setRowCount(len(eitems))
        for i, it in enumerate(eitems):
            set_cell(self.exp_item_tbl, i, 0, it.get("name") or it.get("product_name") or "—", bold=True)
            set_cell(self.exp_item_tbl, i, 1, it.get("batch_number") or "—")
            set_cell(self.exp_item_tbl, i, 2, str(it.get("expiry_date") or "—"))
            set_cell(self.exp_item_tbl, i, 3, str(it.get("qty") or it.get("quantity") or 0), align_right=True)
            set_cell(self.exp_item_tbl, i, 4, fmt_inr(it.get("value") or 0), align_right=True)

        ditems = inv.get("dead_stock") or []
        self.dead_stock_tbl.setRowCount(len(ditems))
        for i, d_it in enumerate(ditems[:200]):
            set_cell(self.dead_stock_tbl, i, 0, d_it.get("name") or "—", bold=True)
            set_cell(self.dead_stock_tbl, i, 1, d_it.get("sku") or "—")
            set_cell(self.dead_stock_tbl, i, 2, f"{float(d_it.get('on_hand') or 0):g}", align_right=True)
            set_cell(self.dead_stock_tbl, i, 3, fmt_inr(d_it.get("tied_up_value") or 0), align_right=True, bold=True, color=amber)

        abc_rows = inv.get("abc_classification") or []
        self.abc_tbl.setRowCount(len(abc_rows[:200]))
        for i, a in enumerate(abc_rows[:200]):
            cls_lbl = str(a.get("abc_class") or "C")
            cls_col = green if cls_lbl == "A" else (amber if cls_lbl == "B" else None)
            set_cell(self.abc_tbl, i, 0, f"Class {cls_lbl}", bold=True, color=cls_col)
            set_cell(self.abc_tbl, i, 1, a.get("name") or "—", bold=(cls_lbl == "A"))
            set_cell(self.abc_tbl, i, 2, a.get("sku") or "—")
            set_cell(self.abc_tbl, i, 3, fmt_inr(a.get("revenue") or 0), align_right=True, bold=True)
            set_cell(self.abc_tbl, i, 4, f"{float(a.get('revenue_share_pct') or 0):.1f}%", align_right=True)
            set_cell(self.abc_tbl, i, 5, f"{float(a.get('cumulative_pct') or 0):.1f}%", align_right=True)

        # 9. Operations & Cashiers
        op = data.get("operations") or {}
        osum = op.get("summary") or op.get("returns_summary") or {}
        self.op_sum_lbl.setText(
            f"Peak Hour: {osum.get('peak_hour_label') or '—'}   ·   "
            f"Active Cashiers: {int(osum.get('active_cashiers') or len(op.get('cashiers') or op.get('cashier_performance') or []))}   ·   "
            f"Cancelled Bills: {int(osum.get('cancelled_orders') or 0)}   ·   "
            f"Returns Processed: {int(osum.get('returns_count') or 0)}"
        )
        cashiers = op.get("cashiers") or op.get("cashier_performance") or []
        self.cashier_tbl.setRowCount(len(cashiers))
        for i, c in enumerate(cashiers):
            set_cell(self.cashier_tbl, i, 0, c.get("name") or c.get("cashier_name") or "Cashier", bold=True)
            set_cell(self.cashier_tbl, i, 1, str(int(c.get("orders") or c.get("bills") or 0)), align_right=True)
            set_cell(self.cashier_tbl, i, 2, fmt_inr(c.get("revenue") or c.get("sales") or 0), align_right=True, bold=True, color=green)
            set_cell(self.cashier_tbl, i, 3, fmt_inr(c.get("discounts") or 0), align_right=True)
            set_cell(self.cashier_tbl, i, 4, fmt_inr(c.get("aov") or 0), align_right=True)

        hours = op.get("hourly_sales") or op.get("peak_hours") or []
        active_hours = [h for h in hours if int(h.get("orders") or h.get("bills") or 0) > 0] or hours
        self.hourly_tbl.setRowCount(len(active_hours))
        for i, h in enumerate(active_hours):
            raw_hr = h.get("label") or h.get("hour_label") or h.get("hour")
            if isinstance(raw_hr, (int, float)):
                hlbl = f"{int(raw_hr):02d}:00"
            elif raw_hr is not None and str(raw_hr).strip():
                hlbl = str(raw_hr).strip()
            else:
                hlbl = "00:00"
            set_cell(self.hourly_tbl, i, 0, hlbl, bold=True)
            set_cell(self.hourly_tbl, i, 1, str(int(h.get("orders") or h.get("bills") or 0)), align_right=True)
            set_cell(self.hourly_tbl, i, 2, fmt_inr(h.get("revenue") or h.get("sales") or 0), align_right=True, bold=True)

        # 7. Discounts & Vendors
        ds = (data.get("discounts") or {}).get("summary") or {}
        drows = [
            ("Total Discounts Granted", fmt_inr(ds.get("total_discounts_granted") or 0)),
            ("POS Custom Discounts", fmt_inr(ds.get("pos_custom_discounts_granted") or 0)),
            ("Loyalty Milestone Discounts", fmt_inr(ds.get("loyalty_discounts_granted") or 0)),
            ("Discounted Bills", str(int(ds.get("discounted_orders_count") or 0))),
            ("Discount Rate %", f"{float(ds.get('discount_rate_pct') or 0):.2f}%"),
            ("Avg Discount / Bill", fmt_inr(ds.get("avg_discount_per_order") or 0)),
            ("Free Gift Orders", str(int(ds.get("free_gifts_orders_count") or 0))),
            ("Free Gifts Cost", fmt_inr(ds.get("free_gifts_cost") or 0)),
        ]
        self.disc_tbl.setRowCount(len(drows))
        for i, (k, v) in enumerate(drows):
            set_cell(self.disc_tbl, i, 0, k, bold=True)
            set_cell(self.disc_tbl, i, 1, v, align_right=True, bold=True)

        vlist = (data.get("vendors") or {}).get("vendors") or []
        self.vend_tbl.setUpdatesEnabled(False)
        try:
            self.vend_tbl.setRowCount(len(vlist))
            for i, v in enumerate(vlist):
                comm_v = v.get("platform_commission") if v.get("platform_commission") is not None else (v.get("commission") or v.get("store_commission") or 0)
                pay_v = v.get("pending_payout") if v.get("pending_payout") is not None else (v.get("net_payout") if v.get("net_payout") is not None else (v.get("payable") or v.get("balance_due") or 0))
                set_cell(self.vend_tbl, i, 0, v.get("vendor_name") or v.get("name") or "—", bold=True)
                set_cell(self.vend_tbl, i, 1, fmt_inr(v.get("gross_sales") or v.get("total_sales") or 0), align_right=True)
                set_cell(self.vend_tbl, i, 2, fmt_inr(comm_v), align_right=True)
                set_cell(self.vend_tbl, i, 3, fmt_inr(pay_v), align_right=True, bold=True)
        finally:
            self.vend_tbl.setUpdatesEnabled(True)

        # 8. Accounting Snapshot
        led = (data.get("accounting") or {}).get("ledger") or {}
        assets = led.get("assets") or {}
        pl_led = led.get("pay_later") or {}
        liab = led.get("liabilities") or {}
        turn = led.get("turnover") or {}
        ac_rows = [
            ("ASSET", "Cash in Till (Sales + Pay Later Cash Recoveries)", fmt_inr(assets.get("cash_in_till") or 0)),
            ("ASSET", "Bank & UPI Inflows (Sales + Pay Later UPI/Bank Recoveries)", fmt_inr(assets.get("bank_and_upi_in_transit") or 0)),
            ("ASSET", "Accounts Receivable — Live Pay Later Outstanding Due", fmt_inr(assets.get("accounts_receivable_pay_later") or 0)),
            ("ASSET", "Store-Owned Inventory Asset at Cost (Direct + Distributor)", fmt_inr(assets.get("inventory_asset_valuation_at_cost") or 0)),
            ("ASSET", "  • Of which Distributor Purchased Stock (Store-Owned)", fmt_inr(assets.get("distributor_purchased_inventory_cost") or 0)),
            ("MEMO", "Consignment Partner Inventory Held on Shelf (Memo)", fmt_inr(assets.get("consignment_partner_stock_held_memo") or 0)),
            ("PAY LATER", "Opening Pay Later Due (Start of Period)", fmt_inr(pl_led.get("opening_due") or 0)),
            ("PAY LATER", "New Pay Later Credit Granted (Period)", fmt_inr(pl_led.get("new_credit_given") or 0)),
            ("PAY LATER", "Pay Later Recovered — Cash (Period)", fmt_inr(pl_led.get("recovered_cash") or 0)),
            ("PAY LATER", "Pay Later Recovered — UPI / Card / Bank (Period)", fmt_inr(pl_led.get("recovered_upi_bank") or 0)),
            ("PAY LATER", f"Closing Live Pay Later Receivable ({int(pl_led.get('due_customers_count') or 0)} customers)", fmt_inr(pl_led.get("closing_live_due") or 0)),
            ("LIABILITY", "Total Accounts Payable to Vendors (Distributor + Partner)", fmt_inr(liab.get("accounts_payable_to_vendors") or 0)),
            ("LIABILITY", "  • Unpaid Distributor Credit Invoices (AP)", fmt_inr(liab.get("distributor_invoices_payable") or 0)),
            ("LIABILITY", "  • Unsettled Commission Partner Payouts", fmt_inr(liab.get("consignment_partner_payout_payable") or 0)),
            ("LIABILITY", "Customer Prepaid Wallet Liability", fmt_inr(liab.get("customer_wallet_liability") or 0)),
            ("LIABILITY", "GST Output Liability", fmt_inr(liab.get("gst_output_liability") or 0)),
            ("LIABILITY", "  • CGST Payable", fmt_inr(liab.get("cgst_payable") or 0)),
            ("LIABILITY", "  • SGST Payable", fmt_inr(liab.get("sgst_payable") or 0)),
            ("TURNOVER", "Gross Turnover", fmt_inr(turn.get("gross_turnover") or 0)),
            ("TURNOVER", "Taxable Turnover", fmt_inr(turn.get("taxable_turnover") or 0)),
            ("EXPENSE", "Total Expenses", fmt_inr(turn.get("total_expenses") or 0)),
        ]
        self.acc_tbl.setRowCount(len(ac_rows))
        for i, (cat, line, val) in enumerate(ac_rows):
            col = green if cat == "ASSET" else (red if cat == "LIABILITY" else (amber if cat in ("PAY LATER", "MEMO") else None))
            set_cell(self.acc_tbl, i, 0, cat, bold=True, color=col)
            set_cell(self.acc_tbl, i, 1, line, bold=True)
            set_cell(self.acc_tbl, i, 2, val, align_right=True, bold=True)

    def _filter_active_tables(self, text: str = ""):
        q = (text or self.global_search_in.text()).strip().lower()
        cur = self.tabs.currentWidget()
        if not cur:
            return
        for tbl in cur.findChildren(QTableWidget):
            tbl.setUpdatesEnabled(False)
            try:
                for r in range(tbl.rowCount()):
                    if not q:
                        tbl.setRowHidden(r, False)
                        continue
                    hit = any(
                        (tbl.item(r, c) is not None and q in tbl.item(r, c).text().lower())
                        for c in range(tbl.columnCount())
                    )
                    tbl.setRowHidden(r, not hit)
            finally:
                tbl.setUpdatesEnabled(True)

    def _export_active(self):
        idx = self.tabs.currentIndex()
        if idx == self.tabs.count() - 1:
            self._download_selected_ca_report()
            return
        tbl = self._tab_primary_table.get(idx)
        if not tbl:
            return
        name = self.tabs.tabText(idx).lower().replace(" ", "_").replace("&&", "and").replace("&", "and")
        _export_table_csv(self, tbl, f"exidash_{name}.csv")

    def _download_selected_ca_report(self):
        row = self.report_catalog_tbl.currentRow()
        if row < 0:
            row = 0
        it = self.report_catalog_tbl.item(row, 0)
        rtype = str(it.data(Qt.ItemDataRole.UserRole) or "pnl") if it else "pnl"
        self._download_ca_report_type(rtype)

    def _download_ca_report_type(self, rtype: str):
        if rtype == "ca_excel":
            default_fn, ffilter = "exidash_ca_audit_pack.xlsx", "Excel Workbook (*.xlsx);;ZIP Archive (*.zip)"
        elif rtype == "tally_xml":
            default_fn, ffilter = "exidash_tally_vouchers.xml", "Tally XML (*.xml)"
        else:
            default_fn, ffilter = f"exidash_{rtype}_report.csv", "CSV Files (*.csv)"
        path, _ = QFileDialog.getSaveFileName(self, "Save Enterprise Export", default_fn, ffilter)
        if not path:
            return
        params = self._current_query_params()
        params["type"] = rtype

        def _dl():
            return api.download_bytes("/admin/analytics/export/", params=params, timeout=35.0)

        def _saved(raw_bytes):
            try:
                with open(path, "wb") as fh:
                    fh.write(raw_bytes if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes).encode("utf-8-sig"))
                show_info(self, "Export Downloaded", f"Saved to:\n{path}")
            except Exception as exc:
                show_error(self, "Save Error", str(exc))

        run_async(_dl, on_success=_saved, on_error=lambda m: show_error(self, "Export Error", m))

    def _print_active_report(self):
        from ..document_printer import open_report_statement_dialog
        idx = self.tabs.currentIndex()
        tbl = self._tab_primary_table.get(idx)
        if not tbl:
            return
        title = self.tabs.tabText(idx).replace("&&", "&")
        columns = [
            tbl.horizontalHeaderItem(c).text() if tbl.horizontalHeaderItem(c) else ""
            for c in range(tbl.columnCount())
        ]
        rows = []
        for r in range(tbl.rowCount()):
            if tbl.isRowHidden(r):
                continue
            rows.append([tbl.item(r, c).text() if tbl.item(r, c) else "" for c in range(tbl.columnCount())])
        summary_cards = [
            ("Net Turnover", self.k_turnover.lbl_val.text()),
            ("Gross Profit", self.k_gp.lbl_val.text()),
            ("Net Profit", self.k_np.lbl_val.text()),
            ("Discounts", self.k_disc.lbl_val.text()),
        ]
        subtitle = f"Period: {self.period_cb.currentText()}  ·  Channel: {self.channel_cb.currentText()}  ·  {len(rows)} row(s)"
        safe_name = title.lower().replace(" ", "_").replace("&", "and")
        open_report_statement_dialog(
            title=title,
            subtitle=subtitle,
            summary_cards=summary_cards,
            columns=columns,
            rows=rows,
            default_filename=f"ExiDash_{safe_name}.pdf",
            orientation="landscape" if len(columns) >= 7 else "portrait",
            parent=self,
        )
