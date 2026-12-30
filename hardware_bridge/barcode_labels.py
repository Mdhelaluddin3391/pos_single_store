"""
ExiDash Modular Barcode Label Printing Engine (Windows & Linux)
Supports:
- TSPL2  (TSC, TVS LP-46, Xprinter XP-350/365/420, Argox, Godex, Gprinter, Rongta)
- ZPL II (Zebra ZD220/ZD230/GK420/ZT series)
- ESC/POS (58mm / 80mm thermal receipt printers fallback)

All coordinates assume standard 203 DPI (8 dots/mm).
"""

import re

ESC = b'\x1b'
GS = b'\x1d'
DOTS_PER_MM = 8


def _clean_text(val, max_len=40):
    if val is None:
        return ''
    s = str(val)
    s = (
        s.replace('₹', 'Rs.')
        .replace('–', '-')
        .replace('—', '-')
        .replace('"', "'")
        .replace('^', ' ')
        .replace('~', ' ')
        .replace('\r', ' ')
        .replace('\n', ' ')
    )
    s = ''.join(ch if 32 <= ord(ch) <= 126 else ' ' for ch in s).strip()
    return s[:max_len]


def _clean_barcode(code):
    raw = str(code or '').strip()
    clean = re.sub(r'[^A-Za-z0-9\-_.]', '', raw)
    return clean[:32]


def _is_ean13(code):
    return len(code) == 13 and code.isdigit()


def detect_label_protocol(printer_name):
    """Auto-detect thermal label language from OS printer name."""
    name = str(printer_name or '').lower()
    if any(k in name for k in ('zebra', 'zd220', 'zd230', 'zd420', 'gk420', 'gx420', 'gc420', 'zt2', 'zt4', 'zpl')):
        return 'zpl'
    if any(
        k in name
        for k in (
            'tsc', 'tvs', 'lp-46', 'lp46', 'xprinter', 'xp-350', 'xp-365', 'xp-420', 'xp-235',
            'xp-470', 'argox', 'godex', 'gprinter', 'gp-', 'bp-', 'barcod', 'label', 'tspl', 'rongta-rp4',
        )
    ):
        return 'tspl'
    return 'escpos'


def is_label_printer(printer_name):
    return detect_label_protocol(printer_name) in ('tspl', 'zpl')


def _expand_labels(labels):
    expanded = []
    for item in (labels or []):
        if not isinstance(item, dict):
            continue
        code = _clean_barcode(item.get('barcode') or item.get('sku'))
        if not code:
            continue
        try:
            qty = max(1, min(500, int(item.get('qty') or item.get('copies') or 1)))
        except (TypeError, ValueError):
            qty = 1
        expanded.append((item, code, qty))
    return expanded


def _fmt_price(val):
    try:
        num = float(val)
        if num <= 0:
            return ''
        return f'Rs.{num:.0f}' if abs(num - round(num)) < 0.001 else f'Rs.{num:.2f}'
    except (TypeError, ValueError):
        return ''


def build_tspl_labels(labels, width_mm=50, height_mm=25, gap_mm=2, columns=1, store_name=''):
    """Generate native TSPL2 commands for 1-up or 2-up thermal barcode sticker rolls (grocery, apparel tags, shelf & bin labels)."""
    w = max(25, min(120, int(width_mm or 50)))
    h = max(15, min(160, int(height_mm or 25)))
    gap = max(0, min(10, int(gap_mm if gap_mm is not None else 2)))
    cols = 2 if int(columns or 1) == 2 else 1

    # Flatten copies so 2-up pairs fill left & right cleanly
    flat = []
    for item, code, qty in _expand_labels(labels):
        for _ in range(qty):
            flat.append((item, code))
    if not flat:
        return b''

    total_w = (w * cols) + (gap if cols == 2 else 0)
    out = bytearray()
    col_w_dots = w * DOTS_PER_MM

    for idx in range(0, len(flat), cols):
        row = flat[idx:idx + cols]
        cmds = [
            f'SIZE {total_w} mm, {h} mm',
            f'GAP {gap} mm, 0 mm',
            'DIRECTION 1,0',
            'REFERENCE 0,0',
            'CLS',
        ]
        for ci, (item, code) in enumerate(row):
            x0 = ci * (col_w_dots + (gap * DOTS_PER_MM)) + 14
            shop = _clean_text(item.get('store_name') or store_name, 28)
            is_bin = str(item.get('label_type') or '').lower() == 'bin'
            subtitle = _clean_text(item.get('subtitle') or '', 34)
            h_dots = h * DOTS_PER_MM

            if is_bin:
                # High-visibility Warehouse / Store Bin & Rack Label
                y = 10
                if shop:
                    cmds.append(f'TEXT {x0},{y},"1",0,1,1,"{shop}  BIN LOCATION"')
                    y += 20
                bin_font = '4' if w >= 75 and h >= 45 else '3'
                cmds.append(f'TEXT {x0},{y},"{bin_font}",0,1,1,"{code}"')
                y += 38 if bin_font == '4' else 28
                if subtitle:
                    cmds.append(f'TEXT {x0},{y},"2",0,1,1,"{subtitle}"')
                    y += 26
                bc_h = max(44, min(140, h_dots - y - 34))
                narrow = 3 if w >= 75 else 2
                cmds.append(f'BARCODE {x0},{y},"128",{bc_h},1,0,{narrow},{narrow},"{code}"')
                continue

            name = _clean_text(item.get('name') or item.get('title') or 'Item', 32)
            variant = _clean_text(item.get('variant') or item.get('size') or '', 22)
            sku = _clean_text(item.get('sku') or '', 22)
            batch = _clean_text(item.get('batch') or '', 12)
            expiry = _clean_text(item.get('expiry') or '', 12)
            mrp = _fmt_price(item.get('mrp'))
            price = _fmt_price(item.get('price') or item.get('selling_price'))

            y = 10
            if shop:
                cmds.append(f'TEXT {x0},{y},"1",0,1,1,"{shop}"')
                y += 18
            name_font = '3' if h >= 55 else '2'
            cmds.append(f'TEXT {x0},{y},"{name_font}",0,1,1,"{name}"')
            y += 30 if name_font == '3' else 24

            if subtitle:
                cmds.append(f'TEXT {x0},{y},"2",0,1,1,"{subtitle}"')
                y += 22
            if sku and h >= 45 and sku != code:
                cmds.append(f'TEXT {x0},{y},"1",0,1,1,"SKU: {sku}"')
                y += 18
            meta_parts = [p for p in [variant, f'B:{batch}' if batch else '', f'Exp:{expiry}' if expiry else ''] if p]
            if meta_parts:
                cmds.append(f'TEXT {x0},{y},"1",0,1,1,"{_clean_text(" ".join(meta_parts), 30)}"')
                y += 18

            bc_height = max(40, min(140 if h >= 55 else 90, h_dots - y - 50))
            bc_type = 'EAN13' if _is_ean13(code) else '128'
            narrow = 3 if w >= 75 else 2
            cmds.append(f'BARCODE {x0},{y},"{bc_type}",{bc_height},1,0,{narrow},{narrow},"{code}"')
            y += bc_height + 24

            price_line = ''
            if mrp and price and mrp != price:
                price_line = f'MRP {mrp}  {price}'
            elif price:
                price_line = f'Price: {price}'
            elif mrp:
                price_line = f'MRP: {mrp}'
            if price_line:
                p_font = '3' if h >= 55 else '2'
                cmds.append(f'TEXT {x0},{min(y, h_dots - (30 if p_font == "3" else 22))},"{p_font}",0,1,1,"{price_line}"')

        cmds.append('PRINT 1,1')
        out += ('\r\n'.join(cmds) + '\r\n').encode('ascii', errors='replace')
    return bytes(out)


def build_zpl_labels(labels, width_mm=50, height_mm=25, store_name=''):
    """Generate native ZPL II commands for Zebra thermal label printers (203 DPI)."""
    w_dots = max(200, min(960, int(width_mm or 50) * DOTS_PER_MM))
    h_dots = max(120, min(1280, int(height_mm or 25) * DOTS_PER_MM))
    out = bytearray()

    for item, code, qty in _expand_labels(labels):
        shop = _clean_text(item.get('store_name') or store_name, 28)
        is_bin = str(item.get('label_type') or '').lower() == 'bin'
        subtitle = _clean_text(item.get('subtitle') or '', 34)

        if is_bin:
            bc_h = max(44, min(130, h_dots - 115))
            title_h = 44 if w_dots >= 600 and h_dots >= 360 else 32
            zpl = ['^XA', f'^PW{w_dots}', f'^LL{h_dots}', '^LH16,12']
            y = 4
            if shop:
                zpl.append(f'^FO0,{y}^A0N,18,18^FD{shop}  BIN LOCATION^FS')
                y += 22
            zpl.append(f'^FO0,{y}^A0N,{title_h},{title_h}^FD{code}^FS')
            y += title_h + 8
            if subtitle:
                zpl.append(f'^FO0,{y}^A0N,22,22^FD{subtitle}^FS')
                y += 28
            zpl.append(f'^FO0,{y}^BY{3 if w_dots >= 600 else 2},2,{bc_h}^BC,{bc_h},Y,N,N^FD{code}^FS')
            zpl.append(f'^PQ{qty},0,1,Y')
            zpl.append('^XZ')
            out += ('\r\n'.join(zpl) + '\r\n').encode('ascii', errors='replace')
            continue

        name = _clean_text(item.get('name') or item.get('title') or 'Item', 32)
        mrp = _fmt_price(item.get('mrp'))
        price = _fmt_price(item.get('price') or item.get('selling_price'))
        expiry = _clean_text(item.get('expiry') or '', 12)
        bc_h = max(36, min(130 if h_dots >= 440 else 80, h_dots - 110))
        bc_cmd = f'^BE,{bc_h},Y,N^FD{code}^FS' if _is_ean13(code) else f'^BC,{bc_h},Y,N,N^FD{code}^FS'

        price_line = ''
        if mrp and price and mrp != price:
            price_line = f'MRP {mrp}   {price}'
        elif price:
            price_line = f'Price: {price}'
        elif mrp:
            price_line = f'MRP: {mrp}'
        if expiry:
            price_line = f'{price_line}  Exp:{expiry}'.strip()

        zpl = [
            '^XA',
            f'^PW{w_dots}',
            f'^LL{h_dots}',
            '^LH12,10',
        ]
        y = 4
        if shop:
            zpl.append(f'^FO0,{y}^A0N,16,16^FD{shop}^FS')
            y += 20
        zpl.append(f'^FO0,{y}^A0N,{28 if h_dots >= 440 else 20},{28 if h_dots >= 440 else 20}^FD{name}^FS')
        y += 32 if h_dots >= 440 else 26
        if subtitle:
            zpl.append(f'^FO0,{y}^A0N,20,20^FD{subtitle}^FS')
            y += 24
        zpl.append(f'^FO0,{y}^BY{3 if w_dots >= 600 else 2},2,{bc_h}{bc_cmd}')
        if price_line:
            zpl.append(f'^FO0,{max(y + bc_h + 26, h_dots - 30)}^A0N,{26 if h_dots >= 440 else 20},{26 if h_dots >= 440 else 20}^FD{price_line}^FS')
        zpl.append(f'^PQ{qty},0,1,Y')
        zpl.append('^XZ')
        out += ('\r\n'.join(zpl) + '\r\n').encode('ascii', errors='replace')
    return bytes(out)


def build_escpos_labels(labels, paper_width='58mm', store_name=''):
    """Generate ESC/POS barcode stickers for regular 58mm/80mm thermal receipt printers."""
    line_w = 32 if paper_width != '80mm' else 48
    out = bytearray()

    for item, code, qty in _expand_labels(labels):
        shop = _clean_text(item.get('store_name') or store_name, line_w)
        is_bin = str(item.get('label_type') or '').lower() == 'bin'
        subtitle = _clean_text(item.get('subtitle') or '', line_w)
        name = _clean_text(item.get('name') or item.get('title') or 'Item', line_w)
        mrp = _fmt_price(item.get('mrp'))
        price = _fmt_price(item.get('price') or item.get('selling_price'))
        expiry = _clean_text(item.get('expiry') or '', 12)

        for _ in range(qty):
            out += ESC + b'@'
            out += ESC + b'a\x01'  # Center
            if shop:
                out += (shop + '\n').encode('ascii', errors='replace')
            if is_bin:
                out += ESC + b'E\x01' + GS + b'!\x11'
                out += (code + '\n').encode('ascii', errors='replace')
                out += GS + b'!\x00' + ESC + b'E\x00'
                if subtitle:
                    out += (subtitle + '\n').encode('ascii', errors='replace')
                out += GS + b'h\x50' + GS + b'w\x02' + GS + b'H\x02'
                data = (b'{B' + code.encode('ascii', errors='replace'))[:30]
                out += GS + b'k\x49' + bytes([len(data)]) + data
                out += b'\n' + (('-' * min(line_w, 28)) + '\n').encode('ascii') + ESC + b'd\x03'
                continue

            out += ESC + b'E\x01'  # Bold
            out += (name + '\n').encode('ascii', errors='replace')
            out += ESC + b'E\x00'
            if subtitle:
                out += (subtitle + '\n').encode('ascii', errors='replace')
            # Set barcode height=60, width=2, HRI text below
            out += GS + b'h\x3c'
            out += GS + b'w\x02'
            out += GS + b'H\x02'
            if _is_ean13(code):
                data = code[:12].encode('ascii')
                out += GS + b'k\x43' + bytes([len(data)]) + data
            else:
                data = (b'{B' + code.encode('ascii', errors='replace'))[:30]
                out += GS + b'k\x49' + bytes([len(data)]) + data
            out += b'\n'
            parts = []
            if mrp and price and mrp != price:
                parts.append(f'MRP {mrp}  {price}')
            elif price:
                parts.append(f'Price: {price}')
            elif mrp:
                parts.append(f'MRP: {mrp}')
            if expiry:
                parts.append(f'Exp:{expiry}')
            if parts:
                out += (' '.join(parts) + '\n').encode('ascii', errors='replace')
            out += (('-' * min(line_w, 28)) + '\n').encode('ascii')
            out += ESC + b'd\x03'
    return bytes(out)


def build_barcode_labels(labels, protocol='auto', printer_name='', width_mm=50, height_mm=25, gap_mm=2, columns=1, paper_width='58mm', store_name=''):
    """Unified entry point returning (raw_bytes, resolved_protocol)."""
    proto = str(protocol or 'auto').strip().lower()
    if proto not in ('tspl', 'zpl', 'escpos'):
        proto = detect_label_protocol(printer_name)
    if proto == 'zpl':
        return build_zpl_labels(labels, width_mm=width_mm, height_mm=height_mm, store_name=store_name), 'zpl'
    if proto == 'tspl':
        return build_tspl_labels(labels, width_mm=width_mm, height_mm=height_mm, gap_mm=gap_mm, columns=columns, store_name=store_name), 'tspl'
    return build_escpos_labels(labels, paper_width=paper_width, store_name=store_name), 'escpos'


def build_test_label(store_name='ExiDash Store', protocol='auto', printer_name='', width_mm=50, height_mm=25, paper_width='58mm'):
    sample = [{
        'name': 'Test Barcode Sticker',
        'barcode': '8901234567890',
        'mrp': 199,
        'selling_price': 149,
        'qty': 1,
        'store_name': store_name or 'ExiDash Store',
    }]
    return build_barcode_labels(
        sample,
        protocol=protocol,
        printer_name=printer_name,
        width_mm=width_mm,
        height_mm=height_mm,
        paper_width=paper_width,
        store_name=store_name,
    )
