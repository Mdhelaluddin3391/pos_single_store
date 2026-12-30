from rest_framework import serializers
from .models import ReturnTask, ReturnTaskItem

class ReturnTaskItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    sku = serializers.SerializerMethodField()
    barcode = serializers.CharField(source='product.barcode', read_only=True)
    parent_barcode = serializers.SerializerMethodField()
    parent_sku = serializers.SerializerMethodField()
    image = serializers.SerializerMethodField()
    suggested_bin = serializers.SerializerMethodField()

    class Meta:
        model = ReturnTaskItem
        fields = ('id', 'product', 'product_name', 'sku', 'barcode', 'parent_sku', 'parent_barcode', 'image', 'quantity_to_return', 'quantity_returned', 'suggested_bin')

    def get_sku(self, obj):
        return (obj.product.sku or obj.product.barcode) if obj.product else None

    def get_image(self, obj):
        request = self.context.get('request')
        prod = obj.product
        if prod:
            img = getattr(prod, 'effective_image', None) or prod.image_primary
            if img:
                return request.build_absolute_uri(img.url) if request else img.url
        return None

    def get_parent_barcode(self, obj):
        if obj.product and getattr(obj.product, 'parent_product_id', None):
            return obj.product.parent_product.barcode
        return None

    def get_parent_sku(self, obj):
        if obj.product and getattr(obj.product, 'parent_product_id', None):
            return obj.product.parent_product.sku or obj.product.parent_product.barcode
        return None

    def get_suggested_bin(self, obj):
        if obj.suggested_bin:
            return obj.suggested_bin
        store = obj.task.store
        if not store or not obj.product:
            return 'UNASSIGNED'
        from inventory.models import Inventory, InboundLog
        target_prod = obj.product.parent_product if obj.product.parent_product else obj.product
        inv = Inventory.objects.filter(product=target_prod, store=store, bin__isnull=False, on_hand__gt=0).order_by('-on_hand').select_related('bin').first()
        if inv and inv.bin:
            return inv.bin.barcode
        last_log = InboundLog.objects.filter(product=target_prod, store=store, bin_location__isnull=False).order_by('-id').first()
        if last_log and last_log.bin_location:
            return last_log.bin_location.barcode
        return 'UNASSIGNED'

class ReturnTaskSerializer(serializers.ModelSerializer):
    items = ReturnTaskItemSerializer(many=True, read_only=True)
    order_display_id = serializers.CharField(source='order.order_id', read_only=True)
    
    class Meta:
        model = ReturnTask
        fields = ('id', 'order', 'order_display_id', 'store', 'status', 'created_at', 'completed_at', 'assigned_to', 'items')
