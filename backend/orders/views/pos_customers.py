import logging
from datetime import timedelta
from decimal import Decimal

from django.db import models as django_models, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

try:
    import razorpay
except ImportError:
    razorpay = None

from rest_framework.permissions import SAFE_METHODS
from core.permissions import IsCashierOrAbove, IsManagerOrAdmin, IsAccountantOrAdmin
from ..models import Order, OrderPayment, PayLaterLedger, PayLaterReminderLog, PosCustomer
from ..loyalty_service import sync_customer_loyalty_cache
from ..serializers import PayLaterLedgerSerializer, PayLaterReminderLogSerializer, PosCustomerSerializer

logger = logging.getLogger(__name__)

from exidash_backend.pagination import AdminPagination
from core.utils.security import sanitize_csv_row
from .helpers import _parse_pos_int, _to_finite_decimal


class PosCustomerViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCashierOrAbove]
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'phone', 'address', 'notes']
    serializer_class = PosCustomerSerializer
    pagination_class = AdminPagination

    def get_permissions(self):
        if self.action in (
            'set_credit_limit', 'bulk_set_limit',
            'reassign_debit', 'undo_debit',
            'bulk_send_reminders', 'add_opening_balance', 'sync_from_orders',
        ):
            return [IsManagerOrAdmin()]
        if self.request.method in SAFE_METHODS:
            from rest_framework.permissions import BasePermission
            class _ReadOrCashier(BasePermission):
                def has_permission(self, req, view):
                    return IsCashierOrAbove().has_permission(req, view) or IsAccountantOrAdmin().has_permission(req, view)
            return [_ReadOrCashier()]
        return [IsCashierOrAbove()]

    @staticmethod
    def _annotate_activity(qs):
        from django.db.models import Subquery, OuterRef, Case, When, Value, F, Count, Sum, DecimalField
        from django.db.models.functions import Coalesce

        last_manual_debit_sq = Subquery(
            PayLaterLedger.objects.filter(customer=OuterRef('pk'), type='DEBIT', order__isnull=True)
            .order_by('-created_at', '-id')
            .values('created_at')[:1]
        )
        last_customer_order_sq = Subquery(
            Order.objects.filter(
                Q(paylaterledger__customer=OuterRef('pk'))
                | Q(customer_phone=OuterRef('phone'), tenant_id=OuterRef('tenant_id'))
            )
            .exclude(status='CANCELLED')
            .order_by('-created_at', '-id')
            .values('created_at')[:1]
        )
        last_credit_sq = Subquery(
            PayLaterLedger.objects.filter(customer=OuterRef('pk'), type='CREDIT')
            .order_by('-created_at', '-id')
            .values('created_at')[:1]
        )
        last_reminder_at_sq = Subquery(
            PayLaterReminderLog.objects.filter(customer=OuterRef('pk'))
            .order_by('-created_at', '-id')
            .values('created_at')[:1]
        )
        last_reminder_ch_sq = Subquery(
            PayLaterReminderLog.objects.filter(customer=OuterRef('pk'))
            .order_by('-created_at', '-id')
            .values('channel')[:1]
        )
        orders_count_sq = Subquery(
            PayLaterLedger.objects.filter(customer=OuterRef('pk'), type='DEBIT')
            .values('customer')
            .annotate(c=Count('id'))
            .values('c')[:1],
            output_field=django_models.IntegerField(),
        )
        pos_bills_count_sq = Subquery(
            Order.objects.filter(customer_phone=OuterRef('phone'), tenant_id=OuterRef('tenant_id'), order_type='OFFLINE')
            .exclude(status='CANCELLED')
            .order_by().annotate(_g=Value(1)).values('_g')
            .annotate(c=Count('id'))
            .values('c')[:1],
            output_field=django_models.IntegerField(),
        )
        pos_total_spent_sq = Subquery(
            Order.objects.filter(customer_phone=OuterRef('phone'), tenant_id=OuterRef('tenant_id'), order_type='OFFLINE')
            .exclude(status='CANCELLED')
            .order_by().annotate(_g=Value(1)).values('_g')
            .annotate(s=Sum('total_amount'))
            .values('s')[:1],
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )

        qs = qs.annotate(
            _last_manual_debit_at=last_manual_debit_sq,
            _last_customer_order_at=last_customer_order_sq,
            _last_credit_at=last_credit_sq,
            _last_reminder_at=last_reminder_at_sq,
            _last_reminder_channel=last_reminder_ch_sq,
            _orders_count=Coalesce(orders_count_sq, Value(0)),
            _pos_bills_count=Coalesce(pos_bills_count_sq, Value(0)),
            _pos_total_spent=Coalesce(pos_total_spent_sq, Value(Decimal('0.00'))),
        )
        return qs.annotate(
            _last_order_at=Case(
                When(
                    _last_customer_order_at__isnull=False,
                    _last_manual_debit_at__isnull=False,
                    _last_customer_order_at__gte=F('_last_manual_debit_at'),
                    then=F('_last_customer_order_at'),
                ),
                When(_last_manual_debit_at__isnull=False, then=F('_last_manual_debit_at')),
                When(_last_customer_order_at__isnull=False, then=F('_last_customer_order_at')),
                default=Value(None, output_field=django_models.DateTimeField()),
                output_field=django_models.DateTimeField(),
            )
        )

    def get_queryset(self):
        from django.db.models import F
        from core.utils.stores import parse_store_id
        from core.utils.tenant_scope import filter_queryset_by_tenant

        qs = filter_queryset_by_tenant(self._annotate_activity(PosCustomer.objects.all()), self.request)

        store_id = parse_store_id(self.request.query_params.get('store_id') or self.request.query_params.get('store'))
        if store_id:
            qs = qs.filter(Q(ledger__order__store_id=store_id) | Q(ledger__isnull=True)).distinct()

        dormant_days = str(self.request.query_params.get('dormant_days') or '').strip().lower()
        if dormant_days == 'never':
            qs = qs.filter(_last_order_at__isnull=True)
        elif dormant_days.isdigit() and int(dormant_days) > 0:
            cutoff = timezone.now() - timedelta(days=int(dormant_days))
            qs = qs.filter(_last_order_at__isnull=False, _last_order_at__lt=cutoff)

        has_due = str(self.request.query_params.get('has_due') or '').strip().lower()
        if has_due in ('true', '1', 'yes'):
            qs = qs.filter(total_due__gt=Decimal('0.00'))
        elif has_due in ('false', '0', 'no'):
            qs = qs.filter(total_due__lte=Decimal('0.00'))

        has_loyalty = str(self.request.query_params.get('has_loyalty') or '').strip().lower()
        if has_loyalty in ('true', '1', 'yes'):
            qs = qs.filter(lifetime_eligible_spend__gt=Decimal('0.00'))

        sort_param = str(self.request.query_params.get('sort') or '').strip().lower()
        if sort_param == 'oldest_order':
            return qs.order_by(F('_last_order_at').asc(nulls_last=True), '-total_due', '-updated_at')
        if sort_param == 'newest_order':
            return qs.order_by(F('_last_order_at').desc(nulls_last=True), '-updated_at')
        if sort_param == 'highest_due':
            return qs.order_by('-total_due', F('_last_order_at').asc(nulls_last=True), '-updated_at')
        if sort_param == 'top_spend':
            return qs.order_by('-_pos_total_spent', '-_pos_bills_count', 'name')
        if sort_param == 'most_visits':
            return qs.order_by('-_pos_bills_count', '-_pos_total_spent', 'name')
        if sort_param == 'name':
            return qs.order_by('name', 'phone')
        return qs.order_by('-updated_at')

    @staticmethod
    def _is_limit_authorized(user):
        return bool(
            getattr(user, 'is_superuser', False)
            or getattr(user, 'role', '') in ['ADMIN', 'CEO', 'MANAGER']
        )

    def perform_create(self, serializer):
        from core.utils.tenant_scope import resolve_create_tenant
        if serializer.validated_data.get('credit_limit') is not None and not self._is_limit_authorized(self.request.user):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('Only Managers or Admins can set credit limits.')
        serializer.save(tenant=resolve_create_tenant(self.request))

    def perform_update(self, serializer):
        obj = self.get_object()
        old_phone = obj.phone
        old_name = obj.name
        if (
            'credit_limit' in serializer.validated_data
            and serializer.validated_data['credit_limit'] != obj.credit_limit
            and not self._is_limit_authorized(self.request.user)
        ):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('Only Managers or Admins can update credit limits.')
        instance = serializer.save()
        new_phone = instance.phone
        new_name = instance.name
        if (old_phone and old_phone != new_phone) or (old_name and old_name != new_name):
            ord_qs = Order.objects.filter(customer_phone=old_phone)
            if instance.tenant_id:
                ord_qs = ord_qs.filter(tenant_id=instance.tenant_id)
            ord_qs.update(customer_phone=new_phone, customer_name=new_name)

    def destroy(self, request, *args, **kwargs):
        user_role = getattr(request.user, 'role', '')
        if user_role not in ['ADMIN', 'CEO', 'MANAGER'] and not getattr(request.user, 'is_superuser', False):
            return Response(
                {"error": "Permission Denied: Only Managers and Admins can delete customer accounts."},
                status=status.HTTP_403_FORBIDDEN
            )
        customer = self.get_object()
        due = customer.total_due if customer.total_due is not None else Decimal('0.00')
        if due != Decimal('0.00'):
            return Response({
                'error': f'Cannot delete customer with non-zero balance (₹{due:.2f}). Please settle their balance to ₹0.00 first.'
            }, status=status.HTTP_400_BAD_REQUEST)
        if customer.ledger.exists():
            return Response({
                'error': 'Cannot permanently delete a customer with existing Pay Later ledger history (audit trail protection).'
            }, status=status.HTTP_400_BAD_REQUEST)
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=['get'])
    def ledger(self, request, pk=None):
        customer = self.get_object()
        ledgers = customer.ledger.all().order_by('-created_at')
        return Response(PayLaterLedgerSerializer(ledgers, many=True).data)

    @action(detail=True, methods=['get'], url_path='passbook_pdf')
    def passbook_pdf(self, request, pk=None):
        customer = self.get_object()
        from django.http import HttpResponse
        from ..passbook import generate_customer_passbook_pdf
        from core.utils.stores import resolve_request_store
        store = resolve_request_store(request)
        pdf_bytes = generate_customer_passbook_pdf(customer, store=store)
        clean_name = "".join([c if c.isalnum() else "_" for c in (customer.name or "Customer")])
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="{clean_name}_Passbook_A4.pdf"'
        response['Cache-Control'] = 'no-store, private'
        return response

    @action(detail=True, methods=['post', 'patch'], url_path='set_credit_limit', permission_classes=[IsManagerOrAdmin])
    def set_credit_limit(self, request, pk=None):
        customer = self.get_object()
        raw_limit = request.data.get('credit_limit')
        if raw_limit is None or raw_limit == '' or str(raw_limit).strip().lower() in ('null', 'none'):
            customer.credit_limit = None
        else:
            try:
                from decimal import Decimal
                val = Decimal(str(raw_limit))
                if val < 0:
                    return Response({'error': 'Credit limit cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
                customer.credit_limit = val
            except (ValueError, TypeError, ArithmeticError):
                return Response({'error': 'Invalid credit limit value.'}, status=status.HTTP_400_BAD_REQUEST)
        customer.save()
        serializer = self.get_serializer(customer)
        return Response({
            'message': 'Credit limit updated successfully',
            'customer': serializer.data
        })

    @action(detail=False, methods=['post'], url_path='bulk_set_limit', permission_classes=[IsManagerOrAdmin])
    def bulk_set_limit(self, request):
        raw_limit = request.data.get('credit_limit')
        customer_ids = request.data.get('customer_ids', [])
        apply_to_all = request.data.get('apply_to_all', False)

        if raw_limit is None or raw_limit == '' or str(raw_limit).strip().lower() in ('null', 'none'):
            val = None
        else:
            val = _to_finite_decimal(raw_limit)
            if val is None or val < Decimal('0.00'):
                return Response({'error': 'Invalid non-negative credit limit value.'}, status=status.HTTP_400_BAD_REQUEST)

        from core.utils.tenant_scope import filter_queryset_by_tenant
        base_qs = filter_queryset_by_tenant(PosCustomer.objects.all(), request)
        if apply_to_all:
            updated_count = base_qs.update(credit_limit=val)
        elif isinstance(customer_ids, list) and customer_ids:
            clean_ids = [cid for cid in (_parse_pos_int(x) for x in customer_ids) if cid]
            if not clean_ids:
                return Response({'error': 'No valid customer IDs provided.'}, status=status.HTTP_400_BAD_REQUEST)
            updated_count = base_qs.filter(id__in=clean_ids).update(credit_limit=val)
        else:
            return Response({'error': 'Please select customers or choose apply to all.'}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            'message': f'Credit limit updated for {updated_count} customers.',
            'updated_count': updated_count,
            'credit_limit': float(val) if val is not None else None
        })

    @action(detail=True, methods=['post'])
    def receive_payment(self, request, pk=None):
        customer_obj = self.get_object()
        amount_dec = _to_finite_decimal(request.data.get('amount'))
        payment_method = str(request.data.get('payment_method', 'CASH') or 'CASH').strip().upper()
        reference = str(request.data.get('reference') or request.data.get('transaction_reference') or '').strip()
        notes = str(request.data.get('notes') or '').strip()
        
        if amount_dec is None or amount_dec <= Decimal('0.00'):
            return Response({'error': 'Amount must be a finite positive number.'}, status=status.HTTP_400_BAD_REQUEST)
        amount_dec = amount_dec.quantize(Decimal('0.01'))

        desc_parts = [f'Payment Received via {payment_method}']
        if reference:
            desc_parts.append(f'Ref: {reference}')
        if notes:
            desc_parts.append(notes)
        description = ' · '.join(desc_parts)

        from core.utils.stores import resolve_authorized_store_id
        from core.admin_views.accounting import _ensure_month_unlocked
        from warehouse.models import Store as WhStore
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        store = WhStore.objects.filter(id=sid).first() if sid else getattr(request.user, 'store', None)
        _ensure_month_unlocked(store, timezone.localtime(timezone.now()).strftime('%Y-%m'), "record Pay Later payments", channel='POS')
        counter_name = str(request.data.get('counter_name') or '').strip() or None

        with transaction.atomic():
            customer = PosCustomer.objects.select_for_update().get(pk=customer_obj.pk)
            curr_due = customer.total_due if customer.total_due is not None else Decimal('0.00')
            customer.total_due = curr_due - amount_dec
            customer.save(update_fields=['total_due', 'updated_at'])

            entry = PayLaterLedger.objects.create(
                customer=customer,
                amount=amount_dec,
                type='CREDIT',
                description=description
            )
            sync_customer_loyalty_cache(customer)

            if payment_method in ('CASH', 'COD'):
                from core.accounting_services import record_shift_cash_movement
                eff_store = store
                if not eff_store:
                    last_debit = PayLaterLedger.objects.filter(customer=customer, order__store__isnull=False).select_related('order__store').order_by('-created_at').first()
                    eff_store = last_debit.order.store if last_debit and last_debit.order else None
                record_shift_cash_movement(
                    store=eff_store,
                    amount=amount_dec,
                    tx_type='CASH_IN',
                    reason=f"Pay Later Recovery (CASH): {customer.name or customer.phone}",
                    user=request.user,
                    counter_name=counter_name,
                )

        return Response({
            'message': 'Payment received successfully',
            'ledger_id': entry.id,
            'total_due': float(customer.total_due),
            'available_credit': float(customer.available_credit) if customer.available_credit is not None else None,
            'is_credit_exceeded': customer.is_credit_exceeded
        })

    @action(detail=True, methods=['post'], url_path='revert_payment', permission_classes=[IsCashierOrAbove])
    def revert_payment(self, request, pk=None):
        """Revert a mistaken Pay Later payment recovery (Cashiers allowed within 5 minutes; Managers/Admins anytime; always logged to AuditLog)."""
        customer_obj = self.get_object()
        ledger_id = _parse_pos_int(request.data.get('ledger_id'))
        reason = str(request.data.get('reason') or '').strip()
        if not ledger_id:
            return Response({'error': 'Valid ledger_id is required.'}, status=status.HTTP_400_BAD_REQUEST)

        from core.models import AuditLog
        is_manager = bool(
            getattr(request.user, 'is_superuser', False)
            or getattr(request.user, 'role', '') in ('ADMIN', 'CEO', 'MANAGER')
        )

        with transaction.atomic():
            customer = PosCustomer.objects.select_for_update().get(pk=customer_obj.pk)
            ledger_entry = customer.ledger.select_for_update().filter(id=ledger_id, type='CREDIT').first()
            if not ledger_entry:
                return Response({'error': 'Credit payment transaction not found for this customer.'}, status=status.HTTP_404_NOT_FOUND)

            orig_desc = str(ledger_entry.description or '')
            if ledger_entry.order_id is not None or orig_desc.lower().startswith('return/refund'):
                return Response(
                    {'error': 'Order return/refund credits cannot be reverted here. Manage them through Bills & Returns.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            from core.admin_views.accounting import _ensure_month_unlocked
            store = getattr(request.user, 'store', None)
            if not store:
                last_debit = PayLaterLedger.objects.filter(customer=customer, order__store__isnull=False).select_related('order__store').order_by('-created_at').first()
                store = last_debit.order.store if last_debit and last_debit.order else None
            entry_period = timezone.localtime(ledger_entry.created_at).strftime('%Y-%m')
            _ensure_month_unlocked(store, entry_period, "revert Pay Later payment", channel='POS')

            elapsed_seconds = max(0, int((timezone.now() - ledger_entry.created_at).total_seconds()))
            if not is_manager and elapsed_seconds > 300:
                mins = max(5, elapsed_seconds // 60)
                return Response(
                    {
                        'error': (
                            f'5-minute self-revert window expired ({mins} min ago). '
                            'Please ask a Manager or Admin to revert older payment entries.'
                        )
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            amount = Decimal(str(ledger_entry.amount))
            desc_upper = orig_desc.upper()
            customer.total_due = (customer.total_due or Decimal('0.00')) + amount
            customer.save(update_fields=['total_due', 'updated_at'])

            # Reverse posted Double-Entry GL journal if this recovery was already synced
            try:
                from accounting.models import JournalEntry
                from accounting.services import post_journal
                orig_je = (
                    JournalEntry.objects.select_for_update()
                    .filter(reference_type='PAY_LATER_RECOVERY', reference_id=str(ledger_id), is_reversed=False)
                    .prefetch_related('lines__account')
                    .first()
                )
                if orig_je:
                    rev_lines = [
                        {'account': ln.account, 'debit': ln.credit, 'credit': ln.debit, 'narration': f'Reverted: {ln.narration}'[:200]}
                        for ln in orig_je.lines.all()
                    ]
                    if rev_lines:
                        post_journal(
                            tenant=orig_je.tenant,
                            store=orig_je.store,
                            entry_date=timezone.localdate(),
                            reference_type='REVERSAL',
                            reference_id=str(orig_je.id),
                            description=f'Reversal of Pay Later Recovery #{ledger_id}',
                            lines=rev_lines,
                            created_by=request.user,
                        )
                        orig_je.is_reversed = True
                        orig_je.save(update_fields=['is_reversed'])
            except Exception:
                pass

            ledger_entry.delete()
            sync_customer_loyalty_cache(customer)

            if 'VIA CASH' in desc_upper or 'VIA COD' in desc_upper:
                from core.accounting_services import record_shift_cash_movement
                record_shift_cash_movement(
                    store=store,
                    amount=amount,
                    tx_type='CASH_OUT',
                    reason=f"Reverted Pay Later Cash Receipt: {customer.name or customer.phone}" + (f" ({reason})" if reason else ""),
                    user=request.user,
                )

            actor = request.user
            AuditLog.objects.create(
                tenant_id=customer.tenant_id,
                store=store,
                actor=actor if getattr(actor, 'is_authenticated', False) else None,
                actor_name=getattr(actor, 'name', '') or getattr(actor, 'username', ''),
                actor_role=getattr(actor, 'role', ''),
                action='PAY_LATER_REVERT_PAYMENT',
                target_model='PayLaterLedger',
                target_id=str(ledger_id),
                summary=(
                    f"Reverted ₹{amount:.2f} Pay Later payment for {customer.name} ({customer.phone})"
                    + (f" — {reason}" if reason else "")
                )[:255],
                changes={
                    'ledger_id': ledger_id,
                    'customer_id': customer.id,
                    'customer': customer.name,
                    'phone': customer.phone,
                    'reverted_amount': float(amount),
                    'new_total_due': float(customer.total_due),
                    'original_description': orig_desc,
                    'elapsed_seconds': elapsed_seconds,
                    'within_5min_window': elapsed_seconds <= 300,
                    'reason': reason,
                },
            )

        return Response({
            'message': f'Payment of ₹{amount:.2f} successfully reverted and recorded in Audit Logs.',
            'total_due': float(customer.total_due),
            'available_credit': float(customer.available_credit) if customer.available_credit is not None else None,
            'is_credit_exceeded': customer.is_credit_exceeded
        })

    @action(detail=True, methods=['post'], url_path='add_opening_balance', permission_classes=[IsManagerOrAdmin])
    def add_opening_balance(self, request, pk=None):
        """Record a manual customer credit / opening balance debit (Manager/Admin only)."""
        customer_obj = self.get_object()
        amount_dec = _to_finite_decimal(request.data.get('amount'))
        notes = str(request.data.get('notes') or request.data.get('description') or '').strip()
        if amount_dec is None or amount_dec <= Decimal('0.00'):
            return Response({'error': 'Amount must be a positive number.'}, status=status.HTTP_400_BAD_REQUEST)
        amount_dec = amount_dec.quantize(Decimal('0.01'))
        description = f"Opening / Manual Balance: {notes}" if notes else "Opening / Manual Credit Balance"

        with transaction.atomic():
            customer = PosCustomer.objects.select_for_update().get(pk=customer_obj.pk)
            curr_due = customer.total_due if customer.total_due is not None else Decimal('0.00')
            customer.total_due = curr_due + amount_dec
            customer.save(update_fields=['total_due', 'updated_at'])
            entry = PayLaterLedger.objects.create(
                customer=customer,
                amount=amount_dec,
                type='DEBIT',
                description=description,
            )
            sync_customer_loyalty_cache(customer)

        return Response({
            'message': f'Manual debit of ₹{amount_dec:.2f} added.',
            'ledger_id': entry.id,
            'total_due': float(customer.total_due),
            'available_credit': float(customer.available_credit) if customer.available_credit is not None else None,
            'is_credit_exceeded': customer.is_credit_exceeded,
        }, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='reassign_debit', permission_classes=[IsManagerOrAdmin])
    def reassign_debit(self, request, pk=None):
        """Transfer a mistaken Pay Later DEBIT entry (and linked Order) to the correct PosCustomer."""
        wrong_obj = self.get_object()
        ledger_id = _parse_pos_int(request.data.get('ledger_id'))
        target_id = _parse_pos_int(request.data.get('target_customer_id'))
        reason = str(request.data.get('reason') or '').strip()
        override_limit = bool(request.data.get('override_limit', False))

        if not ledger_id:
            return Response({'error': 'Valid ledger_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if not target_id:
            return Response({'error': 'Please select the correct target customer.'}, status=status.HTTP_400_BAD_REQUEST)
        if target_id == wrong_obj.id:
            return Response({'error': 'Target customer must be different from the current customer.'}, status=status.HTTP_400_BAD_REQUEST)

        from core.models import AuditLog

        with transaction.atomic():
            # Lock both customer rows in deterministic PK order to prevent deadlocks
            pks = sorted([wrong_obj.pk, target_id])
            locked = {
                c.pk: c
                for c in PosCustomer.objects.select_for_update().filter(pk__in=pks, tenant_id=wrong_obj.tenant_id)
            }
            wrong_cust = locked.get(wrong_obj.pk)
            target_cust = locked.get(target_id)
            if not wrong_cust or not target_cust:
                return Response({'error': 'Target customer not found in this store.'}, status=status.HTTP_404_NOT_FOUND)

            entry = PayLaterLedger.objects.select_for_update().filter(
                id=ledger_id, customer=wrong_cust, type='DEBIT'
            ).select_related('order').first()
            if not entry:
                return Response({'error': 'Pay Later debit entry not found for this customer.'}, status=status.HTTP_404_NOT_FOUND)

            amount = Decimal(str(entry.amount or '0.00')).quantize(Decimal('0.01'))
            new_target_due = (target_cust.total_due or Decimal('0.00')) + amount
            if (
                not override_limit
                and target_cust.credit_limit is not None
                and new_target_due > target_cust.credit_limit
            ):
                return Response({
                    'error': (
                        f"Transferring ₹{amount:.2f} would exceed {target_cust.name}'s credit limit "
                        f"(₹{target_cust.credit_limit:.2f}). Enable limit override to proceed."
                    )
                }, status=status.HTTP_400_BAD_REQUEST)

            wrong_cust.total_due = (wrong_cust.total_due or Decimal('0.00')) - amount
            target_cust.total_due = new_target_due
            wrong_cust.save(update_fields=['total_due', 'updated_at'])
            target_cust.save(update_fields=['total_due', 'updated_at'])

            tag = f"[Moved from {wrong_cust.name or wrong_cust.phone}" + (f" · {reason}" if reason else "") + "]"
            base_desc = str(entry.description or 'POS Bill').strip()
            entry.customer = target_cust
            entry.description = f"{base_desc} {tag}"[:255]
            entry.save(update_fields=['customer', 'description'])

            order = entry.order
            if order is not None:
                order.customer_phone = target_cust.phone
                order.customer_name = target_cust.name
                order.save(update_fields=['customer_phone', 'customer_name'])

            sync_customer_loyalty_cache(wrong_cust)
            sync_customer_loyalty_cache(target_cust)

            actor = request.user
            AuditLog.objects.create(
                tenant_id=wrong_cust.tenant_id,
                store=order.store if order else getattr(actor, 'store', None),
                actor=actor if getattr(actor, 'is_authenticated', False) else None,
                actor_name=getattr(actor, 'name', '') or getattr(actor, 'username', ''),
                actor_role=getattr(actor, 'role', ''),
                action='PAY_LATER_REASSIGN',
                target_model='PayLaterLedger',
                target_id=str(entry.id),
                summary=f"Moved ₹{amount:.2f} Pay Later debit from {wrong_cust.name} to {target_cust.name}"[:255],
                changes={
                    'ledger_id': entry.id,
                    'order_id': order.order_id if order else None,
                    'amount': float(amount),
                    'from_customer_id': wrong_cust.id,
                    'from_customer': wrong_cust.name,
                    'to_customer_id': target_cust.id,
                    'to_customer': target_cust.name,
                    'reason': reason,
                },
            )

        return Response({
            'message': f'₹{amount:.2f} moved from {wrong_cust.name} to {target_cust.name}.',
            'from_total_due': float(wrong_cust.total_due),
            'to_total_due': float(target_cust.total_due),
        })

    @action(detail=True, methods=['post'], url_path='undo_debit', permission_classes=[IsManagerOrAdmin])
    def undo_debit(self, request, pk=None):
        """Undo a mistaken Pay Later DEBIT entry (convert linked bill to CASH/UPI/CARD, or remove manual debit)."""
        cust_obj = self.get_object()
        ledger_id = _parse_pos_int(request.data.get('ledger_id'))
        settled_via = str(request.data.get('settled_via') or 'CASH').strip().upper()
        reason = str(request.data.get('reason') or '').strip()

        if not ledger_id:
            return Response({'error': 'Valid ledger_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if settled_via not in ('CASH', 'UPI', 'CARD', 'CHEQUE', 'REMOVE_ONLY'):
            return Response({'error': 'Invalid settlement mode.'}, status=status.HTTP_400_BAD_REQUEST)

        from core.models import AuditLog

        with transaction.atomic():
            customer = PosCustomer.objects.select_for_update().get(pk=cust_obj.pk)
            entry = customer.ledger.select_for_update().filter(id=ledger_id, type='DEBIT').select_related('order').first()
            if not entry:
                return Response({'error': 'Pay Later debit entry not found for this customer.'}, status=status.HTTP_404_NOT_FOUND)

            amount = Decimal(str(entry.amount or '0.00')).quantize(Decimal('0.01'))
            order = entry.order
            if order is not None and settled_via == 'REMOVE_ONLY':
                return Response(
                    {'error': 'This entry is linked to a POS bill. Choose CASH, UPI, CARD, or transfer it to another customer.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            customer.total_due = (customer.total_due or Decimal('0.00')) - amount
            customer.save(update_fields=['total_due', 'updated_at'])

            if order is not None and settled_via in ('CASH', 'UPI', 'CARD', 'CHEQUE'):
                pl_pays = list(OrderPayment.objects.select_for_update().filter(order=order, payment_method='PAY_LATER'))
                if pl_pays:
                    for p in pl_pays:
                        p.payment_method = settled_via
                        p.save(update_fields=['payment_method'])
                else:
                    OrderPayment.objects.create(order=order, amount=amount, payment_method=settled_via)

                distinct_methods = list(
                    OrderPayment.objects.filter(order=order).values_list('payment_method', flat=True).distinct()
                )
                order.payment_method = distinct_methods[0] if len(distinct_methods) == 1 else 'MIXED'
                order.save(update_fields=['payment_method'])

                # Only add ShiftTransaction CASH_IN if this order belongs to a CLOSED/older shift;
                # if it belongs to a currently OPEN shift, updating OrderPayment -> CASH already adds it to cash_sales (prevents 2x double-count!)
                order_on_open_shift = bool(
                    getattr(order, 'pos_shift_id', None)
                    and getattr(order.pos_shift, 'status', '') == 'OPEN'
                )
                if settled_via == 'CASH' and not order_on_open_shift:
                    from core.accounting_services import record_shift_cash_movement
                    record_shift_cash_movement(
                        store=order.store or getattr(request.user, 'store', None),
                        amount=amount,
                        tx_type='CASH_IN',
                        reason=f"Pay Later Undo -> CASH ({order.invoice_number or order.order_id})",
                        user=request.user,
                    )

            entry_desc = entry.description
            entry.delete()
            sync_customer_loyalty_cache(customer)

            actor = request.user
            AuditLog.objects.create(
                tenant_id=customer.tenant_id,
                store=order.store if order else getattr(actor, 'store', None),
                actor=actor if getattr(actor, 'is_authenticated', False) else None,
                actor_name=getattr(actor, 'name', '') or getattr(actor, 'username', ''),
                actor_role=getattr(actor, 'role', ''),
                action='PAY_LATER_UNDO_DEBIT',
                target_model='PayLaterLedger',
                target_id=str(ledger_id),
                summary=(
                    f"Undid ₹{amount:.2f} Pay Later debit for {customer.name} "
                    f"({'converted to ' + settled_via if order else 'manual debit removed'})"
                )[:255],
                changes={
                    'ledger_id': ledger_id,
                    'order_id': order.order_id if order else None,
                    'amount': float(amount),
                    'customer_id': customer.id,
                    'customer': customer.name,
                    'settled_via': settled_via,
                    'description': entry_desc,
                    'reason': reason,
                },
            )

        msg = (
            f'Pay Later debit of ₹{amount:.2f} removed and bill converted to {settled_via}.'
            if order else
            f'Manual Pay Later debit of ₹{amount:.2f} undone.'
        )
        return Response({
            'message': msg,
            'total_due': float(customer.total_due),
            'available_credit': float(customer.available_credit) if customer.available_credit is not None else None,
            'is_credit_exceeded': customer.is_credit_exceeded,
        })

    @action(detail=False, methods=['get'], url_path='export_csv')
    def export_csv(self, request):
        import csv
        from django.http import HttpResponse
        qs = self.get_queryset()
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="customer_pay_later_ledger_{timezone.localtime(timezone.now()).strftime("%Y%m%d")}.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'ID', 'Name', 'Phone', 'Address', 'Total Due (INR)', 'Credit Limit (INR)',
            'Available Credit (INR)', 'Orders Count', 'Last Order Date', 'Days Idle', 'Notes',
            'POS Bills', 'Total Billed (INR)', 'Loyalty Eligible Spend (INR)',
        ])
        now = timezone.now()
        for c in qs:
            due = float(c.total_due or 0)
            lim = float(c.credit_limit) if c.credit_limit is not None else None
            avail = max(0.0, lim - due) if lim is not None else ''
            last_dt = getattr(c, '_last_order_at', None)
            days_idle = (now - last_dt).days if last_dt else ''
            writer.writerow(sanitize_csv_row([
                c.id, c.name or '', c.phone or '', (c.address or '').replace('\n', ' '),
                f'{due:.2f}', f'{lim:.2f}' if lim is not None else 'Unlimited',
                f'{avail:.2f}' if avail != '' else 'Unlimited',
                getattr(c, '_orders_count', 0) or 0,
                timezone.localtime(last_dt).strftime('%Y-%m-%d %H:%M') if last_dt else 'Never',
                days_idle, (c.notes or '').replace('\n', ' '),
                getattr(c, '_pos_bills_count', 0) or 0,
                f'{float(getattr(c, "_pos_total_spent", 0) or 0):.2f}',
                f'{float(c.lifetime_eligible_spend or 0):.2f}',
            ]))
        return response

    @staticmethod
    def _collect_unregistered_order_phones(store_id=None, tenant_id=None):
        import re
        cust_qs = PosCustomer.objects.all()
        if tenant_id:
            cust_qs = cust_qs.filter(tenant_id=tenant_id)
        registered_digits = set()
        for p in cust_qs.values_list('phone', flat=True):
            digits = re.sub(r'\D', '', str(p or ''))
            if digits:
                registered_digits.add(digits[-10:] if len(digits) > 10 else digits)

        orders_qs = Order.objects.filter(order_type='OFFLINE').exclude(status='CANCELLED').exclude(
            customer_phone__isnull=True
        ).exclude(customer_phone='')
        if tenant_id:
            orders_qs = orders_qs.filter(Q(tenant_id=tenant_id) | Q(store__tenant_id=tenant_id))
        if store_id:
            orders_qs = orders_qs.filter(store_id=store_id)

        grouped = {}
        for row in orders_qs.values(
            'customer_phone', 'customer_name', 'total_amount', 'created_at'
        ).order_by('-created_at'):
            raw_phone = str(row['customer_phone'] or '').strip()
            digits = re.sub(r'\D', '', raw_phone)
            if not digits:
                continue
            norm = digits[-10:] if len(digits) > 10 else digits
            if norm in registered_digits:
                continue
            entry = grouped.get(norm)
            if not entry:
                is_dummy = len(norm) < 10 or len(set(norm)) == 1 or norm in ('0000000000', '0000000001', '1234567890')
                entry = {
                    'phone': norm,
                    'raw_phone': raw_phone,
                    'name': str(row['customer_name'] or '').strip(),
                    'bills_count': 0,
                    'total_spent': Decimal('0.00'),
                    'last_visit_at': row['created_at'],
                    'is_dummy': is_dummy,
                }
                grouped[norm] = entry
            if not entry['name'] and row['customer_name']:
                entry['name'] = str(row['customer_name']).strip()
            entry['bills_count'] += 1
            entry['total_spent'] += (row['total_amount'] or Decimal('0.00'))

        items = list(grouped.values())
        items.sort(key=lambda x: (x['is_dummy'], -x['bills_count'], -float(x['total_spent'])))
        for item in items:
            item['total_spent'] = float(item['total_spent'])
        return items

    @action(detail=False, methods=['get'], url_path='directory_summary')
    def directory_summary(self, request):
        from django.db.models import Sum
        from core.utils.stores import resolve_authorized_store_id
        from core.utils.tenant_scope import filter_queryset_by_tenant
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err

        orders_qs = filter_queryset_by_tenant(Order.objects.filter(order_type='OFFLINE').exclude(status='CANCELLED'), request)
        customers_qs = filter_queryset_by_tenant(self._annotate_activity(PosCustomer.objects.all()), request)
        if store_id:
            orders_qs = orders_qs.filter(store_id=store_id)
            customers_qs = customers_qs.filter(Q(ledger__order__store_id=store_id) | Q(ledger__isnull=True)).distinct()

        total_walkin_orders = orders_qs.count()
        orders_with_phone_qs = orders_qs.exclude(customer_phone__isnull=True).exclude(customer_phone='')
        orders_with_phone = orders_with_phone_qs.count()
        unique_phones_in_orders = orders_with_phone_qs.values('customer_phone').distinct().count()

        from core.utils.tenant_scope import get_request_tenant_id
        req_tid = get_request_tenant_id(request)
        unregistered_items = self._collect_unregistered_order_phones(store_id=store_id, tenant_id=req_tid)
        syncable_count = sum(1 for item in unregistered_items if not item['is_dummy'])

        agg = customers_qs.aggregate(
            total_loyalty_spend=Sum('lifetime_eligible_spend'),
            total_due=Sum('total_due'),
        )
        total_registered = customers_qs.count()
        customers_with_due = customers_qs.filter(total_due__gt=Decimal('0.00')).count()
        repeat_customers = customers_qs.filter(_pos_bills_count__gte=2).count()

        capture_rate = round((orders_with_phone / total_walkin_orders) * 100, 1) if total_walkin_orders > 0 else 0.0

        return Response({
            'total_registered': total_registered,
            'total_walkin_orders': total_walkin_orders,
            'orders_with_phone': orders_with_phone,
            'phone_capture_rate': capture_rate,
            'unique_phones_in_orders': unique_phones_in_orders,
            'unregistered_phones_count': len(unregistered_items),
            'syncable_phones_count': syncable_count,
            'repeat_customers': repeat_customers,
            'total_loyalty_spend': float(agg['total_loyalty_spend'] or 0),
            'customers_with_due': customers_with_due,
            'total_due': float(agg['total_due'] or 0),
        })

    @action(detail=False, methods=['get'], url_path='unregistered_phones')
    def unregistered_phones(self, request):
        from core.utils.stores import resolve_authorized_store_id
        from core.utils.tenant_scope import get_request_tenant_id
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        items = self._collect_unregistered_order_phones(store_id=store_id, tenant_id=get_request_tenant_id(request))
        return Response({'count': len(items), 'results': items})

    @action(detail=False, methods=['post'], url_path='sync_from_orders', permission_classes=[IsManagerOrAdmin])
    def sync_from_orders(self, request):
        from core.utils.stores import resolve_authorized_store_id
        from core.utils.tenant_scope import resolve_create_tenant
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        tenant = resolve_create_tenant(request)
        items = self._collect_unregistered_order_phones(store_id=store_id, tenant_id=tenant.id if tenant else None)
        created = 0
        skipped_dummy = 0
        with transaction.atomic():
            for item in items:
                if item['is_dummy']:
                    skipped_dummy += 1
                    continue
                phone = item['phone']
                name = item['name'] or f"Customer {phone[-4:]}"
                _, was_created = PosCustomer.objects.get_or_create(
                    tenant=tenant,
                    phone=phone,
                    defaults={'name': name, 'total_due': Decimal('0.00')},
                )
                if was_created:
                    created += 1
        return Response({
            'message': f'Synced {created} customer profile(s) from POS bills.',
            'created': created,
            'skipped_dummy': skipped_dummy,
        })

    @action(detail=True, methods=['get'], url_path='orders')
    def orders(self, request, pk=None):
        from django.db.models import Count
        from core.utils.stores import resolve_authorized_store_id
        customer = self.get_object()
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err

        qs = Order.objects.filter(
            Q(customer_phone=customer.phone) | Q(paylaterledger__customer=customer),
            order_type='OFFLINE',
        )
        if customer.tenant_id:
            qs = qs.filter(Q(tenant_id=customer.tenant_id) | Q(store__tenant_id=customer.tenant_id))
        qs = qs.select_related('store').prefetch_related('payments', 'paylaterledger_set').annotate(
            _items_count=Count('items', distinct=True)
        ).distinct().order_by('-created_at', '-id')
        if store_id:
            qs = qs.filter(store_id=store_id)

        results = []
        for o in qs[:100]:
            has_pay_later = (
                o.payment_method == 'PAY_LATER'
                or any(p.payment_method == 'PAY_LATER' for p in o.payments.all())
                or any(l.type == 'DEBIT' for l in o.paylaterledger_set.all())
            )
            results.append({
                'id': o.id,
                'order_id': o.order_id,
                'invoice_number': o.invoice_number,
                'total_amount': float(o.total_amount or 0),
                'discount_amount': float(o.discount_amount or 0),
                'payment_method': o.payment_method,
                'has_pay_later': has_pay_later,
                'status': o.status,
                'store_name': o.store.name if o.store else '',
                'items_count': o._items_count or 0,
                'loyalty_milestone_name': getattr(o, 'loyalty_milestone_name', '') or '',
                'created_at': o.created_at,
            })
        return Response({'count': len(results), 'results': results})

    @action(detail=False, methods=['get'])
    def stats(self, request):
        from core.utils.stores import resolve_authorized_store_id
        from core.utils.tenant_scope import filter_queryset_by_tenant
        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err

        customers_qs = filter_queryset_by_tenant(PosCustomer.objects.all(), request)
        ledgers_qs = PayLaterLedger.objects.filter(customer__in=customers_qs)

        if store_id:
            store_cust_ids = customers_qs.filter(
                Q(ledger__order__store_id=store_id) | Q(ledger__isnull=True)
            ).values_list('id', flat=True).distinct()
            customers_qs = customers_qs.filter(id__in=store_cust_ids)
            ledgers_qs = ledgers_qs.filter(customer_id__in=store_cust_ids)

        from django.db.models import Sum
        total_due = customers_qs.aggregate(total=Sum('total_due'))['total'] or 0
        customers_with_due = customers_qs.filter(total_due__gt=0).count()
        total_customers = customers_qs.count()

        annotated_qs = self._annotate_activity(customers_qs)
        now = timezone.now()
        dormant_7_count = annotated_qs.filter(_last_order_at__isnull=False, _last_order_at__lt=now - timedelta(days=7)).count()
        dormant_15_count = annotated_qs.filter(_last_order_at__isnull=False, _last_order_at__lt=now - timedelta(days=15)).count()
        dormant_30_count = annotated_qs.filter(_last_order_at__isnull=False, _last_order_at__lt=now - timedelta(days=30)).count()
        dormant_due_30_count = annotated_qs.filter(total_due__gt=Decimal('0.00'), _last_order_at__isnull=False, _last_order_at__lt=now - timedelta(days=30)).count()
        never_ordered_count = annotated_qs.filter(_last_order_at__isnull=True).count()

        total_credit_limit_extended = customers_qs.filter(credit_limit__isnull=False).aggregate(total=Sum('credit_limit'))['total'] or 0
        customers_with_limit_count = customers_qs.filter(credit_limit__isnull=False).count()
        customers_limit_exceeded_count = customers_qs.filter(
            credit_limit__isnull=False
        ).filter(
            django_models.Q(credit_limit=Decimal('0.00'), total_due__gt=Decimal('0.00')) |
            django_models.Q(credit_limit__gt=Decimal('0.00'), total_due__gte=django_models.F('credit_limit'))
        ).count()

        local_now = timezone.localtime(timezone.now())
        today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_end = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)

        # Exclude return/refund/cancel credits so they never inflate cash recovery totals
        today_collections = ledgers_qs.filter(
            type='CREDIT',
            created_at__gte=today_start,
            created_at__lte=today_end
        ).exclude(
            Q(description__icontains='Return/Refund') |
            Q(description__icontains='Refund') |
            Q(description__icontains='Cancel')
        ).aggregate(total=Sum('amount'))['total'] or 0

        today_returns_adjusted = ledgers_qs.filter(
            type='CREDIT',
            created_at__gte=today_start,
            created_at__lte=today_end
        ).filter(
            Q(description__icontains='Return/Refund') |
            Q(description__icontains='Refund') |
            Q(description__icontains='Cancel')
        ).aggregate(total=Sum('amount'))['total'] or 0

        today_credit_sales = ledgers_qs.filter(
            type='DEBIT',
            created_at__gte=today_start,
            created_at__lte=today_end
        ).aggregate(total=Sum('amount'))['total'] or 0

        # True FIFO Unpaid-Debit AR Aging Buckets (oldest unpaid debt stays in its true aging bucket!)
        aging = {
            'd0_7': {'count': 0, 'amount': 0.0},
            'd8_30': {'count': 0, 'amount': 0.0},
            'd31_60': {'count': 0, 'amount': 0.0},
            'd60_plus': {'count': 0, 'amount': 0.0},
        }
        due_custs = list(customers_qs.filter(total_due__gt=Decimal('0.00')).values_list('id', 'total_due', 'updated_at'))
        if due_custs:
            due_ids = [cid for cid, _, _ in due_custs]
            debits_by_cust = {}
            for cid, amt, c_at in (
                PayLaterLedger.objects.filter(customer_id__in=due_ids, type='DEBIT')
                .order_by('-created_at', '-id')
                .values_list('customer_id', 'amount', 'created_at')
            ):
                debits_by_cust.setdefault(cid, []).append((Decimal(str(amt or 0)), c_at))
            for cid, tot_due_val, upd_at in due_custs:
                rem = Decimal(str(tot_due_val or 0))
                cust_buckets_hit = set()
                # Walk debits newest-first: the unpaid balance corresponds to the most recent debits remaining after FIFO credits
                for d_amt, d_at in debits_by_cust.get(cid, []):
                    if rem <= Decimal('0.00'):
                        break
                    chunk = min(rem, d_amt)
                    days_old = max(0, (now - d_at).days) if d_at else 0
                    key = 'd0_7' if days_old <= 7 else ('d8_30' if days_old <= 30 else ('d31_60' if days_old <= 60 else 'd60_plus'))
                    aging[key]['amount'] = round(aging[key]['amount'] + float(chunk), 2)
                    cust_buckets_hit.add(key)
                    rem -= chunk
                if rem > Decimal('0.00'):
                    days_old = max(0, (now - (upd_at or now)).days)
                    key = 'd0_7' if days_old <= 7 else ('d8_30' if days_old <= 30 else ('d31_60' if days_old <= 60 else 'd60_plus'))
                    aging[key]['amount'] = round(aging[key]['amount'] + float(rem), 2)
                    cust_buckets_hit.add(key)
                for bk in cust_buckets_hit:
                    aging[bk]['count'] += 1

        return Response({
            'total_outstanding_due': float(total_due),
            'customers_with_due_count': customers_with_due,
            'total_customers_count': total_customers,
            'total_credit_limit_extended': float(total_credit_limit_extended),
            'customers_with_limit_count': customers_with_limit_count,
            'customers_limit_exceeded_count': customers_limit_exceeded_count,
            'today_collections': float(today_collections),
            'today_returns_adjusted': float(today_returns_adjusted),
            'today_credit_sales': float(today_credit_sales),
            'dormant_7_count': dormant_7_count,
            'dormant_15_count': dormant_15_count,
            'dormant_30_count': dormant_30_count,
            'dormant_due_30_count': dormant_due_30_count,
            'never_ordered_count': never_ordered_count,
            'aging': aging,
        })

    @action(detail=True, methods=['post'], url_path='send_due_reminder')
    def send_due_reminder(self, request, pk=None):
        customer = self.get_object()
        from decimal import Decimal
        import os
        from core.utils.stores import resolve_authorized_store_id
        from warehouse.models import Store
        from core.whatsapp_service import send_whatsapp_message

        due = customer.total_due if customer.total_due is not None else Decimal('0.00')
        if due <= Decimal('0.00'):
            return Response(
                {'error': 'Customer has no outstanding dues to remind.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        from core.utils.notifications import clean_indian_phone
        clean_phone = clean_indian_phone(customer.phone)
        if not clean_phone or len(clean_phone) != 10 or clean_phone == '0000000000':
            return Response(
                {'error': f'Customer does not have a valid 10-digit mobile number ({customer.phone}). Reminders cannot be dispatched.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        channel = str(request.data.get('channel', 'WHATSAPP')).strip().upper()
        if channel not in ['WHATSAPP', 'SMS']:
            channel = 'WHATSAPP'

        # 24-hour anti-spam cooldown unless explicitly forced
        force_send = str(request.data.get('force', '')).lower() in ('true', '1', 'yes')
        if not force_send:
            recent_sent = customer.reminder_logs.filter(
                channel=channel, status='SENT', created_at__gte=timezone.now() - timedelta(hours=24)
            ).first()
            if recent_sent:
                return Response(
                    {'error': f'A {channel} reminder was already sent to {customer.name} within the last 24 hours. Pass force=true to resend.'},
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                )

        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        store_obj = (
            Store.objects.filter(id=sid).first() if sid else None
        ) or Store.objects.filter(tenant_id=customer.tenant_id, is_active=True, store_type__in=['SUPER_STORE', 'RETAIL_STORE']).first() or Store.objects.filter(tenant_id=customer.tenant_id, is_active=True).first()

        store_name = (store_obj.pos_display_name or store_obj.name) if store_obj else "Store"
        store_phone = (store_obj.support_phone or '') if store_obj else ''
        end_day_label = getattr(store_obj, 'paylater_alert_end_day', 30) if store_obj else 30
        due_formatted = f"{float(due):.2f}"
        contact_line = f"\nContact: {store_phone}" if store_phone else ""

        message_text = (
            f"Dear {customer.name},\n"
            f"Greetings from {store_name}.\n"
            f"Your total outstanding balance (Pay Later Due) is Rs. {due_formatted}.\n"
            f"Kindly clear the pending dues before day {end_day_label} of this month to continue enjoying your credit facility without interruption.\n"
            f"If you have already made the payment, please disregard this message.\n"
            f"Thank you for your cooperation!\n"
            f"— {store_name}{contact_line}\n\n"
            f"_Note: This is an automated system reminder. Please do not reply directly to this message._"
        )

        if channel == 'WHATSAPP':
            wa_res = send_whatsapp_message(
                store=store_obj,
                phone=clean_phone,
                text_message=message_text,
                template_name=getattr(store_obj, 'paylater_alert_template', '') or '',
                template_params=[customer.name, store_name, due_formatted, str(end_day_label)],
            )
            if wa_res['status'] == 'NOT_CONFIGURED':
                return Response({'error': wa_res['error'], 'status': 'NOT_CONFIGURED'}, status=status.HTTP_400_BAD_REQUEST)
            log = PayLaterReminderLog.objects.create(
                customer=customer,
                amount_due=due,
                channel='WHATSAPP',
                status='SENT' if wa_res['sent'] else 'FAILED',
                message_text=message_text,
                sent_by=request.user if request.user.is_authenticated else None,
            )
            if not wa_res['sent']:
                return Response(
                    {'success': False, 'error': wa_res['error'], 'channel': 'WHATSAPP', 'log_id': log.id},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
            return Response({
                'success': True,
                'channel': 'WHATSAPP',
                'provider_message_id': wa_res.get('provider_message_id'),
                'message_text': message_text,
                'clean_phone': clean_phone,
                'amount_due': float(due),
                'log_id': log.id,
                'created_at': log.created_at,
            })

        # SMS Channel (Safety Test Guard)
        dry_run = request.data.get('dry_run', True)
        sms_api_key = os.environ.get('SMS_API_KEY', '').strip() or os.environ.get('MSG91_AUTH_KEY', '').strip()
        live_allowed = os.environ.get('SMS_LIVE_SENDING_ENABLED', 'False').lower() == 'true'

        if dry_run or not sms_api_key or not live_allowed:
            log = PayLaterReminderLog.objects.create(
                customer=customer,
                amount_due=due,
                channel='SMS',
                status='SIMULATED',
                message_text=message_text,
                sent_by=request.user if request.user.is_authenticated else None
            )
            return Response({
                'success': True,
                'channel': 'SMS',
                'simulated': True,
                'message_text': message_text,
                'clean_phone': clean_phone,
                'amount_due': float(due),
                'log_id': log.id,
                'created_at': log.created_at,
                'note': 'Test mode simulation: No actual SMS was dispatched to the customer.'
            })
        else:
            from core.utils.notifications import send_sms_message_sync
            sms_sent = send_sms_message_sync(clean_phone, message_text)
            log = PayLaterReminderLog.objects.create(
                customer=customer,
                amount_due=due,
                channel='SMS',
                status='SENT' if sms_sent else 'FAILED',
                message_text=message_text,
                sent_by=request.user if request.user.is_authenticated else None
            )
            return Response({
                'success': sms_sent,
                'channel': 'SMS',
                'simulated': False,
                'message_text': message_text,
                'clean_phone': clean_phone,
                'amount_due': float(due),
                'log_id': log.id,
                'created_at': log.created_at
            })

    @action(detail=True, methods=['get'], url_path='reminder_history')
    def reminder_history(self, request, pk=None):
        customer = self.get_object()
        logs = customer.reminder_logs.all()[:50]
        return Response(PayLaterReminderLogSerializer(logs, many=True).data)

    @action(detail=False, methods=['get'], url_path='due_reminder_summary')
    def due_reminder_summary(self, request):
        from core.utils.notifications import clean_indian_phone
        from core.utils.stores import resolve_authorized_store_id
        from core.utils.tenant_scope import filter_queryset_by_tenant
        from decimal import Decimal
        from warehouse.models import Store

        store_id, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        active_store = (
            Store.objects.filter(id=store_id).first() if store_id else None
        ) or getattr(request.user, 'store', None)
        store_name = (
            (getattr(active_store, 'pos_display_name', '') or getattr(active_store, 'name', ''))
            if active_store else 'ExiDash'
        )
        store_phone = (getattr(active_store, 'support_phone', '') or '').strip()
        end_day_label = getattr(active_store, 'paylater_alert_end_day', 30) if active_store else 30
        contact_line = f"\nContact: {store_phone}" if store_phone else ""

        customers = filter_queryset_by_tenant(
            PosCustomer.objects.filter(total_due__gt=Decimal('0.00')), request
        ).prefetch_related('reminder_logs').order_by('-total_due')
        if store_id:
            customers = customers.filter(Q(ledger__order__store_id=store_id) | Q(ledger__isnull=True)).distinct()
        results = []
        total_due_sum = Decimal('0.00')

        for c in customers:
            total_due_sum += (c.total_due or Decimal('0.00'))
            clean_p = clean_indian_phone(c.phone)
            is_valid_phone = bool(clean_p and len(clean_p) == 10 and clean_p != '0000000000')
            due_fmt = f"{float(c.total_due):.2f}"

            msg = (
                f"Dear {c.name},\n"
                f"Greetings from {store_name}.\n"
                f"Your total outstanding balance (Pay Later Due) is Rs. {due_fmt}.\n"
                f"Kindly clear the pending dues before day {end_day_label} of this month to continue enjoying your credit facility without interruption.\n"
                f"If you have already made the payment, please disregard this message.\n"
                f"Thank you for your cooperation!\n"
                f"— {store_name}{contact_line}\n\n"
                f"_Note: This is an automated system reminder. Please do not reply directly to this message._"
            )

            last_log = c.reminder_logs.first()

            results.append({
                'id': c.id,
                'name': c.name,
                'phone': c.phone,
                'clean_phone': clean_p,
                'is_valid_phone': is_valid_phone,
                'total_due': float(c.total_due),
                'credit_limit': float(c.credit_limit) if c.credit_limit is not None else None,
                'last_reminder_at': last_log.created_at if last_log else None,
                'last_reminder_channel': last_log.channel if last_log else None,
                'last_reminder_status': last_log.status if last_log else None,
                'message_text': msg
            })

        return Response({
            'total_customers_with_due': len(results),
            'total_outstanding_amount': float(total_due_sum),
            'customers': results
        })

    @action(detail=False, methods=['post'], url_path='bulk_send_reminders', permission_classes=[IsManagerOrAdmin])
    def bulk_send_reminders(self, request):
        dry_run = request.data.get('dry_run', True)
        from core.utils.stores import resolve_authorized_store_id
        from core.tasks import send_paylater_monthly_due_reminders_task
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        task = send_paylater_monthly_due_reminders_task.delay(dry_run=dry_run, store_id=sid, respect_window=False)
        return Response({
            'message': 'Bulk WhatsApp API reminder task dispatched asynchronously.',
            'task_id': task.id,
            'dry_run': dry_run,
            'note': 'Dry-run mode is ON: No actual WhatsApp messages will be sent.' if dry_run else 'Live WhatsApp API dispatch started.'
        })
