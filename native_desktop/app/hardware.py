"""Direct native Python integration with ../hardware_bridge (ZERO HTTP sidecar needed!)."""
import os
import sys
from pathlib import Path
from typing import Any

from .config import get_offline_db_path, load_config


def _ensure_bridge_on_path() -> Path | None:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(Path(sys._MEIPASS) / "hardware_bridge")
    here = Path(__file__).resolve()
    candidates.append(here.parents[2] / "hardware_bridge")
    candidates.append(here.parents[1] / "hardware_bridge")
    for c in candidates:
        if c.exists() and (c / "offline_store.py").exists():
            if str(c) not in sys.path:
                sys.path.insert(0, str(c))
            return c
    return None


_BRIDGE_DIR = _ensure_bridge_on_path()
os.environ.setdefault("POS_OFFLINE_DB_PATH", str(get_offline_db_path()))

try:
    import offline_store  # type: ignore
except Exception:
    offline_store = None

try:
    import barcode_labels  # type: ignore
except Exception:
    barcode_labels = None

try:
    import pos_thermal_service as thermal  # type: ignore
except Exception:
    thermal = None


def init_offline_db():
    if offline_store:
        offline_store.init_db(str(get_offline_db_path()))


_PRINTER_CACHE_LOCK = None
_PRINTER_CACHE_TS: float = 0.0
_PRINTER_CACHE_VAL: tuple[list[str], str | None] = ([], None)


def list_printers(force: bool = False) -> tuple[list[str], str | None]:
    import threading
    import time
    global _PRINTER_CACHE_LOCK, _PRINTER_CACHE_TS, _PRINTER_CACHE_VAL
    if _PRINTER_CACHE_LOCK is None:
        _PRINTER_CACHE_LOCK = threading.Lock()
    now = time.monotonic()
    if not force and (now - _PRINTER_CACHE_TS) < 15.0 and _PRINTER_CACHE_TS > 0:
        p_list, d_p = _PRINTER_CACHE_VAL
        return list(p_list), d_p
    with _PRINTER_CACHE_LOCK:
        now = time.monotonic()
        if not force and (now - _PRINTER_CACHE_TS) < 15.0 and _PRINTER_CACHE_TS > 0:
            p_list, d_p = _PRINTER_CACHE_VAL
            return list(p_list), d_p
        if thermal and hasattr(thermal, "get_available_printers"):
            try:
                res = thermal.get_available_printers()
                _PRINTER_CACHE_VAL = (list(res[0] or []), res[1])
                _PRINTER_CACHE_TS = time.monotonic()
                return list(_PRINTER_CACHE_VAL[0]), _PRINTER_CACHE_VAL[1]
            except Exception:
                pass
        return [], None


def _has_linux_usb_printer() -> bool:
    """Instant zero-root check for any physically attached USB Printer Class (0x07) device."""
    import glob
    if glob.glob("/dev/usb/lp*"):
        return True
    for p in glob.glob("/sys/bus/usb/devices/*/bInterfaceClass"):
        try:
            if open(p, "r", encoding="utf-8", errors="ignore").read().strip().lower() == "07":
                return True
        except OSError:
            pass
    return False


def get_printer_connection_status(printer_name: str | None) -> tuple[str, str]:
    """Cross-platform check for whether a printer is ACTUALLY plugged in / reachable right now.
    Returns (state, label):
      state in {'connected', 'disconnected', 'not_selected'}
    """
    import socket
    import subprocess
    import sys

    name = str(printer_name or "").strip()
    if not name:
        return "not_selected", "Not selected"

    # Network / RAW TCP:9100 printer (tcp://IP:9100 OR bare IP:9100) — real TCP handshake check
    import re as _re
    if name.lower().startswith("tcp://") or _re.match(r"^\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?$", name):
        raw = name[6:].strip().rstrip("/") if name.lower().startswith("tcp://") else name
        host, _, port_s = raw.partition(":")
        port = int(port_s) if port_s.isdigit() else 9100
        try:
            with socket.create_connection((host, port), timeout=0.9):
                return "connected", f"LAN Online ({host}:{port})"
        except OSError:
            return "disconnected", f"LAN Offline ({host}:{port})"

    # Linux direct raw USB device (/dev/usb/lp0 etc.)
    if name.startswith("/dev/usb/"):
        if os.path.exists(name) and os.access(name, os.W_OK):
            return "connected", f"USB Direct ({os.path.basename(name)})"
        return "disconnected", f"USB device unavailable ({name})"

    # Windows: fast native win32print check (<2ms, safe with spaces/quotes/brackets, zero PowerShell timeout!)
    if sys.platform.startswith("win"):
        try:
            import win32print
            h = win32print.OpenPrinter(name)
            try:
                info = win32print.GetPrinter(h, 2)
            finally:
                win32print.ClosePrinter(h)
            attrs = int(info.get("Attributes") or 0)
            st = int(info.get("Status") or 0)
            PRINTER_ATTRIBUTE_WORK_OFFLINE = 0x00000400
            PRINTER_STATUS_OFFLINE = 0x00000080
            PRINTER_STATUS_ERROR = 0x00000002
            PRINTER_STATUS_NOT_AVAILABLE = 0x00001000
            if (attrs & PRINTER_ATTRIBUTE_WORK_OFFLINE) or (st & (PRINTER_STATUS_OFFLINE | PRINTER_STATUS_ERROR | PRINTER_STATUS_NOT_AVAILABLE)):
                return "disconnected", "Installed, Offline / Unplugged"
            return "connected", f"Connected ({name[:18]})"
        except ImportError:
            return "connected", f"Configured ({name[:18]})"
        except Exception:
            return "disconnected", "Not found / Offline"

    # Linux & macOS (CUPS): check real queue state + physical USB printer presence
    try:
        printers, _ = list_printers()
        if printers and name not in printers:
            return "disconnected", "Not installed"

        p_out = subprocess.check_output(
            ["lpstat", "-p", "-l", name],
            stderr=subprocess.STDOUT,
            timeout=2.0,
        ).decode("utf-8", errors="ignore").lower()
        offline_hints = (
            "waiting for printer to become available",
            "not connected",
            "unplugged",
            "unable to open",
            "unable to locate",
            "offline",
            "disabled",
        )
        if any(h in p_out for h in offline_hints):
            return "disconnected", "Installed, unplugged / offline"

        v_out = subprocess.check_output(
            ["lpstat", "-v", name],
            stderr=subprocess.STDOUT,
            timeout=2.0,
        ).decode("utf-8", errors="ignore").lower()
        if "usb://" in v_out and sys.platform.startswith("linux"):
            if not _has_linux_usb_printer():
                return "disconnected", "Installed, USB unplugged"

        return "connected", f"Connected ({name[:18]})"
    except Exception:
        if sys.platform.startswith("linux") and not _has_linux_usb_printer():
            return "disconnected", "USB unplugged"
        return "disconnected", "Offline / Unreachable"


def _dispatch_raw(raw_bytes: bytes, printer_name: str | None = None, label: str = "Job") -> tuple[bool, str]:
    if not thermal:
        return False, "Thermal hardware module unavailable."
    try:
        printers, default_p = list_printers()
        resolved = (printer_name or default_p or "").strip()
        if not resolved:
            return False, "No printer configured. Select your thermal printer in Settings → Printers & Counter."
        state, detail = get_printer_connection_status(resolved)
        if state == "disconnected":
            return False, f"Printer '{resolved}' is offline ({detail}). Please plug in / power on the printer and retry."
        res = thermal.send_raw_to_printer(
            raw_bytes,
            target_printer=resolved,
            printers=printers,
            default_printer=default_p,
        )
        # send_raw_to_printer returns (ok, msg) or bool depending on path
        if isinstance(res, tuple):
            ok = bool(res[0])
            msg = str(res[1] or "") if len(res) > 1 else ""
            return ok, msg or (f"{label} sent to printer." if ok else f"{label} print failed.")
        ok = bool(res)
        return ok, f"{label} sent to printer." if ok else f"{label} print failed."
    except Exception as exc:
        return False, str(exc)


def print_receipt_direct(
    order: dict,
    store: dict | None = None,
    paper_width: str | None = None,
    printer_name: str | None = None,
) -> tuple[bool, str]:
    if not thermal:
        return False, "Hardware printing module is not available."
    cfg = load_config()
    p_name = (printer_name or cfg.get("printer_name") or "").strip() or None
    width = paper_width or cfg.get("paper_width") or "58mm"
    if not paper_width and p_name and hasattr(thermal, "is_58mm_printer") and thermal.is_58mm_printer(p_name):
        width = "58mm"
    store_info = dict(store or {})
    if cfg.get("receipt_header") and not store_info.get("name"):
        store_info["name"] = cfg["receipt_header"]
    if cfg.get("receipt_footer") and not store_info.get("receipt_footer"):
        store_info["receipt_footer"] = cfg["receipt_footer"]
    if cfg.get("receipt_logo_path") and not store_info.get("logo") and not store_info.get("logo_url"):
        store_info["logo"] = cfg["receipt_logo_path"]
    if cfg.get("upi_id") and not store_info.get("upi_id"):
        store_info["upi_id"] = cfg["upi_id"]
    if cfg.get("bill_template") and not store_info.get("bill_template"):
        store_info["bill_template"] = cfg["bill_template"]
    if isinstance(cfg.get("bill_config"), dict) and not store_info.get("bill_config"):
        store_info["bill_config"] = cfg["bill_config"]
    if cfg.get("return_policy_text") and not store_info.get("return_policy_text"):
        store_info["return_policy_text"] = cfg["return_policy_text"]
    try:
        raw = thermal.build_escpos_receipt(order, store_settings=store_info, paper_width=width)
        return _dispatch_raw(raw, p_name, label=f"Receipt ({width})")
    except Exception as exc:
        return False, str(exc)


def print_shift_report_direct(shift_data: dict, store: dict | None = None, report_type: str = "Z-REPORT") -> tuple[bool, str]:
    if not thermal:
        return False, "Hardware printing module is not available."
    cfg = load_config()
    p_name = (cfg.get("printer_name") or "").strip() or None
    width = cfg.get("paper_width") or "80mm"
    if p_name and hasattr(thermal, "is_58mm_printer") and thermal.is_58mm_printer(p_name):
        width = "58mm"
    try:
        raw = thermal.build_escpos_shift_report(shift_data, store_settings=store or {}, report_type=report_type, paper_width=width)
        return _dispatch_raw(raw, p_name, label=report_type)
    except Exception as exc:
        return False, str(exc)


def open_cash_drawer(printer_name: str | None = None) -> tuple[bool, str]:
    cfg = load_config()
    p_name = (printer_name or cfg.get("printer_name") or "").strip() or None
    pulse = b"\x1b\x70\x00\x19\xfa\x1b\x70\x01\x19\xfa"
    return _dispatch_raw(pulse, p_name, label="Cash drawer pulse")


def print_test_receipt(printer_name: str | None = None, paper_width: str | None = None) -> tuple[bool, str]:
    cfg = load_config()
    store_name = cfg.get("receipt_header") or "My Retail Store"
    words = ["".join(c for c in w if c.isalnum()) for w in store_name.upper().split() if w]
    pref = ("".join(w[0] for w in words[:4])[:6] if len(words) >= 2 else (words[0][:4] if words else "STR")) or "STR"
    sample_order = {
        "invoice_number": f"{pref}-POS-TEST01",
        "created_at": "2026-12-31T15:00:00+05:30",
        "payment_method": "CASH",
        "total_amount": 100.00,
        "subtotal": 100.00,
        "discount_amount": 0.00,
        "customer_name": "Walk-in Customer",
        "items": [
            {"name": "Thermal Print Test Item", "sku": "8901234567890", "quantity": 1, "mrp": 110.00, "unit_price": 100.00, "price": 100.00, "line_total": 100.00, "total_price": 100.00}
        ],
    }
    store = {
        "name": store_name,
        "logo": cfg.get("receipt_logo_path") or "",
        "bill_template": cfg.get("bill_template") or "CLASSIC_THERMAL",
        "bill_config": cfg.get("bill_config") if isinstance(cfg.get("bill_config"), dict) else {},
        "return_policy_text": cfg.get("return_policy_text") or "",
        "receipt_footer": cfg.get("receipt_footer") or "Hardware OK - ExiDash POS",
    }
    return print_receipt_direct(sample_order, store=store, paper_width=paper_width, printer_name=printer_name)


def print_barcode_labels(
    labels: list[dict[str, Any]],
    printer_name: str | None = None,
    protocol: str = "auto",
    width_mm: int = 50,
    height_mm: int = 25,
    gap_mm: int = 2,
    columns: int = 1,
    store_name: str = "",
) -> tuple[bool, str]:
    if not barcode_labels:
        return False, "barcode_labels module not found."
    cfg = load_config()
    p_name = (printer_name or cfg.get("label_printer_name") or cfg.get("printer_name") or "").strip() or None
    proto = protocol if protocol and protocol != "auto" else (cfg.get("label_protocol") or "auto")
    try:
        raw, used_proto = barcode_labels.build_barcode_labels(
            labels,
            protocol=proto,
            printer_name=p_name or "",
            width_mm=width_mm,
            height_mm=height_mm,
            gap_mm=gap_mm,
            columns=columns,
            paper_width=cfg.get("paper_width") or "58mm",
            store_name=store_name or cfg.get("receipt_header") or "",
        )
        return _dispatch_raw(raw, p_name, label=f"Barcode labels ({used_proto})")
    except Exception as exc:
        return False, str(exc)


def print_apparel_hangtag(
    tag: dict,
    printer_name: str | None = None,
    protocol: str | None = None,
    width_mm: int = 50,
    height_mm: int = 75,
    gap_mm: int = 3,
) -> tuple[bool, str]:
    if not barcode_labels or not hasattr(barcode_labels, "build_apparel_hangtag"):
        return False, "Apparel hang-tag module is not available."
    cfg = load_config()
    target = (printer_name or cfg.get("label_printer_name") or cfg.get("printer_name") or "").strip() or None
    proto = protocol if (protocol and str(protocol).lower() != "auto") else (cfg.get("label_protocol") or "auto")
    raw, used = barcode_labels.build_apparel_hangtag(
        tag,
        protocol=proto,
        printer_name=target or "",
        width_mm=width_mm,
        height_mm=height_mm,
        gap_mm=gap_mm,
        paper_width=cfg.get("paper_width") or "58mm",
    )
    ok, msg = _dispatch_raw(raw, printer_name=target, label=f"Apparel hang-tag ({used.upper()})")
    return ok, msg


def print_test_label(
    printer_name: str | None = None,
    protocol: str = "auto",
    width_mm: int = 50,
    height_mm: int = 25,
    store_name: str = "",
) -> tuple[bool, str]:
    if not barcode_labels:
        return False, "barcode_labels module not found."
    cfg = load_config()
    p_name = (printer_name or cfg.get("label_printer_name") or cfg.get("printer_name") or "").strip() or None
    try:
        eff_proto = protocol if (protocol and str(protocol).lower() != "auto") else (cfg.get("label_protocol") or "auto")
        raw, used_proto = barcode_labels.build_test_label(
            store_name=store_name or cfg.get("receipt_header") or "ExiDash Store",
            protocol=eff_proto,
            printer_name=p_name or "",
            width_mm=width_mm,
            height_mm=height_mm,
            paper_width=cfg.get("paper_width") or "58mm",
        )
        return _dispatch_raw(raw, p_name, label=f"Test label ({used_proto})")
    except Exception as exc:
        return False, str(exc)


def cache_offline_catalog(payload: dict) -> int:
    if not offline_store:
        return 0
    offline_store.cache_catalog(payload, str(get_offline_db_path()))
    return len(payload.get("items") or [])


def lookup_offline_catalog(query: str, limit: int = 30) -> list[dict]:
    if not offline_store:
        return []
    try:
        return offline_store.lookup_catalog(query, limit=limit, db_path=str(get_offline_db_path())) or []
    except Exception:
        return []


def queue_offline_bill(bill: dict) -> dict:
    if not offline_store:
        raise RuntimeError("Offline SQLite store unavailable.")
    return offline_store.queue_bill(bill, db_path=str(get_offline_db_path()))


def list_pending_offline_bills(limit: int = 100) -> list[dict]:
    if not offline_store:
        return []
    try:
        return offline_store.list_pending_bills(limit=limit, db_path=str(get_offline_db_path())) or []
    except Exception:
        return []


def get_offline_stats() -> dict:
    if not offline_store:
        return {"cached_items": 0, "pending_bills": 0, "failed_bills": 0, "synced_bills": 0, "last_catalog_sync": None}
    try:
        return offline_store.get_status(str(get_offline_db_path())) or {}
    except Exception:
        return {"cached_items": 0, "pending_bills": 0, "failed_bills": 0, "synced_bills": 0, "last_catalog_sync": None}


def sync_pending_offline_bills(api_base_url: str, jwt_token: str, terminal_code: str | None = None) -> dict:
    if not offline_store:
        return {"synced": 0, "failed": 0}
    cfg = load_config()
    t_code = terminal_code or cfg.get("terminal_id") or "POS-001"
    s_id = cfg.get("active_store_id")
    try:
        res = offline_store.sync_pending_to_cloud(
            cloud_api_url=api_base_url,
            jwt_token=jwt_token,
            terminal_code=t_code,
            db_path=str(get_offline_db_path()),
            store_id=s_id,
        )
        # If access token expired while offline, refresh JWT once and retry sync automatically
        if isinstance(res, dict) and "HTTP 401" in str(res.get("error") or ""):
            from .api_client import api
            if api._refresh_token():
                new_tok = load_config().get("access_token") or ""
                if new_tok:
                    res = offline_store.sync_pending_to_cloud(
                        cloud_api_url=api_base_url,
                        jwt_token=new_tok,
                        terminal_code=t_code,
                        db_path=str(get_offline_db_path()),
                        store_id=s_id,
                    )
        return res
    except Exception as exc:
        return {"synced": 0, "failed": 0, "error": str(exc)}
