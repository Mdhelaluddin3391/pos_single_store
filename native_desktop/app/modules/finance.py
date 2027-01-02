"""Enterprise Cash Register, Store Expenses, 3-Tier Treasury (Drawer ↔ Safe ↔ Bank), Payroll, Passbook & Monthly Close."""
import re
from datetime import date, datetime
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config, save_config
from ..hardware import open_cash_drawer, print_shift_report_direct
from ..theme import get_tokens
from ..widgets.common import (
    FreeDialog,
    confirm,
    make_btn,
    make_kpi_card,
    make_menu_btn,
    make_page_header,
    make_table,
    make_table_search,
    prompt_text,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async


def _fmt_local_dt(raw: str | None) -> str:
    """Convert ISO-8601 UTC/aware timestamps to local display format (YYYY-MM-DD HH:MM)."""
    s = str(raw or "").strip()
    if not s:
        return "—"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return s[:16].replace("T", " ")


class AccountLedgerDialog(FreeDialog):
    """Drill-down General Ledger statement for any Chart of Accounts code."""

    def __init__(self, parent, code: str, name: str):
        super().__init__(parent)
        self.code = code
        self.setWindowTitle(f"Account Ledger — {code} · {name}")
        self.resize(860, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.addWidget(QLabel("From:"))
        self.from_in = QLineEdit()
        self.from_in.setPlaceholderText("YYYY-MM-DD (optional)")
        self.from_in.setFixedWidth(135)
        top.addWidget(self.from_in)
        top.addWidget(QLabel("To:"))
        self.to_in = QLineEdit()
        self.to_in.setPlaceholderText("YYYY-MM-DD (optional)")
        self.to_in.setFixedWidth(135)
        top.addWidget(self.to_in)
        top.addWidget(make_btn("Load Ledger", "PrimaryBtn", self._load))
        top.addStretch()
        self.summary_lbl = QLabel("Loading…")
        self.summary_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #4ADE80;")
        top.addWidget(self.summary_lbl)
        lay.addLayout(top)

        self.tbl = make_table(
            ["Date", "Voucher #", "Type", "Description / Narration", "Debit", "Credit", "Running Bal"],
            stretch_cols=[3],
            row_height=30,
        )
        lay.addWidget(self.tbl, 1)

        br = QHBoxLayout()
        br.addStretch()
        br.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(br)
        self._load()

    def _load(self):
        params = {}
        sid = load_config().get("active_store_id")
        if sid:
            params["store_id"] = sid
        if self.from_in.text().strip():
            params["from_date"] = self.from_in.text().strip()
        if self.to_in.text().strip():
            params["to_date"] = self.to_in.text().strip()
        run_async(
            api.get,
            on_success=self._on_data,
            on_error=lambda m: show_error(self, "Ledger Error", m),
            path=f"/accounting/accounts/{self.code}/ledger/",
            params=params,
        )

    def _on_data(self, data):
        if not isinstance(data, dict):
            return
        op = float(data.get("opening_balance") or 0)
        cl = float(data.get("closing_balance") or 0)
        entries = data.get("entries") or []
        self.summary_lbl.setText(f"Opening: {fmt_inr(op)}   ·   Closing: {fmt_inr(cl)}   ·   {len(entries)} entries")
        self.tbl.setRowCount(len(entries))
        for i, e in enumerate(entries):
            desc = str(e.get("description") or "")
            nar = str(e.get("narration") or "")
            full_desc = f"{desc} — {nar}" if (nar and nar != desc) else desc
            set_cell(self.tbl, i, 0, str(e.get("entry_date") or ""))
            set_cell(self.tbl, i, 1, str(e.get("entry_number") or ""), bold=True)
            set_cell(self.tbl, i, 2, str(e.get("reference_type") or ""))
            set_cell(self.tbl, i, 3, full_desc)
            dr = float(e.get("debit") or 0)
            cr = float(e.get("credit") or 0)
            set_cell(self.tbl, i, 4, fmt_inr(dr) if dr else "—", align_right=True)
            set_cell(self.tbl, i, 5, fmt_inr(cr) if cr else "—", align_right=True)
            set_cell(self.tbl, i, 6, fmt_inr(e.get("running_balance") or 0), align_right=True, bold=True)


class ExpenseDialog(FreeDialog):
    MODES = (
        ("UPI", "UPI / QR Code"),
        ("CASH_DRAWER", "POS Counter Cash Drawer"),
        ("STORE_SAFE", "Store Safe (Cash Vault)"),
        ("PETTY_CASH", "Store Petty Cash"),
        ("BANK_TRANSFER", "Bank Transfer (Current Account)"),
        ("CHEQUE", "Bank Cheque"),
        ("STAFF_PAID", "Paid by Staff / Reimbursement"),
        ("OTHER", "Other"),
    )

    def __init__(self, parent=None, categories: list[dict] | None = None, expense: dict | None = None):
        super().__init__(parent)
        self.expense = expense
        is_edit = expense is not None
        self.setWindowTitle("Edit Operating Expense" if is_edit else "Record Operating Expense")
        self.setFixedWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)
        form = QFormLayout()
        form.setSpacing(9)

        self.title_in = QLineEdit(str((expense or {}).get("title") or ""))
        self.title_in.setPlaceholderText("e.g. Store Rent, Electricity Bill, Packaging Supplies")

        self.cat_cb = QComboBox()
        for c in (categories or []):
            self.cat_cb.addItem(str(c.get("name") or f"Cat #{c.get('id')}"), c.get("id"))
        if not is_edit:
            self.cat_cb.addItem("Inbound Freight / Transport", "__FREIGHT__")
        if is_edit and expense.get("category"):
            idx = self.cat_cb.findData(expense["category"])
            if idx >= 0:
                self.cat_cb.setCurrentIndex(idx)

        self.amt_in = QDoubleSpinBox()
        self.amt_in.setRange(0.01, 9999999)
        self.amt_in.setDecimals(2)
        self.amt_in.setPrefix("₹")
        self.amt_in.setValue(float((expense or {}).get("amount") or 0))

        self.status_cb = QComboBox()
        self.status_cb.addItem("Paid", "PAID")
        self.status_cb.addItem("Pending / Due", "PENDING")
        self.status_cb.addItem("Partially Paid", "PARTIAL")
        if is_edit and expense.get("payment_status"):
            sidx = self.status_cb.findData(expense["payment_status"])
            if sidx >= 0:
                self.status_cb.setCurrentIndex(sidx)

        self.paid_in = QDoubleSpinBox()
        self.paid_in.setRange(0, 9999999)
        self.paid_in.setDecimals(2)
        self.paid_in.setPrefix("₹")
        self.paid_in.setValue(float((expense or {}).get("paid_amount") or 0))

        self.mode_cb = QComboBox()
        for code, lbl in self.MODES:
            self.mode_cb.addItem(lbl, code)
        if is_edit and expense.get("payment_mode"):
            midx = self.mode_cb.findData(expense["payment_mode"])
            if midx >= 0:
                self.mode_cb.setCurrentIndex(midx)

        self.payee_in = QLineEdit(str((expense or {}).get("payee_name") or ""))
        self.payee_in.setPlaceholderText("Landlord / Vendor / Staff name (optional)")

        self.bill_in = QLineEdit(str((expense or {}).get("bill_number") or ""))
        self.bill_in.setPlaceholderText("Invoice / voucher # (optional)")

        self.date_in = QLineEdit(str((expense or {}).get("expense_date") or date.today().isoformat())[:10])
        self.note_in = QLineEdit(str((expense or {}).get("notes") or ""))
        self.note_in.setPlaceholderText("Optional notes / remarks")

        self.status_cb.currentIndexChanged.connect(self._sync_paid_visibility)
        self.amt_in.valueChanged.connect(lambda v: self.paid_in.setValue(v) if self.status_cb.currentData() == "PAID" else None)

        form.addRow("Title *:", self.title_in)
        form.addRow("Category *:", self.cat_cb)
        form.addRow("Total Amount ₹ *:", self.amt_in)
        form.addRow("Payment Status:", self.status_cb)
        form.addRow("Paid Amount ₹:", self.paid_in)
        form.addRow("Payment Mode:", self.mode_cb)
        form.addRow("Payee / Vendor:", self.payee_in)
        form.addRow("Bill / Ref #:", self.bill_in)
        form.addRow("Expense Date:", self.date_in)
        form.addRow("Notes:", self.note_in)
        lay.addLayout(form)
        self._sync_paid_visibility()

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Changes" if is_edit else "Save Expense", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _sync_paid_visibility(self):
        st = self.status_cb.currentData()
        self.paid_in.setEnabled(st == "PARTIAL")
        if st == "PAID":
            self.paid_in.setValue(self.amt_in.value())
        elif st == "PENDING":
            self.paid_in.setValue(0.0)

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        t = self.title_in.text().strip()
        if not t:
            show_error(self, "Validation", "Title is required.")
            return
        cat_id = self.cat_cb.currentData()
        if not cat_id:
            show_error(self, "Validation", "Create/select an Expense Category first.")
            return
        amt = float(self.amt_in.value())
        dt = self.date_in.text().strip() or date.today().isoformat()
        if cat_id == "__FREIGHT__":
            raw_mode = str(self.mode_cb.currentData() or "CASH_DRAWER")
            f_mode = "STORE_SAFE" if raw_mode == "STORE_SAFE" else ("UPI" if raw_mode == "UPI" else ("BANK" if raw_mode in ("BANK_TRANSFER", "CHEQUE") else "CASH"))
            self.save_btn.setEnabled(False)
            run_async(
                api.post,
                on_success=lambda _: (show_info(self, "Saved", "Inbound freight expense recorded."), self.accept()),
                on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Save Failed", m)),
                path="/admin/transport-expenses/",
                json_body={
                    "store": load_config().get("active_store_id"),
                    "trip_date": dt,
                    "route_description": t,
                    "vehicle_type": self.payee_in.text().strip() or "Tempo / Carrier",
                    "amount": round(amt, 2),
                    "payment_mode": f_mode,
                    "notes": self.note_in.text().strip(),
                },
            )
            return

        st = self.status_cb.currentData()
        paid = amt if st == "PAID" else (0.0 if st == "PENDING" else float(self.paid_in.value()))
        payload = {
            "title": t,
            "category": cat_id,
            "amount": amt,
            "paid_amount": paid,
            "payment_status": st,
            "payment_mode": self.mode_cb.currentData(),
            "payee_name": self.payee_in.text().strip() or None,
            "bill_number": self.bill_in.text().strip() or None,
            "expense_date": dt,
            "billing_period": dt[:7],
            "notes": self.note_in.text().strip() or None,
            "store": load_config().get("active_store_id"),
            "channel": "POS",
        }
        self.save_btn.setEnabled(False)
        if self.expense and self.expense.get("id"):
            run_async(
                api.patch,
                on_success=lambda _: (show_info(self, "Updated", "Operating expense updated."), self.accept()),
                on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Update Failed", m)),
                path=f"/admin/expenses/{self.expense['id']}/",
                json_body=payload,
            )
        else:
            run_async(
                api.post,
                on_success=lambda _: (show_info(self, "Saved", "Operating expense recorded."), self.accept()),
                on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Save Failed", m)),
                path="/admin/expenses/",
                json_body=payload,
            )


class TransferDialog(FreeDialog):
    def __init__(self, parent=None, default_type: str = "SAFE_DROP"):
        super().__init__(parent)
        self.setWindowTitle("Record Cash / Bank Transfer")
        self.setFixedWidth(450)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)
        form = QFormLayout()

        self.type_cb = QComboBox()
        for code, lbl in (
            ("SAFE_DROP", "POS Cash Drawer → Store Safe"),
            ("SAFE_TO_BANK", "Store Safe → Bank Deposit"),
            ("SAFE_TO_DRAWER", "Store Safe → POS Cash Drawer (Float)"),
            ("BANK_TO_SAFE", "Bank → Store Safe Withdrawal"),
            ("CASH_TO_BANK", "POS Cash Drawer → Bank Deposit"),
            ("BANK_TO_CASH", "Bank → POS Cash Drawer Withdrawal"),
            ("OWNER_DRAWING", "Owner Drawing (Personal Withdrawal)"),
            ("CAPITAL_ADDED", "Owner Capital Contribution"),
        ):
            self.type_cb.addItem(lbl, code)
        idx = self.type_cb.findData(default_type)
        if idx >= 0:
            self.type_cb.setCurrentIndex(idx)

        self.mode_cb = QComboBox()
        self.mode_cb.addItem("POS Cash Drawer", "CASH_DRAWER")
        self.mode_cb.addItem("Store Safe (Cash Vault)", "STORE_SAFE")
        self.mode_cb.addItem("Bank Current Account", "BANK")

        self.amt_in = QDoubleSpinBox()
        self.amt_in.setRange(0.01, 99999999)
        self.amt_in.setDecimals(2)
        self.amt_in.setPrefix("₹")

        self.payee_in = QLineEdit()
        self.payee_in.setPlaceholderText("Payee / depositor (optional)")
        self.ref_in = QLineEdit()
        self.ref_in.setPlaceholderText("Bank slip / ref # (optional)")
        self.notes_in = QLineEdit()
        self.notes_in.setPlaceholderText("Reason / notes")

        form.addRow("Transfer Type:", self.type_cb)
        form.addRow("Account:", self.mode_cb)
        form.addRow("Amount ₹ *:", self.amt_in)
        form.addRow("Payee / Person:", self.payee_in)
        form.addRow("Reference #:", self.ref_in)
        form.addRow("Notes:", self.notes_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Record Transfer", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        self.save_btn.setEnabled(False)
        payload = {
            "store": load_config().get("active_store_id"),
            "channel": "POS",
            "transfer_type": self.type_cb.currentData(),
            "account_mode": self.mode_cb.currentData(),
            "amount": float(self.amt_in.value()),
            "transfer_date": date.today().isoformat(),
            "payee_name": self.payee_in.text().strip(),
            "reference_number": self.ref_in.text().strip(),
            "notes": self.notes_in.text().strip(),
        }
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Saved", "Transfer recorded."), self.accept()),
            on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Transfer Failed", m)),
            path="/admin/cash-transfers/",
            json_body=payload,
        )


class PayrollDialog(FreeDialog):
    def __init__(self, parent=None, staff_list: list[dict] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Record Salary / Advance")
        self.setFixedWidth(460)
        self._staff_by_id = {u.get("id"): u for u in (staff_list or []) if u.get("id")}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)
        form = QFormLayout()

        self.staff_cb = QComboBox()
        for u in (staff_list or []):
            pend = float(u.get("pending_advance") or 0)
            suffix = f" · Adv: {fmt_inr(pend)}" if pend > 0 else ""
            label = f"{u.get('name') or u.get('phone') or 'Staff'} ({u.get('role') or 'STAFF'}){suffix}"
            self.staff_cb.addItem(label, u.get("id"))

        self.type_cb = QComboBox()
        self.type_cb.addItem("Monthly Salary Payout", "SALARY_PAYOUT")
        self.type_cb.addItem("Salary Advance", "ADVANCE")

        self.mode_cb = QComboBox()
        for code, lbl in (
            ("CASH_DRAWER", "Cash Drawer"),
            ("PETTY_CASH", "Petty Cash"),
            ("BANK_TRANSFER", "Bank Transfer"),
            ("UPI", "UPI / QR"),
        ):
            self.mode_cb.addItem(lbl, code)

        self.period_in = QLineEdit(date.today().strftime("%Y-%m"))
        self.gross_in = QDoubleSpinBox(); self.gross_in.setRange(0, 9999999); self.gross_in.setDecimals(2); self.gross_in.setPrefix("₹")
        self.adv_in = QDoubleSpinBox(); self.adv_in.setRange(0, 9999999); self.adv_in.setDecimals(2); self.adv_in.setPrefix("₹")
        self.paid_in = QDoubleSpinBox(); self.paid_in.setRange(0.01, 9999999); self.paid_in.setDecimals(2); self.paid_in.setPrefix("₹")
        self.notes_in = QLineEdit()

        self.staff_cb.currentIndexChanged.connect(self._sync_staff_advance)
        self.type_cb.currentIndexChanged.connect(self._sync_staff_advance)
        self.gross_in.valueChanged.connect(self._recalc_net)
        self.adv_in.valueChanged.connect(self._recalc_net)

        form.addRow("Staff Member *:", self.staff_cb)
        form.addRow("Entry Type:", self.type_cb)
        form.addRow("Billing Month:", self.period_in)
        form.addRow("Gross Salary ₹:", self.gross_in)
        form.addRow("Advance Deducted ₹:", self.adv_in)
        form.addRow("Net Paid ₹ *:", self.paid_in)
        form.addRow("Payment Mode:", self.mode_cb)
        form.addRow("Notes:", self.notes_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Payroll Entry", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)
        self._sync_staff_advance()

    def _sync_staff_advance(self):
        is_sal = self.type_cb.currentData() == "SALARY_PAYOUT"
        self.gross_in.setEnabled(is_sal)
        self.adv_in.setEnabled(is_sal)
        u = self._staff_by_id.get(self.staff_cb.currentData()) or {}
        pend = float(u.get("pending_advance") or 0) if is_sal else 0.0
        self.adv_in.blockSignals(True)
        self.adv_in.setValue(pend)
        self.adv_in.blockSignals(False)
        self._recalc_net()

    def _recalc_net(self):
        if self.type_cb.currentData() == "SALARY_PAYOUT" and self.gross_in.value() > 0:
            net = max(0.0, self.gross_in.value() - self.adv_in.value())
            self.paid_in.setValue(net)

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        if not self.staff_cb.currentData():
            show_error(self, "Validation", "Select a staff member.")
            return
        self.save_btn.setEnabled(False)
        payload = {
            "store": load_config().get("active_store_id"),
            "channel": "POS",
            "staff": self.staff_cb.currentData(),
            "entry_type": self.type_cb.currentData(),
            "billing_period": self.period_in.text().strip() or date.today().strftime("%Y-%m"),
            "entry_date": date.today().isoformat(),
            "gross_salary": float(self.gross_in.value()),
            "advance_deducted": float(self.adv_in.value()),
            "paid_amount": float(self.paid_in.value()),
            "payment_mode": self.mode_cb.currentData(),
            "notes": self.notes_in.text().strip(),
        }
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Saved", "Payroll entry recorded."), self.accept()),
            on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Payroll Failed", m)),
            path="/admin/staff-payroll/",
            json_body=payload,
        )


class ShiftCashTxDialog(FreeDialog):
    """Record shift-wise Cash In (change float) or Cash Out (petty cash / safe drop / bank deposit / payout)."""

    PURPOSES_IN = (
        ("CHANGE_FLOAT", "Change / Float Added"),
        ("OWNER_CAPITAL", "Owner Capital Contribution"),
        ("OTHER", "Other Cash In"),
    )
    PURPOSES_OUT = (
        ("PETTY_SUPPLIES", "Petty Supplies"),
        ("LOCAL_PURCHASE", "Local Purchase"),
        ("STAFF_ADVANCE", "Staff Advance"),
        ("SAFE_DROP_LOCKER", "Safe Drop → Store Safe"),
        ("BANK_DEPOSIT", "Bank Cash Deposit"),
        ("OWNER_PERSONAL_DRAWING", "Owner Drawing"),
        ("REPAIR_MAINTENANCE", "Repair / Maintenance"),
        ("OTHER", "Other Payout"),
    )

    def __init__(self, parent, shift: dict, default_type: str = "CASH_IN", default_purpose: str | None = None):
        super().__init__(parent)
        self.shift = shift
        m = shift.get("live_metrics") or {}
        self.expected_now = float(m.get("expected_closing_cash") or shift.get("opening_float") or 0)
        self.setWindowTitle(f"Shift #{shift.get('id')} — Cash In / Cash Out")
        self.setFixedWidth(460)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        top = QLabel(f"Current Expected Cash in Drawer: {fmt_inr(self.expected_now)}")
        top.setStyleSheet("font-size: 13px; font-weight: 700; color: #16A34A;")
        lay.addWidget(top)

        form = QFormLayout()
        form.setSpacing(10)

        self.type_cb = QComboBox()
        self.type_cb.addItem("Cash In (+ Add to Drawer)", "CASH_IN")
        self.type_cb.addItem("Cash Out (− Withdraw from Drawer)", "CASH_OUT")
        tidx = self.type_cb.findData(default_type)
        if tidx >= 0:
            self.type_cb.setCurrentIndex(tidx)
        self.type_cb.currentIndexChanged.connect(self._on_type_change)

        self.purpose_cb = QComboBox()

        self.amt_in = QDoubleSpinBox()
        self.amt_in.setRange(0.01, 9999999)
        self.amt_in.setDecimals(2)
        self.amt_in.setPrefix("₹")
        self.amt_in.valueChanged.connect(self._update_preview)

        self.payee_in = QLineEdit()
        self.payee_in.setPlaceholderText("Person / vendor (optional)")

        self.reason_in = QLineEdit()
        self.reason_in.setPlaceholderText("Reason (required for Cash Out)")

        self.also_exp_chk = QCheckBox("Also record as Store Expense (updates P&&L)")
        self.also_exp_chk.setChecked(False)
        self.purpose_cb.currentIndexChanged.connect(self._on_purpose_change)

        form.addRow("Transaction Type:", self.type_cb)
        form.addRow("Purpose Category:", self.purpose_cb)
        form.addRow("Amount ₹ *:", self.amt_in)
        form.addRow("Payee / Person:", self.payee_in)
        form.addRow("Reason / Note:", self.reason_in)
        form.addRow("", self.also_exp_chk)
        lay.addLayout(form)

        self.preview_lbl = QLabel("")
        self.preview_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #64748B;")
        lay.addWidget(self.preview_lbl)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Record Transaction", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

        self._on_type_change()
        if default_purpose:
            pidx = self.purpose_cb.findData(default_purpose)
            if pidx >= 0:
                self.purpose_cb.setCurrentIndex(pidx)

    def _on_type_change(self):
        tx_type = self.type_cb.currentData()
        self.purpose_cb.clear()
        items = self.PURPOSES_IN if tx_type == "CASH_IN" else self.PURPOSES_OUT
        for code, lbl in items:
            self.purpose_cb.addItem(lbl, code)
        is_out = tx_type == "CASH_OUT"
        self.also_exp_chk.setVisible(is_out)
        self.reason_in.setPlaceholderText("Reason required for Cash Out" if is_out else "Optional note (e.g. Rs. 10/20 change)")
        self._on_purpose_change()
        self._update_preview()

    def _on_purpose_change(self):
        purp = str(self.purpose_cb.currentData() or "").upper()
        is_transfer_out = purp in ("SAFE_DROP_LOCKER", "BANK_DEPOSIT", "OWNER_PERSONAL_DRAWING", "OWNER_HOUSEHOLD")
        if is_transfer_out:
            self.also_exp_chk.setChecked(False)
            self.also_exp_chk.setEnabled(False)
        else:
            self.also_exp_chk.setEnabled(True)

    def _update_preview(self):
        amt = float(self.amt_in.value())
        if self.type_cb.currentData() == "CASH_IN":
            after = self.expected_now + amt
        else:
            after = self.expected_now - amt
        self.preview_lbl.setText(f"Projected Drawer Cash after entry: {fmt_inr(after)}")

    def _save(self):
        if not self.save_btn.isEnabled():
            return
        tx_type = self.type_cb.currentData()
        amt = float(self.amt_in.value())
        reason = self.reason_in.text().strip()
        if amt <= 0:
            show_error(self, "Validation", "Enter an amount greater than 0.")
            return
        if tx_type == "CASH_OUT" and not reason:
            show_error(self, "Validation", "Please enter a reason for withdrawing cash.")
            return
        purp = str(self.purpose_cb.currentData() or "").upper()
        inferred_tt = None
        if tx_type == "CASH_OUT":
            if purp == "SAFE_DROP_LOCKER":
                inferred_tt = "SAFE_DROP"
            elif purp == "BANK_DEPOSIT":
                inferred_tt = "CASH_TO_BANK"
            elif purp in ("OWNER_PERSONAL_DRAWING", "OWNER_HOUSEHOLD"):
                inferred_tt = "OWNER_DRAWING"
        payload = {
            "transaction_type": tx_type,
            "amount": amt,
            "purpose_category": purp,
            "payee_name": self.payee_in.text().strip(),
            "reason": reason or "Change added to drawer",
            "also_record_expense": bool(tx_type == "CASH_OUT" and not inferred_tt and self.also_exp_chk.isChecked()),
            **({"transfer_type": inferred_tt} if inferred_tt else {}),
        }
        self.save_btn.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Recorded", f"{tx_type.replace('_', ' ')} of {fmt_inr(amt)} saved."), self.accept()),
            on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Failed", m)),
            path=f"/admin/pos-shifts/{self.shift['id']}/add_transaction/",
            json_body=payload,
        )


class ShiftCashDialog(FreeDialog):
    DENOMS = (2000, 500, 200, 100, 50, 20, 10)

    def __init__(self, parent, mode: str = "OPEN", shift: dict | None = None, suggested_float: float = 0.0, has_previous: bool = False):
        super().__init__(parent)
        self.mode = mode
        self.shift = shift or {}
        self.live = self.shift.get("live_metrics") or {}
        self.expected_cash = float(self.live.get("expected_closing_cash") or self.shift.get("expected_closing_cash") or self.shift.get("opening_float") or 0)
        self.denom_inputs: dict[int, QSpinBox] = {}
        self.denom_totals: dict[int, QLabel] = {}

        if mode == "OPEN":
            self.setWindowTitle("Open Cash Register Shift")
            self.setFixedWidth(440)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(20, 18, 20, 18)
            lay.setSpacing(12)
            if has_previous:
                hint = QLabel(f"Last closed shift closing cash: {fmt_inr(suggested_float)} (auto-filled)")
                hint.setStyleSheet("font-size: 12px; font-weight: 600; color: #16A34A;")
                lay.addWidget(hint)
            form = QFormLayout()
            form.setSpacing(10)
            self.counter_in = QLineEdit(str(load_config().get("terminal_name") or "Counter 1"))
            self.counter_in.setPlaceholderText("e.g. Counter 1, Counter 2, Express Till")
            form.addRow("Counter / Till:", self.counter_in)
            self.cash_in = QDoubleSpinBox()
            self.cash_in.setRange(0, 9999999)
            self.cash_in.setDecimals(2)
            self.cash_in.setPrefix("₹")
            self.cash_in.setValue(float(suggested_float or 0))
            form.addRow("Opening Float ₹:", self.cash_in)
            self.notes_in = QLineEdit()
            self.notes_in.setPlaceholderText("Optional opening note (e.g. given by manager)")
            form.addRow("Notes:", self.notes_in)
            lay.addLayout(form)
            row = QHBoxLayout()
            row.addStretch()
            row.addWidget(make_btn("Cancel", "", self.reject))
            row.addWidget(make_btn("Open Shift", "PrimaryBtn", self.accept))
            lay.addLayout(row)
        else:
            self.setWindowTitle(f"Close Shift #{self.shift.get('id', '')} & Print Z-Report")
            self.setFixedWidth(520)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(20, 18, 20, 18)
            lay.setSpacing(10)

            sum_card = QFrame()
            sum_card.setObjectName("SurfaceCard")
            sg = QGridLayout(sum_card)
            sg.setContentsMargins(12, 10, 12, 10)
            sg.setHorizontalSpacing(14)
            sg.setVerticalSpacing(4)
            t = get_tokens(load_config().get("theme") or "dark")
            is_dark = (load_config().get("theme") or "dark").lower() == "dark"
            metrics = [
                ("Opening", self.live.get("opening_float", self.shift.get("opening_float", 0)), t["text_sub"]),
                ("Cash Sales", self.live.get("cash_sales", 0), "#4ADE80" if is_dark else "#15803D"),
                ("Cash In (+)", self.live.get("cash_in", 0), "#4ADE80" if is_dark else "#15803D"),
                ("Cash Out (−)", self.live.get("cash_out", 0), "#F87171" if is_dark else "#DC2626"),
                ("Expected", self.expected_cash, "#60A5FA" if is_dark else "#172B4D"),
            ]
            for col, (lbl, val, color) in enumerate(metrics):
                tl = QLabel(lbl)
                tl.setStyleSheet(f"font-size: 11px; color: {t['text_muted']}; font-weight: 600;")
                vl = QLabel(fmt_inr(val or 0))
                vl.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {color};")
                sg.addWidget(tl, 0, col, Qt.AlignCenter)
                sg.addWidget(vl, 1, col, Qt.AlignCenter)
            lay.addWidget(sum_card)

            title = QLabel("Count Physical Cash by Denomination")
            title.setStyleSheet("font-size: 12px; font-weight: 700; margin-top: 2px;")
            lay.addWidget(title)

            grid_card = QFrame()
            grid_card.setObjectName("SurfaceCard")
            dg = QGridLayout(grid_card)
            dg.setContentsMargins(14, 10, 14, 10)
            dg.setHorizontalSpacing(10)
            dg.setVerticalSpacing(6)
            for idx, note in enumerate(self.DENOMS):
                nl = QLabel(f"₹{note}  ×")
                nl.setStyleSheet("font-size: 13px; font-weight: 700;")
                sp = QSpinBox()
                sp.setRange(0, 9999)
                sp.setFixedWidth(96)
                sp.valueChanged.connect(self._recalc_denoms)
                tl = QLabel("₹0.00")
                tl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                tl.setStyleSheet("font-size: 13px; font-weight: 600; min-width: 90px;")
                dg.addWidget(nl, idx, 0)
                dg.addWidget(sp, idx, 1)
                dg.addWidget(tl, idx, 2)
                self.denom_inputs[note] = sp
                self.denom_totals[note] = tl

            cl = QLabel("Coins ₹")
            cl.setStyleSheet("font-size: 13px; font-weight: 700;")
            self.coins_in = QDoubleSpinBox()
            self.coins_in.setRange(0, 99999)
            self.coins_in.setDecimals(2)
            self.coins_in.setPrefix("₹")
            self.coins_in.setFixedWidth(120)
            self.coins_in.valueChanged.connect(self._recalc_denoms)
            self.coins_tot_lbl = QLabel("₹0.00")
            self.coins_tot_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.coins_tot_lbl.setStyleSheet("font-size: 13px; font-weight: 600;")
            dg.addWidget(cl, len(self.DENOMS), 0)
            dg.addWidget(self.coins_in, len(self.DENOMS), 1)
            dg.addWidget(self.coins_tot_lbl, len(self.DENOMS), 2)
            lay.addWidget(grid_card)

            res_row = QHBoxLayout()
            self.cash_in = QDoubleSpinBox()
            self.cash_in.setRange(0, 9999999)
            self.cash_in.setDecimals(2)
            self.cash_in.setPrefix("₹")
            self.cash_in.setMinimumWidth(140)
            self.cash_in.valueChanged.connect(self._update_variance)
            res_row.addWidget(QLabel("Total Counted:"))
            res_row.addWidget(self.cash_in)
            res_row.addStretch()
            self.var_lbl = QLabel("")
            self.var_lbl.setStyleSheet("font-size: 13px; font-weight: 800; padding: 4px 10px; border-radius: 6px;")
            res_row.addWidget(self.var_lbl)
            lay.addLayout(res_row)

            nf = QFormLayout()
            self.notes_in = QLineEdit()
            self.notes_in.setPlaceholderText("Closing note / explanation if shortage or overage")
            nf.addRow("Notes:", self.notes_in)
            lay.addLayout(nf)

            row = QHBoxLayout()
            row.addStretch()
            row.addWidget(make_btn("Cancel", "", self.reject))
            row.addWidget(make_btn("Close Shift && Print Z-Report", "DangerBtn", self.accept))
            lay.addLayout(row)

            self._update_variance()

    def _recalc_denoms(self):
        total = 0.0
        for note, sp in self.denom_inputs.items():
            sub = float(note * sp.value())
            self.denom_totals[note].setText(fmt_inr(sub))
            total += sub
        coins = float(self.coins_in.value())
        self.coins_tot_lbl.setText(fmt_inr(coins))
        total += coins
        self.cash_in.blockSignals(True)
        self.cash_in.setValue(total)
        self.cash_in.blockSignals(False)
        self._update_variance()

    def _update_variance(self):
        actual = float(self.cash_in.value())
        var = round(actual - self.expected_cash, 2)
        if abs(var) < 0.01:
            self.var_lbl.setText("Exact Match ✓")
            self.var_lbl.setStyleSheet("font-size: 13px; font-weight: 800; color: #4ADE80; background: #0D2E20; border: 1px solid #166534; padding: 4px 10px; border-radius: 6px;")
        elif var < 0:
            self.var_lbl.setText(f"Shortage −{fmt_inr(abs(var))}")
            self.var_lbl.setStyleSheet("font-size: 13px; font-weight: 800; color: #FCA5A5; background: #450A0A; border: 1px solid #991B1B; padding: 4px 10px; border-radius: 6px;")
        else:
            self.var_lbl.setText(f"Overage +{fmt_inr(var)}")
            self.var_lbl.setStyleSheet("font-size: 13px; font-weight: 800; color: #FCD34D; background: #3B2606; border: 1px solid #92400E; padding: 4px 10px; border-radius: 6px;")

    def get_denominations(self) -> dict:
        if self.mode == "OPEN":
            return {}
        d = {str(n): int(sp.value()) for n, sp in self.denom_inputs.items() if sp.value() > 0}
        if self.coins_in.value() > 0:
            d["coins"] = float(self.coins_in.value())
        return d


class FinanceModule(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._active_shift: dict | None = None
        self._all_shifts: list[dict] = []
        self._selected_shift: dict | None = None
        self._recon: dict | None = None
        self._categories: list[dict] = []
        self._staff: list[dict] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "Cash, Accounts & Payroll",
            "3-Tier Treasury (Drawer ↔ Safe ↔ Bank), shifts, expenses, payroll & monthly close",
        )
        self._user_role = str((load_config().get("user") or {}).get("role") or "").upper()
        self._is_finance_mgr = self._user_role in ("ADMIN", "CEO", "MANAGER", "ACCOUNTANT", "")
        self._is_admin = self._user_role in ("ADMIN", "CEO") or bool((load_config().get("user") or {}).get("is_superuser"))

        self.hdr_exp_btn = make_btn("Expense", "PrimaryBtn", self._add_expense, icon_name="plus")
        self.hdr_tx_btn = make_btn("Transfer", "", lambda: self._add_transfer("CASH_TO_BANK"), icon_name="refresh")
        self.hdr_pay_btn = make_btn("Payroll", "", self._add_payroll, icon_name="users")
        actions.addWidget(self.hdr_exp_btn)
        actions.addWidget(self.hdr_tx_btn)
        actions.addWidget(self.hdr_pay_btn)
        actions.addWidget(make_menu_btn("More ▾", [
            ("Print Active Statement", self._print_statement),
            ("Open Cash Drawer", self._drawer),
        ]))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        self._kpi_wrap = QWidget()
        kw_v = QVBoxLayout(self._kpi_wrap)
        kw_v.setContentsMargins(0, 0, 0, 0)
        kw_v.setSpacing(8)
        kr = QHBoxLayout()
        kr.setContentsMargins(0, 0, 0, 0)
        kr.setSpacing(10)
        c1, self.k_rev, _ = make_kpi_card("Monthly Revenue", "—", icon_name="cash", icon_bg="#EFF6FF", icon_fg="#172B4D")
        c2, self.k_prof, _ = make_kpi_card("Net Profit", "—", value_color="#15803D", icon_name="chart", icon_bg="#ECFDF5", icon_fg="#16A34A")
        c3, self.k_exp, _ = make_kpi_card("Store Expenses", "—", value_color="#DC2626", icon_name="receipt", icon_bg="#FEF2F2", icon_fg="#DC2626")
        c4, self.k_pay, _ = make_kpi_card("Payroll Paid", "—", icon_name="users", icon_bg="#F1F5F9", icon_fg="#334155")
        for c in (c1, c2, c3, c4):
            kr.addWidget(c, 1)
        kw_v.addLayout(kr)

        # Compact 3-Tier Treasury Bar (clean hairline divider strip instead of 3 extra squished cards)
        t_strip = QFrame()
        t_strip.setStyleSheet("QFrame { background: transparent; border: none; border-bottom: 1px solid #334155; }")
        ts_l = QHBoxLayout(t_strip)
        ts_l.setContentsMargins(4, 2, 4, 8)
        ts_l.setSpacing(20)
        lbl_tr = QLabel("3-Tier Treasury:")
        lbl_tr.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #64748B; border: none;")
        ts_l.addWidget(lbl_tr)
        self.k_drawer = QLabel("—")
        self.k_safe = QLabel("—")
        self.k_bank = QLabel("—")
        for cap, val_lbl, col in (
            ("Cash Drawer (1000):", self.k_drawer, "#4ADE80"),
            ("Store Safe (1005):", self.k_safe, "#FBBF24"),
            ("Bank / UPI (1010):", self.k_bank, "#60A5FA"),
        ):
            cl = QLabel(cap)
            cl.setStyleSheet("font-size: 12px; color: #94A3B8; border: none;")
            val_lbl.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {col}; border: none;")
            ts_l.addWidget(cl)
            ts_l.addWidget(val_lbl)
        ts_l.addStretch()
        kw_v.addWidget(t_strip)
        root.addWidget(self._kpi_wrap)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Operating Expenses (incl. Inbound Freight via Category dropdown)
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        l1.setContentsMargins(12, 12, 12, 12)
        l1.setSpacing(8)
        self._all_expenses: list[dict] = []
        self._all_freight: list[dict] = []
        self._vis_expenses: list[dict] = []

        ebar = QHBoxLayout()
        ebar.setSpacing(8)
        self.exp_search = QLineEdit()
        self.exp_search.setPlaceholderText("Search expense title, payee, bill #, or notes…")
        self.exp_search.textChanged.connect(self._render_expenses)
        self.exp_cat_flt = QComboBox()
        self.exp_cat_flt.addItem("All Categories", "")
        self.exp_cat_flt.currentIndexChanged.connect(self._render_expenses)
        self.exp_st_flt = QComboBox()
        self.exp_st_flt.addItem("All Status", "")
        self.exp_st_flt.addItem("Paid", "PAID")
        self.exp_st_flt.addItem("Pending / Due", "PENDING")
        self.exp_st_flt.addItem("Partially Paid", "PARTIAL")
        self.exp_st_flt.currentIndexChanged.connect(self._render_expenses)
        ebar.addWidget(self.exp_search, 1)
        ebar.addWidget(self.exp_cat_flt)
        ebar.addWidget(self.exp_st_flt)
        ebar.addWidget(make_btn("+ Category", "", self._add_expense_category))
        ebar.addWidget(make_btn("Edit", "", self._edit_expense))
        ebar.addWidget(make_btn("Delete", "DangerBtn", self._delete_expense))
        l1.addLayout(ebar)

        self.exp_tbl = make_table(
            ["Date", "Title", "Category", "Payee", "Mode", "Amount", "Paid", "Bill #", "Status", "Notes"],
            stretch_cols=[1, 9],
        )
        self.exp_tbl.doubleClicked.connect(lambda _: self._edit_expense())
        l1.addWidget(self.exp_tbl, 1)
        self.tabs.addTab(t1, "Operating Expenses")

        # Tab 2: POS Shifts & Register (incl. Safe Drop shortcut!)
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        l2.setContentsMargins(12, 12, 12, 12)
        l2.setSpacing(10)
        scard = QFrame()
        scard.setObjectName("SurfaceCard")
        scard_v = QVBoxLayout(scard)
        scard_v.setContentsMargins(16, 12, 16, 12)
        scard_v.setSpacing(10)
        sl = QHBoxLayout()
        self.shift_lbl = QLabel("Checking active shift…")
        self.shift_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        sl.addWidget(self.shift_lbl, 1)
        self.open_shift_btn = make_btn("Open Shift", "SuccessBtn", self._open_shift)
        self.cash_tx_btn = make_btn("Cash In / Out", "PrimaryBtn", self._shift_cash_tx)
        self.drop_btn = make_btn("Safe Drop", "", self._safe_drop_action)
        self.close_shift_btn = make_btn("Close Shift && Z-Report", "DangerBtn", self._close_shift)
        self.z_btn = make_btn("Print Report", "", self._print_z, icon_name="printer")
        sl.addWidget(self.open_shift_btn)
        sl.addWidget(self.cash_tx_btn)
        sl.addWidget(self.drop_btn)
        sl.addWidget(self.close_shift_btn)
        sl.addWidget(self.z_btn)
        scard_v.addLayout(sl)

        self.shift_metrics_bar = QFrame()
        ml = QHBoxLayout(self.shift_metrics_bar)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(12)
        self.sm_open = QLabel("Opening: —")
        self.sm_sales = QLabel("Cash Sales: —")
        self.sm_in = QLabel("Cash In (+): —")
        self.sm_out = QLabel("Cash Out (−): —")
        self.sm_exp = QLabel("Expected Drawer: —")
        t = get_tokens(load_config().get("theme") or "dark")
        is_dark = (load_config().get("theme") or "dark").lower() == "dark"
        for w, col in (
            (self.sm_open, t["text_sub"]),
            (self.sm_sales, "#4ADE80" if is_dark else "#15803D"),
            (self.sm_in, "#4ADE80" if is_dark else "#15803D"),
            (self.sm_out, "#F87171" if is_dark else "#DC2626"),
            (self.sm_exp, "#60A5FA" if is_dark else "#172B4D"),
        ):
            w.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {col};")
            ml.addWidget(w)
        ml.addStretch()
        self.shift_metrics_bar.setVisible(False)
        scard_v.addWidget(self.shift_metrics_bar)
        l2.addWidget(scard)

        self.shift_tbl = make_table(
            ["Shift #", "Counter", "Cashier", "Opened", "Closed", "Opening", "Cash Sales", "Expected", "Deposited", "Variance", "Status"],
            stretch_cols=[2],
        )
        self.shift_tbl.itemSelectionChanged.connect(self._on_shift_row_selected)
        l2.addWidget(self.shift_tbl, 2)

        self.shift_detail_hdr = QLabel("Drawer Transactions & Closing Breakdown (click any shift row above to inspect)")
        self.shift_detail_hdr.setStyleSheet("font-size: 12px; font-weight: 700; color: #64748B; margin-top: 2px;")
        l2.addWidget(self.shift_detail_hdr)
        self.shift_denom_lbl = QLabel("")
        self.shift_denom_lbl.setWordWrap(True)
        self.shift_denom_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8; padding: 2px 2px;")
        self.shift_denom_lbl.setVisible(False)
        l2.addWidget(self.shift_denom_lbl)
        self.shift_tx_tbl = make_table(["Time", "Type", "Purpose", "Payee", "Amount", "Reason"], stretch_cols=[5], row_height=30)
        l2.addWidget(self.shift_tx_tbl, 1)

        eod_hdr_row = QHBoxLayout()
        self.eod_lbl = QLabel("End-of-Day Counter Cash Audit (Today)")
        self.eod_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #E2E8F0; margin-top: 4px;")
        eod_hdr_row.addWidget(self.eod_lbl)
        eod_hdr_row.addStretch()
        self.eod_total_lbl = QLabel("")
        self.eod_total_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #4ADE80;")
        eod_hdr_row.addWidget(self.eod_total_lbl)
        eod_hdr_row.addWidget(make_btn("Print A4 Shift X/Z", "", self._print_shift_a4, icon_name="receipt"))
        l2.addLayout(eod_hdr_row)
        self.eod_tbl = make_table(
            ["Counter", "Cashier", "Status", "Bills", "Opening", "Cash Sales", "UPI / Card", "Refunds", "In / Out", "Expected", "Actual", "Variance"],
            stretch_cols=[1],
            row_height=28,
        )
        self.eod_tbl.setMinimumHeight(110)
        l2.addWidget(self.eod_tbl, 1)
        self.tabs.addTab(t2, "POS Shifts && Register")

        # Tab 3: Cash & Bank Transfers (Contra / Safe Drop / Drawings / Capital)
        t3 = QWidget()
        l3 = QVBoxLayout(t3)
        l3.setContentsMargins(12, 12, 12, 12)
        l3.setSpacing(8)
        t3_bar = QHBoxLayout()
        t3_bar.addWidget(make_btn("Safe Drop", "", lambda: self._add_transfer("SAFE_DROP")))
        t3_bar.addWidget(make_btn("Cash → Bank", "PrimaryBtn", lambda: self._add_transfer("CASH_TO_BANK")))
        t3_bar.addWidget(make_btn("Bank → Cash", "", lambda: self._add_transfer("BANK_TO_CASH")))
        t3_bar.addWidget(make_btn("Owner Drawing", "", lambda: self._add_transfer("OWNER_DRAWING")))
        t3_bar.addWidget(make_btn("Capital Added", "SuccessBtn", lambda: self._add_transfer("CAPITAL_ADDED")))
        t3_bar.addStretch()
        l3.addLayout(t3_bar)
        self.tx_tbl = make_table(["Date", "Type", "Account", "Payee", "Amount", "Ref #", "Notes"], stretch_cols=[1, 6])
        t3_bar.addWidget(make_table_search(self.tx_tbl, "Search transfers…"))
        l3.addWidget(self.tx_tbl, 1)
        self.tabs.addTab(t3, "Cash && Bank Transfers")

        # Tab 4: Staff Payroll & Advances
        t4 = QWidget()
        l4 = QVBoxLayout(t4)
        l4.setContentsMargins(12, 12, 12, 12)
        l4.setSpacing(8)
        self.pay_tbl = make_table(["Date", "Staff", "Type", "Month", "Gross", "Advance", "Net Paid", "Mode"], stretch_cols=[1])
        p4_bar = QHBoxLayout()
        p4_bar.addWidget(make_table_search(self.pay_tbl, "Search staff, month, or mode…"), 1)
        p4_bar.addStretch()
        l4.addLayout(p4_bar)
        l4.addWidget(self.pay_tbl, 1)
        self.tabs.addTab(t4, "Staff Payroll")

        # Tab 5: Monthly Cashbook & Reconciliation Audit Center
        t5_scroll = QScrollArea()
        t5_scroll.setWidgetResizable(True)
        t5_scroll.setFrameShape(QFrame.Shape.NoFrame)
        t5_body = QWidget()
        l5 = QVBoxLayout(t5_body)
        l5.setContentsMargins(12, 12, 12, 16)
        l5.setSpacing(10)
        t5_scroll.setWidget(t5_body)

        # Toolbar
        rtop = QHBoxLayout()
        rtop.setSpacing(8)
        rtop.addWidget(QLabel("Audit Month:"))
        self.recon_period_in = QLineEdit(date.today().strftime("%Y-%m"))
        self.recon_period_in.setFixedWidth(100)
        self.recon_period_in.setPlaceholderText("YYYY-MM")
        rtop.addWidget(self.recon_period_in)
        self.recon_badge = QLabel("Open & Reconciling")
        self.recon_badge.setStyleSheet("font-size: 11.5px; font-weight: 700; color: #D97706; background: rgba(217,119,6,0.14); padding: 4px 10px; border-radius: 9px;")
        rtop.addWidget(self.recon_badge)
        rtop.addStretch()
        self.edit_open_btn = make_btn("Edit Opening", "", self._edit_opening)
        rtop.addWidget(self.edit_open_btn)
        rtop.addWidget(make_btn("Download Excel", "", self._export_recon_excel))
        rtop.addWidget(make_btn("Recalculate", "PrimaryBtn", self._load_recon, icon_name="refresh"))
        self.lock_btn = make_btn("Lock Month-End Audit", "DarkBtn", self._lock_month, icon_name="shield")
        self.unlock_btn = make_btn("Unlock Month", "DangerBtn", self._unlock_month)
        self.unlock_btn.setVisible(False)
        rtop.addWidget(self.lock_btn)
        rtop.addWidget(self.unlock_btn)
        l5.addLayout(rtop)

        # 3 Executive KPIs
        rkr = QHBoxLayout()
        rkr.setSpacing(10)
        rc1, self.rk_cf, self.rk_cf_sub = make_kpi_card("This Month Cash Flow", "—", "Inflows • Outflows", icon_name="cash", icon_bg="#EFF6FF", icon_fg="#172B4D")
        rc2, self.rk_np, self.rk_np_sub = make_kpi_card("This Month Net Profit (P&L)", "—", "COGS & OpEx deducted", value_color="#15803D", icon_name="chart", icon_bg="#ECFDF5", icon_fg="#16A34A")
        rc3, self.rk_nw, self.rk_nw_sub = make_kpi_card("Business Net Worth (Assets)", "—", "Stock + Credit − Payables", icon_name="shield", icon_bg="#F1F5F9", icon_fg="#334155")
        for c in (rc1, rc2, rc3):
            rkr.addWidget(c, 1)
        l5.addLayout(rkr)

        def _kv_card(title: str, sub: str, rows_count: int):
            fr = QFrame(); fr.setObjectName("SurfaceCard")
            fl = QVBoxLayout(fr); fl.setContentsMargins(14, 12, 14, 12); fl.setSpacing(5)
            tl = QLabel(title); tl.setStyleSheet("font-size: 13px; font-weight: 700;")
            sl = QLabel(sub); sl.setStyleSheet("font-size: 10.5px; color: #64748B;")
            fl.addWidget(tl); fl.addWidget(sl)
            pairs = []
            for _ in range(rows_count):
                hr = QHBoxLayout()
                k = QLabel(""); k.setStyleSheet("font-size: 11.5px; color: #64748B;")
                v = QLabel("—"); v.setStyleSheet("font-size: 12px; font-weight: 700;")
                v.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                hr.addWidget(k, 1); hr.addWidget(v)
                fl.addLayout(hr)
                pairs.append((k, v))
            fl.addStretch()
            return fr, pairs

        # Row 1: Starting Balance | Inflows | Outflows
        row_flow = QHBoxLayout(); row_flow.setSpacing(10)
        f_start, self.rc_start = _kv_card("1. Starting Balance", "Carried forward from previous month", 3)
        f_in, self.rc_in = _kv_card("2. This Month Inflows (+)", "Sales, Credit Recovered & Capital", 6)
        f_out, self.rc_out = _kv_card("3. This Month Outflows (−)", "OpEx, Stock Purchases & Refunds", 9)
        row_flow.addWidget(f_start, 1); row_flow.addWidget(f_in, 1); row_flow.addWidget(f_out, 1)
        l5.addLayout(row_flow)

        # Row 2: Net Worth | Pay Later Audit | Shrinkage | Monthly P&L
        row_aud = QHBoxLayout(); row_aud.setSpacing(10)
        f_nw, self.rc_nw = _kv_card("Assets, Liabilities & Net Worth", "Cash + Bank + Stock + Credit − Payables", 6)
        f_pl, self.rc_pl = _kv_card("Customer Credit (Pay Later)", "Market credit & recovery flow", 4)
        f_sh, self.rc_sh = _kv_card("Inventory Shrinkage", "Damaged, expired & cycle count loss", 4)
        f_pnl, self.rc_pnl = _kv_card("Monthly P&L Statement", "Gross sales vs true bottom line", 6)
        for fr in (f_nw, f_pl, f_sh, f_pnl):
            row_aud.addWidget(fr, 1)
        l5.addLayout(row_aud)

        # Physical Closing Verification & Discrepancy Audit
        ver_card = QFrame(); ver_card.setObjectName("SurfaceCard")
        vl = QVBoxLayout(ver_card); vl.setContentsMargins(16, 14, 16, 14); vl.setSpacing(8)
        vt = QLabel("Physical Closing Verification & Discrepancy Audit")
        vt.setStyleSheet("font-size: 13.5px; font-weight: 700;")
        self.rc_check_lbl = QLabel("Checklist: click Recalculate to load live status.")
        self.rc_check_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8;")
        vl.addWidget(vt); vl.addWidget(self.rc_check_lbl)

        vg = QGridLayout(); vg.setHorizontalSpacing(16); vg.setVerticalSpacing(6)
        self.rc_exp_cash = QLabel("Expected Closing Cash: ₹0.00")
        self.rc_exp_bank = QLabel("Expected Closing Bank: ₹0.00")
        self.rc_exp_cash.setStyleSheet("font-size: 12px; font-weight: 700;")
        self.rc_exp_bank.setStyleSheet("font-size: 12px; font-weight: 700;")
        self.rc_act_cash = QDoubleSpinBox(); self.rc_act_cash.setRange(-99999999, 99999999); self.rc_act_cash.setDecimals(2); self.rc_act_cash.setPrefix("₹")
        self.rc_act_bank = QDoubleSpinBox(); self.rc_act_bank.setRange(-99999999, 99999999); self.rc_act_bank.setDecimals(2); self.rc_act_bank.setPrefix("₹")
        self.rc_var_cash = QLabel("Cash Variance: Pending Count")
        self.rc_var_bank = QLabel("Bank Variance: Pending Count")
        self.rc_act_cash.valueChanged.connect(self._update_recon_variances)
        self.rc_act_bank.valueChanged.connect(self._update_recon_variances)
        vg.addWidget(self.rc_exp_cash, 0, 0); vg.addWidget(self.rc_exp_bank, 0, 1)
        vg.addWidget(QLabel("Actual Physical Cash Counted (₹):"), 1, 0); vg.addWidget(QLabel("Actual Bank Statement Balance (₹):"), 1, 1)
        vg.addWidget(self.rc_act_cash, 2, 0); vg.addWidget(self.rc_act_bank, 2, 1)
        vg.addWidget(self.rc_var_cash, 3, 0); vg.addWidget(self.rc_var_bank, 3, 1)
        vl.addLayout(vg)

        notes_row = QHBoxLayout()
        notes_row.addWidget(QLabel("Accountant Audit Notes:"))
        self.rc_notes_in = QLineEdit()
        self.rc_notes_in.setPlaceholderText("Closing remarks / discrepancy explanation…")
        notes_row.addWidget(self.rc_notes_in, 1)
        self.rc_save_btn = make_btn("Save && Verify Counts", "SuccessBtn", self._save_recon_counts)
        notes_row.addWidget(self.rc_save_btn)
        vl.addLayout(notes_row)
        l5.addWidget(ver_card)
        self.tabs.addTab(t5_scroll, "Monthly Close")

        # Tab 6: Accounting & Books (Day Book & Passbook + COA + Journals + P&L + Balance Sheet)
        t_pb = QWidget()
        l_pb = QVBoxLayout(t_pb)
        l_pb.setContentsMargins(10, 10, 10, 10)
        l_pb.setSpacing(8)
        pb_bar = QHBoxLayout()
        pb_bar.addWidget(QLabel("Month:"))
        self.pb_period_in = QLineEdit(date.today().strftime("%Y-%m"))
        self.pb_period_in.setFixedWidth(96)
        pb_bar.addWidget(self.pb_period_in)
        self.pb_mode_cb = QComboBox()
        for code, lbl in (("ALL", "All 3 Tiers"), ("CASH", "Cash Drawer (1000)"), ("SAFE", "Store Safe (1005)"), ("BANK", "Bank / UPI (1010)")):
            self.pb_mode_cb.addItem(lbl, code)
        self.pb_mode_cb.currentIndexChanged.connect(self._load_passbook)
        pb_bar.addWidget(self.pb_mode_cb)
        pb_bar.addWidget(make_btn("Load Passbook", "PrimaryBtn", self._load_passbook, icon_name="refresh"))
        self.pb_sum_lbl = QLabel("Click 'Load Passbook' to view chronological 3-tier cashbook.")
        self.pb_sum_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #94A3B8; padding: 0 8px;")
        pb_bar.addWidget(self.pb_sum_lbl, 1)
        l_pb.addLayout(pb_bar)
        self.pb_tbl = make_table(
            ["Date", "Source", "Title", "Party", "Drawer ±", "Safe ±", "Bank ±", "Drawer Bal", "Safe Bal", "Bank Bal"],
            stretch_cols=[2],
            row_height=30,
        )
        pb_bar.addWidget(make_table_search(self.pb_tbl, "Filter passbook…"))
        l_pb.addWidget(self.pb_tbl, 1)

        t6 = QWidget()
        l6 = QVBoxLayout(t6)
        l6.setContentsMargins(12, 12, 12, 12)
        l6.setSpacing(8)
        ab = QHBoxLayout()
        ab.addWidget(make_btn("Sync Operations → Ledger", "PrimaryBtn", self._sync_ledger, icon_name="refresh"))
        ab.addWidget(make_btn("Manual Journal", "", self._new_journal, icon_name="plus"))
        ab.addWidget(make_btn("Reverse Selected JV", "DangerBtn", self._reverse_selected_journal))
        self.bal_badge = QLabel("Trial Balance: —")
        self.bal_badge.setStyleSheet("font-size: 12px; font-weight: 700; color: #4ADE80; padding: 0 8px;")
        ab.addWidget(self.bal_badge)
        ab.addStretch()
        l6.addLayout(ab)

        self.acc_subtabs = QTabWidget()
        self.acc_subtabs.addTab(t_pb, "Day Book && Passbook")
        self.tb_tbl = make_table(["Code", "Account Name", "Type", "Debit", "Credit", "Bal Dr", "Bal Cr"], stretch_cols=[1], row_height=32)
        self.tb_tbl.doubleClicked.connect(lambda _: self._open_account_ledger())
        self.acc_subtabs.addTab(self.tb_tbl, "Trial Balance && COA (Double-Click Ledger)")
        self.jv_tbl = make_table(["Voucher #", "Date", "Type", "Description", "Debit", "Credit", "Status"], stretch_cols=[3], row_height=32)
        self.acc_subtabs.addTab(self.jv_tbl, "Journal Entries")
        self.pl_tbl = make_table(["Section", "Code", "Account", "Amount"], stretch_cols=[2], row_height=32)
        self.acc_subtabs.addTab(self.pl_tbl, "Profit && Loss")
        self.bs_tbl = make_table(["Section", "Code", "Account", "Amount"], stretch_cols=[2], row_height=32)
        self.acc_subtabs.addTab(self.bs_tbl, "Balance Sheet")
        ab.addWidget(make_table_search([self.tb_tbl, self.jv_tbl, self.pl_tbl, self.bs_tbl], "Search accounts / vouchers…"))
        l6.addWidget(self.acc_subtabs, 1)
        self.tabs.addTab(t6, "Accounting && Books")

        self._coa_list: list[dict] = []
        self._journals_list: list[dict] = []

        # Strict RBAC scoping: Cashiers & Store Supervisors only access POS Shifts & Register
        if not self._is_finance_mgr:
            self.hdr_exp_btn.setVisible(False)
            self.hdr_tx_btn.setVisible(False)
            self.hdr_pay_btn.setVisible(False)
            self._kpi_wrap.setVisible(False)
            for idx in range(self.tabs.count()):
                if idx != 1:
                    self.tabs.setTabVisible(idx, False)
            self.tabs.setCurrentIndex(1)

    def on_show(self):
        sid = load_config().get("active_store_id")
        sp = {"store_id": sid} if sid else {}
        run_async(api.get, on_success=self._on_shifts, on_error=lambda _: None, path="/admin/pos-shifts/", params={"page_size": 50, **sp})
        run_async(api.get, on_success=self._on_cur_shift, on_error=lambda _: None, path="/admin/pos-shifts/current_shift/", params={"counter_name": load_config().get("terminal_name") or "Counter 1", **sp})
        run_async(api.get, on_success=self._on_daily_audit, on_error=lambda _: None, path="/admin/pos-shifts/daily_audit/", params=sp or None)
        if not self._is_finance_mgr:
            return
        run_async(api.get, on_success=self._on_summary, on_error=lambda _: None, path="/admin/dashboard/", params={"filter": "month", **sp})
        run_async(api.get, on_success=self._on_expenses, on_error=lambda _: None, path="/admin/expenses/", params={"page_size": 150, **sp})
        run_async(api.get, on_success=self._on_exp_cats, on_error=lambda _: None, path="/admin/expense-categories/")
        run_async(
            api.get,
            on_success=lambda d: setattr(self, "_staff", (d.get("staff") if isinstance(d, dict) else unwrap_list(d)) or []),
            on_error=lambda _: None,
            path="/admin/staff-payroll/staff_summary/",
            params=sp or None,
        )
        run_async(api.get, on_success=self._on_transfers, on_error=lambda _: None, path="/admin/cash-transfers/", params={"page_size": 100, **sp})
        run_async(api.get, on_success=self._on_payroll, on_error=lambda _: None, path="/admin/staff-payroll/", params={"page_size": 100, **sp})
        run_async(api.get, on_success=self._on_freight, on_error=lambda _: None, path="/admin/transport-expenses/", params={"page_size": 100, **sp})
        run_async(api.get, on_success=self._on_statements, on_error=lambda _: None, path="/accounting/statements/", params=sp or None)
        run_async(api.get, on_success=self._on_journals, on_error=lambda _: None, path="/accounting/journals/", params=sp or None)

    def _on_daily_audit(self, data):
        if not isinstance(data, dict) or not hasattr(self, "eod_tbl"):
            return
        dt = data.get("date") or "Today"
        rows = data.get("counters") or []
        tot = data.get("totals") or {}
        self.eod_lbl.setText(f"End-of-Day Counter Cash Audit ({dt})")
        v_tot = float(tot.get("variance") or 0)
        self.eod_total_lbl.setText(
            f"All Counters → Expected Drawer: {fmt_inr(tot.get('expected_closing_cash') or 0)}  ·  "
            f"Cash Sales: {fmt_inr(tot.get('cash_sales') or 0)}  ·  "
            f"UPI/Card: {fmt_inr(float(tot.get('upi_sales') or 0) + float(tot.get('card_sales') or 0))}  ·  "
            f"Variance: {v_tot:+.2f}"
        )
        self.eod_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            st = str(r.get("status") or "")
            var = r.get("variance")
            v_str = f"{float(var):+.2f}" if var is not None else "—"
            v_col = "#4ADE80" if (var is not None and abs(float(var)) < 0.01) else ("#F87171" if (var is not None and float(var) < 0) else ("#FBBF24" if var is not None else "#94A3B8"))
            digi = float(r.get("upi_sales") or 0) + float(r.get("card_sales") or 0)
            in_out = f"+{float(r.get('cash_in') or 0):g} / -{float(r.get('cash_out') or 0):g}"
            set_cell(self.eod_tbl, i, 0, str(r.get("counter_name") or "Counter 1"), bold=True)
            set_cell(self.eod_tbl, i, 1, str(r.get("cashier_name") or "—"))
            set_cell(self.eod_tbl, i, 2, st, color="#4ADE80" if st == "OPEN" else "#94A3B8", bold=True)
            set_cell(self.eod_tbl, i, 3, str(int(r.get("total_bills") or 0)), align_right=True)
            set_cell(self.eod_tbl, i, 4, fmt_inr(r.get("opening_float") or 0), align_right=True)
            set_cell(self.eod_tbl, i, 5, fmt_inr(r.get("cash_sales") or 0), align_right=True)
            set_cell(self.eod_tbl, i, 6, fmt_inr(digi), align_right=True)
            set_cell(self.eod_tbl, i, 7, fmt_inr(r.get("cash_refunds") or 0), align_right=True)
            set_cell(self.eod_tbl, i, 8, in_out, align_right=True)
            set_cell(self.eod_tbl, i, 9, fmt_inr(r.get("expected_closing_cash") or 0), align_right=True, bold=True)
            set_cell(self.eod_tbl, i, 10, fmt_inr(r["actual_closing_cash"]) if r.get("actual_closing_cash") is not None else "—", align_right=True)
            set_cell(self.eod_tbl, i, 11, v_str, align_right=True, bold=True, color=v_col)

    def _on_statements(self, data):
        if not isinstance(data, dict):
            return
        tb = data.get("trial_balance") or {}
        accs = tb.get("accounts") or []
        self._coa_list = accs
        by_code = {str(a.get("code") or ""): float(a.get("net_balance") or 0) for a in accs}
        self.k_drawer.setText(fmt_inr(by_code.get("1000", 0), 0))
        self.k_safe.setText(fmt_inr(by_code.get("1005", 0), 0))
        self.k_bank.setText(fmt_inr(by_code.get("1010", 0), 0))
        bal = bool(tb.get("is_balanced", True))
        self.bal_badge.setText(
            f"Trial Balance: Dr {fmt_inr(tb.get('total_debit') or 0)} = Cr {fmt_inr(tb.get('total_credit') or 0)}  "
            + ("✓ Balanced" if bal else "✗ Unbalanced")
        )
        self.bal_badge.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {'#15803D' if bal else '#DC2626'}; padding: 0 8px;")
        self.tb_tbl.setRowCount(len(accs))
        for i, a in enumerate(accs):
            set_cell(self.tb_tbl, i, 0, a.get("code") or "", bold=True)
            set_cell(self.tb_tbl, i, 1, a.get("name") or "", bold=True)
            set_cell(self.tb_tbl, i, 2, a.get("account_type") or "")
            set_cell(self.tb_tbl, i, 3, fmt_inr(a.get("total_debit") or 0), align_right=True)
            set_cell(self.tb_tbl, i, 4, fmt_inr(a.get("total_credit") or 0), align_right=True)
            set_cell(self.tb_tbl, i, 5, fmt_inr(a.get("balance_debit") or 0), align_right=True, bold=True)
            set_cell(self.tb_tbl, i, 6, fmt_inr(a.get("balance_credit") or 0), align_right=True, bold=True)

        pl = data.get("profit_loss") or {}
        pl_rows = [("REVENUE", r["code"], r["name"], fmt_inr(r["amount"])) for r in pl.get("revenue") or []]
        pl_rows.append(("TOTAL", "", "Total Revenue", fmt_inr(pl.get("total_revenue") or 0)))
        pl_rows += [("EXPENSE", r["code"], r["name"], fmt_inr(r["amount"])) for r in pl.get("expenses") or []]
        pl_rows.append(("TOTAL", "", "Total Expenses", fmt_inr(pl.get("total_expenses") or 0)))
        pl_rows.append(("RESULT", "", "NET PROFIT / (LOSS)", fmt_inr(pl.get("net_profit") or 0)))
        self.pl_tbl.setRowCount(len(pl_rows))
        for i, (s, c, n, v) in enumerate(pl_rows):
            set_cell(self.pl_tbl, i, 0, s, bold=(s in ("TOTAL", "RESULT")), color="#15803D" if s == "RESULT" else None)
            set_cell(self.pl_tbl, i, 1, c)
            set_cell(self.pl_tbl, i, 2, n, bold=(s in ("TOTAL", "RESULT")))
            set_cell(self.pl_tbl, i, 3, v, align_right=True, bold=True)

        bs = data.get("balance_sheet") or {}
        bs_rows = [("ASSET", r["code"], r["name"], fmt_inr(r["amount"])) for r in bs.get("assets") or []]
        bs_rows.append(("TOTAL", "", "TOTAL ASSETS", fmt_inr(bs.get("total_assets") or 0)))
        bs_rows += [("LIABILITY", r["code"], r["name"], fmt_inr(r["amount"])) for r in bs.get("liabilities") or []]
        bs_rows += [("EQUITY", r["code"], r["name"], fmt_inr(r["amount"])) for r in bs.get("equity") or []]
        bs_rows.append(("TOTAL", "", "TOTAL LIABILITIES & EQUITY", fmt_inr((bs.get("total_liabilities") or 0) + (bs.get("total_equity") or 0))))
        self.bs_tbl.setRowCount(len(bs_rows))
        for i, (s, c, n, v) in enumerate(bs_rows):
            set_cell(self.bs_tbl, i, 0, s, bold=(s == "TOTAL"), color="#15803D" if s == "ASSET" else ("#DC2626" if s == "LIABILITY" else None))
            set_cell(self.bs_tbl, i, 1, c)
            set_cell(self.bs_tbl, i, 2, n, bold=(s == "TOTAL"))
            set_cell(self.bs_tbl, i, 3, v, align_right=True, bold=True)

    def _on_journals(self, data):
        rows = (data or {}).get("journals") if isinstance(data, dict) else []
        self._journals_list = rows
        self.jv_tbl.setRowCount(len(rows))
        for i, j in enumerate(rows):
            set_cell(self.jv_tbl, i, 0, j.get("entry_number") or "", bold=True)
            set_cell(self.jv_tbl, i, 1, j.get("entry_date") or "")
            set_cell(self.jv_tbl, i, 2, j.get("reference_type") or "MANUAL")
            set_cell(self.jv_tbl, i, 3, j.get("description") or "")
            set_cell(self.jv_tbl, i, 4, fmt_inr(j.get("total_debit") or 0), align_right=True, bold=True)
            set_cell(self.jv_tbl, i, 5, fmt_inr(j.get("total_credit") or 0), align_right=True, bold=True)
            set_cell(self.jv_tbl, i, 6, "REVERSED" if j.get("is_reversed") else "POSTED", color="#D97706" if j.get("is_reversed") else "#15803D", bold=True)

    def _open_account_ledger(self):
        r = self.tb_tbl.currentRow()
        if 0 <= r < len(self._coa_list):
            acc = self._coa_list[r]
            AccountLedgerDialog(self, str(acc.get("code") or ""), str(acc.get("name") or "")).exec()

    def _reverse_selected_journal(self):
        r = self.jv_tbl.currentRow()
        if r < 0 or r >= len(self._journals_list):
            show_info(self, "Select Journal", "Select a journal entry row in the 'Journal Entries' sub-tab to reverse.")
            return
        jv = self._journals_list[r]
        if jv.get("is_reversed"):
            show_info(self, "Already Reversed", f"Voucher {jv.get('entry_number')} is already reversed.")
            return
        if not confirm(self, "Reverse Journal Entry", f"Post a contra reversal for {jv.get('entry_number')} ({jv.get('description')})?"):
            return
        run_async(
            api.post,
            on_success=lambda res: (
                show_info(self, "Reversed", f"Reversal voucher {(res or {}).get('entry_number', '')} posted."),
                self.on_show(),
            ),
            on_error=lambda m: show_error(self, "Reversal Failed", m),
            path=f"/accounting/journals/{jv['id']}/reverse/",
            json_body={},
        )

    def _load_passbook(self):
        ym = self.pb_period_in.text().strip() or date.today().strftime("%Y-%m")
        sid = load_config().get("active_store_id")
        mode = self.pb_mode_cb.currentData() or "ALL"

        def _after_recon(recon_data):
            rid = (recon_data or {}).get("id")
            if not rid:
                return
            run_async(
                api.get,
                on_success=self._on_passbook_data,
                on_error=lambda m: show_error(self, "Passbook Error", m),
                path=f"/admin/monthly-reconciliations/{rid}/passbook/",
                params={"mode": mode},
            )

        run_async(
            api.post,
            on_success=_after_recon,
            on_error=lambda m: show_error(self, "Passbook Error", m),
            path="/admin/monthly-reconciliations/get_or_create_period/",
            json_body={"period": ym, "store_id": sid, "channel": "POS"},
        )

    def _on_passbook_data(self, data):
        if not isinstance(data, dict):
            return
        self.pb_sum_lbl.setText(
            f"Closing → Drawer: {fmt_inr(data.get('closing_cash') or 0)}  ·  "
            f"Safe: {fmt_inr(data.get('closing_safe') or 0)}  ·  "
            f"Bank: {fmt_inr(data.get('closing_bank') or 0)}  ({data.get('total_entries') or 0} rows)"
        )
        entries = data.get("entries") or []
        self.pb_tbl.setRowCount(len(entries))
        for i, e in enumerate(entries):
            dc = float(e.get("cash_in") or 0) - float(e.get("cash_out") or 0)
            ds = float(e.get("safe_in") or 0) - float(e.get("safe_out") or 0)
            db = float(e.get("bank_in") or 0) - float(e.get("bank_out") or 0)
            set_cell(self.pb_tbl, i, 0, str(e.get("date") or ""))
            set_cell(self.pb_tbl, i, 1, str(e.get("source") or ""), bold=True)
            set_cell(self.pb_tbl, i, 2, str(e.get("title") or ""))
            set_cell(self.pb_tbl, i, 3, str(e.get("party") or "—"))
            set_cell(self.pb_tbl, i, 4, f"{dc:+.2f}" if dc else "—", align_right=True, color="#4ADE80" if dc > 0 else ("#F87171" if dc < 0 else None))
            set_cell(self.pb_tbl, i, 5, f"{ds:+.2f}" if ds else "—", align_right=True, color="#4ADE80" if ds > 0 else ("#F87171" if ds < 0 else None))
            set_cell(self.pb_tbl, i, 6, f"{db:+.2f}" if db else "—", align_right=True, color="#4ADE80" if db > 0 else ("#F87171" if db < 0 else None))
            set_cell(self.pb_tbl, i, 7, fmt_inr(e.get("running_cash") or 0), align_right=True, bold=True)
            set_cell(self.pb_tbl, i, 8, fmt_inr(e.get("running_safe") or 0), align_right=True, bold=True)
            set_cell(self.pb_tbl, i, 9, fmt_inr(e.get("running_bank") or 0), align_right=True, bold=True)

    def _sync_ledger(self):
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=lambda r: (
                show_info(self, "Ledger Synced", f"Posted to Double-Entry Books:\n{(r or {}).get('posted')}"),
                self.on_show(),
            ),
            on_error=lambda m: show_error(self, "Sync Failed", m),
            path="/accounting/sync-from-operations/",
            json_body={"store_id": sid},
        )

    def _new_journal(self):
        if not self._coa_list:
            show_info(self, "Sync First", "Click 'Sync Operations → Ledger' to load Chart of Accounts first.")
            return
        dlg = FreeDialog(self)
        dlg.setWindowTitle("New Manual Journal Entry (Dr = Cr)")
        dlg.setFixedWidth(480)
        fl = QFormLayout(dlg)
        fl.setContentsMargins(20, 18, 20, 18)
        desc_in = QLineEdit()
        desc_in.setPlaceholderText("e.g. Owner capital contribution")
        dr_cb = QComboBox(); cr_cb = QComboBox()
        for a in self._coa_list:
            label = f"{a['code']} · {a['name']}"
            dr_cb.addItem(label, a["code"])
            cr_cb.addItem(label, a["code"])
        amt_in = QDoubleSpinBox(); amt_in.setRange(0.01, 99999999); amt_in.setDecimals(2); amt_in.setPrefix("₹")
        fl.addRow("Description *:", desc_in)
        fl.addRow("Debit Account (Dr):", dr_cb)
        fl.addRow("Credit Account (Cr):", cr_cb)
        fl.addRow("Amount ₹ *:", amt_in)
        br = QHBoxLayout()
        br.addStretch()
        br.addWidget(make_btn("Cancel", "", dlg.reject))
        br.addWidget(make_btn("Post Journal", "PrimaryBtn", dlg.accept))
        fl.addRow(br)
        if dlg.exec():
            desc = desc_in.text().strip()
            amt = float(amt_in.value())
            if not desc:
                show_error(self, "Validation", "Description is required.")
                return
            run_async(
                api.post,
                on_success=lambda r: (show_info(self, "Posted", f"Voucher {(r or {}).get('entry_number')} posted."), self.on_show()),
                on_error=lambda m: show_error(self, "Journal Error", m),
                path="/accounting/journals/",
                json_body={
                    "store_id": load_config().get("active_store_id"),
                    "description": desc,
                    "lines": [
                        {"account_code": dr_cb.currentData(), "debit": amt, "credit": 0, "narration": desc},
                        {"account_code": cr_cb.currentData(), "debit": 0, "credit": amt, "narration": desc},
                    ],
                },
            )

    def _on_summary(self, d):
        if isinstance(d, dict):
            rev = float(d.get("realized_revenue") or 0) + float(d.get("pay_later_sales") or 0)
            self.k_rev.setText(fmt_inr(rev, 0))
            self.k_prof.setText(fmt_inr(d.get("real_net_profit") or d.get("gross_profit") or 0, 0))

    def _on_exp_cats(self, d):
        self._categories = unwrap_list(d)
        cur = self.exp_cat_flt.currentData() or ""
        self.exp_cat_flt.blockSignals(True)
        self.exp_cat_flt.clear()
        self.exp_cat_flt.addItem("All Categories", "")
        for c in self._categories:
            self.exp_cat_flt.addItem(str(c.get("name") or f"Cat #{c.get('id')}"), c.get("id"))
        self.exp_cat_flt.addItem("Inbound Freight / Transport", "__FREIGHT__")
        if cur:
            idx = self.exp_cat_flt.findData(cur)
            if idx >= 0:
                self.exp_cat_flt.setCurrentIndex(idx)
        self.exp_cat_flt.blockSignals(False)

    def _on_expenses(self, data):
        self._all_expenses = unwrap_list(data)
        self._update_total_expenses_kpi()
        self._render_expenses()

    def _on_freight(self, data):
        raw = unwrap_list(data)
        self._all_freight = [
            {
                "id": r.get("id"),
                "_is_freight": True,
                "expense_date": str(r.get("trip_date") or r.get("created_at") or "")[:10],
                "title": r.get("route_description") or r.get("description") or "Inbound Freight",
                "category": "__FREIGHT__",
                "category_name": "Inbound Freight",
                "payee_name": r.get("vehicle_type") or r.get("carrier_name") or "Tempo / Carrier",
                "payment_mode_display": str(r.get("payment_mode") or "CASH").upper(),
                "amount": float(r.get("amount") or 0),
                "paid_amount": float(r.get("amount") or 0),
                "bill_number": "FREIGHT",
                "payment_status": "PAID",
                "notes": r.get("notes") or "",
            }
            for r in raw
        ]
        self._update_total_expenses_kpi()
        self._render_expenses()

    def _update_total_expenses_kpi(self):
        tot = sum(float(r.get("amount") or 0) for r in self._all_expenses) + sum(
            float(r.get("amount") or 0) for r in self._all_freight
        )
        self.k_exp.setText(fmt_inr(tot, 0))

    def _render_expenses(self):
        q = self.exp_search.text().strip().lower()
        cf = self.exp_cat_flt.currentData()
        sf = self.exp_st_flt.currentData() or ""
        combined = sorted(
            list(self._all_expenses) + list(self._all_freight),
            key=lambda x: str(x.get("expense_date") or x.get("created_at") or ""),
            reverse=True,
        )
        rows = []
        for r in combined:
            if cf and r.get("category") != cf:
                continue
            if sf and str(r.get("payment_status") or "").upper() != sf:
                continue
            if q and not (
                q in str(r.get("title") or "").lower()
                or q in str(r.get("payee_name") or "").lower()
                or q in str(r.get("category_name") or "").lower()
                or q in str(r.get("bill_number") or "").lower()
                or q in str(r.get("notes") or "").lower()
            ):
                continue
            rows.append(r)
        self._vis_expenses = rows
        self.exp_tbl.setRowCount(len(rows))
        for i, r in enumerate(rows):
            st = str(r.get("payment_status") or "PAID").upper()
            st_col = "#15803D" if st == "PAID" else ("#DC2626" if st == "PENDING" else "#D97706")
            set_cell(self.exp_tbl, i, 0, str(r.get("expense_date") or r.get("created_at") or "")[:10])
            set_cell(self.exp_tbl, i, 1, r.get("title") or "Expense", bold=True)
            set_cell(self.exp_tbl, i, 2, r.get("category_name") or "—")
            set_cell(self.exp_tbl, i, 3, r.get("payee_name") or "—")
            set_cell(self.exp_tbl, i, 4, r.get("payment_mode_display") or r.get("payment_mode") or "—")
            set_cell(self.exp_tbl, i, 5, fmt_inr(r.get("amount") or 0), align_right=True, bold=True, color="#DC2626")
            set_cell(self.exp_tbl, i, 6, fmt_inr(r.get("paid_amount") or 0), align_right=True)
            set_cell(self.exp_tbl, i, 7, r.get("bill_number") or "—")
            set_cell(self.exp_tbl, i, 8, st, bold=True, color=st_col)
            set_cell(self.exp_tbl, i, 9, r.get("notes") or "")

    def _add_expense_category(self):
        name, ok = prompt_text(self, "Add Expense Category", "Category name (e.g. Store Rent, Utilities, Logistics):")
        if not ok or not name.strip():
            return
        clean = name.strip()
        code = re.sub(r"[^A-Z0-9]+", "_", clean.upper()).strip("_")[:40] or "CUSTOM_EXP"
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Added", f"Category '{clean}' added."), self.on_show()),
            on_error=lambda m: show_error(self, "Failed", m),
            path="/admin/expense-categories/",
            json_body={"name": clean, "code": code},
        )

    def _edit_expense(self):
        r = self.exp_tbl.currentRow()
        if r < 0 or r >= len(self._vis_expenses):
            show_info(self, "Select Expense", "Select an expense row to edit.")
            return
        exp = self._vis_expenses[r]
        if exp.get("_is_freight"):
            show_info(self, "Inbound Freight Entry", "To modify an Inbound Freight entry, delete it and log a new entry under Category → Inbound Freight / Transport.")
            return
        if ExpenseDialog(self, self._categories, expense=exp).exec():
            self.on_show()

    def _delete_expense(self):
        r = self.exp_tbl.currentRow()
        if r < 0 or r >= len(self._vis_expenses):
            show_info(self, "Select Expense", "Select an expense row to delete.")
            return
        exp = self._vis_expenses[r]
        if not confirm(self, "Delete Expense", f"Delete '{exp.get('title')}' ({fmt_inr(exp.get('amount') or 0)})?"):
            return
        del_path = f"/admin/transport-expenses/{exp['id']}/" if exp.get("_is_freight") else f"/admin/expenses/{exp['id']}/"
        run_async(
            api.delete,
            on_success=lambda _: (show_info(self, "Deleted", "Expense removed."), self.on_show()),
            on_error=lambda m: show_error(self, "Delete Failed", m),
            path=del_path,
        )

    def _on_transfers(self, data):
        rows = unwrap_list(data)
        self.tx_tbl.setUpdatesEnabled(False)
        try:
            self.tx_tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                set_cell(self.tx_tbl, i, 0, str(r.get("transfer_date") or r.get("created_at") or "")[:10])
                set_cell(self.tx_tbl, i, 1, r.get("transfer_type_display") or r.get("transfer_type") or "—", bold=True)
                set_cell(self.tx_tbl, i, 2, r.get("account_mode_display") or r.get("account_mode") or "—")
                set_cell(self.tx_tbl, i, 3, r.get("payee_name") or "—")
                set_cell(self.tx_tbl, i, 4, fmt_inr(r.get("amount") or 0), align_right=True, bold=True)
                set_cell(self.tx_tbl, i, 5, r.get("reference_number") or "—")
                set_cell(self.tx_tbl, i, 6, r.get("notes") or "")
        finally:
            self.tx_tbl.setUpdatesEnabled(True)

    def _on_payroll(self, data):
        rows = unwrap_list(data)
        self.k_pay.setText(fmt_inr(sum(float(r.get("paid_amount") or 0) for r in rows), 0))
        self.pay_tbl.setUpdatesEnabled(False)
        try:
            self.pay_tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                set_cell(self.pay_tbl, i, 0, str(r.get("entry_date") or r.get("created_at") or "")[:10])
                set_cell(self.pay_tbl, i, 1, r.get("staff_name") or "—", bold=True)
                set_cell(self.pay_tbl, i, 2, r.get("entry_type_display") or r.get("entry_type") or "—")
                set_cell(self.pay_tbl, i, 3, r.get("billing_period") or "—")
                set_cell(self.pay_tbl, i, 4, fmt_inr(r.get("gross_salary") or 0), align_right=True)
                set_cell(self.pay_tbl, i, 5, fmt_inr(r.get("advance_deducted") or 0), align_right=True)
                set_cell(self.pay_tbl, i, 6, fmt_inr(r.get("paid_amount") or 0), align_right=True, bold=True)
                set_cell(self.pay_tbl, i, 7, r.get("payment_mode_display") or r.get("payment_mode") or "—")
        finally:
            self.pay_tbl.setUpdatesEnabled(True)

    def _render_shift_detail(self, sh: dict | None):
        self._selected_shift = sh
        if not sh:
            self.shift_detail_hdr.setText("Drawer Transactions & Closing Breakdown (click any shift row above to inspect)")
            self.shift_denom_lbl.setVisible(False)
            self.shift_tx_tbl.setRowCount(0)
            return
        ctr = sh.get("counter_name") or "Counter 1"
        who = sh.get("cashier_name") or "Cashier"
        self.shift_detail_hdr.setText(f"Shift #{sh.get('id')} · {ctr} · {who} — Drawer Transactions & Closing Details")
        parts = []
        denoms = sh.get("closing_denominations") or {}
        if isinstance(denoms, dict) and denoms:
            d_items = [f"₹{k}×{v}" if k != "coins" else f"Coins ₹{v}" for k, v in denoms.items()]
            parts.append("Closing Notes Count: " + ", ".join(d_items))
        if sh.get("opening_notes"):
            parts.append(f"Opening Note: {sh['opening_notes']}")
        if sh.get("closing_notes"):
            parts.append(f"Closing Note: {sh['closing_notes']}")
        if parts:
            self.shift_denom_lbl.setText("   |   ".join(parts))
            self.shift_denom_lbl.setVisible(True)
        else:
            self.shift_denom_lbl.setVisible(False)
        txs = sh.get("transactions") or []
        self.shift_tx_tbl.setRowCount(len(txs))
        for i, tx in enumerate(txs):
            tt = str(tx.get("transaction_type") or "")
            set_cell(self.shift_tx_tbl, i, 0, _fmt_local_dt(tx.get("timestamp") or tx.get("created_at")))
            set_cell(self.shift_tx_tbl, i, 1, tt.replace("_", " "), bold=True, color="#15803D" if tt == "CASH_IN" else "#DC2626")
            set_cell(self.shift_tx_tbl, i, 2, str(tx.get("purpose_category") or "—").replace("_", " ").title())
            set_cell(self.shift_tx_tbl, i, 3, tx.get("payee_name") or "—")
            set_cell(self.shift_tx_tbl, i, 4, fmt_inr(tx.get("amount") or 0), align_right=True, bold=True)
            set_cell(self.shift_tx_tbl, i, 5, tx.get("reason") or "")

    def _on_shift_row_selected(self):
        r = self.shift_tbl.currentRow()
        if 0 <= r < len(self._all_shifts):
            self._render_shift_detail(self._all_shifts[r])

    def _on_cur_shift(self, d):
        sh = d.get("shift") if isinstance(d, dict) and "shift" in d else (d if isinstance(d, dict) and d.get("id") else None)
        self._active_shift = sh if (sh and sh.get("status") != "CLOSED") else None
        open_cnt = sum(1 for s in self._all_shifts if s.get("status") == "OPEN")
        if self._active_shift:
            m = self._active_shift.get("live_metrics") or {}
            cashier = self._active_shift.get("cashier_name") or "Cashier"
            ctr = self._active_shift.get("counter_name") or "Counter 1"
            opened = _fmt_local_dt(self._active_shift.get("opening_time"))
            extra = f"  ·  {open_cnt} Open Drawers" if open_cnt > 1 else ""
            self.shift_lbl.setText(f"Active Shift #{self._active_shift.get('id')} ({ctr})  ·  {cashier}  ·  Opened {opened}{extra}")
            self.sm_open.setText(f"Opening: {fmt_inr(m.get('opening_float', self._active_shift.get('opening_float', 0)))}")
            self.sm_sales.setText(f"Cash Sales: {fmt_inr(m.get('cash_sales', 0))} ({int(m.get('cash_orders_count') or 0)} bills)")
            self.sm_in.setText(f"Cash In (+): {fmt_inr(m.get('cash_in', 0))}")
            self.sm_out.setText(f"Cash Out (−): {fmt_inr(m.get('cash_out', 0))}")
            self.sm_exp.setText(f"Expected Drawer: {fmt_inr(m.get('expected_closing_cash', 0))}")
            self.shift_metrics_bar.setVisible(True)
            self.open_shift_btn.setEnabled(False)
            self.cash_tx_btn.setEnabled(True)
            self.close_shift_btn.setEnabled(True)
            self.z_btn.setText("Print X-Report")
            if not self._selected_shift:
                self._render_shift_detail(self._active_shift)
        else:
            extra = f" ({open_cnt} other cashier drawer(s) currently OPEN)" if open_cnt > 0 else ""
            self.shift_lbl.setText(f"No open shift for your login.{extra}")
            self.shift_metrics_bar.setVisible(False)
            self.open_shift_btn.setEnabled(True)
            self.cash_tx_btn.setEnabled(False)
            self.close_shift_btn.setEnabled(False)
            self.z_btn.setText("Print Z-Report")

    def _on_shifts(self, data):
        rows = unwrap_list(data)
        self._all_shifts = rows
        self.shift_tbl.setRowCount(len(rows))
        for i, s in enumerate(rows):
            st = str(s.get("status") or "—")
            m = s.get("live_metrics") or {}
            exp = s.get("expected_closing_cash")
            if exp is None or st == "OPEN":
                exp = m.get("expected_closing_cash", exp or 0)
            act = s.get("actual_closing_cash")
            var = m.get("variance")
            if var is None and act is not None and exp is not None:
                var = float(act) - float(exp)
            set_cell(self.shift_tbl, i, 0, f"#{s.get('id')}", bold=True)
            set_cell(self.shift_tbl, i, 1, s.get("counter_name") or "Counter 1", bold=True)
            set_cell(self.shift_tbl, i, 2, s.get("cashier_name") or "—")
            set_cell(self.shift_tbl, i, 3, _fmt_local_dt(s.get("opening_time")))
            set_cell(self.shift_tbl, i, 4, _fmt_local_dt(s.get("closing_time")) if s.get("closing_time") else "—")
            set_cell(self.shift_tbl, i, 5, fmt_inr(s.get("opening_float") or 0), align_right=True)
            set_cell(self.shift_tbl, i, 6, fmt_inr(m.get("cash_sales") or 0), align_right=True)
            set_cell(self.shift_tbl, i, 7, fmt_inr(exp or 0), align_right=True)
            set_cell(self.shift_tbl, i, 8, fmt_inr(act) if act is not None else "—", align_right=True)
            if var is None:
                set_cell(self.shift_tbl, i, 9, "—", align_right=True)
            else:
                vf = float(var)
                vcol = "#15803D" if abs(vf) < 0.01 else ("#DC2626" if vf < 0 else "#B45309")
                set_cell(self.shift_tbl, i, 9, f"{vf:+.2f}", align_right=True, bold=True, color=vcol)
            set_cell(self.shift_tbl, i, 10, st, bold=True, color="#15803D" if st == "OPEN" else "#64748B")
        # Refresh open drawer count label if active shift already rendered
        if self._active_shift:
            self._on_cur_shift({"has_active_shift": True, "shift": self._active_shift})
        elif rows and not self._selected_shift:
            self._render_shift_detail(rows[0])

    def _open_shift(self):
        cfg = load_config()
        sid = cfg.get("active_store_id")
        ctr_default = str(cfg.get("terminal_name") or "Counter 1")
        sp = {"store_id": sid, "counter_name": ctr_default} if sid else None

        def _show_open(prev):
            has_prev = bool(isinstance(prev, dict) and prev.get("has_previous"))
            suggested = float((prev or {}).get("suggested_float") or 0) if isinstance(prev, dict) else 0.0
            dlg = ShiftCashDialog(self, "OPEN", suggested_float=suggested, has_previous=has_prev)
            if dlg.exec():
                ctr = dlg.counter_in.text().strip() or "Counter 1"
                save_config({"terminal_name": ctr})
                run_async(
                    api.post,
                    on_success=lambda _: (show_info(self, "Shift Opened", f"Cash register shift started on {ctr}."), self.on_show()),
                    on_error=lambda m: show_error(self, "Open Shift Failed", m),
                    path="/admin/pos-shifts/open_shift/",
                    json_body={
                        "store_id": sid,
                        "counter_name": ctr,
                        "opening_float": float(dlg.cash_in.value()),
                        "notes": dlg.notes_in.text().strip(),
                    },
                )

        run_async(
            api.get,
            on_success=_show_open,
            on_error=lambda _: _show_open({}),
            path="/admin/pos-shifts/last_closing_float/",
            params=sp,
        )

    def _shift_cash_tx(self):
        if not self._active_shift:
            show_info(self, "No Active Shift", "Open a cash register shift first.")
            return
        if ShiftCashTxDialog(self, self._active_shift).exec():
            self.on_show()

    def _safe_drop_action(self):
        # Cashiers/Supervisors record Safe Drop through their active shift drawer; Finance Managers can also use Transfers directly
        if self._active_shift and not self._is_finance_mgr:
            if ShiftCashTxDialog(self, self._active_shift, default_type="CASH_OUT", default_purpose="SAFE_DROP_LOCKER").exec():
                self.on_show()
        elif not self._is_finance_mgr:
            show_info(self, "No Active Shift", "Open a cash register shift first to record a Safe Drop.")
        else:
            self._add_transfer("SAFE_DROP")

    def _close_shift(self):
        if not self._active_shift:
            return
        dlg = ShiftCashDialog(self, "CLOSE", shift=self._active_shift)
        if dlg.exec():
            run_async(
                api.post,
                on_success=lambda res: (
                    self._after_close_shift(res),
                ),
                on_error=lambda m: show_error(self, "Close Shift Failed", m),
                path=f"/admin/pos-shifts/{self._active_shift['id']}/close_shift/",
                json_body={
                    "actual_closing_cash": float(dlg.cash_in.value()),
                    "denominations": dlg.get_denominations(),
                    "notes": dlg.notes_in.text().strip(),
                },
            )

    def _after_close_shift(self, res):
        sh = res if isinstance(res, dict) else (self._active_shift or {})
        m = sh.get("live_metrics") or {}
        exp = float(sh.get("expected_closing_cash") or m.get("expected_closing_cash") or 0)
        act = float(sh.get("actual_closing_cash") or 0)
        var = act - exp
        status_txt = "Exact Match" if abs(var) < 0.01 else (f"Shortage {fmt_inr(abs(var))}" if var < 0 else f"Overage {fmt_inr(var)}")
        show_info(
            self,
            "Shift Closed",
            f"Expected: {fmt_inr(exp)}\nCounted:  {fmt_inr(act)}\nVariance: {status_txt}",
        )
        run_async(print_shift_report_direct, on_success=lambda _: None, on_error=lambda _: None, shift_data=sh, report_type="Z-REPORT")
        self.on_show()

    def _print_z(self):
        sh = self._selected_shift or self._active_shift or {}
        if not sh or not sh.get("id"):
            show_info(self, "No Shift Selected", "Open a shift or click any shift row in the table above to print its X/Z report.")
            return
        rtype = "X-REPORT" if sh.get("status") == "OPEN" else "Z-REPORT"
        run_async(
            print_shift_report_direct,
            on_success=lambda res: show_info(self, rtype, res[1]) if res[0] else show_error(self, rtype, res[1]),
            on_error=lambda m: show_error(self, rtype, m),
            shift_data=sh,
            report_type=rtype,
        )

    def _load_recon(self):
        ym = self.recon_period_in.text().strip() or date.today().strftime("%Y-%m")
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=self._on_recon,
            on_error=lambda m: show_error(self, "Reconciliation Error", m),
            path="/admin/monthly-reconciliations/get_or_create_period/",
            json_body={"period": ym, "store_id": sid, "channel": "POS"},
        )

    def _fill_kv(self, pairs, items, dark: bool):
        green = "#4ADE80" if dark else "#15803D"
        red = "#F87171" if dark else "#DC2626"
        for (kl, vl), (k, v, tone) in zip(pairs, items):
            kl.setText(k)
            vl.setText(v)
            col = green if tone == "pos" else (red if tone == "neg" else None)
            vl.setStyleSheet("font-size: 12px; font-weight: 700;" + (f" color: {col};" if col else ""))

    def _on_recon(self, d):
        self._recon = d if isinstance(d, dict) else None
        if not self._recon:
            return
        r = self._recon
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        locked = str(r.get("status") or "").upper() == "RECONCILED_LOCKED"
        self.recon_badge.setText("Locked Audit" if locked else str(r.get("status_display") or "Open & Reconciling"))
        self.recon_badge.setStyleSheet(
            f"font-size: 11.5px; font-weight: 700; color: {'#4ADE80' if locked else '#D97706'}; "
            f"background: {'rgba(22,163,74,0.16)' if locked else 'rgba(217,119,6,0.14)'}; padding: 4px 10px; border-radius: 9px;"
        )
        self.lock_btn.setEnabled(not locked)
        self.unlock_btn.setVisible(locked and self._is_admin)
        self.edit_open_btn.setEnabled(not locked)
        self.rc_save_btn.setEnabled(not locked)
        self.rc_act_cash.setEnabled(not locked)
        self.rc_act_bank.setEnabled(not locked)
        self.rc_notes_in.setEnabled(not locked)

        inflows = float(r.get("total_inflows") or 0)
        outflows = float(r.get("total_outflows") or 0)
        cf = inflows - outflows
        np_val = float(r.get("net_profit_after_all_opex") or 0)
        nw = float(r.get("net_business_worth") or 0)
        self.rk_cf.setText(f"{'+' if cf >= 0 else ''}{fmt_inr(cf)}")
        self.rk_cf_sub.setText(f"In {fmt_inr(inflows)} • Out {fmt_inr(outflows)}")
        self.rk_np.setText(f"{'+' if np_val >= 0 else ''}{fmt_inr(np_val)}")
        self.rk_np_sub.setText(f"Sales {fmt_inr(r.get('gross_sales_revenue') or 0)} • COGS & OpEx deducted")
        self.rk_nw.setText(fmt_inr(nw))
        self.rk_nw_sub.setText(f"Stock {fmt_inr(r.get('closing_stock_asset_value') or 0)} • Credit {fmt_inr(r.get('closing_pay_later_outstanding') or 0)}")

        self._fill_kv(self.rc_start, [
            ("Cash Drawer (In Hand)", fmt_inr(r.get("opening_cash_drawer") or 0), None),
            ("Bank Current Account", fmt_inr(r.get("opening_bank_balance") or 0), None),
            ("Total Starting Capital", fmt_inr(r.get("opening_total_balance") or 0), "pos"),
        ], dark)
        self._fill_kv(self.rc_in, [
            ("Cash Sales (POS)", f"+{fmt_inr(r.get('inflow_orders_cash') or 0)}", "pos"),
            ("UPI / Card Online", f"+{fmt_inr(r.get('inflow_orders_online') or 0)}", "pos"),
            ("Credit Recoveries", f"+{fmt_inr(r.get('inflow_pay_later_recovery') or 0)}", "pos"),
            ("Other Cash Added", f"+{fmt_inr(r.get('inflow_other_cash') or 0)}", None),
            ("Other Bank Deposits", f"+{fmt_inr(r.get('inflow_other_bank') or 0)}", None),
            ("Total Inflows", f"+{fmt_inr(inflows)}", "pos"),
        ], dark)
        self._fill_kv(self.rc_out, [
            ("Shop Room Rent", f"-{fmt_inr(r.get('outflow_room_rent') or 0)}", None),
            ("Electricity & Power", f"-{fmt_inr(r.get('outflow_electricity') or 0)}", None),
            ("Staff Wages & Salaries", f"-{fmt_inr(r.get('outflow_employee_salaries') or 0)}", None),
            ("Inbound Freight", f"-{fmt_inr(r.get('outflow_inbound_freight') or 0)}", None),
            ("Vendor Settlements", f"-{fmt_inr(r.get('outflow_vendor_payouts') or 0)}", None),
            ("Stock Purchases", f"-{fmt_inr(r.get('outflow_stock_purchases') or 0)}", "neg" if float(r.get("outflow_stock_purchases") or 0) > 0 else None),
            ("Customer Refunds", f"-{fmt_inr(r.get('outflow_customer_refunds') or 0)}", None),
            ("Other OpEx", f"-{fmt_inr(r.get('outflow_other_opex') or 0)}", "neg" if float(r.get("outflow_other_opex") or 0) > 0 else None),
            ("Total Outflows", f"-{fmt_inr(outflows)}", "neg"),
        ], dark)
        self._fill_kv(self.rc_nw, [
            ("Closing Cash + Bank", fmt_inr(r.get("expected_total_closing") or 0), None),
            ("Closing Stock (Cost)", f"+{fmt_inr(r.get('closing_stock_asset_value') or 0)}", "pos"),
            ("Credit Receivable", f"+{fmt_inr(r.get('closing_pay_later_outstanding') or 0)}", "pos"),
            ("Distributor Payables", f"-{fmt_inr(r.get('closing_distributor_payables') or 0)}", "neg" if float(r.get("closing_distributor_payables") or 0) > 0 else None),
            ("Consignment Vendor Dues", f"-{fmt_inr(r.get('closing_vendor_payables') or 0)}", "neg" if float(r.get("closing_vendor_payables") or 0) > 0 else None),
            ("True Business Net Worth", fmt_inr(nw), "pos"),
        ], dark)
        self._fill_kv(self.rc_pl, [
            ("Month Opening Credit", fmt_inr(r.get("opening_pay_later_outstanding") or 0), None),
            ("New Credit Granted (+)", f"+{fmt_inr(r.get('inflow_new_pay_later_given') or 0)}", None),
            ("Credit Recovered (−)", f"-{fmt_inr(r.get('inflow_pay_later_recovery') or 0)}", "pos"),
            ("Closing Outstanding", fmt_inr(r.get("closing_pay_later_outstanding") or 0), None),
        ], dark)
        self._fill_kv(self.rc_sh, [
            ("Damaged Goods Loss", f"-{fmt_inr(r.get('inventory_damaged_loss') or 0)}", None),
            ("Expired Stock Loss", f"-{fmt_inr(r.get('inventory_expired_loss') or 0)}", None),
            ("Cycle Count Shortage", f"-{fmt_inr(r.get('inventory_shortage_loss') or 0)}", None),
            ("Total Shrinkage Loss", f"-{fmt_inr(r.get('total_inventory_shrinkage_loss') or 0)}", "neg" if float(r.get("total_inventory_shrinkage_loss") or 0) > 0 else None),
        ], dark)
        self._fill_kv(self.rc_pnl, [
            ("Gross Sales Revenue", fmt_inr(r.get("gross_sales_revenue") or 0), None),
            ("Less Customer Returns", f"-{fmt_inr(r.get('total_returns_value') or 0)}", None),
            ("Cost of Goods Sold", f"-{fmt_inr(r.get('cost_of_goods_sold') or 0)}", None),
            ("Gross Profit", fmt_inr(r.get("gross_profit") or 0), "pos" if float(r.get("gross_profit") or 0) >= 0 else "neg"),
            ("Operating Expenses", f"-{fmt_inr(r.get('total_opex_outflows') or 0)}", "neg"),
            ("Net Profit", f"{'+' if np_val >= 0 else ''}{fmt_inr(np_val)}", "pos" if np_val >= 0 else "neg"),
        ], dark)

        self.rc_exp_cash.setText(f"Expected Closing Cash (System): {fmt_inr(r.get('expected_closing_cash') or 0)}")
        self.rc_exp_bank.setText(f"Expected Closing Bank (System): {fmt_inr(r.get('expected_closing_bank') or 0)}")
        has_act_cash = r.get("actual_closing_cash") is not None
        has_act_bank = r.get("actual_closing_bank") is not None
        self.rc_act_cash.blockSignals(True)
        self.rc_act_bank.blockSignals(True)
        self.rc_act_cash.setValue(float(r["actual_closing_cash"]) if has_act_cash else 0.0)
        self.rc_act_bank.setValue(float(r["actual_closing_bank"]) if has_act_bank else 0.0)
        self.rc_act_cash.blockSignals(False)
        self.rc_act_bank.blockSignals(False)
        self.rc_notes_in.setText(str(r.get("audit_notes") or ""))
        if not has_act_cash or not has_act_bank:
            self.rc_var_cash.setText("Cash Variance: Pending Physical Count" if not has_act_cash else f"Cash Variance: {float(r['actual_closing_cash']) - float(r.get('expected_closing_cash') or 0):+.2f}")
            self.rc_var_cash.setStyleSheet("font-size: 12px; font-weight: 700; color: #D97706;")
            self.rc_var_bank.setText("Bank Variance: Pending Statement Entry" if not has_act_bank else f"Bank Variance: {float(r['actual_closing_bank']) - float(r.get('expected_closing_bank') or 0):+.2f}")
            self.rc_var_bank.setStyleSheet("font-size: 12px; font-weight: 700; color: #D97706;")
        else:
            self._update_recon_variances()

        if r.get("id"):
            run_async(api.get, on_success=self._on_recon_checklist, on_error=lambda _: None, path=f"/admin/monthly-reconciliations/{r['id']}/checklist/")

    def _on_recon_checklist(self, data):
        if not isinstance(data, dict):
            return
        open_sh = int(data.get("open_pos_shifts") or 0)
        pend_exp = int(data.get("pending_expenses_count") or 0)
        pend_amt = float(data.get("pending_expenses_amount") or 0)
        counts_ok = bool(data.get("physical_counts_entered"))
        ready = bool(data.get("ready_to_lock"))
        parts = [
            f"Open Shifts: {'✓ 0' if open_sh == 0 else f'⚠ {open_sh} open'}",
            f"Pending Expenses: {'✓ 0' if pend_exp == 0 else f'⚠ {pend_exp} ({fmt_inr(pend_amt)})'}",
            f"Physical Counts: {'✓ Entered' if counts_ok else 'Pending'}",
            f"Audit Lock: {'✓ Ready to Lock' if ready else 'Complete checks above'}",
        ]
        self.rc_check_lbl.setText("   •   ".join(parts))
        self.rc_check_lbl.setStyleSheet(f"font-size: 11.5px; font-weight: 600; color: {'#4ADE80' if ready else '#FBBF24'};")

    def _update_recon_variances(self):
        if not self._recon:
            return
        ec = float(self._recon.get("expected_closing_cash") or 0)
        eb = float(self._recon.get("expected_closing_bank") or 0)
        vc = round(self.rc_act_cash.value() - ec, 2)
        vb = round(self.rc_act_bank.value() - eb, 2)
        self.rc_var_cash.setText(f"Cash Variance: {vc:+.2f}")
        self.rc_var_cash.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {'#15803D' if abs(vc) < 0.01 else '#DC2626'};")
        self.rc_var_bank.setText(f"Bank Variance: {vb:+.2f}")
        self.rc_var_bank.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {'#15803D' if abs(vb) < 0.01 else '#DC2626'};")

    def _edit_opening(self):
        if not self._recon or not self._recon.get("id"):
            show_info(self, "Load First", "Click 'Recalculate' first.")
            return
        dlg = FreeDialog(self)
        dlg.setWindowTitle(f"Edit Opening Balance — {self._recon.get('period')}")
        dlg.setFixedWidth(400)
        fl = QFormLayout(dlg); fl.setContentsMargins(20, 18, 20, 18); fl.setSpacing(10)
        oc = QDoubleSpinBox(); oc.setRange(0, 99999999); oc.setDecimals(2); oc.setPrefix("₹"); oc.setValue(float(self._recon.get("opening_cash_drawer") or 0))
        ob = QDoubleSpinBox(); ob.setRange(-99999999, 99999999); ob.setDecimals(2); ob.setPrefix("₹"); ob.setValue(float(self._recon.get("opening_bank_balance") or 0))
        fl.addRow("Opening Cash Drawer:", oc)
        fl.addRow("Opening Bank Balance:", ob)
        br = QHBoxLayout(); br.addStretch()
        br.addWidget(make_btn("Cancel", "", dlg.reject))
        br.addWidget(make_btn("Save Opening", "PrimaryBtn", dlg.accept))
        fl.addRow(br)
        if dlg.exec():
            run_async(
                api.post,
                on_success=lambda d: (show_info(self, "Updated", "Opening balances saved."), self._on_recon(d)),
                on_error=lambda m: show_error(self, "Failed", m),
                path=f"/admin/monthly-reconciliations/{self._recon['id']}/save_physical_counts/",
                json_body={"opening_cash_drawer": float(oc.value()), "opening_bank_balance": float(ob.value())},
            )

    def _save_recon_counts(self):
        if not self._recon or not self._recon.get("id"):
            show_info(self, "Load First", "Click 'Recalculate' first.")
            return
        run_async(
            api.post,
            on_success=lambda d: (show_info(self, "Verified", "Physical cash & bank counts saved."), self._on_recon(d)),
            on_error=lambda m: show_error(self, "Save Failed", m),
            path=f"/admin/monthly-reconciliations/{self._recon['id']}/save_physical_counts/",
            json_body={
                "actual_closing_cash": float(self.rc_act_cash.value()),
                "actual_closing_bank": float(self.rc_act_bank.value()),
                "audit_notes": self.rc_notes_in.text().strip(),
            },
        )

    def _export_recon_excel(self):
        if not self._recon or not self._recon.get("id"):
            show_info(self, "Load First", "Click 'Recalculate' first.")
            return
        rid = self._recon["id"]
        ym = str(self._recon.get("period") or "month")

        def dl():
            from ..config import get_app_data_dir
            data = api.download_bytes(f"/admin/monthly-reconciliations/{rid}/export_excel/")
            out_dir = get_app_data_dir() / "exports"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / f"FinovaPOS_Reconciliation_{ym}.xlsx"
            out_path.write_bytes(data)
            return str(out_path)

        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        run_async(
            dl,
            on_success=lambda p: (show_info(self, "Excel Downloaded", f"Saved to:\n{p}"), QDesktopServices.openUrl(QUrl.fromLocalFile(p))),
            on_error=lambda m: show_error(self, "Excel Export Failed", m),
        )

    def _lock_month(self):
        if not self._recon or not self._recon.get("id"):
            show_info(self, "Load First", "Click 'Recalculate' first.")
            return
        if not confirm(self, "Lock Month-End Audit", f"Lock {self._recon.get('period')} audit? No expenses, transfers, payroll, or shifts can be modified in this month while locked."):
            return
        run_async(
            api.post,
            on_success=lambda d: (show_info(self, "Month Locked", "Month-end audit locked successfully."), self._on_recon(d)),
            on_error=lambda m: show_error(self, "Lock Failed", m),
            path=f"/admin/monthly-reconciliations/{self._recon['id']}/lock_month/",
            json_body={
                "actual_closing_cash": float(self.rc_act_cash.value()),
                "actual_closing_bank": float(self.rc_act_bank.value()),
                "audit_notes": self.rc_notes_in.text().strip(),
            },
        )

    def _unlock_month(self):
        if not self._recon or not self._recon.get("id"):
            return
        if not confirm(self, "Unlock Month", f"Unlock {self._recon.get('period')} audit for corrections? This action is recorded in Audit Logs."):
            return
        run_async(
            api.post,
            on_success=lambda d: (show_info(self, "Month Unlocked", "Month unlocked for adjustments."), self._on_recon(d)),
            on_error=lambda m: show_error(self, "Unlock Failed", m),
            path=f"/admin/monthly-reconciliations/{self._recon['id']}/unlock_month/",
            json_body={},
        )

    def _add_expense(self):
        if ExpenseDialog(self, self._categories).exec():
            self.on_show()

    def _add_transfer(self, default_type: str = "SAFE_DROP"):
        if TransferDialog(self, default_type).exec():
            self.on_show()

    def _add_payroll(self):
        if PayrollDialog(self, self._staff).exec():
            self.on_show()

    def _print_shift_a4(self):
        from ..document_printer import open_shift_report_dialog
        sh = self._selected_shift() if hasattr(self, "_selected_shift") else None
        if not sh:
            sh = getattr(self, "_cur_shift", None)
        if not isinstance(sh, dict):
            show_info(self, "Select Shift", "Select a shift row or open a shift first.")
            return
        open_shift_report_dialog(sh, store=load_config().get("active_store"), parent=self)

    def _print_statement(self):
        from PySide6.QtWidgets import QTableWidget
        from ..document_printer import open_report_statement_dialog

        cur_idx = self.tabs.currentIndex()
        tab_title = self.tabs.tabText(cur_idx).replace("&&", "&") or "Financial Statement"
        cur_w = self.tabs.currentWidget()

        # Detect active sub-tab inside Double-Entry Books!
        sub_tab = cur_w.findChild(QTabWidget) if cur_w is not None else None
        if sub_tab is not None:
            sub_idx = sub_tab.currentIndex()
            sub_title = sub_tab.tabText(sub_idx).replace("&&", "&").split("(")[0].strip()
            tab_title = f"{tab_title} — {sub_title}"
            tbl = sub_tab.currentWidget() if isinstance(sub_tab.currentWidget(), QTableWidget) else sub_tab.currentWidget().findChild(QTableWidget)
        else:
            tbl = cur_w.findChild(QTableWidget) if cur_w is not None else None

        columns: list[str] = []
        rows: list[list[str]] = []
        if tbl is not None:
            vis_cols = [c for c in range(tbl.columnCount()) if not tbl.isColumnHidden(c)]
            columns = [
                (tbl.horizontalHeaderItem(c).text() if tbl.horizontalHeaderItem(c) else f"Col {c + 1}")
                for c in vis_cols
            ]
            for r in range(tbl.rowCount()):
                if tbl.isRowHidden(r):
                    continue
                rows.append([
                    (tbl.item(r, c).text() if tbl.item(r, c) else "")
                    for c in vis_cols
                ])
        elif self._recon:
            # Monthly Close structured summary when printing Monthly Close tab
            columns = ["Audit Line", "Amount"]
            for pairs in (self.rc_start, self.rc_in, self.rc_out, self.rc_nw, self.rc_pl, self.rc_sh, self.rc_pnl):
                for kl, vl in pairs:
                    if kl.text().strip():
                        rows.append([kl.text().strip(), vl.text().strip()])

        summary_cards = []
        for attr, lbl in (
            ("k_rev", "Revenue"),
            ("k_prof", "Net Profit"),
            ("k_exp", "Operating Expenses"),
            ("k_pay", "Payroll"),
        ):
            w = getattr(self, attr, None)
            if w is not None and hasattr(w, "text"):
                summary_cards.append((lbl, w.text()))

        safe_fn = "".join(ch if ch.isalnum() else "_" for ch in tab_title).strip("_") or "Finance"
        open_report_statement_dialog(
            title=f"{tab_title.upper()} STATEMENT",
            subtitle=f"{len(rows)} record(s)",
            summary_cards=summary_cards,
            columns=columns or ["Section", "Details"],
            rows=rows or [[tab_title, "No tabular records currently visible on this tab."]],
            default_filename=f"FinovaPOS_{safe_fn}_Statement.pdf",
            parent=self,
        )

    def _drawer(self):
        run_async(
            open_cash_drawer,
            on_success=lambda res: show_info(self, "Cash Drawer", res[1]) if res[0] else show_error(self, "Cash Drawer", res[1]),
            on_error=lambda m: show_error(self, "Cash Drawer", m),
        )
