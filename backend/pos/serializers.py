from rest_framework import serializers
from .models import PosItem, PosItemBatch


class PosItemBatchSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.name', read_only=True, default='')

    def to_representation(self, instance):
        data = super().to_representation(instance)
        req = self.context.get('request') if isinstance(self.context, dict) else None
        if req and getattr(req, 'user', None):
            from core.permissions import can_user_view_cost
            if not can_user_view_cost(req.user, store=getattr(getattr(instance, 'pos_item', None), 'store', None)):
                data['purchase_cost'] = None
        return data

    class Meta:
        model = PosItemBatch
        fields = [
            'id',
            'batch_number',
            'vendor',
            'vendor_name',
            'invoice_number',
            'cost_pending',
            'purchase_cost',
            'mrp',
            'selling_price',
            'expiry_date',
            'quantity',
            'created_at',
        ]


class PosItemSerializer(serializers.ModelSerializer):
    category_name = serializers.CharField(source='category.name', read_only=True, default='')
    brand_name = serializers.CharField(source='brand.name', read_only=True, default='')
    vendor_name = serializers.CharField(source='vendor.name', read_only=True, default='')
    vendor_type = serializers.CharField(source='vendor.vendor_type', read_only=True, default='')
    batches = PosItemBatchSerializer(many=True, read_only=True)
    extra_gtins = serializers.SerializerMethodField()

    def get_extra_gtins(self, obj):
        gtins_map = self.context.get('extra_gtins_map')
        if isinstance(gtins_map, dict):
            return gtins_map.get(obj.id, [])
        try:
            from accounting.models import ProductBarcode
            return list(
                ProductBarcode.objects.filter(pos_item=obj, is_active=True)
                .order_by('-is_primary', 'id')
                .values_list('barcode', flat=True)
            )
        except Exception:
            return []

    def to_representation(self, instance):
        data = super().to_representation(instance)
        req = self.context.get('request') if isinstance(self.context, dict) else None
        if req and getattr(req, 'user', None):
            from core.permissions import can_user_view_cost
            if not can_user_view_cost(req.user, store=getattr(instance, 'store', None)):
                data['purchase_cost'] = None
        return data

    class Meta:
        model = PosItem
        fields = [
            'id',
            'store',
            'linked_online_product',
            'name',
            'barcode',
            'sku',
            'extra_gtins',
            'selling_price',
            'mrp',
            'purchase_cost',
            'expiry_date',
            'stock_quantity',
            'unit',
            'is_loose_item',
            'gst_rate',
            'hsn_code',
            'is_returnable',
            'return_window_days',
            'category',
            'category_name',
            'brand',
            'brand_name',
            'vendor',
            'vendor_name',
            'vendor_type',
            'search_keywords',
            'is_active',
            'batches',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'store', 'created_at', 'updated_at']
