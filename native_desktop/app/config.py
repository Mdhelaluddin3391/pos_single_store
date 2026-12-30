"""OS-standard persistent configuration & secrets storage for ExiDash Store POS."""
import hashlib
import json
import os
import platform
import sys
import uuid
from pathlib import Path

DEFAULT_SERVER_URL = os.environ.get(
    "EXIDASH_SERVER_URL",
    "http://localhost:8010",
).rstrip("/")


def get_app_data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    target = base / "ExiDash-Store-POS"
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_config_path() -> Path:
    return get_app_data_dir() / "config.json"


def get_offline_db_path() -> Path:
    return get_app_data_dir() / "pos_offline.db"


def get_held_bills_path() -> Path:
    return get_app_data_dir() / "held_bills.json"


def get_active_draft_path() -> Path:
    return get_app_data_dir() / "active_draft.json"


def _default_config() -> dict:
    raw_id = f"{platform.system()}|{platform.machine()}|{platform.node()}|{uuid.getnode()}"
    device_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()
    return {
        "server_url": DEFAULT_SERVER_URL,
        "device_id": device_id,
        "access_token": "",
        "refresh_token": "",
        "user": None,
        "active_store_id": None,
        "printer_name": "",
        "label_printer_name": "",
        "a4_printer_name": "",
        "label_protocol": "auto",
        "paper_width": "80mm",
        "auto_print": True,
        "receipt_header": "",
        "receipt_footer": "Thank you for shopping with us!",
        "receipt_logo_path": "",
        "upi_id": "",
        "sound_enabled": True,
        "terminal_name": "Counter 1",
        "theme": "dark",
        "round_off_enabled": True,
        "round_off_mode": "NEAREST",
        "loose_items_enabled": False,
        "loose_billing_mode": "OFF",
        "weight_barcode_prefix": "20",
        "business_profile": "GENERAL_GROCERY",
        "store_features": None,
        "qr_show_pos_popup": True,
        "qr_push_store_app": True,
        "qr_show_customer_window": False,
        "qr_auto_on_split": True,
    }


def load_config() -> dict:
    cfg = _default_config()
    path = get_config_path()
    if path.exists():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                cfg.update(stored)
        except Exception:
            pass
    return cfg


def save_config(updates: dict) -> dict:
    cfg = load_config()
    cfg.update(updates)
    path = get_config_path()
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    return cfg


def clear_session() -> None:
    save_config({"access_token": "", "refresh_token": "", "user": None, "active_store_id": None})


def fmt_inr(value, decimals: int = 2) -> str:
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        num = 0.0
    if decimals == 0:
        return f"₹{num:,.0f}"
    return f"₹{num:,.{decimals}f}"
