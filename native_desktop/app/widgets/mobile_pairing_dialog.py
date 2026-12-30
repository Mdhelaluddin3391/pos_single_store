"""Desktop Scannable Pairing QR + 6-Digit OTP + Live Online/Last-Seen Paired Devices Manager."""
import io
import json
import socket

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QVBoxLayout,
)

from ..api_client import api
from ..config import load_config
from ..widgets.common import FreeDialog, make_btn, make_table, set_cell, show_error, show_info
from ..workers import run_async


def _lan_api_url() -> str:
    """Resolve LAN-reachable API URL so phones on the same Wi-Fi connect even without internet."""
    cfg_url = str(load_config().get("server_url") or "http://localhost:8010").rstrip("/")
    if "localhost" in cfg_url or "127.0.0.1" in cfg_url:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("10.255.255.255", 1))
            lan_ip = sock.getsockname()[0]
            sock.close()
            if lan_ip and not lan_ip.startswith("127."):
                cfg_url = cfg_url.replace("localhost", lan_ip).replace("127.0.0.1", lan_ip)
        except Exception:
            pass
    return cfg_url if cfg_url.endswith("/api") else f"{cfg_url}/api"


def _make_qr_pixmap(payload_str: str, size: int = 190) -> QPixmap | None:
    try:
        import qrcode
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=6, border=2)
        qr.add_data(payload_str)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#0F172A", back_color="#FFFFFF").convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        qimg = QImage.fromData(buf.getvalue(), "PNG")
        return QPixmap.fromImage(qimg).scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    except Exception:
        return None


def _fmt_ago(ago: int | None) -> str:
    if ago is None:
        return "Never"
    if ago <= 45:
        return "Online"
    if ago < 60:
        return f"{ago}s ago"
    if ago < 3600:
        return f"{ago // 60}m ago"
    return f"{ago // 3600}h ago"


class MobilePairingDialog(FreeDialog):
    """Admin/Manager dialog: scannable Pairing QR (URL+Store+Counter+OTP) + live device heartbeat + Move/Revoke."""

    def __init__(self, parent=None, default_counter: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Mobile POS Scanner Pairing")
        self.setFixedWidth(700)
        self._remaining = 0
        self._devices: list[dict] = []
        self._current_store_name = ""
        self._current_terminal_id = str(load_config().get("terminal_id") or "POS-001").strip().upper()
        self._current_session_id = ""
        self._current_cashier_name = ""

        cfg = load_config()
        cname = (default_counter or cfg.get("terminal_name") or "Counter 1").strip()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel("Pair Phone with This POS Counter")
        hdr.setStyleSheet("font-size: 16px; font-weight: 800; color: #F1F5F9;")
        lay.addWidget(hdr)

        sub = QLabel(
            "Staff signs in with Mobile Number + OTP (1234 in dev mode). "
            "Then scan this Pairing QR inside the Store App to auto-lock Server URL, Store & Counter (1 Phone = 1 Counter)."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("font-size: 12px; color: #94A3B8;")
        lay.addWidget(sub)

        # Counter row (dynamic from Store Settings -> terminal_config['counters'])
        self._store_counters: list[str] = list(cfg.get("store_counters") or []) or [cname]
        if cname not in self._store_counters:
            self._store_counters.insert(0, cname)
        crow = QHBoxLayout()
        crow.addWidget(QLabel("Target Counter:"))
        self.counter_in = QComboBox()
        self.counter_in.setEditable(True)
        for c in self._store_counters:
            self.counter_in.addItem(c)
        self.counter_in.setCurrentText(cname)
        crow.addWidget(self.counter_in, 1)
        self.gen_btn = make_btn("Generate Pairing QR", "PrimaryBtn", self._generate_otp)
        crow.addWidget(self.gen_btn)
        lay.addLayout(crow)

        # QR + Fallback OTP Card
        self.otp_card = QFrame()
        self.otp_card.setStyleSheet(
            "QFrame { background: #0C1420; border: 1px solid #24344F; border-radius: 12px; }"
        )
        card_h = QHBoxLayout(self.otp_card)
        card_h.setContentsMargins(16, 14, 18, 14)
        card_h.setSpacing(18)

        qr_box = QFrame()
        qr_box.setStyleSheet("QFrame { background: #FFFFFF; border-radius: 10px; border: none; }")
        qbl = QVBoxLayout(qr_box)
        qbl.setContentsMargins(8, 8, 8, 8)
        self.qr_lbl = QLabel("Generating QR…")
        self.qr_lbl.setFixedSize(176, 176)
        self.qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_lbl.setStyleSheet("color: #64748B; font-size: 11px; border: none; background: transparent;")
        qbl.addWidget(self.qr_lbl)
        card_h.addWidget(qr_box)

        right_v = QVBoxLayout()
        right_v.setSpacing(6)
        cap = QLabel("MANUAL FALLBACK 6-DIGIT OTP")
        cap.setStyleSheet("font-size: 10.5px; font-weight: 700; color: #64748B; letter-spacing: 0.8px; border: none;")
        right_v.addWidget(cap)
        self.otp_lbl = QLabel("— — —   — — —")
        self.otp_lbl.setStyleSheet(
            "font-size: 32px; font-weight: 900; letter-spacing: 4px; color: #4ADE80; border: none;"
        )
        right_v.addWidget(self.otp_lbl)
        self.url_lbl = QLabel(f"LAN Server: {_lan_api_url()}")
        self.url_lbl.setWordWrap(True)
        self.url_lbl.setStyleSheet("font-size: 11px; color: #93C5FD; border: none;")
        right_v.addWidget(self.url_lbl)
        self.meta_lbl = QLabel("Click 'Generate Pairing QR' to create a single-use code.")
        self.meta_lbl.setWordWrap(True)
        self.meta_lbl.setStyleSheet("font-size: 11.5px; color: #94A3B8; border: none;")
        right_v.addWidget(self.meta_lbl)
        right_v.addStretch()
        card_h.addLayout(right_v, 1)
        lay.addWidget(self.otp_card)

        # Paired devices list with Online/Last Seen + Move Counter + Revoke
        dev_hdr = QHBoxLayout()
        dev_lbl = QLabel("Paired Mobile Devices (1 Phone = 1 Counter Lock)")
        dev_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #E2E8F0;")
        dev_hdr.addWidget(dev_lbl)
        dev_hdr.addStretch()
        dev_hdr.addWidget(make_btn("Move Counter…", "", self._move_selected))
        dev_hdr.addWidget(make_btn("Disconnect Session", "DangerBtn", self._disconnect_session))
        dev_hdr.addWidget(make_btn("Refresh", "", self._load_devices, icon_name="refresh"))
        dev_hdr.addWidget(make_btn("Revoke", "DangerBtn", self._revoke_selected))
        lay.addLayout(dev_hdr)

        self.dev_tbl = make_table(
            ["Employee", "Role", "Counter", "Status", "Device"],
            stretch_cols=[0],
            row_height=34,
        )
        self.dev_tbl.setMinimumHeight(155)
        lay.addWidget(self.dev_tbl)

        bot = QHBoxLayout()
        bot.addStretch()
        bot.addWidget(make_btn("Close", "", self.accept))
        lay.addLayout(bot)

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_tick)

        self._hb_timer = QTimer(self)
        self._hb_timer.setInterval(8000)
        self._hb_timer.timeout.connect(self._load_devices)
        self._hb_timer.start()

        self._load_counters()
        self._load_devices()
        self._generate_otp()

    def _load_counters(self):
        sid = load_config().get("active_store_id")
        if not sid:
            return

        def ok(d):
            raw = (d or {}).get("counters") if isinstance(d, dict) else None
            if isinstance(raw, list) and raw:
                cur = self.counter_in.currentText().strip() or raw[0]
                self._store_counters = [str(c).strip() for c in raw if str(c).strip()]
                self.counter_in.blockSignals(True)
                self.counter_in.clear()
                for c in self._store_counters:
                    self.counter_in.addItem(c)
                if cur in self._store_counters:
                    self.counter_in.setCurrentText(cur)
                elif self._store_counters:
                    self.counter_in.setCurrentText(self._store_counters[0])
                self.counter_in.blockSignals(False)

        run_async(
            api.get,
            on_success=ok,
            on_error=lambda _: None,
            path="/auth/store-app/counters/",
            params={"store_id": sid},
        )

    def _generate_otp(self):
        sid = load_config().get("active_store_id")
        if not sid:
            show_error(self, "No Store", "Select an active store first.")
            return
        cname = self.counter_in.currentText().strip() or "Counter 1"
        self.gen_btn.setEnabled(False)

        def ok(d):
            self.gen_btn.setEnabled(True)
            code = str(d.get("otp") or "")
            eff_counter = str(d.get("counter_name") or cname)
            self._current_store_name = str(d.get("store_name") or "")
            self._current_terminal_id = str(d.get("terminal_id") or self._current_terminal_id or "POS-001")
            self._current_session_id = str(d.get("session_id") or "")
            self._current_cashier_name = str(d.get("cashier_name") or "")
            api_url = _lan_api_url()
            self.url_lbl.setText(
                f"Terminal: {self._current_terminal_id}  ·  Session: {self._current_session_id or '—'}\nLAN Server: {api_url}"
            )
            if len(code) == 6:
                self.otp_lbl.setText(f"{code[:3]}   {code[3:]}")
            else:
                self.otp_lbl.setText(code or "ERROR")

            qr_payload = json.dumps({
                "type": "EXIDASH_PAIR",
                "url": api_url,
                "store_id": int(sid),
                "terminal_id": self._current_terminal_id,
                "session_id": self._current_session_id,
                "cashier_name": self._current_cashier_name,
                "counter": eff_counter,
                "otp": code,
            }, separators=(",", ":"))
            pm = _make_qr_pixmap(qr_payload, size=174)
            if pm:
                self.qr_lbl.setPixmap(pm)
            else:
                self.qr_lbl.setText("QR error")

            self._remaining = int(d.get("ttl_seconds") or 600)
            self._update_meta(eff_counter)
            self._tick_timer.start()

        def err(m):
            self.gen_btn.setEnabled(True)
            show_error(self, "OTP Failed", m)

        run_async(
            api.post,
            on_success=ok,
            on_error=err,
            path="/auth/store-app/generate-pairing-otp/",
            json_body={
                "store_id": sid,
                "counter_name": cname,
                "terminal_id": load_config().get("terminal_id") or "",
                "ttl_minutes": 10,
            },
        )

    def _update_meta(self, counter_name: str = ""):
        if self._remaining <= 0:
            self.otp_lbl.setText("EXPIRED")
            self.otp_lbl.setStyleSheet(
                "font-size: 26px; font-weight: 900; letter-spacing: 3px; color: #F87171; border: none;"
            )
            self.meta_lbl.setText("Code expired. Click 'Generate Pairing QR' for a fresh code.")
            return
        self.otp_lbl.setStyleSheet(
            "font-size: 32px; font-weight: 900; letter-spacing: 4px; color: #4ADE80; border: none;"
        )
        m, s = divmod(self._remaining, 60)
        cn = counter_name or self.counter_in.currentText().strip() or "Counter 1"
        prefix = f"{self._current_store_name} · " if self._current_store_name else ""
        self.meta_lbl.setText(f"{prefix}{cn}  ·  Single-use  ·  Expires in {m:02d}:{s:02d}")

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
            who = str(d.get("name") or d.get("phone") or d.get("email") or "Staff")
            sub = str(d.get("phone") or d.get("email") or "")
            online = bool(d.get("online"))
            status_txt = "● Online" if online else f"○ {_fmt_ago(d.get('last_seen_ago_sec'))}"
            set_cell(self.dev_tbl, i, 0, f"{who} ({sub})" if sub and sub != who else who, bold=True)
            set_cell(self.dev_tbl, i, 1, str(d.get("role") or "—"))
            set_cell(self.dev_tbl, i, 2, str(d.get("counter_name") or "Counter 1"), bold=True, color="#60A5FA")
            set_cell(self.dev_tbl, i, 3, status_txt, bold=True, color="#4ADE80" if online else "#94A3B8")
            set_cell(self.dev_tbl, i, 4, str(d.get("device_name") or "Store Mobile"))

    def _move_selected(self):
        r = self.dev_tbl.currentRow()
        if r < 0 or r >= len(self._devices):
            show_info(self, "Select Device", "Select a paired phone row first.")
            return
        dev = self._devices[r]
        choices = list(self._store_counters) or ["Counter 1"]
        cur = str(dev.get("counter_name") or choices[0])
        if cur not in choices:
            choices.append(cur)
        idx = choices.index(cur)
        target, ok = QInputDialog.getItem(
            self,
            "Move Phone to Counter",
            f"Assign '{dev.get('name') or dev.get('phone')}' to which counter?",
            choices,
            idx,
            False,
        )
        if not ok or not target:
            return
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Moved", f"Phone locked to {target}."), self._load_devices()),
            on_error=lambda m: show_error(self, "Move Failed", m),
            path="/auth/store-app/reassign-device/",
            json_body={"store_id": sid, "device_id": dev.get("device_id"), "counter_name": target},
        )

    def _disconnect_session(self):
        sid = load_config().get("active_store_id")
        if not sid:
            return
        cname = self.counter_in.currentText().strip() or "Counter 1"
        run_async(
            api.post,
            on_success=lambda r: (
                show_info(
                    self,
                    "Session Closed",
                    f"Disconnected {int((r or {}).get('disconnected_devices') or 0)} phone(s) from {cname}.",
                ),
                self._load_devices(),
                self._generate_otp(),
            ),
            on_error=lambda m: show_error(self, "Disconnect Failed", m),
            path="/auth/store-app/close-session/",
            json_body={
                "store_id": sid,
                "terminal_id": self._current_terminal_id,
                "counter_name": cname,
            },
        )

    def _revoke_selected(self):
        r = self.dev_tbl.currentRow()
        if r < 0 or r >= len(self._devices):
            show_info(self, "Select Device", "Select a paired phone row to revoke.")
            return
        dev = self._devices[r]
        sid = load_config().get("active_store_id")
        run_async(
            api.post,
            on_success=lambda _: (show_info(self, "Revoked", f"Unpaired {dev.get('name') or dev.get('phone')}."), self._load_devices()),
            on_error=lambda m: show_error(self, "Revoke Failed", m),
            path="/auth/store-app/revoke-device/",
            json_body={"store_id": sid, "device_id": dev.get("device_id")},
        )

    def closeEvent(self, event):
        self._tick_timer.stop()
        self._hb_timer.stop()
        super().closeEvent(event)
