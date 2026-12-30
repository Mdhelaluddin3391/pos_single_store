from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from django.db.models import Sum, F, Q
from users.models import User
from orders.models import Order, OrderItem, Coupon, PosDiscountTier, CustomerReturnExchange
from orders.discount_utils import apply_order_discount_metrics
from catalog.models import (
    Product,
    StoreProduct,
    Category,
    Collection,
    Brand,
    Banner,
    GS1MasterProduct,
    FMCGProductSection,
    FMCGSourceRecord,
    SKUAuditLog,
)
from warehouse.models import Store, DeliveryZone
from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement
from delivery.models import RiderProfile, Delivery
from core.models import (
    InboundTransportExpense,
    ExpenseCategory,
    StoreExpense,
    RecurringExpenseProfile,
    MonthlyAccountReconciliation,
    CashBankTransfer,
    StaffPayrollEntry,
)


class AdminTransportExpenseSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True)
    created_by_name = serializers.SerializerMethodField()
    payment_mode_display = serializers.CharField(source='get_payment_mode_display', read_only=True)
    receipt_image_url = serializers.SerializerMethodField()

    class Meta:
        model = InboundTransportExpense
        fields = [
            'id',
            'store',
            'store_name',
            'trip_date',
            'amount',
            'vehicle_type',
            'vehicle_number',
            'driver_name',
            'driver_phone',
            'payment_mode',
            'payment_mode_display',
            'notes',
            'receipt_number',
            'receipt_image',
            'receipt_image_url',
            'created_at',
            'updated_at',
            'created_by',
            'created_by_name',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'created_by']

    def get_created_by_name(self, obj):
        if obj.created_by:
            return obj.created_by.name or obj.created_by.phone or f"User #{obj.created_by.id}"
        return "System Admin"

    def get_receipt_image_url(self, obj):
        if obj.receipt_image:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.receipt_image.url)
            return obj.receipt_image.url
        return None

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("Freight / transport expense amount must be greater than 0.")
        return value


class ExpenseCategorySerializer(serializers.ModelSerializer):
    expenses_count = serializers.IntegerField(read_only=True, default=0)
    recurring_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = ExpenseCategory
        fields = [
            'id',
            'code',
            'name',
            'description',
            'icon_name',
            'color_code',
            'is_system_default',
            'is_active',
            'expenses_count',
            'recurring_count',
            'created_at',
        ]
        read_only_fields = ['id', 'expenses_count', 'recurring_count', 'created_at']

    def validate_code(self, value):
        return value.upper().strip().replace(' ', '_')


class StoreExpenseSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='HQ Global')
    category_code = serializers.CharField(source='category.code', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True)
    category_icon = serializers.CharField(source='category.icon_name', read_only=True)
    category_color = serializers.CharField(source='category.color_code', read_only=True)
    payment_status_display = serializers.CharField(source='get_payment_status_display', read_only=True)
    payment_mode_display = serializers.CharField(source='get_payment_mode_display', read_only=True)
    channel_display = serializers.CharField(source='get_channel_display', read_only=True)
    receipt_document_url = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = StoreExpense
        fields = [
            'id',
            'store',
            'store_name',
            'channel',
            'channel_display',
            'online_split_pct',
            'category',
            'category_code',
            'category_name',
            'category_icon',
            'category_color',
            'title',
            'amount',
            'billing_period',
            'expense_date',
            'due_date',
            'paid_date',
            'payment_status',
            'payment_status_display',
            'payment_mode',
            'payment_mode_display',
            'paid_amount',
            'payee_name',
            'vehicle_number',
            'bill_number',
            'receipt_document',
            'receipt_document_url',
            'notes',
            'extra_data',
            'created_at',
            'updated_at',
            'created_by',
            'created_by_name',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'created_by']

    def get_created_by_name(self, obj):
        if obj.created_by:
            return obj.created_by.name or obj.created_by.phone or f"User #{obj.created_by.id}"
        return "System Admin"

    def get_receipt_document_url(self, obj):
        if obj.receipt_document:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.receipt_document.url)
            return obj.receipt_document.url
        return None

    def validate(self, attrs):
        amount = attrs.get('amount')
        if amount is not None and amount <= 0:
            raise serializers.ValidationError({"amount": "Expense amount must be greater than 0."})

        online_split_pct = attrs.get('online_split_pct')
        if online_split_pct is not None and (online_split_pct < 0 or online_split_pct > 100):
            raise serializers.ValidationError({"online_split_pct": "Online share percentage must be between 0 and 100."})
        
        # Auto-compute billing_period from expense_date if omitted
        expense_date = attrs.get('expense_date')
        if expense_date and not attrs.get('billing_period'):
            attrs['billing_period'] = expense_date.strftime('%Y-%m')

        extra_data = attrs.get('extra_data')
        if isinstance(extra_data, str):
            import json
            try:
                attrs['extra_data'] = json.loads(extra_data)
            except Exception:
                attrs['extra_data'] = {}
        elif extra_data is None:
            attrs['extra_data'] = {}
            
        return attrs


class RecurringExpenseProfileSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='HQ Global')
    category_code = serializers.CharField(source='category.code', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True)
    category_icon = serializers.CharField(source='category.icon_name', read_only=True)

    class Meta:
        model = RecurringExpenseProfile
        fields = [
            'id',
            'store',
            'store_name',
            'channel',
            'online_split_pct',
            'category',
            'category_code',
            'category_name',
            'category_icon',
            'title',
            'default_amount',
            'frequency',
            'due_day_of_month',
            'payee_name',
            'payment_mode',
            'vehicle_number',
            'is_active',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class MonthlyAccountReconciliationSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='Central HQ Combined')
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    channel_display = serializers.CharField(source='get_channel_display', read_only=True)
    audited_by_name = serializers.SerializerMethodField()

    class Meta:
        model = MonthlyAccountReconciliation
        fields = '__all__'
        read_only_fields = [
            'id', 'status', 'audited_by', 'audited_at', 'created_at', 'updated_at',
            'expected_closing_cash', 'expected_closing_bank', 'expected_total_closing',
            'cash_variance', 'bank_variance', 'total_variance',
        ]

    def get_audited_by_name(self, obj):
        if obj.audited_by:
            return obj.audited_by.name or obj.audited_by.phone or f"Auditor #{obj.audited_by.id}"
        return None


class CashBankTransferSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='HQ Global')
    transfer_type_display = serializers.CharField(source='get_transfer_type_display', read_only=True)
    account_mode_display = serializers.CharField(source='get_account_mode_display', read_only=True)
    channel_display = serializers.CharField(source='get_channel_display', read_only=True)
    purpose_category_display = serializers.CharField(source='get_purpose_category_display', read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = CashBankTransfer
        fields = [
            'id', 'store', 'store_name', 'channel', 'channel_display',
            'transfer_type', 'transfer_type_display',
            'purpose_category', 'purpose_category_display',
            'payee_name', 'voucher_number',
            'account_mode', 'account_mode_display', 'amount', 'transfer_date',
            'reference_number', 'notes', 'created_by', 'created_by_name',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'created_by', 'created_at', 'updated_at']

    def get_created_by_name(self, obj):
        if obj.created_by:
            return obj.created_by.name or obj.created_by.phone or f"User #{obj.created_by.id}"
        return "System"

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("Transfer amount must be greater than 0.")
        return value

    def validate(self, attrs):
        ttype = attrs.get('transfer_type') or getattr(self.instance, 'transfer_type', None)
        default_purpose_by_type = {
            'CASH_TO_BANK': 'BANK_DEPOSIT',
            'BANK_TO_CASH': 'BANK_CHANGE_WITHDRAWAL',
            'SAFE_DROP': 'SAFE_DROP_LOCKER',
            'OWNER_DRAWING': 'OWNER_PERSONAL_DRAWING',
            'CAPITAL_ADDED': 'CAPITAL_INJECTION',
        }
        purpose = attrs.get('purpose_category') or getattr(self.instance, 'purpose_category', None) or default_purpose_by_type.get(ttype, 'OTHER')
        attrs.setdefault('purpose_category', purpose)
        notes = (attrs.get('notes') if 'notes' in attrs else getattr(self.instance, 'notes', '')) or ''
        payee = (attrs.get('payee_name') if 'payee_name' in attrs else getattr(self.instance, 'payee_name', '')) or ''
        if ttype == 'OWNER_DRAWING' and purpose == 'OTHER' and not notes.strip():
            raise serializers.ValidationError({'notes': 'Please mention the reason/details when purpose is Other.'})
        if purpose in ('STAFF_ADVANCE', 'SUPPLIER_ADVANCE') and not payee.strip() and not notes.strip():
            raise serializers.ValidationError({'payee_name': 'Please specify the recipient / payee name for advances.'})
        return attrs


class StaffPayrollEntrySerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='HQ Global')
    channel_display = serializers.CharField(source='get_channel_display', read_only=True)
    staff_name = serializers.SerializerMethodField()
    staff_phone = serializers.CharField(source='staff.phone', read_only=True)
    staff_role = serializers.CharField(source='staff.role', read_only=True)
    entry_type_display = serializers.CharField(source='get_entry_type_display', read_only=True)
    payment_mode_display = serializers.CharField(source='get_payment_mode_display', read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = StaffPayrollEntry
        fields = [
            'id', 'store', 'store_name', 'channel', 'channel_display', 'online_split_pct',
            'staff', 'staff_name', 'staff_phone', 'staff_role',
            'entry_type', 'entry_type_display', 'billing_period', 'entry_date',
            'gross_salary', 'advance_deducted', 'paid_amount',
            'payment_mode', 'payment_mode_display', 'notes', 'linked_expense',
            'is_settled_into_salary', 'created_by', 'created_by_name', 'created_at',
        ]
        read_only_fields = ['id', 'linked_expense', 'created_by', 'created_at']

    def get_staff_name(self, obj):
        if obj.staff:
            return obj.staff.name or obj.staff.phone or f"Staff #{obj.staff.id}"
        return "Staff"

    def get_created_by_name(self, obj):
        if obj.created_by:
            return obj.created_by.name or obj.created_by.phone or f"User #{obj.created_by.id}"
        return "System"
