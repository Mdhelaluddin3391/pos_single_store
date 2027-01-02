#!/usr/bin/env python3
"""
ExiDash POS Direct Thermal Printer Service
Listens on http://0.0.0.0:9123 for direct ESC/POS thermal printing.
Dynamically discovers available system printers without hardcoding any specific brand or model.
Supports 58mm (2-inch) and 80mm (3-inch) rolls, dynamic 2D QR codes, and instant silent printing.
"""

import sys
import os
import json
import re
import subprocess
import textwrap
import threading
import base64
import io
import urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import qrcode
from PIL import Image

_LOGO_CACHE = {}

def generate_logo_escpos(logo_source, paper_width="58mm"):
    """
    Fetches or decodes a store brand logo (local file, http(s) URL, or data URI),
    auto-crops blank margins, enhances contrast, and renders a crisp centered 1-bit
    monochrome ESC/POS raster bitmap (GS v 0). Returns b"" gracefully on any error.
    """
    if not logo_source:
        return b""
    src = str(logo_source).strip()
    mtime_tag = ""
    if os.path.isfile(src):
        try:
            mtime_tag = str(int(os.path.getmtime(src)))
        except OSError:
            pass
    cache_key = f"{paper_width}:{src[:120]}:{len(src)}:{mtime_tag}"
    cached = _LOGO_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        from PIL import ImageOps
        raw_bytes = None
        if src.startswith("data:image/"):
            header, b64_part = src.split(",", 1)
            raw_bytes = base64.b64decode(b64_part)
        elif src.startswith(("http://", "https://")):
            import ssl as _ssl
            _ctx = None
            try:
                import certifi as _certifi
                _ctx = _ssl.create_default_context(cafile=_certifi.where())
            except Exception:
                _ctx = None
            req = urllib.request.Request(src, headers={"User-Agent": "FinovaPOS-Thermal/1.0"})
            with urllib.request.urlopen(req, timeout=3, context=_ctx) as resp:
                raw_bytes = resp.read(2 * 1024 * 1024 + 1)
        elif os.path.isfile(src):
            with open(src, "rb") as f:
                raw_bytes = f.read(2 * 1024 * 1024 + 1)
        if not raw_bytes or len(raw_bytes) > 2 * 1024 * 1024:
            return b""

        img = Image.open(io.BytesIO(raw_bytes))
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            img = Image.alpha_composite(bg, rgba).convert("L")
        else:
            img = img.convert("L")

        # Auto-trim empty white/transparent padding around logo so paper isn't wasted
        img = ImageOps.autocontrast(img, cutoff=1)
        inv = ImageOps.invert(img)
        bbox = inv.point(lambda p: 255 if p > 22 else 0).getbbox()
        if bbox:
            img = img.crop(bbox)

        is_58 = paper_width != "80mm"
        total_dots = 384 if is_58 else 576
        bytes_per_row = total_dots // 8
        max_w = 240 if is_58 else 340
        max_h = 96 if is_58 else 128

        img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
        # Convert to crisp high-contrast 1-bit B&W (clean solid edges on thermal head)
        bw = img.point(lambda p: 0 if p < 175 else 255, mode="1")

        w, h = bw.size
        canvas = Image.new("1", (total_dots, h), 1)
        canvas.paste(bw, ((total_dots - w) // 2, 0))

        raster = bytearray()
        for y in range(h):
            for bx in range(bytes_per_row):
                byte_val = 0
                for bit in range(8):
                    if canvas.getpixel((bx * 8 + bit, y)) == 0:
                        byte_val |= (1 << (7 - bit))
                raster.append(byte_val)

        xL = bytes_per_row % 256
        xH = bytes_per_row // 256
        yL = h % 256
        yH = h // 256
        out = bytes([0x1D, 0x76, 0x30, 0x00, xL, xH, yL, yH]) + bytes(raster) + b"\n"
        if len(_LOGO_CACHE) >= 8:
            _LOGO_CACHE.clear()
        _LOGO_CACHE[cache_key] = out
        return out
    except Exception as e:
        print(f"[ThermalPrint] Logo raster error: {e}", flush=True)
        return b""

PORT = 9123

# Shared secret token for local LAN authentication (read strictly from environment)
POS_API_TOKEN = os.environ.get('POS_API_TOKEN', '').strip()

ESC = b'\x1b'
GS = b'\x1d'

def safe_encode_escpos(text):
    """
    Safely normalizes Unicode retail characters (rupee symbol, dashes, quotes)
    into standard single-byte ESC/POS latin1 bytes with zero encoding errors.
    """
    if not isinstance(text, str):
        text = str(text)
    text = (
        text.replace('₹', 'Rs.')
            .replace('–', '-')
            .replace('—', '-')
            .replace('’', "'")
            .replace('‘', "'")
            .replace('“', '"')
            .replace('”', '"')
            .replace('•', '*')
    )
    return text.encode('latin1', errors='replace')

def is_58mm_printer(printer_name):
    """Detects whether a printer is a 58mm (2-inch / 384 dot) hardware model."""
    if not printer_name:
        return True # Default to 58mm budget retail roll for safety
    name = str(printer_name).lower()
    return any(k in name for k in ("58", "atpos", "pos58", "pos-58", "xp-58", "rp-58", "zj-58", "pt-210"))

def auto_sync_usb_printer_uri(printer_name=""):
    """
    Linux CUPS only: safely updates a USB printer's device-uri ONLY if it already uses usb://
    AND a matching USB device URI is detected (prevents corrupting multi-printer setups).
    """
    if not printer_name or os.name == "nt" or sys.platform == "darwin":
        return
    try:
        res_curr = subprocess.run(["lpstat", "-v", printer_name], capture_output=True, text=True, timeout=2)
        if res_curr.returncode != 0 or "usb://" not in res_curr.stdout:
            return
        curr_line = res_curr.stdout.strip().lower()
        res = subprocess.run(["lpinfo", "-v"], capture_output=True, text=True, timeout=2)
        if res.returncode != 0:
            return
        discovered = [
            ln.strip().split("direct ", 1)[1].strip()
            for ln in res.stdout.splitlines()
            if ln.strip().startswith("direct usb://")
        ]
        if not discovered:
            return
        if any(uri.lower() in curr_line for uri in discovered):
            return
        # Match by printer vendor/name token if multiple USB printers exist
        tokens = [tok for tok in re.split(r'[^a-z0-9]+', printer_name.lower()) if len(tok) >= 3]
        target_uri = None
        if len(discovered) == 1:
            target_uri = discovered[0]
        else:
            for uri in discovered:
                if any(tok in uri.lower() for tok in tokens):
                    target_uri = uri
                    break
        if target_uri:
            print(f"[ThermalPrint] Auto-syncing device-uri for {printer_name} -> {target_uri}", flush=True)
            subprocess.run(["lpadmin", "-p", printer_name, "-v", target_uri], capture_output=True, timeout=3)
            subprocess.run(["cupsenable", printer_name], capture_output=True, timeout=2)
            subprocess.run(["cupsaccept", printer_name], capture_output=True, timeout=2)
    except Exception as e:
        print(f"[ThermalPrint] URI sync error: {e}", flush=True)

def get_available_printers():
    """Dynamically queries Windows spooler (win32print) or Linux CUPS for printers and default."""
    printers = []
    default_printer = None
    if os.name == "nt":
        try:
            import win32print
            flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            printers = [p[2] for p in win32print.EnumPrinters(flags) if p and len(p) > 2 and p[2]]
            try:
                default_printer = win32print.GetDefaultPrinter()
            except Exception:
                default_printer = printers[0] if printers else None
        except Exception:
            pass
        return printers, default_printer

    try:
        res = subprocess.run(["lpstat", "-e"], capture_output=True, text=True, timeout=3)
        if res.returncode == 0:
            printers = [p.strip() for p in res.stdout.splitlines() if p.strip()]
    except Exception:
        pass
        
    try:
        res_d = subprocess.run(["lpstat", "-d"], capture_output=True, text=True, timeout=3)
        if res_d.returncode == 0:
            line = res_d.stdout.strip()
            if "system default destination:" in line:
                default_printer = line.split("system default destination:")[1].strip()
    except Exception:
        pass
        
    # Also detect raw direct USB thermal device nodes (/dev/usb/lp*) when available
    try:
        import glob as _glob
        for dev in sorted(_glob.glob("/dev/usb/lp*")):
            if dev not in printers and os.access(dev, os.W_OK):
                printers.append(dev)
    except Exception:
        pass

    if not default_printer and printers:
        default_printer = printers[0]
        
    return printers, default_printer


def generate_qr_escpos(qr_data, paper_width="58mm"):
    """
    Renders a 2D QR Code as a 1-bit monochrome raster bitmap (GS v 0).
    Guarantees 100% compatibility across all thermal printer models.
    """
    try:
        is_58 = paper_width != "80mm"
        total_dots = 384 if is_58 else 576
        bytes_per_row = total_dots // 8

        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=1,
            border=2,
        )
        qr.add_data(str(qr_data))
        qr.make(fit=True)

        # Pick the largest crisp integer box_size that fills ~240 dots (58mm) or ~340 dots (80mm)
        total_modules = qr.modules_count + 4  # border=2 quiet zone on left and right
        target_dots = 240 if is_58 else 340
        max_safe_dots = total_dots - 16
        box_size = max(4 if is_58 else 5, target_dots // total_modules)
        while total_modules * box_size > max_safe_dots and box_size > 1:
            box_size -= 1
        qr.box_size = box_size

        img = qr.make_image(fill_color="black", back_color="white").convert("1")

        w, h = img.size
        canvas = Image.new("1", (total_dots, h), 1)
        canvas.paste(img, ((total_dots - w) // 2, 0))

        raster_bytes = bytearray()
        for y in range(h):
            for bx in range(bytes_per_row):
                byte_val = 0
                for bit in range(8):
                    px = canvas.getpixel((bx * 8 + bit, y))
                    if px == 0:
                        byte_val |= (1 << (7 - bit))
                raster_bytes.append(byte_val)

        xL = bytes_per_row % 256
        xH = bytes_per_row // 256
        yL = h % 256
        yH = h // 256

        header = bytes([0x1D, 0x76, 0x30, 0x00, xL, xH, yL, yH])
        return header + bytes(raster_bytes)
    except Exception as e:
        print(f"QR generation error: {e}")
        return b""


def format_two_column(left, right, width):
    """
    Formats two columns with left text and right-aligned text.
    If left text is long, wraps cleanly at word boundaries without breaking hyphens or mid-word letters.
    """
    left = str(left).strip()
    right = str(right).strip()
    if len(left) + len(right) + 1 <= width:
        spaces = width - len(left) - len(right)
        return left + (" " * spaces) + right + "\n"
    if len(right) <= 12:
        max_left_w = width - len(right) - 1
        if max_left_w >= 10:
            wrapped_left = textwrap.wrap(left, width=max_left_w, break_long_words=False, break_on_hyphens=False)
            if wrapped_left:
                lines = []
                for l in wrapped_left[:-1]:
                    lines.append(l + "\n")
                last_l = wrapped_left[-1]
                spaces = width - len(last_l) - len(right)
                lines.append(last_l + (" " * spaces) + right + "\n")
                return "".join(lines)
    lines = []
    for l in (textwrap.wrap(left, width=width, break_long_words=False, break_on_hyphens=False) or [left]):
        lines.append(l + "\n")
    for r in (textwrap.wrap(right, width=width - 2, break_long_words=False, break_on_hyphens=False) or [right]):
        lines.append("  " + r + "\n")
    return "".join(lines)


def parse_qty(val):
    """
    Safely parses quantities, supporting fractional/decimal units (e.g. 1.5kg loose items, 0.75kg)
    without crashing on strings or truncating to integers.
    """
    if val is None:
        return 1
    try:
        f = float(val)
        if f <= 0:
            return 0
        if f.is_integer():
            return int(f)
        return round(f, 3)
    except (ValueError, TypeError):
        return 1

def format_item_row(name, qty, price, line_total, is_58, is_gift=False):
    """
    Format B: Item column with clean word-boundary wrapping and indented continuation lines.
    Ensures zero chopped words, hyphens, or letters.
    """
    name = (str(name) if name is not None else "").strip() or "Item"
    lines = []
    qty_val = parse_qty(qty)
    qty_disp = f"{qty_val:g}" if isinstance(qty_val, float) else str(qty_val)
    if len(qty_disp) > 5:
        qty_disp = f"{float(qty_val):.2f}".rstrip("0").rstrip(".")[:5]
    if is_58:
        qty_str = qty_disp.rjust(5)
        tot_str = ("FREE" if is_gift else f"{line_total:.2f}").rjust(9)
        words = name.split()
        first_line_words = []
        rem_words = []
        current_len = 0
        for i, w in enumerate(words):
            needed = len(w) if not first_line_words else current_len + 1 + len(w)
            if needed <= 16:
                first_line_words.append(w)
                current_len = needed
            else:
                rem_words = words[i:]
                break
        if first_line_words:
            first_part = " ".join(first_line_words).ljust(16)
            lines.append(f"{first_part} {qty_str} {tot_str}\n")
        elif rem_words:
            first_word = rem_words[0]
            rem_words = rem_words[1:]
            lines.append(f"{first_word}\n")
            lines.append(f"{' ' * 16} {qty_str} {tot_str}\n")
        if rem_words:
            rem_text = " ".join(rem_words)
            for cont in textwrap.wrap(rem_text, width=30, break_long_words=False, break_on_hyphens=False) or [rem_text]:
                lines.append(f"  {cont}\n")
    else:
        qty_str = qty_disp.center(5)
        rate_str = f"{price:.2f}".rjust(7)
        tot_str = ("FREE" if is_gift else f"{line_total:.2f}").rjust(7)
        words = name.split()
        first_line_words = []
        rem_words = []
        current_len = 0
        for i, w in enumerate(words):
            needed = len(w) if not first_line_words else current_len + 1 + len(w)
            if needed <= 26:
                first_line_words.append(w)
                current_len = needed
            else:
                rem_words = words[i:]
                break
        if first_line_words:
            first_part = " ".join(first_line_words).ljust(26)
            lines.append(f"{first_part} {qty_str} {rate_str} {tot_str}\n")
        elif rem_words:
            first_word = rem_words[0]
            rem_words = rem_words[1:]
            lines.append(f"{first_word}\n")
            lines.append(f"{' ' * 26} {qty_str} {rate_str} {tot_str}\n")
        if rem_words:
            rem_text = " ".join(rem_words)
            for cont in textwrap.wrap(rem_text, width=46, break_long_words=False, break_on_hyphens=False) or [rem_text]:
                lines.append(f"  {cont}\n")
    return "".join(lines)


def is_returnable_item(it):
    """
    Robust check for item exchangeability / return eligibility.
    Accepts boolean, strings ('true', '1'), policy_type, or return_window_days.
    """
    val = it.get("is_exchangeable")
    if val is True or val == "true" or val == "True" or val == 1 or val == "1":
        return True
    pol = str(it.get("policy_type") or "").upper()
    if pol in ("RETURN_AND_REFUND", "REPLACEMENT_ONLY"):
        return True
    try:
        if int(it.get("return_window_days") or 0) > 0:
            return True
    except (ValueError, TypeError):
        pass
    return False


def format_datetime_ist(dt_str):
    """Safely formats UTC/ISO date string to Indian Standard Time (IST)."""
    if not dt_str:
        return "Today"
    try:
        from datetime import datetime, timezone, timedelta
        cleaned = str(dt_str).replace('Z', '+00:00')
        if 'T' in cleaned or '-' in cleaned:
            dt = datetime.fromisoformat(cleaned)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ist = timezone(timedelta(hours=5, minutes=30))
            return dt.astimezone(ist).strftime("%d %b %Y, %I:%M %p")
    except Exception:
        pass
    return str(dt_str)[:19].replace("T", " ")


def build_escpos_receipt(order, store_settings=None, paper_width="58mm"):
    store_settings = store_settings or {}
    is_58 = paper_width != "80mm"
    line_width = 32 if is_58 else 48

    bill_template = str(store_settings.get("bill_template") or "CLASSIC_THERMAL").upper()
    is_modern = bill_template == "MODERN_CLEAN"
    is_compact = bill_template == "COMPACT_MINI"
    is_gst_formal = bill_template == "GST_FORMAL"
    is_boutique = bill_template == "BRANDED_BOUTIQUE"

    raw_cfg = store_settings.get("bill_config") if isinstance(store_settings.get("bill_config"), dict) else {}
    cfg = {
        "show_logo_mark": raw_cfg.get("show_logo_mark", raw_cfg.get("show_logo", True)),
        "show_address": raw_cfg.get("show_address", True),
        "show_phone": raw_cfg.get("show_phone", True),
        "show_email_website": raw_cfg.get("show_email_website", False),
        "show_gstin": raw_cfg.get("show_gstin", True),
        "show_tax_breakdown": raw_cfg.get("show_tax_breakdown", raw_cfg.get("show_gstin", True)),
        "show_cashier": raw_cfg.get("show_cashier", True),
        "show_customer": raw_cfg.get("show_customer", True),
        "show_item_sku": raw_cfg.get("show_item_sku", raw_cfg.get("show_sku", False)),
        "show_item_mrp": raw_cfg.get("show_item_mrp", raw_cfg.get("show_mrp", True)),
        "show_savings_banner": raw_cfg.get("show_savings_banner", raw_cfg.get("show_savings", True)),
        "show_payment_breakdown": raw_cfg.get("show_payment_breakdown", True),
        "show_qr_code": raw_cfg.get("show_qr_code", raw_cfg.get("show_qr", True)),
        "show_return_policy": raw_cfg.get("show_return_policy", raw_cfg.get("show_policy", True)),
        "show_footer": raw_cfg.get("show_footer", True),
        "header_tagline": raw_cfg.get("header_tagline", ""),
        "footer_message": raw_cfg.get("footer_message", store_settings.get("receipt_footer") or "Thank you for shopping with us! Visit again."),
    }
    divider = (b"=" if (is_gst_formal or is_boutique) else b"-") * line_width + b"\n"

    buf = bytearray()
    
    # 1. Initialize printer & template-aware line spacing
    buf += ESC + b'@'
    buf += (ESC + b'3\x14') if is_compact else (ESC + b'2')
    
    # Check if this order is a Customer Credit / Pay Later bill
    is_pay_later = (str(order.get("payment_method") or "").upper() == "PAY_LATER") or bool(order.get("pay_later_details"))
    order_type = str(order.get("order_type") or "OFFLINE").upper()
    is_online = (order_type == "ONLINE")

    pos_brand = (
        store_settings.get("pos_display_name")
        or order.get("pos_display_name")
        or store_settings.get("name")
        or store_settings.get("store_name")
        or order.get("store_name")
        or "STORE"
    ).strip().upper()
    online_brand = (
        store_settings.get("store_name")
        or store_settings.get("name")
        or order.get("store_name")
        or pos_brand
        or "STORE"
    ).strip().upper()
    store_name = online_brand if is_online else pos_brand

    # 2. Store Header (Centered)
    gstin = str(store_settings.get("gstin") or order.get("store_gstin") or "").strip()
    has_gstin = bool(gstin)

    buf += ESC + b'a\x01' # Center

    # Print optional brand logo image as crisp 1-bit B&W raster bitmap
    logo_src = store_settings.get("logo") or store_settings.get("logo_url") or order.get("store_logo")
    if cfg["show_logo_mark"] and logo_src:
        logo_bytes = generate_logo_escpos(logo_src, paper_width)
        if logo_bytes:
            buf += logo_bytes

    if is_boutique:
        buf += divider

    if order.get("is_reprint"):
        buf += ESC + b'E\x01'
        buf += b"*** DUPLICATE / REPRINT ***\n"
        buf += ESC + b'E\x00'

    if is_pay_later:
        buf += ESC + b'E\x01'
        buf += b"*** STORE CREDIT INVOICE ***\n" if has_gstin else b"*** STORE CREDIT BILL ***\n"
        buf += ESC + b'E\x00'
    elif str(order.get("payment_method") or "").upper() == "COD" and str(order.get("status") or "").upper() not in ("DELIVERED", "COMPLETED"):
        buf += ESC + b'E\x01'
        buf += b"*** TAX INVOICE - TO PAY (COD) ***\n" if has_gstin else b"*** RETAIL BILL - TO PAY (COD) ***\n"
        buf += ESC + b'E\x00'
    else:
        buf += ESC + b'E\x01'
        if is_gst_formal and has_gstin:
            buf += b"TAX INVOICE\n"
        else:
            buf += b"*** RETAIL TAX INVOICE ***\n" if has_gstin else b"*** RETAIL BILL / RECEIPT ***\n"
        buf += ESC + b'E\x00'

    # Store brand title
    title_text = " ".join(list(store_name)) if (is_boutique and len(store_name) <= (line_width // 2)) else store_name
    buf += ESC + b'!\x10' # Double height, standard width
    for sn in (textwrap.wrap(title_text, width=line_width, break_long_words=False, break_on_hyphens=False) or [title_text]):
        buf += safe_encode_escpos(sn + "\n")
    buf += ESC + b'!\x00' # Normal font

    header_tagline = str(cfg.get("header_tagline") or "").strip()
    if header_tagline:
        for htl in (textwrap.wrap(header_tagline, width=line_width, break_long_words=False, break_on_hyphens=False) or [header_tagline]):
            buf += safe_encode_escpos(htl + "\n")

    legal_name = str(store_settings.get("trade_name") or order.get("store_trade_name") or "").strip()
    if legal_name and legal_name.upper() != store_name.upper():
        tl_txt = f"(by {legal_name})"
        for tl in (textwrap.wrap(tl_txt, width=line_width, break_long_words=False, break_on_hyphens=False) or [tl_txt]):
            buf += safe_encode_escpos(tl + "\n")

    if cfg["show_gstin"] and gstin:
        buf += safe_encode_escpos(f"GSTIN: {gstin}\n")

    store_addr = str(
        store_settings.get("store_address")
        or store_settings.get("address")
        or order.get("store_address")
        or ""
    ).strip()
    if cfg["show_address"] and store_addr:
        for addr_line in store_addr.split("\n"):
            addr_line = addr_line.strip()
            if addr_line:
                for w in (textwrap.wrap(addr_line, width=line_width, break_long_words=False, break_on_hyphens=False) or [addr_line]):
                    buf += safe_encode_escpos(w + "\n")

    if cfg["show_email_website"]:
        s_email = str(store_settings.get("support_email") or order.get("store_support_email") or "").strip()
        s_web = str(store_settings.get("website_url") or order.get("store_website") or "").strip()
        if s_email:
            buf += safe_encode_escpos(s_email + "\n")
        if s_web:
            buf += safe_encode_escpos(s_web + "\n")

    buf += divider
    
    # 3. Invoice & Metadata (preserve store-branded invoice prefix; NEVER force ED-POS-)
    buf += ESC + b'a\x00' # Left
    fallback_pref = str(store_settings.get("invoice_prefix") or store_settings.get("short_code") or "").strip().upper()
    if not fallback_pref:
        words = [''.join(c for c in w if c.isalnum()) for w in store_name.split() if w]
        fallback_pref = (''.join(w[0] for w in words[:4])[:6] if len(words) >= 2 else (words[0][:4] if words else "STR")) or "STR"
    raw_inv = str(order.get("invoice_number") or order.get("order_id") or f"{fallback_pref}-POS-{order.get('id', 'REC')}").strip()
    inv_num = raw_inv if "-" in raw_inv else f"{fallback_pref}-POS-{raw_inv}"
    
    date_str = format_datetime_ist(order.get("created_at") or order.get("date"))
    order_type_str = "Store Walk-in (POS)" if not is_online else "Online Delivery"
    cashier = order.get("cashier_name") or "Terminal 1"
    
    buf += safe_encode_escpos(f"Invoice: {inv_num}\n")
    buf += safe_encode_escpos(f"Date:    {date_str}\n")
    buf += safe_encode_escpos(f"Type:    {order_type_str}\n")
    if cfg["show_cashier"]:
        buf += safe_encode_escpos(f"Cashier: {cashier}\n")
    
    c_name = str(order.get("customer_name") or order.get("user_name") or "").strip()
    c_phone = str(order.get("customer_phone") or order.get("user_phone") or "").strip()
    clean_name = re.sub(r'[\s\-\(\)\+]', '', c_name)
    if clean_name.isdigit() and len(clean_name) >= 7 and bool(re.search(r'[a-zA-Z\u0900-\u097F]', c_phone)):
        c_name, c_phone = c_phone, c_name

    if cfg["show_customer"]:
        if c_name and c_name.lower() != "walk-in":
            cust_lines = textwrap.wrap(f"Customer: {c_name}", width=line_width, break_long_words=False, break_on_hyphens=False)
            for cl in (cust_lines or [f"Customer: {c_name}"]):
                buf += safe_encode_escpos(cl + "\n")
        elif not c_phone:
            buf += b"Customer: Walk-in\n"
        if c_phone:
            buf += safe_encode_escpos(f"Phone:    {c_phone}\n")
        
    delivery_addr = order.get("address_text") or order.get("delivery_address")
    if delivery_addr and is_online:
        buf += b"Deliver To:\n"
        for addr_l in str(delivery_addr).split("\n"):
            addr_l = addr_l.strip()
            if addr_l:
                for w in (textwrap.wrap(addr_l, width=line_width, break_long_words=False, break_on_hyphens=False) or [addr_l]):
                    buf += safe_encode_escpos(f"  {w}\n")
        
    buf += divider
    
    # 4. Items Table Header
    buf += ESC + b'E\x01' # Bold
    if is_58:
        buf += b"Item             Qty     Total\n"
    else:
        buf += b"Item                       Qty    Rate   Total\n"
    buf += ESC + b'E\x00'
    buf += (b"-" * line_width + b"\n")
    
    items = order.get("items")
    if not isinstance(items, (list, tuple)):
        items = []
    active_items = [
        it for it in items
        if isinstance(it, dict) and not it.get("is_cancelled") and parse_qty(it.get("quantity") if not is_online else (it.get("picked_quantity") or it.get("quantity"))) > 0
    ]
    
    is_free_item = lambda it: bool(it.get("is_free_gift")) or float(it.get("price") or 0.0) <= 0.0
    policy_items = [it for it in active_items if not is_free_item(it)] or active_items
    exchangeable_items = [it for it in policy_items if is_returnable_item(it)]
    non_exchangeable_items = [it for it in policy_items if not is_returnable_item(it)]
    has_items = len(policy_items) > 0
    has_exch = len(exchangeable_items) > 0
    has_non_exch = len(non_exchangeable_items) > 0
    is_mixed = has_items and has_exch and has_non_exch
    is_all_non_ret = has_items and not has_exch and has_non_exch
    is_all_exch = has_items and has_exch and not has_non_exch

    for it in active_items:
        raw_name = str(it.get("product_name") or it.get("name") or "Item").strip()
        is_gift = is_free_item(it)
        is_ret = is_returnable_item(it)
        if is_gift:
            name = f"{raw_name} [FREE GIFT]"
        else:
            name = (raw_name + "*") if (is_mixed and not is_ret) else raw_name
        qty = parse_qty(it.get("quantity") if not is_online else (it.get("picked_quantity") or it.get("quantity")))
        price = float(it.get("price") or 0.0)
        mrp = float(it.get("mrp") or 0.0)
        line_total = float(it["line_total"]) if it.get("line_total") is not None else (price * qty)
        
        row_str = format_item_row(name, qty, price, line_total, is_58, is_gift=is_gift)
        buf += safe_encode_escpos(row_str)
        sub_parts = []
        if cfg["show_item_sku"] and (it.get("sku") or it.get("barcode")):
            sub_parts.append(f"SKU:{it.get('sku') or it.get('barcode')}")
        if cfg["show_item_mrp"] and not is_gift and mrp > price:
            sub_parts.append(f"MRP {mrp:.2f} Rate {price:.2f}")
        if sub_parts:
            buf += safe_encode_escpos("  " + " | ".join(sub_parts)[:line_width - 2] + "\n")

    buf += (b"-" * line_width + b"\n")
    
    # 5. Financial Totals
    items_sub = sum(
        float(i["line_total"]) if i.get("line_total") is not None else (float(i.get("price") or 0.0) * parse_qty(i.get("quantity") if not is_online else (i.get("picked_quantity") or i.get("quantity"))))
        for i in active_items
    )
    if items_sub > 0:
        buf += safe_encode_escpos(format_two_column("Items Subtotal:", f"{items_sub:.2f}", line_width))

    delivery_fee = float(order.get("delivery_fee") or 0.0)
    if delivery_fee > 0:
        buf += safe_encode_escpos(format_two_column("Delivery Fee:", f"{delivery_fee:.2f}", line_width))
        
    handling_fee = float(order.get("handling_fee") or 0.0)
    if handling_fee > 0:
        fee_label = "Carry Bag Fee:" if not is_online else "Handling Fee:"
        buf += safe_encode_escpos(format_two_column(fee_label, f"{handling_fee:.2f}", line_width))

    delivery_tip = float(order.get("delivery_tip") or 0.0)
    if delivery_tip > 0:
        buf += safe_encode_escpos(format_two_column("Delivery Tip:", f"{delivery_tip:.2f}", line_width))
        
    discount = float(order.get("discount_amount") or 0.0)
    if discount > 0:
        disc_label = "Discount Applied" if not is_online else "Coupon Discount"
        tier_name = order.get("pos_discount_tier_name")
        if tier_name and tier_name != disc_label:
            disc_label = f"Discount ({tier_name})"
        buf += safe_encode_escpos(format_two_column(f"{disc_label}:", f"-{discount:.2f}", line_width))
        
    tax = float(order.get("tax") or 0.0)
    if tax > 0:
        buf += safe_encode_escpos(format_two_column("GST / Taxes (Incl.):" if not is_online else "GST / Taxes:", f"{tax:.2f}", line_width))
        
    total_amt = float(order.get("total_amount") or 0.0)
    
    # Round-Off Adjustment: prefer explicit order round_off; otherwise choose inclusive vs exclusive
    # formula cleanly so GST-inclusive retail bills NEVER print a fake negative Round-Off!
    if order.get("round_off") is not None:
        round_diff = float(order.get("round_off") or 0.0)
    else:
        raw_incl = items_sub + delivery_fee + handling_fee + delivery_tip - discount
        raw_excl = raw_incl + tax
        diff_incl = total_amt - raw_incl
        diff_excl = total_amt - raw_excl
        round_diff = diff_incl if abs(diff_incl) <= abs(diff_excl) else diff_excl
    if 0.01 <= abs(round_diff) <= 5.0:
        buf += safe_encode_escpos(format_two_column("Round-Off:", f"{round_diff:+.2f}", line_width))

    savings = float(order.get("savings_amount") or 0.0)
    if cfg["show_savings_banner"] and savings > 0:
        buf += safe_encode_escpos(format_two_column("Total Savings:", f"{savings:.2f}", line_width))
        buf += divider
        
    tot_str = f"Rs. {total_amt:.2f}"
    
    if is_modern:
        buf += GS + b'B\x01' # Inverted black bar for Modern Clean total
    buf += ESC + b'E\x01'
    buf += safe_encode_escpos(format_two_column("TOTAL:", tot_str, line_width))
    buf += ESC + b'E\x00'
    if is_modern:
        buf += GS + b'B\x00'
    
    if cfg["show_payment_breakdown"]:
        pm = "PAY LATER / STORE CREDIT (DUE)" if is_pay_later else str(order.get("payment_method") or "CASH").upper()
        payments = order.get("payments") or []
        if len(payments) > 1:
            buf += b"Payment Modes:       SPLIT\n"
            for p in payments:
                method = str(p.get("payment_method") or "CASH").upper()
                amt = float(p.get("amount") or 0.0)
                buf += safe_encode_escpos(format_two_column(f"  * {method}", f"Rs. {amt:.2f}", line_width))
        else:
            buf += safe_encode_escpos(format_two_column("Payment Mode:", pm, line_width))
        cash_tendered = float(order.get("cash_tendered") or 0.0)
        if not is_pay_later and cash_tendered > 0:
            change_ret = float(order.get("change_returned") if order.get("change_returned") is not None else max(0.0, cash_tendered - total_amt))
            buf += safe_encode_escpos(format_two_column("Cash Received:", f"Rs. {cash_tendered:.2f}", line_width))
            if change_ret > 0.005:
                buf += safe_encode_escpos(format_two_column("Change Returned:", f"Rs. {change_ret:.2f}", line_width))
    
    pld = order.get("pay_later_details")
    if is_pay_later:
        buf += (b"=" * line_width + b"\n")
        buf += ESC + b'E\x01'
        buf += b"*** CUSTOMER CREDIT LEDGER ***\n"
        buf += ESC + b'E\x00'
        
        if pld:
            prev_due = float(pld.get("previous_due") or 0.0)
            curr_bill = float(pld.get("current_bill") or total_amt)
            tot_due = float(pld.get("total_due") or (prev_due + curr_bill))
            cred_lim = pld.get("credit_limit")
            avail_cred = pld.get("available_credit")
            
            buf += safe_encode_escpos(format_two_column("Previous Due:", f"Rs. {prev_due:.2f}", line_width))
            buf += safe_encode_escpos(format_two_column("Current Bill:", f"Rs. {curr_bill:.2f}", line_width))
            buf += (b"-" * line_width + b"\n")
            buf += ESC + b'E\x01'
            buf += safe_encode_escpos(format_two_column("TOTAL DUE BALANCE:", f"Rs. {tot_due:.2f}", line_width))
            buf += ESC + b'E\x00'
            
            if cred_lim is not None:
                buf += safe_encode_escpos(format_two_column("Credit Limit:", f"Rs. {float(cred_lim):.2f}", line_width))
                if avail_cred is not None:
                    buf += safe_encode_escpos(format_two_column("Available Credit:", f"Rs. {float(avail_cred):.2f}", line_width))
        else:
            buf += ESC + b'E\x01'
            buf += safe_encode_escpos(format_two_column("CREDIT DUE TODAY:", f"Rs. {total_amt:.2f}", line_width))
            buf += ESC + b'E\x00'
            
        buf += (b"-" * line_width + b"\n")
        buf += b"* PLEASE CLEAR DUES AS PER TERMS *\n"
        buf += (b"=" * line_width + b"\n")
    else:
        buf += (b"-" * line_width + b"\n")

    # 5b. GST HSN Summary Table (only when store has GSTIN or explicit order tax > 0)
    gst_bd = order.get("gst_breakdown") or {}
    gst_slabs = [s for s in (gst_bd.get("slabs") or []) if float(s.get("gst_rate") or 0) > 0]
    has_order_tax = float(order.get("tax") or 0) > 0
    if cfg["show_tax_breakdown"] and gst_slabs and (has_gstin or has_order_tax):
        buf += ESC + b'E\x01'
        buf += b"GST BREAKUP (INCLUSIVE)\n"
        buf += ESC + b'E\x00'
        if line_width >= 42:
            buf += b"HSN/Slab   Taxable    CGST    SGST\n"
        else:
            buf += b"Rate  Taxable   CGST   SGST\n"
        for s in gst_slabs:
            rate = float(s.get("gst_rate") or 0)
            taxable = float(s.get("taxable_value") or 0)
            cgst = float(s.get("cgst_amount") or 0)
            sgst = float(s.get("sgst_amount") or 0)
            hsn = str(s.get("hsn_code") or "-")[:6]
            if line_width >= 42:
                row = f"{hsn:<6} {rate:>2.0f}% {taxable:>8.2f} {cgst:>7.2f} {sgst:>7.2f}\n"
            else:
                row = f"{rate:>2.0f}%  {taxable:>8.2f} {cgst:>6.2f} {sgst:>6.2f}\n"
            buf += safe_encode_escpos(row)
        tot_gst = float(gst_bd.get("total_gst") or 0)
        buf += safe_encode_escpos(format_two_column("Total GST Tax:", f"Rs. {tot_gst:.2f}", line_width))
        buf += (b"-" * line_width + b"\n")
    
    # 6. Footer Message & Policy Notice
    buf += ESC + b'a\x01' # Center
    if cfg.get("show_footer", True):
        footer_msg = str(cfg.get("footer_message") or "Thank you for shopping with us!").strip()
        if is_boutique:
            buf += divider
        for fm in (textwrap.wrap(footer_msg, width=line_width, break_long_words=False, break_on_hyphens=False) or [footer_msg]):
            buf += safe_encode_escpos(fm + "\n")

    if cfg["show_return_policy"]:
        if not has_items:
            p_hdr = "*** RETAIL TAX INVOICE ***" if has_gstin else "*** RETAIL BILL / RECEIPT ***"
            p_sub = "Please retain this original receipt for eligible returns/exchanges within 7 days."
        elif is_all_non_ret:
            p_hdr = "*** ALL ITEMS FINAL SALE ***"
            p_sub = "Perishable, grocery & hygiene items strictly non-returnable once accepted."
        elif is_mixed:
            p_hdr = "*** CONDITIONAL RETURN POLICY ***"
            p_sub = "7-day exchange applicable ONLY on items without (*). Perishables and items marked (*) are strictly final sale."
        else:
            p_hdr = "*** 7-DAY EXCHANGE AVAILABLE ***"
            custom_pol = store_settings.get("return_policy_text") or order.get("store_return_policy")
            if custom_pol and "packaged grocery" not in custom_pol.lower():
                p_sub = custom_pol
            else:
                receipt_term = "tax invoice" if has_gstin else "bill/receipt"
                p_sub = f"7-day exchange available on eligible sealed packaged goods with original {receipt_term}."

        buf += safe_encode_escpos(p_hdr + "\n")
        for p_line in (textwrap.wrap(p_sub, width=line_width, break_long_words=False, break_on_hyphens=False) or [p_sub]):
            buf += safe_encode_escpos(p_line + "\n")
        
    # 7. QR Code: Stores exact Order/Invoice ID for instant barcode/2D scanner returns & lookup
    if cfg["show_qr_code"]:
        buf += b"\n"
        qr_bitmap = generate_qr_escpos(inv_num, paper_width)
        if qr_bitmap:
            buf += qr_bitmap
            buf += b"\n"
        buf += safe_encode_escpos(f"{inv_num}\n")
        buf += safe_encode_escpos("Scan for returns & bill lookup\n")

    if is_gst_formal:
        buf += b"\n"
        buf += ESC + b'a\x00'
        buf += safe_encode_escpos(format_two_column("Customer Sign", "Auth. Signatory", line_width))
        buf += ESC + b'a\x01'
    
    # 8. Customer Support Helpline at the very bottom
    support_phone = str(
        store_settings.get("support_phone")
        or order.get("store_support_phone")
        or store_settings.get("phone")
        or order.get("store_phone")
        or ""
    ).strip()
    if cfg["show_phone"] and support_phone:
        sup_str = f"Customer Support: {support_phone}"
        for s_line in (textwrap.wrap(sup_str, width=line_width, break_long_words=False, break_on_hyphens=False) or [sup_str]):
            buf += safe_encode_escpos(s_line + "\n")
    
    # 9. Feed 4 lines (or 3 for compact saver) + ESC/POS partial auto-cut (ignored on tear-bar units)
    buf += ESC + (b'd\x03' if is_compact else b'd\x04')
    buf += GS + b'V\x42\x00'
    
    return bytes(buf)


def build_escpos_shift_report(shift_data, store_settings=None, report_type="Z-REPORT", paper_width="58mm"):
    """Builds a thermal X-Report / Z-Report cash register reconciliation slip."""
    store_settings = store_settings or {}
    line_width = 48 if paper_width == "80mm" else 32
    buf = bytearray()
    buf += ESC + b'@'
    buf += ESC + b'2'
    buf += ESC + b'a\x01'  # Center
    buf += ESC + b'E\x01'
    brand = str(store_settings.get("pos_display_name") or store_settings.get("name") or "RETAIL STORE").upper()
    buf += safe_encode_escpos(f"{brand}\n")
    buf += safe_encode_escpos(f"*** {report_type.upper()} SHIFT SLIP ***\n")
    buf += ESC + b'E\x00'
    buf += (b"-" * line_width + b"\n")
    buf += ESC + b'a\x00'  # Left

    m = shift_data.get("live_metrics") or shift_data
    buf += safe_encode_escpos(format_two_column("Shift ID:", f"#{shift_data.get('id', '-')}", line_width))
    buf += safe_encode_escpos(format_two_column("Counter:", str(shift_data.get("counter_name") or "Counter 1"), line_width))
    buf += safe_encode_escpos(format_two_column("Cashier:", str(shift_data.get("cashier_name") or "Cashier"), line_width))
    buf += safe_encode_escpos(format_two_column("Status:", str(shift_data.get("status") or "OPEN"), line_width))
    buf += (b"-" * line_width + b"\n")
    buf += safe_encode_escpos(format_two_column("Opening Float:", f"Rs. {float(m.get('opening_float') or 0):.2f}", line_width))
    buf += safe_encode_escpos(format_two_column("Cash Sales:", f"Rs. {float(m.get('cash_sales') or 0):.2f}", line_width))
    buf += safe_encode_escpos(format_two_column("UPI/Digital:", f"Rs. {float(m.get('upi_sales') or 0):.2f}", line_width))
    if float(m.get('card_sales') or 0) > 0:
        buf += safe_encode_escpos(format_two_column("Card Sales:", f"Rs. {float(m.get('card_sales') or 0):.2f}", line_width))
    buf += safe_encode_escpos(format_two_column("PayLater Due:", f"Rs. {float(m.get('pay_later_sales') or 0):.2f}", line_width))
    if float(m.get('cash_refunds') or 0) > 0:
        buf += safe_encode_escpos(format_two_column("Cash Refunds:", f"Rs. {float(m.get('cash_refunds') or 0):.2f}", line_width))
    buf += safe_encode_escpos(format_two_column("Cash In (+):", f"Rs. {float(m.get('cash_in') or 0):.2f}", line_width))
    buf += safe_encode_escpos(format_two_column("Cash Out (-):", f"Rs. {float(m.get('cash_out') or 0):.2f}", line_width))
    buf += (b"-" * line_width + b"\n")
    buf += ESC + b'E\x01'
    buf += safe_encode_escpos(format_two_column("Expected Cash:", f"Rs. {float(m.get('expected_closing_cash') or 0):.2f}", line_width))
    if m.get("actual_closing_cash") is not None:
        actual = float(m.get("actual_closing_cash") or 0)
        exp = float(m.get("expected_closing_cash") or 0)
        buf += safe_encode_escpos(format_two_column("Counted Cash:", f"Rs. {actual:.2f}", line_width))
        buf += safe_encode_escpos(format_two_column("Variance:", f"Rs. {(actual - exp):+.2f}", line_width))
    buf += ESC + b'E\x00'
    buf += (b"=" * line_width + b"\n")
    buf += ESC + b'a\x01'
    bills_cnt = int(m.get('total_bills') if m.get('total_bills') is not None else (m.get('orders_count') or 0))
    buf += safe_encode_escpos(f"Orders Billed: {bills_cnt}\n")
    buf += b"Cashier Sign: __________________\n"
    buf += ESC + b'd\x04'
    buf += GS + b'V\x42\x00'  # Partial auto-cut (gracefully ignored on printers without cutter)
    return bytes(buf)


_printer_lock = threading.Lock()


def detect_receipt_protocol(printer_name=""):
    """Auto-detect thermal receipt language: Star Line Mode vs universal ESC/POS."""
    name = str(printer_name or "").lower()
    if any(k in name for k in ("star ", "star-", "tsp100", "tsp143", "tsp650", "tsp700", "mc-print", "mcprint", "starprnt")):
        return "star"
    return "escpos"


def _pil_image_to_escpos_raster(img, paper_width="58mm"):
    """Converts a PIL image into 1-bit ESC/POS GS v 0 raster command bytes."""
    total_dots = 384 if paper_width != "80mm" else 576
    bytes_per_row = total_dots // 8
    bw = img.convert("L").point(lambda p: 0 if p < 180 else 255, mode="1")
    w, h = bw.size
    if w != total_dots:
        canvas = Image.new("1", (total_dots, h), 1)
        canvas.paste(bw, (max(0, (total_dots - w) // 2), 0))
        bw = canvas
    raster = bytearray()
    px = bw.load()
    for y in range(h):
        for bx in range(bytes_per_row):
            bval = 0
            x0 = bx * 8
            for bit in range(8):
                if px[x0 + bit, y] == 0:
                    bval |= (1 << (7 - bit))
            raster.append(bval)
    xL = bytes_per_row % 256
    xH = bytes_per_row // 256
    yL = h % 256
    yH = h // 256
    return bytes([0x1D, 0x76, 0x30, 0x00, xL, xH, yL, yH]) + bytes(raster)


def build_raster_receipt(order, store_settings=None, paper_width="58mm"):
    """
    Universal Raster Image Mode (GS v 0 bitmap):
    Works on 100% of generic/budget ESC/POS printers even when printer firmware
    lacks ₹ (Rupee), UTF-8, or custom font codepages!
    """
    from PIL import ImageDraw, ImageFont
    store_settings = store_settings or {}
    total_dots = 384 if paper_width != "80mm" else 576
    line_chars = 32 if paper_width != "80mm" else 46

    def _load_font(size, bold=False):
        candidates = (
            [
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
                "C:\\Windows\\Fonts\\consolab.ttf" if bold else "C:\\Windows\\Fonts\\consola.ttf",
                "C:\\Windows\\Fonts\\arialbd.ttf" if bold else "C:\\Windows\\Fonts\\arial.ttf",
            ]
        )
        for fp in candidates:
            if os.path.exists(fp):
                try:
                    return ImageFont.truetype(fp, size)
                except Exception:
                    pass
        return ImageFont.load_default()

    f_title = _load_font(22 if total_dots >= 576 else 18, bold=True)
    f_bold = _load_font(17 if total_dots >= 576 else 15, bold=True)
    f_reg = _load_font(16 if total_dots >= 576 else 14, bold=False)

    brand = str(store_settings.get("pos_display_name") or store_settings.get("name") or order.get("store_name") or "RETAIL STORE").upper()
    addr = str(store_settings.get("address") or order.get("store_address") or "").strip()
    phone = str(store_settings.get("phone") or order.get("store_phone") or "").strip()
    gstin = str(store_settings.get("gstin") or order.get("store_gstin") or "").strip()
    inv = str(order.get("invoice_number") or order.get("id") or "POS-BILL")
    pay_mode = str(order.get("payment_method") or "CASH").upper()
    total_amt = float(order.get("total_amount") or 0)
    discount_amt = float(order.get("discount_amount") or 0)
    items = order.get("items") or []

    lines = []  # (text, font, align)
    if order.get("is_reprint"):
        lines.append(("*** DUPLICATE / REPRINT ***", f_bold, "center"))
    lines.append(("RETAIL TAX INVOICE" if gstin else "RETAIL BILL / RECEIPT", f_bold, "center"))
    lines.append((brand, f_title, "center"))
    if addr:
        for ln in textwrap.wrap(addr, width=line_chars):
            lines.append((ln, f_reg, "center"))
    if phone:
        lines.append((f"Ph: {phone}", f_reg, "center"))
    if gstin:
        lines.append((f"GSTIN: {gstin}", f_bold, "center"))
    lines.append(("-" * line_chars, f_reg, "left"))
    lines.append((f"Bill: {inv}", f_bold, "left"))
    lines.append((f"Date: {format_datetime_ist(order.get('created_at') or order.get('date'))}", f_reg, "left"))
    lines.append((f"Pay : {pay_mode}", f_reg, "left"))
    lines.append(("-" * line_chars, f_reg, "left"))
    for it in items:
        nm = str(it.get("name") or it.get("product_name") or "Item")
        qty = float(it.get("quantity") or 1)
        qty_s = str(int(qty)) if abs(qty - round(qty)) < 1e-4 else f"{qty:.2f}"
        lt = float(it.get("line_total") or it.get("total_price") or (float(it.get("unit_price") or it.get("price") or 0) * qty))
        lines.append((nm[:line_chars], f_bold, "left"))
        lines.append((format_two_column(f"  {qty_s} x ₹{float(it.get('unit_price') or it.get('price') or 0):.2f}", f"₹{lt:.2f}", line_chars).rstrip("\n"), f_reg, "left"))
    lines.append(("-" * line_chars, f_reg, "left"))
    if discount_amt > 0.005:
        lines.append((format_two_column("Discount:", f"-₹{discount_amt:.2f}", line_chars).rstrip("\n"), f_reg, "left"))
    lines.append((format_two_column("GRAND TOTAL:", f"₹{total_amt:.2f}", line_chars).rstrip("\n"), f_title, "left"))
    payments = order.get("payments") or []
    if len(payments) > 1:
        lines.append(("Split Payments:", f_bold, "left"))
        for p in payments:
            lines.append((format_two_column(f"  {str(p.get('payment_method') or 'CASH').upper()}", f"₹{float(p.get('amount') or 0):.2f}", line_chars).rstrip("\n"), f_reg, "left"))
    cash_tendered = float(order.get("cash_tendered") or 0.0)
    if cash_tendered > 0:
        chg = float(order.get("change_returned") if order.get("change_returned") is not None else max(0.0, cash_tendered - total_amt))
        lines.append((format_two_column("Cash Received:", f"₹{cash_tendered:.2f}", line_chars).rstrip("\n"), f_reg, "left"))
        if chg > 0.005:
            lines.append((format_two_column("Change Returned:", f"₹{chg:.2f}", line_chars).rstrip("\n"), f_bold, "left"))
    pld = order.get("pay_later_details")
    if isinstance(pld, dict):
        lines.append(("-" * line_chars, f_reg, "left"))
        lines.append(("PAY LATER LEDGER", f_bold, "center"))
        lines.append((format_two_column("Prev Due:", f"₹{float(pld.get('previous_due') or 0):.2f}", line_chars).rstrip("\n"), f_reg, "left"))
        lines.append((format_two_column("Total Due:", f"₹{float(pld.get('total_due') or 0):.2f}", line_chars).rstrip("\n"), f_bold, "left"))
    lines.append(("=" * line_chars, f_reg, "left"))
    footer = str(store_settings.get("receipt_footer") or "Thank you for shopping with us!").strip()
    for ln in textwrap.wrap(footer, width=line_chars):
        lines.append((ln, f_reg, "center"))

    # Estimate canvas height generously and crop cleanly
    est_h = max(320, len(lines) * 26 + 80)
    img = Image.new("L", (total_dots, est_h), 255)
    draw = ImageDraw.Draw(img)
    y = 10
    for txt, font, align in lines:
        bbox = draw.textbbox((0, 0), txt, font=font)
        tw = bbox[2] - bbox[0]
        th = max(16, bbox[3] - bbox[1])
        x = max(4, (total_dots - tw) // 2) if align == "center" else 6
        draw.text((x, y), txt, fill=0, font=font)
        y += th + 7
    img = img.crop((0, 0, total_dots, y + 12))

    buf = bytearray()
    buf += ESC + b"@"
    buf += _pil_image_to_escpos_raster(img, paper_width=paper_width)
    qr_bitmap = generate_qr_escpos(inv, paper_width)
    if qr_bitmap:
        buf += b"\n" + qr_bitmap + b"\n"
    buf += ESC + b"d\x04"
    buf += GS + b"V\x42\x00"
    return bytes(buf)


def build_star_receipt(order, store_settings=None, paper_width="80mm"):
    """
    Native Star Micronics StarPRNT / Star Line Mode receipt (TSP100, TSP143, mC-Print).
    Translates clean receipt layout into Star Line commands + Star partial cut (ESC d 2).
    """
    store_settings = store_settings or {}
    line_width = 48 if paper_width == "80mm" else 32
    buf = bytearray()
    buf += ESC + b"@"  # Reset Star printer
    buf += ESC + GS + b"a\x01"  # Center align (Star Line)
    buf += ESC + b"E"  # Bold ON
    if order.get("is_reprint"):
        buf += b"*** DUPLICATE / REPRINT ***\n"
    brand = str(store_settings.get("pos_display_name") or store_settings.get("name") or order.get("store_name") or "RETAIL STORE").upper()
    buf += safe_encode_escpos(brand + "\n")
    buf += ESC + b"F"  # Bold OFF
    addr = str(store_settings.get("address") or order.get("store_address") or "").strip()
    phone = str(store_settings.get("phone") or order.get("store_phone") or "").strip()
    gstin = str(store_settings.get("gstin") or order.get("store_gstin") or "").strip()
    if addr:
        for ln in textwrap.wrap(addr, width=line_width):
            buf += safe_encode_escpos(ln + "\n")
    if phone:
        buf += safe_encode_escpos(f"Ph: {phone}\n")
    if gstin:
        buf += safe_encode_escpos(f"GSTIN: {gstin}\n")
    buf += ESC + GS + b"a\x00"  # Left align
    buf += (b"-" * line_width + b"\n")
    inv = str(order.get("invoice_number") or order.get("id") or "POS-BILL")
    buf += safe_encode_escpos(f"Invoice : {inv}\n")
    buf += safe_encode_escpos(f"Date    : {format_datetime_ist(order.get('created_at') or order.get('date'))}\n")
    buf += safe_encode_escpos(f"Payment : {str(order.get('payment_method') or 'CASH').upper()}\n")
    buf += (b"-" * line_width + b"\n")
    for it in (order.get("items") or []):
        nm = str(it.get("name") or it.get("product_name") or "Item")
        qty = float(it.get("quantity") or 1)
        qty_s = str(int(qty)) if abs(qty - round(qty)) < 1e-4 else f"{qty:.2f}"
        rate = float(it.get("unit_price") or it.get("price") or 0)
        lt = float(it.get("line_total") or it.get("total_price") or (rate * qty))
        buf += safe_encode_escpos(nm[:line_width] + "\n")
        buf += safe_encode_escpos(format_two_column(f"  {qty_s} x {rate:.2f}", f"Rs. {lt:.2f}", line_width))
    buf += (b"-" * line_width + b"\n")
    disc = float(order.get("discount_amount") or 0)
    if disc > 0.005:
        buf += safe_encode_escpos(format_two_column("Discount:", f"-Rs. {disc:.2f}", line_width))
    buf += ESC + b"E"
    buf += safe_encode_escpos(format_two_column("GRAND TOTAL:", f"Rs. {float(order.get('total_amount') or 0):.2f}", line_width))
    buf += ESC + b"F"
    payments = order.get("payments") or []
    if len(payments) > 1:
        buf += b"Split Payments:\n"
        for p in payments:
            buf += safe_encode_escpos(format_two_column(f"  {str(p.get('payment_method') or 'CASH').upper()}", f"Rs. {float(p.get('amount') or 0):.2f}", line_width))
    cash_tendered = float(order.get("cash_tendered") or 0.0)
    if cash_tendered > 0:
        chg = float(order.get("change_returned") if order.get("change_returned") is not None else max(0.0, cash_tendered - float(order.get('total_amount') or 0)))
        buf += safe_encode_escpos(format_two_column("Cash Received:", f"Rs. {cash_tendered:.2f}", line_width))
        if chg > 0.005:
            buf += safe_encode_escpos(format_two_column("Change Returned:", f"Rs. {chg:.2f}", line_width))
    pld = order.get("pay_later_details")
    if isinstance(pld, dict):
        buf += (b"-" * line_width + b"\n")
        buf += safe_encode_escpos(format_two_column("Previous Due:", f"Rs. {float(pld.get('previous_due') or 0):.2f}", line_width))
        buf += safe_encode_escpos(format_two_column("Total Due:", f"Rs. {float(pld.get('total_due') or 0):.2f}", line_width))
    buf += (b"=" * line_width + b"\n")
    buf += ESC + GS + b"a\x01"
    footer = str(store_settings.get("receipt_footer") or "Thank you for shopping with us!").strip()
    buf += safe_encode_escpos(footer + "\n\n")
    buf += ESC + b"d\x02"  # Star partial cut & feed
    return bytes(buf)


def build_receipt_bytes(order, store_settings=None, paper_width="58mm", protocol="auto", printer_name=""):
    """Unified thermal receipt builder supporting ESC/POS, StarPRNT, and Universal Raster Image mode."""
    proto = str(protocol or "auto").strip().lower()
    if proto not in ("escpos", "star", "raster"):
        proto = detect_receipt_protocol(printer_name)
    if proto == "raster":
        return build_raster_receipt(order, store_settings=store_settings, paper_width=paper_width), "raster"
    if proto == "star":
        return build_star_receipt(order, store_settings=store_settings, paper_width=paper_width), "star"
    return build_escpos_receipt(order, store_settings=store_settings, paper_width=paper_width), "escpos"


def _try_direct_usb_fallback(raw_bytes, preferred_device=None):
    import glob as _glob
    candidates = []
    if preferred_device and str(preferred_device).startswith("/dev/usb/"):
        candidates.append(preferred_device)
    candidates.extend(sorted(_glob.glob("/dev/usb/lp*")))
    seen = set()
    for dev in candidates:
        if dev in seen:
            continue
        seen.add(dev)
        if os.path.exists(dev) and os.access(dev, os.W_OK):
            with open(dev, "wb") as f:
                f.write(raw_bytes)
            return True, f"Printed via direct USB device ({dev})"
    return False, None


def send_raw_to_printer(raw_bytes, target_printer=None, printers=None, default_printer=None):
    """
    Sends raw ESC/POS bytes dynamically to the specified printer or system default printer.
    Completely decoupled from any single brand or model.
    """
    with _printer_lock:
        return _send_raw_to_printer_locked(raw_bytes, target_printer, printers, default_printer)


def _send_raw_windows(raw_bytes, printer_name):
    """Direct RAW ESC/POS dispatch on Windows using win32print spooler."""
    try:
        import win32print
    except ImportError:
        return False, "pywin32 is not installed. Rebuild Windows bridge with requirements-bridge.txt."

    hprinter = None
    try:
        target = printer_name or win32print.GetDefaultPrinter()
        hprinter = win32print.OpenPrinter(target)
        win32print.StartDocPrinter(hprinter, 1, ("FinovaPOS Receipt", None, "RAW"))
        try:
            win32print.StartPagePrinter(hprinter)
            win32print.WritePrinter(hprinter, raw_bytes)
            win32print.EndPagePrinter(hprinter)
        finally:
            win32print.EndDocPrinter(hprinter)
        return True, f"Dispatched RAW job to Windows printer: {target}"
    except Exception as exc:
        return False, f"Windows printer error: {exc}"
    finally:
        if hprinter:
            try:
                win32print.ClosePrinter(hprinter)
            except Exception:
                pass


def _parse_tcp_printer(target_printer):
    """Parse tcp://192.168.1.50:9100 or 192.168.1.50[:port] for Wi-Fi/Ethernet printers."""
    raw = str(target_printer or "").strip()
    if not raw:
        return None, None
    cleaned = raw[6:] if raw.lower().startswith("tcp://") else raw
    if not raw.lower().startswith("tcp://") and ":" not in cleaned:
        return None, None
    m = re.match(r'^(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{1,5}))?$', cleaned)
    if not m:
        return None, None
    host = m.group(1)
    port = int(m.group(2) or 9100)
    if any(int(oct_) > 255 for oct_ in host.split(".")) or not (1 <= port <= 65535):
        return None, None
    return host, port


def _send_raw_tcp(raw_bytes, host, port=9100, timeout=4.0):
    """Direct RAW socket dispatch to LAN / Wi-Fi thermal or barcode printers (default TCP:9100)."""
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(raw_bytes)
        return True, f"Dispatched RAW job to network printer {host}:{port}"
    except Exception as exc:
        return False, f"Network printer {host}:{port} error: {exc}"


def _send_raw_to_printer_locked(raw_bytes, target_printer=None, printers=None, default_printer=None):
    try:
        import transport as _tr
    except Exception:
        _tr = None

    clean_target = _tr.extract_printer_target(target_printer) if _tr else str(target_printer or "").strip()

    # 1. Driverless LAN / Wi-Fi Raw TCP:9100
    tcp_host, tcp_port = _parse_tcp_printer(clean_target)
    if tcp_host:
        return _send_raw_tcp(raw_bytes, tcp_host, tcp_port)

    # 2. Driverless Serial / Bluetooth SPP (COMx, /dev/ttyUSB*, /dev/rfcomm*)
    if _tr:
        ser_port, ser_baud = _tr.parse_serial_target(clean_target)
        if ser_port:
            return _tr.send_raw_serial(raw_bytes, ser_port, baudrate=ser_baud)

    # 3. Driverless Direct USB (Windows native USBPRINT OR Linux /dev/usb/lp*)
    if _tr:
        usb_t = _tr.parse_usb_target(clean_target)
        if usb_t:
            return _tr.send_raw_usb_direct(raw_bytes, usb_t)
    elif clean_target and clean_target.startswith("/dev/usb/"):
        ok_d, msg_d = _try_direct_usb_fallback(raw_bytes, preferred_device=clean_target)
        if ok_d:
            return True, msg_d
        return False, f"Direct USB device not writable or disconnected: {clean_target}"

    if printers is None:
        printers, default_printer = get_available_printers()

    # Resolve printer destination
    printer = clean_target if (clean_target and clean_target in printers) else (clean_target or default_printer)

    if os.name == "nt":
        ok_w, msg_w = _send_raw_windows(raw_bytes, printer)
        if ok_w:
            return True, msg_w
        # Helpful fallback: if Windows driver spooler failed & a direct USB printer is plugged in, help automatically!
        if _tr:
            usb_devs = _tr.enumerate_direct_usb_printers()
            if usb_devs and not clean_target:
                ok_u, msg_u = _tr.send_raw_usb_direct(raw_bytes, usb_devs[0]["target"])
                if ok_u:
                    return True, msg_u
            elif usb_devs:
                hint = usb_devs[0]["display"]
                return False, f"{msg_w}\nTip: A driverless USB printer was detected ({hint}). Select it in Settings → Printers & Scanner to print without a vendor driver."
        return False, msg_w

    # Direct USB path when default resolved to /dev/usb/lp*
    if printer and str(printer).startswith("/dev/usb/"):
        ok_d, msg_d = _try_direct_usb_fallback(raw_bytes, preferred_device=printer)
        if ok_d:
            return True, msg_d
        return False, f"Direct USB device not writable or disconnected: {printer}"

    # Safely auto-sync USB URI for ANY USB printer brand (Epson, TVS, Rugtek, Xprinter, TSC, ATPOS, etc.)
    if printer:
        auto_sync_usb_printer_uri(printer)

    # Clear any previous stuck / held print jobs in CUPS to prevent queue locking
    if printer:
        try:
            stat = subprocess.run(["lpstat", "-p", printer], capture_output=True, text=True, timeout=2)
            if stat.returncode == 0 and ("Unable to send data" in stat.stdout or "Waiting for printer" in stat.stdout):
                subprocess.run(["cancel", "-a", printer], capture_output=True, timeout=2)
                subprocess.run(["cupsenable", printer], capture_output=True, timeout=2)
                subprocess.run(["cupsaccept", printer], capture_output=True, timeout=2)
        except Exception:
            pass

    cmd = ["lp", "-o", "raw"]
    if printer:
        cmd = ["lp", "-d", printer, "-o", "raw"]

    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        stdout, stderr = proc.communicate(input=raw_bytes, timeout=10)
        if proc.returncode != 0:
            err_msg = stderr.decode(errors="ignore").strip()
            # Only fall back to /dev/usb/lp* when no specific different printer was requested
            if not clean_target:
                ok_fb, msg_fb = _try_direct_usb_fallback(raw_bytes)
                if ok_fb:
                    return True, msg_fb
            return False, f"Printing error ({proc.returncode}): {err_msg}"
        return True, stdout.decode(errors="ignore").strip() or f"Dispatched to {printer or 'default printer'}"
    except subprocess.TimeoutExpired:
        if proc is not None:
            proc.kill()
            proc.wait()
        try:
            ok_fb, msg_fb = _try_direct_usb_fallback(raw_bytes)
            if ok_fb:
                return True, msg_fb
        except Exception:
            pass
        return False, "CUPS print command timed out after 10s"
    except Exception as e:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
        try:
            ok_fb, msg_fb = _try_direct_usb_fallback(raw_bytes)
            if ok_fb:
                return True, msg_fb
        except Exception:
            pass
        return False, str(e)


def _sanitize_printer_target(val):
    s = str(val or "").strip()
    if not s or re.search(r'[\x00-\x1f\x7f;|&$`<>]', s):
        return ""
    if s.lower().startswith("tcp://") or re.match(r'^\d{1,3}(?:\.\d{1,3}){3}(?::\d{1,5})?$', s):
        return re.sub(r'[^a-zA-Z0-9.:/]', '', s)[:48]
    if s.startswith("/dev/usb/"):
        return re.sub(r'[^a-zA-Z0-9/_\-]', '', s)[:64]
    # Allow Windows UNC network printers (\\SERVER\Shared Printer) and standard Windows/CUPS names
    if s.startswith("\\\\"):
        return s[:128]
    return s.replace("\\", "")[:128]


class ThermalPrintHandler(BaseHTTPRequestHandler):
    # Prevent stalled/idle browser sockets from holding worker threads indefinitely
    timeout = 15

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def _set_cors(self):
        origin = self.headers.get("Origin")
        self.send_header("Access-Control-Allow-Origin", origin if origin else "*")
        if origin:
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Key, X-Api-Key")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _verify_auth(self):
        """Verify X-API-Key header matches configured token (fails closed if misconfigured empty)."""
        if not POS_API_TOKEN:
            return False
        token = (
            self.headers.get('X-Api-Key') or
            self.headers.get('X-API-Key') or
            self.headers.get('Authorization', '').replace('Bearer ', '').strip()
        )
        return token == POS_API_TOKEN

    def do_OPTIONS(self):
        self.send_response(204)
        self._set_cors()
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_GET(self):
        from urllib.parse import parse_qs, urlparse
        parsed = urlparse(self.path)
        req_path = parsed.path
        query = parse_qs(parsed.query)

        if req_path.startswith("/offline/"):
            if not self._verify_auth():
                self.send_response(401)
                self._set_cors()
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'success': False, 'error': 'Unauthorized: Invalid or missing X-API-Key'}).encode('utf-8'))
                return
            import offline_store
            try:
                if req_path == "/offline/status":
                    out = offline_store.get_status()
                elif req_path == "/offline/lookup":
                    q = (query.get("q") or [""])[0]
                    lim = (query.get("limit") or ["30"])[0]
                    out = {"items": offline_store.lookup_catalog(q, limit=lim)}
                elif req_path == "/offline/pending-bills":
                    out = {"bills": offline_store.list_pending_bills()}
                else:
                    self.send_response(404)
                    self._set_cors()
                    self.end_headers()
                    return
                self.send_response(200)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": True, **out}).encode("utf-8"))
            except Exception as e:
                self.send_response(400)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
            return

        if req_path not in ("/health", "/status", "/printers"):
            self.send_response(404)
            self._set_cors()
            self.end_headers()
            return

        printers, default_printer = get_available_printers()

        if req_path in ("/health", "/status"):
            self.send_response(200)
            self._set_cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            is_58_only = is_58mm_printer(default_printer)
            status_data = {
                "status": "online",
                "service": "FinovaPOS Thermal Print Bridge",
                "default_printer": default_printer,
                "available_printers": printers,
                "supported_widths": ["58mm"] if is_58_only else ["58mm", "80mm"],
                "is_58mm_only": is_58_only
            }
            self.wfile.write(json.dumps(status_data).encode("utf-8"))
        elif req_path == "/printers":
            import barcode_labels
            details = [
                {
                    "name": p,
                    "is_default": p == default_printer,
                    "is_58mm": is_58mm_printer(p),
                    "is_label_printer": barcode_labels.is_label_printer(p),
                    "suggested_protocol": barcode_labels.detect_label_protocol(p),
                }
                for p in printers
            ]
            self.send_response(200)
            self._set_cors()
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({
                "printers": printers,
                "default": default_printer,
                "printer_details": details,
            }).encode("utf-8"))

    def do_POST(self):
        req_path = self.path.split("?", 1)[0]
        if not self._verify_auth():
            self.send_response(401)
            self._set_cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': False, 'error': 'Unauthorized: Invalid or missing X-API-Key'}).encode('utf-8'))
            return

        try:
            raw_len = self.headers.get("Content-Length")
            content_length = int(raw_len) if raw_len is not None else 0
            max_body = 10 * 1024 * 1024 if req_path == "/offline/cache-catalog" else 2 * 1024 * 1024
            if content_length < 0 or content_length > max_body:
                raise ValueError("Content-Length out of range")
        except (TypeError, ValueError):
            self.send_response(400)
            self._set_cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': False, 'error': 'Invalid Content-Length header'}).encode('utf-8'))
            return

        post_data = self.rfile.read(content_length) if content_length > 0 else b""
        if len(post_data) < content_length:
            self.send_response(400)
            self._set_cors()
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'success': False, 'error': 'Incomplete request body'}).encode('utf-8'))
            return

        if req_path == "/test":
            try:
                payload = json.loads(post_data.decode("utf-8")) if post_data else {}
                target_printer = payload.get("printer_name") or None
                if target_printer:
                    target_printer = _sanitize_printer_target(target_printer)

                test_buf = bytearray()
                test_buf += ESC + b'@'
                test_buf += ESC + b'2'
                test_buf += ESC + b'a\x01' # Center
                test_buf += ESC + b'!\x10'
                test_buf += b"RETAIL STORE POS\n"
                test_buf += ESC + b'!\x00'
                test_buf += b"*** PRINTER TEST SLIP ***\n"
                test_buf += b"-" * 32 + b"\n"
                test_buf += ESC + b'a\x00' # Left
                test_buf += b"Printer: Thermal ESC/POS\n"
                test_buf += b"Status:  Online & Ready\n"
                test_buf += b"-" * 32 + b"\n"
                test_buf += ESC + b'a\x01' # Center
                test_buf += b"Ready for billing!\n\n"
                test_buf += ESC + b'd\x04'
                
                printers, default_printer = get_available_printers()
                ok, msg = send_raw_to_printer(bytes(test_buf), target_printer or default_printer, printers, default_printer)
                self.send_response(200 if ok else 500)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": ok,
                    "message": msg if ok else f"Test print failed: {msg}"
                }).encode("utf-8"))
            except Exception as e:
                self.send_response(500)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
            return

        if req_path == "/print":
            try:
                payload = json.loads(post_data.decode("utf-8"))
                order = payload.get("order") or {}
                store = payload.get("store") or {}
                paper_width = payload.get("paper_width") or "58mm"
                target_printer = payload.get("printer_name") or None

                # Sanitize printer_name (preserving Windows spaces & tcp://IP:9100 LAN targets)
                if target_printer:
                    target_printer = _sanitize_printer_target(target_printer)

                printers, default_printer = get_available_printers()
                active_printer = target_printer if (target_printer and target_printer in printers) else default_printer

                # Hardware Safety Guardrail:
                # If active printer is 58mm (e.g. ATPOS-58), FORCE paper_width to 58mm.
                # Sending 80mm ESC/POS (576 dots / 48 chars) to a 384-dot 58mm head causes
                # USB FIFO buffer overflow and locks up the printer microcontroller!
                if is_58mm_printer(active_printer) and paper_width != "58mm":
                    print(f"[ThermalPrint Guard] Auto-clamped paper_width from {paper_width} to 58mm for {active_printer}", flush=True)
                    paper_width = "58mm"

                raw_bytes = build_escpos_receipt(order, store, paper_width)
                ok, msg = send_raw_to_printer(raw_bytes, target_printer, printers, default_printer)

                self.send_response(200 if ok else 500)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": ok,
                    "message": msg if ok else f"Print failed: {msg}",
                    "bytes_sent": len(raw_bytes)
                }).encode("utf-8"))
            except Exception as e:
                import traceback
                print(f"[ThermalPrint Error] {e}\n{traceback.format_exc()}", file=sys.stderr, flush=True)
                self.send_response(400)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
            return

        if req_path.startswith("/offline/"):
            import offline_store
            try:
                payload = json.loads(post_data.decode("utf-8")) if post_data else {}
                if req_path == "/offline/cache-catalog":
                    out = offline_store.cache_catalog(payload)
                elif req_path == "/offline/queue-bill":
                    out = offline_store.queue_bill(payload)
                elif req_path == "/offline/sync-now":
                    out = offline_store.sync_pending_to_cloud(
                        cloud_api_url=payload.get("cloud_api_url") or os.environ.get("EXIDASH_API_URL", ""),
                        jwt_token=payload.get("jwt_token") or "",
                        terminal_code=payload.get("terminal_code") or os.environ.get("POS_TERMINAL_CODE", "POS1"),
                    )
                else:
                    self.send_response(404)
                    self._set_cors()
                    self.end_headers()
                    return
                code = 200 if out.get("success", True) else 502
                self.send_response(code)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": out.get("success", True), **out}).encode("utf-8"))
            except Exception as e:
                self.send_response(400)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
            return

        if req_path == "/open-drawer":
            try:
                payload = json.loads(post_data.decode("utf-8")) if post_data else {}
                target_printer = payload.get("printer_name") or None
                if target_printer:
                    target_printer = _sanitize_printer_target(target_printer)
                # Cash drawer kick pulse: Star BEL (0x07) for Star printers, ESC/POS Pin 2 + Pin 5 otherwise
                if detect_receipt_protocol(target_printer or "") == "star":
                    kick_bytes = b"\x07"
                else:
                    kick_bytes = ESC + b'\x70\x00\x19\xfa' + ESC + b'\x70\x01\x19\xfa'
                ok, msg = send_raw_to_printer(kick_bytes, target_printer)
                self.send_response(200 if ok else 500)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg}).encode("utf-8"))
            except Exception as e:
                self.send_response(400)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
            return

        if req_path in ("/print-label", "/print-barcode", "/test-label"):
            import barcode_labels
            try:
                payload = json.loads(post_data.decode("utf-8")) if post_data else {}
                target_printer = payload.get("printer_name") or None
                if target_printer:
                    target_printer = _sanitize_printer_target(target_printer)
                printers, default_printer = get_available_printers()
                active_printer = target_printer if (target_printer and target_printer in printers) else (default_printer or "")
                protocol = payload.get("protocol") or "auto"
                width_mm = payload.get("width_mm") or 50
                height_mm = payload.get("height_mm") or 25
                gap_mm = payload.get("gap_mm") if payload.get("gap_mm") is not None else 2
                columns = payload.get("columns") or 1
                paper_width = payload.get("paper_width") or ("58mm" if is_58mm_printer(active_printer) else "80mm")
                store_name = payload.get("store_name") or ""

                if req_path == "/test-label":
                    raw_bytes, resolved_proto = barcode_labels.build_test_label(
                        store_name=store_name or "FinovaPOS Store",
                        protocol=protocol,
                        printer_name=active_printer,
                        width_mm=width_mm,
                        height_mm=height_mm,
                        paper_width=paper_width,
                    )
                else:
                    labels = payload.get("labels") or []
                    raw_bytes, resolved_proto = barcode_labels.build_barcode_labels(
                        labels,
                        protocol=protocol,
                        printer_name=active_printer,
                        width_mm=width_mm,
                        height_mm=height_mm,
                        gap_mm=gap_mm,
                        columns=columns,
                        paper_width=paper_width,
                        store_name=store_name,
                    )

                if not raw_bytes:
                    self.send_response(400)
                    self._set_cors()
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"success": False, "error": "No valid barcode labels to print."}).encode("utf-8"))
                    return

                ok, msg = send_raw_to_printer(raw_bytes, target_printer or default_printer, printers, default_printer)
                self.send_response(200 if ok else 500)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({
                    "success": ok,
                    "protocol": resolved_proto,
                    "bytes_sent": len(raw_bytes),
                    "message": msg if ok else f"Label print failed: {msg}",
                }).encode("utf-8"))
            except Exception as e:
                self.send_response(400)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
            return

        if req_path == "/print-shift-report":
            try:
                payload = json.loads(post_data.decode("utf-8"))
                shift_data = payload.get("shift") or {}
                store = payload.get("store") or {}
                report_type = payload.get("report_type") or "Z-REPORT"
                paper_width = payload.get("paper_width") or "58mm"
                target_printer = payload.get("printer_name") or None
                if target_printer:
                    target_printer = _sanitize_printer_target(target_printer)
                printers, default_printer = get_available_printers()
                active_printer = target_printer if (target_printer and target_printer in printers) else default_printer
                if is_58mm_printer(active_printer) and paper_width != "58mm":
                    paper_width = "58mm"
                raw_bytes = build_escpos_shift_report(shift_data, store, report_type, paper_width)
                ok, msg = send_raw_to_printer(raw_bytes, target_printer, printers, default_printer)
                self.send_response(200 if ok else 500)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": ok, "message": msg, "bytes_sent": len(raw_bytes)}).encode("utf-8"))
            except Exception as e:
                self.send_response(400)
                self._set_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"success": False, "error": str(e)}).encode("utf-8"))
            return

        self.send_response(404)
        self._set_cors()
        self.end_headers()

    def log_message(self, format, *args):
        pass

import signal

def run():
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    server_address = ("0.0.0.0", PORT)
    httpd = ThreadingHTTPServer(server_address, ThermalPrintHandler)

    def handle_signal(sig, frame):
        print(f"\n[ThermalPrint] Received signal {sig}, shutting down cleanly...", flush=True)
        try:
            httpd.server_close()
        except Exception:
            pass
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    print(f"ExiDash Thermal Print Service listening on http://0.0.0.0:{PORT}...", flush=True)
    try:
        httpd.serve_forever()
    except Exception as e:
        print(f"[ThermalPrint] Server terminated: {e}", flush=True)
    finally:
        httpd.server_close()

if __name__ == "__main__":
    run()
