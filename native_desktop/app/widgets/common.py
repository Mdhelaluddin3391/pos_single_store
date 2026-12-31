"""Shared enterprise Qt 6 widgets with guaranteed button contrast, crisp SVG icons & frameless in-app modals."""
import sys
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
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
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..icons import svg_icon, svg_pixmap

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

    def _release_dim(self):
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


def make_table(headers: list[str], stretch_cols: list[int] | None = None, row_height: int = 40) -> QTableWidget:
    tbl = QTableWidget(0, len(headers))
    tbl.setHorizontalHeaderLabels(headers)
    tbl.setFrameShape(QFrame.Shape.NoFrame)
    tbl.setAlternatingRowColors(False)
    tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tbl.verticalHeader().setVisible(False)
    tbl.verticalHeader().setDefaultSectionSize(row_height)
    tbl.setShowGrid(False)
    hdr = tbl.horizontalHeader()
    hdr.setStretchLastSection(False)
    hdr.setDefaultSectionSize(108)
    hdr.setMinimumSectionSize(58)
    for idx in range(len(headers)):
        if stretch_cols and idx in stretch_cols:
            hdr.setSectionResizeMode(idx, QHeaderView.ResizeMode.Stretch)
        else:
            hdr.setSectionResizeMode(idx, QHeaderView.ResizeMode.Interactive)
    return tbl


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
