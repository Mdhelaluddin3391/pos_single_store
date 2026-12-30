import logging
from decimal import Decimal
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.db.models import Q
from django.conf import settings

logger = logging.getLogger(__name__)

class CustomUserManager(BaseUserManager):
    def create_user(self, phone, email=None, password=None, **extra_fields):
        if not phone:
            raise ValueError('The Phone field must be set')
        if email:
            email = self.normalize_email(email)
        user = self.model(phone=phone, email=email, **extra_fields)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, phone, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('role', 'ADMIN')

        if not email:
            raise ValueError('Superuser must have an email address.')

        return self.create_user(phone=phone, email=email, password=password, **extra_fields)

class User(AbstractUser):
    username = None
    email = models.EmailField(blank=True, null=True, unique=True)
    phone = models.CharField(max_length=15, unique=True)
    name = models.CharField(max_length=150, blank=True)
    
    ROLE_CHOICES = (
        ('CUSTOMER', 'Customer'),
        ('EMPLOYEE', 'Employee'),
        ('STORE_SUPERVISOR', 'Store / Floor Supervisor'),
        ('INVENTORY_MANAGER', 'Inventory & Warehouse Manager'),
        ('PICKER_PACKER', 'Dark Store Picker & Packer'),
        ('CASHIER', 'POS Cashier'),
        ('MANAGER', 'Store Manager'),
        ('ACCOUNTANT', 'Accountant / Finance Controller'),
        ('CATALOG_MANAGER', 'Catalog & Merchandiser'),
        ('ADMIN', 'Admin'),
        ('CEO', 'CEO'),
        ('RIDER', 'Rider'),
        ('PARTNER', 'Consignment Partner'),
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='CUSTOMER', db_index=True)
    designation = models.CharField(max_length=50, blank=True, null=True) # e.g. Picker, Manager
    store = models.ForeignKey('warehouse.Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='employees', help_text="The active store for this user's current session.")
    tenant = models.ForeignKey('warehouse.Tenant', on_delete=models.SET_NULL, null=True, blank=True, related_name='users', db_index=True, help_text="Owning SaaS tenant (null for platform superusers).")
    registered_stores = models.ManyToManyField('warehouse.Store', blank=True, related_name='registered_users', help_text="Stores this user is allowed to access (for Admins/Managers).")
    terms_accepted_version = models.CharField(max_length=20, blank=True, default='')
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    terms_accepted_ip = models.GenericIPAddressField(null=True, blank=True)

    USERNAME_FIELD = 'phone'
    REQUIRED_FIELDS = ['email']

    objects = CustomUserManager()

    def __str__(self):
        return str(self.phone or self.email or f"User #{self.pk}")

    @property
    def user_code(self):
        """Returns standard role-prefixed formatted ID (e.g. ED-CUST-0017, ED-RDR-0018, ED-EMP-0012)."""
        role_prefixes = {
            'CUSTOMER': 'ED-CUST',
            'RIDER': 'ED-RDR',
            'EMPLOYEE': 'ED-EMP',
            'STORE_SUPERVISOR': 'ED-SUP',
            'INVENTORY_MANAGER': 'ED-INV',
            'PICKER_PACKER': 'ED-PCK',
            'CASHIER': 'ED-CSH',
            'MANAGER': 'ED-MGR',
            'ACCOUNTANT': 'ED-ACC',
            'CATALOG_MANAGER': 'ED-CAT',
            'ADMIN': 'ED-ADM',
            'CEO': 'ED-ADM',
            'PARTNER': 'ED-PTR',
        }
        prefix = role_prefixes.get(self.role, 'ED-USR')
        return f"{prefix}-{self.id:04d}"

    @property
    def is_internal_staff(self):
        """Returns True if user has any internal employee/staff role."""
        return self.role in [
            'EMPLOYEE', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER', 'PICKER_PACKER',
            'CASHIER', 'MANAGER', 'ACCOUNTANT', 'CATALOG_MANAGER', 'ADMIN', 'CEO',
        ] or self.is_staff or self.is_superuser

    @property
    def default_delivery_time(self):
        default_addr = self.addresses.filter(is_default=True).first()
        if default_addr:
            return default_addr.delivery_time_minutes
        return None

class Address(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='addresses')
    type = models.CharField(max_length=50) # 'Home', 'Work', etc.
    name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=15, blank=True)
    house_no = models.CharField(max_length=100, default='')
    street = models.CharField(max_length=255, default='')
    landmark = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100, default='')
    pincode = models.CharField(max_length=10, default='')
    delivery_instructions = models.TextField(blank=True, null=True, help_text="Local language instructions allowed")
    is_default = models.BooleanField(default=False)
    
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    nearest_store = models.ForeignKey('warehouse.Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='serviced_addresses')

    class Meta:
        indexes = [
            models.Index(fields=['user', 'is_default'], name='addr_user_default_idx'),
        ]
    
    @property
    def is_serviceable(self):
        if not self.latitude or not self.longitude:
            return False
        try:
            from core.utils.geofence import find_store_and_zone_for_point
            store, _, _ = find_store_and_zone_for_point(self.latitude, self.longitude)
            return store is not None
        except Exception:
            return self.nearest_store is not None

    @property
    def delivery_time_minutes(self):
        if not self.latitude or not self.longitude:
            return None
            
        try:
            from core.utils.delivery import calculate_delivery_info
            info = calculate_delivery_info(self.latitude, self.longitude, 0)
            return info['delivery_time_minutes']
        except Exception:
            return 15
    def __str__(self):
        return f"{self.type} - {self.user.phone}"

class WishlistItem(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='wishlist_items')
    product = models.ForeignKey('catalog.Product', on_delete=models.CASCADE)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'product')

    def __str__(self):
        return f"{self.user.phone} - {self.product.name}"


class CustomerWallet(models.Model):
    """Prepaid customer wallet ledger with atomic non-negative balance constraint."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='wallet')
    balance = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total_credited = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total_debited = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    is_frozen = models.BooleanField(default=False)
    freeze_reason = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(balance__gte=0), name='wallet_non_negative_balance'),
        ]

    def __str__(self):
        return f"Wallet({self.user.phone}: ₹{self.balance})"


class WalletTransaction(models.Model):
    """Immutable passbook entry for every customer wallet credit or debit."""
    TX_TYPES = (
        ('CREDIT', 'Credit'),
        ('DEBIT', 'Debit'),
    )
    CATEGORY_CHOICES = (
        ('TOPUP_RAZORPAY', 'Add Money (Razorpay)'),
        ('ORDER_PAYMENT', 'Order Payment'),
        ('ORDER_REFUND', 'Order Cancellation Refund'),
        ('RETURN_REFUND', 'Item Return Refund'),
        ('CASHBACK', 'Promotional Cashback'),
        ('ADMIN_ADJUSTMENT', 'Admin Adjustment'),
    )

    wallet = models.ForeignKey(CustomerWallet, on_delete=models.CASCADE, related_name='transactions')
    tx_type = models.CharField(max_length=10, choices=TX_TYPES)
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='TOPUP_RAZORPAY')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    balance_after = models.DecimalField(max_digits=12, decimal_places=2)
    order = models.ForeignKey('orders.Order', on_delete=models.SET_NULL, null=True, blank=True, related_name='wallet_transactions')
    reference_id = models.CharField(max_length=120, blank=True, default='', db_index=True)
    description = models.CharField(max_length=255, blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='wallet_transactions_created',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['wallet', 'created_at'], name='wallet_tx_wallet_created_idx'),
            models.Index(fields=['order', 'tx_type'], name='wallet_tx_order_type_idx'),
        ]

    def __str__(self):
        return f"{self.tx_type} ₹{self.amount} ({self.category})"


class WalletTopupOrder(models.Model):
    """Tracks initiated Razorpay wallet top-up orders for idempotent verification."""
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('PAID', 'Paid'),
        ('FAILED', 'Failed'),
    )
    wallet = models.ForeignKey(CustomerWallet, on_delete=models.CASCADE, related_name='topup_orders')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    razorpay_order_id = models.CharField(max_length=120, unique=True)
    razorpay_payment_id = models.CharField(max_length=120, null=True, blank=True, unique=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"Topup {self.razorpay_order_id} - ₹{self.amount} ({self.status})"
