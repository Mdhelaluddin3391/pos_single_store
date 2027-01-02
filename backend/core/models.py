from decimal import Decimal
from django.db import models
from django.conf import settings
from warehouse.models import Store


class InboundTransportExpense(models.Model):
    """
    Tracks vehicle freight, cartage, and transportation expenses
    incurred when procuring, restocking, or bringing goods to the dark store / warehouse.
    Completely isolated from inventory stock calculations to ensure safety of existing data.
    """
    PAYMENT_MODES = (
        ('CASH', 'Cash'),
        ('UPI', 'UPI / Online Transfer'),
        ('PETTY_CASH', 'Store Petty Cash'),
        ('STAFF_PAID', 'Paid by Staff / Reimbursement'),
        ('BANK_TRANSFER', 'Bank Transfer (NEFT/RTGS)'),
        ('OTHER', 'Other'),
    )

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='transport_expenses')
    trip_date = models.DateField(db_index=True, help_text="Date of vehicle trip / freight payment")
    amount = models.DecimalField(max_digits=10, decimal_places=2, help_text="Carriage / freight cost in INR")

    # Transporter & Vehicle details
    vehicle_type = models.CharField(max_length=100, blank=True, null=True, help_text="e.g. Mini Truck, Cargo Auto, Commercial Van, Pickup Truck")
    vehicle_number = models.CharField(max_length=50, blank=True, null=True, help_text="Vehicle registration number")
    driver_name = models.CharField(max_length=150, blank=True, null=True, help_text="Driver or transporter name")
    driver_phone = models.CharField(max_length=20, blank=True, null=True, help_text="Driver contact number")

    # Payment & purpose details
    payment_mode = models.CharField(max_length=30, choices=PAYMENT_MODES, default='CASH', db_index=True)
    notes = models.TextField(blank=True, null=True, help_text="Notes / purpose of trip e.g. Mandi restock, Wholesale dry goods, Vendor consignment")
    receipt_number = models.CharField(max_length=100, blank=True, null=True, help_text="Bilty, voucher, or receipt number")
    receipt_image = models.ImageField(upload_to='transport_receipts/', blank=True, null=True)

    # Auditing
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_transport_expenses'
    )

    class Meta:
        ordering = ['-trip_date', '-created_at']
        verbose_name = 'Inbound Transport Expense'
        verbose_name_plural = 'Inbound Transport Expenses'

    def __str__(self):
        store_label = self.store.name if self.store else 'Store'
        return f"{self.trip_date} - ₹{self.amount} ({store_label})"


class ExpenseCategory(models.Model):
    """
    Standardized & dynamic Chart of Accounts expense category.
    Allows pre-configured system categories (Rent, Electricity, Fleet, etc.)
    as well as custom user-defined categories.
    """
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='expense_categories',
        db_index=True,
    )
    code = models.CharField(max_length=50, help_text="e.g. RENT, ELECTRICITY, FLEET_VEHICLE, CUSTOM_CODE")
    name = models.CharField(max_length=100, help_text="Human-readable category name")
    description = models.TextField(blank=True, null=True)
    icon_name = models.CharField(max_length=50, default='Receipt', help_text="Lucide icon name (e.g. Home, Zap, Truck, Users)")
    color_code = models.CharField(max_length=50, default='blue', help_text="Tailwind color token (e.g. emerald, blue, amber, rose, purple)")
    is_system_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-is_system_default', 'name']
        verbose_name = 'Expense Category'
        verbose_name_plural = 'Expense Categories'
        constraints = [
            models.UniqueConstraint(fields=['tenant', 'code'], name='uniq_expcat_tenant_code'),
        ]

    def __str__(self):
        return str(self.name or f"ExpenseCategory #{self.pk}")


class StoreExpense(models.Model):
    """
    General Operating Expenses (OpEx) Ledger.
    Tracks monthly store room rent, electricity bills, delivery vehicles/fleet,
    staff wages, consumables, and custom dynamic attributes.
    """
    PAYMENT_STATUS = (
        ('PAID', 'Paid'),
        ('PENDING', 'Pending / Due'),
        ('PARTIAL', 'Partially Paid'),
    )

    PAYMENT_MODES = (
        ('BANK_TRANSFER', 'Bank Transfer (Current Account)'),
        ('UPI', 'UPI / QR Code'),
        ('CASH_DRAWER', 'POS Counter Cash Drawer'),
        ('STORE_SAFE', 'Store Safe / Cash Locker'),
        ('PETTY_CASH', 'Store Petty Cash'),
        ('CHEQUE', 'Bank Cheque'),
        ('STAFF_PAID', 'Paid by Staff / Reimbursement'),
        ('OTHER', 'Other'),
    )

    CHANNEL_CHOICES = (
        ('SHARED', 'Shared Store Overhead (Split Online/POS)'),
        ('ONLINE', 'Online Delivery & E-Commerce Only'),
        ('POS', 'Super Store POS Counter Only'),
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='operating_expenses',
        help_text="Dark Store / Warehouse. Null indicates Central HQ / Enterprise-wide overhead."
    )
    channel = models.CharField(
        max_length=15,
        choices=CHANNEL_CHOICES,
        default='SHARED',
        db_index=True,
        help_text="Accounting channel attribution: ONLINE, POS, or SHARED",
    )
    online_split_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('50.00'),
        help_text="Percentage of shared expense allocated to Commerce Ledger (remainder allocated to Retail POS Ledger)",
    )
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT, related_name='expenses')
    title = models.CharField(max_length=200, help_text="Title e.g. 'November 2026 Dark Store Room Rent'")
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text="Billed amount in INR")

    # Financial Timing & Accrual
    billing_period = models.CharField(
        max_length=7,
        db_index=True,
        help_text="Format: YYYY-MM (e.g. 2026-11) for monthly accounting accrual"
    )
    expense_date = models.DateField(db_index=True, help_text="Date invoice was issued or incurred")
    due_date = models.DateField(null=True, blank=True, help_text="Due date for pending bills")
    paid_date = models.DateField(null=True, blank=True, help_text="Date payment actually cleared")

    # Payment Status & Account
    payment_status = models.CharField(max_length=20, choices=PAYMENT_STATUS, default='PAID', db_index=True)
    payment_mode = models.CharField(max_length=30, choices=PAYMENT_MODES, default='BANK_TRANSFER', db_index=True)
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))

    # Specific Linkage (Landlord, Electricity Board, Fleet Vehicles)
    payee_name = models.CharField(max_length=150, blank=True, null=True, help_text="Landlord, Electricity Board, Vendor name")
    vehicle_number = models.CharField(max_length=50, blank=True, null=True, help_text="Vehicle registration number if vehicle expense")
    bill_number = models.CharField(max_length=100, blank=True, null=True, help_text="Bill / Invoice / Consumer ID number")
    receipt_document = models.FileField(upload_to='expense_vouchers/%Y/%m/', blank=True, null=True)
    notes = models.TextField(blank=True, null=True)

    # Dynamic Extensible JSON Attributes (Meter Unit Reading, Odometer KM, GSTIN, Challan No.)
    extra_data = models.JSONField(default=dict, blank=True, help_text="Dynamic custom key-value attributes")

    # Auditing
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_store_expenses'
    )

    class Meta:
        ordering = ['-expense_date', '-created_at']
        verbose_name = 'Store Operating Expense'
        verbose_name_plural = 'Store Operating Expenses'

    def __str__(self):
        store_label = self.store.name if self.store else 'HQ Global'
        return f"[{self.billing_period}] {self.title} - ₹{self.amount} ({store_label})"


class RecurringExpenseProfile(models.Model):
    """
    Template for recurring monthly fixed expenses (Room rent, vehicle EMIs, broadband)
    enabling 1-click or automated generation of monthly bills.
    """
    FREQUENCY_CHOICES = (
        ('MONTHLY', 'Monthly'),
        ('QUARTERLY', 'Quarterly'),
        ('ANNUAL', 'Annual'),
    )

    store = models.ForeignKey(Store, on_delete=models.CASCADE, null=True, blank=True, related_name='recurring_expenses')
    channel = models.CharField(max_length=15, choices=StoreExpense.CHANNEL_CHOICES, default='SHARED', db_index=True)
    online_split_pct = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('50.00'))
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT)
    title = models.CharField(max_length=200, help_text="e.g. Monthly Room Rent - Dark Store #1")
    default_amount = models.DecimalField(max_digits=12, decimal_places=2)
    frequency = models.CharField(max_length=20, choices=FREQUENCY_CHOICES, default='MONTHLY')
    due_day_of_month = models.PositiveSmallIntegerField(default=5, help_text="Day of month when bill is due (1-31)")
    payee_name = models.CharField(max_length=150, blank=True, null=True)
    payment_mode = models.CharField(max_length=30, default='BANK_TRANSFER')
    vehicle_number = models.CharField(max_length=50, blank=True, null=True)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['title']
        verbose_name = 'Recurring Expense Profile'
        verbose_name_plural = 'Recurring Expense Profiles'

    def __str__(self):
        store_label = self.store.name if self.store else 'HQ'
        return f"{self.title} - ₹{self.default_amount} ({store_label})"


class MonthlyAccountReconciliation(models.Model):
    """
    The Accountant System: Monthly Cashbook & Financial Balance Reconciliation.
    Reconciles Month Opening Balance, Sales Cash & Online Inflows, OpEx & Vendor Outflows,
    and flags any physical cash vs bank statement variances.
    """
    STATUS_CHOICES = (
        ('DRAFT_OPEN', 'Open & Transacting'),
        ('UNDER_AUDIT', 'Under Month-End Audit'),
        ('RECONCILED_LOCKED', 'Reconciled & Locked by Accountant'),
    )
    CHANNEL_CHOICES = (
        ('CONSOLIDATED', 'Consolidated (Online + POS + Shared)'),
        ('ONLINE', 'Commerce Ledger'),
        ('POS', 'Retail POS Ledger'),
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='monthly_reconciliations',
        help_text="Null for Enterprise Combined Cashbook"
    )
    channel = models.CharField(
        max_length=20,
        choices=CHANNEL_CHOICES,
        default='CONSOLIDATED',
        db_index=True,
        help_text="Accounting book channel: CONSOLIDATED, ONLINE, or POS",
    )
    period = models.CharField(max_length=7, db_index=True, help_text="Format: YYYY-MM (e.g. 2026-11)")

    # 1. Opening Balances (1st of month)
    opening_cash_drawer = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Cash drawer balance on 1st date")
    opening_bank_balance = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Bank current account balance on 1st date")
    opening_total_balance = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))

    # 2. Inflows (Money came in)
    inflow_orders_cash = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Cash on Delivery (COD) collected")
    inflow_orders_online = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Online UPI / Cards collected")
    inflow_pay_later_recovery = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Credit ledger recovery")
    inflow_other_cash = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Other cash deposits / owner capital added to drawer")
    inflow_other_bank = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Other bank deposits / owner capital added to bank")
    inflow_other_deposits = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Direct deposits / Capital")
    total_inflows = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))

    # 3. Outflows (Money went out)
    outflow_room_rent = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    outflow_electricity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    outflow_fleet_vehicles = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    outflow_inbound_freight = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    outflow_vendor_payouts = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    outflow_stock_purchases = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Distributor & wholesale stock bill payments (Cash/Bank)")
    outflow_customer_refunds = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Cash/Online refunds issued for returned items")
    outflow_employee_salaries = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Staff wages, rider payouts, salaries")
    outflow_extra_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Petty cash, packaging, maintenance, sundry extra expenses")
    outflow_other_opex = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_opex_outflows = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Operating expenses deducted in P&L")
    total_outflows = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))

    # 3b. Contra Transfers & Owner Drawings (Cash <-> Bank <-> Locker/Owner; do not affect P&L)
    transfer_cash_to_bank = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Cash drawer deposited into bank current account")
    transfer_bank_to_cash = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Bank withdrawal / change added to cash drawer")
    outflow_owner_drawings = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Safe drops & owner drawings (Cash/Bank)")

    # 4. Expected Closing Balances (Opening + Inflows - Outflows)
    expected_closing_cash = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    expected_closing_bank = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    expected_total_closing = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))

    # 5. Actual Physical Count & Bank Statement Balance (None until entered at month-end closing)
    actual_closing_cash = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, default=None)
    actual_closing_bank = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, default=None)
    actual_total_closing = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, default=None)

    # 6. Variance (Actual minus Expected; None until physical count is entered)
    cash_variance = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, default=None)
    bank_variance = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, default=None)
    total_variance = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, default=None)

    # 7. Customer Credit / Pay Later Audit
    opening_pay_later_outstanding = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Total pending customer credit at start of month")
    inflow_new_pay_later_given = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Total new customer credit granted this month")
    closing_pay_later_outstanding = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Total pending customer credit at end of month")

    # 8. Physical Stock Audit & Shrinkage Loss (Cost of damages, expiry, count shortage)
    inventory_damaged_loss = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Total damaged goods monetary cost in INR")
    inventory_expired_loss = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Total expired goods monetary cost in INR")
    inventory_shortage_loss = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Cycle count shortage / missing goods monetary cost in INR")
    total_inventory_shrinkage_loss = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Sum of damaged + expired + shortage losses")

    # 9. Profit & Loss Metrics
    gross_sales_revenue = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Gross revenue from delivered sales")
    total_returns_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Total customer returns value deducted for net sales")
    cost_of_goods_sold = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Cost of goods sold (COGS) at purchase price")
    gross_profit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Net Sales minus COGS minus Inventory Shrinkage")
    net_profit_after_all_opex = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Net profit after all operating expenses, rent, bills, salaries, petty expenses")

    # 10. Month-End Business Assets, Liabilities & Net Worth Snapshot
    closing_stock_asset_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Current sellable stock valuation at purchase cost")
    closing_distributor_payables = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Unpaid distributor bills payable")
    closing_vendor_payables = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Unsettled consignment vendor payouts payable")
    total_business_assets = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Cash + Bank + Closing Stock Asset + Market Credit Receivable")
    total_business_liabilities = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Distributor Payables + Vendor Payables")
    net_business_worth = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), help_text="Total Business Assets minus Total Business Liabilities")

    # Audit & Locking
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='DRAFT_OPEN', db_index=True)
    audited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='audited_reconciliations')
    audited_at = models.DateTimeField(null=True, blank=True)
    audit_notes = models.TextField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-period']
        unique_together = ('store', 'period', 'channel')
        verbose_name = 'Monthly Account Reconciliation'
        verbose_name_plural = 'Monthly Account Reconciliations'

    def __str__(self):
        store_label = self.store.name if self.store else 'Central HQ Combined'
        return f"[{self.period} | {self.channel}] Reconciliation - {store_label} ({self.status})"


class CashBankTransfer(models.Model):
    """
    Contra Transfers, Safe-Drops, Owner Drawings & Capital Additions.
    Tracks internal money movements (Cash <-> Bank) and owner equity movements
    so cash drawer & bank balances always reconcile without distorting P&L.
    """
    TRANSFER_TYPES = (
        ('SAFE_DROP', 'POS Cash Drawer -> Store Safe / Locker'),
        ('SAFE_TO_BANK', 'Store Safe / Locker -> Bank Deposit'),
        ('SAFE_TO_DRAWER', 'Store Safe / Locker -> POS Cash Drawer (Float)'),
        ('BANK_TO_SAFE', 'Bank -> Store Safe / Locker Withdrawal'),
        ('CASH_TO_BANK', 'POS Cash Drawer -> Bank Deposit'),
        ('BANK_TO_CASH', 'Bank -> POS Cash Drawer Withdrawal'),
        ('OWNER_DRAWING', 'Owner Drawing / Personal Withdrawal'),
        ('CAPITAL_ADDED', 'Owner Capital Added'),
    )
    ACCOUNT_MODES = (
        ('CASH_DRAWER', 'POS Cash Drawer'),
        ('STORE_SAFE', 'Store Safe / Cash Locker'),
        ('BANK', 'Bank Current Account'),
    )
    CHANNEL_CHOICES = (
        ('SHARED', 'Shared / General Store'),
        ('ONLINE', 'Online Commerce'),
        ('POS', 'POS Counter'),
    )
    PURPOSE_CHOICES = (
        ('BANK_DEPOSIT', 'Bank Cash Deposit'),
        ('BANK_CHANGE_WITHDRAWAL', 'Bank Withdrawal for Drawer Change'),
        ('SAFE_DROP_LOCKER', 'Locker / Safe Drop'),
        ('OWNER_PERSONAL_DRAWING', 'Owner Personal Drawing'),
        ('OWNER_HOUSEHOLD', 'Owner / Home Expense Withdrawal'),
        ('STAFF_ADVANCE', 'Staff Advance / Loan'),
        ('SUPPLIER_ADVANCE', 'Supplier Advance'),
        ('PETTY_SUPPLIES', 'Store Petty Supplies / Tea / Cleaning'),
        ('FREIGHT_DELIVERY', 'Vehicle / Freight / Delivery Cash Out'),
        ('REPAIR_MAINTENANCE', 'Shop Repair & Maintenance'),
        ('CAPITAL_INJECTION', 'Owner Capital Added'),
        ('OTHER', 'Other (Specify in Notes)'),
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='cash_bank_transfers',
    )
    channel = models.CharField(
        max_length=15,
        choices=CHANNEL_CHOICES,
        default='SHARED',
        db_index=True,
    )
    transfer_type = models.CharField(max_length=30, choices=TRANSFER_TYPES, db_index=True)
    purpose_category = models.CharField(
        max_length=40,
        choices=PURPOSE_CHOICES,
        default='BANK_DEPOSIT',
        db_index=True,
        help_text="Explicit reason/head for why money was withdrawn or moved",
    )
    payee_name = models.CharField(
        max_length=150,
        blank=True,
        default='',
        help_text="Person/Entity who received the money or bank account name",
    )
    voucher_number = models.CharField(
        max_length=50,
        blank=True,
        default='',
        db_index=True,
        help_text="Auto-generated or physical voucher slip number",
    )
    account_mode = models.CharField(max_length=20, choices=ACCOUNT_MODES, default='CASH_DRAWER')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    transfer_date = models.DateField(db_index=True)
    reference_number = models.CharField(max_length=100, blank=True, null=True)
    notes = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cash_bank_transfers',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.voucher_number:
            import uuid
            from django.utils import timezone as _tz
            d_part = (self.transfer_date or _tz.localtime(_tz.now()).date()).strftime('%Y%m')
            self.voucher_number = f"VCH-{d_part}-{uuid.uuid4().hex[:5].upper()}"
        super().save(*args, **kwargs)

    class Meta:
        ordering = ['-transfer_date', '-created_at']
        verbose_name = 'Cash / Bank Transfer & Drawing'
        verbose_name_plural = 'Cash / Bank Transfers & Drawings'

    def __str__(self):
        return f"{self.transfer_date} | {self.get_transfer_type_display()} - ₹{self.amount}"


class StaffPayrollEntry(models.Model):
    """
    Staff Salary Advances & Monthly Payroll Payouts.
    Automatically creates the linked StoreExpense (STAFF_PAYROLL) and syncs
    CASH_DRAWER / PETTY_CASH disbursements to any open POSShift without double-counting.
    """
    ENTRY_TYPES = (
        ('ADVANCE', 'Salary Advance'),
        ('SALARY_PAYOUT', 'Monthly Salary Payout'),
    )
    PAYMENT_MODES = (
        ('CASH_DRAWER', 'Store Physical Cash Drawer'),
        ('PETTY_CASH', 'Store Petty Cash'),
        ('BANK_TRANSFER', 'Bank Transfer (Current Account)'),
        ('UPI', 'UPI / QR Code'),
    )

    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='staff_payroll_entries',
    )
    staff = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='payroll_entries',
    )
    entry_type = models.CharField(max_length=20, choices=ENTRY_TYPES, db_index=True)
    channel = models.CharField(
        max_length=15,
        choices=CashBankTransfer.CHANNEL_CHOICES,
        default='SHARED',
        db_index=True,
    )
    online_split_pct = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('50.00'),
        help_text="When channel is SHARED, percentage allocated to Online Ledger (remainder goes to POS Ledger).",
    )
    billing_period = models.CharField(max_length=7, db_index=True, help_text="Format: YYYY-MM")
    entry_date = models.DateField(db_index=True)
    gross_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    advance_deducted = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2)
    payment_mode = models.CharField(max_length=30, choices=PAYMENT_MODES, default='CASH_DRAWER', db_index=True)
    notes = models.TextField(blank=True, null=True)
    linked_expense = models.OneToOneField(
        StoreExpense,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payroll_entry',
    )
    is_settled_into_salary = models.BooleanField(default=False, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_payroll_entries',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-entry_date', '-created_at']
        verbose_name = 'Staff Payroll Entry'
        verbose_name_plural = 'Staff Payroll Entries'

    def __str__(self):
        staff_name = self.staff.name or self.staff.phone if self.staff else 'Staff'
        return f"[{self.billing_period}] {staff_name} ({self.entry_type}) - ₹{self.paid_amount}"


class AuditLog(models.Model):
    """Immutable compliance & accountability trail across stores and tenants."""
    tenant = models.ForeignKey(
        'warehouse.Tenant',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    store = models.ForeignKey(
        'warehouse.Store',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    actor_name = models.CharField(max_length=150, blank=True, default='')
    actor_role = models.CharField(max_length=30, blank=True, default='')
    action = models.CharField(max_length=60, db_index=True)
    target_model = models.CharField(max_length=60, blank=True, default='')
    target_id = models.CharField(max_length=64, blank=True, default='')
    summary = models.CharField(max_length=255)
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['tenant', 'created_at'], name='audit_tenant_created_idx'),
            models.Index(fields=['store', 'created_at'], name='audit_store_created_idx'),
            models.Index(fields=['action', 'created_at'], name='audit_action_created_idx'),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None and not kwargs.get('force_insert', False):
            raise PermissionError('AuditLog entries are immutable and cannot be modified.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError('AuditLog entries are immutable and cannot be deleted.')

    def __str__(self):
        return f"[{self.action}] {self.summary}"


