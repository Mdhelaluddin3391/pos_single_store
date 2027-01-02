"""Pure native Qt 6 Team, Roles, RBAC Policy & Audit Logs module (Full CRUD + RBAC)."""
import csv
from datetime import datetime
import json

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import load_config
from ..widgets.common import (
    FreeDialog,
    confirm,
    make_btn,
    make_kpi_card,
    make_menu_btn,
    make_page_header,
    make_table,
    prompt_text,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async


def _fmt_ist(ts: str) -> str:
    if not ts or ts == "Never":
        return "Never"
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%d %b %Y, %I:%M %p")
    except Exception:
        return str(ts)[:16].replace("T", " ")


def _safe_csv_cell(v):
    s = "" if v is None else str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


STAFF_ROLES = [
    ("CASHIER", "POS Cashier — Counter billing, returns, credit & own cash shift"),
    ("EMPLOYEE", "Store Associate — Floor operations, POS billing & stock receiving"),
    ("STORE_SUPERVISOR", "Floor Supervisor — Counter oversight, returns, offers & PIN overrides"),
    ("INVENTORY_MANAGER", "Inventory Manager — Stock, GRN, suppliers, POs & barcode labels"),
    ("CATALOG_MANAGER", "Catalog & Pricing Manager — Products, pricing, offers & labels"),
    ("ACCOUNTANT", "Accountant — Cash shifts, expenses, payroll, P&L & CA exports"),
    ("MANAGER", "Store Manager — Full store operations, team & settings"),
]


class AuditLogDetailDialog(FreeDialog):
    """Readable JSON diff & metadata inspector for any audit log entry."""

    def __init__(self, parent=None, entry: dict | None = None):
        super().__init__(parent)
        entry = entry or {}
        self.setWindowTitle(f"Audit Entry — {str(entry.get('action') or 'EVENT').upper()}")
        self.resize(580, 440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        meta = QLabel(
            f"Time: {_fmt_ist(entry.get('created_at') or entry.get('timestamp') or '')}\n"
            f"Actor: {entry.get('actor_name') or 'System'} ({entry.get('actor_role') or '—'})\n"
            f"Action: {str(entry.get('action') or '—').upper()}   ·   Target: {entry.get('target_model') or '—'} #{entry.get('target_id') or '—'}\n"
            f"IP: {entry.get('ip_address') or '—'}"
        )
        meta.setWordWrap(True)
        meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        meta.setStyleSheet("font-size: 12px; color: #CBD5E1; background: #131E31; border: 1px solid #24344F; border-radius: 8px; padding: 10px;")
        lay.addWidget(meta)

        summary_lbl = QLabel(str(entry.get("summary") or entry.get("description") or "—"))
        summary_lbl.setWordWrap(True)
        summary_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        summary_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #F8FAFC;")
        lay.addWidget(summary_lbl)

        viewer = QPlainTextEdit()
        viewer.setReadOnly(True)
        changes = entry.get("changes") or entry.get("metadata") or {}
        try:
            viewer.setPlainText(json.dumps(changes, indent=2, default=str))
        except Exception:
            viewer.setPlainText(str(changes))
        viewer.setStyleSheet("font-family: monospace; font-size: 11.5px;")
        lay.addWidget(viewer, 1)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Close", "PrimaryBtn", self.accept))
        lay.addLayout(row)


class StaffDialog(FreeDialog):
    def __init__(self, parent=None, user: dict | None = None):
        super().__init__(parent)
        self.user = user
        is_edit = user is not None
        self.setWindowTitle(f"Edit Team Member — {user.get('name') or user.get('phone')}" if is_edit else "Add Team Member")
        self.setFixedWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hint = QLabel(
            "Multiple Cashiers can work simultaneously in the same store — each gets their own login, "
            "bills, and separate cash drawer shift count."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size: 11.5px; color: #64748B;")
        lay.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)
        self.name_in = QLineEdit(str((user or {}).get("name") or ""))
        self.name_in.setPlaceholderText("e.g. Rahul Das")
        self.email_in = QLineEdit(str((user or {}).get("email") or ""))
        self.email_in.setPlaceholderText("rahul@store.com")
        self.phone_in = QLineEdit(str((user or {}).get("phone") or ""))
        self.phone_in.setPlaceholderText("10-digit mobile number")
        self.desig_in = QLineEdit(str((user or {}).get("designation") or ""))
        self.desig_in.setPlaceholderText("e.g. Counter 1 Cashier, Evening Shift")

        self.role_cb = QComboBox()
        for code, desc in STAFF_ROLES:
            self.role_cb.addItem(desc, code)
        if is_edit and user.get("role"):
            ridx = self.role_cb.findData(user["role"])
            if ridx >= 0:
                self.role_cb.setCurrentIndex(ridx)
            else:
                # Preserve existing privileged/custom role instead of silently demoting to CASHIER!
                self.role_cb.addItem(f"{user['role']} — Existing Role", user["role"])
                self.role_cb.setCurrentIndex(self.role_cb.count() - 1)
                if user["role"] in ("ADMIN", "CEO"):
                    self.role_cb.setEnabled(False)

        self.pass_in = QLineEdit()
        self.pass_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_in.setPlaceholderText("Leave blank to keep current password" if is_edit else "Minimum 6 characters")
        self.pass2_in = QLineEdit()
        self.pass2_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass2_in.setPlaceholderText("Re-enter password")

        form.addRow("Full Name *:", self.name_in)
        form.addRow("Email *:", self.email_in)
        form.addRow("Mobile *:", self.phone_in)
        form.addRow("Role *:", self.role_cb)
        form.addRow("Counter / Designation:", self.desig_in)
        if not is_edit:
            form.addRow("Password *:", self.pass_in)
            form.addRow("Confirm Password *:", self.pass2_in)
        lay.addLayout(form)

        self._saving = False
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Changes" if is_edit else "Create Staff", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _save(self):
        if self._saving:
            return
        name = self.name_in.text().strip()
        email = self.email_in.text().strip()
        phone = self.phone_in.text().strip()
        pwd = self.pass_in.text()
        if not (name and phone):
            show_error(self, "Validation", "Name and mobile number are required.")
            return
        if not self.user:
            if not email or len(pwd) < 6:
                show_error(self, "Validation", "Email and password (min 6 characters) are required for new staff.")
                return
            if pwd != self.pass2_in.text():
                show_error(self, "Validation", "Passwords do not match.")
                return
        self._saving = True
        self.save_btn.setEnabled(False)
        payload = {
            "name": name,
            "email": email or None,
            "phone": phone,
            "role": self.role_cb.currentData(),
            "designation": self.desig_in.text().strip(),
        }
        sid = load_config().get("active_store_id")
        if sid and not self.user:
            payload["store"] = sid

        def _done_err(m):
            self._saving = False
            self.save_btn.setEnabled(True)
            show_error(self, "Save Failed", m)

        if not self.user:
            payload["password"] = pwd
            run_async(
                api.post,
                on_success=lambda r: (
                    show_info(self, "Created", f"Staff account '{name}' created ({(r or {}).get('user_code') or payload['role']})."),
                    self.accept(),
                ),
                on_error=_done_err,
                path="/admin/users/",
                json_body=payload,
            )
        else:
            run_async(
                api.patch,
                on_success=lambda _: (show_info(self, "Updated", f"Staff account '{name}' updated."), self.accept()),
                on_error=_done_err,
                path=f"/admin/users/{self.user['id']}/",
                json_body=payload,
            )


class StaffModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._staff: list[dict] = []
        self._filtered: list[dict] = []
        self._logs: list[dict] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "Team, Roles & Audit Logs",
            "Multiple cashiers per store, role access, PIN overrides & immutable audit trail",
        )
        actions.addWidget(make_btn("Add Staff", "PrimaryBtn", self._add, icon_name="plus"))
        actions.addWidget(make_menu_btn("Member Actions ▾", [
            ("Edit Selected Member", self._edit),
            ("Set / Update Manager PIN", self._set_pin),
            ("Reset Password", self._reset_password),
            None,
            ("Force Logout (Revoke Sessions)", self._force_logout),
            ("Suspend / Reactivate Account", self._toggle_active),
            None,
            ("Delete Staff Account", self._delete),
        ]))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        kr = QHBoxLayout()
        kr.setSpacing(10)
        c1, self.k_total, _ = make_kpi_card("Total Team", "—", icon_name="users", icon_bg="#EFF6FF", icon_fg="#172B4D")
        c2, self.k_cashiers, _ = make_kpi_card("Active Cashiers", "—", value_color="#15803D", icon_name="pos", icon_bg="#ECFDF5", icon_fg="#16A34A")
        c3, self.k_active, _ = make_kpi_card("Active Accounts", "—", icon_name="shield", icon_bg="#F1F5F9", icon_fg="#334155")
        c4, self.k_susp, _ = make_kpi_card("Suspended", "—", value_color="#DC2626", icon_name="users", icon_bg="#FEF2F2", icon_fg="#DC2626")
        for c in (c1, c2, c3, c4):
            kr.addWidget(c, 1)
        root.addLayout(kr)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Team Members
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(10, 10, 10, 10)
        l1.setSpacing(8)
        fbar = QHBoxLayout()
        self._staff_search_timer = QTimer(self)
        self._staff_search_timer.setSingleShot(True)
        self._staff_search_timer.setInterval(120)
        self._staff_search_timer.timeout.connect(self._render_staff)
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Search staff by name, code, mobile, email, or designation…")
        self.search_in.textChanged.connect(lambda _: self._staff_search_timer.start())
        self.role_filter = QComboBox()
        self.role_filter.addItem("All Roles", "")
        for code, _ in STAFF_ROLES:
            self.role_filter.addItem(code, code)
        self.role_filter.addItem("ADMIN", "ADMIN")
        self.role_filter.currentIndexChanged.connect(self._render_staff)
        fbar.addWidget(self.search_in, 1)
        fbar.addWidget(self.role_filter)
        l1.addLayout(fbar)

        self.tbl = make_table(
            ["Code", "Name", "Role", "Designation", "Mobile", "Email", "PIN", "Bills", "Last Login", "Status"],
            stretch_cols=[1, 5],
        )
        self.tbl.doubleClicked.connect(self._edit)
        l1.addWidget(self.tbl, 1)
        self.tabs.addTab(t1, "Team Members")

        # Tab 2: Permissions & POS Guardrails (backed by /admin/rbac-policy/)
        t_pol = QWidget()
        l_pol = QVBoxLayout(t_pol)
        l_pol.setContentsMargins(16, 14, 16, 14)
        l_pol.setSpacing(12)
        pol_hint = QLabel(
            "Configure store-wide cashier guardrails and Manager PIN thresholds. "
            "Stored safely inside your store policy without any database migrations."
        )
        pol_hint.setWordWrap(True)
        pol_hint.setStyleSheet("font-size: 12px; color: #94A3B8;")
        l_pol.addWidget(pol_hint)

        pol_form = QFormLayout()
        pol_form.setSpacing(10)
        self.pol_max_disc_spin = QDoubleSpinBox()
        self.pol_max_disc_spin.setRange(0.0, 100.0)
        self.pol_max_disc_spin.setDecimals(1)
        self.pol_max_disc_spin.setSuffix(" %")
        self.pol_max_disc_spin.setValue(10.0)
        self.pol_writeoff_spin = QSpinBox()
        self.pol_writeoff_spin.setRange(0, 100000)
        self.pol_writeoff_spin.setPrefix("₹ ")
        self.pol_writeoff_spin.setValue(500)
        self.pol_pin_void_cb = QCheckBox("Require Manager PIN to void or cancel any bill")
        self.pol_pin_void_cb.setChecked(True)
        self.pol_pin_cost_cb = QCheckBox("Require Manager PIN to sell below purchase cost")
        self.pol_pin_cost_cb.setChecked(True)
        self.pol_pin_credit_cb = QCheckBox("Require Manager PIN to exceed customer Pay Later credit limit")
        self.pol_pin_credit_cb.setChecked(True)
        self.pol_hide_cost_cb = QCheckBox("Hide Purchase Cost && Margin columns from Cashiers")
        self.pol_hide_cost_cb.setChecked(True)

        pol_form.addRow("Max Cashier Self-Discount (%):", self.pol_max_disc_spin)
        pol_form.addRow("Stock Write-Off PIN Threshold:", self.pol_writeoff_spin)
        pol_form.addRow("", self.pol_pin_void_cb)
        pol_form.addRow("", self.pol_pin_cost_cb)
        pol_form.addRow("", self.pol_pin_credit_cb)
        pol_form.addRow("", self.pol_hide_cost_cb)
        l_pol.addLayout(pol_form)
        pol_btns = QHBoxLayout()
        pol_btns.addWidget(make_btn("Save RBAC Policy", "PrimaryBtn", self._save_rbac_policy, icon_name="shield"))
        pol_btns.addStretch()
        l_pol.addLayout(pol_btns)
        l_pol.addStretch(1)
        self.tabs.addTab(t_pol, "Permissions && Limits")

        # Tab 3: Security Audit Logs
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(10, 10, 10, 10)
        l2.setSpacing(8)
        log_bar = QHBoxLayout()
        self._log_search_timer = QTimer(self)
        self._log_search_timer.setSingleShot(True)
        self._log_search_timer.setInterval(120)
        self._log_search_timer.timeout.connect(self._render_logs)
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Filter audit logs by actor, action, model, or summary…")
        self.log_search.textChanged.connect(lambda _: self._log_search_timer.start())
        log_bar.addWidget(self.log_search, 1)
        log_bar.addWidget(make_btn("Inspect Entry", "", self._inspect_selected_log))
        log_bar.addWidget(make_btn("Export Logs CSV…", "", self._export_logs_csv))
        l2.addLayout(log_bar)
        self.log_tbl = make_table(["Timestamp", "Actor", "Role", "Action", "Target", "Summary"], stretch_cols=[5], row_height=34)
        self.log_tbl.doubleClicked.connect(lambda _: self._inspect_selected_log())
        l2.addWidget(self.log_tbl, 1)
        self.tabs.addTab(t2, "Audit Logs")

        # Tab 4: Active Counters & Paired Devices
        t4 = QWidget()
        l4 = QVBoxLayout(t4)
        l4.setContentsMargins(10, 10, 10, 10)
        l4.setSpacing(8)
        dev_bar = QHBoxLayout()
        dev_lbl = QLabel("Live POS counters & paired mobile scanner devices for this store:")
        dev_lbl.setStyleSheet("font-size: 12px; color: #94A3B8;")
        dev_bar.addWidget(dev_lbl, 1)
        dev_bar.addWidget(make_btn("Generate PC Activation Code", "PrimaryBtn", self._open_pc_activation_manager))
        dev_bar.addWidget(make_btn("Disconnect Paired Device", "DangerBtn", self._revoke_selected_device))
        l4.addLayout(dev_bar)
        self.counters_tbl = make_table(["Counter ID", "Name", "Cashier", "Last Heartbeat", "Status"], stretch_cols=[1, 2], row_height=32)
        self.devices_tbl = make_table(["Device ID", "Device Name", "Assigned Counter", "Paired By", "Status"], stretch_cols=[1, 2], row_height=32)
        l4.addWidget(self.counters_tbl, 1)
        l4.addWidget(self.devices_tbl, 1)
        self.tabs.addTab(t4, "Active Counters && Devices")

    def on_show(self):
        run_async(
            api.get,
            on_success=self._on_loaded,
            on_error=lambda m: show_error(self, "Staff Error", m),
            path="/admin/users/",
            params={"group": "staff", "page_size": 200},
        )
        run_async(
            api.get,
            on_success=lambda d: (setattr(self, "_logs", unwrap_list(d)), self._render_logs()),
            on_error=lambda _: None,
            path="/admin/audit-logs/",
            params={"page_size": 200},
        )
        run_async(
            api.get,
            on_success=self._on_rbac_loaded,
            on_error=lambda _: None,
            path="/admin/rbac-policy/",
        )
        run_async(
            api.get,
            on_success=self._on_terminals_loaded,
            on_error=lambda _: None,
            path="/orders/terminals/",
        )
        run_async(
            api.get,
            on_success=self._on_devices_loaded,
            on_error=lambda _: None,
            path="/auth/store-app/paired-devices/",
        )

    def _on_terminals_loaded(self, data):
        rows = data.get("terminals") if isinstance(data, dict) else unwrap_list(data)
        rows = rows or []
        self.counters_tbl.setRowCount(len(rows))
        for i, t in enumerate(rows):
            online = bool(t.get("is_online") or t.get("is_active", True))
            set_cell(self.counters_tbl, i, 0, t.get("terminal_id") or f"#{t.get('id')}", bold=True)
            set_cell(self.counters_tbl, i, 1, t.get("name") or "Counter", bold=True)
            set_cell(self.counters_tbl, i, 2, t.get("assigned_cashier_name") or t.get("cashier_name") or "Any Cashier")
            set_cell(self.counters_tbl, i, 3, _fmt_ist(t.get("last_heartbeat") or t.get("last_seen_at") or "Never"))
            set_cell(self.counters_tbl, i, 4, "Online" if online else "Offline", bold=True, color="#4ADE80" if online else "#94A3B8")

    def _on_devices_loaded(self, data):
        rows = data.get("devices") if isinstance(data, dict) else unwrap_list(data)
        rows = rows or []
        self._paired_devices = rows
        self.devices_tbl.setRowCount(len(rows))
        for i, d in enumerate(rows):
            did = str(d.get("device_id") or d.get("id") or "—")
            set_cell(self.devices_tbl, i, 0, did[:18], bold=True, user_data=did)
            set_cell(self.devices_tbl, i, 1, d.get("device_name") or d.get("name") or "Store App Scanner", bold=True)
            set_cell(self.devices_tbl, i, 2, d.get("terminal_name") or d.get("terminal_id") or "Counter 1")
            set_cell(self.devices_tbl, i, 3, d.get("paired_by") or d.get("user_name") or "—")
            set_cell(self.devices_tbl, i, 4, "Paired ✓", bold=True, color="#4ADE80")

    def _open_pc_activation_manager(self):
        from ..widgets.terminal_manager import TerminalManagerDialog
        dlg = TerminalManagerDialog(self)
        dlg.exec()
        self.on_show()

    def _revoke_selected_device(self):
        r = self.devices_tbl.currentRow()
        if r < 0:
            show_info(self, "Select Device", "Select a paired mobile device row first.")
            return
        it = self.devices_tbl.item(r, 0)
        did = str(it.data(Qt.ItemDataRole.UserRole) or "") if it else ""
        if not did:
            return
        if not confirm(self, "Disconnect Paired Device", f"Revoke and disconnect device {did[:18]}?"):
            return
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Disconnected", "Device pairing revoked."), self.on_show()),
            on_error=lambda m: show_error(self, "Revoke Error", m),
            path="/auth/store-app/revoke-device/",
            json_body={"device_id": did},
        )

    def _on_rbac_loaded(self, data):
        if not isinstance(data, dict):
            return
        rp = data.get("rbac_policy") if isinstance(data.get("rbac_policy"), dict) else {}
        pol = data.get("policy") if isinstance(data.get("policy"), dict) else (rp.get("guardrails") if isinstance(rp.get("guardrails"), dict) else data)
        self.pol_max_disc_spin.setValue(float(pol.get("cashier_max_discount_pct") if pol.get("cashier_max_discount_pct") is not None else 10.0))
        self.pol_writeoff_spin.setValue(int(float(pol.get("stock_writeoff_pin_threshold") if pol.get("stock_writeoff_pin_threshold") is not None else 500)))
        self.pol_pin_void_cb.setChecked(bool(pol.get("require_pin_bill_void", True)))
        self.pol_pin_cost_cb.setChecked(bool(pol.get("require_pin_below_cost", True)))
        self.pol_pin_credit_cb.setChecked(bool(pol.get("require_pin_credit_override", True)))
        self.pol_hide_cost_cb.setChecked(bool(pol.get("hide_cost_from_cashier", True)))

    def _save_rbac_policy(self):
        guardrails = {
            "cashier_max_discount_pct": float(self.pol_max_disc_spin.value()),
            "stock_writeoff_pin_threshold": int(self.pol_writeoff_spin.value()),
            "require_pin_bill_void": self.pol_pin_void_cb.isChecked(),
            "require_pin_below_cost": self.pol_pin_cost_cb.isChecked(),
            "require_pin_credit_override": self.pol_pin_credit_cb.isChecked(),
            "hide_cost_from_cashier": self.pol_hide_cost_cb.isChecked(),
        }
        payload = {"rbac_policy": {"guardrails": guardrails}, **guardrails}
        run_async(
            api.patch,
            on_success=lambda _: show_info(self, "Policy Saved", "Store RBAC permissions and PIN guardrails updated."),
            on_error=lambda m: show_error(self, "Policy Error", m),
            path="/admin/rbac-policy/",
            json_body=payload,
        )

    def _on_loaded(self, data):
        rows = [u for u in unwrap_list(data) if u.get("role") not in ("CUSTOMER", "RIDER", "PARTNER", "PICKER_PACKER")]
        self._staff = rows
        sub = ((load_config().get("user") or {}).get("subscription")) or {}
        max_staff = sub.get("max_staff")
        active_cnt = sum(1 for u in rows if u.get("is_active", True))
        if isinstance(max_staff, (int, float)) and int(max_staff) < 0:
            self.k_total.setText(f"{len(rows)} / ∞")
        elif max_staff:
            self.k_total.setText(f"{len(rows)} / {int(max_staff)}")
        else:
            self.k_total.setText(str(len(rows)))
        self.k_cashiers.setText(str(sum(1 for u in rows if u.get("role") == "CASHIER" and u.get("is_active", True))))
        self.k_active.setText(str(active_cnt))
        self.k_susp.setText(str(sum(1 for u in rows if not u.get("is_active", True))))
        self._render_staff()

    def _render_staff(self):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        green = "#4ADE80" if dark else "#15803D"
        red = "#F87171" if dark else "#DC2626"
        q = self.search_in.text().strip().lower()
        rf = self.role_filter.currentData() or ""
        rows = self._staff
        if rf:
            rows = [u for u in rows if u.get("role") == rf]
        if q:
            rows = [
                u for u in rows
                if q in str(u.get("name") or "").lower()
                or q in str(u.get("user_code") or "").lower()
                or q in str(u.get("phone") or "").lower()
                or q in str(u.get("email") or "").lower()
                or q in str(u.get("designation") or "").lower()
            ]
        self._filtered = rows
        self.tbl.setUpdatesEnabled(False)
        try:
            self.tbl.setRowCount(len(rows))
            for i, u in enumerate(rows):
                active = u.get("is_active", True)
                role = str(u.get("role") or "—")
                has_pin = bool(u.get("has_manager_pin") or u.get("has_override_pin") or u.get("pin_configured"))
                set_cell(self.tbl, i, 0, u.get("user_code") or f"#{u.get('id')}", bold=True)
                set_cell(self.tbl, i, 1, u.get("name") or "—", bold=True)
                set_cell(self.tbl, i, 2, role, bold=True, color=green if role == "CASHIER" else None)
                set_cell(self.tbl, i, 3, u.get("designation") or "—")
                set_cell(self.tbl, i, 4, u.get("phone") or "—")
                set_cell(self.tbl, i, 5, u.get("email") or "—")
                set_cell(self.tbl, i, 6, "Set ✓" if has_pin else "—", color=green if has_pin else None)
                set_cell(self.tbl, i, 7, str(u.get("orders_count") or 0), align_right=True)
                set_cell(self.tbl, i, 8, _fmt_ist(u.get("last_login") or "Never"))
                set_cell(self.tbl, i, 9, "Active" if active else "Suspended", bold=True, color=green if active else red)
        finally:
            self.tbl.setUpdatesEnabled(True)

    def _selected_user(self) -> dict | None:
        r = self.tbl.currentRow()
        if r < 0 or r >= len(self._filtered):
            return None
        return self._filtered[r]

    def _render_logs(self):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        green = "#4ADE80" if dark else "#15803D"
        q = self.log_search.text().strip().lower()
        rows = self._logs
        if q:
            rows = [
                r for r in rows
                if q in str(r.get("actor_name") or "").lower()
                or q in str(r.get("action") or "").lower()
                or q in str(r.get("target_model") or r.get("entity_type") or "").lower()
                or q in str(r.get("summary") or r.get("description") or "").lower()
            ]
        self._filtered_logs = rows
        self.log_tbl.setUpdatesEnabled(False)
        try:
            self.log_tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                set_cell(self.log_tbl, i, 0, _fmt_ist(r.get("created_at") or r.get("timestamp") or ""), user_data=r)
                set_cell(self.log_tbl, i, 1, r.get("actor_name") or "System", bold=True)
                set_cell(self.log_tbl, i, 2, r.get("actor_role") or "—")
                set_cell(self.log_tbl, i, 3, str(r.get("action") or "—").upper(), bold=True, color=green)
                set_cell(self.log_tbl, i, 4, r.get("target_model") or r.get("entity_type") or r.get("object_repr") or "—")
                set_cell(self.log_tbl, i, 5, r.get("summary") or r.get("description") or r.get("object_repr") or "—")
        finally:
            self.log_tbl.setUpdatesEnabled(True)

    def _inspect_selected_log(self):
        r = self.log_tbl.currentRow()
        if r < 0:
            show_info(self, "Select Log Entry", "Select an audit log row first.")
            return
        it = self.log_tbl.item(r, 0)
        entry = it.data(Qt.ItemDataRole.UserRole) if it else None
        if isinstance(entry, dict):
            AuditLogDetailDialog(self, entry).exec()

    def _export_logs_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Audit Logs CSV", "finovapos_audit_logs.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            rows = getattr(self, "_filtered_logs", self._logs)
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["Timestamp", "Actor", "Role", "Action", "Target", "Summary", "IP"])
                for r in rows:
                    w.writerow([
                        _safe_csv_cell(_fmt_ist(r.get("created_at") or r.get("timestamp") or "")),
                        _safe_csv_cell(r.get("actor_name") or "System"),
                        _safe_csv_cell(r.get("actor_role") or ""),
                        _safe_csv_cell(r.get("action") or ""),
                        _safe_csv_cell(r.get("target_model") or r.get("entity_type") or ""),
                        _safe_csv_cell(r.get("summary") or r.get("description") or ""),
                        _safe_csv_cell(r.get("ip_address") or ""),
                    ])
            show_info(self, "Exported", f"Exported {len(rows)} audit log(s) to:\n{path}")
        except Exception as exc:
            show_error(self, "Export Error", str(exc))

    def _add(self):
        if StaffDialog(self).exec():
            self.on_show()

    def _edit(self):
        u = self._selected_user()
        if not u:
            show_info(self, "Select Staff", "Select a team member row to edit.")
            return
        if StaffDialog(self, user=u).exec():
            self.on_show()

    def _reset_password(self):
        u = self._selected_user()
        if not u:
            show_info(self, "Select Staff", "Select a team member row to reset password.")
            return
        pwd, ok = prompt_text(
            self,
            "Reset Password",
            f"Enter new password (min 6 chars) for {u.get('name') or u.get('phone')}:",
            echo_mode=QLineEdit.EchoMode.Password,
        )
        if not ok or not pwd:
            return
        if len(pwd.strip()) < 6:
            show_error(self, "Validation", "Password must be at least 6 characters.")
            return
        pwd2, ok2 = prompt_text(
            self,
            "Confirm Password",
            f"Re-enter new password for {u.get('name') or u.get('phone')}:",
            echo_mode=QLineEdit.EchoMode.Password,
        )
        if not ok2 or pwd2.strip() != pwd.strip():
            show_error(self, "Validation", "Passwords do not match.")
            return
        run_async(
            api.post,
            on_success=lambda r: show_info(self, "Password Reset", (r or {}).get("detail") or "Password updated."),
            on_error=lambda m: show_error(self, "Reset Failed", m),
            path=f"/admin/users/{u['id']}/set_password/",
            json_body={"password": pwd.strip()},
        )

    def _force_logout(self):
        u = self._selected_user()
        if not u:
            show_info(self, "Select Staff", "Select a team member row first.")
            return
        if not confirm(
            self,
            "Force Logout User",
            f"Sign out {u.get('name') or u.get('phone')} from all active POS counters and paired mobile apps immediately?",
        ):
            return
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Sessions Revoked", (r or {}).get("detail") or "All active sessions revoked."), self.on_show()),
            on_error=lambda m: show_error(self, "Force Logout Failed", m),
            path=f"/admin/users/{u['id']}/force_logout/",
            json_body={},
        )

    def _toggle_active(self):
        u = self._selected_user()
        if not u:
            show_info(self, "Select Staff", "Select a team member row first.")
            return
        new_active = not u.get("is_active", True)
        verb = "Reactivate" if new_active else "Suspend"
        if not confirm(
            self,
            f"{verb} Account",
            f"{verb} {u.get('name') or u.get('phone')} ({u.get('role')})?",
        ):
            return
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Updated", (r or {}).get("detail") or f"Account {verb.lower()}d."), self.on_show()),
            on_error=lambda m: show_error(self, "Action Failed", m),
            path=f"/admin/users/{u['id']}/toggle_active/",
            json_body={"is_active": new_active},
        )

    def _delete(self):
        u = self._selected_user()
        if not u:
            show_info(self, "Select Staff", "Select a team member row to delete.")
            return
        if not confirm(
            self,
            "Delete / Deactivate Staff",
            f"Remove {u.get('name') or u.get('phone')}?\n\n"
            "If this staff member has past bills/orders, their account will be safely suspended "
            "instead of deleted to preserve financial audit trails.",
        ):
            return
        run_async(
            api.delete,
            on_success=lambda r: (show_info(self, "Done", (r or {}).get("detail") or "Removed."), self.on_show()),
            on_error=lambda m: show_error(self, "Delete Failed", m),
            path=f"/admin/users/{u['id']}/",
        )

    def _set_pin(self):
        u = self._selected_user()
        target_label = f"{u.get('name') or u.get('phone')} ({u.get('role')})" if u else "your own account"
        pin, ok = prompt_text(
            self,
            "Set Manager Override PIN",
            f"Enter 4–6 digit PIN for {target_label}:",
            echo_mode=QLineEdit.EchoMode.Password,
        )
        if not ok or not pin.strip():
            return
        clean_pin = pin.strip()
        if not clean_pin.isdigit() or not (4 <= len(clean_pin) <= 6):
            show_error(self, "Validation", "PIN must be 4 to 6 numeric digits.")
            return
        pin2, ok2 = prompt_text(
            self,
            "Confirm Override PIN",
            f"Re-enter 4–6 digit PIN for {target_label}:",
            echo_mode=QLineEdit.EchoMode.Password,
        )
        if not ok2 or pin2.strip() != clean_pin:
            show_error(self, "Validation", "PIN entries do not match.")
            return
        body = {"pin": clean_pin}
        if u and u.get("id"):
            body["user_id"] = u["id"]
        run_async(
            api.post,
            on_success=lambda _: show_info(self, "PIN Saved", f"Manager Override PIN updated for {target_label}."),
            on_error=lambda m: show_error(self, "PIN Error", m),
            path="/accounting/security/set-pin/",
            json_body=body,
        )
