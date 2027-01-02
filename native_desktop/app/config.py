"""OS-standard persistent configuration & secrets storage for ExiDash Store POS."""
import hashlib
import json
import os
import platform
import re
import sys
import threading
import uuid
from pathlib import Path

COUNTRY_PRESETS: tuple[tuple[str, str, str, str, str, int], ...] = (
    # (iso_code, display_label, dial_code, currency_symbol, currency_code, min_phone_digits)
    ("IN", "India (+91 · ₹ INR)", "+91", "₹", "INR", 10),
    ("AE", "United Arab Emirates (+971 · AED)", "+971", "AED ", "AED", 9),
    ("SA", "Saudi Arabia (+966 · SAR)", "+966", "SAR ", "SAR", 9),
    ("US", "United States (+1 · $ USD)", "+1", "$", "USD", 10),
    ("GB", "United Kingdom (+44 · £ GBP)", "+44", "£", "GBP", 10),
    ("CA", "Canada (+1 · CA$ CAD)", "+1", "CA$", "CAD", 10),
    ("AU", "Australia (+61 · A$ AUD)", "+61", "A$", "AUD", 9),
    ("SG", "Singapore (+65 · S$ SGD)", "+65", "S$", "SGD", 8),
    ("BD", "Bangladesh (+880 · ৳ BDT)", "+880", "৳", "BDT", 10),
    ("NP", "Nepal (+977 · Rs NPR)", "+977", "Rs ", "NPR", 10),
    ("PK", "Pakistan (+92 · Rs PKR)", "+92", "Rs ", "PKR", 10),
    ("MY", "Malaysia (+60 · RM MYR)", "+60", "RM ", "MYR", 9),
    ("OTHER", "Other / Custom Country", "+91", "₹", "INR", 7),
)

LANGUAGE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("en", "English (Default)"),
)

_cfg_lock = threading.Lock()
_cfg_cache: dict | None = None
_cfg_mtime: float = -1.0
_cfg_cached_path: str = ""
_defaults_cache: dict | None = None

DEFAULT_SERVER_URL = os.environ.get(
    "EXIDASH_SERVER_URL",
    "https://exidash.feroxtimes.com",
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
        "receipt_protocol": "auto",
        "label_protocol": "auto",
        "paper_width": "80mm",
        "document_paper_size": "A4",
        "default_bill_mode": "thermal",
        "auto_print": True,
        "receipt_header": "",
        "receipt_footer": "Thank you for shopping with us!",
        "receipt_logo_path": "",
        "upi_id": "",
        "sound_enabled": True,
        "terminal_name": "Counter 1",
        "terminal_id": "POS-001",
        "terminal_bound": False,
        "offline_lease": None,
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
        "customer_display_screen": "auto",
        "customer_display_fullscreen": True,
        "pole_display_enabled": False,
        "pole_display_port": "",
        "pole_display_protocol": "escpos",
        "pole_display_baud": 9600,
        "touch_mode": False,
        "touch_keyboard_mode": "manual",
        "country_code": "IN",
        "phone_dial_code": "+91",
        "phone_min_digits": 10,
        "currency_symbol": "₹",
        "currency_code": "INR",
        "language": "en",
        "onboarding_seen": False,
    }


def load_config() -> dict:
    global _cfg_cache, _cfg_mtime, _cfg_cached_path, _defaults_cache
    path = get_config_path()
    path_s = str(path)
    with _cfg_lock:
        try:
            mtime = path.stat().st_mtime if path.exists() else 0.0
        except OSError:
            mtime = 0.0
        if _cfg_cache is not None and _cfg_cached_path == path_s and _cfg_mtime == mtime:
            return dict(_cfg_cache)
        if _defaults_cache is None:
            _defaults_cache = _default_config()
        cfg = dict(_defaults_cache)
        if mtime > 0.0:
            try:
                stored = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    cfg.update(stored)
            except Exception:
                pass
        _cfg_cache = dict(cfg)
        _cfg_mtime = mtime
        _cfg_cached_path = path_s
        return dict(cfg)


def save_config(updates: dict) -> dict:
    import time as _time
    global _cfg_cache, _cfg_mtime, _cfg_cached_path, _defaults_cache
    path = get_config_path()
    path_s = str(path)
    with _cfg_lock:
        if _defaults_cache is None:
            _defaults_cache = _default_config()
        cfg = dict(_defaults_cache)
        if path.exists():
            try:
                stored = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    cfg.update(stored)
            except Exception:
                if _cfg_cache is not None and _cfg_cached_path == path_s:
                    cfg.update(_cfg_cache)
        elif _cfg_cache is not None and _cfg_cached_path == path_s:
            cfg.update(_cfg_cache)
        cfg.update(updates)
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        payload_bytes = json.dumps(cfg, indent=2).encode("utf-8")
        if os.name == "posix":
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, payload_bytes)
            finally:
                os.close(fd)
        else:
            tmp.write_bytes(payload_bytes)
        last_err = None
        for _attempt in range(5):
            try:
                os.replace(tmp, path)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                _time.sleep(0.04)
        if last_err is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            raise last_err
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        _cfg_cache = dict(cfg)
        _cfg_cached_path = path_s
        try:
            _cfg_mtime = path.stat().st_mtime
        except OSError:
            _cfg_mtime = -1.0
    return dict(cfg)


def clear_session() -> None:
    save_config({"access_token": "", "refresh_token": "", "user": None, "active_store_id": None, "offline_lease": None})


def update_offline_lease(lease: dict | None) -> None:
    """Persist server-issued offline lease & advance anti-clock-rollback watermark."""
    if not isinstance(lease, dict):
        return
    from datetime import datetime, timezone
    now_iso = datetime.now(timezone.utc).isoformat()
    cfg = load_config()
    prev_wm = str(cfg.get("_clock_watermark_utc") or "")
    new_wm = max(prev_wm, now_iso) if prev_wm else now_iso
    save_config({"offline_lease": lease, "_clock_watermark_utc": new_wm})


def check_offline_lease_valid() -> tuple[bool, str]:
    """Verify whether this PC is allowed to bill offline (anti-piracy & anti-clock-tamper)."""
    from datetime import datetime, timezone
    cfg = load_config()
    lease = cfg.get("offline_lease")
    if not isinstance(lease, dict) or not lease.get("expires_at"):
        # Fallback: check user.subscription if lease not yet fetched
        sub = ((cfg.get("user") or {}).get("subscription")) or {}
        if sub.get("is_locked") or sub.get("is_expired") or sub.get("is_suspended"):
            return False, "Your subscription has expired or is suspended. Connect to the internet and renew in Settings → Plan & billing."
        return False, "Offline lease not initialized. Connect to the internet briefly so this counter can verify your active subscription."

    if lease.get("is_locked"):
        return False, "Your subscription is expired or suspended. Renew in Settings → Plan & billing to resume billing."

    try:
        now = datetime.now(timezone.utc)
        exp = datetime.fromisoformat(str(lease["expires_at"]).replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
    except Exception:
        return False, "Offline license token is invalid. Connect to the internet to re-verify."

    # Anti-clock-rollback check: if system clock was turned back > 15 minutes behind last seen UTC, block offline billing
    wm_raw = str(cfg.get("_clock_watermark_utc") or "")
    if wm_raw:
        try:
            wm = datetime.fromisoformat(wm_raw.replace("Z", "+00:00"))
            if wm.tzinfo is None:
                wm = wm.replace(tzinfo=timezone.utc)
            if (wm - now).total_seconds() > 900:
                return False, "System clock appears to have been moved backward. Please correct your PC date/time and reconnect to the internet."
        except Exception:
            pass

    if now > exp:
        return False, "72-hour offline grace window expired. Connect to the internet to refresh your active subscription."

    # Advance watermark monotonically
    if not wm_raw or now.isoformat() > wm_raw:
        save_config({"_clock_watermark_utc": now.isoformat()})
    return True, ""


def get_country_dial_code() -> str:
    raw = str(load_config().get("phone_dial_code") or "+91").strip()
    if not raw:
        return "+91"
    return raw if raw.startswith("+") else f"+{raw}"


def get_phone_min_digits() -> int:
    try:
        v = int(load_config().get("phone_min_digits") or 10)
        return max(7, min(12, v))
    except (TypeError, ValueError):
        return 10


def get_currency_symbol() -> str:
    sym = str(load_config().get("currency_symbol") or "₹")
    return sym if sym.strip() else "₹"


def normalize_phone_local(raw: str) -> str:
    """Return local subscriber digits (stripping formatting and optional leading country dial code)."""
    digits = re.sub(r"\D+", "", str(raw or ""))
    if not digits:
        return ""
    min_d = get_phone_min_digits()
    cc_digits = re.sub(r"\D+", "", get_country_dial_code())
    if cc_digits and digits.startswith(cc_digits) and (len(digits) - len(cc_digits)) >= min_d:
        digits = digits[len(cc_digits):]
    if digits.startswith("0") and len(digits) > min_d:
        digits = digits.lstrip("0")
    return digits


def fmt_inr(value, decimals: int = 2) -> str:
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        num = 0.0
    sym = get_currency_symbol()
    if decimals == 0:
        return f"{sym}{num:,.0f}"
    return f"{sym}{num:,.{decimals}f}"
