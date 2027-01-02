import csv
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum, Count, F, Q
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response

from exidash_backend.pagination import AdminPagination
from users.models import User
from orders.models import Order, OrderItem, PayLaterLedger, OrderPayment, CustomerReturnExchange
from catalog.models import Product
from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement
from warehouse.models import Store
from core.models import (
    InboundTransportExpense,
    ExpenseCategory,
    StoreExpense,
    RecurringExpenseProfile,
    MonthlyAccountReconciliation,
    CashBankTransfer,
    StaffPayrollEntry,
)
from core.accounting_services import (
    build_month_end_checklist,
    build_monthly_passbook,
    get_month_bounds,
    summarize_transfers,
    sync_store_expense_to_shift,
    sync_transfer_to_shift,
)
from core.accounting_services.passbook import (
    ONLINE_ORDER_PAYMENT_KEYS,
    SAFE_EXPENSE_MODES,
    allocate_amount_for_channel,
    compute_opening_safe_balance,
    expense_channel_weight,
)
from core.accounting_services.shifts import (
    remove_expense_shift_tx,
    remove_transfer_shift_tx,
    remove_transport_shift_tx,
    sync_transport_expense_to_shift,
)
from core.utils.audit import record_audit_log
from core.utils.security import sanitize_csv_row
from core.admin_serializers import (
    AdminTransportExpenseSerializer,
    CashBankTransferSerializer,
    ExpenseCategorySerializer,
    MonthlyAccountReconciliationSerializer,
    RecurringExpenseProfileSerializer,
    StaffPayrollEntrySerializer,
    StoreExpenseSerializer,
)
from core.permissions import (
    IsSuperAdminOrAdmin,
    IsManagerOrAdmin,
    IsEmployeeOrManager,
    IsPosCashierOrAdmin,
    IsAccountantOrAdmin,
    IsFinanceOrInventoryOrManager,
    IsAccountantOrPosCashierReadOnly,
)
from core.utils.dates import parse_indian_date
from core.utils.numbers import safe_decimal
from core.utils.stores import resolve_authorized_store_id, is_global_admin


class AdminTransportExpenseViewSet(viewsets.ModelViewSet):
    """
    CRUD ViewSet for store vehicle freight and inward transport expenses.
    Allows dark store managers and admins to record, filter, inspect, and export
    monthly logistics and transportation expenditure.
    """
    permission_classes = [IsFinanceOrInventoryOrManager]
    serializer_class = AdminTransportExpenseSerializer
    pagination_class = AdminPagination
    queryset = InboundTransportExpense.objects.all().select_related('store', 'created_by').order_by('-trip_date', '-created_at')

    def get_queryset(self):
        qs = super().get_queryset()
        from rest_framework.exceptions import PermissionDenied
        store_id, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if store_id:
            qs = qs.filter(store_id=store_id)

        time_filter = self.request.query_params.get('filter')
        start_date_str = self.request.query_params.get('start_date')
        end_date_str = self.request.query_params.get('end_date')

        local_now = timezone.localtime(timezone.now())
        if time_filter == 'today':
            qs = qs.filter(trip_date=local_now.date())
        elif time_filter == 'week':
            qs = qs.filter(trip_date__gte=(local_now - timedelta(days=7)).date())
        elif time_filter == 'month':
            qs = qs.filter(trip_date__gte=(local_now - timedelta(days=30)).date())
        elif time_filter == 'custom':
            d_start = parse_indian_date(start_date_str.strip()) if start_date_str else None
            d_end = parse_indian_date(end_date_str.strip()) if end_date_str else None
            if d_start and d_end and d_start > d_end:
                d_start, d_end = d_end, d_start
            if d_start:
                qs = qs.filter(trip_date__gte=d_start)
            if d_end:
                qs = qs.filter(trip_date__lte=d_end)

        search = self.request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(vehicle_type__icontains=search) |
                Q(vehicle_number__icontains=search) |
                Q(driver_name__icontains=search) |
                Q(driver_phone__icontains=search) |
                Q(notes__icontains=search) |
                Q(receipt_number__icontains=search)
            )

        payment_mode = self.request.query_params.get('payment_mode')
        if payment_mode:
            qs = qs.filter(payment_mode=payment_mode)

        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        sid, err = resolve_authorized_store_id(self.request)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None

        tdate = serializer.validated_data.get('trip_date')
        if tdate:
            _ensure_month_unlocked(store, tdate.strftime('%Y-%m'), "record transport expenses")

        user = self.request.user if getattr(self.request.user, 'is_authenticated', False) else None
        exp = serializer.save(store=store, created_by=user)
        sync_transport_expense_to_shift(exp, user=user)

    def perform_update(self, serializer):
        instance = self.get_object()
        if instance.trip_date:
            _ensure_month_unlocked(instance.store, instance.trip_date.strftime('%Y-%m'), "edit transport expenses")
        new_date = serializer.validated_data.get('trip_date') or instance.trip_date
        if new_date and new_date.strftime('%Y-%m') != (instance.trip_date.strftime('%Y-%m') if instance.trip_date else ''):
            _ensure_month_unlocked(instance.store, new_date.strftime('%Y-%m'), "move transport expenses into a locked month")
        exp = serializer.save()
        sync_transport_expense_to_shift(exp, user=self.request.user)

    def perform_destroy(self, instance):
        if instance.trip_date:
            _ensure_month_unlocked(instance.store, instance.trip_date.strftime('%Y-%m'), "delete transport expenses")
        remove_transport_shift_tx(instance)
        instance.delete()

    @action(detail=False, methods=['get'])
    def summary(self, request):
        qs = self.get_queryset()
        agg = qs.aggregate(
            total_amount=Sum('amount'),
            total_trips=Count('id')
        )
        total_amount = float(agg['total_amount'] or 0)
        total_trips = int(agg['total_trips'] or 0)
        avg_cost = round(total_amount / total_trips, 2) if total_trips > 0 else 0.0

        mode_stats = list(qs.values('payment_mode').annotate(
            total=Sum('amount'),
            count=Count('id')
        ).order_by('-total'))

        return Response({
            'total_amount': total_amount,
            'total_trips': total_trips,
            'avg_cost': avg_cost,
            'payment_modes': mode_stats,
        })

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        qs = self.get_queryset()
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        filename = f"transport_expenses_{timezone.now().strftime('%Y%m%d_%H%M%S')}.csv"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        response.write('\ufeff')

        writer = csv.writer(response)
        writer.writerow([
            'ID',
            'Trip Date',
            'Store',
            'Amount (INR)',
            'Payment Mode',
            'Vehicle Type',
            'Vehicle Number',
            'Driver Name',
            'Driver Phone',
            'Receipt / Waybill Number',
            'Purpose / Notes',
            'Recorded By',
            'Created At'
        ])

        for exp in qs:
            writer.writerow(sanitize_csv_row([
                exp.id,
                exp.trip_date.strftime('%Y-%m-%d') if exp.trip_date else '',
                exp.store.name if exp.store else '',
                str(exp.amount),
                exp.get_payment_mode_display(),
                exp.vehicle_type or '',
                exp.vehicle_number or '',
                exp.driver_name or '',
                exp.driver_phone or '',
                exp.receipt_number or '',
                exp.notes or '',
                exp.created_by.name or exp.created_by.phone if exp.created_by else 'System',
                timezone.localtime(exp.created_at).strftime('%Y-%m-%d %H:%M') if exp.created_at else ''
            ]))

        return response


class AdminExpenseCategoryViewSet(viewsets.ModelViewSet):
    """
    CRUD ViewSet for OpEx Categories.
    Admins can view default system categories and create/edit custom dynamic categories.
    """
    permission_classes = [IsAccountantOrAdmin]
    serializer_class = ExpenseCategorySerializer
    queryset = ExpenseCategory.objects.all().order_by('-is_system_default', 'name')
    pagination_class = None

    def get_queryset(self):
        from core.utils.tenant_scope import filter_queryset_by_tenant
        qs = filter_queryset_by_tenant(
            super().get_queryset().annotate(
                expenses_count=Count('expenses', distinct=True),
                recurring_count=Count('recurringexpenseprofile', distinct=True),
            ),
            self.request,
            allow_null_defaults=True,
        )
        active_only = self.request.query_params.get('active_only')
        if active_only == 'true':
            qs = qs.filter(is_active=True)
        return qs

    def perform_create(self, serializer):
        import re
        from core.utils.tenant_scope import resolve_create_tenant
        tenant = resolve_create_tenant(self.request)
        code = str(serializer.validated_data.get('code') or '').strip().upper()
        if not code:
            raw_name = str(serializer.validated_data.get('name') or 'CUSTOM').strip().upper()
            code = re.sub(r'[^A-Z0-9]+', '_', raw_name).strip('_')[:40] or 'CUSTOM'
            base = code
            n = 1
            while ExpenseCategory.objects.filter(tenant=tenant, code=code).exists():
                n += 1
                code = f"{base[:36]}_{n}"
        serializer.save(tenant=tenant, code=code)

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        if serializer.instance.is_system_default and not is_global_admin(self.request.user):
            raise PermissionDenied('System default expense categories cannot be modified by store users.')
        serializer.save()

    def destroy(self, request, *args, **kwargs):
        cat = self.get_object()
        if cat.is_system_default:
            return Response(
                {'error': f'System category "{cat.name}" cannot be deleted. You can deactivate it instead.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        exp_cnt = StoreExpense.objects.filter(category=cat).count()
        rec_cnt = RecurringExpenseProfile.objects.filter(category=cat).count()
        if exp_cnt > 0 or rec_cnt > 0:
            return Response(
                {
                    'error': f'Cannot delete "{cat.name}" because it is linked to {exp_cnt} expense(s) and {rec_cnt} recurring template(s). Deactivate it instead.'
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)


def _ensure_month_unlocked(store, period, action_label="modify entries", channel=None):
    """Raise PermissionDenied if the matching store OR HQ Global reconciliation book is RECONCILED_LOCKED."""
    if not period:
        return
    from rest_framework.exceptions import PermissionDenied
    qs = MonthlyAccountReconciliation.objects.filter(period=period, status='RECONCILED_LOCKED')
    if store is None:
        qs = qs.filter(store__isnull=True)
    else:
        qs = qs.filter(Q(store=store) | Q(store__isnull=True))
    ch = (channel or '').upper().strip()
    if ch in ('ONLINE', 'POS'):
        qs = qs.filter(channel__in=['CONSOLIDATED', ch])
    if qs.exists():
        raise PermissionDenied(detail=f"Month {period} is locked by audit. Unlock it first before you {action_label}.")


class AdminStoreExpenseViewSet(viewsets.ModelViewSet):
    """
    CRUD ViewSet for Store Operating Expenses (Room Rent, Electricity, Vehicles/Fleet, etc.).
    Supports filtering by store, billing period, category, payment status, and search.
    """
    permission_classes = [IsAccountantOrAdmin]
    serializer_class = StoreExpenseSerializer
    pagination_class = AdminPagination
    queryset = StoreExpense.objects.all().select_related('store', 'category', 'created_by').order_by('-expense_date', '-created_at')

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = super().get_queryset()
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid) if not is_global_admin(self.request.user) else qs.filter(Q(store_id=sid) | Q(store__isnull=True))

        billing_period = self.request.query_params.get('billing_period') or self.request.query_params.get('period')
        if billing_period:
            qs = qs.filter(billing_period=billing_period)

        category_id = self.request.query_params.get('category') or self.request.query_params.get('category_id')
        if category_id and str(category_id).strip().isdigit():
            qs = qs.filter(category_id=int(category_id))

        category_code = self.request.query_params.get('category_code')
        if category_code:
            qs = qs.filter(category__code=category_code)

        payment_status = self.request.query_params.get('payment_status')
        if payment_status:
            qs = qs.filter(payment_status=payment_status)

        payment_mode = self.request.query_params.get('payment_mode')
        if payment_mode:
            qs = qs.filter(payment_mode=payment_mode)

        channel_param = self.request.query_params.get('channel')
        if channel_param and channel_param.upper() in ('SHARED', 'ONLINE', 'POS'):
            qs = qs.filter(channel=channel_param.upper())

        vehicle_number = self.request.query_params.get('vehicle_number')
        if vehicle_number:
            qs = qs.filter(vehicle_number__icontains=vehicle_number)

        time_filter = self.request.query_params.get('filter')
        start_date_str = self.request.query_params.get('start_date')
        end_date_str = self.request.query_params.get('end_date')

        local_now = timezone.localtime(timezone.now())
        if time_filter == 'today':
            qs = qs.filter(expense_date=local_now.date())
        elif time_filter == 'week':
            qs = qs.filter(expense_date__gte=(local_now - timedelta(days=7)).date())
        elif time_filter == 'month':
            current_period = local_now.strftime('%Y-%m')
            qs = qs.filter(Q(billing_period=current_period) | Q(expense_date__gte=(local_now - timedelta(days=30)).date()))
        elif time_filter == 'custom':
            d_start = parse_indian_date(start_date_str.strip()) if start_date_str else None
            d_end = parse_indian_date(end_date_str.strip()) if end_date_str else None
            if d_start and d_end and d_start > d_end:
                d_start, d_end = d_end, d_start
            if d_start:
                qs = qs.filter(expense_date__gte=d_start)
            if d_end:
                qs = qs.filter(expense_date__lte=d_end)

        search = self.request.query_params.get('search', '').strip()
        if search:
            qs = qs.filter(
                Q(title__icontains=search) |
                Q(payee_name__icontains=search) |
                Q(vehicle_number__icontains=search) |
                Q(bill_number__icontains=search) |
                Q(notes__icontains=search)
            )

        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None

        exp_date = serializer.validated_data.get('expense_date') or timezone.localtime(timezone.now()).date()
        period = serializer.validated_data.get('billing_period') or exp_date.strftime('%Y-%m')
        _ensure_month_unlocked(store, period, "record expenses", channel=serializer.validated_data.get('channel'))

        user = self.request.user if getattr(self.request.user, 'is_authenticated', False) else None
        expense = serializer.save(store=store, created_by=user)
        sync_store_expense_to_shift(expense, user=user)

    def perform_update(self, serializer):
        instance = self.get_object()
        old_period = instance.billing_period or (instance.expense_date.strftime('%Y-%m') if instance.expense_date else None)
        _ensure_month_unlocked(instance.store, old_period, "edit expenses", channel=instance.channel)
        new_date = serializer.validated_data.get('expense_date') or instance.expense_date
        new_period = serializer.validated_data.get('billing_period') or (new_date.strftime('%Y-%m') if new_date else old_period)
        new_channel = serializer.validated_data.get('channel') or instance.channel
        if new_period and (new_period != old_period or new_channel != instance.channel):
            _ensure_month_unlocked(instance.store, new_period, "move expenses into a locked month", channel=new_channel)

        expense = serializer.save()
        user = self.request.user if getattr(self.request.user, 'is_authenticated', False) else None
        sync_store_expense_to_shift(expense, user=user)

    def perform_destroy(self, instance):
        period = instance.billing_period or (instance.expense_date.strftime('%Y-%m') if instance.expense_date else None)
        _ensure_month_unlocked(instance.store, period, "delete expenses", channel=instance.channel)
        remove_expense_shift_tx(instance)
        instance.delete()

    @action(detail=False, methods=['get'])
    def summary(self, request):
        qs = self.get_queryset()
        today = timezone.localtime(timezone.now()).date()
        bp = request.query_params.get('billing_period') or request.query_params.get('period')
        channel_filter = (request.query_params.get('channel') or '').upper().strip()

        # Previous month total for delta comparison
        prev_total = 0.0
        if bp and '-' in bp:
            try:
                y, m = map(int, bp.split('-'))
                prev_dt = datetime(y, m, 1) - timedelta(days=1)
                prev_period = prev_dt.strftime('%Y-%m')
                prev_qs = StoreExpense.objects.filter(billing_period=prev_period)
                sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
                if not err and sid:
                    prev_qs = prev_qs.filter(store_id=sid) if not is_global_admin(request.user) else prev_qs.filter(Q(store_id=sid) | Q(store__isnull=True))
                prev_total = float(prev_qs.aggregate(t=Sum('amount'))['t'] or 0)
            except Exception:
                prev_total = 0.0

        if channel_filter in ('ONLINE', 'POS'):
            # Re-query without strict channel equality so SHARED expense allocations are reflected accurately
            base_qs = StoreExpense.objects.all().select_related('category')
            sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
            if err:
                from rest_framework.exceptions import PermissionDenied
                raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
            if sid:
                base_qs = base_qs.filter(store_id=sid) if not is_global_admin(request.user) else base_qs.filter(Q(store_id=sid) | Q(store__isnull=True))
            if bp:
                base_qs = base_qs.filter(billing_period=bp)
            cat_id = request.query_params.get('category') or request.query_params.get('category_id')
            if cat_id and str(cat_id).strip().isdigit():
                base_qs = base_qs.filter(category_id=int(cat_id))
            pstat = request.query_params.get('payment_status')
            if pstat:
                base_qs = base_qs.filter(payment_status=pstat)
            total_amount_d = Decimal('0.00')
            total_paid_d = Decimal('0.00')
            overdue_count = 0
            overdue_amount_d = Decimal('0.00')
            pending_count = 0
            cash_paid_d = Decimal('0.00')
            bank_paid_d = Decimal('0.00')
            payroll_d = Decimal('0.00')
            total_count = 0
            cat_map = {}
            mode_map = {}
            for exp in base_qs:
                w_amt = allocate_amount_for_channel(exp.amount, exp, channel_filter)
                w_paid = allocate_amount_for_channel(exp.paid_amount, exp, channel_filter)
                if w_amt <= Decimal('0.00') and w_paid <= Decimal('0.00'):
                    continue
                total_amount_d += w_amt
                total_paid_d += w_paid
                total_count += 1
                rem_w = max(Decimal('0.00'), w_amt - w_paid)
                if exp.payment_status != 'PAID' and rem_w > 0:
                    pending_count += 1
                    if exp.due_date and exp.due_date < today:
                        overdue_count += 1
                        overdue_amount_d += rem_w
                if exp.payment_mode in ('CASH', 'CASH_DRAWER', 'STORE_SAFE', 'PETTY_CASH', 'STAFF_PAID'):
                    cash_paid_d += w_paid
                elif exp.payment_mode in ('BANK_TRANSFER', 'UPI', 'CARD', 'CHEQUE'):
                    bank_paid_d += w_paid
                if exp.category_id and exp.category.code == 'STAFF_PAYROLL':
                    payroll_d += w_amt
                ck = exp.category_id or 0
                if ck not in cat_map:
                    cat_map[ck] = {
                        'category__id': exp.category_id,
                        'category__name': exp.category.name if exp.category_id else 'Uncategorized',
                        'category__code': exp.category.code if exp.category_id else 'OTHER',
                        'category__icon_name': exp.category.icon_name if exp.category_id else 'FileText',
                        'category__color_code': exp.category.color_code if exp.category_id else 'slate',
                        'total': Decimal('0.00'),
                        'paid': Decimal('0.00'),
                        'count': 0,
                    }
                cat_map[ck]['total'] += w_amt
                cat_map[ck]['paid'] += w_paid
                cat_map[ck]['count'] += 1
                mk = exp.payment_mode or 'OTHER'
                if mk not in mode_map:
                    mode_map[mk] = {'payment_mode': mk, 'total': Decimal('0.00'), 'count': 0}
                mode_map[mk]['total'] += w_amt
                mode_map[mk]['count'] += 1
            by_category = sorted(
                [{**v, 'total': float(v['total']), 'paid': float(v['paid'])} for v in cat_map.values()],
                key=lambda x: -x['total'],
            )
            by_mode = sorted(
                [{**v, 'total': float(v['total'])} for v in mode_map.values()],
                key=lambda x: -x['total'],
            )
            t_amt_f = float(total_amount_d)
            delta_pct = round(((t_amt_f - prev_total) / prev_total) * 100, 1) if prev_total > 0 else None
            return Response({
                'total_amount': t_amt_f,
                'total_paid': float(total_paid_d),
                'total_pending': float(max(Decimal('0.00'), total_amount_d - total_paid_d)),
                'total_count': total_count,
                'pending_count': pending_count,
                'overdue_count': overdue_count,
                'overdue_amount': float(overdue_amount_d),
                'cash_paid_total': float(cash_paid_d),
                'bank_paid_total': float(bank_paid_d),
                'staff_payroll_total': float(payroll_d),
                'previous_month_total': prev_total,
                'delta_pct': delta_pct,
                'by_category': by_category,
                'by_mode': by_mode,
            })

        agg = qs.aggregate(
            total_amount=Sum('amount'),
            total_paid=Sum('paid_amount'),
            total_count=Count('id')
        )
        total_amount = float(agg['total_amount'] or 0)
        total_paid = float(agg['total_paid'] or 0)
        total_pending = max(0.0, round(total_amount - total_paid, 2))
        total_count = int(agg['total_count'] or 0)

        unpaid_qs = qs.exclude(payment_status='PAID')
        pending_count = unpaid_qs.count()
        overdue_qs = unpaid_qs.filter(due_date__lt=today)
        overdue_count = overdue_qs.count()
        overdue_agg = overdue_qs.aggregate(a=Sum('amount'), p=Sum('paid_amount'))
        overdue_amount = max(0.0, round(float(overdue_agg['a'] or 0) - float(overdue_agg['p'] or 0), 2))
        cash_paid_total = float(qs.filter(payment_mode__in=['CASH', 'CASH_DRAWER', 'STORE_SAFE', 'PETTY_CASH', 'STAFF_PAID']).aggregate(p=Sum('paid_amount'))['p'] or 0)
        bank_paid_total = float(qs.filter(payment_mode__in=['BANK_TRANSFER', 'UPI', 'CARD', 'CHEQUE']).aggregate(p=Sum('paid_amount'))['p'] or 0)
        staff_payroll_total = float(qs.filter(category__code='STAFF_PAYROLL').aggregate(a=Sum('amount'))['a'] or 0)
        delta_pct = round(((total_amount - prev_total) / prev_total) * 100, 1) if prev_total > 0 else None

        # By category breakdown
        by_category = list(qs.values(
            'category__id', 'category__name', 'category__code', 'category__icon_name', 'category__color_code'
        ).annotate(
            total=Sum('amount'),
            paid=Sum('paid_amount'),
            count=Count('id')
        ).order_by('-total'))

        # By payment mode
        by_mode = list(qs.values('payment_mode').annotate(
            total=Sum('amount'),
            count=Count('id')
        ).order_by('-total'))

        return Response({
            'total_amount': total_amount,
            'total_paid': total_paid,
            'total_pending': total_pending,
            'total_count': total_count,
            'pending_count': pending_count,
            'overdue_count': overdue_count,
            'overdue_amount': overdue_amount,
            'cash_paid_total': cash_paid_total,
            'bank_paid_total': bank_paid_total,
            'staff_payroll_total': staff_payroll_total,
            'previous_month_total': prev_total,
            'delta_pct': delta_pct,
            'by_category': by_category,
            'by_mode': by_mode,
        })

    @action(detail=True, methods=['post'])
    def mark_paid(self, request, pk=None):
        expense = self.get_object()
        period = expense.billing_period or (expense.expense_date.strftime('%Y-%m') if expense.expense_date else None)
        _ensure_month_unlocked(expense.store, period, "mark expenses paid", channel=expense.channel)
        expense.payment_status = 'PAID'
        expense.paid_amount = expense.amount
        expense.paid_date = timezone.localtime(timezone.now()).date()
        expense.save()
        sync_store_expense_to_shift(expense, user=request.user)
        return Response(StoreExpenseSerializer(expense, context={'request': request}).data)

    @action(detail=True, methods=['post'], url_path='record_payment')
    def record_payment(self, request, pk=None):
        expense = self.get_object()
        period = expense.billing_period or (expense.expense_date.strftime('%Y-%m') if expense.expense_date else None)
        _ensure_month_unlocked(expense.store, period, "record expense payments", channel=expense.channel)

        raw_amount = request.data.get('amount')
        pay_mode = str(request.data.get('payment_mode') or expense.payment_mode or 'BANK_TRANSFER').strip()
        notes = str(request.data.get('notes') or '').strip()

        pay_amount = safe_decimal(raw_amount, Decimal('0.00'))
        if pay_amount <= Decimal('0.00'):
            return Response({'error': 'Payment amount must be greater than 0.'}, status=status.HTTP_400_BAD_REQUEST)

        remaining = max(Decimal('0.00'), (expense.amount or Decimal('0.00')) - (expense.paid_amount or Decimal('0.00')))
        if pay_amount > remaining:
            return Response(
                {'error': f'Payment (₹{pay_amount}) cannot exceed remaining due of ₹{remaining}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            exp = StoreExpense.objects.select_for_update().get(pk=expense.pk)
            exp.paid_amount = (exp.paid_amount or Decimal('0.00')) + pay_amount
            exp.payment_mode = pay_mode
            exp.paid_date = timezone.localtime(timezone.now()).date()
            exp.payment_status = 'PAID' if exp.paid_amount >= exp.amount else 'PARTIAL'
            if notes:
                exp.notes = f"{exp.notes}\nPaid ₹{pay_amount} ({pay_mode}): {notes}".strip() if exp.notes else f"Paid ₹{pay_amount} ({pay_mode}): {notes}"
            exp.save()
            sync_store_expense_to_shift(exp, user=request.user)

        return Response(StoreExpenseSerializer(exp, context={'request': request}).data)

    @action(detail=False, methods=['get'], url_path='export_csv')
    def export_csv(self, request):
        qs = self.get_queryset()
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        bp = request.query_params.get('billing_period') or 'all'
        response['Content-Disposition'] = f'attachment; filename="store_expenses_{bp}.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'ID', 'Billing Period', 'Expense Date', 'Due Date', 'Paid Date', 'Store',
            'Channel', 'Online Split %', 'Category', 'Title', 'Bill #', 'Payee',
            'Vehicle #', 'Amount', 'Paid Amount', 'Pending', 'Status', 'Payment Mode',
            'Recorded By', 'Notes',
        ])
        for e in qs:
            pending = max(Decimal('0.00'), (e.amount or Decimal('0.00')) - (e.paid_amount or Decimal('0.00')))
            writer.writerow(sanitize_csv_row([
                e.id, e.billing_period,
                e.expense_date.isoformat() if e.expense_date else '',
                e.due_date.isoformat() if e.due_date else '',
                e.paid_date.isoformat() if e.paid_date else '',
                e.store.name if e.store else 'HQ Global',
                e.channel, e.online_split_pct,
                e.category.name if e.category else '',
                e.title, e.bill_number or '', e.payee_name or '', e.vehicle_number or '',
                f"{e.amount:.2f}", f"{e.paid_amount:.2f}", f"{pending:.2f}",
                e.payment_status, e.payment_mode,
                (e.created_by.name or e.created_by.phone) if e.created_by else 'System',
                (e.notes or '').replace('\n', ' '),
            ]))
        return response


class AdminRecurringExpenseProfileViewSet(viewsets.ModelViewSet):
    """
    Templates for fixed recurring monthly expenses (Room rent, vehicle EMIs, etc.)
    """
    permission_classes = [IsAccountantOrAdmin]
    serializer_class = RecurringExpenseProfileSerializer
    queryset = RecurringExpenseProfile.objects.all().select_related('store', 'category')
    pagination_class = None

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = super().get_queryset()
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid) if not is_global_admin(self.request.user) else qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        req_store = serializer.validated_data.get('store')
        sid, err = resolve_authorized_store_id(
            self.request,
            raw_store_id=req_store.id if req_store else None,
            allow_global_for_admin=True,
            allow_mega_cross_store=True,
        )
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else req_store
        serializer.save(store=store)

    @action(detail=False, methods=['post'])
    def generate_monthly_expenses(self, request):
        """
        1-Click generator: Instantiates active recurring profiles into StoreExpense
        for the given billing_period (default current month).
        """
        local_now = timezone.localtime(timezone.now())
        billing_period = request.data.get('billing_period') or local_now.strftime('%Y-%m')
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err
        target_store = Store.objects.filter(id=store_id).first() if store_id else None
        _ensure_month_unlocked(target_store, billing_period, "generate recurring expenses")

        profiles = RecurringExpenseProfile.objects.filter(is_active=True)
        if store_id:
            profiles = profiles.filter(store_id=store_id) if not is_global_admin(request.user) else profiles.filter(Q(store_id=store_id) | Q(store__isnull=True))

        created_expenses = []
        user = request.user if getattr(request.user, 'is_authenticated', False) else None

        for prof in profiles:
            existing = StoreExpense.objects.filter(
                store=prof.store,
                category=prof.category,
                billing_period=billing_period,
                title__iexact=prof.title
            ).first()

            if not existing:
                try:
                    year, month = map(int, billing_period.split('-'))
                    day = min(prof.due_day_of_month, 28)
                    due_date = datetime(year, month, day).date()
                except Exception:
                    due_date = local_now.date()

                expense = StoreExpense.objects.create(
                    store=prof.store,
                    channel=prof.channel or 'SHARED',
                    online_split_pct=prof.online_split_pct if prof.online_split_pct is not None else Decimal('50.00'),
                    category=prof.category,
                    title=prof.title,
                    amount=prof.default_amount,
                    billing_period=billing_period,
                    expense_date=due_date,
                    due_date=due_date,
                    payment_status='PENDING',
                    payment_mode=prof.payment_mode or 'BANK_TRANSFER',
                    paid_amount=Decimal('0.00'),
                    payee_name=prof.payee_name,
                    vehicle_number=prof.vehicle_number,
                    notes=f"Auto-generated from recurring template '{prof.title}' for {billing_period}",
                    created_by=user
                )
                created_expenses.append(expense)

        return Response({
            'success': True,
            'billing_period': billing_period,
            'generated_count': len(created_expenses),
            'message': f"Generated {len(created_expenses)} recurring expenses for {billing_period}."
        })


class AdminMonthlyAccountReconciliationViewSet(viewsets.ModelViewSet):
    """
    Accountant System: Monthly Cashbook & Financial Balance Reconciliation.
    Direct CRUD writes are disabled so month-end locking/unlocking and physical counts
    always flow through guarded audit actions.
    """
    permission_classes = [IsAccountantOrAdmin]
    serializer_class = MonthlyAccountReconciliationSerializer
    queryset = MonthlyAccountReconciliation.objects.all().select_related('store', 'audited_by').order_by('-period')
    pagination_class = AdminPagination

    def create(self, request, *args, **kwargs):
        return Response({'error': 'Use get_or_create_period action to initialize a reconciliation month.'}, status=status.HTTP_403_FORBIDDEN)

    def update(self, request, *args, **kwargs):
        return Response({'error': 'Direct updates are disabled. Use save_physical_counts, sync_balances, lock_month, or unlock_month.'}, status=status.HTTP_403_FORBIDDEN)

    def partial_update(self, request, *args, **kwargs):
        return Response({'error': 'Direct updates are disabled. Use save_physical_counts, sync_balances, lock_month, or unlock_month.'}, status=status.HTTP_403_FORBIDDEN)

    def destroy(self, request, *args, **kwargs):
        return Response({'error': 'Reconciliation audit records cannot be deleted.'}, status=status.HTTP_403_FORBIDDEN)

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = super().get_queryset()
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid)
        period = self.request.query_params.get('period')
        if period:
            qs = qs.filter(period=period)
        channel = self.request.query_params.get('channel')
        if channel and channel.upper() in ('CONSOLIDATED', 'ONLINE', 'POS'):
            qs = qs.filter(channel=channel.upper())
        return qs

    @action(detail=False, methods=['get', 'post'])
    def get_or_create_period(self, request):
        local_now = timezone.localtime(timezone.now())
        period = (request.data.get('period') if request.method == 'POST' else None) or request.query_params.get('period') or local_now.strftime('%Y-%m')
        try:
            get_month_bounds(period)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        raw_channel = (request.data.get('channel') if request.method == 'POST' else None) or request.query_params.get('channel') or 'CONSOLIDATED'
        channel = str(raw_channel).upper().strip()
        if channel not in ('CONSOLIDATED', 'ONLINE', 'POS'):
            channel = 'CONSOLIDATED'
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err
        store = Store.objects.filter(id=store_id).first() if store_id else None

        with transaction.atomic():
            if store is None:
                recon = MonthlyAccountReconciliation.objects.filter(store__isnull=True, period=period, channel=channel).order_by('id').first()
                created = recon is None
                if created:
                    recon = MonthlyAccountReconciliation.objects.create(store=None, period=period, channel=channel)
            else:
                recon, created = MonthlyAccountReconciliation.objects.get_or_create(
                    store=store,
                    period=period,
                    channel=channel,
                )

        if created:
            try:
                y, m = map(int, period.split('-'))
                prev_month_date = datetime(y, m, 1) - timedelta(days=1)
                prev_period = prev_month_date.strftime('%Y-%m')
                prev_recon = MonthlyAccountReconciliation.objects.filter(store=store, period=prev_period, channel=channel).first()
                if prev_recon:
                    recon.opening_cash_drawer = prev_recon.actual_closing_cash if prev_recon.actual_closing_cash is not None else (prev_recon.expected_closing_cash or Decimal('0.00'))
                    recon.opening_bank_balance = prev_recon.actual_closing_bank if prev_recon.actual_closing_bank is not None else (prev_recon.expected_closing_bank or Decimal('0.00'))
                    recon.opening_total_balance = (recon.opening_cash_drawer or Decimal('0.00')) + (recon.opening_bank_balance or Decimal('0.00'))
                    recon.save()
            except Exception:
                pass

        if recon.status != 'RECONCILED_LOCKED':
            self._calculate_live_figures(recon)
            recon.refresh_from_db()
        return Response(MonthlyAccountReconciliationSerializer(recon, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def sync_balances(self, request, pk=None):
        recon = self.get_object()
        if recon.status == 'RECONCILED_LOCKED':
            return Response(
                {'error': 'This month is locked by audit. Unlock it first to recalculate live figures.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        self._calculate_live_figures(recon)
        recon.refresh_from_db()
        return Response(MonthlyAccountReconciliationSerializer(recon, context={'request': request}).data)

    def _apply_counts_payload(self, recon, data):
        """Apply optional opening, other deposits, physical closing, and notes fields without overwriting omitted counts."""
        if 'opening_cash_drawer' in data and data.get('opening_cash_drawer') not in (None, ''):
            recon.opening_cash_drawer = safe_decimal(data.get('opening_cash_drawer'), Decimal('0.00'))
        if 'opening_bank_balance' in data and data.get('opening_bank_balance') not in (None, ''):
            recon.opening_bank_balance = safe_decimal(data.get('opening_bank_balance'), Decimal('0.00'))
        recon.opening_total_balance = (recon.opening_cash_drawer or Decimal('0.00')) + (recon.opening_bank_balance or Decimal('0.00'))

        if 'inflow_other_cash' in data and data.get('inflow_other_cash') not in (None, ''):
            recon.inflow_other_cash = safe_decimal(data.get('inflow_other_cash'), Decimal('0.00'))
        if 'inflow_other_bank' in data and data.get('inflow_other_bank') not in (None, ''):
            recon.inflow_other_bank = safe_decimal(data.get('inflow_other_bank'), Decimal('0.00'))
        recon.inflow_other_deposits = (recon.inflow_other_cash or Decimal('0.00')) + (recon.inflow_other_bank or Decimal('0.00'))

        if 'actual_closing_cash' in data:
            val = data.get('actual_closing_cash')
            recon.actual_closing_cash = None if val in (None, '') else safe_decimal(val, Decimal('0.00'))

        if 'actual_closing_bank' in data:
            val = data.get('actual_closing_bank')
            recon.actual_closing_bank = None if val in (None, '') else safe_decimal(val, Decimal('0.00'))

        notes = data.get('audit_notes') if 'audit_notes' in data else data.get('notes')
        if notes is not None:
            recon.audit_notes = notes

    @action(detail=True, methods=['post'])
    def save_physical_counts(self, request, pk=None):
        recon = self.get_object()
        if recon.status == 'RECONCILED_LOCKED':
            return Response({'error': 'This month is already locked by accountant audit.'}, status=status.HTTP_400_BAD_REQUEST)

        self._apply_counts_payload(recon, request.data)
        self._calculate_live_figures(recon)
        recon.refresh_from_db()
        return Response(MonthlyAccountReconciliationSerializer(recon, context={'request': request}).data)

    @action(detail=True, methods=['post'], permission_classes=[IsSuperAdminOrAdmin])
    def lock_month(self, request, pk=None):
        recon = self.get_object()
        if recon.status == 'RECONCILED_LOCKED':
            return Response({'error': 'This month is already locked by accountant audit.'}, status=status.HTTP_400_BAD_REQUEST)

        self._apply_counts_payload(recon, request.data)
        if recon.actual_closing_cash is None or recon.actual_closing_bank is None:
            return Response(
                {'error': 'Please enter both Actual Physical Cash Counted and Actual Bank Statement Balance before locking the month-end audit.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        self._calculate_live_figures(recon)
        recon.status = 'RECONCILED_LOCKED'
        recon.audited_by = request.user if getattr(request.user, 'is_authenticated', False) else None
        recon.audited_at = timezone.now()
        recon.save()
        record_audit_log(
            action='MONTH_RECON_LOCK',
            summary=f'Locked monthly reconciliation {recon.period} ({recon.channel})',
            request=request,
            store=recon.store,
            target_model='MonthlyAccountReconciliation',
            target_id=str(recon.id),
            changes={
                'period': recon.period,
                'channel': recon.channel,
                'actual_closing_cash': float(recon.actual_closing_cash or 0),
                'actual_closing_bank': float(recon.actual_closing_bank or 0),
                'total_variance': float(recon.total_variance or 0),
            },
        )
        return Response(MonthlyAccountReconciliationSerializer(recon, context={'request': request}).data)

    @action(detail=True, methods=['post'], permission_classes=[IsSuperAdminOrAdmin])
    def unlock_month(self, request, pk=None):
        recon = self.get_object()
        if recon.status != 'RECONCILED_LOCKED':
            return Response({'error': 'This month is not locked.'}, status=status.HTTP_400_BAD_REQUEST)

        recon.status = 'DRAFT_OPEN'
        recon.audited_by = None
        recon.audited_at = None
        # Reset premature zero-only counts back to uncounted pending when unlocking
        if (
            recon.actual_closing_cash == Decimal('0.00')
            and recon.actual_closing_bank == Decimal('0.00')
            and (
                (recon.expected_closing_cash or Decimal('0.00')) != Decimal('0.00')
                or (recon.expected_closing_bank or Decimal('0.00')) != Decimal('0.00')
            )
        ):
            recon.actual_closing_cash = None
            recon.actual_closing_bank = None
            recon.actual_total_closing = None
            recon.cash_variance = None
            recon.bank_variance = None
            recon.total_variance = None
        recon.save()
        self._calculate_live_figures(recon)
        recon.refresh_from_db()
        record_audit_log(
            action='MONTH_RECON_UNLOCK',
            summary=f'Unlocked monthly reconciliation {recon.period} ({recon.channel})',
            request=request,
            store=recon.store,
            target_model='MonthlyAccountReconciliation',
            target_id=str(recon.id),
            changes={'period': recon.period, 'channel': recon.channel},
        )
        return Response(MonthlyAccountReconciliationSerializer(recon, context={'request': request}).data)

    @action(detail=True, methods=['get'])
    def passbook(self, request, pk=None):
        """Return chronological Cashbook & Bankbook ledger with running balances for the month."""
        recon = self.get_object()
        mode = request.query_params.get('mode', 'ALL')
        return Response(build_monthly_passbook(recon, mode_filter=mode))

    @action(detail=True, methods=['get'])
    def checklist(self, request, pk=None):
        """Return pre-lock month-end operational readiness checklist."""
        recon = self.get_object()
        return Response(build_month_end_checklist(recon))

    @action(detail=True, methods=['get'])
    def export_excel(self, request, pk=None):
        """ Generates and downloads a complete Excel audit spreadsheet for the month """
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from django.http import HttpResponse

        recon = self.get_object()
        if recon.status != 'RECONCILED_LOCKED':
            self._calculate_live_figures(recon)
            recon.refresh_from_db()

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = f"Audit {recon.period}"

        # Setup styling
        navy_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
        title_font = Font(name="Calibri", size=16, bold=True, color="FFFFFF")
        section_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
        section_font = Font(name="Calibri", size=12, bold=True, color="0F172A")

        # Title Block
        ws.merge_cells('A1:D1')
        ws['A1'] = f"FinovaPOS — Monthly Financial Audit & Reconciliation ({recon.period})"
        ws['A1'].font = title_font
        ws['A1'].fill = navy_fill
        ws['A1'].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 40

        store_name = recon.store.name if recon.store else "Central HQ Combined"
        ws['A2'] = f"Store: {store_name} | Period: {recon.period} | Status: {recon.get_status_display()}"
        ws['A2'].font = Font(name="Calibri", size=10, italic=True)

        row = 4
        def write_section(title):
            nonlocal row
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
            cell = ws.cell(row=row, column=1, value=title)
            cell.font = section_font
            cell.fill = section_fill
            row += 1

        def write_row(label, value, is_bold=False, font_color=None):
            nonlocal row
            ws.cell(row=row, column=1, value=label).font = Font(bold=is_bold)
            if value is None:
                val_cell = ws.cell(row=row, column=3, value="Pending")
                val_cell.font = Font(bold=is_bold, italic=True, color=font_color or "64748B")
            else:
                val_cell = ws.cell(row=row, column=3, value=float(value))
                val_cell.number_format = '₹#,##0.00'
                val_cell.font = Font(bold=is_bold, color=font_color) if font_color else Font(bold=is_bold)
            row += 1

        # 1. Opening Balances
        write_section("1. MONTH OPENING BALANCES (1st of Month)")
        write_row("Cash Drawer Opening (In Hand)", recon.opening_cash_drawer)
        write_row("Bank Current Account Opening", recon.opening_bank_balance)
        write_row("TOTAL OPENING LIQUIDITY", recon.opening_total_balance, is_bold=True)
        row += 1

        # 2. Inflows
        write_section("2. MONTH CASH & ONLINE INFLOWS (+)")
        write_row("Orders Cash on Delivery (COD)", recon.inflow_orders_cash)
        write_row("Online Orders (UPI / Card / NetBanking)", recon.inflow_orders_online)
        write_row("Customer Credit Recoveries Collected", recon.inflow_pay_later_recovery)
        write_row("Other Cash Deposits / Capital Added (Drawer)", recon.inflow_other_cash)
        write_row("Other Bank Deposits / Capital Added (Bank)", recon.inflow_other_bank)
        write_row("TOTAL MONTHLY INFLOWS", recon.total_inflows, is_bold=True, font_color="166534")
        row += 1

        # 3. Outflows
        write_section("3. STEP-BY-STEP DEDUCTIONS & OUTFLOWS (-)")
        write_row("Store Room Rent", recon.outflow_room_rent)
        write_row("Electricity & Utility Bills", recon.outflow_electricity)
        write_row("Staff Wages & Payroll", recon.outflow_employee_salaries)
        write_row("Delivery Fleet & Vehicle Expenses", recon.outflow_fleet_vehicles)
        write_row("Inbound Freight & Restock Logistics", recon.outflow_inbound_freight)
        write_row("Consignment Vendor Settlements", recon.outflow_vendor_payouts)
        write_row("Petty Cash & Miscellaneous Overheads", recon.outflow_extra_expenses)
        write_row("Other Operational Overheads", recon.outflow_other_opex)
        write_row("TOTAL OPERATING EXPENSES (P&L)", recon.total_opex_outflows, is_bold=True, font_color="991B1B")
        write_row("Stock Purchases / Distributor Bills Paid", recon.outflow_stock_purchases, font_color="991B1B")
        write_row("Customer Return Refunds Paid", recon.outflow_customer_refunds, font_color="991B1B")
        write_row("TOTAL CASH & BANK OUTFLOWS", recon.total_outflows, is_bold=True, font_color="991B1B")
        write_row("Contra: Cash Drawer -> Bank Deposit", recon.transfer_cash_to_bank)
        write_row("Contra: Bank -> Cash Withdrawal", recon.transfer_bank_to_cash)
        write_row("Safe Drop / Owner Drawings", recon.outflow_owner_drawings, font_color="991B1B")
        row += 1

        # 4. Customer Credit Audit
        write_section("4. CUSTOMER CREDIT (PAY LATER) AUDIT")
        write_row("Opening Outstanding Credit", recon.opening_pay_later_outstanding)
        write_row("New Credit Granted This Month", recon.inflow_new_pay_later_given)
        write_row("Credit Recovered This Month", recon.inflow_pay_later_recovery)
        write_row("Closing Market Credit Outstanding", recon.closing_pay_later_outstanding, is_bold=True)
        row += 1

        # 5. Inventory Shrinkage Audit
        write_section("5. PHYSICAL INVENTORY AUDIT (SHRINKAGE LOSS)")
        write_row("Damaged Stock Loss", recon.inventory_damaged_loss)
        write_row("Expired Stock Loss", recon.inventory_expired_loss)
        write_row("Physical Count Shortage Loss", recon.inventory_shortage_loss)
        write_row("TOTAL INVENTORY SHRINKAGE LOSS", recon.total_inventory_shrinkage_loss, is_bold=True, font_color="991B1B")
        row += 1

        # 6. Profit & Loss Summary
        write_section("6. MONTHLY PROFIT & LOSS (P&L) STATEMENT")
        write_row("Gross Sales Revenue", recon.gross_sales_revenue)
        write_row("Less: Customer Returns", recon.total_returns_value)
        write_row("Cost of Goods Sold (COGS, Net of Returns)", recon.cost_of_goods_sold)
        write_row("Inventory Shrinkage Loss", recon.total_inventory_shrinkage_loss)
        write_row("GROSS OPERATING PROFIT", recon.gross_profit, is_bold=True)
        write_row("Total Operating Expenses (OpEx)", recon.total_opex_outflows)
        write_row("NET MONTHLY PROFIT", recon.net_profit_after_all_opex, is_bold=True, font_color="166534" if recon.net_profit_after_all_opex >= 0 else "991B1B")
        row += 1

        # 7. Physical Closing Tally & Variance
        write_section("7. PHYSICAL VERIFICATION & CLOSING VARIANCE")
        write_row("Expected Closing Cash (System)", recon.expected_closing_cash)
        write_row("Actual Physical Cash Counted", recon.actual_closing_cash, is_bold=True)
        write_row(
            "Cash Variance",
            recon.cash_variance,
            font_color="64748B" if recon.cash_variance is None else ("166534" if recon.cash_variance == 0 else "991B1B")
        )
        row += 1
        write_row("Expected Closing Bank (System)", recon.expected_closing_bank)
        write_row("Actual Bank Statement Balance", recon.actual_closing_bank, is_bold=True)
        write_row(
            "Bank Variance",
            recon.bank_variance,
            font_color="64748B" if recon.bank_variance is None else ("166534" if recon.bank_variance == 0 else "991B1B")
        )
        row += 1
        write_row(
            "TOTAL AUDIT VARIANCE",
            recon.total_variance,
            is_bold=True,
            font_color="64748B" if recon.total_variance is None else ("166534" if recon.total_variance == 0 else "991B1B")
        )
        row += 1

        # 8. Month-End Assets, Liabilities & Net Worth
        write_section("8. MONTH-END ASSETS, LIABILITIES & NET WORTH")
        write_row("Closing Stock Asset Value (Cost Price)", recon.closing_stock_asset_value)
        write_row("Closing Market Credit Receivable", recon.closing_pay_later_outstanding)
        write_row("TOTAL BUSINESS ASSETS (Cash + Bank + Stock + Credit)", recon.total_business_assets, is_bold=True, font_color="1E40AF")
        write_row("Unpaid Distributor Bills (Payable)", recon.closing_distributor_payables, font_color="991B1B")
        write_row("Unsettled Vendor Payouts (Payable)", recon.closing_vendor_payables, font_color="991B1B")
        write_row("TOTAL BUSINESS LIABILITIES", recon.total_business_liabilities, is_bold=True, font_color="991B1B")
        write_row("TRUE BUSINESS NET WORTH (Assets - Liabilities)", recon.net_business_worth, is_bold=True, font_color="166534" if recon.net_business_worth >= 0 else "991B1B")

        # Auto-adjust column widths
        ws.column_dimensions['A'].width = 42
        ws.column_dimensions['B'].width = 5
        ws.column_dimensions['C'].width = 25
        ws.column_dimensions['D'].width = 15

        response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        clean_name = str(store_name).replace(" ", "_").replace("/", "_")
        response['Content-Disposition'] = f'attachment; filename="FinovaPOS_Audit_Report_{recon.period}_{clean_name}.xlsx"'
        try:
            wb.save(response)
        finally:
            try:
                wb.close()
            except Exception:
                pass
        return response

    def _calculate_live_figures(self, recon):
        """ Computes real-time sales cash, UPI inflows, OpEx outflows, Customer Credit, Inventory Shrinkage, and Variances """
        period = recon.period
        store = recon.store
        channel = (getattr(recon, 'channel', 'CONSOLIDATED') or 'CONSOLIDATED').upper()

        y, m = map(int, period.split('-'))
        import calendar
        _, last_day = calendar.monthrange(y, m)
        start_dt = timezone.make_aware(datetime(y, m, 1, 0, 0, 0))
        end_date = datetime(y, m, last_day).date()
        next_start_dt = timezone.make_aware(
            datetime(y + 1, 1, 1, 0, 0, 0) if m == 12 else datetime(y, m + 1, 1, 0, 0, 0)
        )

        # 1. Orders Revenue & Payments (Channel-Isolated for ONLINE vs POS vs CONSOLIDATED)
        orders_q = Order.objects.filter(status='DELIVERED', created_at__gte=start_dt, created_at__lt=next_start_dt)
        if store:
            orders_q = orders_q.filter(store=store)
        if channel == 'ONLINE':
            orders_q = orders_q.filter(order_type='ONLINE')
        elif channel == 'POS':
            orders_q = orders_q.filter(order_type='OFFLINE')

        gross_sales = orders_q.aggregate(t=Sum('total_amount'))['t'] or Decimal('0.00')
        recon.gross_sales_revenue = gross_sales

        cash_inflow = Decimal('0.00')
        online_inflow = Decimal('0.00')

        # Split payments via OrderPayment
        all_payments = OrderPayment.objects.filter(order__in=orders_q)
        processed_order_ids = set()
        paid_sum_by_order = {}

        for p in all_payments:
            amt = Decimal(str(p.amount or 0))
            pm = (p.payment_method or '').upper()
            processed_order_ids.add(p.order_id)
            paid_sum_by_order[p.order_id] = paid_sum_by_order.get(p.order_id, Decimal('0.00')) + amt
            if pm in ['CASH', 'COD']:
                cash_inflow += amt
            elif any(k in pm for k in ['UPI', 'CARD', 'ONLINE', 'RAZORPAY', 'NET_BANKING', 'NETBANKING', 'BANK_TRANSFER', 'NEFT', 'IMPS', 'RTGS', 'CHEQUE', 'GIFT_CARD']):
                online_inflow += amt
            # Note: PAY_LATER is captured under customer credit flow

        # Remaining COD balance on split-wallet Online orders (where only WALLET OrderPayment row was saved)
        for o in orders_q.filter(order_type='ONLINE', payment_method='MIXED', id__in=processed_order_ids):
            rem = (Decimal(str(o.total_amount or 0)) - paid_sum_by_order.get(o.id, Decimal('0.00'))).quantize(Decimal('0.01'))
            if rem > Decimal('0.01'):
                cash_inflow += rem

        # Orders without individual OrderPayment records
        for o in orders_q.exclude(id__in=processed_order_ids):
            amt = Decimal(str(o.total_amount or 0))
            pm = (o.payment_method or '').upper()
            if pm in ['CASH', 'COD']:
                cash_inflow += amt
            elif any(k in pm for k in ['UPI', 'CARD', 'ONLINE', 'RAZORPAY', 'NET_BANKING', 'NETBANKING', 'BANK_TRANSFER', 'NEFT', 'IMPS', 'RTGS', 'CHEQUE', 'GIFT_CARD']):
                online_inflow += amt

        # 2. Customer Credit (Pay Later) Metrics & Recovery (POS / CONSOLIDATED only; 0 in ONLINE-only)
        if channel == 'ONLINE':
            recon.opening_pay_later_outstanding = Decimal('0.00')
            recon.inflow_new_pay_later_given = Decimal('0.00')
            recon.closing_pay_later_outstanding = Decimal('0.00')
            recovery_cash = Decimal('0.00')
            recovery_bank = Decimal('0.00')
            total_recovery = Decimal('0.00')
        else:
            all_ledger_q = PayLaterLedger.objects.filter(Q(order__isnull=True) | Q(order__order_type='OFFLINE'))
            if store:
                store_pl_cust_ids = PayLaterLedger.objects.filter(
                    type='DEBIT', order__store=store
                ).values_list('customer_id', flat=True).distinct()
                other_store_pl_cust_ids = PayLaterLedger.objects.filter(
                    type='DEBIT', order__isnull=False
                ).exclude(order__store=store).values_list('customer_id', flat=True).distinct()
                all_ledger_q = all_ledger_q.filter(
                    Q(order__store=store)
                    | (
                        Q(order__isnull=True)
                        & (Q(customer_id__in=store_pl_cust_ids) | ~Q(customer_id__in=other_store_pl_cust_ids))
                    )
                )

            op_deb = all_ledger_q.filter(type='DEBIT', created_at__lt=start_dt).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            op_cred = all_ledger_q.filter(type='CREDIT', created_at__lt=start_dt).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            recon.opening_pay_later_outstanding = max(Decimal('0.00'), op_deb - op_cred)

            new_credit_granted = all_ledger_q.filter(type='DEBIT', created_at__gte=start_dt, created_at__lt=next_start_dt).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            recon.inflow_new_pay_later_given = new_credit_granted

            ledger_credits = (
                all_ledger_q.filter(type='CREDIT', created_at__gte=start_dt, created_at__lt=next_start_dt)
                .exclude(description__istartswith='Return/Refund')
            )
            recovery_cash = Decimal('0.00')
            recovery_bank = Decimal('0.00')
            for c in ledger_credits:
                amt = Decimal(str(c.amount or 0))
                desc = (c.description or '').upper()
                if any(k in desc for k in ['UPI', 'BANK', 'ONLINE', 'NEFT', 'IMPS', 'CARD', 'QR']):
                    recovery_bank += amt
                else:
                    recovery_cash += amt

            total_recovery = recovery_cash + recovery_bank

            cl_deb = all_ledger_q.filter(type='DEBIT', created_at__lt=next_start_dt).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            cl_cred = all_ledger_q.filter(type='CREDIT', created_at__lt=next_start_dt).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            recon.closing_pay_later_outstanding = max(Decimal('0.00'), cl_deb - cl_cred)

        other_cash = recon.inflow_other_cash or Decimal('0.00')
        other_bank = recon.inflow_other_bank or Decimal('0.00')
        tr_totals = summarize_transfers(store, start_dt.date(), end_date, channel=channel)
        recon.inflow_other_deposits = other_cash + other_bank + tr_totals['capital_cash'] + tr_totals['capital_bank']
        recon.transfer_cash_to_bank = tr_totals['cash_to_bank']
        recon.transfer_bank_to_cash = tr_totals['bank_to_cash']
        recon.outflow_owner_drawings = tr_totals['owner_drawings_total']

        recon.inflow_orders_cash = cash_inflow
        recon.inflow_orders_online = online_inflow
        recon.inflow_pay_later_recovery = total_recovery
        recon.total_inflows = cash_inflow + online_inflow + total_recovery + recon.inflow_other_deposits

        # 3. Store Operating Expenses (OpEx), Consignment Vendor Settlements, Distributor Purchases & Refunds
        from vendors.models import VendorSettlement, DistributorInvoice
        from orders.models import CustomerReturnExchange

        expenses_q = StoreExpense.objects.filter(billing_period=period).select_related('category')
        if store:
            expenses_q = expenses_q.filter(Q(store=store) | Q(store__isnull=True))

        rent_exp = Decimal('0.00')
        elec_exp = Decimal('0.00')
        fleet_exp = Decimal('0.00')
        salary_exp = Decimal('0.00')
        extra_exp = Decimal('0.00')
        other_exp = Decimal('0.00')
        exp_cash_out = Decimal('0.00')
        exp_safe_out = Decimal('0.00')
        exp_bank_out = Decimal('0.00')
        for exp in expenses_q:
            w_amt = allocate_amount_for_channel(exp.paid_amount, exp, channel)
            if w_amt <= Decimal('0.00'):
                continue
            c_code = (exp.category.code if exp.category_id else '').upper()
            if c_code == 'RENT':
                rent_exp += w_amt
            elif c_code == 'ELECTRICITY':
                elec_exp += w_amt
            elif c_code == 'FLEET_VEHICLE':
                fleet_exp += w_amt
            elif c_code == 'STAFF_PAYROLL' or 'SALARY' in c_code:
                salary_exp += w_amt
            elif c_code in ('MISCELLANEOUS', 'PACKAGING', 'STORE_MAINTENANCE'):
                extra_exp += w_amt
            else:
                other_exp += w_amt
            if exp.payment_mode in ('CASH_DRAWER', 'CASH', 'PETTY_CASH', 'STAFF_PAID'):
                exp_cash_out += w_amt
            elif exp.payment_mode in SAFE_EXPENSE_MODES:
                exp_safe_out += w_amt
            else:
                exp_bank_out += w_amt

        include_store_level_books = (
            channel == 'CONSOLIDATED'
            or bool(store and store.store_type in ('SUPER_STORE', 'RETAIL_STORE') and channel == 'POS')
            or bool(store and store.store_type == 'DARK_STORE' and channel == 'ONLINE')
        )

        if include_store_level_books:
            transport_q = InboundTransportExpense.objects.filter(trip_date__gte=start_dt.date(), trip_date__lte=end_date)
            if store:
                transport_q = transport_q.filter(store=store)
            freight_exp = transport_q.aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
            freight_cash = transport_q.filter(payment_mode__in=['CASH', 'CASH_DRAWER', 'PETTY_CASH', 'STAFF_PAID']).aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
            freight_bank = transport_q.exclude(payment_mode__in=['CASH', 'CASH_DRAWER', 'PETTY_CASH', 'STAFF_PAID']).aggregate(t=Sum('amount'))['t'] or Decimal('0.00')
        else:
            freight_exp = Decimal('0.00')
            freight_cash = Decimal('0.00')
            freight_bank = Decimal('0.00')

        # Consignment Partner Vendor Settlements
        vendor_cash = Decimal('0.00')
        vendor_bank = Decimal('0.00')
        if include_store_level_books:
            settlements_q = VendorSettlement.objects.filter(
                status='SETTLED',
                settled_at__gte=start_dt,
                settled_at__lt=next_start_dt,
            )
            if store:
                settlements_q = settlements_q.filter(Q(store=store) | Q(store__isnull=True))
            for s in settlements_q:
                amt = Decimal(str(s.paid_amount or 0))
                if (s.payment_method or '').upper() == 'CASH':
                    vendor_cash += amt
                else:
                    vendor_bank += amt

            legacy_settled_q = OrderItem.objects.filter(
                order__status='DELIVERED',
                vendor__vendor_type='CONSIGNMENT_PARTNER',
                is_vendor_settled=True,
                settlement__isnull=True,
                order__created_at__gte=start_dt,
                order__created_at__lt=next_start_dt,
            )
            if store:
                legacy_settled_q = legacy_settled_q.filter(order__store=store)
            vendor_bank += legacy_settled_q.aggregate(t=Sum('vendor_payout'))['t'] or Decimal('0.00')
        vendor_settled_val = vendor_cash + vendor_bank

        # Distributor / Stock Purchase Bill Payments
        purchase_cash = Decimal('0.00')
        purchase_bank = Decimal('0.00')
        if include_store_level_books:
            dist_paid_q = DistributorInvoice.objects.filter(paid_amount__gt=0).filter(
                Q(paid_at__gte=start_dt, paid_at__lt=next_start_dt) |
                Q(paid_at__isnull=True, invoice_date__gte=start_dt.date(), invoice_date__lte=end_date)
            )
            if store:
                dist_paid_q = dist_paid_q.filter(store=store)
            for inv in dist_paid_q:
                amt = Decimal(str(inv.paid_amount or 0))
                if (inv.payment_method or '').upper() == 'CASH':
                    purchase_cash += amt
                else:
                    purchase_bank += amt
        stock_purchases_val = purchase_cash + purchase_bank

        # Customer Returns & Cash/Online Refunds (Channel-filtered)
        returns_q = CustomerReturnExchange.objects.filter(
            action='RETURN',
            created_at__gte=start_dt,
            created_at__lt=next_start_dt,
        ).select_related('order', 'order_item')
        if store:
            returns_q = returns_q.filter(order__store=store)
        if channel == 'ONLINE':
            returns_q = returns_q.filter(order__order_type='ONLINE')
        elif channel == 'POS':
            returns_q = returns_q.filter(order__order_type='OFFLINE')

        returns_list = list(returns_q)
        return_order_ids = list({r.order_id for r in returns_list})
        from users.models import WalletTransaction
        pl_reversal_by_order = {}
        wallet_reversal_by_order = {}
        if return_order_ids:
            for row in PayLaterLedger.objects.filter(
                order_id__in=return_order_ids,
                type='CREDIT',
                description__istartswith='Return/Refund',
                created_at__gte=start_dt,
                created_at__lt=next_start_dt,
            ).values('order_id').annotate(s=Sum('amount')):
                pl_reversal_by_order[row['order_id']] = Decimal(str(row['s'] or 0))
            for row in WalletTransaction.objects.filter(
                order_id__in=return_order_ids,
                category='RETURN_REFUND',
                tx_type='CREDIT',
                created_at__gte=start_dt,
                created_at__lt=next_start_dt,
            ).values('order_id').annotate(s=Sum('amount')):
                wallet_reversal_by_order[row['order_id']] = Decimal(str(row['s'] or 0))

        total_returns_val = Decimal('0.00')
        order_ret_totals = {}
        order_ret_objs = {}
        for ret in returns_list:
            amt = Decimal(str(ret.refund_amount or 0))
            total_returns_val += amt
            order_ret_totals[ret.order_id] = order_ret_totals.get(ret.order_id, Decimal('0.00')) + amt
            order_ret_objs[ret.order_id] = ret.order

        refund_cash = Decimal('0.00')
        refund_bank = Decimal('0.00')
        for oid, tot_ret in order_ret_totals.items():
            non_cash_rev = pl_reversal_by_order.get(oid, Decimal('0.00')) + wallet_reversal_by_order.get(oid, Decimal('0.00'))
            cash_or_bank_ref = max(Decimal('0.00'), tot_ret - non_cash_rev)
            if cash_or_bank_ref <= Decimal('0.00'):
                continue
            pm = (getattr(order_ret_objs[oid], 'payment_method', '') or '').upper()
            if pm in ('MIXED', 'SPLIT'):
                pays = list(OrderPayment.objects.filter(order_id=oid))
                c_part = sum(Decimal(str(p.amount or 0)) for p in pays if (p.payment_method or '').upper() in ('CASH', 'COD'))
                b_part = sum(Decimal(str(p.amount or 0)) for p in pays if any(k in (p.payment_method or '').upper() for k in ONLINE_ORDER_PAYMENT_KEYS))
                denom = c_part + b_part
                if denom > Decimal('0.00'):
                    c_ref = (cash_or_bank_ref * c_part / denom).quantize(Decimal('0.01'))
                    refund_cash += c_ref
                    refund_bank += (cash_or_bank_ref - c_ref)
                else:
                    refund_cash += cash_or_bank_ref
            elif any(k in pm for k in ONLINE_ORDER_PAYMENT_KEYS):
                refund_bank += cash_or_bank_ref
            elif pm in ('CASH', 'COD'):
                refund_cash += cash_or_bank_ref
        total_refund_outflow = refund_cash + refund_bank

        total_opex = rent_exp + elec_exp + fleet_exp + freight_exp + vendor_settled_val + salary_exp + extra_exp + other_exp

        recon.outflow_room_rent = rent_exp
        recon.outflow_electricity = elec_exp
        recon.outflow_fleet_vehicles = fleet_exp
        recon.outflow_inbound_freight = freight_exp
        recon.outflow_vendor_payouts = vendor_settled_val
        recon.outflow_stock_purchases = stock_purchases_val
        recon.outflow_customer_refunds = total_refund_outflow
        recon.outflow_employee_salaries = salary_exp
        recon.outflow_extra_expenses = extra_exp
        recon.outflow_other_opex = other_exp
        recon.total_opex_outflows = total_opex
        recon.total_outflows = total_opex + stock_purchases_val + total_refund_outflow

        # 4. Inventory Valuation Map (strictly store/tenant-scoped to avoid global table OOM scans)
        from inventory.models import Inventory, InventoryBatch, InboundLog, StockMovement, CycleCount, CycleCountItem
        from catalog.models import Product
        batch_price_map = {}
        ib_qs = InventoryBatch.objects.filter(purchase_price__gt=0)
        inb_qs = InboundLog.objects.filter(per_piece_price__gt=0)
        prod_qs = Product.objects.filter(mrp__gt=0)
        if store:
            ib_qs = ib_qs.filter(Q(inventory__store=store) | Q(tenant_id=store.tenant_id)).distinct()
            inb_qs = inb_qs.filter(store=store)
            if store.tenant_id:
                prod_qs = prod_qs.filter(Q(tenant_id=store.tenant_id) | Q(tenant__isnull=True))
        for b in ib_qs.order_by('id').values('product_id', 'purchase_price'):
            batch_price_map[b['product_id']] = Decimal(str(b['purchase_price']))
        for inb in inb_qs.order_by('id').values('product_id', 'per_piece_price'):
            if inb['product_id'] not in batch_price_map:
                batch_price_map[inb['product_id']] = Decimal(str(inb['per_piece_price']))
        for p in prod_qs.values('id', 'mrp'):
            if p['id'] not in batch_price_map:
                batch_price_map[p['id']] = Decimal(str(p['mrp'])) * Decimal('0.70')

        # Damaged items valuation (exclude EXPIRE references so they are never double-counted)
        dmg_movs = StockMovement.objects.filter(
            timestamp__gte=start_dt,
            timestamp__lt=next_start_dt
        ).filter(
            Q(movement_type='DAMAGE') | Q(reference_id__icontains='DAMAGE')
        ).exclude(
            Q(reference_id__icontains='EXPIRE') | Q(reference_id__icontains='EXPIRED')
        )
        if store:
            dmg_movs = dmg_movs.filter(inventory__store=store)

        dmg_val = Decimal('0.00')
        if include_store_level_books or channel != 'POS':
            for mov in dmg_movs.select_related('inventory'):
                if mov.inventory and mov.inventory.product_id:
                    cost = batch_price_map.get(mov.inventory.product_id, Decimal('0.00'))
                    dmg_val += abs(Decimal(str(mov.quantity or 0))) * cost

        # Expired items valuation
        exp_movs = StockMovement.objects.filter(
            timestamp__gte=start_dt,
            timestamp__lt=next_start_dt
        ).filter(
            Q(reference_id__icontains='EXPIRE') | Q(reference_id__icontains='EXPIRED')
        )
        if store:
            exp_movs = exp_movs.filter(inventory__store=store)

        exp_val = Decimal('0.00')
        if include_store_level_books or channel != 'POS':
            for mov in exp_movs.select_related('inventory'):
                if mov.inventory and mov.inventory.product_id:
                    cost = batch_price_map.get(mov.inventory.product_id, Decimal('0.00'))
                    exp_val += abs(Decimal(str(mov.quantity or 0))) * cost

        # Cycle count physical shortage valuation
        cycle_q = CycleCount.objects.filter(created_at__gte=start_dt, created_at__lt=next_start_dt)
        if store:
            cycle_q = cycle_q.filter(store=store)
        short_val = Decimal('0.00')
        for item in CycleCountItem.objects.filter(cycle_count__in=cycle_q, counted_quantity__isnull=False).select_related('inventory'):
            diff = (item.counted_quantity or Decimal('0')) - (item.system_quantity or Decimal('0'))
            if diff < 0 and item.inventory and item.inventory.product_id: # physical is less than system
                cost = batch_price_map.get(item.inventory.product_id, Decimal('0.00'))
                short_val += abs(diff) * cost

        recon.inventory_damaged_loss = dmg_val
        recon.inventory_expired_loss = exp_val
        recon.inventory_shortage_loss = short_val
        recon.total_inventory_shrinkage_loss = dmg_val + exp_val + short_val

        # 5. Profit & Loss: Gross Revenue, Returns, COGS (Net), Gross Profit, Net Profit
        # Exclude consignment partner items from COGS when vendor_settled_val is already counted in OpEx.
        order_items_qs = OrderItem.objects.filter(order__in=orders_q, is_cancelled=False).select_related('pos_item', 'vendor')
        if include_store_level_books:
            order_items_qs = order_items_qs.exclude(vendor__vendor_type='CONSIGNMENT_PARTNER')
        order_items = list(order_items_qs)
        cogs_val = Decimal('0.00')
        for o_item in order_items:
            qty = Decimal(str(o_item.quantity or 1))
            if o_item.cost_price and o_item.cost_price > 0:
                unit_cost = o_item.cost_price
            elif o_item.product_id:
                unit_cost = batch_price_map.get(o_item.product_id, Decimal('0.00'))
            elif o_item.pos_item_id:
                unit_cost = Decimal(str(getattr(o_item.pos_item, 'purchase_cost', 0) or 0))
            else:
                unit_cost = Decimal('0.00')
            if unit_cost > 0:
                cogs_val += qty * unit_cost
            else:
                cogs_val += Decimal(str(o_item.price or 0)) * Decimal('0.70') * qty

        returned_cogs = Decimal('0.00')
        for ret in returns_list:
            o_item = ret.order_item
            qty = Decimal(str(ret.quantity or 0))
            if o_item and qty > 0:
                if o_item.cost_price and o_item.cost_price > 0:
                    unit_cost = o_item.cost_price
                elif o_item.product_id:
                    unit_cost = batch_price_map.get(o_item.product_id, Decimal('0.00'))
                elif o_item.pos_item_id:
                    unit_cost = Decimal(str(getattr(o_item.pos_item, 'purchase_cost', 0) or 0))
                else:
                    unit_cost = Decimal('0.00')
                if unit_cost > 0:
                    returned_cogs += qty * unit_cost
                else:
                    returned_cogs += Decimal(str(o_item.price or 0)) * Decimal('0.70') * qty

        cogs_val = max(Decimal('0.00'), cogs_val - returned_cogs)
        recon.total_returns_value = total_returns_val
        recon.cost_of_goods_sold = cogs_val
        net_sales = gross_sales - total_returns_val
        recon.gross_profit = net_sales - cogs_val - recon.total_inventory_shrinkage_loss
        recon.net_profit_after_all_opex = recon.gross_profit - total_opex

        # 6. Cash Drawer & Bank Expected Closings (using channel-weighted expense outflows)
        cash_outflows = exp_cash_out + freight_cash + vendor_cash + purchase_cash + refund_cash
        bank_outflows = exp_bank_out + freight_bank + vendor_bank + purchase_bank + refund_bank

        recon.opening_total_balance = (recon.opening_cash_drawer or Decimal('0.00')) + (recon.opening_bank_balance or Decimal('0.00'))

        recon.expected_closing_cash = (
            (recon.opening_cash_drawer or Decimal('0.00'))
            + cash_inflow
            + recovery_cash
            + other_cash
            + tr_totals['capital_cash']
            + tr_totals['bank_to_cash']
            + tr_totals.get('safe_to_drawer', Decimal('0.00'))
            - cash_outflows
            - tr_totals['cash_to_bank']
            - tr_totals.get('safe_drops', Decimal('0.00'))
            - tr_totals['owner_drawings_cash']
        )
        recon.expected_closing_bank = (
            (recon.opening_bank_balance or Decimal('0.00'))
            + online_inflow
            + recovery_bank
            + other_bank
            + tr_totals['capital_bank']
            + tr_totals['cash_to_bank']
            + tr_totals.get('safe_to_bank', Decimal('0.00'))
            - bank_outflows
            - tr_totals['bank_to_cash']
            - tr_totals.get('bank_to_safe', Decimal('0.00'))
            - tr_totals['owner_drawings_bank']
        )
        # 3-Tier Treasury: Opening Safe + Month Safe Net - Safe Expenses remain liquid business cash in Store Safe!
        opening_safe = compute_opening_safe_balance(store, start_dt.date(), channel=channel)
        safe_closing = opening_safe + tr_totals.get('safe_net_change', Decimal('0.00')) - exp_safe_out
        recon.expected_total_closing = recon.expected_closing_cash + safe_closing + recon.expected_closing_bank

        if recon.actual_closing_cash is not None and recon.actual_closing_bank is not None:
            recon.actual_total_closing = recon.actual_closing_cash + recon.actual_closing_bank
        elif recon.actual_closing_cash is not None:
            recon.actual_total_closing = recon.actual_closing_cash
        elif recon.actual_closing_bank is not None:
            recon.actual_total_closing = recon.actual_closing_bank
        else:
            recon.actual_total_closing = None

        recon.cash_variance = (
            recon.actual_closing_cash - recon.expected_closing_cash
            if recon.actual_closing_cash is not None else None
        )
        recon.bank_variance = (
            recon.actual_closing_bank - recon.expected_closing_bank
            if recon.actual_closing_bank is not None else None
        )
        recon.total_variance = (
            recon.cash_variance + recon.bank_variance
            if (recon.cash_variance is not None and recon.bank_variance is not None) else None
        )

        # 7. Month-End Assets, Liabilities & Business Net Worth
        # Single-channel stores (SUPER_STORE / DARK_STORE) own 100% of their inventory & distributor bills.
        is_single_pos_store = bool(store and store.store_type in ('SUPER_STORE', 'RETAIL_STORE'))
        is_single_dark_store = bool(store and store.store_type == 'DARK_STORE')

        stock_asset_val = Decimal('0.00')
        if channel in ('CONSOLIDATED', 'ONLINE') or is_single_pos_store:
            inv_q = (
                Inventory.objects.filter(on_hand__gt=F('quarantined'))
                .exclude(bin__shelf__rack__zone__code__iexact='DMG')
            )
            if store:
                inv_q = inv_q.filter(store=store)
            for ib in inv_q.values('product_id', 'on_hand', 'quarantined', 'batch__purchase_price', 'product__mrp'):
                avail_qty = max(Decimal('0.000'), Decimal(str(ib['on_hand'] or 0)) - Decimal(str(ib['quarantined'] or 0)))
                unit_cost = Decimal(str(ib['batch__purchase_price'] or 0))
                if unit_cost <= 0:
                    unit_cost = batch_price_map.get(ib['product_id'], Decimal('0.00'))
                if unit_cost <= 0 and ib['product__mrp']:
                    unit_cost = Decimal(str(ib['product__mrp'])) * Decimal('0.70')
                stock_asset_val += avail_qty * unit_cost

        if channel in ('CONSOLIDATED', 'POS'):
            from pos.models import PosItem
            # Exclude linked_online_product items when Inventory was already valued above to prevent 2x double-counting!
            pos_inv_q = PosItem.objects.filter(is_active=True, stock_quantity__gt=0)
            if channel in ('CONSOLIDATED', 'ONLINE') or is_single_pos_store:
                pos_inv_q = pos_inv_q.filter(linked_online_product__isnull=True)
            if store:
                pos_inv_q = pos_inv_q.filter(store=store)
            for pi in pos_inv_q.values('stock_quantity', 'purchase_cost', 'selling_price', 'mrp'):
                p_qty = Decimal(str(pi['stock_quantity'] or 0))
                p_cost = Decimal(str(pi['purchase_cost'] or 0))
                if p_cost <= 0:
                    ref_price = Decimal(str(pi['selling_price'] or pi['mrp'] or 0))
                    p_cost = ref_price * Decimal('0.70')
                stock_asset_val += p_qty * p_cost
        recon.closing_stock_asset_value = stock_asset_val.quantize(Decimal('0.01'))

        dist_payables = Decimal('0.00')
        if channel == 'CONSOLIDATED' or is_single_pos_store or is_single_dark_store:
            unpaid_dist_q = DistributorInvoice.objects.exclude(status='PAID')
            if store:
                unpaid_dist_q = unpaid_dist_q.filter(store=store)
            for inv in unpaid_dist_q:
                dist_payables += max(Decimal('0.00'), Decimal(str(inv.total_amount or 0)) - Decimal(str(inv.paid_amount or 0)))
        recon.closing_distributor_payables = dist_payables.quantize(Decimal('0.01'))

        unsettled_vendor_q = OrderItem.objects.filter(
            order__status='DELIVERED',
            vendor__vendor_type='CONSIGNMENT_PARTNER',
            is_cancelled=False,
            is_vendor_settled=False,
        ).select_related('vendor')
        if store:
            unsettled_vendor_q = unsettled_vendor_q.filter(order__store=store)
        vendor_pay_total = Decimal('0.00')
        for oi in unsettled_vendor_q:
            if oi.vendor_payout and oi.vendor_payout > Decimal('0.00'):
                vendor_pay_total += oi.vendor_payout
            else:
                gross = (Decimal(str(oi.price or 0)) * Decimal(str(oi.quantity or 0))).quantize(Decimal('0.01'))
                comm_pct = Decimal(str(getattr(oi.vendor, 'default_commission_percentage', 0) or 0))
                comm = oi.commission_amount if (oi.commission_amount and oi.commission_amount > Decimal('0.00')) else (gross * comm_pct / Decimal('100.00')).quantize(Decimal('0.01'))
                vendor_pay_total += max(Decimal('0.00'), gross - comm)
        recon.closing_vendor_payables = vendor_pay_total.quantize(Decimal('0.01'))

        effective_cash = recon.actual_closing_cash if recon.actual_closing_cash is not None else recon.expected_closing_cash
        effective_bank = recon.actual_closing_bank if recon.actual_closing_bank is not None else recon.expected_closing_bank
        effective_safe = max(Decimal('0.00'), safe_closing)
        recon.total_business_assets = (
            effective_cash + effective_safe + effective_bank + recon.closing_stock_asset_value + recon.closing_pay_later_outstanding
        ).quantize(Decimal('0.01'))
        recon.total_business_liabilities = (
            recon.closing_distributor_payables + recon.closing_vendor_payables
        ).quantize(Decimal('0.01'))
        recon.net_business_worth = (recon.total_business_assets - recon.total_business_liabilities).quantize(Decimal('0.01'))

        recon.save()


class AdminPOSShiftViewSet(viewsets.ModelViewSet):
    """
    Daily Cash Drawer & Till Register Management.
    Allows managers and cashiers to:
    - Open shift with opening cash float and denomination count.
    - Track live counter cash sales and drawer transactions (Cash-in for change / Cash-out for petty expenses).
    - Close shift with physical cash count and verify variance (Over/Short).
    """
    permission_classes = [IsAccountantOrPosCashierReadOnly]
    pagination_class = AdminPagination

    def get_serializer_class(self):
        from orders.serializers import POSShiftSerializer
        return POSShiftSerializer

    def create(self, request, *args, **kwargs):
        return Response({'error': 'Use POST /admin/pos-shifts/open_shift/ to start a cash register shift.'}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def update(self, request, *args, **kwargs):
        return Response({'error': 'Direct shift edits are disabled. Use add_transaction or close_shift.'}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def partial_update(self, request, *args, **kwargs):
        return Response({'error': 'Direct shift edits are disabled. Use add_transaction or close_shift.'}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def destroy(self, request, *args, **kwargs):
        user_role = getattr(request.user, 'role', '')
        if user_role not in ['ADMIN', 'CEO'] and not getattr(request.user, 'is_superuser', False):
            return Response(
                {"error": "Permission Denied: Cashiers and Store Managers cannot delete POS shift audit trails."},
                status=status.HTTP_403_FORBIDDEN
            )
        shift = self.get_object()
        sh_period = timezone.localtime(shift.opening_time).strftime('%Y-%m') if shift.opening_time else timezone.localtime(timezone.now()).strftime('%Y-%m')
        _ensure_month_unlocked(shift.store, sh_period, "delete POS shifts", channel='POS')
        sh_id, sh_store, sh_ctr = str(shift.id), shift.store, shift.counter_name
        res = super().destroy(request, *args, **kwargs)
        record_audit_log(
            action='SHIFT_DELETE',
            summary=f'Deleted POS Shift #{sh_id} ({sh_ctr or "Counter 1"})',
            request=request,
            store=sh_store,
            target_model='POSShift',
            target_id=sh_id,
        )
        return res

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from orders.models import POSShift
        qs = POSShift.objects.all().select_related('cashier', 'store').prefetch_related('transactions').order_by('-opening_time')

        store_id, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if store_id:
            qs = qs.filter(store_id=store_id)

        status_param = self.request.query_params.get('status')
        if status_param and status_param.upper() in ['OPEN', 'CLOSED']:
            qs = qs.filter(status=status_param.upper())

        date_param = self.request.query_params.get('date')
        if date_param:
            try:
                parsed_d = datetime.strptime(date_param, '%Y-%m-%d').date()
                qs = qs.filter(opening_time__date=parsed_d)
            except Exception:
                pass

        search = self.request.query_params.get('search')
        if search:
            qs = qs.filter(
                Q(cashier__phone__icontains=search) |
                Q(cashier__name__icontains=search) |
                Q(store__name__icontains=search)
            )
        return qs

    @action(detail=False, methods=['get'])
    def current_shift(self, request):
        """ Get the active open shift for a store """
        from orders.models import POSShift
        from orders.serializers import POSShiftSerializer

        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err

        shift_qs = POSShift.objects.filter(status='OPEN')
        if store_id:
            shift_qs = shift_qs.filter(store_id=store_id)

        # Multi-Counter: filter by counter_name first, then cashier_id / cashier role
        counter_param = (request.query_params.get('counter_name') or '').strip()
        if counter_param:
            shift_qs = shift_qs.filter(counter_name__iexact=counter_param)
        cashier_param = request.query_params.get('cashier_id')
        if cashier_param:
            shift_qs = shift_qs.filter(cashier_id=cashier_param)
        elif not counter_param and getattr(request.user, 'is_authenticated', False) and getattr(request.user, 'role', None) in ['CASHIER', 'EMPLOYEE']:
            shift_qs = shift_qs.filter(cashier=request.user)

        shift = shift_qs.order_by('-opening_time').first()
        if not shift:
            return Response({'has_active_shift': False, 'shift': None})

        serializer = POSShiftSerializer(shift, context={'request': request})
        return Response({'has_active_shift': True, 'shift': serializer.data})

    @action(detail=False, methods=['post'])
    def open_shift(self, request):
        """ Start a new till register shift with opening float """
        from orders.models import POSShift, ShiftTransaction
        from orders.serializers import POSShiftSerializer
        from warehouse.models import Store

        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err

        if not store_id:
            return Response({'error': 'Please select a valid store.'}, status=status.HTTP_400_BAD_REQUEST)

        store = Store.objects.filter(id=store_id).first()
        if not store:
            return Response({'error': 'Store not found.'}, status=status.HTTP_404_NOT_FOUND)

        counter_name = (request.data.get('counter_name') or 'Counter 1').strip()[:50] or 'Counter 1'
        opening_notes = (request.data.get('notes') or request.data.get('opening_notes') or '').strip()

        # Multi-Counter: enforce ONE open shift per (store, counter_name),
        # so Counter 1 and Counter 2 can run independent open shifts simultaneously even under the same Admin user!
        active_shift = POSShift.objects.filter(
            store=store, counter_name__iexact=counter_name, status='OPEN'
        ).first()
        if active_shift:
            return Response({
                'error': f'Shift #{active_shift.id} is already OPEN for {counter_name}. Please close it before opening a new shift.',
                'active_shift': POSShiftSerializer(active_shift, context={'request': request}).data
            }, status=status.HTTP_400_BAD_REQUEST)

        opening_float = safe_decimal(request.data.get('opening_float', '0.00'), Decimal('0.00'))
        if opening_float < Decimal('0.00'):
            return Response({'error': 'Opening float cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
        _ensure_month_unlocked(store, timezone.localtime(timezone.now()).strftime('%Y-%m'), "open a POS shift", channel='POS')

        shift = POSShift.objects.create(
            cashier=request.user if getattr(request.user, 'is_authenticated', False) else None,
            store=store,
            counter_name=counter_name,
            status='OPEN',
            opening_float=opening_float,
            opening_notes=opening_notes,
            opening_time=timezone.now()
        )

        serializer = POSShiftSerializer(shift, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def add_transaction(self, request, pk=None):
        """ Add change float (CASH_IN) or petty cash / safe drop (CASH_OUT) """
        from orders.models import ShiftTransaction
        from orders.serializers import POSShiftSerializer

        shift = self.get_object()
        shift_period = timezone.localtime(shift.opening_time).strftime('%Y-%m') if shift.opening_time else timezone.localtime(timezone.now()).strftime('%Y-%m')
        _ensure_month_unlocked(shift.store, shift_period, "close POS shift", channel='POS')
        if getattr(request.user, 'role', '') == 'CASHIER' and shift.cashier_id and shift.cashier_id != request.user.id:
            return Response({'error': 'Cashiers can only close their own active shift.'}, status=status.HTTP_403_FORBIDDEN)
        if shift.status == 'CLOSED':
            return Response({'error': 'Cannot record transactions on a CLOSED shift.'}, status=status.HTTP_400_BAD_REQUEST)

        tx_type = (request.data.get('transaction_type') or '').upper()
        if tx_type not in ['CASH_IN', 'CASH_OUT']:
            return Response({'error': 'transaction_type must be CASH_IN or CASH_OUT.'}, status=status.HTTP_400_BAD_REQUEST)

        amount = safe_decimal(request.data.get('amount', 0), Decimal('0.00'))
        if amount <= 0:
            return Response({'error': 'Amount must be greater than 0.'}, status=status.HTTP_400_BAD_REQUEST)

        reason = (request.data.get('reason') or '').strip()
        purpose_category = (request.data.get('purpose_category') or ('CHANGE_FLOAT' if tx_type == 'CASH_IN' else 'PETTY_SUPPLIES')).upper().strip()
        payee_name = (request.data.get('payee_name') or '').strip()[:120]
        if tx_type == 'CASH_OUT' and not reason:
            return Response({'error': 'Please specify the reason / purpose for cash withdrawal from till.'}, status=status.HTTP_400_BAD_REQUEST)
        if not reason:
            reason = "Change added to drawer"

        local_today = timezone.localtime(timezone.now()).date()
        _ensure_month_unlocked(shift.store, local_today.strftime('%Y-%m'), "record shift cash transactions", channel='POS')

        user = request.user if getattr(request.user, 'is_authenticated', False) else None
        raw_also_exp = request.data.get('also_record_expense')
        also_expense = raw_also_exp is True or str(raw_also_exp).strip().lower() in ('true', '1', 'yes')
        transfer_type = (request.data.get('transfer_type') or '').upper().strip()

        tx_reason = reason[:254]
        if transfer_type in ('CASH_TO_BANK', 'BANK_TO_CASH', 'SAFE_DROP', 'OWNER_DRAWING', 'CAPITAL_ADDED'):
            tr = CashBankTransfer.objects.create(
                store=shift.store,
                channel='POS',
                transfer_type=transfer_type,
                purpose_category=purpose_category if purpose_category in dict(CashBankTransfer.PURPOSE_CHOICES) else ('SAFE_DROP_LOCKER' if transfer_type == 'SAFE_DROP' else 'OWNER_PERSONAL_DRAWING'),
                payee_name=payee_name,
                account_mode='CASH_DRAWER',
                amount=amount,
                transfer_date=local_today,
                notes=reason[:254],
                created_by=user,
            )
            tx_reason = f"[TR#{tr.id}] {reason}"[:254]
        elif also_expense and tx_type == 'CASH_OUT':
            cat = None
            cat_id = request.data.get('category_id')
            if cat_id and str(cat_id).isdigit():
                cat = ExpenseCategory.objects.filter(id=int(cat_id)).first()
            if not cat:
                cat, _ = ExpenseCategory.objects.get_or_create(
                    code='MISCELLANEOUS',
                    defaults={'name': 'Petty Cash & Miscellaneous', 'is_system_default': True},
                )
            exp = StoreExpense.objects.create(
                store=shift.store,
                channel='POS',
                category=cat,
                title=reason[:195],
                amount=amount,
                paid_amount=amount,
                billing_period=local_today.strftime('%Y-%m'),
                expense_date=local_today,
                paid_date=local_today,
                payment_status='PAID',
                payment_mode='CASH_DRAWER',
                payee_name=payee_name,
                notes='Recorded from Daily Cash Register (POS)',
                extra_data={'synced_to_shift': True, 'shift_id': shift.id, 'purpose_category': purpose_category},
                created_by=user,
            )
            tx_reason = f"[EXP#{exp.id}] {reason}"[:254]

        ShiftTransaction.objects.create(
            shift=shift,
            transaction_type=tx_type,
            purpose_category=purpose_category,
            payee_name=payee_name,
            amount=amount,
            reason=tx_reason,
        )

        shift.refresh_from_db()
        serializer = POSShiftSerializer(shift, context={'request': request})
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def last_closing_float(self, request):
        """Return the most recent closed shift's closing cash (scoped per cashier/counter when applicable)."""
        from orders.models import POSShift

        store_id, err = resolve_authorized_store_id(request)
        if err:
            return err
        qs = POSShift.objects.filter(status='CLOSED')
        if store_id:
            qs = qs.filter(store_id=store_id)
        cashier_param = request.query_params.get('cashier_id')
        counter_param = (request.query_params.get('counter_name') or '').strip()
        if cashier_param:
            qs = qs.filter(cashier_id=cashier_param)
        elif getattr(request.user, 'is_authenticated', False) and getattr(request.user, 'role', None) in ['CASHIER', 'EMPLOYEE']:
            qs = qs.filter(cashier=request.user)
        if counter_param:
            counter_qs = qs.filter(counter_name__iexact=counter_param)
            if counter_qs.exists():
                qs = counter_qs
        last_shift = qs.order_by('-closing_time', '-id').first()
        if not last_shift:
            return Response({'has_previous': False, 'suggested_float': 0.0})
        val = last_shift.actual_closing_cash if last_shift.actual_closing_cash is not None else last_shift.expected_closing_cash
        return Response({
            'has_previous': True,
            'suggested_float': float(val or 0),
            'last_shift_id': last_shift.id,
            'last_counter_name': last_shift.counter_name or 'Counter 1',
            'last_closing_time': last_shift.closing_time.isoformat() if last_shift.closing_time else None,
        })

    @action(detail=True, methods=['post'])
    def close_shift(self, request, pk=None):
        """ Close the till shift and calculate variance against actual cash counted """
        from orders.models import ShiftTransaction
        from orders.serializers import POSShiftSerializer

        shift = self.get_object()
        shift_period = timezone.localtime(shift.opening_time).strftime('%Y-%m') if shift.opening_time else timezone.localtime(timezone.now()).strftime('%Y-%m')
        _ensure_month_unlocked(shift.store, shift_period, "close POS shift", channel='POS')
        if getattr(request.user, 'role', '') == 'CASHIER' and shift.cashier_id and shift.cashier_id != request.user.id:
            return Response({'error': 'Cashiers can only close their own active shift.'}, status=status.HTTP_403_FORBIDDEN)
        if shift.status == 'CLOSED':
            return Response({'error': 'Shift is already CLOSED.'}, status=status.HTTP_400_BAD_REQUEST)

        actual_cash_val = request.data.get('actual_closing_cash')
        if actual_cash_val is None:
            return Response({'error': 'Please provide actual_closing_cash (physical cash counted in drawer).'}, status=status.HTTP_400_BAD_REQUEST)

        actual_closing_cash = safe_decimal(actual_cash_val, Decimal('0.00'))
        notes = (request.data.get('notes') or request.data.get('closing_notes') or '').strip()
        denominations = request.data.get('denominations')
        if not isinstance(denominations, dict):
            denominations = {}

        serializer = POSShiftSerializer(shift, context={'request': request})
        live_metrics = serializer.get_live_metrics(shift)
        expected_cash = Decimal(str(live_metrics['expected_closing_cash']))

        shift.status = 'CLOSED'
        shift.closing_time = timezone.now()
        shift.expected_closing_cash = expected_cash
        shift.actual_closing_cash = actual_closing_cash
        shift.closing_notes = notes
        shift.closing_denominations = denominations
        shift.save()

        variance = actual_closing_cash - expected_cash
        record_audit_log(
            action='SHIFT_CLOSE',
            summary=f'Closed POS Shift #{shift.id} ({shift.counter_name or "Counter 1"}) · Variance ₹{variance:+.2f}',
            request=request,
            store=shift.store,
            target_model='POSShift',
            target_id=str(shift.id),
            changes={
                'expected_closing_cash': float(expected_cash),
                'actual_closing_cash': float(actual_closing_cash),
                'variance': float(variance),
            },
        )

        shift.refresh_from_db()
        return Response(POSShiftSerializer(shift, context={'request': request}).data)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """ Quick KPI dashboard for today's till operations """
        from orders.models import POSShift
        from orders.serializers import POSShiftSerializer

        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err
        local_today = timezone.localtime(timezone.now()).date()

        date_str = request.query_params.get('date')
        if date_str:
            try:
                local_today = datetime.strptime(date_str, '%Y-%m-%d').date()
            except Exception:
                pass

        qs = POSShift.objects.filter(opening_time__date=local_today)
        if store_id:
            qs = qs.filter(store_id=store_id)

        active_shifts = qs.filter(status='OPEN').count()
        closed_shifts = qs.filter(status='CLOSED').count()
        total_float = qs.aggregate(s=Sum('opening_float'))['s'] or Decimal('0.00')

        total_expected = Decimal('0.00')
        total_actual = Decimal('0.00')
        for s in qs:
            m = POSShiftSerializer(s).get_live_metrics(s)
            total_expected += Decimal(str(m['expected_closing_cash']))
            if m['actual_closing_cash'] is not None:
                total_actual += Decimal(str(m['actual_closing_cash']))

        return Response({
            'date': local_today.strftime('%Y-%m-%d'),
            'total_shifts': qs.count(),
            'active_shifts': active_shifts,
            'closed_shifts': closed_shifts,
            'total_opening_float': float(total_float),
            'total_expected_cash': float(total_expected),
            'total_actual_cash': float(total_actual),
            'total_variance': float(total_actual - total_expected) if closed_shifts > 0 else 0.0
        })

    @action(detail=False, methods=['get'])
    def daily_audit(self, request):
        """End-of-Day Counter-wise Cash Drawer Consolidation & Variance Audit."""
        from orders.models import POSShift
        from orders.serializers import POSShiftSerializer

        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err

        local_today = timezone.localtime(timezone.now()).date()
        date_str = request.query_params.get('date')
        if date_str:
            try:
                local_today = datetime.strptime(date_str, '%Y-%m-%d').date()
            except Exception:
                pass

        qs = POSShift.objects.select_related('cashier', 'store').filter(
            opening_time__date=local_today
        ).order_by('counter_name', 'opening_time')
        if store_id:
            qs = qs.filter(store_id=store_id)
        if getattr(request.user, 'role', '') == 'CASHIER':
            qs = qs.filter(cashier=request.user)

        counters = []
        totals = {
            'opening_float': Decimal('0.00'),
            'cash_sales': Decimal('0.00'),
            'upi_sales': Decimal('0.00'),
            'card_sales': Decimal('0.00'),
            'cheque_sales': Decimal('0.00'),
            'pay_later_sales': Decimal('0.00'),
            'total_sales': Decimal('0.00'),
            'cash_refunds': Decimal('0.00'),
            'cash_in': Decimal('0.00'),
            'cash_out': Decimal('0.00'),
            'expected_closing_cash': Decimal('0.00'),
            'actual_closing_cash': Decimal('0.00'),
            'variance': Decimal('0.00'),
            'total_bills': 0,
            'open_shifts': 0,
            'closed_shifts': 0,
        }

        ser = POSShiftSerializer()
        for s in qs:
            m = ser.get_live_metrics(s)
            row = {
                'shift_id': s.id,
                'counter_name': s.counter_name or 'Counter 1',
                'cashier_name': (getattr(s.cashier, 'name', '') or getattr(s.cashier, 'email', '') or 'Unassigned') if s.cashier else 'Unassigned',
                'status': s.status,
                'opening_time': s.opening_time.isoformat() if s.opening_time else None,
                'closing_time': s.closing_time.isoformat() if s.closing_time else None,
                **m,
            }
            counters.append(row)
            for k in ('opening_float', 'cash_sales', 'upi_sales', 'card_sales', 'cheque_sales', 'pay_later_sales', 'total_sales', 'cash_refunds', 'cash_in', 'cash_out', 'expected_closing_cash'):
                totals[k] += Decimal(str(m.get(k) or 0))
            if m.get('actual_closing_cash') is not None:
                totals['actual_closing_cash'] += Decimal(str(m['actual_closing_cash']))
                totals['variance'] += Decimal(str(m.get('variance') or 0))
            totals['total_bills'] += int(m.get('total_bills') or 0)
            if s.status == 'OPEN':
                totals['open_shifts'] += 1
            else:
                totals['closed_shifts'] += 1

        return Response({
            'date': local_today.strftime('%Y-%m-%d'),
            'store_id': store_id,
            'counters': counters,
            'totals': {k: (int(v) if isinstance(v, int) else float(v)) for k, v in totals.items()},
        })


class AdminCashBankTransferViewSet(viewsets.ModelViewSet):
    """
    Contra Transfers, Safe-Drops, Owner Drawings & Capital Additions.
    Tracks internal Cash <-> Bank transfers and Owner equity withdrawals/deposits.
    """
    permission_classes = [IsAccountantOrAdmin]
    serializer_class = CashBankTransferSerializer
    pagination_class = AdminPagination
    queryset = CashBankTransfer.objects.all().select_related('store', 'created_by').order_by('-transfer_date', '-created_at')

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = CashBankTransfer.objects.all().select_related('store', 'created_by').order_by('-transfer_date', '-created_at')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid) if not is_global_admin(self.request.user) else qs.filter(Q(store_id=sid) | Q(store__isnull=True))

        period = self.request.query_params.get('period')
        if period:
            try:
                from core.accounting_services import get_month_bounds
                start_dt, end_date, _ = get_month_bounds(period)
                qs = qs.filter(transfer_date__gte=start_dt.date(), transfer_date__lte=end_date)
            except Exception:
                pass

        transfer_type = self.request.query_params.get('transfer_type')
        if transfer_type:
            qs = qs.filter(transfer_type=transfer_type.upper())
        channel = self.request.query_params.get('channel')
        if channel and channel.upper() in ('SHARED', 'ONLINE', 'POS'):
            qs = qs.filter(channel=channel.upper())
        purpose = self.request.query_params.get('purpose_category')
        if purpose:
            qs = qs.filter(purpose_category=purpose.upper())
        return qs

    @action(detail=False, methods=['get'])
    def withdrawal_summary(self, request):
        """Return structured breakdown of every rupee withdrawn/moved grouped by purpose & channel."""
        qs = self.get_queryset()
        outflow_types = (
            'SAFE_DROP', 'SAFE_TO_BANK', 'SAFE_TO_DRAWER', 'BANK_TO_SAFE',
            'OWNER_DRAWING', 'CASH_TO_BANK', 'BANK_TO_CASH',
        )
        by_purpose = list(
            qs.filter(transfer_type__in=outflow_types)
            .values('purpose_category', 'channel')
            .annotate(total_amount=Sum('amount'), count=Count('id'))
            .order_by('-total_amount')
        )
        label_map = dict(CashBankTransfer.PURPOSE_CHOICES)
        for row in by_purpose:
            row['purpose_label'] = label_map.get(row['purpose_category'], row['purpose_category'])
            row['total_amount'] = float(row['total_amount'] or 0)
        return Response({
            'total_withdrawals': sum(r['total_amount'] for r in by_purpose),
            'by_purpose': by_purpose,
        })

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None

        ttype = serializer.validated_data.get('transfer_type')
        tdate = serializer.validated_data.get('transfer_date')
        if tdate:
            _ensure_month_unlocked(store, tdate.strftime('%Y-%m'), "record contra transfers", channel=serializer.validated_data.get('channel'))

        account_mode = serializer.validated_data.get('account_mode', 'CASH_DRAWER')
        if ttype in ('CASH_TO_BANK', 'SAFE_DROP'):
            account_mode = 'CASH_DRAWER'
        elif ttype in ('SAFE_TO_BANK', 'SAFE_TO_DRAWER'):
            account_mode = 'STORE_SAFE'
        elif ttype in ('BANK_TO_CASH', 'BANK_TO_SAFE'):
            account_mode = 'BANK'

        user = self.request.user if getattr(self.request.user, 'is_authenticated', False) else None
        transfer = serializer.save(store=store, account_mode=account_mode, created_by=user)
        sync_transfer_to_shift(transfer, user=user)

    def perform_update(self, serializer):
        instance = self.get_object()
        old_period = instance.transfer_date.strftime('%Y-%m')
        _ensure_month_unlocked(instance.store, old_period, "edit contra transfers", channel=instance.channel)
        new_date = serializer.validated_data.get('transfer_date') or instance.transfer_date
        new_period = new_date.strftime('%Y-%m')
        new_channel = serializer.validated_data.get('channel') or instance.channel
        if new_period != old_period or new_channel != instance.channel:
            _ensure_month_unlocked(instance.store, new_period, "move contra transfers into a locked month", channel=new_channel)
        ttype = serializer.validated_data.get('transfer_type', instance.transfer_type)
        account_mode = serializer.validated_data.get('account_mode', instance.account_mode)
        if ttype in ('CASH_TO_BANK', 'SAFE_DROP'):
            account_mode = 'CASH_DRAWER'
        elif ttype in ('SAFE_TO_BANK', 'SAFE_TO_DRAWER'):
            account_mode = 'STORE_SAFE'
        elif ttype in ('BANK_TO_CASH', 'BANK_TO_SAFE'):
            account_mode = 'BANK'
        transfer = serializer.save(account_mode=account_mode)
        user = self.request.user if getattr(self.request.user, 'is_authenticated', False) else None
        sync_transfer_to_shift(transfer, user=user)

    def perform_destroy(self, instance):
        _ensure_month_unlocked(instance.store, instance.transfer_date.strftime('%Y-%m'), "delete contra transfers", channel=instance.channel)
        remove_transfer_shift_tx(instance)
        instance.delete()


class AdminStaffPayrollViewSet(viewsets.ModelViewSet):
    """
    Staff Salary Advances & Monthly Payroll Payouts.
    Tracks mid-month cash/bank advances and settles them automatically during month-end salary payout.
    """
    permission_classes = [IsAccountantOrAdmin]
    serializer_class = StaffPayrollEntrySerializer
    pagination_class = AdminPagination
    queryset = StaffPayrollEntry.objects.all().select_related('store', 'staff', 'linked_expense', 'created_by').order_by('-entry_date', '-created_at')

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = super().get_queryset()
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(store_id=sid) if not is_global_admin(self.request.user) else qs.filter(Q(store_id=sid) | Q(store__isnull=True))

        period = self.request.query_params.get('period') or self.request.query_params.get('billing_period')
        if period:
            qs = qs.filter(billing_period=period)

        staff_id = self.request.query_params.get('staff_id')
        if staff_id and str(staff_id).isdigit():
            qs = qs.filter(staff_id=int(staff_id))
        return qs

    @action(detail=False, methods=['get'])
    def staff_summary(self, request):
        """Return internal staff list with unsettled advances & current-month payroll totals."""
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err

        period = request.query_params.get('period') or timezone.localtime(timezone.now()).strftime('%Y-%m')
        staff_qs = User.objects.filter(
            is_active=True,
            role__in=[
                'EMPLOYEE', 'CASHIER', 'MANAGER', 'STORE_SUPERVISOR',
                'INVENTORY_MANAGER', 'ACCOUNTANT', 'CATALOG_MANAGER',
                'PICKER_PACKER', 'RIDER', 'ADMIN', 'CEO',
            ],
        ).order_by('name', 'phone')
        if sid:
            staff_qs = staff_qs.filter(Q(store_id=sid) | Q(registered_stores__id=sid)).distinct()

        entries_all = StaffPayrollEntry.objects.filter(staff__in=staff_qs)
        if sid:
            entries_all = entries_all.filter(Q(store_id=sid) | Q(store__isnull=True))

        pending_adv_map = {}
        for row in entries_all.filter(entry_type='ADVANCE', is_settled_into_salary=False).values('staff_id').annotate(s=Sum('paid_amount')):
            pending_adv_map[row['staff_id']] = float(row['s'] or 0)

        month_paid_map = {}
        for row in entries_all.filter(billing_period=period).values('staff_id').annotate(s=Sum('paid_amount')):
            month_paid_map[row['staff_id']] = float(row['s'] or 0)

        data = []
        for u in staff_qs:
            data.append({
                'id': u.id,
                'name': u.name or u.phone or f"Staff #{u.id}",
                'phone': u.phone,
                'role': u.role,
                'designation': u.designation or u.role,
                'pending_advance': pending_adv_map.get(u.id, 0.0),
                'paid_this_month': month_paid_map.get(u.id, 0.0),
            })
        return Response({'period': period, 'staff': data})

    def create(self, request, *args, **kwargs):
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True, allow_mega_cross_store=True)
        if err:
            return err
        store = Store.objects.filter(id=sid).first() if sid else None

        staff_id = request.data.get('staff')
        staff_qs = User.objects.filter(id=staff_id) if staff_id else User.objects.none()
        if store is not None and not is_global_admin(request.user):
            staff_qs = staff_qs.filter(
                Q(tenant_id=store.tenant_id) | Q(store__tenant_id=store.tenant_id) | Q(registered_stores__tenant_id=store.tenant_id)
            ).distinct()
        staff = staff_qs.first()
        if not staff:
            return Response({'error': 'Please select a valid staff member from your store/workspace.'}, status=status.HTTP_400_BAD_REQUEST)

        entry_type = (request.data.get('entry_type') or 'ADVANCE').upper()
        if entry_type not in ('ADVANCE', 'SALARY_PAYOUT'):
            return Response({'error': 'Invalid entry_type.'}, status=status.HTTP_400_BAD_REQUEST)

        payment_mode = (request.data.get('payment_mode') or 'CASH_DRAWER').upper()
        if payment_mode not in ('CASH_DRAWER', 'PETTY_CASH', 'BANK_TRANSFER', 'UPI'):
            payment_mode = 'CASH_DRAWER'

        local_today = timezone.localtime(timezone.now()).date()
        entry_date_raw = request.data.get('entry_date')
        try:
            entry_date = datetime.strptime(entry_date_raw, '%Y-%m-%d').date() if entry_date_raw else local_today
        except Exception:
            entry_date = local_today

        billing_period = request.data.get('billing_period') or entry_date.strftime('%Y-%m')
        payroll_channel = (request.data.get('channel') or '').upper().strip()
        if payroll_channel not in ('SHARED', 'ONLINE', 'POS'):
            payroll_channel = 'SHARED'
        raw_split = request.data.get('online_split_pct')
        online_split_pct = safe_decimal(raw_split, Decimal('50.00')) if raw_split not in (None, '') else Decimal('50.00')
        online_split_pct = max(Decimal('0.00'), min(Decimal('100.00'), online_split_pct))

        _ensure_month_unlocked(store, billing_period, "record payroll", channel=payroll_channel)
        notes = (request.data.get('notes') or '').strip()

        gross_salary = safe_decimal(request.data.get('gross_salary', 0), Decimal('0.00'))
        raw_paid = request.data.get('paid_amount')
        user = request.user if getattr(request.user, 'is_authenticated', False) else None
        staff_name = staff.name or staff.phone or f"Staff #{staff.id}"

        with transaction.atomic():
            advance_deducted = Decimal('0.00')
            unsettled_advances = StaffPayrollEntry.objects.none()

            if entry_type == 'SALARY_PAYOUT':
                unsettled_advances = StaffPayrollEntry.objects.filter(
                    staff=staff,
                    entry_type='ADVANCE',
                    is_settled_into_salary=False,
                )
                if store:
                    unsettled_advances = unsettled_advances.filter(Q(store=store) | Q(store__isnull=True))
                adv_sum = unsettled_advances.aggregate(s=Sum('paid_amount'))['s'] or Decimal('0.00')
                raw_deduct = request.data.get('deduct_advances', True)
                deduct_requested = raw_deduct is True or str(raw_deduct).strip().lower() not in ('false', '0', 'no')
                if deduct_requested:
                    if gross_salary > 0:
                        advance_deducted = min(gross_salary, adv_sum)
                    elif raw_paid in (None, ''):
                        advance_deducted = adv_sum
                    else:
                        advance_deducted = Decimal('0.00')
                paid_amount = (
                    safe_decimal(raw_paid, Decimal('0.00'))
                    if raw_paid not in (None, '')
                    else max(Decimal('0.00'), gross_salary - advance_deducted)
                )
            else:
                paid_amount = safe_decimal(raw_paid, Decimal('0.00'))
                if paid_amount <= Decimal('0.00'):
                    return Response({'error': 'Advance amount must be greater than 0.'}, status=status.HTTP_400_BAD_REQUEST)

            if paid_amount < Decimal('0.00') or (paid_amount == Decimal('0.00') and advance_deducted == Decimal('0.00')):
                return Response({'error': 'Paid amount must be greater than 0.'}, status=status.HTTP_400_BAD_REQUEST)

            linked_expense = None
            if paid_amount > Decimal('0.00'):
                payroll_cat, _ = ExpenseCategory.objects.get_or_create(
                    code='STAFF_PAYROLL',
                    defaults={'name': 'Staff Wages & Payroll', 'is_system_default': True},
                )
                title = (
                    f"Salary Advance - {staff_name}"
                    if entry_type == 'ADVANCE'
                    else f"Salary Payout ({billing_period}) - {staff_name}"
                )
                linked_expense = StoreExpense.objects.create(
                    store=store,
                    channel=payroll_channel,
                    online_split_pct=online_split_pct,
                    category=payroll_cat,
                    title=title[:198],
                    amount=paid_amount,
                    paid_amount=paid_amount,
                    billing_period=billing_period,
                    expense_date=entry_date,
                    paid_date=entry_date,
                    payment_status='PAID',
                    payment_mode=payment_mode,
                    payee_name=staff_name[:148],
                    notes=notes or (
                        f"Gross ₹{gross_salary}, Advance adjusted ₹{advance_deducted}"
                        if entry_type == 'SALARY_PAYOUT' and advance_deducted > 0
                        else 'Staff payroll disbursement'
                    ),
                    created_by=user,
                )
                sync_store_expense_to_shift(linked_expense, user=user)

            if entry_type == 'SALARY_PAYOUT' and advance_deducted > Decimal('0.00'):
                if advance_deducted >= adv_sum:
                    unsettled_advances.update(is_settled_into_salary=True)
                else:
                    rem_to_settle = advance_deducted
                    for adv in unsettled_advances.order_by('entry_date', 'id'):
                        adv_amt = Decimal(str(adv.paid_amount or 0))
                        if rem_to_settle >= adv_amt:
                            adv.is_settled_into_salary = True
                            adv.save(update_fields=['is_settled_into_salary'])
                            rem_to_settle -= adv_amt
                        else:
                            break

            entry = StaffPayrollEntry.objects.create(
                store=store,
                staff=staff,
                entry_type=entry_type,
                channel=payroll_channel,
                online_split_pct=online_split_pct,
                billing_period=billing_period,
                entry_date=entry_date,
                gross_salary=gross_salary if entry_type == 'SALARY_PAYOUT' else Decimal('0.00'),
                advance_deducted=advance_deducted,
                paid_amount=paid_amount,
                payment_mode=payment_mode,
                notes=notes,
                linked_expense=linked_expense,
                is_settled_into_salary=(entry_type == 'SALARY_PAYOUT'),
                created_by=user,
            )

        return Response(StaffPayrollEntrySerializer(entry, context={'request': request}).data, status=status.HTTP_201_CREATED)

    def perform_update(self, serializer):
        instance = self.get_object()
        _ensure_month_unlocked(instance.store, instance.billing_period, "edit payroll", channel=instance.channel)
        new_period = serializer.validated_data.get('billing_period') or instance.billing_period
        new_channel = serializer.validated_data.get('channel') or instance.channel
        if new_period != instance.billing_period or new_channel != instance.channel:
            _ensure_month_unlocked(instance.store, new_period, "move payroll into a locked month", channel=new_channel)
        entry = serializer.save()
        if entry.linked_expense_id:
            exp = entry.linked_expense
            exp.channel = entry.channel
            exp.online_split_pct = entry.online_split_pct
            exp.amount = entry.paid_amount
            exp.paid_amount = entry.paid_amount
            exp.billing_period = entry.billing_period
            exp.expense_date = entry.entry_date
            exp.paid_date = entry.entry_date
            exp.payment_mode = entry.payment_mode
            exp.save()
            sync_store_expense_to_shift(exp, user=self.request.user)

    def perform_destroy(self, instance):
        _ensure_month_unlocked(instance.store, instance.billing_period, "delete payroll", channel=instance.channel)
        with transaction.atomic():
            rem_adv = Decimal(str(instance.advance_deducted or 0))
            if instance.entry_type == 'SALARY_PAYOUT' and rem_adv > Decimal('0.00'):
                adv_qs = StaffPayrollEntry.objects.filter(
                    staff=instance.staff,
                    billing_period__lte=instance.billing_period,
                    entry_type='ADVANCE',
                    is_settled_into_salary=True,
                )
                if instance.store_id:
                    adv_qs = adv_qs.filter(Q(store_id=instance.store_id) | Q(store__isnull=True))
                for adv in adv_qs.order_by('-entry_date', '-id'):
                    if rem_adv <= Decimal('0.00'):
                        break
                    adv.is_settled_into_salary = False
                    adv.save(update_fields=['is_settled_into_salary'])
                    rem_adv -= Decimal(str(adv.paid_amount or 0))
            linked_exp = instance.linked_expense
            instance.delete()
            if linked_exp:
                remove_expense_shift_tx(linked_exp)
                linked_exp.delete()
