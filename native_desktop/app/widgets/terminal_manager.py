"""Counter & Terminal Management Widget (1 to 50+ Billing Counters per Store)."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config, save_config
from ..widgets.common import (
    FreeDialog,
    make_btn,
    make_kpi_card,
    make_table,
    set_cell,
    show_error,
    show_info,
)
from ..widgets.mobile_pairing_dialog import MobilePairingDialog
from ..workers import run_async


def _fmt_ago(ago: int | None) -> str:
    if ago is None:
        return "Never"
    if ago <= 90:
        return "Online"
    if ago < 60:
        return f"{ago}s ago"
    if ago < 3600:
        return f"{ago // 60}m ago"
    return f"{ago // 3600}h ago"


class _TerminalFormDialog(FreeDialog):
    def __init__(self, parent=None, terminal: dict | None = None, staff_list: list[dict] | None = None):
        super().__init__(parent)
        self._term = terminal or {}
        is_edit = bool(self._term.get("id"))
        self.setWindowTitle("Edit POS Counter / Terminal" if is_edit else "Add New POS Counter / Terminal")
        self.setFixedWidth(460)
        self.result_payload: dict | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        title = QLabel("Edit Counter Details" if is_edit else "Create New Billing Counter")
        title.setStyleSheet("font-size: 16px; font-weight: 800; color: #F1F5F9;")
        lay.addWidget(title)

        sub = QLabel(
            "All counters share the same central database, products, and inventory. "
            "Each counter keeps its own bills, cash drawer shift, and paired phone scanner."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("font-size: 12px; color: #94A3B8;")
        lay.addWidget(sub)

        form = QFormLayout()
        form.setSpacing(9)

        self.name_in = QLineEdit(str(self._term.get("name") or ""))
        self.name_in.setPlaceholderText("e.g. Counter 2, Express Till")

        self.tid_in = QLineEdit(str(self._term.get("terminal_id") or ""))
        self.tid_in.setPlaceholderText("Auto (e.g. POS-002)")
        if is_edit:
            self.tid_in.setReadOnly(True)
            self.tid_in.setStyleSheet("opacity: 0.7;")

        self.code_in = QLineEdit(str(self._term.get("code") or ""))
        self.code_in.setPlaceholderText("Auto (e.g. C02)")
        self.code_in.setMaxLength(12)

        self.reg_in = QLineEdit(str(self._term.get("register_label") or ""))
        self.reg_in.setPlaceholderText("Optional (e.g. Register 02)")

        self.inv_pref_in = QLineEdit(str(self._term.get("invoice_prefix_override") or ""))
        self.inv_pref_in.setPlaceholderText("Optional (e.g. BR-C02 — blank uses store prefix)")
        self.inv_pref_in.setMaxLength(24)

        self.cashier_cb = QComboBox()
        self.cashier_cb.addItem("Any Cashier (Unassigned)", None)
        cur_cid = self._term.get("assigned_cashier")
        for u in staff_list or []:
            uid = u.get("id")
            if not uid:
                continue
            nm = str(u.get("name") or u.get("phone") or u.get("email") or f"User #{uid}")
            role = str(u.get("role") or "")
            self.cashier_cb.addItem(f"{nm} ({role})" if role else nm, uid)
            if cur_cid and int(uid) == int(cur_cid):
                self.cashier_cb.setCurrentIndex(self.cashier_cb.count() - 1)

        self.lock_cb = QCheckBox("Lock counter to assigned cashier (Admin/Manager bypass)")
        self.lock_cb.setChecked(bool(self._term.get("lock_to_assigned_cashier", False)))

        self.active_cb = QCheckBox("Counter Active (Enabled for billing)")
        self.active_cb.setChecked(bool(self._term.get("is_active", True)))

        form.addRow("Counter Name *:", self.name_in)
        form.addRow("Terminal ID:", self.tid_in)
        form.addRow("Counter Code:", self.code_in)
        form.addRow("Register Label:", self.reg_in)
        form.addRow("Invoice Prefix:", self.inv_pref_in)
        form.addRow("Assigned Cashier:", self.cashier_cb)
        form.addRow("", self.lock_cb)
        if is_edit:
            form.addRow("", self.active_cb)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(make_btn("Cancel", "", self.reject))
        btns.addWidget(make_btn("Save Counter", "PrimaryBtn", self._on_save))
        lay.addLayout(btns)

    def _on_save(self):
        name = self.name_in.text().strip()
        if not name:
            show_error(self, "Validation", "Enter a Counter Name (e.g. Counter 2).")
            return
        payload = {
            "name": name,
            "code": self.code_in.text().strip().upper(),
            "register_label": self.reg_in.text().strip(),
            "invoice_prefix_override": self.inv_pref_in.text().strip().upper(),
            "assigned_cashier": self.cashier_cb.currentData(),
            "lock_to_assigned_cashier": self.lock_cb.isChecked(),
            "is_active": self.active_cb.isChecked(),
        }
        if not self._term.get("id") and self.tid_in.text().strip():
            payload["terminal_id"] = self.tid_in.text().strip().upper()
        self.result_payload = payload
        self.accept()


class TerminalManagerWidget(QWidget):
    """Full Counter & Terminal Management panel embedded inside Settings."""

    def __init__(self, parent=None, on_bound_callback=None):
        super().__init__(parent)
        self._terminals: list[dict] = []
        self._staff: list[dict] = []
        self._on_bound_callback = on_bound_callback

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        # KPI Strip
        kr = QHBoxLayout()
        kr.setSpacing(12)
        c1, self.k_total, self.k_total_sub = make_kpi_card("Total Counters", "—", icon_name="pos", icon_bg="#17253D", icon_fg="#60A5FA")
        c2, self.k_active, self.k_active_sub = make_kpi_card("Active Counters", "—", icon_name="check", icon_bg="#10241A", icon_fg="#4ADE80")
        c3, self.k_online, self.k_online_sub = make_kpi_card("PCs Online", "—", icon_name="wifi", icon_bg="#10241A", icon_fg="#34D399")
        c4, self.k_sales, self.k_sales_sub = make_kpi_card("Today's Sales", "—", icon_name="cash", icon_bg="#281D0D", icon_fg="#FBBF24")
        for c in (c1, c2, c3, c4):
            kr.addWidget(c, 1)
        lay.addLayout(kr)

        # Info + Action Bar
        card = QFrame()
        card.setObjectName("SurfaceCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(10)

        top = QHBoxLayout()
        info = QLabel(
            "Default starts with 1 counter (POS-001 / Counter 1). Add more counters (Counter 2, 3...) when you connect extra PCs/laptops. "
            "All counters share live inventory while tracking bills & cash drawers separately."
        )
        info.setWordWrap(True)
        info.setObjectName("MutedLabel")
        top.addWidget(info, 1)
        cl.addLayout(top)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(make_btn("+ Add Counter", "PrimaryBtn", self._add_terminal))
        bar.addWidget(make_btn("Edit", "", self._edit_selected))
        bar.addWidget(make_btn("Enable / Disable", "", self._toggle_active))
        bar.addWidget(make_btn("Bind This PC", "", self._bind_this_pc))
        bar.addWidget(make_btn("Pair Phone QR", "", self._pair_phone))
        bar.addStretch()
        bar.addWidget(make_btn("Refresh", "", self.load, icon_name="refresh"))
        cl.addLayout(bar)

        self.tbl = make_table(
            [
                "Terminal ID",
                "Counter Name",
                "Code",
                "Register",
                "Assigned Cashier",
                "Phones",
                "Active Shift",
                "Today Bills",
                "Today Sales",
                "PC Status",
                "State",
            ],
            stretch_cols=[1, 4],
            row_height=36,
        )
        self.tbl.doubleClicked.connect(lambda _: self._edit_selected())
        cl.addWidget(self.tbl, 1)
        lay.addWidget(card, 1)

        self.bound_lbl = QLabel("")
        self.bound_lbl.setStyleSheet("font-size: 12px; color: #93C5FD; font-weight: 600;")
        lay.addWidget(self.bound_lbl)
        self._refresh_bound_label()

    def _refresh_bound_label(self):
        cfg = load_config()
        tid = cfg.get("terminal_id") or "POS-001"
        cname = cfg.get("terminal_name") or "Counter 1"
        self.bound_lbl.setText(f"This PC is currently bound to: {tid}  ·  {cname}")

    def load(self):
        sid = load_config().get("active_store_id")
        if not sid:
            return
        self._refresh_bound_label()
        run_async(
            api.get,
            on_success=self._on_loaded,
            on_error=lambda m: show_error(self, "Counters Error", m),
            path="/orders/terminals/",
            params={"store_id": sid},
        )
        run_async(
            api.get,
            on_success=self._on_staff_loaded,
            on_error=lambda _: None,
            path="/admin/users/",
            params={"store_id": sid, "page_size": 100},
        )

    def _on_staff_loaded(self, data):
        rows = data.get("results") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        self._staff = [
            u for u in (rows or [])
            if str(u.get("role") or "").upper() in ("ADMIN", "CEO", "MANAGER", "STORE_SUPERVISOR", "CASHIER", "EMPLOYEE")
        ]

    def _on_loaded(self, data):
        rows = (data or {}).get("terminals") if isinstance(data, dict) else []
        self._terminals = list(rows or [])
        cfg = load_config()
        bound_tid = str(cfg.get("terminal_id") or "").upper()
        bound_name = str(cfg.get("terminal_name") or "Counter 1").strip().lower()

        active_cnt = sum(1 for t in self._terminals if t.get("is_active"))
        online_cnt = sum(1 for t in self._terminals if t.get("online"))
        tot_sales = sum(float(t.get("today_sales") or 0) for t in self._terminals)
        tot_bills = sum(int(t.get("today_bills") or 0) for t in self._terminals)

        self.k_total.setText(str(len(self._terminals)))
        self.k_total_sub.setText("Max 100 per store")
        self.k_active.setText(str(active_cnt))
        self.k_active_sub.setText("Enabled for billing")
        self.k_online.setText(str(online_cnt))
        self.k_online_sub.setText("Heartbeat < 90s")
        self.k_sales.setText(fmt_inr(tot_sales))
        self.k_sales_sub.setText(f"{tot_bills} bills today")

        # Keep local store_counters cache synced
        active_names = [str(t.get("name") or "").strip() for t in self._terminals if t.get("is_active") and t.get("name")]
        if active_names:
            save_config({"store_counters": active_names})

        self.tbl.setRowCount(len(self._terminals))
        for i, t in enumerate(self._terminals):
            tid = str(t.get("terminal_id") or "—")
            nm = str(t.get("name") or "—")
            is_this = (bound_tid and tid.upper() == bound_tid) or (not bound_tid and nm.lower() == bound_name)
            disp_nm = f"{nm}  (This PC)" if is_this else nm
            cashier = str(t.get("assigned_cashier_name") or "Any Cashier")
            if t.get("lock_to_assigned_cashier") and t.get("assigned_cashier_name"):
                cashier = f"{cashier} [Locked]"
            sh = t.get("active_shift")
            sh_txt = f"Open ({sh.get('cashier_name')})" if isinstance(sh, dict) else "Closed"
            online = bool(t.get("online"))
            active = bool(t.get("is_active"))
            phones_tot = int(t.get("paired_phones") or 0)
            phones_on = int(t.get("online_phones") or 0)

            set_cell(self.tbl, i, 0, tid, bold=True, color="#93C5FD")
            set_cell(self.tbl, i, 1, disp_nm, bold=True)
            set_cell(self.tbl, i, 2, str(t.get("code") or "—"))
            set_cell(self.tbl, i, 3, str(t.get("register_label") or "—"))
            set_cell(self.tbl, i, 4, cashier)
            set_cell(self.tbl, i, 5, f"{phones_on}/{phones_tot} online" if phones_tot else "0")
            set_cell(self.tbl, i, 6, sh_txt, color="#4ADE80" if isinstance(sh, dict) else "#94A3B8")
            set_cell(self.tbl, i, 7, str(int(t.get("today_bills") or 0)), align_right=True)
            set_cell(self.tbl, i, 8, fmt_inr(t.get("today_sales") or 0), align_right=True, bold=True)
            set_cell(self.tbl, i, 9, "● Online" if online else f"○ {_fmt_ago(t.get('last_seen_ago_sec'))}", bold=True, color="#4ADE80" if online else "#94A3B8")
            set_cell(self.tbl, i, 10, "Active" if active else "Disabled", bold=True, color="#4ADE80" if active else "#F87171")

    def _selected(self) -> dict | None:
        r = self.tbl.currentRow()
        if r < 0 or r >= len(self._terminals):
            return None
        return self._terminals[r]

    def _add_terminal(self):
        dlg = _TerminalFormDialog(self, terminal=None, staff_list=self._staff)
        if dlg.exec() != FreeDialog.DialogCode.Accepted or not dlg.result_payload:
            return
        sid = load_config().get("active_store_id")
        payload = {**dlg.result_payload, "store_id": sid}
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Counter Created", f"Created {r.get('terminal_id')} · {r.get('name')}."), self.load()),
            on_error=lambda m: show_error(self, "Create Failed", m),
            path="/orders/terminals/",
            json_body=payload,
        )

    def _edit_selected(self):
        term = self._selected()
        if not term:
            show_info(self, "Select Counter", "Select a counter row first.")
            return
        dlg = _TerminalFormDialog(self, terminal=term, staff_list=self._staff)
        if dlg.exec() != FreeDialog.DialogCode.Accepted or not dlg.result_payload:
            return
        run_async(
            api.patch,
            on_success=lambda _: (show_info(self, "Saved", "Counter updated and synced to Store Apps."), self.load()),
            on_error=lambda m: show_error(self, "Update Failed", m),
            path=f"/orders/terminals/{term.get('id')}/",
            json_body=dlg.result_payload,
        )

    def _toggle_active(self):
        term = self._selected()
        if not term:
            show_info(self, "Select Counter", "Select a counter row first.")
            return
        next_state = not bool(term.get("is_active"))
        run_async(
            api.patch,
            on_success=lambda _: (
                show_info(self, "Updated", f"{term.get('name')} {'enabled' if next_state else 'disabled'}."),
                self.load(),
            ),
            on_error=lambda m: show_error(self, "Action Failed", m),
            path=f"/orders/terminals/{term.get('id')}/",
            json_body={"is_active": next_state},
        )

    def _bind_this_pc(self):
        term = self._selected()
        if not term:
            show_info(self, "Select Counter", "Select a counter row to bind this PC to.")
            return
        save_config({
            "terminal_id": str(term.get("terminal_id") or "POS-001"),
            "terminal_name": str(term.get("name") or "Counter 1"),
            "terminal_code": str(term.get("code") or "C01"),
        })
        self._refresh_bound_label()
        if callable(self._on_bound_callback):
            self._on_bound_callback(term)
        show_info(self, "PC Bound", f"This PC is now registered as {term.get('terminal_id')} · {term.get('name')}.")
        self.load()

    def _pair_phone(self):
        term = self._selected()
        cname = str(term.get("name") or "") if term else (load_config().get("terminal_name") or "Counter 1")
        MobilePairingDialog(self, default_counter=cname).exec()
        self.load()
