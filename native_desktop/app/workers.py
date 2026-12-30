"""Bulletproof background worker helper for PySide6 / Python 3.10–3.14.
Uses Python daemon threads + a singleton main-thread QObject signal dispatcher
(QueuedConnection) so callbacks ALWAYS fire safely on the Qt GUI thread with
zero QRunnable garbage-collection bugs or segfaults.
"""
import threading
from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal, Slot


class _MainDispatcher(QObject):
    dispatch = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.dispatch.connect(self._run_on_main, Qt.ConnectionType.QueuedConnection)

    @Slot(object, object)
    def _run_on_main(self, callback, payload):
        if callable(callback):
            try:
                callback(payload)
            except RuntimeError:
                # Target widget was already closed/destroyed
                pass


_dispatcher: _MainDispatcher | None = None
_lock = threading.Lock()


def _get_dispatcher() -> _MainDispatcher:
    global _dispatcher
    with _lock:
        if _dispatcher is None:
            _dispatcher = _MainDispatcher()
            app = QCoreApplication.instance()
            if app is not None:
                _dispatcher.moveToThread(app.thread())
        return _dispatcher


def run_async(fn, on_success=None, on_error=None, on_finished=None, *args, **kwargs):
    disp = _get_dispatcher()

    def _safe_emit(cb, payload):
        try:
            disp.dispatch.emit(cb, payload)
        except RuntimeError:
            pass

    def _job():
        try:
            result = fn(*args, **kwargs)
            if on_success is not None:
                _safe_emit(on_success, result)
        except Exception as exc:
            if on_error is not None:
                _safe_emit(on_error, str(exc))
        finally:
            if on_finished is not None:
                _safe_emit(lambda _: on_finished(), None)

    t = threading.Thread(target=_job, daemon=True)
    t.start()
    return t
