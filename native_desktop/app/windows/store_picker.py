"""Native Store Picker dialog for users assigned to one or more stores."""
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
)
from PySide6.QtCore import Qt

from ..config import save_config
from ..widgets.common import make_btn


class StorePickerDialog(QDialog):
    def __init__(self, stores: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select Store Workspace")
        self.setFixedSize(460, 380)
        self.selected_store = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(12)

        t = QLabel("Choose your store")
        t.setStyleSheet("font-size: 18px; font-weight: 700; color: #F1F5F9;")
        lay.addWidget(t)
        sub = QLabel("Select the store workspace you want to open.")
        sub.setObjectName("MutedLabel")
        lay.addWidget(sub)

        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet(
            "QListWidget { background: #121D30; color: #F1F5F9; border: 1px solid #2A3F63; border-radius: 10px; padding: 6px; }"
            "QListWidget::item { padding: 10px 12px; border-radius: 8px; margin-bottom: 4px; color: #E2E8F0; }"
            "QListWidget::item:hover { background: #17253D; }"
            "QListWidget::item:selected { background: #0D3324; color: #4ADE80; border: 1px solid #16A34A; font-weight: 700; }"
        )
        for st in stores:
            code = st.get("code") or st.get("store_code") or ""
            addr = st.get("city") or st.get("address") or ""
            item = QListWidgetItem(f"{st.get('name', 'Store')}  [{code}]\n{addr}")
            item.setData(Qt.ItemDataRole.UserRole, st)
            self.list_widget.addItem(item)
        if stores:
            self.list_widget.setCurrentRow(0)
        self.list_widget.itemDoubleClicked.connect(lambda _: self._confirm())
        lay.addWidget(self.list_widget, 1)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        row.addWidget(make_btn("Open Store", "PrimaryBtn", self._confirm))
        lay.addLayout(row)

    def _confirm(self):
        cur = self.list_widget.currentItem()
        if not cur:
            return
        st = cur.data(Qt.ItemDataRole.UserRole)
        if st and st.get("id"):
            save_config({"active_store_id": st["id"]})
            self.selected_store = st
            self.accept()
