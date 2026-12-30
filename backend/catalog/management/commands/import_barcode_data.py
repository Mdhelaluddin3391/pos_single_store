"""Import local GS1 barcode JSON and product images into local FMCG Master and Store SKUs."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import os
import re

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from catalog.gs1_providers import GS1ValidationError, validate_gtin
from catalog.gs1_service import save_or_update_fmcg_from_provider
from catalog.models import Brand, Category, GS1MasterProduct, Product


CATEGORY_FALLBACK_MAP = {
    'baby care': ['Baby Diapers & Wipes', 'Baby Products'],
    'beverages': ['Cold Drinks & Juices', 'Tea, Coffee & More'],
    'health care': ['Health & Wellness', 'Beauty & Personal Care'],
    'personal care': ['Beauty & Personal Care', 'Bath & Body'],
    'food': ['Packaged Food', 'Grocery'],
    'household': ['Home Utilities & Essentials', 'Household Essentials'],
}


def normalize_barcode_candidates(raw_gtin: str) -> tuple[str, list[str]]:
    """Return canonical GTIN (stripping GS1-14/EAN-8 leading padding) plus lookup candidates."""
    cleaned = re.sub(r'\s+', '', str(raw_gtin or '').strip())
    if not cleaned:
        raise GS1ValidationError("Empty GTIN.")
    validate_gtin(cleaned)

    stripped = cleaned.lstrip('0') or cleaned
    candidates = []
    extra = [stripped]
    if len(cleaned) == 14 and cleaned.startswith('0'):
        extra.append(cleaned[1:])
    if len(stripped) < 13:
        extra.append(stripped.zfill(13))
    extra.append(cleaned)
    for candidate in extra:
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    canonical = stripped if len(stripped) in (8, 12, 13) else cleaned
    return canonical, candidates


def parse_net_content(raw_value: str, product_name: str = '') -> tuple[Decimal | None, str]:
    """Parse strings like '57 g', '2250 mL', '0.011 Kg', or '6 each' into (qty, unit)."""
    text = str(raw_value or '').strip()
    if not text:
        return None, ''

    match = re.match(r'^(\d+(?:\.\d+)?)\s*([a-zA-Z]+)?$', text)
    if not match:
        return None, ''

    try:
        qty = Decimal(match.group(1))
    except InvalidOperation:
        return None, ''

    raw_unit = (match.group(2) or '').strip().lower()
    if raw_unit == 'each':
        raw_unit = 'pcs'
    unit = Product.normalize_unit(raw_unit, product_name) if raw_unit else ''
    return qty, unit


def _parse_mrp(raw_mrp) -> Decimal | None:
    if isinstance(raw_mrp, dict):
        raw_mrp = raw_mrp.get('amount')
    if raw_mrp in (None, ''):
        return None
    try:
        val = Decimal(str(raw_mrp))
        return val if val >= 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _clean_text(val) -> str:
    return str(val or '').strip()


def build_fmcg_normalized_payload(
    item: dict,
    canonical_gtin: str,
    existing_product: Product | None = None,
) -> dict:
    """Convert one barcode_data.json record into gs1_service normalized payload."""
    name = _clean_text(item.get('product_name'))
    if not name and existing_product:
        name = existing_product.name
    if not name:
        company = _clean_text(item.get('company_name'))
        name = f"{company} ({canonical_gtin})" if company else f"Product {canonical_gtin}"

    net_qty, unit = parse_net_content(item.get('net_content'), name)
    mrp_val = _parse_mrp(item.get('mrp'))
    category_txt = _clean_text(item.get('category'))
    is_food = True if category_txt.lower() in ('food', 'beverages') else None

    sections = []
    company_sec = {
        k: v
        for k, v in {
            'Company Name': _clean_text(item.get('company_name')),
            'Brand Name': _clean_text(item.get('brand_name')),
            'Registered Address': _clean_text(item.get('company_address')),
            'Country of Origin': _clean_text(item.get('country_of_origin')),
        }.items()
        if v
    }
    if company_sec:
        sections.append({
            'section_key': 'company_details',
            'section_name': 'Company Details',
            'section_order': 1,
            'section_data': company_sec,
        })

    product_sec = {
        k: v
        for k, v in {
            'GTIN': canonical_gtin,
            'Product Name': _clean_text(item.get('product_name')) or name,
            'Description': _clean_text(item.get('product_description')),
            'GS1 Category': category_txt,
            'GS1 Subcategory': _clean_text(item.get('sub_category')),
            'Packaging Type': _clean_text(item.get('packaging_type')),
            'Net Content': _clean_text(item.get('net_content')),
            'MRP': f"Rs. {mrp_val}" if mrp_val is not None else '',
            'Source URL': _clean_text(item.get('source_url')),
        }.items()
        if v
    }
    if product_sec:
        sections.append({
            'section_key': 'product_information',
            'section_name': 'Product Information',
            'section_order': 2,
            'section_data': product_sec,
        })

    care_sec = {
        k: v
        for k, v in {
            'Contact Person': _clean_text(item.get('contact_person')),
            'Customer Care Phone': _clean_text(item.get('customer_care_phone')),
            'Customer Care Email': _clean_text(item.get('customer_care_email')),
            'Customer Care Address': _clean_text(item.get('customer_care_address')),
        }.items()
        if v
    }
    if care_sec:
        sections.append({
            'section_key': 'customer_care',
            'section_name': 'Customer Care',
            'section_order': 3,
            'section_data': care_sec,
        })

    return {
        'gtin': canonical_gtin,
        'name': name[:255],
        'brand_name': _clean_text(item.get('brand_name')) or None,
        'gs1_category': category_txt or None,
        'gs1_subcategory': _clean_text(item.get('sub_category')) or None,
        'manufacturer': _clean_text(item.get('company_name')) or None,
        'packaging_type': _clean_text(item.get('packaging_type')) or None,
        'mrp': mrp_val,
        'net_quantity': net_qty,
        'unit': unit,
        'is_veg': None,
        'is_food': is_food,
        'fssai_license': None,
        'hsn_code': None,
        'country_of_origin': _clean_text(item.get('country_of_origin')),
        'description': _clean_text(item.get('product_description')),
        'ingredients': '',
        'product_url': _clean_text(item.get('source_url')) or None,
        'primary_image': None,
        'image_urls': [],
        'source': 'GS1_DATAKART',
        'source_verification_status': 'GS1_VERIFIED' if item.get('verified') else 'UNVERIFIED',
        'sections': sections,
        'raw_response': item,
    }


def _resolve_local_image_path(item: dict, images_dir: str) -> str | None:
    rel = _clean_text(item.get('image_file'))
    if not rel or not images_dir:
        return None
    candidate = os.path.join(images_dir, rel)
    if os.path.isfile(candidate):
        return candidate
    basename_candidate = os.path.join(images_dir, 'images', os.path.basename(rel))
    if os.path.isfile(basename_candidate):
        return basename_candidate
    return None


def _attach_image_if_missing(product: Product, item: dict, images_dir: str, dry_run: bool = False) -> bool:
    if product.image_primary and _clean_text(product.image_primary.name):
        return False
    img_path = _resolve_local_image_path(item, images_dir)
    if not img_path:
        return False
    with open(img_path, 'rb') as handle:
        raw_bytes = handle.read()
    if not raw_bytes:
        return False
    if not dry_run:
        product.image_primary = SimpleUploadedFile(os.path.basename(img_path), raw_bytes)
    return True


def _resolve_fallback_category(gs1_category: str) -> Category | None:
    for name in CATEGORY_FALLBACK_MAP.get(_clean_text(gs1_category).lower(), []):
        cat = Category.objects.filter(name__iexact=name).first()
        if cat:
            return cat
    if gs1_category:
        return Category.objects.filter(name__icontains=gs1_category).first()
    return None


def enrich_existing_product(
    product: Product,
    item: dict,
    gs1_obj: GS1MasterProduct | None,
    images_dir: str,
    dry_run: bool = False,
) -> dict:
    """Enrich missing SKU fields and attach GS1 record without clobbering curated data."""
    flags = {
        'gs1_linked': False,
        'images_added': False,
        'descriptions_filled': False,
        'brands_filled': False,
        'mrp_filled': False,
        'highlights_enriched': False,
    }
    changed = False

    if gs1_obj and product.gs1_record_id != gs1_obj.id:
        product.gs1_record = gs1_obj
        flags['gs1_linked'] = True
        changed = True

    brand_name = _clean_text(item.get('brand_name'))
    if not product.brand_id and brand_name:
        brand_obj, _ = Brand.objects.get_or_create(name=brand_name[:100])
        product.brand = brand_obj
        flags['brands_filled'] = True
        changed = True

    desc_val = _clean_text(item.get('product_description')) or _clean_text(item.get('product_name'))
    if not _clean_text(product.description) and desc_val:
        product.description = desc_val
        flags['descriptions_filled'] = True
        changed = True

    origin_val = _clean_text(item.get('country_of_origin'))
    if not _clean_text(product.country_of_origin) and origin_val:
        product.country_of_origin = origin_val
        changed = True

    mrp_val = _parse_mrp(item.get('mrp'))
    if (product.mrp is None or product.mrp == 0) and mrp_val and mrp_val > 0:
        product.mrp = mrp_val
        flags['mrp_filled'] = True
        changed = True

    net_qty, unit = parse_net_content(item.get('net_content'), product.name)
    if (product.net_quantity is None or product.net_quantity == 0) and net_qty and net_qty > 0:
        product.net_quantity = net_qty
        if unit:
            product.unit = unit
        changed = True

    highlights = dict(product.highlights) if isinstance(product.highlights, dict) else {}
    gs1_highlights = {
        'manufacturer': _clean_text(item.get('company_name')),
        'packaging_type': _clean_text(item.get('packaging_type')),
        'net_content': _clean_text(item.get('net_content')),
        'customer_care_phone': _clean_text(item.get('customer_care_phone')),
        'customer_care_email': _clean_text(item.get('customer_care_email')),
        'customer_care_address': _clean_text(item.get('customer_care_address')),
        'gs1_source_url': _clean_text(item.get('source_url')),
    }
    hl_changed = False
    for key, val in gs1_highlights.items():
        if val and not _clean_text(highlights.get(key)):
            highlights[key] = val
            hl_changed = True
    if hl_changed:
        product.highlights = highlights
        flags['highlights_enriched'] = True
        changed = True

    if _attach_image_if_missing(product, item, images_dir, dry_run=dry_run):
        flags['images_added'] = True
        changed = True

    if changed and not dry_run:
        product.save()

    return flags


class Command(BaseCommand):
    help = "Import local GS1 barcode JSON and images into GS1MasterProduct and enrich Store Product SKUs."

    def add_arguments(self, parser):
        parser.add_argument('--json', required=True, help='Path to barcode_data.json')
        parser.add_argument('--images-dir', default='', help='Base folder containing images/ directory')
        parser.add_argument(
            '--create-drafts',
            action='store_true',
            help='Create inactive DRAFT Product SKUs for found JSON items missing from catalog_product',
        )
        parser.add_argument('--dry-run', action='store_true', help='Validate and summarize without committing DB changes')

    def handle(self, *args, **options):
        json_path = options['json']
        if not os.path.isfile(json_path):
            raise CommandError(f"JSON file not found: {json_path}")

        images_dir = options['images_dir'] or os.path.dirname(os.path.abspath(json_path))
        create_drafts = bool(options['create_drafts'])
        dry_run = bool(options['dry_run'])

        with open(json_path, 'r', encoding='utf-8') as handle:
            records = json.load(handle)
        if not isinstance(records, list):
            raise CommandError("Expected a JSON list of barcode objects.")

        stats = {
            'total_records': len(records),
            'gs1_created': 0,
            'gs1_updated': 0,
            'skus_matched': 0,
            'gs1_linked': 0,
            'images_added': 0,
            'descriptions_filled': 0,
            'brands_filled': 0,
            'mrp_filled': 0,
            'highlights_enriched': 0,
            'drafts_created': 0,
            'skipped_not_found': 0,
        }

        with transaction.atomic():
            for item in records:
                if not isinstance(item, dict):
                    continue
                try:
                    canonical_gtin, candidates = normalize_barcode_candidates(item.get('gtin'))
                except GS1ValidationError:
                    continue

                product = Product.objects.filter(
                    Q(barcode__in=candidates) | Q(sku__in=candidates)
                ).first()
                lookup_status = _clean_text(item.get('lookup_status')).lower()

                gs1_obj = None
                if lookup_status == 'found' or item.get('product_name') or item.get('company_name'):
                    normalized = build_fmcg_normalized_payload(item, canonical_gtin, existing_product=product)
                    gs1_obj, created, _, _ = save_or_update_fmcg_from_provider(
                        normalized,
                        create_source_record=True,
                    )
                    gs1_obj.sections.filter(section_key='packaging_and_source').delete()
                    if created:
                        stats['gs1_created'] += 1
                    else:
                        stats['gs1_updated'] += 1
                else:
                    stats['skipped_not_found'] += 1

                if product:
                    stats['skus_matched'] += 1
                    if gs1_obj is not None:
                        res = enrich_existing_product(product, item, gs1_obj, images_dir, dry_run=dry_run)
                        for k, v in res.items():
                            if v:
                                stats[k] += 1
                elif create_drafts and _clean_text(item.get('product_name')):
                    cat = _resolve_fallback_category(_clean_text(item.get('category')))
                    if cat:
                        brand_obj = None
                        bname = _clean_text(item.get('brand_name'))
                        if bname:
                            brand_obj, _ = Brand.objects.get_or_create(name=bname[:100])
                        net_qty, unit = parse_net_content(item.get('net_content'), _clean_text(item.get('product_name')))
                        draft = Product(
                            gs1_record=gs1_obj,
                            category=cat,
                            brand=brand_obj,
                            name=_clean_text(item.get('product_name'))[:200],
                            description=_clean_text(item.get('product_description')) or _clean_text(item.get('product_name')),
                            mrp=_parse_mrp(item.get('mrp')) or Decimal('0.00'),
                            net_quantity=net_qty or Decimal('1.00'),
                            unit=unit or 'pcs',
                            country_of_origin=_clean_text(item.get('country_of_origin')) or 'India',
                            is_food=(_clean_text(item.get('category')).lower() in ('food', 'beverages')),
                            barcode=canonical_gtin,
                            sku=canonical_gtin,
                            sku_status='DRAFT',
                            is_active=False,
                        )
                        _attach_image_if_missing(draft, item, images_dir, dry_run=dry_run)
                        if not dry_run:
                            draft.save()
                        stats['drafts_created'] += 1

            if dry_run:
                transaction.set_rollback(True)

        mode_label = "[DRY-RUN] " if dry_run else ""
        self.stdout.write(self.style.SUCCESS(f"{mode_label}Import Summary: {json.dumps(stats, indent=2)}"))
