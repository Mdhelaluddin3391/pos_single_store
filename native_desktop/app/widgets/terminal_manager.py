"""Multi-Counter / Billing PC Manager Dialog (Single-Store, up to 5 Billing Counters)."""
import platform
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..api_client import api
from ..config import fmt_inr, load_config, save_config, update_offline_lease
from ..widgets.common import FreeDialog, confirm, make_btn, make_table, prompt_text, set_cell, show_error, show_info
from ..workers import run_async


class TerminalManagerDialog(FreeDialog):
    """Non-tech-friendly Multi-Counter Setup & Live Counter Dashboard (supports up to 5 PCs per store)."""

    terminal_changed = Signal(dict)

    def __init__(self, parent=None, first_run: bool = False):
        super().__init__(parent)
        self.first_run = first_run
        self.setWindowTitle("Billing Counters & Devices" if not first_run else "Select Billing Counter for This PC")
        self.resize(840, 500)
        self._terminals: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        hdr = QFrame()
        hdr.setObjectName("Card")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(16, 12, 16, 12)
        left = QVBoxLayout()
        title = QLabel("Billing Counters (Multi-POS)")
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #F8FAFC;")
        sub = QLabel(
            "Connect up to 5 billing PCs (Windows or Linux) to your single store. "
            "Each counter gets its own cash drawer & shift while sharing live stock and GST invoices."
        )
        sub.setWordWrap(True)
        sub.setObjectName("MutedLabel")
        left.addWidget(title)
        left.addWidget(sub)
        hl.addLayout(left, 1)

        self.seat_badge = QLabel("Counters: — / 5")
        self.seat_badge.setStyleSheet(
            "background: #17253D; color: #93C5FD; border: 1px solid #2A3F63; "
            "border-radius: 8px; padding: 6px 12px; font-weight: 700; font-size: 12px;"
        )
        hl.addWidget(self.seat_badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(hdr)

        cfg = load_config()
        cur_name = cfg.get("terminal_name") or "Counter 1"
        cur_tid = cfg.get("terminal_id") or "POS-001"
        self.cur_lbl = QLabel(f"This PC ({platform.node()}) is currently set to:  {cur_name} ({cur_tid})")
        self.cur_lbl.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #86EFAC; padding: 2px 4px;")
        root.addWidget(self.cur_lbl)

        self.table = make_table(
            ["Counter", "Terminal ID", "Status", "PC Binding", "Active Shift / Cashier", "Today's Sales"]
        )
        self.table.setSelectionBehavior(self.table.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(self.table.SelectionMode.SingleSelection)
        root.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        self.bind_btn = make_btn("Use This PC as Selected Counter", "PrimaryBtn", self._bind_selected)
        self.add_btn = make_btn("+ Add Counter", "", self._add_counter)
        self.unbind_btn = make_btn("Unbind PC", "", self._unbind_selected)
        self.refresh_btn = make_btn("Refresh", "", self._load)
        self.close_btn = make_btn("Close", "", self.accept)

        btn_row.addWidget(self.bind_btn)
        btn_row.addWidget(self.add_btn)
        btn_row.addWidget(self.unbind_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.refresh_btn)
        btn_row.addWidget(self.close_btn)
        root.addLayout(btn_row)

        self._load()

    def _selected_terminal(self) -> dict | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._terminals):
            return self._terminals[row]
        return None

    def _load(self):
        self.refresh_btn.setEnabled(False)

        def fetch():
            return api.get("/orders/terminals/")

        def on_ok(data):
            self.refresh_btn.setEnabled(True)
            terms = data.get("terminals") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            self._terminals = list(terms or [])
            cfg = load_config()
            my_fp = cfg.get("device_id") or ""
            sub = ((cfg.get("user") or {}).get("subscription")) or {}
            max_c = int(sub.get("max_counters") or 5)
            active_c = sum(1 for t in self._terminals if t.get("is_active", True))
            self.seat_badge.setText(f"Active Counters: {active_c} / {max_c}")

            self.table.setRowCount(len(self._terminals))
            for i, t in enumerate(self._terminals):
                fp = str(t.get("device_fingerprint") or "")
                is_mine = bool(fp and fp == my_fp)
                status_txt = "Online" if t.get("online") else ("Disabled" if not t.get("is_active", True) else "Offline")
                bind_txt = "This PC ✓" if is_mine else ("Bound to another PC" if fp else "Free Slot")
                sh = t.get("active_shift") or {}
                shift_txt = sh.get("cashier_name") or (t.get("assigned_cashier_name") or "No open shift")
                sales_txt = f"{int(t.get('today_bills') or 0)} bills · {fmt_inr(t.get('today_sales') or 0)}"
                set_cell(self.table, i, 0, t.get("name") or "Counter")
                set_cell(self.table, i, 1, t.get("terminal_id") or "")
                set_cell(self.table, i, 2, status_txt)
                set_cell(self.table, i, 3, bind_txt)
                set_cell(self.table, i, 4, shift_txt)
                set_cell(self.table, i, 5, sales_txt)
                if is_mine:
                    self.table.selectRow(i)
            if self.table.currentRow() < 0 and self._terminals:
                self.table.selectRow(0)

        def on_err(msg):
            self.refresh_btn.setEnabled(True)
            show_error(self, "Counters", f"Could not load billing counters:\n{msg}")

        run_async(fetch, on_success=on_ok, on_error=on_err)

    def _bind_selected(self):
        t = self._selected_terminal()
        if not t:
            show_error(self, "Select Counter", "Please click a counter row first.")
            return
        cfg = load_config()
        my_fp = cfg.get("device_id") or ""
        force = False
        if t.get("device_fingerprint") and t.get("device_fingerprint") != my_fp:
            if not confirm(
                self,
                "Reassign Counter?",
                f'"{t.get("name")}" is currently linked to another PC.\nMove this counter to THIS PC instead?',
            ):
                return
            force = True

        self.bind_btn.setEnabled(False)

        def do_bind():
            return api.post(
                "/orders/terminals/bind-device/",
                json_body={
                    "terminal_id": t.get("terminal_id"),
                    "device_fingerprint": my_fp,
                    "force": force,
                },
            )

        def on_ok(res):
            self.bind_btn.setEnabled(True)
            term = res.get("terminal") or t
            save_config({
                "terminal_id": term.get("terminal_id") or "POS-001",
                "terminal_name": term.get("name") or "Counter 1",
                "terminal_bound": True,
            })
            if res.get("offline_lease"):
                update_offline_lease(res["offline_lease"])
            self.cur_lbl.setText(f"This PC ({platform.node()}) is bound to:  {term.get('name')} ({term.get('terminal_id')})")
            self.terminal_changed.emit(term)
            show_info(self, "Counter Linked", f'This PC is now registered as "{term.get("name")}" ({term.get("terminal_id")}).')
            self._load()
            if self.first_run:
                self.accept()

        def on_err(msg):
            self.bind_btn.setEnabled(True)
            show_error(self, "Could Not Link Counter", msg)

        run_async(do_bind, on_success=on_ok, on_error=on_err)

    def _add_counter(self):
        next_num = len(self._terminals) + 1
        name, ok = prompt_text(self, "Add Billing Counter", "Counter Name (e.g. Counter 2, Express Counter):", text=f"Counter {next_num}")
        if not ok or not name.strip():
            return
        self.add_btn.setEnabled(False)

        def create():
            return api.post("/orders/terminals/", json_body={"name": name.strip()})

        def on_ok(_res):
            self.add_btn.setEnabled(True)
            self._load()

        def on_err(msg):
            self.add_btn.setEnabled(True)
            show_error(self, "Add Counter Failed", msg)

        run_async(create, on_success=on_ok, on_error=on_err)

    def _unbind_selected(self):
        t = self._selected_terminal()
        if not t:
            return
        if not confirm(self, "Unbind PC", f'Unbind PC from "{t.get("name")}" so another computer can use this counter seat?'):
            return
        self.unbind_btn.setEnabled(False)

        def do_unbind():
            return api.post(f"/orders/terminals/{t['id']}/unbind/")

        def on_ok(_res):
            self.unbind_btn.setEnabled(True)
            cfg = load_config()
            if t.get("device_fingerprint") and t.get("device_fingerprint") == (cfg.get("device_id") or ""):
                save_config({"terminal_bound": False})
                self.cur_lbl.setText(f"This PC ({platform.node()}) is currently unbound — select a counter to bind.")
                self.terminal_changed.emit({"terminal_id": cfg.get("terminal_id") or "POS-001", "name": cfg.get("terminal_name") or "Counter 1", "unbound": True})
            self._load()

        def on_err(msg):
            self.unbind_btn.setEnabled(True)
            show_error(self, "Unbind Failed", msg)

        run_async(do_unbind, on_success=on_ok, on_error=on_err)
