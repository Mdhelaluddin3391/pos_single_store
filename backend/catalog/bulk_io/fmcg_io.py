import json
import re
from decimal import Decimal
from django.db import transaction

from catalog.models import FMCGSourceRecord, GS1MasterProduct, Product
from .schemas import FMCG_COLUMNS, FMCG_HEADER_ALIASES, FMCG_INSTRUCTIONS, SKU_ONLY_COLUMN_MARKERS
from .tabular import (
    _cell_to_str,
    _clean_code_value,
    _parse_bool_strict,
    _parse_choice_strict,
    _parse_decimal_strict,
    _parse_int_strict,
    build_workbook_response,
    parse_tabular_upload,
)


def _split_image_urls(raw_val):
    s = str(raw_val or '').strip()
    if not s:
        return []
    if s.startswith('['):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(u).strip() for u in parsed if str(u).strip()]
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError(f"image_urls JSON array is invalid: {exc}") from exc
    parts = re.split(r'[;\n]+|\s*,\s*(?=https?://)', s)
    urls = [p.strip() for p in parts if p.strip()]
    for u in urls:
        if not u.startswith(('http://', 'https://', '/')):
            raise ValueError(f"image_urls entry '{u}' must start with http://, https://, or '/'.")
    return urls


def build_fmcg_template_response():
    examples = [
        [
            '8901030383792',
            'Maggi 2-Minute Masala Instant Noodles',
            'Maggi',
            'Instant Food & Noodles',
            'Nestle India Limited, New Delhi',
            14.00,
            70,
            'g',
            'TRUE',
            'TRUE',
            '10012011000168',
            '19023010',
            'India',
            9,
            'months',
            'Maggi 2-Minute Masala Noodles is a classic instant snack.',
            'Refined wheat flour (Maida), Palm oil, Salt, Wheat gluten, Spices.',
            'https://example.com/images/maggi-70g.jpg',
            'MANUAL_ENTRY',
            'Instant Food & Noodles',
            'Instant Noodles',
            'Pillow Pouch',
            '',
            'https://example.com/images/maggi-70g.jpg',
            'MANUAL_OVERRIDE',
            '[]',
        ],
        [
            '8901262010055',
            'Amul Taaza Toned Fresh Milk',
            'Amul',
            'Dairy & Breakfast',
            'GCMMF Ltd, Anand, Gujarat',
            27.00,
            500,
            'ml',
            'TRUE',
            'TRUE',
            '10012021000071',
            '04012000',
            'India',
            2,
            'days',
            'Pasteurized toned fresh milk packed with calcium and protein.',
            'Milk solids, Vitamin A & D.',
            'https://example.com/images/amul-taaza-500ml.jpg',
            'GS1_DATAKART',
            'Dairy & Breakfast',
            'UHT & Fresh Milk',
            'Tetra Pak',
            '',
            'https://example.com/images/amul-taaza-500ml.jpg',
            'GS1_VERIFIED',
            '[]',
        ],
    ]
    return build_workbook_response(
        sheet_title='FMCGMaster',
        columns=FMCG_COLUMNS,
        data_rows=examples,
        instructions_rows=FMCG_INSTRUCTIONS,
        filename='exidash_fmcg_master_template.xlsx',
        is_template=True,
    )


def build_fmcg_export_response(queryset):
    data_rows = []
    for rec in queryset:
        urls = rec.image_urls if isinstance(rec.image_urls, list) else []
        urls_str = '; '.join(str(u).strip() for u in urls if str(u).strip())
        sections_list = [
            {
                'section_key': s.section_key,
                'section_name': s.section_name,
                'section_order': s.section_order,
                'section_data': s.section_data,
            }
            for s in rec.sections.all().order_by('section_order', 'id')
            if s.section_data
        ]
        data_rows.append([
            rec.gtin or '',
            rec.name or '',
            rec.brand_name or '',
            rec.category_name or rec.gs1_category or '',
            rec.manufacturer or '',
            float(rec.mrp) if rec.mrp is not None else '',
            float(rec.net_quantity) if rec.net_quantity is not None else '',
            rec.unit or '',
            ('TRUE' if rec.is_veg else 'FALSE') if rec.is_veg is not None else '',
            ('TRUE' if rec.is_food else 'FALSE') if rec.is_food is not None else '',
            rec.fssai_license or '',
            rec.hsn_code or '',
            rec.country_of_origin or '',
            rec.shelf_life_value if rec.shelf_life_value is not None else '',
            rec.shelf_life_unit or 'months',
            rec.description or '',
            rec.ingredients or '',
            urls_str,
            rec.source or 'MANUAL_ENTRY',
            rec.gs1_category or rec.category_name or '',
            rec.gs1_subcategory or '',
            rec.packaging_type or '',
            rec.product_url or '',
            rec.primary_image or (urls[0] if urls else ''),
            rec.source_verification_status or 'UNVERIFIED',
            json.dumps(sections_list, ensure_ascii=False) if sections_list else '',
        ])
    return build_workbook_response(
        sheet_title='FMCGMaster',
        columns=FMCG_COLUMNS,
        data_rows=data_rows,
        instructions_rows=FMCG_INSTRUCTIONS,
        filename='exidash_fmcg_master_export.xlsx',
        is_template=False,
    )


def process_fmcg_bulk_import(file, *, auto_create_sku=False, store_id=None, user=None):
    """
    Bulk import / update pure FMCG Master records (`GS1MasterProduct`, dynamic sections,
    and append-only `FMCGSourceRecord` history). Auto-SKU creation is permanently OFF here.
    """
    headers, data_rows = parse_tabular_upload(
        file,
        preferred_sheets={'fmcgmaster', 'fmcg_master', 'fmcg master', 'fmcg', 'master'},
        alias_map=FMCG_HEADER_ALIASES,
        forbidden_sheets={'products', 'product_catalog', 'sku', 'skus', 'valid store categories'},
        wrong_sheet_error="Wrong template uploaded: this Excel file contains a 'Products' (SKU) sheet. Upload SKU spreadsheets via SKU Management → Import SKUs instead.",
        forbidden_raw_headers=SKU_ONLY_COLUMN_MARKERS,
        wrong_headers_error="Wrong spreadsheet detected: found Product SKU column(s) ({cols}). Upload SKU spreadsheets via SKU Management → Import SKUs instead of FMCG Master Import.",
    )
    present_cols = set(headers)
    if 'gtin' not in present_cols:
        raise ValueError("Missing required column 'gtin'. Download the FMCG Master template (exidash_fmcg_master_template.xlsx) first.")

    valid_shelf_units = {'days', 'months', 'years'}
    valid_verification_statuses = {c[0] for c in GS1MasterProduct.SOURCE_VERIFICATION_CHOICES}
    created_count = 0
    updated_count = 0
    skipped_errors = []
    warnings = []
    if auto_create_sku:
        warnings.append({
            'row': 0,
            'barcode': '',
            'reason': 'auto_create_sku is disabled by policy. Imported into FMCG Master only; register SKUs separately in SKU Management.',
        })

    for row_num, row in enumerate(data_rows, start=2):
        row_data = {
            headers[i]: _cell_to_str(v)
            for i, v in enumerate(row)
            if i < len(headers) and headers[i]
        }
        if not any(row_data.values()):
            continue

        gtin = _clean_code_value(row_data.get('gtin', ''))
        if not gtin:
            skipped_errors.append({'row': row_num, 'barcode': '', 'reason': 'gtin is required and was empty.'})
            continue
        if len(gtin) > 30:
            skipped_errors.append({'row': row_num, 'barcode': gtin, 'reason': 'gtin exceeds maximum length of 30 characters.'})
            continue

        existing = GS1MasterProduct.objects.filter(gtin=gtin).first()
        is_create = existing is None

        try:
            updates = {}
            raw_name = row_data.get('name', '').strip()
            if is_create:
                if not raw_name:
                    raise ValueError('name is required when creating a new FMCG Master record.')
                updates['name'] = raw_name[:255]
            elif 'name' in present_cols and raw_name:
                updates['name'] = raw_name[:255]

            if 'brand_name' in present_cols:
                bname = row_data.get('brand_name', '').strip()
                updates['brand_name'] = bname[:150] if bname else None

            if 'gs1_category' in present_cols or 'category_name' in present_cols:
                cname = (row_data.get('gs1_category', '') or row_data.get('category_name', '')).strip()
                val = cname[:150] if cname else None
                updates['gs1_category'] = val
                updates['category_name'] = val

            if 'gs1_subcategory' in present_cols:
                subcat = row_data.get('gs1_subcategory', '').strip()
                updates['gs1_subcategory'] = subcat[:150] if subcat else None

            if 'manufacturer' in present_cols:
                mfg = row_data.get('manufacturer', '').strip()
                updates['manufacturer'] = mfg[:255] if mfg else None

            if 'packaging_type' in present_cols:
                pkg = row_data.get('packaging_type', '').strip()
                updates['packaging_type'] = pkg[:100] if pkg else None

            if 'mrp' in present_cols:
                raw_mrp = row_data.get('mrp', '').strip()
                if raw_mrp:
                    updates['mrp'] = _parse_decimal_strict(raw_mrp, 'mrp', min_val=Decimal('0'), places=2)
                elif is_create:
                    updates['mrp'] = None

            if 'net_quantity' in present_cols:
                raw_qty = row_data.get('net_quantity', '').strip()
                if raw_qty:
                    updates['net_quantity'] = _parse_decimal_strict(raw_qty, 'net_quantity', min_val=Decimal('0'), places=2)
                elif is_create:
                    updates['net_quantity'] = None

            if 'unit' in present_cols:
                raw_unit = row_data.get('unit', '').strip()
                if raw_unit:
                    updates['unit'] = Product.normalize_unit(raw_unit, updates.get('name') or getattr(existing, 'name', ''))[:20]

            if 'is_veg' in present_cols and row_data.get('is_veg', '').strip():
                updates['is_veg'] = _parse_bool_strict(row_data.get('is_veg'), 'is_veg')

            if 'is_food' in present_cols and row_data.get('is_food', '').strip():
                updates['is_food'] = _parse_bool_strict(row_data.get('is_food'), 'is_food')

            if 'fssai_license' in present_cols:
                f_val = _clean_code_value(row_data.get('fssai_license', ''))
                updates['fssai_license'] = f_val[:50] if f_val else None

            if 'hsn_code' in present_cols:
                h_val = _clean_code_value(row_data.get('hsn_code', ''))
                updates['hsn_code'] = h_val[:30] if h_val else None

            if 'country_of_origin' in present_cols:
                co = row_data.get('country_of_origin', '').strip()
                updates['country_of_origin'] = co[:255] if co else ''

            if 'shelf_life_value' in present_cols:
                slv = row_data.get('shelf_life_value', '').strip()
                updates['shelf_life_value'] = _parse_int_strict(slv, 'shelf_life_value', min_val=1) if slv else None

            if 'shelf_life_unit' in present_cols:
                slu = row_data.get('shelf_life_unit', '').strip()
                if slu:
                    updates['shelf_life_unit'] = _parse_choice_strict(slu, 'shelf_life_unit', valid_shelf_units, case='lower')
                elif is_create:
                    updates['shelf_life_unit'] = 'months'

            if 'description' in present_cols:
                updates['description'] = row_data.get('description', '').strip()

            if 'ingredients' in present_cols:
                updates['ingredients'] = row_data.get('ingredients', '').strip()

            if 'product_url' in present_cols:
                purl = row_data.get('product_url', '').strip()
                updates['product_url'] = purl[:500] if purl else None

            if 'image_urls' in present_cols:
                raw_urls = row_data.get('image_urls', '').strip()
                updates['image_urls'] = _split_image_urls(raw_urls) if raw_urls else ([] if is_create else existing.image_urls)

            if 'primary_image' in present_cols:
                pimg = row_data.get('primary_image', '').strip()
                if not pimg and updates.get('image_urls'):
                    pimg = updates['image_urls'][0]
                updates['primary_image'] = pimg[:500] if pimg else None
            elif is_create and updates.get('image_urls'):
                updates['primary_image'] = updates['image_urls'][0][:500]

            if 'source' in present_cols:
                src = row_data.get('source', '').strip()
                if src:
                    updates['source'] = src[:50]
                elif is_create:
                    updates['source'] = 'MANUAL_ENTRY'
            elif is_create:
                updates['source'] = 'MANUAL_ENTRY'

            if 'source_verification_status' in present_cols and row_data.get('source_verification_status', '').strip():
                updates['source_verification_status'] = _parse_choice_strict(
                    row_data.get('source_verification_status'),
                    'source_verification_status',
                    valid_verification_statuses,
                    case='upper',
                )
            elif is_create:
                updates['source_verification_status'] = 'UNVERIFIED'

            parsed_sections = None
            if 'sections_json' in present_cols and row_data.get('sections_json', '').strip():
                try:
                    raw_sec_obj = json.loads(row_data.get('sections_json'))
                except Exception as exc:
                    raise ValueError(f"Invalid sections_json: {exc}") from exc
                if isinstance(raw_sec_obj, list):
                    parsed_sections = raw_sec_obj
                elif isinstance(raw_sec_obj, dict):
                    parsed_sections = [
                        {
                            'section_key': re.sub(r'[^a-z0-9]+', '_', str(k).lower()).strip('_') or 'other_information',
                            'section_name': str(k),
                            'section_order': idx,
                            'section_data': v,
                        }
                        for idx, (k, v) in enumerate(raw_sec_obj.items(), start=1)
                        if isinstance(v, dict) and v
                    ]

            with transaction.atomic():
                if is_create:
                    default_fs = 'GS1' if updates.get('source') == 'GS1_DATAKART' else 'MANUAL'
                    updates['field_sources'] = {k: default_fs for k in updates.keys()}
                    master = GS1MasterProduct.objects.create(gtin=gtin, raw_data=dict(row_data), **updates)
                    created_count += 1
                else:
                    fs = dict(existing.field_sources or {})
                    for field, val in updates.items():
                        setattr(existing, field, val)
                        fs[field] = 'MANUAL'
                    existing.field_sources = fs
                    # Preserve original source raw_data (e.g. GS1 DataKart snapshot) if already present;
                    # the exact bulk upload row is preserved in FMCGSourceRecord below.
                    if not existing.raw_data:
                        existing.raw_data = dict(row_data)
                    existing.save()
                    master = existing
                    updated_count += 1

                if parsed_sections:
                    from catalog.gs1_service import update_fmcg_manual_fields
                    update_fmcg_manual_fields(master, section_updates=parsed_sections)

                FMCGSourceRecord.objects.create(
                    fmcg_product=master,
                    source_name=master.source or 'BULK_UPLOAD',
                    source_gtin=master.gtin,
                    raw_response=dict(row_data),
                    import_status='SUCCESS',
                    diff_summary={'bulk_row': row_num, 'created': is_create},
                    imported_by=user if (user and getattr(user, 'is_authenticated', False)) else None,
                )

        except Exception as exc:
            skipped_errors.append({'row': row_num, 'barcode': gtin, 'gtin': gtin, 'reason': str(exc)})
            continue

    return {
        'status': 'Import complete',
        'created': created_count,
        'updated': updated_count,
        'skus_created': 0,
        'auto_sku_disabled': True,
        'skipped': len(skipped_errors),
        'warnings': warnings,
        'errors': skipped_errors,
    }
