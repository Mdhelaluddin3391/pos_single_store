"""Shared enterprise Qt 6 widgets with guaranteed button contrast & crisp SVG icons."""
from PySide6.QtCore import Qt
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
        "QPushButton { background-color: #172B4D; color: #FFFFFF; border: 1px solid #0F1E38; "
        "border-radius: 8px; font-weight: 600; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #213A63; }"
        "QPushButton:disabled { background-color: rgba(148,163,184,0.16); border-color: rgba(148,163,184,0.30); color: #94A3B8; }"
    ),
    "DarkBtn": (
        "QPushButton { background-color: #172B4D; color: #FFFFFF; border: 1px solid #0F1E38; "
        "border-radius: 8px; font-weight: 600; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #0F1E38; }"
        "QPushButton:disabled { background-color: rgba(148,163,184,0.16); border-color: rgba(148,163,184,0.30); color: #94A3B8; }"
    ),
    "SuccessBtn": (
        "QPushButton { background-color: #16A34A; color: #FFFFFF; border: 1px solid #15803D; "
        "border-radius: 8px; font-weight: 700; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #15803D; }"
        "QPushButton:disabled { background-color: rgba(148,163,184,0.16); border-color: rgba(148,163,184,0.30); color: #94A3B8; }"
    ),
    "DangerBtn": (
        "QPushButton { background-color: #DC2626; color: #FFFFFF; border: 1px solid #B91C1C; "
        "border-radius: 8px; font-weight: 600; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #B91C1C; }"
        "QPushButton:disabled { background-color: rgba(148,163,184,0.16); border-color: rgba(148,163,184,0.30); color: #94A3B8; }"
    ),
}


class FreeDialog(QDialog):
    """Independent modal dialog (never glued to parent by GNOME Mutter 'Attach Modal Dialogs').
    Centers itself over the anchor window and clamps cleanly inside the active screen.
    """
    def __init__(self, anchor=None):
        super().__init__(None)
        self._anchor = anchor
        self._positioned = False
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowTitleHint
            | Qt.WindowType.WindowSystemMenuHint
            | Qt.WindowType.WindowCloseButtonHint
        )

    def showEvent(self, event):
        super().showEvent(event)
        if not self._positioned:
            self._positioned = True
            self._center_on_screen()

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


def make_kpi_card(
    title: str,
    value: str = "—",
    subtitle: str = "",
    value_color: str = "#101828",
    icon_name: str = "",
    icon_bg: str = "#EFF6FF",
    icon_fg: str = "#2563EB",
) -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame()
    card.setObjectName("SurfaceCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(6)

    top = QHBoxLayout()
    lbl_title = QLabel(title)
    lbl_title.setObjectName("KpiTitle")
    top.addWidget(lbl_title)
    top.addStretch()
    if icon_name:
        ib = QLabel()
        ib.setFixedSize(28, 28)
        ib.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ib.setStyleSheet(f"background-color: {icon_bg}; border-radius: 7px;")
        ib.setPixmap(svg_pixmap(icon_name, icon_fg, 15))
        top.addWidget(ib)
    lay.addLayout(top)

    lbl_val = QLabel(value)
    lbl_val.setObjectName("KpiValue")
    if value_color and value_color.lower() != "#101828":
        lbl_val.setStyleSheet(f"color: {value_color}; font-size: 22px; font-weight: 700;")
    lay.addWidget(lbl_val)

    lbl_sub = QLabel(subtitle)
    lbl_sub.setObjectName("MutedLabel")
    lbl_sub.setVisible(bool(subtitle))
    lay.addWidget(lbl_sub)
    return card, lbl_val, lbl_sub


def make_table(headers: list[str], stretch_cols: list[int] | None = None, row_height: int = 38) -> QTableWidget:
    tbl = QTableWidget(0, len(headers))
    tbl.setHorizontalHeaderLabels(headers)
    tbl.setAlternatingRowColors(True)
    tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    tbl.verticalHeader().setVisible(False)
    tbl.verticalHeader().setDefaultSectionSize(row_height)
    tbl.setShowGrid(False)
    hdr = tbl.horizontalHeader()
    hdr.setStretchLastSection(False)
    for idx in range(len(headers)):
        if stretch_cols and idx in stretch_cols:
            hdr.setSectionResizeMode(idx, QHeaderView.ResizeMode.Stretch)
        else:
            hdr.setSectionResizeMode(idx, QHeaderView.ResizeMode.ResizeToContents)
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


def show_error(parent, title: str, msg: str):
    QMessageBox.critical(parent, title, str(msg))


def show_info(parent, title: str, msg: str):
    QMessageBox.information(parent, title, str(msg))


def confirm(parent, title: str, msg: str) -> bool:
    reply = QMessageBox.question(
        parent,
        title,
        msg,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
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
