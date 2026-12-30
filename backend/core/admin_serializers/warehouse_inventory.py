from decimal import Decimal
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


class AdminDeliveryZoneSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryZone
        fields = '__all__'

    def to_internal_value(self, data):
        if hasattr(data, '_mutable'):
            data = data.copy()
        elif isinstance(data, dict):
            data = data.copy()

        if isinstance(data.get('store'), dict):
            data['store'] = data['store'].get('id')
        elif self.instance and 'store' not in data:
            data['store'] = self.instance.store_id

        return super().to_internal_value(data)


class AdminStoreSerializer(serializers.ModelSerializer):
    delivery_zones = AdminDeliveryZoneSerializer(many=True, read_only=True)
    delivery_zones_count = serializers.SerializerMethodField()
    staff_count = serializers.SerializerMethodField()
    bins_count = serializers.SerializerMethodField()
    staging_bins_count = serializers.SerializerMethodField()
    store_channel_mode = serializers.SerializerMethodField()
    parent_hub_name = serializers.CharField(source='parent_hub.name', read_only=True, default=None)
    child_stores_count = serializers.SerializerMethodField()
    online_config = serializers.SerializerMethodField()
    pos_config = serializers.SerializerMethodField()
    whatsapp_api_token = serializers.CharField(write_only=True, required=False, allow_blank=True)
    whatsapp_api_token_configured = serializers.SerializerMethodField()
    whatsapp_api_token_masked = serializers.SerializerMethodField()

    class Meta:
        model = Store
        fields = '__all__'

    def get_staff_count(self, obj):
        if hasattr(obj, '_staff_count'):
            return int(obj._staff_count or 0)
        return obj.employees.filter(is_active=True).count()

    def get_bins_count(self, obj):
        if hasattr(obj, '_bins_count'):
            return int(obj._bins_count or 0)
        from warehouse.models import Bin
        return Bin.objects.filter(shelf__rack__zone__store=obj).count()

    def get_staging_bins_count(self, obj):
        if hasattr(obj, '_staging_bins_count'):
            return int(obj._staging_bins_count or 0)
        return obj.staging_bins.count()

    def get_store_channel_mode(self, obj):
        if obj.store_type == 'MEGA_STORE':
            return 'CENTRAL_HUB'
        if obj.store_type in ('SUPER_STORE', 'RETAIL_STORE'):
            return 'WALKIN_POS'
        return 'ONLINE_DELIVERY'

    def get_child_stores_count(self, obj):
        if obj.store_type != 'MEGA_STORE':
            return 0
        if hasattr(obj, '_child_stores_count'):
            return int(obj._child_stores_count or 0)
        return obj.child_stores.count()

    def get_online_config(self, obj):
        cfg = getattr(obj, 'online_config', None)
        if not cfg:
            return None
        return {
            'delivery_radius_km': float(cfg.delivery_radius_km),
            'opening_time': str(cfg.opening_time),
            'closing_time': str(cfg.closing_time),
            'delivery_status': cfg.delivery_status,
            'delivery_fee_per_km': float(cfg.delivery_fee_per_km),
            'handling_fee': float(cfg.handling_fee),
            'surge_fee': float(cfg.surge_fee),
            'is_surge_active': cfg.is_surge_active,
            'free_delivery_threshold': float(cfg.free_delivery_threshold),
        }

    def get_pos_config(self, obj):
        cfg = getattr(obj, 'pos_config', None)
        if not cfg:
            return None
        return {
            'pos_display_name': cfg.pos_display_name,
            'upi_id': cfg.upi_id,
            'gstin': cfg.gstin,
            'support_phone': cfg.support_phone,
            'pos_loyalty_enabled': cfg.pos_loyalty_enabled,
            'min_profit_floor_pct': float(cfg.min_profit_floor_pct),
            'min_profit_floor_amount': float(cfg.min_profit_floor_amount),
            'loyalty_require_zero_due': cfg.loyalty_require_zero_due,
        }

    def get_delivery_zones_count(self, obj):
        try:
            return obj.delivery_zones.filter(is_active=True).count()
        except Exception:
            return 0

    def get_whatsapp_api_token_configured(self, obj):
        return bool((getattr(obj, 'whatsapp_api_token', '') or '').strip())

    def get_whatsapp_api_token_masked(self, obj):
        from core.whatsapp_service import mask_whatsapp_token
        return mask_whatsapp_token(getattr(obj, 'whatsapp_api_token', ''))

    def update(self, instance, validated_data):
        if 'whatsapp_api_token' in validated_data:
            raw_tok = (validated_data.get('whatsapp_api_token') or '').strip()
            if not raw_tok or raw_tok.startswith('••••'):
                validated_data.pop('whatsapp_api_token', None)
        if 'terminal_config' in validated_data and isinstance(validated_data['terminal_config'], dict):
            merged = dict(instance.terminal_config or {})
            merged.update(validated_data['terminal_config'])
            validated_data['terminal_config'] = merged
        return super().update(instance, validated_data)

    def validate(self, attrs):
        st = attrs.get('store_type', getattr(self.instance, 'store_type', 'DARK_STORE'))
        if st == 'RETAIL_STORE':
            st = 'SUPER_STORE'
            attrs['store_type'] = st
        lat = attrs.get('latitude', getattr(self.instance, 'latitude', None))
        lng = attrs.get('longitude', getattr(self.instance, 'longitude', None))
        creating_dark = self.instance is None and st == 'DARK_STORE'
        mutating_coords_or_type = ('store_type' in attrs or 'latitude' in attrs or 'longitude' in attrs) and st == 'DARK_STORE'
        if (creating_dark or mutating_coords_or_type) and (lat is None or lng is None):
            raise serializers.ValidationError({
                'latitude': 'Latitude and Longitude are required for Online Dark Stores (needed for distance, ETA & geofencing).'
            })
        parent_hub = attrs.get('parent_hub', getattr(self.instance, 'parent_hub', None))
        if parent_hub:
            if st == 'MEGA_STORE':
                raise serializers.ValidationError({'parent_hub': 'A Mega Hub cannot be linked to another Mega Hub.'})
            if parent_hub.store_type != 'MEGA_STORE':
                raise serializers.ValidationError({'parent_hub': 'Linked parent hub must be a MEGA_STORE facility.'})
            req = self.context.get('request')
            req_user = getattr(req, 'user', None)
            if self.instance and parent_hub.tenant_id != self.instance.tenant_id:
                raise serializers.ValidationError({'parent_hub': 'Parent hub must belong to the same company.'})
            elif not self.instance and req_user and getattr(req_user, 'is_authenticated', False):
                from core.utils.stores import is_global_admin, resolve_user_tenant_id
                utid = resolve_user_tenant_id(req_user)
                if not is_global_admin(req_user) and utid and parent_hub.tenant_id != utid:
                    raise serializers.ValidationError({'parent_hub': 'Parent hub must belong to your company.'})
        if st != 'DARK_STORE' and 'delivery_radius_km' not in attrs:
            attrs['delivery_radius_km'] = Decimal('0.00')
        start_day = attrs.get('paylater_alert_start_day', getattr(self.instance, 'paylater_alert_start_day', 25))
        end_day = attrs.get('paylater_alert_end_day', getattr(self.instance, 'paylater_alert_end_day', 30))
        if start_day is not None and not (1 <= int(start_day) <= 31):
            raise serializers.ValidationError({'paylater_alert_start_day': 'Alert start day must be between 1 and 31.'})
        if end_day is not None and not (1 <= int(end_day) <= 31):
            raise serializers.ValidationError({'paylater_alert_end_day': 'Alert end day must be between 1 and 31.'})
        if start_day is not None and end_day is not None and int(end_day) < int(start_day):
            raise serializers.ValidationError({'paylater_alert_end_day': 'Alert end day cannot be earlier than start day.'})
        start_t = attrs.get('paylater_alert_start_time', getattr(self.instance, 'paylater_alert_start_time', None))
        end_t = attrs.get('paylater_alert_end_time', getattr(self.instance, 'paylater_alert_end_time', None))
        if start_t and end_t and end_t <= start_t:
            raise serializers.ValidationError({'paylater_alert_end_time': 'Alert end time must be later than start time.'})
        return attrs

    def validate_min_profit_floor_pct(self, value):
        if value is not None and (value < 0 or value > 50):
            raise serializers.ValidationError('Minimum profit floor % must be between 0 and 50.')
        return value

    def validate_min_profit_floor_amount(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError('Minimum profit floor amount cannot be negative.')
        return value


class AdminStockMovementSerializer(serializers.ModelSerializer):
    performed_by_name = serializers.SerializerMethodField()
    product_name = serializers.CharField(source='inventory.product.name', read_only=True)
    product_barcode = serializers.CharField(source='inventory.product.barcode', read_only=True)
    product_sku = serializers.SerializerMethodField()
    product_weight = serializers.CharField(source='inventory.product.weight', read_only=True)
    product_image = serializers.SerializerMethodField()
    store_id = serializers.IntegerField(source='inventory.store.id', read_only=True)
    store_name = serializers.CharField(source='inventory.store.name', read_only=True)
    batch_number = serializers.CharField(source='inventory.batch.batch_number', read_only=True)
    bin_barcode = serializers.SerializerMethodField()
    reason_category = serializers.SerializerMethodField()
    reason_display = serializers.SerializerMethodField()
    purchase_price = serializers.SerializerMethodField()
    total_cost = serializers.SerializerMethodField()

    class Meta:
        model = StockMovement
        fields = '__all__'

    def get_purchase_price(self, obj):
        try:
            inv = getattr(obj, 'inventory', None)
            if not inv:
                return 0.0
            if inv.batch and inv.batch.purchase_price:
                return float(inv.batch.purchase_price)
            prod = inv.product
            target_prod = getattr(prod, 'parent_product', None) or prod
            if target_prod:
                b = InventoryBatch.objects.filter(product=target_prod, purchase_price__gt=0).order_by('-id').first()
                if b and b.purchase_price:
                    from inventory.services import get_product_weight_ratio
                    ratio, _ = get_product_weight_ratio(prod)
                    from decimal import Decimal
                    return float((Decimal(str(b.purchase_price)) * ratio).quantize(Decimal('0.01')))
                inb = InboundLog.objects.filter(product=target_prod, per_piece_price__gt=0).order_by('-timestamp').first()
                if inb and inb.per_piece_price:
                    from inventory.services import get_product_weight_ratio
                    ratio, _ = get_product_weight_ratio(prod)
                    from decimal import Decimal
                    return float((Decimal(str(inb.per_piece_price)) * ratio).quantize(Decimal('0.01')))
        except Exception:
            return 0.0
        return 0.0

    def get_total_cost(self, obj):
        try:
            pp = self.get_purchase_price(obj)
            qty = abs(float(obj.quantity or 0))
            return round(qty * pp, 2)
        except Exception:
            return 0.0

    def get_product_sku(self, obj):
        prod = getattr(obj.inventory, 'product', None)
        return (prod.sku or prod.barcode) if prod else None

    def get_performed_by_name(self, obj):
        if obj.performed_by:
            return obj.performed_by.name or obj.performed_by.phone or str(obj.performed_by)
        return 'System'

    def get_product_image(self, obj):
        request = self.context.get('request') if hasattr(self, 'context') else None
        try:
            if obj.inventory and obj.inventory.product:
                prod = obj.inventory.product
                img = getattr(prod, 'effective_image', None) or prod.image_primary
                if img:
                    try:
                        return request.build_absolute_uri(img.url) if request else img.url
                    except Exception:
                        return img.url
        except Exception:
            return None
        return None

    def get_bin_barcode(self, obj):
        ref = obj.reference_id or ''
        if '_BIN_' in ref:
            return ref.split('_BIN_')[-1]
        if '_TO_' in ref:
            part = ref.split('_TO_')[-1]
            return part.split('_')[0]
        if '_FROM_' in ref:
            part = ref.split('_FROM_')[-1]
            return part.split('_')[0]
        try:
            if obj.inventory and obj.inventory.bin:
                return obj.inventory.bin.barcode
        except Exception:
            return None
        return None

    def get_reason_category(self, obj):
        ref = (obj.reference_id or '').upper()
        m_type = (obj.movement_type or '').upper()
        if 'CYCLE_COUNT' in ref:
            return 'CYCLE_COUNT'
        if 'DAMAGE' in m_type or 'DAMAGE' in ref:
            return 'DAMAGE'
        if 'EXPIRE' in ref or 'EXPIRE' in m_type:
            return 'EXPIRED'
        if m_type == 'INBOUND' or 'INBOUND' in ref:
            return 'INBOUND'
        if m_type == 'PICKING' or 'PICK' in ref:
            return 'PICKING'
        return 'ADJUSTMENT'

    def get_reason_display(self, obj):
        ref = (obj.reference_id or '').upper()
        m_type = (obj.movement_type or '').upper()
        if 'CYCLE_COUNT' in ref:
            return 'Cycle Count Audit'
        if 'SWEEP_EXPIRED' in ref:
            return 'Auto Expiry Quarantine Sweep'
        if 'EXPIRED' in ref:
            return 'Expired Stock Quarantine'
        if 'DAMAGE' in m_type or 'DAMAGE' in ref:
            return 'Damaged Goods Quarantine'
        if 'LOST' in ref:
            return 'Lost / Missing Write-Off'
        if 'FOUND' in ref:
            return 'Found Stock Adjustment'
        if 'MOVE' in ref:
            return 'Relocated to Another Bin'
        if 'ADD_STOCK' in ref or 'ADJUST_ADD' in ref:
            return 'Manual Stock Addition'
        if 'REDUCE_STOCK' in ref or 'ADJUST_REDUCE' in ref:
            return 'Manual Stock Reduction'
        if 'RESERVE' in ref:
            return 'Order Stock Reservation'
        if 'RELEASE' in ref:
            return 'Order Cancellation Stock Release'
        if m_type == 'INBOUND' or 'INBOUND' in ref:
            return 'Inbound Receiving'
        if m_type == 'PICKING' or 'PICK' in ref:
            return 'Customer Order Pick'
        return obj.get_movement_type_display() if hasattr(obj, 'get_movement_type_display') else m_type


class AdminInboundLogSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_barcode = serializers.CharField(source='product.barcode', read_only=True)
    product_sku = serializers.SerializerMethodField()
    product_weight = serializers.CharField(source='product.weight', read_only=True)
    product_unit = serializers.CharField(source='product.unit', read_only=True)
    product_gst_rate = serializers.DecimalField(source='product.gst_rate', max_digits=5, decimal_places=2, read_only=True)
    is_loose_item = serializers.BooleanField(source='product.is_loose_item', read_only=True)
    product_is_food = serializers.BooleanField(source='product.is_food', read_only=True)
    product_image = serializers.SerializerMethodField()
    store_name = serializers.CharField(source='store.name', read_only=True)
    bin_barcode = serializers.CharField(source='bin_location.barcode', read_only=True)
    performed_by_name = serializers.CharField(source='performed_by.name', read_only=True)
    vendor_name = serializers.CharField(source='vendor.name', read_only=True, default='Store Owned')

    class Meta:
        model = InboundLog
        fields = '__all__'

    def get_product_sku(self, obj):
        return (obj.product.sku or obj.product.barcode) if obj.product else None

    def get_product_image(self, obj):
        request = self.context.get('request')
        prod = obj.product
        if prod:
            img = getattr(prod, 'effective_image', None) or prod.image_primary
            if img:
                try:
                    return request.build_absolute_uri(img.url) if request else img.url
                except Exception:
                    return None
        return None


class AdminInventorySerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_barcode = serializers.CharField(source='product.barcode', read_only=True)
    product_sku = serializers.SerializerMethodField()
    store_name = serializers.CharField(source='store.name', read_only=True)
    bin_barcode = serializers.CharField(source='bin.barcode', read_only=True)
    batch_number = serializers.CharField(source='batch.batch_number', read_only=True)
    expiry_date = serializers.DateField(source='batch.expiry_date', read_only=True)
    purchase_price = serializers.DecimalField(source='batch.purchase_price', max_digits=10, decimal_places=2, read_only=True)
    vendor_name = serializers.CharField(source='vendor.name', read_only=True, default=None)

    class Meta:
        model = Inventory
        fields = '__all__'

    def get_product_sku(self, obj):
        return (obj.product.sku or obj.product.barcode) if obj.product else None


class AdminStoreProductSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    product_barcode = serializers.CharField(source='product.barcode', read_only=True)
    product_sku = serializers.SerializerMethodField()
    sku_status = serializers.CharField(source='product.sku_status', read_only=True)
    brand_name = serializers.CharField(source='product.brand.name', read_only=True, allow_null=True)
    category_name = serializers.CharField(source='product.category.name', read_only=True, allow_null=True)
    product_mrp = serializers.DecimalField(source='product.mrp', max_digits=10, decimal_places=2, read_only=True)
    product_weight = serializers.CharField(source='product.weight', read_only=True)
    product_unit = serializers.CharField(source='product.unit', read_only=True)
    product_gst_rate = serializers.DecimalField(source='product.gst_rate', max_digits=5, decimal_places=2, read_only=True)
    is_loose_item = serializers.BooleanField(source='product.is_loose_item', read_only=True)
    parent_product_id = serializers.IntegerField(source='product.parent_product_id', read_only=True, allow_null=True)
    parent_is_loose_item = serializers.SerializerMethodField()
    is_variant_pack = serializers.SerializerMethodField()
    stock_unit = serializers.SerializerMethodField()
    product_is_food = serializers.BooleanField(source='product.is_food', read_only=True)
    product_shelf_life_value = serializers.IntegerField(source='product.shelf_life_value', read_only=True)
    product_shelf_life_unit = serializers.CharField(source='product.shelf_life_unit', read_only=True)
    product_expiry_alert_value = serializers.SerializerMethodField()
    product_expiry_alert_unit = serializers.SerializerMethodField()
    product_image = serializers.SerializerMethodField()
    store_name = serializers.CharField(source='store.name', read_only=True)
    vendor_id = serializers.SerializerMethodField()
    vendor_name = serializers.SerializerMethodField()

    def get_product_expiry_alert_value(self, obj):
        prod = getattr(obj, 'product', None)
        if not prod:
            return None
        if prod.expiry_alert_value is not None:
            return prod.expiry_alert_value
        parent = getattr(prod, 'parent_product', None)
        if parent and parent.expiry_alert_value is not None:
            return parent.expiry_alert_value
        return None

    def get_product_expiry_alert_unit(self, obj):
        prod = getattr(obj, 'product', None)
        if not prod:
            return 'days'
        if prod.expiry_alert_value is not None:
            return prod.expiry_alert_unit or 'days'
        parent = getattr(prod, 'parent_product', None)
        if parent and parent.expiry_alert_value is not None:
            return parent.expiry_alert_unit or 'days'
        return prod.expiry_alert_unit or 'days'

    def get_product_sku(self, obj):
        return (obj.product.sku or obj.product.barcode) if obj.product else None

    def get_parent_is_loose_item(self, obj):
        parent = getattr(obj.product, 'parent_product', None) if obj.product else None
        return bool(parent and parent.is_loose_item)

    def get_is_variant_pack(self, obj):
        return bool(obj.product and obj.product.parent_product_id)

    def get_stock_unit(self, obj):
        prod = getattr(obj, 'product', None)
        if not prod:
            return 'pcs'
        if prod.parent_product_id:
            return 'packs'
        if prod.is_loose_item:
            return prod.unit or 'kg'
        if (prod.unit or '').lower() == 'pack':
            return 'pack'
        return 'pcs'

    def get_product_image(self, obj):
        request = self.context.get('request')
        prod = obj.product
        if prod:
            img = getattr(prod, 'effective_image', None) or prod.image_primary
            if img:
                try:
                    return request.build_absolute_uri(img.url) if request else img.url
                except Exception:
                    return None
        return None

    def get_vendor_id(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None and 'vendor_id' in p_data:
            return p_data['vendor_id']
        from inventory.models import Inventory
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        inv = Inventory.objects.filter(product=target_prod, store=obj.store, on_hand__gt=0).select_related('vendor', 'batch__vendor').first()
        if inv and inv.vendor:
            return inv.vendor.id
        if inv and inv.batch and inv.batch.vendor:
            return inv.batch.vendor.id
        return None

    def get_vendor_name(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None and 'vendor_name' in p_data:
            return p_data['vendor_name']
        v_id = self.get_vendor_id(obj)
        if not v_id:
            return "Store Owned (Self)"
        from vendors.models import Vendor
        name = Vendor.objects.filter(id=v_id).values_list('name', flat=True).first()
        return name or "Store Owned (Self)"

    on_hand = serializers.SerializerMethodField()
    reserved = serializers.SerializerMethodField()
    quarantined = serializers.SerializerMethodField()
    available = serializers.SerializerMethodField()
    cost_price = serializers.SerializerMethodField()
    expiry_date = serializers.SerializerMethodField()
    bins = serializers.SerializerMethodField()
    batches = serializers.SerializerMethodField()
    
    class Meta:
        model = StoreProduct
        fields = '__all__'

    def validate(self, data):
        """Backend hard validation: Selling price must be positive <= MRP, and only LIVE SKUs may be activated."""
        price = data.get('price')
        # Get product from data or existing instance
        product = data.get('product') or (self.instance.product if self.instance else None)
        if price is not None:
            if price <= 0:
                raise serializers.ValidationError(
                    {'price': 'Selling price must be greater than ₹0.'}
                )
            if product is not None:
                mrp = product.mrp
                if mrp and mrp > 0 and price > mrp:
                    raise serializers.ValidationError(
                        {'price': f'Selling price (₹{price}) cannot exceed MRP (₹{mrp}). Please enter a valid selling price.'}
                    )
        if data.get('is_active') is True and product is not None:
            if product.sku_status != 'LIVE' or not product.is_active:
                raise serializers.ValidationError(
                    {'is_active': f"Only LIVE SKUs can be activated in a store (current status: {product.sku_status})."}
                )
        return data

    def _get_preloaded(self, obj):
        preloaded = self.context.get('preloaded_inventory')
        if preloaded and obj.id in preloaded:
            return preloaded[obj.id]
        return None

    def get_cost_price(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['cost_price']
        from inventory.services import get_product_weight_ratio
        ratio, parent = get_product_weight_ratio(obj.product)
        target_prod = parent if parent else obj.product
        inv = Inventory.objects.filter(product=target_prod, store=obj.store, batch__isnull=False).select_related('batch').order_by('-batch__created_at').first()
        if inv and inv.batch and inv.batch.purchase_price:
            from decimal import Decimal
            return float((Decimal(str(inv.batch.purchase_price)) * ratio).quantize(Decimal('0.01')))
        latest_b = InventoryBatch.objects.filter(product=target_prod).order_by('-created_at').first()
        if latest_b and latest_b.purchase_price:
            from decimal import Decimal
            return float((Decimal(str(latest_b.purchase_price)) * ratio).quantize(Decimal('0.01')))
        return 0.0

    def get_expiry_date(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['expiry_date']
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        active_inv = Inventory.objects.filter(
            product=target_prod,
            store=obj.store,
            batch__expiry_date__isnull=False,
            on_hand__gt=F('quarantined')
        ).order_by('batch__expiry_date').first()
        if active_inv and active_inv.batch and active_inv.batch.expiry_date:
            return str(active_inv.batch.expiry_date)
        return str(obj.expiry_date) if obj.expiry_date else None

    def get_on_hand(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['on_hand']
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        result = Inventory.objects.filter(product=target_prod, store=obj.store).aggregate(Sum('on_hand'))
        return result['on_hand__sum'] or 0
        
    def get_reserved(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['reserved']
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        result = Inventory.objects.filter(product=target_prod, store=obj.store).aggregate(Sum('reserved'))
        return result['reserved__sum'] or 0

    def get_quarantined(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['quarantined']
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        result = Inventory.objects.filter(product=target_prod, store=obj.store).aggregate(Sum('quarantined'))
        return result['quarantined__sum'] or 0

    def get_available(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['available']
        if obj.product.parent_product:
            from inventory.services import get_available_stock
            return get_available_stock(obj.product, store=obj.store)
        on_hand = self.get_on_hand(obj)
        reserved = self.get_reserved(obj)
        quarantined = self.get_quarantined(obj)
        return max(0, on_hand - reserved - quarantined)

    def get_bins(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['bins']
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        invs = Inventory.objects.filter(product=target_prod, store=obj.store, bin__isnull=False, on_hand__gt=0).select_related('bin', 'batch', 'vendor', 'batch__vendor')
        return [{
            "id": i.id,
            "inventory_id": i.id,
            "bin_id": i.bin.id if i.bin else None,
            "bin_barcode": i.bin.barcode if i.bin else "UNASSIGNED",
            "on_hand": i.on_hand,
            "reserved": i.reserved,
            "quarantined": i.quarantined,
            "available": i.available,
            "vendor_id": i.vendor_id if i.vendor else (i.batch.vendor_id if (i.batch and i.batch.vendor) else None),
            "vendor_name": i.vendor.name if i.vendor else (i.batch.vendor.name if (i.batch and i.batch.vendor) else "Store Owned"),
            "batch_id": i.batch.id if i.batch else None,
            "batch_number": i.batch.batch_number if i.batch else None,
            "batch_manufacture_date": str(i.batch.manufacture_date) if (i.batch and i.batch.manufacture_date) else None,
            "batch_expiry_date": str(i.batch.expiry_date) if (i.batch and i.batch.expiry_date) else None,
            "batch_purchase_price": str(i.batch.purchase_price) if (i.batch and i.batch.purchase_price) else None,
            "batch_mrp": str(i.batch.mrp) if (i.batch and i.batch.mrp) else (str(obj.product.mrp) if obj.product.mrp else None),
            "batch_selling_price": str(i.batch.selling_price) if (i.batch and i.batch.selling_price) else None,
        } for i in invs]

    def get_batches(self, obj):
        p_data = self._get_preloaded(obj)
        if p_data is not None:
            return p_data['batches']
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        batches = InventoryBatch.objects.filter(product=target_prod).order_by('-id')
        data = []
        for b in batches:
            invs = Inventory.objects.filter(product=target_prod, store=obj.store, batch=b)
            stock = sum(i.on_hand for i in invs)
            data.append({
                "id": b.id,
                "batch_number": b.batch_number,
                "manufacture_date": str(b.manufacture_date) if b.manufacture_date else None,
                "expiry_date": str(b.expiry_date) if b.expiry_date else None,
                "purchase_price": str(b.purchase_price),
                "mrp": str(b.mrp or obj.product.mrp or 0.00),
                "selling_price": str(b.selling_price) if b.selling_price else None,
                "created_at": b.created_at.strftime('%Y-%m-%d %H:%M') if b.created_at else None,
                "stock": float(stock)
            })
        return data
