"""Pure native Qt 6 Team, Roles & Audit Logs module (Full CRUD + RBAC)."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import load_config
from ..widgets.common import (
    FreeDialog,
    make_btn,
    make_kpi_card,
    make_page_header,
    make_table,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async

STAFF_ROLES = [
    ("CASHIER", "Cashier — POS billing & own cash drawer shift"),
    ("STORE_SUPERVISOR", "Supervisor — Floor oversight, returns & PIN overrides"),
    ("INVENTORY_MANAGER", "Inventory Manager — Stock, GRN, POs & barcodes"),
    ("ACCOUNTANT", "Accountant — Expenses, shifts, payroll & books"),
    ("MANAGER", "Store Manager — Full store operations"),
    ("EMPLOYEE", "Employee — General store floor access"),
]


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
            elif user["role"] in ("ADMIN", "CEO"):
                self.role_cb.addItem(f"{user['role']} — Store Owner / Admin", user["role"])
                self.role_cb.setCurrentIndex(self.role_cb.count() - 1)
                self.role_cb.setEnabled(False)

        self.pass_in = QLineEdit()
        self.pass_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_in.setPlaceholderText("Leave blank to keep current password" if is_edit else "Minimum 6 characters")

        form.addRow("Full Name *:", self.name_in)
        form.addRow("Email *:", self.email_in)
        form.addRow("Mobile *:", self.phone_in)
        form.addRow("Role *:", self.role_cb)
        form.addRow("Counter / Designation:", self.desig_in)
        if not is_edit:
            form.addRow("Password *:", self.pass_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        row.addWidget(make_btn("Save Changes" if is_edit else "Create Staff", "PrimaryBtn", self._save))
        lay.addLayout(row)

    def _save(self):
        name = self.name_in.text().strip()
        email = self.email_in.text().strip()
        phone = self.phone_in.text().strip()
        pwd = self.pass_in.text()
        if not (name and phone):
            show_error(self, "Validation", "Name and mobile number are required.")
            return
        if not self.user and (not email or len(pwd) < 6):
            show_error(self, "Validation", "Email and password (min 6 characters) are required for new staff.")
            return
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
        if not self.user:
            payload["password"] = pwd
            run_async(
                api.post,
                on_success=lambda r: (
                    show_info(self, "Created", f"Staff account '{name}' created ({(r or {}).get('user_code') or payload['role']})."),
                    self.accept(),
                ),
                on_error=lambda m: show_error(self, "Create Failed", m),
                path="/admin/users/",
                json_body=payload,
            )
        else:
            run_async(
                api.patch,
                on_success=lambda _: (show_info(self, "Updated", f"Staff account '{name}' updated."), self.accept()),
                on_error=lambda m: show_error(self, "Update Failed", m),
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
        actions.addWidget(make_btn("Edit", "", self._edit))
        actions.addWidget(make_btn("Reset Password", "", self._reset_password))
        actions.addWidget(make_btn("Toggle Active", "", self._toggle_active))
        actions.addWidget(make_btn("Set PIN", "", self._set_pin, icon_name="shield"))
        actions.addWidget(make_btn("Delete", "DangerBtn", self._delete))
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
            ["Code", "Name", "Role", "Designation", "Mobile", "Email", "Bills", "Last Login", "Status"],
            stretch_cols=[1, 5],
        )
        self.tbl.doubleClicked.connect(self._edit)
        l1.addWidget(self.tbl, 1)
        self.tabs.addTab(t1, "Team Members")

        # Tab 2: Security Audit Logs
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(10, 10, 10, 10)
        l2.setSpacing(8)
        self._log_search_timer = QTimer(self)
        self._log_search_timer.setSingleShot(True)
        self._log_search_timer.setInterval(120)
        self._log_search_timer.timeout.connect(self._render_logs)
        self.log_search = QLineEdit()
        self.log_search.setPlaceholderText("Filter audit logs by actor, action, model, or summary…")
        self.log_search.textChanged.connect(lambda _: self._log_search_timer.start())
        l2.addWidget(self.log_search)
        self.log_tbl = make_table(["Timestamp", "Actor", "Role", "Action", "Target", "Summary"], stretch_cols=[5], row_height=34)
        l2.addWidget(self.log_tbl, 1)
        self.tabs.addTab(t2, "Audit Logs")

    def on_show(self):
        run_async(
            api.get,
            on_success=self._on_loaded,
            on_error=lambda m: show_error(self, "Staff Error", m),
            path="/admin/users/",
            params={"page_size": 200},
        )
        run_async(
            api.get,
            on_success=lambda d: (setattr(self, "_logs", unwrap_list(d)), self._render_logs()),
            on_error=lambda _: None,
            path="/admin/audit-logs/",
            params={"page_size": 120},
        )

    def _on_loaded(self, data):
        rows = [u for u in unwrap_list(data) if u.get("role") not in ("CUSTOMER", "RIDER")]
        self._staff = rows
        self.k_total.setText(str(len(rows)))
        self.k_cashiers.setText(str(sum(1 for u in rows if u.get("role") == "CASHIER" and u.get("is_active", True))))
        self.k_active.setText(str(sum(1 for u in rows if u.get("is_active", True))))
        self.k_susp.setText(str(sum(1 for u in rows if not u.get("is_active", True))))
        self._render_staff()

    def _render_staff(self):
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
                set_cell(self.tbl, i, 0, u.get("user_code") or f"#{u.get('id')}", bold=True)
                set_cell(self.tbl, i, 1, u.get("name") or "—", bold=True)
                set_cell(self.tbl, i, 2, role, bold=True, color="#15803D" if role == "CASHIER" else None)
                set_cell(self.tbl, i, 3, u.get("designation") or "—")
                set_cell(self.tbl, i, 4, u.get("phone") or "—")
                set_cell(self.tbl, i, 5, u.get("email") or "—")
                set_cell(self.tbl, i, 6, str(u.get("orders_count") or 0), align_right=True)
                set_cell(self.tbl, i, 7, str(u.get("last_login") or "Never")[:16].replace("T", " "))
                set_cell(self.tbl, i, 8, "Active" if active else "Suspended", bold=True, color="#15803D" if active else "#DC2626")
        finally:
            self.tbl.setUpdatesEnabled(True)

    def _selected_user(self) -> dict | None:
        r = self.tbl.currentRow()
        if r < 0 or r >= len(self._filtered):
            return None
        return self._filtered[r]

    def _render_logs(self):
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
        self.log_tbl.setUpdatesEnabled(False)
        try:
            self.log_tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                set_cell(self.log_tbl, i, 0, str(r.get("created_at") or r.get("timestamp") or "")[:19].replace("T", " "))
                set_cell(self.log_tbl, i, 1, r.get("actor_name") or "System", bold=True)
                set_cell(self.log_tbl, i, 2, r.get("actor_role") or "—")
                set_cell(self.log_tbl, i, 3, str(r.get("action") or "—").upper(), bold=True, color="#15803D")
                set_cell(self.log_tbl, i, 4, r.get("target_model") or r.get("entity_type") or r.get("object_repr") or "—")
                set_cell(self.log_tbl, i, 5, r.get("summary") or r.get("description") or r.get("object_repr") or "—")
        finally:
            self.log_tbl.setUpdatesEnabled(True)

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
        pwd, ok = QInputDialog.getText(
            self,
            "Reset Password",
            f"Enter new password (min 6 chars) for {u.get('name') or u.get('phone')}:",
            QLineEdit.EchoMode.Password,
        )
        if not ok or not pwd:
            return
        if len(pwd.strip()) < 6:
            show_error(self, "Validation", "Password must be at least 6 characters.")
            return
        run_async(
            api.post,
            on_success=lambda r: show_info(self, "Password Reset", (r or {}).get("detail") or "Password updated."),
            on_error=lambda m: show_error(self, "Reset Failed", m),
            path=f"/admin/users/{u['id']}/set_password/",
            json_body={"password": pwd.strip()},
        )

    def _toggle_active(self):
        u = self._selected_user()
        if not u:
            show_info(self, "Select Staff", "Select a team member row first.")
            return
        new_active = not u.get("is_active", True)
        verb = "Reactivate" if new_active else "Suspend"
        if QMessageBox.question(
            self,
            f"{verb} Account",
            f"{verb} {u.get('name') or u.get('phone')} ({u.get('role')})?",
        ) != QMessageBox.StandardButton.Yes:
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
        if QMessageBox.question(
            self,
            "Delete / Deactivate Staff",
            f"Remove {u.get('name') or u.get('phone')}?\n\n"
            "If this staff member has past bills/orders, their account will be safely suspended "
            "instead of deleted to preserve financial audit trails.",
        ) != QMessageBox.StandardButton.Yes:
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
        pin, ok = QInputDialog.getText(
            self,
            "Set Manager Override PIN",
            f"Enter 4–6 digit PIN for {target_label}:",
            QLineEdit.EchoMode.Password,
        )
        if not ok or not pin.strip():
            return
        body = {"pin": pin.strip()}
        if u and u.get("id"):
            body["user_id"] = u["id"]
        run_async(
            api.post,
            on_success=lambda _: show_info(self, "PIN Saved", f"Manager Override PIN updated for {target_label}."),
            on_error=lambda m: show_error(self, "PIN Error", m),
            path="/accounting/security/set-pin/",
            json_body=body,
        )
