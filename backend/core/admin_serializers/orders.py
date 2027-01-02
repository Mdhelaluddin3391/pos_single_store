from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from django.db.models import Sum, F, Q
from users.models import User
from orders.models import (
    Order,
    OrderItem,
    Coupon,
    PosDiscountTier,
    PosLoyaltyMilestone,
    PosLoyaltyRedemption,
    PromotionalGiftCampaign,
    CustomerReturnExchange,
)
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


class AdminOrderItemSerializer(serializers.ModelSerializer):
    product_barcode = serializers.SerializerMethodField(read_only=True)
    product_sku = serializers.SerializerMethodField(read_only=True)
    product_image = serializers.SerializerMethodField(read_only=True)
    bin_location = serializers.SerializerMethodField(read_only=True)
    product_weight = serializers.ReadOnlyField(source='product.weight')
    policy_type = serializers.SerializerMethodField(read_only=True)
    return_window_days = serializers.SerializerMethodField(read_only=True)
    hsn_code = serializers.SerializerMethodField(read_only=True)
    gst_rate = serializers.SerializerMethodField(read_only=True)
    mrp = serializers.SerializerMethodField(read_only=True)
    unit = serializers.SerializerMethodField(read_only=True)
    subtotal = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = OrderItem
        fields = [
            'id', 'product_id', 'pos_item_id', 'product_name', 'product_barcode', 'product_sku', 'product_image',
            'product_weight', 'bin_location', 'price', 'cost_price', 'quantity',
            'picked_quantity', 'is_exchangeable', 'is_cancelled', 'is_free_gift',
            'policy_type', 'return_window_days', 'hsn_code', 'gst_rate', 'mrp', 'unit', 'subtotal',
        ]

    def get_hsn_code(self, obj):
        if obj.product:
            return getattr(obj.product, 'hsn_code', None) or ''
        if obj.pos_item:
            return getattr(obj.pos_item, 'hsn_code', None) or ''
        return ''

    def get_gst_rate(self, obj):
        if obj.product and getattr(obj.product, 'gst_rate', None) is not None:
            return float(obj.product.gst_rate)
        if obj.pos_item and getattr(obj.pos_item, 'gst_rate', None) is not None:
            return float(obj.pos_item.gst_rate)
        return 0.0

    def get_mrp(self, obj):
        if obj.product and getattr(obj.product, 'mrp', None) is not None:
            return float(obj.product.mrp)
        if obj.pos_item and getattr(obj.pos_item, 'mrp', None) is not None:
            return float(obj.pos_item.mrp)
        return float(obj.price or 0)

    def get_unit(self, obj):
        if obj.product:
            return getattr(obj.product, 'unit', None) or 'pcs'
        if obj.pos_item:
            return getattr(obj.pos_item, 'unit', None) or 'pcs'
        return 'pcs'

    def get_subtotal(self, obj):
        from decimal import Decimal
        qty = Decimal(str(obj.quantity or 0))
        price = Decimal(str(obj.price or 0))
        return float((qty * price).quantize(Decimal('0.01')))

    def get_product_barcode(self, obj):
        if obj.product:
            return obj.product.barcode
        return obj.pos_item.barcode if obj.pos_item else None

    def get_product_sku(self, obj):
        if obj.product:
            return obj.product.sku or obj.product.barcode
        return obj.pos_item.barcode if obj.pos_item else None

    def get_policy_type(self, obj):
        if obj.product:
            return obj.product.policy_type or 'NON_RETURNABLE'
        if obj.pos_item_id:
            return 'RETURN_OR_REPLACE'
        return 'NON_RETURNABLE'

    def get_return_window_days(self, obj):
        if obj.product and obj.product.return_window_days is not None:
            return obj.product.return_window_days
        return 7 if obj.pos_item_id else 0

    def get_product_image(self, obj):
        if not obj.product:
            return None
        img = getattr(obj.product, 'effective_image', None) or obj.product.image_primary
        if img:
            request = self.context.get('request')
            try:
                return request.build_absolute_uri(img.url) if request else img.url
            except Exception:
                return img.url
        return None

    def get_bin_location(self, obj):
        if not obj.product_id or not obj.order or not obj.order.store_id:
            return 'UNASSIGNED'
        target_prod_id = obj.product.parent_product_id if (obj.product and obj.product.parent_product_id) else obj.product_id
        store_id = obj.order.store_id
        
        bin_cache = self.context.get('_bin_cache')
        if bin_cache is not None:
            return bin_cache.get((store_id, target_prod_id), 'UNASSIGNED')

        from inventory.models import Inventory
        inv = Inventory.objects.filter(
            product_id=target_prod_id, 
            store_id=store_id, 
            bin__isnull=False
        ).order_by('-on_hand').select_related('bin__shelf__rack__zone__store').first()
        return inv.bin.barcode if inv and inv.bin else 'UNASSIGNED'


class AdminOrderSerializer(serializers.ModelSerializer):
    user_code = serializers.CharField(source='user.user_code', read_only=True, default=None)
    cashier_code = serializers.CharField(source='cashier.user_code', read_only=True, default=None)
    user_phone = serializers.CharField(source='user.phone', read_only=True)
    user_name = serializers.CharField(source='user.name', read_only=True)
    store_name = serializers.CharField(source='store.name', read_only=True, default=None)
    store_gstin = serializers.CharField(source='store.gstin', read_only=True, default=None)
    store_address = serializers.CharField(source='store.address', read_only=True, default=None)
    store_support_email = serializers.CharField(source='store.support_email', read_only=True, default=None)
    store_website = serializers.CharField(source='store.website_url', read_only=True, default=None)
    pos_display_name = serializers.CharField(source='store.pos_display_name', read_only=True, default=None)
    pos_discount_tier_name = serializers.CharField(source='pos_discount_tier.name', read_only=True, default=None)
    loyalty_milestone_name = serializers.CharField(source='loyalty_milestone.name', read_only=True, default=None)
    store_return_policy = serializers.CharField(source='store.return_policy_text', read_only=True, default=None)
    store_support_phone = serializers.CharField(source='store.support_phone', read_only=True, default=None)
    store_trade_name = serializers.SerializerMethodField()
    cashier_name = serializers.SerializerMethodField()
    payments = serializers.SerializerMethodField()
    items = AdminOrderItemSerializer(many=True, read_only=True)
    picker_name = serializers.SerializerMethodField()
    rider_name = serializers.SerializerMethodField()
    customer_details = serializers.SerializerMethodField()
    pay_later_details = serializers.SerializerMethodField()
    gst_breakdown = serializers.SerializerMethodField()
    customer_returns = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = '__all__'
        read_only_fields = (
            'order_id', 'invoice_number', 'total_amount', 'discount_amount', 'coupon_discount',
            'pos_discount_amount', 'loyalty_discount_amount', 'delivery_fee', 'handling_fee',
            'tax_amount', 'wallet_amount_used', 'refund_amount', 'refund_status',
            'payment_method', 'payment_status', 'order_type', 'store', 'cashier', 'user',
            'created_at', 'updated_at',
        )

    def get_store_trade_name(self, obj):
        st = getattr(obj, 'store', None)
        if not st:
            return None
        return getattr(st, 'pos_display_name', None) or getattr(st, 'name', None)

    def get_gst_breakdown(self, obj):
        view = self.context.get('view')
        if view and getattr(view, 'action', None) == 'list':
            return None
        try:
            from orders.gst_utils import compute_order_gst_breakdown
            return compute_order_gst_breakdown(obj, subtract_returns=False)
        except Exception:
            return None

    def get_customer_returns(self, obj):
        view = self.context.get('view')
        if view and getattr(view, 'action', None) == 'list':
            return []
        try:
            qs = CustomerReturnExchange.objects.filter(order=obj).select_related(
                'order_item', 'processed_by'
            ).order_by('-created_at')
            return [
                {
                    'id': r.id,
                    'order_item_id': r.order_item_id,
                    'product_name': r.order_item.product_name if r.order_item else '',
                    'quantity': float(r.quantity or 0),
                    'action': r.action,
                    'condition': r.condition,
                    'refund_amount': float(r.refund_amount or 0),
                    'reason': getattr(r, 'reason', '') or '',
                    'processed_by_name': r.processed_by.name if r.processed_by else None,
                    'created_at': r.created_at.isoformat() if r.created_at else None,
                }
                for r in qs
            ]
        except Exception:
            return []

    def get_cashier_name(self, obj):
        if obj.cashier:
            return obj.cashier.name or obj.cashier.get_full_name() or getattr(obj.cashier, 'phone', None) or getattr(obj.cashier, 'username', '')
        return None

    def get_payments(self, obj):
        from orders.serializers import OrderPaymentSerializer
        return OrderPaymentSerializer(obj.payments.all(), many=True).data

    def get_picker_name(self, obj):
        if hasattr(obj, 'pick_task') and obj.pick_task and obj.pick_task.assigned_to:
            u = obj.pick_task.assigned_to
            return u.name or u.phone
        return None

    def get_rider_name(self, obj):
        # Use prefetched packages if available to avoid N+1 query
        pkgs = obj.packages.all() if hasattr(obj, 'packages') else []
        package = pkgs[0] if pkgs else None
        if package and hasattr(package, 'delivery') and package.delivery and package.delivery.rider:
            return package.delivery.rider.user.name or package.delivery.rider.user.phone
        return None

    def get_customer_details(self, obj):
        user = obj.user
        if not user:
            return None
        
        # In high-volume list/kanban views, return light customer details to avoid 3 heavy aggregate queries per order
        view = self.context.get('view')
        if view and getattr(view, 'action', None) == 'list':
            return {
                'name': user.name or user.phone,
                'phone': user.phone,
                'total_orders': 0,
                'cancelled_orders': 0,
                'total_spent': 0
            }
        
        total_orders = user.orders.count()
        cancelled_orders = user.orders.filter(status='CANCELLED').count()
        total_spent = user.orders.filter(status='DELIVERED').aggregate(total=Sum('total_amount'))['total'] or 0

        return {
            'name': user.name or user.phone,
            'phone': user.phone,
            'total_orders': total_orders,
            'cancelled_orders': cancelled_orders,
            'total_spent': total_spent
        }

    def get_pay_later_details(self, obj):
        view = self.context.get('view')
        if view and getattr(view, 'action', None) == 'list':
            # Avoid 3x N+1 PayLaterLedger aggregate queries per order on high-volume lists
            prefetched = getattr(obj, '_prefetched_objects_cache', {})
            debits = prefetched.get('paylaterledger_set')
            if debits is not None:
                ledger = debits[0] if debits else None
                if not ledger or not ledger.customer:
                    return None
                return {
                    'current_bill': float(ledger.amount or 0.0),
                    'current_live_due': float(ledger.customer.total_due or 0.0),
                    'customer_name': ledger.customer.name,
                    'customer_phone': ledger.customer.phone,
                }
            return None
        try:
            from orders.passbook import get_order_pay_later_details
            return get_order_pay_later_details(obj)
        except Exception:
            return None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        import re
        c_name = str(data.get('customer_name') or '').strip()
        c_phone = str(data.get('customer_phone') or '').strip()
        if c_name and c_phone:
            clean_name = re.sub(r'[\s\-\(\)\+]', '', c_name)
            if clean_name.isdigit() and len(clean_name) >= 7 and bool(re.search(r'[a-zA-Z\u0900-\u097F]', c_phone)):
                data['customer_name'] = c_phone
                data['customer_phone'] = c_name
        return apply_order_discount_metrics(data, instance)


class AdminCouponSerializer(serializers.ModelSerializer):
    class Meta:
        model = Coupon
        fields = '__all__'
        read_only_fields = ('tenant', 'times_used', 'created_at')

    def validate(self, attrs):
        disc_type = attrs.get('discount_type', getattr(self.instance, 'discount_type', 'FLAT'))
        disc_val = attrs.get('discount_value', getattr(self.instance, 'discount_value', 0))
        min_order = attrs.get('min_order_amount', getattr(self.instance, 'min_order_amount', 0))
        max_disc = attrs.get('max_discount_amount', getattr(self.instance, 'max_discount_amount', None))
        v_from = attrs.get('valid_from', getattr(self.instance, 'valid_from', None))
        v_to = attrs.get('valid_to', getattr(self.instance, 'valid_to', None))

        if disc_val is None or disc_val <= 0:
            raise serializers.ValidationError({'discount_value': 'Discount value must be greater than 0.'})
        if str(disc_type).upper() == 'PERCENTAGE' and disc_val > 100:
            raise serializers.ValidationError({'discount_value': 'Percentage discount cannot exceed 100%.'})
        if min_order is not None and min_order < 0:
            raise serializers.ValidationError({'min_order_amount': 'Minimum order amount cannot be negative.'})
        if max_disc is not None and max_disc <= 0:
            raise serializers.ValidationError({'max_discount_amount': 'Maximum discount cap must be positive or left blank.'})
        if v_from and v_to and v_to < v_from:
            raise serializers.ValidationError({'valid_to': 'Expiry date/time cannot be earlier than start date/time.'})
        if 'code' in attrs and attrs['code']:
            attrs['code'] = str(attrs['code']).strip().upper()
        return attrs


class AdminPosDiscountTierSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='All Stores')
    orders_count = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = PosDiscountTier
        fields = [
            'id', 'name', 'min_order_amount', 'discount_type', 'discount_value',
            'max_discount_amount', 'min_profit_required', 'max_profit_share_pct',
            'store', 'store_name', 'is_active', 'orders_count', 'created_at', 'updated_at'
        ]

    def get_orders_count(self, obj):
        if hasattr(obj, 'orders_count') and obj.orders_count is not None:
            return obj.orders_count
        return obj.orders.count()

    def validate(self, attrs):
        min_order = attrs.get('min_order_amount', getattr(self.instance, 'min_order_amount', 0))
        discount_val = attrs.get('discount_value', getattr(self.instance, 'discount_value', 0))
        discount_type = attrs.get('discount_type', getattr(self.instance, 'discount_type', 'FLAT'))
        min_profit = attrs.get('min_profit_required', getattr(self.instance, 'min_profit_required', 0))
        profit_share = attrs.get('max_profit_share_pct', getattr(self.instance, 'max_profit_share_pct', 0))

        if min_order <= 0:
            raise serializers.ValidationError({'min_order_amount': 'Minimum order amount must be greater than 0.'})
        if discount_val <= 0:
            raise serializers.ValidationError({'discount_value': 'Discount value must be greater than 0.'})
        if discount_type == 'PERCENTAGE':
            if discount_val > 100:
                raise serializers.ValidationError({'discount_value': 'Percentage discount cannot exceed 100%.'})
        elif discount_type == 'FLAT':
            if discount_val >= min_order:
                raise serializers.ValidationError({'discount_value': 'Flat discount must be less than minimum bill amount.'})
        if profit_share < 0 or profit_share > 100:
            raise serializers.ValidationError({'max_profit_share_pct': 'Max profit share percentage must be between 0 and 100.'})
        if min_profit < 0:
            raise serializers.ValidationError({'min_profit_required': 'Minimum profit required cannot be negative.'})
        return attrs


class AdminCustomerReturnExchangeSerializer(serializers.ModelSerializer):
    order_id = serializers.CharField(source='order.order_id', read_only=True)
    product_name = serializers.SerializerMethodField()
    processed_by_name = serializers.CharField(source='processed_by.name', read_only=True)
    store_name = serializers.CharField(source='order.store.name', read_only=True)

    def get_product_name(self, obj):
        oi = getattr(obj, 'order_item', None)
        if not oi:
            return None
        return oi.product_name or (oi.product.name if oi.product else (oi.pos_item.name if oi.pos_item else None))

    class Meta:
        model = CustomerReturnExchange
        fields = '__all__'


class AdminPosLoyaltyMilestoneSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='All Stores')
    redemptions_count = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = PosLoyaltyMilestone
        fields = [
            'id', 'name', 'spend_threshold', 'min_cart_amount',
            'min_profit_margin_pct', 'min_profit_amount',
            'profit_pool_share_pct', 'max_discount_cap', 'store',
            'store_name', 'is_active', 'redemptions_count',
            'created_at', 'updated_at'
        ]

    def get_redemptions_count(self, obj):
        if hasattr(obj, 'redemptions_count') and obj.redemptions_count is not None:
            return obj.redemptions_count
        return obj.redemptions.filter(status='APPLIED').count()

    def validate(self, attrs):
        threshold = attrs.get('spend_threshold', getattr(self.instance, 'spend_threshold', 0))
        min_cart = attrs.get('min_cart_amount', getattr(self.instance, 'min_cart_amount', 0))
        min_margin = attrs.get('min_profit_margin_pct', getattr(self.instance, 'min_profit_margin_pct', None))
        min_profit_amt = attrs.get('min_profit_amount', getattr(self.instance, 'min_profit_amount', 0))
        share = attrs.get('profit_pool_share_pct', getattr(self.instance, 'profit_pool_share_pct', 0))
        cap = attrs.get('max_discount_cap', getattr(self.instance, 'max_discount_cap', None))

        if threshold <= 0:
            raise serializers.ValidationError({'spend_threshold': 'Spend threshold must be greater than 0.'})
        if min_cart is not None and min_cart < 0:
            raise serializers.ValidationError({'min_cart_amount': 'Minimum bill amount cannot be negative.'})
        if min_margin is not None and (min_margin < 0 or min_margin > 95):
            raise serializers.ValidationError({'min_profit_margin_pct': 'Minimum profit margin % must be between 0 and 95.'})
        if min_profit_amt is not None and min_profit_amt < 0:
            raise serializers.ValidationError({'min_profit_amount': 'Minimum profit amount cannot be negative.'})
        if share <= 0 or share > 100:
            raise serializers.ValidationError({'profit_pool_share_pct': 'Profit pool share % must be between 0.01 and 100.'})
        if cap is not None and cap <= 0:
            raise serializers.ValidationError({'max_discount_cap': 'Max discount cap must be positive or left blank.'})
        return attrs


class AdminPosLoyaltyRedemptionSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.name', read_only=True)
    customer_phone = serializers.CharField(source='customer.phone', read_only=True)
    order_number = serializers.CharField(source='order.order_id', read_only=True)
    invoice_number = serializers.CharField(source='order.invoice_number', read_only=True)
    milestone_name = serializers.CharField(source='milestone.name', read_only=True, default=None)

    class Meta:
        model = PosLoyaltyRedemption
        fields = '__all__'


class AdminPromotionalGiftCampaignSerializer(serializers.ModelSerializer):
    store_name = serializers.CharField(source='store.name', read_only=True, default='All Stores')
    gift_product_name = serializers.CharField(source='gift_product.name', read_only=True)
    gift_product_barcode = serializers.CharField(source='gift_product.barcode', read_only=True)
    gift_product_mrp = serializers.DecimalField(source='gift_product.mrp', max_digits=10, decimal_places=2, read_only=True)
    gift_product_sku_status = serializers.CharField(source='gift_product.sku_status', read_only=True)
    total_gift_cost = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = PromotionalGiftCampaign
        fields = [
            'id', 'name', 'description', 'store', 'store_name', 'channel',
            'gift_product', 'gift_product_name', 'gift_product_barcode',
            'gift_product_mrp', 'gift_product_sku_status', 'gift_quantity',
            'min_order_amount', 'target_profit_margin_pct', 'min_profit_amount',
            'max_redemptions_total', 'times_redeemed', 'auto_apply', 'priority',
            'valid_from', 'valid_to', 'is_active', 'total_gift_cost',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['times_redeemed', 'created_at', 'updated_at']

    def get_total_gift_cost(self, obj):
        if hasattr(obj, '_total_gift_cost') and obj._total_gift_cost is not None:
            return float(obj._total_gift_cost)
        from django.db.models import Sum
        total = obj.orders.exclude(status='CANCELLED').aggregate(s=Sum('gift_cost_total'))['s']
        return float(total or 0.0)

    def validate(self, attrs):
        gift_qty = attrs.get('gift_quantity', getattr(self.instance, 'gift_quantity', 1))
        min_order = attrs.get('min_order_amount', getattr(self.instance, 'min_order_amount', 0))
        target_pct = attrs.get('target_profit_margin_pct', getattr(self.instance, 'target_profit_margin_pct', 0))
        min_profit_amt = attrs.get('min_profit_amount', getattr(self.instance, 'min_profit_amount', 0))
        max_cap = attrs.get('max_redemptions_total', getattr(self.instance, 'max_redemptions_total', None))

        if gift_qty is None or gift_qty <= 0:
            raise serializers.ValidationError({'gift_quantity': 'Gift quantity must be at least 1.'})
        if min_order is not None and min_order < 0:
            raise serializers.ValidationError({'min_order_amount': 'Minimum order amount cannot be negative.'})
        if target_pct is None or target_pct < 0 or target_pct > 95:
            raise serializers.ValidationError({'target_profit_margin_pct': 'Target profit margin % must be between 0 and 95.'})
        if min_profit_amt is not None and min_profit_amt < 0:
            raise serializers.ValidationError({'min_profit_amount': 'Minimum profit amount cannot be negative.'})
        if max_cap is not None and max_cap <= 0:
            raise serializers.ValidationError({'max_redemptions_total': 'Max redemptions cap must be positive or left blank.'})
        v_from = attrs.get('valid_from', getattr(self.instance, 'valid_from', None))
        v_to = attrs.get('valid_to', getattr(self.instance, 'valid_to', None))
        if v_from and v_to and v_to < v_from:
            raise serializers.ValidationError({'valid_to': 'End date/time cannot be earlier than start date/time.'})
        return attrs
