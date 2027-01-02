from django.db.models import Sum
from rest_framework import serializers
from .models import InventoryBatch, Inventory, StockMovement


class InventoryBatchSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.name', read_only=True)
    quantity = serializers.SerializerMethodField()

    class Meta:
        model = InventoryBatch
        fields = '__all__'

    def get_quantity(self, obj):
        annotated = getattr(obj, 'total_qty', None)
        if annotated is not None:
            return float(annotated or 0)
        total = obj.inventory_set.aggregate(total=Sum('on_hand')).get('total')
        return float(total or 0)


class InventorySerializer(serializers.ModelSerializer):
    available = serializers.DecimalField(max_digits=12, decimal_places=3, read_only=True)
    product_name = serializers.CharField(source='product.name', read_only=True)
    bin_barcode = serializers.CharField(source='bin.barcode', read_only=True)

    class Meta:
        model = Inventory
        fields = '__all__'


class StockMovementSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='inventory.product.name', read_only=True, default='')
    barcode = serializers.CharField(source='inventory.product.barcode', read_only=True, default='')
    bin_barcode = serializers.CharField(source='inventory.bin.barcode', read_only=True, default='')
    created_at = serializers.DateTimeField(source='timestamp', read_only=True)

    class Meta:
        model = StockMovement
        fields = '__all__'
        read_only_fields = ('performed_by', 'timestamp')

from .models import CycleCount, CycleCountItem

class CycleCountItemSerializer(serializers.ModelSerializer):
    variance = serializers.DecimalField(max_digits=12, decimal_places=3, read_only=True)
    class Meta:
        model = CycleCountItem
        fields = '__all__'

class CycleCountSerializer(serializers.ModelSerializer):
    items = CycleCountItemSerializer(many=True, read_only=True)
    class Meta:
        model = CycleCount
        fields = '__all__'
