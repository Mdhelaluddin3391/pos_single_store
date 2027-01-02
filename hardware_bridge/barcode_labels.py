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
    """Auto-detect thermal label language from OS/USB printer name."""
    name = str(printer_name or '').lower()
    if any(k in name for k in ('lp2844', 'tlp2844', 'eltron', 'epl2', 'epl')):
        return 'epl2'
    if any(k in name for k in ('cpcl', 'zebra zq', 'zq2', 'zq3', 'zq5', 'urovo', 'hprt hm', 'hm-a300')):
        return 'cpcl'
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
    return detect_label_protocol(printer_name) in ('tspl', 'zpl', 'epl2', 'cpcl')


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


def _dots_per_mm(dpi=203):
    return 11.811 if int(dpi or 203) >= 280 else 8.0


def build_tspl_labels(
    labels,
    width_mm=50,
    height_mm=25,
    gap_mm=2,
    columns=1,
    store_name='',
    dpi=203,
    offset_x_mm=0,
    offset_y_mm=0,
    darkness=None,
    speed=None,
    media_sensor='gap',
):
    """Generate native TSPL2 commands for 1-up or 2-up thermal barcode sticker rolls (10x8mm jewellery micro-tags up to 120x160mm shipping)."""
    dpm = _dots_per_mm(dpi)
    w = max(10, min(120, int(width_mm or 50)))
    h = max(8, min(160, int(height_mm or 25)))
    gap = max(0, min(10, int(gap_mm if gap_mm is not None else 2)))
    cols = 2 if int(columns or 1) == 2 else 1
    ox = int(round(float(offset_x_mm or 0) * dpm))
    oy = int(round(float(offset_y_mm or 0) * dpm))
    sensor = str(media_sensor or 'gap').strip().lower()

    # Flatten copies so 2-up pairs fill left & right cleanly
    flat = []
    for item, code, qty in _expand_labels(labels):
        for _ in range(qty):
            flat.append((item, code))
    if not flat:
        return b''

    total_w = (w * cols) + (gap if cols == 2 else 0)
    out = bytearray()
    col_w_dots = int(round(w * dpm))
    h_dots = int(round(h * dpm))

    for idx in range(0, len(flat), cols):
        row = flat[idx:idx + cols]
        cmds = [f'SIZE {total_w} mm, {h} mm']
        if sensor == 'blackmark':
            cmds.append(f'BLINE {max(1, gap)} mm, 0 mm')
        elif sensor == 'continuous':
            cmds.append('GAP 0 mm, 0 mm')
        else:
            cmds.append(f'GAP {gap} mm, 0 mm')
        if darkness is not None:
            cmds.append(f'DENSITY {max(1, min(15, int(darkness)))}')
        if speed is not None:
            cmds.append(f'SPEED {max(1, min(8, int(speed)))}')
        cmds.extend([
            'DIRECTION 1,0',
            f'REFERENCE {ox},{oy}',
            'CLS',
        ])
        for ci, (item, code) in enumerate(row):
            x0 = int(round(ci * (col_w_dots + (gap * dpm)))) + max(6, int(round(1.5 * dpm)))
            shop = _clean_text(item.get('store_name') or store_name, 28)
            ltype = str(item.get('label_type') or '').lower()
            is_bin = ltype == 'bin'
            subtitle = _clean_text(item.get('subtitle') or '', 34)
            cost_cipher = _clean_text(item.get('cost_cipher') or '', 12)

            # Specialized Jewellery / Optical Dumbbell Rat-Tail Tag (e.g. 72x10mm, 80x12mm)
            # Left flap: Store/Purity/Weight/Price | Middle: blank tail | Right flap: Micro-Barcode + SKU
            if ltype == 'jewellery' or (w >= 50 and h <= 14):
                flap_w = int(col_w_dots * 0.36)
                right_x = x0 + int(col_w_dots * 0.60)
                name_j = _clean_text(item.get('name') or 'Item', 16)
                meta_j = _clean_text(item.get('subtitle') or item.get('purity') or item.get('weight_meta') or '', 18)
                price_j = _fmt_price(item.get('price') or item.get('mrp'))
                if cost_cipher:
                    price_j = f'{price_j} {cost_cipher}'.strip()
                cmds.append(f'TEXT {x0},4,"1",0,1,1,"{name_j}"')
                if meta_j:
                    cmds.append(f'TEXT {x0},22,"1",0,1,1,"{meta_j}"')
                if price_j:
                    cmds.append(f'TEXT {x0},{max(38, h_dots - 22)},"1",0,1,1,"{price_j}"')
                bc_h = max(24, min(48, h_dots - 22))
                cmds.append(f'BARCODE {right_x},4,"128",{bc_h},1,0,1,1,"{code}"')
                continue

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

            # Pharmacy Micro-Strip (<= 18mm tall, e.g. 35x15mm)
            if ltype == 'pharmacy' or h <= 18:
                name_p = _clean_text(item.get('name') or 'Medicine', 22)
                batch = _clean_text(item.get('batch') or '', 10)
                expiry = _clean_text(item.get('expiry') or '', 10)
                mrp_p = _fmt_price(item.get('mrp') or item.get('price'))
                cmds.append(f'TEXT {x0},4,"1",0,1,1,"{name_p}"')
                meta_p = ' '.join(p for p in (f'B:{batch}' if batch else '', f'E:{expiry}' if expiry else '', mrp_p) if p)
                if meta_p:
                    cmds.append(f'TEXT {x0},22,"1",0,1,1,"{_clean_text(meta_p, 26)}"')
                bc_h = max(28, min(52, h_dots - 56))
                cmds.append(f'BARCODE {x0},40,"128",{bc_h},1,0,1,1,"{code}"')
                continue

            # Shelf-Edge Price Talker (wide strip >= 90mm, e.g. 100x30mm)
            if ltype == 'shelf':
                name_s = _clean_text(item.get('name') or 'Item', 36)
                price_s = _fmt_price(item.get('price') or item.get('mrp'))
                mrp_s = _fmt_price(item.get('mrp'))
                cmds.append(f'TEXT {x0},10,"3",0,1,1,"{name_s}"')
                if mrp_s and price_s and mrp_s != price_s:
                    cmds.append(f'TEXT {x0},46,"2",0,1,1,"MRP {mrp_s}"')
                if price_s:
                    cmds.append(f'TEXT {x0},74,"4",0,1,1,"{price_s}"')
                bc_x = x0 + int(col_w_dots * 0.48)
                cmds.append(f'BARCODE {bc_x},50,"{"EAN13" if _is_ean13(code) else "128"}",{max(50, h_dots - 86)},1,0,2,2,"{code}"')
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
            meta_parts = [p for p in [variant, f'B:{batch}' if batch else '', f'Exp:{expiry}' if expiry else '', cost_cipher] if p]
            if meta_parts:
                cmds.append(f'TEXT {x0},{y},"1",0,1,1,"{_clean_text(" ".join(meta_parts), 30)}"')
                y += 18

            bc_height = max(32, min(140 if h >= 55 else 90, h_dots - y - 50))
            bc_type = 'EAN13' if _is_ean13(code) else '128'
            narrow = 3 if w >= 75 else (1 if w <= 38 else 2)
            cmds.append(f'BARCODE {x0},{y},"{bc_type}",{bc_height},1,0,{narrow},{narrow},"{code}"')
            y += bc_height + 24

            # Electronics Dual-IMEI second barcode when imei2 is provided
            imei2 = _clean_barcode(item.get('imei2') or '')
            if imei2 and h >= 30:
                cmds.append(f'BARCODE {x0},{min(y, h_dots - 56)},"128",28,1,0,1,1,"{imei2}"')
                y += 42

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


def build_zpl_labels(
    labels,
    width_mm=50,
    height_mm=25,
    gap_mm=2,
    columns=1,
    store_name='',
    dpi=203,
    offset_x_mm=0,
    offset_y_mm=0,
    darkness=None,
    speed=None,
):
    """Generate native ZPL II commands for Zebra thermal label printers (203/300 DPI, 1-up or 2-up, micro jewellery tags)."""
    dpm = _dots_per_mm(dpi)
    w_mm = max(10, min(120, int(width_mm or 50)))
    h_mm = max(8, min(160, int(height_mm or 25)))
    cols = 2 if int(columns or 1) == 2 else 1
    gap_dots = int(round(max(0, min(10, int(gap_mm or 2))) * dpm))
    col_w = int(round(w_mm * dpm))
    total_w = col_w * cols + (gap_dots if cols == 2 else 0)
    h_dots = int(round(h_mm * dpm))
    lh_x = max(0, int(round(12 + float(offset_x_mm or 0) * dpm)))
    lh_y = max(0, int(round(8 + float(offset_y_mm or 0) * dpm)))

    flat = []
    for item, code, qty in _expand_labels(labels):
        for _ in range(qty):
            flat.append((item, code))
    if not flat:
        return b''

    out = bytearray()
    for idx in range(0, len(flat), cols):
        row = flat[idx:idx + cols]
        zpl = ['^XA', f'^PW{total_w}', f'^LL{h_dots}', f'^LH{lh_x},{lh_y}']
        if darkness is not None:
            zpl.append(f'~SD{max(1, min(30, int(darkness) * 2)):02d}')
        if speed is not None:
            zpl.append(f'^PR{max(2, min(8, int(speed)))}')

        for ci, (item, code) in enumerate(row):
            x0 = ci * (col_w + gap_dots)
            shop = _clean_text(item.get('store_name') or store_name, 28)
            ltype = str(item.get('label_type') or '').lower()
            is_bin = ltype == 'bin'
            subtitle = _clean_text(item.get('subtitle') or '', 34)
            cost_cipher = _clean_text(item.get('cost_cipher') or '', 12)

            if ltype == 'jewellery' or (w_mm >= 50 and h_mm <= 14):
                rx = x0 + int(col_w * 0.60)
                name_j = _clean_text(item.get('name') or 'Item', 16)
                meta_j = _clean_text(item.get('subtitle') or item.get('purity') or '', 18)
                price_j = f"{_fmt_price(item.get('price') or item.get('mrp'))} {cost_cipher}".strip()
                zpl.append(f'^FO{x0},4^A0N,16,16^FD{name_j}^FS')
                if meta_j:
                    zpl.append(f'^FO{x0},22^A0N,14,14^FD{meta_j}^FS')
                if price_j:
                    zpl.append(f'^FO{x0},{max(38, h_dots - 22)}^A0N,16,16^FD{price_j}^FS')
                bc_h = max(24, min(46, h_dots - 22))
                zpl.append(f'^FO{rx},4^BY1,2,{bc_h}^BCN,{bc_h},Y,N,N^FD{code}^FS')
                continue

            if is_bin:
                bc_h = max(44, min(130, h_dots - 115))
                title_h = 44 if col_w >= 600 and h_dots >= 360 else 32
                y = 4
                if shop:
                    zpl.append(f'^FO{x0},{y}^A0N,18,18^FD{shop}  BIN LOCATION^FS')
                    y += 22
                zpl.append(f'^FO{x0},{y}^A0N,{title_h},{title_h}^FD{code}^FS')
                y += title_h + 8
                if subtitle:
                    zpl.append(f'^FO{x0},{y}^A0N,22,22^FD{subtitle}^FS')
                    y += 28
                zpl.append(f'^FO{x0},{y}^BY{3 if col_w >= 600 else 2},2,{bc_h}^BC,{bc_h},Y,N,N^FD{code}^FS')
                continue

            name = _clean_text(item.get('name') or item.get('title') or 'Item', 32)
            mrp = _fmt_price(item.get('mrp'))
            price = _fmt_price(item.get('price') or item.get('selling_price'))
            batch = _clean_text(item.get('batch') or '', 12)
            expiry = _clean_text(item.get('expiry') or '', 12)
            bc_h = max(28, min(130 if h_dots >= 440 else 80, h_dots - 96))
            bc_cmd = f'^BE,{bc_h},Y,N^FD{code}^FS' if _is_ean13(code) else f'^BC,{bc_h},Y,N,N^FD{code}^FS'

            price_line = ''
            if mrp and price and mrp != price:
                price_line = f'MRP {mrp}  {price}'
            elif price:
                price_line = f'Price: {price}'
            elif mrp:
                price_line = f'MRP: {mrp}'
            extra = ' '.join(p for p in (f'B:{batch}' if batch else '', f'Exp:{expiry}' if expiry else '', cost_cipher) if p)
            if extra:
                price_line = f'{price_line}  {extra}'.strip()

            y = 4
            if shop and h_mm > 18:
                zpl.append(f'^FO{x0},{y}^A0N,16,16^FD{shop}^FS')
                y += 20
            zpl.append(f'^FO{x0},{y}^A0N,{28 if h_dots >= 440 else 20},{28 if h_dots >= 440 else 20}^FD{name}^FS')
            y += 32 if h_dots >= 440 else 24
            if subtitle and h_mm > 18:
                zpl.append(f'^FO{x0},{y}^A0N,18,18^FD{subtitle}^FS')
                y += 22
            eff_bc_h = max(28, min(bc_h, h_dots - y - (48 if price_line else 20)))
            mod_w = 3 if col_w >= 600 else (1 if w_mm <= 38 else 2)
            zpl.append(f'^FO{x0},{y}^BY{mod_w},2,{eff_bc_h}{bc_cmd}')
            if price_line:
                zpl.append(f'^FO{x0},{min(h_dots - 24, y + eff_bc_h + 22)}^A0N,{24 if h_dots >= 440 else 18},{24 if h_dots >= 440 else 18}^FD{price_line}^FS')

        zpl.append('^PQ1,0,1,Y')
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
            # Dynamically choose module width=1 for long Code128 so 58mm/80mm never silently drops barcode
            max_w2_chars = 12 if paper_width != '80mm' else 20
            mod_w = b'\x01' if (not _is_ean13(code) and len(code) > max_w2_chars) else b'\x02'
            out += GS + b'h\x3c'
            out += GS + b'w' + mod_w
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


def build_epl2_labels(labels, width_mm=50, height_mm=25, gap_mm=2, store_name=''):
    """Generate native EPL2 commands for Zebra LP2844 / TLP2844 / Eltron legacy label printers (203 DPI)."""
    w_dots = max(200, int(round(max(25, min(120, int(width_mm or 50))) * DOTS_PER_MM)))
    h_dots = max(120, int(round(max(15, min(160, int(height_mm or 25))) * DOTS_PER_MM)))
    g_dots = max(8, int(round(max(1, min(10, int(gap_mm or 2))) * DOTS_PER_MM)))
    expanded = _expand_labels(labels)
    out = bytearray()
    shop = _clean_text(store_name, 24)
    for item, code, qty in expanded:
        name = _clean_text(item.get('name') or 'Item', 24)
        mrp = _fmt_price(item.get('mrp'))
        price = _fmt_price(item.get('price'))
        price_line = f"MRP {mrp}  Sale {price}" if (mrp and price and mrp != price) else (f"MRP {price or mrp}" if (price or mrp) else "")
        bc_type = 'E30' if _is_ean13(code) else '1'
        bc_h = max(44, min(84, h_dots - 108))
        epl = [
            '',
            'N',
            f'q{w_dots}',
            f'Q{h_dots},{g_dots}',
            'D10',
        ]
        y = 10
        if shop:
            epl.append(f'A16,{y},0,2,1,1,N,"{shop}"')
            y += 22
        epl.append(f'A16,{y},0,3,1,1,N,"{name}"')
        y += 26
        epl.append(f'B16,{y},0,{bc_type},2,4,{bc_h},B,"{code}"')
        y += bc_h + 26
        if price_line:
            epl.append(f'A16,{min(h_dots - 24, y)},0,3,1,1,N,"{price_line}"')
        epl.append(f'P{qty}')
        out += ('\n'.join(epl) + '\n').encode('ascii', errors='replace')
    return bytes(out)


def build_cpcl_labels(labels, width_mm=50, height_mm=25, store_name=''):
    """Generate native CPCL commands for portable Bluetooth label printers (HPRT, Zebra ZQ, Urovo)."""
    w_dots = max(200, int(round(max(25, min(120, int(width_mm or 50))) * DOTS_PER_MM)))
    h_dots = max(120, int(round(max(15, min(160, int(height_mm or 25))) * DOTS_PER_MM)))
    expanded = _expand_labels(labels)
    out = bytearray()
    shop = _clean_text(store_name, 24)
    for item, code, qty in expanded:
        name = _clean_text(item.get('name') or 'Item', 24)
        mrp = _fmt_price(item.get('mrp'))
        price = _fmt_price(item.get('price'))
        price_line = f"MRP {mrp}  {price}" if (mrp and price and mrp != price) else (f"MRP {price or mrp}" if (price or mrp) else "")
        bc_type = 'EAN13' if _is_ean13(code) else '128'
        bc_h = max(44, min(80, h_dots - 108))
        cpcl = [
            f'! 0 200 200 {h_dots} {qty}',
            f'PAGE-WIDTH {w_dots}',
        ]
        y = 10
        if shop:
            cpcl.append(f'TEXT 7 0 16 {y} {shop}')
            y += 22
        cpcl.append(f'TEXT 4 0 16 {y} {name}')
        y += 28
        cpcl.append('BARCODE-TEXT 7 0 4')
        cpcl.append(f'BARCODE {bc_type} 2 1 {bc_h} 16 {y} {code}')
        cpcl.append('BARCODE-TEXT OFF')
        y += bc_h + 26
        if price_line:
            cpcl.append(f'TEXT 4 0 16 {min(h_dots - 26, y)} {price_line}')
        cpcl.extend(['GAP-SENSE', 'FORM', 'PRINT'])
        out += ('\r\n'.join(cpcl) + '\r\n').encode('ascii', errors='replace')
    return bytes(out)


def build_barcode_labels(
    labels,
    protocol='auto',
    printer_name='',
    width_mm=50,
    height_mm=25,
    gap_mm=2,
    columns=1,
    paper_width='58mm',
    store_name='',
    dpi=203,
    offset_x_mm=0,
    offset_y_mm=0,
    darkness=None,
    speed=None,
    media_sensor='gap',
):
    """Unified entry point returning (raw_bytes, resolved_protocol)."""
    proto = str(protocol or 'auto').strip().lower()
    if proto not in ('tspl', 'zpl', 'epl2', 'cpcl', 'escpos'):
        proto = detect_label_protocol(printer_name)
    if proto == 'zpl':
        return build_zpl_labels(
            labels, width_mm=width_mm, height_mm=height_mm, gap_mm=gap_mm, columns=columns,
            store_name=store_name, dpi=dpi, offset_x_mm=offset_x_mm, offset_y_mm=offset_y_mm,
            darkness=darkness, speed=speed,
        ), 'zpl'
    if proto == 'epl2':
        return build_epl2_labels(labels, width_mm=width_mm, height_mm=height_mm, gap_mm=gap_mm, store_name=store_name), 'epl2'
    if proto == 'cpcl':
        return build_cpcl_labels(labels, width_mm=width_mm, height_mm=height_mm, store_name=store_name), 'cpcl'
    if proto == 'tspl':
        return build_tspl_labels(
            labels, width_mm=width_mm, height_mm=height_mm, gap_mm=gap_mm, columns=columns,
            store_name=store_name, dpi=dpi, offset_x_mm=offset_x_mm, offset_y_mm=offset_y_mm,
            darkness=darkness, speed=speed, media_sensor=media_sensor,
        ), 'tspl'
    return build_escpos_labels(labels, paper_width=paper_width, store_name=store_name), 'escpos'


def build_apparel_hangtag_tspl(tag, width_mm=50, height_mm=75, gap_mm=3):
    """Native TSPL2 clothing/garment hang-tag (size grid, style, color, barcode, QR, MRP)."""
    dots_w = int(round(width_mm * 8))
    dots_h = int(round(height_mm * 8))
    code = _clean_barcode(tag.get('barcode') or '8901234567890')
    store = _clean_text(tag.get('store_name') or 'STORE', 24)
    name = _clean_text(tag.get('name') or 'Garment Item', 24)
    style = _clean_text(tag.get('style_code') or '', 22)
    color = _clean_text(tag.get('color') or '', 18)
    size = str(tag.get('size') or 'M').strip().upper()
    fabric = _clean_text(tag.get('fabric') or '', 26)
    wash = _clean_text(tag.get('wash_care') or '', 28)
    net_qty = _clean_text(tag.get('net_qty') or '1 N', 16)
    mrp = _clean_text(str(tag.get('mrp') or ''), 12)
    copies = max(1, min(500, int(tag.get('copies') or 1)))
    layout = str(tag.get('layout') or 'hangtag')

    cmds = [
        f'SIZE {width_mm} mm,{height_mm} mm',
        f'GAP {gap_mm} mm,0 mm',
        'DIRECTION 1',
        'REFERENCE 0,0',
        'CLS',
    ]
    y = 32
    cmds.append(f'TEXT 24,{y},"3",0,1,1,"{store}"')
    y += 32

    if layout != 'washcare' and tag.get('show_size_grid', True):
        sizes = ['S', 'M', 'L', 'XL']
        if size not in sizes:
            sizes = ['S', 'M', 'L', size[:4]]
        box_w = max(58, (dots_w - 48) // len(sizes))
        cmds.append(f'BOX 24,{y},{24 + box_w * len(sizes)},{y + 38},2')
        for i, sz in enumerate(sizes):
            bx = 24 + i * box_w
            if i > 0:
                cmds.append(f'BAR {bx},{y},2,38')
            cmds.append(f'TEXT {bx + 18},{y + 10},"2",0,1,1,"{sz}"')
            if sz == size:
                cmds.append(f'REVERSE {bx + 2},{y + 2},{box_w - 4},34')
        y += 50

    if tag.get('show_style_color', True):
        if style:
            cmds.append(f'TEXT 24,{y},"2",0,1,1,"Style: {style}"')
            y += 24
        if color:
            cmds.append(f'TEXT 24,{y},"2",0,1,1,"Color: {color}  Sz:{size}"')
            y += 24

    cmds.append(f'TEXT 24,{y},"2",0,1,1,"{name}"')
    y += 26

    if tag.get('show_net_qty', True) and net_qty:
        cmds.append(f'TEXT 24,{y},"1",0,1,1,"Net Qty: {net_qty}"')
        y += 20

    if layout == 'washcare' or tag.get('show_wash_care', False):
        if fabric:
            cmds.append(f'TEXT 24,{y},"1",0,1,1,"Fabric: {fabric}"')
            y += 18
        if wash:
            cmds.append(f'TEXT 24,{y},"1",0,1,1,"{wash}"')
            y += 22

    # Barcode + optional QR side-by-side
    bc_type = 'EAN13' if _is_ean13(code) else '128'
    if tag.get('show_qr', True) and width_mm >= 45:
        cmds.append(f'QRCODE {dots_w - 118},{y},M,3,A,0,"{code}"')
        cmds.append(f'BARCODE 24,{y + 8},"{bc_type}",64,1,0,2,2,"{code}"')
        y += 102
    else:
        cmds.append(f'BARCODE 24,{y},"{bc_type}",68,1,0,2,2,"{code}"')
        y += 98

    if mrp and layout != 'washcare':
        cmds.append(f'BAR 24,{y},{dots_w - 48},2')
        y += 12
        cmds.append(f'TEXT 24,{y},"3",0,1,1,"MRP Rs.{mrp}"')
        y += 30
        if tag.get('show_tax_note', True):
            cmds.append(f'TEXT 24,{y},"1",0,1,1,"(Incl. of all taxes)"')

    cmds.append(f'PRINT {copies},1')
    return ('\r\n'.join(cmds) + '\r\n').encode('ascii', errors='replace')


def build_apparel_hangtag_zpl(tag, width_mm=50, height_mm=75):
    """Native ZPL II clothing/garment hang-tag for Zebra printers."""
    dots_w = int(round(width_mm * 8))
    dots_h = int(round(height_mm * 8))
    code = _clean_barcode(tag.get('barcode') or '8901234567890')
    store = _clean_text(tag.get('store_name') or 'STORE', 24)
    name = _clean_text(tag.get('name') or 'Garment Item', 24)
    style = _clean_text(tag.get('style_code') or '', 22)
    color = _clean_text(tag.get('color') or '', 18)
    size = str(tag.get('size') or 'M').strip().upper()
    fabric = _clean_text(tag.get('fabric') or '', 26)
    wash = _clean_text(tag.get('wash_care') or '', 28)
    net_qty = _clean_text(tag.get('net_qty') or '1 N', 16)
    mrp = _clean_text(str(tag.get('mrp') or ''), 12)
    copies = max(1, min(500, int(tag.get('copies') or 1)))
    layout = str(tag.get('layout') or 'hangtag')

    zpl = ['^XA', f'^PW{dots_w}', f'^LL{dots_h}', '^LH0,0']
    y = 26
    zpl.append(f'^FO24,{y}^A0N,28,28^FD{store}^FS')
    y += 38
    if layout != 'washcare' and tag.get('show_size_grid', True):
        sizes = ['S', 'M', 'L', 'XL']
        if size not in sizes:
            sizes = ['S', 'M', 'L', size[:4]]
        bw = max(56, (dots_w - 48) // len(sizes))
        for i, sz in enumerate(sizes):
            bx = 24 + i * bw
            if sz == size:
                zpl.append(f'^FO{bx},{y}^GB{bw},36,36^FS')
                zpl.append(f'^FO{bx + 16},{y + 8}^A0N,22,22^FR^FD{sz}^FS')
            else:
                zpl.append(f'^FO{bx},{y}^GB{bw},36,2^FS')
                zpl.append(f'^FO{bx + 16},{y + 8}^A0N,22,22^FD{sz}^FS')
        y += 48
    if tag.get('show_style_color', True):
        if style:
            zpl.append(f'^FO24,{y}^A0N,20,20^FDStyle: {style}^FS')
            y += 24
        if color:
            zpl.append(f'^FO24,{y}^A0N,20,20^FDColor: {color}  Size: {size}^FS')
            y += 24
    zpl.append(f'^FO24,{y}^A0N,22,22^FD{name}^FS')
    y += 28
    if tag.get('show_net_qty', True) and net_qty:
        zpl.append(f'^FO24,{y}^A0N,18,18^FDNet Qty: {net_qty}^FS')
        y += 22
    if layout == 'washcare' or tag.get('show_wash_care', False):
        if fabric:
            zpl.append(f'^FO24,{y}^A0N,18,18^FDFabric: {fabric}^FS')
            y += 20
        if wash:
            zpl.append(f'^FO24,{y}^A0N,18,18^FD{wash}^FS')
            y += 24
    bc_cmd = '^BEN,64,Y,N' if _is_ean13(code) else '^BCN,64,Y,N,N'
    if tag.get('show_qr', True) and width_mm >= 45:
        zpl.append(f'^FO{dots_w - 118},{y}^BQN,2,3^FDLA,{code}^FS')
        zpl.append(f'^FO24,{y + 8}^BY2{bc_cmd}^FD{code}^FS')
        y += 108
    else:
        zpl.append(f'^FO24,{y}^BY2{bc_cmd}^FD{code}^FS')
        y += 102
    if mrp and layout != 'washcare':
        zpl.append(f'^FO24,{y}^GB{dots_w - 48},2,2^FS')
        y += 12
        zpl.append(f'^FO24,{y}^A0N,32,32^FDMRP Rs.{mrp}^FS')
        y += 34
        if tag.get('show_tax_note', True):
            zpl.append(f'^FO24,{y}^A0N,16,16^FD(Incl. of all taxes)^FS')
    zpl.append(f'^PQ{copies}')
    zpl.append('^XZ')
    return '\n'.join(zpl).encode('ascii', errors='replace')


def build_apparel_hangtag(tag, protocol='auto', printer_name='', width_mm=50, height_mm=75, gap_mm=3, paper_width='58mm'):
    """Unified apparel hang-tag generator returning (raw_bytes, resolved_protocol)."""
    proto = str(protocol or 'auto').strip().lower()
    if proto not in ('tspl', 'zpl', 'escpos'):
        proto = detect_label_protocol(printer_name)
    if proto == 'zpl':
        return build_apparel_hangtag_zpl(tag, width_mm=width_mm, height_mm=height_mm), 'zpl'
    if proto == 'tspl':
        return build_apparel_hangtag_tspl(tag, width_mm=width_mm, height_mm=height_mm, gap_mm=gap_mm), 'tspl'
    # ESC/POS fallback maps cleanly to structured receipt label
    sub_parts = [f"Sz:{tag.get('size') or 'M'}"]
    if tag.get('color'):
        sub_parts.append(str(tag['color']))
    if tag.get('style_code'):
        sub_parts.append(str(tag['style_code']))
    mapped = [{
        'name': tag.get('name') or 'Garment Item',
        'barcode': tag.get('barcode') or '8901234567890',
        'subtitle': ' · '.join(sub_parts),
        'mrp': tag.get('mrp') or '',
        'price': tag.get('mrp') or '',
        'qty': int(tag.get('copies') or 1),
        'store_name': tag.get('store_name') or '',
    }]
    return build_escpos_labels(mapped, paper_width=paper_width, store_name=tag.get('store_name') or ''), 'escpos'


def build_test_label(store_name='FinovaPOS Store', protocol='auto', printer_name='', width_mm=50, height_mm=25, paper_width='58mm'):
    sample = [{
        'name': 'Test Barcode Sticker',
        'barcode': '8901234567890',
        'mrp': 199,
        'selling_price': 149,
        'qty': 1,
        'store_name': store_name or 'FinovaPOS Store',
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
