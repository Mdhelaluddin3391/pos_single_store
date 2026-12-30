import json
import logging
import re
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from catalog.gs1_service import download_image_as_content_file, extract_sku_defaults_from_fmcg
from catalog.models import (
    Brand,
    Category,
    GS1MasterProduct,
    Product,
    SKUAuditLog,
    StoreProduct,
)
from catalog.pricing_services import calculate_child_mrp, propagate_parent_mrp_to_variants
from warehouse.models import Store
from .schemas import (
    FMCG_ONLY_COLUMN_MARKERS,
    SKU_COLUMNS,
    SKU_HEADER_ALIASES,
    SKU_INSTRUCTIONS,
    STANDARD_HIGHLIGHT_KEYS,
)
from .tabular import (
    _cell_to_str,
    _clean_code_value,
    _format_dict_export,
    _parse_bool_strict,
    _parse_choice_strict,
    _parse_decimal_strict,
    _parse_dict_cell,
    _parse_int_strict,
    build_workbook_response,
    parse_tabular_upload,
)

logger = logging.getLogger(__name__)


def _resolve_existing_category(category_name):
    """
    Strictly resolve an existing Store Category by ID, 'Parent > Child' path, or exact name.
    NEVER auto-creates Category rows from GS1 text or arbitrary strings.
    """
    clean = str(category_name or '').strip()
    if not clean:
        raise ValueError("Store Category (`category_name`) is required and must match an existing Store Category.")

    if clean.isdigit():
        cat = Category.objects.filter(id=int(clean)).first()
        if cat:
            return cat

    if '>' in clean:
        parts = [p.strip() for p in clean.split('>') if p.strip()]
        if len(parts) >= 2:
            parent = Category.objects.filter(name__iexact=parts[0]).first()
            if parent:
                sub = Category.objects.filter(parent=parent, name__iexact=parts[1]).first()
                if sub:
                    return sub

    # Prefer L2 leaf category if exact duplicate names exist, otherwise first exact case-insensitive match
    existing = Category.objects.filter(name__iexact=clean).order_by('-level', 'id').first()
    if existing:
        return existing

    raise ValueError(
        f"Store Category '{clean}' does not exist. GS1 or spreadsheet category strings never auto-create Store Categories; "
        "choose an exact existing category from 'Valid Store Categories'."
    )


def _attach_product_image_from_url(product, image_url):
    """Download external image_url onto product.image_primary if empty. Returns warning or None."""
    clean_url = str(image_url or '').strip()
    if not clean_url or product.image_primary:
        return None
    content = download_image_as_content_file(clean_url, timeout=5)
    if content is None:
        return f"Could not download image from '{clean_url}'."
    safe_code = re.sub(r'[^a-zA-Z0-9_-]', '_', str(product.barcode or product.id or 'sku'))
    ext = '.jpg'
    tail = clean_url.split('?')[0].split('#')[0]
    if '.' in tail.rsplit('/', 1)[-1]:
        cand_ext = '.' + tail.rsplit('.', 1)[-1].lower()
        if cand_ext in ('.jpg', '.jpeg', '.png', '.webp'):
            ext = cand_ext
    product.image_primary.save(f'{safe_code}{ext}', content, save=True)
    return None


def create_or_sync_sku_from_fmcg(
    master,
    *,
    product=None,
    category=None,
    display_name=None,
    selling_price=None,
    search_keywords=None,
    store_id=None,
    sync_image=True,
):
    """
    Create or sync a live Product SKU from an official GS1MasterProduct / FMCGMasterProduct record.
    Preserves custom store highlights & search keywords when updating an existing SKU.
    """
    created = False
    if product is None:
        product = Product.objects.filter(Q(barcode=master.gtin) | Q(sku=master.gtin)).first()

    brand = None
    if master.brand_name and str(master.brand_name).strip():
        bname = str(master.brand_name).strip()[:100]
        brand = Brand.objects.filter(name__iexact=bname).first() or Brand.objects.create(name=bname)

    if category is None and product is None:
        raise ValueError(
            "Explicit Store Category is required to register a SKU from FMCG Master. "
            "GS1 category cannot auto-create categories."
        )

    if product is None:
        kw = (
            search_keywords
            or f"{master.name.lower()}, {master.brand_name.lower() if master.brand_name else ''}".strip(', ')
        )
        hl = {}
        if master.is_food:
            hl['dietary_preference'] = 'Veg' if master.is_veg else 'Non-Veg'
        if master.fssai_license:
            hl['fssai_license'] = master.fssai_license
        if master.ingredients:
            hl['ingredients'] = master.ingredients
        if master.manufacturer:
            hl['manufacturer'] = master.manufacturer

        product = Product.objects.create(
            gs1_record=master,
            category=category,
            brand=brand,
            name=(display_name or master.name)[:200],
            barcode=master.gtin[:100],
            sku=master.gtin[:100],
            mrp=master.mrp if master.mrp is not None else Decimal('0.00'),
            net_quantity=master.net_quantity if master.net_quantity is not None else Decimal('0.00'),
            unit=master.unit or 'pcs',
            is_veg=bool(master.is_veg) if master.is_veg is not None else False,
            is_food=bool(master.is_food) if master.is_food is not None else False,
            fssai_license=(master.fssai_license or '')[:50] or None,
            hsn_code=(master.hsn_code or '')[:20] or None,
            country_of_origin=(master.country_of_origin or '')[:255],
            description=master.description or '',
            shelf_life_value=master.shelf_life_value,
            shelf_life_unit=master.shelf_life_unit or 'months',
            search_keywords=kw,
            highlights=hl,
            sku_status='DRAFT',
            is_active=False,
        )
        created = True
    else:
        product.gs1_record = master
        if master.fssai_license:
            product.fssai_license = master.fssai_license[:50]
        if master.hsn_code:
            product.hsn_code = master.hsn_code[:20]
        if master.country_of_origin:
            product.country_of_origin = master.country_of_origin[:255]
        if master.is_veg is not None:
            product.is_veg = bool(master.is_veg)
        if master.is_food is not None:
            product.is_food = bool(master.is_food)
        if master.shelf_life_value:
            product.shelf_life_value = master.shelf_life_value
            product.shelf_life_unit = master.shelf_life_unit or 'months'
        defaults = extract_sku_defaults_from_fmcg(master)
        if defaults.get('description') and not product.description:
            product.description = defaults['description']
        if brand and not product.brand_id:
            product.brand = brand
        if defaults.get('allergens') and not product.allergens:
            product.allergens = defaults['allergens']
        if defaults.get('nutrition_facts') and not product.nutrition_facts:
            product.nutrition_facts = defaults['nutrition_facts']
        if defaults.get('variant_label') and not product.variant_label:
            product.variant_label = defaults['variant_label']
        if defaults.get('search_keywords') and not product.search_keywords:
            product.search_keywords = defaults['search_keywords']
        if defaults.get('shelf_life_value') and not product.shelf_life_value:
            product.shelf_life_value = defaults['shelf_life_value']
            product.shelf_life_unit = defaults.get('shelf_life_unit') or 'months'

        hl = dict(product.highlights) if isinstance(product.highlights, dict) else {}
        for k, v in (defaults.get('highlights') or {}).items():
            hl.setdefault(k, v)
        if master.is_food:
            hl['dietary_preference'] = 'Veg' if master.is_veg else 'Non-Veg'
        if master.fssai_license:
            hl['fssai_license'] = master.fssai_license
        if master.ingredients:
            hl['ingredients'] = master.ingredients
        if master.manufacturer:
            hl['manufacturer'] = master.manufacturer
        product.highlights = hl
        product.save()

    if created:
        defaults = extract_sku_defaults_from_fmcg(master)
        changed = []
        if defaults.get('allergens') and not product.allergens:
            product.allergens = defaults['allergens']
            changed.append('allergens')
        if defaults.get('nutrition_facts') and not product.nutrition_facts:
            product.nutrition_facts = defaults['nutrition_facts']
            changed.append('nutrition_facts')
        if defaults.get('variant_label') and not product.variant_label:
            product.variant_label = defaults['variant_label']
            changed.append('variant_label')
        if defaults.get('search_keywords') and not product.search_keywords:
            product.search_keywords = defaults['search_keywords']
            changed.append('search_keywords')
        if defaults.get('highlights'):
            hl = dict(defaults['highlights'])
            if isinstance(product.highlights, dict):
                hl.update({k: v for k, v in product.highlights.items() if v not in (None, '')})
            if hl != (product.highlights or {}):
                product.highlights = hl
                changed.append('highlights')
        if changed:
            product.save(update_fields=changed)

    defaults_img = extract_sku_defaults_from_fmcg(master).get('image_url', '')
    if sync_image and not product.image_primary and defaults_img:
        _attach_product_image_from_url(product, defaults_img)

    if created:
        price_override = Decimal(str(selling_price)) if selling_price is not None else None
        for store in Store.objects.filter(is_active=True):
            price_to_use = (
                price_override
                if (price_override is not None and store_id and str(store.id) == str(store_id))
                else (master.mrp or price_override or Decimal('0.00'))
            )
            StoreProduct.objects.get_or_create(
                product=product,
                store=store,
                defaults={'price': price_to_use, 'is_active': product.is_active},
            )

    return product, created


def build_sku_template_response():
    examples = [
        [
            '8901234567890', '8901234567890', '', '',
            'Haldiram Bhujia Sev, 200g', 'Chips & Namkeen', 'Haldiram',
            55.00, 200, 'g', 'TRUE', 'TRUE', 'FALSE', 'FALSE', 'FALSE', 'FALSE',
            'DRAFT', 'AMBIENT', 'NON_RETURNABLE', 0, 10,
            '210690', 12.00, 'India', '10012011000168', 6, 'months', 15, 'days',
            'Contains Chickpeas (Besan), Peanuts',
            '{"energy_kcal": 560, "protein_g": 12.5, "carbs_g": 45.0, "fat_g": 36.0}',
            'haldiram-bhujia-sev', '200g', 'PACK_SIZE', '{"pack_size": "200g"}', '',
            'Crispy traditional Bikaneri bhujia sev made with besan and spices.',
            'bhujia, sev, namkeen, haldiram, snacks',
            'Vegetarian', '10012011000168', 'Tepary bean flour, edible vegetable oil, gram flour, salt, spices.',
            '6 months', 'Store in cool dry place.', 'Masala', '200 g', 'India', 'Haldiram Snacks Pvt Ltd',
            '{"rack_location": "Aisle-01-R2"}',
            'https://example.com/images/bhujia.jpg',
            'Grocery', 'featured, bestseller', 'FALSE', 42.00, 52.00, 'pcs', 10,
        ],
        [
            '2000000100015', 'LOOSE-ONION-MASTER', '', '',
            'Fresh Red Onion (Pyaz) - Loose', 'Fruits & Vegetables', '',
            40.00, 1, 'kg', 'TRUE', 'TRUE', 'TRUE', 'TRUE', 'FALSE', 'FALSE',
            'DRAFT', 'AMBIENT', 'REPLACEMENT_ONLY', 1, '',
            '070310', 0.00, 'India', '', 15, 'days', 2, 'days',
            '', '', 'fresh-red-onion', '1 kg', 'PACK_SIZE', '', '',
            'Farm-fresh Nashik red onions.',
            'pyaz, kanda, onion, fresh onion, loose vegetable',
            'Vegetarian', '', '100% Fresh Farm Onion', '15 days', 'Keep dry & ventilated.', '', '1 kg', 'India', '',
            '', '',
            'Fresh Produce', 'daily essentials, loose', 'FALSE', 28.00, 38.00, 'kg', 5,
        ],
    ]
    valid_cat_rows = [
        [c.id, c.name, c.level, c.parent.name if c.parent else '']
        for c in Category.objects.select_related('parent').order_by('level', 'display_order', 'name', 'id')
    ]
    return build_workbook_response(
        sheet_title='Products',
        columns=SKU_COLUMNS,
        data_rows=examples,
        instructions_rows=SKU_INSTRUCTIONS,
        filename='exidash_catalog_import_template.xlsx',
        is_template=True,
        extra_sheets=[('Valid Store Categories', ['id', 'name', 'level', 'parent_name'], valid_cat_rows)],
    )


def build_sku_export_response(request, queryset=None):
    from core.utils.stores import resolve_request_store
    active_store = resolve_request_store(request) if request else None
    user_store_id = active_store.id if active_store else (getattr(getattr(request, 'user', None), 'store_id', None) if request else None)
    rec_product_ids = set(
        StoreProduct.objects.filter(is_recommended=True).values_list('product_id', flat=True)
    ) if not user_store_id else set()
    base_qs = queryset if queryset is not None else Product.objects.all()
    products = (
        base_qs
        .select_related('category', 'brand', 'parent_product', 'gs1_record')
        .prefetch_related('substitutes', 'store_products')
        .order_by('category__display_order', 'category__id', 'id')
    )

    standard_set = set(STANDARD_HIGHLIGHT_KEYS)
    data_rows = []
    for prod in products:
        hl = prod.highlights if isinstance(prod.highlights, dict) else {}
        img_url = ''
        if prod.image_primary:
            try:
                img_url = request.build_absolute_uri(prod.image_primary.url) if request else str(prod.image_primary.url)
            except Exception:
                img_url = str(prod.image_primary.url)

        sub_codes = ', '.join(
            s.barcode for s in prod.substitutes.all() if getattr(s, 'barcode', None)
        )

        sps = list(prod.store_products.all())
        pref_sp = None
        if user_store_id:
            pref_sp = next((s for s in sps if s.store_id == user_store_id), None)
        if pref_sp is None and sps:
            pref_sp = sorted(sps, key=lambda s: (0 if s.is_active else 1, s.id))[0]

        tags_val = ', '.join(str(t) for t in prod.tags if str(t).strip()) if isinstance(prod.tags, list) else str(prod.tags or '')
        is_rec_export = bool(pref_sp.is_recommended) if pref_sp else (prod.id in rec_product_ids)

        row_vals = [
            prod.barcode or '',
            prod.sku or prod.barcode or '',
            (prod.parent_product.barcode or prod.parent_product.sku or '') if prod.parent_product else '',
            prod.gs1_record.gtin if prod.gs1_record else '',
            prod.name or '',
            prod.category.name if prod.category else '',
            prod.brand.name if prod.brand else '',
            float(prod.mrp) if prod.mrp is not None else 0.0,
            float(prod.net_quantity) if prod.net_quantity is not None else 1.0,
            prod.unit or 'g',
            'TRUE' if prod.is_veg else 'FALSE',
            'TRUE' if prod.is_food else 'FALSE',
            'TRUE' if prod.is_loose_item else 'FALSE',
            'TRUE' if is_rec_export else 'FALSE',
            'TRUE' if prod.is_active else 'FALSE',
            'TRUE' if prod.is_exchangeable else 'FALSE',
            prod.sku_status or 'DRAFT',
            prod.temperature_zone or 'AMBIENT',
            prod.policy_type or 'NON_RETURNABLE',
            int(prod.return_window_days or 0),
            prod.max_order_quantity if prod.max_order_quantity is not None else '',
            prod.hsn_code or '',
            float(prod.gst_rate) if prod.gst_rate is not None else 0.0,
            prod.country_of_origin or 'India',
            prod.fssai_license or '',
            prod.shelf_life_value if prod.shelf_life_value is not None else '',
            prod.shelf_life_unit or 'months',
            prod.expiry_alert_value if prod.expiry_alert_value is not None else '',
            prod.expiry_alert_unit or 'days',
            prod.allergens or '',
            _format_dict_export(prod.nutrition_facts),
            prod.variant_group or '',
            prod.variant_label or '',
            prod.variant_type or 'PACK_SIZE',
            _format_dict_export(prod.variant_attributes),
            sub_codes,
            prod.description or '',
            prod.search_keywords or '',
            *[hl.get(k, '') or '' for k in STANDARD_HIGHLIGHT_KEYS],
            _format_dict_export(hl, exclude_keys=standard_set),
            img_url,
            prod.department or '',
            tags_val,
            'TRUE' if prod.is_featured else 'FALSE',
            float(pref_sp.purchase_price) if (pref_sp and pref_sp.purchase_price is not None) else '',
            float(pref_sp.price) if (pref_sp and pref_sp.price is not None) else '',
            (pref_sp.stock_unit or '') if pref_sp else '',
            pref_sp.reorder_level if (pref_sp and pref_sp.reorder_level is not None) else '',
        ]
        data_rows.append(row_vals)

    valid_cat_rows = [
        [c.id, c.name, c.level, c.parent.name if c.parent else '']
        for c in Category.objects.select_related('parent').order_by('level', 'display_order', 'name', 'id')
    ]
    return build_workbook_response(
        sheet_title='Products',
        columns=SKU_COLUMNS,
        data_rows=data_rows,
        instructions_rows=SKU_INSTRUCTIONS,
        filename='exidash_master_catalog_export.xlsx',
        is_template=False,
        extra_sheets=[('Valid Store Categories', ['id', 'name', 'level', 'parent_name'], valid_cat_rows)],
    )


def _auto_generate_loose_variants_for_parent(parent_obj, stores_to_sync):
    unit_lower = (parent_obj.unit or '').lower().strip()
    is_pcs = unit_lower in ['pcs', 'piece', 'pieces', 'unit', 'units', 'pack', 'packs']
    if is_pcs:
        sizes = [
            {'qty': Decimal('1'), 'unit': parent_obj.unit or 'pcs', 'suffix': '1 pc', 'multiplier': Decimal('1')},
            {'qty': Decimal('2'), 'unit': parent_obj.unit or 'pcs', 'suffix': '2 pcs', 'multiplier': Decimal('2')},
            {'qty': Decimal('4'), 'unit': parent_obj.unit or 'pcs', 'suffix': '4 pcs', 'multiplier': Decimal('4')},
            {'qty': Decimal('6'), 'unit': parent_obj.unit or 'pcs', 'suffix': '6 pcs', 'multiplier': Decimal('6')},
            {'qty': Decimal('12'), 'unit': parent_obj.unit or 'pcs', 'suffix': '12 pcs', 'multiplier': Decimal('12')},
        ]
    else:
        sizes = [
            {'qty': Decimal('50'), 'unit': 'g', 'suffix': '50g'},
            {'qty': Decimal('100'), 'unit': 'g', 'suffix': '100g'},
            {'qty': Decimal('250'), 'unit': 'g', 'suffix': '250g'},
            {'qty': Decimal('500'), 'unit': 'g', 'suffix': '500g'},
            {'qty': Decimal('1'), 'unit': 'kg', 'suffix': '1kg'},
        ]

    base_mrp = Decimal(str(parent_obj.mrp or '0.00'))
    parent_qty = Decimal(str(parent_obj.net_quantity or '1'))
    if parent_qty <= Decimal('0'):
        parent_qty = Decimal('1')

    with transaction.atomic():
        for s in sizes:
            v_code = Product.generate_loose_barcode()
            temp_child = Product(
                parent_product=parent_obj,
                name=f"{parent_obj.name} ({s['suffix']})"[:200],
                category=parent_obj.category,
                brand=parent_obj.brand,
                barcode=v_code,
                sku=v_code,
                mrp=Decimal('0.00'),
                net_quantity=s['qty'],
                unit=s['unit'],
                is_veg=parent_obj.is_veg,
                is_food=parent_obj.is_food,
                is_loose_item=True,
                is_active=parent_obj.is_active,
                sku_status=parent_obj.sku_status,
                temperature_zone=parent_obj.temperature_zone,
                policy_type=parent_obj.policy_type,
                return_window_days=parent_obj.return_window_days,
                is_exchangeable=parent_obj.is_exchangeable,
                image_primary=parent_obj.image_primary,
                shelf_life_value=parent_obj.shelf_life_value,
                shelf_life_unit=parent_obj.shelf_life_unit,
            )
            if is_pcs:
                v_mrp = ((base_mrp / parent_qty) * s['multiplier']).quantize(Decimal('0.01'))
            else:
                v_mrp = calculate_child_mrp(base_mrp, temp_child, parent_obj)
            temp_child.mrp = v_mrp
            temp_child.save()

            for st in stores_to_sync:
                StoreProduct.objects.get_or_create(
                    store=st,
                    product=temp_child,
                    defaults={'price': v_mrp, 'is_active': temp_child.is_active, 'is_recommended': False},
                )


def process_sku_bulk_import(file, *, user=None, store_id=None):
    headers, data_rows = parse_tabular_upload(
        file,
        preferred_sheets={'products', 'product_catalog', 'sku', 'skus', 'catalog'},
        alias_map=SKU_HEADER_ALIASES,
        forbidden_sheets={'fmcgmaster', 'fmcg_master', 'fmcg master', 'fmcg'},
        wrong_sheet_error="Wrong template uploaded: this Excel file contains an 'FMCGMaster' sheet. Upload FMCG spreadsheets via FMCG Management → Import FMCG instead.",
        forbidden_raw_headers={c for c in FMCG_ONLY_COLUMN_MARKERS if c != 'gtin'},
        wrong_headers_error="Wrong spreadsheet detected: found FMCG Master column(s) ({cols}). Upload FMCG spreadsheets via FMCG Management → Import FMCG instead of Product SKU Import.",
    )
    present_cols = set(headers)
    sku_domain_cols = {'barcode', 'sku', 'category_name', 'selling_price', 'purchase_price', 'parent_barcode', 'department', 'sku_status'}
    if 'gs1_gtin' in present_cols and not present_cols.intersection(sku_domain_cols):
        raise ValueError(
            "Wrong spreadsheet detected: found FMCG Master column(s) (gtin). "
            "Upload FMCG spreadsheets via FMCG Management → Import FMCG instead of Product SKU Import."
        )
    if not present_cols.intersection({'barcode', 'gs1_gtin', 'sku'}):
        raise ValueError(
            "Missing required column 'barcode', 'gs1_gtin', or 'sku'. "
            "Download the Product SKU template (exidash_catalog_import_template.xlsx) first."
        )

    valid_sku_statuses = {c[0] for c in Product.SKU_STATUS_CHOICES}
    valid_temp_zones = {c[0] for c in Product.TEMPERATURE_CHOICES}
    valid_policies = {c[0] for c in Product.POLICY_TYPE_CHOICES}
    valid_variant_types = {c[0] for c in Product.VARIANT_TYPE_CHOICES}
    valid_time_units = {'days', 'months', 'years'}

    target_store = getattr(user, 'store', None) if user else None
    if not target_store and store_id:
        target_store = Store.objects.filter(id=store_id).first()
    stores_to_sync = [target_store] if target_store else list(Store.objects.filter(is_active=True))

    is_privileged_reviewer = bool(
        user is not None
        and getattr(user, 'is_authenticated', False)
        and (getattr(user, 'is_superuser', False) or getattr(user, 'role', None) in ('ADMIN', 'CEO'))
    )
    actor = user if (user is not None and getattr(user, 'is_authenticated', False)) else None

    created_count = 0
    updated_count = 0
    skipped_errors = []
    warnings = []
    pending_parent_links = []
    pending_substitute_links = []
    updated_loose_parents = set()
    created_loose_parents = set()

    for row_num, row in enumerate(data_rows, start=2):
        row_data = {
            headers[i]: _cell_to_str(v)
            for i, v in enumerate(row)
            if i < len(headers) and headers[i]
        }
        if not any(row_data.values()):
            continue

        raw_barcode = _clean_code_value(row_data.get('barcode', ''))
        raw_gtin = _clean_code_value(row_data.get('gs1_gtin', ''))
        raw_sku = _clean_code_value(row_data.get('sku', ''))
        raw_parent = _clean_code_value(row_data.get('parent_barcode', '') or row_data.get('parent_sku', ''))

        barcode = raw_barcode or raw_gtin or raw_sku
        if not barcode:
            skipped_errors.append({'row': row_num, 'barcode': '', 'reason': 'barcode, gs1_gtin, or sku is required and was empty.'})
            continue
        if len(barcode) > 100:
            skipped_errors.append({'row': row_num, 'barcode': barcode, 'reason': 'barcode exceeds 100 characters.'})
            continue

        existing = None
        if raw_barcode:
            existing = Product.objects.filter(barcode=raw_barcode).select_related('gs1_record').first()
        if not existing and raw_sku:
            existing = Product.objects.filter(Q(sku=raw_sku) | Q(barcode=raw_sku)).select_related('gs1_record').first()
        if not existing and (raw_gtin or raw_sku) and not raw_parent:
            gtin_lookup_code = raw_gtin or raw_sku
            existing = (
                Product.objects.filter(gs1_record__gtin=gtin_lookup_code, parent_product__isnull=True)
                .select_related('gs1_record')
                .first()
            )
        if existing:
            barcode = existing.barcode

        is_create = existing is None
        prev_status = existing.sku_status if existing else ''

        try:
            updates = {}

            # 1. Resolve GS1 / FMCG Master FIRST so GTIN-first / SKU-GTIN rows hydrate seamlessly
            gs1_master = None
            if raw_gtin:
                gs1_master = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=raw_gtin).first()
                if not gs1_master:
                    raise ValueError(f"gs1_gtin '{raw_gtin}' was not found in FMCG Master catalog.")
                updates['gs1_record'] = gs1_master
            elif is_create or (existing and not existing.gs1_record_id):
                for cand_code in (raw_barcode, raw_sku):
                    if cand_code:
                        gs1_master = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=cand_code).first()
                        if gs1_master:
                            updates['gs1_record'] = gs1_master
                            break
            elif existing and existing.gs1_record_id:
                gs1_master = GS1MasterProduct.objects.prefetch_related('sections').filter(id=existing.gs1_record_id).first() or existing.gs1_record

            if is_create and gs1_master and not raw_barcode:
                barcode = raw_sku if (raw_sku and raw_parent) else gs1_master.gtin
            fmcg_defaults = extract_sku_defaults_from_fmcg(gs1_master) if gs1_master else {}

            # 2. Parent barcode / SKU resolution (checked before duplicate standalone SKU guard)
            parent_code = ''
            parent_col_present = ('parent_barcode' in present_cols) or ('parent_sku' in present_cols)
            if parent_col_present:
                parent_code = raw_parent
                if parent_code:
                    if parent_code == barcode:
                        raise ValueError('parent_barcode cannot reference the product itself.')
                    parent_prod = Product.objects.filter(Q(barcode=parent_code) | Q(sku=parent_code)).first()
                    if parent_prod:
                        if existing and parent_prod.id == existing.id:
                            raise ValueError('parent_barcode cannot reference the product itself.')
                        updates['parent_product'] = parent_prod
                        parent_code = ''  # resolved immediately
                else:
                    updates['parent_product'] = None

            if is_create and gs1_master and not updates.get('parent_product') and not parent_code:
                if Product.objects.filter(gs1_record=gs1_master, parent_product__isnull=True).exists():
                    raise ValueError(
                        f"A standalone SKU already exists for FMCG Master GTIN '{gs1_master.gtin}'. "
                        "Use parent_barcode to register a pack variant or update the existing SKU."
                    )

            # 3. Name (hydrates from linked FMCG Master on create)
            raw_name = row_data.get('name', '').strip()
            if is_create:
                cand_name = raw_name or (gs1_master.name if gs1_master else '')
                if not cand_name:
                    raise ValueError('name is required when creating a new SKU (unless linked FMCG Master provides it).')
                updates['name'] = cand_name[:200]
            elif 'name' in present_cols and raw_name:
                updates['name'] = raw_name[:200]

            # 4. Internal Store Category (STRICT existing category match — NEVER auto-create)
            cat_name = row_data.get('category_name', '').strip()
            if is_create:
                if not cat_name:
                    raise ValueError('category_name is required and must match an existing Store Category.')
                updates['category'] = _resolve_existing_category(cat_name)
            elif 'category_name' in present_cols and cat_name:
                updates['category'] = _resolve_existing_category(cat_name)

            # 5. Brand (hydrates from linked FMCG Master when blank on create)
            if 'brand_name' in present_cols:
                bname = row_data.get('brand_name', '').strip()
                if not bname and is_create and gs1_master and gs1_master.brand_name:
                    bname = str(gs1_master.brand_name).strip()
                if bname:
                    b_obj = Brand.objects.filter(name__iexact=bname).first()
                    if not b_obj:
                        b_obj = Brand.objects.create(name=bname[:100])
                    updates['brand'] = b_obj
                else:
                    updates['brand'] = None
            elif is_create and gs1_master and gs1_master.brand_name:
                bname = str(gs1_master.brand_name).strip()
                b_obj = Brand.objects.filter(name__iexact=bname).first() or Brand.objects.create(name=bname[:100])
                updates['brand'] = b_obj

            # 6. SKU uniqueness check (direct GTIN/barcode by default, NO SKU- prefix)
            default_sku = gs1_master.gtin if gs1_master else barcode
            if 'sku' in present_cols:
                if raw_sku:
                    if len(raw_sku) > 100:
                        raise ValueError('sku exceeds 100 characters.')
                    if Product.objects.filter(sku=raw_sku).exclude(barcode=barcode).exists():
                        raise ValueError(f"SKU '{raw_sku}' already belongs to another product.")
                    updates['sku'] = raw_sku
                elif is_create:
                    if Product.objects.filter(sku=default_sku).exclude(barcode=barcode).exists():
                        raise ValueError(f"Default SKU '{default_sku}' already belongs to another product.")
                    updates['sku'] = default_sku
            elif is_create:
                if Product.objects.filter(sku=default_sku).exists():
                    raise ValueError(f"Default SKU '{default_sku}' already belongs to another product.")
                updates['sku'] = default_sku

            # 7. Numeric quantity, pack_size, unit, MRP (hydrate from linked FMCG Master when blank on create)
            pack_size = row_data.get('pack_size', '').strip()
            raw_qty = row_data.get('net_quantity', '').strip()
            raw_unit = row_data.get('unit', '').strip()
            if pack_size and (not raw_qty or raw_qty in ('0', '1')):
                m = re.match(r'^([\d\.]+)\s*([a-zA-Z]+)?$', pack_size)
                if m:
                    raw_qty = m.group(1)
                    if m.group(2):
                        raw_unit = m.group(2)

            if raw_qty:
                updates['net_quantity'] = _parse_decimal_strict(raw_qty, 'net_quantity', min_val=Decimal('0'), places=2)
            elif is_create:
                updates['net_quantity'] = (
                    gs1_master.net_quantity
                    if (gs1_master and gs1_master.net_quantity is not None)
                    else Decimal('1.00')
                )

            if raw_unit:
                updates['unit'] = Product.normalize_unit(raw_unit, updates.get('name') or getattr(existing, 'name', ''))[:20]
            elif is_create:
                gs1_unit = gs1_master.unit if (gs1_master and gs1_master.unit) else ''
                updates['unit'] = Product.normalize_unit(gs1_unit, updates.get('name', ''))[:20]

            if 'mrp' in present_cols:
                raw_mrp = row_data.get('mrp', '').strip()
                if raw_mrp:
                    updates['mrp'] = _parse_decimal_strict(raw_mrp, 'mrp', min_val=Decimal('0'), places=2)
                elif is_create:
                    updates['mrp'] = gs1_master.mrp if (gs1_master and gs1_master.mrp is not None) else Decimal('0.00')
            elif is_create:
                updates['mrp'] = gs1_master.mrp if (gs1_master and gs1_master.mrp is not None) else Decimal('0.00')

            # 8. Booleans & Featured flag (new SKUs default to is_active=False)
            bool_defaults = {
                'is_veg': bool(gs1_master.is_veg) if (gs1_master and gs1_master.is_veg is not None) else (False if gs1_master else True),
                'is_food': bool(gs1_master.is_food) if (gs1_master and gs1_master.is_food is not None) else False,
                'is_loose_item': str(barcode).startswith('20'),
                'is_active': False,
                'is_exchangeable': False,
                'is_featured': False,
            }
            for bfield, bdef in bool_defaults.items():
                if bfield in present_cols and row_data.get(bfield, '').strip():
                    updates[bfield] = _parse_bool_strict(row_data.get(bfield), bfield)
                elif is_create:
                    updates[bfield] = bdef

            is_rec_val = None
            if 'is_recommended' in present_cols and row_data.get('is_recommended', '').strip():
                is_rec_val = _parse_bool_strict(row_data.get('is_recommended'), 'is_recommended')

            # 9. 6-state lifecycle & RBAC enforcement (ADMIN/CEO only for VERIFIED/LIVE/REJECTED/ARCHIVED & is_active=TRUE)
            if 'sku_status' in present_cols and row_data.get('sku_status', '').strip():
                parsed_status = _parse_choice_strict(row_data.get('sku_status'), 'sku_status', valid_sku_statuses, case='upper')
                if parsed_status in ('VERIFIED', 'LIVE', 'REJECTED', 'ARCHIVED') and not is_privileged_reviewer:
                    raise ValueError(f"Only ADMIN or CEO may set sku_status='{parsed_status}' via bulk import.")
                updates['sku_status'] = parsed_status
            elif is_create:
                updates['sku_status'] = 'DRAFT'

            effective_status = updates.get('sku_status', existing.sku_status if existing else 'DRAFT')
            if updates.get('is_active') is True:
                if not is_privileged_reviewer:
                    raise ValueError("Only ADMIN or CEO may set is_active=TRUE via bulk import.")
                if effective_status != 'LIVE':
                    raise ValueError(f"is_active=TRUE requires sku_status='LIVE' (got '{effective_status}').")
            elif 'sku_status' in updates and updates['sku_status'] != 'LIVE':
                updates['is_active'] = False
            elif updates.get('sku_status') == 'LIVE' and 'is_active' not in updates:
                updates['is_active'] = True

            now = timezone.now()
            if 'sku_status' in updates and updates['sku_status'] != prev_status:
                new_st = updates['sku_status']
                if new_st == 'PENDING_VERIFICATION':
                    updates['submitted_by'] = actor
                    updates['submitted_at'] = now
                elif new_st == 'VERIFIED':
                    updates['verified_by'] = actor
                    updates['verified_at'] = now
                elif new_st == 'LIVE':
                    if is_create or not (existing and existing.submitted_at):
                        updates['submitted_by'] = actor
                        updates['submitted_at'] = now
                    if is_create or not (existing and existing.verified_at):
                        updates['verified_by'] = actor
                        updates['verified_at'] = now
                    updates['published_by'] = actor
                    updates['published_at'] = now
                elif new_st == 'REJECTED':
                    updates['verified_by'] = actor
                    updates['verified_at'] = now

            if 'temperature_zone' in present_cols and row_data.get('temperature_zone', '').strip():
                updates['temperature_zone'] = _parse_choice_strict(row_data.get('temperature_zone'), 'temperature_zone', valid_temp_zones, case='upper')
            elif is_create:
                updates['temperature_zone'] = 'AMBIENT'

            if 'policy_type' in present_cols and row_data.get('policy_type', '').strip():
                updates['policy_type'] = _parse_choice_strict(row_data.get('policy_type'), 'policy_type', valid_policies, case='upper')
            elif is_create:
                updates['policy_type'] = 'NON_RETURNABLE'

            if 'return_window_days' in present_cols and row_data.get('return_window_days', '').strip():
                updates['return_window_days'] = _parse_int_strict(row_data.get('return_window_days'), 'return_window_days', min_val=0)
            elif is_create:
                updates['return_window_days'] = 0

            if 'max_order_quantity' in present_cols:
                moq = row_data.get('max_order_quantity', '').strip()
                updates['max_order_quantity'] = _parse_int_strict(moq, 'max_order_quantity', min_val=1) if moq else None

            # 10. Tax, Compliance & Shelf Life (hydrate from linked FMCG Master if blank on create)
            if 'hsn_code' in present_cols:
                h_val = _clean_code_value(row_data.get('hsn_code', ''))
                if not h_val and is_create and gs1_master and gs1_master.hsn_code:
                    h_val = str(gs1_master.hsn_code).strip()
                updates['hsn_code'] = h_val[:20] if h_val else ''
            elif is_create and gs1_master and gs1_master.hsn_code:
                updates['hsn_code'] = str(gs1_master.hsn_code).strip()[:20]

            if 'gst_rate' in present_cols and row_data.get('gst_rate', '').strip():
                updates['gst_rate'] = _parse_decimal_strict(
                    row_data.get('gst_rate'), 'gst_rate', min_val=Decimal('0'), max_val=Decimal('100'), places=2
                )

            if 'country_of_origin' in present_cols:
                co = row_data.get('country_of_origin', '').strip()
                if co:
                    updates['country_of_origin'] = co[:255]
                elif is_create:
                    updates['country_of_origin'] = (gs1_master.country_of_origin[:255] if gs1_master and gs1_master.country_of_origin else 'India')
            elif is_create:
                updates['country_of_origin'] = (gs1_master.country_of_origin[:255] if gs1_master and gs1_master.country_of_origin else 'India')

            if 'shelf_life_value' in present_cols:
                slv = row_data.get('shelf_life_value', '').strip()
                if slv:
                    updates['shelf_life_value'] = _parse_int_strict(slv, 'shelf_life_value', min_val=1)
                elif is_create and gs1_master and gs1_master.shelf_life_value:
                    updates['shelf_life_value'] = gs1_master.shelf_life_value
                else:
                    updates['shelf_life_value'] = None
            elif is_create and gs1_master and gs1_master.shelf_life_value:
                updates['shelf_life_value'] = gs1_master.shelf_life_value

            if 'shelf_life_unit' in present_cols and row_data.get('shelf_life_unit', '').strip():
                updates['shelf_life_unit'] = _parse_choice_strict(row_data.get('shelf_life_unit'), 'shelf_life_unit', valid_time_units, case='lower')
            elif is_create and 'shelf_life_unit' not in updates:
                updates['shelf_life_unit'] = (gs1_master.shelf_life_unit if gs1_master and gs1_master.shelf_life_unit else 'months')

            if 'expiry_alert_value' in present_cols:
                eav = row_data.get('expiry_alert_value', '').strip()
                updates['expiry_alert_value'] = _parse_int_strict(eav, 'expiry_alert_value', min_val=1) if eav else None

            if 'expiry_alert_unit' in present_cols and row_data.get('expiry_alert_unit', '').strip():
                updates['expiry_alert_unit'] = _parse_choice_strict(row_data.get('expiry_alert_unit'), 'expiry_alert_unit', valid_time_units, case='lower')
            elif is_create and 'expiry_alert_unit' not in updates:
                updates['expiry_alert_unit'] = 'days'

            # 11. Text & internal retail classification fields
            if 'description' in present_cols:
                desc_val = row_data.get('description', '').strip()
                if not desc_val and is_create and gs1_master and gs1_master.description:
                    desc_val = gs1_master.description
                updates['description'] = desc_val
            elif is_create and gs1_master and gs1_master.description:
                updates['description'] = gs1_master.description

            if 'search_keywords' in present_cols:
                kw_val = row_data.get('search_keywords', '').strip()
                if not kw_val and is_create and fmcg_defaults.get('search_keywords'):
                    kw_val = fmcg_defaults['search_keywords']
                updates['search_keywords'] = kw_val
            elif is_create and fmcg_defaults.get('search_keywords'):
                updates['search_keywords'] = fmcg_defaults['search_keywords']

            if 'allergens' in present_cols:
                al_val = row_data.get('allergens', '').strip()[:255]
                if not al_val and is_create and fmcg_defaults.get('allergens'):
                    al_val = fmcg_defaults['allergens']
                updates['allergens'] = al_val
            elif is_create and fmcg_defaults.get('allergens'):
                updates['allergens'] = fmcg_defaults['allergens']

            if 'department' in present_cols:
                updates['department'] = row_data.get('department', '').strip()[:100]

            if 'tags' in present_cols:
                raw_tags = row_data.get('tags', '').strip()
                if not raw_tags:
                    updates['tags'] = []
                elif raw_tags.startswith('['):
                    try:
                        parsed_tags = json.loads(raw_tags)
                    except (json.JSONDecodeError, TypeError) as exc:
                        raise ValueError(f"tags has invalid JSON list syntax: {exc}") from exc
                    if not isinstance(parsed_tags, list):
                        raise ValueError("tags JSON must be a list of strings.")
                    updates['tags'] = [str(t).strip() for t in parsed_tags if str(t).strip()]
                else:
                    updates['tags'] = [t.strip() for t in re.split(r'[,\n;]+', raw_tags) if t.strip()]

            # 12. Nutrition & Variant fields (auto-hydrate blank values on create from FMCG Master)
            if 'nutrition_facts' in present_cols:
                nf_raw = row_data.get('nutrition_facts', '').strip()
                if nf_raw:
                    updates['nutrition_facts'] = _parse_dict_cell(nf_raw, 'nutrition_facts')
                elif is_create and fmcg_defaults.get('nutrition_facts'):
                    updates['nutrition_facts'] = dict(fmcg_defaults['nutrition_facts'])
                else:
                    updates['nutrition_facts'] = {}
            elif is_create and fmcg_defaults.get('nutrition_facts'):
                updates['nutrition_facts'] = dict(fmcg_defaults['nutrition_facts'])

            if 'variant_group' in present_cols:
                vg = row_data.get('variant_group', '').strip()
                updates['variant_group'] = vg[:100] if vg else None

            if 'variant_label' in present_cols:
                vl = row_data.get('variant_label', '').strip()
                if not vl and is_create and fmcg_defaults.get('variant_label'):
                    vl = fmcg_defaults['variant_label']
                updates['variant_label'] = vl[:100] if vl else None
            elif is_create and fmcg_defaults.get('variant_label'):
                updates['variant_label'] = fmcg_defaults['variant_label'][:100]

            if 'variant_type' in present_cols and row_data.get('variant_type', '').strip():
                updates['variant_type'] = _parse_choice_strict(row_data.get('variant_type'), 'variant_type', valid_variant_types, case='upper')
            elif is_create and 'variant_type' not in updates:
                updates['variant_type'] = 'PACK_SIZE'

            if 'variant_attributes' in present_cols:
                va_raw = row_data.get('variant_attributes', '').strip()
                updates['variant_attributes'] = _parse_dict_cell(va_raw, 'variant_attributes') if va_raw else {}

            # 13. Highlights (SAFE MERGE into existing highlights + full FMCG seeding on create)
            has_hl_cols = any(c.startswith('highlight_') for c in present_cols) or ('custom_highlights' in present_cols)
            parsed_hl_delta = {}
            if has_hl_cols:
                for key, val in row_data.items():
                    if key.startswith('highlight_') and val:
                        hk = key[len('highlight_'):].strip()
                        if hk:
                            parsed_hl_delta[hk] = val
                custom_raw = row_data.get('custom_highlights', '').strip()
                if custom_raw:
                    parsed_hl_delta.update(_parse_dict_cell(custom_raw, 'custom_highlights'))

            if has_hl_cols or (is_create and gs1_master):
                base_hl = dict(existing.highlights) if (existing and isinstance(existing.highlights, dict)) else {}
                if is_create and fmcg_defaults.get('highlights'):
                    for hk_def, hv_def in fmcg_defaults['highlights'].items():
                        base_hl.setdefault(hk_def, hv_def)
                if not is_create:
                    for key in present_cols:
                        if key.startswith('highlight_'):
                            hk = key[len('highlight_'):].strip()
                            if not row_data.get(key, '').strip():
                                base_hl.pop(hk, None)
                base_hl.update(parsed_hl_delta)
                updates['highlights'] = base_hl

            # 14. FSSAI (hydrate from linked FMCG Master if blank on create)
            if 'fssai_license' in present_cols:
                f_val = _clean_code_value(row_data.get('fssai_license', ''))
                if not f_val and is_create and gs1_master and gs1_master.fssai_license:
                    f_val = str(gs1_master.fssai_license).strip()
                updates['fssai_license'] = f_val[:50] if f_val else (parsed_hl_delta.get('fssai_license') or None)
            elif is_create:
                if parsed_hl_delta.get('fssai_license'):
                    updates['fssai_license'] = str(parsed_hl_delta.get('fssai_license'))[:50]
                elif gs1_master and gs1_master.fssai_license:
                    updates['fssai_license'] = str(gs1_master.fssai_license).strip()[:50]

            # 15. Store-level retail pricing & inventory config
            raw_purchase = row_data.get('purchase_price', '').strip() if 'purchase_price' in present_cols else ''
            parsed_purchase = _parse_decimal_strict(raw_purchase, 'purchase_price', min_val=Decimal('0'), places=2) if raw_purchase else None

            raw_selling = row_data.get('selling_price', '').strip() if 'selling_price' in present_cols else ''
            parsed_selling = _parse_decimal_strict(raw_selling, 'selling_price', min_val=Decimal('0'), places=2) if raw_selling else None

            effective_mrp = updates.get('mrp', existing.mrp if existing else Decimal('0.00'))
            if parsed_selling is not None and effective_mrp and effective_mrp > 0 and parsed_selling > effective_mrp:
                raise ValueError(f"selling_price ({parsed_selling}) cannot exceed MRP ({effective_mrp}).")

            parsed_stock_unit = row_data.get('stock_unit', '').strip()[:30] if 'stock_unit' in present_cols else None
            raw_reorder = row_data.get('reorder_level', '').strip() if 'reorder_level' in present_cols else ''
            parsed_reorder = _parse_int_strict(raw_reorder, 'reorder_level', min_val=0) if raw_reorder else None

            # 16. Atomic Row Save + SKUAuditLog + StoreProduct Sync + Optional Image
            with transaction.atomic():
                if is_create:
                    product = Product.objects.create(barcode=barcode, **updates)
                    created_count += 1
                    SKUAuditLog.objects.create(
                        product=product,
                        action='CREATED',
                        from_status='',
                        to_status=product.sku_status,
                        performed_by=actor,
                        notes='Bulk SKU import create',
                    )
                else:
                    for field, val in updates.items():
                        setattr(existing, field, val)
                    existing.save()
                    product = existing
                    updated_count += 1
                    if product.sku_status != prev_status:
                        SKUAuditLog.objects.create(
                            product=product,
                            action=product.sku_status,
                            from_status=prev_status,
                            to_status=product.sku_status,
                            performed_by=actor,
                            notes='Bulk SKU import status update',
                        )

                img_url = row_data.get('image_url', '').strip() if 'image_url' in present_cols else ''
                if not img_url and is_create and gs1_master:
                    img_url = fmcg_defaults.get('image_url') or ''
                if img_url and not product.image_primary:
                    img_warn = _attach_product_image_from_url(product, img_url)
                    if img_warn:
                        warnings.append({'row': row_num, 'barcode': barcode, 'reason': img_warn})

                desired_sp_active = (product.sku_status == 'LIVE' and bool(product.is_active))
                default_sp_price = (
                    parsed_selling
                    if parsed_selling is not None
                    else (product.mrp if product.mrp is not None else Decimal('0.00'))
                )

                for st in stores_to_sync:
                    sp, sp_created = StoreProduct.objects.get_or_create(
                        store=st,
                        product=product,
                        defaults={
                            'price': default_sp_price,
                            'purchase_price': parsed_purchase,
                            'stock_unit': parsed_stock_unit or '',
                            'reorder_level': parsed_reorder if parsed_reorder is not None else 5,
                            'is_active': desired_sp_active,
                            'is_recommended': bool(is_rec_val) if is_rec_val is not None else False,
                        },
                    )
                    if not sp_created:
                        update_fields = []
                        if parsed_selling is not None:
                            if sp.price != parsed_selling:
                                sp.price = parsed_selling
                                update_fields.append('price')
                        elif product.mrp and product.mrp > 0 and sp.price > product.mrp:
                            sp.price = product.mrp
                            update_fields.append('price')

                        if 'purchase_price' in present_cols and raw_purchase and sp.purchase_price != parsed_purchase:
                            sp.purchase_price = parsed_purchase
                            update_fields.append('purchase_price')

                        if 'stock_unit' in present_cols and parsed_stock_unit and sp.stock_unit != parsed_stock_unit:
                            sp.stock_unit = parsed_stock_unit
                            update_fields.append('stock_unit')

                        if 'reorder_level' in present_cols and parsed_reorder is not None and sp.reorder_level != parsed_reorder:
                            sp.reorder_level = parsed_reorder
                            update_fields.append('reorder_level')

                        if not desired_sp_active and sp.is_active:
                            sp.is_active = False
                            update_fields.append('is_active')
                        elif desired_sp_active and ('sku_status' in updates or 'is_active' in updates) and not sp.is_active:
                            sp.is_active = True
                            update_fields.append('is_active')

                        if is_rec_val is not None and sp.is_recommended != is_rec_val:
                            sp.is_recommended = is_rec_val
                            update_fields.append('is_recommended')

                        if update_fields:
                            sp.save(update_fields=update_fields)

            if getattr(product, 'is_loose_item', False) and not getattr(product, 'parent_product_id', None):
                updated_loose_parents.add(product.id)
                if is_create:
                    created_loose_parents.add(product.id)

            if parent_code:
                pending_parent_links.append((row_num, product.id, barcode, parent_code))

            if 'substitute_barcodes' in present_cols:
                sub_raw = row_data.get('substitute_barcodes', '').strip()
                pending_substitute_links.append((row_num, product.id, barcode, sub_raw))

        except Exception as exc:
            skipped_errors.append({'row': row_num, 'barcode': barcode, 'reason': str(exc)})
            continue

    # Pass 2: Resolve deferred parent_barcode links via Product.save() so variant_group syncs
    for row_num, child_id, child_barcode, p_code in pending_parent_links:
        parent_obj = Product.objects.filter(Q(barcode=p_code) | Q(sku=p_code)).first()
        child_obj = Product.objects.filter(id=child_id).first()
        if not parent_obj:
            warnings.append({'row': row_num, 'barcode': child_barcode, 'reason': f"parent_barcode '{p_code}' was not found."})
            continue
        if child_obj and parent_obj.id != child_obj.id:
            child_obj.parent_product = parent_obj
            child_obj.save()
            updated_loose_parents.add(parent_obj.id)

    # Pass 2B: Resolve substitute_barcodes M2M
    for row_num, prod_id, prod_barcode, sub_raw in pending_substitute_links:
        prod_obj = Product.objects.filter(id=prod_id).first()
        if not prod_obj:
            continue
        if not sub_raw:
            prod_obj.substitutes.clear()
            continue
        codes = [_clean_code_value(c) for c in re.split(r'[,\n;]+', sub_raw) if _clean_code_value(c)]
        sub_objs = list(Product.objects.filter(barcode__in=codes).exclude(id=prod_obj.id))
        found_codes = {s.barcode for s in sub_objs}
        missing = [c for c in codes if c not in found_codes]
        if missing:
            warnings.append({'row': row_num, 'barcode': prod_barcode, 'reason': f"Substitute barcode(s) not found: {', '.join(missing)}"})
        prod_obj.substitutes.set(sub_objs)

    # Pass 3: Propagate MRP or auto-generate loose variants atomically
    if updated_loose_parents:
        for p_id in updated_loose_parents:
            parent_obj = Product.objects.filter(id=p_id).first()
            if parent_obj and not parent_obj.parent_product_id:
                if parent_obj.variants.exists():
                    propagate_parent_mrp_to_variants(parent_obj)
                elif p_id in created_loose_parents:
                    _auto_generate_loose_variants_for_parent(parent_obj, stores_to_sync)

    return {
        'status': 'Import complete',
        'created': created_count,
        'updated': updated_count,
        'skipped': len(skipped_errors),
        'warnings': warnings,
        'errors': skipped_errors,
    }
