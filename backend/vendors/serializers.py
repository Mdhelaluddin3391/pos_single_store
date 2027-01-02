from decimal import Decimal
from rest_framework import serializers
from django.db.models import Sum, Q
from .models import (
    Vendor, VendorSettlement, DistributorInvoice,
    CategoryCommissionSlab, PartnerCategoryAgreement, PartnerApplication,
    PartnerProductProposal
)

class VendorSerializer(serializers.ModelSerializer):
    total_products_count = serializers.SerializerMethodField()
    total_stock_units = serializers.SerializerMethodField()
    total_sales_amount = serializers.SerializerMethodField()
    total_commission_earned = serializers.SerializerMethodField()
    unsettled_payable_amount = serializers.SerializerMethodField()
    unsettled_items_count = serializers.SerializerMethodField()
    settled_paid_amount = serializers.SerializerMethodField()

    total_credit_invoiced = serializers.SerializerMethodField()
    total_credit_pending = serializers.SerializerMethodField()
    overdue_invoices_count = serializers.SerializerMethodField()
    overdue_invoices_amount = serializers.SerializerMethodField()
    open_po_count = serializers.SerializerMethodField()
    supplied_brand_names = serializers.SerializerMethodField()
    has_partner_login = serializers.SerializerMethodField()

    class Meta:
        model = Vendor
        fields = [
            'id', 'name', 'phone', 'email', 'contact_person',
            'vendor_type', 'credit_period_days',
            'supplied_brands', 'supplied_brand_names',
            'default_commission_percentage', 'is_active',
            'pan_number', 'aadhaar_number', 'gstin', 'address', 'city',
            'bank_name', 'bank_account_number', 'bank_ifsc', 'bank_account_holder', 'upi_id',
            'has_partner_login',
            'total_products_count', 'total_stock_units', 'total_sales_amount',
            'total_commission_earned', 'unsettled_payable_amount', 'unsettled_items_count', 'settled_paid_amount',
            'total_credit_invoiced', 'total_credit_pending',
            'overdue_invoices_count', 'overdue_invoices_amount', 'open_po_count',
            'created_at', 'updated_at'
        ]

    def _store_id(self):
        return self.context.get('store_id') or None

    def _scoped_invoices(self, obj):
        qs = obj.distributor_invoices.all()
        sid = self._store_id()
        if sid:
            qs = qs.filter(store_id=sid)
        return qs

    def _scoped_delivered_items(self, obj):
        from orders.models import OrderItem
        qs = OrderItem.objects.filter(vendor=obj, order__status='DELIVERED', is_cancelled=False)
        sid = self._store_id()
        if sid:
            qs = qs.filter(order__store_id=sid)
        return qs

    def get_supplied_brand_names(self, obj):
        return [{'id': b.id, 'name': b.name} for b in obj.supplied_brands.all()]

    def get_has_partner_login(self, obj):
        return bool(obj.user_id)

    def get_open_po_count(self, obj):
        from inventory.models import PurchaseOrder
        qs = PurchaseOrder.objects.filter(vendor=obj, status__in=['DRAFT', 'CONFIRMED', 'DISPATCHED_WHATSAPP', 'PARTIALLY_RECEIVED'])
        sid = self._store_id()
        if sid:
            qs = qs.filter(store_id=sid)
        return qs.count()

    def get_total_credit_invoiced(self, obj):
        total = self._scoped_invoices(obj).aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00')
        return float(total)

    def get_total_credit_pending(self, obj):
        agg = self._scoped_invoices(obj).aggregate(t=Sum('total_amount'), p=Sum('paid_amount'))
        invoiced = agg['t'] or Decimal('0.00')
        paid = agg['p'] or Decimal('0.00')
        return float(max(Decimal('0.00'), invoiced - paid))

    def get_overdue_invoices_count(self, obj):
        from django.utils import timezone
        today = timezone.localtime(timezone.now()).date()
        return self._scoped_invoices(obj).exclude(status='PAID').filter(Q(status='OVERDUE') | Q(due_date__lt=today)).count()

    def get_overdue_invoices_amount(self, obj):
        from django.utils import timezone
        today = timezone.localtime(timezone.now()).date()
        qs = self._scoped_invoices(obj).exclude(status='PAID').filter(Q(status='OVERDUE') | Q(due_date__lt=today))
        agg = qs.aggregate(t=Sum('total_amount'), p=Sum('paid_amount'))
        return float(max(Decimal('0.00'), (agg['t'] or Decimal('0.00')) - (agg['p'] or Decimal('0.00'))))

    def _vendor_inventory_q(self, obj):
        if getattr(obj, 'vendor_type', '') == 'WHOLESALER_STOCKIST':
            return Q(vendor=obj) | Q(vendor__isnull=True)
        return Q(vendor=obj)

    def get_total_products_count(self, obj):
        from inventory.models import Inventory
        qs = Inventory.objects.filter(self._vendor_inventory_q(obj), on_hand__gt=0)
        sid = self._store_id()
        if sid:
            qs = qs.filter(store_id=sid)
        return qs.values('product_id').distinct().count()

    def get_total_stock_units(self, obj):
        from inventory.models import Inventory
        qs = Inventory.objects.filter(self._vendor_inventory_q(obj))
        sid = self._store_id()
        if sid:
            qs = qs.filter(store_id=sid)
        total = qs.aggregate(t=Sum('on_hand'))['t'] or Decimal('0.000')
        return float(total)

    def get_total_sales_amount(self, obj):
        items = self._scoped_delivered_items(obj).values_list('price', 'quantity')
        gross = sum(Decimal(str(p)) * Decimal(str(q)) for p, q in items)
        return float(gross)

    def get_total_commission_earned(self, obj):
        if obj.vendor_type != 'CONSIGNMENT_PARTNER':
            return 0.0
        comm_pct = Decimal(str(obj.default_commission_percentage or '0.00'))
        total = Decimal('0.00')
        for p, q, c in self._scoped_delivered_items(obj).values_list('price', 'quantity', 'commission_amount'):
            if c and Decimal(str(c)) > Decimal('0.00'):
                total += Decimal(str(c))
            else:
                total += (Decimal(str(p)) * Decimal(str(q)) * (comm_pct / Decimal('100.00'))).quantize(Decimal('0.01'))
        return float(total)

    def _calc_unsettled(self, obj):
        if obj.vendor_type != 'CONSIGNMENT_PARTNER':
            return 0.0, 0
        comm_pct = Decimal(str(obj.default_commission_percentage or '0.00'))
        qs = self._scoped_delivered_items(obj).filter(is_vendor_settled=False)
        rows = list(qs.values_list('price', 'quantity', 'commission_amount', 'vendor_payout'))
        total = Decimal('0.00')
        for p, q, c, vp in rows:
            if vp and Decimal(str(vp)) > Decimal('0.00'):
                total += Decimal(str(vp))
            else:
                gross = (Decimal(str(p)) * Decimal(str(q))).quantize(Decimal('0.01'))
                comm = Decimal(str(c)) if (c and Decimal(str(c)) > Decimal('0.00')) else (gross * (comm_pct / Decimal('100.00'))).quantize(Decimal('0.01'))
                total += max(Decimal('0.00'), gross - comm)
        return float(total), len(rows)

    def get_unsettled_payable_amount(self, obj):
        return self._calc_unsettled(obj)[0]

    def get_unsettled_items_count(self, obj):
        return self._calc_unsettled(obj)[1]

    def get_settled_paid_amount(self, obj):
        qs = obj.settlements.filter(status='SETTLED')
        sid = self._store_id()
        if sid:
            qs = qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        total = qs.aggregate(t=Sum('paid_amount'))['t'] or Decimal('0.00')
        return float(total)


class VendorSettlementSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    vendor_phone = serializers.CharField(source='vendor.phone', read_only=True)
    settled_by_name = serializers.CharField(source='settled_by.name', read_only=True, default=None)
    items_count = serializers.SerializerMethodField()

    class Meta:
        model = VendorSettlement
        fields = [
            'id', 'settlement_number', 'vendor', 'vendor_name', 'vendor_phone', 'store',
            'period_start', 'period_end', 'total_sales_amount', 'commission_amount',
            'net_payable', 'paid_amount', 'payment_method', 'transaction_reference',
            'status', 'settled_at', 'settled_by', 'settled_by_name', 'notes',
            'items_count', 'created_at'
        ]

    def get_items_count(self, obj):
        return obj.order_items.count()


from warehouse.models import Store


class DistributorInvoiceSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    vendor_phone = serializers.CharField(source='vendor.phone', read_only=True)
    vendor_type = serializers.CharField(source='vendor.vendor_type', read_only=True)
    store = serializers.PrimaryKeyRelatedField(queryset=Store.objects.all(), required=False, allow_null=True)
    store_name = serializers.CharField(source='store.name', read_only=True, default=None)
    paid_by_name = serializers.CharField(source='paid_by.name', read_only=True, default=None)
    remaining_amount = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)
    is_overdue = serializers.BooleanField(read_only=True)
    due_date = serializers.DateField(required=False)


    class Meta:
        model = DistributorInvoice
        fields = [
            'id', 'vendor', 'vendor_name', 'vendor_phone', 'vendor_type',
            'store', 'store_name',
            'invoice_number', 'invoice_date', 'credit_period_days', 'due_date',
            'total_amount', 'paid_amount', 'remaining_amount', 'is_overdue',
            'status', 'payment_method', 'transaction_reference',
            'paid_at', 'paid_by', 'paid_by_name',
            'notes', 'created_at', 'updated_at'
        ]
        read_only_fields = ['paid_amount', 'paid_at', 'paid_by', 'created_at', 'updated_at']

    def to_representation(self, instance):
        ret = super().to_representation(instance)
        if instance.status != 'PAID' and instance.is_overdue:
            ret['status'] = 'OVERDUE'
        return ret


class CategoryCommissionSlabSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True)

    class Meta:
        model = CategoryCommissionSlab
        fields = [
            'id', 'category', 'category_name',
            'default_commission_percentage', 'min_commission_amount',
            'notes', 'is_active', 'updated_at'
        ]


class PartnerCategoryAgreementSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    vendor_phone = serializers.CharField(source='vendor.phone', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True)

    class Meta:
        model = PartnerCategoryAgreement
        fields = [
            'id', 'vendor', 'vendor_name', 'vendor_phone',
            'category', 'category_name',
            'custom_commission_percentage', 'notes',
            'is_active', 'created_at', 'updated_at'
        ]


class PartnerApplicationSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default=None)
    store_code = serializers.CharField(source='store.short_code', read_only=True, default=None)
    selected_category_names = serializers.SerializerMethodField()

    class Meta:
        model = PartnerApplication
        fields = [
            'id', 'application_number', 'business_name', 'owner_name',
            'phone', 'email', 'city', 'address', 'store', 'store_name', 'store_code',
            'selected_categories', 'selected_category_names', 'category_names_text',
            'estimated_monthly_turnover', 'product_description',
            'bank_name', 'bank_account_number', 'bank_ifsc', 'bank_account_holder', 'upi_id',
            'gstin', 'fssai_license', 'status', 'admin_notes', 'converted_vendor',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['application_number', 'status', 'admin_notes', 'converted_vendor', 'created_at', 'updated_at']

    def get_selected_category_names(self, obj):
        return list(obj.selected_categories.values_list('name', flat=True))


class PartnerProductProposalSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    vendor_phone = serializers.CharField(source='vendor.phone', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True, default=None)
    created_product_name = serializers.CharField(source='created_product.name', read_only=True, default=None)
    reviewed_by_name = serializers.SerializerMethodField()

    def get_reviewed_by_name(self, obj):
        if not obj.reviewed_by:
            return None
        return getattr(obj.reviewed_by, 'name', '') or obj.reviewed_by.phone

    class Meta:
        model = PartnerProductProposal
        fields = [
            'id', 'vendor', 'vendor_name', 'vendor_phone',
            'barcode', 'product_name', 'brand_name',
            'category', 'category_name', 'category_name_raw',
            'mrp', 'net_weight', 'image_url', 'description',
            'proposed_inward_quantity', 'fmcg_master_matched',
            'status', 'created_product', 'created_product_name',
            'admin_notes', 'reviewed_by', 'reviewed_by_name', 'reviewed_at',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['status', 'created_product', 'reviewed_by', 'reviewed_at', 'created_at', 'updated_at']


