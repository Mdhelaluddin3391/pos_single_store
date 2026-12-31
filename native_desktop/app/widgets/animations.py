"""Lightweight 60 FPS smooth-motion & pixel-scrolling helpers for ExiDash Store POS.

Design rules (zero lag even on low-end 4GB shop PCs):
  1. NEVER leave QGraphicsOpacityEffect attached permanently — attach ONLY during the
     120-165 ms transition and immediately detach via setGraphicsEffect(None) on finish.
  2. Modal dialogs animate native compositor windowOpacity (GPU-composited on Windows
     DWM & Linux Wayland/X11, zero offscreen pixmap overhead).
  3. Mouse-wheel scrolling uses pixel-level interpolation (OutCubic 130 ms) while
     passing precision laptop touchpads (pixelDelta != 0) natively at 1:1.
  4. POS hot-path actions (barcode scan, cart +/-, checkout) stay 0 ms instant.
"""
from PySide6.QtCore import QEasingCurve, QEvent, QObject, QParallelAnimationGroup, QPoint, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QComboBox,
    QDialog,
    QGraphicsOpacityEffect,
    QScrollArea,
    QScroller,
    QScrollerProperties,
    QStackedWidget,
    QTableWidget,
    QTabWidget,
    QWidget,
)

try:
    from shiboken6 import isValid as _qt_is_valid
except Exception:  # pragma: no cover
    def _qt_is_valid(obj) -> bool:
        return obj is not None


def is_valid_widget(obj) -> bool:
    if obj is None:
        return False
    try:
        return bool(_qt_is_valid(obj))
    except Exception:
        return False


def _ancestor_has_temp_fade(widget: QWidget) -> bool:
    p = widget.parentWidget()
    while p is not None:
        eff = p.graphicsEffect()
        if eff is not None and getattr(eff, "_exidash_temp_fade", False):
            return True
        p = p.parentWidget()
    return False


def fade_in_widget(widget: QWidget | None, duration_ms: int = 135, start_opacity: float = 0.35) -> None:
    """Crisp, crash-proof temporary opacity fade-in that auto-detaches its effect on finish."""
    if not is_valid_widget(widget):
        return
    try:
        if not widget.isVisible():
            return
    except RuntimeError:
        return

    # Never nest a second QGraphicsOpacityEffect inside an ancestor that is already fading
    if _ancestor_has_temp_fade(widget):
        return

    # Never clobber an intentional permanent effect (e.g. drop shadow)
    existing_eff = widget.graphicsEffect()
    if existing_eff is not None and not getattr(existing_eff, "_exidash_temp_fade", False):
        return

    # Stop any in-flight fade on this widget cleanly
    prev_anim = getattr(widget, "_exidash_fade_anim", None)
    if prev_anim is not None and is_valid_widget(prev_anim):
        try:
            prev_anim.stop()
        except RuntimeError:
            pass

    if isinstance(existing_eff, QGraphicsOpacityEffect) and getattr(existing_eff, "_exidash_temp_fade", False):
        eff = existing_eff
    else:
        eff = QGraphicsOpacityEffect(widget)
        eff._exidash_temp_fade = True  # type: ignore[attr-defined]
        widget.setGraphicsEffect(eff)

    eff.setOpacity(max(0.0, min(1.0, float(start_opacity))))

    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(max(50, int(duration_ms)))
    anim.setStartValue(max(0.0, min(1.0, float(start_opacity))))
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    widget._exidash_fade_anim = anim  # type: ignore[attr-defined]

    def _cleanup():
        if not is_valid_widget(widget):
            return
        if getattr(widget, "_exidash_fade_anim", None) is not anim:
            return
        try:
            widget._exidash_fade_anim = None  # type: ignore[attr-defined]
            cur_eff = widget.graphicsEffect()
            if cur_eff is not None and getattr(cur_eff, "_exidash_temp_fade", False):
                widget.setGraphicsEffect(None)
        except RuntimeError:
            pass

    anim.finished.connect(_cleanup)
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)


def _supports_window_opacity() -> bool:
    try:
        plat = (QGuiApplication.platformName() or "").lower()
    except Exception:
        plat = ""
    # Windows DWM, macOS Cocoa, and X11 compositors support QWindow.setOpacity natively.
    # Wayland & offscreen QPA plugins do not support top-level windowOpacity.
    return plat in ("windows", "cocoa", "xcb")


def animate_dialog_in(dialog: QDialog | None, duration_ms: int = 135) -> None:
    """Hardware-composited windowOpacity glide-in on Windows/X11/macOS;
    clean child-content fade fallback on Wayland (zero QPA warnings)."""
    if not is_valid_widget(dialog):
        return
    stop_dialog_animation(dialog)
    if not _supports_window_opacity():
        # On Wayland / offscreen, fade the dialog's layout content cleanly instead of calling setWindowOpacity
        lay = dialog.layout()
        if lay is not None:
            for i in range(lay.count()):
                w = lay.itemAt(i).widget()
                if w is not None and w.isVisible():
                    fade_in_widget(w, duration_ms=duration_ms, start_opacity=0.25)
        return
    try:
        dialog.setWindowOpacity(0.0)
    except RuntimeError:
        return

    anim = QPropertyAnimation(dialog, b"windowOpacity", dialog)
    anim.setDuration(max(50, int(duration_ms)))
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    dialog._exidash_dlg_anim = anim  # type: ignore[attr-defined]

    def _done():
        if not is_valid_widget(dialog):
            return
        if getattr(dialog, "_exidash_dlg_anim", None) is anim:
            dialog._exidash_dlg_anim = None  # type: ignore[attr-defined]
        try:
            dialog.setWindowOpacity(1.0)
        except RuntimeError:
            pass

    anim.finished.connect(_done)
    anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)


def stop_dialog_animation(dialog: QDialog | None) -> None:
    if not is_valid_widget(dialog):
        return
    prev = getattr(dialog, "_exidash_dlg_anim", None)
    if prev is not None and is_valid_widget(prev):
        try:
            prev.stop()
        except RuntimeError:
            pass
    try:
        dialog._exidash_dlg_anim = None  # type: ignore[attr-defined]
        if _supports_window_opacity():
            dialog.setWindowOpacity(1.0)
    except RuntimeError:
        pass


class _SmoothWheelFilter(QObject):
    """Interpolates discrete mouse-wheel notches into smooth 60 FPS pixel scrolling.
    Precision trackpads (pixelDelta != 0) pass straight through natively at 1:1.
    """

    def __init__(self, scroll_area: QAbstractScrollArea, duration_ms: int = 130):
        super().__init__(scroll_area)
        self._area = scroll_area
        self._dur = max(60, int(duration_ms))
        self._anim: QPropertyAnimation | None = None
        self._target: int | None = None
        sb = scroll_area.verticalScrollBar()
        if sb is not None:
            sb.sliderPressed.connect(self._stop)

    def _stop(self):
        if self._anim is not None and is_valid_widget(self._anim):
            try:
                self._anim.stop()
            except RuntimeError:
                pass
        self._target = None

    def _on_done(self):
        self._target = None

    def eventFilter(self, obj, event):
        if event.type() != QEvent.Type.Wheel:
            return False
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return False
        # Native precision touchpad scrolling is already pixel-smooth
        if not event.pixelDelta().isNull():
            self._stop()
            return False
        dy = event.angleDelta().y()
        if dy == 0:
            return False

        sb = self._area.verticalScrollBar()
        if sb is None or sb.maximum() <= sb.minimum():
            return False

        # At scroll boundaries, let outer parent scroll area receive the wheel event
        if (dy > 0 and sb.value() <= sb.minimum()) or (dy < 0 and sb.value() >= sb.maximum()):
            self._stop()
            return False

        notches = dy / 120.0
        single = sb.singleStep()
        step = max(58, min(116, int(single * 3) if single > 0 else 78))
        delta_px = int(round(-notches * step))
        is_running = (
            self._anim is not None
            and is_valid_widget(self._anim)
            and self._anim.state() == QPropertyAnimation.State.Running
            and self._target is not None
        )
        base = self._target if is_running else sb.value()
        target = max(sb.minimum(), min(sb.maximum(), int(base) + delta_px))
        if target == sb.value():
            event.accept()
            return True

        self._target = target
        if self._anim is None or not is_valid_widget(self._anim):
            self._anim = QPropertyAnimation(sb, b"value", self)
            self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._anim.finished.connect(self._on_done)
        else:
            self._anim.stop()

        self._anim.setDuration(self._dur)
        self._anim.setStartValue(sb.value())
        self._anim.setEndValue(target)
        self._anim.start()
        event.accept()
        return True


def enable_smooth_scroll(area: QAbstractScrollArea | None, duration_ms: int = 130) -> None:
    """Enable pixel-level scrolling + smooth mouse-wheel easing on any table/list/scroll area."""
    if not is_valid_widget(area):
        return
    if isinstance(area, QAbstractItemView):
        area.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        area.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    if getattr(area, "_exidash_smooth_scroll_wired", False):
        return
    vp = area.viewport()
    if vp is None:
        return
    flt = _SmoothWheelFilter(area, duration_ms=duration_ms)
    vp.installEventFilter(flt)
    area._exidash_smooth_scroll_filter = flt  # type: ignore[attr-defined]
    # Enable native finger-swipe kinetic touch scrolling on Windows & Linux touchscreens
    try:
        vp.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        QScroller.grabGesture(vp, QScroller.ScrollerGestureType.TouchGesture)
        props = QScroller.scroller(vp).scrollerProperties()
        props.setScrollMetric(
            QScrollerProperties.ScrollMetric.HorizontalOvershootPolicy,
            QScrollerProperties.OvershootPolicy.OvershootAlwaysOff,
        )
        props.setScrollMetric(
            QScrollerProperties.ScrollMetric.VerticalOvershootPolicy,
            QScrollerProperties.OvershootPolicy.OvershootAlwaysOff,
        )
        QScroller.scroller(vp).setScrollerProperties(props)
    except Exception:
        pass
    area._exidash_smooth_scroll_wired = True  # type: ignore[attr-defined]


def _get_or_make_fade_effect(widget: QWidget) -> QGraphicsOpacityEffect | None:
    existing_eff = widget.graphicsEffect()
    if existing_eff is not None and not getattr(existing_eff, "_exidash_temp_fade", False):
        return None
    if isinstance(existing_eff, QGraphicsOpacityEffect) and getattr(existing_eff, "_exidash_temp_fade", False):
        return existing_eff
    eff = QGraphicsOpacityEffect(widget)
    eff._exidash_temp_fade = True  # type: ignore[attr-defined]
    widget.setGraphicsEffect(eff)
    return eff


def _clear_fade_effect(widget: QWidget | None) -> None:
    if not is_valid_widget(widget):
        return
    try:
        cur_eff = widget.graphicsEffect()
        if cur_eff is not None and getattr(cur_eff, "_exidash_temp_fade", False):
            widget.setGraphicsEffect(None)
    except RuntimeError:
        pass


def prime_hidden_fade(widget: QWidget | None) -> None:
    """Set opacity=0.0 BEFORE show() so a newly opening window NEVER flashes bright on frame 1."""
    if not is_valid_widget(widget):
        return
    eff = _get_or_make_fade_effect(widget)
    if eff is not None:
        eff.setOpacity(0.0)


def animate_subwindow_open(sub: QWidget | None, duration_ms: int = 220, slide_px: int = 18) -> None:
    """Silky 60 FPS open/restore glide (opacity 0 -> 1 + subtle 18px rise on floating windows)."""
    if not is_valid_widget(sub):
        return
    target = sub.widget() if hasattr(sub, "widget") and callable(sub.widget) else sub
    if not is_valid_widget(target):
        return

    # Cancel any in-flight open/close group
    prev = getattr(sub, "_exidash_win_anim", None)
    if prev is not None and is_valid_widget(prev):
        try:
            prev.stop()
        except RuntimeError:
            pass
    sub._exidash_closing = False  # type: ignore[attr-defined]

    eff = _get_or_make_fade_effect(target)
    if eff is None:
        return
    eff.setOpacity(0.0)

    def _start():
        if not is_valid_widget(sub) or not is_valid_widget(target) or getattr(sub, "_exidash_closing", False):
            return
        cur_eff = _get_or_make_fade_effect(target)
        if cur_eff is None:
            return
        cur_eff.setOpacity(0.0)
        grp = QParallelAnimationGroup(sub)

        op_anim = QPropertyAnimation(cur_eff, b"opacity", grp)
        op_anim.setDuration(max(80, int(duration_ms)))
        op_anim.setStartValue(0.0)
        op_anim.setEndValue(1.0)
        op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        grp.addAnimation(op_anim)

        if slide_px > 0 and not sub.isMaximized():
            end_pos = sub.pos()
            start_pos = QPoint(end_pos.x(), end_pos.y() + int(slide_px))
            sub.move(start_pos)
            pos_anim = QPropertyAnimation(sub, b"pos", grp)
            pos_anim.setDuration(max(80, int(duration_ms)))
            pos_anim.setStartValue(start_pos)
            pos_anim.setEndValue(end_pos)
            pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            grp.addAnimation(pos_anim)

        sub._exidash_win_anim = grp  # type: ignore[attr-defined]

        def _done():
            if not is_valid_widget(sub):
                return
            if getattr(sub, "_exidash_win_anim", None) is grp:
                sub._exidash_win_anim = None  # type: ignore[attr-defined]
                _clear_fade_effect(target)

        grp.finished.connect(_done)
        grp.start(QParallelAnimationGroup.DeletionPolicy.DeleteWhenStopped)

    # Defer 1 event-loop tick so Qt finishes initial layout before frame 1 of the animation
    QTimer.singleShot(0, _start)


def animate_subwindow_close(sub: QWidget | None, duration_ms: int = 165, slide_px: int = 14, on_done=None) -> None:
    """Silky 60 FPS close/minimize fade-out (opacity 1 -> 0 + subtle 14px drop), then calls on_done()."""
    if not is_valid_widget(sub):
        if callable(on_done):
            on_done()
        return
    if getattr(sub, "_exidash_closing", False):
        return
    if not sub.isVisible():
        if callable(on_done):
            on_done()
        return

    target = sub.widget() if hasattr(sub, "widget") and callable(sub.widget) else sub
    if not is_valid_widget(target):
        if callable(on_done):
            on_done()
        return

    prev = getattr(sub, "_exidash_win_anim", None)
    if prev is not None and is_valid_widget(prev):
        try:
            prev.stop()
        except RuntimeError:
            pass

    eff = _get_or_make_fade_effect(target)
    if eff is None:
        if callable(on_done):
            on_done()
        return

    sub._exidash_closing = True  # type: ignore[attr-defined]
    orig_pos = sub.pos()
    was_floating = not sub.isMaximized()
    eff.setOpacity(1.0)

    grp = QParallelAnimationGroup(sub)
    op_anim = QPropertyAnimation(eff, b"opacity", grp)
    op_anim.setDuration(max(70, int(duration_ms)))
    op_anim.setStartValue(1.0)
    op_anim.setEndValue(0.0)
    op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    grp.addAnimation(op_anim)

    if slide_px > 0 and was_floating:
        pos_anim = QPropertyAnimation(sub, b"pos", grp)
        pos_anim.setDuration(max(70, int(duration_ms)))
        pos_anim.setStartValue(orig_pos)
        pos_anim.setEndValue(QPoint(orig_pos.x(), orig_pos.y() + int(slide_px)))
        pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        grp.addAnimation(pos_anim)

    sub._exidash_win_anim = grp  # type: ignore[attr-defined]

    def _finish():
        if is_valid_widget(sub):
            sub._exidash_closing = False  # type: ignore[attr-defined]
            if getattr(sub, "_exidash_win_anim", None) is grp:
                sub._exidash_win_anim = None  # type: ignore[attr-defined]
            if was_floating:
                try:
                    sub.move(orig_pos)
                except RuntimeError:
                    pass
        _clear_fade_effect(target)
        if callable(on_done):
            on_done()

    grp.finished.connect(_finish)
    grp.start(QParallelAnimationGroup.DeletionPolicy.DeleteWhenStopped)


def attach_smooth_tabs(tab_widget: QTabWidget | None, duration_ms: int = 175) -> None:
    """Idempotently hook QTabWidget tab switches to a crisp, lag-free fade-in."""
    if not is_valid_widget(tab_widget):
        return
    if getattr(tab_widget, "_exidash_smooth_tabs_wired", False):
        return
    tab_widget._exidash_smooth_tabs_wired = True  # type: ignore[attr-defined]

    def _on_tab_changed(_idx: int):
        if not is_valid_widget(tab_widget):
            return
        w = tab_widget.currentWidget()
        if w is not None:
            fade_in_widget(w, duration_ms=duration_ms, start_opacity=0.15)

    tab_widget.currentChanged.connect(_on_tab_changed)


def attach_smooth_stack(stack_widget: QStackedWidget | None, duration_ms: int = 180) -> None:
    """Idempotently hook QStackedWidget page transitions to a smooth fade-in."""
    if not is_valid_widget(stack_widget):
        return
    if getattr(stack_widget, "_exidash_smooth_stack_wired", False):
        return
    stack_widget._exidash_smooth_stack_wired = True  # type: ignore[attr-defined]

    def _on_page_changed(_idx: int):
        if not is_valid_widget(stack_widget):
            return
        w = stack_widget.currentWidget()
        if w is not None:
            fade_in_widget(w, duration_ms=duration_ms, start_opacity=0.15)

    stack_widget.currentChanged.connect(_on_page_changed)


def install_smooth_transitions(root_widget: QWidget | None) -> None:
    """Automatically wire smooth tab fades and pixel-smooth scrolling across an entire app module."""
    if not is_valid_widget(root_widget):
        return
    for tw in root_widget.findChildren(QTabWidget):
        attach_smooth_tabs(tw, duration_ms=175)
    for view in root_widget.findChildren(QAbstractItemView):
        # Skip internal popup list views belonging to QComboBox
        p = view.parentWidget()
        if isinstance(p, QComboBox) or (p is not None and isinstance(p.parentWidget(), QComboBox)):
            continue
        enable_smooth_scroll(view, duration_ms=125)
    for sc in root_widget.findChildren(QScrollArea):
        enable_smooth_scroll(sc, duration_ms=135)
    try:
        from .common import install_table_copy
        for tbl in root_widget.findChildren(QTableWidget):
            install_table_copy(tbl)
    except Exception:
        pass
