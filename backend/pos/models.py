from decimal import Decimal
from django.conf import settings
from django.db import models
from django.utils import timezone


class PosItem(models.Model):
    """
    Lean POS-only counter item.
    Stores ONLY essential retail/counter fields (name, barcode, price, MRP, cost,
    expiry, unit, GST, stock) without the 45+ e-commerce fields of catalog.Product.
    Can optionally link/promote to an online catalog.Product via `linked_online_product`.
    """
    store = models.ForeignKey(
        'warehouse.Store',
        on_delete=models.CASCADE,
        related_name='pos_items',
    )
    linked_online_product = models.ForeignKey(
        'catalog.Product',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='linked_pos_items',
        help_text="Optional link if this POS item is promoted to or synced with an Online SKU",
    )
    name = models.CharField(max_length=200, db_index=True)
    barcode = models.CharField(max_length=100, db_index=True)
    sku = models.CharField(max_length=100, blank=True, default='', db_index=True, help_text="Editable SKU ID (defaults to primary GTIN)")
    selling_price = models.DecimalField(max_digits=10, decimal_places=2)
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    purchase_cost = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    expiry_date = models.DateField(null=True, blank=True, db_index=True)
    stock_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    unit = models.CharField(max_length=20, default='pcs')
    is_loose_item = models.BooleanField(default=False)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    hsn_code = models.CharField(max_length=20, blank=True, default='')
    is_returnable = models.BooleanField(default=True, db_index=True)
    return_window_days = models.PositiveSmallIntegerField(default=7)
    category = models.ForeignKey(
        'catalog.Category',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pos_items',
    )
    brand = models.ForeignKey(
        'catalog.Brand',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pos_items',
    )
    vendor = models.ForeignKey(
        'vendors.Vendor',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pos_items',
        help_text="Optional supplier / distributor / consignment partner for this POS item",
    )
    search_keywords = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_pos_items',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'pos_items'
        ordering = ['name', 'id']
        constraints = [
            models.UniqueConstraint(fields=['store', 'barcode'], name='pos_item_store_barcode_uniq'),
            models.CheckConstraint(condition=models.Q(selling_price__gte=0), name='pos_item_selling_price_gte_0'),
            models.CheckConstraint(condition=models.Q(stock_quantity__gte=0), name='pos_item_stock_gte_0'),
        ]
        indexes = [
            models.Index(fields=['store', 'is_active'], name='pos_item_store_active_idx'),
        ]

    @classmethod
    def generate_pos_barcode(cls, store_id=None, is_loose=False, _retry=0):
        """Generate a unique 13-digit in-store EAN-13 barcode (prefix '23' for loose items, '22' for packaged POS items; avoids GS1 scale prefix '20'/'21')."""
        if _retry >= 10:
            raise RuntimeError('Could not generate a unique POS barcode after 10 attempts')
        import random
        import time
        prefix = '23' if is_loose else '22'
        t_part = int(time.time()) % 10000000
        r_part = random.randint(100, 999)
        base = f"{prefix}{t_part:07d}{r_part:03d}"
        checksum = 0
        for i, digit in enumerate(base):
            n = int(digit)
            checksum += n if i % 2 == 0 else n * 3
        check_digit = (10 - (checksum % 10)) % 10
        candidate = f"{base}{check_digit}"
        qs = cls.objects.filter(barcode=candidate)
        if store_id:
            qs = qs.filter(store_id=store_id)
        if qs.exists():
            return cls.generate_pos_barcode(store_id=store_id, is_loose=is_loose, _retry=_retry + 1)
        return candidate

    def save(self, *args, **kwargs):
        if self.barcode:
            self.barcode = str(self.barcode).strip()
        if not self.barcode:
            self.barcode = self.generate_pos_barcode(store_id=self.store_id, is_loose=bool(self.is_loose_item))
        if not (self.sku or '').strip():
            self.sku = self.barcode
        else:
            self.sku = str(self.sku).strip()
        if not self.mrp or self.mrp <= Decimal('0.00'):
            self.mrp = self.selling_price
        elif self.selling_price and self.selling_price > self.mrp:
            raise ValueError(
                f"Selling price (₹{self.selling_price}) cannot exceed printed MRP (₹{self.mrp}) — Legal Metrology compliance."
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.barcode}) @ ₹{self.selling_price}"


class PosItemBatch(models.Model):
    """Lightweight FEFO batch tracking for lean POS items (expiry & purchase cost)."""
    pos_item = models.ForeignKey(PosItem, on_delete=models.CASCADE, related_name='batches')
    vendor = models.ForeignKey(
        'vendors.Vendor',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='pos_item_batches',
    )
    invoice_number = models.CharField(max_length=80, blank=True, default='')
    cost_pending = models.BooleanField(default=False)
    batch_number = models.CharField(max_length=80)
    purchase_cost = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    selling_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Optional per-batch selling price override")
    expiry_date = models.DateField(null=True, blank=True)
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'pos_item_batches'
        ordering = ['expiry_date', 'created_at']
        indexes = [
            models.Index(fields=['pos_item', 'expiry_date'], name='pos_batch_item_exp_idx'),
        ]

    def __str__(self):
        return f"{self.pos_item.name} - {self.batch_number} ({self.quantity})"
