"""ExiDash Store POS — Pure Native Python + Qt 6 (PySide6) Desktop Software."""
import sys
from pathlib import Path

__version__ = "1.0.18"
APP_VERSION = __version__
APP_NAME = "ExiDash Store POS"


def get_asset_path(filename: str) -> Path | None:
    """Return path to any bundled file in native_desktop/assets/ (works from source and PyInstaller _MEIPASS)."""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / filename)
    base = Path(__file__).resolve().parent.parent
    candidates.append(base / "assets" / filename)
    for p in candidates:
        if p.exists():
            return p
    return None


def get_app_icon_path() -> Path | None:
    """Return path to bundled app_icon.png (works from source and PyInstaller _MEIPASS)."""
    found = get_asset_path("app_icon.png")
    if found:
        return found
    fallback = Path(__file__).resolve().parent.parent.parent / "store_app" / "assets" / "icon.png"
    return fallback if fallback.exists() else None
