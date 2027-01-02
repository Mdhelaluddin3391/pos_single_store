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
        from django.db.models import Q, Sum
        from django.utils import timezone
        from orders.models import Order, OrderPayment

        start = obj.opening_time
        end = obj.closing_time or timezone.now()

        # Match orders linked directly to this exact POS shift drawer first,
        # falling back gracefully for pre-migration legacy orders without pos_shift.
        base_orders = Order.objects.filter(
            store=obj.store,
            order_type='OFFLINE',
            status='DELIVERED',
        ).filter(
            Q(pos_shift=obj)
            | (
                Q(pos_shift__isnull=True, created_at__gte=start, created_at__lte=end)
                & (Q(cashier=obj.cashier) if obj.cashier else Q())
            )
        )
        base_order_ids = list(base_orders.values_list('id', flat=True))

        # Breakdown by payment method from OrderPayment rows
        pay_rows = (
            OrderPayment.objects.filter(order_id__in=base_order_ids)
            .values('payment_method')
            .annotate(total=Sum('amount'))
        ) if base_order_ids else []
        by_method = {str(r['payment_method'] or '').upper(): Decimal(str(r['total'] or 0)) for r in pay_rows}
        paid_order_ids = set(
            OrderPayment.objects.filter(order_id__in=base_order_ids).values_list('order_id', flat=True)
        ) if base_order_ids else set()

        # Legacy direct orders with no OrderPayment child rows
        for meth, tot in (
            base_orders.exclude(id__in=paid_order_ids)
            .values('payment_method')
            .annotate(total=Sum('total_amount'))
            .values_list('payment_method', 'total')
        ):
            m = str(meth or 'CASH').upper()
            by_method[m] = by_method.get(m, Decimal('0.00')) + Decimal(str(tot or 0))

        total_cash_sales = by_method.get('CASH', Decimal('0.00'))
        upi_sales = by_method.get('UPI', Decimal('0.00'))
        card_sales = by_method.get('CARD', Decimal('0.00'))
        cheque_sales = by_method.get('CHEQUE', Decimal('0.00'))
        pay_later_sales = by_method.get('PAY_LATER', Decimal('0.00'))
        total_sales = sum(by_method.values(), Decimal('0.00'))

        # Use prefetched transactions in memory when available to eliminate 3 SQL queries per shift
        txs = list(obj.transactions.all())
        tx_in = sum((Decimal(str(t.amount or 0)) for t in txs if t.transaction_type == 'CASH_IN'), Decimal('0.00'))
        tx_out = sum((Decimal(str(t.amount or 0)) for t in txs if t.transaction_type == 'CASH_OUT'), Decimal('0.00'))
        cash_refunds = sum(
            (Decimal(str(t.amount or 0)) for t in txs if t.transaction_type == 'CASH_OUT' and 'refund' in str(t.reason or '').lower()),
            Decimal('0.00'),
        )

        opening_float = Decimal(str(obj.opening_float or 0))
        computed_expected = opening_float + total_cash_sales + tx_in - tx_out

        if obj.status == 'CLOSED' and obj.expected_closing_cash is not None:
            expected_cash = Decimal(str(obj.expected_closing_cash))
        else:
            expected_cash = computed_expected

        actual_cash = Decimal(str(obj.actual_closing_cash)) if obj.actual_closing_cash is not None else None
        variance = (actual_cash - expected_cash) if actual_cash is not None else None

        cash_orders_count = (
            OrderPayment.objects.filter(order_id__in=base_order_ids, payment_method='CASH').values('order_id').distinct().count()
            + base_orders.exclude(id__in=paid_order_ids).filter(payment_method='CASH').count()
        ) if base_order_ids else 0

        return {
            'opening_float': float(opening_float),
            'cash_sales': float(total_cash_sales),
            'upi_sales': float(upi_sales),
            'card_sales': float(card_sales),
            'cheque_sales': float(cheque_sales),
            'pay_later_sales': float(pay_later_sales),
            'total_sales': float(total_sales),
            'cash_refunds': float(cash_refunds),
            'cash_in': float(tx_in),
            'cash_out': float(tx_out),
            'expected_closing_cash': float(expected_cash),
            'actual_closing_cash': float(actual_cash) if actual_cash is not None else None,
            'variance': float(variance) if variance is not None else None,
            'cash_orders_count': cash_orders_count,
            'total_bills': len(base_order_ids),
        }
