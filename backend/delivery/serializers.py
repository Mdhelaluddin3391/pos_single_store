from rest_framework import serializers
from .models import RiderProfile, Delivery


class RiderProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = RiderProfile
        fields = '__all__'


class DeliverySerializer(serializers.ModelSerializer):
    order_id = serializers.SerializerMethodField()
    customer_name = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    address = serializers.SerializerMethodField()
    payment_method = serializers.SerializerMethodField()
    total_amount = serializers.SerializerMethodField()
    bill_total = serializers.SerializerMethodField()
    wallet_amount_used = serializers.SerializerMethodField()
    cod_amount_to_collect = serializers.SerializerMethodField()

    class Meta:
        model = Delivery
        fields = '__all__'

    def _effective_wallet_paid(self, order):
        from decimal import Decimal
        from users.wallet_service import get_order_already_wallet_refunded
        wallet_used = Decimal(str(order.wallet_amount_used or 0))
        if wallet_used <= Decimal('0.00'):
            return Decimal('0.00')
        refunded = get_order_already_wallet_refunded(order)
        return max(Decimal('0.00'), wallet_used - refunded)

    def get_payment_method(self, obj):
        return obj.package.order.payment_method

    def get_bill_total(self, obj):
        return str(obj.package.order.total_amount)

    def get_wallet_amount_used(self, obj):
        return str(self._effective_wallet_paid(obj.package.order))

    def get_cod_amount_to_collect(self, obj):
        from decimal import Decimal
        order = obj.package.order
        pm = str(order.payment_method or '').strip().upper()
        if pm != 'COD':
            return '0.00'
        due = max(Decimal('0.00'), Decimal(str(order.total_amount or 0)) - self._effective_wallet_paid(order))
        return f"{due:.2f}"

    def get_total_amount(self, obj):
        order = obj.package.order
        pm = str(order.payment_method or '').strip().upper()
        if pm == 'COD':
            return self.get_cod_amount_to_collect(obj)
        return str(order.total_amount)

    requires_otp = serializers.SerializerMethodField()
    def get_requires_otp(self, obj):
        return bool(obj.package.order.delivery_otp) or obj.package.order.total_amount > 5000

    def get_order_id(self, obj):
        return obj.package.order.order_id or str(obj.package.order.id)

    def get_customer_name(self, obj):
        order = obj.package.order
        if order.user and order.user.name:
            return order.user.name
        c_name = order.customer_name or 'Customer'
        c_phone = order.customer_phone or ''
        import re
        if c_name and c_phone:
            clean_name = re.sub(r'[\s\-\(\)\+]', '', c_name)
            if clean_name.isdigit() and len(clean_name) >= 7 and bool(re.search(r'[a-zA-Z\u0900-\u097F]', c_phone)):
                return c_phone
        return c_name

    def get_customer_phone(self, obj):
        order = obj.package.order
        if order.user and order.user.phone:
            return order.user.phone
        c_name = order.customer_name or ''
        c_phone = order.customer_phone or ''
        import re
        if c_name and c_phone:
            clean_name = re.sub(r'[\s\-\(\)\+]', '', c_name)
            if clean_name.isdigit() and len(clean_name) >= 7 and bool(re.search(r'[a-zA-Z\u0900-\u097F]', c_phone)):
                return c_name
        return c_phone

    def get_address(self, obj):
        order = obj.package.order
        return {
            'address_line1': order.address_text or '',
            'address_line2': '',
            'city': '',
            'state': '',
            'pin_code': '',
            'latitude': str(order.delivery_lat) if order.delivery_lat else None,
            'longitude': str(order.delivery_lng) if order.delivery_lng else None,
        }
