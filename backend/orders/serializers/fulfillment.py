from rest_framework import serializers
from ..models import Order, OrderItem, OrderPayment, Coupon

from ..models import PickTask, Package, PackageItem
from .order import OrderItemSerializer, OrderSerializer


class PickTaskSerializer(serializers.ModelSerializer):
    order = OrderSerializer(read_only=True)
    class Meta:
        model = PickTask
        fields = '__all__'


class PackageItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = PackageItem
        fields = '__all__'


class PackageSerializer(serializers.ModelSerializer):
    items = PackageItemSerializer(many=True, read_only=True)
    order_status = serializers.CharField(source='order.status', read_only=True)
    order_id = serializers.CharField(source='order.order_id', read_only=True)
    class Meta:
        model = Package
        fields = '__all__'
