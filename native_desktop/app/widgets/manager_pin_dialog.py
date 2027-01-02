"""Reusable Server-Verified Manager Override PIN Modal for POS, Returns, Voids, Inventory & Cash Drawer."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

from ..api_client import api
from ..config import load_config
from ..workers import run_async
from .common import FreeDialog, make_btn


class ManagerPinDialog(FreeDialog):
    """
    Prompts for a 4-6 digit Manager/Supervisor Override PIN and validates it live
    against POST /accounting/security/verify-pin/, returning a 120s single-use signed
    override_token + approver details on success.
    """

    def __init__(self, parent=None, action_label: str = "Override Action", action_code: str = "ANY", default_reason: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Manager Override PIN Required")
        self.setMinimumWidth(400)
        self.action_code = str(action_code or "ANY").upper()
        self.override_result: dict | None = None
        self._verifying = False

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        hdr = QLabel(f"Manager Approval Required")
        hdr.setStyleSheet("font-size: 16px; font-weight: 800; color: #F8FAFC;")
        root.addWidget(hdr)

        sub = QLabel(f"Action: {action_label}\nEnter a Store Supervisor, Manager, or Admin PIN to authorize.")
        sub.setWordWrap(True)
        sub.setStyleSheet("font-size: 12.5px; color: #94A3B8;")
        root.addWidget(sub)

        pin_lbl = QLabel("Manager Override PIN (4–6 digits)")
        pin_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #CBD5E1;")
        root.addWidget(pin_lbl)

        self.pin_in = QLineEdit()
        self.pin_in.setEchoMode(QLineEdit.EchoMode.Password)
        self.pin_in.setMaxLength(6)
        self.pin_in.setPlaceholderText("Enter 4–6 digit PIN…")
        self.pin_in.returnPressed.connect(self._verify)
        root.addWidget(self.pin_in)

        rsn_lbl = QLabel("Reason (recorded in Audit Log)")
        rsn_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #CBD5E1;")
        root.addWidget(rsn_lbl)

        self.reason_in = QLineEdit(default_reason or action_label)
        self.reason_in.setPlaceholderText("Short reason for manager approval…")
        self.reason_in.returnPressed.connect(self._verify)
        root.addWidget(self.reason_in)

        self.err_lbl = QLabel("")
        self.err_lbl.setWordWrap(True)
        self.err_lbl.setStyleSheet("font-size: 12px; color: #F87171; font-weight: 600;")
        self.err_lbl.hide()
        root.addWidget(self.err_lbl)

        btns = QHBoxLayout()
        btns.addStretch()
        self.cancel_btn = make_btn("Cancel", "SecondaryBtn", self.reject)
        self.ok_btn = make_btn("Verify && Approve", "SuccessBtn", self._verify)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.ok_btn)
        root.addLayout(btns)

        self.pin_in.setFocus()

    def _verify(self):
        if self._verifying:
            return
        pin = self.pin_in.text().strip()
        if not pin.isdigit() or not (4 <= len(pin) <= 6):
            self.err_lbl.setText("PIN must be 4 to 6 numeric digits.")
            self.err_lbl.show()
            self.pin_in.setFocus()
            return
        reason = self.reason_in.text().strip() or self.action_code
        sid = load_config().get("active_store_id")
        self._verifying = True
        self.ok_btn.setEnabled(False)
        self.ok_btn.setText("Verifying…")
        self.err_lbl.hide()

        def _call():
            return api.post(
                "/accounting/security/verify-pin/",
                {
                    "pin": pin,
                    "reason": reason,
                    "action": self.action_code,
                    **({"store_id": sid} if sid else {}),
                },
            )

        def _ok(res):
            self._verifying = False
            self.ok_btn.setEnabled(True)
            self.ok_btn.setText("Verify & Approve")
            if isinstance(res, dict) and res.get("valid"):
                self.override_result = res
                self.accept()
            else:
                self.err_lbl.setText(str((res or {}).get("error") or "Invalid Manager PIN."))
                self.err_lbl.show()
                self.pin_in.clear()
                self.pin_in.setFocus()

        def _err(msg):
            self._verifying = False
            self.ok_btn.setEnabled(True)
            self.ok_btn.setText("Verify & Approve")
            self.err_lbl.setText(str(msg or "PIN verification failed."))
            self.err_lbl.show()
            self.pin_in.selectAll()
            self.pin_in.setFocus()

        run_async(_call, on_success=_ok, on_error=_err, parent=self)


def request_manager_pin(parent, action_label: str, action_code: str = "ANY", default_reason: str = "") -> dict | None:
    """
    Show ManagerPinDialog modally. Returns server approval payload
    ({'valid': True, 'approved_by': ..., 'role': ..., 'override_token': ...}) or None if cancelled.
    """
    dlg = ManagerPinDialog(parent, action_label=action_label, action_code=action_code, default_reason=default_reason)
    if dlg.exec() == FreeDialog.DialogCode.Accepted:
        return dlg.override_result
    return None
