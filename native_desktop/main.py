#!/usr/bin/env python3
"""Entry point for ExiDash Store POS — Pure Native Qt 6 Desktop Software."""
import os
import sys
import threading
import traceback
from datetime import datetime
try:
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
except Exception:
    pass
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QDialog

from app import APP_NAME, get_app_icon_path
from app.config import get_app_data_dir, load_config, save_config
from app.hardware import init_offline_db
from app.theme import build_qss
from app.windows.login_window import LoginWindow
from app.windows.main_window import MainWindow


def _install_crash_guard():
    """Log unexpected exceptions to rotating app_data/crash.log so the app never dies silently mid-bill."""
    import logging
    from logging.handlers import RotatingFileHandler

    crash_logger = logging.getLogger("exidash.crash")
    crash_logger.setLevel(logging.ERROR)
    try:
        log_path = get_app_data_dir() / "crash.log"
        handler = RotatingFileHandler(str(log_path), maxBytes=512_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("\n[%(asctime)s] %(message)s"))
        crash_logger.addHandler(handler)
    except Exception:
        pass

    def _log_exc(exc_type, exc_val, exc_tb, context: str = "main"):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        try:
            tb_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
            crash_logger.error("(%s)\n%s", context, tb_txt)
        except Exception:
            pass

    def _sys_hook(exc_type, exc_val, exc_tb):
        _log_exc(exc_type, exc_val, exc_tb, "ui")
        sys.__excepthook__(exc_type, exc_val, exc_tb)

    def _thread_hook(args):
        _log_exc(args.exc_type, args.exc_value, args.exc_traceback, f"thread:{getattr(args.thread, 'name', '')}")

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def main() -> int:
    _install_crash_guard()
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ExiDash.StorePOS.Desktop")
        except Exception:
            pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("ExiDash")
    app.setDesktopFileName("exidash-store-pos")
    icon_path = get_app_icon_path()
    if icon_path:
        app.setWindowIcon(QIcon(str(icon_path)))
    app.setStyle("Fusion")
    save_config({"theme": "dark"})
    app.setStyleSheet(build_qss("dark", touch_mode=bool(load_config().get("touch_mode", False))))
    from app.widgets.touch_keyboard import install_touch_keyboard_manager
    install_touch_keyboard_manager(app)

    init_offline_db()

    active_win = {"ref": None}

    def launch_main():
        cfg = load_config()
        if not cfg.get("onboarding_seen"):
            save_config({"onboarding_seen": True})
        user = cfg.get("user") or {}
        stores = user.get("registered_stores_details") or []
        if not cfg.get("active_store_id") and stores:
            first_id = stores[0].get("id") if isinstance(stores[0], dict) else None
            if first_id:
                save_config({"active_store_id": first_id})

        win = MainWindow()
        active_win["ref"] = win
        win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        logout_guard = {"active": False}

        def on_logout():
            if logout_guard["active"]:
                return
            logout_guard["active"] = True
            active_win["ref"] = None
            win.close()
            # Returning users after sign-out go straight to Sign In (no fresh-install tour)
            if show_login("login"):
                launch_main()
            else:
                app.quit()

        win.logout_requested.connect(on_logout, Qt.ConnectionType.QueuedConnection)
        win.show()
        return True

    def show_login(start_page: str = "login") -> bool:
        return LoginWindow(start_page=start_page).exec() == QDialog.DialogCode.Accepted

    cfg = load_config()
    if cfg.get("access_token") and cfg.get("user"):
        if not launch_main():
            return 0
    else:
        # Show Welcome tour ONLY on fresh install; returning PCs go straight to Sign In!
        first_page = "login" if cfg.get("onboarding_seen") else "welcome"
        if not show_login(first_page):
            return 0
        if not launch_main():
            return 0

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
