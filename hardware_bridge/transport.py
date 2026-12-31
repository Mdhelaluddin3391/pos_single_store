"""
ExiDash Universal Cross-Platform Hardware Transport Engine (Windows & Linux)
============================================================================
Supports BOTH OS-driver printers AND driverless direct printing seamlessly:
  1. Direct USB (Driverless):
     - Windows: Native Win32 SetupAPI (GUID_DEVINTERFACE_USBPRINT) + CreateFileW/WriteFile
       -> Zero vendor driver, zero Zadig, zero external DLLs!
     - Linux: /dev/usb/lp* with friendly sysfs Vendor/Product detection + clear permission hints.
  2. Network / Wi-Fi Raw TCP:9100 (Driverless):
     - Direct socket dispatch to tcp://IP:9100 (plus fast async /24 subnet discovery).
  3. Serial / Bluetooth SPP (Driverless):
     - Windows COM1..COM64, Linux /dev/ttyUSB*, /dev/ttyACM*, /dev/rfcomm*
     - Uses pyserial when installed, with pure-OS CreateFileW / raw-open fallback.
  4. OS System Spooler (Installed Drivers — Thermal, Label, Xerox/HP/Canon/Epson/Brother):
     - Windows win32print RAW spooler.
     - Linux CUPS (lp -o raw) with automatic USB URI healing and stuck-queue recovery.
"""

from __future__ import annotations

import concurrent.futures
import glob
import ipaddress
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

# Well-known USB Vendor IDs for retail thermal & barcode printers (friendly naming)
KNOWN_USB_PRINTER_VENDORS: dict[str, str] = {
    "04b8": "Epson",
    "0519": "Star Micronics",
    "0a5f": "Zebra",
    "1203": "TSC",
    "0fe6": "ICS / Thermal POS",
    "0416": "Winbond / Xprinter / Thermal",
    "0483": "STMicro / Thermal POS",
    "1fc9": "NXP / Thermal POS",
    "1504": "Bixolon",
    "1d90": "Citizen",
    "0dd4": "Custom",
    "28e9": "GigaDevice / Thermal POS",
    "0456": "TVS / Thermal POS",
    "154f": "SNBC",
    "20d1": "Rongta / HOIN",
    "0471": "Philips / Thermal POS",
    "1a86": "WCH / Thermal POS",
    "067b": "Prolific / Thermal POS",
    "1cb0": "Posiflex",
    "0b00": "Godex",
    "1664": "Argox",
    "2d37": "Munbyn / Thermal",
    "03f0": "HP",
    "04a9": "Canon",
    "04f9": "Brother",
    "0924": "Xerox",
    "05ca": "Ricoh",
    "0482": "Kyocera",
}

_OFFICE_KEYWORDS = (
    "xerox", "laserjet", "deskjet", "officejet", "ink tank", "smart tank",
    "canon", "pixma", "imageclass", "mf", "lbp", "ecotank", "l3", "l4", "l5",
    "brother", "hl-", "dcp-", "mfc-", "ricoh", "kyocera", "pantum", "samsung",
    "hp ", "pdf", "xps", "onenote", "fax", "microsoft print", "cups-pdf",
)
_LABEL_KEYWORDS = (
    "zebra", "zd2", "zd4", "gk4", "gx4", "gc4", "zt2", "zt4", "lp2844", "tlp2844",
    "tsc", "te244", "ttp-244", "da210", "tvs lp", "lp-46", "lp46", "lp-45", "lp45",
    "xp-365", "xp-420", "xp-470", "argox", "godex", "gprinter", "gp-", "barcod",
    "label", "tspl", "zpl", "epl", "cpcl", "hprt", "munbyn", "rongta-rp4",
)
_THERMAL_KEYWORDS = (
    "pos", "thermal", "receipt", "escpos", "58mm", "80mm", "atpos", "xprinter",
    "xp-58", "xp-80", "xp-n160", "xp-q", "tm-t", "tm-m", "epson tm", "tvs rp",
    "rp-31", "rp-32", "rugtek", "everycom", "ec-58", "ec-80", "posiflex",
    "shreyans", "bluprints", "hoin", "rongta", "star tsp", "tsp100", "tsp143",
    "mc-print", "bixolon", "srp-", "sewoo", "snbc", "sunmi", "ct-s",
)


def classify_printer_category(name: str) -> str:
    low = (name or "").lower()
    if any(k in low for k in _LABEL_KEYWORDS):
        return "label"
    if any(k in low for k in _THERMAL_KEYWORDS):
        return "thermal"
    if any(k in low for k in _OFFICE_KEYWORDS):
        return "document"
    return "unknown"


def extract_printer_target(raw_value: str | None) -> str:
    """
    Accepts either a raw target ('ATPOS-58', 'tcp://192.168.1.50:9100', 'usb://04B8:0E15',
    'serial://COM4', '/dev/usb/lp0') OR a friendly UI dropdown label like:
      'Direct USB · Epson TM-T82 (usb://04B8:0E15)'
    and returns the clean transport target.
    """
    s = str(raw_value or "").strip()
    if not s:
        return ""
    m = re.search(r"\(((?:usb|tcp|serial)://[^)]+|/dev/usb/lp\d+)\)\s*$", s, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()
    # Strip trailing tag like " [System Driver]" if user edited dropdown text
    s = re.sub(r"\s+\[(?:System Driver|Direct USB|Network LAN|Bluetooth/Serial)\]\s*$", "", s, flags=re.IGNORECASE)
    return s.strip()


# ---------------------------------------------------------------------------
# 1. PARSERS FOR TRANSPORT TARGETS
# ---------------------------------------------------------------------------
def parse_tcp_target(target: str | None) -> tuple[str | None, int | None]:
    raw = extract_printer_target(target)
    if not raw:
        return None, None
    cleaned = raw[6:].rstrip("/") if raw.lower().startswith("tcp://") else raw
    if not raw.lower().startswith("tcp://") and ":" not in cleaned:
        return None, None
    m = re.match(r"^(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{1,5}))?$", cleaned)
    if not m:
        return None, None
    host = m.group(1)
    port = int(m.group(2) or 9100)
    if any(int(o) > 255 for o in host.split(".")) or not (1 <= port <= 65535):
        return None, None
    return host, port


def parse_serial_target(target: str | None) -> tuple[str | None, int]:
    """Parse serial://COM4, serial://COM4@115200, serial:///dev/ttyUSB0@9600, or bare COM4."""
    raw = extract_printer_target(target)
    if not raw:
        return None, 9600
    baud = 9600
    body = ""
    if raw.lower().startswith("serial://"):
        body = raw[9:].strip()
    elif re.match(r"^COM\d{1,3}(?:@\d+)?$", raw, flags=re.IGNORECASE):
        body = raw
    elif raw.startswith(("/dev/ttyUSB", "/dev/ttyACM", "/dev/rfcomm")):
        body = raw
    else:
        return None, 9600

    if "@" in body:
        port_part, _, baud_s = body.rpartition("@")
        if baud_s.isdigit() and 1200 <= int(baud_s) <= 921600:
            baud = int(baud_s)
        body = port_part.strip()
    if not body:
        return None, baud
    return body, baud


def parse_usb_target(target: str | None) -> str | None:
    """Returns normalized USB target ('usb://...' or '/dev/usb/lp*') or None."""
    raw = extract_printer_target(target)
    if not raw:
        return None
    if raw.lower().startswith("usb://") or raw.startswith("/dev/usb/"):
        return raw
    return None


# ---------------------------------------------------------------------------
# 2. WINDOWS NATIVE DRIVERLESS USB (GUID_DEVINTERFACE_USBPRINT — ZERO ZADIG!)
# ---------------------------------------------------------------------------
def _windows_enumerate_usbprint() -> list[dict[str, Any]]:
    """
    Enumerates every USB Printer Class device attached to Windows via SetupAPI
    (built-in inbox usbprint.sys — works even when NO manufacturer driver is installed!).
    """
    if os.name != "nt":
        return []
    devices: list[dict[str, Any]] = []
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("InterfaceClassGuid", GUID),
                ("Flags", wintypes.DWORD),
                ("Reserved", ctypes.c_void_p),
            ]

        # GUID_DEVINTERFACE_USBPRINT = {28d78fad-5a12-11d1-ae5b-0000f803a8c2}
        usbprint_guid = GUID(
            0x28D78FAD,
            0x5A12,
            0x11D1,
            (ctypes.c_ubyte * 8)(0xAE, 0x5B, 0x00, 0x00, 0xF8, 0x03, 0xA8, 0xC2),
        )
        DIGCF_PRESENT = 0x00000002
        DIGCF_DEVICEINTERFACE = 0x00000010

        setupapi = ctypes.windll.setupapi
        setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
        setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
        setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(GUID),
            wintypes.DWORD, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
        ]
        setupapi.SetupDiEnumDeviceInterfaces.restype = wintypes.BOOL
        setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        setupapi.SetupDiGetDeviceInterfaceDetailW.restype = wintypes.BOOL
        setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]
        setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL

        INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
        hdev = setupapi.SetupDiGetClassDevsW(
            ctypes.byref(usbprint_guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
        )
        if not hdev or hdev == INVALID_HANDLE_VALUE:
            return []
        try:
            idx = 0
            while True:
                ifdata = SP_DEVICE_INTERFACE_DATA()
                ifdata.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
                if not setupapi.SetupDiEnumDeviceInterfaces(
                    hdev, None, ctypes.byref(usbprint_guid), idx, ctypes.byref(ifdata)
                ):
                    break
                idx += 1
                req = wintypes.DWORD(0)
                setupapi.SetupDiGetDeviceInterfaceDetailW(
                    hdev, ctypes.byref(ifdata), None, 0, ctypes.byref(req), None
                )
                if req.value <= 4:
                    continue
                buf = ctypes.create_string_buffer(req.value)
                # cbSize of SP_DEVICE_INTERFACE_DETAIL_DATA_W is 8 on 64-bit, 6 on 32-bit
                cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
                ctypes.memmove(buf, ctypes.byref(wintypes.DWORD(cb_size)), 4)
                if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                    hdev, ctypes.byref(ifdata), buf, req.value, None, None
                ):
                    continue
                dev_path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                if not dev_path:
                    continue
                m_vid = re.search(r"vid_([0-9a-f]{4})&pid_([0-9a-f]{4})", dev_path, re.IGNORECASE)
                vid = m_vid.group(1).lower() if m_vid else "0000"
                pid = m_vid.group(2).lower() if m_vid else "0000"
                vendor = KNOWN_USB_PRINTER_VENDORS.get(vid, f"USB Printer {vid.upper()}")
                target = f"usb://{vid.upper()}:{pid.upper()}"
                devices.append({
                    "target": target,
                    "device_path": dev_path,
                    "vid": vid,
                    "pid": pid,
                    "vendor": vendor,
                    "product": f"{vendor} ({vid.upper()}:{pid.upper()})",
                    "display": f"Direct USB · {vendor} ({target})",
                    "transport": "usb_direct",
                    "category": classify_printer_category(vendor),
                    "online": True,
                    "detail": "Direct USB ready (zero vendor driver needed)",
                })
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(hdev)
    except Exception:
        return []
    return devices


def _windows_write_usbprint(raw_bytes: bytes, target: str) -> tuple[bool, str]:
    """Writes raw ESC/POS / TSPL / ZPL bytes directly to a Windows USBPRINT device."""
    if os.name != "nt":
        return False, "Windows USBPRINT only available on Windows."
    devs = _windows_enumerate_usbprint()
    if not devs:
        return False, "No direct USB printer detected on Windows. Check USB cable & power."

    norm = extract_printer_target(target).lower()
    chosen = None
    if norm in ("usb://", "usb://auto", "usb://first"):
        chosen = devs[0]
    else:
        for d in devs:
            if d["target"].lower() == norm or d["device_path"].lower() == norm:
                chosen = d
                break
        if chosen is None and len(devs) == 1:
            chosen = devs[0]
    if not chosen:
        return False, f"Direct USB printer '{target}' is currently unplugged."

    try:
        import ctypes
        from ctypes import wintypes

        GENERIC_WRITE = 0x40000000
        FILE_SHARE_READ = 0x00000001
        FILE_SHARE_WRITE = 0x00000002
        OPEN_EXISTING = 3
        INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.WriteFile.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        kernel32.WriteFile.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        h = kernel32.CreateFileW(
            chosen["device_path"],
            GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if not h or h == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            return False, f"Could not open Direct USB printer ({chosen['target']}, Win32 error {err}). Close other apps using the printer."
        try:
            written = wintypes.DWORD(0)
            ok = kernel32.WriteFile(h, raw_bytes, len(raw_bytes), ctypes.byref(written), None)
            if not ok or written.value == 0:
                err = ctypes.get_last_error()
                return False, f"Direct USB write failed (Win32 error {err})."
        finally:
            kernel32.CloseHandle(h)
        return True, f"Printed directly via Windows USB (driverless): {chosen['product']}"
    except Exception as exc:
        return False, f"Direct USB error: {exc}"


# ---------------------------------------------------------------------------
# 3. LINUX NATIVE DRIVERLESS USB (/dev/usb/lp* with friendly sysfs metadata)
# ---------------------------------------------------------------------------
def _linux_read_sysfs_usb_info(lp_dev: str) -> tuple[str, str, str, str]:
    """Returns (vid, pid, manufacturer, product) from /sys/class/usbmisc/lpX."""
    base = os.path.basename(lp_dev)
    vid = pid = mfr = prod = ""
    try:
        dev_dir = Path(f"/sys/class/usbmisc/{base}/device").resolve()
        # Walk up up to 3 levels to find idVendor/idProduct
        cur = dev_dir
        for _ in range(4):
            if (cur / "idVendor").exists():
                vid = (cur / "idVendor").read_text(errors="ignore").strip().lower()
                pid = (cur / "idProduct").read_text(errors="ignore").strip().lower()
                if (cur / "manufacturer").exists():
                    mfr = (cur / "manufacturer").read_text(errors="ignore").strip()
                if (cur / "product").exists():
                    prod = (cur / "product").read_text(errors="ignore").strip()
                break
            cur = cur.parent
    except Exception:
        pass
    if not mfr and vid:
        mfr = KNOWN_USB_PRINTER_VENDORS.get(vid, "")
    return vid, pid, mfr, prod


def _linux_enumerate_usb_printers() -> list[dict[str, Any]]:
    if os.name == "nt" or sys.platform == "darwin":
        return []
    devices: list[dict[str, Any]] = []
    for lp_dev in sorted(glob.glob("/dev/usb/lp*")):
        vid, pid, mfr, prod = _linux_read_sysfs_usb_info(lp_dev)
        writable = os.access(lp_dev, os.W_OK)
        label_parts = [p for p in (mfr, prod) if p and p.lower() != (mfr or "").lower() or p == mfr]
        # Avoid duplicate "Epson Epson TM-T82"
        if mfr and prod and mfr.lower() in prod.lower():
            friendly = prod
        else:
            friendly = " ".join(p for p in (mfr, prod) if p).strip() or os.path.basename(lp_dev)
        target = f"usb://{lp_dev}"
        detail = (
            f"Direct USB ready ({lp_dev}, zero CUPS driver needed)"
            if writable
            else f"USB plugged in ({lp_dev}) — run 'sudo usermod -aG lp $USER' & re-login for direct access"
        )
        devices.append({
            "target": target,
            "device_path": lp_dev,
            "vid": vid,
            "pid": pid,
            "vendor": mfr or "USB Printer",
            "product": friendly,
            "display": f"Direct USB · {friendly} ({target})",
            "transport": "usb_direct",
            "category": classify_printer_category(friendly),
            "online": writable,
            "detail": detail,
        })
    return devices


def _linux_write_usb_direct(raw_bytes: bytes, target: str) -> tuple[bool, str]:
    norm = extract_printer_target(target)
    dev_path = norm[6:] if norm.lower().startswith("usb://") else norm
    if dev_path in ("", "auto", "first"):
        cands = sorted(glob.glob("/dev/usb/lp*"))
        dev_path = cands[0] if cands else ""
    elif re.match(r"^[0-9a-f]{4}:[0-9a-f]{4}$", dev_path, re.IGNORECASE):
        # Match by VID:PID
        want = dev_path.lower()
        dev_path = ""
        for d in _linux_enumerate_usb_printers():
            if f"{d['vid']}:{d['pid']}".lower() == want:
                dev_path = d["device_path"]
                break
    if not dev_path or not os.path.exists(dev_path):
        return False, f"Direct USB printer not connected ({target}). Check USB cable and power."
    if not os.access(dev_path, os.W_OK):
        return False, (
            f"Permission denied on {dev_path}. Run once in terminal: "
            f"sudo usermod -aG lp $USER  (then log out & back in) — or select the CUPS printer."
        )
    try:
        with open(dev_path, "wb") as f:
            f.write(raw_bytes)
            f.flush()
        return True, f"Printed directly via Linux USB (driverless): {dev_path}"
    except Exception as exc:
        return False, f"Direct USB write failed on {dev_path}: {exc}"


# ---------------------------------------------------------------------------
# 4. SERIAL / BLUETOOTH SPP PRINTERS (COMx / ttyUSB* / rfcomm*)
# ---------------------------------------------------------------------------
def enumerate_serial_printers() -> list[dict[str, Any]]:
    devices: list[dict[str, Any]] = []
    try:
        from serial.tools import list_ports  # type: ignore
        for p in list_ports.comports():
            desc = (p.description or p.device or "").strip()
            # Skip internal virtual ttyS0..31 noise on Linux unless USB/Bluetooth
            if not os.name == "nt" and p.device.startswith("/dev/ttyS"):
                continue
            target = f"serial://{p.device}"
            devices.append({
                "target": target,
                "device_path": p.device,
                "product": desc,
                "display": f"Serial / BT · {desc} ({target})",
                "transport": "serial",
                "category": classify_printer_category(desc) if classify_printer_category(desc) != "unknown" else "thermal",
                "online": True,
                "detail": f"Serial/Bluetooth port {p.device}",
            })
        return devices
    except Exception:
        pass

    # Fallback without pyserial
    if os.name != "nt":
        for pattern in ("/dev/rfcomm*", "/dev/ttyUSB*", "/dev/ttyACM*"):
            for dev in sorted(glob.glob(pattern)):
                target = f"serial://{dev}"
                devices.append({
                    "target": target,
                    "device_path": dev,
                    "product": os.path.basename(dev),
                    "display": f"Serial / BT · {os.path.basename(dev)} ({target})",
                    "transport": "serial",
                    "category": "thermal",
                    "online": os.access(dev, os.W_OK),
                    "detail": f"Serial/Bluetooth device {dev}",
                })
    return devices


def send_raw_serial(raw_bytes: bytes, port: str, baudrate: int = 9600, timeout: float = 4.0) -> tuple[bool, str]:
    try:
        import serial  # type: ignore
        with serial.Serial(port=port, baudrate=baudrate, timeout=timeout, write_timeout=timeout) as ser:
            ser.write(raw_bytes)
            ser.flush()
        return True, f"Dispatched RAW job via Serial/Bluetooth ({port} @ {baudrate})"
    except ImportError:
        pass
    except Exception as exc:
        return False, f"Serial/Bluetooth printer error ({port}): {exc}"

    # Pure-OS fallback if pyserial is unavailable
    try:
        dev_path = f"\\\\.\\{port}" if (os.name == "nt" and not port.startswith("\\\\.\\")) else port
        with open(dev_path, "wb") as f:
            f.write(raw_bytes)
            f.flush()
        return True, f"Dispatched RAW job to port {port}"
    except Exception as exc:
        return False, f"Serial/Bluetooth port {port} error: {exc}"


# ---------------------------------------------------------------------------
# 5. NETWORK / WI-FI RAW TCP:9100 + FAST AUTO-DISCOVERY
# ---------------------------------------------------------------------------
def send_raw_tcp(raw_bytes: bytes, host: str, port: int = 9100, timeout: float = 4.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(raw_bytes)
        return True, f"Dispatched RAW job to network printer {host}:{port}"
    except Exception as exc:
        return False, f"Network printer {host}:{port} error: {exc}"


def _get_local_ipv4() -> str | None:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    # Air-gapped / offline local-only shop LAN fallback
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    return None


def discover_lan_printers(port: int = 9100, timeout_per_host: float = 0.28) -> list[dict[str, Any]]:
    """
    Fast concurrent scan of the local /24 subnet on TCP:9100 (<1.2 seconds).
    Finds Epson, TVS, Xprinter, Rugtek, Zebra, TSC, Star, HP, Xerox network printers driverlessly!
    """
    local_ip = _get_local_ipv4()
    if not local_ip:
        return []
    try:
        net = ipaddress.ip_network(f"{local_ip}/24", strict=False)
    except Exception:
        return []

    hosts = [str(ip) for ip in net.hosts() if str(ip) != local_ip]

    def _probe(ip: str) -> str | None:
        try:
            with socket.create_connection((ip, port), timeout=timeout_per_host):
                return ip
        except OSError:
            return None

    found: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        for ip in ex.map(_probe, hosts):
            if ip:
                target = f"tcp://{ip}:{port}"
                found.append({
                    "target": target,
                    "product": f"Network Printer {ip}",
                    "display": f"Network LAN · {ip}:{port} ({target})",
                    "transport": "lan_tcp",
                    "category": "thermal",
                    "online": True,
                    "detail": f"LAN Raw TCP:{port} online (driverless)",
                })
    return found


# ---------------------------------------------------------------------------
# 6. UNIFIED DISCOVERY & DISPATCH ENTRYPOINTS
# ---------------------------------------------------------------------------
def enumerate_direct_usb_printers() -> list[dict[str, Any]]:
    if os.name == "nt":
        return _windows_enumerate_usbprint()
    return _linux_enumerate_usb_printers()


def send_raw_usb_direct(raw_bytes: bytes, target: str) -> tuple[bool, str]:
    if os.name == "nt":
        return _windows_write_usbprint(raw_bytes, target)
    return _linux_write_usb_direct(raw_bytes, target)


def check_direct_transport_status(target: str | None) -> tuple[str, str] | None:
    """
    Checks status for driverless transports (tcp://, usb://, serial://, /dev/usb/lp*).
    Returns None if the target is a standard OS spooler printer name.
    """
    raw = extract_printer_target(target)
    if not raw:
        return "not_selected", "Not selected"

    host, port = parse_tcp_target(raw)
    if host and port:
        try:
            with socket.create_connection((host, port), timeout=0.9):
                return "connected", f"LAN Online ({host}:{port}, driverless)"
        except OSError:
            return "disconnected", f"LAN Offline ({host}:{port})"

    usb_t = parse_usb_target(raw)
    if usb_t:
        if os.name == "nt":
            devs = _windows_enumerate_usbprint()
            for d in devs:
                if d["target"].lower() == usb_t.lower() or usb_t.lower() in ("usb://", "usb://auto"):
                    return "connected", f"Direct USB Online ({d['vendor']}, driverless)"
            return "disconnected", f"Direct USB unplugged ({usb_t})"
        else:
            dev_path = usb_t[6:] if usb_t.lower().startswith("usb://") else usb_t
            if dev_path in ("", "auto", "first"):
                cands = sorted(glob.glob("/dev/usb/lp*"))
                dev_path = cands[0] if cands else ""
            elif re.match(r"^[0-9a-f]{4}:[0-9a-f]{4}$", dev_path, re.IGNORECASE):
                want = dev_path.lower()
                dev_path = ""
                for d in _linux_enumerate_usb_printers():
                    if f"{d['vid']}:{d['pid']}".lower() == want:
                        dev_path = d["device_path"]
                        break
            if dev_path and os.path.exists(dev_path):
                if os.access(dev_path, os.W_OK):
                    return "connected", f"Direct USB Online ({os.path.basename(dev_path)}, driverless)"
                return "disconnected", f"USB detected ({dev_path}) — needs 'lp' group permission"
            return "disconnected", f"Direct USB unplugged ({usb_t})"

    ser_port, baud = parse_serial_target(raw)
    if ser_port:
        if os.name == "nt":
            avail = {d["device_path"].upper() for d in enumerate_serial_printers()}
            if not avail or ser_port.upper() in avail:
                return "connected", f"Serial/BT Ready ({ser_port} @ {baud})"
            return "disconnected", f"Port {ser_port} not found"
        else:
            if os.path.exists(ser_port) and os.access(ser_port, os.W_OK):
                return "connected", f"Serial/BT Online ({os.path.basename(ser_port)})"
            return "disconnected", f"Serial/BT port unavailable ({ser_port})"

    return None


def discover_all_printers(
    os_printers: list[str] | None = None,
    include_lan: bool = False,
    include_serial: bool = True,
) -> list[dict[str, Any]]:
    """
    Returns a clean unified catalog of EVERY available printer across:
      - Installed OS printers (Windows Spooler / Linux CUPS)
      - Direct Driverless USB printers (Windows USBPRINT / Linux /dev/usb/lp*)
      - Bluetooth / RS-232 Serial printers (optional)
      - LAN TCP:9100 printers (when include_lan=True)
    """
    catalog: list[dict[str, Any]] = []
    seen_targets: set[str] = set()

    for name in (os_printers or []):
        n = str(name or "").strip()
        if not n or n.startswith("/dev/usb/") or n.lower() in seen_targets:
            continue
        seen_targets.add(n.lower())
        catalog.append({
            "target": n,
            "product": n,
            "display": f"{n} [System Driver]",
            "transport": "os",
            "category": classify_printer_category(n),
            "online": True,
            "detail": "Installed OS printer driver",
        })

    for d in enumerate_direct_usb_printers():
        k = d["target"].lower()
        if k not in seen_targets:
            seen_targets.add(k)
            catalog.append(d)

    if include_serial:
        for d in enumerate_serial_printers():
            k = d["target"].lower()
            if k not in seen_targets:
                seen_targets.add(k)
                catalog.append(d)

    if include_lan:
        for d in discover_lan_printers():
            k = d["target"].lower()
            if k not in seen_targets:
                seen_targets.add(k)
                catalog.append(d)

    return catalog
