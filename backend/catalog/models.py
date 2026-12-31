from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
import logging
import re
from catalog.image_utils import compress_to_webp

from warehouse.models import default_tenant_id

logger = logging.getLogger(__name__)

class Category(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='categories',
        db_index=True,
    )
    IMAGE_ASPECT_CHOICES = [
        ('square', 'Square (1:1)'),
        ('wide', 'Wide (16:9)'),
    ]
    name = models.CharField(max_length=100)
    parent = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True, related_name='subcategories')
    icon = models.CharField(max_length=10, blank=True) # Emoji or icon name
    image = models.ImageField(upload_to='categories/', blank=True, null=True)
    image_aspect_ratio = models.CharField(
        max_length=10,
        choices=IMAGE_ASPECT_CHOICES,
        default='square',
        help_text="Controls tile style in app: 'square' = 1:1 grid tile, 'wide' = 16:9 full-width banner row"
    )
    color = models.CharField(max_length=20, blank=True) # Hex color
    display_order = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Display priority (lower numbers appear first e.g. 1, 2, 3)"
    )
    LEVEL_CHOICES = [
        ('L1', 'Super Category (Home Grid Tiles)'),
        ('L2', 'Category (Sidebar Navigation)'),
        ('L3', 'Leaf Subcategory (Top Product Pills)'),
    ]
    level = models.CharField(
        max_length=5,
        choices=LEVEL_CHOICES,
        default='L1',
        db_index=True,
        help_text="Hierarchy level: L1 = Home tile, L2 = Sidebar category, L3 = Leaf subcategory"
    )
    filter_schema = models.JSONField(
        default=list,
        blank=True,
        help_text="Dynamic filter schema for L3 subcategory: e.g. [{'key': 'brand', 'label': 'Brand'}]"
    )

    class Meta:
        ordering = ['display_order', 'id']
        verbose_name_plural = 'Categories'

    def save(self, *args, **kwargs):
        if self.image and self.image.name and not getattr(self.image, '_committed', False):
            from django.utils.text import slugify
            cat_slug = slugify(self.name) if self.name else f"cat_{self.pk}"
            target_name = f"{cat_slug}.webp"
            compress_to_webp(
                self.image, 
                quality=82, 
                crop_to_square=(self.image_aspect_ratio == 'square'), 
                target_filename=target_name, 
                max_dimension=800,
                upload_folder='categories'
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return str(self.name or f"Category #{self.pk}")

class Brand(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='brands',
        db_index=True,
    )
    name = models.CharField(max_length=100)
    image = models.ImageField(upload_to='brands/', blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'name'], name='uniq_brand_tenant_name'),
        ]

    def save(self, *args, **kwargs):
        if self.image and not getattr(self.image, '_committed', False):
            from django.utils.text import slugify
            target_name = f"{slugify(self.name)}.webp" if self.name else None
            compress_to_webp(
                self.image, 
                quality=82, 
                crop_to_square=True, 
                target_filename=target_name, 
                max_dimension=512,
                upload_folder='brands'
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return str(self.name or f"Brand #{self.pk}")

class GS1MasterProduct(models.Model):
    SOURCE_VERIFICATION_CHOICES = [
        ('UNVERIFIED', 'Unverified'),
        ('GS1_VERIFIED', 'GS1 Verified'),
        ('SAMPLE_FIXTURE', 'Sample / Dev Fixture'),
        ('MANUAL_OVERRIDE', 'Manual Admin Override'),
        ('DISPUTED', 'Disputed / Needs Review'),
    ]

    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='fmcg_master_products',
        db_index=True,
    )
    gtin = models.CharField(max_length=30, db_index=True, help_text="Global Trade Item Number / EAN-13 Barcode")
    name = models.CharField(max_length=255, help_text="Official product name from manufacturer / GS1")
    brand_name = models.CharField(max_length=150, null=True, blank=True, db_index=True, help_text="Official Brand Name")
    category_name = models.CharField(max_length=150, null=True, blank=True, help_text="Official Category / GPC Segment")
    gs1_category = models.CharField(max_length=150, null=True, blank=True, db_index=True, help_text="Official GS1 Category / GPC Segment (reference text only)")
    gs1_subcategory = models.CharField(max_length=150, null=True, blank=True, help_text="Official GS1 Subcategory / Brick (reference text only)")
    manufacturer = models.CharField(max_length=255, null=True, blank=True, help_text="Manufacturer / Marketer Company")
    packaging_type = models.CharField(max_length=100, null=True, blank=True, help_text="Packaging type from GS1 (e.g. Pouch, Bottle, Box)")
    mrp = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=None, help_text="Printed Maximum Retail Price (null when unavailable)")
    net_quantity = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, default=None, help_text="Net contents number (null when unavailable)")
    unit = models.CharField(max_length=20, null=True, blank=True, default='', help_text="g, ml, kg, L, pack, pcs")
    is_veg = models.BooleanField(null=True, blank=True, default=None, help_text="True for Veg, False for Non-Veg, None when N/A")
    is_food = models.BooleanField(null=True, blank=True, default=None, help_text="True if edible / food product, None when unspecified")
    fssai_license = models.CharField(max_length=50, null=True, blank=True, help_text="FSSAI License number")
    hsn_code = models.CharField(max_length=30, null=True, blank=True, help_text="HSN code for GST taxation")
    country_of_origin = models.CharField(max_length=255, default='', blank=True)
    description = models.TextField(blank=True, default='', help_text="Official manufacturer description")
    ingredients = models.TextField(blank=True, default='', help_text="Ingredients declaration list")
    shelf_life_value = models.PositiveIntegerField(null=True, blank=True, help_text="Best before period value")
    shelf_life_unit = models.CharField(
        max_length=10,
        choices=[('days', 'Days'), ('months', 'Months'), ('years', 'Years')],
        default='months',
        blank=True
    )
    product_url = models.URLField(max_length=500, null=True, blank=True, help_text="Official Smart Consumer / Manufacturer product URL")
    primary_image = models.URLField(max_length=500, null=True, blank=True, help_text="Primary official product image URL from GS1")
    image_urls = models.JSONField(default=list, blank=True, help_text="List of official product photo URLs")
    raw_data = models.JSONField(default=dict, blank=True, help_text="Raw unparsed JSON from GS1 / DataKart")
    source = models.CharField(max_length=50, default='GS1_DATAKART', help_text="Data source: GS1_DATAKART, GS1_SAMPLE_FIXTURE, MANUAL_ENTRY")
    source_verification_status = models.CharField(
        max_length=30,
        choices=SOURCE_VERIFICATION_CHOICES,
        default='UNVERIFIED',
        db_index=True,
        help_text="Verification status of the imported source record"
    )
    field_sources = models.JSONField(default=dict, blank=True, help_text="Provenance per field: 'GS1' or 'MANUAL'")
    last_synced_at = models.DateTimeField(null=True, blank=True, help_text="Latest GS1 API sync timestamp")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        verbose_name = 'FMCG Master Product'
        verbose_name_plural = 'FMCG Master Products'
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'gtin'], name='uniq_fmcg_tenant_gtin'),
        ]

    def clean(self):
        """Validate GTIN is 13 digits (EAN-13) when provided."""
        super().clean()
        if self.gtin:
            gtin_stripped = str(self.gtin).strip()
            if not re.match(r'^\d{13}$', gtin_stripped):
                raise ValidationError({'gtin': 'GTIN must be exactly 13 digits.'})

    def save(self, *args, **kwargs):
        if self.gtin:
            self.gtin = str(self.gtin).strip()
        # Synchronize legacy category_name and reference gs1_category text fields
        if self.gs1_category and not self.category_name:
            self.category_name = self.gs1_category
        elif self.category_name and not self.gs1_category:
            self.gs1_category = self.category_name
        # Sync primary_image from image_urls if missing
        if not self.primary_image and isinstance(self.image_urls, list) and self.image_urls:
            first_url = str(self.image_urls[0] or '').strip()
            if first_url:
                self.primary_image = first_url
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.gtin} - {self.name} ({self.brand_name or 'Unbranded'})"

# Architecture Alias: FMCGMasterProduct is the official Base FMCG Catalog repository
FMCGMasterProduct = GS1MasterProduct


class FMCGProductSection(models.Model):
    """Dynamic GS1 Smart Consumer sections & custom attributes without fixed schema columns."""
    DATA_SOURCE_CHOICES = [
        ('GS1', 'GS1 Source'),
        ('MANUAL', 'Manual Entry'),
        ('MIXED', 'Mixed (GS1 + Manual)'),
    ]

    fmcg_product = models.ForeignKey(
        GS1MasterProduct,
        on_delete=models.CASCADE,
        related_name='sections',
    )
    section_key = models.CharField(max_length=100, db_index=True, help_text="Normalized key e.g. company_details")
    section_name = models.CharField(max_length=150, help_text="Display label e.g. Company Details")
    section_order = models.PositiveIntegerField(default=0)
    section_data = models.JSONField(default=dict, blank=True, help_text="Original field labels mapped to values/nested JSON")
    data_source = models.CharField(max_length=20, choices=DATA_SOURCE_CHOICES, default='GS1')
    field_sources = models.JSONField(default=dict, blank=True, help_text="Per-attribute provenance: {'Label': 'GS1' | 'MANUAL'}")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'fmcg_product_sections'
        unique_together = ('fmcg_product', 'section_key')
        ordering = ['section_order', 'id']
        verbose_name = 'FMCG Product Section'
        verbose_name_plural = 'FMCG Product Sections'

    def __str__(self):
        return f"{self.fmcg_product.gtin} :: {self.section_name}"


class FMCGSourceRecord(models.Model):
    """Append-only import history preserving every raw GS1 response and update diff."""
    IMPORT_STATUS_CHOICES = [
        ('SUCCESS', 'Success'),
        ('PARTIAL', 'Partial / Warnings'),
        ('NO_CHANGE', 'No Change'),
        ('CONFLICT_REVIEW', 'Conflict Review Pending'),
        ('FAILED', 'Failed'),
    ]

    fmcg_product = models.ForeignKey(
        GS1MasterProduct,
        on_delete=models.CASCADE,
        related_name='source_records',
    )
    source_name = models.CharField(max_length=100, db_index=True)
    source_gtin = models.CharField(max_length=30, db_index=True)
    raw_response = models.JSONField(default=dict, blank=True)
    imported_at = models.DateTimeField(auto_now_add=True, db_index=True)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    import_status = models.CharField(max_length=30, choices=IMPORT_STATUS_CHOICES, default='SUCCESS')
    diff_summary = models.JSONField(default=dict, blank=True, help_text="Computed field/section changes vs previous record")
    imported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='fmcg_imports',
    )

    class Meta:
        db_table = 'fmcg_source_records'
        ordering = ['-imported_at', '-id']
        verbose_name = 'FMCG Source Import Record'
        verbose_name_plural = 'FMCG Source Import Records'

    def __str__(self):
        return f"{self.source_gtin} ({self.source_name} @ {self.imported_at:%Y-%m-%d %H:%M})"

class Product(models.Model):
    gs1_record = models.ForeignKey(
        GS1MasterProduct,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='store_catalog_products',
        help_text="Link to official GS1 India / DataKart master registry"
    )
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True, related_name='products')
    brand = models.ForeignKey(Brand, on_delete=models.SET_NULL, null=True, blank=True, related_name='products')
    name = models.CharField(max_length=200, db_index=True)
    description = models.TextField(blank=True, default='')
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Maximum Retail Price printed on the packet")
    net_quantity = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Amount/Weight as number")
    unit = models.CharField(max_length=20, default='g', help_text="g, ml, kg, L, pack")
    is_veg = models.BooleanField(default=True, help_text="True for Veg, False for Non-veg")
    hsn_code = models.CharField(max_length=20, blank=True, null=True, help_text="Tax Category Code for GST")
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, help_text="GST Tax Slab percentage (e.g. 0.00, 5.00, 12.00, 18.00)")
    country_of_origin = models.CharField(max_length=255, default='India', blank=True, help_text="Country of Origin")
    fssai_license = models.CharField(max_length=50, blank=True, null=True, help_text="Manufacturer/Brand FSSAI License Number")

    # Food / Non-food classification
    is_food = models.BooleanField(
        default=False,
        help_text="Is this a food/edible product? When True, dietary_preference & fssai_license become mandatory in highlights."
    )

    # Standard Shelf Life / Best Before Period
    shelf_life_value = models.PositiveIntegerField(
        null=True, 
        blank=True, 
        help_text="Standard shelf life period value, e.g. 1, 6, 12, 24"
    )
    shelf_life_unit = models.CharField(
        max_length=10,
        choices=[('days', 'Days'), ('months', 'Months'), ('years', 'Years')],
        default='months',
        blank=True,
        help_text="Unit for shelf life: days, months, or years"
    )

    # Configurable Expiry Alert Lead Time
    expiry_alert_value = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Custom alert lead time before expiry (e.g. 15, 2, 3, 19)"
    )
    expiry_alert_unit = models.CharField(
        max_length=10,
        choices=[('days', 'Days'), ('months', 'Months'), ('years', 'Years')],
        default='days',
        blank=True,
        help_text="Unit for alert lead time: days, months, or years"
    )

    # Universal Product Highlights (key-value pairs)
    # Works for ALL product types: food, electronics, clothing, personal care, etc.
    # Food examples: dietary_preference, fssai_license, ingredients, nutrition_information
    # Electronics examples: brand, wattage, warranty, model_number
    # Admin can add any custom key-value freely — no schema restrictions.
    highlights = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Key-value product detail pairs shown as 'Highlights' on the product detail page. "
            "Works for all product types. Food products must include 'dietary_preference' and 'fssai_license'. "
            "Example: {\"brand\": \"Amul\", \"fat_content\": \"3%\", \"fssai_license\": \"123456\"}"
        )
    )

    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='products',
        db_index=True,
    )
    image_primary = models.ImageField(upload_to='images/', blank=True, null=True)
    barcode = models.CharField(max_length=100, help_text="Physical product barcode for STORE scanning")
    sku = models.CharField(max_length=100, blank=True, null=True, help_text="Internal Store Stock Keeping Unit. If blank, auto-generated from barcode.")
    
    # Enterprise SKU Lifecycle & State Machine
    SKU_STATUS_CHOICES = [
        ('DRAFT', 'Draft (Not Published)'),
        ('PENDING_VERIFICATION', 'Pending Verification'),
        ('VERIFIED', 'Verified (Ready to Publish)'),
        ('LIVE', 'Live (Customer Facing)'),
        ('POS_ONLY', 'POS Only (Counter Billing)'),
        ('REJECTED', 'Rejected'),
        ('ARCHIVED', 'Archived'),
    ]
    sku_status = models.CharField(
        max_length=25,
        choices=SKU_STATUS_CHOICES,
        default='DRAFT',
        db_index=True,
        help_text="SKU lifecycle state: DRAFT -> PENDING_VERIFICATION -> VERIFIED -> LIVE (or REJECTED / ARCHIVED)."
    )

    # Cold-Chain & Storage Temperature Segregation
    TEMPERATURE_CHOICES = [
        ('AMBIENT', 'Ambient / Room Temp (Dry Grocery, Snacks)'),
        ('CHILLED', 'Chilled 2°C to 8°C (Milk, Butter, Paneer, Curd)'),
        ('FROZEN', 'Frozen -18°C (Ice Cream, Frozen Peas, Meat)'),
    ]
    temperature_zone = models.CharField(
        max_length=15,
        choices=TEMPERATURE_CHOICES,
        default='AMBIENT',
        db_index=True,
        help_text="Storage temperature class for cold-chain segregation and picker routes"
    )

    # Store Policies & Consumer Protection
    POLICY_TYPE_CHOICES = [
        ('NON_RETURNABLE', 'Non-Returnable (Perishable / Hygiene)'),
        ('REPLACEMENT_ONLY', 'Replacement Only (Damaged / Defective)'),
        ('RETURN_AND_REFUND', 'Return & Refund Eligible'),
    ]
    policy_type = models.CharField(
        max_length=25,
        choices=POLICY_TYPE_CHOICES,
        default='NON_RETURNABLE',
        help_text="Return policy category for this SKU"
    )
    return_window_days = models.PositiveIntegerField(
        default=0,
        help_text="Return / exchange eligibility window in days (0 for perishables / final sale)"
    )
    max_order_quantity = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Maximum units allowed per order per customer (anti-hoarding limit)"
    )

    # FSSAI Mandatory Disclosures & Nutrition Table
    nutrition_facts = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured nutrition facts: e.g. {'energy_kcal': 210, 'protein_g': 6.8, 'carbs_g': 24.5, 'fat_g': 9.2}"
    )
    allergens = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="Allergen declarations: e.g. Contains Milk solids, Soy, Wheat Gluten"
    )

    # Smart Substitutions Graph (Out-of-Stock Fallback)
    substitutes = models.ManyToManyField(
        'self',
        blank=True,
        symmetrical=False,
        related_name='substituted_by',
        help_text="Suggested alternative products if this SKU is out of stock in store"
    )

    is_exchangeable = models.BooleanField(default=False, help_text="Can this product be returned or exchanged?")
    is_loose_item = models.BooleanField(
        default=False, 
        help_text="True if this is a loose commodity/bulk item (e.g. fresh produce, pulses, grains) sold in variable pack sizes"
    )
    # Admin-only field: comma-separated keywords for smart search
    # e.g. "doodh, milk, cow milk, full cream, amul"
    # NOT exposed in the API response to frontend
    search_keywords = models.TextField(
        blank=True, 
        default='',
        help_text="Comma-separated search keywords. Example: doodh, milk, cow milk, toned milk. These are ONLY used for search and are never shown to users."
    )
    parent_product = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='variants',
        help_text="Points to parent master product if this is a weight/pack variant (e.g. 50g, 100g, 250g, 1kg)"
    )

    # Universal Variant System (FMCG, Apparel, Tech)
    variant_group = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        db_index=True,
        help_text="Universal family group identifier (e.g. 'maggi-masala', 'men-polo-shirt', 'boat-bassheads-100')"
    )
    variant_label = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        help_text="Short variant display label on selector pills: e.g. '70g', 'XL / Black', '128GB'"
    )
    VARIANT_TYPE_CHOICES = [
        ('PACK_SIZE', 'Pack Size / Weight (Grocery / FMCG)'),
        ('SIZE_COLOR', 'Apparel Size & Color (Fashion)'),
        ('STORAGE_SPEC', 'Storage & Spec (Electronics / Tech)'),
        ('FLAVOR', 'Flavor / Scent (Beverages / Personal Care)'),
    ]
    variant_type = models.CharField(
        max_length=30,
        choices=VARIANT_TYPE_CHOICES,
        default='PACK_SIZE',
        blank=True,
        null=True,
        help_text="Classification for UI variant selector rendering"
    )
    variant_attributes = models.JSONField(
        default=dict,
        blank=True,
        help_text="Structured variant key-values: e.g. {'size': 'XL', 'color': 'Black', 'storage': '128GB'}"
    )
    # Internal Retail Classification & Merchandising
    department = models.CharField(
        max_length=120,
        blank=True,
        default='',
        db_index=True,
        help_text="Internal retail department e.g. Grocery, Personal Care, Apparel, Electronics"
    )
    tags = models.JSONField(
        default=list,
        blank=True,
        help_text="Retail merchandising tags list e.g. ['bestseller', 'organic']"
    )
    is_featured = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Highlight SKU in featured customer storefront placements"
    )
    is_active = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Global storefront active toggle (requires sku_status='LIVE' for customer visibility)"
    )

    # Verification & Publishing Audit Metadata
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submitted_skus',
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_skus',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='published_skus',
    )
    published_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, default='')
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['sku_status', 'is_active', 'parent_product'], name='prod_live_parent_idx'),
            models.Index(fields=['category', 'sku_status', 'is_active'], name='prod_cat_live_idx'),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(mrp__gte=0), name='product_mrp_gte_0'),
            models.UniqueConstraint(fields=['tenant', 'barcode'], name='uniq_product_tenant_barcode'),
            models.UniqueConstraint(
                fields=['tenant', 'sku'],
                condition=models.Q(sku__isnull=False) & ~models.Q(sku=''),
                name='uniq_product_tenant_sku',
            ),
        ]

    @classmethod
    def generate_loose_barcode(cls, _retry=0):
        """Generates a unique GS1 In-Store 13-digit EAN barcode starting with prefix '20'"""
        if _retry >= 10:
            raise RuntimeError('Could not generate a unique loose item barcode after 10 attempts')
        import time, random
        t_part = int(time.time()) % 10000000
        r_part = random.randint(100, 999)
        base = f"20{t_part:07d}{r_part:03d}"
        checksum = 0
        for i, digit in enumerate(base):
            n = int(digit)
            checksum += n if i % 2 == 0 else n * 3
        check_digit = (10 - (checksum % 10)) % 10
        candidate = f"{base}{check_digit}"
        if cls.objects.filter(barcode=candidate).exists():
            return cls.generate_loose_barcode(_retry=_retry + 1)
        return candidate

    @staticmethod
    def normalize_unit(raw_unit, product_name=''):
        """
        Normalizes common typos, spelling variations, and plural forms
        into standardized clean retail units: 'g', 'kg', 'pcs', 'ml', 'L', 'pack'.
        If unit is missing, auto-detects based on common commodity names (e.g. egg, coconut -> pcs).
        """
        u = str(raw_unit or '').strip().lower()
        if u in ['g', 'gm', 'gms', 'gram', 'grams', 'gmm', 'grame', 'grms']:
            return 'g'
        elif u in ['kg', 'kgs', 'kilo', 'kilogram', 'kilograms', 'kilos']:
            return 'kg'
        elif u in ['pcs', 'pc', 'piece', 'pieces', 'unit', 'units', 'nos', 'no', 'piec', 'pce', 'item', 'items']:
            return 'pcs'
        elif u in ['ml', 'mls', 'milli', 'milliliter', 'millilitre', 'milliliters', 'millilitres']:
            return 'ml'
        elif u in ['l', 'lt', 'ltr', 'ltrs', 'liter', 'liters', 'litre', 'litres']:
            return 'L'
        elif u in ['pack', 'packs', 'packet', 'packets', 'pkt', 'pkts', 'box', 'boxes', 'pouch', 'pouches', 'pair', 'pairs']:
            return 'pack'
        elif not u:
            name_lower = str(product_name or '').lower()
            if any(k in name_lower for k in ['egg', 'ande', 'coconut', 'nariyal', 'lemon', 'nimbu', 'banana', 'kela', 'bread', 'bun', 'soap', 'brush']):
                return 'pcs'
            return 'g'
        return u

    def save(self, *args, **kwargs):
        # Normalize unit to clean standardized form (e.g. gmm -> g, piece/unit -> pcs)
        if self.unit:
            self.unit = self.normalize_unit(self.unit, self.name)
        elif self.name:
            self.unit = self.normalize_unit('', self.name)

        # Auto-generate loose item in-store barcode if loose and barcode not specified
        if self.is_loose_item and not self.barcode:
            self.barcode = self.generate_loose_barcode()

        if self.barcode:
            self.barcode = str(self.barcode).strip()

        if self.sku:
            self.sku = str(self.sku).strip()

        # Standard: SKU code equals GTIN/Barcode if not customized
        if not self.sku and self.barcode:
            self.sku = self.barcode
        elif not self.barcode and self.sku:
            self.barcode = self.sku

        # Option 2: Automatic WebP Compression & Standardized Naming ({barcode}.webp / {sku}.webp)
        crop_anchor = getattr(self, '_crop_anchor', 'center') or 'center'
        if self.image_primary and not getattr(self.image_primary, '_committed', False):
            target_stem = self.barcode or self.sku or (f"prod_{self.pk}" if self.pk else None)
            target_name = f"{target_stem}.webp" if target_stem else None
            compress_to_webp(
                self.image_primary, 
                quality=82, 
                crop_to_square=True, 
                crop_anchor=crop_anchor,
                target_filename=target_name,
                max_dimension=1000,
                upload_folder='images'
            )

        # Clean variant_group and variant_label (convert empty strings to None)
        if self.variant_group:
            self.variant_group = str(self.variant_group).strip() or None
        else:
            self.variant_group = None

        if self.variant_label:
            self.variant_label = str(self.variant_label).strip() or None

        # Sync variant_group from parent_product if not explicitly set
        if not self.variant_group and self.parent_product:
            self.variant_group = getattr(self.parent_product, 'variant_group', None) or f"group-{self.parent_product.id}"

        # Sync return policy, exchangeable status, and return window from parent_product if this is a variant
        if self.parent_product:
            if not self.is_exchangeable and self.parent_product.is_exchangeable:
                self.is_exchangeable = True
            if (not self.policy_type or self.policy_type == 'NON_RETURNABLE') and self.parent_product.policy_type and self.parent_product.policy_type != 'NON_RETURNABLE':
                self.policy_type = self.parent_product.policy_type
            if (not self.return_window_days or self.return_window_days == 0) and self.parent_product.return_window_days:
                self.return_window_days = self.parent_product.return_window_days

        # Default variant_label if empty
        if not self.variant_label:
            if self.unit and self.net_quantity:
                self.variant_label = self.weight
            elif self.name:
                self.variant_label = self.name[:50]

        super().save(*args, **kwargs)

        # Propagate return policy updates down to child variants
        if self.pk and hasattr(self, 'variants') and self.variants.exists():
            self.variants.update(
                is_exchangeable=self.is_exchangeable,
                policy_type=self.policy_type,
                return_window_days=self.return_window_days
            )

    def __str__(self):
        return str(self.name or f"Product #{self.pk}")

    @property
    def weight(self):
        val = str(self.net_quantity).rstrip('0').rstrip('.') if '.' in str(self.net_quantity) else str(self.net_quantity)
        return f"{val} {self.unit}"

    @property
    def effective_image(self):
        if self.image_primary:
            return self.image_primary
        if self.parent_product and self.parent_product.image_primary:
            return self.parent_product.image_primary
        return None

class ProductGalleryImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='gallery_images')
    image = models.ImageField(upload_to='products/gallery/')
    display_order = models.PositiveIntegerField(default=0, help_text="Display order sequence (0, 1, 2...)")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['display_order', 'id']

    def save(self, *args, **kwargs):
        if self.image and not getattr(self.image, '_committed', False):
            crop_anchor = getattr(self, '_crop_anchor', 'center') or 'center'
            target_stem = None
            if self.product_id:
                prod = getattr(self, 'product', None)
                p_code = (prod.barcode or prod.sku or f"prod_{prod.id}") if prod else None
                if p_code:
                    order = self.display_order or 0
                    target_stem = f"{p_code}_gallery_{order}"
            target_name = f"{target_stem}.webp" if target_stem else None
            compress_to_webp(
                self.image, 
                quality=82, 
                crop_to_square=True, 
                crop_anchor=crop_anchor,
                target_filename=target_name,
                max_dimension=1000,
                upload_folder='products/gallery'
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Gallery Image {self.display_order} for {self.product.name}"

class Collection(models.Model):
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, related_name='collections', null=True, blank=True)
    title = models.CharField(max_length=150)
    slug = models.SlugField(max_length=150, help_text="Used in URL. Example: durga-puja-special")
    image = models.ImageField(upload_to='collections/', blank=True, null=True, help_text="Optional header image for the collection page")
    products = models.ManyToManyField(Product, related_name='collections')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('slug', 'store')

    def save(self, *args, **kwargs):
        if self.image and not getattr(self.image, '_committed', False):
            target_name = f"{self.slug}.webp" if self.slug else None
            compress_to_webp(
                self.image,
                quality=82,
                crop_to_square=False,
                target_filename=target_name,
                max_dimension=1200,
                upload_folder='collections'
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return str(self.title or f"Collection #{self.pk}")

class Banner(models.Model):
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, related_name='banners', null=True, blank=True)
    title = models.CharField(max_length=150, help_text="Internal name for the banner")
    image = models.ImageField(upload_to='banners/', help_text="Recommended Image Size: 1080x400 pixels (Aspect ratio 2.7:1) for best UI.")
    target_url = models.CharField(max_length=255, help_text="Where should it go when clicked? Example: /collection/durga-puja-special")
    theme_color = models.CharField(max_length=7, default="#0F172A", help_text="Auto-extracted hex color")
    is_active = models.BooleanField(default=True, db_index=True)
    order = models.PositiveIntegerField(default=0, db_index=True, help_text="Lower numbers appear first")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', '-created_at']

    def save(self, *args, **kwargs):
        # Compress image before saving
        if self.image and not getattr(self.image, '_committed', False):
            from django.utils.text import slugify
            b_slug = slugify(self.title) if self.title else 'banner'
            target_name = f"{b_slug}_{self.order}.webp"
            compress_to_webp(
                self.image,
                quality=82,
                crop_to_square=False,
                target_filename=target_name,
                max_dimension=1400,
                upload_folder='banners'
            )
            
        # Calculate dominant/average color from image
        if self.image and not self.id:  # Calculate on create or if needed
            try:
                from PIL import Image
                with Image.open(self.image) as img:
                    with img.convert('RGB') as rgb_img:
                        with rgb_img.resize((1, 1)) as tiny:
                            color = tiny.getpixel((0, 0))
                self.theme_color = "#{:02x}{:02x}{:02x}".format(color[0], color[1], color[2])
            except Exception as e:
                logger.warning("Failed to extract banner color from image: %s", e)
        super().save(*args, **kwargs)

    def __str__(self):
        return str(self.title or f"Banner #{self.pk}")

class SearchQuery(models.Model):
    query = models.CharField(max_length=150, unique=True)
    count = models.PositiveIntegerField(default=1)
    last_searched = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-count', '-last_searched']

    def __str__(self):
        return f"{self.query} ({self.count})"

class ZeroSearchResult(models.Model):
    query = models.CharField(max_length=150, db_index=True)
    count = models.PositiveIntegerField(default=1)
    last_searched = models.DateTimeField(auto_now=True)
    store = models.ForeignKey('warehouse.Store', null=True, blank=True, on_delete=models.SET_NULL, related_name='zero_searches')

    class Meta:
        ordering = ['-count', '-last_searched']
        unique_together = ('query', 'store')

    def __str__(self):
        return f"{self.query} (0 results, {self.count}x)"

class SKUAuditLog(models.Model):
    """Append-only audit trail for SKU lifecycle transitions and retail updates."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='audit_logs')
    action = models.CharField(max_length=50, db_index=True)
    from_status = models.CharField(max_length=25, blank=True, default='')
    to_status = models.CharField(max_length=25, blank=True, default='')
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sku_audit_logs',
    )
    notes = models.TextField(blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'sku_audit_logs'
        ordering = ['-created_at', '-id']
        verbose_name = 'SKU Audit Log'
        verbose_name_plural = 'SKU Audit Logs'

    def __str__(self):
        return f"SKU#{self.product_id} {self.action} ({self.from_status} -> {self.to_status})"


class StoreProduct(models.Model):
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, related_name='store_products')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='store_products')
    purchase_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Internal store purchase / landing cost")
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, db_index=True)
    discount = models.CharField(max_length=50, blank=True, null=True, help_text="e.g. 10% OFF")
    stock_unit = models.CharField(max_length=30, blank=True, default='', help_text="Inventory tracking unit e.g. pcs, case, pack")
    reorder_level = models.PositiveIntegerField(default=0, help_text="Low-stock reorder threshold for this store")
    is_active = models.BooleanField(default=True, db_index=True, help_text="Is this product actively listed in this store?")
    is_recommended = models.BooleanField(default=False, db_index=True, help_text="Is this product recommended for this store?")
    expiry_date = models.DateField(null=True, blank=True, help_text="Earliest expiry date of the current stock")
    
    class Meta:
        unique_together = ('store', 'product')
        indexes = [
            models.Index(fields=['store', 'is_active'], name='sp_store_active_idx'),
            models.Index(fields=['store', 'price'], name='sp_store_price_idx'),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(price__gte=0), name='storeproduct_price_gte_0'),
        ]

    def __str__(self):
        return f"{self.product.name} at {self.store.name}"
