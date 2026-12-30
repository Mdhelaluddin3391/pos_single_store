"""
Modular GS1 Provider Adapter Layer for FMCG Master Ingestion.

Design principles:
- Never hardcode credentials, private endpoints, or scrape consumer portals.
- Preserve every unknown or product-specific attribute cleanly into dynamic sections.
- Never fabricate missing fields; omitted attributes stay omitted (None / absent).
- Support authorized GS1 DataKart API via environment configuration alongside an
  explicitly labeled development/test fixture adapter (`GS1_SAMPLE_FIXTURE`).
"""

from collections import deque
import logging
import re
import threading
import time
from decimal import Decimal, InvalidOperation

from django.conf import settings
import requests

logger = logging.getLogger(__name__)


class GS1ProviderError(Exception):
    """Base error for GS1 provider adapters."""


class GS1ConfigurationError(GS1ProviderError):
    """Raised when the selected provider lacks required API configuration."""


class GS1ValidationError(GS1ProviderError):
    """Raised when input GTIN/barcode or remote response fails validation."""


class GS1NotFoundError(GS1ProviderError):
    """Raised when GTIN does not exist in the selected GS1 provider."""


class GS1AuthError(GS1ProviderError):
    """Raised on 401/403 authentication/authorization failures."""


class GS1RateLimitError(GS1ProviderError):
    """Raised when provider rate limits are exhausted."""


def validate_gtin(gtin: str) -> str:
    """Validate and normalize a GTIN/EAN/UPC barcode (8, 12, 13, or 14 digits)."""
    cleaned = re.sub(r'\s+', '', str(gtin or '').strip())
    if not cleaned:
        raise GS1ValidationError("GTIN / barcode cannot be empty.")
    if not cleaned.isdigit():
        raise GS1ValidationError("GTIN / barcode must contain digits only.")
    if len(cleaned) not in (8, 12, 13, 14):
        raise GS1ValidationError("GTIN / barcode must be 8, 12, 13, or 14 digits.")
    return cleaned


def _slugify_section_key(name: str) -> str:
    key = re.sub(r'[^a-z0-9]+', '_', str(name or '').strip().lower()).strip('_')
    return key or 'other_information'


def _to_decimal_or_none(value):
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None


def _clean_section_dict(data: dict) -> dict:
    """Drop keys with None/empty values without mutating nested non-empty structures."""
    cleaned = {}
    for k, v in (data or {}).items():
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        if isinstance(v, dict):
            sub = _clean_section_dict(v)
            if sub:
                cleaned[k] = sub
        elif isinstance(v, list):
            if v:
                cleaned[k] = v
        else:
            cleaned[k] = v
    return cleaned


class BaseGS1Provider:
    """Abstract interface for any GS1 product metadata provider."""

    provider_name = 'BASE_GS1'
    verification_status = 'UNVERIFIED'

    def fetch_by_gtin(self, gtin: str) -> dict:
        raise NotImplementedError

    def provider_status(self) -> dict:
        return {
            'provider': self.provider_name,
            'configured': True,
            'verification_status': self.verification_status,
            'mode': 'standard',
            'adapter_label': self.provider_name,
            'sample_gtins': [],
        }


class _SlidingWindowRateLimiter:
    """Thread-safe local rate limiter honoring GS1_RATE_LIMIT_PER_MIN."""

    def __init__(self, max_per_minute: int):
        self.max_per_minute = max(1, int(max_per_minute or 30))
        self._timestamps = deque()
        self._lock = threading.Lock()

    def acquire(self):
        with self._lock:
            now = time.monotonic()
            cutoff = now - 60.0
            while self._timestamps and self._timestamps[0] < cutoff:
                self._timestamps.popleft()
            if len(self._timestamps) >= self.max_per_minute:
                wait_seconds = max(0.1, 60.0 - (now - self._timestamps[0]))
                raise GS1RateLimitError(
                    f"GS1 local rate limit reached ({self.max_per_minute}/min). Retry in {wait_seconds:.1f}s."
                )
            self._timestamps.append(now)


_datakart_rate_limiter = None


def _get_rate_limiter():
    global _datakart_rate_limiter
    limit = getattr(settings, 'GS1_RATE_LIMIT_PER_MIN', 30)
    if _datakart_rate_limiter is None or _datakart_rate_limiter.max_per_minute != max(1, int(limit or 30)):
        _datakart_rate_limiter = _SlidingWindowRateLimiter(limit)
    return _datakart_rate_limiter


class DataKartGS1Adapter(BaseGS1Provider):
    """
    Authorized GS1 India DataKart / HTTP API adapter.

    Requires env configuration (`GS1_API_BASE_URL`, `GS1_API_KEY`, optional `GS1_API_SECRET`).
    Preserves unknown attributes cleanly into dynamic sections without fabricating missing fields.
    """

    provider_name = 'GS1_DATAKART'
    verification_status = 'GS1_VERIFIED'

    def __init__(self):
        self.base_url = getattr(settings, 'GS1_API_BASE_URL', '').strip().rstrip('/')
        self.api_key = getattr(settings, 'GS1_API_KEY', '').strip()
        self.api_secret = getattr(settings, 'GS1_API_SECRET', '').strip()
        self.timeout = float(getattr(settings, 'GS1_API_TIMEOUT', 10) or 10)

    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def provider_status(self) -> dict:
        configured = self.is_configured()
        return {
            'provider': self.provider_name,
            'configured': configured,
            'verification_status': self.verification_status,
            'mode': 'live_api' if configured else 'unconfigured',
            'adapter_label': (
                'GS1 India DataKart (Authorized Live API)'
                if configured
                else 'GS1 DataKart (Unconfigured)'
            ),
            'sample_gtins': [],
        }

    def fetch_by_gtin(self, gtin: str) -> dict:
        clean_gtin = validate_gtin(gtin)
        if not self.is_configured():
            raise GS1ConfigurationError(
                "GS1 DataKart API credentials are not configured (GS1_API_BASE_URL / GS1_API_KEY missing)."
            )

        _get_rate_limiter().acquire()
        endpoint = f"{self.base_url}/{clean_gtin}"
        headers = {
            'Accept': 'application/json',
            'X-API-Key': self.api_key,
        }
        if self.api_secret:
            headers['X-API-Secret'] = self.api_secret

        last_exc = None
        for attempt in range(3):
            try:
                resp = requests.get(endpoint, headers=headers, timeout=self.timeout)
                if resp.status_code in (401, 403):
                    raise GS1AuthError("GS1 DataKart authorization failed. Verify GS1_API_KEY / GS1_API_SECRET.")
                if resp.status_code == 404:
                    raise GS1NotFoundError(f"GTIN {clean_gtin} was not found in GS1 DataKart.")
                if resp.status_code == 429:
                    if attempt < 2:
                        time.sleep(0.5 * (2 ** attempt))
                        continue
                    raise GS1RateLimitError("GS1 DataKart API returned HTTP 429 rate limit exceeded.")
                if resp.status_code >= 500:
                    if attempt < 2:
                        time.sleep(0.4 * (2 ** attempt))
                        continue
                    raise GS1ProviderError(f"GS1 DataKart upstream error (HTTP {resp.status_code}).")
                resp.raise_for_status()
                payload = resp.json()
                if not isinstance(payload, dict):
                    raise GS1ValidationError("Unexpected non-object JSON payload from GS1 DataKart.")
                return self.normalize_payload(clean_gtin, payload)
            except (GS1AuthError, GS1NotFoundError, GS1RateLimitError, GS1ValidationError):
                raise
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.4 * (2 ** attempt))
                    continue
                raise GS1ProviderError(f"Network error contacting GS1 DataKart: {exc}") from exc

        raise GS1ProviderError(f"Failed fetching GS1 DataKart record: {last_exc}")

    def normalize_payload(self, gtin: str, payload: dict) -> dict:
        """
        Normalize authorized API response without guessing missing fields or discarding extras.
        Supports both nested `sections` payloads and flat/semi-structured object payloads.
        """
        data = payload.get('data') if isinstance(payload.get('data'), dict) else payload

        name = (
            data.get('product_name')
            or data.get('productName')
            or data.get('name')
            or data.get('gtinName')
            or data.get('description_short')
        )
        if not name:
            raise GS1ValidationError(f"GS1 payload for GTIN {gtin} is missing a product name.")

        raw_images = data.get('image_urls') or data.get('images') or []
        if isinstance(raw_images, str):
            raw_images = [raw_images]
        elif not isinstance(raw_images, list):
            raw_images = []
        image_urls = [str(u).strip() for u in raw_images if str(u or '').strip()]
        primary_image = str(data.get('primary_image') or (image_urls[0] if image_urls else '') or '').strip() or None
        if primary_image and primary_image not in image_urls:
            image_urls.insert(0, primary_image)

        mrp_val = _to_decimal_or_none(data.get('mrp') or data.get('price_mrp'))
        net_qty = _to_decimal_or_none(data.get('net_content_value') or data.get('net_quantity') or data.get('netContent'))
        net_unit = str(data.get('net_content_unit') or data.get('unit') or data.get('uom') or '').strip()

        sections = _extract_sections_from_payload(data)

        return {
            'gtin': gtin,
            'name': str(name).strip(),
            'brand_name': (str(data.get('brand_name') or data.get('brandName') or data.get('brand') or '').strip() or None),
            'gs1_category': (str(data.get('gs1_category') or data.get('gpcCategory') or data.get('category_name') or data.get('gpc_segment') or '').strip() or None),
            'gs1_subcategory': (str(data.get('gs1_subcategory') or data.get('gpcBrick') or data.get('gpc_brick') or '').strip() or None),
            'manufacturer': (str(data.get('manufacturer') or data.get('company_name') or '').strip() or None),
            'packaging_type': (str(data.get('packaging_type') or data.get('packaging') or '').strip() or None),
            'mrp': mrp_val,
            'net_quantity': net_qty,
            'unit': net_unit,
            'is_veg': data.get('is_veg') if isinstance(data.get('is_veg'), bool) else None,
            'is_food': data.get('is_food') if isinstance(data.get('is_food'), bool) else None,
            'fssai_license': (str(data.get('fssai_license') or data.get('fssai') or '').strip() or None),
            'hsn_code': (str(data.get('hsn_code') or data.get('hsn') or '').strip() or None),
            'country_of_origin': str(data.get('country_of_origin') or '').strip(),
            'description': str(data.get('product_description') or data.get('description') or '').strip(),
            'ingredients': str(data.get('ingredients') or '').strip(),
            'shelf_life_value': data.get('shelf_life_value'),
            'shelf_life_unit': str(data.get('shelf_life_unit') or 'months').strip() or 'months',
            'product_url': (str(data.get('product_url') or '').strip() or None),
            'primary_image': primary_image,
            'image_urls': image_urls,
            'sections': sections,
            'raw_response': payload,
            'source': self.provider_name,
            'source_verification_status': self.verification_status,
        }


_STANDARD_SECTION_ORDER = {
    'company_details': (1, 'Company Details'),
    'product_information': (2, 'Product Information'),
    'customer_care': (3, 'Customer Care'),
    'regulatory_information': (4, 'Regulatory Information'),
    'other_information': (5, 'Other Information'),
}

_KNOWN_CORE_KEYS = {
    'gtin', 'product_name', 'productName', 'name', 'gtinName', 'description_short', 'product_description',
    'description', 'brand_name', 'brandName', 'brand', 'gs1_category', 'gpcCategory', 'category_name', 'gpc_segment',
    'gs1_subcategory', 'gpcBrick', 'gpc_brick', 'manufacturer', 'company_name', 'packaging_type',
    'packaging', 'mrp', 'price_mrp', 'net_content_value', 'net_quantity', 'netContent',
    'net_content_unit', 'unit', 'uom', 'is_veg', 'is_food', 'fssai_license', 'fssai',
    'hsn_code', 'hsn', 'country_of_origin', 'ingredients', 'shelf_life_value',
    'shelf_life_unit', 'product_url', 'primary_image', 'image_urls', 'images', 'sections',
    'data', 'source', 'source_verification_status',
}


def _extract_sections_from_payload(data: dict) -> list:
    """Convert provider payload (pre-grouped sections and/or leftover dynamic keys) into ordered sections."""
    sections_by_key = {}

    # 1. Explicit section list/dict if provided by upstream
    raw_sections = data.get('sections')
    if isinstance(raw_sections, list):
        for idx, item in enumerate(raw_sections, start=1):
            if not isinstance(item, dict):
                continue
            s_name = str(item.get('section_name') or item.get('name') or '').strip()
            s_key = str(item.get('section_key') or _slugify_section_key(s_name)).strip()
            s_data = _clean_section_dict(item.get('section_data') or item.get('data') or {})
            if s_data:
                sections_by_key[s_key] = {
                    'section_key': s_key,
                    'section_name': s_name or s_key.replace('_', ' ').title(),
                    'section_order': int(item.get('section_order') or idx),
                    'section_data': s_data,
                }
    elif isinstance(raw_sections, dict):
        for idx, (sec_title, sec_vals) in enumerate(raw_sections.items(), start=1):
            if not isinstance(sec_vals, dict):
                continue
            s_key = _slugify_section_key(sec_title)
            default_order, default_title = _STANDARD_SECTION_ORDER.get(s_key, (10 + idx, str(sec_title)))
            s_data = _clean_section_dict(sec_vals)
            if s_data:
                sections_by_key[s_key] = {
                    'section_key': s_key,
                    'section_name': str(sec_title).strip() or default_title,
                    'section_order': default_order,
                    'section_data': s_data,
                }

    # 2. Ensure ungrouped extra keys returned by DataKart are preserved (never discarded)
    extra_other = {}
    for key, val in data.items():
        if key in _KNOWN_CORE_KEYS or key in sections_by_key:
            continue
        if isinstance(val, dict):
            cleaned = _clean_section_dict(val)
            if cleaned:
                s_key = _slugify_section_key(key)
                order, std_name = _STANDARD_SECTION_ORDER.get(s_key, (20 + len(sections_by_key), key.replace('_', ' ').title()))
                if s_key in sections_by_key:
                    sections_by_key[s_key]['section_data'].update(cleaned)
                else:
                    sections_by_key[s_key] = {
                        'section_key': s_key,
                        'section_name': std_name,
                        'section_order': order,
                        'section_data': cleaned,
                    }
        elif val is not None and val != '' and val != []:
            extra_other[key] = val

    if extra_other:
        other_sec = sections_by_key.setdefault('other_information', {
            'section_key': 'other_information',
            'section_name': 'Other Information',
            'section_order': 99,
            'section_data': {},
        })
        other_sec['section_data'].update(extra_other)

    return sorted(sections_by_key.values(), key=lambda x: (x['section_order'], x['section_name']))


from catalog.gs1_sample_fixtures import SAMPLE_GS1_FIXTURES


class SampleFixtureGS1Adapter(BaseGS1Provider):
    """
    Development & Test Sample Fixture Provider (`GS1_SAMPLE_FIXTURE`).
    Used cleanly when GS1 DataKart credentials are unavailable in dev/testing.
    """

    provider_name = 'GS1_SAMPLE_FIXTURE'
    verification_status = 'SAMPLE_FIXTURE'

    def provider_status(self) -> dict:
        return {
            'provider': self.provider_name,
            'configured': True,
            'verification_status': self.verification_status,
            'mode': 'sample_fixture',
            'adapter_label': 'Development Sample Fixtures (Offline)',
            'sample_gtins': sorted(list(SAMPLE_GS1_FIXTURES.keys())),
        }

    def __init__(self, extra_directory=None):
        self.extra_directory = extra_directory or {}

    def fetch_by_gtin(self, gtin: str) -> dict:
        clean_gtin = validate_gtin(gtin)
        raw = SAMPLE_GS1_FIXTURES.get(clean_gtin)
        if not raw and clean_gtin in self.extra_directory:
            raw = self._convert_legacy_entry(clean_gtin, self.extra_directory[clean_gtin])

        if not raw:
            raise GS1NotFoundError(
                f"GTIN {clean_gtin} not found in sample fixture catalog (dev mode). "
                "Configure authorized GS1 DataKart credentials or enter FMCG details manually."
            )

        normalizer = DataKartGS1Adapter()
        normalized = normalizer.normalize_payload(clean_gtin, raw)
        normalized['source'] = self.provider_name
        normalized['source_verification_status'] = self.verification_status
        return normalized

    @staticmethod
    def _convert_legacy_entry(gtin: str, entry: dict) -> dict:
        product_info = {
            'GTIN': gtin,
            'Product Name': entry.get('name'),
            'GS1 Category': entry.get('category'),
        }
        if entry.get('net_quantity') and entry.get('unit'):
            product_info['Net Content'] = f"{entry.get('net_quantity')} {entry.get('unit')}"
        company_info = {}
        if entry.get('manufacturer'):
            company_info['Manufacturer / Marketer'] = entry['manufacturer']
        if entry.get('brand'):
            company_info['Brand'] = entry['brand']
        if entry.get('country_of_origin'):
            company_info['Country of Origin'] = entry['country_of_origin']
        reg_info = {}
        if entry.get('fssai_license'):
            reg_info['FSSAI License No.'] = entry['fssai_license']
        if entry.get('hsn_code'):
            reg_info['HSN Code'] = entry['hsn_code']
        other_info = {}
        if entry.get('ingredients'):
            other_info['Ingredients'] = entry['ingredients']

        sections = []
        if company_info:
            sections.append({'section_key': 'company_details', 'section_name': 'Company Details', 'section_order': 1, 'section_data': company_info})
        sections.append({'section_key': 'product_information', 'section_name': 'Product Information', 'section_order': 2, 'section_data': product_info})
        if reg_info:
            sections.append({'section_key': 'regulatory_information', 'section_name': 'Regulatory Information', 'section_order': 4, 'section_data': reg_info})
        if other_info:
            sections.append({'section_key': 'other_information', 'section_name': 'Other Information', 'section_order': 5, 'section_data': other_info})

        return {
            'product_name': entry.get('name'),
            'brand_name': entry.get('brand'),
            'gs1_category': entry.get('category'),
            'manufacturer': entry.get('manufacturer'),
            'mrp': entry.get('mrp'),
            'net_content_value': entry.get('net_quantity'),
            'net_content_unit': entry.get('unit') or '',
            'is_veg': entry.get('is_veg'),
            'is_food': entry.get('is_food'),
            'fssai_license': entry.get('fssai_license'),
            'hsn_code': entry.get('hsn_code'),
            'country_of_origin': entry.get('country_of_origin') or '',
            'product_description': entry.get('description') or '',
            'ingredients': entry.get('ingredients') or '',
            'image_urls': entry.get('image_urls') or [],
            'sections': sections,
        }


def resolve_gs1_provider(provider_override: str = None, legacy_directory: dict = None) -> BaseGS1Provider:
    """
    Resolve the active GS1 provider according to env configuration.
    Enforces strict zero-tolerance security: untrusted, scraped, or unverified
    third-party providers (e.g. OpenMRP, Open Food Facts) are strictly rejected.
    """
    if provider_override:
        blocked_untrusted = {'openmrp', 'open_mrp', 'openfoodfacts', 'open_food_facts', 'scraper', 'web_scraper', 'crawler'}
        if str(provider_override).strip().lower() in blocked_untrusted:
            raise GS1ConfigurationError(
                f"Untrusted third-party data source '{provider_override}' is strictly rejected. "
                "For legal & regulatory compliance, ExiDash only accepts authorized GS1 India DataKart API "
                "or verified supplier manifests."
            )

    mode = (provider_override or getattr(settings, 'GS1_PROVIDER_MODE', 'auto')).strip().lower()
    datakart = DataKartGS1Adapter()

    if mode == 'datakart':
        if not datakart.is_configured():
            raise GS1ConfigurationError(
                "GS1_PROVIDER_MODE is set to 'datakart' but GS1_API_BASE_URL / GS1_API_KEY are missing."
            )
        return datakart

    if mode == 'sample_fixture':
        return SampleFixtureGS1Adapter(extra_directory=legacy_directory)

    # Auto mode: prefer configured authorized DataKart API; fallback cleanly to Sample Fixtures if enabled
    if datakart.is_configured():
        return datakart
    if getattr(settings, 'GS1_ENABLE_SAMPLE_FIXTURES', True):
        return SampleFixtureGS1Adapter(extra_directory=legacy_directory)

    raise GS1ConfigurationError(
        "No GS1 provider is available. Configure GS1_API_BASE_URL and GS1_API_KEY, "
        "or enable GS1_ENABLE_SAMPLE_FIXTURES=True for dev/testing."
    )
