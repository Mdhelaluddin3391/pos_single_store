# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for ExiDash Store POS — Single-File Portable Native Executable
(Zero installer required: download & double-click on Windows .exe or Linux binary!).
"""
import sys
from pathlib import Path

block_cipher = None
SPEC_DIR = Path(SPECPATH).resolve()
BRIDGE_DIR = SPEC_DIR.parent / "hardware_bridge"

from PyInstaller.utils.hooks import collect_data_files

datas = [
    (str(BRIDGE_DIR / "offline_store.py"), "hardware_bridge"),
    (str(BRIDGE_DIR / "barcode_labels.py"), "hardware_bridge"),
    (str(BRIDGE_DIR / "pos_thermal_service.py"), "hardware_bridge"),
    (str(BRIDGE_DIR / "transport.py"), "hardware_bridge"),
    (str(BRIDGE_DIR / "pole_display.py"), "hardware_bridge"),
    (str(SPEC_DIR / "assets" / "app_icon.png"), "assets"),
    (str(SPEC_DIR / "assets" / "app_icon.ico"), "assets"),
    (str(SPEC_DIR / "assets" / "welcome_hero.jpg"), "assets"),
]
try:
    datas += collect_data_files("certifi")
except Exception:
    pass

hiddenimports = [
    "offline_store",
    "barcode_labels",
    "pos_thermal_service",
    "transport",
    "pole_display",
    "serial",
    "serial.tools",
    "serial.tools.list_ports",
    "serial.tools.list_ports_common",
    "certifi",
    "qrcode",
    "PIL",
    "PIL.Image",
    "PIL.ImageDraw",
    "PIL.ImageFont",
    "PIL.ImageOps",
    "httpx",
    "h2",
    "hpack",
    "hyperframe",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtWebSockets",
    "PySide6.QtPrintSupport",
    "app.document_printer",
    "app.updater",
    "app.widgets.animations",
    "app.widgets.customer_display",
    "app.widgets.mobile_pairing_dialog",
    "app.widgets.receipt_dialog",
    "app.widgets.terminal_manager",
    "app.widgets.touch_keyboard",
]
if sys.platform == "win32":
    hiddenimports.extend(["win32print", "win32api", "serial.tools.list_ports_windows", "serial.win32"])
else:
    hiddenimports.extend(["serial.tools.list_ports_posix", "serial.tools.list_ports_linux"])

a = Analysis(
    ["main.py"],
    pathex=[str(SPEC_DIR), str(BRIDGE_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "scipy", "pandas"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

_APP_ICON = SPEC_DIR / "assets" / ("app_icon.ico" if sys.platform == "win32" else "app_icon.png")

# Single-file portable binary (NO installer wizard needed!)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ExiDash-Store-POS-Portable",
    icon=str(_APP_ICON) if _APP_ICON.exists() else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
)
