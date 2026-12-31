"""ExiDash Store POS — Pure Native Python + Qt 6 (PySide6) Desktop Software."""
import sys
from pathlib import Path

__version__ = "1.0.14"
APP_NAME = "ExiDash Store POS"


def get_app_icon_path() -> Path | None:
    """Return path to bundled app_icon.png (works from source and PyInstaller _MEIPASS)."""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "app_icon.png")
    base = Path(__file__).resolve().parent.parent
    candidates.append(base / "assets" / "app_icon.png")
    candidates.append(base.parent / "store_app" / "assets" / "icon.png")
    for p in candidates:
        if p.exists():
            return p
    return None
