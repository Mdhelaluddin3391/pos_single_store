"""Desktop 6-Digit Single-Use Pairing OTP Dialog & Paired Devices Manager for ExiDash Store App."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..api_client import api
from ..config import load_config
from ..widgets.common import FreeDialog, make_btn, make_table, set_cell, show_error, show_info
from ..workers import run_async


class MobilePairingDialog(FreeDialog):
    """Admin/Manager dialog to generate a 10-min single-use 6-digit OTP and manage paired phones."""

    def __init__(self, parent=None, default_counter: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Pair Store Mobile App (6-Digit OTP)")
        self.setFixedWidth(560)
        self._remaining = 0
        self._devices: list[dict] = []

        cfg = load_config()
        cname = (default_counter or cfg.get("terminal_name") or "Counter 1").strip()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel("Pair Phone with This POS Counter")
        hdr.setStyleSheet("font-size: 16px; font-weight: 800; color: #F1F5F9;")
        lay.addWidget(hdr)

        sub = QLabel(
            "Generate a single-use 6-digit pairing code. On the employee's Store App, "
            "enter their Team & Roles email and this code to sign in securely (no SMS needed)."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("font-size: 12px; color: #94A3B8;")
        lay.addWidget(sub)

        # Counter row
        crow = QHBoxLayout()
        crow.addWidget(QLabel("Target Counter:"))
        self.counter_in = QLineEdit(cname)
        self.counter_in.setPlaceholderText("e.g. Counter 1, Counter 2")
        crow.addWidget(self.counter_in, 1)
        self.gen_btn = make_btn("Generate 6-Digit OTP", "PrimaryBtn", self._generate_otp)
        crow.addWidget(self.gen_btn)
        lay.addLayout(crow)

        # Big OTP display card
        self.otp_card = QFrame()
        self.otp_card.setStyleSheet(
            "QFrame { background: #0C1420; border: 1px solid #24344F; border-radius: 12px; }"
        )
        ol = QVBoxLayout(self.otp_card)
        ol.setContentsMargins(18, 16, 18, 16)
        ol.setSpacing(4)
        self.otp_lbl = QLabel("— — —   — — —")
        self.otp_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.otp_lbl.setStyleSheet(
            "font-size: 36px; font-weight: 900; letter-spacing: 6px; color: #4ADE80; border: none;"
        )
        ol.addWidget(self.otp_lbl)
        self.meta_lbl = QLabel("Click 'Generate 6-Digit OTP' to create a fresh single-use pairing code.")
        self.meta_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.meta_lbl.setWordWrap(True)
        self.meta_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8; border: none;")
        ol.addWidget(self.meta_lbl)
        lay.addWidget(self.otp_card)

        # Paired devices list
        dev_hdr = QHBoxLayout()
        dev_lbl = QLabel("Paired Mobile Devices")
        dev_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #E2E8F0;")
        dev_hdr.addWidget(dev_lbl)
        dev_hdr.addStretch()
        dev_hdr.addWidget(make_btn("Refresh", "", self._load_devices, icon_name="refresh"))
        dev_hdr.addWidget(make_btn("Revoke Selected", "DangerBtn", self._revoke_selected))
        lay.addLayout(dev_hdr)

        self.dev_tbl = make_table(
            ["Employee", "Role", "Counter", "Device", "Paired At"],
            stretch_cols=[0],
            row_height=30,
        )
        self.dev_tbl.setMinimumHeight(150)
        lay.addWidget(self.dev_tbl)

        bot = QHBoxLayout()
        bot.addStretch()
        bot.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(bot)

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_tick)

        self._load_devices()
        self._generate_otp()

    def _generate_otp(self):
        sid = load_config().get("active_store_id")
        if not sid:
            show_error(self, "No Store", "Select an active store first.")
            return
        cname = self.counter_in.text().strip() or "Counter 1"
        self.gen_btn.setEnabled(False)

        def ok(d):
            self.gen_btn.setEnabled(True)
            code = str(d.get("otp") or "")
            if len(code) == 6:
                self.otp_lbl.setText(f"{code[:3]}   {code[3:]}")
            else:
                self.otp_lbl.setText(code or "ERROR")
            self._remaining = int(d.get("ttl_seconds") or 600)
            self._update_meta(str(d.get("counter_name") or cname), str(d.get("store_name") or ""))
            self._tick_timer.start()

        def err(m):
            self.gen_btn.setEnabled(True)
            show_error(self, "OTP Failed", m)

        run_async(
            api.post,
            on_success=ok,
            on_error=err,
            path="/auth/store-app/generate-pairing-otp/",
            json_body={"store_id": sid, "counter_name": cname, "ttl_minutes": 10},
        )

    def _update_meta(self, counter_name: str = "", store_name: str = ""):
        if self._remaining <= 0:
            self.otp_lbl.setText("EXPIRED")
            self.otp_lbl.setStyleSheet(
                "font-size: 28px; font-weight: 900; letter-spacing: 3px; color: #F87171; border: none;"
            )
            self.meta_lbl.setText("Code expired. Click 'Generate 6-Digit OTP' for a new code.")
            return
        self.otp_lbl.setStyleSheet(
            "font-size: 36px; font-weight: 900; letter-spacing: 6px; color: #4ADE80; border: none;"
        )
        m, s = divmod(self._remaining, 60)
        cn = counter_name or self.counter_in.text().strip() or "Counter 1"
        prefix = f"{store_name} · " if store_name else ""
        self.meta_lbl.setText(f"{prefix}Paired Counter: {cn}  ·  Single-use  ·  Expires in {m:02d}:{s:02d}")

    def _on_tick(self):
        self._remaining = max(0, self._remaining - 1)
        self._update_meta()
        if self._remaining <= 0:
            self._tick_timer.stop()

    def _load_devices(self):
        sid = load_config().get("active_store_id")
        if not sid:
            return
        run_async(
            api.get,
            on_success=self._on_devices,
            on_error=lambda _: None,
            path="/auth/store-app/paired-devices/",
            params={"store_id": sid},
        )

    def _on_devices(self, data):
        rows = (data or {}).get("devices") if isinstance(data, dict) else []
        self._devices = list(rows or [])
        self.dev_tbl.setRowCount(len(self._devices))
        for i, d in enumerate(self._devices):
            set_cell(self.dev_tbl, i, 0, f"{d.get('name') or d.get('email')}\n{d.get('email') or ''}", bold=True)
            set_cell(self.dev_tbl, i, 1, str(d.get("role") or "—"))
            set_cell(self.dev_tbl, i, 2, str(d.get("counter_name") or "Counter 1"), bold=True, color="#4ADE80")
            set_cell(self.dev_tbl, i, 3, str(d.get("device_name") or "Store Mobile"))
            set_cell(self.dev_tbl, i, 4, str(d.get("paired_at") or "")[:16].replace("T", " "))

    def _revoke_selected(self):
        r = self.dev_tbl.currentRow()
        if r < 0 or r >= len(self._devices):
            show_info(self, "Select Device", "Select a paired device row to revoke.")
            return
        dev = self._devices[r]
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Revoked", f"Revoked {dev.get('email')}'s device."), self._load_devices()),
            on_error=lambda m: show_error(self, "Revoke Failed", m),
            path="/auth/store-app/revoke-device/",
            json_body={"store_id": sid, "device_id": dev.get("device_id")},
        )

    def closeEvent(self, event):
        self._tick_timer.stop()
        super().closeEvent(event)
