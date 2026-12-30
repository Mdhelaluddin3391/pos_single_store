from decimal import Decimal
from django.db import models
from django.conf import settings
from catalog.models import Product
from warehouse.models import Store, Bin, default_tenant_id

class InventoryBatch(models.Model):
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.CASCADE, default=default_tenant_id, related_name='inventory_batches', db_index=True)
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='batches')
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.SET_NULL, null=True, blank=True, related_name='batches')
    batch_number = models.CharField(max_length=100)
    manufacture_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    purchase_price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Cost price per unit for this batch")
    cost_pending = models.BooleanField(default=False, db_index=True, help_text="True if received on challan without finalized purchase price yet")
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Printed MRP on packaging for this batch")
    selling_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Optional per-batch selling price override (for multi-MRP / multi-price batches)")
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        indexes = [
            models.Index(fields=['product', 'expiry_date'], name='inv_batch_prod_exp_idx'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'batch_number'], name='uniq_invbatch_tenant_number'),
        ]

    def __str__(self):
        vendor_label = f" ({self.vendor.name})" if self.vendor else ""
        return f"{self.product.name}{vendor_label} - Batch {self.batch_number}"

class Inventory(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='inventory')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='inventory')
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.SET_NULL, null=True, blank=True, related_name='inventory_records')
    batch = models.ForeignKey(InventoryBatch, on_delete=models.SET_NULL, null=True, blank=True)
    bin = models.ForeignKey(Bin, on_delete=models.SET_NULL, null=True, blank=True)
    
    on_hand = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    reserved = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    quarantined = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000')) # For expired/damaged items
    
    @property
    def available(self):
        return self.on_hand - self.reserved - self.quarantined

    class Meta:
        unique_together = ('store', 'product', 'batch', 'bin')
        indexes = [
            models.Index(fields=['store', 'product', 'on_hand'], name='inv_store_prod_stock_idx'),
            models.Index(fields=['store', 'bin'], name='inv_store_bin_idx'),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(on_hand__gte=0), name='inventory_on_hand_gte_0'),
            models.CheckConstraint(condition=models.Q(reserved__gte=0), name='inventory_reserved_gte_0'),
            models.CheckConstraint(condition=models.Q(quarantined__gte=0), name='inventory_quarantined_gte_0'),
        ]
        
    def __str__(self):
        return f"{self.product.name} at {self.store.name} ({self.available} available)"

class StockMovement(models.Model):
    MOVEMENT_TYPES = (
        ('INBOUND', 'Inbound Receiving'),
        ('PUTAWAY', 'Putaway'),
        ('PICKING', 'Picking'),
        ('ADJUSTMENT', 'Inventory Adjustment'),
        ('DAMAGE', 'Damaged/Expired'),
    )
    inventory = models.ForeignKey(Inventory, on_delete=models.CASCADE, related_name='movements')
    movement_type = models.CharField(max_length=20, choices=MOVEMENT_TYPES)
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000')) # Can be negative for picking/damage
    reference_id = models.CharField(max_length=100, blank=True) # e.g., PO Number, Order Number
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        indexes = [
            models.Index(fields=['timestamp', 'movement_type'], name='stock_mov_time_type_idx'),
        ]

    def __str__(self):
        return f"{self.movement_type} of {self.quantity} for {self.inventory.product.name}"

class CycleCount(models.Model):
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('IN_PROGRESS', 'In Progress'),
        ('COMPLETED', 'Completed'),
    )
    store = models.ForeignKey(Store, on_delete=models.CASCADE)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    created_at = models.DateTimeField(auto_now_add=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['store', 'status'], name='cyclecount_store_st_idx'),
        ]

class CycleCountItem(models.Model):
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('COUNTED', 'Counted'),
    )
    cycle_count = models.ForeignKey(CycleCount, on_delete=models.CASCADE, related_name='items')
    inventory = models.ForeignKey(Inventory, on_delete=models.CASCADE)
    system_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000')) # Snapshot of on_hand when job is created
    counted_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')

    @property
    def variance(self):
        if self.counted_quantity is not None:
            return self.counted_quantity - self.system_quantity
        return Decimal('0.000')

class InboundLog(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='inbound_logs')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='inbound_logs')
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.SET_NULL, null=True, blank=True, related_name='inbound_logs')
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    total_price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Total price for the received quantity")
    per_piece_price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Calculated as total_price / quantity")
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="MRP per piece")
    manufacture_date = models.DateField(null=True, blank=True, help_text="Manufacturing Date (MFD) if provided")
    expiry_date = models.DateField(null=True, blank=True)
    bin_location = models.ForeignKey(Bin, on_delete=models.SET_NULL, null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)

    class Meta:
        indexes = [
            models.Index(fields=['store', 'timestamp'], name='inbound_store_ts_idx'),
        ]

    def __str__(self):
        return f"Inbound {self.quantity} of {self.product.name} @ {self.store.name}"


class PurchaseOrder(models.Model):
    STATUS_CHOICES = (
        ('DRAFT', 'Draft'),
        ('CONFIRMED', 'Confirmed'),
        ('DISPATCHED_WHATSAPP', 'Dispatched on WhatsApp'),
        ('PARTIALLY_RECEIVED', 'Partially Received'),
        ('COMPLETED', 'Fully Received & Completed'),
        ('CANCELLED', 'Cancelled'),
    )
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.CASCADE, default=default_tenant_id, related_name='purchase_orders', db_index=True)
    po_number = models.CharField(max_length=50, db_index=True)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='purchase_orders')
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.CASCADE, related_name='purchase_orders')
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    expected_delivery_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True, null=True, help_text="Procurement notes / instructions for supplier")
    total_estimated_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'po_number'], name='uniq_po_tenant_number'),
        ]

    def __str__(self):
        return f"{self.po_number} - {self.vendor.name} ({self.status})"


class PurchaseOrderItem(models.Model):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='po_items')
    quantity_ordered = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('1.000'))
    estimated_unit_cost = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    quantity_received = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.product.name} ({self.quantity_ordered} ordered) for {self.po.po_number}"


class GoodsReceiptNote(models.Model):
    STATUS_CHOICES = (
        ('STAGED_PENDING_PUTAWAY', 'Received at Dock (Pending Put-Away)'),
        ('PARTIALLY_PUTAWAY', 'Partially Put-Away'),
        ('PUTAWAY_COMPLETED', 'Put-Away Completed (Live on Shelf)'),
    )
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.CASCADE, default=default_tenant_id, related_name='grn_records', db_index=True)
    grn_number = models.CharField(max_length=50, db_index=True)
    po = models.ForeignKey(PurchaseOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='grn_records')
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='grn_records')
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.CASCADE, related_name='grn_records')
    distributor_invoice_number = models.CharField(max_length=100, db_index=True, help_text="Distributor paper bill/invoice number")
    distributor_bill_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Actual invoice amount charged by distributor")
    credit_period_days = models.PositiveIntegerField(default=15, help_text="Credit terms in days")
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='STAGED_PENDING_PUTAWAY', db_index=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    notes = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ['-received_at']
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'grn_number'], name='uniq_grn_tenant_number'),
        ]

    def __str__(self):
        return f"{self.grn_number} (Bill #{self.distributor_invoice_number}) - {self.vendor.name}"


class GRNItem(models.Model):
    grn = models.ForeignKey(GoodsReceiptNote, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='grn_items')
    batch_number = models.CharField(max_length=100)
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Batch printed MRP on packaging")
    selling_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Optional per-batch selling price override")
    purchase_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Actual purchase cost per unit")
    cost_pending = models.BooleanField(default=False, db_index=True, help_text="True if purchase price is deferred to invoice reconciliation")
    manufacture_date = models.DateField(null=True, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    received_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    putaway_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    target_bin = models.ForeignKey(Bin, on_delete=models.SET_NULL, null=True, blank=True, help_text="Target shelf bin where stock was put away")
    is_putaway_completed = models.BooleanField(default=False, db_index=True)
    batch = models.ForeignKey(InventoryBatch, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    putaway_at = models.DateTimeField(null=True, blank=True)
    putaway_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='putaway_logs')

    @property
    def remaining_to_putaway(self):
        return max(Decimal('0.000'), self.received_quantity - self.putaway_quantity)

    def __str__(self):
        return f"{self.product.name} (Batch {self.batch_number}, MRP ₹{self.mrp}) - Recv: {self.received_quantity}, Put: {self.putaway_quantity}"


class StoreTransferOrder(models.Model):
    STATUS_CHOICES = (
        ('DRAFT', 'Draft'),
        ('PACKING', 'Packing in Progress'),
        ('IN_TRANSIT', 'Dispatched (In Transit)'),
        ('PARTIALLY_RECEIVED', 'Partially Received at Destination'),
        ('COMPLETED', 'Fully Received & Completed'),
        ('CANCELLED', 'Cancelled'),
    )
    TRANSFER_TYPE_CHOICES = (
        ('REPLENISHMENT', 'Replenishment (Mega Store -> Dark Store)'),
        ('REVERSE_RETURN', 'Reverse Return (Dark Store -> Mega Store / Slow Moving Stock)'),
        ('INTER_STORE', 'Inter-Store Balancing (Store -> Store)'),
    )
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.CASCADE, default=default_tenant_id, related_name='store_transfers', db_index=True)
    transfer_number = models.CharField(max_length=50, db_index=True)
    transfer_type = models.CharField(max_length=30, choices=TRANSFER_TYPE_CHOICES, default='REPLENISHMENT', db_index=True)
    source_store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='outbound_transfers')
    destination_store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='inbound_transfers')
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='DRAFT', db_index=True)
    return_reason = models.CharField(max_length=150, blank=True, null=True, help_text="Reason e.g. Slow moving SKU, Rebalancing, Expiry clearance")
    vehicle_number = models.CharField(max_length=50, blank=True, null=True, help_text="Delivery van / dispatch vehicle plate")
    driver_name = models.CharField(max_length=100, blank=True, null=True)
    driver_phone = models.CharField(max_length=20, blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='transfers_created')
    dispatched_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='transfers_dispatched')
    dispatched_at = models.DateTimeField(null=True, blank=True)
    received_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='transfers_received')
    received_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'transfer_number'], name='uniq_sto_tenant_number'),
        ]

    def __str__(self):
        return f"{self.transfer_number}: {self.source_store.name} -> {self.destination_store.name} ({self.status})"


class TransferBox(models.Model):
    STATUS_CHOICES = (
        ('OPEN_PACKING', 'Open (Packing Items)'),
        ('SEALED', 'Sealed & Ready for Dispatch'),
        ('IN_TRANSIT', 'In Transit'),
        ('RECEIVED_DOCK', 'Received at Destination Dock'),
        ('PUTAWAY_COMPLETED', 'Putaway Completed'),
    )
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.CASCADE, default=default_tenant_id, related_name='transfer_boxes', db_index=True)
    transfer = models.ForeignKey(StoreTransferOrder, on_delete=models.CASCADE, related_name='boxes', null=True, blank=True)
    box_barcode = models.CharField(max_length=60, db_index=True, help_text="Scannable Tote / Box QR e.g. BOX-MGA01-0001")
    destination_store = models.ForeignKey(Store, on_delete=models.SET_NULL, null=True, blank=True, related_name='allocated_boxes')
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='OPEN_PACKING', db_index=True)
    sealed_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(null=True, blank=True)
    notes = models.CharField(max_length=255, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'box_barcode'], name='uniq_tbox_tenant_barcode'),
        ]

    def __str__(self):
        dest = self.destination_store.name if self.destination_store else "Unassigned"
        return f"{self.box_barcode} -> {dest} ({self.status})"


class TransferBoxItem(models.Model):
    box = models.ForeignKey(TransferBox, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='transfer_items')
    batch = models.ForeignKey(InventoryBatch, on_delete=models.SET_NULL, null=True, blank=True)
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('1.000'))
    received_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    damaged_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal('0.000'))
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    purchase_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.product.name} ({self.quantity} pcs) in {self.box.box_barcode}"


