"""
FMCG Master & GS1 Data Service Layer.

Handles:
- Authorized GS1 provider preview lookups (without mutating local state)
- Saving & updating GS1MasterProduct / FMCGMasterProduct records with dynamic sections
- Append-only FMCGSourceRecord import history & diff tracking
- Protecting MANUAL admin edits from silent overwrite on GS1 re-sync
- Safe explicit SKU onboarding helpers requiring manual existing Store Category selection
  (NEVER auto-creating Store Category rows or SKUs during FMCG Master ingestion)
"""

from decimal import Decimal
import copy
import logging
import os
import re
from urllib.parse import urlparse

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
import requests

from catalog.gs1_providers import (
    GS1ConfigurationError,
    GS1NotFoundError,
    GS1ProviderError,
    GS1ValidationError,
    resolve_gs1_provider,
    validate_gtin,
)
from catalog.models import (
    Brand,
    Category,
    FMCGProductSection,
    FMCGSourceRecord,
    GS1MasterProduct,
    Product,
    ProductGalleryImage,
    SKUAuditLog,
    StoreProduct,
)

logger = logging.getLogger(__name__)


from catalog.gs1_sample_fixtures import VERIFIED_FMCG_DIRECTORY


CORE_TRACKED_FIELDS = [
    'name',
    'brand_name',
    'gs1_category',
    'gs1_subcategory',
    'manufacturer',
    'packaging_type',
    'mrp',
    'net_quantity',
    'unit',
    'is_veg',
    'is_food',
    'fssai_license',
    'hsn_code',
    'country_of_origin',
    'description',
    'ingredients',
    'shelf_life_value',
    'shelf_life_unit',
    'product_url',
    'primary_image',
    'image_urls',
]


def _normalize_comparable(value):
    if isinstance(value, Decimal):
        return str(value.normalize())
    return value


def _format_decimal_clean(value) -> str:
    if value in (None, ''):
        return ''
    try:
        text = f"{Decimal(str(value)):f}"
        if '.' in text:
            text = text.rstrip('0').rstrip('.')
        return text
    except Exception:
        return str(value).strip()


def serialize_fmcg_sections(master: GS1MasterProduct) -> list:
    """Return non-empty ordered sections for an FMCG Master record."""
    result = []
    for sec in master.sections.all().order_by('section_order', 'id'):
        if sec.section_data:
            result.append({
                'id': sec.id,
                'section_key': sec.section_key,
                'section_name': sec.section_name,
                'section_order': sec.section_order,
                'section_data': sec.section_data,
                'data_source': sec.data_source,
                'field_sources': sec.field_sources or {},
                'updated_at': sec.updated_at.isoformat() if sec.updated_at else None,
            })
    return result


def extract_sku_defaults_from_fmcg(master: GS1MasterProduct) -> dict:
    """
    Single shared mapper converting an FMCG Master (`GS1MasterProduct`) and its
    `FMCGProductSection` rows into clean, non-prefixed SKU prefill/hydration defaults.
    Used identically by API lookup, AdminProductSerializer, onboard helpers, and bulk SKU import.
    """
    if not master:
        return {}

    sections = serialize_fmcg_sections(master)
    nutrition_facts = {}
    allergens = ''
    storage_instruction = ''
    packer_details = ''
    customer_care_parts = []
    customer_care_direct = ''
    gross_weight = ''
    dimensions = ''
    section_ingredients = ''
    extra_highlights = {}

    non_nutrient_keys = {
        'ingredients', 'ingredient', 'allergens', 'allergen_info', 'allergen_information',
        'allergy_advice', 'vegetarian_status', 'dietary_preference', 'is_veg',
        'disclaimer', 'notes', 'note',
    }

    for sec in sections:
        s_key = str(sec.get('section_key') or '').lower()
        s_data = sec.get('section_data') or {}
        if not isinstance(s_data, dict):
            continue
        is_nutrition_sec = ('nutrit' in s_key)

        for raw_k, raw_v in s_data.items():
            if raw_v in (None, '', [], {}):
                continue
            norm_k = re.sub(r'[^a-z0-9]+', '_', str(raw_k).lower()).strip('_')

            if isinstance(raw_v, dict):
                if is_nutrition_sec or norm_k in ('nutritional_facts', 'nutrition_facts', 'nutrition', 'nutrition_information'):
                    for nk, nv in raw_v.items():
                        if nv not in (None, ''):
                            nutrition_facts[str(nk).strip()] = str(nv).strip() if not isinstance(nv, (int, float)) else nv
                else:
                    extra_highlights[str(raw_k).strip()] = ', '.join(
                        f"{sub_k}: {sub_v}" for sub_k, sub_v in raw_v.items() if sub_v not in (None, '')
                    )
                continue

            val_str = str(raw_v).strip()
            if not val_str:
                continue

            if is_nutrition_sec and norm_k not in non_nutrient_keys:
                nutrition_facts[str(raw_k).strip()] = raw_v if isinstance(raw_v, (int, float)) else val_str

            if not allergens and norm_k in ('allergens', 'allergen_info', 'allergen_information', 'allergy_advice', 'contains_allergens'):
                allergens = val_str[:255]
            elif not section_ingredients and norm_k in ('ingredients', 'ingredient'):
                section_ingredients = val_str
            elif not storage_instruction and norm_k in ('storage_instructions', 'storage_instruction', 'storage', 'storage_condition', 'storage_conditions'):
                storage_instruction = val_str
            elif not packer_details and norm_k in ('packer_details', 'packer', 'packed_by', 'registered_address', 'marketer', 'marketer_address'):
                packer_details = val_str
            elif not customer_care_direct and norm_k in ('customer_care', 'customer_care_details'):
                customer_care_direct = val_str
            elif norm_k in ('customer_care_address', 'toll_free_helpline', 'helpline', 'email', 'customer_care_email', 'customer_care_phone'):
                customer_care_parts.append(f"{raw_k}: {val_str}")
            elif not gross_weight and norm_k == 'gross_weight':
                gross_weight = val_str
            elif not dimensions and norm_k in ('dimensions', 'package_dimensions'):
                dimensions = val_str

    raw_data = master.raw_data if isinstance(master.raw_data, dict) else {}
    if not allergens and raw_data.get('allergens'):
        allergens = str(raw_data.get('allergens')).strip()[:255]
    if not nutrition_facts and isinstance(raw_data.get('nutrition_facts'), dict):
        nutrition_facts = dict(raw_data.get('nutrition_facts'))

    customer_care = customer_care_direct or ' | '.join(customer_care_parts)
    resolved_ingredients = (master.ingredients or section_ingredients or '').strip()
    norm_unit = Product.normalize_unit(master.unit or '', master.name or '')[:20]

    highlights = {}
    if master.is_veg is True:
        highlights['dietary_preference'] = 'Veg'
    elif master.is_veg is False:
        highlights['dietary_preference'] = 'Non-Veg'
    if master.fssai_license:
        highlights['fssai_license'] = str(master.fssai_license).strip()
    if resolved_ingredients:
        highlights['ingredients'] = resolved_ingredients
    if master.shelf_life_value:
        highlights['shelf_life'] = f"{master.shelf_life_value} {master.shelf_life_unit or 'months'}"
    if storage_instruction:
        highlights['storage_instruction'] = storage_instruction
    qty_clean = _format_decimal_clean(master.net_quantity)
    if qty_clean and norm_unit:
        highlights['net_weight'] = f"{qty_clean} {norm_unit}".strip()
    if master.country_of_origin:
        highlights['country_of_origin'] = str(master.country_of_origin).strip()
    if master.manufacturer:
        highlights['manufacturer'] = str(master.manufacturer).strip()
    if master.packaging_type:
        highlights['packaging_type'] = str(master.packaging_type).strip()
    if gross_weight:
        highlights['gross_weight'] = gross_weight
    if dimensions:
        highlights['dimensions'] = dimensions
    if packer_details:
        highlights['packer_details'] = packer_details
    if customer_care:
        highlights['customer_care'] = customer_care
    if allergens:
        highlights['allergen_info'] = allergens

    variant_label = f"{qty_clean} {norm_unit}".strip()[:100] if (qty_clean and qty_clean != '0' and norm_unit) else ''

    kw_seen = set()
    kw_tokens = []
    for cand in (master.name, master.brand_name, master.gs1_subcategory, master.gs1_category):
        clean_cand = str(cand or '').strip().lower()
        if clean_cand and clean_cand not in kw_seen:
            kw_seen.add(clean_cand)
            kw_tokens.append(clean_cand)
    search_keywords = ', '.join(kw_tokens)

    image_urls = [str(u).strip() for u in (master.image_urls or []) if str(u or '').strip()]
    primary_image = str(master.primary_image or '').strip() or (image_urls[0] if image_urls else '')

    return {
        'gs1_record_id': master.id,
        'gtin': master.gtin,
        'barcode': master.gtin,
        'sku': master.gtin,
        'name': (master.name or '').strip(),
        'description': (master.description or '').strip(),
        'brand_name': (master.brand_name or '').strip(),
        'mrp': float(master.mrp) if master.mrp is not None else 0.0,
        'mrp_str': str(master.mrp) if master.mrp is not None else '0.00',
        'net_quantity': float(master.net_quantity) if master.net_quantity is not None else 1.0,
        'net_quantity_str': str(master.net_quantity) if master.net_quantity is not None else '1.00',
        'unit': norm_unit,
        'is_veg': bool(master.is_veg) if master.is_veg is not None else (False if master.is_food else True),
        'is_food': bool(master.is_food) if master.is_food is not None else False,
        'fssai_license': (master.fssai_license or '').strip(),
        'hsn_code': (master.hsn_code or '').strip(),
        'country_of_origin': (master.country_of_origin or 'India').strip(),
        'shelf_life_value': master.shelf_life_value,
        'shelf_life_unit': master.shelf_life_unit or 'months',
        'ingredients': resolved_ingredients,
        'manufacturer': (master.manufacturer or '').strip(),
        'packaging_type': (master.packaging_type or '').strip(),
        'allergens': allergens,
        'nutrition_facts': nutrition_facts,
        'highlights': highlights,
        'variant_label': variant_label,
        'search_keywords': search_keywords,
        'storage_instruction': storage_instruction,
        'packer_details': packer_details,
        'customer_care': customer_care,
        'gross_weight': gross_weight,
        'dimensions': dimensions,
        'image_url': primary_image,
        'image_urls': image_urls,
        'gs1_category': (master.gs1_category or master.category_name or '').strip(),
        'gs1_subcategory': (master.gs1_subcategory or '').strip(),
        'sections': sections,
    }


def download_image_as_content_file(url: str, prefix: str = 'gs1_', timeout: int = 8):
    """Safely download remote image URL into a Django ContentFile."""
    clean_url = str(url or '').strip()
    if not clean_url or not clean_url.startswith(('http://', 'https://')):
        return None
    try:
        resp = requests.get(clean_url, timeout=timeout, headers={'User-Agent': 'ExiDash-Catalog/1.0'})
        if resp.status_code != 200 or not resp.content:
            return None
        parsed = urlparse(clean_url)
        ext = os.path.splitext(parsed.path)[1].lower() or '.jpg'
        if ext not in ('.jpg', '.jpeg', '.png', '.webp'):
            ext = '.jpg'
        filename = f"{prefix}{re.sub(r'[^a-zA-Z0-9]', '', clean_url[-16:])}{ext}"
        return ContentFile(resp.content, name=filename)
    except Exception as exc:
        logger.warning(f"Image download skipped for {clean_url}: {exc}")
        return None


def compute_fmcg_diff(existing: GS1MasterProduct, incoming: dict) -> dict:
    """
    Compute field-level and section-level changes between an existing GS1MasterProduct
    and an incoming normalized GS1 payload, highlighting any MANUAL-locked conflicts.
    """
    field_changes = {}
    manual_conflicts = {}
    section_changes = {}

    if not existing:
        return {
            'is_new': True,
            'has_changes': True,
            'field_changes': {},
            'section_changes': {'added_sections': [s['section_key'] for s in (incoming.get('sections') or [])]},
            'manual_conflicts': {},
        }

    master_sources = existing.field_sources or {}
    for field in CORE_TRACKED_FIELDS:
        old_val = getattr(existing, field, None)
        new_val = incoming.get(field)
        # Do not propose overwriting populated data with missing/empty incoming data
        if new_val in (None, '', []):
            continue
        if _normalize_comparable(old_val) != _normalize_comparable(new_val):
            change = {'old': _normalize_comparable(old_val), 'new': _normalize_comparable(new_val)}
            if master_sources.get(field) == 'MANUAL':
                manual_conflicts[f'core.{field}'] = change
            else:
                field_changes[field] = change

    existing_sections = {s.section_key: s for s in existing.sections.all()}
    for sec in incoming.get('sections') or []:
        s_key = sec.get('section_key')
        new_data = sec.get('section_data') or {}
        if not s_key or not new_data:
            continue
        cur_sec = existing_sections.get(s_key)
        if not cur_sec:
            section_changes[s_key] = {'status': 'NEW_SECTION', 'new_keys': list(new_data.keys())}
            continue
        cur_data = cur_sec.section_data or {}
        sec_sources = cur_sec.field_sources or {}
        sec_diff = {}
        for attr_key, attr_val in new_data.items():
            old_attr = cur_data.get(attr_key)
            if old_attr != attr_val:
                path = f"section.{s_key}.{attr_key}"
                if sec_sources.get(attr_key) == 'MANUAL' and old_attr not in (None, '', {}):
                    manual_conflicts[path] = {'old': old_attr, 'new': attr_val}
                else:
                    sec_diff[attr_key] = {'old': old_attr, 'new': attr_val}
        if sec_diff:
            section_changes[s_key] = {'status': 'UPDATED', 'changes': sec_diff}

    has_changes = bool(field_changes or section_changes or manual_conflicts)
    return {
        'is_new': False,
        'has_changes': has_changes,
        'field_changes': field_changes,
        'section_changes': section_changes,
        'manual_conflicts': manual_conflicts,
    }


def fetch_fmcg_preview_from_provider(gtin: str, provider_override: str = None) -> dict:
    """
    Fetch normalized GS1 data from the configured provider WITHOUT writing to DB,
    checking whether the GTIN already exists locally and computing any update diff.
    """
    clean_gtin = validate_gtin(gtin)
    provider = resolve_gs1_provider(provider_override=provider_override, legacy_directory=VERIFIED_FMCG_DIRECTORY)
    normalized = provider.fetch_by_gtin(clean_gtin)

    existing = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=clean_gtin).first()
    diff_summary = compute_fmcg_diff(existing, normalized)

    return {
        'gtin': clean_gtin,
        'provider_status': provider.provider_status(),
        'already_exists': bool(existing),
        'existing_id': existing.id if existing else None,
        'existing_summary': {
            'id': existing.id,
            'gtin': existing.gtin,
            'name': existing.name,
            'brand_name': existing.brand_name,
            'gs1_category': existing.gs1_category or existing.category_name,
            'source_verification_status': existing.source_verification_status,
            'updated_at': existing.updated_at.isoformat() if existing.updated_at else None,
        } if existing else None,
        'diff_summary': diff_summary,
        'normalized': _json_safe_normalized(normalized),
    }


def _json_safe_normalized(normalized: dict) -> dict:
    out = copy.deepcopy(normalized)
    if out.get('mrp') is not None:
        out['mrp'] = str(out['mrp'])
    if out.get('net_quantity') is not None:
        out['net_quantity'] = str(out['net_quantity'])
    return out


def _sync_sections_onto_master(
    master: GS1MasterProduct,
    incoming_sections: list,
    accept_conflict_paths: set = None,
    overwrite_all_manual: bool = False,
):
    """Persist dynamic GS1 sections onto FMCGProductSection, respecting MANUAL lock flags."""
    accept_conflict_paths = accept_conflict_paths or set()
    existing_map = {s.section_key: s for s in master.sections.all()}

    for idx, sec in enumerate(incoming_sections or [], start=1):
        s_key = sec.get('section_key')
        s_name = sec.get('section_name') or s_key.replace('_', ' ').title()
        s_order = int(sec.get('section_order') or idx)
        new_data = sec.get('section_data') or {}
        if not s_key or not new_data:
            continue

        cur = existing_map.get(s_key)
        if not cur:
            FMCGProductSection.objects.create(
                fmcg_product=master,
                section_key=s_key,
                section_name=s_name,
                section_order=s_order,
                section_data=new_data,
                data_source='GS1',
                field_sources={k: 'GS1' for k in new_data.keys()},
            )
            continue

        cur_data = dict(cur.section_data or {})
        cur_sources = dict(cur.field_sources or {})
        for attr_key, attr_val in new_data.items():
            path = f"section.{s_key}.{attr_key}"
            is_manual = cur_sources.get(attr_key) == 'MANUAL' and cur_data.get(attr_key) not in (None, '', {})
            if is_manual and not overwrite_all_manual and path not in accept_conflict_paths:
                # Keep human manual override intact
                continue
            cur_data[attr_key] = attr_val
            cur_sources[attr_key] = 'GS1'

        src_set = set(cur_sources.values())
        if src_set == {'MANUAL'}:
            agg_source = 'MANUAL'
        elif 'MANUAL' in src_set and 'GS1' in src_set:
            agg_source = 'MIXED'
        else:
            agg_source = 'GS1'

        cur.section_name = s_name
        cur.section_order = s_order
        cur.section_data = cur_data
        cur.field_sources = cur_sources
        cur.data_source = agg_source
        cur.save()


@transaction.atomic
def save_or_update_fmcg_from_provider(
    normalized_data: dict,
    user=None,
    accept_diff_keys=None,
    create_source_record: bool = True,
):
    """
    Save a new GS1MasterProduct or update an existing one safely:
    - Never overwrites MANUAL-annotated fields unless explicitly listed in accept_diff_keys (or 'ALL')
    - Appends immutable FMCGSourceRecord with full raw payload & diff summary
    - Preserves dynamic FMCGProductSection attributes
    - NEVER creates Store Category or Product SKU records
    """
    gtin = validate_gtin(normalized_data.get('gtin'))
    accept_set = set()
    overwrite_all_manual = False
    if accept_diff_keys == 'ALL' or (isinstance(accept_diff_keys, (list, set, tuple)) and 'ALL' in accept_diff_keys):
        overwrite_all_manual = True
    elif isinstance(accept_diff_keys, (list, set, tuple)):
        accept_set = set(accept_diff_keys)

    existing = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=gtin).first()
    diff_summary = compute_fmcg_diff(existing, normalized_data)
    now = timezone.now()

    if existing is None:
        field_sources = {}
        create_kwargs = {
            'gtin': gtin,
            'name': str(normalized_data.get('name') or f'Product {gtin}')[:255],
            'brand_name': normalized_data.get('brand_name'),
            'gs1_category': normalized_data.get('gs1_category'),
            'category_name': normalized_data.get('gs1_category'),
            'gs1_subcategory': normalized_data.get('gs1_subcategory'),
            'manufacturer': normalized_data.get('manufacturer'),
            'packaging_type': normalized_data.get('packaging_type'),
            'mrp': normalized_data.get('mrp'),
            'net_quantity': normalized_data.get('net_quantity'),
            'unit': normalized_data.get('unit') or '',
            'is_veg': normalized_data.get('is_veg'),
            'is_food': normalized_data.get('is_food'),
            'fssai_license': normalized_data.get('fssai_license'),
            'hsn_code': normalized_data.get('hsn_code'),
            'country_of_origin': normalized_data.get('country_of_origin') or '',
            'description': normalized_data.get('description') or '',
            'ingredients': normalized_data.get('ingredients') or '',
            'shelf_life_value': normalized_data.get('shelf_life_value'),
            'shelf_life_unit': normalized_data.get('shelf_life_unit') or 'months',
            'product_url': normalized_data.get('product_url'),
            'primary_image': normalized_data.get('primary_image'),
            'image_urls': normalized_data.get('image_urls') or [],
            'raw_data': normalized_data.get('raw_response') or normalized_data,
            'source': normalized_data.get('source') or 'GS1_DATAKART',
            'source_verification_status': normalized_data.get('source_verification_status') or 'GS1_VERIFIED',
            'last_synced_at': now,
        }
        for field in CORE_TRACKED_FIELDS:
            if create_kwargs.get(field) not in (None, '', []):
                field_sources[field] = 'GS1'
        create_kwargs['field_sources'] = field_sources
        master = GS1MasterProduct.objects.create(**create_kwargs)
        created = True
    else:
        created = False
        master = existing
        cur_sources = dict(master.field_sources or {})
        for field in CORE_TRACKED_FIELDS:
            incoming_val = normalized_data.get(field)
            if incoming_val in (None, '', []):
                continue
            path = f"core.{field}"
            is_manual = cur_sources.get(field) == 'MANUAL'
            if is_manual and not overwrite_all_manual and path not in accept_set and field not in accept_set:
                continue
            setattr(master, field, incoming_val)
            cur_sources[field] = 'GS1'

        if master.gs1_category:
            master.category_name = master.gs1_category
        if master.image_urls and not master.primary_image:
            master.primary_image = master.image_urls[0]
        master.raw_data = normalized_data.get('raw_response') or normalized_data
        master.source = normalized_data.get('source') or master.source
        if normalized_data.get('source_verification_status'):
            master.source_verification_status = normalized_data['source_verification_status']
        master.field_sources = cur_sources
        master.last_synced_at = now
        master.save()

    _sync_sections_onto_master(
        master,
        normalized_data.get('sections') or [],
        accept_conflict_paths=accept_set,
        overwrite_all_manual=overwrite_all_manual,
    )

    source_record = None
    if create_source_record:
        if diff_summary.get('manual_conflicts') and not overwrite_all_manual and not accept_set:
            import_status = 'CONFLICT_REVIEW'
        elif not diff_summary.get('has_changes') and not created:
            import_status = 'NO_CHANGE'
        else:
            import_status = 'SUCCESS'

        source_record = FMCGSourceRecord.objects.create(
            fmcg_product=master,
            source_name=normalized_data.get('source') or master.source or 'GS1_DATAKART',
            source_gtin=master.gtin,
            raw_response=normalized_data.get('raw_response') or _json_safe_normalized(normalized_data),
            import_status=import_status,
            diff_summary=diff_summary,
            imported_by=user if (user and getattr(user, 'is_authenticated', False)) else None,
        )

    return master, created, source_record, diff_summary


@transaction.atomic
def update_fmcg_manual_fields(master: GS1MasterProduct, core_updates: dict = None, section_updates: list = None):
    """
    Apply manual admin edits onto an FMCG Master record and annotate changed keys as `MANUAL`
    so future GS1 refreshes cannot silently overwrite them.
    """
    core_updates = core_updates or {}
    field_sources = dict(master.field_sources or {})

    for field, val in core_updates.items():
        if field in CORE_TRACKED_FIELDS or field == 'category_name':
            setattr(master, field, val)
            canonical = 'gs1_category' if field == 'category_name' else field
            field_sources[canonical] = 'MANUAL'

    if core_updates:
        master.field_sources = field_sources
        master.save()

    if isinstance(section_updates, list):
        for idx, sec_payload in enumerate(section_updates, start=1):
            if not isinstance(sec_payload, dict):
                continue
            s_name = str(sec_payload.get('section_name') or '').strip()
            s_key = str(sec_payload.get('section_key') or re.sub(r'[^a-z0-9]+', '_', s_name.lower()).strip('_')).strip()
            if not s_key:
                continue
            incoming_data = sec_payload.get('section_data')
            if not isinstance(incoming_data, dict):
                continue

            sec_obj = master.sections.filter(section_key=s_key).first()
            if not sec_obj:
                if not incoming_data:
                    continue
                FMCGProductSection.objects.create(
                    fmcg_product=master,
                    section_key=s_key,
                    section_name=s_name or s_key.replace('_', ' ').title(),
                    section_order=int(sec_payload.get('section_order') or idx),
                    section_data=incoming_data,
                    data_source='MANUAL',
                    field_sources={k: 'MANUAL' for k in incoming_data.keys()},
                )
            else:
                old_data = dict(sec_obj.section_data or {})
                old_sources = dict(sec_obj.field_sources or {})
                new_sources = {}
                for k, v in incoming_data.items():
                    if k not in old_data or old_data.get(k) != v:
                        new_sources[k] = 'MANUAL'
                    else:
                        new_sources[k] = old_sources.get(k, 'GS1')
                if s_name:
                    sec_obj.section_name = s_name
                if sec_payload.get('section_order') is not None:
                    sec_obj.section_order = int(sec_payload['section_order'])
                sec_obj.section_data = incoming_data
                sec_obj.field_sources = new_sources
                src_vals = set(new_sources.values())
                if src_vals == {'MANUAL'}:
                    sec_obj.data_source = 'MANUAL'
                elif 'MANUAL' in src_vals and 'GS1' in src_vals:
                    sec_obj.data_source = 'MIXED'
                else:
                    sec_obj.data_source = 'GS1'
                sec_obj.save()

    return master


@transaction.atomic
def accept_fmcg_diff(master: GS1MasterProduct, source_record: FMCGSourceRecord, field_keys=None):
    """Apply previously recorded GS1 diff fields from an FMCGSourceRecord onto the master record."""
    normalizer_payload = source_record.raw_response or {}
    from catalog.gs1_providers import DataKartGS1Adapter
    adapter = DataKartGS1Adapter()
    if 'gtin' in normalizer_payload and 'sections' in normalizer_payload and 'source' in normalizer_payload:
        normalized = normalizer_payload
    else:
        normalized = adapter.normalize_payload(master.gtin, normalizer_payload)

    accept_keys = field_keys if field_keys else 'ALL'
    updated_master, _, _, _ = save_or_update_fmcg_from_provider(
        normalized,
        accept_diff_keys=accept_keys,
        create_source_record=False,
    )
    if source_record.import_status == 'CONFLICT_REVIEW':
        source_record.import_status = 'SUCCESS'
        source_record.save(update_fields=['import_status'])
    return updated_master


def lookup_gs1_product_data(barcode: str, store=None, prefer_local: bool = True) -> dict:
    """
    Look up product data by GTIN/barcode:
    1. Check local GS1MasterProduct registry first (if prefer_local=True).
    2. Otherwise query the configured GS1 provider adapter (never scraping).
    Also reports whether any SKU already links to this GTIN/Master.
    """
    clean_gtin = validate_gtin(barcode)
    existing_sku = Product.objects.filter(Q(barcode=clean_gtin) | Q(sku=clean_gtin)).first()

    if prefer_local:
        local_master = GS1MasterProduct.objects.prefetch_related('sections').filter(gtin=clean_gtin).first()
        if local_master:
            return {
                'found': True,
                'source': local_master.source,
                'source_verification_status': local_master.source_verification_status,
                'id': local_master.id,
                'fmcg_product_id': local_master.id,
                'already_in_master': True,
                'already_linked_sku_id': existing_sku.id if existing_sku else None,
                'gtin': local_master.gtin,
                'name': local_master.name,
                'brand': local_master.brand_name,
                'brand_name': local_master.brand_name,
                'category': local_master.gs1_category or local_master.category_name,
                'gs1_category': local_master.gs1_category or local_master.category_name,
                'gs1_subcategory': local_master.gs1_subcategory,
                'manufacturer': local_master.manufacturer,
                'packaging_type': local_master.packaging_type,
                'mrp': float(local_master.mrp) if local_master.mrp is not None else None,
                'net_quantity': float(local_master.net_quantity) if local_master.net_quantity is not None else None,
                'unit': local_master.unit or '',
                'is_veg': local_master.is_veg,
                'is_food': local_master.is_food,
                'fssai_license': local_master.fssai_license,
                'hsn_code': local_master.hsn_code,
                'country_of_origin': local_master.country_of_origin,
                'description': local_master.description,
                'ingredients': local_master.ingredients,
                'product_url': local_master.product_url,
                'primary_image': local_master.primary_image,
                'image_urls': local_master.image_urls or [],
                'sections': serialize_fmcg_sections(local_master),
            }

    try:
        preview = fetch_fmcg_preview_from_provider(clean_gtin)
        norm = preview['normalized']
        return {
            'found': True,
            'source': norm.get('source'),
            'source_verification_status': norm.get('source_verification_status'),
            'fmcg_product_id': preview.get('existing_id'),
            'already_in_master': preview.get('already_exists', False),
            'already_linked_sku_id': existing_sku.id if existing_sku else None,
            'gtin': norm['gtin'],
            'name': norm['name'],
            'brand': norm.get('brand_name'),
            'brand_name': norm.get('brand_name'),
            'category': norm.get('gs1_category'),
            'gs1_category': norm.get('gs1_category'),
            'gs1_subcategory': norm.get('gs1_subcategory'),
            'manufacturer': norm.get('manufacturer'),
            'packaging_type': norm.get('packaging_type'),
            'mrp': float(norm['mrp']) if norm.get('mrp') is not None else None,
            'net_quantity': float(norm['net_quantity']) if norm.get('net_quantity') is not None else None,
            'unit': norm.get('unit') or '',
            'is_veg': norm.get('is_veg'),
            'is_food': norm.get('is_food'),
            'fssai_license': norm.get('fssai_license'),
            'hsn_code': norm.get('hsn_code'),
            'country_of_origin': norm.get('country_of_origin') or '',
            'description': norm.get('description') or '',
            'ingredients': norm.get('ingredients') or '',
            'product_url': norm.get('product_url'),
            'primary_image': norm.get('primary_image'),
            'image_urls': norm.get('image_urls') or [],
            'sections': norm.get('sections') or [],
            'diff_summary': preview.get('diff_summary'),
        }
    except GS1NotFoundError as exc:
        return {'found': False, 'gtin': clean_gtin, 'error': str(exc)}
    except (GS1ConfigurationError, GS1ProviderError, GS1ValidationError) as exc:
        return {'found': False, 'gtin': clean_gtin, 'error': str(exc)}


@transaction.atomic
def safe_enrich_or_create_product(barcode: str, store=None, category_id=None, selling_price=None, created_by=None):
    """
    Explicitly link/enrich a DRAFT SKU from GS1 Master or create one ONLY when an existing Store
    Category is supplied (never auto-creating Category rows or publishing automatically).
    """
    clean_gtin = validate_gtin(barcode)
    existing = Product.objects.filter(Q(barcode=clean_gtin) | Q(sku=clean_gtin)).first()

    gs1_obj = GS1MasterProduct.objects.filter(gtin=clean_gtin).first()
    if not gs1_obj:
        preview = fetch_fmcg_preview_from_provider(clean_gtin)
        gs1_obj, _, _, _ = save_or_update_fmcg_from_provider(preview['normalized'], user=created_by)

    if existing:
        update_fields = []
        if not existing.gs1_record_id:
            existing.gs1_record = gs1_obj
            update_fields.append('gs1_record')
        if not existing.brand_id and gs1_obj.brand_name:
            brand_obj, _ = Brand.objects.get_or_create(name=gs1_obj.brand_name)
            existing.brand = brand_obj
            update_fields.append('brand')
        if not existing.description and gs1_obj.description:
            existing.description = gs1_obj.description
            update_fields.append('description')
        if update_fields:
            existing.save(update_fields=update_fields)
        return existing, False, 'LINKED_EXISTING_SKU'

    if not category_id:
        raise ValueError(
            "Internal Store Category (`category_id`) must be selected manually. "
            "GS1 categories cannot auto-create storefront categories."
        )
    category = Category.objects.filter(id=category_id).first()
    if not category:
        raise ValueError(f"Store Category id={category_id} does not exist.")

    return onboard_product_from_gs1(
        barcode=clean_gtin,
        store=store,
        category_id=category.id,
        selling_price=selling_price,
        created_by=created_by,
    ), True, 'CREATED_DRAFT_SKU'


@transaction.atomic
def onboard_product_from_gs1(
    barcode: str,
    store=None,
    category_id=None,
    selling_price=None,
    purchase_price=None,
    mrp=None,
    initial_stock=0,
    created_by=None,
    **overrides,
):
    """
    Create a new retail SKU (`Product` starting in `DRAFT`, `is_active=False`) linked to an existing
    (or fetched) FMCG Master (`GS1MasterProduct`). Requires an explicit existing Store Category.
    """
    clean_gtin = validate_gtin(barcode)
    if not category_id:
        raise ValueError(
            "Internal Store Category (`category_id`) is required to create a SKU. "
            "GS1 category stays a text reference only and will not auto-create categories."
        )
    category = Category.objects.filter(id=category_id).first()
    if not category:
        raise ValueError(f"Selected Store Category (id={category_id}) does not exist.")

    if Product.objects.filter(Q(barcode=clean_gtin) | Q(sku=clean_gtin)).exists():
        raise ValueError(f"A SKU with barcode/SKU '{clean_gtin}' already exists.")

    gs1_obj = GS1MasterProduct.objects.filter(gtin=clean_gtin).first()
    if not gs1_obj:
        preview = fetch_fmcg_preview_from_provider(clean_gtin)
        gs1_obj, _, _, _ = save_or_update_fmcg_from_provider(preview['normalized'], user=created_by)

    defaults = extract_sku_defaults_from_fmcg(gs1_obj)

    brand_obj = None
    brand_name = overrides.get('brand_name') or defaults.get('brand_name') or gs1_obj.brand_name
    if brand_name:
        brand_obj, _ = Brand.objects.get_or_create(name=brand_name)

    resolved_mrp = Decimal(str(mrp)) if mrp not in (None, '') else (gs1_obj.mrp if gs1_obj.mrp is not None else Decimal('0.00'))
    resolved_price = Decimal(str(selling_price)) if selling_price not in (None, '') else resolved_mrp

    highlights = dict(defaults.get('highlights') or {})
    if isinstance(overrides.get('highlights'), dict):
        highlights.update(overrides['highlights'])

    nutrition_facts = dict(defaults.get('nutrition_facts') or {})
    if isinstance(overrides.get('nutrition_facts'), dict):
        nutrition_facts.update(overrides['nutrition_facts'])

    custom_sku = str(overrides.get('sku') or '').strip()
    resolved_sku = custom_sku or clean_gtin

    product = Product.objects.create(
        gs1_record=gs1_obj,
        category=category,
        brand=brand_obj,
        name=overrides.get('name') or defaults.get('name') or gs1_obj.name,
        description=overrides.get('description') if overrides.get('description') is not None else defaults.get('description', ''),
        mrp=resolved_mrp,
        net_quantity=overrides.get('net_quantity') if overrides.get('net_quantity') is not None else (gs1_obj.net_quantity or Decimal('0.00')),
        unit=overrides.get('unit') or defaults.get('unit') or 'pcs',
        is_veg=gs1_obj.is_veg if gs1_obj.is_veg is not None else False,
        is_food=gs1_obj.is_food if gs1_obj.is_food is not None else False,
        fssai_license=gs1_obj.fssai_license,
        hsn_code=gs1_obj.hsn_code,
        country_of_origin=defaults.get('country_of_origin') or 'India',
        shelf_life_value=gs1_obj.shelf_life_value,
        shelf_life_unit=defaults.get('shelf_life_unit') or 'months',
        allergens=(overrides.get('allergens') or defaults.get('allergens') or '')[:255],
        nutrition_facts=nutrition_facts,
        variant_label=(overrides.get('variant_label') or defaults.get('variant_label') or '')[:100],
        department=overrides.get('department', ''),
        tags=overrides.get('tags') or [],
        search_keywords=overrides.get('search_keywords') or defaults.get('search_keywords', ''),
        highlights=highlights,
        is_exchangeable=bool(overrides.get('is_exchangeable', False)),
        is_featured=bool(overrides.get('is_featured', False)),
        barcode=clean_gtin,
        sku=resolved_sku,
        sku_status='DRAFT',
        is_active=False,
    )

    # Optionally download primary image when SKU has no uploaded primary image
    image_urls = list(defaults.get('image_urls') or gs1_obj.image_urls or [])
    primary_img_url = defaults.get('image_url') or (image_urls[0] if image_urls else '')
    if primary_img_url:
        img_file = download_image_as_content_file(primary_img_url, prefix='sku_')
        if img_file:
            product.image_primary.save(img_file.name, img_file, save=True)
        extra_candidates = [u for u in image_urls if u != primary_img_url][:3]
        for extra_url in extra_candidates:
            extra_file = download_image_as_content_file(extra_url, prefix='sku_gal_')
            if extra_file:
                ProductGalleryImage.objects.create(product=product, image=extra_file)

    if store is not None:
        StoreProduct.objects.update_or_create(
            store=store,
            product=product,
            defaults={
                'price': resolved_price,
                'purchase_price': Decimal(str(purchase_price)) if purchase_price not in (None, '') else None,
                'stock_unit': overrides.get('stock_unit', ''),
                'reorder_level': int(overrides.get('reorder_level') or 0),
                'is_active': False,
                'is_recommended': bool(overrides.get('is_recommended', False)),
            },
        )

    SKUAuditLog.objects.create(
        product=product,
        action='CREATED',
        from_status='',
        to_status='DRAFT',
        performed_by=created_by if (created_by and getattr(created_by, 'is_authenticated', False)) else None,
        notes=f"Created linked DRAFT SKU from FMCG Master GTIN {gs1_obj.gtin}",
    )
    return product


@transaction.atomic
def onboard_loose_product(
    name: str,
    category_id=None,
    store=None,
    selling_price=0,
    net_quantity=1,
    unit='kg',
    created_by=None,
    **overrides,
):
    """Create a loose in-store weighed/bulk SKU starting in DRAFT without auto-creating Store Categories."""
    if not category_id:
        raise ValueError("Existing Store Category (`category_id`) is required for loose product registration.")
    category = Category.objects.filter(id=category_id).first()
    if not category:
        raise ValueError(f"Selected Store Category (id={category_id}) does not exist.")

    mrp_val = Decimal(str(overrides.get('mrp') or selling_price or 0))
    price_val = Decimal(str(selling_price or mrp_val or 0))
    parent_pid = overrides.get('parent_product_id')
    parent_obj = None
    if parent_pid:
        try:
            parent_obj = Product.objects.filter(id=int(parent_pid)).first()
        except (ValueError, TypeError):
            parent_obj = None

    product = Product.objects.create(
        category=category,
        parent_product=parent_obj,
        name=str(name).strip(),
        description=overrides.get('description', ''),
        search_keywords=str(overrides.get('search_keywords') or '').strip(),
        mrp=mrp_val,
        net_quantity=Decimal(str(net_quantity or 1)),
        unit=unit or 'kg',
        is_veg=bool(overrides.get('is_veg', True)),
        is_food=bool(overrides.get('is_food', True)),
        is_loose_item=True,
        barcode=overrides.get('barcode') or Product.generate_loose_barcode(),
        sku_status='DRAFT',
        is_active=False,
    )

    if store is not None:
        StoreProduct.objects.update_or_create(
            store=store,
            product=product,
            defaults={
                'price': price_val,
                'is_active': False,
            },
        )

    SKUAuditLog.objects.create(
        product=product,
        action='CREATED',
        from_status='',
        to_status='DRAFT',
        performed_by=created_by if (created_by and getattr(created_by, 'is_authenticated', False)) else None,
        notes="Created loose product SKU in DRAFT state",
    )
    return product
