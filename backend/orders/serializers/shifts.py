from rest_framework import serializers
from ..models import Order, OrderPayment

from ..models import POSShift, ShiftTransaction


class ShiftTransactionSerializer(serializers.ModelSerializer):
    purpose_category_display = serializers.CharField(source='get_purpose_category_display', read_only=True)

    class Meta:
        model = ShiftTransaction
        fields = [
            'id', 'shift', 'transaction_type', 'purpose_category', 'purpose_category_display',
            'payee_name', 'voucher_number', 'amount', 'reason', 'created_at'
        ]
        read_only_fields = ['id', 'voucher_number', 'created_at']


class POSShiftSerializer(serializers.ModelSerializer):
    cashier_name = serializers.SerializerMethodField()
    cashier_phone = serializers.SerializerMethodField()
    store_name = serializers.SerializerMethodField()
    transactions = ShiftTransactionSerializer(many=True, read_only=True)
    live_metrics = serializers.SerializerMethodField()

    class Meta:
        model = POSShift
        fields = [
            'id', 'cashier', 'cashier_name', 'cashier_phone',
            'store', 'store_name', 'counter_name', 'status',
            'opening_time', 'closing_time',
            'opening_float', 'expected_closing_cash', 'actual_closing_cash',
            'opening_notes', 'closing_notes', 'closing_denominations',
            'transactions', 'live_metrics'
        ]
        read_only_fields = ['id', 'opening_time', 'closing_time', 'expected_closing_cash']

    def get_cashier_name(self, obj):
        if not obj.cashier:
            return "Unassigned Cashier"
        return getattr(obj.cashier, 'name', None) or getattr(obj.cashier, 'phone', None) or getattr(obj.cashier, 'email', None) or "Cashier"

    def get_cashier_phone(self, obj):
        return getattr(obj.cashier, 'phone', None) if obj.cashier else None

    def get_store_name(self, obj):
        return obj.store.name if obj.store else "Store"

    def get_live_metrics(self, obj):
        from decimal import Decimal
        from django.db.models import Sum
        from django.utils import timezone
        from orders.models import Order, OrderPayment

        start = obj.opening_time
        end = obj.closing_time or timezone.now()

        # Inflow strictly from POS (OFFLINE) orders paid in Cash during this shift.
        # Online COD rider settlements are recorded via ShiftTransaction(CASH_IN) in settle_cash()
        # and must NOT also be summed from OrderPayment (prevents 2x double counting & online leakage).
        order_payments = OrderPayment.objects.filter(
            order__store=obj.store,
            order__order_type='OFFLINE',
            order__status='DELIVERED',
            order__created_at__gte=start,
            order__created_at__lte=end,
            payment_method='CASH'
        )
        if obj.cashier:
            order_payments = order_payments.filter(order__cashier=obj.cashier)

        paid_order_ids = set(order_payments.values_list('order_id', flat=True))
        direct_cash_orders = Order.objects.filter(
            store=obj.store,
            order_type='OFFLINE',
            status='DELIVERED',
            created_at__gte=start,
            created_at__lte=end,
            payment_method='CASH'
        )
        if obj.cashier:
            direct_cash_orders = direct_cash_orders.filter(cashier=obj.cashier)
        direct_cash_orders = direct_cash_orders.exclude(id__in=paid_order_ids)

        payments_sum = order_payments.aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
        direct_sum = direct_cash_orders.aggregate(s=Sum('total_amount'))['s'] or Decimal('0.00')
        total_cash_sales = payments_sum + direct_sum

        tx_in = obj.transactions.filter(transaction_type='CASH_IN').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
        tx_out = obj.transactions.filter(transaction_type='CASH_OUT').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')

        opening_float = Decimal(str(obj.opening_float or 0))
        computed_expected = opening_float + total_cash_sales + tx_in - tx_out

        if obj.status == 'CLOSED' and obj.expected_closing_cash is not None:
            expected_cash = Decimal(str(obj.expected_closing_cash))
        else:
            expected_cash = computed_expected

        actual_cash = Decimal(str(obj.actual_closing_cash)) if obj.actual_closing_cash is not None else None
        variance = (actual_cash - expected_cash) if actual_cash is not None else None

        return {
            'opening_float': float(opening_float),
            'cash_sales': float(total_cash_sales),
            'cash_in': float(tx_in),
            'cash_out': float(tx_out),
            'expected_closing_cash': float(expected_cash),
            'actual_closing_cash': float(actual_cash) if actual_cash is not None else None,
            'variance': float(variance) if variance is not None else None,
            'cash_orders_count': order_payments.count() + direct_cash_orders.count()
        }
