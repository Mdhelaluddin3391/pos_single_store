from decimal import Decimal
from django.db import models
from django.utils import timezone


def default_website_modules():
    return [
        {
            'key': 'pos',
            'title': 'Point of Sale & Desktop App',
            'category': 'Retail POS',
            'included_in': 'Retail POS & Retail Multi-Location',
            'summary': 'Cross-platform counter billing for barcode and weight-based items (kg, g, L, pcs) with carry bag charges, split Cash + dynamic UPI QR, discount guardrails, 58/80mm thermal receipts, cash drawer trigger, and offline queue.',
        },
        {
            'key': 'store_app',
            'title': 'Store Operations App (Android)',
            'category': 'Mobile Apps',
            'included_in': 'All plans (role-scoped)',
            'summary': 'Dedicated Android application for floor teams. Adapts automatically to location type and role: goods receipt, barcode scanning, stock checks, and bin put-away; fulfillment workflows for delivery centers.',
        },
        {
            'key': 'customer_app',
            'title': 'Customer Ordering App (Android)',
            'category': 'Commerce',
            'included_in': 'Commerce plans',
            'summary': 'Branded commerce storefront connected strictly to Fulfillment Centers. Validates polygon or radius service zones, supports UPI and COD checkout, tracks orders live, and routes to the nearest eligible location.',
        },
        {
            'key': 'rider_app',
            'title': 'Rider Delivery App (Android)',
            'category': 'Commerce',
            'included_in': 'Commerce plans',
            'summary': 'Dedicated fleet application for staging rack pickup verification, route dispatch, delivery confirmation, and daily COD settlement ledgers reconciled inside your fulfillment console.',
        },
        {
            'key': 'loose_barcode',
            'title': 'Bulk SKUs & barcode label studio',
            'category': 'Catalog',
            'included_in': 'All plans',
            'summary': 'Create parent bulk inventory with child weight barcodes, apparel hang tags, shelf price tags, and pharmacy batch labels with thermal roll and A4 sheet layouts.',
        },
        {
            'key': 'inventory',
            'title': 'Batch inventory & expiry control',
            'category': 'Inventory',
            'included_in': 'All plans',
            'summary': 'Track purchase cost, batch numbers, expiry dates, optional or mandatory rack/bin locations, vendor goods receipt (GRN), stock adjustments, and reorder alerts.',
        },
        {
            'key': 'mega_hub',
            'title': 'HQ Console, Central Hub & transfers',
            'category': 'Multi-Location',
            'included_in': 'Multi-Location plans',
            'summary': '3-tier architecture: create unlimited Central Hubs from HQ, link retail or fulfillment branches, govern vendor POs and selling prices, dispatch boxed transfers, and process reverse returns.',
        },
        {
            'key': 'accounts',
            'title': 'Accounting, expenses & credit ledgers',
            'category': 'Finance',
            'included_in': 'All plans',
            'summary': 'Daily cash register reconciliation, store expenses, supplier payables, payroll entries, channel-separated GST/non-GST sales ledgers, and customer credit accounts with scheduled reminders (bring your own WhatsApp key).',
        },
    ]


def default_website_faqs():
    return [
        {
            'q': 'Which applications and consoles are included in each plan?',
            'a': 'Retail POS includes 1 Store Console, the Desktop App (Windows & Linux), and the Store Operations App (Android). Commerce & Delivery includes 1 Fulfillment Center Console, Store Operations App, Customer Ordering App, and Rider Delivery App. Multi-Location plans unlock all 3 consoles (HQ, Central Hub, and Branches) along with their channel apps.',
        },
        {
            'q': 'Is there a subscription charge during the 30-day trial?',
            'a': 'No. Start free for 30 days with zero upfront fee, zero card required, and zero automatic deduction. Choose your renewal plan anytime via Google Play (Android) or Razorpay/Stripe (Windows & Linux).',
        },
        {
            'q': 'Do you offer a one-time license purchase?',
            'a': 'No. ExiDash is a cloud SaaS subscription (Monthly or Yearly), ensuring continuous updates, security maintenance, and cloud access to the exact applications included in your plan.',
        },
        {
            'q': 'What happens if a subscription is not renewed after expiry?',
            'a': 'Access is automatically paused on expiry while keeping data intact (Billing and Export remain available). Workspaces resume immediately upon payment via UPI, Card, or Stripe. Unpaid workspaces inactive for 180 days receive a 15-day notice and are archived before cleanup.',
        },
        {
            'q': 'Is rack and bin tracking mandatory for every business?',
            'a': 'No. For single-location Retail POS stores (grocery, supermarket, apparel, pharmacy), rack and bin tracking is optional and can be toggled on or off anytime. For Fulfillment Centers and Central Hubs, bin tracking is enforced to preserve picking accuracy.',
        },
        {
            'q': 'How are retail and commerce inventories kept separate?',
            'a': 'Retail Store and Fulfillment Center locations always maintain independent stock ledgers, invoice series, team roles, and cashbooks. Customer and Rider apps connect exclusively to Fulfillment Centers.',
        },
        {
            'q': 'Are WhatsApp Business API and GS1 lookup fees included?',
            'a': 'No. ExiDash does not supply or bill for third-party API keys. Connect your own WhatsApp Business or GS1 provider credentials anytime under Settings.',
        },
        {
            'q': 'Which counter hardware is supported?',
            'a': 'Standard USB/Bluetooth HID barcode scanners, 58mm and 80mm thermal receipt printers, ESC/POS cash drawers, customer-facing QR displays, and barcode label printers.',
        },
    ]


class SubscriptionPlan(models.Model):
    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    tagline = models.CharField(max_length=140, blank=True, default='')
    description = models.TextField(blank=True, default='')
    badge_text = models.CharField(max_length=40, blank=True, default='')
    is_featured = models.BooleanField(default=False)
    features_list = models.JSONField(default=list, blank=True)

    # Domestic (INR) & International (USD) pricing
    price_monthly = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    price_yearly = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    price_onetime = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    price_monthly_usd = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    price_yearly_usd = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    price_onetime_usd = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    is_lifetime = models.BooleanField(default=False)
    trial_days = models.PositiveIntegerField(default=30)

    # Facility & staff limits (-1 means unlimited)
    max_super_stores = models.IntegerField(default=1)
    max_dark_stores = models.IntegerField(default=0)
    max_mega_stores = models.IntegerField(default=0)
    max_counters = models.IntegerField(default=5)
    max_staff = models.IntegerField(default=-1)

    # Feature & Panel entitlements
    allow_pos = models.BooleanField(default=True)
    allow_online = models.BooleanField(default=False)
    allow_mega_hub = models.BooleanField(default=False)
    allow_multi_branch = models.BooleanField(default=False)
    allow_hq_panel = models.BooleanField(default=False)
    allow_whatsapp_api = models.BooleanField(default=True)
    allow_loyalty = models.BooleanField(default=True)
    allow_gs1_api = models.BooleanField(default=True)

    is_active = models.BooleanField(default=True)
    is_public = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('sort_order', 'price_monthly', 'id')

    def __str__(self):
        return f"{self.name} ({self.code})"


class TenantSubscription(models.Model):
    STATUS_CHOICES = [
        ('TRIAL', 'Free Trial'),
        ('ACTIVE', 'Active'),
        ('LIFETIME', 'Lifetime Owned'),
        ('PAST_DUE', 'Past Due'),
        ('SUSPENDED', 'Suspended'),
    ]
    BILLING_CYCLE_CHOICES = [
        ('MONTHLY', 'Monthly'),
        ('YEARLY', 'Yearly'),
        ('LIFETIME', 'Lifetime (One-Time)'),
    ]
    CURRENCY_CHOICES = [
        ('INR', 'INR'),
        ('USD', 'USD'),
    ]

    tenant = models.OneToOneField(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        related_name='subscription',
    )
    plan = models.ForeignKey(
        SubscriptionPlan,
        on_delete=models.PROTECT,
        related_name='subscriptions',
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='TRIAL')
    billing_cycle = models.CharField(max_length=12, choices=BILLING_CYCLE_CHOICES, default='MONTHLY')
    preferred_currency = models.CharField(max_length=8, choices=CURRENCY_CHOICES, default='INR')
    started_at = models.DateTimeField(default=timezone.now)
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    razorpay_subscription_id = models.CharField(max_length=120, blank=True, default='')
    stripe_customer_id = models.CharField(max_length=120, blank=True, default='')
    stripe_subscription_id = models.CharField(max_length=120, blank=True, default='')
    last_alert_at = models.DateTimeField(null=True, blank=True)
    # ₹1 anti-abuse trial verification & automated 6-month purge lifecycle
    trial_verification_paid = models.BooleanField(default=False)
    trial_verification_payment_id = models.CharField(max_length=140, blank=True, default='')
    trial_verification_amount = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal('0.00'))
    signup_device_hash = models.CharField(max_length=64, blank=True, default='')
    last_active_at = models.DateTimeField(null=True, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    purge_warning_sent_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-updated_at',)

    def __str__(self):
        return f"{self.tenant.name} — {self.plan.code} ({self.status})"


class TenantInvoice(models.Model):
    STATUS_CHOICES = [
        ('DRAFT', 'Draft'),
        ('PENDING', 'Pending'),
        ('AWAITING_APPROVAL', 'Awaiting Verification'),
        ('PAID', 'Paid'),
        ('VOID', 'Void'),
    ]
    GATEWAY_CHOICES = [
        ('RAZORPAY', 'Razorpay (India UPI / Cards)'),
        ('STRIPE', 'Stripe (International Cards)'),
        ('MANUAL_UPI', 'Direct UPI Transfer'),
        ('MANUAL_BANK', 'Bank Transfer (NEFT / IMPS)'),
        ('ADMIN_MANUAL', 'Company Manual Invoice'),
    ]
    BILLING_CYCLE_CHOICES = [
        ('MONTHLY', 'Monthly'),
        ('YEARLY', 'Yearly'),
        ('LIFETIME', 'One-Time / Lifetime'),
    ]

    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        related_name='saas_invoices',
    )
    subscription = models.ForeignKey(
        TenantSubscription,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='invoices',
    )
    # Server-side billed plan & cycle (never trust verify-payment client payload)
    plan = models.ForeignKey(
        SubscriptionPlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='invoices',
    )
    billing_cycle = models.CharField(max_length=12, choices=BILLING_CYCLE_CHOICES, default='MONTHLY')
    gateway = models.CharField(max_length=24, choices=GATEWAY_CHOICES, default='ADMIN_MANUAL')
    gateway_order_id = models.CharField(max_length=140, blank=True, default='', db_index=True)
    gateway_payment_id = models.CharField(max_length=140, blank=True, default='')

    invoice_number = models.CharField(max_length=40, unique=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=8, default='INR')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING', db_index=True)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    payment_ref = models.CharField(max_length=140, blank=True, default='')
    payment_proof_ref = models.CharField(max_length=140, blank=True, default='')
    payment_proof_notes = models.TextField(blank=True, default='')
    approved_by = models.ForeignKey(
        'users.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_saas_invoices',
    )
    rejected_reason = models.CharField(max_length=240, blank=True, default='')
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at', '-id')

    def __str__(self):
        return f"{self.invoice_number} — {self.tenant.name} ({self.currency} {self.amount})"


class PlatformNotification(models.Model):
    NOTIF_TYPES = [
        ('NEW_SIGNUP', 'New Trial Signup'),
        ('TRIAL_EXPIRING_7D', 'Trial Ending (7 Days)'),
        ('TRIAL_EXPIRING_3D', 'Trial Ending (3 Days)'),
        ('TRIAL_EXPIRING_1D', 'Trial Ending (Tomorrow)'),
        ('TRIAL_EXPIRED', 'Trial Expired'),
        ('PLAN_EXPIRING_7D', 'Plan Renewing (7 Days)'),
        ('PLAN_EXPIRING_3D', 'Plan Renewing (3 Days)'),
        ('PLAN_EXPIRING_1D', 'Plan Renewing (Tomorrow)'),
        ('PLAN_EXPIRED', 'Plan Expired'),
        ('PAYMENT_RECEIVED', 'Payment Received'),
        ('PAYMENT_PROOF_SUBMITTED', 'Manual Payment Submitted'),
        ('NEW_TICKET', 'New Support Ticket'),
        ('PURGE_WARNING', '6-Month Data Purge Warning'),
        ('TENANT_PURGED', 'Inactive Tenant Purged'),
    ]
    SEVERITY_CHOICES = [
        ('INFO', 'Info'),
        ('WARNING', 'Warning'),
        ('URGENT', 'Urgent'),
    ]
    STATUS_CHOICES = [
        ('UNREAD', 'Unread'),
        ('CALL_PENDING', 'Call Pending'),
        ('CALLED', 'Called'),
        ('RESOLVED', 'Resolved'),
        ('DISMISSED', 'Dismissed'),
    ]

    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='platform_notifications',
    )
    subscription = models.ForeignKey(
        TenantSubscription,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='platform_notifications',
    )
    notif_type = models.CharField(max_length=32, choices=NOTIF_TYPES, db_index=True)
    severity = models.CharField(max_length=12, choices=SEVERITY_CHOICES, default='INFO')
    title = models.CharField(max_length=180)
    message = models.TextField(blank=True, default='')
    contact_name = models.CharField(max_length=120, blank=True, default='')
    contact_phone = models.CharField(max_length=32, blank=True, default='')
    contact_email = models.CharField(max_length=160, blank=True, default='')
    days_left_snapshot = models.IntegerField(null=True, blank=True)
    dedup_key = models.CharField(max_length=140, unique=True, null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='UNREAD', db_index=True)
    call_notes = models.TextField(blank=True, default='')
    contacted_at = models.DateTimeField(null=True, blank=True)
    contacted_by = models.ForeignKey(
        'users.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='handled_platform_notifications',
    )
    email_sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at', '-id')

    def __str__(self):
        return f"[{self.severity}] {self.title} ({self.status})"


def default_onboarding_config():
    return {
        'welcome_badge': 'SINGLE-STORE RETAIL OS',
        'welcome_greeting': 'Welcome to ExiDash Store POS',
        'welcome_subtitle': (
            'Fast, offline-ready retail billing, stock control, barcode stickers, '
            'Pay Later credit ledger & daily P&L — built for Windows, Linux & Android.'
        ),
        'video_setup_headline': 'Need Help? Free Live Video-Call Setup!',
        'video_setup_message': (
            'Not sure how to configure your store settings, 58/80mm thermal printer, or barcode scanner? '
            'Contact our team anytime — we will personally set up your entire store over a live video call.'
        ),
        'setup_guide_label': 'Open Full Setup Guide on Website',
        'quick_steps': [
            {
                'title': '1. Store Profile & Business Type',
                'desc': 'Open Settings → Store Profile to set Store Name, Business Type (Grocery, Supermarket, Apparel, Pharmacy, Electronics), Country/Currency, GSTIN & UPI ID.',
            },
            {
                'title': '2. Thermal Printer & Barcode Scanner',
                'desc': 'Open Settings → Printers & Counter to pick your 58/80mm USB or LAN printer and pair your Android Store App scanner via QR.',
            },
            {
                'title': '3. Add Products & Opening Stock',
                'desc': 'Scan product barcodes in Products or Inventory → GRN Receive to add MRP, selling price, cost & loose-weight items.',
            },
            {
                'title': '4. Start Counter Billing & Shift Close',
                'desc': 'Open POS Billing to scan items, accept Cash/UPI/Split/Pay Later, print receipts, and close cash shift at night.',
            },
        ],
    }


class PlatformWebsiteConfig(models.Model):
    """Singleton dynamic website CMS & offline payment bank details managed from /platform."""
    key = models.CharField(max_length=24, unique=True, default='primary')
    brand_name = models.CharField(max_length=60, default='ExiDash')
    brand_tagline = models.CharField(max_length=120, default='Retail & Hyperlocal Business OS')
    announcement_enabled = models.BooleanField(default=True)
    announcement_text = models.CharField(
        max_length=220,
        default='Start with a 1-month (30-day) free trial — no card required and zero auto-charge.',
    )
    hero_title = models.CharField(
        max_length=160,
        default='Retail infrastructure for counters, dark stores, and chains',
    )
    hero_subtitle = models.TextField(
        default='Manage point-of-sale billing, fulfillment centers, delivery fleets, and centralized procurement from one isolated multi-tenant platform.',
    )
    hero_cta_primary = models.CharField(max_length=60, default='Start 30-day free trial')
    hero_cta_secondary = models.CharField(max_length=60, default='Explore plans')
    default_trial_days = models.PositiveIntegerField(default=30)
    trial_verification_fee_inr = models.PositiveIntegerField(default=0)

    # Multi-platform downloadable apps (Windows / Linux / Android Phone & Tablet)
    desktop_app_version = models.CharField(max_length=32, default='1.0.0')
    download_windows_url = models.CharField(max_length=320, blank=True, default='')
    download_linux_url = models.CharField(max_length=320, blank=True, default='')
    download_linux_deb_url = models.CharField(max_length=320, blank=True, default='')
    download_android_admin_url = models.CharField(max_length=320, blank=True, default='')
    download_android_store_url = models.CharField(max_length=320, blank=True, default='')
    download_android_customer_url = models.CharField(max_length=320, blank=True, default='')
    download_android_rider_url = models.CharField(max_length=320, blank=True, default='')

    # Sales / Support contact (shown on website & trial alerts)
    sales_phone = models.CharField(max_length=32, blank=True, default='')
    sales_whatsapp = models.CharField(max_length=32, blank=True, default='')
    sales_email = models.CharField(max_length=160, blank=True, default='')
    support_hours = models.CharField(max_length=120, default='Mon–Sat, 9:00 AM – 8:00 PM IST')

    # Company billing & offline UPI / Bank transfer instructions
    company_legal_name = models.CharField(max_length=140, blank=True, default='ExiDash')
    company_address = models.TextField(blank=True, default='')
    company_gstin = models.CharField(max_length=24, blank=True, default='')
    company_upi_id = models.CharField(max_length=120, blank=True, default='')
    bank_name = models.CharField(max_length=120, blank=True, default='')
    bank_account_name = models.CharField(max_length=140, blank=True, default='')
    bank_account_number = models.CharField(max_length=60, blank=True, default='')
    bank_ifsc = models.CharField(max_length=24, blank=True, default='')
    payment_instructions = models.TextField(
        blank=True,
        default='After completing a UPI or bank transfer, enter your UTR / transaction reference below. Our team verifies and activates your plan promptly.',
    )

    # Dynamic website sections & Desktop Onboarding / Setup Guide
    setup_guide_url = models.CharField(max_length=320, blank=True, default='')
    onboarding_config = models.JSONField(default=default_onboarding_config, blank=True)
    modules = models.JSONField(default=default_website_modules, blank=True)
    faqs = models.JSONField(default=default_website_faqs, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Platform Website Configuration'

    def __str__(self):
        return f"Website Config ({self.key})"

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(key='primary')
        return obj


class SupportTicket(models.Model):
    CATEGORY_CHOICES = [
        ('BILLING', 'Billing & Plan'),
        ('TECHNICAL', 'Technical Issue'),
        ('HARDWARE', 'Printer / Scanner Hardware'),
        ('ACCOUNT', 'Account & Access'),
        ('FEATURE', 'Feature Request'),
        ('OTHER', 'General Question'),
    ]
    PRIORITY_CHOICES = [
        ('LOW', 'Low'),
        ('MEDIUM', 'Medium'),
        ('HIGH', 'High'),
        ('URGENT', 'Urgent'),
    ]
    STATUS_CHOICES = [
        ('OPEN', 'Open'),
        ('IN_PROGRESS', 'In Progress'),
        ('WAITING_CUSTOMER', 'Waiting on Owner'),
        ('RESOLVED', 'Resolved'),
        ('CLOSED', 'Closed'),
    ]

    ticket_number = models.CharField(max_length=32, unique=True, db_index=True)
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        related_name='support_tickets',
    )
    store = models.ForeignKey(
        'warehouse.Store',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='support_tickets',
    )
    created_by = models.ForeignKey(
        'users.User',
        on_delete=models.CASCADE,
        related_name='created_support_tickets',
    )
    assigned_to = models.ForeignKey(
        'users.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_support_tickets',
    )
    subject = models.CharField(max_length=200)
    category = models.CharField(max_length=24, choices=CATEGORY_CHOICES, default='TECHNICAL')
    priority = models.CharField(max_length=16, choices=PRIORITY_CHOICES, default='MEDIUM')
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default='OPEN', db_index=True)
    last_reply_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-last_reply_at', '-id')

    def __str__(self):
        return f"{self.ticket_number} — {self.subject} ({self.status})"


class SupportTicketMessage(models.Model):
    ticket = models.ForeignKey(
        SupportTicket,
        on_delete=models.CASCADE,
        related_name='messages',
    )
    sender = models.ForeignKey(
        'users.User',
        on_delete=models.CASCADE,
        related_name='support_ticket_messages',
    )
    is_staff_reply = models.BooleanField(default=False)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('created_at', 'id')

    def __str__(self):
        return f"Msg #{self.id} on {self.ticket.ticket_number}"


class TrialClaim(models.Model):
    """Persistent anti-abuse hash ledger preventing repeat free-trial farming (survives 6-month purge)."""
    phone_hash = models.CharField(max_length=64, db_index=True, blank=True, default='')
    email_hash = models.CharField(max_length=64, db_index=True, blank=True, default='')
    gstin_hash = models.CharField(max_length=64, db_index=True, blank=True, default='')
    device_hash = models.CharField(max_length=64, db_index=True, blank=True, default='')
    payment_id = models.CharField(max_length=140, blank=True, default='', db_index=True)
    signup_ip = models.CharField(max_length=64, blank=True, default='')
    tenant_slug = models.CharField(max_length=80, blank=True, default='')
    plan_code = models.CharField(max_length=40, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at', '-id')

    def __str__(self):
        return f"TrialClaim {self.tenant_slug or self.id} ({self.plan_code})"


class TenantPurgeLog(models.Model):
    """Immutable audit log recorded whenever an unpaid inactive tenant is purged after 6 months."""
    tenant_slug = models.CharField(max_length=80, db_index=True)
    tenant_name = models.CharField(max_length=150)
    plan_code = models.CharField(max_length=40, blank=True, default='')
    reason = models.TextField(blank=True, default='')
    backup_path = models.CharField(max_length=320, blank=True, default='')
    counts_json = models.JSONField(default=dict, blank=True)
    purged_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-purged_at', '-id')

    def __str__(self):
        return f"Purged {self.tenant_slug} @ {self.purged_at}"
