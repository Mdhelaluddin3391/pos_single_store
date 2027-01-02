"""Enterprise Master-Detail Customers & Pay Later Credit Ledger (Pure Native Qt 6).
Matches the modern split layout:
  • Top 5 KPI cards (Market Due, Credit Limits, Today's Recoveries, Today's Credit Sales, Customers/Exceeded)
  • Left panel: Search + Quick Filter Chips (All, Pending Dues, Has Limit, Exceeded, 30d+ Inactive) + Sort + Customer Cards
  • Right panel: Inline Credit Limit Editor, Collect Payment, Passbook PDF, Pay Later Ledger & Past Bills Reprint
"""
import csv
import webbrowser
from datetime import datetime, timezone

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..api_client import api
from ..config import fmt_inr, load_config
from ..feature_flags import resolve_features, subscribe_settings_change, unsubscribe_settings_change
from ..hardware import open_cash_drawer
from ..theme import get_tokens
from ..widgets.common import (
    FreeDialog,
    confirm,
    copy_to_clipboard,
    make_btn,
    make_page_header,
    make_table,
    set_cell,
    show_error,
    show_info,
    unwrap_list,
)
from ..workers import run_async


def _fmt_local_dt(raw: str | None) -> str:
    s = str(raw or "").strip()
    if not s:
        return "—"
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%d %b %Y, %I:%M %p")
    except Exception:
        return s[:16].replace("T", " ")


class CustomerDialog(FreeDialog):
    def __init__(self, parent, cust: dict | None = None):
        super().__init__(parent)
        self.cust = cust
        self.setWindowTitle("Edit Customer" if cust else "Add Credit Customer")
        self.setFixedWidth(450)
        d = cust or {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        form = QFormLayout()
        form.setSpacing(9)
        self.name_in = QLineEdit(str(d.get("name") or ""))
        self.phone_in = QLineEdit(str(d.get("phone") or ""))
        has_lim = d.get("credit_limit") is not None
        self.unlimited_cb = QCheckBox("Unlimited Credit (No Cap)")
        self.unlimited_cb.setChecked(not has_lim)
        self.limit_in = QDoubleSpinBox()
        self.limit_in.setRange(0, 9999999)
        self.limit_in.setDecimals(2)
        self.limit_in.setPrefix("₹")
        self.limit_in.setValue(float(d.get("credit_limit") or 0))
        self.limit_in.setEnabled(has_lim)
        self.unlimited_cb.toggled.connect(lambda on: self.limit_in.setEnabled(not on))
        self.addr_in = QLineEdit(str(d.get("address") or ""))
        self.notes_in = QLineEdit(str(d.get("notes") or ""))
        form.addRow("Full Name *:", self.name_in)
        form.addRow("Mobile *:", self.phone_in)
        form.addRow("", self.unlimited_cb)
        form.addRow("Credit Limit ₹:", self.limit_in)
        form.addRow("Address:", self.addr_in)
        form.addRow("Notes:", self.notes_in)
        lay.addLayout(form)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.save_btn = make_btn("Save Customer", "PrimaryBtn", self._save)
        row.addWidget(self.save_btn)
        lay.addLayout(row)

    def _save(self):
        name, phone = self.name_in.text().strip(), self.phone_in.text().strip()
        if not name or len("".join(ch for ch in phone if ch.isdigit())) < 7:
            show_error(self, "Validation", "Name and valid mobile number are required.")
            return
        payload = {
            "name": name,
            "phone": phone,
            "credit_limit": None if self.unlimited_cb.isChecked() else round(float(self.limit_in.value()), 2),
            "address": self.addr_in.text().strip(),
            "notes": self.notes_in.text().strip(),
        }
        self.save_btn.setEnabled(False)
        if self.cust:
            run_async(
                api.patch,
                on_success=lambda _: (show_info(self, "Updated", f"Customer '{name}' updated."), self.accept()),
                on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Save Failed", m)),
                path=f"/orders/pos_customers/{self.cust['id']}/",
                json_body=payload,
            )
        else:
            run_async(
                api.post,
                on_success=lambda _: (show_info(self, "Created", f"Customer '{name}' added."), self.accept()),
                on_error=lambda m: (self.save_btn.setEnabled(True), show_error(self, "Create Failed", m)),
                path="/orders/pos_customers/",
                json_body=payload,
            )


class CollectPaymentDialog(FreeDialog):
    def __init__(self, parent, cust: dict):
        super().__init__(parent)
        self.cust = cust
        self.setWindowTitle(f"Collect Pay Later Payment — {cust.get('name')}")
        self.setFixedWidth(420)
        due = float(cust.get("total_due") or 0)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(12)
        info = QLabel(f"Current Pending Due:  {fmt_inr(due)}")
        info.setStyleSheet("font-size: 14px; font-weight: 700; color: #DC2626;")
        lay.addWidget(info)
        form = QFormLayout()
        self.amt_in = QDoubleSpinBox()
        self.amt_in.setRange(0.01, 9999999)
        self.amt_in.setDecimals(2)
        self.amt_in.setPrefix("₹")
        self.amt_in.setValue(max(0.01, due))
        self.mode_cb = QComboBox()
        self.mode_cb.addItems(["CASH", "UPI", "CARD", "BANK"])
        self.ref_in = QLineEdit()
        self.ref_in.setPlaceholderText("Transaction ref (optional)")
        self.note_in = QLineEdit()
        self.note_in.setPlaceholderText("Note (optional)")
        form.addRow("Amount Received ₹ *:", self.amt_in)
        form.addRow("Payment Mode:", self.mode_cb)
        form.addRow("Reference:", self.ref_in)
        form.addRow("Note:", self.note_in)
        lay.addLayout(form)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.pay_btn = make_btn("Record Payment", "SuccessBtn", self._submit_payment)
        row.addWidget(self.pay_btn)
        lay.addLayout(row)

    def _submit_payment(self):
        cfg = load_config()
        mode = self.mode_cb.currentText()
        payload = {
            "amount": round(float(self.amt_in.value()), 2),
            "payment_method": mode,
            "reference": self.ref_in.text().strip(),
            "notes": self.note_in.text().strip(),
            "counter_name": str(cfg.get("terminal_name") or "Counter 1").strip(),
        }
        self.pay_btn.setEnabled(False)

        def _done(_):
            if mode == "CASH":
                run_async(open_cash_drawer, on_success=lambda _: None, on_error=lambda _: None)
            show_info(self, "Payment Recorded", f"Collected {fmt_inr(payload['amount'])} from {self.cust.get('name')}.")
            self.accept()

        run_async(
            api.post,
            on_success=_done,
            on_error=lambda m: (self.pay_btn.setEnabled(True), show_error(self, "Payment Failed", m)),
            path=f"/orders/pos_customers/{self.cust['id']}/receive_payment/",
            json_body=payload,
        )


class OpeningBalanceDialog(FreeDialog):
    """Record a manual opening credit balance / legacy due debit for an existing credit customer."""
    def __init__(self, parent, cust: dict):
        super().__init__(parent)
        self.cust = cust
        self.setWindowTitle(f"Add Opening / Manual Balance — {cust.get('name')}")
        self.setFixedWidth(420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        info = QLabel(
            f"Customer: <b>{cust.get('name')}</b> ({cust.get('phone') or '—'})<br>"
            f"Current Due: <b>{fmt_inr(cust.get('total_due') or 0)}</b>"
        )
        info.setStyleSheet("font-size: 12.5px; color: #CBD5E1;")
        lay.addWidget(info)
        form = QFormLayout()
        self.amt_in = QDoubleSpinBox()
        self.amt_in.setRange(0.01, 9999999)
        self.amt_in.setDecimals(2)
        self.amt_in.setPrefix("₹")
        self.amt_in.setValue(100.0)
        self.note_in = QLineEdit()
        self.note_in.setPlaceholderText("e.g. Carried forward from paper register")
        form.addRow("Opening Due ₹ *:", self.amt_in)
        form.addRow("Note / Reason:", self.note_in)
        lay.addLayout(form)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.ok_btn = make_btn("Add Opening Debit", "PrimaryBtn", self._submit_opening)
        row.addWidget(self.ok_btn)
        lay.addLayout(row)

    def _submit_opening(self):
        self.ok_btn.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Added", (r or {}).get("message") or "Opening balance added."), self.accept()),
            on_error=lambda m: (self.ok_btn.setEnabled(True), show_error(self, "Failed", m)),
            path=f"/orders/pos_customers/{self.cust['id']}/add_opening_balance/",
            json_body={"amount": round(float(self.amt_in.value()), 2), "notes": self.note_in.text().strip()},
        )


class DueRemindersDialog(FreeDialog):
    """Actionable Overdue Customer Reminders workbench (WhatsApp API send + 1-click copy)."""
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Pay Later Due Reminders")
        self.resize(760, 480)
        self._rows: list[dict] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        self.summary_lbl = QLabel("Loading overdue credit customers…")
        self.summary_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #F1F5F9;")
        lay.addWidget(self.summary_lbl)

        self.tbl = make_table(
            ["Customer", "Phone", "Pending Due", "Last Reminder", "Status"],
            stretch_cols=[0, 3],
            row_height=34,
        )
        lay.addWidget(self.tbl, 1)

        row = QHBoxLayout()
        self.copy_btn = make_btn("Copy Reminder Text", "", self._copy_msg)
        self.wa_btn = make_btn("Send WhatsApp Reminder", "SuccessBtn", self._send_wa)
        row.addWidget(self.copy_btn)
        row.addWidget(self.wa_btn)
        row.addStretch()
        row.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(row)

        self._load()

    def _load(self):
        sid = load_config().get("active_store_id")
        params = {"store_id": sid} if sid else None
        run_async(
            api.get,
            on_success=self._on_loaded,
            on_error=lambda m: show_error(self, "Reminders Error", m),
            path="/orders/pos_customers/due_reminder_summary/",
            params=params,
        )

    def _on_loaded(self, d):
        if not isinstance(d, dict):
            return
        self._rows = list(d.get("customers") or [])
        cnt = int(d.get("total_customers_with_due") or len(self._rows))
        tot = float(d.get("total_outstanding_amount") or 0)
        self.summary_lbl.setText(f"{cnt} overdue account(s)  ·  Total Outstanding: {fmt_inr(tot)}")
        self.tbl.setRowCount(len(self._rows))
        for i, c in enumerate(self._rows):
            set_cell(self.tbl, i, 0, c.get("name") or "—", bold=True, user_data=c)
            set_cell(self.tbl, i, 1, c.get("phone") or "—")
            set_cell(self.tbl, i, 2, fmt_inr(c.get("total_due") or 0), align_right=True, bold=True, color="#F87171")
            last_at = _fmt_local_dt(c.get("last_reminder_at")) if c.get("last_reminder_at") else "Never"
            set_cell(self.tbl, i, 3, last_at)
            st = str(c.get("last_reminder_status") or ("Valid Phone" if c.get("is_valid_phone") else "Invalid Phone"))
            set_cell(self.tbl, i, 4, st, color="#4ADE80" if c.get("is_valid_phone") else "#F87171")

    def _selected(self) -> dict | None:
        r = self.tbl.currentRow()
        if r < 0:
            show_info(self, "Select Customer", "Select a customer row first.")
            return None
        return self.tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)

    def _copy_msg(self):
        c = self._selected()
        if c:
            copy_to_clipboard(self, str(c.get("message_text") or ""), "Reminder message")

    def _send_wa(self):
        c = self._selected()
        if not c:
            return
        self.wa_btn.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda _: (self.wa_btn.setEnabled(True), show_info(self, "Sent", f"WhatsApp due reminder sent to {c.get('name')}."), self._load()),
            on_error=lambda m: (self.wa_btn.setEnabled(True), show_error(self, "Reminder Failed", m)),
            path=f"/orders/pos_customers/{c['id']}/send_due_reminder/",
            json_body={"channel": "WHATSAPP"},
        )


class _StatBox(QFrame):
    def __init__(self, title: str, value: str = "—", sub: str = "", color: str | None = None):
        super().__init__()
        self.setObjectName("SurfaceCard")
        self._color = color
        lay = QVBoxLayout(self)
        lay.setContentsMargins(13, 10, 13, 10)
        lay.setSpacing(2)
        self.tl = QLabel(title)
        self.tl.setStyleSheet("font-size: 11px; font-weight: 600; color: #64748B;")
        self.vl = QLabel(value)
        self.vl.setStyleSheet("font-size: 16px; font-weight: 800;" + (f" color: {color};" if color else ""))
        self.sl = QLabel(sub)
        self.sl.setStyleSheet("font-size: 10.5px; color: #94A3B8;")
        lay.addWidget(self.tl)
        lay.addWidget(self.vl)
        lay.addWidget(self.sl)

    def set_data(self, value: str, sub: str, color: str | None = None):
        self.vl.setText(value)
        self.sl.setText(sub)
        c = color or self._color
        self.vl.setStyleSheet("font-size: 16px; font-weight: 800;" + (f" color: {c};" if c else ""))


class _CustomerCard(QFrame):
    clicked = Signal(dict)

    def __init__(self, cust: dict, selected: bool = False):
        super().__init__()
        self.cust = cust
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        t = get_tokens("dark" if dark else "light")
        due = float(cust.get("total_due") or 0)
        lim = cust.get("credit_limit")
        avail = cust.get("available_credit")
        exceeded = bool(cust.get("is_credit_exceeded"))
        spend = float(cust.get("lifetime_eligible_spend") or cust.get("pos_total_spent") or 0)
        days = cust.get("days_since_last_order")
        last_txt = "Ordered today" if days == 0 else (f"{days} days ago" if days is not None else "No orders yet")

        border_c = "#16A34A" if selected else ("#DC2626" if exceeded else t["border"])
        bg_c = ("rgba(22,163,74,0.12)" if dark else "#ECFDF5") if selected else t["surface"]
        self.setStyleSheet(
            f"QFrame {{ background: {bg_c}; border: 1.5px solid {border_c}; border-radius: 10px; }}"
            f"QLabel {{ border: none; background: transparent; }}"
        )

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)

        r1 = QHBoxLayout()
        nm = QLabel(str(cust.get("name") or "Customer"))
        nm.setStyleSheet("font-size: 13px; font-weight: 700;")
        dv = QLabel(f"{fmt_inr(due)} Due" if due > 0 else "Clear")
        dv.setStyleSheet(
            f"font-size: 12px; font-weight: 800; color: {('#F87171' if dark else '#DC2626') if due > 0 else ('#4ADE80' if dark else '#15803D')};"
        )
        r1.addWidget(nm, 1)
        r1.addWidget(dv)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        ph = QLabel(str(cust.get("phone") or "—"))
        ph.setStyleSheet(f"font-size: 11px; color: {t['text_muted']};")
        lt = QLabel(f"Limit: {fmt_inr(lim, 0)}" if lim is not None else "Limit: Unlimited")
        lt.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {t['text_sub']};")
        r2.addWidget(ph)
        r2.addStretch()
        r2.addWidget(lt)
        lay.addLayout(r2)

        r3 = QHBoxLayout()
        av_txt = f"Avail: {fmt_inr(avail)}" if avail is not None else "No cap"
        av = QLabel(av_txt)
        av.setStyleSheet(f"font-size: 10.5px; color: {'#F87171' if exceeded else t['text_muted']};")
        lo = QLabel(f"Spend: {fmt_inr(spend, 0)} · {last_txt}")
        lo.setStyleSheet(f"font-size: 10.5px; color: {t['text_muted']};")
        r3.addWidget(av)
        r3.addStretch()
        r3.addWidget(lo)
        lay.addLayout(r3)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.cust)
        super().mousePressEvent(event)


class FixPayLaterEntryDialog(FreeDialog):
    """Undo or reassign a mistaken Pay Later DEBIT entry (wrong customer or wrong payment mode)."""
    def __init__(self, parent, customer: dict, entry: dict, all_customers: list[dict]):
        super().__init__(parent)
        self.customer = customer
        self.entry = entry
        self.all_customers = [c for c in (all_customers or []) if c.get("id") != customer.get("id")]
        self.has_order = bool(entry.get("order"))
        amt = float(entry.get("amount") or 0)
        ref = str(entry.get("order_number") or entry.get("invoice_number") or entry.get("order") or "Manual Debit")

        self.setWindowTitle(f"Undo / Fix Pay Later Entry — {customer.get('name') or 'Customer'}")
        self.setFixedWidth(480)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        info = QLabel(
            f"Current Account: <b>{customer.get('name') or 'Customer'}</b> ({customer.get('phone') or '—'})<br>"
            f"Entry: <b>{ref}</b> &nbsp;·&nbsp; Amount: <b style='color:#F87171;'>{fmt_inr(amt)}</b><br>"
            f"<span style='color:#94A3B8; font-size:11.5px;'>{entry.get('description') or ''}</span>"
        )
        info.setWordWrap(True)
        info.setStyleSheet(
            "background: #162033; border: 1px solid #334155; border-radius: 9px; padding: 10px 12px; font-size: 12.5px;"
        )
        lay.addWidget(info)

        form = QFormLayout()
        form.setSpacing(9)

        self.action_cb = QComboBox()
        self.action_cb.addItem("Transfer to Correct Customer (Wrong Name Selected)", "REASSIGN")
        if self.has_order:
            self.action_cb.addItem("Undo Pay Later → Convert Bill to Cash / UPI / Card", "UNDO_CONVERT")
        else:
            self.action_cb.addItem("Undo & Remove Manual Debit Entry", "UNDO_MANUAL")
        self.action_cb.currentIndexChanged.connect(self._sync_mode)
        form.addRow("Action:", self.action_cb)

        self.target_search = QLineEdit()
        self.target_search.setPlaceholderText("Filter target customer by name or mobile…")
        self.target_search.setClearButtonEnabled(True)
        self.target_search.textChanged.connect(self._populate_targets)
        self._lbl_search = QLabel("Find Customer:")
        form.addRow(self._lbl_search, self.target_search)

        self.target_cb = QComboBox()
        self._lbl_target = QLabel("Correct Customer *:")
        form.addRow(self._lbl_target, self.target_cb)

        self.override_cb = QCheckBox("Allow transfer even if target customer's credit limit is exceeded")
        form.addRow("", self.override_cb)

        self.mode_cb = QComboBox()
        self.mode_cb.addItems(["CASH", "UPI", "CARD", "CHEQUE"])
        self._lbl_mode = QLabel("Actual Payment Mode:")
        form.addRow(self._lbl_mode, self.mode_cb)

        self.reason_in = QLineEdit()
        self.reason_in.setPlaceholderText("Reason (e.g. Wrong customer picked by mistake)")
        form.addRow("Audit Reason:", self.reason_in)
        lay.addLayout(form)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.apply_btn = make_btn("Apply Fix", "PrimaryBtn", self._submit, icon_name="check")
        row.addWidget(self.apply_btn)
        lay.addLayout(row)

        self._populate_targets()
        self._sync_mode()

    def _populate_targets(self):
        q = self.target_search.text().strip().lower()
        self.target_cb.clear()
        for c in self.all_customers:
            nm = str(c.get("name") or "Customer")
            ph = str(c.get("phone") or "")
            if q and q not in nm.lower() and q not in ph.lower():
                continue
            due = float(c.get("total_due") or 0)
            self.target_cb.addItem(f"{nm}  ·  {ph}  (Due {fmt_inr(due, 0)})", c.get("id"))

    def _sync_mode(self):
        act = self.action_cb.currentData()
        is_reassign = act == "REASSIGN"
        is_convert = act == "UNDO_CONVERT"
        self._lbl_search.setVisible(is_reassign)
        self.target_search.setVisible(is_reassign)
        self._lbl_target.setVisible(is_reassign)
        self.target_cb.setVisible(is_reassign)
        self.override_cb.setVisible(is_reassign)
        self._lbl_mode.setVisible(is_convert)
        self.mode_cb.setVisible(is_convert)

    def _submit(self):
        act = self.action_cb.currentData()
        cid = self.customer.get("id")
        lid = self.entry.get("id")
        reason = self.reason_in.text().strip()
        if not cid or not lid:
            show_error(self, "Error", "Invalid ledger entry.")
            return

        if act == "REASSIGN":
            tid = self.target_cb.currentData()
            if not tid:
                show_error(self, "Select Customer", "Please choose the correct Pay Later customer.")
                return
            self.apply_btn.setEnabled(False)
            run_async(
                api.post,
                on_success=lambda r: (show_info(self, "Transferred", (r or {}).get("message") or "Entry transferred successfully."), self.accept()),
                on_error=lambda m: (self.apply_btn.setEnabled(True), show_error(self, "Transfer Failed", m)),
                path=f"/orders/pos_customers/{cid}/reassign_debit/",
                json_body={
                    "ledger_id": lid,
                    "target_customer_id": tid,
                    "override_limit": self.override_cb.isChecked(),
                    "reason": reason,
                },
            )
            return

        settled_via = self.mode_cb.currentText() if act == "UNDO_CONVERT" else "REMOVE_ONLY"
        self.apply_btn.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Undone", (r or {}).get("message") or "Pay Later debit undone."), self.accept()),
            on_error=lambda m: (self.apply_btn.setEnabled(True), show_error(self, "Undo Failed", m)),
            path=f"/orders/pos_customers/{cid}/undo_debit/",
            json_body={
                "ledger_id": lid,
                "settled_via": settled_via,
                "reason": reason,
            },
        )


class RevertPaymentDialog(FreeDialog):
    """Revert a mistaken Pay Later payment entry (5-min window for staff; anytime for Manager/Admin; always audited)."""
    def __init__(self, parent, customer: dict, entry: dict):
        super().__init__(parent)
        self.customer = customer
        self.entry = entry
        amt = float(entry.get("amount") or 0)
        self.setWindowTitle(f"Revert Payment — {customer.get('name') or 'Customer'}")
        self.setFixedWidth(450)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        self._created_dt = None
        try:
            raw_dt = str(entry.get("created_at") or "").replace("Z", "+00:00")
            if raw_dt:
                dt = datetime.fromisoformat(raw_dt)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                self._created_dt = dt
        except Exception:
            self._created_dt = None

        self._amt = amt
        self.info_lbl = QLabel("")
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setStyleSheet(
            "background: #162033; border: 1px solid #334155; border-radius: 9px; padding: 10px 12px; font-size: 12.5px;"
        )
        lay.addWidget(self.info_lbl)
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._update_countdown)
        self._update_countdown()
        self._tick_timer.start()

        form = QFormLayout()
        form.setSpacing(8)
        self.reason_in = QLineEdit()
        self.reason_in.setPlaceholderText("e.g. Entered ₹5000 by mistake instead of ₹500")
        form.addRow("Reason (Audit Log):", self.reason_in)
        lay.addLayout(form)

        note = QLabel("This restores the customer's due balance, adjusts cash drawer if paid in Cash, and logs permanently in Team & Roles → Audit Logs.")
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 11px; color: #94A3B8;")
        lay.addWidget(note)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(make_btn("Cancel", "", self.reject))
        self.btn_rev = make_btn("Revert Payment", "DangerBtn", self._submit_revert, icon_name="refresh")
        row.addWidget(self.btn_rev)
        lay.addLayout(row)

    def _update_countdown(self):
        elapsed_sec = None
        if self._created_dt is not None:
            elapsed_sec = max(0, int((datetime.now(timezone.utc) - self._created_dt).total_seconds()))
        if elapsed_sec is not None and elapsed_sec <= 300:
            rem = 300 - elapsed_sec
            win_html = f"<span style='color:#4ADE80; font-weight:700;'>✓ Within 5-min quick-revert window ({rem // 60}m {rem % 60:02d}s left)</span>"
        elif elapsed_sec is not None:
            win_html = "<span style='color:#FBBF24; font-weight:700;'>⚠ 5-min staff window expired (Manager / Admin access required)</span>"
            self._tick_timer.stop()
        else:
            win_html = "<span style='color:#94A3B8;'>Recorded permanently in Audit Logs</span>"
            self._tick_timer.stop()
        self.info_lbl.setText(
            f"Customer: <b>{self.customer.get('name') or 'Customer'}</b> ({self.customer.get('phone') or '—'})<br>"
            f"Payment to Revert: <b style='color:#F87171;'>{fmt_inr(self._amt)}</b><br>"
            f"<span style='color:#94A3B8; font-size:11.5px;'>{self.entry.get('description') or ''}</span><br><br>"
            f"{win_html}"
        )

    def _submit_revert(self):
        self._tick_timer.stop()
        self.btn_rev.setEnabled(False)
        run_async(
            api.post,
            on_success=lambda r: (
                show_info(self, "Payment Reverted", (r or {}).get("message") or "Payment reverted and logged."),
                self.accept(),
            ),
            on_error=lambda m: (self.btn_rev.setEnabled(True), show_error(self, "Revert Failed", m)),
            path=f"/orders/pos_customers/{self.customer['id']}/revert_payment/",
            json_body={
                "ledger_id": self.entry["id"],
                "reason": self.reason_in.text().strip(),
            },
        )


class CustomersModule(QWidget):
    """Master-Detail Customers & Pay Later Credit Ledgers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.customers: list[dict] = []
        self._selected_cust: dict | None = None
        self._select_seq: int = 0
        self._active_store: dict = {}
        self._active_chip: str = "all"
        self._chip_btns: dict[str, QPushButton] = {}
        self._stats: dict = {}
        self._walkin_rows: list[dict] = []
        self._walkin_vis: list[dict] = []
        self._wi_page: int = 1
        self._wi_pages: int = 1
        self._wi_total: int = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        hdr, actions = make_page_header(
            "Customers & Pay Later",
            "Credit limits, Pay Later passbooks, due collections & walk-in POS billing directory",
        )
        actions.addWidget(make_btn("Due Reminders", "", self._reminders_hint, icon_name="alert"))
        actions.addWidget(make_btn("Bulk Credit Limit", "", self._bulk_set_credit_limit))
        actions.addWidget(make_btn("Sync Walk-ins", "", self._sync_walkins))
        actions.addWidget(make_btn("Payment Receipt", "", self._print_payment_receipt, icon_name="receipt"))
        actions.addWidget(make_btn("Export CSV", "", self._export_credit_csv))
        actions.addWidget(make_btn("Add Credit Customer", "PrimaryBtn", self._add, icon_name="plus"))
        actions.addWidget(make_btn("Refresh", "", self.on_show, icon_name="refresh"))
        root.addLayout(hdr)

        self.main_tabs = QTabWidget()
        root.addWidget(self.main_tabs, 1)

        credit_tab = QWidget()
        credit_lay = QVBoxLayout(credit_tab)
        credit_lay.setContentsMargins(6, 10, 6, 4)
        credit_lay.setSpacing(10)

        # 5-Card Executive KPI Strip
        kr = QHBoxLayout()
        kr.setSpacing(8)
        self.k_due = _StatBox("Total Market Due", "₹0.00", "Pending Accounts: 0", "#DC2626")
        self.k_limit = _StatBox("Total Credit Limit", "₹0.00", "Limits Assigned: 0")
        self.k_coll = _StatBox("Today's Recoveries", "₹0.00", "Collected Today", "#16A34A")
        self.k_credit_sales = _StatBox("Today's Credit Sales", "₹0.00", "POS Pay Later", "#D97706")
        self.k_count = _StatBox("Credit Customers", "0", "Limit Exceeded: 0")
        for c in (self.k_due, self.k_limit, self.k_coll, self.k_credit_sales, self.k_count):
            kr.addWidget(c, 1)
        credit_lay.addLayout(kr)

        # FIFO Accounts Receivable (AR) Aging Strip
        self.aging_bar = QLabel("AR Aging (FIFO Unpaid):  0–7d: ₹0.00  ·  8–30d: ₹0.00  ·  31–60d: ₹0.00  ·  60d+: ₹0.00")
        self.aging_bar.setStyleSheet(
            "background: #131E31; border: 1px solid #24344F; border-radius: 8px; "
            "padding: 6px 12px; font-size: 11.5px; font-weight: 600; color: #CBD5E1;"
        )
        credit_lay.addWidget(self.aging_bar)

        # Master-Detail Splitter (single 1px hairline divider — zero double-box gap!)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setHandleWidth(1)
        credit_lay.addWidget(splitter, 1)

        # ── Left Master Panel ────────────────────────────────────────────────
        left = QFrame()
        left.setObjectName("FlatPane")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(8, 10, 12, 10)
        ll.setSpacing(8)

        self._cust_search_timer = QTimer(self)
        self._cust_search_timer.setSingleShot(True)
        self._cust_search_timer.setInterval(120)
        self._cust_search_timer.timeout.connect(self._render_list)
        self.search_in = QLineEdit()
        self.search_in.setPlaceholderText("Search name or phone…")
        self.search_in.textChanged.connect(lambda _: self._cust_search_timer.start())
        ll.addWidget(self.search_in)

        chip_row = QHBoxLayout()
        chip_row.setSpacing(4)
        for key, lbl in (
            ("all", "All"),
            ("due", "Pending Dues"),
            ("limit", "Has Limit"),
            ("exceeded", "Exceeded"),
            ("inactive", "30d+"),
        ):
            b = QPushButton(lbl)
            b.setCheckable(True)
            b.setChecked(key == "all")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._set_chip(k))
            self._chip_btns[key] = b
            chip_row.addWidget(b)
        ll.addLayout(chip_row)

        sort_row = QHBoxLayout()
        sort_row.addWidget(QLabel("Sort:"))
        self.sort_cb = QComboBox()
        self.sort_cb.addItem("Recent Update", "recent")
        self.sort_cb.addItem("Highest Due", "due")
        self.sort_cb.addItem("Most Spend", "spend")
        self.sort_cb.addItem("Name A–Z", "name")
        self.sort_cb.currentIndexChanged.connect(lambda _: self._render_list())
        sort_row.addWidget(self.sort_cb, 1)
        ll.addLayout(sort_row)

        self.list_scroll = QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.list_body = QWidget()
        self.list_lay = QVBoxLayout(self.list_body)
        self.list_lay.setContentsMargins(0, 2, 4, 2)
        self.list_lay.setSpacing(7)
        self.list_lay.addStretch()
        self.list_scroll.setWidget(self.list_body)
        ll.addWidget(self.list_scroll, 1)
        splitter.addWidget(left)

        # ── Right Detail Panel ───────────────────────────────────────────────
        right = QFrame()
        right.setObjectName("FlatPaneAlt")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 12, 14, 12)
        rl.setSpacing(10)

        self.empty_lbl = QLabel("No Customer Selected\n\nSelect any customer from the list on the left to inspect their ledger, past bills, or update credit limit.")
        self.empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_lbl.setWordWrap(True)
        self.empty_lbl.setStyleSheet("font-size: 13px; color: #64748B; padding: 40px;")
        rl.addWidget(self.empty_lbl, 1)

        self.detail_wrap = QWidget()
        dl = QVBoxLayout(self.detail_wrap)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(10)

        # Customer Header
        dh = QHBoxLayout()
        info_v = QVBoxLayout()
        info_v.setSpacing(1)
        self.d_name = QLabel("—")
        self.d_name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.d_name.setStyleSheet("font-size: 16px; font-weight: 800;")
        self.d_meta = QLabel("—")
        self.d_meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.d_meta.setStyleSheet("font-size: 12px; color: #64748B;")
        info_v.addWidget(self.d_name)
        info_v.addWidget(self.d_meta)
        dh.addLayout(info_v, 1)
        dh.addWidget(make_btn("Collect Payment", "SuccessBtn", self._collect, icon_name="cash"))
        dh.addWidget(make_btn("+ Opening Bal", "", self._add_opening_bal))
        dh.addWidget(make_btn("Edit Profile", "", self._edit))
        dh.addWidget(make_btn("Print Statement", "", self._print_statement, icon_name="printer"))
        dh.addWidget(make_btn("Passbook PDF", "", self._open_pdf))
        dl.addLayout(dh)

        # Inline stats + quick credit limit update
        ds = QHBoxLayout()
        ds.setSpacing(8)
        self.d_due = _StatBox("Pending Due", "₹0.00", "", "#DC2626")
        self.d_avail = _StatBox("Available Credit", "—", "", "#16A34A")
        self.d_spend = _StatBox("Lifetime Spend", "₹0.00", "")
        ds.addWidget(self.d_due, 1)
        ds.addWidget(self.d_avail, 1)
        ds.addWidget(self.d_spend, 1)
        dl.addLayout(ds)

        lim_bar = QHBoxLayout()
        lim_bar.setSpacing(8)
        lim_bar.addWidget(QLabel("Quick Credit Limit:"))
        self.quick_unlim_cb = QCheckBox("Unlimited")
        self.quick_unlim_cb.toggled.connect(lambda on: self.quick_lim_in.setEnabled(not on))
        lim_bar.addWidget(self.quick_unlim_cb)
        self.quick_lim_in = QDoubleSpinBox()
        self.quick_lim_in.setRange(0, 9999999)
        self.quick_lim_in.setDecimals(2)
        self.quick_lim_in.setPrefix("₹")
        self.quick_lim_in.setMinimumWidth(140)
        lim_bar.addWidget(self.quick_lim_in)
        self.quick_lim_btn = make_btn("Update Limit", "PrimaryBtn", self._save_quick_limit)
        lim_bar.addWidget(self.quick_lim_btn)
        lim_bar.addStretch()
        dl.addLayout(lim_bar)

        # Tabs: Ledger + Past Bills
        self.d_tabs = QTabWidget()
        ledger_w = QWidget()
        ll_tab = QVBoxLayout(ledger_w)
        ll_tab.setContentsMargins(6, 6, 6, 6)
        ll_tab.setSpacing(6)
        lb = QHBoxLayout()
        lb.addWidget(QLabel("Select any entry to transfer a mistaken bill to the right customer or undo it."))
        lb.addStretch()
        lb.addWidget(make_btn("Undo / Fix Entry", "DangerBtn", self._fix_selected_ledger_entry, icon_name="refresh"))
        ll_tab.addLayout(lb)
        self.ledger_tbl = make_table(["Date", "Type", "Order / Ref", "Description", "Amount"], stretch_cols=[3], row_height=32)
        self.ledger_tbl.doubleClicked.connect(lambda _: self._fix_selected_ledger_entry())
        ll_tab.addWidget(self.ledger_tbl, 1)
        self.d_tabs.addTab(ledger_w, "Pay Later Ledger")

        orders_w = QWidget()
        ol = QVBoxLayout(orders_w)
        ol.setContentsMargins(6, 6, 6, 6)
        ol.setSpacing(6)
        ob = QHBoxLayout()
        ob.addWidget(QLabel("Double-click any bill to reprint at frozen purchase-time prices."))
        ob.addStretch()
        ob.addWidget(make_btn("Reprint Selected Bill", "PrimaryBtn", self._reprint_selected, icon_name="printer"))
        ol.addLayout(ob)
        self.orders_tbl = make_table(["Invoice #", "Date", "Payment", "Status", "Total"], stretch_cols=[0], row_height=32)
        self.orders_tbl.doubleClicked.connect(lambda _: self._reprint_selected())
        ol.addWidget(self.orders_tbl, 1)
        self.d_tabs.addTab(orders_w, "Past Bills (Frozen Prices)")
        dl.addWidget(self.d_tabs, 1)

        self.detail_wrap.setVisible(False)
        rl.addWidget(self.detail_wrap, 1)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        self._style_chips()
        self._credit_tab = credit_tab
        self.main_tabs.addTab(credit_tab, "Credit && Limits")

        # ── Tab 2: Walk-in & POS Customers Directory ─────────────────────────
        wi_tab = QWidget()
        wi_lay = QVBoxLayout(wi_tab)
        wi_lay.setContentsMargins(6, 10, 6, 4)
        wi_lay.setSpacing(10)

        wkr = QHBoxLayout()
        wkr.setSpacing(8)
        self.wi_k_total = _StatBox("Total Walk-in Orders", "0", "POS bills")
        self.wi_k_phone = _StatBox("Phone Captured", "0", "On this page", "#16A34A")
        self.wi_k_rev = _StatBox("Page Revenue", "₹0.00", "Net billed", "#16A34A")
        self.wi_k_pl = _StatBox("Pay Later Credit", "0", "On this page", "#D97706")
        for c in (self.wi_k_total, self.wi_k_phone, self.wi_k_rev, self.wi_k_pl):
            wkr.addWidget(c, 1)
        wi_lay.addLayout(wkr)

        wf = QHBoxLayout()
        wf.setSpacing(8)
        self._wi_search_timer = QTimer(self)
        self._wi_search_timer.setSingleShot(True)
        self._wi_search_timer.setInterval(120)
        self._wi_search_timer.timeout.connect(self._render_walkins)
        self.wi_search = QLineEdit()
        self.wi_search.setPlaceholderText("Search by phone number, customer name, or order ID…")
        self.wi_search.returnPressed.connect(lambda: self._go_wi_page(1))
        self.wi_search.textChanged.connect(lambda _: self._wi_search_timer.start())
        self.wi_phone_only = QCheckBox("Phone Captured Only")
        self.wi_phone_only.toggled.connect(lambda _: self._render_walkins())
        wf.addWidget(self.wi_search, 1)
        wf.addWidget(self.wi_phone_only)
        wf.addWidget(make_btn("Find", "PrimaryBtn", lambda: self._go_wi_page(1)))
        wf.addWidget(make_btn("Reprint Bill", "", self._reprint_walkin, icon_name="printer"))
        wf.addWidget(make_btn("Export CSV…", "", self._export_walkins_csv))
        wi_lay.addLayout(wf)

        self.wi_tbl = make_table(
            ["Customer", "Phone", "Order ID", "Invoice #", "Amount", "Discount", "Payment", "Billing Date & Time"],
            stretch_cols=[0, 3],
            row_height=34,
        )
        self.wi_tbl.doubleClicked.connect(lambda _: self._reprint_walkin())
        wi_lay.addWidget(self.wi_tbl, 1)

        wpb = QHBoxLayout()
        self.wi_info_lbl = QLabel("Showing 0 entries")
        self.wi_info_lbl.setStyleSheet("font-size: 12px; color: #64748B;")
        wpb.addWidget(self.wi_info_lbl)
        wpb.addStretch()
        wpb.addWidget(QLabel("Rows:"))
        self.wi_size_cb = QComboBox()
        for n in ("25", "50", "100"):
            self.wi_size_cb.addItem(n, int(n))
        self.wi_size_cb.currentIndexChanged.connect(lambda _: self._go_wi_page(1))
        wpb.addWidget(self.wi_size_cb)
        self.wi_prev = make_btn("‹ Prev", "", lambda: self._go_wi_page(self._wi_page - 1))
        self.wi_page_lbl = QLabel("Page 1 of 1")
        self.wi_page_lbl.setStyleSheet("font-size: 12px; font-weight: 700; padding: 0 8px;")
        self.wi_next = make_btn("Next ›", "", lambda: self._go_wi_page(self._wi_page + 1))
        wpb.addWidget(self.wi_prev)
        wpb.addWidget(self.wi_page_lbl)
        wpb.addWidget(self.wi_next)
        wi_lay.addLayout(wpb)
        self.main_tabs.addTab(wi_tab, "Walk-in && POS Customers")
        self._apply_feature_flags()
        subscribe_settings_change(self._apply_feature_flags)

    def _apply_feature_flags(self):
        feats = resolve_features()
        pl_on = bool(feats.get("pay_later_credit", True))
        idx = self.main_tabs.indexOf(self._credit_tab)
        if idx >= 0:
            self.main_tabs.setTabVisible(idx, pl_on)
        if not self.main_tabs.isTabVisible(self.main_tabs.currentIndex()):
            self.main_tabs.setCurrentIndex(1)

    def _style_chips(self):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        for k, b in self._chip_btns.items():
            active = k == self._active_chip
            if active:
                b.setStyleSheet("QPushButton { background: #16A34A; color: #FFFFFF; border: 1px solid #15803D; border-radius: 6px; padding: 4px 8px; font-size: 11px; font-weight: 700; }")
            else:
                bg = "#17253D" if dark else "#F1F5F9"
                fg = "#CBD5E1" if dark else "#334155"
                bd = "#24344F" if dark else "#CBD5E1"
                b.setStyleSheet(f"QPushButton {{ background: {bg}; color: {fg}; border: 1px solid {bd}; border-radius: 6px; padding: 4px 8px; font-size: 11px; font-weight: 600; }}")

    def _set_chip(self, key: str):
        self._active_chip = key
        for k, b in self._chip_btns.items():
            b.setChecked(k == key)
        self._style_chips()
        self._render_list()

    def on_show(self):
        self._apply_feature_flags()
        sid = load_config().get("active_store_id")
        if sid:
            run_async(api.get, on_success=lambda d: setattr(self, "_active_store", d if isinstance(d, dict) else {}), on_error=lambda _: None, path=f"/admin/stores/{sid}/")
        run_async(api.get, on_success=self._on_loaded, on_error=lambda m: show_error(self, "Customers Error", m), path="/orders/pos_customers/", params={"page_size": 300})
        run_async(api.get, on_success=self._on_stats, on_error=lambda _: None, path="/orders/pos_customers/stats/", params={"store_id": sid} if sid else None)
        self._load_walkins()

    def _go_wi_page(self, page: int):
        self._wi_page = max(1, min(max(1, self._wi_pages), page))
        self._load_walkins()

    def _load_walkins(self):
        sid = load_config().get("active_store_id")
        params: dict = {
            "page": self._wi_page,
            "page_size": int(self.wi_size_cb.currentData() or 25),
            "order_type": "OFFLINE",
        }
        if sid:
            params["store"] = sid
        q = self.wi_search.text().strip()
        if q:
            params["search"] = q.lstrip("#")
        run_async(api.get, on_success=self._on_walkins, on_error=lambda _: None, path="/admin/orders/", params=params)

    def _on_walkins(self, data):
        if isinstance(data, dict) and "results" in data:
            self._walkin_rows = list(data.get("results") or [])
            self._wi_total = int(data.get("count") or len(self._walkin_rows))
            self._wi_pages = max(1, int(data.get("total_pages") or 1))
            self._wi_page = int(data.get("current_page") or self._wi_page)
        else:
            self._walkin_rows = unwrap_list(data)
            self._wi_total = len(self._walkin_rows)
            self._wi_pages = 1
            self._wi_page = 1
        self._render_walkins()

    def _render_walkins(self):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        green = "#4ADE80" if dark else "#15803D"
        amber = "#FBBF24" if dark else "#B45309"
        q = self.wi_search.text().strip().lstrip("#").lower()
        phone_only = self.wi_phone_only.isChecked()
        rows = []
        for o in self._walkin_rows:
            nm = str(o.get("customer_name") or o.get("user_name") or "Walk-in Customer")
            ph = str(o.get("customer_phone") or o.get("user_phone") or "").strip()
            oid = str(o.get("order_id") or "")
            inv = str(o.get("invoice_number") or "")
            if phone_only and not ph:
                continue
            if q and not (q in nm.lower() or q in ph.lower() or q in oid.lower() or q in inv.lower()):
                continue
            rows.append(o)
        self._walkin_vis = rows
        phone_cnt = 0
        rev_sum = 0.0
        pl_cnt = 0
        self.wi_tbl.setUpdatesEnabled(False)
        try:
            self.wi_tbl.setRowCount(len(rows))
            for i, o in enumerate(rows):
                nm = str(o.get("customer_name") or o.get("user_name") or "Walk-in Customer")
                ph = str(o.get("customer_phone") or o.get("user_phone") or "").strip()
                if ph:
                    phone_cnt += 1
                amt = float(o.get("total_amount") or 0)
                disc = float(o.get("discount_amount") or 0)
                rev_sum += amt
                pm = str(o.get("payment_method") or "—").upper()
                is_pl = pm in ("PAY_LATER", "KHATA", "CREDIT")
                if is_pl:
                    pl_cnt += 1
                pm_disp = "Pay Later" if is_pl else pm
                set_cell(self.wi_tbl, i, 0, nm, bold=(nm != "Walk-in Customer"), user_data=o)
                set_cell(self.wi_tbl, i, 1, ph or "Unspecified", color=None if ph else "#64748B")
                set_cell(self.wi_tbl, i, 2, o.get("order_id") or f"#{o.get('id')}", bold=True)
                set_cell(self.wi_tbl, i, 3, o.get("invoice_number") or "—")
                set_cell(self.wi_tbl, i, 4, fmt_inr(amt), align_right=True, bold=True)
                set_cell(self.wi_tbl, i, 5, f"−{fmt_inr(disc)}" if disc > 0 else "—", align_right=True, color=amber if disc > 0 else "#64748B")
                set_cell(self.wi_tbl, i, 6, pm_disp, bold=is_pl, color=amber if is_pl else None)
                set_cell(self.wi_tbl, i, 7, _fmt_local_dt(o.get("created_at")))
        finally:
            self.wi_tbl.setUpdatesEnabled(True)

        self.wi_k_total.set_data(f"{self._wi_total:,}", "POS bills")
        self.wi_k_phone.set_data(str(phone_cnt), "On this page", green)
        self.wi_k_rev.set_data(fmt_inr(rev_sum), "Net billed", green)
        self.wi_k_pl.set_data(str(pl_cnt), "On this page", amber)
        ps = int(self.wi_size_cb.currentData() or 25)
        start = ((self._wi_page - 1) * ps + 1) if self._wi_total else 0
        end = min(self._wi_total, start + len(self._walkin_rows) - 1) if self._wi_total else 0
        self.wi_info_lbl.setText(f"Showing {start} to {end} of {self._wi_total:,} entries")
        self.wi_page_lbl.setText(f"Page {self._wi_page} of {self._wi_pages}")
        self.wi_prev.setEnabled(self._wi_page > 1)
        self.wi_next.setEnabled(self._wi_page < self._wi_pages)

    def _reprint_walkin(self):
        from ..widgets.receipt_dialog import ReceiptDialog
        row = self.wi_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Bill", "Select a walk-in billing row first.")
            return
        o = self.wi_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        oid = o.get("id")
        if oid:
            run_async(
                api.get,
                on_success=lambda full: ReceiptDialog(self, full if isinstance(full, dict) else o, store=self._active_store, is_reprint=True).exec(),
                on_error=lambda _: ReceiptDialog(self, o, store=self._active_store, is_reprint=True).exec(),
                path=f"/admin/orders/{oid}/",
            )

    def _export_walkins_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Walk-in Customers CSV", "finovapos_walkin_customers.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["Customer", "Phone", "Order ID", "Invoice #", "Amount", "Discount", "Payment", "Date"])
                for o in self._walkin_vis:
                    w.writerow([
                        o.get("customer_name") or "Walk-in Customer",
                        o.get("customer_phone") or "Unspecified",
                        o.get("order_id") or "",
                        o.get("invoice_number") or "",
                        o.get("total_amount") or 0,
                        o.get("discount_amount") or 0,
                        o.get("payment_method") or "",
                        str(o.get("created_at") or "")[:19].replace("T", " "),
                    ])
            show_info(self, "Exported", f"CSV saved to:\n{path}")
        except Exception as exc:
            show_error(self, "Export Error", str(exc))

    def _on_stats(self, d):
        if isinstance(d, dict):
            self._stats = d
            self._refresh_kpis()

    def _on_loaded(self, data):
        self.customers = unwrap_list(data)
        self._refresh_kpis()
        self._render_list()
        if self._selected_cust:
            match = next((c for c in self.customers if c.get("id") == self._selected_cust.get("id")), None)
            if match:
                self._select_customer(match)

    def _refresh_kpis(self):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        sum_due = sum(float(c.get("total_due") or 0) for c in self.customers)
        with_due = sum(1 for c in self.customers if float(c.get("total_due") or 0) > 0)
        sum_lim = sum(float(c.get("credit_limit") or 0) for c in self.customers if c.get("credit_limit") is not None)
        with_lim = sum(1 for c in self.customers if c.get("credit_limit") is not None)
        exceeded = sum(1 for c in self.customers if c.get("is_credit_exceeded"))

        st = self._stats or {}
        mkt_due = max(sum_due, float(st.get("total_outstanding_due") or 0))
        due_cnt = max(with_due, int(st.get("customers_with_due_count") or 0))
        tot_lim = max(sum_lim, float(st.get("total_credit_limit_extended") or 0))
        lim_cnt = max(with_lim, int(st.get("customers_with_limit_count") or 0))

        self.k_due.set_data(fmt_inr(mkt_due), f"Pending Accounts: {due_cnt}", "#F87171" if dark else "#DC2626")
        self.k_limit.set_data(fmt_inr(tot_lim), f"Limits Assigned: {lim_cnt}")
        self.k_coll.set_data(fmt_inr(st.get("today_collections") or 0), "Collected Today", "#4ADE80" if dark else "#15803D")
        self.k_credit_sales.set_data(fmt_inr(st.get("today_credit_sales") or 0), "POS Pay Later", "#FBBF24" if dark else "#D97706")
        self.k_count.set_data(str(len(self.customers)), f"Limit Exceeded: {exceeded}")
        ag = st.get("aging") or {}
        if isinstance(ag, dict) and hasattr(self, "aging_bar"):
            b1 = ag.get("d0_7") or {}
            b2 = ag.get("d8_30") or {}
            b3 = ag.get("d31_60") or {}
            b4 = ag.get("d60_plus") or {}
            self.aging_bar.setText(
                f"AR Aging (FIFO Unpaid):   "
                f"0–7d: {fmt_inr(b1.get('amount') or 0)} ({int(b1.get('count') or 0)})   ·   "
                f"8–30d: {fmt_inr(b2.get('amount') or 0)} ({int(b2.get('count') or 0)})   ·   "
                f"31–60d: {fmt_inr(b3.get('amount') or 0)} ({int(b3.get('count') or 0)})   ·   "
                f"60d+: {fmt_inr(b4.get('amount') or 0)} ({int(b4.get('count') or 0)})"
            )

    def _render_list(self):
        q = self.search_in.text().strip().lower()
        rows = []
        for c in self.customers:
            if q and q not in str(c.get("name") or "").lower() and q not in str(c.get("phone") or "").lower():
                continue
            due = float(c.get("total_due") or 0)
            lim = c.get("credit_limit")
            days = c.get("days_since_last_order")
            if self._active_chip == "due" and due <= 0:
                continue
            if self._active_chip == "limit" and lim is None:
                continue
            if self._active_chip == "exceeded" and not c.get("is_credit_exceeded"):
                continue
            if self._active_chip == "inactive" and (days is None or days < 30):
                continue
            rows.append(c)

        sort_key = self.sort_cb.currentData() or "recent"
        if sort_key == "due":
            rows.sort(key=lambda c: float(c.get("total_due") or 0), reverse=True)
        elif sort_key == "spend":
            rows.sort(key=lambda c: float(c.get("lifetime_eligible_spend") or c.get("pos_total_spent") or 0), reverse=True)
        elif sort_key == "name":
            rows.sort(key=lambda c: str(c.get("name") or "").lower())
        else:
            rows.sort(key=lambda c: str(c.get("updated_at") or ""), reverse=True)

        # Update chip count for All
        self._chip_btns["all"].setText(f"All ({len(self.customers)})")

        # Clear cards cleanly (hide + detach immediately to prevent Qt ghost overlap)
        while self.list_lay.count() > 1:
            item = self.list_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        sel_id = self._selected_cust.get("id") if self._selected_cust else None
        for idx, c in enumerate(rows):
            card = _CustomerCard(c, selected=(c.get("id") == sel_id))
            card.clicked.connect(self._select_customer)
            self.list_lay.insertWidget(idx, card)

    def _select_customer(self, cust: dict):
        dark = (load_config().get("theme") or "dark").lower() == "dark"
        self._selected_cust = cust
        self.empty_lbl.setVisible(False)
        self.detail_wrap.setVisible(True)
        self._render_list()

        due = float(cust.get("total_due") or 0)
        lim = cust.get("credit_limit")
        avail = cust.get("available_credit")
        spend = float(cust.get("lifetime_eligible_spend") or cust.get("pos_total_spent") or 0)

        self.d_name.setText(str(cust.get("name") or "Customer"))
        parts = [str(cust.get("phone") or "—")]
        if cust.get("address"):
            parts.append(str(cust["address"]))
        if cust.get("notes"):
            parts.append(str(cust["notes"]))
        self.d_meta.setText("  ·  ".join(parts))

        self.d_due.set_data(fmt_inr(due), "Limit exceeded" if cust.get("is_credit_exceeded") else ("Pending" if due > 0 else "Settled"), "#F87171" if dark and due > 0 else ("#DC2626" if due > 0 else ("#4ADE80" if dark else "#15803D")))
        self.d_avail.set_data(fmt_inr(avail) if avail is not None else "Unlimited", f"Limit: {fmt_inr(lim, 0)}" if lim is not None else "No credit cap", "#4ADE80" if dark else "#15803D")
        self.d_spend.set_data(fmt_inr(spend, 0), f"{int(cust.get('pos_bills_count') or cust.get('orders_count') or 0)} bills")
        is_unlim = lim is None
        self.quick_unlim_cb.blockSignals(True)
        self.quick_unlim_cb.setChecked(is_unlim)
        self.quick_unlim_cb.blockSignals(False)
        self.quick_lim_in.setEnabled(not is_unlim)
        self.quick_lim_in.setValue(float(lim or 0))

        cid = cust.get("id")
        self._select_seq += 1
        seq = self._select_seq
        if cid:
            run_async(api.get, on_success=lambda d, s=seq: self._on_ledger(d, s), on_error=lambda _: None, path=f"/orders/pos_customers/{cid}/ledger/")
            run_async(api.get, on_success=lambda d, s=seq: self._on_orders(d, s), on_error=lambda _: None, path=f"/orders/pos_customers/{cid}/orders/")

    def _on_ledger(self, data, seq: int | None = None):
        if seq is not None and seq != self._select_seq:
            return
        rows = unwrap_list(data)
        self.ledger_tbl.setUpdatesEnabled(False)
        try:
            self.ledger_tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                tp = str(r.get("type") or "").upper()
                set_cell(self.ledger_tbl, i, 0, _fmt_local_dt(r.get("created_at")), user_data=r)
                set_cell(self.ledger_tbl, i, 1, "DEBIT (Bill)" if tp == "DEBIT" else "CREDIT (Paid)", bold=True, color="#DC2626" if tp == "DEBIT" else "#15803D")
                set_cell(self.ledger_tbl, i, 2, str(r.get("order_number") or r.get("invoice_number") or r.get("order") or "—"))
                set_cell(self.ledger_tbl, i, 3, r.get("description") or "—")
                set_cell(self.ledger_tbl, i, 4, fmt_inr(r.get("amount") or 0), align_right=True, bold=True, color="#DC2626" if tp == "DEBIT" else "#15803D")
        finally:
            self.ledger_tbl.setUpdatesEnabled(True)

    def _fix_selected_ledger_entry(self):
        if not self._selected_cust:
            return
        row = self.ledger_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Entry", "Click a Pay Later ledger row first to undo or transfer it.")
            return
        entry = self.ledger_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        if not entry.get("id"):
            return
        tp = str(entry.get("type") or "").upper()
        if tp == "CREDIT":
            if RevertPaymentDialog(self, self._selected_cust, entry).exec():
                self.on_show()
            return
        if FixPayLaterEntryDialog(self, self._selected_cust, entry, self.customers).exec():
            self.on_show()

    def _on_orders(self, data, seq: int | None = None):
        if seq is not None and seq != self._select_seq:
            return
        rows = unwrap_list(data)
        self.orders_tbl.setRowCount(len(rows))
        for i, o in enumerate(rows):
            inv = o.get("invoice_number") or o.get("order_id") or f"#{o.get('id')}"
            set_cell(self.orders_tbl, i, 0, inv, bold=True, user_data=o)
            set_cell(self.orders_tbl, i, 1, _fmt_local_dt(o.get("created_at")))
            set_cell(self.orders_tbl, i, 2, o.get("payment_method") or "—")
            set_cell(self.orders_tbl, i, 3, o.get("status") or "—")
            set_cell(self.orders_tbl, i, 4, fmt_inr(o.get("total_amount") or 0), align_right=True, bold=True)

    def _save_quick_limit(self):
        if not self._selected_cust:
            return
        unlim = self.quick_unlim_cb.isChecked()
        val = round(float(self.quick_lim_in.value()), 2)
        payload = {"credit_limit": None if unlim else val}
        self.quick_lim_btn.setEnabled(False)
        run_async(
            api.patch,
            on_success=lambda _: (
                self.quick_lim_btn.setEnabled(True),
                show_info(self, "Limit Updated", f"Credit limit updated to {'Unlimited' if unlim else fmt_inr(val)}."),
                self.on_show(),
            ),
            on_error=lambda m: (self.quick_lim_btn.setEnabled(True), show_error(self, "Update Failed", m)),
            path=f"/orders/pos_customers/{self._selected_cust['id']}/set_credit_limit/",
            json_body=payload,
        )

    def _reprint_selected(self):
        from ..widgets.receipt_dialog import ReceiptDialog
        row = self.orders_tbl.currentRow()
        if row < 0:
            show_info(self, "Select Bill", "Select a past bill row to reprint.")
            return
        o = self.orders_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole) or {}
        oid = o.get("id")
        if oid:
            run_async(
                api.get,
                on_success=lambda full: ReceiptDialog(self, full if isinstance(full, dict) else o, store=self._active_store, is_reprint=True).exec(),
                on_error=lambda _: ReceiptDialog(self, o, store=self._active_store, is_reprint=True).exec(),
                path=f"/admin/orders/{oid}/",
            )

    def _print_statement(self):
        if not self._selected_cust:
            return
        from ..document_printer import open_customer_statement_dialog
        raw_rows = []
        for i in range(self.ledger_tbl.rowCount()):
            it0 = self.ledger_tbl.item(i, 0)
            raw = it0.data(Qt.ItemDataRole.UserRole) if it0 else None
            if isinstance(raw, dict):
                raw_rows.append(raw)
        # Compute chronological running balance oldest -> newest cleanly
        chron = list(reversed(raw_rows))
        running = 0.0
        ledger_rows = []
        for raw in chron:
            tp = str(raw.get("entry_type") or raw.get("type") or "").upper()
            amt = float(raw.get("amount") or 0)
            running = round(running + amt if tp == "DEBIT" else running - amt, 2)
            ledger_rows.append({
                "created_at": raw.get("created_at") or "",
                "entry_type": "DEBIT (Bill)" if tp == "DEBIT" else "CREDIT (Paid)",
                "reference": str(raw.get("order_number") or raw.get("invoice_number") or raw.get("description") or "—"),
                "amount": amt,
                "balance_after": raw.get("balance_after") if raw.get("balance_after") is not None else running,
            })
        open_customer_statement_dialog(self._selected_cust, ledger_rows, store=self._active_store, parent=self)

    def _print_payment_receipt(self):
        if not self._selected_cust:
            show_info(self, "Select Customer", "Select a Pay Later customer first.")
            return
        from ..document_printer import open_payment_receipt_dialog
        row = self.ledger_tbl.currentRow()
        pay = None
        if row >= 0:
            raw = self.ledger_tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
            if isinstance(raw, dict) and str(raw.get("type") or raw.get("entry_type") or "").upper() == "CREDIT":
                pay = raw
        if not pay:
            # Find most recent CREDIT entry automatically
            for i in range(self.ledger_tbl.rowCount()):
                raw = self.ledger_tbl.item(i, 0).data(Qt.ItemDataRole.UserRole)
                if isinstance(raw, dict) and str(raw.get("type") or raw.get("entry_type") or "").upper() == "CREDIT":
                    pay = raw
                    break
        if not pay:
            show_info(self, "No Payment Found", "Select or record a Pay Later payment (CREDIT) entry to print its receipt.")
            return
        cur_due = float(self._selected_cust.get("total_due") or 0)
        amt = float(pay.get("amount") or 0)
        open_payment_receipt_dialog(
            self._selected_cust,
            {
                "ledger_id": pay.get("id") or "RCP",
                "created_at": pay.get("created_at"),
                "payment_method": pay.get("payment_method") or "CASH",
                "reference": pay.get("reference") or "—",
                "amount": amt,
                "previous_due": round(cur_due + amt, 2),
                "new_due": cur_due,
                "notes": pay.get("notes") or pay.get("description") or "",
            },
            store=self._active_store,
            parent=self,
        )

    def _bulk_set_credit_limit(self):
        from ..widgets.common import prompt_text
        val_s, ok = prompt_text(self, "Bulk Credit Limit", "Set credit limit (₹) for ALL Pay Later customers (enter 0 to freeze or 'UNLIMITED'):", text="5000")
        if not ok or not val_s.strip():
            return
        clean = val_s.strip().upper()
        payload = {"credit_limit": None} if clean == "UNLIMITED" else {"credit_limit": max(0.0, float(clean))}
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Bulk Limit Updated", (r or {}).get("message") or "Updated credit limits."), self.on_show()),
            on_error=lambda m: show_error(self, "Bulk Limit Failed", m),
            path="/orders/pos_customers/bulk_set_limit/",
            json_body=payload,
        )

    def _sync_walkins(self):
        run_async(
            api.post,
            on_success=lambda r: (show_info(self, "Walk-ins Synced", (r or {}).get("message") or "Synced walk-in POS customers."), self.on_show()),
            on_error=lambda m: show_error(self, "Sync Failed", m),
            path="/orders/pos_customers/sync_from_orders/",
            json_body={"store_id": load_config().get("active_store_id")},
        )

    def _open_pdf(self):
        if not self._selected_cust:
            return
        cid = self._selected_cust["id"]
        cname = "".join(ch if ch.isalnum() else "_" for ch in str(self._selected_cust.get("name") or "customer")).strip("_") or "customer"

        def dl():
            from pathlib import Path
            from ..config import get_app_data_dir
            data = api.download_bytes(f"/orders/pos_customers/{cid}/passbook_pdf/")
            out_dir = get_app_data_dir() / "exports"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / f"{cname}_Passbook_A4.pdf"
            out_path.write_bytes(data)
            return str(out_path)

        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        run_async(
            dl,
            on_success=lambda p: QDesktopServices.openUrl(QUrl.fromLocalFile(p)),
            on_error=lambda m: show_error(self, "Passbook PDF Failed", m),
        )

    def _reminders_hint(self):
        DueRemindersDialog(self).exec()

    def _export_credit_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export Credit Customers CSV", "finovapos_credit_customers.csv", "CSV Files (*.csv)")
        if not path:
            return
        sid = load_config().get("active_store_id")

        def _dl():
            data = api.download_bytes("/orders/pos_customers/export_csv/", params={"store_id": sid} if sid else None)
            with open(path, "wb") as fh:
                fh.write(data)
            return path

        run_async(
            _dl,
            on_success=lambda p: show_info(self, "Exported", f"Credit ledger CSV saved to:\n{p}"),
            on_error=lambda m: show_error(self, "Export Failed", m),
        )

    def _add_opening_bal(self):
        if not self._selected_cust:
            return
        if OpeningBalanceDialog(self, self._selected_cust).exec():
            self.on_show()

    def _add(self):
        if CustomerDialog(self).exec():
            self.on_show()

    def _edit(self):
        if not self._selected_cust:
            return
        if CustomerDialog(self, self._selected_cust).exec():
            self.on_show()

    def _collect(self):
        if not self._selected_cust:
            return
        if CollectPaymentDialog(self, self._selected_cust).exec():
            self.on_show()
