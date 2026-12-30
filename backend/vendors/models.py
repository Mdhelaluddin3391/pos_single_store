from decimal import Decimal
from django.db import models
from django.conf import settings
from django.utils import timezone

from warehouse.models import default_tenant_id

class Vendor(models.Model):
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='vendors',
        db_index=True,
    )
    # Mandatory Information
    name = models.CharField(max_length=255, help_text="Business / Vendor Name")
    phone = models.CharField(max_length=20, db_index=True, help_text="Primary Contact / WhatsApp Phone")
    # Supplier / Procurement Classification
    VENDOR_TYPE_CHOICES = [
        ('WHOLESALER_STOCKIST', 'Wholesaler / Mandi Trader (100% Store Owned Stock)'),
        ('COMPANY_DISTRIBUTOR', 'Authorized Company Distributor (Credit Terms Invoice Payout)'),
        ('CONSIGNMENT_PARTNER', 'Consignment Vendor (Platform Commission Settlement)'),
        ('LOCAL_PRODUCE', 'Local Farm / Mandi Daily Perishables'),
    ]
    vendor_type = models.CharField(
        max_length=30,
        choices=VENDOR_TYPE_CHOICES,
        default='WHOLESALER_STOCKIST',
        db_index=True,
        help_text="Procurement channel and financial payout model"
    )
    credit_period_days = models.PositiveIntegerField(
        default=0,
        help_text="Payment credit terms in days (e.g. 7, 15, 30 days credit for distributors)"
    )
    supplied_brands = models.ManyToManyField(
        'catalog.Brand',
        blank=True,
        related_name='distributors',
        help_text="Authorized brands supplied by this distributor (e.g. Amul, Nestlé)"
    )
    default_commission_percentage = models.DecimalField(
        max_digits=5, 
        decimal_places=2, 
        default=Decimal('10.00'), 
        help_text="Platform commission rate charged on consignment sales (e.g. 10.00 for 10%)"
    )
    is_active = models.BooleanField(default=True, db_index=True)

    # Optional Contact Information
    contact_person = models.CharField(max_length=255, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)

    # Optional KYC / Legal Details
    pan_number = models.CharField(max_length=20, blank=True, null=True, help_text="PAN Card Number (Optional)")
    aadhaar_number = models.CharField(max_length=20, blank=True, null=True, help_text="Aadhaar Number (Optional)")
    gstin = models.CharField(max_length=30, blank=True, null=True, help_text="GSTIN Number (Optional)")
    address = models.TextField(blank=True, null=True, help_text="Shop / Warehouse Address")
    city = models.CharField(max_length=100, blank=True, null=True)

    # Optional Bank / Payout Details
    bank_name = models.CharField(max_length=150, blank=True, null=True)
    bank_account_number = models.CharField(max_length=50, blank=True, null=True)
    bank_ifsc = models.CharField(max_length=30, blank=True, null=True)
    bank_account_holder = models.CharField(max_length=255, blank=True, null=True)
    upi_id = models.CharField(max_length=100, blank=True, null=True, help_text="UPI ID (VPA) for fast payouts")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_partner_accounts', help_text="Linked authentication login account for the partner")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Vendor'
        verbose_name_plural = 'Vendors'
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'phone'], name='uniq_vendor_tenant_phone'),
        ]

    def __str__(self):
        return f"{self.name} ({self.phone}) - {self.default_commission_percentage}% Comm."


class VendorSettlement(models.Model):
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('SETTLED', 'Settled'),
    )
    PAYMENT_METHOD_CHOICES = (
        ('CASH', 'Cash'),
        ('UPI', 'UPI'),
        ('BANK_TRANSFER', 'Bank Transfer (NEFT/IMPS)'),
        ('OTHER', 'Other'),
    )

    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='vendor_settlements',
        db_index=True,
    )
    settlement_number = models.CharField(max_length=50, db_index=True)
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='settlements')
    store = models.ForeignKey('warehouse.Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_settlements')
    
    period_start = models.DateTimeField(null=True, blank=True)
    period_end = models.DateTimeField(null=True, blank=True)
    
    total_sales_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Gross sales of vendor products in this settlement")
    commission_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Total commission retained by ExiDash platform (Our profit)")
    net_payable = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Net amount paid to vendor (Sales - Commission)")
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Actual amount handed/transferred to vendor")
    
    payment_method = models.CharField(max_length=30, choices=PAYMENT_METHOD_CHOICES, default='UPI')
    transaction_reference = models.CharField(max_length=100, blank=True, null=True, help_text="Bank UTR / UPI Ref ID / Cheque Number")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='SETTLED')
    
    settled_at = models.DateTimeField(default=timezone.now)
    settled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    notes = models.TextField(blank=True, null=True, help_text="Settlement remarks / notes")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-settled_at']
        verbose_name = 'Vendor Settlement'
        verbose_name_plural = 'Vendor Settlements'
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'settlement_number'], name='uniq_settlement_tenant_number'),
        ]

    def __str__(self):
        return f"Settlement {self.settlement_number} - {self.vendor.name} (₹{self.paid_amount})"


class DistributorInvoice(models.Model):
    STATUS_CHOICES = (
        ('UNPAID', 'Unpaid (Payment Pending)'),
        ('PARTIALLY_PAID', 'Partially Paid'),
        ('PAID', 'Fully Paid'),
        ('OVERDUE', 'Overdue Payment'),
    )
    PAYMENT_METHOD_CHOICES = (
        ('BANK_TRANSFER', 'Bank Transfer (NEFT/RTGS/IMPS)'),
        ('CHEQUE', 'Cheque'),
        ('UPI', 'UPI'),
        ('CASH', 'Cash'),
        ('OTHER', 'Other'),
    )

    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='distributor_invoices', help_text="Distributor or Supplier")
    store = models.ForeignKey('warehouse.Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='distributor_invoices', help_text="Store receiving goods")
    invoice_number = models.CharField(max_length=100, db_index=True, help_text="Distributor's printed bill/invoice number")
    invoice_date = models.DateField(default=timezone.now, help_text="Date on distributor bill")
    credit_period_days = models.PositiveIntegerField(default=30, help_text="Credit terms in days")
    due_date = models.DateField(db_index=True, help_text="Calculated payment due date")
    
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Total bill amount in INR")
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), help_text="Amount paid so far")
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='UNPAID', db_index=True)
    payment_method = models.CharField(max_length=30, choices=PAYMENT_METHOD_CHOICES, blank=True, null=True)
    transaction_reference = models.CharField(max_length=100, blank=True, null=True, help_text="Bank UTR / Cheque Number / Transaction ID")
    paid_at = models.DateTimeField(null=True, blank=True, help_text="Date & time when payment was made")
    paid_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='distributor_payments_logged')
    notes = models.TextField(blank=True, null=True, help_text="Bill remarks or item descriptions")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_date', '-id']
        verbose_name = 'Distributor Invoice'
        verbose_name_plural = 'Distributor Invoices'

    def __str__(self):
        return f"{self.invoice_number} - {self.vendor.name} (₹{self.total_amount})"

    @property
    def remaining_amount(self):
        return max(Decimal('0.00'), self.total_amount - self.paid_amount)

    @property
    def is_overdue(self):
        if self.status == 'PAID' or not self.due_date:
            return False
        from datetime import date, datetime
        due = self.due_date
        if isinstance(due, str):
            try:
                due = datetime.strptime(due, '%Y-%m-%d').date()
            except ValueError:
                return False
        return date.today() > due

    def save(self, *args, **kwargs):
        from datetime import timedelta, date, datetime
        # Safe store fallback
        if not self.store_id:
            try:
                from warehouse.models import Store
                self.store = Store.objects.first()
            except Exception:
                pass

        # Robust date parsing
        if isinstance(self.invoice_date, str):
            try:
                self.invoice_date = datetime.strptime(self.invoice_date, '%Y-%m-%d').date()
            except ValueError:
                pass

        if not self.due_date and self.invoice_date:
            days = self.credit_period_days if self.credit_period_days is not None else getattr(self.vendor, 'credit_period_days', 30)
            self.due_date = self.invoice_date + timedelta(days=days or 0)
        
        # Auto-update status based on payments
        if self.paid_amount >= self.total_amount and self.total_amount > 0:
            self.status = 'PAID'
        elif self.paid_amount > 0:
            self.status = 'PARTIALLY_PAID'
        elif self.is_overdue:
            self.status = 'OVERDUE'
        else:
            self.status = 'UNPAID'
            
        super().save(*args, **kwargs)


class CategoryCommissionSlab(models.Model):
    """
    Standard platform commission slabs by product category.
    Used for consignment partners when selling items in that category.
    """
    category = models.OneToOneField('catalog.Category', on_delete=models.CASCADE, related_name='commission_slab')
    default_commission_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('10.00'),
        help_text="Standard platform commission percentage for this category (e.g. 12.00 for 12%)"
    )
    min_commission_amount = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal('0.00'),
        help_text="Minimum fixed commission per unit sold (optional)"
    )
    notes = models.CharField(max_length=255, blank=True, null=True)
    is_active = models.BooleanField(default=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['category__name']
        verbose_name = 'Category Commission Slab'
        verbose_name_plural = 'Category Commission Slabs'

    def __str__(self):
        return f"{self.category.name}: {self.default_commission_percentage}% Comm."


class PartnerCategoryAgreement(models.Model):
    """
    Partner-specific category commission override.
    Allows custom negotiated rates per partner/brand for specific categories.
    """
    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='category_agreements')
    category = models.ForeignKey('catalog.Category', on_delete=models.CASCADE, related_name='partner_agreements')
    custom_commission_percentage = models.DecimalField(
        max_digits=5, decimal_places=2,
        help_text="Negotiated custom commission override rate %"
    )
    notes = models.TextField(blank=True, null=True, help_text="Negotiation remarks / agreement terms")
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('vendor', 'category')
        ordering = ['vendor__name', 'category__name']
        verbose_name = 'Partner Category Agreement'
        verbose_name_plural = 'Partner Category Agreements'

    def __str__(self):
        return f"{self.vendor.name} - {self.category.name}: {self.custom_commission_percentage}% (Custom)"


class PartnerApplication(models.Model):
    """
    Public self-registration application submitted via ExiDash Partner Portal (/partners).
    """
    STATUS_CHOICES = (
        ('PENDING', 'Pending Review'),
        ('APPROVED', 'Approved & Activated'),
        ('REJECTED', 'Rejected'),
    )

    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        default=default_tenant_id,
        related_name='partner_applications',
        db_index=True,
    )
    application_number = models.CharField(max_length=50, db_index=True)
    business_name = models.CharField(max_length=255, help_text="Brand or Shop Name")
    owner_name = models.CharField(max_length=255, help_text="Applicant / Owner Full Name")
    phone = models.CharField(max_length=20, db_index=True, help_text="WhatsApp / Contact Phone")
    email = models.EmailField(blank=True, null=True)
    city = models.CharField(max_length=100, blank=True, default='')
    address = models.TextField(blank=True, null=True, help_text="Business or Workshop Address")
    store = models.ForeignKey('warehouse.Store', on_delete=models.SET_NULL, null=True, blank=True, related_name='partner_applications')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='partner_applications', help_text="User account of applicant")

    selected_categories = models.ManyToManyField('catalog.Category', blank=True, related_name='partner_applications')
    category_names_text = models.CharField(max_length=500, blank=True, null=True, help_text="Comma-separated category names")
    estimated_monthly_turnover = models.CharField(max_length=100, blank=True, null=True)
    product_description = models.TextField(blank=True, null=True, help_text="Description of products they want to sell")

    # Financial Details for Automated Payouts
    bank_name = models.CharField(max_length=150, blank=True, null=True)
    bank_account_number = models.CharField(max_length=50, blank=True, null=True)
    bank_ifsc = models.CharField(max_length=30, blank=True, null=True)
    bank_account_holder = models.CharField(max_length=255, blank=True, null=True)
    upi_id = models.CharField(max_length=100, blank=True, null=True, help_text="UPI VPA ID for daily/weekly transfers")
    gstin = models.CharField(max_length=30, blank=True, null=True)
    fssai_license = models.CharField(max_length=50, blank=True, null=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING', db_index=True)
    admin_notes = models.TextField(blank=True, null=True)
    converted_vendor = models.ForeignKey(Vendor, on_delete=models.SET_NULL, null=True, blank=True, related_name='application')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Partner Application'
        verbose_name_plural = 'Partner Applications'
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'application_number'], name='uniq_partnerapp_tenant_number'),
        ]

    def __str__(self):
        return f"{self.application_number} - {self.business_name} ({self.status})"

    def save(self, *args, **kwargs):
        if not self.application_number:
            import random
            from django.utils import timezone
            t = timezone.now()
            self.application_number = f"APP-{t.strftime('%Y%m')}-{random.randint(1000, 9999)}"
        super().save(*args, **kwargs)


class PartnerProductProposal(models.Model):
    """
    Items submitted by approved Consignment Partners to list on ExiDash.
    Supports 1-scan auto-filling from 100k+ FMCG Master Registry or custom craft products.
    """
    STATUS_CHOICES = (
        ('PENDING_REVIEW', 'Pending Admin Review'),
        ('APPROVED', 'Approved & Published to Catalog'),
        ('REJECTED', 'Rejected'),
    )

    vendor = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='product_proposals')
    barcode = models.CharField(max_length=64, db_index=True, help_text="13-digit EAN/UPC or unique barcode")
    product_name = models.CharField(max_length=255, help_text="Official item title")
    brand_name = models.CharField(max_length=120, blank=True, null=True, help_text="Brand or manufacturer")
    category = models.ForeignKey('catalog.Category', on_delete=models.SET_NULL, null=True, blank=True, related_name='partner_proposals')
    category_name_raw = models.CharField(max_length=120, blank=True, null=True, help_text="Fallback category title")
    mrp = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), help_text="Packaging Printed MRP")
    net_weight = models.CharField(max_length=60, blank=True, null=True, help_text="e.g. 200g, 1L, 500ml")
    image_url = models.URLField(max_length=1000, blank=True, null=True, help_text="High-res product packshot URL")
    description = models.TextField(blank=True, null=True, help_text="Ingredients, shelf life, or product description")
    proposed_inward_quantity = models.PositiveIntegerField(default=12, help_text="Ready units partner wants to inward")
    fmcg_master_matched = models.BooleanField(default=False, help_text="True if auto-fetched from FMCG Master / GS1")
    
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='PENDING_REVIEW', db_index=True)
    created_product = models.ForeignKey('catalog.Product', on_delete=models.SET_NULL, null=True, blank=True, related_name='partner_proposal_origin')
    admin_notes = models.TextField(blank=True, null=True, help_text="Feedback or rejection notes from store procurement admin")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='partner_proposals_reviewed')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Partner Product Proposal'
        verbose_name_plural = 'Partner Product Proposals'

    def __str__(self):
        return f"{self.product_name} ({self.barcode}) - {self.vendor.name} [{self.status}]"


def resolve_effective_commission(vendor, product=None, category=None):
    """
    Hierarchy-based commission rate resolution:
    1. Partner custom category override (PartnerCategoryAgreement)
    2. Category commission slab (CategoryCommissionSlab)
    3. Vendor default commission percentage (Vendor.default_commission_percentage)
    4. Fallback 10.00%
    """
    target_category = category
    if not target_category and product:
        target_category = getattr(product, 'category', None)

    # 1. Negotiated custom override
    if vendor and target_category:
        agreement = PartnerCategoryAgreement.objects.filter(
            vendor=vendor,
            category=target_category,
            is_active=True
        ).first()
        if agreement and agreement.custom_commission_percentage is not None:
            return Decimal(str(agreement.custom_commission_percentage)), 'NEGOTIATED_OVERRIDE'

    # 2. Category commission slab
    if target_category:
        slab = CategoryCommissionSlab.objects.filter(
            category=target_category,
            is_active=True
        ).first()
        if slab and slab.default_commission_percentage is not None:
            return Decimal(str(slab.default_commission_percentage)), 'CATEGORY_SLAB'

    # 3. Vendor default
    if vendor and getattr(vendor, 'default_commission_percentage', None) is not None:
        return Decimal(str(vendor.default_commission_percentage)), 'VENDOR_DEFAULT'

    # 4. Fallback
    return Decimal('10.00'), 'PLATFORM_DEFAULT'

