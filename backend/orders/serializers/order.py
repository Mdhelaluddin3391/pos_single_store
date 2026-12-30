from rest_framework import serializers
from ..models import Order, OrderItem, OrderPayment, Coupon

from ..discount_utils import apply_order_discount_metrics


class CouponSerializer(serializers.ModelSerializer):
    is_valid = serializers.SerializerMethodField()
    class Meta:
        model = Coupon
        fields = ['id', 'code', 'discount_type', 'discount_value', 'min_order_amount', 'max_discount_amount', 'is_active', 'valid_from', 'valid_to', 'is_valid']
        
    def get_is_valid(self, obj):
        return obj.is_valid()


class OrderItemSerializer(serializers.ModelSerializer):
    product_barcode = serializers.SerializerMethodField()
    product_sku = serializers.SerializerMethodField()
    parent_barcode = serializers.SerializerMethodField()
    parent_sku = serializers.SerializerMethodField()
    product_name = serializers.SerializerMethodField()
    product_weight = serializers.CharField(source='product.weight', read_only=True)
    variant_label = serializers.CharField(source='product.variant_label', read_only=True, default=None)
    variant_group = serializers.CharField(source='product.variant_group', read_only=True, default=None)
    temperature_zone = serializers.CharField(source='product.temperature_zone', read_only=True, default='AMBIENT')
    policy_type = serializers.SerializerMethodField()
    return_window_days = serializers.SerializerMethodField()
    hsn_code = serializers.SerializerMethodField()
    gst_rate = serializers.SerializerMethodField()
    vendor_name = serializers.CharField(source='vendor.name', read_only=True, default=None)
    product_image = serializers.SerializerMethodField()
    bin_location = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        exclude = ('cost_price',)
        read_only_fields = ('order',)

    def get_product_name(self, obj):
        return obj.product_name or (obj.product.name if obj.product else (obj.pos_item.name if obj.pos_item else 'Item'))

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
        return 'RETURN_OR_REPLACE' if obj.pos_item_id else 'NON_RETURNABLE'

    def get_return_window_days(self, obj):
        if obj.product and obj.product.return_window_days is not None:
            return obj.product.return_window_days
        return 7 if obj.pos_item_id else 0

    def get_hsn_code(self, obj):
        if getattr(obj, 'hsn_code', None):
            return obj.hsn_code
        if obj.product and obj.product.hsn_code:
            return obj.product.hsn_code
        return obj.pos_item.hsn_code if (obj.pos_item and obj.pos_item.hsn_code) else None

    def get_gst_rate(self, obj):
        if getattr(obj, 'gst_rate', None) is not None:
            return obj.gst_rate
        if obj.product and obj.product.gst_rate is not None:
            return obj.product.gst_rate
        return obj.pos_item.gst_rate if obj.pos_item else None

    def get_parent_barcode(self, obj):
        if obj.product and getattr(obj.product, 'parent_product_id', None):
            return obj.product.parent_product.barcode
        return None

    def get_parent_sku(self, obj):
        if obj.product and getattr(obj.product, 'parent_product_id', None):
            return obj.product.parent_product.sku or obj.product.parent_product.barcode
        return None

    def get_product_image(self, obj):
        request = self.context.get('request')
        prod = obj.product
        if prod:
            img = getattr(prod, 'effective_image', None) or prod.image_primary
            if img:
                return request.build_absolute_uri(img.url) if request else img.url
        return None

    def get_bin_location(self, obj):
        if not obj.order or not obj.order.store_id or not obj.product_id:
            return "UNASSIGNED"
        target_prod = obj.product.parent_product if getattr(obj.product, 'parent_product_id', None) else obj.product
        cache_dict = self.context.setdefault('_bin_cache', {}) if isinstance(getattr(self, 'context', None), dict) else None
        cache_key = (obj.order.store_id, target_prod.id)
        if cache_dict is not None and cache_key in cache_dict:
            return cache_dict[cache_key]
        from inventory.models import Inventory
        invs = list(
            Inventory.objects.filter(product=target_prod, store_id=obj.order.store_id, on_hand__gt=0)
            .select_related('bin__shelf__rack__zone__store')
        )
        if not invs:
            invs = list(
                Inventory.objects.filter(product=target_prod, store_id=obj.order.store_id, bin__isnull=False)
                .select_related('bin__shelf__rack__zone__store')
            )
        bins = [i.bin.barcode for i in invs if i.bin] if invs else []
        res = ", ".join(bins) if bins else "UNASSIGNED"
        if cache_dict is not None:
            cache_dict[cache_key] = res
        return res


class OrderPaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderPayment
        fields = '__all__'


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    payments = OrderPaymentSerializer(many=True, read_only=True)
    tracking = serializers.SerializerMethodField()
    user_name = serializers.SerializerMethodField()
    user_phone = serializers.SerializerMethodField()
    cashier_name = serializers.SerializerMethodField()
    store_name = serializers.SerializerMethodField()
    store_gstin = serializers.CharField(source='store.gstin', read_only=True, default=None)
    store_address = serializers.CharField(source='store.address', read_only=True, default=None)
    store_support_email = serializers.CharField(source='store.support_email', read_only=True, default=None)
    store_support_phone = serializers.CharField(source='store.support_phone', read_only=True, default=None)
    store_website = serializers.CharField(source='store.website_url', read_only=True, default=None)
    pos_display_name = serializers.CharField(source='store.pos_display_name', read_only=True, default=None)
    pos_discount_tier_name = serializers.CharField(source='pos_discount_tier.name', read_only=True, default=None)
    loyalty_milestone_name = serializers.CharField(source='loyalty_milestone.name', read_only=True, default=None)
    loyalty_milestone_threshold = serializers.DecimalField(
        source='loyalty_milestone.spend_threshold', max_digits=12, decimal_places=2, read_only=True, default=None
    )
    gift_campaign_name = serializers.CharField(source='gift_campaign.name', read_only=True, default=None)
    store_return_policy = serializers.CharField(source='store.return_policy_text', read_only=True, default=None)
    pick_task_status = serializers.SerializerMethodField()
    pay_later_details = serializers.SerializerMethodField()
    gst_breakdown = serializers.SerializerMethodField()

    def get_user_name(self, obj):
        return obj.user.name if obj.user else None

    def get_user_phone(self, obj):
        return obj.user.phone if obj.user else None

    def get_cashier_name(self, obj):
        return obj.cashier.name if obj.cashier else None

    def get_store_name(self, obj):
        return obj.store.name if obj.store else None
        
    def get_pick_task_status(self, obj):
        if hasattr(obj, 'pick_task'):
            return obj.pick_task.status
        return None

    def get_pay_later_details(self, obj):
        try:
            from ..passbook import get_order_pay_later_details
            return get_order_pay_later_details(obj)
        except Exception:
            return None

    def get_gst_breakdown(self, obj):
        try:
            from ..gst_utils import compute_order_gst_breakdown
            return compute_order_gst_breakdown(obj)
        except Exception:
            return None

    class Meta:
        model = Order
        fields = '__all__'
        read_only_fields = (
            'user', 'status', 'created_at', 'packed_at', 'dispatched_at', 'delivered_at',
            'items', 'tracking', 'refund_amount', 'refund_status', 'pick_task_status',
            'pos_discount_tier', 'loyalty_milestone', 'loyalty_discount_amount', 'wallet_amount_used',
        )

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
        
    def get_tracking(self, obj):
        try:
            packages = obj.packages.all()
            package = packages[0] if packages else None
            if package and hasattr(package, 'delivery'):
                delivery = package.delivery
                rider = delivery.rider
                return {
                    'delivery_id': delivery.id,
                    'status': delivery.status,
                    'otp': obj.delivery_otp if obj.status == 'OUT_FOR_DELIVERY' else None,
                    'store_lat': str(obj.store.latitude) if obj.store and obj.store.latitude else None,
                    'store_lng': str(obj.store.longitude) if obj.store and obj.store.longitude else None,
                    'delivery_lat': str(obj.delivery_lat) if obj.delivery_lat else None,
                    'delivery_lng': str(obj.delivery_lng) if obj.delivery_lng else None,
                    'rider_name': rider.user.name if (rider and hasattr(rider, 'user') and rider.user) else None,
                    'rider_phone': rider.user.phone if (rider and hasattr(rider, 'user') and rider.user) else None,
                    'rider_lat': str(rider.current_latitude) if rider and rider.current_latitude else None,
                    'rider_lng': str(rider.current_longitude) if rider and rider.current_longitude else None,
                }
        except Exception:
            pass
        return None
