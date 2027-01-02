from rest_framework import serializers
from ..models import Order, OrderItem, OrderPayment, Coupon

from ..models import PosCustomer, PayLaterLedger, PayLaterReminderLog


class PosCustomerSerializer(serializers.ModelSerializer):
    available_credit = serializers.SerializerMethodField()
    is_credit_exceeded = serializers.SerializerMethodField()
    last_reminder_at = serializers.SerializerMethodField()
    last_reminder_channel = serializers.SerializerMethodField()
    last_order_at = serializers.SerializerMethodField()
    last_credit_at = serializers.SerializerMethodField()
    orders_count = serializers.SerializerMethodField()
    pos_bills_count = serializers.SerializerMethodField()
    pos_total_spent = serializers.SerializerMethodField()
    days_since_last_order = serializers.SerializerMethodField()

    class Meta:
        model = PosCustomer
        fields = '__all__'
        read_only_fields = (
            'id', 'tenant', 'total_due', 'lifetime_eligible_spend',
            'lifetime_eligible_profit', 'last_milestone_claimed',
            'created_at', 'updated_at',
        )

    def get_available_credit(self, obj):
        val = obj.available_credit
        return float(val) if val is not None else None

    def get_is_credit_exceeded(self, obj):
        return obj.is_credit_exceeded

    def get_last_reminder_at(self, obj):
        if hasattr(obj, '_last_reminder_at'):
            return getattr(obj, '_last_reminder_at')
        last_log = obj.reminder_logs.first()
        return last_log.created_at if last_log else None

    def get_last_reminder_channel(self, obj):
        if hasattr(obj, '_last_reminder_channel'):
            return getattr(obj, '_last_reminder_channel')
        last_log = obj.reminder_logs.first()
        return last_log.channel if last_log else None

    def _resolve_last_order_dt(self, obj):
        if hasattr(obj, '_last_order_at'):
            return getattr(obj, '_last_order_at')
        last_debit = obj.ledger.filter(type='DEBIT').order_by('-created_at', '-id').values_list('created_at', flat=True).first()
        last_phone_order = (
            Order.objects.filter(customer_phone=obj.phone)
            .exclude(status='CANCELLED')
            .order_by('-created_at', '-id')
            .values_list('created_at', flat=True)
            .first()
        )
        if last_debit and last_phone_order:
            return max(last_debit, last_phone_order)
        return last_phone_order or last_debit

    def get_last_order_at(self, obj):
        return self._resolve_last_order_dt(obj)

    def get_last_credit_at(self, obj):
        if hasattr(obj, '_last_credit_at'):
            return getattr(obj, '_last_credit_at')
        return obj.ledger.filter(type='CREDIT').order_by('-created_at', '-id').values_list('created_at', flat=True).first()

    def get_orders_count(self, obj):
        if hasattr(obj, '_orders_count') and getattr(obj, '_orders_count') is not None:
            return int(getattr(obj, '_orders_count'))
        return obj.ledger.filter(type='DEBIT').count()

    def get_pos_bills_count(self, obj):
        if hasattr(obj, '_pos_bills_count') and getattr(obj, '_pos_bills_count') is not None:
            return int(getattr(obj, '_pos_bills_count'))
        return Order.objects.filter(
            customer_phone=obj.phone, order_type='OFFLINE'
        ).exclude(status='CANCELLED').count()

    def get_pos_total_spent(self, obj):
        if hasattr(obj, '_pos_total_spent') and getattr(obj, '_pos_total_spent') is not None:
            return float(getattr(obj, '_pos_total_spent'))
        from django.db.models import Sum
        total = Order.objects.filter(
            customer_phone=obj.phone, order_type='OFFLINE'
        ).exclude(status='CANCELLED').aggregate(s=Sum('total_amount'))['s']
        return float(total or 0)

    def get_days_since_last_order(self, obj):
        dt = self._resolve_last_order_dt(obj)
        if not dt:
            return None
        from django.utils import timezone
        local_now = timezone.localtime(timezone.now()).date()
        local_last = timezone.localtime(dt).date()
        return max(0, (local_now - local_last).days)

    def validate_credit_limit(self, value):
        if value is not None:
            if not value.is_finite() or value < 0:
                raise serializers.ValidationError('Credit limit must be a non-negative finite number.')
        return value

    def to_representation(self, instance):
        data = super().to_representation(instance)
        import re
        name = str(data.get('name') or '').strip()
        phone = str(data.get('phone') or '').strip()
        clean_name = re.sub(r'[\s\-\(\)\+]', '', name)
        if clean_name.isdigit() and len(clean_name) >= 7 and bool(re.search(r'[a-zA-Z\u0900-\u097F]', phone)):
            data['name'] = phone
            data['phone'] = name
        return data

    def validate(self, attrs):
        name = str(attrs.get('name') or (self.instance.name if self.instance else '')).strip()
        phone = str(attrs.get('phone') or (self.instance.phone if self.instance else '')).strip()
        import re
        if name and phone:
            clean_name = re.sub(r'[\s\-\(\)\+]', '', name)
            if clean_name.isdigit() and len(clean_name) >= 7 and bool(re.search(r'[a-zA-Z\u0900-\u097F]', phone)):
                attrs['name'] = phone
                attrs['phone'] = name
        if 'phone' in attrs and attrs['phone']:
            clean_p = re.sub(r'[\s\-\(\)\+]', '', str(attrs['phone']))
            if not (clean_p.isdigit() and len(clean_p) >= 7):
                raise serializers.ValidationError({'phone': 'Please enter a valid phone number (at least 7 digits).'})
            from core.utils.tenant_scope import resolve_create_tenant_id
            req = self.context.get('request')
            tid = getattr(self.instance, 'tenant_id', None) if self.instance else None
            if tid is None and req is not None:
                try:
                    tid = resolve_create_tenant_id(req)
                except Exception:
                    tid = None
            existing = PosCustomer.objects.filter(phone=clean_p)
            if tid is not None:
                existing = existing.filter(tenant_id=tid)
            if self.instance:
                existing = existing.exclude(pk=self.instance.pk)
            if existing.exists():
                raise serializers.ValidationError({'phone': f'A customer with phone number {clean_p} already exists.'})
            attrs['phone'] = clean_p
        return attrs


class PayLaterLedgerSerializer(serializers.ModelSerializer):
    class Meta:
        model = PayLaterLedger
        fields = '__all__'
        read_only_fields = ('id', 'created_at')


class PayLaterReminderLogSerializer(serializers.ModelSerializer):
    sent_by_name = serializers.SerializerMethodField()
    customer_name = serializers.CharField(source='customer.name', read_only=True)
    customer_phone = serializers.CharField(source='customer.phone', read_only=True)

    class Meta:
        model = PayLaterReminderLog
        fields = [
            'id', 'customer', 'customer_name', 'customer_phone',
            'amount_due', 'channel', 'status', 'message_text',
            'sent_by', 'sent_by_name', 'created_at'
        ]
        read_only_fields = ('id', 'created_at')

    def get_sent_by_name(self, obj):
        if not obj.sent_by:
            return "System Automated (Celery)"
        return getattr(obj.sent_by, 'name', '') or obj.sent_by.phone
