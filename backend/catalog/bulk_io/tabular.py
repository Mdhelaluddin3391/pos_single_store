import csv
import io
import json
import re
from decimal import Decimal, InvalidOperation

import openpyxl
from django.http import HttpResponse
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .schemas import TEXT_CODE_COLUMNS


def _normalize_header(raw_header, alias_map):
    s = str(raw_header or '').strip().lower()
    s = re.sub(r'\(.*?\)', '', s).strip()
    s = re.sub(r'[^a-z0-9_]+', '_', s).strip('_')
    return alias_map.get(s, s)


def _cell_to_str(val):
    if val is None:
        return ''
    if isinstance(val, bool):
        return 'TRUE' if val else 'FALSE'
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return str(val).strip()
    return str(val).strip()


def _clean_code_value(raw_val):
    s = str(raw_val or '').strip()
    if not s:
        return ''
    # Clean Excel float suffix on numeric identifiers saved from CSV/XLSX (e.g. "8901234567890.0")
    if re.match(r'^\d{4,}\.0+$', s):
        return s.split('.', 1)[0]
    return s


def parse_tabular_upload(
    file,
    *,
    preferred_sheets,
    alias_map,
    forbidden_sheets=None,
    wrong_sheet_error=None,
    forbidden_raw_headers=None,
    wrong_headers_error=None,
):
    """
    Parse uploaded .xlsx/.xlsm/.csv file into (normalized_headers, raw_data_rows).
    Raises ValueError with an actionable user-facing message for malformed or wrong-domain files.
    """
    if not file:
        raise ValueError('No file uploaded. Send the Excel (.xlsx) or CSV (.csv) file as multipart field "file".')

    fname_lower = (file.name or '').lower().strip()
    if fname_lower.endswith('.xls'):
        raise ValueError('Legacy .xls format is not supported. Please save your file as .xlsx or .csv and upload again.')
    if not fname_lower.endswith(('.xlsx', '.xlsm', '.csv')):
        raise ValueError('Only .xlsx and .csv files are supported.')

    try:
        if hasattr(file, 'seek'):
            file.seek(0)
    except Exception:
        pass

    if fname_lower.endswith('.csv'):
        try:
            raw_bytes = file.read()
            try:
                content = raw_bytes.decode('utf-8-sig')
            except UnicodeDecodeError:
                content = raw_bytes.decode('latin-1')
            rows = list(csv.reader(io.StringIO(content)))
        except Exception as exc:
            raise ValueError(f'Could not read CSV file: {exc}') from exc
    else:
        wb = None
        try:
            wb = openpyxl.load_workbook(file, data_only=True)
            preferred_lower = {p.lower() for p in preferred_sheets}
            forbidden_lower = {f.lower() for f in (forbidden_sheets or ())}
            sheet_titles_lower = [s.title.strip().lower() for s in wb.worksheets]
            ws = None
            for sheet in wb.worksheets:
                if sheet.title.strip().lower() in preferred_lower:
                    ws = sheet
                    break
            if ws is None and forbidden_lower and any(t in forbidden_lower for t in sheet_titles_lower):
                raise ValueError(
                    wrong_sheet_error
                    or 'Wrong Excel template uploaded for this importer. Please download and use the matching template.'
                )
            if ws is None:
                for sheet in wb.worksheets:
                    if not sheet.title.strip().lower().startswith(('instructions', 'valid store categories')):
                        ws = sheet
                        break
            if ws is None:
                ws = wb.worksheets[0]
            rows = list(ws.iter_rows(values_only=True))
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f'Could not read Excel (.xlsx) file: {exc}') from exc
        finally:
            if wb is not None:
                try:
                    wb.close()
                except Exception:
                    pass

    if len(rows) < 2:
        raise ValueError('File is empty or contains only a header row.')

    raw_slugs = [_normalize_header(h, {}) for h in rows[0]]
    if forbidden_raw_headers:
        matched_forbidden = [c for c in raw_slugs if c in forbidden_raw_headers]
        if matched_forbidden:
            sample_cols = ', '.join(sorted(set(matched_forbidden))[:4])
            raise ValueError(
                (wrong_headers_error or 'Wrong spreadsheet columns ({cols}) for this importer.').format(cols=sample_cols)
            )

    headers = [_normalize_header(h, alias_map) for h in rows[0]]
    if not any(headers):
        raise ValueError('Header row is empty. Download the official template first.')

    return headers, rows[1:]


def _parse_bool_strict(raw_val, field_name):
    s = str(raw_val or '').strip().lower()
    if s in ('true', '1', '1.0', 'yes', 'y'):
        return True
    if s in ('false', '0', '0.0', 'no', 'n'):
        return False
    raise ValueError(f"{field_name} must be TRUE or FALSE (got '{raw_val}').")


def _parse_decimal_strict(raw_val, field_name, *, min_val=Decimal('0'), max_val=None, places=2):
    try:
        dec = Decimal(str(raw_val).strip())
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{field_name} must be a valid number (got '{raw_val}').") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be a finite number.")
    if min_val is not None and dec < min_val:
        raise ValueError(f"{field_name} must be >= {min_val} (got '{raw_val}').")
    if max_val is not None and dec > max_val:
        raise ValueError(f"{field_name} must be <= {max_val} (got '{raw_val}').")
    q = Decimal('1') if places == 0 else Decimal('1.' + ('0' * places))
    return dec.quantize(q)


def _parse_int_strict(raw_val, field_name, *, min_val=0, max_val=None):
    try:
        dec = Decimal(str(raw_val).strip())
        if dec != dec.to_integral_value():
            raise ValueError(f"{field_name} must be a whole number (got '{raw_val}').")
        val = int(dec)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"{field_name} must be a valid whole number (got '{raw_val}').") from exc
    if min_val is not None and val < min_val:
        raise ValueError(f"{field_name} must be >= {min_val} (got '{raw_val}').")
    if max_val is not None and val > max_val:
        raise ValueError(f"{field_name} must be <= {max_val} (got '{raw_val}').")
    return val


def _parse_choice_strict(raw_val, field_name, allowed, *, case='upper'):
    s = str(raw_val or '').strip()
    normalized = s.upper() if case == 'upper' else s.lower()
    if normalized not in allowed:
        opts = ', '.join(sorted(allowed))
        raise ValueError(f"{field_name} '{raw_val}' is invalid. Allowed values: {opts}.")
    return normalized


def _coerce_scalar(val):
    low = val.lower()
    if low == 'true':
        return True
    if low == 'false':
        return False
    return val


def _parse_dict_cell(raw_val, field_name):
    s = str(raw_val or '').strip()
    if not s:
        return {}
    if s.startswith('{'):
        try:
            parsed = json.loads(s)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"{field_name} has invalid JSON syntax: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"{field_name} JSON must be an object (key-value dict).")
        return {str(k).strip(): v for k, v in parsed.items() if str(k).strip()}

    result = {}
    for pair in s.split(';'):
        pair = pair.strip()
        if not pair:
            continue
        if ':' not in pair:
            raise ValueError(f"{field_name} entry '{pair}' must be 'key:value' or valid JSON.")
        k, v = pair.split(':', 1)
        k = k.strip()
        v = v.strip()
        if k:
            result[k] = _coerce_scalar(v)
    return result


def _format_dict_export(d, *, exclude_keys=None):
    if not isinstance(d, dict) or not d:
        return ''
    excl = exclude_keys or set()
    filtered = {k: v for k, v in d.items() if k not in excl and v not in ('', None)}
    if not filtered:
        return ''
    return json.dumps(filtered, ensure_ascii=False)


def _format_cell_for_excel(val):
    if isinstance(val, str) and len(val) > 32700:
        return val[:32700]
    return val


def build_workbook_response(*, sheet_title, columns, data_rows, instructions_rows, filename, is_template=False, extra_sheets=None):
    """Build a styled .xlsx HttpResponse with data sheet + Instructions & Field Guide."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_title

    header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    header_fill = PatternFill('solid', fgColor='1E293B')
    header_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

    text_col_indices = set()
    for col_idx, col_name in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=col_idx, value=col_name)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = max(len(col_name) + 5, 16)
        if str(col_name).strip().lower() in TEXT_CODE_COLUMNS:
            text_col_indices.add(col_idx)
            # Prevent Excel from coercing long barcodes, GTINs, or FSSAI IDs to scientific notation
            ws.column_dimensions[col_letter].number_format = '@'

    ws.row_dimensions[1].height = 28

    example_fill = PatternFill('solid', fgColor='F8FAFC') if is_template else None
    for r_idx, row_vals in enumerate(data_rows, start=2):
        ws.row_dimensions[r_idx].height = 22 if is_template else 20
        for col_idx, val in enumerate(row_vals, start=1):
            c = ws.cell(row=r_idx, column=col_idx, value=_format_cell_for_excel(val))
            c.alignment = Alignment(vertical='center')
            if col_idx in text_col_indices:
                c.number_format = '@'
            if example_fill is not None:
                c.fill = example_fill

    if not is_template:
        for col_idx, col_name in enumerate(columns, start=1):
            col_letter = get_column_letter(col_idx)
            max_len = len(col_name)
            for r in range(2, min(len(data_rows) + 2, 25)):
                val_str = str(ws.cell(row=r, column=col_idx).value or '')
                if len(val_str) > max_len:
                    max_len = len(val_str)
            ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 42)

    ws.freeze_panes = 'A2'

    # Instructions & Field Guide sheet
    ws_info = wb.create_sheet('Instructions & Field Guide')
    hdr_font2 = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    hdr_fill2 = PatternFill('solid', fgColor='1E293B')
    for r_idx, row in enumerate(instructions_rows, start=1):
        ws_info.row_dimensions[r_idx].height = 22
        for c_idx, val in enumerate(row, start=1):
            cell = ws_info.cell(row=r_idx, column=c_idx, value=val)
            if r_idx == 1:
                cell.font = hdr_font2
                cell.fill = hdr_fill2
                cell.alignment = Alignment(horizontal='center', vertical='center')
            else:
                cell.alignment = Alignment(vertical='center')

    ws_info.column_dimensions['A'].width = 28
    ws_info.column_dimensions['B'].width = 14
    ws_info.column_dimensions['C'].width = 92
    ws_info.freeze_panes = 'A2'

    for extra_title, extra_cols, extra_rows in (extra_sheets or []):
        ws_extra = wb.create_sheet(title=str(extra_title)[:31])
        for c_idx, col_name in enumerate(extra_cols, start=1):
            c = ws_extra.cell(row=1, column=c_idx, value=col_name)
            c.font = hdr_font2
            c.fill = hdr_fill2
            c.alignment = Alignment(horizontal='center', vertical='center')
            ws_extra.column_dimensions[get_column_letter(c_idx)].width = max(len(str(col_name)) + 6, 18)
        for r_idx, row_vals in enumerate(extra_rows, start=2):
            for c_idx, val in enumerate(row_vals, start=1):
                ws_extra.cell(row=r_idx, column=c_idx, value=_format_cell_for_excel(val))
        ws_extra.freeze_panes = 'A2'

    with io.BytesIO() as buf:
        try:
            wb.save(buf)
        finally:
            try:
                wb.close()
            except Exception:
                pass
        buf.seek(0)
        xlsx_bytes = buf.read()

    response = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response['Access-Control-Expose-Headers'] = 'Content-Disposition'
    return response
