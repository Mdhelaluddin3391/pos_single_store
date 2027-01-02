"""ExiDash Native Qt 6 POS Billing Terminal — Option A (Supermarket Standard).
Single-source-of-truth two-pane layout (zero duplicate item lists):
  • LEFT  (68%): Clean full-height Bill Table
                 # | Item Name | MRP | Rate | Qty (−/+) | Disc ₹ | Total | ×
                 Latest scanned item moves to row 0 with an emerald highlight.
                 Clean 'Ready to Scan' empty state when no items are added.
  • RIGHT (32%): Dedicated Checkout & Payment Panel
                 Order Summary, Customer info, Bill Discount / Carry Bag,
                 1-tap Payment pills, Cash tendered + Change, Loyalty/Gift banner,
                 Deep Navy Grand Total Card, Auto-print, and Emerald Charge (F10).
"""
import glob
import io
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime
from urllib.parse import quote
from ..feature_flags import (
    get_qr_display_config,
    persist_store_features_locally,
    resolve_features,
    subscribe_settings_change,
    unsubscribe_settings_change,
)
from ..widgets.customer_display import get_customer_display_window, open_customer_display_window
from ..widgets.mobile_pairing_dialog import MobilePairingDialog
from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QFontMetrics, QImage, QKeySequence, QPixmap, QShortcut
try:
    from PySide6.QtWebSockets import QWebSocket
except Exception:
    QWebSocket = None
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..api_client import ApiError, api
from ..config import (
    check_offline_lease_valid,
    fmt_inr,
    get_active_draft_path,
    get_country_dial_code,
    get_currency_symbol,
    get_held_bills_path,
    get_phone_min_digits,
    load_config,
    normalize_phone_local,
    save_config,
)
from ..utils.weight_barcode import (
    format_preset_qty,
    get_presets_for_unit,
    is_piece_unit,
    parse_weight_ean13,
    plu_for_item,
)
from ..hardware import (
    cache_offline_catalog,
    discard_offline_bill,
    get_offline_stats,
    list_pending_offline_bills,
    lookup_offline_catalog,
    open_cash_drawer,
    print_receipt_direct,
    push_pole_display_state,
    queue_offline_bill,
    retry_dead_letter_offline_bill,
    sync_pending_offline_bills,
)
from ..icons import svg_pixmap
from ..widgets.animations import enable_smooth_scroll
from ..widgets.common import (
    FreeDialog,
    confirm,
    make_btn,
    make_table,
    prompt_double,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..widgets.manager_pin_dialog import ManagerPinDialog
from ..widgets.receipt_dialog import ReceiptDialog
from ..workers import run_async


def _norm_unit_tokens(unit_str: str, name_str: str) -> str:
    """Normalize common weight/pack shorthand so '1kg'/'1000g'/'500 ml' all search cleanly."""
    extra = []
    low = f"{name_str} {unit_str}".lower()
    if "1 kg" in low or "1kg" in low:
        extra.append("1kg 1 kg 1000g")
    if "500 g" in low or "500g" in low or "0.5 kg" in low:
        extra.append("500g 500 g half kg")
    if "250 g" in low or "250g" in low:
        extra.append("250g 250 g")
    if "1 l" in low or "1l" in low or "1000 ml" in low or "1000ml" in low:
        extra.append("1l 1 l 1000ml")
    return " ".join(extra)


def _norm_item(raw: dict) -> dict:
    pos_item_id = raw.get("pos_item_id")
    product_id = raw.get("product_id")
    pid = raw.get("id") or pos_item_id or product_id
    src = "pos_item" if (pos_item_id and not product_id) else ("pos_item" if str(raw.get("source") or "").lower() == "pos_item" else "product")
    if pos_item_id and str(raw.get("id") or "") == str(pos_item_id) and not product_id:
        src = "pos_item"
    price = float(raw.get("price") if raw.get("price") is not None else (raw.get("selling_price") or 0))
    mrp = float(raw.get("mrp") or price)
    cost = float(raw.get("cost_price") if raw.get("cost_price") is not None else (raw.get("purchase_cost") or 0))
    stock = float(raw.get("available_stock") if raw.get("available_stock") is not None else (raw.get("stock_quantity") or 0))
    gst = float(raw.get("gst_rate") or 0)
    name = str(raw.get("name") or "Item")
    barcode = str(raw.get("barcode") or raw.get("gtin") or raw.get("sku") or "")
    sku = str(raw.get("sku") or barcode or "")
    brand_name = str(raw.get("brand_name") or raw.get("brand") or "")
    cat_name = str(raw.get("category_name") or raw.get("category") or "")
    extra_gtins = [str(g).strip() for g in (raw.get("extra_gtins") or []) if str(g).strip()]
    kws = str(raw.get("search_keywords") or "")
    unit = str(raw.get("unit") or "pcs")
    batches = raw.get("cost_batches") if isinstance(raw.get("cost_batches"), list) else []
    blob = f"{name} {brand_name} {cat_name} {barcode} {sku} {' '.join(extra_gtins)} {kws} {_norm_unit_tokens(unit, name)}".lower()
    batch_id = raw.get("batch_id")
    cart_key = f"{src}:{pid}" + (f":b{batch_id}" if batch_id else "")
    return {
        "id": pid,
        "source": src,
        "cart_key": cart_key,
        "pos_item_id": pos_item_id,
        "product_id": product_id,
        "name": name,
        "brand_name": brand_name,
        "category_name": cat_name,
        "barcode": barcode,
        "sku": sku,
        "extra_gtins": extra_gtins,
        "search_keywords": kws,
        "unit": unit,
        "price": price,
        "mrp": mrp,
        "cost": cost,
        "gst_rate": gst,
        "stock": stock,
        "is_loose": bool(raw.get("is_loose_item")),
        "batch_id": batch_id,
        "cost_batches": batches,
        "_name_l": name.lower(),
        "_blob": blob,
    }


class BatchPickerDialog(FreeDialog):
    """Multi-MRP / Multi-Batch Picker when an item has multiple active price/expiry batches."""
    def __init__(self, parent, item: dict, batches: list[dict]):
        super().__init__(parent)
        self.setWindowTitle(f"Select MRP / Batch — {item.get('name')}")
        self.setFixedWidth(500)
        self.selected_batch: dict | None = None
        self._batches = batches

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        hdr = QLabel(f"<b>{item.get('name')}</b> has multiple batches / MRPs in stock. Choose the pack being billed:")
        hdr.setWordWrap(True)
        hdr.setStyleSheet("font-size: 12.5px; color: #E2E8F0;")
        lay.addWidget(hdr)

        self.tbl = make_table(["Batch #", "MRP", "Rate", "Expiry", "Stock"], stretch_cols=[0], row_height=34)
        self.tbl.setRowCount(len(batches))
        for i, b in enumerate(batches):
            b_no = str(b.get("batch_number") or f"Batch #{b.get('id') or i + 1}")
            mrp = float(b.get("mrp") or item.get("mrp") or item.get("price") or 0)
            rate = float(b.get("selling_price") or item.get("price") or mrp)
            exp = str(b.get("expiry_date") or "—")[:10]
            qty = float(b.get("quantity") or b.get("available_stock") or 0)
            set_cell(self.tbl, i, 0, b_no, bold=True, user_data=b)
            set_cell(self.tbl, i, 1, fmt_inr(mrp), align_right=True)
            set_cell(self.tbl, i, 2, fmt_inr(rate), align_right=True, bold=True, color="#4ADE80")
            set_cell(self.tbl, i, 3, exp)
            set_cell(self.tbl, i, 4, f"{qty:g}", align_right=True)
        self.tbl.selectRow(0)
        self.tbl.doubleClicked.connect(lambda _: self._pick())
        lay.addWidget(self.tbl, 1)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        ok_b = make_btn("Select Batch (Enter)", "PrimaryBtn", self._pick)
        ok_b.setDefault(True)
        row.addWidget(ok_b)
        lay.addLayout(row)

    def _pick(self):
        r = self.tbl.currentRow()
        if r < 0:
            r = 0
        if 0 <= r < len(self._batches):
            self.selected_batch = self._batches[r]
            self.accept()


class OfflineQueueDialog(FreeDialog):
    """Inspect, retry, or discard Pending & Failed (Dead-Letter) Offline POS Bills."""
    def __init__(self, parent, on_sync_now):
        super().__init__(parent)
        self._on_sync_now = on_sync_now
        self.setWindowTitle("Offline Bills Queue & Failed Sync Manager")
        self.resize(740, 440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        self.hdr_lbl = QLabel("")
        self.hdr_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #F1F5F9;")
        lay.addWidget(self.hdr_lbl)

        self.tbl = make_table(
            ["Invoice #", "Created", "Mode", "Total", "Status", "Attempts", "Last Error"],
            stretch_cols=[6],
            row_height=34,
        )
        lay.addWidget(self.tbl, 1)

        row = QHBoxLayout()
        row.addWidget(make_btn("Retry Selected", "PrimaryBtn", self._retry_selected))
        row.addWidget(make_btn("Discard Selected", "DangerBtn", self._discard_selected))
        row.addWidget(make_btn("Sync All Now", "SuccessBtn", self._sync_all))
        row.addStretch()
        row.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(row)
        self._refresh()

    def _refresh(self):
        bills = list_pending_offline_bills(limit=200)
        st = get_offline_stats()
        self.hdr_lbl.setText(
            f"Pending: {int(st.get('pending_bills') or 0)}   ·   "
            f"Failed / Dead-Letter: {int(st.get('failed_bills') or 0)}   ·   "
            f"Synced: {int(st.get('synced_bills') or 0)}"
        )
        self.tbl.setRowCount(len(bills))
        for i, b in enumerate(bills):
            st_s = str(b.get("status") or "PENDING").upper()
            col = "#F87171" if st_s == "DEAD_LETTER" else "#FBBF24"
            set_cell(self.tbl, i, 0, b.get("invoice_number") or b.get("client_bill_id", "")[:12], bold=True, user_data=b)
            set_cell(self.tbl, i, 1, str(b.get("created_at") or "")[:19].replace("T", " "))
            set_cell(self.tbl, i, 2, str(b.get("payment_method") or "CASH"))
            set_cell(self.tbl, i, 3, fmt_inr(b.get("total_amount") or 0), align_right=True, bold=True)
            set_cell(self.tbl, i, 4, st_s, bold=True, color=col)
            set_cell(self.tbl, i, 5, str(b.get("attempts") or 0), align_right=True)
            set_cell(self.tbl, i, 6, str(b.get("last_error") or "—"))

    def _selected(self) -> dict | None:
        r = self.tbl.currentRow()
        if r < 0:
            show_info(self, "Select Bill", "Select an offline bill row first.")
            return None
        return self.tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)

    def _retry_selected(self):
        b = self._selected()
        if not b:
            return
        cid = str(b.get("client_bill_id") or "")
        if cid and retry_dead_letter_offline_bill(cid):
            self._refresh()
            self._sync_all()

    def _discard_selected(self):
        b = self._selected()
        if not b:
            return
        cid = str(b.get("client_bill_id") or "")
        inv = b.get("invoice_number") or cid[:10]
        if not confirm(self, "Discard Offline Bill", f"Permanently discard offline bill {inv} ({fmt_inr(b.get('total_amount') or 0)})?\nOnly discard if already billed manually."):
            return
        if cid and discard_offline_bill(cid):
            self._refresh()

    def _sync_all(self):
        self._on_sync_now()
        QTimer.singleShot(900, self._refresh)


class SmartDoubleSpinBox(QDoubleSpinBox):
    """Auto-selects numeric text on focus/click so cashiers never have to delete '0.00' before typing."""
    def focusInEvent(self, event):
        super().focusInEvent(event)
        QTimer.singleShot(0, self.selectAll)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if self.value() == 0:
            QTimer.singleShot(0, self.selectAll)


_SCANNER_RE = re.compile(
    r"\b(barcode|scanner|honeywell|zebra|symbol|datalogic|newland|syble|winson|"
    r"sunlux|netum|tera|opticon|motorola|tvs[\s\-]*(?:bs|lp)|hid[\s\-]*barcode)\b",
    re.IGNORECASE,
)
_NON_SCANNER_WORDS = ("mouse", "touchpad", "trackpad", "power button", "lid switch", "hdmi", "audio", "camera", "video bus")


_WIN_SCANNER_CACHE: tuple[float, list[str], list[str]] = (0.0, [], [])


def _detect_scanner_devices() -> tuple[list[str], list[str]]:
    """Cross-platform detector returning (dedicated_scanners, external_usb_hid_keyboards)
    across Windows (cached PnP/PowerShell to avoid 20s CPU spikes), Linux (sysfs/by-id), and macOS (ioreg).
    """
    global _WIN_SCANNER_CACHE
    dedicated: list[str] = []
    usb_hid: list[str] = []
    seen: set[str] = set()

    if os.name == "nt":
        now_m = time.monotonic()
        if _WIN_SCANNER_CACHE[0] > 0 and (now_m - _WIN_SCANNER_CACHE[0]) < 300.0:
            return list(_WIN_SCANNER_CACHE[1]), list(_WIN_SCANNER_CACHE[2])
        try:
            ps_cmd = (
                "Get-PnpDevice -PresentOnly -Class Keyboard,HIDClass -ErrorAction SilentlyContinue "
                "| Select-Object -ExpandProperty FriendlyName"
            )
            cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=cflags,
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    nm = line.strip()
                    if not nm or nm in seen:
                        continue
                    low = nm.lower()
                    if any(bad in low for bad in _NON_SCANNER_WORDS):
                        continue
                    if _SCANNER_RE.search(nm):
                        dedicated.append(nm)
                        seen.add(nm)
                    elif "usb" in low and "keyboard" in low and "hid" in low:
                        usb_hid.append(nm)
                        seen.add(nm)
        except Exception:
            pass
        _WIN_SCANNER_CACHE = (now_m, list(dedicated), list(usb_hid))
        if not dedicated and not usb_hid:
            usb_hid.append("USB / Bluetooth HID Wedge Ready")
        return dedicated, usb_hid

    if sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["ioreg", "-p", "IOUSB", "-l", "-w", "0"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode == 0:
                for m in re.finditer(r'"USB Product Name"\s*=\s*"([^"]+)"', res.stdout):
                    nm = m.group(1).strip()
                    if not nm or nm in seen:
                        continue
                    low = nm.lower()
                    if any(bad in low for bad in _NON_SCANNER_WORDS):
                        continue
                    if _SCANNER_RE.search(nm):
                        dedicated.append(nm)
                        seen.add(nm)
        except Exception:
            pass
        if not dedicated:
            usb_hid.append("USB / Bluetooth HID Wedge Ready")
        return dedicated, usb_hid

    try:
        for name_path in sorted(glob.glob("/sys/class/input/event*/device/name")):
            try:
                nm = open(name_path, "r", encoding="utf-8", errors="ignore").read().strip()
            except Exception:
                continue
            if not nm or nm in seen:
                continue
            low = nm.lower()
            if any(bad in low for bad in _NON_SCANNER_WORDS):
                continue
            if _SCANNER_RE.search(nm):
                dedicated.append(nm)
                seen.add(nm)
    except Exception:
        pass
    try:
        for by_id in sorted(glob.glob("/dev/input/by-id/*event-kbd")):
            base = os.path.basename(by_id)
            low = base.lower()
            if "usb-" not in low:
                continue
            clean = re.sub(r"^usb-", "", base)
            clean = re.sub(r"-event-kbd$", "", clean).replace("_", " ")
            if any(bad in low for bad in _NON_SCANNER_WORDS):
                continue
            if _SCANNER_RE.search(clean):
                if clean not in seen:
                    dedicated.append(clean)
                    seen.add(clean)
            elif clean not in seen:
                usb_hid.append(clean)
                seen.add(clean)
    except Exception:
        pass
    return dedicated, usb_hid


class ScannerStatusDialog(FreeDialog):
    """Quick diagnostics dialog listing connected USB/BT scanners & FinovaPOS Store App status."""
    def __init__(self, parent, pos_mod):
        super().__init__(parent)
        self._pos = pos_mod
        self.setWindowTitle("Connected Scanners & Focus Mode")
        self.setFixedWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        self.info_lbl = QLabel("")
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setMinimumHeight(112)
        self.info_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.info_lbl.setStyleSheet(
            "background: #0E1828; border: 1px solid #24344F; border-radius: 10px; "
            "padding: 12px 14px; font-size: 12px; color: #E2E8F0;"
        )
        lay.addWidget(self.info_lbl)

        self.focus_cb = QCheckBox("Always-On Smart Scanner Focus (auto-return cursor to scan box)")
        self.focus_cb.setChecked(pos_mod.focus_mode_btn.isChecked())
        self.focus_cb.toggled.connect(lambda on: pos_mod._set_focus_mode(on))
        lay.addWidget(self.focus_cb)

        self.remote_cb = QCheckBox("Listen for live scans from FinovaPOS Store App (Remote Mobile)")
        self.remote_cb.setChecked(pos_mod._mobile_scan_enabled)
        self.remote_cb.toggled.connect(lambda on: pos_mod._set_mobile_scan(on))
        lay.addWidget(self.remote_cb)

        hint = QLabel(
            "Tip: USB / Cable / Bluetooth barcode guns work automatically (keyboard-wedge mode). "
            "Smart Focus never interrupts typing in Mobile, Cash, Discount, or Split fields."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 11px; color: #94A3B8;")
        lay.addWidget(hint)

        btns = QHBoxLayout()
        btns.addWidget(make_btn("Refresh Devices", "", self._refresh, icon_name="refresh"))
        btns.addStretch()
        btns.addWidget(make_btn("Close", "PrimaryBtn", self.accept))
        lay.addLayout(btns)
        self._refresh()

    def _refresh(self):
        self._pos._refresh_scanner_devices()
        ded, hid = self._pos._usb_dedicated, self._pos._usb_hid
        app_state = self._pos._store_app_status
        last_src = self._pos._last_scan_source
        sid = load_config().get("active_store_id") or "—"
        sc = (self._pos.active_store or {}).get("short_code") or "—"
        lines = [
            f"FinovaPOS Store App (Remote):  {app_state}  (Store #{sid} · Code: {sc})",
            f"Dedicated Barcode Gun(s):  {', '.join(ded) if ded else 'None detected by name'}",
            f"External USB HID Reader(s):  {', '.join(hid) if hid else 'Standard keyboard-wedge ready'}",
            f"Last Scan Source:  {last_src}",
        ]
        self.info_lbl.setText("\n".join(lines))


class LooseWeightDialog(FreeDialog):
    """Fast Counter Weight / Piece / Amount Picker for loose items (10g -> 1kg, or 1->30 pcs for eggs)."""
    def __init__(self, parent, item: dict):
        super().__init__(parent)
        self.item = item
        self.unit = str(item.get("unit") or "kg")
        self.rate = float(item.get("price") or item.get("selling_price") or item.get("mrp") or 0)
        self.selected_qty: float = 1.0
        self.setWindowTitle(f"Select Qty / Weight — {item.get('name')}")
        self.setFixedWidth(520)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel(f"{item.get('name')}   ·   Rate: {fmt_inr(self.rate)} / {self.unit}")
        hdr.setWordWrap(True)
        hdr.setStyleSheet("font-size: 14px; font-weight: 800; color: #4ADE80;")
        lay.addWidget(hdr)

        presets = get_presets_for_unit(self.unit)
        grid = QGridLayout()
        grid.setSpacing(8)
        cols = 4 if len(presets) >= 8 else 3
        for idx, (lbl, q_val) in enumerate(presets):
            b = make_btn(f"{lbl}\n{fmt_inr(self.rate * q_val)}", "", lambda checked=False, q=q_val: self._pick(q))
            b.setAutoDefault(False)
            b.setMinimumHeight(50)
            grid.addWidget(b, idx // cols, idx % cols)
        lay.addLayout(grid)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.qty_in = QDoubleSpinBox()
        if is_piece_unit(self.unit):
            self.qty_in.setRange(1, 9999); self.qty_in.setDecimals(0); self.qty_in.setValue(1); self.qty_in.setSuffix(f" {self.unit}")
        else:
            self.qty_in.setRange(0.005, 999.999); self.qty_in.setDecimals(3); self.qty_in.setValue(0.250); self.qty_in.setSuffix(f" {self.unit}")
        self.amt_in = QDoubleSpinBox()
        self.amt_in.setRange(0, 999999); self.amt_in.setDecimals(2); self.amt_in.setPrefix("₹ ")
        self._syncing = False
        self.qty_in.valueChanged.connect(self._on_qty_changed)
        self.amt_in.valueChanged.connect(self._on_amt_changed)
        self._on_qty_changed()
        q_col = QVBoxLayout(); q_col.addWidget(QLabel(f"Custom Qty ({self.unit}):")); q_col.addWidget(self.qty_in)
        a_col = QVBoxLayout(); a_col.addWidget(QLabel("Or Buy by Amount (e.g. ₹50):")); a_col.addWidget(self.amt_in)
        row.addLayout(q_col, 1)
        row.addLayout(a_col, 1)
        lay.addLayout(row)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_b = make_btn("Cancel", "", self.reject)
        cancel_b.setAutoDefault(False)
        cancel_b.setDefault(False)
        add_b = make_btn("Add to Bill (Enter)", "SuccessBtn", self._accept_qty)
        add_b.setAutoDefault(True)
        add_b.setDefault(True)
        btns.addWidget(cancel_b)
        btns.addWidget(add_b)
        lay.addLayout(btns)

    def _pick(self, q: float):
        self.selected_qty = round(float(q), 3)
        self.accept()

    def _on_qty_changed(self):
        if self._syncing or self.rate <= 0:
            return
        self._syncing = True
        self.amt_in.setValue(round(float(self.qty_in.value()) * self.rate, 2))
        self._syncing = False

    def _on_amt_changed(self):
        if self._syncing or self.rate <= 0:
            return
        self._syncing = True
        q = float(self.amt_in.value()) / self.rate
        self.qty_in.setValue(max(1.0, round(q)) if is_piece_unit(self.unit) else round(q, 3))
        self._syncing = False

    def _accept_qty(self):
        self.selected_qty = max(0.005, round(float(self.qty_in.value()), 3))
        self.accept()


def _atomic_write_json(path, data):
    """Crash-safe atomic write so power cuts never leave corrupted JSON."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _scoped_path(base_path):
    """Store-scoped held/draft path so switching stores never leaks held bills across stores."""
    sid = load_config().get("active_store_id")
    if not sid:
        return base_path
    return base_path.with_name(f"{base_path.stem}_store_{sid}{base_path.suffix}")


def _load_held() -> list[dict]:
    p = _scoped_path(get_held_bills_path())
    if not p.exists():
        # Legacy fallback migration on first load
        legacy = get_held_bills_path()
        if legacy.exists():
            p = legacy
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def _save_held(bills: list[dict]):
    _atomic_write_json(_scoped_path(get_held_bills_path()), bills)


def _load_active_draft() -> dict | None:
    p = _scoped_path(get_active_draft_path())
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("cart"):
                return data
        except Exception:
            pass
    return None


def _save_active_draft(snapshot: dict):
    try:
        _atomic_write_json(_scoped_path(get_active_draft_path()), snapshot)
    except Exception:
        pass


def _clear_active_draft():
    try:
        p = _scoped_path(get_active_draft_path())
        if p.exists():
            p.unlink()
    except Exception:
        pass


def _make_upi_qr_pixmap(upi_id: str, payee_name: str, amount: float, note: str = "POS Bill", size: int = 230) -> QPixmap:
    """Generate a real scannable NPCI UPI QR code pixmap using qrcode + Pillow."""
    import qrcode
    pa = upi_id.strip()
    pn = quote((payee_name or "Store").strip()[:40], safe="")
    tn = quote((note or "POS Bill").strip()[:40], safe="")
    uri = f"upi://pay?pa={pa}&pn={pn}&am={amount:.2f}&cu=INR&tn={tn}"
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
    qr.add_data(uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#172B4D", back_color="#FFFFFF").convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qimg = QImage.fromData(buf.getvalue(), "PNG")
    return QPixmap.fromImage(qimg).scaled(
        size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


class UpiQrDialog(FreeDialog):
    """Clean native Dynamic UPI QR popup for instant customer scan-to-pay."""
    def __init__(self, parent, amount: float, store: dict | None = None, note: str = "POS Bill", require_confirm: bool = True):
        super().__init__(parent)
        self.setWindowTitle("UPI QR Payment")
        self.setFixedWidth(380)
        self.amount = float(amount)
        self.store = dict(store or {})
        self.note = note
        self.reference_text = ""

        cfg = load_config()
        self.upi_id = str(self.store.get("upi_id") or cfg.get("upi_id") or "").strip()
        self.store_name = str(self.store.get("name") or cfg.get("receipt_header") or "FinovaPOS Store").strip()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        # Header
        hdr = QLabel("Scan to Pay via UPI")
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.setStyleSheet("font-size: 16px; font-weight: 800; color: #F1F5F9;")
        lay.addWidget(hdr)

        amt_lbl = QLabel(fmt_inr(self.amount))
        amt_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        amt_lbl.setStyleSheet("font-size: 28px; font-weight: 800; color: #4ADE80;")
        lay.addWidget(amt_lbl)

        # Crisp white QR container (always white even in Dark Mode so phone cameras scan reliably!)
        self.qr_card = QFrame()
        self.qr_card.setStyleSheet(
            "QFrame { background: #FFFFFF; border: 1.5px solid #E2E8F0; border-radius: 14px; }"
        )
        ql = QVBoxLayout(self.qr_card)
        ql.setContentsMargins(16, 16, 16, 14)
        ql.setSpacing(8)
        self.qr_lbl = QLabel()
        self.qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_lbl.setMinimumHeight(230)
        self.qr_lbl.setStyleSheet("border: none; background: transparent;")
        ql.addWidget(self.qr_lbl)
        self.vpa_lbl = QLabel("")
        self.vpa_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.vpa_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #334155; border: none;")
        ql.addWidget(self.vpa_lbl)
        self.apps_lbl = QLabel("GPay  ·  PhonePe  ·  Paytm  ·  BHIM  ·  Any UPI app")
        self.apps_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.apps_lbl.setStyleSheet("font-size: 10.5px; color: #64748B; border: none;")
        ql.addWidget(self.apps_lbl)
        lay.addWidget(self.qr_card)

        # Setup inline UPI ID prompt (visible only when UPI ID not configured yet!)
        self.setup_box = QFrame()
        self.setup_box.setStyleSheet(
            "QFrame { background: #FFFBEB; border: 1px solid #FCD34D; border-radius: 10px; }"
        )
        sl = QVBoxLayout(self.setup_box)
        sl.setContentsMargins(12, 10, 12, 10)
        sl.setSpacing(6)
        hint = QLabel("No Store UPI ID configured yet. Enter it below or set it anytime in Settings → Store Profile.")
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 11px; color: #92400E; font-weight: 600; border: none;")
        sl.addWidget(hint)
        sr = QHBoxLayout()
        self.upi_setup_in = QLineEdit()
        self.upi_setup_in.setPlaceholderText("e.g. yourshop@okicici")
        sr.addWidget(self.upi_setup_in, 1)
        sr.addWidget(make_btn("Save && Show QR", "PrimaryBtn", self._save_upi_id))
        sl.addLayout(sr)
        lay.addWidget(self.setup_box)

        # Optional UTR reference (pressing Enter completes payment!)
        self.utr_in = QLineEdit()
        self.utr_in.setPlaceholderText("UPI UTR / Reference number (optional — press Enter to complete)")
        lay.addWidget(self.utr_in)

        # Actions — Cancel NEVER hijacks Enter; Complete is the default Enter action!
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.cancel_btn = make_btn("Cancel" if require_confirm else "Close", "", self.reject)
        self.cancel_btn.setAutoDefault(False)
        self.cancel_btn.setDefault(False)
        btn_row.addWidget(self.cancel_btn)
        if require_confirm:
            self.ok_btn = make_btn("Payment Received — Complete (Enter)", "SuccessBtn", self._confirm)
            self.ok_btn.setAutoDefault(True)
            self.ok_btn.setDefault(True)
            self.utr_in.returnPressed.connect(self._confirm)
            btn_row.addWidget(self.ok_btn, 1)
        else:
            self.ok_btn = None
        lay.addLayout(btn_row)

        self._render_qr()
        if self.ok_btn is not None and self.ok_btn.isEnabled():
            self.ok_btn.setFocus()

    def _render_qr(self):
        has_upi = bool(self.upi_id and "@" in self.upi_id)
        self.qr_card.setVisible(has_upi)
        self.setup_box.setVisible(not has_upi)
        if self.ok_btn is not None:
            self.ok_btn.setEnabled(has_upi)
        if has_upi:
            try:
                pm = _make_upi_qr_pixmap(self.upi_id, self.store_name, self.amount, self.note)
                self.qr_lbl.setPixmap(pm)
                self.vpa_lbl.setText(f"{self.store_name}  ·  {self.upi_id}")
            except Exception as exc:
                self.qr_lbl.setText(f"QR error: {exc}")

    def _save_upi_id(self):
        vpa = self.upi_setup_in.text().strip()
        if "@" not in vpa or len(vpa) < 5:
            show_error(self, "Invalid UPI ID", "Enter a valid UPI ID such as yourshop@okicici or 9876543210@ybl.")
            return
        self.upi_id = vpa
        self.store["upi_id"] = vpa
        save_config({"upi_id": vpa})
        sid = load_config().get("active_store_id")
        if sid:
            run_async(
                api.patch,
                on_success=lambda _: None,
                on_error=lambda _: None,
                path=f"/admin/stores/{sid}/",
                json_body={"upi_id": vpa},
            )
        self._render_qr()

    def _confirm(self):
        self.reference_text = self.utr_in.text().strip()
        self.accept()


class _ElidedLabel(QLabel):
    """QLabel that uses all available column width cleanly and adds '...' only when text overflows."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(60)

    def setText(self, text: str):
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._update_elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_elide()

    def _update_elide(self):
        w = max(40, self.width() - 2)
        elided = QFontMetrics(self.font()).elidedText(self._full_text, Qt.TextElideMode.ElideRight, w)
        super().setText(elided)


def _next_hold_token(existing_bills: list[dict]) -> str:
    """Generate sequential readable hold token (#H1, #H2, #H3...) avoiding collisions with open held bills."""
    used = set()
    for b in existing_bills:
        tok = str(b.get("hold_token") or "").strip().upper()
        if tok.startswith("#H") and tok[2:].isdigit():
            used.add(int(tok[2:]))
    n = 1
    while n in used:
        n += 1
    return f"#H{n}"


def _format_time_ago(saved_at_iso: str, fallback_hm: str = "") -> str:
    if saved_at_iso:
        try:
            dt = datetime.fromisoformat(saved_at_iso)
            secs = max(0, int((datetime.now() - dt).total_seconds()))
            if secs < 60:
                return "Just now"
            mins = secs // 60
            if mins < 60:
                return f"{mins}m ago"
            hrs = mins // 60
            if hrs < 24:
                return f"{hrs}h {mins % 60}m ago" if (mins % 60) else f"{hrs}h ago"
            return dt.strftime("%d %b, %H:%M")
        except Exception:
            pass
    return fallback_hm or "—"


def _format_cart_qty_parts(cart: list[dict]) -> str:
    """Return unit-aware quantity string like '5 pcs', '1.25 kg', or '2 pcs + 1.25 kg'."""
    piece_units = {"pcs", "pc", "piece", "pieces", "pack", "pkt", "box", "btl", "bottle", "unit", "dozen", "tray", "strip", "can", "jar"}
    pcs_total = 0.0
    kg_total = 0.0
    l_total = 0.0
    other_total = 0.0
    for it in cart:
        q = float(it.get("quantity") or 0)
        u = str(it.get("unit") or "pcs").strip().lower()
        if u in piece_units:
            pcs_total += q
        elif u in ("kg", "kgs", "kilogram"):
            kg_total += q
        elif u in ("g", "gm", "gms", "gram", "grams"):
            kg_total += q / 1000.0
        elif u in ("l", "ltr", "litre", "liter"):
            l_total += q
        elif u == "ml":
            l_total += q / 1000.0
        else:
            other_total += q
    parts = []
    if pcs_total > 0:
        parts.append(f"{int(pcs_total) if pcs_total.is_integer() else round(pcs_total, 2):g} pcs")
    if kg_total > 0:
        parts.append(f"{round(kg_total, 3):g} kg")
    if l_total > 0:
        parts.append(f"{round(l_total, 3):g} L")
    if other_total > 0 and not parts:
        parts.append(f"{round(other_total, 2):g} qty")
    return " + ".join(parts)


def _format_cart_header_summary(cart: list[dict]) -> str:
    """Smart unit-aware header count (never shows nonsensical '1.25 qty' for mixed/loose items)."""
    n_items = len(cart)
    if n_items == 0:
        return "Current Bill (0 items)"
    qty_s = _format_cart_qty_parts(cart)
    item_word = "item" if n_items == 1 else "items"
    return f"Current Bill ({n_items} {item_word} · {qty_s})" if qty_s else f"Current Bill ({n_items} {item_word})"


class _QuickHoldNoteDialog(FreeDialog):
    """Ultra-fast 1-line optional note popup when holding a Walk-in bill (press Enter immediately to skip)."""

    def __init__(self, parent, token: str, items_preview: str, total_amt: float):
        super().__init__(parent)
        self.setWindowTitle(f"Hold Bill {token}")
        self.setFixedWidth(440)
        self.note_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        meta = QLabel(f"{token}  ·  {fmt_inr(total_amt)}  ·  {items_preview}")
        meta.setWordWrap(True)
        meta.setStyleSheet("font-size: 12px; font-weight: 600; color: #94A3B8;")
        lay.addWidget(meta)

        lbl = QLabel("Customer / Reference Note (optional):")
        lbl.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #F1F5F9;")
        lay.addWidget(lbl)

        self.note_in = QLineEdit()
        self.note_in.setPlaceholderText("e.g. Customer reference, Counter note — press Enter to skip")
        self.note_in.setMinimumHeight(38)
        self.note_in.returnPressed.connect(self._accept_note)
        lay.addWidget(self.note_in)

        hint = QLabel("Tip: Leave blank and press Enter for instant hold.")
        hint.setStyleSheet("font-size: 11px; color: #64748B;")
        lay.addWidget(hint)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addStretch()
        btns.addWidget(make_btn("Cancel", "", self.reject))
        ok_b = make_btn("Hold Now (Enter)", "PrimaryBtn", self._accept_note)
        ok_b.setDefault(True)
        btns.addWidget(ok_b)
        lay.addLayout(btns)
        QTimer.singleShot(0, self.note_in.setFocus)

    def _accept_note(self):
        self.note_text = self.note_in.text().strip()
        self.accept()


class HeldBillsDialog(FreeDialog):
    """Spacious split-pane Held Bills browser with instant search, #H1 tokens, time-ago & live items preview."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Held Bills — Select & Preview Before Resuming")
        scr = QApplication.primaryScreen()
        max_w = int(scr.availableGeometry().width() * 0.86) if scr else 960
        max_h = int(scr.availableGeometry().height() * 0.82) if scr else 580
        self.setMinimumSize(min(820, max_w), min(480, max_h))
        self.resize(min(960, max_w), min(580, max_h))
        self.selected_bill = None
        self.bills = _load_held()
        self._filtered_indices: list[int] = []

        # Backfill readable hold tokens on any older saved bills
        changed = False
        for b in self.bills:
            if not b.get("hold_token"):
                b["hold_token"] = _next_hold_token(self.bills)
                changed = True
        if changed:
            _save_held(self.bills)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(12)

        # Top search bar + count
        top = QHBoxLayout()
        top.setSpacing(10)
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Search by token (#H1), customer name, phone, note, or item name…")
        self.search_in.setClearButtonEnabled(True)
        self.search_in.setMinimumHeight(36)
        self.search_in.textChanged.connect(lambda _: self._refresh())
        top.addWidget(self.search_in, 1)
        self.count_lbl = QLabel("")
        self.count_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #94A3B8;")
        top.addWidget(self.count_lbl)
        lay.addLayout(top)

        # Split pane: Left Held Bills List | Right Live Bill Items Preview
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        # LEFT PANE
        left_w = QWidget()
        ll = QVBoxLayout(left_w)
        ll.setContentsMargins(0, 0, 8, 0)
        ll.setSpacing(6)
        lh = QLabel("Held Bills (Click to preview · Double-click or Enter to resume)")
        lh.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #94A3B8;")
        ll.addWidget(lh)

        self.list_w = QListWidget()
        self.list_w.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_w.setSpacing(4)
        self.list_w.setStyleSheet(
            "QListWidget { background: #0E1828; border: 1px solid #24344F; border-radius: 10px; "
            "padding: 6px; color: #F1F5F9; outline: none; }"
            "QListWidget::item { border-radius: 8px; border: 1px solid transparent; }"
            "QListWidget::item:hover { background: #16243A; border-color: #2A3F63; }"
            "QListWidget::item:selected { background: #143225; border: 1px solid #16A34A; }"
        )
        enable_smooth_scroll(self.list_w, duration_ms=125)
        self.list_w.currentRowChanged.connect(self._on_row_selected)
        self.list_w.itemDoubleClicked.connect(lambda _: self._resume())
        ll.addWidget(self.list_w, 1)
        splitter.addWidget(left_w)

        # RIGHT PANE: Full Itemized Preview
        right_w = QFrame()
        right_w.setObjectName("HeldPreviewPane")
        right_w.setStyleSheet(
            "QFrame#HeldPreviewPane { background: #111C2E; border: 1px solid #26354D; border-radius: 10px; }"
        )
        rl = QVBoxLayout(right_w)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.setSpacing(8)

        self.pv_title = QLabel("Select a held bill")
        self.pv_title.setStyleSheet("font-size: 14.5px; font-weight: 700; color: #F8FAFC; background: transparent;")
        rl.addWidget(self.pv_title)

        self.pv_meta = QLabel("")
        self.pv_meta.setWordWrap(True)
        self.pv_meta.setStyleSheet("font-size: 11.8px; color: #94A3B8; background: transparent;")
        rl.addWidget(self.pv_meta)

        self.pv_tbl = make_table(["Item Name", "Qty", "Rate", "Total"], stretch_cols=[0], row_height=34)
        rl.addWidget(self.pv_tbl, 1)

        pv_foot = QHBoxLayout()
        self.pv_disc_lbl = QLabel("")
        self.pv_disc_lbl.setStyleSheet("font-size: 11.5px; color: #FBBF24; font-weight: 600; background: transparent;")
        pv_foot.addWidget(self.pv_disc_lbl)
        pv_foot.addStretch()
        self.pv_total_lbl = QLabel("₹0.00")
        self.pv_total_lbl.setStyleSheet("font-size: 18px; font-weight: 800; color: #4ADE80; background: transparent;")
        pv_foot.addWidget(self.pv_total_lbl)
        rl.addLayout(pv_foot)
        splitter.addWidget(right_w)

        splitter.setSizes([500, 420])
        lay.addWidget(splitter, 1)

        # Bottom Actions
        row = QHBoxLayout()
        row.setSpacing(8)
        self.del_btn = make_btn("Delete Bill (Del)", "DangerBtn", self._delete)
        row.addWidget(self.del_btn)
        row.addStretch()
        row.addWidget(make_btn("Close (Esc)", "", self.reject))
        self.res_btn = make_btn("Resume Selected Bill (Enter)", "PrimaryBtn", self._resume)
        self.res_btn.setDefault(True)
        row.addWidget(self.res_btn)
        lay.addLayout(row)

        QShortcut(QKeySequence(Qt.Key.Key_Return), self, activated=self._resume)
        QShortcut(QKeySequence(Qt.Key.Key_Enter), self, activated=self._resume)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, activated=self._delete)

        self._refresh()

    def _bill_display_title(self, b: dict) -> str:
        cust = str(b.get("customer_name") or "").strip()
        phone = str(b.get("customer_phone") or "").strip()
        note = str(b.get("hold_note") or "").strip()
        if cust and phone:
            base = f"{cust} ({phone})"
        elif cust:
            base = cust
        elif phone:
            base = f"Customer ({phone})"
        else:
            base = "Walk-in"
        if note:
            return f"{base} · {note}"
        return base

    def _bill_items_snippet(self, b: dict) -> str:
        cart = b.get("cart") or []
        names = []
        for it in cart[:3]:
            nm = str(it.get("name") or "").strip()
            q = float(it.get("quantity") or 0)
            u = str(it.get("unit") or "pcs").strip().lower()
            if nm:
                names.append(f"{nm} ({q:g} {u})")
        if len(cart) > 3:
            names.append(f"+{len(cart) - 3} more")
        return ", ".join(names) if names else "No items"

    def _make_held_row_widget(self, b: dict) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        v = QVBoxLayout(w)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        tok = QLabel(str(b.get("hold_token") or "#H"))
        tok.setStyleSheet(
            "background: #17253D; color: #93C5FD; border: 1px solid #2A3F63; "
            "border-radius: 5px; padding: 1px 6px; font-size: 11px; font-weight: 800;"
        )
        top.addWidget(tok)

        if b.get("auto_saved"):
            atag = QLabel("AUTO")
            atag.setStyleSheet(
                "background: #3B2606; color: #FDE68A; border: 1px solid #92400E; "
                "border-radius: 5px; padding: 1px 5px; font-size: 9.5px; font-weight: 800;"
            )
            top.addWidget(atag)

        who = _ElidedLabel(self._bill_display_title(b))
        who.setStyleSheet("font-size: 13px; font-weight: 700; color: #F8FAFC; background: transparent;")
        top.addWidget(who, 1)

        tot = QLabel(fmt_inr(b.get("total", 0)))
        tot.setStyleSheet("font-size: 13.5px; font-weight: 800; color: #4ADE80; background: transparent;")
        top.addWidget(tot)
        v.addLayout(top)

        snip = _ElidedLabel(self._bill_items_snippet(b))
        snip.setStyleSheet("font-size: 11.3px; color: #CBD5E1; background: transparent;")
        v.addWidget(snip)

        pm = str(b.get("pay_method") or "CASH").replace("MIXED", "SPLIT").replace("PAY_LATER", "PAY LATER")
        ago = _format_time_ago(str(b.get("saved_at") or ""), str(b.get("time") or ""))
        n_it = len(b.get("cart") or [])
        meta = QLabel(f"{ago}  ·  {b.get('time', '')}  ·  {n_it} {'item' if n_it == 1 else 'items'}  ·  {pm}")
        meta.setStyleSheet("font-size: 10.5px; color: #64748B; background: transparent;")
        v.addWidget(meta)
        return w

    def _refresh(self):
        q = self.search_in.text().strip().lower() if hasattr(self, "search_in") else ""
        self.list_w.clear()
        self._filtered_indices = []

        for idx, b in enumerate(self.bills):
            if q:
                hay = " ".join([
                    str(b.get("hold_token") or ""),
                    str(b.get("customer_name") or ""),
                    str(b.get("customer_phone") or ""),
                    str(b.get("hold_note") or ""),
                    str(b.get("reason") or ""),
                    " ".join(str(it.get("name") or "") for it in (b.get("cart") or [])),
                ]).lower()
                if q not in hay:
                    continue
            self._filtered_indices.append(idx)
            it = QListWidgetItem()
            it.setData(Qt.ItemDataRole.UserRole, idx)
            it.setSizeHint(QSize(0, 74))
            self.list_w.addItem(it)
            self.list_w.setItemWidget(it, self._make_held_row_widget(b))

        self.count_lbl.setText(f"{len(self._filtered_indices)} of {len(self.bills)} held")
        if self.list_w.count() > 0:
            self.list_w.setCurrentRow(0)
            self._on_row_selected(0)
            self.res_btn.setEnabled(True)
            self.del_btn.setEnabled(True)
        else:
            self._clear_preview()
            self.res_btn.setEnabled(False)
            self.del_btn.setEnabled(False)

    def _clear_preview(self):
        self.pv_title.setText("No held bills match")
        self.pv_meta.setText("")
        self.pv_tbl.setRowCount(0)
        self.pv_disc_lbl.setText("")
        self.pv_total_lbl.setText("₹0.00")

    def _on_row_selected(self, row: int):
        if row < 0 or row >= self.list_w.count():
            self._clear_preview()
            return
        cur = self.list_w.item(row)
        if not cur:
            return
        idx = cur.data(Qt.ItemDataRole.UserRole)
        if idx is None or not (0 <= idx < len(self.bills)):
            return
        b = self.bills[idx]
        tok = str(b.get("hold_token") or "#H")
        self.pv_title.setText(f"{tok}  —  {self._bill_display_title(b)}")
        pm = str(b.get("pay_method") or "CASH").replace("MIXED", "SPLIT").replace("PAY_LATER", "PAY LATER")
        ago = _format_time_ago(str(b.get("saved_at") or ""), str(b.get("time") or ""))
        rsn = str(b.get("reason") or "Manual hold")
        self.pv_meta.setText(f"Held {ago} ({b.get('time', '—')})  ·  Mode: {pm}  ·  {rsn}")

        cart = b.get("cart") or []
        self.pv_tbl.setRowCount(len(cart))
        for r, it in enumerate(cart):
            qty = float(it.get("quantity") or 0)
            unit = str(it.get("unit") or "pcs").strip().lower()
            rate = float(it.get("price") or 0)
            ud = float(it.get("unit_discount") or 0)
            lt = max(0.0, (rate - ud) * qty)
            set_cell(self.pv_tbl, r, 0, str(it.get("name") or "—"), bold=True)
            set_cell(self.pv_tbl, r, 1, f"{qty:g} {unit}", align_right=True)
            set_cell(self.pv_tbl, r, 2, fmt_inr(rate), align_right=True)
            set_cell(self.pv_tbl, r, 3, fmt_inr(lt), align_right=True, bold=True, color="#4ADE80")

        bdisc = float(b.get("bill_disc") or 0)
        self.pv_disc_lbl.setText(f"Bill Disc: −{fmt_inr(bdisc)}" if bdisc > 0 else f"{len(cart)} line item(s)")
        self.pv_total_lbl.setText(fmt_inr(b.get("total", 0)))

    def _resume(self):
        cur = self.list_w.currentItem()
        if not cur:
            return
        idx = cur.data(Qt.ItemDataRole.UserRole)
        if idx is None or not (0 <= idx < len(self.bills)):
            return
        self.selected_bill = self.bills.pop(idx)
        _save_held(self.bills)
        self.accept()

    def _delete(self):
        cur = self.list_w.currentItem()
        if not cur:
            return
        idx = cur.data(Qt.ItemDataRole.UserRole)
        if idx is None or not (0 <= idx < len(self.bills)):
            return
        b = self.bills[idx]
        tok = str(b.get("hold_token") or "#H")
        if not confirm(self, "Delete Held Bill", f"Permanently delete held bill {tok} ({self._bill_display_title(b)})?"):
            return
        self.bills.pop(idx)
        _save_held(self.bills)
        self._refresh()


class PosBillingModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.cart: list[dict] = []
        self.catalog: list[dict] = []
        self.last_order: dict | None = None
        self.last_scanned_id = None
        self.active_store: dict = {}
        self.pay_method_val = "CASH"
        self._pay_btns: dict[str, QPushButton] = {}
        self._seen_scan_ids: set[str] = set()
        self._scan_primed = False
        self._loyalty_milestone_id: int | None = None
        self._loyalty_discount_amt: float = 0.0
        self._is_checking_out: bool = False
        self._active_client_bill_id: str | None = None
        self._discount_tiers: list[dict] = []
        self._applied_coupon_code: str = ""
        self._applied_coupon_disc: float = 0.0
        self._active_shift_info: dict | None = None
        self._vfd_welcome_timer = QTimer(self)
        self._vfd_welcome_timer.setSingleShot(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── Unified Edge-to-Edge Two-Pane POS Layout separated by a single 1px hairline divider ──
        main_panes = QHBoxLayout()
        main_panes.setContentsMargins(0, 0, 0, 0)
        main_panes.setSpacing(0)

        # LEFT PANE (63%): Search Box + Current Bill Table
        left_pane = QFrame()
        left_pane.setObjectName("FlatPane")
        left_pane.setMinimumWidth(520)
        left_col = QVBoxLayout(left_pane)
        left_col.setContentsMargins(14, 12, 14, 12)
        left_col.setSpacing(10)

        scan_row = QHBoxLayout()
        scan_row.setSpacing(6)
        self.scan_input = QLineEdit()
        self.scan_input.setPlaceholderText("Scan barcode / bill QR or search item by name, SKU…  (F2)")
        self.scan_input.setMinimumHeight(40)
        self.scan_input.setStyleSheet(
            "QLineEdit { font-size: 13.5px; font-weight: 500; padding: 6px 14px; "
            "border-radius: 9px; }"
        )
        self.scan_input.returnPressed.connect(self._on_scan_enter)
        self.scan_input.textChanged.connect(self._on_search_changed)
        scan_row.addWidget(self.scan_input, 1)

        self._price_check_mode = False
        self.price_check_btn = QPushButton("F3 Price Check")
        self.price_check_btn.setCheckable(True)
        self.price_check_btn.setFixedHeight(40)
        self.price_check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.price_check_btn.setToolTip("Toggle Price Check Mode (F3) — scan any item to inspect MRP, rate & stock without adding to cart")
        self.price_check_btn.toggled.connect(self._toggle_price_check_mode)
        scan_row.addWidget(self.price_check_btn)

        self.fav_toggle_btn = QPushButton("★ Quick Keys")
        self.fav_toggle_btn.setCheckable(True)
        self.fav_toggle_btn.setChecked(False)
        self.fav_toggle_btn.setFixedHeight(40)
        self.fav_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fav_toggle_btn.setToolTip("Show/Hide Quick-Key Favorites Bar for fast-moving counter items")
        self.fav_toggle_btn.toggled.connect(self._toggle_favorites_bar)
        scan_row.addWidget(self.fav_toggle_btn)
        left_col.addLayout(scan_row)

        # Collapsible Quick-Key Favorites Bar (fast-moving items / loose staples / carry bags)
        self.favorites_bar = QFrame()
        self.favorites_bar.setObjectName("FavoritesBar")
        self.favorites_bar.setStyleSheet(
            "QFrame#FavoritesBar { background: #131E31; border: 1px solid #24344F; border-radius: 8px; }"
        )
        self._fav_lay = QHBoxLayout(self.favorites_bar)
        self._fav_lay.setContentsMargins(8, 6, 8, 6)
        self._fav_lay.setSpacing(6)
        self.favorites_bar.hide()
        left_col.addWidget(self.favorites_bar)

        self._scan_undo_stack: list[tuple[str, float]] = []
        self._mobile_scan_enabled = True

        # Hidden state-holder widgets synced to MainWindow's bottom OS Taskbar Tray (zero double-footer clutter)
        self.focus_mode_btn = QPushButton("● Focus: ON")
        self.focus_mode_btn.setCheckable(True)
        self.focus_mode_btn.setChecked(True)
        self.focus_mode_btn.clicked.connect(lambda: self._set_focus_mode(self.focus_mode_btn.isChecked()))
        self.focus_mode_btn.hide()

        self.store_app_pill = QPushButton("○ App: …")
        self.store_app_pill.clicked.connect(self._open_scanner_dialog)
        self.store_app_pill.hide()

        self.gun_pill = QPushButton("○ Gun: …")
        self.gun_pill.clicked.connect(self._open_scanner_dialog)
        self.gun_pill.hide()

        self._usb_dedicated: list[str] = []
        self._usb_hid: list[str] = []
        self._store_app_status = "Waiting…"
        self._store_app_ok = False
        self._last_remote_scan_ts = 0.0
        self._last_scan_source = "—"
        self._key_times: list[float] = []
        self._pending_scan_src = "Manual"

        # Floating Search Suggestions Overlay (ZERO layout shift — floats right over bill table!)
        self.suggest_list = QListWidget(self)
        self.suggest_list.setObjectName("FloatingSuggest")
        self.suggest_list.setStyleSheet(
            "QListWidget#FloatingSuggest { background: #1E293B; border: 1.5px solid #475569; "
            "border-radius: 10px; padding: 4px; color: #F8FAFC; font-size: 12.5px; }"
            "QListWidget#FloatingSuggest::item { padding: 8px 12px; border-radius: 6px; }"
            "QListWidget#FloatingSuggest::item:hover { background: #273549; }"
            "QListWidget#FloatingSuggest::item:selected { background: #166534; color: #FFFFFF; font-weight: 700; }"
        )
        self.suggest_list.hide()
        self.suggest_list.itemClicked.connect(self._on_suggestion_clicked)
        self.scan_input.installEventFilter(self)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._run_advanced_search)

        # LEFT BODY: SINGLE BILL TABLE (borderless inside flat pane — no double-box clutter)
        left_card = QFrame()
        left_card.setObjectName("FlatPane")
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(0, 4, 0, 0)
        l_lay.setSpacing(8)

        lh = QHBoxLayout()
        self.bill_hdr = QLabel("Current Bill (0 items)")
        self.bill_hdr.setStyleSheet("font-size: 14.5px; font-weight: 700;")
        lh.addWidget(self.bill_hdr)
        lh.addSpacing(8)
        self.shift_pill = QPushButton("Shift: Checking…")
        self.shift_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.shift_pill.setFixedHeight(24)
        self.shift_pill.setToolTip("Current counter cash shift status — click to refresh")
        self.shift_pill.setStyleSheet(
            "QPushButton { background: #17253D; color: #94A3B8; border: 1px solid #2A3F63; "
            "border-radius: 6px; padding: 0 9px; font-size: 10.5px; font-weight: 700; }"
        )
        self.shift_pill.clicked.connect(self._refresh_shift_status)
        lh.addWidget(self.shift_pill)
        lh.addSpacing(8)
        # Compact inline status feedback inside Bill Card header (replaces bulky bottom bar)
        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("font-size: 11.5px; color: #64748B;")
        lh.addWidget(self.status_lbl, 1)
        self.hint_chip = QLabel("")
        self.hint_chip.hide()
        self.last_src_lbl = QLabel("")
        self.last_src_lbl.hide()
        self.clear_bill_btn = make_btn("Clear Bill", "GhostBtn", self._clear_cart, tooltip="Clear all items from current bill (Ctrl+Del)")
        self.clear_bill_btn.setStyleSheet(
            "QPushButton { background: transparent; border: 1px solid transparent; color: #94A3B8; "
            "border-radius: 7px; font-size: 12px; font-weight: 600; padding: 5px 10px; }"
            "QPushButton:hover { background: #33141A; color: #FCA5A5; border-color: #7F1D1D; }"
        )
        lh.addWidget(self.clear_bill_btn)
        l_lay.addLayout(lh)

        # Columns: # | Item Name | MRP | Rate | Qty (−/+) | Disc ₹ | Total | ×
        self.bill_tbl = QTableWidget(0, 8)
        self.bill_tbl.setHorizontalHeaderLabels(
            ["#", "Item Name", "MRP", "Rate", "Qty", "Disc", "Total", ""]
        )
        self.bill_tbl.setFrameShape(QFrame.Shape.NoFrame)
        self.bill_tbl.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bill_tbl.setAlternatingRowColors(False)
        self.bill_tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.bill_tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bill_tbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bill_tbl.setShowGrid(False)
        self.bill_tbl.verticalHeader().setVisible(False)
        hdr = self.bill_tbl.horizontalHeader()
        hdr.setMinimumSectionSize(36)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.bill_tbl.setColumnWidth(0, 34)
        self.bill_tbl.setColumnWidth(2, 68)
        self.bill_tbl.setColumnWidth(3, 74)
        self.bill_tbl.setColumnWidth(4, 146)
        self.bill_tbl.setColumnWidth(5, 80)
        self.bill_tbl.setColumnWidth(6, 90)
        self.bill_tbl.setColumnWidth(7, 48)
        enable_smooth_scroll(self.bill_tbl, duration_ms=120)
        l_lay.addWidget(self.bill_tbl, 1)

        # Clean empty state
        self.empty_box = QFrame()
        eb_lay = QVBoxLayout(self.empty_box)
        eb_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        eb_lay.setSpacing(8)
        self.empty_ico = QLabel()
        self.empty_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
        eb_lay.addWidget(self.empty_ico)
        self.empty_title = QLabel("Ready to Scan")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub = QLabel(
            "Scan a product barcode with your USB scanner or FinovaPOS Store App,\n"
            "or type an item name in the search bar above.\n"
            "Scan items to add them directly to the bill."
        )
        self.empty_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub.setWordWrap(True)
        eb_lay.addWidget(self.empty_title)
        eb_lay.addWidget(self.empty_sub)
        l_lay.addWidget(self.empty_box, 1)
        self.bill_tbl.hide()

        left_col.addWidget(left_card, 1)
        main_panes.addWidget(left_pane, 12)

        # Single crisp 1px vertical divider between Bill Pane and Checkout Pane
        pos_div = QFrame()
        pos_div.setObjectName("HairlineV")
        main_panes.addWidget(pos_div)

        # RIGHT PANE (37%): Cashier Action Buttons + Checkout Panel (subtle slate surface step)
        right_pane = QFrame()
        right_pane.setObjectName("FlatPaneAlt")
        right_pane.setMinimumWidth(440)
        right_col = QVBoxLayout(right_pane)
        right_col.setContentsMargins(14, 12, 14, 12)
        right_col.setSpacing(10)

        top_actions = QHBoxLayout()
        top_actions.setSpacing(6)
        self.hold_btn = make_btn("Hold (F4)", "", self._hold_bill)
        self.hold_btn.setToolTip("Place current bill on hold (F4)")
        self.hold_btn.setFixedHeight(40)
        top_actions.addWidget(self.hold_btn, 1)
        self.held_btn = make_btn("Held (0) · F6", "", self._open_held)
        self.held_btn.setToolTip("View & resume held bills (F6)")
        self.held_btn.setFixedHeight(40)
        top_actions.addWidget(self.held_btn, 1)
        self.drawer_btn = make_btn("Drawer (F8)", "", self._kick_drawer, icon_name="cash")
        self.drawer_btn.setToolTip("Open Cash Drawer (F8)")
        self.drawer_btn.setFixedHeight(40)
        top_actions.addWidget(self.drawer_btn, 1)
        self.sync_btn = make_btn("Sync (F9)", "", self._sync_offline, icon_name="refresh")
        self.sync_btn.setToolTip("Sync offline bills & refresh catalog (F9)")
        self.sync_btn.setFixedHeight(40)
        top_actions.addWidget(self.sync_btn, 1)
        right_col.addLayout(top_actions)

        top_div = QFrame()
        top_div.setObjectName("HairlineH")
        right_col.addWidget(top_div)

        # RIGHT BODY: CHECKOUT & PAYMENT PANEL (borderless flat pane — scoped so child QLineEdit borders NEVER vanish!)
        right_card = QFrame()
        right_card.setObjectName("CheckoutWrap")
        right_card.setStyleSheet("QFrame#CheckoutWrap { background: transparent; border: none; }")
        r_outer = QVBoxLayout(right_card)
        r_outer.setContentsMargins(0, 2, 0, 0)
        r_outer.setSpacing(10)

        ch = QHBoxLayout()
        pay_hdr = QLabel("Checkout")
        pay_hdr.setStyleSheet("font-size: 14.5px; font-weight: 700;")
        ch.addWidget(pay_hdr)
        ch.addStretch()
        self.savings_chip = QLabel("")
        self.savings_chip.hide()
        ch.addWidget(self.savings_chip)
        self.cust_screen_btn = make_btn("Screen", "", self._toggle_customer_display)
        self.cust_screen_btn.setFixedHeight(26)
        self.cust_screen_btn.setToolTip("Open / Focus 2nd-Monitor Customer Display (Live Bill & UPI QR)")
        ch.addWidget(self.cust_screen_btn)
        r_outer.addLayout(ch)

        # Scrollable middle body so Split mode NEVER crushes or overlaps on 768p/900p laptops!
        chk_scroll = QScrollArea()
        chk_scroll.setWidgetResizable(True)
        chk_scroll.setFrameShape(QFrame.Shape.NoFrame)
        chk_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chk_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        chk_body = QWidget()
        chk_body.setObjectName("ChkBody")
        chk_body.setStyleSheet("QWidget#ChkBody { background: transparent; }")
        r_lay = QVBoxLayout(chk_body)
        r_lay.setContentsMargins(0, 0, 2, 0)
        r_lay.setSpacing(9)
        chk_scroll.setWidget(chk_body)
        enable_smooth_scroll(chk_scroll, duration_ms=125)
        r_outer.addWidget(chk_scroll, 1)

        # Bill Summary Box (crisp compact spacing so all 3 cards fit cleanly without scrolling on standard screens)
        self.summary_card = QFrame()
        self.summary_card.setObjectName("SummaryBox")
        self.summary_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        sl = QVBoxLayout(self.summary_card)
        sl.setContentsMargins(12, 10, 12, 10)
        sl.setSpacing(5)

        self.sum_items_val = self._add_summary_row(sl, "Items / Qty")
        self.sum_mrp_val = self._add_summary_row(sl, "MRP Total")
        self.sum_mrp_save_val = self._add_summary_row(sl, "MRP Savings", accent="green")
        self.sum_item_disc_val = self._add_summary_row(sl, "Item Discount", accent="amber")
        self.sum_bill_disc_val = self._add_summary_row(sl, "Bill Discount", accent="amber")
        self.sum_gst_val = self._add_summary_row(sl, "Tax / GST (Incl.)")
        self.sum_bag_val, self._bag_summary_row = self._add_summary_row_widget(sl, "Carry Bag")
        self.sum_ro_val = self._add_summary_row(sl, "Round-Off")
        # Admin-only live profit row (STRICTLY hidden from Cashiers / Staff!)
        self.profit_row_w = QWidget()
        self.profit_row_w.setStyleSheet("background: transparent;")
        pr_lay = QHBoxLayout(self.profit_row_w)
        pr_lay.setContentsMargins(0, 2, 0, 0)
        pr_lay.setSpacing(6)
        pk = QLabel("Est. Profit (Admin)")
        pk.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #4ADE80; background: transparent;")
        self.sum_profit_val = QLabel("₹0.00")
        self.sum_profit_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.sum_profit_val.setStyleSheet("font-size: 12px; font-weight: 800; color: #4ADE80; background: transparent;")
        pr_lay.addWidget(pk)
        pr_lay.addStretch()
        pr_lay.addWidget(self.sum_profit_val)
        sl.addWidget(self.profit_row_w)
        self._show_profit = True
        self.profit_toggle_btn = QPushButton("Hide Profit")
        self.profit_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.profit_toggle_btn.setFixedHeight(22)
        self.profit_toggle_btn.setStyleSheet(
            "QPushButton { background: #0D2E20; color: #4ADE80; border: 1px solid #166534; "
            "border-radius: 6px; font-size: 10px; font-weight: 700; padding: 0 7px; }"
        )
        self.profit_toggle_btn.clicked.connect(self._toggle_profit_visibility)
        ch.addWidget(self.profit_toggle_btn)
        r_lay.addWidget(self.summary_card)
        self._apply_admin_profit_role()

        # Section 2: Customer & Adjustments Card (zero center void — crisp grouped card!)
        cust_card = QFrame()
        cust_card.setObjectName("SummaryBox")
        cust_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        cc_lay = QVBoxLayout(cust_card)
        cc_lay.setContentsMargins(12, 9, 12, 10)
        cc_lay.setSpacing(7)
        cc_hdr = QLabel("CUSTOMER & ADJUSTMENTS")
        cc_hdr.setStyleSheet("font-size: 10px; font-weight: 700; color: #64748B; letter-spacing: 0.8px; background: transparent;")
        cc_lay.addWidget(cc_hdr)

        # Customer info (with registered Pay Later searchable dropdown!)
        self._paylater_customers: list[dict] = []
        self._selected_paylater_cust: dict | None = None
        cust_row = QHBoxLayout()
        cust_row.setSpacing(7)
        self.cust_phone = QLineEdit()
        self.cust_phone.setMinimumHeight(34)
        self.cust_phone.setClearButtonEnabled(True)
        self.cust_phone.setPlaceholderText(f"Mobile ({get_country_dial_code()} · req. for Pay Later)")
        self.cust_phone.textChanged.connect(lambda _t: self._on_customer_field_changed("phone"))
        self.cust_phone.installEventFilter(self)
        self.cust_name = QLineEdit()
        self.cust_name.setMinimumHeight(34)
        self.cust_name.setClearButtonEnabled(True)
        self.cust_name.setPlaceholderText("Customer name (Walk-in)")
        self.cust_name.textChanged.connect(lambda _t: self._on_customer_field_changed("name"))
        self.cust_name.installEventFilter(self)
        cust_row.addWidget(self.cust_phone, 1)
        cust_row.addWidget(self.cust_name, 1)
        cc_lay.addLayout(cust_row)

        # Registered Pay Later Account Status Strip (shown when Pay Later or Split is active)
        self.pl_account_lbl = QLabel("")
        self.pl_account_lbl.setWordWrap(True)
        self.pl_account_lbl.hide()
        cc_lay.addWidget(self.pl_account_lbl)

        # Floating Pay Later Customer Suggestions Dropdown (registered accounts ONLY — no auto-create!)
        self.pl_suggest_list = QListWidget(self)
        self.pl_suggest_list.setObjectName("PayLaterSuggest")
        self.pl_suggest_list.setStyleSheet(
            "QListWidget#PayLaterSuggest { background: #1E293B; border: 1.5px solid #475569; "
            "border-radius: 9px; padding: 4px; color: #F8FAFC; font-size: 12px; }"
            "QListWidget#PayLaterSuggest::item { padding: 7px 10px; border-radius: 6px; }"
            "QListWidget#PayLaterSuggest::item:hover { background: #273549; }"
            "QListWidget#PayLaterSuggest::item:selected { background: #166534; color: #FFFFFF; font-weight: 700; }"
        )
        self.pl_suggest_list.hide()
        self.pl_suggest_list.itemClicked.connect(self._on_paylater_cust_picked)

        # Bill discount + Carry bag (Carry bag shown ONLY for Grocery / Supermarket stores)
        adj_row = QHBoxLayout()
        adj_row.setSpacing(7)
        self.bill_disc = SmartDoubleSpinBox()
        self.bill_disc.setMinimumHeight(34)
        self.bill_disc.setRange(0, 999999)
        self.bill_disc.setDecimals(2)
        self.bill_disc.setPrefix("Bill Disc ₹")
        self.bill_disc.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.bill_disc.valueChanged.connect(self._recalc)
        self.bag_fee = SmartDoubleSpinBox()
        self.bag_fee.setMinimumHeight(34)
        self.bag_fee.setRange(0, 500)
        self.bag_fee.setDecimals(2)
        self.bag_fee.setPrefix("Bag ₹")
        self.bag_fee.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.bag_fee.valueChanged.connect(self._recalc)
        adj_row.addWidget(self.bill_disc, 1)
        adj_row.addWidget(self.bag_fee, 1)
        cc_lay.addLayout(adj_row)

        # Promo Coupon Code Bar (compact single row)
        cpn_row = QHBoxLayout()
        cpn_row.setSpacing(6)
        self.coupon_in = QLineEdit()
        self.coupon_in.setMinimumHeight(32)
        self.coupon_in.setPlaceholderText("Promo / Coupon code (optional)")
        self.coupon_in.returnPressed.connect(self._apply_coupon_code)
        self.coupon_btn = make_btn("Apply", "", self._apply_coupon_code)
        self.coupon_btn.setFixedHeight(32)
        cpn_row.addWidget(self.coupon_in, 1)
        cpn_row.addWidget(self.coupon_btn)
        cc_lay.addLayout(cpn_row)
        self.coupon_status_lbl = QLabel("")
        self.coupon_status_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #4ADE80; background: transparent;")
        self.coupon_status_lbl.hide()
        cc_lay.addWidget(self.coupon_status_lbl)
        self.tier_disc_lbl = QLabel("")
        self.tier_disc_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #FBBF24; background: transparent;")
        self.tier_disc_lbl.hide()
        cc_lay.addWidget(self.tier_disc_lbl)
        r_lay.addWidget(cust_card)

        # Section 3: Payment Mode & Tender Card
        pay_card = QFrame()
        pay_card.setObjectName("SummaryBox")
        pay_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        pc_lay = QVBoxLayout(pay_card)
        pc_lay.setContentsMargins(12, 9, 12, 10)
        pc_lay.setSpacing(8)
        pc_hdr = QLabel("PAYMENT METHOD")
        pc_hdr.setStyleSheet("font-size: 10px; font-weight: 700; color: #64748B; letter-spacing: 0.8px; background: transparent;")
        pc_lay.addWidget(pc_hdr)

        # 1-tap Payment Method Pills (auto-packing 3x2 grid — comfortable 34px buttons!)
        self._pm_grid = QGridLayout()
        self._pm_grid.setHorizontalSpacing(6)
        self._pm_grid.setVerticalSpacing(6)
        self._pm_order = ("CASH", "UPI", "CARD", "CHEQUE", "PAY_LATER", "MIXED")
        for idx, (m, lbl) in enumerate((
            ("CASH", "Cash"),
            ("UPI", "UPI"),
            ("CARD", "Card"),
            ("CHEQUE", "Cheque"),
            ("PAY_LATER", "Pay Later"),
            ("MIXED", "Split"),
        )):
            b = QPushButton(lbl)
            b.setMinimumHeight(34)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setAutoDefault(False)
            b.clicked.connect(lambda checked=False, method=m: self._set_pay_method(method))
            self._pay_btns[m] = b
            self._pm_grid.addWidget(b, idx // 3, idx % 3)
        pc_lay.addLayout(self._pm_grid)

        # Cash tender input (scoped QFrame#InnerPayPane so child SmartDoubleSpinBox keeps its crisp border!)
        self.cash_frame = QFrame()
        self.cash_frame.setObjectName("InnerPayPane")
        self.cash_frame.setStyleSheet("QFrame#InnerPayPane { background: transparent; border: none; }")
        cf = QVBoxLayout(self.cash_frame)
        cf.setContentsMargins(0, 2, 0, 0)
        cf.setSpacing(4)
        cr = QHBoxLayout()
        cr.setSpacing(10)
        self.cash_recv = SmartDoubleSpinBox()
        self.cash_recv.setMinimumHeight(36)
        self.cash_recv.setRange(0, 9999999)
        self.cash_recv.setDecimals(2)
        self.cash_recv.setPrefix("Cash ₹")
        self.cash_recv.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.cash_recv.setKeyboardTracking(True)
        self.cash_recv.valueChanged.connect(self._recalc)
        cr.addWidget(self.cash_recv, 1)
        self.change_lbl = QLabel("Return: ₹0.00")
        self.change_lbl.setStyleSheet("font-size: 13px; font-weight: 800; background: transparent; border: none;")
        cr.addWidget(self.change_lbl)
        cf.addLayout(cr)
        # Fast Cash Quick-Tender Chips (1-click exact or common Indian currency notes)
        qt_row = QHBoxLayout()
        qt_row.setSpacing(5)
        for lbl, mode, val in (
            ("Exact", "exact", 0),
            ("+₹50", "add", 50),
            ("+₹100", "add", 100),
            ("+₹200", "add", 200),
            ("+₹500", "add", 500),
        ):
            qb = QPushButton(lbl)
            qb.setAutoDefault(False)
            qb.setCursor(Qt.CursorShape.PointingHandCursor)
            qb.setFixedHeight(26)
            qb.setStyleSheet(
                "QPushButton { background: #17253D; color: #CBD5E1; border: 1px solid #2A3F63; "
                "border-radius: 6px; font-size: 11px; font-weight: 700; padding: 0 6px; }"
                "QPushButton:hover { background: #213A63; color: #FFFFFF; border-color: #4ADE80; }"
            )
            qb.clicked.connect(lambda _c=False, m=mode, v=val: self._quick_tender(m, v))
            qt_row.addWidget(qb, 1)
        cf.addLayout(qt_row)
        pc_lay.addWidget(self.cash_frame)

        # Split payment box (scoped QFrame#InnerPayPane so all 5 split spinboxes keep crisp borders!)
        self.split_frame = QFrame()
        self.split_frame.setObjectName("InnerPayPane")
        self.split_frame.setStyleSheet("QFrame#InnerPayPane { background: transparent; border: none; }")
        sf = QVBoxLayout(self.split_frame)
        sf.setContentsMargins(0, 2, 0, 0)
        sf.setSpacing(6)
        sg = QGridLayout()
        sg.setHorizontalSpacing(6)
        sg.setVerticalSpacing(6)
        self.sp_cash = SmartDoubleSpinBox(); self.sp_cash.setFixedHeight(34); self.sp_cash.setRange(0, 9999999); self.sp_cash.setDecimals(2); self.sp_cash.setPrefix("Cash ₹")
        self.sp_upi = SmartDoubleSpinBox(); self.sp_upi.setFixedHeight(34); self.sp_upi.setRange(0, 9999999); self.sp_upi.setDecimals(2); self.sp_upi.setPrefix("UPI ₹")
        self.sp_card = SmartDoubleSpinBox(); self.sp_card.setFixedHeight(34); self.sp_card.setRange(0, 9999999); self.sp_card.setDecimals(2); self.sp_card.setPrefix("Card ₹")
        self.sp_cheque = SmartDoubleSpinBox(); self.sp_cheque.setFixedHeight(34); self.sp_cheque.setRange(0, 9999999); self.sp_cheque.setDecimals(2); self.sp_cheque.setPrefix("Cheque ₹")
        self.sp_paylater = SmartDoubleSpinBox(); self.sp_paylater.setFixedHeight(34); self.sp_paylater.setRange(0, 9999999); self.sp_paylater.setDecimals(2); self.sp_paylater.setPrefix(f"Pay Later {get_currency_symbol()}")
        self.sp_paylater.setStyleSheet(
            "QDoubleSpinBox { background: #0C1A15; border: 1.5px solid #166534; border-radius: 8px; "
            "padding: 5px 10px; color: #F8FAFC; font-weight: 600; }"
            "QDoubleSpinBox:focus { border: 1.5px solid #4ADE80; }"
        )
        # Greyed-out locked placeholder shown in Split mode until a registered customer's phone/name is entered above
        self.sp_paylater_locked_btn = QPushButton("Pay Later locked — Phone number required above")
        self.sp_paylater_locked_btn.setFixedHeight(34)
        self.sp_paylater_locked_btn.setAutoDefault(False)
        self.sp_paylater_locked_btn.setDefault(False)
        self.sp_paylater_locked_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sp_paylater_locked_btn.setToolTip("Enter a registered customer's mobile or name above to auto-unlock Pay Later split")
        self.sp_paylater_locked_btn.setStyleSheet(
            "QPushButton { background-color: #111927; color: #64748B; border: 1px dashed #334155; "
            "border-radius: 8px; font-size: 11.5px; font-weight: 600; text-align: center; padding: 0 10px; }"
            "QPushButton:hover { background-color: #162033; color: #94A3B8; border-color: #475569; }"
        )
        self.sp_paylater_locked_btn.clicked.connect(lambda: (self.cust_phone.setFocus(), self.cust_phone.selectAll()))
        self.sp_paylater_stack = QStackedWidget()
        self.sp_paylater_stack.setFixedHeight(34)
        self.sp_paylater_stack.addWidget(self.sp_paylater_locked_btn)  # index 0: locked grey placeholder
        self.sp_paylater_stack.addWidget(self.sp_paylater)             # index 1: unlocked editable input
        for w in (self.sp_cash, self.sp_upi, self.sp_card, self.sp_cheque, self.sp_paylater):
            w.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            w.valueChanged.connect(self._on_split_changed)
        sg.addWidget(self.sp_cash, 0, 0)
        sg.addWidget(self.sp_upi, 0, 1)
        sg.addWidget(self.sp_card, 1, 0)
        sg.addWidget(self.sp_cheque, 1, 1)
        sg.addWidget(self.sp_paylater_stack, 2, 0, 1, 2)
        sf.addLayout(sg)
        self.sp_phone_warn = QLabel("Enter a 10-digit customer mobile number for Pay Later split")
        self.sp_phone_warn.setWordWrap(True)
        self.sp_phone_warn.setStyleSheet(
            "background: #450A0A; color: #FCA5A5; border: 1px solid #DC2626; "
            "border-radius: 6px; padding: 4px 8px; font-size: 11px; font-weight: 700;"
        )
        self.sp_phone_warn.hide()
        sf.addWidget(self.sp_phone_warn)
        sp_foot = QHBoxLayout()
        self.split_status_lbl = QLabel("Remaining: ₹0.00")
        self.split_status_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #64748B; background: transparent; border: none;")
        sp_foot.addWidget(self.split_status_lbl)
        sp_foot.addStretch()
        self.sp_qr_btn = make_btn("Show UPI QR", "PrimaryBtn", self._preview_upi_qr, icon_name="barcode")
        self.sp_qr_btn.setAutoDefault(False)
        self.sp_qr_btn.setFixedHeight(28)
        self.sp_qr_btn.setEnabled(False)
        self.sp_qr_btn.setToolTip("Enter a UPI ₹ amount above to display dynamic UPI QR for the customer")
        sp_foot.addWidget(self.sp_qr_btn)
        sf.addLayout(sp_foot)
        self.split_frame.hide()
        pc_lay.addWidget(self.split_frame)

        # UPI / Card reference row + instant Show QR button for UPI
        self.ref_frame = QFrame()
        self.ref_frame.setObjectName("InnerPayPane")
        self.ref_frame.setStyleSheet("QFrame#InnerPayPane { background: transparent; border: none; }")
        rf = QHBoxLayout(self.ref_frame)
        rf.setContentsMargins(0, 2, 0, 0)
        rf.setSpacing(6)
        self.ref_in = QLineEdit()
        self.ref_in.setMinimumHeight(38)
        self.ref_in.setPlaceholderText("UPI / Card reference (optional)")
        self.ref_in.returnPressed.connect(self._checkout)
        rf.addWidget(self.ref_in, 1)
        self.show_qr_btn = make_btn("Show QR", "PrimaryBtn", self._preview_upi_qr, icon_name="barcode")
        self.show_qr_btn.setAutoDefault(False)
        self.show_qr_btn.setMinimumHeight(38)
        rf.addWidget(self.show_qr_btn)
        self.ref_frame.hide()
        pc_lay.addWidget(self.ref_frame)
        r_lay.addWidget(pay_card)

        # Loyalty / Free Gift Banner + Apply Checkbox
        self.reward_lbl = QLabel("")
        self.reward_lbl.setWordWrap(True)
        self.reward_lbl.hide()
        r_lay.addWidget(self.reward_lbl)
        self.apply_loyalty_cb = QCheckBox("Apply Loyalty Reward")
        self.apply_loyalty_cb.toggled.connect(lambda _: self._recalc())
        self.apply_loyalty_cb.hide()
        r_lay.addWidget(self.apply_loyalty_cb)

        r_lay.addStretch(1)

        # Pinned Bottom Footer inside Checkout Card: Grand Total + Toggles + Charge (F10)
        tot_card = QFrame()
        tot_card.setStyleSheet("QFrame { background: #172B4D; border-radius: 11px; }")
        tl = QHBoxLayout(tot_card)
        tl.setContentsMargins(14, 11, 14, 11)
        lt_col = QVBoxLayout()
        lt_col.setSpacing(2)
        self.sub_lbl = QLabel("Subtotal: ₹0.00")
        self.sub_lbl.setStyleSheet("color: #CBD5E1; font-size: 11px; background: transparent;")
        self.disc_lbl = QLabel("Total Discount: −₹0.00")
        self.disc_lbl.setStyleSheet("color: #CBD5E1; font-size: 11px; background: transparent;")
        lt_col.addWidget(self.sub_lbl)
        lt_col.addWidget(self.disc_lbl)
        tl.addLayout(lt_col)
        tl.addStretch()
        self.grand_lbl = QLabel("₹0.00")
        self.grand_lbl.setStyleSheet("color: #FFFFFF; font-size: 28px; font-weight: 800; background: transparent;")
        tl.addWidget(self.grand_lbl)
        r_outer.addWidget(tot_card)

        # Unified Compact Toggles Bar: Round-Off (Cash) + Auto-Print + Reprint Last
        opt_r = QHBoxLayout()
        opt_r.setSpacing(10)
        self.round_off_cb = QCheckBox("Round-Off (Cash)")
        self.round_off_cb.setChecked(bool(load_config().get("round_off_enabled", True)))
        self.round_off_cb.setStyleSheet("font-size: 11.5px; font-weight: 600;")
        self.round_off_cb.toggled.connect(self._on_pos_round_off_toggled)
        self._ro_user_override = False
        opt_r.addWidget(self.round_off_cb)
        self.ro_badge_lbl = QLabel("")
        self.ro_badge_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #94A3B8;")
        opt_r.addWidget(self.ro_badge_lbl)
        self.auto_print_cb = QCheckBox("Auto-print")
        self.auto_print_cb.setChecked(bool(load_config().get("auto_print", True)))
        self.auto_print_cb.setStyleSheet("font-size: 11.5px; font-weight: 600;")
        opt_r.addWidget(self.auto_print_cb)
        opt_r.addStretch()
        self.reprint_btn = make_btn("Reprint Last", "GhostBtn", self._reprint_last)
        self.reprint_btn.setEnabled(False)
        opt_r.addWidget(self.reprint_btn)
        r_outer.addLayout(opt_r)

        self.charge_btn = make_btn("Charge ₹0.00  (F10)", "SuccessBtn", self._checkout)
        self.charge_btn.setMinimumHeight(46)
        self.charge_btn.setStyleSheet(
            "QPushButton { background-color: #16A34A; color: #FFFFFF; border: 1px solid #15803D; "
            "border-radius: 10px; font-weight: 800; font-size: 14.5px; }"
            "QPushButton:hover { background-color: #15803D; }"
            "QPushButton:disabled { background-color: #273549; border-color: #334155; color: #94A3B8; }"
        )
        r_outer.addWidget(self.charge_btn)

        right_col.addWidget(right_card, 1)
        main_panes.addWidget(right_pane, 7)
        root.addLayout(main_panes, 1)

        self._apply_pos_theme()
        self._set_pay_method("CASH")

        # Keyboard shortcuts
        QShortcut(QKeySequence("F2"), self, activated=lambda: (self.scan_input.setFocus(), self.scan_input.selectAll()))
        QShortcut(QKeySequence("F3"), self, activated=lambda: self.price_check_btn.toggle())
        QShortcut(QKeySequence("F4"), self, activated=self._hold_bill)
        QShortcut(QKeySequence("F6"), self, activated=self._open_held)
        QShortcut(QKeySequence("F7"), self, activated=self._open_quick_return)
        QShortcut(QKeySequence("F8"), self, activated=self._kick_drawer)
        QShortcut(QKeySequence("F9"), self, activated=self._sync_offline)
        QShortcut(QKeySequence("F10"), self, activated=self._checkout)
        QShortcut(QKeySequence("Ctrl+Z"), self, activated=self._undo_last_scan)
        QShortcut(QKeySequence("Alt+1"), self, activated=lambda: self._set_pay_method("CASH"))
        QShortcut(QKeySequence("Alt+2"), self, activated=lambda: self._set_pay_method("UPI"))
        QShortcut(QKeySequence("Alt+3"), self, activated=lambda: self._set_pay_method("CARD"))
        QShortcut(QKeySequence("Alt+4"), self, activated=lambda: self._set_pay_method("PAY_LATER"))
        QShortcut(QKeySequence("Alt+5"), self, activated=lambda: self._set_pay_method("SPLIT"))
        QShortcut(QKeySequence("Alt+6"), self, activated=lambda: self._set_pay_method("CHEQUE"))
        QShortcut(QKeySequence("Ctrl+Delete"), self, activated=self._clear_cart)
        QShortcut(QKeySequence("Escape"), self, activated=lambda: (self.suggest_list.hide(), self.pl_suggest_list.hide()))

        self._scan_timer = QTimer(self)
        self._scan_timer.timeout.connect(self._poll_remote_scans)
        self._ws_scan: QWebSocket | None = None
        self._ws_connected = False
        self._ws_connecting = False
        self._ws_backoff_ms = 3000
        self._ws_ping_timer = QTimer(self)
        self._ws_ping_timer.timeout.connect(self._ws_send_ping)
        self._ws_reconnect_timer = QTimer(self)
        self._ws_reconnect_timer.setSingleShot(True)
        self._ws_reconnect_timer.timeout.connect(self._connect_scan_ws)
        self._dev_timer = QTimer(self)
        self._dev_timer.timeout.connect(self._refresh_scanner_devices)
        self._focus_timer = QTimer(self)
        self._focus_timer.timeout.connect(self._ensure_scanner_focus)
        self._reward_timer = QTimer(self)
        self._reward_timer.setSingleShot(True)
        self._reward_timer.timeout.connect(self._check_loyalty_and_gifts)
        self._display_sync_timer = QTimer(self)
        self._display_sync_timer.setSingleShot(True)
        self._display_sync_timer.timeout.connect(self._broadcast_display_sync)
        self._draft_save_timer = QTimer(self)
        self._draft_save_timer.setSingleShot(True)
        self._draft_save_timer.timeout.connect(self._flush_active_draft)
        self._by_barcode: dict[str, dict] = {}
        self._by_sku: dict[str, dict] = {}
        self._by_extra_gtin: dict[str, dict] = {}
        self._by_plu: dict[str, dict] = {}
        self._scanner_probe_busy = False
        self._scan_poll_busy = False
        self._last_disp_sig = None
        self.cust_phone.textChanged.connect(lambda _: self._reward_timer.start(450))
        self.scan_input.textChanged.connect(self._track_keystroke_speed)
        for inp in (self.cust_name, self.cust_phone, self.ref_in):
            inp.textChanged.connect(lambda _: self._persist_active_draft())
        for sp in (self.bill_disc, self.bag_fee, self.cash_recv, self.sp_cash, self.sp_upi, self.sp_card, self.sp_cheque, self.sp_paylater):
            sp.valueChanged.connect(lambda _: self._persist_active_draft())
        self.round_off_cb.toggled.connect(lambda _: self._persist_active_draft())
        self._refresh_scanner_devices()
        self._update_scanner_pills()
        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)
        self._ui_ready = True
        self._recover_pending_draft()

    def _apply_feature_flags(self, store_data: dict | None = None):
        feats = resolve_features(store_data or self.active_store)
        pl_on = bool(feats.get("pay_later_credit", True))
        cq_on = bool(feats.get("pos_cheque", True))
        loy_on = bool(feats.get("loyalty_offers", True))
        req_phone = bool(feats.get("require_customer_phone", False))
        req_name = bool(feats.get("require_customer_name", False))
        self._features = feats

        # Carry Bag is shown ONLY for Grocery / Supermarket store profiles
        prof = str((store_data or self.active_store or {}).get("business_profile") or load_config().get("business_profile") or "GENERAL_GROCERY").upper()
        show_bag = prof in ("GENERAL_GROCERY", "SUPERMARKET")
        if hasattr(self, "bag_fee"):
            self.bag_fee.setVisible(show_bag)
            if not show_bag and self.bag_fee.value() > 0:
                self.bag_fee.setValue(0)
        if hasattr(self, "_bag_summary_row"):
            self._bag_summary_row.setVisible(show_bag)

        if hasattr(self, "cust_phone"):
            self.cust_phone.setPlaceholderText(
                "Mobile (Required · 10 digits)" if req_phone else "Mobile (req. for Pay Later)"
            )
        if hasattr(self, "cust_name"):
            self.cust_name.setPlaceholderText(
                "Customer name (Required)" if req_name else "Customer name (Walk-in)"
            )
        self._update_phone_validation()

        if "PAY_LATER" in self._pay_btns:
            self._pay_btns["PAY_LATER"].setVisible(pl_on)
        if "CHEQUE" in self._pay_btns:
            self._pay_btns["CHEQUE"].setVisible(cq_on)
        # Re-pack visible payment buttons cleanly with zero empty slots (e.g. 5 buttons -> 3 + 2 balanced)
        if hasattr(self, "_pm_grid") and hasattr(self, "_pm_order"):
            for m in self._pm_order:
                if m in self._pay_btns:
                    self._pm_grid.removeWidget(self._pay_btns[m])
            vis_btns = [self._pay_btns[m] for m in self._pm_order if m in self._pay_btns and self._pay_btns[m].isVisibleTo(self) or (m in self._pay_btns and not self._pay_btns[m].isHidden())]
            for i in range(6):
                self._pm_grid.setColumnStretch(i, 1)
            if len(vis_btns) == 6:
                for idx, btn in enumerate(vis_btns):
                    self._pm_grid.addWidget(btn, idx // 3, (idx % 3) * 2, 1, 2)
            elif len(vis_btns) == 5:
                for idx in range(3):
                    self._pm_grid.addWidget(vis_btns[idx], 0, idx * 2, 1, 2)
                self._pm_grid.addWidget(vis_btns[3], 1, 0, 1, 3)
                self._pm_grid.addWidget(vis_btns[4], 1, 3, 1, 3)
            elif len(vis_btns) == 4:
                for idx, btn in enumerate(vis_btns):
                    self._pm_grid.addWidget(btn, idx // 2, (idx % 2) * 3, 1, 3)
            else:
                for idx, btn in enumerate(vis_btns):
                    self._pm_grid.addWidget(btn, 0, idx * 2, 1, 2)
        if hasattr(self, "sp_paylater"):
            self.sp_paylater.setVisible(pl_on)
            if not pl_on and self.sp_paylater.value() > 0:
                self.sp_paylater.setValue(0)
        if hasattr(self, "sp_cheque"):
            self.sp_cheque.setVisible(cq_on)
            if not cq_on and self.sp_cheque.value() > 0:
                self.sp_cheque.setValue(0)
        if not loy_on:
            self._loyalty_milestone_id = None
            self._loyalty_discount_amt = 0.0
            self.reward_lbl.hide()
            self.apply_loyalty_cb.setChecked(False)
            self.apply_loyalty_cb.hide()
        # Bounce cleanly to CASH if currently selected payment mode got turned off
        if (self.pay_method_val == "PAY_LATER" and not pl_on) or (self.pay_method_val == "CHEQUE" and not cq_on):
            self._set_pay_method("CASH")

        # Sync regional country dial code & currency symbol live when Settings change
        if hasattr(self, "cust_phone"):
            self.cust_phone.setPlaceholderText(f"Mobile ({get_country_dial_code()} · req. for Pay Later)")
        sym = get_currency_symbol()
        if hasattr(self, "sp_cash"):
            self.sp_cash.setPrefix(f"Cash {sym}")
            self.sp_upi.setPrefix(f"UPI {sym}")
            self.sp_card.setPrefix(f"Card {sym}")
            self.sp_cheque.setPrefix(f"Cheque {sym}")
            self.sp_paylater.setPrefix(f"Pay Later {sym}")
        if hasattr(self, "cash_recv"):
            self.cash_recv.setPrefix(f"Cash {sym}")
        if hasattr(self, "bill_disc"):
            self.bill_disc.setPrefix(f"Bill Disc {sym}")
        if hasattr(self, "bag_fee"):
            self.bag_fee.setPrefix(f"Bag {sym}")

        # Update contextual ref placeholder when vertical needs serial/warranty or Rx notes
        if hasattr(self, "ref_in") and self.pay_method_val in ("UPI", "CARD"):
            if feats.get("serial_warranty"):
                self.ref_in.setPlaceholderText("UPI/Card ref or Serial/IMEI & warranty note")
            elif feats.get("pharmacy_rx"):
                self.ref_in.setPlaceholderText("UPI/Card ref or Doctor / Rx note (optional)")
            else:
                self.ref_in.setPlaceholderText("UPI / Card reference (optional)")

    def _schedule_display_sync(self, delay_ms: int = 220):
        if hasattr(self, "_display_sync_timer"):
            self._display_sync_timer.start(delay_ms)

    def _broadcast_display_sync(self, force_idle: bool = False):
        cfg = load_config()
        qr_cfg = get_qr_display_config(self.active_store, cfg=cfg)
        store_name = str(
            (self.active_store or {}).get("pos_display_name")
            or (self.active_store or {}).get("name")
            or cfg.get("receipt_header")
            or "My Retail Store"
        ).strip()
        upi_id = str((self.active_store or {}).get("upi_id") or cfg.get("upi_id") or "").strip()
        counter_name = str(cfg.get("terminal_name") or "Counter 1").strip()

        active = (not force_idle) and bool(self.cart)
        grand = round(self._total(), 2) if active else 0.0
        method = str(self.pay_method_val or "CASH").upper()
        if method == "MIXED" and active:
            qr_amt = round(float(self.sp_upi.value()), 2)
        elif method == "UPI" and active:
            qr_amt = grand
        else:
            qr_amt = 0.0

        mrp_tot = round(self._mrp_total(), 2) if active else 0.0
        savings = max(0.0, round(mrp_tot - grand, 2)) if active else 0.0
        disp_items = [
            {
                "id": c.get("id"),
                "name": str(c.get("name") or "Item"),
                "quantity": float(c.get("quantity") or 1),
                "price": max(0.0, float(c.get("price") or 0) - float(c.get("unit_discount") or 0)),
                "mrp": float(c.get("mrp") or c.get("price") or 0),
            }
            for c in self.cart[:30]
        ] if active else []

        if active and hasattr(self, "_vfd_welcome_timer") and self._vfd_welcome_timer.isActive():
            self._vfd_welcome_timer.stop()

        # 1) Update local 2nd-screen Customer Display Window immediately if open
        win = get_customer_display_window(create=False)
        if win is not None:
            win.update_state(
                status="ACTIVE" if active else "STANDBY",
                store_name=store_name,
                upi_id=upi_id,
                counter_name=counter_name,
                items=disp_items,
                total_amount=grand,
                qr_amount=qr_amt,
                savings=savings,
                payment_method=method if active else "",
            )

        # 1b) Update Hardware VFD 2x20 Customer Pole Display (non-blocking, deduped)
        if bool(cfg.get("pole_display_enabled", False)) and cfg.get("pole_display_port"):
            top_item = disp_items[0] if disp_items else None
            pole_sig = (
                active,
                round(grand, 2),
                str(top_item.get("name") if top_item else ""),
                round(float(top_item.get("price") or 0) * float(top_item.get("quantity") or 1), 2) if top_item else 0.0,
            )
            if pole_sig != getattr(self, "_last_pole_sig", None):
                self._last_pole_sig = pole_sig
                if active and top_item:
                    run_async(
                        push_pole_display_state,
                        on_success=lambda _: None,
                        on_error=lambda _: None,
                        mode="item",
                        store_name=store_name,
                        item_name=str(top_item.get("name") or "Item"),
                        item_price=float(top_item.get("price") or 0) * float(top_item.get("quantity") or 1),
                        total_amount=grand,
                    )
                else:
                    run_async(
                        push_pole_display_state,
                        on_success=lambda _: None,
                        on_error=lambda _: None,
                        mode="welcome",
                        store_name=store_name,
                    )

        # 2) Push live state to backend / Store App (deduped so zero spam)
        if not qr_cfg.get("qr_push_store_app", True):
            return
        sid = cfg.get("active_store_id")
        if not sid:
            return
        sig = (active, grand, qr_amt, method, counter_name, len(disp_items), round(self._subtotal(), 2), upi_id)
        if sig == self._last_disp_sig and not force_idle:
            return
        self._last_disp_sig = sig

        payload = {
            "store_id": sid,
            "counter_name": counter_name,
            "status": "ACTIVE" if active else "IDLE",
            "total_amount": grand,
            "qr_amount": qr_amt,
            "upi_amount": qr_amt,
            "cart_subtotal": round(self._subtotal(), 2) if active else 0.0,
            "applied_discount": round(self._item_disc_total() + float(self.bill_disc.value()) + self._active_loyalty_disc(), 2) if active else 0.0,
            "total_mrp": mrp_tot,
            "items_count": len(disp_items),
            "items": disp_items,
            "payment_method": method if active else "",
            "note": "Split UPI Payment" if method == "MIXED" and qr_amt > 0 else "POS Bill",
        }
        run_async(
            api.post,
            on_success=lambda _: None,
            on_error=lambda _: None,
            path="/orders/pos_display_sync/",
            json_body=payload,
        )

    def _toggle_customer_display(self):
        cfg = load_config()
        st = self.active_store or {}
        s_name = str(st.get("pos_display_name") or st.get("name") or cfg.get("receipt_header") or "My Retail Store")
        upi_id = str(st.get("upi_id") or cfg.get("upi_id") or "")
        c_name = str(cfg.get("terminal_name") or "Counter 1")
        open_customer_display_window(store_name=s_name, upi_id=upi_id, counter_name=c_name)
        self._broadcast_display_sync(force_idle=False)

    def _notify_customer_payment_complete(
        self,
        paid_amount: float,
        change_due: float = 0.0,
        payment_method: str = "CASH",
        invoice_number: str = "",
        store_name: str = "",
    ):
        cfg = load_config()
        s_name = store_name or str((self.active_store or {}).get("pos_display_name") or (self.active_store or {}).get("name") or cfg.get("receipt_header") or "Our Store")
        win = get_customer_display_window(create=False)
        if win is not None:
            win.show_payment_complete(
                paid_amount=paid_amount,
                change_due=change_due,
                payment_method=payment_method,
                invoice_number=invoice_number,
                store_name=s_name,
                auto_reset_ms=6000,
            )
        if bool(cfg.get("pole_display_enabled", False)) and cfg.get("pole_display_port"):
            self._last_pole_sig = None
            if self._vfd_welcome_timer.isActive():
                self._vfd_welcome_timer.stop()
            try:
                self._vfd_welcome_timer.timeout.disconnect()
            except Exception:
                pass
            run_async(
                push_pole_display_state,
                on_success=lambda _: None,
                on_error=lambda _: None,
                mode="paid",
                store_name=s_name,
                paid_amount=paid_amount,
                change_due=change_due,
            )
            self._vfd_welcome_timer.timeout.connect(
                lambda sn=s_name: (
                    run_async(push_pole_display_state, on_success=lambda _: None, on_error=lambda _: None, mode="welcome", store_name=sn)
                    if not self.cart
                    else None
                )
            )
            self._vfd_welcome_timer.start(6000)

    def _add_summary_row_widget(self, parent_layout: QVBoxLayout, label: str, accent: str = "") -> tuple[QLabel, QWidget]:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        k = QLabel(label)
        k.setMinimumHeight(18)
        k.setProperty("sum_role", "key")
        v = QLabel("—")
        v.setMinimumHeight(18)
        v.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        v.setProperty("sum_role", "val")
        v.setProperty("sum_accent", accent)
        row.addWidget(k)
        row.addStretch()
        row.addWidget(v)
        parent_layout.addWidget(w)
        return v, w

    def _add_summary_row(self, parent_layout: QVBoxLayout, label: str, accent: str = "") -> QLabel:
        v, _w = self._add_summary_row_widget(parent_layout, label, accent=accent)
        return v

    def _is_dark(self) -> bool:
        return (load_config().get("theme") or "dark") == "dark"

    def _apply_pos_theme(self):
        dark = self._is_dark()
        self._update_scanner_pills()
        if dark:
            self.hint_chip.setStyleSheet(
                "font-size: 10.5px; font-weight: 600; color: #94A3B8; background: #17253D; "
                "border: 1px solid #24344F; border-radius: 5px; padding: 2px 7px;"
            )
            self.suggest_list.setStyleSheet(
                "QListWidget { background: #1E293B; color: #F8FAFC; border: 1.5px solid #475569; border-radius: 9px; padding: 4px; }"
                "QListWidget::item { padding: 7px 10px; border-radius: 6px; font-size: 12.5px; }"
                "QListWidget::item:selected { background: #166534; color: #FFFFFF; font-weight: 700; }"
            )
            self.summary_card.setStyleSheet(
                "QFrame#SummaryBox { background: #162033; border: 1px solid #334155; border-radius: 10px; }"
            )
            self.savings_chip.setStyleSheet(
                "background: #0D2E20; color: #4ADE80; border: 1px solid #16A34A; "
                "border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 700;"
            )
            self.reward_lbl.setStyleSheet(
                "background: #0D2E20; color: #4ADE80; border: 1px solid #16A34A; "
                "border-radius: 7px; padding: 6px 10px; font-size: 11.5px; font-weight: 600;"
            )
            self.change_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #4ADE80;")
            self.empty_ico.setPixmap(svg_pixmap("barcode", "#64748B", 48))
            self.empty_title.setStyleSheet("font-size: 18px; font-weight: 700; color: #E2E8F0; background: transparent;")
            self.empty_sub.setStyleSheet("font-size: 12.5px; color: #94A3B8; background: transparent;")
            self.bill_tbl.setStyleSheet(
                "QTableWidget { background: transparent; border: none; border-radius: 0px; }"
                "QTableWidget::item { padding: 0px 6px; border-bottom: 1px solid #1E293B; }"
                "QHeaderView::section { background: #162236; color: #E2E8F0; font-size: 11.5px; font-weight: 600; "
                "border: none; border-bottom: 1.5px solid #334155; padding: 8px 8px; }"
            )
        else:
            self.hint_chip.setStyleSheet(
                "font-size: 10.5px; font-weight: 600; color: #64748B; background: #F1F5F9; "
                "border: 1px solid #E2E8F0; border-radius: 5px; padding: 2px 7px;"
            )
            self.suggest_list.setStyleSheet(
                "QListWidget { background: #FFFFFF; color: #172B4D; border: 1px solid #172B4D; border-radius: 9px; padding: 4px; }"
                "QListWidget::item { padding: 7px 10px; border-radius: 6px; font-size: 12.5px; }"
                "QListWidget::item:selected { background: #EBF1F8; color: #172B4D; font-weight: 700; }"
            )
            self.summary_card.setStyleSheet(
                "QFrame#SummaryBox { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 10px; }"
            )
            self.savings_chip.setStyleSheet(
                "background: #ECFDF5; color: #15803D; border: 1px solid #86EFAC; "
                "border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 700;"
            )
            self.reward_lbl.setStyleSheet(
                "background: #ECFDF5; color: #15803D; border: 1px solid #86EFAC; "
                "border-radius: 7px; padding: 6px 10px; font-size: 11.5px; font-weight: 600;"
            )
            self.change_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #15803D;")
            self.empty_ico.setPixmap(svg_pixmap("barcode", "#94A3B8", 48))
            self.empty_title.setStyleSheet("font-size: 18px; font-weight: 700; color: #475569; background: transparent;")
            self.empty_sub.setStyleSheet("font-size: 12.5px; color: #64748B; background: transparent;")
            self.bill_tbl.setStyleSheet(
                "QTableWidget { background: transparent; border: none; border-radius: 0px; }"
                "QTableWidget::item { padding: 0px 6px; border-bottom: 1px solid #E2E8F0; }"
                "QHeaderView::section { background: #F1F5F9; color: #475569; font-size: 11.5px; font-weight: 600; "
                "border: none; border-bottom: 1.5px solid #E2E8F0; padding: 8px 8px; }"
            )

        # Style summary row labels dynamically
        for lbl in self.summary_card.findChildren(QLabel):
            role = lbl.property("sum_role")
            if role == "key":
                lbl.setStyleSheet(f"font-size: 12px; color: {'#94A3B8' if dark else '#64748B'}; background: transparent;")
            elif role == "val":
                acc = lbl.property("sum_accent") or ""
                if acc == "green":
                    col = "#4ADE80" if dark else "#15803D"
                elif acc == "amber":
                    col = "#FBBF24" if dark else "#D97706"
                else:
                    col = "#F1F5F9" if dark else "#172B4D"
                lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 700; color: {col}; background: transparent;")

    def on_theme_changed(self):
        self._apply_pos_theme()
        self._set_pay_method(self.pay_method_val)
        self._render_cart()

    def _set_pay_method(self, method: str):
        self.pay_method_val = method
        dark = self._is_dark()
        for m, b in self._pay_btns.items():
            if m == method:
                b.setStyleSheet("QPushButton { background: #16A34A; color: #FFFFFF; border: 1px solid #15803D; border-radius: 7px; font-weight: 700; padding: 7px 4px; }")
            elif dark:
                b.setStyleSheet("QPushButton { background: #17253D; color: #CBD5E1; border: 1px solid #2A3F63; border-radius: 7px; font-weight: 600; padding: 7px 4px; } QPushButton:hover { background: #213A63; }")
            else:
                b.setStyleSheet("QPushButton { background: #EEF2F6; color: #172B4D; border: 1px solid #E2E8F0; border-radius: 7px; font-weight: 600; padding: 7px 4px; } QPushButton:hover { background: #E2E8F0; }")
        self.cash_frame.setVisible(method == "CASH")
        self.split_frame.setVisible(method == "MIXED")
        self.ref_frame.setVisible(method in ("UPI", "CARD", "CHEQUE"))
        if method == "CHEQUE":
            self.ref_in.setPlaceholderText("Cheque # / Bank name (e.g. 004512 · SBI)")
        elif getattr(self, "_features", {}).get("serial_warranty"):
            self.ref_in.setPlaceholderText("UPI/Card ref or Serial/IMEI & warranty note")
        elif getattr(self, "_features", {}).get("pharmacy_rx"):
            self.ref_in.setPlaceholderText("UPI/Card ref or Doctor / Rx note (optional)")
        else:
            self.ref_in.setPlaceholderText("UPI / Card reference (optional)")
        self.show_qr_btn.setVisible(method == "UPI")
        is_cash = method == "CASH"
        self.round_off_cb.setEnabled(is_cash)
        self.round_off_cb.setToolTip(
            "Toggle whole-currency rounding for this cash bill."
            if is_cash else
            "Round-off applies strictly to Cash payments only."
        )
        if hasattr(self, "_features") and not self._features.get("serial_warranty") and not self._features.get("pharmacy_rx"):
            pass
        self._update_phone_validation()
        if method == "PAY_LATER":
            self.cust_phone.setFocus()
        if hasattr(self, "pl_suggest_list"):
            self.pl_suggest_list.hide()
        self._recalc()
        self._schedule_display_sync(120)
        self._persist_active_draft()

    def _on_pos_round_off_toggled(self, checked: bool):
        self._ro_user_override = True
        self._recalc()

    def _phone_digits(self) -> str:
        return normalize_phone_local(self.cust_phone.text())

    def _pay_later_required(self) -> bool:
        if self.pay_method_val == "PAY_LATER":
            return True
        if self.pay_method_val == "MIXED" and float(self.sp_paylater.value()) > 0:
            return True
        return False

    def _find_registered_paylater_customer(self) -> dict | None:
        """Match typed local mobile digits against existing registered Pay Later customer accounts ONLY."""
        digits = self._phone_digits()
        min_d = get_phone_min_digits()
        if len(digits) < min_d:
            return None
        tail = digits[-min_d:]
        for c in getattr(self, "_paylater_customers", []):
            cp = normalize_phone_local(str(c.get("phone") or ""))
            if cp and (cp == digits or cp[-min_d:] == tail):
                return c
        return None

    def _on_customer_field_changed(self, source: str = ""):
        reg = self._find_registered_paylater_customer()
        self._selected_paylater_cust = reg
        # If cashier typed a registered 10-digit mobile and name is blank, auto-fill the saved name
        if source == "phone" and reg is not None and not self.cust_name.text().strip():
            cname = str(reg.get("name") or "").strip()
            if cname:
                self.cust_name.blockSignals(True)
                self.cust_name.setText(cname)
                self.cust_name.blockSignals(False)
        self._update_phone_validation()
        self._update_paylater_suggestions(source)

    def _update_paylater_suggestions(self, source: str = ""):
        """Show registered Pay Later customer suggestions ONLY after >=1 digit/letter is typed
        in either Mobile (matches phone) or Name (matches customer name), updating live on every keystroke.
        """
        if not hasattr(self, "pl_suggest_list"):
            return
        if self.pay_method_val not in ("PAY_LATER", "MIXED"):
            self.pl_suggest_list.hide()
            return
        if not source:
            focused = QApplication.focusWidget()
            if focused is self.cust_phone:
                source = "phone"
            elif focused is self.cust_name:
                source = "name"
            else:
                self.pl_suggest_list.hide()
                return
        q_phone = self._phone_digits()
        q_name = self.cust_name.text().strip().lower()
        # Never show dropdown when nothing is typed yet (require at least 1 digit or 1 letter!)
        if source == "phone" and not q_phone:
            self.pl_suggest_list.hide()
            return
        if source == "name" and not q_name:
            self.pl_suggest_list.hide()
            return
        # Hide once an exact registered customer is already matched in the field being edited
        if source == "phone" and self._selected_paylater_cust is not None and len(q_phone) >= get_phone_min_digits():
            self.pl_suggest_list.hide()
            return
        if (
            source == "name"
            and self._selected_paylater_cust is not None
            and q_name == str(self._selected_paylater_cust.get("name") or "").strip().lower()
        ):
            self.pl_suggest_list.hide()
            return
        matches = []
        for c in getattr(self, "_paylater_customers", []):
            cp = re.sub(r"\D+", "", str(c.get("phone") or ""))
            cn = str(c.get("name") or "").lower()
            if source == "phone":
                if q_phone in cp:
                    matches.append(c)
            else:
                if q_name in cn:
                    matches.append(c)
            if len(matches) >= 8:
                break
        if not matches:
            self.pl_suggest_list.hide()
            return
        self.pl_suggest_list.clear()
        for c in matches:
            due = float(c.get("total_due") or 0)
            lim = c.get("credit_limit")
            lim_txt = f" / Limit {fmt_inr(lim, 0)}" if lim is not None else ""
            li = QListWidgetItem(f"{c.get('name') or 'Customer'}  ·  {c.get('phone') or ''}  (Due {fmt_inr(due, 0)}{lim_txt})")
            li.setData(Qt.ItemDataRole.UserRole, c)
            self.pl_suggest_list.addItem(li)
        self.pl_suggest_list.setCurrentRow(0)
        pos = self.cust_phone.mapTo(self, QPoint(0, self.cust_phone.height() + 3))
        total_w = max(320, self.cust_phone.width() + self.cust_name.width() + 8)
        row_h = min(220, len(matches) * 34 + 12)
        self.pl_suggest_list.setGeometry(pos.x(), pos.y(), total_w, row_h)
        self.pl_suggest_list.raise_()
        self.pl_suggest_list.show()

    def _on_paylater_cust_picked(self, item: QListWidgetItem):
        cust = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(cust, dict):
            return
        self._selected_paylater_cust = cust
        self.cust_phone.blockSignals(True)
        self.cust_name.blockSignals(True)
        self.cust_phone.setText(str(cust.get("phone") or ""))
        self.cust_name.setText(str(cust.get("name") or ""))
        self.cust_phone.blockSignals(False)
        self.cust_name.blockSignals(False)
        self.pl_suggest_list.hide()
        self._update_phone_validation()
        self._reward_timer.start(150)

    def _update_phone_validation(self):
        dark = self._is_dark()
        needs_phone = self._pay_later_required()
        digits = self._phone_digits()
        valid_digits = len(digits) >= get_phone_min_digits()
        reg_cust = self._find_registered_paylater_customer()
        self._selected_paylater_cust = reg_cust

        # In Split mode: show greyed-out locked box until a registered Pay Later customer is entered above,
        # then auto-open immediately (zero refresh!) the moment phone/name matches a registered account.
        if hasattr(self, "sp_paylater"):
            pl_allowed = reg_cust is not None
            self.sp_paylater.setEnabled(pl_allowed)
            if hasattr(self, "sp_paylater_stack"):
                self.sp_paylater_stack.setCurrentIndex(1 if pl_allowed else 0)
            if not pl_allowed:
                if self.sp_paylater.value() > 0:
                    self.sp_paylater.blockSignals(True)
                    self.sp_paylater.setValue(0)
                    self.sp_paylater.blockSignals(False)
                self.sp_paylater.setToolTip("Enter a registered Pay Later customer mobile number above to unlock Pay Later split")
            else:
                self.sp_paylater.setToolTip(f"Pay Later unlocked for {reg_cust.get('name')}")

        # Registered Pay Later account status badge (with live credit limit exceedance alert!)
        if hasattr(self, "pl_account_lbl"):
            if self.pay_method_val in ("PAY_LATER", "MIXED"):
                if reg_cust is not None:
                    due = float(reg_cust.get("total_due") or 0)
                    lim = reg_cust.get("credit_limit")
                    pl_amt = self._total() if self.pay_method_val == "PAY_LATER" else float(self.sp_paylater.value())
                    avail = max(0.0, float(lim) - due) if lim is not None else None
                    will_exceed = (lim is not None) and (due + pl_amt > float(lim) + 0.005) and pl_amt > 0
                    avail_txt = f" · Avail: {fmt_inr(avail, 0)}" if avail is not None else " · Unlimited"
                    if will_exceed:
                        over_by = round(due + pl_amt - float(lim), 2)
                        self.pl_account_lbl.setText(
                            f"⚠ Credit Limit Exceeded by {fmt_inr(over_by)} — {reg_cust.get('name')} (Due: {fmt_inr(due, 0)}{avail_txt}) · Manager PIN needed"
                        )
                        self.pl_account_lbl.setStyleSheet(
                            "background: #450A0A; color: #FCA5A5; border: 1px solid #DC2626; "
                            "border-radius: 6px; padding: 4px 8px; font-size: 11px; font-weight: 700;"
                        )
                    else:
                        self.pl_account_lbl.setText(
                            f"✓ Pay Later Account: {reg_cust.get('name')}  (Due: {fmt_inr(due, 0)}{avail_txt})"
                        )
                        self.pl_account_lbl.setStyleSheet(
                            "background: #0D2E20; color: #86EFAC; border: 1px solid #166534; "
                            "border-radius: 6px; padding: 4px 8px; font-size: 11px; font-weight: 600;"
                        )
                    self.pl_account_lbl.show()
                elif self.pay_method_val == "PAY_LATER" or valid_digits:
                    msg = (
                        "⚠ No Pay Later account found for this number. Create customer with full details in Customers & Pay Later first."
                        if valid_digits else
                        "Select an existing registered Pay Later customer (type mobile or name)."
                    )
                    self.pl_account_lbl.setText(msg)
                    self.pl_account_lbl.setStyleSheet(
                        "background: #3B2606; color: #FDE68A; border: 1px solid #92400E; "
                        "border-radius: 6px; padding: 4px 8px; font-size: 11px; font-weight: 600;"
                    )
                    self.pl_account_lbl.show()
                else:
                    # In Split mode, the locked Pay Later box itself clearly displays the greyed-out requirement
                    self.pl_account_lbl.hide()
            else:
                self.pl_account_lbl.hide()

        feats_now = getattr(self, "_features", None) or resolve_features(self.active_store)
        req_phone_all = bool(feats_now.get("require_customer_phone", False))
        req_name_all = bool(feats_now.get("require_customer_name", False))
        green_req_css = (
            f"QLineEdit {{ background: {'#0C1A15' if dark else '#F0FDF4'}; "
            f"border: 1.5px solid #4ADE80; border-radius: 8px; padding: 7px 10px; "
            f"color: {'#F1F5F9' if dark else '#14532D'}; }}"
        )
        red_req_css = (
            f"QLineEdit {{ background: {'#2B1418' if dark else '#FEF2F2'}; "
            f"border: 1.5px solid #DC2626; border-radius: 8px; padding: 7px 10px; "
            f"color: {'#FCA5A5' if dark else '#991B1B'}; }}"
        )

        if needs_phone and (not valid_digits or reg_cust is None):
            self.cust_phone.setStyleSheet(red_req_css)
            self.cust_phone.setToolTip("Registered Pay Later customer mobile number is required.")
        elif req_phone_all:
            self.cust_phone.setStyleSheet(green_req_css)
            self.cust_phone.setToolTip("Customer mobile number is required by Store Admin.")
        else:
            self.cust_phone.setStyleSheet("")
            self.cust_phone.setToolTip("")

        if hasattr(self, "cust_name"):
            name_filled = bool(self.cust_name.text().strip())
            self.cust_name.setPlaceholderText(
                "Name (req. for Pay Later — search)" if self.pay_method_val in ("PAY_LATER", "MIXED") else "Customer name (Walk-in)"
            )
            if needs_phone and (reg_cust is None or not name_filled):
                self.cust_name.setStyleSheet(red_req_css)
                self.cust_name.setToolTip("Registered Pay Later customer name is required (type to search & auto-fill).")
            elif req_name_all:
                self.cust_name.setStyleSheet(green_req_css)
                self.cust_name.setToolTip("Customer name is required by Store Admin.")
            else:
                self.cust_name.setStyleSheet("")
                self.cust_name.setToolTip("")
        if hasattr(self, "sp_phone_warn"):
            self.sp_phone_warn.hide()

    def _on_split_changed(self):
        u_amt = float(self.sp_upi.value())
        self.sp_qr_btn.setEnabled(u_amt > 0)
        self.sp_qr_btn.setText(f"Show UPI QR ({fmt_inr(u_amt)})" if u_amt > 0 else "Show UPI QR")
        needs_ref = float(self.sp_cheque.value()) > 0
        if self.pay_method_val == "MIXED":
            self.ref_frame.setVisible(needs_ref)
            if needs_ref:
                self.ref_in.setPlaceholderText("Cheque # / Bank name (e.g. 004512 · SBI)")
                self.show_qr_btn.hide()
        self._update_phone_validation()
        self._recalc()
        self._schedule_display_sync(120)
        self._persist_active_draft()

    def _preview_upi_qr(self):
        amt = float(self.sp_upi.value()) if self.pay_method_val == "MIXED" else self._total()
        if amt <= 0:
            show_info(self, "UPI QR", "Add at least one item or enter a UPI amount first.")
            return
        self._broadcast_display_sync(force_idle=False)
        dlg = UpiQrDialog(self, amt, store=self.active_store, note="POS Bill", require_confirm=True)
        if dlg.exec():
            if dlg.reference_text:
                self.ref_in.setText(dlg.reference_text)
            # Complete the bill immediately without re-opening the QR popup a second time!
            self._checkout(skip_upi_qr=True)

    def _set_focus_mode(self, on: bool):
        self.focus_mode_btn.setChecked(bool(on))
        self._update_scanner_pills()
        if on:
            self.scan_input.setFocus()

    def _track_keystroke_speed(self, text: str):
        now = time.monotonic()
        if not text:
            self._key_times.clear()
            return
        self._key_times.append(now)
        if len(self._key_times) > 16:
            self._key_times = self._key_times[-16:]
        if len(self._key_times) >= 4:
            diffs = [b - a for a, b in zip(self._key_times, self._key_times[1:])]
            avg = sum(diffs) / len(diffs)
            self._pending_scan_src = "USB/BT Gun" if avg < 0.065 else "Manual"
        else:
            self._pending_scan_src = "Manual"

    def _ensure_scanner_focus(self):
        if not self.isVisible() or not self.focus_mode_btn.isChecked():
            return
        if QApplication.activeModalWidget() is not None:
            return
        win = self.window()
        if win and not win.isActiveWindow():
            return
        fw = QApplication.focusWidget()
        if fw is self.scan_input:
            return
        if isinstance(fw, (QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit, QComboBox)):
            return
        self.scan_input.setFocus(Qt.FocusReason.OtherFocusReason)

    def _refresh_scanner_devices(self):
        if getattr(self, "_scanner_probe_busy", False):
            return
        self._scanner_probe_busy = True

        def _apply(res):
            self._usb_dedicated, self._usb_hid = res
            self._update_scanner_pills()

        run_async(
            _detect_scanner_devices,
            on_success=_apply,
            on_error=lambda _: None,
            on_finished=lambda: setattr(self, "_scanner_probe_busy", False),
        )

    def _update_scanner_pills(self):
        def _pill_css(bg: str, fg: str, border: str) -> str:
            return (
                f"QPushButton {{ background: {bg}; color: {fg}; border: 1px solid {border}; "
                f"border-radius: 8px; padding: 0 9px; font-size: 11px; font-weight: 700; }}"
            )

        if self.focus_mode_btn.isChecked():
            self.focus_mode_btn.setText("● Focus: ON")
            self.focus_mode_btn.setStyleSheet(_pill_css("#0D2E20", "#4ADE80", "#16A34A"))
        else:
            self.focus_mode_btn.setText("○ Focus: OFF")
            self.focus_mode_btn.setStyleSheet(_pill_css("#17253D", "#94A3B8", "#2A3F63"))

        if not self._mobile_scan_enabled:
            self._store_app_status = "Paused"
            self.store_app_pill.setText("○ App: Paused")
            self.store_app_pill.setStyleSheet(_pill_css("#17253D", "#94A3B8", "#2A3F63"))
        elif self._store_app_ok:
            recent = (time.monotonic() - self._last_remote_scan_ts) < 60.0 if self._last_remote_scan_ts else False
            if recent:
                self._store_app_status = "Connected (Active)"
                self.store_app_pill.setText("● App: Active")
                self.store_app_pill.setStyleSheet(_pill_css("#0D2E20", "#4ADE80", "#16A34A"))
            else:
                self._store_app_status = "Connected (Listening)"
                self.store_app_pill.setText("● App: Ready")
                self.store_app_pill.setStyleSheet(_pill_css("#0F243D", "#60A5FA", "#2563EB"))
        else:
            self._store_app_status = "Offline / Waiting"
            self.store_app_pill.setText("● App: Offline")
            self.store_app_pill.setStyleSheet(_pill_css("#3B161B", "#FCA5A5", "#DC2626"))

        if self._usb_dedicated:
            short = self._usb_dedicated[0][:14]
            self.gun_pill.setText(f"● Gun: {short}")
            self.gun_pill.setStyleSheet(_pill_css("#0D2E20", "#4ADE80", "#16A34A"))
        elif self._usb_hid:
            short = self._usb_hid[0][:14]
            self.gun_pill.setText(f"● HID: {short}")
            self.gun_pill.setStyleSheet(_pill_css("#0F243D", "#60A5FA", "#2563EB"))
        else:
            self.gun_pill.setText("○ Gun: Ready")
            self.gun_pill.setStyleSheet(_pill_css("#17253D", "#CBD5E1", "#2A3F63"))

        self.last_src_lbl.setText(f"Last scan: {self._last_scan_source}")

    def _open_scanner_dialog(self):
        ScannerStatusDialog(self, self).exec()
        if self.focus_mode_btn.isChecked():
            self.scan_input.setFocus()

    def _record_scan_source(self, source: str):
        self._last_scan_source = source
        self.last_src_lbl.setText(f"Last scan: {source}")

    def on_show(self):
        self._refresh_held_badge()
        self._refresh_sync_badge()
        self._apply_pos_theme()
        self._apply_feature_flags()
        self._set_pay_method(self.pay_method_val)
        if get_qr_display_config(self.active_store).get("qr_show_customer_window", False):
            cfg = load_config()
            open_customer_display_window(
                store_name=(self.active_store or {}).get("pos_display_name") or cfg.get("receipt_header") or "My Retail Store",
                upi_id=(self.active_store or {}).get("upi_id") or cfg.get("upi_id") or "",
                counter_name=cfg.get("terminal_name") or "Counter 1",
            )
        self.scan_input.setFocus()
        sid = load_config().get("active_store_id")
        # Instant <5ms local SQLite preload so scanning works immediately before cloud refresh completes
        if not self.catalog:
            cached_rows = lookup_offline_catalog("", limit=5000)
            if cached_rows:
                self._set_catalog([_norm_item(r) for r in cached_rows])
        now_ts = time.time()
        should_refresh = (now_ts - float(getattr(self, "_last_catalog_sync_ts", 0.0) or 0.0)) > 45.0 or not self.catalog
        if sid and should_refresh:
            self._last_catalog_sync_ts = now_ts
            run_async(api.get, on_success=self._on_store_loaded, on_error=lambda _: None, path=f"/admin/stores/{sid}/")
            run_async(
                self._fetch_and_cache_catalog,
                on_success=self._on_catalog_synced,
                on_error=self._load_offline_cache,
                store_id=sid,
            )
            run_async(
                api.get,
                on_success=self._on_paylater_customers_loaded,
                on_error=lambda _: None,
                path="/orders/pos_customers/",
                params={"page_size": 300},
            )
            run_async(
                api.get,
                on_success=lambda d: (setattr(self, "_discount_tiers", unwrap_list(d)), self._recalc()),
                on_error=lambda _: None,
                path="/orders/pos_discount_tiers/",
                params={"store_id": sid},
            )
        self._refresh_shift_status()
        if self._mobile_scan_enabled:
            self._connect_scan_ws()
            if not self._scan_timer.isActive():
                self._scan_timer.start(12000 if self._ws_connected else 1600)
                self._poll_remote_scans()
        if not self._dev_timer.isActive():
            self._dev_timer.start(20000)
        if not self._focus_timer.isActive():
            self._focus_timer.start(1800)
        self._refresh_scanner_devices()

    def _on_paylater_customers_loaded(self, data):
        self._paylater_customers = unwrap_list(data)
        self._update_phone_validation()

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "_mobile_scan_enabled", True):
            self._connect_scan_ws()
            if hasattr(self, "_scan_timer") and not self._scan_timer.isActive():
                self._scan_timer.start(12000 if self._ws_connected else 1600)
                self._poll_remote_scans()
        if hasattr(self, "_dev_timer") and not self._dev_timer.isActive():
            self._dev_timer.start(20000)
        if hasattr(self, "_focus_timer") and not self._focus_timer.isActive():
            self._focus_timer.start(1800)

    def hideEvent(self, event):
        for t in (
            "_scan_timer", "_dev_timer", "_focus_timer",
            "_ws_ping_timer", "_ws_reconnect_timer",
            "_reward_timer", "_display_sync_timer", "_draft_save_timer", "_search_timer",
        ):
            if hasattr(self, t):
                getattr(self, t).stop()
        self._disconnect_scan_ws()
        super().hideEvent(event)

    def _fetch_and_cache_catalog(self, store_id):
        """Single fast cloud fetch via /pos/offline-catalog/ that updates BOTH memory & local SQLite."""
        data = api.get("/pos/offline-catalog/", params={"store_id": store_id}, timeout=15.0)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            cache_offline_catalog(data)
            return [_norm_item(r) for r in data["items"]]
        return self._fetch_catalog(store_id)

    def _on_catalog_synced(self, items):
        self._set_catalog(items)
        self._refresh_sync_badge()

    def _fetch_catalog(self, store_id):
        res = api.get("/catalog/products/pos_catalog/", params={"store_id": store_id}, timeout=12.0)
        return [_norm_item(r) for r in unwrap_list(res)]

    def _sync_offline_cache(self, store_id):
        data = api.get("/pos/offline-catalog/", params={"store_id": store_id}, timeout=15.0)
        if isinstance(data, dict) and data.get("items"):
            return cache_offline_catalog(data)
        return 0

    def _load_offline_cache(self, _err):
        rows = lookup_offline_catalog("", limit=5000)
        if rows:
            self._set_catalog([_norm_item(r) for r in rows])

    def _set_mobile_scan(self, on: bool):
        self._mobile_scan_enabled = bool(on)
        if on:
            self._connect_scan_ws()
            self._scan_timer.start(12000 if self._ws_connected else 1200)
            self._poll_remote_scans()
        else:
            self._scan_timer.stop()
            self._disconnect_scan_ws()
        self._update_scanner_pills()

    def _connect_scan_ws(self):
        """Instant real-time WebSocket receiver for Android Store App scans (~150ms vs 2.5s polling)."""
        if QWebSocket is None or not getattr(self, "_mobile_scan_enabled", True):
            return
        if (self._ws_connected or getattr(self, "_ws_connecting", False)) and self._ws_scan is not None:
            return
        cfg = load_config()
        sid = cfg.get("active_store_id")
        tok = (cfg.get("access_token") or "").strip()
        if not sid or not tok:
            return
        root = api.server_root().rstrip("/")
        if root.startswith("https://"):
            ws_base = "wss://" + root[8:]
        elif root.startswith("http://"):
            ws_base = "ws://" + root[7:]
        else:
            ws_base = "wss://" + root
        ws_url = f"{ws_base}/ws/pos_scanner/?store_id={sid}&token={quote(tok, safe='')}"
        try:
            self._disconnect_scan_ws()
            self._ws_connecting = True
            ws = QWebSocket("", parent=self)
            ws.connected.connect(lambda w=ws: self._on_ws_connected(w))
            ws.disconnected.connect(lambda w=ws: self._on_ws_disconnected(w))
            ws.textMessageReceived.connect(self._on_ws_message)
            ws.errorOccurred.connect(lambda _err, w=ws: self._on_ws_disconnected(w))
            self._ws_scan = ws
            ws.open(QUrl(ws_url))
        except Exception:
            self._ws_connected = False
            self._ws_connecting = False

    def _disconnect_scan_ws(self):
        self._ws_connected = False
        self._ws_connecting = False
        if hasattr(self, "_ws_ping_timer"):
            self._ws_ping_timer.stop()
        if hasattr(self, "_ws_reconnect_timer"):
            self._ws_reconnect_timer.stop()
        ws = getattr(self, "_ws_scan", None)
        self._ws_scan = None
        if ws is not None:
            try:
                ws.blockSignals(True)
                ws.abort()
                ws.deleteLater()
            except Exception:
                pass

    def _on_ws_connected(self, ws=None):
        if ws is not None and ws is not self._ws_scan:
            return
        self._ws_connecting = False
        self._ws_connected = True
        self._ws_backoff_ms = 3000
        self._store_app_ok = True
        self._ws_ping_timer.start(25000)
        # Switch HTTP polling to low-frequency 15s safety net while live WebSocket is active
        if self._scan_timer.isActive():
            self._scan_timer.start(15000)
        self._update_scanner_pills()

    def _on_ws_disconnected(self, ws=None):
        if ws is not None and ws is not self._ws_scan:
            return
        self._ws_connecting = False
        self._ws_connected = False
        if hasattr(self, "_ws_ping_timer"):
            self._ws_ping_timer.stop()
        if getattr(self, "_mobile_scan_enabled", True) and self.isVisible():
            # Fall back to faster HTTP polling while reconnecting WS with backoff (refresh JWT first!)
            self._scan_timer.start(1400)
            if not self._ws_reconnect_timer.isActive():
                delay = int(getattr(self, "_ws_backoff_ms", 3000))
                self._ws_backoff_ms = min(30000, delay * 2)
                run_async(api._refresh_token, on_success=lambda _: None, on_error=lambda _: None)
                self._ws_reconnect_timer.start(delay)

    def _ws_send_ping(self):
        if self._ws_connected and self._ws_scan is not None:
            try:
                self._ws_scan.sendTextMessage('{"type":"ping"}')
            except Exception:
                pass

    def _on_ws_message(self, raw_text: str):
        try:
            msg = json.loads(raw_text)
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        mtype = str(msg.get("type") or "").strip()
        # Real-time catalog update broadcast (price/MRP/name/archive changes sync in <200ms!)
        if mtype.upper() == "CATALOG_ITEM_UPDATED":
            self._apply_live_catalog_patch(msg.get("item") or msg)
            return
        if mtype != "scan":
            return
        # Counter isolation: ignore scans targeted at another billing counter
        target_slug = str(msg.get("counter_slug") or "").strip().lower()
        target_name = str(msg.get("counter_name") or "").strip().lower()
        my_name = str(load_config().get("terminal_name") or "Counter 1").strip().lower()
        my_slug = re.sub(r"[^a-z0-9]+", "_", my_name).strip("_")
        if target_slug and my_slug and target_slug != my_slug:
            return
        if not target_slug and target_name and my_name and target_name != my_name:
            return
        self._on_remote_scans({"scans": [msg]})

    def _apply_live_catalog_patch(self, raw_item: dict):
        if not isinstance(raw_item, dict):
            return
        norm = _norm_item(raw_item)
        if not norm.get("id"):
            return
        ck = f"{norm.get('source', 'product')}:{norm['id']}"
        replaced = False
        for i, cur in enumerate(self.catalog):
            if f"{cur.get('source', 'product')}:{cur['id']}" == ck:
                if raw_item.get("is_active") is False:
                    self.catalog.pop(i)
                else:
                    self.catalog[i] = norm
                replaced = True
                break
        if not replaced and raw_item.get("is_active", True):
            self.catalog.insert(0, norm)
        self._rebuild_catalog_indexes()
        if self.favorites_bar.isVisible():
            self._refresh_favorites_bar()
        self._set_status(f"Live sync: updated '{norm['name']}' ({fmt_inr(norm['price'])})")

    def _poll_remote_scans(self):
        if not self._mobile_scan_enabled or getattr(self, "_scan_poll_busy", False):
            return
        sid = load_config().get("active_store_id")
        if sid:
            self._scan_poll_busy = True
            cname = str(load_config().get("terminal_name") or "Counter 1").strip()
            run_async(
                api.get,
                on_success=self._on_remote_scans,
                on_error=lambda _: self._on_remote_scan_err(),
                on_finished=lambda: setattr(self, "_scan_poll_busy", False),
                path="/orders/pos_remote_scan/",
                params={"store_id": sid, "counter_name": cname},
                timeout=4.0,
            )

    def _on_remote_scan_err(self):
        self._store_app_ok = False
        self._update_scanner_pills()

    def _on_remote_scans(self, data):
        self._store_app_ok = True
        scans = (data or {}).get("scans") if isinstance(data, dict) else []
        if not isinstance(scans, list):
            self._update_scanner_pills()
            return
        now_ts = time.time()
        if not self._scan_primed:
            # Mark only scans older than 30s as already seen so fresh scans sent
            # right before opening POS Billing still land straight into the cart.
            for sc in scans:
                ts = float(sc.get("timestamp") or 0)
                if not ts or (now_ts - ts) > 30.0:
                    self._seen_scan_ids.add(str(sc.get("scan_id") or sc.get("id") or f"{sc.get('barcode')}|{ts}"))
            self._scan_primed = True
        # Process oldest -> newest so scan order matches phone camera order
        if not hasattr(self, "_seen_scan_order"):
            self._seen_scan_order = []
        for sc in reversed(scans):
            key = str(sc.get("scan_id") or sc.get("id") or f"{sc.get('barcode')}|{sc.get('timestamp') or sc.get('created_at')}")
            if key in self._seen_scan_ids:
                continue
            self._seen_scan_ids.add(key)
            self._seen_scan_order.append(key)
            if len(self._seen_scan_order) > 500:
                drop_keys = self._seen_scan_order[:-200]
                self._seen_scan_order = self._seen_scan_order[-200:]
                self._seen_scan_ids.difference_update(drop_keys)
            self._last_remote_scan_ts = time.monotonic()
            self._record_scan_source("Store App")
            prod = sc.get("product")
            if isinstance(prod, dict) and (prod.get("id") or prod.get("pos_item_id") or prod.get("product_id")):
                self._handle_item_picked(_norm_item(prod))
                if load_config().get("sound_enabled", True):
                    QApplication.beep()
                self._set_status(f"Mobile scan added: {prod.get('name') or sc.get('barcode')}")
            elif sc.get("barcode"):
                bc = str(sc["barcode"]).strip()
                # Ultra-fast barcode-only resolution via O(1) RAM index (zero extra network hit!)
                local_hit = self._find_exact_item(bc)
                if local_hit is not None:
                    self._handle_item_picked(local_hit)
                    if load_config().get("sound_enabled", True):
                        QApplication.beep()
                    self._set_status(f"Mobile scan added: {local_hit.get('name') or bc}")
                else:
                    self._pending_scan_src = "Store App"
                    self.scan_input.setText(bc)
                    self._on_scan_enter()
        self._update_scanner_pills()

    def _position_suggestions(self, row_count: int):
        h = min(320, max(48, row_count * 38 + 12))
        w = max(480, min(self.width() - 32, max(self.scan_input.width(), 560)))
        pt = self.scan_input.mapTo(self, QPoint(0, self.scan_input.height() + 4))
        self.suggest_list.setGeometry(pt.x(), pt.y(), w, h)
        self.suggest_list.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "suggest_list") and self.suggest_list.isVisible():
            self._position_suggestions(self.suggest_list.count())

    def eventFilter(self, obj, event):
        if obj is getattr(self, "scan_input", None) and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if self.suggest_list.isVisible() and self.suggest_list.count() > 0:
                if key == Qt.Key.Key_Down:
                    cur = self.suggest_list.currentRow()
                    self.suggest_list.setCurrentRow(min(self.suggest_list.count() - 1, cur + 1))
                    return True
                if key == Qt.Key.Key_Up:
                    cur = self.suggest_list.currentRow()
                    self.suggest_list.setCurrentRow(max(0, cur - 1))
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    cur_item = self.suggest_list.currentItem()
                    if cur_item is not None and getattr(self, "_pending_scan_src", "Manual") == "Manual":
                        self._on_suggestion_clicked(cur_item)
                        return True
                if key == Qt.Key.Key_Escape:
                    self.suggest_list.hide()
                    return True
        if obj in (getattr(self, "cust_phone", None), getattr(self, "cust_name", None)) and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if hasattr(self, "pl_suggest_list") and self.pl_suggest_list.isVisible() and self.pl_suggest_list.count() > 0:
                if key == Qt.Key.Key_Down:
                    cur = self.pl_suggest_list.currentRow()
                    self.pl_suggest_list.setCurrentRow(min(self.pl_suggest_list.count() - 1, cur + 1))
                    return True
                if key == Qt.Key.Key_Up:
                    cur = self.pl_suggest_list.currentRow()
                    self.pl_suggest_list.setCurrentRow(max(0, cur - 1))
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    cur_item = self.pl_suggest_list.currentItem() or self.pl_suggest_list.item(0)
                    if cur_item is not None:
                        self._on_paylater_cust_picked(cur_item)
                        return True
                if key == Qt.Key.Key_Escape:
                    self.pl_suggest_list.hide()
                    return True
        return super().eventFilter(obj, event)

    def _on_search_changed(self, text: str):
        q = text.strip()
        if len(q) < 2:
            if hasattr(self, "_search_timer"):
                self._search_timer.stop()
            self.suggest_list.hide()
            return
        # Zero-lag hardware barcode gun bypass: fast keystrokes (<55ms) skip dropdown until Enter
        if getattr(self, "_pending_scan_src", "Manual") != "Manual" and q.isdigit():
            self.suggest_list.hide()
            return
        if hasattr(self, "_search_timer"):
            self._search_timer.start(60)
        else:
            self._run_advanced_search()

    def _run_advanced_search(self):
        """Ultra-fast ranked multi-token + typo-tolerant search (<5ms even on 5,000+ SKUs)."""
        q_raw = self.scan_input.text().strip()
        q = q_raw.lower()
        if len(q) < 2:
            self.suggest_list.hide()
            return

        # 1. O(1) Exact Barcode / SKU / Extra GTIN hit
        exact_hit = (
            self._by_barcode.get(q_raw)
            or self._by_extra_gtin.get(q_raw)
            or self._by_sku.get(q)
        )
        ranked: list[tuple[int, dict]] = []
        seen_ids: set[str] = set()
        if exact_hit:
            ranked.append((0, exact_hit))
            seen_ids.add(str(exact_hit["id"]))

        # 2. Multi-token AND match — rank ALL catalog matches BEFORE slicing top 10 so exact prefix hits never get dropped!
        q_tokens = [tok for tok in q.split() if tok]
        for it in self.catalog:
            iid = str(it.get("cart_key") or it["id"])
            if iid in seen_ids:
                continue
            blob = it.get("_blob") or f"{it['name']} {it['barcode']} {it.get('sku') or ''} {it.get('search_keywords') or ''}".lower()
            if all(tok in blob for tok in q_tokens):
                name_l = it.get("_name_l") or it["name"].lower()
                if name_l.startswith(q):
                    rank = 1
                elif q in name_l:
                    rank = 2
                else:
                    rank = 3
                ranked.append((rank, it))
                seen_ids.add(iid)

        ranked.sort(key=lambda pair: (pair[0], pair[1].get("_name_l") or ""))
        hits = [it for _r, it in ranked[:10]]

        # 3. Fast typo-tolerant fuzzy fallback (capped & pre-filtered for low-end PCs)
        if len(hits) < 4 and len(q) >= 3 and not q.isdigit() and len(self.catalog) <= 4000:
            from difflib import SequenceMatcher
            q0 = q[0]
            scored = []
            for it in self.catalog:
                iid = str(it["id"])
                if iid in seen_ids:
                    continue
                blob = it.get("_blob") or f"{it['name']} {it.get('search_keywords') or ''}".lower()
                if q0 not in blob:
                    continue
                tokens = [tok.strip(",.;:/()") for tok in blob.split() if len(tok) >= 2]
                best = max((SequenceMatcher(None, q, tok).ratio() for tok in tokens), default=0.0)
                if best >= 0.72:
                    scored.append((best, it))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            for _sc, it in scored[: (10 - len(hits))]:
                hits.append(it)

        loose_on = bool(load_config().get("loose_items_enabled", False))
        self.suggest_list.clear()
        for it in hits:
            is_loose = loose_on and bool(it.get("is_loose"))
            sku_txt = f" · SKU {it.get('sku')}" if it.get("sku") and it.get("sku") != it["barcode"] else ""
            tag = "  [LOOSE]" if is_loose else ""
            stk = float(it.get("stock") or 0)
            stk_txt = f" · Stock {stk:g}" if stk > 0 else " · OUT"
            li = QListWidgetItem(
                f"{it['name']}{tag}   [GTIN {it['barcode']}{sku_txt}]   ·   MRP {fmt_inr(it['mrp'], 0)}   ·   Rate {fmt_inr(it['price'])}/{it['unit']}{stk_txt}"
            )
            li.setData(Qt.ItemDataRole.UserRole, (it, None))
            self.suggest_list.addItem(li)

        if hits:
            self.suggest_list.setCurrentRow(0)
            self._position_suggestions(len(hits))
            self.suggest_list.show()
            self.suggest_list.raise_()
        else:
            self.suggest_list.hide()

    def _on_suggestion_clicked(self, li: QListWidgetItem):
        data = li.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple):
            it, preset_qty = data
        else:
            it, preset_qty = data, None
        self.suggest_list.hide()
        self.scan_input.clear()
        if it:
            if preset_qty is not None:
                self._add_to_cart(it, forced_qty=float(preset_qty))
            else:
                self._handle_item_picked(it)
        self.scan_input.setFocus()

    def _toggle_price_check_mode(self, checked: bool):
        self._price_check_mode = bool(checked)
        if checked:
            self.price_check_btn.setStyleSheet(
                "QPushButton { background: #1E3A8A; color: #FFFFFF; border: 1.5px solid #60A5FA; border-radius: 8px; font-weight: 700; padding: 0 10px; }"
            )
            self._set_status("Price Check Mode ON (F3) — scan any item to inspect MRP, Selling Price & Stock without billing")
        else:
            self.price_check_btn.setStyleSheet("")
            self._set_status("Price Check Mode OFF — ready for billing")
        self.scan_input.setFocus()

    def _toggle_favorites_bar(self, checked: bool):
        self.favorites_bar.setVisible(bool(checked))
        if checked:
            self._refresh_favorites_bar()
        self.scan_input.setFocus()

    def _refresh_favorites_bar(self):
        while self._fav_lay.count():
            ch = self._fav_lay.takeAt(0)
            if ch and ch.widget():
                ch.widget().deleteLater()
        # Show up to 8 top fast-moving / carry-bag / loose items from catalog
        favs = sorted(
            [it for it in self.catalog if float(it.get("price") or 0) > 0],
            key=lambda x: (0 if "bag" in x["name"].lower() else (1 if x.get("is_loose") else 2), -float(x.get("stock") or 0)),
        )[:8]
        if not favs:
            lbl = QLabel("No quick-key items loaded yet.")
            lbl.setStyleSheet("font-size: 11px; color: #94A3B8; background: transparent;")
            self._fav_lay.addWidget(lbl)
            return
        for it in favs:
            short_nm = it["name"][:18] + ("…" if len(it["name"]) > 18 else "")
            b = QPushButton(f"{short_nm}\n{fmt_inr(it['price'], 0)}")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                "QPushButton { background: #1B2A44; color: #E2E8F0; border: 1px solid #2A3F63; border-radius: 7px; "
                "padding: 4px 8px; font-size: 11px; font-weight: 700; text-align: left; }"
                "QPushButton:hover { background: #24385A; border-color: #4ADE80; }"
            )
            b.clicked.connect(lambda _c=False, item=it: self._handle_item_picked(item))
            self._fav_lay.addWidget(b)
        self._fav_lay.addStretch(1)

    def _show_price_check(self, it: dict):
        batches = it.get("cost_batches") or []
        b_lines = "\n".join(
            f"  • Batch {b.get('batch_number') or '—'} | MRP {fmt_inr(b.get('mrp') or it.get('mrp') or 0)} | Exp {b.get('expiry_date') or '—'} | Qty {b.get('quantity') or b.get('available_stock') or 0}"
            for b in batches[:5]
        )
        msg = (
            f"Product: {it.get('name')}\n"
            f"Barcode / SKU: {it.get('barcode') or '—'} / {it.get('sku') or '—'}\n"
            f"Selling Price: {fmt_inr(it.get('price') or 0)}   (MRP: {fmt_inr(it.get('mrp') or 0)})\n"
            f"Unit: {it.get('unit') or 'pcs'}   ·   GST: {float(it.get('gst_rate') or 0):g}%\n"
            f"Available Stock: {float(it.get('stock') or 0):g}"
            + (f"\n\nActive Batches:\n{b_lines}" if b_lines else "")
        )
        show_info(self, "Price Check (F3)", msg)
        self._set_status(f"Price Check: {it.get('name')} — {fmt_inr(it.get('price') or 0)} (Stock {float(it.get('stock') or 0):g})")

    def _open_quick_return(self, prefill_invoice: str = ""):
        from .sales_history import ReturnExchangeDialog
        ReturnExchangeDialog(self, prefill_invoice=prefill_invoice).exec()
        self.scan_input.setFocus()

    def _undo_last_scan(self):
        if not self._scan_undo_stack:
            self._set_status("Nothing to undo.", is_error=True)
            return
        ckey, qty_added = self._scan_undo_stack.pop()
        for idx, c in enumerate(self.cart):
            if str(c.get("cart_key") or f"{c.get('source', 'product')}:{c['id']}") == ckey:
                rem = round(float(c.get("quantity") or 0) - float(qty_added), 3)
                if rem <= 0.0001:
                    removed_name = c.get("name") or "Item"
                    self.cart.pop(idx)
                    self._set_status(f"Undo (Ctrl+Z): Removed {removed_name}")
                else:
                    c["quantity"] = rem
                    self._set_status(f"Undo (Ctrl+Z): Reverted {c.get('name')} qty to {rem:g}")
                self._render_cart()
                return

    def _quick_add_unknown_barcode(self, barcode: str):
        dlg = FreeDialog(self)
        dlg.setWindowTitle(f"Quick-Add Unknown Barcode — {barcode}")
        dlg.setFixedWidth(440)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(QLabel(f"Barcode '{barcode}' was not found. Register & add to bill immediately:"))
        form = QFormLayout()
        nm_in = QLineEdit(); nm_in.setPlaceholderText("Product Name *")
        mrp_in = QDoubleSpinBox(); mrp_in.setRange(0.01, 999999.0); mrp_in.setPrefix("₹ "); mrp_in.setValue(10.0)
        sp_in = QDoubleSpinBox(); sp_in.setRange(0.01, 999999.0); sp_in.setPrefix("₹ "); sp_in.setValue(10.0)
        unit_cb = QComboBox(); unit_cb.addItems(["pcs", "kg", "g", "pack", "L", "ml"])
        gst_cb = QComboBox()
        for g in (0, 5, 12, 18, 28):
            gst_cb.addItem(f"{g}%", g)
        form.addRow("Name *:", nm_in)
        form.addRow("MRP *:", mrp_in)
        form.addRow("Selling Price *:", sp_in)
        form.addRow("Unit:", unit_cb)
        form.addRow("GST %:", gst_cb)
        lay.addLayout(form)
        br = QHBoxLayout(); br.addStretch()
        br.addWidget(make_btn("Cancel", "", dlg.reject))
        save_b = make_btn("Create && Add to Bill", "PrimaryBtn", lambda: _submit())
        br.addWidget(save_b)
        lay.addLayout(br)

        def _submit():
            nm = nm_in.text().strip()
            if not nm:
                show_error(dlg, "Validation", "Product name is required.")
                return
            if sp_in.value() > mrp_in.value():
                show_error(dlg, "Validation", "Selling price cannot exceed MRP.")
                return
            save_b.setEnabled(False)
            payload = {
                "name": nm,
                "barcode": barcode,
                "sku": barcode,
                "mrp": round(mrp_in.value(), 2),
                "selling_price": round(sp_in.value(), 2),
                "unit": unit_cb.currentText(),
                "gst_rate": int(gst_cb.currentData() or 0),
                "quantity": 1,
                "store_id": load_config().get("active_store_id"),
            }
            def _ok(res):
                item_dict = (res or {}).get("product") or res or payload
                norm = _norm_item(item_dict)
                self.catalog.insert(0, norm)
                self._rebuild_catalog_indexes()
                dlg.accept()
                self._handle_item_picked(norm)
            run_async(
                api.post,
                on_success=_ok,
                on_error=lambda m: (save_b.setEnabled(True), show_error(dlg, "Create Failed", m)),
                path="/pos/items/quick_create/",
                json_body=payload,
            )

        dlg.exec()

    def _handle_item_picked(self, it: dict):
        if getattr(self, "_price_check_mode", False):
            self._show_price_check(it)
            return
        picked = dict(it)
        # Multi-MRP / Batch Picker when item has >=2 distinct active price/expiry batches
        batches = [b for b in (picked.get("cost_batches") or []) if isinstance(b, dict) and float(b.get("quantity") or b.get("available_stock") or 1) > 0]
        if len(batches) >= 2:
            distinct_prices = {
                (round(float(b.get("mrp") or 0), 2), round(float(b.get("selling_price") or picked.get("price") or 0), 2))
                for b in batches
            }
            if len(distinct_prices) >= 2:
                bdlg = BatchPickerDialog(self, picked, batches)
                if not bdlg.exec() or not bdlg.selected_batch:
                    return
                sb = bdlg.selected_batch
                picked["batch_id"] = sb.get("id")
                if sb.get("mrp"):
                    picked["mrp"] = float(sb["mrp"])
                if sb.get("selling_price"):
                    picked["price"] = float(sb["selling_price"])
                if sb.get("purchase_cost") or sb.get("cost_price"):
                    picked["cost"] = float(sb.get("purchase_cost") or sb.get("cost_price") or picked.get("cost") or 0)
                picked["cart_key"] = f"{picked.get('source', 'product')}:{picked['id']}:b{picked['batch_id']}"

        loose_on = bool(load_config().get("loose_items_enabled", False))
        if loose_on and bool(picked.get("is_loose")):
            dlg = LooseWeightDialog(self, picked)
            if dlg.exec():
                self._add_to_cart(picked, forced_qty=dlg.selected_qty)
            return
        self._add_to_cart(picked)

    def _on_scan_enter(self):
        code = self.scan_input.text().strip()
        if not code:
            return
        # Clear scan box IMMEDIATELY so rapid double-scans never concatenate into one corrupt barcode!
        self.scan_input.clear()
        src = self._pending_scan_src
        self._key_times.clear()
        self._pending_scan_src = "Manual"
        self._record_scan_source(src)
        self.suggest_list.hide()

        # 0. Receipt / E-Bill QR Scan right in POS box -> open Quick Return / Reprint!
        bill_qr_match = re.search(r"/bill/([^/?#]+)", code, flags=re.IGNORECASE)
        if bill_qr_match or re.match(r"^[A-Z0-9]{2,6}-POS-[A-Z0-9-]+$", code.upper()):
            inv_code = bill_qr_match.group(1).strip() if bill_qr_match else code.upper()
            if confirm(
                self,
                f"Receipt QR Detected — {inv_code}",
                f"Scanned bill invoice '{inv_code}'.\n\nOpen Return / Exchange wizard for this bill?",
            ):
                self._open_quick_return(prefill_invoice=inv_code)
            return

        # 1. GS1 Variable-Weight EAN-13 Auto-Decode (O(1) PLU lookup)
        cfg = load_config()
        feats = getattr(self, "_features", None) or resolve_features(self.active_store, cfg=cfg)
        if bool(feats.get("loose_items", False)) and bool(feats.get("weighing_scale_prefix", False)):
            pref = str(cfg.get("weight_barcode_prefix") or "20")
            parsed = parse_weight_ean13(code, prefix=pref)
            if parsed is not None:
                plu_val, encoded = parsed
                match = self._by_plu.get(plu_val)
                if match is not None:
                    qty = float(encoded) if is_piece_unit(match.get("unit")) else round(encoded / 1000.0, 3)
                    self._add_to_cart(match, forced_qty=qty)
                    self._set_status(
                        f"Scale barcode added: {match['name']} · {format_preset_qty(qty, match.get('unit'))} = {fmt_inr(qty * float(match['price']))}"
                    )
                    return

        exact = self._find_exact_item(code)
        if exact:
            self._handle_item_picked(exact)
            return
        if src == "Manual":
            name_hits = [it for it in self.catalog if code.lower() in it["name"].lower()]
            if len(name_hits) == 1:
                self._handle_item_picked(name_hits[0])
                return

        sid = load_config().get("active_store_id")
        is_manual = (src == "Manual")

        def lookup():
            # Check local SQLite FIRST (<1ms) — ONLY accept exact barcode/SKU/extra_gtin matches (zero substring mis-scans!)
            hits = lookup_offline_catalog(code, limit=8)
            code_l = code.lower()
            for h in hits:
                norm_h = _norm_item(h)
                if (
                    norm_h["barcode"].lower() == code_l
                    or norm_h["sku"].lower() == code_l
                    or any(g.lower() == code_l for g in norm_h["extra_gtins"])
                ):
                    return norm_h
            if is_manual and len(hits) == 1:
                return _norm_item(hits[0])
            try:
                res = api.get("/catalog/products/by_barcode/", params={"barcode": code, "store_id": sid}, timeout=6.0)
                if isinstance(res, dict) and (res.get("id") or res.get("pos_item_id") or res.get("product_id")):
                    return _norm_item(res)
            except Exception:
                pass
            raise RuntimeError(f"Item not found: {code}")

        def _on_not_found(m):
            if load_config().get("sound_enabled", True):
                QApplication.beep()
            self._set_status(m, True)
            if len(code) >= 4 and confirm(
                self,
                "Barcode Not Found",
                f"No product matched '{code}'.\n\nQuick-register this item now and add to bill?",
            ):
                self._quick_add_unknown_barcode(code)

        run_async(
            lookup,
            on_success=lambda it: (self._handle_item_picked(it), self.scan_input.setFocus()),
            on_error=_on_not_found,
        )

    def _add_to_cart(self, item: dict, forced_qty: float | None = None):
        ckey = str(item.get("cart_key") or f"{item.get('source', 'product')}:{item['id']}")
        self.last_scanned_id = ckey
        add_q = round(float(forced_qty), 3) if forced_qty is not None else 1.0
        self._scan_undo_stack.append((ckey, add_q))
        if len(self._scan_undo_stack) > 50:
            self._scan_undo_stack.pop(0)
        ex = next((c for c in self.cart if str(c.get("cart_key") or f"{c.get('source', 'product')}:{c['id']}") == ckey), None)
        if ex:
            ex["quantity"] = round(float(ex["quantity"]) + add_q, 3)
            new_q = ex["quantity"]
            self.cart.remove(ex)
            self.cart.insert(0, ex)
        else:
            new_q = add_q
            self.cart.insert(0, {**item, "cart_key": ckey, "quantity": add_q, "unit_discount": 0.0})
        self._render_cart()
        stk = float(item.get("stock") or 0)
        if stk > 0 and new_q > stk:
            self._set_status(
                f"⚠ Low Stock: {item['name']} — Billing {new_q:g} {item.get('unit') or 'pcs'} (Available: {stk:g})",
                is_error=True,
            )
        else:
            self._set_status(f"Added: {item['name']} ({add_q:g} {item.get('unit') or 'pcs'})  ·  Rate {fmt_inr(item['price'])}")

    def _change_qty(self, idx: int, delta: float):
        if not (0 <= idx < len(self.cart)):
            return
        new_q = round(float(self.cart[idx]["quantity"]) + delta, 3)
        if new_q <= 0:
            self.cart.pop(idx)
        else:
            self.cart[idx]["quantity"] = new_q
        self._render_cart()
        if self.focus_mode_btn.isChecked():
            self.scan_input.setFocus()

    def _edit_qty_dialog(self, idx: int):
        if not (0 <= idx < len(self.cart)):
            return
        it = self.cart[idx]
        val, ok = prompt_double(
            self, "Set Quantity", f"{it['name']} ({it['unit']}):",
            float(it["quantity"]), 0.01, 9999.0, 3,
        )
        if ok:
            it["quantity"] = round(val, 3)
            self._render_cart()

    def _edit_disc_dialog(self, idx: int):
        if not (0 <= idx < len(self.cart)):
            return
        it = self.cart[idx]
        rate = float(it["price"])
        cost = float(it.get("cost") or 0)
        max_disc = max(0.0, rate - cost) if cost > 0 else rate
        val, ok = prompt_double(
            self,
            "Item Discount (₹ / unit)",
            f"{it['name']}\nSelling Rate: {fmt_inr(rate)}" + (f"  ·  Min allowed (Cost): {fmt_inr(cost)}" if cost > 0 else ""),
            float(it.get("unit_discount") or 0),
            0.0,
            max_disc,
            2,
        )
        if ok:
            it["unit_discount"] = round(val, 2)
            self._render_cart()

    def _remove_idx(self, idx: int):
        if 0 <= idx < len(self.cart):
            self.cart.pop(idx)
            self._render_cart()
        if self.focus_mode_btn.isChecked():
            self.scan_input.setFocus()

    def _is_admin_viewer(self) -> bool:
        u = load_config().get("user") or {}
        if u.get("is_superuser"):
            return True
        return str(u.get("role") or "").upper() in ("ADMIN", "CEO")

    def _apply_admin_profit_role(self):
        can_see = self._is_admin_viewer()
        if hasattr(self, "profit_toggle_btn"):
            self.profit_toggle_btn.setVisible(can_see)
            self.profit_toggle_btn.setText("Hide Profit" if self._show_profit else "Show Profit")
        if hasattr(self, "profit_row_w"):
            self.profit_row_w.setVisible(can_see and self._show_profit)

    def _toggle_profit_visibility(self):
        if not self._is_admin_viewer():
            return
        self._show_profit = not self._show_profit
        self._apply_admin_profit_role()
        self._render_cart()

    def _make_item_cell_widget(self, it: dict, is_latest: bool, dark: bool) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 5, 8, 5)
        v.setSpacing(2)

        nm = _ElidedLabel(it["name"])
        nm.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {'#F8FAFC' if dark else '#172B4D'}; background: transparent;"
        )
        v.addWidget(nm)

        meta = " · ".join(p for p in (it.get("barcode") or "", (it.get("unit") or "pcs").upper()) if p)
        if self._is_admin_viewer() and getattr(self, "_show_profit", False):
            cost = float(it.get("cost") or 0)
            rate = float(it.get("price") or 0)
            ud = float(it.get("unit_discount") or 0)
            qty = float(it.get("quantity") or 1)
            net_rev = max(0.0, (rate - ud) * qty)
            if cost > 0:
                prof = net_rev - (cost * qty)
                pct = (prof / net_rev * 100.0) if net_rev > 0 else 0.0
                pcol = "#4ADE80" if prof >= 0 else "#F87171"
                sub = QLabel(f"{meta}   ·   <span style='color:{pcol}; font-weight:700;'>Profit {fmt_inr(prof)} ({pct:.0f}%)</span>")
                sub.setTextFormat(Qt.TextFormat.RichText)
            else:
                sub = QLabel(f"{meta}   ·   <span style='color:#64748B;'>Cost not set</span>")
                sub.setTextFormat(Qt.TextFormat.RichText)
        else:
            sub = QLabel(meta)
        sub.setStyleSheet(
            f"font-size: 10.5px; color: {'#94A3B8' if dark else '#64748B'}; background: transparent;"
        )
        v.addWidget(sub)
        return w

    def _make_qty_stepper(self, idx: int, qty: float, unit: str, dark: bool) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        h = QHBoxLayout(w)
        h.setContentsMargins(4, 0, 4, 0)
        h.setSpacing(4)
        h.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        minus_b = QPushButton("−")
        minus_b.setFixedSize(28, 28)
        minus_b.setCursor(Qt.CursorShape.PointingHandCursor)
        minus_b.setStyleSheet(
            f"QPushButton {{ background: {'#17253D' if dark else '#EEF2F6'}; color: {'#F8FAFC' if dark else '#172B4D'}; "
            f"border: 1px solid {'#2A3F63' if dark else '#CBD5E1'}; border-radius: 7px; font-size: 15px; font-weight: 800; padding: 0; }}"
            "QPushButton:hover { background: #213A63; color: #FFFFFF; }"
        )
        step = 0.25 if (not is_piece_unit(unit) and str(unit or "").strip().lower() in ("kg", "kgs", "l", "ltr", "litre", "liter")) else 1.0
        minus_b.clicked.connect(lambda checked=False, i=idx, s=step: self._change_qty(i, -s))

        u_short = str(unit or "pcs").strip().lower()[:4]
        qty_b = QPushButton(f"{qty:g} {u_short}")
        qty_b.setFixedHeight(28)
        qty_b.setMinimumWidth(62)
        qty_b.setCursor(Qt.CursorShape.PointingHandCursor)
        qty_b.setToolTip(f"Quantity: {qty:g} {unit} — click to enter exact quantity (e.g. 0.5, 1.25)")
        qty_b.setStyleSheet(
            f"QPushButton {{ background: {'#0E1828' if dark else '#F8FAFC'}; color: {'#F8FAFC' if dark else '#172B4D'}; "
            f"border: 1px solid {'#2A3F63' if dark else '#CBD5E1'}; border-radius: 7px; font-size: 12px; font-weight: 800; padding: 0 5px; }}"
            "QPushButton:hover { border-color: #4ADE80; }"
        )
        qty_b.clicked.connect(lambda checked=False, i=idx: self._edit_qty_dialog(i))

        plus_b = QPushButton("+")
        plus_b.setFixedSize(28, 28)
        plus_b.setCursor(Qt.CursorShape.PointingHandCursor)
        plus_b.setStyleSheet(
            "QPushButton { background: #16A34A; color: #FFFFFF; border: 1px solid #15803D; "
            "border-radius: 7px; font-size: 15px; font-weight: 800; padding: 0; }"
            "QPushButton:hover { background: #15803D; }"
        )
        plus_b.clicked.connect(lambda checked=False, i=idx, s=step: self._change_qty(i, s))

        h.addWidget(minus_b)
        h.addWidget(qty_b, 1)
        h.addWidget(plus_b)
        return w

    def _make_disc_btn(self, idx: int, udisc: float, qty: float, dark: bool) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        h = QHBoxLayout(w)
        h.setContentsMargins(4, 0, 4, 0)
        h.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn = QPushButton(f"−₹{udisc * qty:g}" if udisc > 0 else "Disc")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(28)
        btn.setMinimumWidth(68)
        btn.setToolTip(
            f"Per-unit: {fmt_inr(udisc)} × {qty:g} = {fmt_inr(udisc * qty)}. Click to edit."
            if udisc > 0
            else "Add manual per-unit discount (cost-floor protected)"
        )
        if udisc > 0:
            btn.setStyleSheet(
                f"QPushButton {{ background: {'#3B2A0C' if dark else '#FFFBEB'}; color: {'#FCD34D' if dark else '#B45309'}; "
                f"border: 1px solid {'#D97706' if dark else '#FCD34D'}; border-radius: 7px; "
                "font-size: 11px; font-weight: 700; padding: 0 8px; }"
            )
        else:
            btn.setStyleSheet(
                f"QPushButton {{ background: {'#17253D' if dark else '#F1F5F9'}; color: {'#CBD5E1' if dark else '#475569'}; "
                f"border: 1px solid {'#2A3F63' if dark else '#CBD5E1'}; border-radius: 7px; "
                "font-size: 11.5px; font-weight: 600; padding: 0 8px; }"
                "QPushButton:hover { background: #213A63; color: #FFFFFF; }"
            )
        btn.clicked.connect(lambda checked=False, i=idx: self._edit_disc_dialog(i))
        h.addWidget(btn)
        return w

    def _make_remove_btn(self, idx: int, dark: bool) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 4, 0)
        h.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn = QPushButton("×")
        btn.setFixedSize(28, 28)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("Remove item from bill")
        btn.setStyleSheet(
            f"QPushButton {{ background: {'#33141A' if dark else '#FEE2E2'}; border: 1px solid {'#7F1D1D' if dark else '#FCA5A5'}; "
            f"color: {'#F87171' if dark else '#DC2626'}; font-size: 16px; font-weight: 800; padding: 0; border-radius: 7px; }}"
            "QPushButton:hover { background: #DC2626; border-color: #DC2626; color: #FFFFFF; }"
        )
        btn.clicked.connect(lambda checked=False, i=idx: self._remove_idx(i))
        h.addWidget(btn)
        return w

    def _render_cart(self):
        has_items = len(self.cart) > 0
        self.empty_box.setVisible(not has_items)
        self.bill_tbl.setVisible(has_items)

        # Explicitly hide, detach & delete old cell widgets so Qt never flashes ghost widgets at (0, 0)!
        for r in range(self.bill_tbl.rowCount()):
            for c in (1, 4, 5, 7):
                old_w = self.bill_tbl.cellWidget(r, c)
                if old_w is not None:
                    old_w.hide()
                    self.bill_tbl.removeCellWidget(r, c)
                    old_w.setParent(None)
                    old_w.deleteLater()
        self.bill_tbl.clearContents()
        self.bill_tbl.setRowCount(0)

        dark = self._is_dark()
        self.bill_tbl.setRowCount(len(self.cart))
        total_qty = 0.0

        for row, it in enumerate(self.cart):
            self.bill_tbl.setRowHeight(row, 52)
            ckey = str(it.get("cart_key") or f"{it.get('source', 'product')}:{it['id']}")
            is_latest = ckey == str(self.last_scanned_id)
            qty = float(it["quantity"])
            unit = str(it.get("unit") or "pcs")
            total_qty += qty
            mrp = float(it["mrp"])
            rate = float(it["price"])
            ud = float(it.get("unit_discount") or 0)
            lt = max(0.0, (rate - ud) * qty)

            if is_latest:
                row_bg = QColor("#0D2E20" if dark else "#ECFDF5")
            elif row % 2 == 1:
                row_bg = QColor("#0F1A2C" if dark else "#F8FAFC")
            else:
                row_bg = QColor("#121D30" if dark else "#FFFFFF")

            # Col 0: #
            num_item = QTableWidgetItem(str(row + 1))
            num_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            num_item.setForeground(QColor("#4ADE80" if (is_latest and dark) else ("#15803D" if is_latest else "#94A3B8")))
            f = num_item.font(); f.setBold(is_latest); num_item.setFont(f)
            self.bill_tbl.setItem(row, 0, num_item)

            # Col 1: Item Name + Barcode/Unit subtitle (with SCANNED badge on latest)
            bg_item = QTableWidgetItem("")
            self.bill_tbl.setItem(row, 1, bg_item)
            self.bill_tbl.setCellWidget(row, 1, self._make_item_cell_widget(it, is_latest, dark))

            # Col 2: MRP (strikethrough when > rate)
            mrp_item = QTableWidgetItem(fmt_inr(mrp, 0))
            mrp_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            mrp_item.setForeground(QColor("#94A3B8"))
            if mrp > rate:
                mf = mrp_item.font(); mf.setStrikeOut(True); mrp_item.setFont(mf)
            self.bill_tbl.setItem(row, 2, mrp_item)

            # Col 3: Selling Rate
            rate_item = QTableWidgetItem(fmt_inr(rate))
            rate_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            rate_item.setForeground(QColor("#CBD5E1" if dark else "#334155"))
            self.bill_tbl.setItem(row, 3, rate_item)

            # Col 4: Inline Qty Stepper (− qty unit +)
            self.bill_tbl.setItem(row, 4, QTableWidgetItem(""))
            self.bill_tbl.setCellWidget(row, 4, self._make_qty_stepper(row, qty, unit, dark))

            # Col 5: Manual Discount button
            self.bill_tbl.setItem(row, 5, QTableWidgetItem(""))
            self.bill_tbl.setCellWidget(row, 5, self._make_disc_btn(row, ud, qty, dark))

            # Col 6: Line Total
            tot_item = QTableWidgetItem(fmt_inr(lt))
            tot_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            tot_item.setForeground(QColor("#4ADE80" if dark else "#15803D"))
            tf = tot_item.font(); tf.setBold(True); tf.setPointSize(tf.pointSize() + 1); tot_item.setFont(tf)
            self.bill_tbl.setItem(row, 6, tot_item)

            # Col 7: Red Remove ×
            self.bill_tbl.setItem(row, 7, QTableWidgetItem(""))
            self.bill_tbl.setCellWidget(row, 7, self._make_remove_btn(row, dark))

            for c in range(8):
                cell = self.bill_tbl.item(row, c)
                if cell is not None:
                    cell.setBackground(row_bg)

        self.bill_hdr.setText(_format_cart_header_summary(self.cart))
        self._recalc()
        self._persist_active_draft()
        if hasattr(self, "_reward_timer"):
            self._reward_timer.start(400)

    def _mrp_total(self) -> float:
        return sum(float(c["mrp"]) * float(c["quantity"]) for c in self.cart)

    def _rate_total(self) -> float:
        return sum(float(c["price"]) * float(c["quantity"]) for c in self.cart)

    def _item_disc_total(self) -> float:
        return sum(float(c.get("unit_discount") or 0) * float(c["quantity"]) for c in self.cart)

    def _subtotal(self) -> float:
        return sum(max(0.0, (float(c["price"]) - float(c.get("unit_discount") or 0)) * float(c["quantity"])) for c in self.cart)

    def _active_loyalty_disc(self) -> float:
        if self.apply_loyalty_cb.isChecked() and self._loyalty_milestone_id and self._loyalty_discount_amt > 0:
            return round(self._loyalty_discount_amt, 2)
        return 0.0

    def _auto_tier_discount(self) -> tuple[float, str]:
        """Compute best matching active PosDiscountTier automatically on current subtotal."""
        if not self.cart or not getattr(self, "_discount_tiers", None):
            return 0.0, ""
        sub = self._subtotal()
        best_amt = 0.0
        best_name = ""
        for t in self._discount_tiers:
            if not t.get("is_active", True):
                continue
            min_o = float(t.get("min_order_amount") or 0)
            if sub < min_o:
                continue
            dtype = str(t.get("discount_type") or "PERCENTAGE").upper()
            val = float(t.get("discount_value") or 0)
            amt = round(sub * val / 100.0, 2) if dtype == "PERCENTAGE" else round(val, 2)
            max_cap = float(t.get("max_discount_amount") or 0)
            if max_cap > 0:
                amt = min(amt, max_cap)
            if amt > best_amt:
                best_amt = amt
                best_name = str(t.get("name") or f"Tier ({min_o:g}+)")
        return round(min(best_amt, sub), 2), best_name

    def _max_safe_bill_discount(self) -> float:
        """Margin-safe maximum bill discount above total line cost."""
        sub = self._subtotal()
        known_cost = sum(float(c.get("cost") or 0) * float(c.get("quantity") or 0) for c in self.cart if float(c.get("cost") or 0) > 0)
        if known_cost <= 0:
            return sub
        return max(0.0, round(sub - known_cost, 2))

    def _quick_tender(self, mode: str, val: float):
        grand = self._total()
        if mode == "exact":
            self.cash_recv.setValue(grand)
        else:
            cur = float(self.cash_recv.value())
            self.cash_recv.setValue(round(cur + val, 2))

    def _refresh_shift_status(self):
        sid = load_config().get("active_store_id")
        cname = str(load_config().get("terminal_name") or "Counter 1").strip()
        if not sid:
            return

        def _on_shift(raw):
            d = raw.get("shift") if isinstance(raw, dict) and "shift" in raw else raw
            self._active_shift_info = d if isinstance(d, dict) else None
            if isinstance(d, dict) and d.get("id") and str(d.get("status") or "").upper() == "OPEN":
                self.shift_pill.setText(f"● Shift #{d['id']} OPEN")
                self.shift_pill.setStyleSheet(
                    "QPushButton { background: #0D2E20; color: #4ADE80; border: 1px solid #166534; "
                    "border-radius: 6px; padding: 0 9px; font-size: 10.5px; font-weight: 700; }"
                )
            else:
                self.shift_pill.setText("⚠ No Open Shift")
                self.shift_pill.setStyleSheet(
                    "QPushButton { background: #3B2606; color: #FDE68A; border: 1px solid #92400E; "
                    "border-radius: 6px; padding: 0 9px; font-size: 10.5px; font-weight: 700; }"
                )

        run_async(
            api.get,
            on_success=_on_shift,
            on_error=lambda _: None,
            path="/admin/pos-shifts/current_shift/",
            params={"store_id": sid, "counter_name": cname},
            timeout=4.0,
        )

    def _apply_coupon_code(self):
        code = self.coupon_in.text().strip().upper()
        if not code:
            self._applied_coupon_code = ""
            self._applied_coupon_disc = 0.0
            self.coupon_status_lbl.hide()
            self._recalc()
            return
        if not self.cart:
            show_info(self, "Empty Bill", "Add items before applying a promo coupon.")
            return
        sid = load_config().get("active_store_id")
        self.coupon_btn.setEnabled(False)

        def _ok(res):
            self.coupon_btn.setEnabled(True)
            disc = float((res or {}).get("discount_amount") or 0)
            self._applied_coupon_code = code
            self._applied_coupon_disc = round(disc, 2)
            self.coupon_status_lbl.setText(f"✓ Coupon {code} applied: −{fmt_inr(self._applied_coupon_disc)}")
            self.coupon_status_lbl.show()
            self._recalc()

        def _err(msg):
            self.coupon_btn.setEnabled(True)
            self._applied_coupon_code = ""
            self._applied_coupon_disc = 0.0
            self.coupon_status_lbl.hide()
            self._recalc()
            show_error(self, "Coupon Invalid", msg)

        run_async(
            api.post,
            on_success=_ok,
            on_error=_err,
            path="/orders/validate_coupon/",
            json_body={"code": code, "subtotal": round(self._subtotal(), 2), "store_id": sid},
        )

    def _on_store_loaded(self, d):
        if isinstance(d, dict):
            self.active_store = d
            tcfg = d.get("terminal_config") or {}
            updates = {}
            if "round_off_enabled" in tcfg or "round_off_mode" in tcfg:
                updates["round_off_enabled"] = bool(tcfg.get("round_off_enabled", True))
                updates["round_off_mode"] = str(tcfg.get("round_off_mode") or "NEAREST").upper()
            if updates:
                save_config(updates)
                if "round_off_enabled" in updates and not self._ro_user_override:
                    self.round_off_cb.blockSignals(True)
                    self.round_off_cb.setChecked(updates["round_off_enabled"])
                    self.round_off_cb.blockSignals(False)
            persist_store_features_locally(d)
            self._apply_feature_flags(d)
            self._recalc()

    def _round_off_config(self) -> tuple[bool, str]:
        tcfg = (self.active_store or {}).get("terminal_config") if isinstance(self.active_store, dict) else {}
        cfg = load_config()
        en = tcfg.get("round_off_enabled", cfg.get("round_off_enabled", True)) if isinstance(tcfg, dict) else cfg.get("round_off_enabled", True)
        mode = str((tcfg.get("round_off_mode") if isinstance(tcfg, dict) else None) or cfg.get("round_off_mode") or "NEAREST").upper()
        return bool(en), mode

    def _raw_total(self) -> float:
        tier_d, _ = self._auto_tier_discount()
        cpn_d = float(getattr(self, "_applied_coupon_disc", 0.0) or 0.0)
        return max(0.0, round(self._subtotal() - float(self.bill_disc.value()) - tier_d - cpn_d - self._active_loyalty_disc() + float(self.bag_fee.value()), 2))

    def _round_off_amount(self) -> float:
        import math
        # Round-off applies STRICTLY to Cash payments only!
        if self.pay_method_val != "CASH":
            return 0.0
        if not self.round_off_cb.isChecked():
            return 0.0
        _en, mode = self._round_off_config()
        raw = self._raw_total()
        if raw <= 0:
            return 0.0
        if mode == "FLOOR":
            target = float(math.floor(raw))
        elif mode == "CEIL":
            target = float(math.ceil(raw))
        else:
            # Standard half-up rounding (e.g. 19.50 -> 20, 19.49 -> 19)
            target = float(math.floor(raw + 0.5))
        return round(target - raw, 2)

    def _total(self) -> float:
        return max(0.0, round(self._raw_total() + self._round_off_amount(), 2))

    def _recalc(self):
        total_qty = sum(float(c["quantity"]) for c in self.cart)
        mrp_tot = self._mrp_total()
        mrp_save = max(0.0, mrp_tot - self._rate_total())
        item_d = self._item_disc_total()
        bill_d = float(self.bill_disc.value())
        tier_d, tier_nm = self._auto_tier_discount()
        cpn_d = float(getattr(self, "_applied_coupon_disc", 0.0) or 0.0)
        loy_d = self._active_loyalty_disc()
        bag = float(self.bag_fee.value())
        sub = self._subtotal()
        ro_amt = self._round_off_amount()
        grand = self._total()
        all_bill_disc = round(bill_d + tier_d + cpn_d + loy_d, 2)
        total_save = mrp_save + item_d + all_bill_disc

        if hasattr(self, "tier_disc_lbl"):
            if tier_d > 0:
                self.tier_disc_lbl.setText(f"★ Auto Tier Offer ({tier_nm}): −{fmt_inr(tier_d)}")
                self.tier_disc_lbl.show()
            else:
                self.tier_disc_lbl.hide()

        # Live Cost-Floor warning on manual bill discount
        max_safe = self._max_safe_bill_discount()
        if bill_d > 0 and max_safe < sub and all_bill_disc > max_safe + 0.01:
            self.bill_disc.setToolTip(f"⚠ Exceeds margin cost floor ({fmt_inr(max_safe)} max safe) — Manager PIN required at checkout.")
        else:
            self.bill_disc.setToolTip("")

        # Update right-side compact Summary Box (including GST & Round-Off)
        gst_incl = 0.0
        disc_ratio = max(0.0, (sub - all_bill_disc) / sub) if sub > 0 else 1.0
        for c in self.cart:
            gr = float(c.get("gst_rate") or 0)
            if gr > 0:
                line_net = max(0.0, (float(c["price"]) - float(c.get("unit_discount") or 0)) * float(c["quantity"])) * disc_ratio
                gst_incl += line_net * gr / (100.0 + gr)
        qty_summary = _format_cart_qty_parts(self.cart)
        self.sum_items_val.setText(f"{len(self.cart)}  ({qty_summary})" if qty_summary else str(len(self.cart)))
        self.sum_mrp_val.setText(fmt_inr(mrp_tot))
        self.sum_mrp_save_val.setText(f"−{fmt_inr(mrp_save)}" if mrp_save > 0 else "₹0.00")
        self.sum_item_disc_val.setText(f"−{fmt_inr(item_d)}" if item_d > 0 else "₹0.00")
        self.sum_bill_disc_val.setText(f"−{fmt_inr(all_bill_disc)}" if all_bill_disc > 0 else "₹0.00")
        if hasattr(self, "sum_gst_val"):
            self.sum_gst_val.setText(fmt_inr(gst_incl))
        self.sum_bag_val.setText(fmt_inr(bag))
        if hasattr(self, "sum_ro_val"):
            self.sum_ro_val.setText(f"{ro_amt:+.2f}" if abs(ro_amt) >= 0.01 else "₹0.00")
        self._apply_admin_profit_role()
        if self._is_admin_viewer() and getattr(self, "_show_profit", False) and hasattr(self, "sum_profit_val"):
            tot_cost = sum(float(c.get("cost") or 0) * float(c.get("quantity") or 0) for c in self.cart if float(c.get("cost") or 0) > 0)
            net_sales = max(0.0, sub - all_bill_disc)
            if tot_cost > 0:
                est_prof = net_sales - tot_cost
                est_pct = (est_prof / net_sales * 100.0) if net_sales > 0 else 0.0
                pcol = "#4ADE80" if est_prof >= 0 else "#F87171"
                self.sum_profit_val.setText(f"{fmt_inr(est_prof)}  ({est_pct:.1f}%)")
                self.sum_profit_val.setStyleSheet(f"font-size: 12px; font-weight: 800; color: {pcol}; background: transparent;")
            else:
                self.sum_profit_val.setText("Cost N/A")
                self.sum_profit_val.setStyleSheet("font-size: 11px; font-weight: 600; color: #94A3B8; background: transparent;")

        self.sub_lbl.setText(f"Subtotal: {fmt_inr(sub)}" + (f"  ·  Bag: {fmt_inr(bag)}" if bag > 0 else ""))
        ro_txt = f"  ·  Round Off: {ro_amt:+.2f}" if abs(ro_amt) >= 0.01 else ""
        self.disc_lbl.setText(f"Discount: −{fmt_inr(item_d + all_bill_disc)}{ro_txt}")
        if hasattr(self, "ro_badge_lbl"):
            if self.pay_method_val != "CASH":
                self.ro_badge_lbl.setText("Exact amount")
                self.ro_badge_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #64748B;")
            elif not self.round_off_cb.isChecked():
                self.ro_badge_lbl.setText("OFF")
                self.ro_badge_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #94A3B8;")
            elif abs(ro_amt) >= 0.01:
                self.ro_badge_lbl.setText(f"{ro_amt:+.2f}")
                self.ro_badge_lbl.setStyleSheet("font-size: 10.5px; font-weight: 800; color: #4ADE80;")
            else:
                self.ro_badge_lbl.setText("₹0.00")
                self.ro_badge_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #64748B;")
        self.grand_lbl.setText(fmt_inr(grand))
        self.charge_btn.setText(f"Charge {fmt_inr(grand)}  (F10)")

        if total_save > 0.01:
            self.savings_chip.setText(f"Customer saves {fmt_inr(total_save, 0)}")
            self.savings_chip.show()
        else:
            self.savings_chip.hide()

        recv = float(self.cash_recv.value())
        dark = self._is_dark()
        if recv <= 0:
            self.change_lbl.setText("Return: ₹0.00")
            self.change_lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 700; color: {'#94A3B8' if dark else '#64748B'};")
        elif recv < grand:
            self.change_lbl.setText(f"Short: {fmt_inr(grand - recv)}")
            self.change_lbl.setStyleSheet(f"font-size: 12.5px; font-weight: 800; color: {'#F87171' if dark else '#DC2626'};")
        else:
            self.change_lbl.setText(f"Return: {fmt_inr(recv - grand)}")
            self.change_lbl.setStyleSheet(f"font-size: 13px; font-weight: 800; color: {'#4ADE80' if dark else '#15803D'};")

        # Update Split payment live balance status
        if self.pay_method_val == "MIXED":
            sp_sum = round(
                float(self.sp_cash.value()) + float(self.sp_upi.value())
                + float(self.sp_card.value()) + float(self.sp_cheque.value())
                + float(self.sp_paylater.value()),
                2,
            )
            diff = round(grand - sp_sum, 2)
            if grand <= 0 and sp_sum <= 0:
                self.split_status_lbl.setText("Remaining: ₹0.00")
                self.split_status_lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #64748B; background: transparent; border: none;")
            elif abs(diff) < 0.01 and grand > 0:
                self.split_status_lbl.setText("Matched ✓")
                self.split_status_lbl.setStyleSheet(f"font-size: 11px; font-weight: 800; color: {'#4ADE80' if dark else '#15803D'}; background: transparent; border: none;")
            elif diff > 0:
                self.split_status_lbl.setText(f"Remaining: {fmt_inr(diff)}")
                self.split_status_lbl.setStyleSheet(f"font-size: 11px; font-weight: 700; color: {'#FBBF24' if dark else '#D97706'}; background: transparent; border: none;")
            else:
                self.split_status_lbl.setText(f"Over by: {fmt_inr(abs(diff))}")
                self.split_status_lbl.setStyleSheet(f"font-size: 11px; font-weight: 800; color: {'#F87171' if dark else '#DC2626'}; background: transparent; border: none;")
        self._schedule_display_sync(250)

    def _check_loyalty_and_gifts(self):
        if not getattr(self, "_features", resolve_features(self.active_store)).get("loyalty_offers", True):
            self._loyalty_milestone_id = None
            self._loyalty_discount_amt = 0.0
            self.reward_lbl.hide()
            self.apply_loyalty_cb.setChecked(False)
            self.apply_loyalty_cb.hide()
            return
        if not self.cart:
            self._loyalty_milestone_id = None
            self._loyalty_discount_amt = 0.0
            self.reward_lbl.hide()
            self.apply_loyalty_cb.setChecked(False)
            self.apply_loyalty_cb.hide()
            return
        sid = load_config().get("active_store_id")
        items_payload = [
            (
                {"pos_item_id": it["pos_item_id"], "quantity": it["quantity"]}
                if it.get("pos_item_id")
                else {"product_id": it["id"], "quantity": it["quantity"]}
            )
            for it in self.cart
        ]
        phone = self.cust_phone.text().strip()

        def fetch():
            msgs = []
            loy_id = None
            loy_amt = 0.0
            loy_label = ""
            try:
                g = api.post("/orders/pos_gift_preview/", json_body={"store_id": sid, "items": items_payload}, timeout=4.0)
                if isinstance(g, dict):
                    bg = g.get("best_gift") or g.get("gift")
                    nm_g = g.get("near_miss_gift")
                    if bg and (g.get("eligible", True) or g.get("best_gift")):
                        gname = bg.get("gift_item_name") or bg.get("name") or bg.get("title") or "Free Gift"
                        msgs.append(f"🎁 Free Gift Unlocked: {gname}")
                    elif isinstance(nm_g, dict):
                        gap = float(nm_g.get("amount_needed") or nm_g.get("remaining") or 0)
                        gname = nm_g.get("gift_item_name") or nm_g.get("title") or "Free Gift"
                        if gap > 0:
                            msgs.append(f"Add {fmt_inr(gap, 0)} more for FREE {gname}")
            except Exception:
                pass
            if len(phone) >= 10:
                try:
                    ly = api.post("/orders/pos_loyalty_preview/", json_body={"store_id": sid, "customer_phone": phone, "items": items_payload}, timeout=4.0)
                    if isinstance(ly, dict) and ly.get("eligible") and float(ly.get("suggested_discount") or 0) > 0:
                        um = ly.get("unlocked_milestone") or {}
                        loy_id = um.get("id")
                        loy_amt = float(ly.get("suggested_discount") or 0)
                        mname = (um.get("name") or "Milestone").replace(" Milestone", "")
                        loy_label = f"Apply {mname} (−{fmt_inr(loy_amt)})"
                        msgs.append(f"Loyalty Unlocked ({mname}): Safe −{fmt_inr(loy_amt)}")
                    elif isinstance(ly, dict) and ly.get("next_milestone"):
                        nm = ly["next_milestone"]
                        msgs.append(f"Next reward: {nm.get('name')} ({fmt_inr(nm.get('remaining_to_unlock') or 0, 0)} away)")
                except Exception:
                    pass
            return "  ·  ".join(msgs), loy_id, loy_amt, loy_label

        def apply_res(res):
            msg, loy_id, loy_amt, loy_label = res
            self._loyalty_milestone_id = loy_id
            self._loyalty_discount_amt = loy_amt
            if msg:
                self.reward_lbl.setText(msg)
                self.reward_lbl.show()
            else:
                self.reward_lbl.hide()
            if loy_id and loy_amt > 0:
                self.apply_loyalty_cb.setText(loy_label)
                self.apply_loyalty_cb.show()
            else:
                self.apply_loyalty_cb.setChecked(False)
                self.apply_loyalty_cb.hide()
            self._recalc()

        run_async(fetch, on_success=apply_res)

    def _serialize_active_bill(self, auto_saved: bool = False, reason: str = "", hold_token: str = "", hold_note: str = "") -> dict:
        return {
            "time": datetime.now().strftime("%H:%M"),
            "saved_at": datetime.now().isoformat(),
            "auto_saved": bool(auto_saved),
            "reason": reason,
            "hold_token": hold_token,
            "hold_note": hold_note,
            "customer_name": self.cust_name.text().strip(),
            "customer_phone": self.cust_phone.text().strip(),
            "cart": list(self.cart),
            "bill_disc": float(self.bill_disc.value()),
            "bag_fee": float(self.bag_fee.value()),
            "pay_method": self.pay_method_val,
            "cash_recv": float(self.cash_recv.value()),
            "sp_cash": float(self.sp_cash.value()),
            "sp_upi": float(self.sp_upi.value()),
            "sp_card": float(self.sp_card.value()),
            "sp_cheque": float(self.sp_cheque.value()),
            "sp_paylater": float(self.sp_paylater.value()),
            "ref_in": self.ref_in.text().strip(),
            "round_off_checked": bool(self.round_off_cb.isChecked()),
            "ro_user_override": bool(self._ro_user_override),
            "total": self._total(),
        }

    def _restore_bill_snapshot(self, b: dict):
        self._ui_ready = False
        try:
            self.cart = list(b.get("cart") or [])
            self.last_scanned_id = str(self.cart[0]["id"]) if self.cart else None
            self.cust_name.setText(str(b.get("customer_name") or ""))
            self.cust_phone.setText(str(b.get("customer_phone") or ""))
            self.bill_disc.setValue(float(b.get("bill_disc") or 0))
            self.bag_fee.setValue(float(b.get("bag_fee") or 0))
            self.cash_recv.setValue(float(b.get("cash_recv") or 0))
            self.sp_cash.setValue(float(b.get("sp_cash") or 0))
            self.sp_upi.setValue(float(b.get("sp_upi") or 0))
            self.sp_card.setValue(float(b.get("sp_card") or 0))
            self.sp_cheque.setValue(float(b.get("sp_cheque") or 0))
            self.sp_paylater.setValue(float(b.get("sp_paylater") or 0))
            self.ref_in.setText(str(b.get("ref_in") or ""))
            if "round_off_checked" in b:
                self.round_off_cb.blockSignals(True)
                self.round_off_cb.setChecked(bool(b.get("round_off_checked")))
                self.round_off_cb.blockSignals(False)
                self._ro_user_override = bool(b.get("ro_user_override", False))
            pm = str(b.get("pay_method") or "CASH").upper()
            if pm in self._pay_btns:
                self._set_pay_method(pm)
        finally:
            self._ui_ready = True
        self._update_phone_validation()
        self._render_cart()

    def _set_catalog(self, items: list[dict]):
        self.catalog = list(items or [])
        by_bc: dict[str, dict] = {}
        by_sku: dict[str, dict] = {}
        by_eg: dict[str, dict] = {}
        by_plu: dict[str, dict] = {}
        for it in self.catalog:
            bc = str(it.get("barcode") or "").strip()
            if bc and bc not in by_bc:
                by_bc[bc] = it
            sk = str(it.get("sku") or "").strip().lower()
            if sk and sk not in by_sku:
                by_sku[sk] = it
            for g in (it.get("extra_gtins") or []):
                gs = str(g).strip()
                if gs and gs not in by_eg:
                    by_eg[gs] = it
            if bool(it.get("is_loose")):
                try:
                    by_plu[plu_for_item(it)] = it
                except Exception:
                    pass
        self._by_barcode = by_bc
        self._by_sku = by_sku
        self._by_extra_gtin = by_eg
        self._by_plu = by_plu

    def _find_exact_item(self, code: str) -> dict | None:
        c = str(code or "").strip()
        if not c:
            return None
        return (
            self._by_barcode.get(c)
            or self._by_sku.get(c.lower())
            or self._by_extra_gtin.get(c)
        )

    def _persist_active_draft(self):
        if not getattr(self, "_ui_ready", False):
            return
        if hasattr(self, "_draft_save_timer"):
            self._draft_save_timer.start(350)
        else:
            self._flush_active_draft()

    def _flush_active_draft(self):
        if not getattr(self, "_ui_ready", False):
            return
        if self.cart:
            _save_active_draft(self._serialize_active_bill(auto_saved=True, reason="Live draft"))
        else:
            _clear_active_draft()

    def _refresh_held_badge(self, count: int | None = None):
        n = len(_load_held()) if count is None else int(count)
        self.held_btn.setText(f"Held ({n}) · F6")

    def _recover_pending_draft(self):
        draft = _load_active_draft()
        if draft and draft.get("cart"):
            bills = _load_held()
            draft["auto_saved"] = True
            draft["reason"] = "Recovered after unexpected close"
            draft["hold_token"] = draft.get("hold_token") or _next_hold_token(bills)
            bills.insert(0, draft)
            _save_held(bills)
            _clear_active_draft()
            self._refresh_held_badge(len(bills))
            self._set_status("Recovered interrupted bill into Held (F6) — click Held to resume.")

    def auto_hold_if_needed(self, reason: str = "Auto-saved on close") -> bool:
        """Idempotently push any active non-empty bill into Held Bills before close/sign-out/crash."""
        if not self.cart:
            if hasattr(self, "_draft_save_timer"):
                self._draft_save_timer.stop()
            _clear_active_draft()
            return False
        if hasattr(self, "_draft_save_timer"):
            self._draft_save_timer.stop()
        bills = _load_held()
        tok = _next_hold_token(bills)
        bills.insert(0, self._serialize_active_bill(auto_saved=True, reason=reason, hold_token=tok))
        _save_held(bills)
        _clear_active_draft()
        self._reset_bill_state(clear_draft=False)
        self._refresh_held_badge(len(bills))
        return True

    def _reset_bill_state(self, clear_draft: bool = True):
        self._ui_ready = False
        try:
            self.cart = []
            self.last_scanned_id = None
            self.bill_disc.setValue(0)
            self.bag_fee.setValue(0)
            self.cash_recv.setValue(0)
            self.sp_cash.setValue(0)
            self.sp_upi.setValue(0)
            self.sp_card.setValue(0)
            self.sp_cheque.setValue(0)
            self.sp_paylater.setValue(0)
            self.cust_name.clear()
            self.cust_phone.clear()
            self.ref_in.clear()
            self._applied_coupon_code = ""
            self._applied_coupon_disc = 0.0
            self._active_client_bill_id = None
            if hasattr(self, "coupon_in"):
                self.coupon_in.clear()
            if hasattr(self, "coupon_status_lbl"):
                self.coupon_status_lbl.hide()
            self._ro_user_override = False
            en_def, _mode = self._round_off_config()
            self.round_off_cb.blockSignals(True)
            self.round_off_cb.setChecked(en_def)
            self.round_off_cb.blockSignals(False)
            self._loyalty_milestone_id = None
            self._loyalty_discount_amt = 0.0
            self.apply_loyalty_cb.setChecked(False)
            self.apply_loyalty_cb.hide()
        finally:
            self._ui_ready = True
        if clear_draft:
            if hasattr(self, "_draft_save_timer"):
                self._draft_save_timer.stop()
            _clear_active_draft()
        self._update_phone_validation()
        self._render_cart()
        self._broadcast_display_sync(force_idle=True)

    def closeEvent(self, event):
        self.auto_hold_if_needed("Auto-saved on POS close")
        for tname in (
            "_scan_timer",
            "_dev_timer",
            "_reward_timer",
            "_search_timer",
            "_ws_reconnect_timer",
            "_ws_ping_timer",
            "_display_sync_timer",
            "_draft_save_timer",
            "_focus_timer",
        ):
            tmr = getattr(self, tname, None)
            if tmr is not None:
                try:
                    tmr.stop()
                except Exception:
                    pass
        try:
            self._disconnect_scan_ws()
        except Exception:
            pass
        try:
            unsubscribe_settings_change(self._apply_feature_flags)
        except Exception:
            pass
        super().closeEvent(event)

    def _clear_cart(self):
        if self.cart and confirm(self, "Clear Bill", "Remove all scanned items?"):
            self._reset_bill_state(clear_draft=True)
            self.scan_input.setFocus()

    def _hold_bill(self):
        if not self.cart:
            return
        bills = _load_held()
        tok = _next_hold_token(bills)
        has_cust = bool(self.cust_name.text().strip() or self.cust_phone.text().strip())
        hold_note = ""
        if not has_cust:
            preview = ", ".join(str(it.get("name") or "") for it in self.cart[:2])
            if len(self.cart) > 2:
                preview += f" +{len(self.cart) - 2} more"
            dlg = _QuickHoldNoteDialog(self, tok, preview, self._total())
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return
            hold_note = dlg.note_text
        bills.insert(0, self._serialize_active_bill(auto_saved=False, reason="Manual hold", hold_token=tok, hold_note=hold_note))
        _save_held(bills)
        self._reset_bill_state(clear_draft=True)
        self._refresh_held_badge(len(bills))
        tag_s = f" · {hold_note}" if hold_note else ""
        self._set_status(f"Bill {tok}{tag_s} placed on hold (press F6 anytime to resume).")

    def _open_held(self):
        if not _load_held():
            show_info(self, "Held Bills", "No held bills.")
            return
        dlg = HeldBillsDialog(self)
        res = dlg.exec()
        self._refresh_held_badge()
        if res and dlg.selected_bill:
            # Auto-hold current active bill before switching so nothing is ever lost!
            if self.cart:
                self.auto_hold_if_needed("Auto-saved before resuming held bill")
            self._restore_bill_snapshot(dlg.selected_bill)
            self._refresh_held_badge()
            tok = dlg.selected_bill.get("hold_token") or ""
            note = dlg.selected_bill.get("hold_note") or dlg.selected_bill.get("customer_phone") or ""
            extra = f" · {note}" if note else ""
            self._set_status(f"Resumed {tok}{extra} ({len(self.cart)} items).")

    def _kick_drawer(self):
        self._set_status("Opening cash drawer…")
        run_async(
            open_cash_drawer,
            on_success=lambda res: self._set_status(res[1], is_error=not res[0]),
            on_error=lambda m: self._set_status(m, is_error=True),
        )

    def _refresh_sync_badge(self):
        st = get_offline_stats()
        pend = int(st.get("pending_bills") or 0)
        fail = int(st.get("failed_bills") or 0)
        tot = pend + fail
        if fail > 0:
            self.sync_btn.setText(f"Sync ({pend} · {fail}!)")
        elif pend > 0:
            self.sync_btn.setText(f"Sync ({pend}) · F9")
        else:
            self.sync_btn.setText("Sync (F9)")

    def _set_status(self, msg: str, is_error: bool = False):
        self.status_lbl.setText(msg)
        self.status_lbl.setStyleSheet(
            f"font-size: 11.5px; font-weight: {'700' if is_error else '500'}; "
            f"color: {'#DC2626' if is_error else '#64748B'};"
        )

    def _checkout(self, *_args, skip_upi_qr: bool = False):
        if getattr(self, "_is_checking_out", False):
            return
        if not self.cart:
            self._set_status("Scan at least one item first.", True)
            return
        cfg = load_config()
        method = self.pay_method_val
        phone = self.cust_phone.text().strip()
        phone_digits = self._phone_digits()
        name = self.cust_name.text().strip() or "Walk-in Customer"
        grand = self._total()

        # Customer Mobile & Name mandatory checks (Pay Later always mandatory; Cash/UPI/Card controlled by Admin Settings)
        feats = getattr(self, "_features", None) or resolve_features(self.active_store)
        req_phone_all = bool(feats.get("require_customer_phone", False))
        req_name_all = bool(feats.get("require_customer_name", False))
        raw_name_in = self.cust_name.text().strip()

        min_digits = get_phone_min_digits()
        credit_override_token = None
        if self._pay_later_required():
            if len(phone_digits) < min_digits:
                self._update_phone_validation()
                self.cust_phone.setFocus()
                show_error(self, "Mobile Number Required", f"Enter a valid {min_digits}-digit registered customer mobile number (or search by customer name) for Pay Later billing.")
                return
            reg_pl = self._find_registered_paylater_customer()
            if reg_pl is None:
                self._update_phone_validation()
                self.cust_phone.setFocus()
                show_error(
                    self,
                    "Pay Later Account Not Found",
                    "No registered Pay Later account exists for this mobile number.\n"
                    "New Pay Later accounts cannot be auto-created from POS — please register the customer with full details & credit limit in 'Customers & Pay Later' first.",
                )
                return
            if not raw_name_in:
                saved_nm = str(reg_pl.get("name") or "").strip()
                if saved_nm:
                    self.cust_name.blockSignals(True)
                    self.cust_name.setText(saved_nm)
                    self.cust_name.blockSignals(False)
                    raw_name_in = saved_nm
                    name = saved_nm
                else:
                    self._update_phone_validation()
                    self.cust_name.setFocus()
                    show_error(self, "Customer Name Required", "Customer name is required for Pay Later billing.")
                    return
            # Check credit limit before hitting server; allow Manager PIN override!
            pl_lim = reg_pl.get("credit_limit")
            pl_due = float(reg_pl.get("total_due") or 0)
            pl_amt = grand if method == "PAY_LATER" else round(float(self.sp_paylater.value()), 2)
            if pl_lim is not None and (pl_due + pl_amt) > float(pl_lim) + 0.005:
                over_by = round(pl_due + pl_amt - float(pl_lim), 2)
                pin_dlg = ManagerPinDialog(
                    self,
                    action="CREDIT_LIMIT_OVERRIDE",
                    summary=f"{reg_pl.get('name')} exceeds credit limit {fmt_inr(pl_lim)} by {fmt_inr(over_by)}.",
                    store_id=cfg.get("active_store_id"),
                )
                if not pin_dlg.exec() or not pin_dlg.override_token:
                    return
                credit_override_token = pin_dlg.override_token
        if req_phone_all and len(phone_digits) < min_digits:
            self._update_phone_validation()
            self.cust_phone.setFocus()
            show_error(
                self,
                "Customer Mobile Required",
                f"Store Admin has enabled mandatory customer mobile number for all bills.\nEnter a valid {min_digits}-digit mobile number ({get_country_dial_code()}) to continue.",
            )
            return
        if req_name_all and not raw_name_in:
            self.cust_name.setFocus()
            show_error(
                self,
                "Customer Name Required",
                "Store Admin has enabled mandatory customer name for all bills.\nEnter the customer's name to continue.",
            )
            return

        # Margin cost-floor check for manual bill discount (Manager PIN override if over floor)
        discount_override_token = None
        bill_d_val = round(float(self.bill_disc.value()), 2)
        max_safe = self._max_safe_bill_discount()
        if bill_d_val > 0 and max_safe < self._subtotal() and bill_d_val > max_safe + 0.01:
            pin_dlg = ManagerPinDialog(
                self,
                action="DISCOUNT_OVERRIDE",
                summary=f"Manual discount {fmt_inr(bill_d_val)} exceeds cost-floor safe limit ({fmt_inr(max_safe)}).",
                store_id=cfg.get("active_store_id"),
            )
            if not pin_dlg.exec() or not pin_dlg.override_token:
                return
            discount_override_token = pin_dlg.override_token

        # Confirm if Cash received was typed below Grand Total
        cash_used = False
        if method == "CASH":
            cash_used = True
            recv = float(self.cash_recv.value())
            if 0 < recv < grand:
                if not confirm(self, "Short Cash Entered", f"Cash entered ({fmt_inr(recv)}) is less than bill total ({fmt_inr(grand)}).\nProceed anyway?"):
                    self.cash_recv.setFocus()
                    return

        if not self._active_client_bill_id:
            self._active_client_bill_id = str(uuid.uuid4())
        client_bill_id = self._active_client_bill_id

        payload = {
            "client_bill_id": client_bill_id,
            "store_id": cfg.get("active_store_id"),
            "items": [
                {
                    **({"pos_item_id": it["pos_item_id"]} if it.get("pos_item_id") else {"product_id": it["id"]}),
                    "quantity": it["quantity"],
                    **({"unit_discount": it["unit_discount"]} if float(it.get("unit_discount") or 0) > 0 else {}),
                    **({"batch_id": it["batch_id"]} if it.get("batch_id") else {}),
                }
                for it in self.cart
            ],
            "payment_method": method,
            "counter_name": str(load_config().get("terminal_name") or "Counter 1").strip(),
            "terminal_id": str(load_config().get("terminal_id") or "").strip(),
            "customer_name": name,
            "customer_phone": phone,
            "discount_amount": bill_d_val,
            "handling_fee": float(self.bag_fee.value()),
            "round_off": self._round_off_amount(),
            **({"coupon_code": self._applied_coupon_code} if self._applied_coupon_code else {}),
            **({"override_token": discount_override_token} if discount_override_token else {}),
            **({"credit_override_token": credit_override_token} if credit_override_token else {}),
            **(
                {
                    "loyalty_milestone_id": self._loyalty_milestone_id,
                    "loyalty_discount_amount": self._active_loyalty_disc(),
                }
                if self._active_loyalty_disc() > 0
                else {}
            ),
        }
        upi_ref = self.ref_in.text().strip()
        qr_cfg = get_qr_display_config(self.active_store)
        if method == "UPI":
            self._broadcast_display_sync(force_idle=False)
            if not skip_upi_qr and qr_cfg.get("qr_show_pos_popup", True):
                qr_dlg = UpiQrDialog(self, grand, store=self.active_store, note="POS Bill", require_confirm=True)
                if not qr_dlg.exec():
                    return
                if qr_dlg.reference_text:
                    upi_ref = qr_dlg.reference_text
                    self.ref_in.setText(upi_ref)
            if upi_ref:
                payload["payments"] = [{"method": "UPI", "amount": grand, "transaction_id": upi_ref}]
        elif method == "CARD" and upi_ref:
            payload["payments"] = [{"method": "CARD", "amount": grand, "transaction_id": upi_ref}]
        elif method == "CHEQUE" and upi_ref:
            payload["payments"] = [{"method": "CHEQUE", "amount": grand, "transaction_id": upi_ref}]
        elif method == "MIXED":
            c_amt = round(float(self.sp_cash.value()), 2)
            u_amt = round(float(self.sp_upi.value()), 2)
            cd_amt = round(float(self.sp_card.value()), 2)
            cq_amt = round(float(self.sp_cheque.value()), 2)
            pl_amt = round(float(self.sp_paylater.value()), 2)
            pays = [
                {"method": m, "amount": a}
                for m, a in (("CASH", c_amt), ("UPI", u_amt), ("CARD", cd_amt), ("CHEQUE", cq_amt), ("PAY_LATER", pl_amt))
                if a > 0
            ]
            if not pays:
                show_error(self, "Split Payment", "Enter at least one split payment amount.")
                return
            split_tot = round(c_amt + u_amt + cd_amt + cq_amt + pl_amt, 2)
            if abs(split_tot - grand) > 0.05:
                show_error(
                    self,
                    "Split Amount Mismatch",
                    f"Split total ({fmt_inr(split_tot)}) must match Grand Total ({fmt_inr(grand)}).",
                )
                return
            if cq_amt > 0 and upi_ref:
                for p in pays:
                    if p["method"] == "CHEQUE":
                        p["transaction_id"] = upi_ref
            if u_amt > 0:
                self._broadcast_display_sync(force_idle=False)
                if not skip_upi_qr and qr_cfg.get("qr_show_pos_popup", True) and qr_cfg.get("qr_auto_on_split", True):
                    qr_dlg = UpiQrDialog(self, u_amt, store=self.active_store, note="Split UPI Payment", require_confirm=True)
                    if not qr_dlg.exec():
                        return
                    if qr_dlg.reference_text:
                        for p in pays:
                            if p["method"] == "UPI":
                                p["transaction_id"] = qr_dlg.reference_text
            cash_used = c_amt > 0
            payload["payments"] = pays

        cfg_now = load_config()
        payload.setdefault("counter_name", cfg_now.get("terminal_name") or "Counter 1")
        payload.setdefault("terminal_id", cfg_now.get("terminal_id") or "POS-001")

        cash_tendered_val = round(float(self.cash_recv.value()), 2) if method == "CASH" else 0.0
        cash_change_due = (
            max(0.0, round(cash_tendered_val - grand, 2))
            if method == "CASH" and cash_tendered_val > grand
            else 0.0
        )

        snap_subtotal = self._subtotal()
        snap_disc = round(bill_d_val + self._auto_tier_discount()[0] + float(self._applied_coupon_disc or 0), 2)
        snap_bag = float(self.bag_fee.value())
        snap_cart = [dict(it) for it in self.cart]

        self._is_checking_out = True
        self.charge_btn.setEnabled(False)
        self.charge_btn.setText("Processing…")

        def run():
            try:
                order = api.post("/orders/pos_checkout/", json_body=payload, timeout=15.0)
                return ("ONLINE", order)
            except ApiError as exc:
                if not exc.offline:
                    raise
                lease_ok, lease_err = check_offline_lease_valid()
                if not lease_ok:
                    raise ApiError(lease_err, status_code=402)
                c_name = cfg_now.get("terminal_name") or "Counter 1"
                t_id = cfg_now.get("terminal_id") or "POS-001"
                bill = {
                    "client_bill_id": client_bill_id,
                    "terminal_code": t_id,
                    "counter_name": c_name,
                    "invoice_number": f"OFF-{t_id}-{datetime.now().strftime('%H%M%S')}",
                    "created_at": datetime.now().isoformat(),
                    "total_amount": grand,
                    "subtotal": snap_subtotal,
                    "discount_amount": snap_disc,
                    "handling_fee": snap_bag,
                    "payment_method": method,
                    "payments": [
                        {
                            "payment_method": p.get("method", method),
                            "amount": p.get("amount", grand),
                            "reference_id": p.get("transaction_id") or "",
                        }
                        for p in (payload.get("payments") or [])
                    ],
                    "customer_name": name,
                    "customer_phone": phone,
                    "items": [
                        {
                            "pos_item_id": it.get("pos_item_id"),
                            "product_id": it.get("product_id"),
                            "barcode": it.get("barcode") or "",
                            "name": it["name"],
                            "product_name": it["name"],
                            "unit": it.get("unit") or "pcs",
                            "quantity": it["quantity"],
                            "price": max(0.0, float(it["price"]) - float(it.get("unit_discount") or 0)),
                            "unit_price": it["price"],
                            "cost_price": float(it.get("cost") or 0),
                            "total_price": max(0.0, (it["price"] - float(it.get("unit_discount") or 0)) * it["quantity"]),
                        }
                        for it in snap_cart
                    ],
                    "payload": payload,
                }
                queue_offline_bill(bill)
                return ("OFFLINE", bill)

        def on_ok(res):
            self._is_checking_out = False
            mode, order = res
            order = dict(order or {})
            if cash_tendered_val > 0:
                order["cash_tendered"] = cash_tendered_val
                order["change_returned"] = cash_change_due
            self.charge_btn.setEnabled(True)
            self.last_order = order
            self.reprint_btn.setEnabled(True)
            inv = order.get("invoice_number") or order.get("order_number") or "Bill"
            cfg_now = load_config()
            bill_store = dict(self.active_store or {})
            if cfg_now.get("bill_template"):
                bill_store["bill_template"] = cfg_now["bill_template"]
            if isinstance(cfg_now.get("bill_config"), dict) and cfg_now.get("bill_config"):
                bill_store["bill_config"] = cfg_now["bill_config"]
            if cfg_now.get("receipt_footer"):
                bill_store["receipt_footer"] = cfg_now["receipt_footer"]
            if cfg_now.get("return_policy_text") is not None:
                bill_store["return_policy_text"] = cfg_now["return_policy_text"]
            if cfg_now.get("receipt_logo_path"):
                bill_store["logo"] = cfg_now["receipt_logo_path"]

            want_print = self.auto_print_cb.isChecked()
            self._reset_bill_state(clear_draft=True)
            self._notify_customer_payment_complete(
                paid_amount=grand,
                change_due=cash_change_due,
                payment_method=method,
                invoice_number=str(inv),
                store_name=str(bill_store.get("pos_display_name") or bill_store.get("name") or ""),
            )
            self._refresh_sync_badge()

            dlg = ReceiptDialog(self, order, store=bill_store, printing_in_bg=want_print)
            if want_print:
                def _bg_print():
                    ok, msg = print_receipt_direct(order, store=bill_store)
                    if cash_used:
                        open_cash_drawer()
                    return ok, msg

                def _print_done(r):
                    ok_p, msg_p = r
                    dlg.set_print_status(ok_p, msg_p)
                    self._set_status(
                        f"Bill {inv} saved ({mode})" + ("" if ok_p else f" · Print note: {msg_p}"),
                        is_error=not ok_p,
                    )

                run_async(
                    _bg_print,
                    on_success=_print_done,
                    on_error=lambda m: _print_done((False, m)),
                )
                self._set_status(f"Bill {inv} saved ({mode}) · Printing in background…")
            else:
                if cash_used:
                    run_async(open_cash_drawer, on_success=lambda _: None, on_error=lambda _: None)
                self._set_status(f"Bill {inv} completed ({mode}).")

            dlg.exec()
            self.scan_input.setFocus()

        def on_err(msg):
            self._is_checking_out = False
            self.charge_btn.setEnabled(True)
            self._recalc()
            show_error(self, "Checkout Failed", msg)

        run_async(run, on_success=on_ok, on_error=on_err)

    def _reprint_last(self):
        if self.last_order:
            ReceiptDialog(self, self.last_order, store=self.active_store, is_reprint=True).exec()

    def _sync_offline(self):
        st = get_offline_stats()
        if int(st.get("failed_bills") or 0) > 0:
            OfflineQueueDialog(self, self._run_offline_sync_now).exec()
            self._refresh_sync_badge()
            return
        self._run_offline_sync_now()

    def _run_offline_sync_now(self):
        tok = load_config().get("access_token") or ""
        if not tok:
            return
        self.sync_btn.setEnabled(False)
        self._last_catalog_sync_ts = 0.0
        sid = load_config().get("active_store_id")
        if sid:
            run_async(self._fetch_and_cache_catalog, on_success=self._on_catalog_synced, on_error=lambda _: None, store_id=sid)

        def done(res):
            self.sync_btn.setEnabled(True)
            self._refresh_sync_badge()
            if res.get("error"):
                show_error(self, "Sync Warning", res["error"])
            else:
                show_info(
                    self,
                    "Offline Sync",
                    f"Synced: {int(res.get('synced_count') or 0)}\n"
                    f"Duplicates: {int(res.get('duplicate_count') or 0)}\n"
                    f"Errors: {int(res.get('error_count') or 0)}",
                )

        run_async(sync_pending_offline_bills, on_success=done, api_base_url=api.base_url(), jwt_token=tok)
