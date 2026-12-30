"""Double-Entry Accounting models: Chart of Accounts, immutable Journal Entries & Lines."""
from decimal import Decimal
from django.conf import settings
from django.db import models
from django.utils import timezone


class Account(models.Model):
    ACCOUNT_TYPES = (
        ('ASSET', 'Asset'),
        ('LIABILITY', 'Liability'),
        ('EQUITY', 'Equity'),
        ('REVENUE', 'Revenue'),
        ('EXPENSE', 'Expense'),
    )
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        related_name='accounting_accounts',
        db_index=True,
    )
    store = models.ForeignKey(
        'warehouse.Store',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='accounting_accounts',
        db_index=True,
    )
    code = models.CharField(max_length=20)
    name = models.CharField(max_length=120)
    account_type = models.CharField(max_length=15, choices=ACCOUNT_TYPES, db_index=True)
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='children')
    opening_balance = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    is_system = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['code', 'name']
        unique_together = ('tenant', 'store', 'code')

    def __str__(self):
        return f"{self.code} - {self.name} ({self.account_type})"


class JournalEntry(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        related_name='journal_entries',
        db_index=True,
    )
    store = models.ForeignKey(
        'warehouse.Store',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='journal_entries',
        db_index=True,
    )
    entry_number = models.CharField(max_length=40, db_index=True)
    entry_date = models.DateField(default=timezone.localdate, db_index=True)
    reference_type = models.CharField(max_length=40, default='MANUAL', db_index=True)
    reference_id = models.CharField(max_length=64, blank=True, default='', db_index=True)
    description = models.CharField(max_length=255)
    is_posted = models.BooleanField(default=True)
    is_reversed = models.BooleanField(default=False)
    reversed_by = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='reversal_of')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-entry_date', '-id']
        indexes = [
            models.Index(fields=['tenant', 'store', 'reference_type', 'reference_id']),
        ]

    def __str__(self):
        return f"{self.entry_number} · {self.description[:40]}"


class JournalLine(models.Model):
    journal = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name='lines')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='journal_lines')
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    narration = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f"{self.account.code}: Dr {self.debit} / Cr {self.credit}"


class StaffSecurityPin(models.Model):
    """Salted hashed 4–6 digit Manager/Cashier Override PIN for sensitive POS actions."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='security_pin')
    pin_hash = models.CharField(max_length=128)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"PIN for {self.user}"


class ProductBarcode(models.Model):
    """Supports multiple barcodes per item (manufacturer EAN-13 + internal store barcodes)."""
    BARCODE_TYPES = (
        ('EAN13', 'EAN-13'),
        ('EAN8', 'EAN-8'),
        ('CODE128', 'Code 128'),
        ('INTERNAL', 'Internal Store'),
        ('SUPPLIER', 'Supplier Barcode'),
        ('QR', 'QR Code'),
    )
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.CASCADE, related_name='product_barcodes', db_index=True)
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, null=True, blank=True, related_name='product_barcodes', db_index=True)
    pos_item = models.ForeignKey('pos.PosItem', on_delete=models.CASCADE, null=True, blank=True, related_name='extra_barcodes')
    product = models.ForeignKey('catalog.Product', on_delete=models.CASCADE, null=True, blank=True, related_name='extra_barcodes')
    barcode = models.CharField(max_length=64, db_index=True)
    barcode_type = models.CharField(max_length=15, choices=BARCODE_TYPES, default='INTERNAL')
    is_primary = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('tenant', 'barcode')
        ordering = ['-is_primary', '-id']

    def __str__(self):
        return f"{self.barcode} ({self.barcode_type})"


class SupplierReturn(models.Model):
    """Purchase Return / Supplier Debit Note record for damaged or expired inward goods."""
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.CASCADE, related_name='supplier_returns', db_index=True)
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, null=True, blank=True, related_name='supplier_returns')
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.PROTECT, related_name='purchase_returns')
    debit_note_number = models.CharField(max_length=40, db_index=True)
    item_name = models.CharField(max_length=200)
    barcode = models.CharField(max_length=64, blank=True, default='')
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2)
    total_amount = models.DecimalField(max_digits=14, decimal_places=2)
    reason = models.CharField(max_length=255, default='Damaged / Expired')
    status = models.CharField(max_length=20, default='COMPLETED')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']

    def __str__(self):
        return f"{self.debit_note_number} · {self.vendor} · ₹{self.total_amount}"

