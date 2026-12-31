"""
ExiDash Non-Blocking Touch Screen Keyboard & Retail Numpad (Windows & Linux)
============================================================================
Designed specifically for retail POS counters:
  • NEVER steals focus from active inputs (WindowDoesNotAcceptFocus + NoFocus keys)
  • Physical keyboard & USB/Bluetooth barcode scanners ALWAYS work 100% simultaneously
  • Smart Popup Protection: NEVER auto-pops over dialogs/popups by default!
    - 'manual'         : Only opens when cashier taps the taskbar ⌨ button
    - 'auto_main_only' : Auto-opens on main screens; NEVER auto-opens inside popups/dialogs
    - 'auto_all'       : Full kiosk mode for keyboard-less touch terminals
  • Dual Layout: Full QWERTY + Compact Retail Numpad (auto-selects based on field type)
  • Smart Positioning: Docks cleanly at screen bottom without covering the active input
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..config import load_config

_KB_INSTANCE: "TouchKeyboardPopup | None" = None
_MGR_INSTANCE: "TouchKeyboardManager | None" = None


def _is_editable_widget(w: QWidget | None) -> bool:
    if w is None:
        return False
    if isinstance(w, QLineEdit):
        return not w.isReadOnly() and w.isEnabled()
    if isinstance(w, (QPlainTextEdit, QTextEdit)):
        return not w.isReadOnly() and w.isEnabled()
    if isinstance(w, QAbstractSpinBox):
        return not w.isReadOnly() and w.isEnabled()
    if isinstance(w, QComboBox) and w.isEditable() and w.lineEdit() is not None:
        return not w.lineEdit().isReadOnly() and w.isEnabled()
    return False


def _is_inside_popup_dialog(w: QWidget | None) -> bool:
    """Returns True if widget lives inside a modal/popup QDialog (excluding LoginWindow)."""
    if w is None:
        return False
    win = w.window()
    if win is None:
        return False
    if win.__class__.__name__ == "LoginWindow":
        return False
    return isinstance(win, QDialog)


def _prefers_numpad(w: QWidget | None) -> bool:
    if w is None:
        return False
    if isinstance(w, QAbstractSpinBox):
        return True
    if isinstance(w, QLineEdit):
        # Check parent — QSpinBox/QDoubleSpinBox internal QLineEdit!
        if isinstance(w.parent(), QAbstractSpinBox):
            return True
        from PySide6.QtGui import QDoubleValidator, QIntValidator
        if isinstance(w.validator(), (QIntValidator, QDoubleValidator)):
            return True
        hints = w.inputMethodHints()
        if hints & (Qt.InputMethodHint.ImhDigitsOnly | Qt.InputMethodHint.ImhFormattedNumbersOnly | Qt.InputMethodHint.ImhPreferNumbers):
            return True
        ph = (w.placeholderText() or "").lower()
        obj = (w.objectName() or "").lower()
        num_words = (
            "phone", "mobile", "pin", "otp", "amount", "price", "mrp", "qty",
            "quantity", "₹", "cash", "credit", "hsn", "gst %", "discount",
            "barcode", "gtin", "plu", "number", "contact", "10-digit",
        )
        if any(k in ph for k in num_words) or any(k in obj for k in ("phone", "pin", "qty", "price", "cash", "amt", "num", "mrp")):
            return True
    return False


class _KeyBtn(QPushButton):
    """Touch-sized key button that NEVER steals focus from active input."""

    def __init__(self, text: str, variant: str = "key", min_w: int = 44, min_h: int = 46):
        super().__init__(text)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(min_w)
        self.setFixedHeight(min_h)
        self.setProperty("kb_role", variant)


class TouchKeyboardPopup(QFrame):
    """Sleek floating Midnight Slate touch keyboard + retail numpad."""

    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("TouchKbRoot")
        self._shift = False
        self._caps = False
        self._drag_pos: QPoint | None = None
        self._letter_btns: list[tuple[_KeyBtn, str]] = []
        self._user_moved = False
        self._last_target: QWidget | None = None

        self.setStyleSheet(
            """
            QFrame#TouchKbRoot {
                background: #0B1220;
                border: 1.5px solid #2A3F63;
                border-radius: 14px;
            }
            QFrame#TouchKbRoot QPushButton[kb_role="key"] {
                background: #172338;
                color: #F8FAFC;
                border: 1px solid #2A3D5E;
                border-radius: 8px;
                padding: 0px 4px;
                font-size: 15px;
                font-weight: 700;
            }
            QFrame#TouchKbRoot QPushButton[kb_role="key"]:hover { background: #223352; }
            QFrame#TouchKbRoot QPushButton[kb_role="key"]:pressed { background: #16A34A; color: #FFFFFF; }
            QFrame#TouchKbRoot QPushButton[kb_role="fn"] {
                background: #1E293B;
                color: #CBD5E1;
                border: 1px solid #334155;
                border-radius: 8px;
                padding: 0px 8px;
                font-size: 12.5px;
                font-weight: 700;
            }
            QFrame#TouchKbRoot QPushButton[kb_role="fn"]:hover { background: #2A3B54; color: #F8FAFC; }
            QFrame#TouchKbRoot QPushButton[kb_role="fn"]:pressed { background: #3B82F6; color: #FFFFFF; }
            QFrame#TouchKbRoot QPushButton[kb_role="active"] {
                background: #1E3A5F;
                color: #93C5FD;
                border: 1px solid #3B82F6;
                border-radius: 8px;
                padding: 0px 8px;
                font-size: 12.5px;
                font-weight: 800;
            }
            QFrame#TouchKbRoot QPushButton[kb_role="enter"] {
                background: #16A34A;
                color: #FFFFFF;
                border: 1px solid #15803D;
                border-radius: 8px;
                padding: 0px 8px;
                font-size: 13.5px;
                font-weight: 800;
            }
            QFrame#TouchKbRoot QPushButton[kb_role="enter"]:hover { background: #15803D; }
            QFrame#TouchKbRoot QPushButton[kb_role="danger"] {
                background: #2C161D;
                color: #FCA5A5;
                border: 1px solid #6E2534;
                border-radius: 8px;
                padding: 0px 6px;
                font-size: 13px;
                font-weight: 700;
            }
            QFrame#TouchKbRoot QPushButton[kb_role="danger"]:hover { background: #451E28; }
            QFrame#TouchKbRoot QPushButton[kb_role="cash"] {
                background: #10241A;
                color: #4ADE80;
                border: 1px solid #1E4D31;
                border-radius: 8px;
                padding: 0px 6px;
                font-size: 13px;
                font-weight: 800;
            }
            QFrame#TouchKbRoot QPushButton[kb_role="cash"]:hover { background: #153625; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 10)
        root.setSpacing(8)

        # Elevated, taller draggable top header strip (click & drag anywhere here to move!)
        self._header_bar = QFrame()
        self._header_bar.setObjectName("TouchKbHeader")
        self._header_bar.setFixedHeight(44)
        self._header_bar.setCursor(Qt.CursorShape.SizeAllCursor)
        self._header_bar.setStyleSheet(
            "QFrame#TouchKbHeader { background: #131E31; border-bottom: 1px solid #24344F; "
            "border-top-left-radius: 13px; border-top-right-radius: 13px; }"
        )
        bar = QHBoxLayout(self._header_bar)
        bar.setContentsMargins(14, 6, 10, 6)
        bar.setSpacing(8)

        self._drag_lbl = QLabel("⠿  Drag to move  ·  Keyboard")
        self._drag_lbl.setCursor(Qt.CursorShape.SizeAllCursor)
        self._drag_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #CBD5E1; background: transparent;")
        bar.addWidget(self._drag_lbl, 1)

        grip = QFrame()
        grip.setFixedSize(44, 4)
        grip.setStyleSheet("background: #3B5278; border-radius: 2px; border: none;")
        bar.addWidget(grip)
        bar.addStretch(1)

        self._mode_btn = _KeyBtn("123", "fn", min_w=78, min_h=30)
        self._mode_btn.clicked.connect(self.toggle_layout_mode)
        bar.addWidget(self._mode_btn)

        hide_btn = _KeyBtn("Hide ⌄", "fn", min_w=72, min_h=30)
        hide_btn.clicked.connect(self.hide)
        bar.addWidget(hide_btn)
        root.addWidget(self._header_bar)

        body_wrap = QWidget()
        body_wrap.setStyleSheet("background: transparent;")
        body_lay = QVBoxLayout(body_wrap)
        body_lay.setContentsMargins(10, 0, 10, 0)
        body_lay.setSpacing(0)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("background: transparent;")
        self.stack.addWidget(self._build_qwerty())
        self.stack.addWidget(self._build_numpad())
        body_lay.addWidget(self.stack)
        root.addWidget(body_wrap)

        self.set_mode("qwerty")

    def _build_qwerty(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        # Row 1: Numbers + Backspace
        r1 = QHBoxLayout(); r1.setSpacing(5)
        for ch in "1234567890":
            b = _KeyBtn(ch, "key", 52, 44)
            b.clicked.connect(lambda _c=False, t=ch: self._type_text(t))
            r1.addWidget(b, 1)
        bk = _KeyBtn("⌫", "danger", 72, 44)
        bk.clicked.connect(lambda: self._send_special_key(Qt.Key.Key_Backspace))
        r1.addWidget(bk, 1)
        vl.addLayout(r1)

        # Row 2: QWERTYUIOP
        r2 = QHBoxLayout(); r2.setSpacing(5)
        for ch in "qwertyuiop":
            b = _KeyBtn(ch, "key", 52, 46)
            b.clicked.connect(lambda _c=False, t=ch: self._type_letter(t))
            self._letter_btns.append((b, ch))
            r2.addWidget(b, 1)
        vl.addLayout(r2)

        # Row 3: ASDFGHJKL@
        r3 = QHBoxLayout(); r3.setSpacing(5)
        for ch in "asdfghjkl":
            b = _KeyBtn(ch, "key", 52, 46)
            b.clicked.connect(lambda _c=False, t=ch: self._type_letter(t))
            self._letter_btns.append((b, ch))
            r3.addWidget(b, 1)
        at_b = _KeyBtn("@", "fn", 52, 46)
        at_b.clicked.connect(lambda: self._type_text("@"))
        r3.addWidget(at_b, 1)
        vl.addLayout(r3)

        # Row 4: Shift + ZXCVBNM + . - + Enter
        r4 = QHBoxLayout(); r4.setSpacing(5)
        self._shift_btn = _KeyBtn("⇧ Shift", "fn", 78, 46)
        self._shift_btn.clicked.connect(self._toggle_shift)
        r4.addWidget(self._shift_btn, 1)
        for ch in "zxcvbnm":
            b = _KeyBtn(ch, "key", 50, 46)
            b.clicked.connect(lambda _c=False, t=ch: self._type_letter(t))
            self._letter_btns.append((b, ch))
            r4.addWidget(b, 1)
        for sym in (".", "-"):
            sb = _KeyBtn(sym, "fn", 44, 46)
            sb.clicked.connect(lambda _c=False, t=sym: self._type_text(t))
            r4.addWidget(sb, 1)
        ent = _KeyBtn("↵ Enter", "enter", 90, 46)
        ent.clicked.connect(lambda: self._send_special_key(Qt.Key.Key_Return))
        r4.addWidget(ent, 2)
        vl.addLayout(r4)

        # Row 5: 123, Comma, Space, Slash, Clear
        r5 = QHBoxLayout(); r5.setSpacing(5)
        n_sw = _KeyBtn("123", "fn", 76, 44)
        n_sw.clicked.connect(lambda: self.set_mode("numpad"))
        r5.addWidget(n_sw, 1)
        for sym in (",", "/"):
            sb = _KeyBtn(sym, "fn", 48, 44)
            sb.clicked.connect(lambda _c=False, t=sym: self._type_text(t))
            r5.addWidget(sb, 1)
        sp = _KeyBtn("Space", "key", 240, 44)
        sp.clicked.connect(lambda: self._type_text(" "))
        r5.addWidget(sp, 5)
        clr = _KeyBtn("Clear", "danger", 76, 44)
        clr.clicked.connect(self._clear_focused)
        r5.addWidget(clr, 1)
        vl.addLayout(r5)
        return w

    def _build_numpad(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        # Top quick-amount row (handy for Cash / Discount / Qty)
        qr = QHBoxLayout(); qr.setSpacing(6)
        for amt in ("10", "50", "100", "500"):
            qb = _KeyBtn(f"₹{amt}", "cash", 68, 38)
            qb.clicked.connect(lambda _c=False, v=amt: self._replace_numeric(v))
            qr.addWidget(qb, 1)
        vl.addLayout(qr)

        grid = QGridLayout()
        grid.setSpacing(6)
        rows = [
            ("7", "8", "9"),
            ("4", "5", "6"),
            ("1", "2", "3"),
            ("0", "00", "."),
        ]
        for r_idx, row_vals in enumerate(rows):
            for c_idx, val in enumerate(row_vals):
                b = _KeyBtn(val, "key", 72, 50)
                b.clicked.connect(lambda _c=False, t=val: self._type_text(t))
                grid.addWidget(b, r_idx, c_idx)

        bk = _KeyBtn("⌫", "danger", 88, 50)
        bk.clicked.connect(lambda: self._send_special_key(Qt.Key.Key_Backspace))
        grid.addWidget(bk, 0, 3)

        clr = _KeyBtn("Clear", "danger", 88, 50)
        clr.clicked.connect(self._clear_focused)
        grid.addWidget(clr, 1, 3)

        abc = _KeyBtn("ABC", "fn", 88, 50)
        abc.clicked.connect(lambda: self.set_mode("qwerty"))
        grid.addWidget(abc, 2, 3)

        ent = _KeyBtn("↵ Enter", "enter", 88, 50)
        ent.clicked.connect(lambda: self._send_special_key(Qt.Key.Key_Return))
        grid.addWidget(ent, 3, 3)
        vl.addLayout(grid)
        return w

    def set_mode(self, mode: str):
        if mode == "numpad":
            self.stack.setCurrentIndex(1)
            self._drag_lbl.setText("⠿  Drag to move · Numpad")
            self._mode_btn.setText("ABC")
            self.setFixedSize(400, 342)
        else:
            self.stack.setCurrentIndex(0)
            self._drag_lbl.setText("⠿  Drag to move · Touch Keyboard")
            self._mode_btn.setText("123 Numpad")
            self.setFixedSize(764, 330)
        if not self._user_moved:
            self.position_smart(self._target_widget())

    def toggle_layout_mode(self):
        self.set_mode("qwerty" if self.stack.currentIndex() == 1 else "numpad")

    def _toggle_shift(self):
        if not self._shift and not self._caps:
            self._shift = True
        elif self._shift and not self._caps:
            self._caps = True
        else:
            self._shift = False
            self._caps = False
        self._refresh_shift_visuals()

    def _refresh_shift_visuals(self):
        upper = self._shift or self._caps
        for btn, ch in self._letter_btns:
            btn.setText(ch.upper() if upper else ch.lower())
        self._shift_btn.setText("⇪ CAPS" if self._caps else ("⇧ SHIFT" if self._shift else "⇧ Shift"))
        self._shift_btn.setProperty("kb_role", "active" if upper else "fn")
        self._shift_btn.style().unpolish(self._shift_btn)
        self._shift_btn.style().polish(self._shift_btn)

    def remember_target(self, w: QWidget | None):
        if _is_editable_widget(w):
            self._last_target = w

    def _target_widget(self) -> QWidget | None:
        fw = QApplication.focusWidget()
        if isinstance(fw, QComboBox) and fw.isEditable() and fw.lineEdit() is not None:
            fw = fw.lineEdit()
        if _is_editable_widget(fw):
            self._last_target = fw
            return fw
        lt = self._last_target
        if lt is not None:
            try:
                import shiboken6
                if shiboken6.isValid(lt) and lt.isVisible() and _is_editable_widget(lt):
                    if isinstance(lt, QComboBox) and lt.isEditable() and lt.lineEdit() is not None:
                        return lt.lineEdit()
                    return lt
            except Exception:
                pass
            self._last_target = None
        return None

    def _type_letter(self, ch: str):
        out = ch.upper() if (self._shift or self._caps) else ch.lower()
        self._type_text(out)
        if self._shift and not self._caps:
            self._shift = False
            self._refresh_shift_visuals()

    def _type_text(self, text: str):
        target = self._target_widget()
        if target is None or not _is_editable_widget(target):
            return
        for ch in text:
            ev_p = QKeyEvent(QEvent.Type.KeyPress, 0, Qt.KeyboardModifier.NoModifier, ch)
            ev_r = QKeyEvent(QEvent.Type.KeyRelease, 0, Qt.KeyboardModifier.NoModifier, ch)
            QApplication.sendEvent(target, ev_p)
            QApplication.sendEvent(target, ev_r)

    def _send_special_key(self, key: Qt.Key):
        target = self._target_widget()
        if target is None or not _is_editable_widget(target):
            return
        ev_p = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        ev_r = QKeyEvent(QEvent.Type.KeyRelease, key, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(target, ev_p)
        QApplication.sendEvent(target, ev_r)

    def _clear_focused(self):
        target = self._target_widget()
        if target is None:
            return
        if isinstance(target, QLineEdit):
            target.clear()
        elif isinstance(target, (QPlainTextEdit, QTextEdit)):
            target.clear()
        elif isinstance(target, QAbstractSpinBox):
            le = target.lineEdit()
            if le is not None:
                le.selectAll()
                self._send_special_key(Qt.Key.Key_Backspace)

    def _replace_numeric(self, val_str: str):
        target = self._target_widget()
        if target is None:
            return
        if isinstance(target, QLineEdit):
            target.setText(val_str)
        elif isinstance(target, QAbstractSpinBox):
            le = target.lineEdit()
            if le is not None:
                le.selectAll()
                self._type_text(val_str)

    def position_smart(self, focus_w: QWidget | None = None):
        """
        Dynamic collision-free placement — NEVER fixed and NEVER covers the active text/number field!
        Tries in order:
          1. Directly below the active input (14px clearance)
          2. Directly above the active input (14px clearance)
          3. Right or Left side of the active input (great for tall split panels / Numpad!)
          4. Whichever screen edge (bottom or top) is farthest from the active input
        """
        from PySide6.QtCore import QRect
        app = QApplication.instance()
        screen = None
        if focus_w is not None and focus_w.window() is not None:
            screen = focus_w.window().screen()
        if screen is None and app is not None:
            screen = app.primaryScreen()
        if screen is None:
            return

        g = screen.availableGeometry()
        kb_w, kb_h = self.width(), self.height()
        margin = 10
        top_lim = g.y() + 42
        bot_lim = g.y() + g.height() - 46  # keep bottom taskbar clearly visible!

        def _clamp(px: int, py: int) -> tuple[int, int]:
            cx = max(g.x() + margin, min(px, g.x() + g.width() - kb_w - margin))
            cy = max(top_lim, min(py, bot_lim - kb_h))
            return cx, cy

        if focus_w is None or not focus_w.isVisible():
            cx, cy = _clamp(g.x() + (g.width() - kb_w) // 2, bot_lim - kb_h)
            self.move(cx, cy)
            return

        try:
            tl = focus_w.mapToGlobal(QPoint(0, 0))
            fw_rect = QRect(tl.x(), tl.y(), max(40, focus_w.width()), max(28, focus_w.height()))
            # Pad active field rect slightly so keyboard leaves breathing room around the cursor/label
            avoid = fw_rect.adjusted(-10, -14, 10, 14)
        except Exception:
            cx, cy = _clamp(g.x() + (g.width() - kb_w) // 2, bot_lim - kb_h)
            self.move(cx, cy)
            return

        fw_cx = fw_rect.center().x()
        fw_cy = fw_rect.center().y()
        candidates = [
            # 1) Directly below the focused input
            _clamp(fw_cx - kb_w // 2, avoid.bottom() + 4),
            # 2) Directly above the focused input
            _clamp(fw_cx - kb_w // 2, avoid.top() - kb_h - 4),
            # 3) Cleanly to the right of the focused input
            _clamp(avoid.right() + 12, fw_cy - kb_h // 2),
            # 4) Cleanly to the left of the focused input
            _clamp(avoid.left() - kb_w - 12, fw_cy - kb_h // 2),
            # 5) Bottom-center of screen
            _clamp(g.x() + (g.width() - kb_w) // 2, bot_lim - kb_h),
            # 6) Top-center of screen
            _clamp(g.x() + (g.width() - kb_w) // 2, top_lim),
        ]

        # Pick the FIRST candidate that has ZERO overlap with the focused input!
        for cx, cy in candidates:
            cand_rect = QRect(cx, cy, kb_w, kb_h)
            if not cand_rect.intersects(avoid):
                self.move(cx, cy)
                return

        # Fallback: pick candidate with smallest overlap area
        best_pt = candidates[0]
        best_area = 10**12
        for cx, cy in candidates:
            inter = QRect(cx, cy, kb_w, kb_h).intersected(avoid)
            area = max(0, inter.width()) * max(0, inter.height())
            if area < best_area:
                best_area = area
                best_pt = (cx, cy)
        self.move(best_pt[0], best_pt[1])

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 46:
            # Prefer native OS compositor move (works smoothly on Windows, X11 AND Ubuntu Wayland!)
            self._user_moved = True
            wh = self.windowHandle()
            if wh is not None and wh.startSystemMove():
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            self._user_moved = True
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)


class TouchKeyboardManager(QObject):
    """
    Application-wide manager that respects:
      - 'manual'         : Never auto-opens (user controls via taskbar ⌨ button)
      - 'auto_main_only' : Auto-opens on main screen taps, NEVER auto-pops over popups/dialogs!
      - 'auto_all'       : Auto-opens on all editable fields
    """

    def __init__(self, app: QApplication):
        super().__init__(app)
        self._app = app
        self._auto_opened = False
        self._last_editable: QWidget | None = None
        app.focusChanged.connect(self._on_focus_changed)

    def _on_focus_changed(self, _old: QWidget | None, new: QWidget | None):
        cfg = load_config()
        kb_mode = str(cfg.get("touch_keyboard_mode") or "manual").strip().lower()
        kb = get_touch_keyboard(create=False)
        if _is_editable_widget(new):
            self._last_editable = new
            if kb is not None:
                kb.remember_target(new)

        # If a popup/dialog opens while keyboard was auto-opened and mode != auto_all, hide cleanly!
        if new is not None and _is_inside_popup_dialog(new) and kb_mode != "auto_all":
            if kb is not None and kb.isVisible() and self._auto_opened:
                kb.hide()
                self._auto_opened = False
            return

        # If user manually opened the keyboard, auto-switch QWERTY <-> Numpad AND reposition away from active field!
        if kb is not None and kb.isVisible() and _is_editable_widget(new):
            kb.set_mode("numpad" if _prefers_numpad(new) else "qwerty")
            # Always keep the newly tapped input uncovered (unless user dragged it explicitly to a safe spot)
            kb.position_smart(new)
            return

        if kb_mode == "manual":
            return

        if _is_editable_widget(new):
            if kb_mode == "auto_main_only" and _is_inside_popup_dialog(new):
                return
            kb = get_touch_keyboard(create=True)
            kb._user_moved = False
            kb.set_mode("numpad" if _prefers_numpad(new) else "qwerty")
            kb.position_smart(new)
            kb.show()
            self._auto_opened = True
        elif kb is not None and kb.isVisible() and self._auto_opened:
            # Delay slightly so clicking a key or moving between fields doesn't flicker
            QTimer.singleShot(120, self._maybe_auto_hide)

    def _maybe_auto_hide(self):
        if not self._auto_opened:
            return
        fw = QApplication.focusWidget()
        if _is_editable_widget(fw):
            return
        kb = get_touch_keyboard(create=False)
        if kb is not None and kb.isVisible():
            kb.hide()
            self._auto_opened = False


def get_touch_keyboard(create: bool = False) -> TouchKeyboardPopup | None:
    global _KB_INSTANCE
    if _KB_INSTANCE is not None:
        try:
            import shiboken6
            if not shiboken6.isValid(_KB_INSTANCE):
                _KB_INSTANCE = None
        except Exception:
            pass
    if _KB_INSTANCE is None and create:
        _KB_INSTANCE = TouchKeyboardPopup()
    return _KB_INSTANCE


def toggle_touch_keyboard(preferred_mode: str | None = None) -> bool:
    """Manual 1-tap toggle from taskbar ⌨ button (works anywhere, even inside popups!)."""
    kb = get_touch_keyboard(create=True)
    if kb.isVisible():
        kb.hide()
        if _MGR_INSTANCE is not None:
            _MGR_INSTANCE._auto_opened = False
        return False
    fw = QApplication.focusWidget()
    if not _is_editable_widget(fw) and _MGR_INSTANCE is not None:
        fw = _MGR_INSTANCE._last_editable
    kb.remember_target(fw)
    kb._user_moved = False
    mode = preferred_mode or ("numpad" if _prefers_numpad(fw) else "qwerty")
    kb.set_mode(mode)
    kb.position_smart(fw)
    kb.show()
    if _MGR_INSTANCE is not None:
        _MGR_INSTANCE._auto_opened = False
    return True


def hide_touch_keyboard() -> None:
    kb = get_touch_keyboard(create=False)
    if kb is not None:
        try:
            kb.hide()
        except Exception:
            pass


def install_touch_keyboard_manager(app: QApplication) -> TouchKeyboardManager:
    global _MGR_INSTANCE
    if _MGR_INSTANCE is None:
        _MGR_INSTANCE = TouchKeyboardManager(app)
    return _MGR_INSTANCE
