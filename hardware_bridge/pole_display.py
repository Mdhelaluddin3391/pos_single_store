"""
ExiDash Cross-Platform Customer Pole Display Driver (Windows & Linux)
=====================================================================
Drives standard 2-line x 20-character VFD / LCD Customer Pole Displays over USB-Serial / RS-232:
  • ESC/POS (Epson DM-D110 / DM-D210, TVS CD-220, Posiflex PD-2800 / PD-320, Bixolon BCD-1100)
  • CD5220  (Partner Tech, Birch, generic Chinese/Indian USB VFD poles)
  • UTC     (Ultimate Technology / Logic Controls PD3000)

Zero blocking, thread-safe, works identically on Windows (COM1..COM64) and Linux (/dev/ttyUSB*, /dev/ttyACM*).
"""

from __future__ import annotations

import os
import threading

_pole_lock = threading.Lock()
_OPEN_PORTS: dict[tuple[str, int], object] = {}


def close_pole_port(port: str = "") -> None:
    """Close cached persistent serial handle(s) cleanly."""
    with _pole_lock:
        keys = list(_OPEN_PORTS.keys())
        for k in keys:
            if not port or k[0].lower() == str(port).strip().lower():
                h = _OPEN_PORTS.pop(k, None)
                try:
                    if h is not None:
                        h.close()
                except Exception:
                    pass


def _clean_ascii(text: str, width: int = 20) -> str:
    s = (
        str(text or "")
        .replace("₹", "Rs.")
        .replace("–", "-")
        .replace("—", "-")
        .replace("·", " ")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    s = "".join(ch if 32 <= ord(ch) <= 126 else " " for ch in s).strip()
    return s[:width].ljust(width)


def format_pole_line(left: str, right: str = "", width: int = 20) -> str:
    """Formats a crisp 20-character pole display row with left label and right-aligned value."""
    r = _clean_ascii(right, width).strip()
    if not r:
        return _clean_ascii(left, width)
    max_l = max(1, width - len(r) - 1)
    l = _clean_ascii(left, max_l).strip()
    gap = max(1, width - len(l) - len(r))
    return (l + (" " * gap) + r)[:width].ljust(width)


def build_pole_payload(line1: str, line2: str, protocol: str = "escpos", width: int = 20) -> bytes:
    """Encodes two 20-char lines into ESC/POS, CD5220, or UTC VFD bytes."""
    l1 = _clean_ascii(line1, width).encode("ascii", errors="replace")
    l2 = _clean_ascii(line2, width).encode("ascii", errors="replace")
    proto = str(protocol or "escpos").strip().lower()

    if proto == "cd5220":
        # CD5220 standard: Clear (0x0C), Line 1 (ESC Q A <20> CR), Line 2 (ESC Q B <20> CR)
        return b"\x1b\x40\x0c\x1b\x51\x41" + l1 + b"\x0d\x1b\x51\x42" + l2 + b"\x0d"

    if proto == "utc":
        # UTC / Logic Controls: Clear (0x1F), Home (0x1E), write 40 chars
        return b"\x1f\x1e" + l1 + l2

    # Default: ESC/POS Customer Display (Epson DM-D110 / TVS / Posiflex / Generic)
    # ESC @ (init), CLR (0x0C), cursor off (US C 0), home (0x0B), 20 chars line 1 + 20 chars line 2
    return b"\x1b\x40\x0c\x1f\x43\x00\x0b" + l1 + l2


def send_pole_lines(
    line1: str,
    line2: str,
    port: str,
    protocol: str = "escpos",
    baudrate: int = 9600,
    timeout: float = 1.5,
) -> tuple[bool, str]:
    """Thread-safe dispatch to a serial/USB VFD customer pole display."""
    clean_port = str(port or "").strip()
    if clean_port.lower().startswith("serial://"):
        clean_port = clean_port[9:].strip()
    if "@" in clean_port:
        clean_port, _, b_s = clean_port.rpartition("@")
        if b_s.isdigit():
            baudrate = int(b_s)
    if not clean_port:
        return False, "No pole display COM/USB port configured."

    payload = build_pole_payload(line1, line2, protocol=protocol)
    baud = int(baudrate or 9600)
    with _pole_lock:
        try:
            import serial  # type: ignore
            key = (clean_port, baud)
            ser = _OPEN_PORTS.get(key)
            if ser is None or not getattr(ser, "is_open", False):
                ser = serial.Serial(port=clean_port, baudrate=baud, timeout=timeout, write_timeout=timeout)
                _OPEN_PORTS[key] = ser
            try:
                ser.write(payload)
                ser.flush()
                return True, f"Pole display updated ({clean_port} · {protocol.upper()})"
            except Exception:
                # Reconnect once on stale USB-serial handle
                try:
                    ser.close()
                except Exception:
                    pass
                _OPEN_PORTS.pop(key, None)
                ser = serial.Serial(port=clean_port, baudrate=baud, timeout=timeout, write_timeout=timeout)
                _OPEN_PORTS[key] = ser
                ser.write(payload)
                ser.flush()
                return True, f"Pole display updated ({clean_port} · {protocol.upper()})"
        except ImportError:
            pass
        except Exception as exc:
            return False, f"Pole display error ({clean_port}): {exc}"

        # Pure-OS fallback if pyserial is unavailable
        try:
            dev_path = f"\\\\.\\{clean_port}" if (os.name == "nt" and not clean_port.startswith("\\\\.\\")) else clean_port
            with open(dev_path, "wb") as f:
                f.write(payload)
                f.flush()
            return True, f"Pole display updated ({clean_port})"
        except Exception as exc:
            return False, f"Pole display error ({clean_port}): {exc}"


def show_welcome(store_name: str, port: str, protocol: str = "escpos", baudrate: int = 9600) -> tuple[bool, str]:
    l1 = _clean_ascii(store_name or "WELCOME", 20).strip().center(20)
    l2 = "WELCOME! READY".center(20)
    return send_pole_lines(l1, l2, port=port, protocol=protocol, baudrate=baudrate)


def show_item_and_total(
    item_name: str,
    item_price: float,
    total_amount: float,
    port: str,
    protocol: str = "escpos",
    baudrate: int = 9600,
) -> tuple[bool, str]:
    l1 = format_pole_line(item_name or "Item", f"{float(item_price or 0):.2f}", 20)
    l2 = format_pole_line("TOTAL", f"Rs.{float(total_amount or 0):.2f}", 20)
    return send_pole_lines(l1, l2, port=port, protocol=protocol, baudrate=baudrate)


def show_payment_complete(
    paid_amount: float,
    change_due: float = 0.0,
    port: str = "",
    protocol: str = "escpos",
    baudrate: int = 9600,
) -> tuple[bool, str]:
    l1 = format_pole_line("PAID", f"Rs.{float(paid_amount or 0):.2f}", 20)
    chg = float(change_due or 0.0)
    l2 = format_pole_line("CHANGE", f"Rs.{chg:.2f}", 20) if chg > 0.005 else "THANK YOU! VISIT AGN".center(20)
    return send_pole_lines(l1, l2, port=port, protocol=protocol, baudrate=baudrate)
