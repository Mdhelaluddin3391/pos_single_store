#!/usr/bin/env python3
"""Entry point for ExiDash Store POS — Pure Native Qt 6 Desktop Software."""
import sys
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from app import APP_NAME
from app.config import load_config, save_config
from app.hardware import init_offline_db
from app.theme import build_qss
from app.windows.login_window import LoginWindow
from app.windows.main_window import MainWindow
from app.windows.store_picker import StorePickerDialog


def main() -> int:
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("ExiDash")
    app.setStyle("Fusion")
    save_config({"theme": "dark"})
    app.setStyleSheet(build_qss("dark"))

    init_offline_db()

    def launch_main():
        cfg = load_config()
        user = cfg.get("user") or {}
        stores = user.get("registered_stores_details") or []
        if not cfg.get("active_store_id") and len(stores) > 1:
            picker = StorePickerDialog(stores)
            if picker.exec() != QDialog.DialogCode.Accepted:
                return False

        win = MainWindow()

        def on_logout():
            win.close()
            if show_login("welcome"):
                launch_main()
            else:
                app.quit()

        win.logout_requested.connect(on_logout)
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
