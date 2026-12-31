import logging
from decimal import Decimal
from django.db import models
from django.conf import settings
from catalog.models import Product
from django.utils import timezone

from warehouse.models import default_tenant_id

logger = logging.getLogger(__name__)

class Coupon(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='coupons',
        db_index=True,
    )
    code = models.CharField(max_length=50)
    discount_type = models.CharField(max_length=20, choices=(('PERCENTAGE', 'Percentage'), ('FLAT', 'Flat Amount')), default='PERCENTAGE')
    discount_value = models.DecimalField(max_digits=10, decimal_places=2, help_text="Percentage (e.g. 10 for 10%) or Flat amount (e.g. 50 for Rs.50)")
    min_order_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    max_discount_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Maximum discount limit for percentage coupons")
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, related_name='coupons', null=True, blank=True)
    is_active = models.BooleanField(default=True)
    valid_from = models.DateTimeField(default=timezone.now)
    valid_to = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'code'], name='uniq_coupon_tenant_code'),
        ]

    def __str__(self):
        return f"{self.code} - {self.discount_value} {self.discount_type}"

    def is_valid(self):
        if not self.is_active: return False
        now = timezone.now()
        if self.valid_from and now < self.valid_from: return False
        if self.valid_to and now > self.valid_to: return False
        return True


class PosDiscountTier(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='pos_discount_tiers',
        db_index=True,
    )
    name = models.CharField(max_length=100, help_text="e.g. Bronze Slab (₹100+), Silver Slab (₹250+), Gold Slab (₹500+)")
    min_order_amount = models.DecimalField(max_digits=10, decimal_places=2, default=100.00, help_text="Minimum bill amount to unlock this tier")
    DISCOUNT_TYPE_CHOICES = (
        ('FLAT', 'Flat Amount (₹)'),
        ('PERCENTAGE', 'Percentage (%)'),
    )
    discount_type = models.CharField(max_length=20, choices=DISCOUNT_TYPE_CHOICES, default='FLAT')
    discount_value = models.DecimalField(max_digits=10, decimal_places=2, default=5.00, help_text="Flat Rs or percentage value")
    max_discount_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Max discount limit (cap) for percentage tiers")

    # Margin Protection Controls (Zero Loss Guarantee)
    min_profit_required = models.DecimalField(max_digits=10, decimal_places=2, default=12.00, help_text="Minimum cart gross profit required to activate this discount")
    max_profit_share_pct = models.DecimalField(max_digits=5, decimal_places=2, default=35.00, help_text="Discount cannot exceed this percentage of cart profit (e.g. 35%)")

    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, related_name='pos_discount_tiers', null=True, blank=True, help_text="Specific store, or null for all stores")
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['min_order_amount']
        verbose_name = 'POS Discount Tier'
        verbose_name_plural = 'POS Discount Tiers'

    def __str__(self):
        return f"{self.name} (Min ₹{self.min_order_amount} -> {self.discount_value} {self.discount_type})"


class Order(models.Model):
    STATUS_CHOICES = (
        ('PAYMENT_PENDING', 'Payment Pending'),
        ('PENDING', 'Pending'),
        ('PACKING', 'Packing'),
        ('OUT_FOR_DELIVERY', 'Out for Delivery'),
        ('DELIVERED', 'Delivered'),
        ('CANCELLED', 'Cancelled')
    )
    ORDER_TYPE_CHOICES = (
        ('ONLINE', 'Online Delivery'),
        ('OFFLINE', 'Store Walk-in')
    )
    order_type = models.CharField(max_length=20, choices=ORDER_TYPE_CHOICES, default='ONLINE', db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, related_name='orders', null=True, blank=True)
    customer_name = models.CharField(max_length=255, null=True, blank=True, help_text="Optional customer name for POS walk-in orders")
    customer_phone = models.CharField(max_length=20, null=True, blank=True, help_text="Optional customer phone for POS walk-in orders")
    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='pos_orders', help_text="Cashier who processed the offline POS order")
    store = models.ForeignKey('warehouse.Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    wallet_amount_used = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Amount paid via CustomerWallet for this order")
    handling_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    delivery_tip = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    tax = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    coupon = models.ForeignKey(Coupon, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders')
    pos_discount_tier = models.ForeignKey(PosDiscountTier, on_delete=models.SET_NULL, null=True, blank=True, related_name='orders', help_text="Dynamic POS discount tier applied at counter")
    loyalty_milestone = models.ForeignKey('PosLoyaltyMilestone', on_delete=models.SET_NULL, null=True, blank=True, related_name='orders', help_text="Customer phone milestone redeemed on this POS order")
    loyalty_discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Portion of discount_amount funded by loyalty milestone suggestion")
    gift_campaign = models.ForeignKey('PromotionalGiftCampaign', on_delete=models.SET_NULL, null=True, blank=True, related_name='orders', help_text="Promotional free-gift campaign applied on this order")
    gift_cost_total = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Total purchase cost of free gift items given on this order")
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    savings_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Total savings on this order (Total MRP - Total Price)")
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    refund_status = models.CharField(max_length=20, choices=(('NONE', 'None'), ('PENDING', 'Pending'), ('PROCESSED', 'Processed')), default='NONE')
    
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='orders',
        db_index=True,
    )
    invoice_number = models.CharField(max_length=50, null=True, blank=True)
    order_id = models.CharField(max_length=20, unique=True, null=True, blank=True)
    client_bill_id = models.CharField(max_length=80, null=True, blank=True, db_index=True, help_text="Client-generated UUID for idempotent offline POS bill sync")
    terminal_code = models.CharField(max_length=40, blank=True, default='', help_text="POS terminal identifier e.g. POS1")
    counter_name = models.CharField(max_length=50, blank=True, default='', db_index=True, help_text="Exact POS counter label at sale time (e.g. Counter 1)")
    pos_shift = models.ForeignKey('POSShift', on_delete=models.SET_NULL, null=True, blank=True, related_name='orders', help_text="Active cash drawer shift when this POS bill was completed")
    synced_from_offline = models.BooleanField(default=False, db_index=True, help_text="True if created offline on Desktop POS and later synced")
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING', db_index=True)
    payment_method = models.CharField(max_length=50) # 'UPI', 'CARD', 'COD', 'MIXED', 'PAY_LATER'
    address_text = models.TextField() # Snapshot of address at time of order
    delivery_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    delivery_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    delivery_time_estimate = models.CharField(max_length=50, null=True, blank=True, help_text="Estimated delivery time promised to user (e.g. '10-15 MINS')")
    delivery_otp = models.CharField(max_length=6, null=True, blank=True, help_text="OTP for dropoff verification")
    
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    packed_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        indexes = [
            models.Index(fields=['store', 'status', 'created_at'], name='orders_store_status_idx'),
            models.Index(fields=['user', 'created_at'], name='orders_user_created_idx'),
            models.Index(fields=['customer_phone'], name='orders_cust_phone_idx'),
            models.Index(fields=['status', 'created_at'], name='orders_status_created_idx'),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(total_amount__gte=0), name='order_total_amount_gte_0'),
            models.UniqueConstraint(
                fields=['tenant', 'invoice_number'],
                condition=models.Q(invoice_number__isnull=False) & ~models.Q(invoice_number=''),
                name='uniq_order_tenant_invoice',
            ),
            models.UniqueConstraint(
                fields=['tenant', 'client_bill_id'],
                condition=models.Q(client_bill_id__isnull=False) & ~models.Q(client_bill_id=''),
                name='uniq_order_tenant_client_bill',
            ),
        ]

    def __str__(self):
        display_id = self.order_id if self.order_id else str(self.id)
        return f"Order #{display_id} - {self.user.phone if self.user else 'Walk-in (POS)'}"

class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True)
    pos_item = models.ForeignKey('pos.PosItem', on_delete=models.SET_NULL, null=True, blank=True, related_name='order_items')
    product_name = models.CharField(max_length=200) # Snapshot
    price = models.DecimalField(max_digits=10, decimal_places=2) # Snapshot of selling price at time of sale
    cost_price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, help_text="Purchase/cost price per unit frozen at time of sale. Used for accurate profit calculation.")
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True, help_text="GST % frozen at time of sale so future slab changes never alter historical invoices.")
    hsn_code = models.CharField(max_length=20, blank=True, default='', help_text="HSN code frozen at time of sale.")
    quantity = models.DecimalField(max_digits=10, decimal_places=3, default=Decimal('1.000'))
    picked_quantity = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    is_exchangeable = models.BooleanField(default=False)
    is_cancelled = models.BooleanField(default=False)
    is_free_gift = models.BooleanField(default=False, db_index=True, help_text="True if this line item was given FREE under a PromotionalGiftCampaign")
    
    # Vendor Consignment Tracking
    vendor = models.ForeignKey('vendors.Vendor', on_delete=models.SET_NULL, null=True, blank=True, related_name='order_items')
    commission_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), help_text="Commission rate % frozen at sale time")
    commission_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Total commission cut earned by ExiDash")
    vendor_payout = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Total net payable to vendor")
    is_vendor_settled = models.BooleanField(default=False, db_index=True, help_text="Has this vendor payout been finalized/settled")
    settlement = models.ForeignKey('vendors.VendorSettlement', on_delete=models.SET_NULL, null=True, blank=True, related_name='order_items')

    def save(self, *args, **kwargs):
        if not self.pk:
            # Freeze GST % and HSN code at sale time so later slab edits never change old bills
            prod = self.product
            parent = getattr(prod, 'parent_product', None) if prod else None
            pos_it = self.pos_item
            if self.gst_rate is None:
                raw_gst = None
                if prod and getattr(prod, 'gst_rate', None) is not None:
                    raw_gst = prod.gst_rate
                elif parent and getattr(parent, 'gst_rate', None) is not None:
                    raw_gst = parent.gst_rate
                elif pos_it and getattr(pos_it, 'gst_rate', None) is not None:
                    raw_gst = pos_it.gst_rate
                if raw_gst is not None:
                    self.gst_rate = Decimal(str(raw_gst)).quantize(Decimal('0.01'))
            if not (self.hsn_code or '').strip():
                self.hsn_code = (
                    (getattr(prod, 'hsn_code', None) or '').strip()
                    or (getattr(parent, 'hsn_code', None) or '').strip()
                    or (getattr(pos_it, 'hsn_code', None) or '').strip()
                )[:20]
        super().save(*args, **kwargs)

    def __str__(self):
        q = float(self.quantity or 0)
        q_str = str(int(q)) if q.is_integer() else f"{q:g}"
        return f"{q_str}x {self.product_name}"

class PickTask(models.Model):
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='pick_task')
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='pick_tasks')
    status = models.CharField(max_length=20, choices=(('PENDING', 'Pending'), ('PICKING', 'Picking'), ('COMPLETED', 'Completed'), ('CANCELLED', 'Cancelled')), default='PENDING')
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['status'], name='picktask_status_idx'),
        ]

class Package(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='packages')
    barcode = models.CharField(max_length=100, unique=True)
    status = models.CharField(max_length=20, choices=(('PACKED', 'Packed'), ('STAGED', 'Staged'), ('DISPATCHED', 'Dispatched')), default='PACKED')
    staging_bin_barcode = models.CharField(max_length=100, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['status'], name='package_status_idx'),
            models.Index(fields=['staging_bin_barcode'], name='package_staging_bin_idx'),
        ]

class PackageItem(models.Model):
    package = models.ForeignKey(Package, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)

class Cart(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='cart')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Cart - {self.user.phone}"

class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ('cart', 'product')

    def __str__(self):
        return f"{self.quantity}x {self.product.name}"

class ReturnTask(models.Model):
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='return_task')
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, related_name='return_tasks')
    status = models.CharField(max_length=20, choices=(('PENDING', 'Pending'), ('IN_PROGRESS', 'In Progress'), ('COMPLETED', 'Completed')), default='PENDING')
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='return_tasks')

    def __str__(self):
        return f"Return Task for {self.order}"

class ReturnTaskItem(models.Model):
    task = models.ForeignKey(ReturnTask, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    quantity_to_return = models.PositiveIntegerField()
    quantity_returned = models.PositiveIntegerField(default=0)
    suggested_bin = models.CharField(max_length=100, null=True, blank=True)

    def __str__(self):
        return f"{self.quantity_to_return}x {self.product.name} (Returned: {self.quantity_returned})"


class CustomerReturnExchange(models.Model):
    ACTION_CHOICES = (
        ('RETURN', 'Return (Refund)'),
        ('EXCHANGE', 'Exchange (Swap)')
    )
    CONDITION_CHOICES = (
        ('GOOD', 'Good (Restock)'),
        ('DAMAGED', 'Damaged (Waste Bin)')
    )
    
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='customer_returns')
    order_item = models.ForeignKey(OrderItem, on_delete=models.CASCADE, related_name='customer_returns')
    processed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    condition = models.CharField(max_length=20, choices=CONDITION_CHOICES)
    quantity = models.PositiveIntegerField(default=1)
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.action} - {self.order_item.product_name} x {self.quantity}"


class PosCustomer(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='pos_customers',
        db_index=True,
    )
    phone = models.CharField(max_length=20)
    name = models.CharField(max_length=255)
    total_due = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    credit_limit = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Maximum allowed credit limit for Store Credit / Pay Later")
    address = models.TextField(blank=True, null=True, help_text="Customer address or locality")
    notes = models.TextField(blank=True, null=True, help_text="Customer notes, references, or payment terms")
    lifetime_eligible_spend = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Cached realized store-owned spend (excluding unpaid Pay Later and consignment vendor items)")
    lifetime_eligible_profit = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Cached realized store-owned net gross profit")
    last_milestone_claimed = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Highest milestone spend threshold redeemed by this customer")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['name'], name='pos_cust_name_idx'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'phone'], name='uniq_pos_cust_tenant_phone'),
        ]

    @property
    def available_credit(self):
        if self.credit_limit is None:
            return None
        due = self.total_due if self.total_due is not None else Decimal('0.00')
        return max(Decimal('0.00'), self.credit_limit - due)

    @property
    def is_credit_exceeded(self):
        if self.credit_limit is None:
            return False
        due = self.total_due if self.total_due is not None else Decimal('0.00')
        if self.credit_limit == Decimal('0.00'):
            return due > 0
        return due >= self.credit_limit

    def __str__(self):
        return f"{self.name} - {self.phone}"

class PayLaterLedger(models.Model):
    customer = models.ForeignKey(PosCustomer, on_delete=models.CASCADE, related_name='ledger')
    order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    type = models.CharField(max_length=20, choices=(('DEBIT', 'Debit (Purchase)'), ('CREDIT', 'Credit (Payment)')))
    description = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['created_at', 'type'], name='pay_later_created_type_idx'),
        ]

class OrderPayment(models.Model):
    PAYMENT_METHOD_CHOICES = (
        ('CASH', 'Cash'),
        ('UPI', 'UPI / QR'),
        ('CARD', 'Debit / Credit Card'),
        ('NET_BANKING', 'Net Banking'),
        ('BANK_TRANSFER', 'Bank Transfer / NEFT / IMPS'),
        ('CHEQUE', 'Cheque'),
        ('GIFT_CARD', 'Gift Card / Voucher'),
        ('WALLET', 'ExiDash Wallet'),
        ('RAZORPAY', 'Razorpay Online'),
        ('PAY_LATER', 'Pay Later'),
        ('STORE_CREDIT', 'Store Credit'),
    )
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES)
    transaction_id = models.CharField(max_length=100, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['created_at', 'payment_method'], name='order_pay_created_pm_idx'),
        ]

    def __str__(self):
        return f"{self.payment_method} - ₹{self.amount} for Order {self.order.order_id}"

class POSShift(models.Model):
    STATUS_CHOICES = (
        ('OPEN', 'Open'),
        ('CLOSED', 'Closed')
    )
    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='OPEN')
    
    opening_time = models.DateTimeField(default=timezone.now)
    closing_time = models.DateTimeField(null=True, blank=True)
    
    opening_float = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    expected_closing_cash = models.DecimalField(max_digits=10, decimal_places=2, default=0, help_text="Calculated by system")
    actual_closing_cash = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="Entered by cashier")
    counter_name = models.CharField(max_length=50, blank=True, default='Counter 1', help_text="POS terminal / counter label")
    opening_notes = models.TextField(blank=True, default='')
    closing_notes = models.TextField(blank=True, default='')
    closing_denominations = models.JSONField(default=dict, blank=True, help_text="Note/coin count breakdown entered at close")

    class Meta:
        indexes = [
            models.Index(fields=['store', 'status', 'opening_time'], name='posshift_store_st_open_idx'),
        ]
    
    def __str__(self):
        return f"Shift {self.id} - {self.cashier.phone if self.cashier else 'Unknown'} - {self.status}"

class ShiftTransaction(models.Model):
    TYPE_CHOICES = (
        ('CASH_IN', 'Cash In (Added)'),
        ('CASH_OUT', 'Cash Out (Removed)')
    )
    PURPOSE_CHOICES = (
        ('CHANGE_FLOAT', 'Change / Float Adjustment'),
        ('PETTY_SUPPLIES', 'Petty Store Supplies / Tea / Bags'),
        ('LOCAL_PURCHASE', 'Local / Mandi Spot Purchase'),
        ('STAFF_ADVANCE', 'Staff Advance'),
        ('SAFE_DROP', 'Locker / Safe Drop'),
        ('OWNER_DRAWING', 'Owner Withdrawal'),
        ('REPAIR_MAINTENANCE', 'Shop Repair & Maintenance'),
        ('OTHER', 'Other (Specified in Reason)'),
    )
    shift = models.ForeignKey(POSShift, on_delete=models.CASCADE, related_name='transactions')
    transaction_type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    purpose_category = models.CharField(max_length=30, choices=PURPOSE_CHOICES, default='OTHER', db_index=True)
    payee_name = models.CharField(max_length=120, blank=True, default='')
    voucher_number = models.CharField(max_length=50, blank=True, default='')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    reason = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self.voucher_number:
            import uuid
            self.voucher_number = f"POSV-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.transaction_type} ({self.purpose_category}) - ₹{self.amount}"


class PayLaterReminderLog(models.Model):
    CHANNEL_CHOICES = (
        ('WHATSAPP', 'WhatsApp'),
        ('SMS', 'SMS'),
    )
    STATUS_CHOICES = (
        ('SENT', 'Sent'),
        ('SIMULATED', 'Simulated / Logged'),
        ('FAILED', 'Failed'),
    )
    customer = models.ForeignKey(PosCustomer, on_delete=models.CASCADE, related_name='reminder_logs')
    amount_due = models.DecimalField(max_digits=10, decimal_places=2)
    channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES, default='WHATSAPP')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='SENT')
    message_text = models.TextField()
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="Null for automated background tasks"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['customer', 'created_at'], name='plr_cust_created_idx'),
            models.Index(fields=['created_at', 'channel'], name='plr_created_channel_idx'),
        ]

    def __str__(self):
        return f"{self.customer.name} - {self.channel} - Rs.{self.amount_due} at {self.created_at}"


class PosLoyaltyMilestone(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='pos_loyalty_milestones',
        db_index=True,
    )
    name = models.CharField(max_length=100, help_text="e.g. Bronze ₹500, Silver ₹1,000, Gold ₹2,000")
    spend_threshold = models.DecimalField(max_digits=12, decimal_places=2, help_text="Cumulative realized spend required to unlock this milestone")
    min_cart_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Optional minimum current bill amount (₹) required to redeem this milestone"
    )
    min_profit_margin_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional override for minimum profit margin % kept in hand (uses store floor if blank)"
    )
    min_profit_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Optional minimum net profit amount in ₹ kept in hand after redeeming this milestone"
    )
    profit_pool_share_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('50.00'),
        help_text="Max % of excess lifetime profit (above store min profit floor %) suggested as discount"
    )
    max_discount_cap = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional rupee cap on suggested discount for this milestone"
    )
    store = models.ForeignKey(
        'warehouse.Store',
        on_delete=models.CASCADE,
        related_name='loyalty_milestones',
        null=True,
        blank=True,
        help_text="Specific store, or null for all stores"
    )
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['spend_threshold', 'id']
        verbose_name = 'POS Loyalty Milestone'
        verbose_name_plural = 'POS Loyalty Milestones'

    def __str__(self):
        return f"{self.name} (₹{self.spend_threshold} -> {self.profit_pool_share_pct}% excess pool)"


class PosLoyaltyRedemption(models.Model):
    STATUS_CHOICES = (
        ('APPLIED', 'Applied'),
        ('REVERSED', 'Reversed'),
    )
    customer = models.ForeignKey(PosCustomer, on_delete=models.CASCADE, related_name='loyalty_redemptions')
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='loyalty_redemption')
    milestone = models.ForeignKey(PosLoyaltyMilestone, on_delete=models.SET_NULL, null=True, blank=True, related_name='redemptions')
    milestone_threshold = models.DecimalField(max_digits=12, decimal_places=2)
    discount_applied = models.DecimalField(max_digits=10, decimal_places=2)
    profit_floor_pct_snapshot = models.DecimalField(max_digits=5, decimal_places=2)
    lifetime_spend_snapshot = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    lifetime_profit_kept_snapshot = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='APPLIED', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['customer', 'status'], name='plr_redemp_cust_st_idx'),
        ]

    def __str__(self):
        return f"{self.customer.phone} claimed ₹{self.milestone_threshold} (-₹{self.discount_applied}) [{self.status}]"


class PromotionalGiftCampaign(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='gift_campaigns',
        db_index=True,
    )
    CHANNEL_CHOICES = (
        ('BOTH', 'Online & Offline POS'),
        ('ONLINE', 'Online App Only'),
        ('OFFLINE', 'Offline POS Only'),
    )
    name = models.CharField(max_length=120, help_text="Event or campaign name, e.g. Diwali Special Gift")
    description = models.CharField(max_length=255, null=True, blank=True, help_text="Optional promo message shown to customers/cashiers")
    store = models.ForeignKey(
        'warehouse.Store',
        on_delete=models.CASCADE,
        related_name='gift_campaigns',
        null=True,
        blank=True,
        help_text="Specific store, or null for all stores"
    )
    channel = models.CharField(max_length=12, choices=CHANNEL_CHOICES, default='BOTH', db_index=True)
    gift_product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='gift_campaigns',
        help_text="Product given FREE when order meets target profit margin floor"
    )
    gift_quantity = models.PositiveIntegerField(default=1, help_text="Units of free product per qualifying order")
    min_order_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Optional minimum bill subtotal required to unlock free gift"
    )
    target_profit_margin_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('7.00'),
        help_text="Minimum net profit margin % that MUST remain on the order after gift cost & discounts (e.g. 7.00 or 10.00)"
    )
    min_profit_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Minimum net profit amount in ₹ that MUST remain on the order after gift cost & discounts (e.g. 50.00)"
    )
    max_redemptions_total = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Optional total cap on free gifts distributed across this campaign"
    )
    times_redeemed = models.PositiveIntegerField(default=0)
    auto_apply = models.BooleanField(default=True, help_text="Automatically attach best qualifying gift at checkout")
    priority = models.IntegerField(default=0, help_text="Higher priority campaign wins when multiple qualify")
    valid_from = models.DateTimeField(default=timezone.now)
    valid_to = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-priority', '-id']
        verbose_name = 'Promotional Gift Campaign'
        verbose_name_plural = 'Promotional Gift Campaigns'
        indexes = [
            models.Index(fields=['is_active', 'channel'], name='gift_camp_active_ch_idx'),
        ]

    def __str__(self):
        return f"{self.name} ({self.gift_quantity}x {self.gift_product.name}, Min Margin {self.target_profit_margin_pct}%)"


class PosTerminal(models.Model):
    """
    Registered POS Counter / Billing Terminal inside a Store.
    Every store starts with 1 default terminal (POS-001 / Counter 1).
    Admins can add 1 to 50+ counters as needed while sharing the same database & inventory.
    """
    store = models.ForeignKey('warehouse.Store', on_delete=models.CASCADE, related_name='pos_terminals')
    terminal_id = models.CharField(max_length=24, db_index=True, help_text="Unique terminal code per store (e.g. POS-001)")
    code = models.CharField(max_length=12, blank=True, default='', help_text="Short counter code (e.g. C01)")
    name = models.CharField(max_length=50, help_text="Display name (e.g. Counter 1, Express Till)")
    register_label = models.CharField(max_length=50, blank=True, default='', help_text="Optional register label (e.g. Register 01)")
    assigned_cashier = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_pos_terminals',
        help_text="Optional default or locked cashier for this counter",
    )
    lock_to_assigned_cashier = models.BooleanField(
        default=False,
        help_text="If enabled, only assigned cashier (or Admin/Manager) can bill on this counter",
    )
    invoice_prefix_override = models.CharField(
        max_length=24,
        blank=True,
        default='',
        help_text="Optional invoice prefix override (e.g. BR-C01)",
    )
    is_active = models.BooleanField(default=True, db_index=True)
    device_fingerprint = models.CharField(max_length=120, blank=True, default='')
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'orders_posterminal'
        ordering = ['terminal_id', 'id']
        constraints = [
            models.UniqueConstraint(fields=['store', 'terminal_id'], name='uniq_store_terminal_id'),
            models.UniqueConstraint(fields=['store', 'name'], name='uniq_store_terminal_name'),
        ]
        indexes = [
            models.Index(fields=['store', 'is_active'], name='posterm_store_active_idx'),
        ]

    def __str__(self):
        return f"{self.terminal_id} · {self.name} ({self.store_id})"



