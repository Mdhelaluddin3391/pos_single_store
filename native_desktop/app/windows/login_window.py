"""Crafted Native Qt 6 Onboarding & Auth Window for ExiDash Store POS.

Direction (grounded, crisp, dependable):
  - Fixed 920×580 non-maximizable window — always dense, balanced, zero wasted void.
  - Quiet top bar with minimal clickable progress dots (━━ • • •) and zero loud labels.
  - Step 0: Full-bleed studio thermal-printer & barcode-scanner hero scene on the right,
            calm #0B1220 typography & 3 tabular specs on the left, single Next → action.
  - Step 1: Asymmetric split — 5 quiet hairline-separated capabilities on the left,
            bespoke QPainter live POS counter + angled white paper thermal receipt on the right.
  - Step 2: Asymmetric split — 4-step vertical setup timeline on the left,
            dedicated live Video-Call Onboarding panel (Platform Admin controlled) on the right.
  - Steps 3–6: Asymmetric split — dark atmospheric hardware rail on the left,
               clean Account Gate / Sign In / Create Store / Forgot Password on the right.
"""
import re
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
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

from .. import __version__, get_app_icon_path, get_asset_path
from ..api_client import api
from ..config import COUNTRY_PRESETS, load_config, save_config
from ..feature_flags import BUSINESS_PROFILES
from ..icons import svg_pixmap
from ..widgets.animations import animate_dialog_in, attach_smooth_stack, install_smooth_transitions
from ..widgets.common import FreeDialog, make_btn, show_info
from ..workers import run_async


DEFAULT_ONBOARDING = {
    "welcome_badge": "Single-Store Retail POS",
    "welcome_greeting": "Counter billing, built to\nrun without pause",
    "welcome_subtitle": (
        "Scan barcodes, print 58/80mm receipts, control stock, and manage Pay Later "
        "credit accounts from one desktop workspace — online or offline."
    ),
    "video_setup_headline": "Need help setting up your store?",
    "video_setup_message": (
        "Not sure how to connect your 58/80mm thermal printer, barcode scanner, or store settings? "
        "Message our team and we will configure your entire shop live on a video call."
    ),
    "setup_guide_label": "Open website setup guide",
    "quick_steps": [
        {
            "title": "Store profile & business type",
            "desc": "Set your store name, vertical preset, country dial code, currency, GSTIN & UPI ID in Settings.",
        },
        {
            "title": "Thermal printer & wireless scanner",
            "desc": "Select your 58/80mm USB or LAN printer and pair your Android Store App via QR code.",
        },
        {
            "title": "Products & opening stock",
            "desc": "Scan items in Products or Inventory → GRN Receive with MRP, selling price, cost & loose weights.",
        },
        {
            "title": "Counter billing & daily shift close",
            "desc": "Bill with Cash, UPI QR, Split or Pay Later, auto-print receipts, and close cash shift at day end.",
        },
    ],
}


def _primary_btn(text: str, on_click=None, min_height: int = 40):
    btn = make_btn(text, "PrimaryBtn", on_click)
    btn.setMinimumHeight(min_height)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setStyleSheet(
        "QPushButton { background-color: #16A34A; color: #FFFFFF; border: 1px solid #15803D; "
        "border-radius: 8px; font-weight: 600; font-size: 13px; padding: 8px 20px; }"
        "QPushButton:hover { background-color: #15803D; }"
        "QPushButton:pressed { background-color: #166534; }"
        "QPushButton:disabled { background-color: #182438; border-color: #26354D; color: #64748B; }"
    )
    return btn


def _secondary_btn(text: str, on_click=None, min_height: int = 38):
    btn = make_btn(text, "", on_click)
    btn.setMinimumHeight(min_height)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setStyleSheet(
        "QPushButton { background-color: #152134; color: #E2E8F0; border: 1px solid #2A3B55; "
        "border-radius: 8px; font-weight: 500; font-size: 12.5px; padding: 7px 16px; }"
        "QPushButton:hover { background-color: #1C2C45; border-color: #3B5172; }"
        "QPushButton:disabled { background-color: #101929; color: #64748B; border-color: #1E2C42; }"
    )
    return btn


def _link_btn(text: str, on_click=None):
    btn = make_btn(text, "LinkBtn", on_click)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setStyleSheet(
        "QPushButton { background: transparent; border: none; color: #94A3B8; "
        "font-size: 12px; font-weight: 500; padding: 2px 4px; }"
        "QPushButton:hover { color: #F8FAFC; }"
    )
    return btn


def _accent_link_btn(text: str, on_click=None):
    btn = make_btn(text, "LinkBtn", on_click)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setStyleSheet(
        "QPushButton { background: transparent; border: none; color: #4ADE80; "
        "font-size: 12px; font-weight: 500; padding: 2px 4px; }"
        "QPushButton:hover { color: #86EFAC; }"
    )
    return btn


def _alert_label(is_success: bool = False) -> QLabel:
    lbl = QLabel("")
    lbl.setWordWrap(True)
    if is_success:
        lbl.setStyleSheet(
            "background-color: #092C20; color: #86EFAC; border: 1px solid #166534; "
            "border-radius: 8px; padding: 8px 10px; font-size: 12px;"
        )
    else:
        lbl.setStyleSheet(
            "background-color: #3B1219; color: #FCA5A5; border: 1px solid #7F1D1D; "
            "border-radius: 8px; padding: 8px 10px; font-size: 12px;"
        )
    lbl.hide()
    return lbl


def _field_lbl(text: str) -> QLabel:
    l = QLabel(text)
    l.setStyleSheet("font-size: 11.8px; font-weight: 500; color: #CBD5E1; background: transparent;")
    return l


def _load_hero_pixmap() -> QPixmap:
    p = get_asset_path("welcome_hero.jpg")
    if p is not None:
        pm = QPixmap(str(p))
        if not pm.isNull():
            return pm
    return QPixmap()


class _HeroBackdropPage(QWidget):
    """Slide 0 container: draws the full-bleed studio thermal printer & scanner artwork
    on the right half, blended smoothly into solid calm #0B1220 on the left half."""

    def __init__(self, hero_pm: QPixmap, parent=None):
        super().__init__(parent)
        self._pm = hero_pm

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = self.rect()
        p.fillRect(rect, QColor("#0B1220"))

        if not self._pm.isNull():
            scaled = self._pm.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            # Anchor slightly to the right so the thermal printer & barcode scanner sit cleanly in frame
            sx = max(0, scaled.width() - rect.width())
            sy = max(0, (scaled.height() - rect.height()) // 2)
            p.drawPixmap(rect, scaled, QRectF(sx, sy, rect.width(), rect.height()).toRect())

            # Seamless left scrim so left-aligned text has high contrast without any hard edge
            scrim = QLinearGradient(0, 0, rect.width(), 0)
            scrim.setColorAt(0.00, QColor(11, 18, 32, 245))
            scrim.setColorAt(0.42, QColor(11, 18, 32, 220))
            scrim.setColorAt(0.62, QColor(11, 18, 32, 70))
            scrim.setColorAt(1.00, QColor(11, 18, 32, 0))
            p.fillRect(rect, scrim)

            # Subtle bottom vignette to ground the footer
            bot = QLinearGradient(0, rect.height() - 90, 0, rect.height())
            bot.setColorAt(0.0, QColor(11, 18, 32, 0))
            bot.setColorAt(1.0, QColor(11, 18, 32, 180))
            p.fillRect(rect, bot)
        p.end()


class _AuthHeroRail(QWidget):
    """Left editorial panel for Account / Sign In / Create Store pages — crops the hardware
    photograph cleanly with a dark vignette and concise brand footing."""

    def __init__(self, hero_pm: QPixmap, parent=None):
        super().__init__(parent)
        self._pm = hero_pm
        self.setFixedWidth(316)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = self.rect()
        p.fillRect(rect, QColor("#080E19"))

        if not self._pm.isNull():
            # Crop onto the right-side thermal printer + scanner studio subject
            iw, ih = self._pm.width(), self._pm.height()
            src_w = int(iw * 0.56)
            src_x = max(0, iw - src_w)
            cropped = self._pm.copy(src_x, 0, src_w, ih)
            scaled = cropped.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            sx = max(0, (scaled.width() - rect.width()) // 2)
            sy = max(0, (scaled.height() - rect.height()) // 2)
            p.drawPixmap(rect, scaled, QRectF(sx, sy, rect.width(), rect.height()).toRect())

            # Calm dark top & bottom vignette so caption reads effortlessly
            vig = QLinearGradient(0, 0, 0, rect.height())
            vig.setColorAt(0.00, QColor(8, 14, 25, 190))
            vig.setColorAt(0.40, QColor(8, 14, 25, 45))
            vig.setColorAt(0.70, QColor(8, 14, 25, 145))
            vig.setColorAt(1.00, QColor(8, 14, 25, 240))
            p.fillRect(rect, vig)

        # Quiet 1px right hairline
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.drawLine(rect.width() - 1, 0, rect.width() - 1, rect.height())

        # Quiet bottom caption
        f_title = QFont("Sans Serif")
        f_title.setPixelSize(16)
        f_title.setWeight(QFont.Weight.DemiBold)
        p.setFont(f_title)
        p.setPen(QColor("#F8FAFC"))
        p.drawText(QRectF(24, rect.height() - 104, rect.width() - 48, 44), Qt.TextFlag.TextWordWrap, "Built for busy retail counters.")

        f_sub = QFont("Sans Serif")
        f_sub.setPixelSize(11)
        p.setFont(f_sub)
        p.setPen(QColor("#94A3B8"))
        p.drawText(
            QRectF(24, rect.height() - 56, rect.width() - 48, 36),
            Qt.TextFlag.TextWordWrap,
            "5 synced counters · Offline Billing · 58/80mm receipts & Android scanner",
        )
        p.end()


class _LivePosPreviewWidget(QWidget):
    """Crafted real-product moment for Slide 1:
    Draws a crisp miniature ExiDash POS counter card with realistic items & tabular totals,
    plus an angled crisp white paper thermal receipt peeking out at the bottom-right."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 340)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        # ── Main POS Counter Window Preview ──────────────────────────────────
        card_rect = QRectF(4, 10, w - 58, h - 52)
        p.setPen(QPen(QColor("#26354D"), 1.0))
        p.setBrush(QColor("#111C2E"))
        p.drawRoundedRect(card_rect, 12, 12)

        # Mini window header bar
        hdr_h = 34.0
        hdr_path = QPainterPath()
        hdr_path.addRoundedRect(QRectF(card_rect.x(), card_rect.y(), card_rect.width(), hdr_h + 10), 12, 12)
        p.save()
        p.setClipRect(QRectF(card_rect.x(), card_rect.y(), card_rect.width(), hdr_h))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0E1726"))
        p.drawPath(hdr_path)
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 18), 1.0))
        p.drawLine(QPointF(card_rect.x() + 1, card_rect.y() + hdr_h), QPointF(card_rect.right() - 1, card_rect.y() + hdr_h))

        # Status dot + Counter label
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#22C55E"))
        p.drawEllipse(QRectF(card_rect.x() + 14, card_rect.y() + 13, 8, 8))

        f_hdr = QFont("Sans Serif")
        f_hdr.setPixelSize(11)
        f_hdr.setWeight(QFont.Weight.DemiBold)
        p.setFont(f_hdr)
        p.setPen(QColor("#E2E8F0"))
        p.drawText(QRectF(card_rect.x() + 28, card_rect.y() + 7, 170, 20), Qt.AlignmentFlag.AlignVCenter, "Counter 1 · POS Billing")

        f_meta = QFont("Monospace")
        f_meta.setPixelSize(10)
        p.setFont(f_meta)
        p.setPen(QColor("#64748B"))
        p.drawText(QRectF(card_rect.right() - 120, card_rect.y() + 7, 108, 20), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "Offline SQLite OK")

        # Mock scan bar
        scan_r = QRectF(card_rect.x() + 14, card_rect.y() + 46, card_rect.width() - 28, 30)
        p.setPen(QPen(QColor("#2E405B"), 1.0))
        p.setBrush(QColor("#0B1220"))
        p.drawRoundedRect(scan_r, 6, 6)
        f_scan = QFont("Monospace")
        f_scan.setPixelSize(10)
        p.setFont(f_scan)
        p.setPen(QColor("#64748B"))
        p.drawText(QRectF(scan_r.x() + 10, scan_r.y(), scan_r.width() - 20, scan_r.height()), Qt.AlignmentFlag.AlignVCenter, "8901058852412  ·  Barcode ready")

        # Realistic Cart Rows
        rows = [
            ("Tata Salt 1 kg", "×2", "₹56.00"),
            ("Basmati Rice 500 g", "×1", "₹84.00"),
            ("Fortune Oil 1 L", "×1", "₹142.00"),
            ("Amul Taaza 500 ml", "×2", "₹54.00"),
        ]
        ry = card_rect.y() + 88
        f_item = QFont("Sans Serif")
        f_item.setPixelSize(11)
        f_item.setWeight(QFont.Weight.Medium)
        f_num = QFont("Monospace")
        f_num.setPixelSize(10.5)

        for idx, (name, qty_s, amt_s) in enumerate(rows):
            if idx > 0:
                p.setPen(QPen(QColor(255, 255, 255, 12), 1.0))
                p.drawLine(QPointF(card_rect.x() + 14, ry - 4), QPointF(card_rect.right() - 14, ry - 4))
            p.setFont(f_item)
            p.setPen(QColor("#E2E8F0"))
            p.drawText(QRectF(card_rect.x() + 14, ry, card_rect.width() - 130, 22), Qt.AlignmentFlag.AlignVCenter, name)
            p.setFont(f_num)
            p.setPen(QColor("#64748B"))
            p.drawText(QRectF(card_rect.right() - 118, ry, 34, 22), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, qty_s)
            p.setPen(QColor("#F8FAFC"))
            p.drawText(QRectF(card_rect.right() - 78, ry, 64, 22), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, amt_s)
            ry += 31

        # Bottom Totals Strip inside POS card
        tot_y = card_rect.bottom() - 56
        p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
        p.drawLine(QPointF(card_rect.x() + 14, tot_y), QPointF(card_rect.right() - 14, tot_y))

        f_sub = QFont("Sans Serif")
        f_sub.setPixelSize(10)
        p.setFont(f_sub)
        p.setPen(QColor("#94A3B8"))
        p.drawText(QRectF(card_rect.x() + 14, tot_y + 10, 120, 14), Qt.AlignmentFlag.AlignVCenter, "Net payable (6 items)")

        f_big = QFont("Sans Serif")
        f_big.setPixelSize(20)
        f_big.setWeight(QFont.Weight.DemiBold)
        p.setFont(f_big)
        p.setPen(QColor("#F8FAFC"))
        p.drawText(QRectF(card_rect.x() + 14, tot_y + 24, 150, 26), Qt.AlignmentFlag.AlignVCenter, "₹336.00")

        # ── Overlapping Real-Material White Thermal Receipt Card ─────────────
        p.save()
        rc_w, rc_h = 148.0, 174.0
        p.translate(w - rc_w / 2.0 - 8.0, h - rc_h / 2.0 - 8.0)
        p.rotate(2.2)

        # Soft dark contact shadow under paper receipt
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(3, 7, 15, 130))
        p.drawRoundedRect(QRectF(-rc_w / 2.0 + 4, -rc_h / 2.0 + 8, rc_w, rc_h), 5, 5)

        # Crisp matte white thermal paper
        paper = QRectF(-rc_w / 2.0, -rc_h / 2.0, rc_w, rc_h)
        p.setPen(QPen(QColor("#CBD5E1"), 1.0))
        p.setBrush(QColor("#F8FAFC"))
        p.drawRoundedRect(paper, 4, 4)

        px, py = paper.x() + 12, paper.y() + 12
        pw = rc_w - 24
        f_rc_h = QFont("Monospace")
        f_rc_h.setPixelSize(10)
        f_rc_h.setBold(True)
        p.setFont(f_rc_h)
        p.setPen(QColor("#0F172A"))
        p.drawText(QRectF(px, py, pw, 14), Qt.AlignmentFlag.AlignCenter, "SHARMA SUPER MART")

        f_rc_s = QFont("Monospace")
        f_rc_s.setPixelSize(8)
        p.setFont(f_rc_s)
        p.setPen(QColor("#475569"))
        p.drawText(QRectF(px, py + 15, pw, 12), Qt.AlignmentFlag.AlignCenter, "INV #SSM-POS-0418")

        p.setPen(QPen(QColor("#94A3B8"), 0.8, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(px, py + 32), QPointF(px + pw, py + 32))

        p.setPen(QColor("#1E293B"))
        r_lines = [
            ("Tata Salt x2", "56.00"),
            ("Basmati 500g", "84.00"),
            ("Fortune Oil", "142.00"),
            ("Amul Milk x2", "54.00"),
        ]
        ly = py + 38
        for l_nm, l_v in r_lines:
            p.drawText(QRectF(px, ly, pw - 42, 13), Qt.AlignmentFlag.AlignLeft, l_nm)
            p.drawText(QRectF(px + pw - 44, ly, 44, 13), Qt.AlignmentFlag.AlignRight, l_v)
            ly += 15

        p.setPen(QPen(QColor("#0F172A"), 1.0))
        p.drawLine(QPointF(px, ly + 4), QPointF(px + pw, ly + 4))
        p.setFont(f_rc_h)
        p.drawText(QRectF(px, ly + 9, pw / 2, 14), Qt.AlignmentFlag.AlignLeft, "PAID UPI")
        p.drawText(QRectF(px + pw / 2, ly + 9, pw / 2, 14), Qt.AlignmentFlag.AlignRight, "₹336.00")

        # Mini printed barcode at bottom of receipt
        bx = px + 14
        by = paper.bottom() - 28
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#0F172A"))
        bars = [2, 1, 1, 3, 1, 2, 1, 1, 2, 1, 3, 1, 2, 1, 1, 2, 1, 2, 1, 1, 3, 1, 2, 1, 2]
        for bi, bw in enumerate(bars):
            if bi % 2 == 0:
                p.drawRect(QRectF(bx, by, bw * 2.2, 14))
            bx += bw * 2.2

        p.restore()
        p.end()


class ServerConfigDialog(FreeDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Server Connection Settings")
        self.setFixedWidth(440)
        cfg = load_config()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(12)

        lbl = QLabel("Connect FinovaPOS to your cloud or local server.")
        lbl.setWordWrap(True)
        lbl.setObjectName("MutedLabel")
        lay.addWidget(lbl)

        form = QFormLayout()
        form.setSpacing(10)
        self.url_input = QLineEdit(cfg.get("server_url") or "https://exidash.feroxtimes.com")
        self.url_input.setPlaceholderText("https://api.yourbrand.com")
        form.addRow("Backend URL:", self.url_input)
        lay.addLayout(form)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("font-size: 12px;")
        lay.addWidget(self.status_lbl)

        row = QHBoxLayout()
        self.test_btn = _secondary_btn("Test Connection", self._test, 34)
        row.addWidget(self.test_btn)
        row.addStretch()
        row.addWidget(_secondary_btn("Cancel", self.reject, 34))
        row.addWidget(_primary_btn("Save", self._save, 34))
        lay.addLayout(row)

    def _test(self):
        url = self.url_input.text().strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            self.status_lbl.setText("URL must start with http:// or https://")
            self.status_lbl.setStyleSheet("color: #f87171; font-size: 12px;")
            return
        self.status_lbl.setText("Testing connection…")
        self.status_lbl.setStyleSheet("color: #94a3b8; font-size: 12px;")
        self.test_btn.setEnabled(False)

        def probe():
            import httpx
            target = url if url.endswith("/api") else f"{url}/api"
            resp = httpx.get(f"{target}/core/health/", timeout=6.0)
            if resp.status_code >= 400:
                raise RuntimeError(f"Server returned HTTP {resp.status_code}")
            return resp.json() if "json" in resp.headers.get("content-type", "").lower() else {"status": "ok"}

        def on_ok(res):
            self.test_btn.setEnabled(True)
            st = (res or {}).get("status", "ok") if isinstance(res, dict) else "ok"
            self.status_lbl.setText(f"Connected successfully ({st})")
            self.status_lbl.setStyleSheet("color: #4ade80; font-size: 12px; font-weight: 600;")

        def on_err(msg):
            self.test_btn.setEnabled(True)
            self.status_lbl.setText(f"Could not reach server: {msg}")
            self.status_lbl.setStyleSheet("color: #f87171; font-size: 12px;")

        run_async(probe, on_success=on_ok, on_error=on_err)

    def _save(self):
        url = self.url_input.text().strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            self.status_lbl.setText("URL must start with http:// or https://")
            self.status_lbl.setStyleSheet("color: #f87171; font-size: 12px;")
            return
        save_config({"server_url": url})
        self.accept()


class _DraggableTopBar(QFrame):
    """Frameless window header bar supporting native OS drag (Windows, X11 & Wayland) with NO maximize."""

    def __init__(self, win: QDialog):
        super().__init__(win)
        self._win = win
        self._drag_offset: QPoint | None = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            wh = self._win.windowHandle()
            if wh is not None and wh.startSystemMove():
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._win.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Strictly ignore double-click so window NEVER maximizes
        event.accept()


class LoginWindow(QDialog):
    authenticated = Signal(dict)

    def __init__(self, parent=None, start_page: str = "welcome"):
        super().__init__(parent)
        self.setWindowTitle("FinovaPOS")
        # Frameless fixed-size launcher — Minimize & Close ONLY (ZERO Maximize on Windows & Linux Wayland/X11!)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setFixedSize(920, 580)

        self._hero_pm = _load_hero_pixmap()
        self._email_verified_token = ""
        self._verified_email = ""
        self._site_cfg: dict = {}
        self._setup_guide_url: str = f"{api.server_root().rstrip('/')}/setup-guide"
        self._support_whatsapp: str = ""
        self._support_phone: str = ""
        self._support_email: str = ""
        self._support_hours: str = "Mon–Sat, 9:00 AM – 8:00 PM IST"

        root = QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        # ── Quiet Frameless Titlebar: Brand + Dots (━━ • • •) + Minimize & Close ONLY ──
        top_bar = _DraggableTopBar(self)
        top_bar.setFixedHeight(48)
        top_bar.setStyleSheet(
            "QFrame { background-color: #09101C; border-bottom: 1px solid rgba(255, 255, 255, 16); }"
        )
        tb = QHBoxLayout(top_bar)
        tb.setContentsMargins(20, 0, 12, 0)
        tb.setSpacing(10)

        mini_ico = QLabel()
        mini_ico.setFixedSize(22, 22)
        icon_path = get_app_icon_path()
        if icon_path:
            mini_ico.setPixmap(
                QPixmap(str(icon_path)).scaled(22, 22, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
            mini_ico.setStyleSheet("background: transparent; border: none;")
        else:
            mini_ico.setText("E")
            mini_ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
            mini_ico.setStyleSheet("background: #16A34A; color: #FFF; border-radius: 5px; font-weight: 700;")
        tb.addWidget(mini_ico)

        self.hdr_brand_lbl = QLabel("FinovaPOS")
        self.hdr_brand_lbl.setStyleSheet("color: #F1F5F9; font-size: 13px; font-weight: 600; background: transparent; border: none;")
        tb.addWidget(self.hdr_brand_lbl)
        tb.addStretch(1)

        # Minimal dot indicators (━━ • • •) — shown during fresh-install welcome tour only
        self._tour_mode = start_page in ("welcome", "features", "setup")
        self._step_btns: list[QWidget] = []
        self._dots_wrap = QWidget()
        self._dots_wrap.setStyleSheet("background: transparent;")
        step_row = QHBoxLayout(self._dots_wrap)
        step_row.setContentsMargins(0, 0, 0, 0)
        step_row.setSpacing(8)
        for idx, tip in ((0, "Welcome"), (1, "Features"), (2, "Setup & Support"), (3, "Account")):
            dot = make_btn("", "", lambda _c=False, i=idx: self._go(i))
            dot.setToolTip(tip)
            dot.setFixedSize(8, 8)
            dot.setCursor(Qt.CursorShape.PointingHandCursor)
            self._step_btns.append(dot)
            step_row.addWidget(dot)
        self._dots_wrap.setVisible(self._tour_mode)
        tb.addWidget(self._dots_wrap)
        tb.addStretch(1)

        tb.addWidget(_link_btn("Server", self._open_server_cfg))
        tb.addSpacing(8)

        # Window Controls: Minimize (—) & Close (×) ONLY — zero Maximize button!
        min_btn = make_btn("—", "", self.showMinimized)
        min_btn.setToolTip("Minimize")
        min_btn.setFixedSize(30, 28)
        min_btn.setAutoDefault(False)
        min_btn.setDefault(False)
        min_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        min_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; border-radius: 6px; "
            "font-size: 13px; font-weight: 600; padding: 0; }"
            "QPushButton:hover { background: #1E293B; color: #F8FAFC; }"
        )
        tb.addWidget(min_btn)

        close_btn = make_btn("×", "", self.reject)
        close_btn.setToolTip("Close")
        close_btn.setFixedSize(30, 28)
        close_btn.setAutoDefault(False)
        close_btn.setDefault(False)
        close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; border-radius: 6px; "
            "font-size: 17px; font-weight: 600; padding: 0; }"
            "QPushButton:hover { background: #DC2626; color: #FFFFFF; }"
        )
        tb.addWidget(close_btn)
        root.addWidget(top_bar)

        # ── Main Stacked Slides ──────────────────────────────────────────────
        self.stack = QStackedWidget()
        self.stack.setStyleSheet("QStackedWidget { background-color: #0B1220; border: none; }")
        self.stack.addWidget(self._build_welcome_hero_page())   # 0: Studio Hero Welcome
        self.stack.addWidget(self._build_features_page())       # 1: Capabilities + Live POS Receipt Moment
        self.stack.addWidget(self._build_setup_help_page())     # 2: Setup Timeline + Video-Call Support
        self.stack.addWidget(self._build_account_gate_page())   # 3: Account Choice
        self.stack.addWidget(self._build_login_page())          # 4: Sign In
        self.stack.addWidget(self._build_signup_page())         # 5: Create New Store Account
        self.stack.addWidget(self._build_forgot_page())         # 6: Forgot Password
        attach_smooth_stack(self.stack, duration_ms=155)
        root.addWidget(self.stack, 1)

        # Quiet bottom status line
        foot = QFrame()
        foot.setFixedHeight(28)
        foot.setStyleSheet("QFrame { background-color: #09101C; border-top: 1px solid rgba(255, 255, 255, 14); }")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(24, 0, 24, 0)
        self.server_lbl = QLabel()
        self.server_lbl.setStyleSheet("color: #64748B; font-size: 11px; background: transparent; border: none;")
        fl.addWidget(self.server_lbl)
        fl.addStretch()
        ver_lbl = QLabel(f"v{__version__} · Windows & Linux")
        ver_lbl.setStyleSheet("color: #64748B; font-size: 11px; background: transparent; border: none;")
        fl.addWidget(ver_lbl)
        root.addWidget(foot)
        self._update_server_label()

        page_map = {"welcome": 0, "features": 1, "setup": 2, "account": 3, "login": 4, "signup": 5, "forgot": 6}
        self._go(page_map.get(start_page, 0))
        install_smooth_transitions(self)
        self._initial_anim_done = False
        self._fetch_public_site_config()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._initial_anim_done:
            self._initial_anim_done = True
            animate_dialog_in(self, duration_ms=160)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange and self.isMaximized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMaximized)
        super().changeEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0B1220"))
        p.setPen(QPen(QColor("#2A3B55"), 1.0))
        p.drawRect(0, 0, self.width() - 1, self.height() - 1)
        p.end()

    def _fetch_public_site_config(self):
        run_async(
            api.get,
            on_success=self._apply_public_site_config,
            on_error=lambda _e: None,
            path="/saas/site/",
            auth=False,
            timeout=5.0,
        )

    def _apply_public_site_config(self, data):
        site = (data or {}).get("site") if isinstance(data, dict) else None
        if not isinstance(site, dict):
            return
        self._site_cfg = site
        ob = site.get("onboarding_config") if isinstance(site.get("onboarding_config"), dict) else {}
        raw_brand = str(site.get("brand_name") or "FinovaPOS").strip()
        brand = "FinovaPOS" if raw_brand.lower() in ("exidash", "exidash store pos", "") else raw_brand
        self.hdr_brand_lbl.setText(brand)

        badge_txt = str(ob.get("welcome_badge") or "").strip()
        if badge_txt and badge_txt.upper() != "SINGLE-STORE RETAIL OS":
            self.w_badge_lbl.setText(badge_txt)
        greet_txt = str(ob.get("welcome_greeting") or "").strip()
        if greet_txt and greet_txt.lower() not in ("welcome to exidash store pos", "welcome to finovapos"):
            self.w_title_lbl.setText(greet_txt)
        sub_txt = str(ob.get("welcome_subtitle") or "").strip()
        if sub_txt:
            self.w_sub_lbl.setText(sub_txt)
        trial_days = int(site.get("default_trial_days") or 30)
        self.w_trial_val.setText(f"{trial_days} days")

        self._setup_guide_url = str(site.get("setup_guide_url") or "").strip() or f"{api.server_root().rstrip('/')}/setup-guide"
        self._support_phone = str(site.get("sales_phone") or "").strip()
        self._support_whatsapp = str(site.get("sales_whatsapp") or "").strip()
        self._support_email = str(site.get("sales_email") or "").strip()
        self._support_hours = str(site.get("support_hours") or "Mon–Sat, 9:00 AM – 8:00 PM IST").strip()

        v_head = str(ob.get("video_setup_headline") or DEFAULT_ONBOARDING["video_setup_headline"]).strip().rstrip("!")
        v_msg = str(ob.get("video_setup_message") or DEFAULT_ONBOARDING["video_setup_message"]).strip()
        g_lbl = str(ob.get("setup_guide_label") or DEFAULT_ONBOARDING["setup_guide_label"]).strip()
        self.vid_title_lbl.setText(v_head)
        self.vid_msg_lbl.setText(v_msg)
        self.guide_btn.setText(f"{g_lbl} ↗")

        contact_lines = []
        if self._support_phone:
            contact_lines.append(f"Phone       {self._support_phone}")
        if self._support_whatsapp:
            contact_lines.append(f"WhatsApp    {self._support_whatsapp}")
        if self._support_email:
            contact_lines.append(f"Email       {self._support_email}")
        contact_lines.append(f"Hours       {self._support_hours}")
        self.support_contact_lbl.setText("\n".join(contact_lines))

        steps = ob.get("quick_steps")
        if isinstance(steps, list) and steps:
            for idx, (tl, dl) in enumerate(self._setup_step_labels):
                if idx < len(steps) and isinstance(steps[idx], dict):
                    raw_t = re.sub(r"^\d+\.\s*", "", str(steps[idx].get("title") or "").strip())
                    if raw_t:
                        tl.setText(raw_t)
                    raw_d = str(steps[idx].get("desc") or "").strip()
                    if raw_d:
                        dl.setText(raw_d)

        save_config({
            "setup_guide_url": self._setup_guide_url,
            "support_phone": self._support_phone,
            "support_whatsapp": self._support_whatsapp,
            "support_email": self._support_email,
            "support_hours": self._support_hours,
        })

    # ── Page 0: Full-Bleed Studio Retail Counter Hero ────────────────────────
    def _build_welcome_hero_page(self) -> QWidget:
        page = _HeroBackdropPage(self._hero_pm)
        outer = QHBoxLayout(page)
        outer.setContentsMargins(48, 36, 48, 32)
        outer.setSpacing(0)

        left = QVBoxLayout()
        left.setSpacing(0)
        left.addStretch(1)

        # Signature detail: tiny live emerald dot + quiet context label (sentence case)
        ctx_row = QHBoxLayout()
        ctx_row.setSpacing(8)
        dot = QFrame()
        dot.setFixedSize(7, 7)
        dot.setStyleSheet("background-color: #22C55E; border-radius: 3px; border: none;")
        ctx_row.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self.w_badge_lbl = QLabel(DEFAULT_ONBOARDING["welcome_badge"])
        self.w_badge_lbl.setStyleSheet("color: #94A3B8; font-size: 12px; font-weight: 500; background: transparent;")
        ctx_row.addWidget(self.w_badge_lbl)
        ctx_row.addStretch()
        left.addLayout(ctx_row)
        left.addSpacing(14)

        self.w_title_lbl = QLabel(DEFAULT_ONBOARDING["welcome_greeting"])
        self.w_title_lbl.setWordWrap(True)
        self.w_title_lbl.setMaximumWidth(430)
        self.w_title_lbl.setStyleSheet("color: #F8FAFC; font-size: 32px; font-weight: 600; background: transparent;")
        left.addWidget(self.w_title_lbl)
        left.addSpacing(12)

        self.w_sub_lbl = QLabel(DEFAULT_ONBOARDING["welcome_subtitle"])
        self.w_sub_lbl.setWordWrap(True)
        self.w_sub_lbl.setMaximumWidth(420)
        self.w_sub_lbl.setStyleSheet("color: #94A3B8; font-size: 13px; background: transparent;")
        left.addWidget(self.w_sub_lbl)
        left.addSpacing(28)

        # Quiet hairline divider
        hl = QFrame()
        hl.setFixedSize(390, 1)
        hl.setStyleSheet("background-color: rgba(255, 255, 255, 22); border: none;")
        left.addWidget(hl)
        left.addSpacing(20)

        # 3 quiet tabular facts — zero boxes, zero rainbow icons
        stats_row = QHBoxLayout()
        stats_row.setSpacing(32)
        self.w_trial_val = QLabel("30 days")
        for val_w, sub_t in (
            (QLabel("5 PCs"), "Synced counters"),
            (QLabel("Offline"), "SQLite auto-sync"),
            (self.w_trial_val, "Free trial, no card"),
        ):
            col = QVBoxLayout()
            col.setSpacing(3)
            val_w.setStyleSheet("color: #F8FAFC; font-size: 17px; font-weight: 600; background: transparent;")
            sl = QLabel(sub_t)
            sl.setStyleSheet("color: #64748B; font-size: 11.5px; background: transparent;")
            col.addWidget(val_w)
            col.addWidget(sl)
            stats_row.addLayout(col)
        stats_row.addStretch()
        left.addLayout(stats_row)
        left.addSpacing(34)

        # Single crisp Next action
        act_row = QHBoxLayout()
        next_btn = _primary_btn("Next  →", lambda: self._go(1), 42)
        next_btn.setFixedWidth(164)
        act_row.addWidget(next_btn)
        act_row.addStretch()
        left.addLayout(act_row)
        left.addStretch(1)

        outer.addLayout(left, 11)
        outer.addStretch(9)
        return page

    # ── Page 1: Capabilities + Real Product Live Counter Preview ─────────────
    def _build_features_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background-color: #0B1220;")
        root = QVBoxLayout(page)
        root.setContentsMargins(40, 28, 36, 24)
        root.setSpacing(16)

        split = QHBoxLayout()
        split.setSpacing(28)

        # Left column: crisp editorial capability list (uniform muted icons + quiet hairlines)
        left = QVBoxLayout()
        left.setSpacing(0)

        h = QLabel("Everything at the counter,\nnothing in the way")
        h.setStyleSheet("color: #F8FAFC; font-size: 22px; font-weight: 600; background: transparent;")
        left.addWidget(h)
        left.addSpacing(6)

        sub = QLabel("Adapts to Grocery, Supermarket, Apparel, Pharmacy, and Electronics.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94A3B8; font-size: 12.2px; background: transparent;")
        left.addWidget(sub)
        left.addSpacing(20)

        items = [
            ("pos", "Fast counter billing", "USB & phone scanner, loose weights, split & Dynamic UPI QR"),
            ("printer", "Thermal & hang-tag printing", "58/80mm receipts, weight stickers, garment tags & rack labels"),
            ("refresh", "Offline-first billing engine", "Keep billing with zero internet — pending bills auto-sync safely"),
            ("wallet", "Pay Later credit ledger", "Customer limits, passbook PDFs, undo & 5-minute revert audit"),
            ("chart", "Inventory, GST & shift close", "Suppliers, expiry alerts, HSN tax reports & cashier X/Z close"),
        ]

        for idx, (ico, title, desc) in enumerate(items):
            if idx > 0:
                div = QFrame()
                div.setFixedHeight(1)
                div.setStyleSheet("background-color: rgba(255, 255, 255, 14); border: none;")
                left.addWidget(div)
            row = QHBoxLayout()
            row.setContentsMargins(0, 10, 0, 10)
            row.setSpacing(12)
            ic = QLabel()
            ic.setFixedSize(20, 20)
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ic.setPixmap(svg_pixmap(ico, "#94A3B8", 15))
            ic.setStyleSheet("background: transparent;")
            row.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)

            tc = QVBoxLayout()
            tc.setSpacing(2)
            tl = QLabel(title)
            tl.setStyleSheet("color: #F1F5F9; font-size: 12.8px; font-weight: 600; background: transparent;")
            dl = QLabel(desc)
            dl.setWordWrap(True)
            dl.setStyleSheet("color: #64748B; font-size: 11.4px; background: transparent;")
            tc.addWidget(tl)
            tc.addWidget(dl)
            row.addLayout(tc, 1)
            left.addLayout(row)

        left.addStretch(1)
        split.addLayout(left, 10)

        # Right column: bespoke painted Live POS Counter + White Thermal Receipt
        preview_wrap = QVBoxLayout()
        preview_wrap.addStretch(1)
        preview_wrap.addWidget(_LivePosPreviewWidget(), 0)
        preview_wrap.addStretch(1)
        split.addLayout(preview_wrap, 11)

        root.addLayout(split, 1)

        # Single Next button
        nav = QHBoxLayout()
        nav.addStretch()
        next_btn = _primary_btn("Next  →", lambda: self._go(2), 40)
        next_btn.setFixedWidth(164)
        nav.addWidget(next_btn)
        root.addLayout(nav)
        return page

    # ── Page 2: Vertical Setup Timeline + Live Video-Call Onboarding ─────────
    def _build_setup_help_page(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background-color: #0B1220;")
        root = QVBoxLayout(page)
        root.setContentsMargins(40, 28, 40, 24)
        root.setSpacing(16)

        split = QHBoxLayout()
        split.setSpacing(32)

        # Left: Quiet vertical 4-step setup timeline
        left = QVBoxLayout()
        left.setSpacing(0)

        h = QLabel("Up and billing in five minutes")
        h.setStyleSheet("color: #F8FAFC; font-size: 22px; font-weight: 600; background: transparent;")
        left.addWidget(h)
        left.addSpacing(6)
        sub = QLabel("Configure everything once inside Settings — your whole store stays synced.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94A3B8; font-size: 12.2px; background: transparent;")
        left.addWidget(sub)
        left.addSpacing(22)

        self._setup_step_labels: list[tuple[QLabel, QLabel]] = []
        total_steps = len(DEFAULT_ONBOARDING["quick_steps"])
        for idx_s, st in enumerate(DEFAULT_ONBOARDING["quick_steps"], start=1):
            row = QHBoxLayout()
            row.setSpacing(14)

            rail_col = QVBoxLayout()
            rail_col.setSpacing(0)
            rail_col.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            num = QLabel(f"0{idx_s}")
            num.setFixedSize(26, 26)
            num.setAlignment(Qt.AlignmentFlag.AlignCenter)
            num.setStyleSheet(
                "background: #132035; color: #CBD5E1; border: 1px solid #2A3B55; "
                "border-radius: 13px; font-size: 10.5px; font-weight: 600;"
            )
            rail_col.addWidget(num, 0, Qt.AlignmentFlag.AlignHCenter)
            if idx_s < total_steps:
                v_line = QFrame()
                v_line.setFixedWidth(1)
                v_line.setMinimumHeight(34)
                v_line.setStyleSheet("background-color: #24344F; border: none;")
                rail_col.addWidget(v_line, 1, Qt.AlignmentFlag.AlignHCenter)
            row.addLayout(rail_col)

            tc = QVBoxLayout()
            tc.setContentsMargins(0, 2, 0, 14 if idx_s < total_steps else 0)
            tc.setSpacing(3)
            tl = QLabel(st["title"])
            tl.setStyleSheet("color: #F1F5F9; font-size: 13px; font-weight: 600; background: transparent;")
            dl = QLabel(st["desc"])
            dl.setWordWrap(True)
            dl.setStyleSheet("color: #64748B; font-size: 11.5px; background: transparent;")
            tc.addWidget(tl)
            tc.addWidget(dl)
            row.addLayout(tc, 1)
            left.addLayout(row)
            self._setup_step_labels.append((tl, dl))

        left.addStretch(1)
        split.addLayout(left, 12)

        # Right: Dedicated Live Video-Call Setup Studio Panel (Platform Admin controlled)
        panel = QFrame()
        panel.setObjectName("VideoSetupPanel")
        panel.setStyleSheet(
            "QFrame#VideoSetupPanel { background-color: #111C2E; border: 1px solid #26354D; border-radius: 12px; }"
        )
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(24, 24, 24, 22)
        pl.setSpacing(12)

        live_r = QHBoxLayout()
        live_r.setSpacing(8)
        ldot = QFrame()
        ldot.setFixedSize(7, 7)
        ldot.setStyleSheet("background-color: #22C55E; border-radius: 3px; border: none;")
        live_r.addWidget(ldot, 0, Qt.AlignmentFlag.AlignVCenter)
        llbl = QLabel("Live video-call onboarding")
        llbl.setStyleSheet("color: #94A3B8; font-size: 11.5px; font-weight: 500; background: transparent;")
        live_r.addWidget(llbl)
        live_r.addStretch()
        pl.addLayout(live_r)

        self.vid_title_lbl = QLabel(DEFAULT_ONBOARDING["video_setup_headline"])
        self.vid_title_lbl.setWordWrap(True)
        self.vid_title_lbl.setStyleSheet("color: #F8FAFC; font-size: 17px; font-weight: 600; background: transparent;")
        pl.addWidget(self.vid_title_lbl)

        self.vid_msg_lbl = QLabel(DEFAULT_ONBOARDING["video_setup_message"])
        self.vid_msg_lbl.setWordWrap(True)
        self.vid_msg_lbl.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        pl.addWidget(self.vid_msg_lbl)

        div_p = QFrame()
        div_p.setFixedHeight(1)
        div_p.setStyleSheet("background-color: rgba(255, 255, 255, 16); border: none;")
        pl.addWidget(div_p)

        self.support_contact_lbl = QLabel("Hours       Mon–Sat, 9:00 AM – 8:00 PM IST")
        self.support_contact_lbl.setWordWrap(True)
        self.support_contact_lbl.setStyleSheet(
            "color: #CBD5E1; font-family: monospace; font-size: 11.5px; background: transparent; padding: 2px 0;"
        )
        pl.addWidget(self.support_contact_lbl)

        for perk in (
            "58/80mm thermal & label printer setup",
            "USB gun & Android Store App pairing",
            "Store profile, logo, GST & counter sync",
        ):
            pr = QHBoxLayout()
            pr.setSpacing(8)
            pd = QFrame()
            pd.setFixedSize(5, 5)
            pd.setStyleSheet("background-color: #475569; border-radius: 2px; border: none;")
            pr.addWidget(pd, 0, Qt.AlignmentFlag.AlignVCenter)
            pt = QLabel(perk)
            pt.setStyleSheet("color: #94A3B8; font-size: 11.5px; background: transparent;")
            pr.addWidget(pt, 1)
            pl.addLayout(pr)

        pl.addStretch(1)

        self.vid_call_btn = _secondary_btn("Book free video-call setup ↗", self._contact_video_setup, 38)
        self.vid_call_btn.setStyleSheet(
            "QPushButton { background-color: #162B25; color: #86EFAC; border: 1px solid #1E563B; "
            "border-radius: 8px; font-weight: 600; font-size: 12.5px; padding: 7px 16px; }"
            "QPushButton:hover { background-color: #1B3B31; border-color: #22C55E; color: #FFFFFF; }"
        )
        pl.addWidget(self.vid_call_btn)

        self.guide_btn = _secondary_btn(f"{DEFAULT_ONBOARDING['setup_guide_label']} ↗", self._open_setup_guide, 36)
        pl.addWidget(self.guide_btn)

        split.addWidget(panel, 10)
        root.addLayout(split, 1)

        # Single Next button
        nav = QHBoxLayout()
        nav.addStretch()
        next_btn = _primary_btn("Next  →", lambda: self._go(3), 40)
        next_btn.setFixedWidth(164)
        nav.addWidget(next_btn)
        root.addLayout(nav)
        return page

    def _open_setup_guide(self):
        QDesktopServices.openUrl(QUrl(self._setup_guide_url))

    def _contact_video_setup(self):
        wa_digits = re.sub(r"\D+", "", self._support_whatsapp or self._support_phone or "")
        if wa_digits:
            msg = "Hi%20FinovaPOS%20Team%2C%20I%20need%20help%20setting%20up%20my%20store%20POS%20on%20a%20video%20call."
            QDesktopServices.openUrl(QUrl(f"https://wa.me/{wa_digits}?text={msg}"))
            return
        details = []
        if self._support_phone:
            details.append(f"Phone: {self._support_phone}")
        if self._support_email:
            details.append(f"Email: {self._support_email}")
        details.append(f"Website Guide: {self._setup_guide_url}")
        details.append(f"Hours: {self._support_hours}")
        show_info(
            self,
            "Live Video-Call Setup Support",
            "Reach out to our onboarding team and we will set up your entire store live on a video call:\n\n" + "\n".join(details),
        )

    def _wrap_auth_split(self, right_inner: QWidget, scrollable: bool = False) -> QWidget:
        """Asymmetric split shell: hardware photo rail on the left, calm form surface on the right."""
        page = QWidget()
        page.setStyleSheet("background-color: #0B1220;")
        row = QHBoxLayout(page)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        row.addWidget(_AuthHeroRail(self._hero_pm))

        if scrollable:
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.Shape.NoFrame)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            sc.setStyleSheet("QScrollArea { background-color: #0B1220; border: none; }")
            right_inner.setStyleSheet("background-color: #0B1220;")
            sc.setWidget(right_inner)
            row.addWidget(sc, 1)
        else:
            right_wrap = QWidget()
            right_wrap.setStyleSheet("background-color: #0B1220;")
            rw = QVBoxLayout(right_wrap)
            rw.setContentsMargins(52, 28, 52, 28)
            rw.addStretch(1)
            right_inner.setStyleSheet("background: transparent;")
            rw.addWidget(right_inner)
            rw.addStretch(1)
            row.addWidget(right_wrap, 1)
        return page

    # ── Page 3: Account Gate ─────────────────────────────────────────────────
    def _build_account_gate_page(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        h = QLabel("Get started with your store")
        h.setStyleSheet("font-size: 24px; font-weight: 600; color: #F8FAFC; background: transparent;")
        lay.addWidget(h)

        desc = QLabel(
            "Create a new single-store workspace with a 30-day free trial, "
            "or sign in with your existing owner or cashier account."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #94A3B8; font-size: 13px; background: transparent;")
        lay.addWidget(desc)
        lay.addSpacing(14)

        lay.addWidget(_primary_btn("Create new store account (30-day free trial)", lambda: self._go(5), 44))
        lay.addWidget(_secondary_btn("Sign in to existing store", lambda: self._go(4), 42))
        lay.addSpacing(8)

        fp_row = QHBoxLayout()
        fp_row.addWidget(_link_btn("Forgot password?", lambda: self._go(6)))
        fp_row.addStretch()
        fp_row.addWidget(_accent_link_btn("Need live setup help?", lambda: self._go(2)))
        lay.addLayout(fp_row)
        return self._wrap_auth_split(box, scrollable=False)

    # ── Page 4: Sign In ──────────────────────────────────────────────────────
    def _build_login_page(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        h = QLabel("Sign in to your store")
        h.setStyleSheet("font-size: 22px; font-weight: 600; color: #F8FAFC; background: transparent;")
        lay.addWidget(h)
        sub = QLabel("Enter your registered owner or staff credentials.")
        sub.setStyleSheet("color: #94A3B8; font-size: 12.2px; background: transparent;")
        lay.addWidget(sub)

        self.pc_act_badge = QLabel("")
        self.pc_act_badge.setStyleSheet(
            "color: #86EFAC; background: #0D2E20; border: 1px solid #166534; "
            "border-radius: 6px; padding: 5px 10px; font-size: 11.5px; font-weight: 600;"
        )
        self.pc_act_badge.hide()
        lay.addWidget(self.pc_act_badge)
        lay.addSpacing(4)

        self.login_err = _alert_label(False)
        lay.addWidget(self.login_err)

        lay.addWidget(_field_lbl("Email or mobile number"))
        self.email_input = QLineEdit()
        self.email_input.setPlaceholderText("owner@store.com or mobile number")
        self.email_input.setMinimumHeight(38)
        self.email_input.returnPressed.connect(self._do_login)
        lay.addWidget(self.email_input)

        pwd_hdr = QHBoxLayout()
        pwd_hdr.addWidget(_field_lbl("Password"))
        pwd_hdr.addStretch()
        pwd_hdr.addWidget(_accent_link_btn("Forgot password?", lambda: self._go(6)))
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

        lay.addWidget(_field_lbl("Store code (optional)"))
        self.code_input = QLineEdit()
        self.code_input.setPlaceholderText("e.g. RS01")
        self.code_input.setMinimumHeight(38)
        self.code_input.returnPressed.connect(self._do_login)
        lay.addWidget(self.code_input)

        lay.addSpacing(8)
        self.login_btn = _primary_btn("Sign in", self._do_login, 42)
        lay.addWidget(self.login_btn)
        lay.addSpacing(4)

        sw_row = QHBoxLayout()
        lbl = QLabel("New store?")
        lbl.setStyleSheet("color: #64748B; font-size: 12px; background: transparent;")
        sw_row.addWidget(lbl)
        sw_row.addWidget(_accent_link_btn("Create account", lambda: self._go(5)))
        sw_row.addStretch()
        sw_row.addWidget(_accent_link_btn("Activate Store PC (Code)", self._open_pc_activation_dialog))
        sw_row.addSpacing(10)
        sw_row.addWidget(_link_btn("Setup help", lambda: self._go(2)))
        lay.addLayout(sw_row)
        self._refresh_pc_activation_badge()
        return self._wrap_auth_split(box, scrollable=False)

    def _refresh_pc_activation_badge(self):
        cfg = load_config()
        if cfg.get("terminal_bound") and cfg.get("terminal_name"):
            st_nm = cfg.get("activated_store_name") or ""
            st_part = f"{st_nm} · " if st_nm else ""
            self.pc_act_badge.setText(f"✓ Activated Workstation:  {st_part}{cfg.get('terminal_name')} ({cfg.get('terminal_id') or 'POS-001'})")
            self.pc_act_badge.show()
            if cfg.get("activated_store_code") and not self.code_input.text().strip():
                self.code_input.setText(str(cfg.get("activated_store_code")))
        else:
            self.pc_act_badge.hide()

    def _open_pc_activation_dialog(self):
        dlg = FreeDialog(self)
        dlg.setWindowTitle("Activate Store Workstation PC")
        dlg.setFixedWidth(440)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)

        ttl = QLabel("Enter 6-Digit PC Activation Code")
        ttl.setStyleSheet("font-size: 16px; font-weight: 700; color: #F8FAFC;")
        desc = QLabel(
            "Ask your Store Admin to generate a 1-time PC Activation Code from "
            "Team & Roles → Active Counters & Devices (valid for 10 minutes). "
            "Once activated, authorized staff can sign in on this PC without needing the Admin password."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("font-size: 12px; color: #94A3B8;")
        lay.addWidget(ttl)
        lay.addWidget(desc)

        err_lbl = _alert_label(False)
        lay.addWidget(err_lbl)

        code_in = QLineEdit()
        code_in.setPlaceholderText("e.g. 482-910")
        code_in.setAlignment(Qt.AlignmentFlag.AlignCenter)
        code_in.setMinimumHeight(44)
        code_in.setStyleSheet("font-size: 20px; font-weight: 700; letter-spacing: 4px;")
        lay.addWidget(code_in)

        def _do_activate():
            raw = code_in.text().strip()
            if len(re.sub(r"\D+", "", raw)) != 6:
                err_lbl.setText("Please enter the 6-digit activation code from your Store Admin.")
                err_lbl.show()
                return
            err_lbl.hide()
            act_btn.setEnabled(False)
            act_btn.setText("Activating…")

            def _ok(res):
                act_btn.setEnabled(True)
                act_btn.setText("Activate This PC")
                self._refresh_pc_activation_badge()
                self.login_err.hide()
                dlg.accept()
                show_info(
                    self,
                    "Workstation Activated",
                    (res or {}).get("message") or "This PC is now linked to your store. Staff can now sign in.",
                )

            def _err(m):
                act_btn.setEnabled(True)
                act_btn.setText("Activate This PC")
                err_lbl.setText(str(m))
                err_lbl.show()

            run_async(api.activate_pc, on_success=_ok, on_error=_err, code=raw)

        code_in.returnPressed.connect(_do_activate)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(_secondary_btn("Cancel", dlg.reject, 36))
        act_btn = _primary_btn("Activate This PC", _do_activate, 36)
        row.addWidget(act_btn)
        lay.addLayout(row)
        dlg.exec()

    # ── Page 5: Create New Store Account ─────────────────────────────────────
    def _build_signup_page(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(36, 20, 36, 22)
        lay.setSpacing(7)

        top_r = QHBoxLayout()
        h = QLabel("Create your store account")
        h.setStyleSheet("font-size: 20px; font-weight: 600; color: #F8FAFC; background: transparent;")
        top_r.addWidget(h)
        top_r.addStretch()
        top_r.addWidget(_accent_link_btn("Sign in instead", lambda: self._go(4)))
        lay.addLayout(top_r)

        sub = QLabel("Set your Store Name, Business Type & Country — 30-day free trial, zero card required.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94A3B8; font-size: 11.8px; background: transparent;")
        lay.addWidget(sub)

        self.su_err = _alert_label(False)
        self.su_ok = _alert_label(True)
        lay.addWidget(self.su_err)
        lay.addWidget(self.su_ok)

        r1 = QHBoxLayout(); r1.setSpacing(10)
        c1 = QVBoxLayout(); c1.addWidget(_field_lbl("Store / Shop Name *"))
        self.su_biz = QLineEdit(); self.su_biz.setPlaceholderText("e.g. Sharma Super Mart")
        c1.addWidget(self.su_biz)
        c2 = QVBoxLayout(); c2.addWidget(_field_lbl("Store Business Type *"))
        self.su_type = QComboBox()
        for code, label in BUSINESS_PROFILES:
            self.su_type.addItem(label, code)
        c2.addWidget(self.su_type)
        r1.addLayout(c1, 1); r1.addLayout(c2, 1)
        lay.addLayout(r1)

        r2 = QHBoxLayout(); r2.setSpacing(10)
        c3 = QVBoxLayout(); c3.addWidget(_field_lbl("Owner Full Name *"))
        self.su_owner = QLineEdit(); self.su_owner.setPlaceholderText("Your full name")
        c3.addWidget(self.su_owner)
        c4 = QVBoxLayout(); c4.addWidget(_field_lbl("Country & Currency"))
        self.su_country = QComboBox()
        for iso, clbl, _dial, _sym, _cur, _md in COUNTRY_PRESETS:
            self.su_country.addItem(clbl, iso)
        c4.addWidget(self.su_country)
        r2.addLayout(c3, 1); r2.addLayout(c4, 1)
        lay.addLayout(r2)

        r2b = QHBoxLayout(); r2b.setSpacing(10)
        c_ph = QVBoxLayout(); c_ph.addWidget(_field_lbl("Mobile Number *"))
        self.su_phone = QLineEdit(); self.su_phone.setPlaceholderText("9876543210")
        c_ph.addWidget(self.su_phone)
        c_em = QVBoxLayout(); c_em.addWidget(_field_lbl("Email Address *"))
        em_row = QHBoxLayout(); em_row.setSpacing(6)
        self.su_email = QLineEdit(); self.su_email.setPlaceholderText("owner@example.com")
        em_row.addWidget(self.su_email, 1)
        self.send_otp_btn = _secondary_btn("Send OTP", self._send_signup_otp, 34)
        em_row.addWidget(self.send_otp_btn)
        c_em.addLayout(em_row)
        r2b.addLayout(c_ph, 1); r2b.addLayout(c_em, 2)
        lay.addLayout(r2b)

        otp_row = QHBoxLayout(); otp_row.setSpacing(6)
        self.su_otp = QLineEdit(); self.su_otp.setPlaceholderText("Enter 6-digit email OTP")
        self.su_otp.setMaxLength(6)
        otp_row.addWidget(self.su_otp, 1)
        self.verify_otp_btn = _secondary_btn("Verify Email", self._verify_signup_otp, 34)
        otp_row.addWidget(self.verify_otp_btn)
        lay.addLayout(otp_row)

        r3 = QHBoxLayout(); r3.setSpacing(10)
        c5 = QVBoxLayout(); c5.addWidget(_field_lbl("City *"))
        self.su_city = QLineEdit(); self.su_city.setPlaceholderText("City")
        c5.addWidget(self.su_city)
        c6 = QVBoxLayout(); c6.addWidget(_field_lbl("State / Region *"))
        self.su_state = QLineEdit(); self.su_state.setPlaceholderText("State")
        c6.addWidget(self.su_state)
        r3.addLayout(c5, 1); r3.addLayout(c6, 1)
        lay.addLayout(r3)

        r4 = QHBoxLayout(); r4.setSpacing(10)
        c7 = QVBoxLayout(); c7.addWidget(_field_lbl("Password *"))
        self.su_pass = QLineEdit(); self.su_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.su_pass.setPlaceholderText("Min 6 characters")
        c7.addWidget(self.su_pass)
        c8 = QVBoxLayout(); c8.addWidget(_field_lbl("Confirm Password *"))
        self.su_pass2 = QLineEdit(); self.su_pass2.setEchoMode(QLineEdit.EchoMode.Password)
        self.su_pass2.setPlaceholderText("Re-enter password")
        c8.addWidget(self.su_pass2)
        r4.addLayout(c7, 1); r4.addLayout(c8, 1)
        lay.addLayout(r4)

        self.su_terms = QCheckBox("I agree to the FinovaPOS Terms of Service && Privacy Policy")
        self.su_terms.setStyleSheet("font-size: 11.5px; color: #94A3B8; background: transparent;")
        lay.addWidget(self.su_terms)

        self.su_btn = _primary_btn("Create store account & start free trial", self._do_signup, 40)
        lay.addWidget(self.su_btn)
        return self._wrap_auth_split(box, scrollable=True)

    # ── Page 6: Forgot Password ──────────────────────────────────────────────
    def _build_forgot_page(self) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        back_row = QHBoxLayout()
        back_row.addWidget(_link_btn("← Back to sign in", lambda: self._go(4)))
        back_row.addStretch()
        lay.addLayout(back_row)

        h = QLabel("Reset your password")
        h.setStyleSheet("font-size: 21px; font-weight: 600; color: #F8FAFC; background: transparent;")
        lay.addWidget(h)
        sub = QLabel("Enter your registered email to receive a 6-digit verification code.")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #94A3B8; font-size: 12px; background: transparent;")
        lay.addWidget(sub)

        self.fp_err = _alert_label(False)
        self.fp_ok = _alert_label(True)
        lay.addWidget(self.fp_err)
        lay.addWidget(self.fp_ok)

        lay.addWidget(_field_lbl("Registered email"))
        em_row = QHBoxLayout()
        self.fp_email = QLineEdit(); self.fp_email.setPlaceholderText("owner@store.com")
        em_row.addWidget(self.fp_email, 1)
        self.fp_send_btn = _secondary_btn("Send code", self._send_forgot_otp, 36)
        em_row.addWidget(self.fp_send_btn)
        lay.addLayout(em_row)

        lay.addWidget(_field_lbl("6-digit reset code"))
        self.fp_otp = QLineEdit(); self.fp_otp.setPlaceholderText("Enter 6-digit code"); self.fp_otp.setMaxLength(6)
        lay.addWidget(self.fp_otp)

        lay.addWidget(_field_lbl("New password (min 8 characters)"))
        self.fp_pass = QLineEdit(); self.fp_pass.setEchoMode(QLineEdit.EchoMode.Password)
        lay.addWidget(self.fp_pass)

        lay.addWidget(_field_lbl("Confirm new password"))
        self.fp_pass2 = QLineEdit(); self.fp_pass2.setEchoMode(QLineEdit.EchoMode.Password)
        lay.addWidget(self.fp_pass2)

        lay.addSpacing(6)
        self.fp_btn = _primary_btn("Reset password", self._confirm_forgot, 40)
        lay.addWidget(self.fp_btn)
        return self._wrap_auth_split(box, scrollable=False)

    # ── Navigation & Helpers ─────────────────────────────────────────────────
    def _go(self, idx: int):
        self.stack.setCurrentIndex(idx)
        for lbl in (self.login_err, self.su_err, self.su_ok, self.fp_err, self.fp_ok):
            lbl.hide()
        # Once user reaches Account / Sign In / Sign Up, mark first-install onboarding completed
        if idx >= 3 and not load_config().get("onboarding_seen"):
            save_config({"onboarding_seen": True})
        if hasattr(self, "_dots_wrap"):
            self._dots_wrap.setVisible(self._tour_mode or idx <= 2)
        active_step = min(3, idx)
        for i, dot in enumerate(self._step_btns):
            if i == active_step:
                dot.setFixedSize(26, 7)
                dot.setStyleSheet(
                    "QPushButton { background-color: #22C55E; border: none; border-radius: 3px; padding: 0; }"
                )
            elif i < active_step:
                dot.setFixedSize(7, 7)
                dot.setStyleSheet(
                    "QPushButton { background-color: #166534; border: none; border-radius: 3px; padding: 0; }"
                    "QPushButton:hover { background-color: #4ADE80; }"
                )
            else:
                dot.setFixedSize(7, 7)
                dot.setStyleSheet(
                    "QPushButton { background-color: #334155; border: none; border-radius: 3px; padding: 0; }"
                    "QPushButton:hover { background-color: #64748B; }"
                )
        if idx == 4:
            self.email_input.setFocus()

    def _toggle_pwd(self):
        if self.pass_input.echoMode() == QLineEdit.EchoMode.Password:
            self.pass_input.setEchoMode(QLineEdit.EchoMode.Normal)
            self.eye_btn.setText("Hide")
        else:
            self.pass_input.setEchoMode(QLineEdit.EchoMode.Password)
            self.eye_btn.setText("Show")

    def _update_server_label(self):
        self.server_lbl.setText(f"Server: {load_config().get('server_url', '')}")

    def _open_server_cfg(self):
        if ServerConfigDialog(self).exec() == QDialog.DialogCode.Accepted:
            self._update_server_label()
            self._fetch_public_site_config()

    # ── Auth Actions ─────────────────────────────────────────────────────────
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
            self.login_btn.setText("Sign in")
            save_config({"onboarding_seen": True})
            self.authenticated.emit(data)
            self.accept()

        def on_err(msg):
            self.login_btn.setEnabled(True)
            self.login_btn.setText("Sign in")
            self.login_err.setText(msg)
            self.login_err.show()

        run_async(api.login, on_success=on_ok, on_error=on_err, email=email, password=pwd, store_code=code)

    def _send_signup_otp(self):
        email = self.su_email.text().strip().lower()
        if not email or "@" not in email:
            self.su_err.setText("Enter a valid email address first.")
            self.su_err.show(); return
        self.su_err.hide(); self.su_ok.hide()
        self.send_otp_btn.setEnabled(False)
        self.send_otp_btn.setText("Sending…")

        def on_ok(data):
            self.send_otp_btn.setEnabled(True); self.send_otp_btn.setText("Resend OTP")
            msg = (data or {}).get("message") or f"6-digit code sent to {email}."
            dbg = (data or {}).get("debug_otp")
            if dbg:
                self.su_otp.setText(str(dbg))
                msg += f"  (Dev code: {dbg})"
            self.su_ok.setText(msg); self.su_ok.show()

        def on_err(msg):
            self.send_otp_btn.setEnabled(True); self.send_otp_btn.setText("Send OTP")
            self.su_err.setText(msg); self.su_err.show()

        run_async(api.post, on_success=on_ok, on_error=on_err, path="/saas/signup/send-email-otp/", json_body={"email": email}, auth=False)

    def _verify_signup_otp(self):
        email = self.su_email.text().strip().lower()
        otp = self.su_otp.text().strip()
        if len(otp) != 6:
            self.su_err.setText("Enter the 6-digit OTP sent to your email.")
            self.su_err.show(); return
        self.su_err.hide(); self.su_ok.hide()
        self.verify_otp_btn.setEnabled(False)

        def on_ok(data):
            self.verify_otp_btn.setEnabled(True)
            self._email_verified_token = (data or {}).get("email_verification_token") or (data or {}).get("verification_token") or ""
            self._verified_email = email
            self.verify_otp_btn.setText("Verified")
            self.su_ok.setText("Email verified. Complete the remaining fields to create your store.")
            self.su_ok.show()

        def on_err(msg):
            self.verify_otp_btn.setEnabled(True)
            self.su_err.setText(msg); self.su_err.show()

        run_async(api.post, on_success=on_ok, on_error=on_err, path="/saas/signup/verify-email-otp/", json_body={"email": email, "otp": otp}, auth=False)

    def _do_signup(self):
        self.su_err.hide(); self.su_ok.hide()
        biz = self.su_biz.text().strip()
        owner = self.su_owner.text().strip()
        phone = self.su_phone.text().strip()
        email = self.su_email.text().strip().lower()
        if not biz or not owner or not phone or not email:
            self.su_err.setText("Store name, owner name, mobile number, and email are required.")
            self.su_err.show(); return
        if not self.su_city.text().strip() or not self.su_state.text().strip():
            self.su_err.setText("City and State / Region are required.")
            self.su_err.show(); return
        if not self._email_verified_token or self._verified_email != email:
            self.su_err.setText("Please verify your email address with OTP before continuing.")
            self.su_err.show(); return
        if len(self.su_pass.text()) < 6 or self.su_pass.text() != self.su_pass2.text():
            self.su_err.setText("Passwords must match and be at least 6 characters.")
            self.su_err.show(); return
        if not self.su_terms.isChecked():
            self.su_err.setText("Please accept the Terms of Service & Privacy Policy.")
            self.su_err.show(); return

        sel_iso = self.su_country.currentData() or "IN"
        dial_code, curr_sym, curr_code, min_d = "+91", "₹", "INR", 10
        for iso, _clbl, dc, sym, cc, md in COUNTRY_PRESETS:
            if iso == sel_iso:
                dial_code, curr_sym, curr_code, min_d = dc, sym, cc, md
                break

        b_type = self.su_type.currentData() or "GENERAL_GROCERY"
        payload = {
            "business_name": biz,
            "owner_name": owner,
            "phone": phone,
            "email": email,
            "business_type": b_type,
            "city": self.su_city.text().strip(),
            "state": self.su_state.text().strip(),
            "password": self.su_pass.text(),
            "plan_code": "OFFLINE_POS",
            "billing_cycle": "MONTHLY",
            "currency": "INR" if curr_code == "INR" else "USD",
            "terms_accepted": True,
            "email_verification_token": self._email_verified_token,
            "device_id": load_config().get("device_id", ""),
        }
        self.su_btn.setEnabled(False)
        self.su_btn.setText("Creating workspace…")

        def on_ok(data):
            self.su_btn.setEnabled(True)
            self.su_btn.setText("Create store account & start free trial")
            tok = (data or {}).get("token") or (data or {}).get("access") or ""
            user = (data or {}).get("user") or {}
            save_config({
                "country_code": sel_iso,
                "phone_dial_code": dial_code,
                "phone_min_digits": min_d,
                "currency_symbol": curr_sym,
                "currency_code": curr_code,
                "business_profile": b_type,
                "show_quick_setup_guide": True,
            })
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
                self._go(4)

        def on_err(msg):
            self.su_btn.setEnabled(True)
            self.su_btn.setText("Create store account & start free trial")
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
            self._go(4)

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
