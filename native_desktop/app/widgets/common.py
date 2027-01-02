"""Shared enterprise Qt 6 widgets with guaranteed button contrast, crisp SVG icons & frameless in-app modals."""
import sys
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..icons import svg_icon, svg_pixmap
from .animations import animate_dialog_in, enable_smooth_scroll, stop_dialog_animation

_BTN_INLINE = {
    "PrimaryBtn": (
        "QPushButton { background-color: #16A34A; color: #FFFFFF; border: 1px solid #16A34A; "
        "border-radius: 8px; font-weight: 600; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #15803D; border-color: #15803D; }"
        "QPushButton:disabled { background-color: #273549; border-color: #334155; color: #94A3B8; }"
    ),
    "DarkBtn": (
        "QPushButton { background-color: #273549; color: #F8FAFC; border: 1px solid #334155; "
        "border-radius: 8px; font-weight: 500; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #334155; border-color: #475569; }"
        "QPushButton:disabled { background-color: #1E293B; border-color: #334155; color: #64748B; }"
    ),
    "SuccessBtn": (
        "QPushButton { background-color: #16A34A; color: #FFFFFF; border: 1px solid #16A34A; "
        "border-radius: 8px; font-weight: 600; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #15803D; border-color: #15803D; }"
        "QPushButton:disabled { background-color: #273549; border-color: #334155; color: #94A3B8; }"
    ),
    "DangerBtn": (
        "QPushButton { background-color: #33141A; color: #FCA5A5; border: 1px solid #7F1D1D; "
        "border-radius: 8px; font-weight: 500; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #DC2626; color: #FFFFFF; border-color: #DC2626; }"
        "QPushButton:disabled { background-color: #273549; border-color: #334155; color: #94A3B8; }"
    ),
}


# Track dimmed modal backdrop overlays per top-level host window (supports nested popups cleanly)
_MODAL_BACKDROPS: dict[int, list] = {}


def _resolve_host_window(anchor) -> QWidget | None:
    win = anchor.window() if (anchor is not None and hasattr(anchor, "window")) else None
    while isinstance(win, FreeDialog) and win.parentWidget() is not None:
        win = win.parentWidget().window()
    if win is None:
        win = QApplication.activeWindow()
        while isinstance(win, FreeDialog) and win.parentWidget() is not None:
            win = win.parentWidget().window()
    return win


def _acquire_backdrop(host: QWidget | None):
    if host is None or not host.isVisible():
        return
    key = id(host)
    entry = _MODAL_BACKDROPS.get(key)
    if entry is not None:
        overlay, cnt = entry
        try:
            overlay.setGeometry(host.rect())
            overlay.show()
            overlay.raise_()
            entry[1] = cnt + 1
            return
        except RuntimeError:
            _MODAL_BACKDROPS.pop(key, None)
    overlay = QWidget(host)
    overlay.setObjectName("ModalBackdrop")
    overlay.setStyleSheet("QWidget#ModalBackdrop { background-color: rgba(4, 9, 18, 155); }")
    overlay.setGeometry(host.rect())
    overlay.show()
    overlay.raise_()
    _MODAL_BACKDROPS[key] = [overlay, 1]


def _release_backdrop(host: QWidget | None):
    if host is None:
        return
    key = id(host)
    entry = _MODAL_BACKDROPS.get(key)
    if entry is None:
        return
    overlay, cnt = entry
    cnt -= 1
    if cnt <= 0:
        _MODAL_BACKDROPS.pop(key, None)
        try:
            overlay.hide()
            overlay.deleteLater()
        except RuntimeError:
            pass
    else:
        entry[1] = cnt


class _ModalHeaderBar(QFrame):
    """Sleek custom draggable header bar for frameless in-app modal popups."""
    def __init__(self, dialog: QDialog):
        super().__init__(dialog)
        self._dlg = dialog
        self._drag_offset: QPoint | None = None
        self.setObjectName("ModalHeaderBar")
        self.setFixedHeight(42)
        self.setStyleSheet(
            "QFrame#ModalHeaderBar { background-color: #131E31; border: none; border-bottom: 1px solid #334155; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 10, 0)
        lay.setSpacing(8)
        self._title_lbl = QLabel("")
        self._title_lbl.setStyleSheet(
            "font-size: 13px; font-weight: 700; color: #F1F5F9; background: transparent; border: none;"
        )
        lay.addWidget(self._title_lbl, 1)

        self._close_btn = QPushButton("×")
        self._close_btn.setFixedSize(28, 28)
        self._close_btn.setAutoDefault(False)
        self._close_btn.setDefault(False)
        self._close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setToolTip("Close (Esc)")
        self._close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; border-radius: 6px; "
            "font-size: 17px; font-weight: 600; padding: 0; }"
            "QPushButton:hover { background: #DC2626; color: #FFFFFF; }"
        )
        self._close_btn.clicked.connect(dialog.reject)
        lay.addWidget(self._close_btn)

    def set_title(self, title: str):
        self._title_lbl.setText(str(title or ""))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self._dlg.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._dlg.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class FreeDialog(QDialog):
    """Sleek frameless in-app UI modal popup (zero OS titlebar on Windows & Linux):
    - Renders as a crisp dark-slate modal card with custom draggable header + × close button + Esc.
    - Dims the parent app window behind it with a translucent backdrop (supports nested popups).
    - Compatible with every subclass using QVBoxLayout(self), QFormLayout(self), setFixedSize(), resize().
    """
    _HEADER_H = 42

    def __init__(self, anchor=None):
        host_win = _resolve_host_window(anchor)
        parent_win = anchor.window() if (anchor is not None and hasattr(anchor, "window")) else host_win
        super().__init__(parent_win)
        self._anchor = anchor
        self._host_win = host_win
        self._positioned = False
        self._height_adjusted = False
        self._backdrop_held = False
        self._anim_shown = False
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setContentsMargins(2, self._HEADER_H + 2, 2, 2)
        self._header_bar = _ModalHeaderBar(self)
        self._header_bar.setGeometry(1, 1, max(100, self.width() - 2), self._HEADER_H)

    def setWindowTitle(self, title: str):
        super().setWindowTitle(title)
        if hasattr(self, "_header_bar"):
            self._header_bar.set_title(title)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0F172A"))
        p.setPen(QPen(QColor("#3B4D6B"), 1.5))
        p.drawRect(0, 0, self.width() - 1, self.height() - 1)
        p.end()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_header_bar"):
            self._header_bar.setGeometry(1, 1, max(0, self.width() - 2), self._HEADER_H)
            self._header_bar.raise_()

    def showEvent(self, event):
        if not self._height_adjusted:
            self._height_adjusted = True
            screen = (self._host_win.screen() if self._host_win is not None else None) or QApplication.primaryScreen()
            max_h = (screen.availableGeometry().height() - 48) if screen is not None else 820
            # Compensate fixed-height / explicitly-resized dialogs for the 42px custom header
            if self.minimumHeight() == self.maximumHeight() and self.minimumHeight() > 0:
                self.setFixedHeight(min(max_h, self.minimumHeight() + self._HEADER_H + 2))
            elif self.height() > 0 and self.sizeHint().height() > self.height():
                self.resize(self.width(), min(max_h, max(self.height(), self.sizeHint().height())))
        if not self._backdrop_held:
            self._backdrop_held = True
            _acquire_backdrop(self._host_win)
        super().showEvent(event)
        self._header_bar.setGeometry(1, 1, max(0, self.width() - 2), self._HEADER_H)
        self._header_bar.raise_()
        if not self._positioned:
            self._positioned = True
            self._center_on_screen()
            QTimer.singleShot(0, self._center_on_screen)
        if not self._anim_shown:
            self._anim_shown = True
            animate_dialog_in(self, duration_ms=135)

    def _release_dim(self):
        self._anim_shown = False
        stop_dialog_animation(self)
        if self._backdrop_held:
            self._backdrop_held = False
            _release_backdrop(self._host_win)

    def hideEvent(self, event):
        self._release_dim()
        super().hideEvent(event)

    def done(self, result: int):
        self._release_dim()
        super().done(result)

    def closeEvent(self, event):
        self._release_dim()
        super().closeEvent(event)

    def _center_on_screen(self):
        if self.minimumWidth() != self.maximumWidth() and self.minimumHeight() != self.maximumHeight():
            self.adjustSize()
        geo = self.frameGeometry()
        anchor_win = self._host_win or (self._anchor.window() if self._anchor is not None and hasattr(self._anchor, "window") else None)
        if anchor_win is not None and anchor_win.isVisible():
            screen = anchor_win.screen() or QApplication.primaryScreen()
            center = anchor_win.frameGeometry().center()
        else:
            screen = QApplication.primaryScreen()
            center = screen.availableGeometry().center() if screen else geo.center()
        geo.moveCenter(center)
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 12, min(geo.left(), avail.right() - geo.width() - 12))
            y = max(avail.top() + 12, min(geo.top(), avail.bottom() - geo.height() - 12))
            self.move(x, y)
        else:
            self.move(geo.topLeft())


def make_section(title: str, subtitle: str = "") -> QVBoxLayout:
    """Clean borderless section heading + 1px divider (replaces heavy QGroupBox boxes)."""
    lay = QVBoxLayout()
    lay.setSpacing(2)
    t = QLabel(title)
    t.setStyleSheet("font-size: 13.5px; font-weight: 600; color: #EEF2F6; background: transparent;")
    lay.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setWordWrap(True)
        s.setStyleSheet("font-size: 11.5px; color: #6E7889; background: transparent;")
        lay.addWidget(s)
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet("background-color: #334155; border: none;")
    lay.addSpacing(6)
    lay.addWidget(line)
    return lay


def make_kpi_card(
    title: str,
    value: str = "—",
    subtitle: str = "",
    value_color: str = "#EEF2F6",
    icon_name: str = "",
    icon_bg: str = "#273549",
    icon_fg: str = "#CBD5E1",
) -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame()
    card.setStyleSheet(
        "QFrame { background-color: #1E293B; border: 1px solid #334155; border-radius: 10px; }"
    )
    lay = QVBoxLayout(card)
    lay.setContentsMargins(16, 12, 16, 12)
    lay.setSpacing(4)

    top = QHBoxLayout()
    lbl_title = QLabel(title)
    lbl_title.setObjectName("KpiTitle")
    lbl_title.setStyleSheet("font-size: 11.5px; font-weight: 500; color: #8B95A6; border: none; background: transparent;")
    top.addWidget(lbl_title)
    top.addStretch()
    if icon_name:
        ib = QLabel()
        ib.setFixedSize(18, 18)
        ib.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ib.setStyleSheet("background: transparent; border: none;")
        muted_fg = "#8B95A6" if str(icon_bg).upper().startswith(("#EFF", "#ECF", "#FFF", "#FEE", "#F1F", "#F8F", "#FEF")) else icon_fg
        ib.setPixmap(svg_pixmap(icon_name, muted_fg, 14))
        top.addWidget(ib)
    lay.addLayout(top)

    lbl_val = QLabel(value)
    lbl_val.setObjectName("KpiValue")
    vc = value_color if (value_color and value_color.lower() not in ("#101828", "#172b4d", "#0f172a")) else "#EEF2F6"
    lbl_val.setStyleSheet(f"color: {vc}; font-size: 20px; font-weight: 600; border: none; background: transparent;")
    lay.addWidget(lbl_val)

    lbl_sub = QLabel(subtitle)
    lbl_sub.setObjectName("MutedLabel")
    lbl_sub.setStyleSheet("color: #6E7889; font-size: 11px; border: none; background: transparent;")
    lbl_sub.setVisible(bool(subtitle))
    lay.addWidget(lbl_sub)
    return card, lbl_val, lbl_sub


def _header_floor_width(label: str) -> int:
    """Smart default minimum width based on column semantic type so IDs/dates/HSN/statuses never clip."""
    low = str(label or "").strip().lower()
    if not low or low in ("✓", "sel"):
        return 42
    if low == "#":
        return 46
    if any(k in low for k in ("invoice", "order", "po no", "po #", "voucher", "debit note", "gtin", "barcode", "sku", "ref", "receipt")):
        return 168
    if any(k in low for k in ("timestamp", "created", "updated")):
        return 164
    if any(k in low for k in ("date", "expected", "expiry", "period", "time")):
        return 126
    if any(k in low for k in ("phone", "mobile", "gstin", "batch", "email", "whatsapp")):
        return 140
    if "hsn" in low:
        return 112
    if any(k in low for k in ("status", "payment", "method", "channel", "action", "role")):
        return 128
    if any(k in low for k in ("mrp", "price", "cost", "total", "amount", "margin", "profit", "balance", "due")):
        return 108
    if low in ("unit", "gst %", "gst", "qty", "loose", "stock"):
        return 82
    return max(96, min(220, len(low) * 9 + 42))


class _TableResizeRebalancer(QObject):
    """Re-runs smart column balancing cleanly whenever a table's viewport resizes (maximize/restore)."""

    def __init__(self, tbl: QTableWidget):
        super().__init__(tbl)
        self._tbl = tbl
        self._last_w = -1

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            w = self._tbl.viewport().width()
            if w > 0 and abs(w - self._last_w) >= 16:
                self._last_w = w
                tmr = getattr(self._tbl, "_exidash_fit_timer", None)
                if tmr is not None:
                    tmr.start(80)
        return False


def auto_fit_table_columns(tbl: QTableWidget | None) -> None:
    """Balanced content-aware column sizing across ALL 54 tables:
    - Strictly ignores hidden columns (e.g. hidden Category/Brand) so visible columns never shrink.
    - Measures header + actual cell content (+48px breathing room) so GTIN, SKU, HSN, PO#, Date, Status never clip.
    - Shares surplus wide-screen space fairly across data columns instead of dumping 800px of blank space into col 0.
    - Automatically switches to smooth horizontal scrolling on narrow windows rather than crushing text into '...'.
    """
    if tbl is None or tbl.columnCount() == 0:
        return
    hdr = tbl.horizontalHeader()
    if hdr is None:
        return
    stretch_set = set(getattr(tbl, "_exidash_stretch_cols", set()))
    user_resized = getattr(tbl, "_exidash_user_resized", set())

    base_font = tbl.font()
    bold_font = QFont(base_font)
    bold_font.setBold(True)
    fm_norm = QFontMetrics(base_font)
    fm_bold = QFontMetrics(bold_font)
    fm_hdr = QFontMetrics(hdr.font())

    row_limit = min(tbl.rowCount(), 160)
    visible_cols = [c for c in range(tbl.columnCount()) if not tbl.isColumnHidden(c)]
    if not visible_cols:
        return

    def _measure_col(col: int) -> tuple[int, int, str]:
        hdr_it = tbl.horizontalHeaderItem(col)
        hdr_txt = hdr_it.text().strip() if hdr_it else ""
        hdr_w = (fm_hdr.horizontalAdvance(hdr_txt) + 42) if hdr_txt else 42
        max_cell_w = 0
        for r in range(row_limit):
            it = tbl.item(r, col)
            if it is None:
                continue
            txt = it.text().strip()
            if not txt:
                continue
            fm = fm_bold if it.font().bold() else fm_norm
            cw = fm.horizontalAdvance(txt) + 44
            if cw > max_cell_w:
                max_cell_w = cw
        return hdr_w, max_cell_w, hdr_txt

    targets: dict[int, int] = {}
    stretch_natural: dict[int, int] = {}

    for col in visible_cols:
        hdr_w, max_cell_w, hdr_txt = _measure_col(col)
        if col in stretch_set:
            stretch_natural[col] = max(210, min(460, max(hdr_w, max_cell_w)))
            continue
        if col in user_resized:
            continue
        if not hdr_txt or hdr_txt in ("✓", "#"):
            targets[col] = 46 if hdr_txt == "#" else 42
            continue
        floor_w = _header_floor_width(hdr_txt)
        if max_cell_w > 0:
            # Always fit 100% of actual content + breathing room; never truncate short/medium values
            ideal = max(hdr_w, max_cell_w)
            # Keep sensible floor for known wide types (GTIN/SKU/HSN/Invoice/Status/Date)
            if ideal < floor_w and len(hdr_txt) <= 12:
                ideal = min(floor_w, max(ideal + 14, hdr_w + 10))
        else:
            ideal = max(hdr_w, floor_w)
        targets[col] = max(72, min(340, ideal))

    vp_w = tbl.viewport().width()
    user_fixed_sum = sum(tbl.columnWidth(c) for c in visible_cols if c in user_resized and c not in stretch_set)
    interactive_sum = sum(targets.values()) + user_fixed_sum
    visible_stretch = [c for c in visible_cols if c in stretch_set]
    min_stretch_total = sum(min(260, stretch_natural.get(c, 220)) for c in visible_stretch)

    # Decide whether everything fits cleanly inside viewport OR needs smooth horizontal scrolling
    needs_hscroll = bool(vp_w > 320 and (interactive_sum + min_stretch_total) > vp_w)

    if not needs_hscroll and visible_stretch and vp_w > 480 and targets:
        # On wide monitors (e.g. 1920px), share excess empty space so GTIN/SKU/HSN/MRP breathe nicely
        ideal_stretch_total = sum(stretch_natural.get(c, 260) for c in visible_stretch)
        surplus = vp_w - interactive_sum - ideal_stretch_total
        expandable = [c for c in targets if targets[c] > 50]
        if surplus > 80 and expandable:
            # Share up to 50% of surplus evenly (capped at +32px per column) so right columns feel airy & balanced
            extra_each = min(32, int((surplus * 0.50) / len(expandable)))
            if extra_each >= 4:
                for c in expandable:
                    targets[c] = min(360, targets[c] + extra_each)

    tbl._exidash_auto_fitting = True  # type: ignore[attr-defined]
    try:
        for col in visible_stretch:
            if col in user_resized:
                continue
            if needs_hscroll:
                hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
                tbl.setColumnWidth(col, stretch_natural.get(col, 260))
            else:
                hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        for col, width in targets.items():
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            tbl.setColumnWidth(col, width)
    finally:
        tbl._exidash_auto_fitting = False  # type: ignore[attr-defined]


def make_table(headers: list[str], stretch_cols: list[int] | None = None, row_height: int = 40) -> QTableWidget:
    tbl = QTableWidget(0, len(headers))
    tbl.setHorizontalHeaderLabels(headers)
    tbl.setFrameShape(QFrame.Shape.NoFrame)
    tbl.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    tbl.setAlternatingRowColors(False)
    tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tbl.verticalHeader().setVisible(False)
    tbl.verticalHeader().setDefaultSectionSize(row_height)
    tbl.setShowGrid(False)
    hdr = tbl.horizontalHeader()
    hdr.setStretchLastSection(False)
    hdr.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    hdr.setDefaultSectionSize(116)
    hdr.setMinimumSectionSize(42)

    stretch_set = set(stretch_cols or ())
    tbl._exidash_stretch_cols = stretch_set  # type: ignore[attr-defined]
    tbl._exidash_user_resized = set()  # type: ignore[attr-defined]
    tbl._exidash_auto_fitting = True  # type: ignore[attr-defined]
    try:
        for idx, label in enumerate(headers):
            if idx in stretch_set:
                hdr.setSectionResizeMode(idx, QHeaderView.ResizeMode.Stretch)
            else:
                hdr.setSectionResizeMode(idx, QHeaderView.ResizeMode.Interactive)
                tbl.setColumnWidth(idx, _header_floor_width(label))
    finally:
        tbl._exidash_auto_fitting = False  # type: ignore[attr-defined]

    def _on_section_resized(logical_idx: int, _old: int, _new: int):
        if (
            not getattr(tbl, "_exidash_auto_fitting", False)
            and tbl.isVisible()
            and bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        ):
            tbl._exidash_user_resized.add(logical_idx)  # type: ignore[attr-defined]

    hdr.sectionResized.connect(_on_section_resized)

    fit_tmr = QTimer(tbl)
    fit_tmr.setSingleShot(True)
    fit_tmr.setInterval(35)
    fit_tmr.timeout.connect(lambda t=tbl: auto_fit_table_columns(t))
    tbl._exidash_fit_timer = fit_tmr  # type: ignore[attr-defined]

    rebal = _TableResizeRebalancer(tbl)
    tbl.viewport().installEventFilter(rebal)
    tbl._exidash_rebalancer = rebal  # type: ignore[attr-defined]

    enable_smooth_scroll(tbl, duration_ms=125)
    install_table_copy(tbl)
    return tbl


_ACTIVE_TOASTS: dict[int, QLabel] = {}


def copy_to_clipboard(anchor: QWidget | None, text: str, label: str = "") -> bool:
    """Copy text to OS clipboard and show a sleek non-blocking floating toast pill."""
    val = str(text or "").strip()
    if not val:
        return False
    cb = QApplication.clipboard()
    if cb is not None:
        cb.setText(val)

    host = anchor.window() if (anchor is not None and hasattr(anchor, "window")) else QApplication.activeWindow()
    if host is None or not host.isVisible():
        return True

    key = id(host)
    prev = _ACTIVE_TOASTS.pop(key, None)
    if prev is not None:
        try:
            prev.hide()
            prev.deleteLater()
        except RuntimeError:
            pass

    preview = label if label else (val if len(val) <= 38 else val[:35] + "…")
    toast = QLabel(f"✓  Copied:  {preview}", host)
    toast.setObjectName("CopyToast")
    toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
    toast.setStyleSheet(
        "QLabel#CopyToast { background-color: #0D2E20; color: #86EFAC; border: 1px solid #16A34A; "
        "border-radius: 9px; padding: 7px 14px; font-size: 12px; font-weight: 600; }"
    )
    toast.adjustSize()
    x = max(16, (host.width() - toast.width()) // 2)
    y = max(48, host.height() - toast.height() - 62)
    toast.move(x, y)
    toast.show()
    toast.raise_()
    _ACTIVE_TOASTS[key] = toast

    def _dismiss():
        if _ACTIVE_TOASTS.get(key) is toast:
            _ACTIVE_TOASTS.pop(key, None)
        try:
            toast.hide()
            toast.deleteLater()
        except RuntimeError:
            pass

    QTimer.singleShot(1600, _dismiss)
    return True


def install_table_copy(tbl: QTableWidget | None) -> None:
    """Enable instant Ctrl+C cell copy and right-click Copy Cell / Copy Row on any QTableWidget."""
    if tbl is None or getattr(tbl, "_exidash_copy_wired", False):
        return
    tbl._exidash_copy_wired = True  # type: ignore[attr-defined]

    def _cell_text(row: int, col: int) -> str:
        if row < 0 or col < 0:
            return ""
        it = tbl.item(row, col)
        if it is not None:
            t = it.text().strip()
            if t and t != "—":
                return t
        w = tbl.cellWidget(row, col)
        if w is not None:
            for lbl in w.findChildren(QLabel):
                t = lbl.text().strip()
                if t and t != "—":
                    return t
        return ""

    def _row_text(row: int) -> str:
        parts = []
        for c in range(tbl.columnCount()):
            txt = _cell_text(row, c)
            if txt:
                hdr_it = tbl.horizontalHeaderItem(c)
                hdr = hdr_it.text().strip() if hdr_it else ""
                parts.append(f"{hdr}: {txt}" if hdr else txt)
        return "  |  ".join(parts)

    def _copy_current():
        row = tbl.currentRow()
        col = tbl.currentColumn()
        if row < 0:
            return
        txt = _cell_text(row, col) if col >= 0 else ""
        if not txt:
            # Fallback to first non-empty cell in the selected row (usually Invoice # / Order ID / Name)
            for c in range(tbl.columnCount()):
                txt = _cell_text(row, c)
                if txt:
                    break
        if txt:
            copy_to_clipboard(tbl, txt)

    sc = QShortcut(QKeySequence.StandardKey.Copy, tbl)
    sc.setContext(Qt.ShortcutContext.WidgetShortcut)
    sc.activated.connect(_copy_current)
    tbl._exidash_copy_shortcut = sc  # type: ignore[attr-defined]

    if tbl.contextMenuPolicy() == Qt.ContextMenuPolicy.DefaultContextMenu:
        tbl.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def _show_menu(pt: QPoint):
            idx = tbl.indexAt(pt)
            row = idx.row()
            col = idx.column()
            if row < 0:
                return
            tbl.setCurrentCell(row, max(0, col))
            cell_val = _cell_text(row, col)
            col0_val = _cell_text(row, 0)
            col0_hdr_it = tbl.horizontalHeaderItem(0)
            col0_hdr = col0_hdr_it.text().strip() if col0_hdr_it else "ID"
            row_val = _row_text(row)
            if not cell_val and not col0_val and not row_val:
                return

            menu = QMenu(tbl)
            if cell_val:
                short_c = cell_val if len(cell_val) <= 32 else cell_val[:29] + "…"
                menu.addAction(f'Copy "{short_c}"  (Ctrl+C)', lambda v=cell_val: copy_to_clipboard(tbl, v))
            if col != 0 and col0_val and col0_val != cell_val:
                short_0 = col0_val if len(col0_val) <= 32 else col0_val[:29] + "…"
                menu.addAction(f'Copy {col0_hdr}: "{short_0}"', lambda v=col0_val: copy_to_clipboard(tbl, v))
            if row_val:
                menu.addSeparator()
                menu.addAction("Copy Entire Row", lambda v=row_val: copy_to_clipboard(tbl, v, "Row copied"))
            menu.exec(tbl.viewport().mapToGlobal(pt))

        tbl.customContextMenuRequested.connect(_show_menu)


def set_cell(
    tbl: QTableWidget,
    row: int,
    col: int,
    text: str,
    align_right: bool = False,
    color: str | None = None,
    bold: bool = False,
    user_data=None,
):
    item = QTableWidgetItem(str(text if text is not None else ""))
    align = Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignRight if align_right else Qt.AlignmentFlag.AlignLeft)
    item.setTextAlignment(align)
    if color:
        item.setForeground(QColor(color))
    if bold:
        font = item.font()
        font.setBold(True)
        item.setFont(font)
    if user_data is not None:
        item.setData(Qt.ItemDataRole.UserRole, user_data)
    tbl.setItem(row, col, item)
    fit_tmr = getattr(tbl, "_exidash_fit_timer", None)
    if fit_tmr is not None:
        fit_tmr.start()
    return item


def make_table_search(tables, placeholder: str = "Search table…") -> "QLineEdit":
    """Instant client-side search input that filters one or more QTableWidgets live across all columns."""
    from PySide6.QtWidgets import QLineEdit
    tbl_list = list(tables) if isinstance(tables, (list, tuple)) else [tables]
    inp = QLineEdit()
    inp.setPlaceholderText(placeholder)
    inp.setClearButtonEnabled(True)
    inp.setMaximumWidth(340)

    def _apply():
        q = inp.text().strip().lower()
        for tbl in tbl_list:
            tbl.setUpdatesEnabled(False)
            try:
                for r in range(tbl.rowCount()):
                    if not q:
                        tbl.setRowHidden(r, False)
                        continue
                    hit = False
                    for c in range(tbl.columnCount()):
                        it = tbl.item(r, c)
                        if it and q in it.text().lower():
                            hit = True
                            break
                    tbl.setRowHidden(r, not hit)
            finally:
                tbl.setUpdatesEnabled(True)

    _tmr = QTimer(inp)
    _tmr.setSingleShot(True)
    _tmr.setInterval(120)
    _tmr.timeout.connect(_apply)
    inp.textChanged.connect(lambda _: _tmr.start())
    return inp


def make_page_header(title: str, subtitle: str = "") -> tuple[QHBoxLayout, QHBoxLayout]:
    bar = QHBoxLayout()
    bar.setSpacing(10)
    left = QVBoxLayout()
    left.setSpacing(2)
    lbl = QLabel(title)
    lbl.setObjectName("PageTitle")
    left.addWidget(lbl)
    if subtitle:
        sub = QLabel(subtitle)
        sub.setObjectName("MutedLabel")
        left.addWidget(sub)
    bar.addLayout(left)
    bar.addStretch()
    actions = QHBoxLayout()
    actions.setSpacing(8)
    bar.addLayout(actions)
    return bar, actions


def make_btn(text: str, object_name: str = "", on_click=None, tooltip: str = "", icon_name: str = "", icon_color: str | None = None) -> QPushButton:
    btn = QPushButton(text)
    if object_name:
        btn.setObjectName(object_name)
        if object_name in _BTN_INLINE:
            btn.setStyleSheet(_BTN_INLINE[object_name])
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon_name:
        col = icon_color or ("#FFFFFF" if object_name in _BTN_INLINE else "#64748B")
        btn.setIcon(svg_icon(icon_name, col, 15))
    if tooltip:
        btn.setToolTip(tooltip)
    if on_click:
        btn.clicked.connect(on_click)
    return btn


def make_menu_btn(text: str, items: list, object_name: str = "", tooltip: str = "", icon_name: str = "") -> QPushButton:
    """Clean dropdown action button (e.g. 'More ▾' / 'Tools ▾') to eliminate crowded header toolbars."""
    btn = make_btn(text, object_name, tooltip=tooltip, icon_name=icon_name)
    menu = QMenu(btn)
    menu.setStyleSheet(
        "QMenu { background: #1E293B; color: #EEF2F6; border: 1px solid #334155; border-radius: 8px; padding: 5px; }"
        "QMenu::item { padding: 7px 16px; border-radius: 5px; font-size: 12.5px; }"
        "QMenu::item:selected { background: #334155; color: #FFFFFF; }"
        "QMenu::separator { height: 1px; background: #334155; margin: 4px 8px; }"
    )
    for entry in items:
        if entry is None:
            menu.addSeparator()
            continue
        lbl, cb = entry[0], entry[1]
        act = menu.addAction(lbl)
        if cb:
            act.triggered.connect(lambda _checked=False, f=cb: f())
    btn.setMenu(menu)
    return btn


class _UiAlertDialog(FreeDialog):
    """Sleek frameless in-app alert/confirm modal replacing native OS QMessageBox."""
    def __init__(self, anchor, icon, title: str, msg: str, buttons, default_btn=None):
        super().__init__(anchor)
        self.setWindowTitle(title)
        self.setMinimumWidth(390)
        self.setMaximumWidth(540)
        self._clicked_btn = QMessageBox.StandardButton.Cancel

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(16)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.setAlignment(Qt.AlignmentFlag.AlignTop)

        if icon == QMessageBox.Icon.Critical:
            bg, bd, fg, glyph = "#33141A", "#7F1D1D", "#FCA5A5", "!"
        elif icon == QMessageBox.Icon.Question:
            bg, bd, fg, glyph = "#33220A", "#92400E", "#FDE68A", "?"
        elif icon == QMessageBox.Icon.Warning:
            bg, bd, fg, glyph = "#33220A", "#B45309", "#FBBF24", "!"
        else:
            bg, bd, fg, glyph = "#0D2E20", "#166534", "#4ADE80", "✓"

        badge = QLabel(glyph)
        badge.setFixedSize(36, 36)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(
            f"background: {bg}; color: {fg}; border: 1.5px solid {bd}; "
            "border-radius: 18px; font-size: 16px; font-weight: 800;"
        )
        body.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        txt = QLabel(str(msg))
        txt.setWordWrap(True)
        txt.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        txt.setStyleSheet("font-size: 13px; color: #E2E8F0; line-height: 1.45;")
        body.addWidget(txt, 1)
        lay.addLayout(body)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()

        def _pick(std_btn):
            self._clicked_btn = std_btn
            self.accept()

        if buttons == (QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No):
            b_no = make_btn("Cancel", "DarkBtn", lambda: _pick(QMessageBox.StandardButton.No))
            b_yes = make_btn("Confirm", "PrimaryBtn", lambda: _pick(QMessageBox.StandardButton.Yes))
            b_no.setMinimumWidth(86)
            b_yes.setMinimumWidth(96)
            if default_btn == QMessageBox.StandardButton.Yes:
                b_yes.setDefault(True)
            else:
                b_no.setDefault(True)
            btn_row.addWidget(b_no)
            btn_row.addWidget(b_yes)
        else:
            b_ok = make_btn("OK", "PrimaryBtn", lambda: _pick(QMessageBox.StandardButton.Ok))
            b_ok.setMinimumWidth(92)
            b_ok.setDefault(True)
            btn_row.addWidget(b_ok)
        lay.addLayout(btn_row)


def _exec_msg_box(anchor, icon, title: str, msg: str, buttons, default_btn=None):
    """Frameless in-app modal message popup (never opens a system OS window)."""
    dlg = _UiAlertDialog(anchor, icon, title, msg, buttons, default_btn=default_btn)
    dlg.exec()
    return dlg._clicked_btn


def prompt_text(
    parent,
    title: str,
    label: str,
    text: str = "",
    echo_mode: QLineEdit.EchoMode = QLineEdit.EchoMode.Normal,
) -> tuple[str, bool]:
    """Frameless in-app text input popup replacing OS QInputDialog.getText."""
    dlg = FreeDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setFixedWidth(420)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(20, 16, 20, 18)
    lay.setSpacing(10)
    lbl = QLabel(label)
    lbl.setWordWrap(True)
    lbl.setStyleSheet("font-size: 12.5px; color: #CBD5E1;")
    lay.addWidget(lbl)
    inp = QLineEdit(str(text or ""))
    inp.setMinimumHeight(36)
    inp.setEchoMode(echo_mode)
    inp.selectAll()
    inp.returnPressed.connect(dlg.accept)
    lay.addWidget(inp)
    row = QHBoxLayout()
    row.addStretch()
    row.addWidget(make_btn("Cancel", "DarkBtn", dlg.reject))
    ok_btn = make_btn("OK", "PrimaryBtn", dlg.accept)
    ok_btn.setDefault(True)
    row.addWidget(ok_btn)
    lay.addLayout(row)
    inp.setFocus()
    if dlg.exec():
        return inp.text(), True
    return "", False


def prompt_double(
    parent,
    title: str,
    label: str,
    value: float = 0.0,
    minimum: float = 0.0,
    maximum: float = 999999.0,
    decimals: int = 2,
) -> tuple[float, bool]:
    """Frameless in-app numeric input popup replacing OS QInputDialog.getDouble."""
    dlg = FreeDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setFixedWidth(400)
    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(20, 16, 20, 18)
    lay.setSpacing(10)
    lbl = QLabel(label)
    lbl.setWordWrap(True)
    lbl.setStyleSheet("font-size: 12.5px; color: #CBD5E1;")
    lay.addWidget(lbl)
    spin = QDoubleSpinBox()
    spin.setMinimumHeight(36)
    spin.setDecimals(decimals)
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    spin.selectAll()
    lay.addWidget(spin)
    row = QHBoxLayout()
    row.addStretch()
    row.addWidget(make_btn("Cancel", "DarkBtn", dlg.reject))
    ok_btn = make_btn("Apply", "PrimaryBtn", dlg.accept)
    ok_btn.setDefault(True)
    row.addWidget(ok_btn)
    lay.addLayout(row)
    spin.setFocus()
    if dlg.exec():
        return float(spin.value()), True
    return float(value), False


def show_error(parent, title: str, msg: str):
    _exec_msg_box(parent, QMessageBox.Icon.Critical, title, msg, QMessageBox.StandardButton.Ok)


def show_info(parent, title: str, msg: str):
    _exec_msg_box(parent, QMessageBox.Icon.Information, title, msg, QMessageBox.StandardButton.Ok)


def confirm(parent, title: str, msg: str) -> bool:
    reply = _exec_msg_box(
        parent,
        QMessageBox.Icon.Question,
        title,
        msg,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        default_btn=QMessageBox.StandardButton.No,
    )
    return reply == QMessageBox.StandardButton.Yes


def unwrap_list(data) -> list:
    """Safely extract list payloads across ALL ExiDash DRF endpoints."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("results", "items", "products", "suggestions", "queue", "customers", "data"):
            val = data.get(key)
            if isinstance(val, list):
                return val
    return []
