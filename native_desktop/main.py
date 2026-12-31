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
    """Log unexpected exceptions to app_data/crash.log so the app never dies silently mid-bill."""
    def _log_exc(exc_type, exc_val, exc_tb, context: str = "main"):
        if issubclass(exc_type, KeyboardInterrupt):
            return
        try:
            log_path = get_app_data_dir() / "crash.log"
            # Cap log file size (~500 KB) for low-disk PCs
            if log_path.exists() and log_path.stat().st_size > 512_000:
                log_path.write_text("", encoding="utf-8")
            tb_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(f"\n[{datetime.now().isoformat()}] ({context})\n{tb_txt}")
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
    app.setStyleSheet(build_qss("dark"))

    init_offline_db()

    def launch_main():
        cfg = load_config()
        user = cfg.get("user") or {}
        stores = user.get("registered_stores_details") or []
        if not cfg.get("active_store_id") and stores:
            first_id = stores[0].get("id") if isinstance(stores[0], dict) else None
            if first_id:
                save_config({"active_store_id": first_id})

        win = MainWindow()
        win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        logout_guard = {"active": False}

        def on_logout():
            if logout_guard["active"]:
                return
            logout_guard["active"] = True
            win.close()
            if show_login("welcome"):
                launch_main()
            else:
                app.quit()

        win.logout_requested.connect(on_logout, Qt.ConnectionType.QueuedConnection)
        win.show()
        return True

    def show_login(start_page: str = "welcome") -> bool:
        return LoginWindow(start_page=start_page).exec() == QDialog.DialogCode.Accepted

    cfg = load_config()
    if cfg.get("access_token") and cfg.get("user"):
        if not launch_main():
            return 0
    else:
        if not show_login("welcome"):
            return 0
        if not launch_main():
            return 0

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
