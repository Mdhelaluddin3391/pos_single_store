"""Shared enterprise Qt 6 widgets with guaranteed button contrast & crisp SVG icons."""
import sys
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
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


class FreeDialog(QDialog):
    """Cross-platform modal popup dialog:
    - On Windows: uses anchor.window() as native transient parent (never floats globally over Chrome/other apps).
    - On Linux: parent=None + WindowStaysOnTopHint so GNOME Mutter never glues/drags the parent window with it.
    - Centers cleanly over the active window after layout settles.
    """
    def __init__(self, anchor=None):
        anchor_win = anchor.window() if (anchor is not None and hasattr(anchor, "window")) else None
        is_win = sys.platform.startswith("win")
        super().__init__(anchor_win if is_win else None)
        self._anchor = anchor
        self._positioned = False
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        flags = (
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        if not is_win:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._positioned:
            self._positioned = True
            self._center_on_screen()
            QTimer.singleShot(0, self._center_on_screen)

    def _center_on_screen(self):
        self.adjustSize()
        geo = self.frameGeometry()
        anchor_win = self._anchor.window() if self._anchor is not None else None
        if anchor_win is not None:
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


def _exec_msg_box(anchor, icon, title: str, msg: str, buttons, default_btn=None):
    """Cross-platform modal message box (native parent on Windows; Mutter-safe on Linux)."""
    anchor_win = anchor.window() if anchor is not None and hasattr(anchor, "window") else None
    is_win = sys.platform.startswith("win")
    box = QMessageBox(anchor_win if is_win else None)
    box.setIcon(icon)
    box.setWindowTitle(title)
    box.setText(str(msg))
    box.setStandardButtons(buttons)
    if default_btn is not None:
        box.setDefaultButton(default_btn)
    box.setWindowModality(Qt.WindowModality.ApplicationModal)
    flags = (
        Qt.WindowType.Dialog
        | Qt.WindowType.WindowTitleHint
        | Qt.WindowType.WindowCloseButtonHint
    )
    if not is_win:
        flags |= Qt.WindowType.WindowStaysOnTopHint
    box.setWindowFlags(flags)
    box.adjustSize()
    anchor_win = anchor.window() if anchor is not None and hasattr(anchor, "window") else None
    screen = (anchor_win.screen() if anchor_win is not None else None) or QApplication.primaryScreen()
    if screen is not None:
        geo = box.frameGeometry()
        center = anchor_win.frameGeometry().center() if anchor_win is not None else screen.availableGeometry().center()
        geo.moveCenter(center)
        avail = screen.availableGeometry()
        box.move(
            max(avail.left() + 12, min(geo.left(), avail.right() - geo.width() - 12)),
            max(avail.top() + 12, min(geo.top(), avail.bottom() - geo.height() - 12)),
        )
    return box.exec()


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
