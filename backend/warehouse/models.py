import datetime
from decimal import Decimal
from django.db import models


class Tenant(models.Model):
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=80, unique=True)
    is_active = models.BooleanField(default=True)
    onboarding_completed = models.BooleanField(default=False)
    onboarding_completed_at = models.DateTimeField(null=True, blank=True)
    license_key_hash = models.CharField(max_length=128, blank=True, default='')
    license_verified_at = models.DateTimeField(null=True, blank=True)
    license_plan = models.CharField(max_length=40, blank=True, default='STANDARD')
    # Per-tenant GS1 / DataKart API configuration (private FMCG catalog imports)
    GS1_PROVIDER_CHOICES = [
        ('DATAKART', 'GS1 India DataKart'),
        ('OPEN_FOOD_FACTS', 'Open Food Facts (Free)'),
        ('CUSTOM_HTTP', 'Custom Barcode API'),
    ]
    gs1_api_enabled = models.BooleanField(default=False, help_text="Enable per-tenant GS1 / Barcode API lookup for FMCG imports")
    gs1_api_provider = models.CharField(max_length=30, choices=GS1_PROVIDER_CHOICES, default='DATAKART')
    gs1_api_url = models.CharField(max_length=255, blank=True, default='')
    gs1_api_key = models.TextField(blank=True, default='', help_text="Tenant-owned GS1 / DataKart API key (masked in responses)")
    # Full Business / Company Registration Profile (collected at first-time signup)
    legal_name = models.CharField(max_length=180, blank=True, default='')
    business_type = models.CharField(max_length=60, blank=True, default='GENERAL_GROCERY')
    owner_name = models.CharField(max_length=120, blank=True, default='')
    owner_phone = models.CharField(max_length=32, blank=True, default='')
    owner_email = models.CharField(max_length=160, blank=True, default='')
    gstin = models.CharField(max_length=24, blank=True, default='')
    business_address = models.TextField(blank=True, default='')
    city = models.CharField(max_length=80, blank=True, default='')
    state = models.CharField(max_length=80, blank=True, default='')
    pincode = models.CharField(max_length=16, blank=True, default='')
    country = models.CharField(max_length=60, blank=True, default='India')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('name', 'id')

    def __str__(self):
        return self.name


def default_tenant_id():
    # Use values_list('id') so early migrations calling this default never SELECT
    # columns added in later migrations (e.g. gs1_api_enabled on a fresh DB).
    existing_id = Tenant.objects.filter(slug='default').values_list('id', flat=True).first()
    if existing_id is not None:
        return existing_id
    tenant = Tenant.objects.create(slug='default', name='ExiDash')
    return tenant.pk


class Store(models.Model):
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name='stores',
        default=default_tenant_id,
    )
    name = models.CharField(max_length=100)
    address = models.TextField()
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    delivery_radius_km = models.DecimalField(max_digits=5, decimal_places=2, default=5.0) # 5 km default radius
    short_code = models.CharField(max_length=20, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    STORE_TYPE_CHOICES = [
        ('MEGA_STORE', 'Mega Store (Hub & Procurement Center)'),
        ('DARK_STORE', 'Dark Store (Online Delivery Only)'),
        ('SUPER_STORE', 'Super Store (Walk-in & POS Counter Only)'),
        ('RETAIL_STORE', 'Super Store (Legacy Code)'),
    ]
    store_type = models.CharField(
        max_length=30,
        choices=STORE_TYPE_CHOICES,
        default='DARK_STORE',
        help_text="Store operating classification"
    )
    parent_hub = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='child_stores',
        limit_choices_to={'store_type': 'MEGA_STORE'},
        help_text="Linked parent Mega Store HQ Hub for multi-branch chains (null for standalone stores & Mega Hubs).",
    )

    # Store Operating Hours & Delivery Status
    opening_time = models.TimeField(default=datetime.time(6, 0), help_text="Daily opening time for online deliveries (default: 06:00 AM)")
    closing_time = models.TimeField(default=datetime.time(22, 0), help_text="Daily closing time for online deliveries (default: 10:00 PM)")

    DELIVERY_STATUS_CHOICES = [
        ('AUTO', 'Automatic (Follows Operating Hours)'),
        ('OPEN', 'Force Open (Deliveries Active)'),
        ('PAUSED_RAIN', 'Paused: Heavy Rain / Bad Weather'),
        ('PAUSED_AUDIT', 'Paused: Store Inventory Audit / Restocking'),
        ('PAUSED_RIDERS', 'Paused: High Demand / All Riders Busy'),
        ('PAUSED_CUSTOM', 'Paused: Custom Emergency Notice'),
    ]
    delivery_status = models.CharField(
        max_length=30,
        choices=DELIVERY_STATUS_CHOICES,
        default='AUTO',
        help_text="Operating status of online delivery for this store"
    )
    custom_closed_reason = models.TextField(
        blank=True,
        null=True,
        help_text="Custom message displayed to customers when PAUSED_CUSTOM is selected"
    )
    
    # Store-specific Settings & Fees
    delivery_fee_per_km = models.DecimalField(max_digits=10, decimal_places=2, default=3.00, help_text="Delivery fee charged per kilometer")
    handling_fee = models.DecimalField(max_digits=10, decimal_places=2, default=5.00, help_text="Flat handling or packaging fee per order")
    surge_fee = models.DecimalField(max_digits=10, decimal_places=2, default=10.00, help_text="Extra charge during high demand, rain, or night")
    is_surge_active = models.BooleanField(default=False, help_text="Toggle to apply the surge fee on new orders")
    free_delivery_threshold = models.DecimalField(max_digits=10, decimal_places=2, default=500.00, help_text="Orders above this amount get free delivery")
    # Store-specific Company & Legal Settings
    pos_display_name = models.CharField(max_length=150, blank=True, null=True, default="", help_text="Retail brand name printed on POS receipts and shelf tags (defaults to Store Name if blank)")
    logo = models.ImageField(upload_to='store_logos/', null=True, blank=True, help_text="Optional brand logo printed on receipts, PDFs, digital bills, and thermal printers.")
    upi_id = models.CharField(max_length=100, blank=True, null=True, default="", help_text="Store UPI ID / VPA for dynamic POS QR code payments (e.g. merchant@icici / 9876543210@paytm)")
    gstin = models.CharField(max_length=20, blank=True, null=True, help_text="Store GSTIN")
    support_phone = models.CharField(max_length=30, blank=True, null=True, default="", help_text="Customer Support Helpline Phone Number printed on receipts")
    support_email = models.EmailField(blank=True, null=True, help_text="Store Support Email")
    website_url = models.URLField(blank=True, null=True, help_text="Store Website URL")
    return_policy_text = models.TextField(blank=True, null=True, default="7-day exchange on eligible sealed packaged goods with original receipt. Perishables and final sale items strictly excluded once accepted.", help_text="Return policy printed on receipts")

    # Customizable Bill / Receipt Templates & Field Visibility
    BILL_TEMPLATE_CHOICES = [
        ('CLASSIC_THERMAL', 'Classic Retail (Standard Thermal)'),
        ('MODERN_CLEAN', 'Modern Clean (Supermarket & Cafe)'),
        ('COMPACT_MINI', 'Compact Saver (Low Paper Usage)'),
        ('GST_FORMAL', 'Formal Tax Invoice (Bordered GST)'),
        ('BRANDED_BOUTIQUE', 'Branded Store (Apparel & Gift)'),
    ]
    bill_template = models.CharField(
        max_length=30,
        choices=BILL_TEMPLATE_CHOICES,
        default='CLASSIC_THERMAL',
        help_text="Selected bill/receipt visual layout template for POS print and digital e-bills."
    )
    invoice_prefix = models.CharField(
        max_length=16,
        blank=True,
        default='',
        help_text="Per-store invoice prefix e.g. BRS, DRK1, EXI (defaults to short_code or EXI)."
    )

    def get_effective_invoice_prefix(self):
        raw = (self.invoice_prefix or self.short_code or '').strip().upper()
        cleaned = ''.join(ch for ch in raw if ch.isalnum())[:12]
        if cleaned and cleaned not in ('EXI', 'ED'):
            return cleaned
        # Derive clean short code from Store Name (e.g. "My Retail Store" -> "MRS", "City Mart" -> "CM")
        words = [''.join(c for c in w if c.isalnum()) for w in (self.name or '').upper().split()]
        words = [w for w in words if w]
        if len(words) >= 2:
            derived = ''.join(w[0] for w in words[:4])[:6]
        elif len(words) == 1:
            derived = words[0][:4]
        else:
            derived = ''
        return derived or cleaned or 'STR'

    def generate_next_invoice_number(self, channel='POS'):
        """Atomically generate sequential store-wide invoice number, e.g. BRS-POS-202612-0001.
        Safe across 5+ concurrent billing counters using row-level select_for_update() locking
        and integer sequencing (no 9999 string-sort overflow).
        """
        from django.db import IntegrityError, transaction
        from django.utils import timezone
        from orders.models import Order

        ch_code = 'ONL' if str(channel).upper() in ('ONLINE', 'ONL', 'DARK_STORE') else 'POS'
        period = timezone.localtime(timezone.now()).strftime('%Y%m')
        prefix = f"{self.get_effective_invoice_prefix()}-{ch_code}-{period}-"

        with transaction.atomic():
            seq_row = (
                StoreInvoiceSequence.objects.select_for_update()
                .filter(store_id=self.id, channel=ch_code, period=period)
                .first()
            )
            if seq_row is None:
                # Seed from any pre-existing invoices for this period (numeric max, safe past 9999)
                max_existing = 0
                for inv in (
                    Order.objects.filter(tenant_id=self.tenant_id, invoice_number__startswith=prefix)
                    .values_list('invoice_number', flat=True)
                ):
                    tail = str(inv or '').rsplit('-', 1)[-1]
                    if tail.isdigit():
                        val = int(tail)
                        if val > max_existing:
                            max_existing = val
                try:
                    with transaction.atomic():
                        seq_row = StoreInvoiceSequence.objects.create(
                            store_id=self.id,
                            channel=ch_code,
                            period=period,
                            last_seq=max_existing,
                        )
                except IntegrityError:
                    seq_row = (
                        StoreInvoiceSequence.objects.select_for_update()
                        .get(store_id=self.id, channel=ch_code, period=period)
                    )

            seq_row.last_seq += 1
            seq_row.save(update_fields=['last_seq', 'updated_at'])
            seq = seq_row.last_seq

        return f"{prefix}{seq:04d}"
    bill_config = models.JSONField(
        default=dict,
        blank=True,
        help_text="Per-store receipt field toggles (logo, GST, cashier, customer, SKU, MRP, savings, QR, policy, tagline, footer)."
    )
    terminal_config = models.JSONField(
        default=dict,
        blank=True,
        help_text="DB-backed operational POS/printer/label settings synced across devices (paper_width, pos_view_mode, auto_print, bag_pricing, barcode defaults, audio mutes)."
    )

    # Operational Bin Tracking & Business Vertical Preset
    BUSINESS_PROFILE_CHOICES = [
        ('GENERAL_GROCERY', 'Grocery & Convenience'),
        ('SUPERMARKET', 'Supermarket / Hypermarket'),
        ('CLOTHING_APPAREL', 'Clothing & Apparel'),
        ('PHARMACY', 'Pharmacy / Medical Store'),
        ('ELECTRONICS', 'Electronics & General Retail'),
    ]
    bin_tracking_enabled = models.BooleanField(
        default=True,
        help_text="When disabled (small shop / pharmacy / clothing retail), stock auto-assigns to a default floor bin and goes live immediately after receiving."
    )
    partner_portal_enabled = models.BooleanField(
        default=False,
        help_text="When enabled, exposes a dedicated public Partner Portal URL (/partners/<tenant>/<store_code>) for consignment partner onboarding and self-service."
    )
    business_profile = models.CharField(
        max_length=30,
        choices=BUSINESS_PROFILE_CHOICES,
        default='GENERAL_GROCERY',
        help_text="Business vertical preset for barcode tags, receiving defaults, and UI hints."
    )

    # POS Customer Phone Loyalty & Profit Shield Settings
    pos_loyalty_enabled = models.BooleanField(default=True, help_text="Enable cumulative milestone discount suggestions on POS when customer phone is selected")
    min_profit_floor_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('8.00'), help_text="Minimum store gross profit % (on selling price) kept in hand before suggesting loyalty discounts (e.g. 8.00 or 10.00)")
    min_profit_floor_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Minimum net profit amount in ₹ kept in hand before allowing loyalty discounts")
    loyalty_require_zero_due = models.BooleanField(default=False, help_text="Block milestone discount redemptions if customer still has unpaid Pay Later dues")

    # WhatsApp Business API & Automated Alert Settings (API-Only — No Manual wa.me)
    WHATSAPP_PROVIDER_CHOICES = [
        ('META_CLOUD', 'Meta WhatsApp Cloud API'),
        ('INTERAKT', 'Interakt WhatsApp API'),
        ('GENERIC_WEBHOOK', 'Custom HTTP Webhook API'),
    ]
    whatsapp_api_enabled = models.BooleanField(default=False, help_text="Master toggle for server-side WhatsApp Business API dispatch")
    whatsapp_provider = models.CharField(max_length=24, choices=WHATSAPP_PROVIDER_CHOICES, default='META_CLOUD')
    whatsapp_api_url = models.CharField(max_length=255, blank=True, default='https://graph.facebook.com/v20.0')
    whatsapp_phone_number_id = models.CharField(max_length=100, blank=True, default='', help_text="Meta Cloud API Phone Number ID")
    whatsapp_api_token = models.TextField(blank=True, default='', help_text="API Access Token / Secret Key (masked in API responses)")
    whatsapp_bill_enabled = models.BooleanField(default=False, help_text="Automatically send digital bills via WhatsApp API on POS & Online checkout")
    whatsapp_bill_template = models.CharField(max_length=120, blank=True, default='', help_text="Optional approved WhatsApp template name for bills")
    paylater_alert_enabled = models.BooleanField(default=False, help_text="Automatically send monthly Pay Later due alerts via WhatsApp API")
    paylater_alert_start_day = models.PositiveSmallIntegerField(default=25, help_text="Day of month alerts start (1-31)")
    paylater_alert_end_day = models.PositiveSmallIntegerField(default=30, help_text="Day of month alerts end (1-31)")
    paylater_alert_start_time = models.TimeField(default=datetime.time(9, 0), help_text="Daily alert window start time (IST)")
    paylater_alert_end_time = models.TimeField(default=datetime.time(20, 0), help_text="Daily alert window end time (IST)")
    paylater_alert_template = models.CharField(max_length=120, blank=True, default='', help_text="Optional approved WhatsApp template name for Pay Later due alerts")

    class Meta:
        indexes = [
            models.Index(fields=['is_active', 'store_type'], name='store_active_type_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['tenant', 'short_code'],
                condition=models.Q(short_code__isnull=False) & ~models.Q(short_code=''),
                name='uniq_store_tenant_short_code',
            ),
        ]

    def save(self, *args, **kwargs):
        if self.store_type == 'RETAIL_STORE':
            self.store_type = 'SUPER_STORE'
        if self.store_type in ('SUPER_STORE', 'MEGA_STORE'):
            self.delivery_fee_per_km = Decimal('0.00')
            self.handling_fee = Decimal('0.00')
            self.surge_fee = Decimal('0.00')
            self.is_surge_active = False
        if self.store_type == 'MEGA_STORE':
            self.bin_tracking_enabled = True
            self.parent_hub = None
        if self.store_type == 'DARK_STORE':
            # Online Dark Stores ALWAYS require rack/bin tracking for pick & pack accuracy
            self.bin_tracking_enabled = True
        if not (self.pos_display_name or '').strip() and (self.name or '').strip():
            self.pos_display_name = self.name.strip()
        super().save(*args, **kwargs)
        self._sync_channel_profile_tables()
        try:
            from django.core.cache import cache
            cache.delete('geofence_active_stores_v1')
            cache.delete('system_has_mega_store_v1')
            cache.delete('system_has_super_store_v1')
            if self.tenant_id:
                cache.delete(f'tenant_has_mega_store_v1_{self.tenant_id}')
                cache.delete(f'tenant_has_super_store_v1_{self.tenant_id}')
                cache.delete(f'tenant_has_dark_store_v1_{self.tenant_id}')
        except Exception:
            pass

    def _sync_channel_profile_tables(self):
        if self.store_type == 'DARK_STORE':
            DarkStoreOnlineConfig.objects.update_or_create(
                store=self,
                defaults={
                    'delivery_radius_km': self.delivery_radius_km,
                    'opening_time': self.opening_time,
                    'closing_time': self.closing_time,
                    'delivery_status': self.delivery_status,
                    'custom_closed_reason': self.custom_closed_reason,
                    'delivery_fee_per_km': self.delivery_fee_per_km,
                    'handling_fee': self.handling_fee,
                    'surge_fee': self.surge_fee,
                    'is_surge_active': self.is_surge_active,
                    'free_delivery_threshold': self.free_delivery_threshold,
                },
            )
            SuperStorePosConfig.objects.filter(store=self).delete()
        elif self.store_type == 'SUPER_STORE':
            SuperStorePosConfig.objects.update_or_create(
                store=self,
                defaults={
                    'pos_display_name': (self.pos_display_name or self.name or '').strip(),
                    'upi_id': self.upi_id or '',
                    'gstin': self.gstin or '',
                    'support_phone': self.support_phone or '',
                    'support_email': self.support_email or '',
                    'website_url': self.website_url or '',
                    'return_policy_text': self.return_policy_text or '',
                    'pos_loyalty_enabled': bool(self.pos_loyalty_enabled),
                    'min_profit_floor_pct': self.min_profit_floor_pct,
                    'min_profit_floor_amount': self.min_profit_floor_amount,
                    'loyalty_require_zero_due': bool(self.loyalty_require_zero_due),
                },
            )
            DarkStoreOnlineConfig.objects.filter(store=self).delete()
            DeliveryZone.objects.filter(store=self).delete()
        else:
            DarkStoreOnlineConfig.objects.filter(store=self).delete()
            SuperStorePosConfig.objects.filter(store=self).delete()
            DeliveryZone.objects.filter(store=self).delete()

    def __str__(self):
        return self.name or f"Store #{self.pk}"


class DarkStoreOnlineConfig(models.Model):
    """Modular configuration table strictly for Online Dark Stores (delivery, geofence & hours)."""
    store = models.OneToOneField(Store, on_delete=models.CASCADE, related_name='online_config')
    delivery_radius_km = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('5.00'))
    opening_time = models.TimeField(default=datetime.time(6, 0))
    closing_time = models.TimeField(default=datetime.time(22, 0))
    delivery_status = models.CharField(max_length=30, default='AUTO')
    custom_closed_reason = models.TextField(blank=True, null=True)
    delivery_fee_per_km = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('3.00'))
    handling_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('5.00'))
    surge_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('10.00'))
    is_surge_active = models.BooleanField(default=False)
    free_delivery_threshold = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('500.00'))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'warehouse_dark_store_configs'


class SuperStorePosConfig(models.Model):
    """Modular configuration table strictly for Walk-in Super Stores (POS counter, UPI QR & loyalty)."""
    store = models.OneToOneField(Store, on_delete=models.CASCADE, related_name='pos_config')
    pos_display_name = models.CharField(max_length=150, blank=True, default='')
    upi_id = models.CharField(max_length=100, blank=True, default='')
    gstin = models.CharField(max_length=20, blank=True, default='')
    support_phone = models.CharField(max_length=30, blank=True, default='')
    support_email = models.EmailField(blank=True, default='')
    website_url = models.URLField(blank=True, default='')
    return_policy_text = models.TextField(blank=True, default='')
    pos_loyalty_enabled = models.BooleanField(default=True)
    min_profit_floor_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('8.00'))
    min_profit_floor_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    loyalty_require_zero_due = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'warehouse_super_store_configs'

class Zone(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='zones')
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20)

    def __str__(self):
        return f"{self.store.short_code or 'WH'}-{self.code}"

class Rack(models.Model):
    zone = models.ForeignKey(Zone, on_delete=models.CASCADE, related_name='racks')
    rack_number = models.PositiveIntegerField()

    def __str__(self):
        return f"{self.zone}-{self.rack_number}"

class Shelf(models.Model):
    rack = models.ForeignKey(Rack, on_delete=models.CASCADE, related_name='shelves')
    shelf_code = models.CharField(max_length=10)
    level = models.PositiveIntegerField(default=1)

    def __str__(self):
        return f"{self.rack}-{self.shelf_code}"

class Bin(models.Model):
    shelf = models.ForeignKey(Shelf, on_delete=models.CASCADE, related_name='bins')
    bin_number = models.PositiveIntegerField()
    
    @property
    def barcode(self):
        wh = self.shelf.rack.zone.store
        wh_code = (wh.short_code or wh.name.replace(' ', '')[:4]).upper()
        aisle = self.shelf.rack.zone.code.upper()
        if aisle == 'DMG':
            return f"{wh_code}-DMG-BIN"
        rack = self.shelf.rack.rack_number
        shelf = self.shelf.shelf_code.upper()
        return f"{wh_code}-{aisle}-{rack}-{shelf}-{self.bin_number}"

    def __str__(self):
        return self.barcode or f"Bin #{self.pk}"

    @classmethod
    def resolve_from_barcode(cls, store, bin_barcode):
        if not bin_barcode or not store:
            return None
        bin_barcode = str(bin_barcode).strip().upper()
        wh_code = (store.short_code or store.name.replace(' ', '')[:4]).upper()

        # Dedicated Damaged Quarantine Bin (e.g. BRS-DMG-BIN)
        if bin_barcode in [f"{wh_code}-DMG-BIN", "DMG-BIN", "BRS-DMG-BIN", "DAMAGED-BIN"]:
            dmg_bin = cls.objects.filter(shelf__rack__zone__store=store, shelf__rack__zone__code__iexact='DMG').first()
            if dmg_bin:
                return dmg_bin
            from inventory.services import get_or_create_damaged_bin
            return get_or_create_damaged_bin(store)

        parts = bin_barcode.split('-')
        if len(parts) >= 4:
            bin_no = parts[-1]
            shelf_code = parts[-2]
            rack_no = parts[-3]
            zone_code = parts[-4]
            try:
                bin_obj = cls.objects.filter(
                    shelf__rack__zone__store=store,
                    shelf__rack__zone__code__iexact=zone_code,
                    shelf__rack__rack_number=int(rack_no),
                    shelf__shelf_code__iexact=shelf_code,
                    bin_number=int(bin_no)
                ).first()
                if bin_obj:
                    return bin_obj
            except (ValueError, cls.DoesNotExist, IndexError):
                pass
        if bin_barcode.isdigit():
            b = cls.objects.filter(id=int(bin_barcode), shelf__rack__zone__store=store).first()
            if b:
                return b
        # Safe fallback over computed @property barcode within the store
        for b in cls.objects.filter(shelf__rack__zone__store=store).select_related('shelf__rack__zone__store'):
            if (b.barcode or '').upper() == bin_barcode:
                return b
        return None

class StagingBin(models.Model):
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='staging_bins',
        db_index=True,
    )
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='staging_bins')
    barcode = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'barcode'], name='uniq_stagingbin_tenant_barcode'),
        ]
    
    def __str__(self):
        return self.barcode or f"StagingBin #{self.pk}"


class DeliveryZone(models.Model):
    ZONE_TYPE_CHOICES = [
        ('POLYGON', 'Polygon Boundary'),
        ('CIRCLE', 'Circular Radius'),
    ]

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='delivery_zones')
    name = models.CharField(max_length=120, help_text="e.g. Zone 1 - Koramangala East, Sector 4 Pocket")
    zone_type = models.CharField(max_length=20, choices=ZONE_TYPE_CHOICES, default='POLYGON')
    
    # POLYGON: [[lat, lng], [lat, lng], ...]
    # CIRCLE: {"center": [lat, lng], "radius_km": 3.5}
    coordinates = models.JSONField(
        default=list,
        help_text="Polygon coordinates list of [lat, lng] or Circle dict {'center': [lat, lng], 'radius_km': r}"
    )
    
    color = models.CharField(max_length=30, default='#10B981', help_text="Hex color for visualization on map")
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Optional custom delivery fee for this zone")
    min_order_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Optional minimum order amount for this zone")
    estimated_delivery_time = models.CharField(max_length=50, blank=True, null=True, help_text="e.g. 10-15 MINS")
    is_active = models.BooleanField(default=True, help_text="Delivery is active in this zone")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        indexes = [
            models.Index(fields=['store', 'is_active'], name='dzone_store_active_idx'),
        ]

    def __str__(self):
        return f"{self.store.name} - {self.name} ({self.zone_type})"


class StoreInvoiceSequence(models.Model):
    """Atomic per-store, per-channel, per-month invoice counter (concurrency-safe across multi-counter POS)."""
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='invoice_sequences')
    channel = models.CharField(max_length=8, default='POS')
    period = models.CharField(max_length=8)  # YYYYMM
    last_seq = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['store', 'channel', 'period'], name='uniq_store_inv_seq_period'),
        ]

    def __str__(self):
        return f"{self.store_id}:{self.channel}:{self.period}={self.last_seq}"

