"""Pure native Qt 6 Onboarding & Auth Window:
Welcome Screen · Sign In · Sign Up (with Email OTP) · Forgot Password (OTP Reset) · Server Settings.
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, get_app_icon_path
from ..api_client import api
from ..config import load_config, save_config
from ..widgets.common import FreeDialog, make_btn, show_info
from ..workers import run_async


def _primary_btn(text: str, on_click=None, min_height: int = 40):
    btn = make_btn(text, "PrimaryBtn", on_click)
    btn.setMinimumHeight(min_height)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setStyleSheet(
        "QPushButton { background-color: #16A34A; color: #FFFFFF; border: 1px solid #15803D; "
        "border-radius: 8px; font-weight: 700; font-size: 13px; padding: 8px 16px; }"
        "QPushButton:hover { background-color: #15803D; }"
        "QPushButton:pressed { background-color: #166534; }"
        "QPushButton:disabled { background-color: #17253D; border-color: #24344F; color: #64748B; }"
    )
    return btn


def _secondary_btn(text: str, on_click=None, min_height: int = 38):
    btn = make_btn(text, "", on_click)
    btn.setMinimumHeight(min_height)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setStyleSheet(
        "QPushButton { background-color: #17253D; color: #E2E8F0; border: 1px solid #314669; "
        "border-radius: 8px; font-weight: 600; font-size: 12.5px; padding: 7px 14px; }"
        "QPushButton:hover { background-color: #1F3354; border-color: #475569; }"
        "QPushButton:disabled { background-color: #121D30; color: #64748B; border-color: #24344F; }"
    )
    return btn


def _link_btn(text: str, on_click=None):
    btn = make_btn(text, "LinkBtn", on_click)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setStyleSheet(
        "QPushButton { background: transparent; border: none; color: #60A5FA; "
        "font-size: 12px; font-weight: 600; padding: 2px 4px; }"
        "QPushButton:hover { color: #93C5FD; }"
    )
    return btn


def _alert_label(is_success: bool = False) -> QLabel:
    lbl = QLabel("")
    lbl.setWordWrap(True)
    if is_success:
        lbl.setStyleSheet(
            "background-color: #064E3B; color: #A7F3D0; border: 1px solid #166534; "
            "border-radius: 8px; padding: 8px 10px; font-size: 12px;"
        )
    else:
        lbl.setStyleSheet(
            "background-color: #450A0A; color: #FCA5A5; border: 1px solid #7F1D1D; "
            "border-radius: 8px; padding: 8px 10px; font-size: 12px;"
        )
    lbl.hide()
    return lbl


def _field_lbl(text: str) -> QLabel:
    l = QLabel(text)
    l.setStyleSheet("font-size: 12px; font-weight: 600; color: #CBD5E1; background: transparent;")
    return l


class ServerConfigDialog(FreeDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Server Connection Settings")
        self.setFixedWidth(440)
        cfg = load_config()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(12)

        lbl = QLabel("Connect ExiDash Store POS to your cloud or local server.")
        lbl.setWordWrap(True)
        lbl.setObjectName("MutedLabel")
        lay.addWidget(lbl)

        form = QFormLayout()
        form.setSpacing(10)
        self.url_input = QLineEdit(cfg.get("server_url") or "http://localhost:8010")
        self.url_input.setPlaceholderText("https://api.yourbrand.com")
        form.addRow("Backend URL:", self.url_input)
        lay.addLayout(form)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        lay.addWidget(self.status_lbl)

        row = QHBoxLayout()
        row.addWidget(_secondary_btn("Test Connection", self._test, 34))
        row.addStretch()
        row.addWidget(_secondary_btn("Cancel", self.reject, 34))
        row.addWidget(_primary_btn("Save", self._save, 34))
        lay.addLayout(row)

    def _test(self):
        url = self.url_input.text().strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            self.status_lbl.setText("URL must start with http:// or https://")
            self.status_lbl.setStyleSheet("color: #dc2626; font-size: 12px;")
            return
        self.status_lbl.setText("Testing connection...")
        self.status_lbl.setStyleSheet("color: #94A3B8; font-size: 12px;")

        def _probe():
            import httpx
            base = url if url.endswith("/api") else f"{url}/api"
            try:
                r = httpx.get(f"{base}/core/health/", timeout=5.0, follow_redirects=False)
                if r.status_code < 500:
                    return True
                r2 = httpx.get(f"{base}/health/", timeout=5.0, follow_redirects=False)
                return r2.status_code < 500
            except Exception:
                return False

        def done(ok):
            if ok:
                self.status_lbl.setText("Connected successfully.")
                self.status_lbl.setStyleSheet("color: #4ADE80; font-weight: 600; font-size: 12px;")
            else:
                self.status_lbl.setText("Could not reach server. Verify URL and network.")
                self.status_lbl.setStyleSheet("color: #dc2626; font-size: 12px;")

        run_async(_probe, on_success=done, on_error=lambda _: done(False))

    def _save(self):
        url = self.url_input.text().strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            self.status_lbl.setText("URL must start with http:// or https://")
            self.status_lbl.setStyleSheet("color: #dc2626; font-size: 12px;")
            return
        save_config({"server_url": url})
        self.accept()


class LoginWindow(QDialog):
    authenticated = Signal(dict)

    def __init__(self, parent=None, start_page: str = "welcome"):
        super().__init__(parent)
        self.setWindowTitle("ExiDash Store POS")
        self.setMinimumSize(920, 610)
        self.resize(960, 640)

        self._email_verified_token = ""
        self._verified_email = ""

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Left Brand Panel
        left = QFrame()
        left.setObjectName("LoginLeft")
        left.setFixedWidth(360)
        left.setStyleSheet(
            "QFrame#LoginLeft { background-color: #0B1220; border-right: 1px solid #334155; }"
        )
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(38, 42, 38, 34)
        l_lay.setSpacing(0)

        badge = QLabel()
        badge.setFixedSize(56, 56)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_path = get_app_icon_path()
        if icon_path:
            pm = QPixmap(str(icon_path)).scaled(
                56, 56,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            badge.setPixmap(pm)
            badge.setStyleSheet("background: transparent; border: none;")
        else:
            badge.setText("E")
            badge.setStyleSheet(
                "background-color: #16A34A; color: #FFFFFF; border-radius: 12px; font-size: 24px; font-weight: 800;"
            )
        l_lay.addWidget(badge)
        l_lay.addSpacing(18)

        title = QLabel("ExiDash Store POS")
        title.setStyleSheet("color: #ffffff; font-size: 23px; font-weight: 700;")
        l_lay.addWidget(title)
        l_lay.addSpacing(6)

        tagline = QLabel("Retail Billing & Inventory Software")
        tagline.setStyleSheet("color: #4ADE80; font-size: 12.5px; font-weight: 600;")
        l_lay.addWidget(tagline)
        l_lay.addSpacing(18)

        sub = QLabel(
            "Everything you need to run a modern retail shop — billing counter, "
            "stock control, barcode stickers, suppliers, credit accounts, and daily cash close."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94a3b8; font-size: 12.5px;")
        l_lay.addWidget(sub)
        l_lay.addSpacing(24)

        for heading, desc in (
            ("Fast counter billing", "Barcode scan, loose weights & split payments"),
            ("Thermal printers & labels", "USB & LAN ESC/POS receipts + TSPL/ZPL stickers"),
            ("Offline-ready", "Keeps billing without internet & auto-syncs later"),
            ("30-day free trial", "No card required and zero auto-charge"),
        ):
            hl = QLabel(heading)
            hl.setStyleSheet("color: #f8fafc; font-size: 12.5px; font-weight: 700;")
            dl = QLabel(desc)
            dl.setStyleSheet("color: #94a3b8; font-size: 11.5px;")
            l_lay.addWidget(hl)
            l_lay.addWidget(dl)
            l_lay.addSpacing(12)

        l_lay.addStretch()
        self.server_lbl = QLabel()
        self.server_lbl.setWordWrap(True)
        self.server_lbl.setStyleSheet("color: #64748b; font-size: 11px;")
        l_lay.addWidget(self.server_lbl)
        self._update_server_label()
        root.addWidget(left)

        # Right Stacked Workspace (Welcome / Sign In / Sign Up / Forgot Password)
        right = QFrame()
        right.setObjectName("LoginRight")
        right.setStyleSheet("QFrame#LoginRight { background-color: #0F172A; border: none; }")
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(0, 0, 0, 0)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_welcome_page())   # 0
        self.stack.addWidget(self._build_login_page())     # 1
        self.stack.addWidget(self._build_signup_page())    # 2
        self.stack.addWidget(self._build_forgot_page())    # 3
        r_lay.addWidget(self.stack)
        root.addWidget(right, 1)

        page_map = {"welcome": 0, "login": 1, "signup": 2, "forgot": 3}
        self.stack.setCurrentIndex(page_map.get(start_page, 0))

    def _wrap_card(self, inner_widget: QWidget, max_w: int = 440) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        inner_widget.setStyleSheet("background: transparent;")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(36, 28, 36, 24)
        outer.addStretch()
        row = QHBoxLayout()
        row.addStretch()
        card = QFrame()
        card.setObjectName("LoginCard")
        card.setStyleSheet(
            "QFrame#LoginCard { background-color: #1E293B; border: 1px solid #334155; border-radius: 14px; }"
            "QFrame#LoginCard QLabel { background: transparent; border: none; }"
        )
        card.setMinimumWidth(min(max_w, 400))
        card.setMaximumWidth(max_w + 40)
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(28, 26, 28, 24)
        c_lay.addWidget(inner_widget)
        row.addWidget(card, 1)
        row.addStretch()
        outer.addLayout(row)
        outer.addStretch()

        # Quiet bottom utility bar
        foot = QHBoxLayout()
        foot.addWidget(_link_btn("Server Settings…", self._open_server_cfg))
        foot.addStretch()
        quit_btn = make_btn("Quit", "GhostBtn", self.reject)
        quit_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #94A3B8; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { color: #F1F5F9; }"
        )
        foot.addWidget(quit_btn)
        outer.addLayout(foot)
        return page

    # ── Page 0: Welcome ──────────────────────────────────────────────────────
    def _build_welcome_page(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        chip = QLabel("SINGLE-STORE RETAIL SOFTWARE")
        chip.setStyleSheet(
            "color: #86EFAC; background-color: #0F2B1D; border: 1px solid #166534; "
            "border-radius: 5px; padding: 3px 8px; font-size: 10px; font-weight: 700;"
        )
        chip_row = QHBoxLayout()
        chip_row.addWidget(chip)
        chip_row.addStretch()
        lay.addLayout(chip_row)

        h = QLabel("Welcome to ExiDash")
        h.setStyleSheet("font-size: 24px; font-weight: 800; color: #F8FAFC; background: transparent;")
        lay.addWidget(h)

        desc = QLabel(
            "Set up a brand new store workspace with a 30-day free trial, "
            "or sign in with your existing owner or staff account."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; background: transparent;")
        lay.addWidget(desc)
        lay.addSpacing(10)

        lay.addWidget(_primary_btn("Sign In to Existing Store", lambda: self._go(1), 44))
        lay.addWidget(_secondary_btn("Create New Store Account (Free Trial)", lambda: self._go(2), 42))
        lay.addSpacing(4)

        fp_row = QHBoxLayout()
        fp_row.addStretch()
        fp_row.addWidget(_link_btn("Forgot password?", lambda: self._go(3)))
        fp_row.addStretch()
        lay.addLayout(fp_row)
        return self._wrap_card(box, 420)

    # ── Page 1: Sign In ──────────────────────────────────────────────────────
    def _build_login_page(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        back_row = QHBoxLayout()
        back_row.addWidget(_link_btn("← Welcome", lambda: self._go(0)))
        back_row.addStretch()
        lay.addLayout(back_row)

        h = QLabel("Sign in to your store")
        h.setStyleSheet("font-size: 20px; font-weight: 700; color: #F8FAFC; background: transparent;")
        lay.addWidget(h)
        sub = QLabel("Enter your owner or team member credentials.")
        sub.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        lay.addWidget(sub)

        self.login_err = _alert_label(False)
        lay.addWidget(self.login_err)

        lay.addWidget(_field_lbl("Email or Mobile Number"))
        self.email_input = QLineEdit()
        self.email_input.setPlaceholderText("owner@store.com or 10-digit mobile")
        self.email_input.setMinimumHeight(38)
        self.email_input.returnPressed.connect(self._do_login)
        lay.addWidget(self.email_input)

        pwd_hdr = QHBoxLayout()
        pwd_hdr.addWidget(_field_lbl("Password"))
        pwd_hdr.addStretch()
        pwd_hdr.addWidget(_link_btn("Forgot password?", lambda: self._go(3)))
        lay.addLayout(pwd_hdr)

        pwd_row = QHBoxLayout()
        pwd_row.setSpacing(6)
        self.pass_input = QLineEdit()
        self.pass_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_input.setPlaceholderText("Enter password")
        self.pass_input.setMinimumHeight(38)
        self.pass_input.returnPressed.connect(self._do_login)
        pwd_row.addWidget(self.pass_input, 1)
        self.eye_btn = _secondary_btn("Show", self._toggle_pwd, 38)
        self.eye_btn.setFixedWidth(64)
        pwd_row.addWidget(self.eye_btn)
        lay.addLayout(pwd_row)

        lay.addWidget(_field_lbl("Store Code (optional)"))
        self.code_input = QLineEdit()
        self.code_input.setPlaceholderText("e.g. RS01")
        self.code_input.setMinimumHeight(38)
        self.code_input.returnPressed.connect(self._do_login)
        lay.addWidget(self.code_input)

        lay.addSpacing(6)
        self.login_btn = _primary_btn("Sign In", self._do_login, 42)
        lay.addWidget(self.login_btn)

        sw_row = QHBoxLayout()
        sw_row.addStretch()
        lbl = QLabel("New store?")
        lbl.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        sw_row.addWidget(lbl)
        sw_row.addWidget(_link_btn("Create account", lambda: self._go(2)))
        sw_row.addStretch()
        lay.addLayout(sw_row)
        return self._wrap_card(box, 430)

    # ── Page 2: Sign Up (with Email OTP) ─────────────────────────────────────
    def _build_signup_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        outer = QVBoxLayout(container)
        outer.setContentsMargins(32, 20, 32, 20)

        card = QFrame()
        card.setObjectName("LoginCard")
        card.setStyleSheet(
            "QFrame#LoginCard { background-color: #1E293B; border: 1px solid #334155; border-radius: 14px; }"
            "QFrame#LoginCard QLabel { background: transparent; border: none; }"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(7)

        back_row = QHBoxLayout()
        back_row.addWidget(_link_btn("← Back to Sign In", lambda: self._go(1)))
        back_row.addStretch()
        lay.addLayout(back_row)

        h = QLabel("Create your store account")
        h.setStyleSheet("font-size: 19px; font-weight: 700; color: #F8FAFC; background: transparent;")
        lay.addWidget(h)
        sub = QLabel("Start your 30-day free trial — no card required.")
        sub.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        lay.addWidget(sub)

        self.su_err = _alert_label(False)
        self.su_ok = _alert_label(True)
        lay.addWidget(self.su_err)
        lay.addWidget(self.su_ok)

        r1 = QHBoxLayout()
        c1 = QVBoxLayout(); c1.addWidget(_field_lbl("Business / Shop Name *"))
        self.su_biz = QLineEdit(); self.su_biz.setPlaceholderText("e.g. Sharma Mart")
        c1.addWidget(self.su_biz)
        c2 = QVBoxLayout(); c2.addWidget(_field_lbl("Owner Full Name *"))
        self.su_owner = QLineEdit(); self.su_owner.setPlaceholderText("Full name")
        c2.addWidget(self.su_owner)
        r1.addLayout(c1); r1.addLayout(c2)
        lay.addLayout(r1)

        r2 = QHBoxLayout()
        c3 = QVBoxLayout(); c3.addWidget(_field_lbl("Mobile (10 digits) *"))
        self.su_phone = QLineEdit(); self.su_phone.setPlaceholderText("9876543210")
        c3.addWidget(self.su_phone)
        c4 = QVBoxLayout(); c4.addWidget(_field_lbl("Business Category"))
        self.su_type = QComboBox()
        self.su_type.addItems([
            "GENERAL_GROCERY",
            "SUPERMARKET",
            "PHARMACY",
            "CLOTHING_APPAREL",
            "ELECTRONICS",
        ])
        c4.addWidget(self.su_type)
        r2.addLayout(c3); r2.addLayout(c4)
        lay.addLayout(r2)

        lay.addWidget(_field_lbl("Email Address *"))
        em_row = QHBoxLayout()
        self.su_email = QLineEdit(); self.su_email.setPlaceholderText("owner@example.com")
        em_row.addWidget(self.su_email, 1)
        self.send_otp_btn = _secondary_btn("Send OTP", self._send_signup_otp, 36)
        em_row.addWidget(self.send_otp_btn)
        lay.addLayout(em_row)

        otp_row = QHBoxLayout()
        self.su_otp = QLineEdit(); self.su_otp.setPlaceholderText("6-digit email OTP")
        self.su_otp.setMaxLength(6)
        otp_row.addWidget(self.su_otp, 1)
        self.verify_otp_btn = _secondary_btn("Verify Email", self._verify_signup_otp, 36)
        otp_row.addWidget(self.verify_otp_btn)
        lay.addLayout(otp_row)

        r3 = QHBoxLayout()
        c5 = QVBoxLayout(); c5.addWidget(_field_lbl("City *"))
        self.su_city = QLineEdit(); self.su_city.setPlaceholderText("City")
        c5.addWidget(self.su_city)
        c6 = QVBoxLayout(); c6.addWidget(_field_lbl("State *"))
        self.su_state = QLineEdit(); self.su_state.setPlaceholderText("State")
        c6.addWidget(self.su_state)
        r3.addLayout(c5); r3.addLayout(c6)
        lay.addLayout(r3)

        r4 = QHBoxLayout()
        c7 = QVBoxLayout(); c7.addWidget(_field_lbl("Password *"))
        self.su_pass = QLineEdit(); self.su_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.su_pass.setPlaceholderText("Min 6 characters")
        c7.addWidget(self.su_pass)
        c8 = QVBoxLayout(); c8.addWidget(_field_lbl("Confirm Password *"))
        self.su_pass2 = QLineEdit(); self.su_pass2.setEchoMode(QLineEdit.EchoMode.Password)
        self.su_pass2.setPlaceholderText("Re-enter password")
        c8.addWidget(self.su_pass2)
        r4.addLayout(c7); r4.addLayout(c8)
        lay.addLayout(r4)

        self.su_terms = QCheckBox("I agree to the ExiDash Terms of Service && Privacy Policy")
        self.su_terms.setStyleSheet("font-size: 11.5px; color: #CBD5E1; background: transparent;")
        lay.addWidget(self.su_terms)

        self.su_btn = _primary_btn("Create Store Account & Start Trial", self._do_signup, 40)
        lay.addWidget(self.su_btn)

        outer.addWidget(card)
        outer.addStretch()
        scroll.setWidget(container)
        return scroll

    # ── Page 3: Forgot Password ──────────────────────────────────────────────
    def _build_forgot_page(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        back_row = QHBoxLayout()
        back_row.addWidget(_link_btn("← Back to Sign In", lambda: self._go(1)))
        back_row.addStretch()
        lay.addLayout(back_row)

        h = QLabel("Reset your password")
        h.setStyleSheet("font-size: 20px; font-weight: 700; color: #F8FAFC; background: transparent;")
        lay.addWidget(h)
        sub = QLabel("Enter your registered email to receive a 6-digit verification code.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        lay.addWidget(sub)

        self.fp_err = _alert_label(False)
        self.fp_ok = _alert_label(True)
        lay.addWidget(self.fp_err)
        lay.addWidget(self.fp_ok)

        lay.addWidget(_field_lbl("Registered Email"))
        em_row = QHBoxLayout()
        self.fp_email = QLineEdit(); self.fp_email.setPlaceholderText("owner@store.com")
        em_row.addWidget(self.fp_email, 1)
        self.fp_send_btn = _secondary_btn("Send Code", self._send_forgot_otp, 36)
        em_row.addWidget(self.fp_send_btn)
        lay.addLayout(em_row)

        lay.addWidget(_field_lbl("6-Digit Reset Code"))
        self.fp_otp = QLineEdit(); self.fp_otp.setPlaceholderText("Enter 6-digit code"); self.fp_otp.setMaxLength(6)
        lay.addWidget(self.fp_otp)

        lay.addWidget(_field_lbl("New Password (min 8 characters)"))
        self.fp_pass = QLineEdit(); self.fp_pass.setEchoMode(QLineEdit.EchoMode.Password)
        lay.addWidget(self.fp_pass)

        lay.addWidget(_field_lbl("Confirm New Password"))
        self.fp_pass2 = QLineEdit(); self.fp_pass2.setEchoMode(QLineEdit.EchoMode.Password)
        lay.addWidget(self.fp_pass2)

        lay.addSpacing(4)
        self.fp_btn = _primary_btn("Reset Password", self._confirm_forgot, 40)
        lay.addWidget(self.fp_btn)
        return self._wrap_card(box, 430)

    # ── Navigation & Helpers ─────────────────────────────────────────────────
    def _go(self, idx: int):
        self.stack.setCurrentIndex(idx)
        for lbl in (self.login_err, self.su_err, self.su_ok, self.fp_err, self.fp_ok):
            lbl.hide()
        if idx == 1:
            self.email_input.setFocus()

    def _toggle_pwd(self):
        if self.pass_input.echoMode() == QLineEdit.EchoMode.Password:
            self.pass_input.setEchoMode(QLineEdit.EchoMode.Normal)
            self.eye_btn.setText("Hide")
        else:
            self.pass_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.eye_btn.setText("Show")

    def _update_server_label(self):
        self.server_lbl.setText(f"Server: {load_config().get('server_url', '')}\nVersion {__version__}")

    def _open_server_cfg(self):
        if ServerConfigDialog(self).exec() == QDialog.DialogCode.Accepted:
            self._update_server_label()

    # ── Actions ──────────────────────────────────────────────────────────────
    def _do_login(self):
        email = self.email_input.text().strip()
        pwd = self.pass_input.text()
        code = self.code_input.text().strip()
        if not email or not pwd:
            self.login_err.setText("Please enter both email/mobile and password.")
            self.login_err.show()
            return
        self.login_err.hide()
        self.login_btn.setEnabled(False)
        self.login_btn.setText("Signing in…")

        def on_ok(data):
            self.login_btn.setEnabled(True)
            self.login_btn.setText("Sign In")
            self.authenticated.emit(data)
            self.accept()

        def on_err(msg):
            self.login_btn.setEnabled(True)
            self.login_btn.setText("Sign In")
            self.login_err.setText(msg)
            self.login_err.show()

        run_async(api.login, on_success=on_ok, on_error=on_err, email=email, password=pwd, store_code=code)

    def _send_signup_otp(self):
        email = self.su_email.text().strip().lower()
        if not email or "@" not in email:
            self.su_err.setText("Enter a valid email address first.")
            self.su_err.show()
            return
        self.su_err.hide(); self.su_ok.hide()
        self.send_otp_btn.setEnabled(False)

        def on_ok(data):
            self.send_otp_btn.setEnabled(True)
            dbg = (data or {}).get("debug_otp")
            msg = (data or {}).get("message") or "6-digit OTP sent to your email."
            if dbg:
                self.su_otp.setText(str(dbg))
                msg += f"  (Dev code: {dbg})"
            self.su_ok.setText(msg)
            self.su_ok.show()

        def on_err(msg):
            self.send_otp_btn.setEnabled(True)
            self.su_err.setText(msg)
            self.su_err.show()

        run_async(api.post, on_success=on_ok, on_error=on_err, path="/saas/signup/send-email-otp/", json_body={"email": email}, auth=False)

    def _verify_signup_otp(self):
        email = self.su_email.text().strip().lower()
        otp = self.su_otp.text().strip()
        if not email or len(otp) != 6:
            self.su_err.setText("Enter your email and the 6-digit OTP code.")
            self.su_err.show()
            return
        self.su_err.hide(); self.su_ok.hide()
        self.verify_otp_btn.setEnabled(False)

        def on_ok(data):
            self.verify_otp_btn.setEnabled(True)
            tok = (data or {}).get("email_verification_token") or (data or {}).get("verification_token") or ""
            if tok:
                self._email_verified_token = tok
                self._verified_email = email
                self.su_ok.setText("Email verified! Complete the form to activate your 30-day free trial.")
                self.su_ok.show()
            else:
                self.su_err.setText("Verification token missing from server response.")
                self.su_err.show()

        def on_err(msg):
            self.verify_otp_btn.setEnabled(True)
            self.su_err.setText(msg)
            self.su_err.show()

        run_async(
            api.post,
            on_success=on_ok,
            on_error=on_err,
            path="/saas/signup/verify-email-otp/",
            json_body={"email": email, "otp": otp},
            auth=False,
        )

    def _do_signup(self):
        self.su_err.hide(); self.su_ok.hide()
        email = self.su_email.text().strip().lower()
        if not self.su_terms.isChecked():
            self.su_err.setText("Please accept the Terms of Service & Privacy Policy.")
            self.su_err.show(); return
        if self.su_pass.text() != self.su_pass2.text():
            self.su_err.setText("Passwords do not match.")
            self.su_err.show(); return
        if not self._email_verified_token or self._verified_email != email:
            self.su_err.setText("Please verify your email address with the 6-digit OTP first.")
            self.su_err.show(); return

        payload = {
            "business_name": self.su_biz.text().strip(),
            "owner_name": self.su_owner.text().strip(),
            "phone": self.su_phone.text().strip(),
            "email": email,
            "business_type": self.su_type.currentText(),
            "city": self.su_city.text().strip(),
            "state": self.su_state.text().strip(),
            "password": self.su_pass.text(),
            "plan_code": "OFFLINE_POS",
            "billing_cycle": "MONTHLY",
            "currency": "INR",
            "terms_accepted": True,
            "email_verification_token": self._email_verified_token,
            "device_id": load_config().get("device_id", ""),
        }
        self.su_btn.setEnabled(False)
        self.su_btn.setText("Creating workspace…")

        def on_ok(data):
            self.su_btn.setEnabled(True)
            self.su_btn.setText("Create Store Account & Start Trial")
            tok = (data or {}).get("token") or (data or {}).get("access") or ""
            user = (data or {}).get("user") or {}
            if tok and user:
                save_config({
                    "access_token": tok,
                    "refresh_token": (data or {}).get("refresh") or "",
                    "user": user,
                    "active_store_id": user.get("store"),
                })
                self.authenticated.emit(data)
                self.accept()
            else:
                show_info(self, "Account Created", "Account created. Sign in with your email and password.")
                self.email_input.setText(email)
                self._go(1)

        def on_err(msg):
            self.su_btn.setEnabled(True)
            self.su_btn.setText("Create Store Account & Start Trial")
            self.su_err.setText(msg)
            self.su_err.show()

        run_async(api.post, on_success=on_ok, on_error=on_err, path="/saas/signup/", json_body=payload, auth=False)

    def _send_forgot_otp(self):
        email = self.fp_email.text().strip().lower()
        if not email or "@" not in email:
            self.fp_err.setText("Enter a valid email address.")
            self.fp_err.show(); return
        self.fp_err.hide(); self.fp_ok.hide()
        self.fp_send_btn.setEnabled(False)

        def on_ok(data):
            self.fp_send_btn.setEnabled(True)
            msg = (data or {}).get("message") or "If an account exists, a reset code has been sent."
            dbg = (data or {}).get("debug_otp")
            if dbg:
                self.fp_otp.setText(str(dbg))
                msg += f"  (Dev code: {dbg})"
            self.fp_ok.setText(msg)
            self.fp_ok.show()

        def on_err(msg):
            self.fp_send_btn.setEnabled(True)
            self.fp_err.setText(msg)
            self.fp_err.show()

        run_async(api.post, on_success=on_ok, on_error=on_err, path="/auth/forgot-password/request/", json_body={"email": email}, auth=False)

    def _confirm_forgot(self):
        email = self.fp_email.text().strip().lower()
        otp = self.fp_otp.text().strip()
        p1, p2 = self.fp_pass.text(), self.fp_pass2.text()
        self.fp_err.hide(); self.fp_ok.hide()
        if len(otp) != 6 or len(p1) < 8 or p1 != p2:
            self.fp_err.setText("Enter the 6-digit code and matching passwords (min 8 chars).")
            self.fp_err.show(); return
        self.fp_btn.setEnabled(False)

        def on_ok(_):
            self.fp_btn.setEnabled(True)
            show_info(self, "Password Reset", "Password updated successfully. You can now sign in.")
            self.email_input.setText(email)
            self._go(1)

        def on_err(msg):
            self.fp_btn.setEnabled(True)
            self.fp_err.setText(msg)
            self.fp_err.show()

        run_async(
            api.post,
            on_success=on_ok,
            on_error=on_err,
            path="/auth/forgot-password/confirm/",
            json_body={"email": email, "otp": otp, "new_password": p1, "confirm_password": p2},
            auth=False,
        )
