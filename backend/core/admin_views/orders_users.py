import csv
import io
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, DecimalField, F, OuterRef, Q, Subquery, Sum, Value, IntegerField, Case, When, Prefetch
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from exidash_backend.pagination import AdminPagination
from users.models import User
from orders.models import (
    Order,
    OrderItem,
    Package,
    PayLaterLedger,
    Coupon,
    PosDiscountTier,
    PosLoyaltyMilestone,
    PosLoyaltyRedemption,
    PromotionalGiftCampaign,
    CustomerReturnExchange,
)
from inventory.models import Inventory
from warehouse.models import Store
from delivery.models import Delivery
from core.admin_serializers import (
    AdminCouponSerializer,
    AdminCustomerReturnExchangeSerializer,
    AdminOrderSerializer,
    AdminPosDiscountTierSerializer,
    AdminPosLoyaltyMilestoneSerializer,
    AdminPosLoyaltyRedemptionSerializer,
    AdminPromotionalGiftCampaignSerializer,
    AdminUserSerializer,
)
from core.permissions import (
    IsStaffOrAdmin,
    IsManagerOrAdmin,
    IsAdminUserOrReadOnly,
    IsCashierOrAbove,
    IsCentralCatalogManagerOrReadOnly,
    IsPromoManagerOrReadOnly,
    IsSupervisorOrManagerOrAdmin,
)
from core.utils.audit import record_audit_log
from core.utils.dates import parse_indian_date
from core.utils.security import sanitize_csv_row
from core.utils.stores import (
    parse_store_id,
    resolve_authorized_store_id,
    resolve_user_tenant_id,
    get_user_allowed_store_ids,
    is_global_admin,
)


STAFF_ROLE_VALUES = [
    'ADMIN', 'CEO', 'MANAGER', 'STORE_SUPERVISOR', 'INVENTORY_MANAGER',
    'PICKER_PACKER', 'CASHIER', 'EMPLOYEE', 'ACCOUNTANT', 'CATALOG_MANAGER',
]

USER_GROUP_ROLE_MAP = {
    'staff': STAFF_ROLE_VALUES,
    'riders': ['RIDER'],
    'partners': ['PARTNER'],
    'customers': ['CUSTOMER'],
}

PRIVILEGED_ADMIN_ROLES = ('ADMIN', 'CEO')

NON_ADMIN_ROLES_DESIGNATION_GUARD = (
    'CASHIER', 'PICKER_PACKER', 'RIDER', 'EMPLOYEE', 'INVENTORY_MANAGER', 'ACCOUNTANT', 'CATALOG_MANAGER',
)


def _has_other_active_admin(exclude_user_id, tenant_id=None, lock=False):
    qs = User.objects.filter(
        is_active=True
    ).filter(
        Q(is_superuser=True) | Q(role__in=PRIVILEGED_ADMIN_ROLES)
    ).exclude(id=exclude_user_id)
    if tenant_id is not None:
        qs = qs.filter(Q(tenant_id=tenant_id) | Q(store__tenant_id=tenant_id))
    if lock:
        qs = qs.select_for_update()
    return qs.exists()


class AdminUserViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAdminUserOrReadOnly]
    serializer_class = AdminUserSerializer
    pagination_class = AdminPagination

    def _base_scoped_queryset(self):
        qs = User.objects.all()
        if not is_global_admin(self.request.user):
            # Tenant admins must never view, mutate, or reset platform superusers / CEOs
            qs = qs.exclude(Q(is_superuser=True) | Q(role='CEO'))
        allowed = get_user_allowed_store_ids(self.request.user)
        if allowed is not None:
            if not allowed:
                return User.objects.none()
            qs = qs.filter(Q(store_id__in=allowed) | Q(registered_stores__id__in=allowed)).distinct()
        return qs

    def _apply_filters(self, qs):
        params = self.request.query_params

        group_filter = (params.get('group') or '').strip().lower()
        if group_filter in USER_GROUP_ROLE_MAP:
            qs = qs.filter(role__in=USER_GROUP_ROLE_MAP[group_filter])

        role_filter = (params.get('role') or '').strip()
        if role_filter:
            roles = [r.strip().upper() for r in role_filter.split(',') if r.strip()]
            if len(roles) == 1:
                qs = qs.filter(role=roles[0])
            elif roles:
                qs = qs.filter(role__in=roles)

        is_active_param = (params.get('is_active') or '').strip().lower()
        if is_active_param in ('true', '1', 'active'):
            qs = qs.filter(is_active=True)
        elif is_active_param in ('false', '0', 'suspended', 'inactive'):
            qs = qs.filter(is_active=False)

        store_filter = (params.get('store') or params.get('store_id') or '').strip()
        if store_filter and store_filter.lower() != 'all':
            if store_filter.lower() == 'none':
                qs = qs.filter(store__isnull=True)
            else:
                s_id = parse_store_id(store_filter)
                if s_id:
                    qs = qs.filter(Q(store_id=s_id) | Q(registered_stores__id=s_id)).distinct()

        search = params.get('search') or params.get('q')
        if search:
            s = str(search).strip().lstrip('#').strip()
            user_q = (
                Q(name__icontains=s)
                | Q(phone__icontains=s)
                | Q(email__icontains=s)
                | Q(designation__icontains=s)
            )
            if s.isdigit():
                user_q |= Q(id=int(s))
            elif '-' in s:
                tail = s.rsplit('-', 1)[-1]
                if tail.isdigit():
                    user_q |= Q(id=int(tail))
            qs = qs.filter(user_q)

        ordering_param = (params.get('ordering') or '').strip()
        allowed_orderings = {
            'date_joined': ('date_joined', 'id'),
            '-date_joined': ('-date_joined', '-id'),
            'name': ('name', 'id'),
            '-name': ('-name', '-id'),
            'last_login': ('last_login', '-id'),
            '-last_login': ('-last_login', '-id'),
            'role': ('role', 'name'),
            '-role': ('-role', 'name'),
        }
        order_fields = allowed_orderings.get(ordering_param, ('-date_joined', '-id'))
        return qs.order_by(*order_fields)

    def get_queryset(self):
        qs = self._base_scoped_queryset().select_related('store', 'wallet', 'rider_profile').prefetch_related(
            'registered_stores', 'addresses'
        )
        qs = self._apply_filters(qs)

        total_orders_sq = Subquery(
            Order.objects.filter(user=OuterRef('pk'))
            .order_by().annotate(_g=Value(1)).values('_g')
            .annotate(c=Count('id')).values('c')[:1],
            output_field=IntegerField(),
        )
        cancelled_orders_sq = Subquery(
            Order.objects.filter(user=OuterRef('pk'), status='CANCELLED')
            .order_by().annotate(_g=Value(1)).values('_g')
            .annotate(c=Count('id')).values('c')[:1],
            output_field=IntegerField(),
        )
        total_spent_sq = Subquery(
            Order.objects.filter(user=OuterRef('pk'), status='DELIVERED')
            .order_by().annotate(_g=Value(1)).values('_g')
            .annotate(s=Sum('total_amount')).values('s')[:1],
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
        orders_count_sq = Subquery(
            Order.objects.filter(Q(user=OuterRef('pk')) | Q(cashier=OuterRef('pk')))
            .order_by().annotate(_g=Value(1)).values('_g')
            .annotate(c=Count('id')).values('c')[:1],
            output_field=IntegerField(),
        )
        deliveries_count_sq = Subquery(
            Delivery.objects.filter(rider__user=OuterRef('pk'))
            .order_by().annotate(_g=Value(1)).values('_g')
            .annotate(c=Count('id')).values('c')[:1],
            output_field=IntegerField(),
        )

        return qs.annotate(
            _total_orders=Coalesce(total_orders_sq, Value(0)),
            _cancelled_orders=Coalesce(cancelled_orders_sq, Value(0)),
            _total_spent=Coalesce(total_spent_sq, Value(Decimal('0.00'))),
            _orders_count=Coalesce(orders_count_sq, Value(0)),
            _deliveries_count=Coalesce(deliveries_count_sq, Value(0)),
        )

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Scoped KPI summary counts for Staff & Users directory tabs."""
        qs = self._base_scoped_queryset()
        store_filter = (request.query_params.get('store') or request.query_params.get('store_id') or '').strip()
        if store_filter and store_filter.lower() != 'all':
            if store_filter.lower() == 'none':
                qs = qs.filter(store__isnull=True)
            else:
                s_id = parse_store_id(store_filter)
                if s_id:
                    qs = qs.filter(Q(store_id=s_id) | Q(registered_stores__id=s_id)).distinct()

        role_rows = qs.values('role', 'is_active').annotate(cnt=Count('id'))
        role_counts = {}
        total = 0
        active_total = 0
        suspended_total = 0
        staff_total = 0
        staff_active = 0
        staff_suspended = 0
        riders_total = 0
        partners_total = 0
        customers_total = 0

        for row in role_rows:
            role = row['role']
            cnt = row['cnt']
            active = row['is_active']
            total += cnt
            role_counts[role] = role_counts.get(role, 0) + cnt
            if active:
                active_total += cnt
            else:
                suspended_total += cnt
            if role in STAFF_ROLE_VALUES:
                staff_total += cnt
                if active:
                    staff_active += cnt
                else:
                    staff_suspended += cnt
            elif role == 'RIDER':
                riders_total += cnt
            elif role == 'PARTNER':
                partners_total += cnt
            elif role == 'CUSTOMER':
                customers_total += cnt

        from delivery.models import RiderProfile
        riders_online = RiderProfile.objects.filter(
            user__in=qs.filter(role='RIDER', is_active=True),
            is_online=True,
        ).count()

        mismatched_designations = qs.filter(
            role__in=NON_ADMIN_ROLES_DESIGNATION_GUARD,
            designation__iexact='Admin',
        ).count()

        return Response({
            'total': total,
            'active_total': active_total,
            'suspended_total': suspended_total,
            'staff_total': staff_total,
            'staff_active': staff_active,
            'staff_suspended': staff_suspended,
            'riders_total': riders_total,
            'riders_online': riders_online,
            'partners_total': partners_total,
            'customers_total': customers_total,
            'mismatched_designations': mismatched_designations,
            'role_counts': role_counts,
        })

    def perform_create(self, serializer):
        user = serializer.save()
        record_audit_log(
            action='USER_CREATE',
            summary=f'Created {user.role} account {user.user_code} ({user.name or user.phone})',
            request=self.request,
            store=user.store,
            target_model='User',
            target_id=str(user.id),
            changes={'role': user.role, 'is_active': user.is_active, 'store_id': user.store_id},
        )

    def perform_update(self, serializer):
        inst = serializer.instance
        old_role = inst.role
        old_active = inst.is_active
        has_password = bool(serializer.validated_data.get('password'))
        user = serializer.save()
        if user.role != old_role or (old_active and not user.is_active) or has_password:
            from users.authentication import revoke_user_sessions
            revoke_user_sessions(user, revoke_store_devices=(not user.is_active or user.role != old_role))
        action_code = 'USER_ROLE_CHANGE' if user.role != old_role else 'USER_UPDATE'
        record_audit_log(
            action=action_code,
            summary=f'Updated {user.user_code} ({user.name or user.phone})',
            request=self.request,
            store=user.store,
            target_model='User',
            target_id=str(user.id),
            changes={
                'role': {'old': old_role, 'new': user.role},
                'is_active': {'old': old_active, 'new': user.is_active},
                'password_changed': has_password,
            },
        )

    @action(detail=True, methods=['post'])
    def toggle_active(self, request, pk=None):
        """Quickly suspend or reactivate a user account with self-lock, seat-quota, and last-admin guards."""
        if request.user.role not in PRIVILEGED_ADMIN_ROLES and not request.user.is_superuser:
            return Response({'detail': 'Only administrators can suspend or reactivate accounts.'}, status=status.HTTP_403_FORBIDDEN)

        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=self.get_object().pk)
            target_active = request.data.get('is_active')
            if target_active is None:
                new_active = not user.is_active
            else:
                new_active = str(target_active).lower() in ('true', '1', 'yes') if isinstance(target_active, str) else bool(target_active)

            if user.id == request.user.id and not new_active:
                return Response({'detail': 'Security restriction: You cannot suspend your own account.'}, status=status.HTTP_400_BAD_REQUEST)

            user_tid = resolve_user_tenant_id(user)
            if user.is_active and not new_active and (user.is_superuser or user.role in PRIVILEGED_ADMIN_ROLES):
                if not _has_other_active_admin(user.id, tenant_id=user_tid, lock=True):
                    return Response({'detail': 'Cannot suspend the last active Admin/CEO account.'}, status=status.HTTP_400_BAD_REQUEST)

            if not user.is_active and new_active and user_tid:
                from saas.entitlements import check_can_create_staff
                ok_staff, staff_err = check_can_create_staff(user_tid, user.role, exclude_user_id=user.id)
                if not ok_staff:
                    return Response({'detail': staff_err}, status=status.HTTP_400_BAD_REQUEST)

            user.is_active = new_active
            user.save(update_fields=['is_active'])

        if not new_active:
            from users.authentication import revoke_user_sessions
            revoke_user_sessions(user, revoke_store_devices=True, reason='user_suspended')

        record_audit_log(
            action='USER_REACTIVATE' if new_active else 'USER_SUSPEND',
            summary=f'{"Reactivated" if new_active else "Suspended"} {user.user_code} ({user.name or user.phone})',
            request=request,
            store=user.store,
            target_model='User',
            target_id=str(user.id),
            changes={'is_active': {'old': not new_active, 'new': new_active}},
        )
        serializer = self.get_serializer(user)
        action_word = 'reactivated' if new_active else 'suspended'
        return Response({
            'detail': f'Account {user.user_code} ({user.name or user.phone}) has been {action_word}.',
            'user': serializer.data,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def set_password(self, request, pk=None):
        """Reset a user's Admin Web dashboard password (Admin/CEO only) and revoke active sessions."""
        if request.user.role not in PRIVILEGED_ADMIN_ROLES and not request.user.is_superuser:
            return Response({'detail': 'Only administrators can reset user passwords.'}, status=status.HTTP_403_FORBIDDEN)

        user = self.get_object()
        password = str(request.data.get('password') or '').strip()
        if len(password) < 6:
            return Response({'detail': 'Password must be at least 6 characters long.'}, status=status.HTTP_400_BAD_REQUEST)

        from django.contrib.auth.password_validation import validate_password as django_validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError
        try:
            django_validate_password(password, user=user)
        except DjangoValidationError as exc:
            non_len_msgs = [m for m in exc.messages if 'at least 8 characters' not in m.lower()]
            if non_len_msgs:
                return Response({'detail': non_len_msgs[0]}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(password)
        user.save(update_fields=['password'])

        from users.authentication import revoke_user_sessions
        revoke_user_sessions(user, revoke_store_devices=True, reason='password_reset')

        record_audit_log(
            action='USER_PASSWORD_RESET',
            summary=f'Reset password for {user.user_code} ({user.name or user.phone})',
            request=request,
            store=user.store,
            target_model='User',
            target_id=str(user.id),
        )
        return Response({
            'detail': f'Password updated and all active sessions revoked for {user.user_code} ({user.name or user.phone}).',
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def force_logout(self, request, pk=None):
        """Revoke all active JWT tokens and paired store-app sessions for a user immediately."""
        if request.user.role not in (PRIVILEGED_ADMIN_ROLES | {'MANAGER'}) and not request.user.is_superuser:
            return Response({'detail': 'Only managers or administrators can force-logout staff.'}, status=status.HTTP_403_FORBIDDEN)

        user = self.get_object()
        from users.authentication import revoke_user_sessions
        revoke_user_sessions(user, revoke_store_devices=True, reason='admin_force_logout')
        record_audit_log(
            action='USER_FORCE_LOGOUT',
            summary=f'Force-logged out {user.user_code} ({user.name or user.phone}) from all counters & devices',
            request=request,
            store=user.store,
            target_model='User',
            target_id=str(user.id),
        )
        return Response({
            'detail': f'All active sessions revoked for {user.user_code} ({user.name or user.phone}).',
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'])
    def export_csv(self, request):
        """Export filtered staff/user directory as UTF-8 BOM CSV (Manager/Admin only, formula-safe)."""
        if not IsManagerOrAdmin().has_permission(request, self):
            return Response({'detail': 'Only Managers and Administrators can export user directories.'}, status=status.HTTP_403_FORBIDDEN)

        qs = self.get_queryset()
        response = HttpResponse(content_type='text/csv; charset=utf-8')
        stamp = timezone.localtime(timezone.now()).strftime('%Y%m%d_%H%M')
        response['Content-Disposition'] = f'attachment; filename="exidash_users_{stamp}.csv"'
        response.write('\ufeff')
        writer = csv.writer(response)
        writer.writerow([
            'User Code', 'Name', 'Phone', 'Email', 'Role', 'Designation',
            'Primary Store', 'Additional Stores', 'Status', 'Orders', 'Deliveries',
            'Last Login', 'Joined',
        ])
        exported = 0
        for u in qs.iterator(chunk_size=500):
            primary_name = u.store.name if u.store else ''
            extra_stores = ', '.join(
                s.name for s in u.registered_stores.all() if s.id != u.store_id
            )
            last_login = timezone.localtime(u.last_login).strftime('%Y-%m-%d %H:%M') if u.last_login else ''
            joined = timezone.localtime(u.date_joined).strftime('%Y-%m-%d') if u.date_joined else ''
            writer.writerow(sanitize_csv_row([
                u.user_code,
                u.name or '',
                u.phone or '',
                u.email or '',
                u.role,
                u.designation or '',
                primary_name,
                extra_stores,
                'Active' if u.is_active else 'Suspended',
                getattr(u, '_orders_count', 0) or 0,
                getattr(u, '_deliveries_count', 0) or 0,
                last_login,
                joined,
            ]))
            exported += 1

        record_audit_log(
            action='USER_EXPORT',
            summary=f'Exported {exported} user account(s) to CSV',
            request=request,
            store=getattr(request.user, 'store', None),
            target_model='User',
            changes={'count': exported},
        )
        return response

    def destroy(self, request, *args, **kwargs):
        if request.user.role not in PRIVILEGED_ADMIN_ROLES and not request.user.is_superuser:
            return Response({'detail': 'Only administrators can delete user accounts.'}, status=status.HTTP_403_FORBIDDEN)

        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=self.get_object().pk)
            if user.id == request.user.id:
                return Response({'detail': 'Security restriction: You cannot delete your own admin account.'}, status=status.HTTP_400_BAD_REQUEST)

            user_tid = resolve_user_tenant_id(user)
            if user.is_active and (user.is_superuser or user.role in PRIVILEGED_ADMIN_ROLES):
                if not _has_other_active_admin(user.id, tenant_id=user_tid, lock=True):
                    return Response({'detail': 'Cannot delete or suspend the last active Admin/CEO account.'}, status=status.HTTP_400_BAD_REQUEST)

            orders_count = Order.objects.filter(Q(user=user) | Q(cashier=user)).count()
            deliveries_count = Delivery.objects.filter(rider__user=user).count() if hasattr(user, 'rider_profile') else 0
            total_dependencies = orders_count + deliveries_count

            force_hard = request.query_params.get('force_hard') == 'true'
            user_code = user.user_code
            user_name = user.name or user.phone
            user_store = user.store
            user_id_str = str(user.id)

            from users.authentication import revoke_user_sessions
            revoke_user_sessions(user, revoke_store_devices=True, reason='user_deleted')

            if total_dependencies == 0 or force_hard:
                user.delete()
                record_audit_log(
                    action='USER_DELETE',
                    summary=f'Permanently deleted user {user_code} ({user_name})',
                    request=request,
                    store=user_store,
                    target_model='User',
                    target_id=user_id_str,
                    changes={'hard_deleted': True},
                )
                return Response({
                    'detail': f'User {user_code} ({user_name}) was permanently deleted from the system.',
                    'hard_deleted': True,
                    'user_code': user_code
                }, status=status.HTTP_200_OK)
            else:
                # User has existing orders/deliveries: Soft Deactivate to preserve financial & audit history
                user.is_active = False
                user.save(update_fields=['is_active'])
                record_audit_log(
                    action='USER_SUSPEND',
                    summary=f'Soft-deactivated user {user_code} ({user_name}) due to {orders_count} orders / {deliveries_count} deliveries',
                    request=request,
                    store=user_store,
                    target_model='User',
                    target_id=user_id_str,
                    changes={'hard_deleted': False, 'orders_count': orders_count, 'deliveries_count': deliveries_count},
                )
                return Response({
                    'detail': f'User {user_code} has {orders_count} orders and {deliveries_count} deliveries. To preserve financial audit trails, the account was deactivated & suspended.',
                    'hard_deleted': False,
                    'suspended': True,
                    'orders_count': orders_count,
                    'deliveries_count': deliveries_count,
                    'user_code': user_code
                }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'])
    def anonymize(self, request, pk=None):
        """GDPR / Privacy 'Right to be Forgotten': scrubs personal data while preserving financial ledger totals."""
        if request.user.role not in PRIVILEGED_ADMIN_ROLES and not request.user.is_superuser:
            return Response({'detail': 'Only administrators can anonymize user accounts.'}, status=status.HTTP_403_FORBIDDEN)

        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=self.get_object().pk)
            if user.id == request.user.id:
                return Response({'detail': 'Security restriction: You cannot anonymize your own admin account.'}, status=status.HTTP_400_BAD_REQUEST)

            user_tid = resolve_user_tenant_id(user)
            if user.is_active and (user.is_superuser or user.role in PRIVILEGED_ADMIN_ROLES):
                if not _has_other_active_admin(user.id, tenant_id=user_tid, lock=True):
                    return Response({'detail': 'Cannot anonymize the last active Admin/CEO account.'}, status=status.HTTP_400_BAD_REQUEST)

            import uuid
            random_suffix = uuid.uuid4().hex[:6]
            user.name = f"Former Customer ({user.user_code})"
            user.phone = f"+910000{random_suffix}"
            user.email = None
            user.is_active = False
            user.set_unusable_password()
            user.save()

            # Delete physical delivery addresses
            user.addresses.all().delete()

        from users.authentication import revoke_user_sessions
        revoke_user_sessions(user, revoke_store_devices=True, reason='user_anonymized')

        record_audit_log(
            action='USER_ANONYMIZE',
            summary=f'Anonymized PII for {user.user_code}',
            request=request,
            store=user.store,
            target_model='User',
            target_id=str(user.id),
        )
        return Response({
            'detail': f'Personal identifiable information (PII) for {user.user_code} was scrubbed and anonymized under privacy compliance.',
            'anonymized': True,
            'user_code': user.user_code
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'])
    def bulk_action(self, request):
        """Batch actions: delete, suspend, or activate multiple selected users safely."""
        if request.user.role not in PRIVILEGED_ADMIN_ROLES and not request.user.is_superuser:
            return Response({'detail': 'Only administrators can perform bulk user actions.'}, status=status.HTTP_403_FORBIDDEN)

        user_ids = request.data.get('user_ids', [])
        action_type = request.data.get('action')

        if action_type not in ('delete', 'suspend', 'activate'):
            return Response({'detail': 'Invalid bulk action.'}, status=status.HTTP_400_BAD_REQUEST)

        if not isinstance(user_ids, list) or not user_ids:
            return Response({'detail': 'user_ids must be a non-empty list of IDs.'}, status=status.HTTP_400_BAD_REQUEST)

        clean_ids = []
        for raw in user_ids:
            try:
                clean_ids.append(int(raw))
            except (TypeError, ValueError):
                continue

        if not clean_ids:
            return Response({'detail': 'No valid user IDs provided.'}, status=status.HTTP_400_BAD_REQUEST)

        from users.authentication import revoke_user_sessions
        from saas.entitlements import check_can_create_staff

        processed = 0
        hard_deleted = 0
        suspended = 0
        activated = 0
        skipped = 0

        with transaction.atomic():
            scoped_ids = list(self._base_scoped_queryset().filter(id__in=clean_ids).values_list('id', flat=True))
            locked_users = list(User.objects.select_for_update().filter(id__in=scoped_ids).order_by('id'))
            for u in locked_users:
                if u.id == request.user.id:
                    skipped += 1
                    continue

                u_tid = resolve_user_tenant_id(u)
                if action_type == 'delete':
                    if u.is_active and (u.is_superuser or u.role in PRIVILEGED_ADMIN_ROLES) and not _has_other_active_admin(u.id, tenant_id=u_tid, lock=True):
                        skipped += 1
                        continue
                    revoke_user_sessions(u, revoke_store_devices=True, reason='bulk_delete')
                    orders_count = Order.objects.filter(Q(user=u) | Q(cashier=u)).count()
                    deliveries_count = Delivery.objects.filter(rider__user=u).count() if hasattr(u, 'rider_profile') else 0
                    if orders_count == 0 and deliveries_count == 0:
                        u.delete()
                        hard_deleted += 1
                    else:
                        u.is_active = False
                        u.save(update_fields=['is_active'])
                        suspended += 1
                    processed += 1
                elif action_type == 'suspend':
                    if u.is_active and (u.is_superuser or u.role in PRIVILEGED_ADMIN_ROLES) and not _has_other_active_admin(u.id, tenant_id=u_tid, lock=True):
                        skipped += 1
                        continue
                    u.is_active = False
                    u.save(update_fields=['is_active'])
                    revoke_user_sessions(u, revoke_store_devices=True, reason='bulk_suspend')
                    suspended += 1
                    processed += 1
                elif action_type == 'activate':
                    if not u.is_active and u_tid:
                        ok_staff, _ = check_can_create_staff(u_tid, u.role, exclude_user_id=u.id)
                        if not ok_staff:
                            skipped += 1
                            continue
                    u.is_active = True
                    u.save(update_fields=['is_active'])
                    activated += 1
                    processed += 1

        record_audit_log(
            action='USER_BULK_ACTION',
            summary=f'Bulk {action_type} on {processed} user account(s) (skipped {skipped})',
            request=request,
            store=getattr(request.user, 'store', None),
            target_model='User',
            changes={
                'action': action_type,
                'processed': processed,
                'hard_deleted': hard_deleted,
                'suspended': suspended,
                'activated': activated,
                'skipped': skipped,
            },
        )
        msg = f'Bulk action {action_type} completed on {processed} accounts.'
        if skipped:
            msg += f' {skipped} protected account(s) skipped.'
        return Response({
            'detail': msg,
            'processed': processed,
            'hard_deleted': hard_deleted,
            'suspended': suspended,
            'activated': activated,
            'skipped': skipped,
        }, status=status.HTTP_200_OK)


class AdminOrderViewSet(viewsets.ModelViewSet):
    permission_classes = [IsStaffOrAdmin]
    serializer_class = AdminOrderSerializer
    pagination_class = AdminPagination

    def get_permissions(self):
        if self.action in ('update', 'partial_update', 'destroy', 'partial_cancel_item', 'create'):
            return [IsSupervisorOrManagerOrAdmin()]
        return [IsStaffOrAdmin()]

    def create(self, request, *args, **kwargs):
        return Response(
            {'error': 'Direct order creation is disabled. Use POS or Store checkout endpoints.'},
            status=status.HTTP_405_METHOD_NOT_ALLOWED,
        )

    @staticmethod
    def _strip_bill_qr_url(raw_text):
        """Extract invoice/order identifier if cashier scanned a digital receipt QR URL."""
        import re
        s = str(raw_text or '').strip()
        if not s:
            return ''
        m = re.search(r'/bill/([^/?#]+)', s, flags=re.IGNORECASE)
        if m:
            s = m.group(1).strip()
        return s.lstrip('#').strip()

    def get_queryset(self):
        qs = Order.objects.all().select_related(
            'user', 'store', 'cashier', 'pick_task__assigned_to', 'pos_discount_tier', 'loyalty_milestone'
        ).prefetch_related(
            'payments',
            Prefetch(
                'items',
                queryset=OrderItem.objects.select_related(
                    'product__parent_product', 'product__brand', 'product__category', 'pos_item'
                )
            ),
            Prefetch(
                'packages',
                queryset=Package.objects.select_related('delivery__rider__user')
            ),
            Prefetch(
                'paylaterledger_set',
                queryset=PayLaterLedger.objects.filter(type='DEBIT').select_related('customer')
            ),
        ).order_by('-created_at')
        from rest_framework.exceptions import PermissionDenied
        store_id, err = resolve_authorized_store_id(
            self.request,
            allow_global_for_admin=True,
            allow_mega_cross_store=True,
        )
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if store_id:
            qs = qs.filter(store_id=store_id)
            from warehouse.models import Store as WhStore
            st_type = WhStore.objects.filter(id=store_id).values_list('store_type', flat=True).first()
            if st_type in ('SUPER_STORE', 'RETAIL_STORE'):
                qs = qs.filter(order_type='OFFLINE')
            elif st_type == 'DARK_STORE':
                qs = qs.filter(order_type='ONLINE')
            
        time_filter = (self.request.query_params.get('filter') or self.request.query_params.get('period') or '').strip().lower()
        start_date_str = self.request.query_params.get('start_date')
        end_date_str = self.request.query_params.get('end_date')

        search = self.request.query_params.get('search') or self.request.query_params.get('q')
        clean_search = self._strip_bill_qr_url(search)

        # Custom date range applies explicitly whenever start_date/end_date are provided (fixing dead elif!)
        if time_filter == 'custom' or start_date_str or end_date_str:
            if start_date_str:
                d = parse_indian_date(str(start_date_str).strip())
                if d:
                    dt = datetime.combine(d, time.min)
                    s_dt = timezone.make_aware(dt) if timezone.is_naive(dt) else dt
                    qs = qs.filter(created_at__gte=s_dt)
            if end_date_str:
                d = parse_indian_date(str(end_date_str).strip())
                if d:
                    dt = datetime.combine(d, time.max)
                    e_dt = timezone.make_aware(dt) if timezone.is_naive(dt) else dt
                    qs = qs.filter(created_at__lte=e_dt)
        elif time_filter and not clean_search:
            # Preset filters (today, week, month) apply when not actively searching a specific order
            local_now = timezone.localtime(timezone.now())
            if time_filter == 'today':
                start_date = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
                end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
                qs = qs.filter(created_at__gte=start_date, created_at__lte=end_date)
            elif time_filter == 'week':
                start_date = (local_now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
                end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
                qs = qs.filter(created_at__gte=start_date, created_at__lte=end_date)
            elif time_filter == 'month':
                start_date = (local_now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)
                end_date = local_now.replace(hour=23, minute=59, second=59, microsecond=999999)
                qs = qs.filter(created_at__gte=start_date, created_at__lte=end_date)

        if clean_search:
            search_q = (
                Q(order_id__icontains=clean_search) |
                Q(invoice_number__icontains=clean_search) |
                Q(user__phone__icontains=clean_search) |
                Q(user__name__icontains=clean_search) |
                Q(customer_phone__icontains=clean_search) |
                Q(customer_name__icontains=clean_search)
            )
            exact_conditions = [
                When(order_id__iexact=clean_search, then=Value(1)),
                When(invoice_number__iexact=clean_search, then=Value(1)),
            ]
            if clean_search.isdigit():
                exact_id = int(clean_search)
                search_q |= Q(id=exact_id)
                exact_conditions.append(When(id=exact_id, then=Value(1)))

            qs = qs.filter(search_q).annotate(
                is_exact_match=Case(
                    *exact_conditions,
                    default=Value(0),
                    output_field=IntegerField()
                )
            ).order_by('-is_exact_match', '-created_at')

        order_type = self.request.query_params.get('order_type')
        if order_type and order_type != 'all' and not store_id:
            qs = qs.filter(order_type=order_type)
        has_phone = (self.request.query_params.get('has_phone') or '').strip().lower()
        if has_phone in ('true', '1', 'yes'):
            qs = qs.exclude(customer_phone__isnull=True).exclude(customer_phone='')
        elif has_phone in ('false', '0', 'no'):
            qs = qs.filter(Q(customer_phone__isnull=True) | Q(customer_phone=''))
        status_param = self.request.query_params.get('status')
        if status_param and status_param != 'all':
            qs = qs.filter(status=status_param)
        pm_param = (self.request.query_params.get('payment_method') or '').strip().upper()
        if pm_param and pm_param != 'ALL':
            if pm_param == 'SPLIT':
                pm_param = 'MIXED'
            qs = qs.filter(payment_method__iexact=pm_param)
        counter_param = (self.request.query_params.get('counter_name') or '').strip()
        if counter_param and counter_param.lower() != 'all':
            qs = qs.filter(counter_name__iexact=counter_param)
        cashier_param = (self.request.query_params.get('cashier_id') or '').strip()
        if cashier_param.isdigit():
            qs = qs.filter(cashier_id=int(cashier_param))
        refund_param = (self.request.query_params.get('refund_status') or '').strip().upper()
        if refund_param and refund_param != 'ALL':
            qs = qs.filter(refund_status__iexact=refund_param)
        offline_param = (self.request.query_params.get('synced_from_offline') or '').strip().lower()
        if offline_param in ('true', '1', 'yes'):
            qs = qs.filter(synced_from_offline=True)
        elif offline_param in ('false', '0', 'no'):
            qs = qs.filter(synced_from_offline=False)
        return qs

    def get_object(self):
        lookup_url_kwarg = self.lookup_url_kwarg or self.lookup_field
        lookup_val = self.kwargs.get(lookup_url_kwarg)
        clean_val = str(lookup_val or '').strip().lstrip('#').strip()
        queryset = self.filter_queryset(self.get_queryset())
        
        lookup_q = Q(order_id__iexact=clean_val) | Q(invoice_number__iexact=clean_val)
        if clean_val.isdigit():
            lookup_q |= Q(id=int(clean_val))
            
        obj = queryset.filter(lookup_q).first()
            
        if not obj:
            from rest_framework.exceptions import NotFound
            raise NotFound(detail=f"Order '{lookup_val}' not found.")
            
        self.check_object_permissions(self.request, obj)
        return obj

    def destroy(self, request, *args, **kwargs):
        if not is_global_admin(request.user):
            return Response(
                {"error": "Permission Denied: Only Admin and CEO can delete orders."},
                status=status.HTTP_403_FORBIDDEN
            )
        return super().destroy(request, *args, **kwargs)

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())

        page = self.paginate_queryset(queryset)
        orders_to_serialize = page if page is not None else list(queryset)

        # Batch-resolve bin locations for items in this page to eliminate N+1 queries
        target_prods = set()
        store_ids = set()
        for o in orders_to_serialize:
            if o.store_id:
                store_ids.add(o.store_id)
            for itm in o.items.all():
                if itm.product:
                    target_prods.add(itm.product.parent_product_id or itm.product_id)

        bin_cache = {}
        if target_prods and store_ids:
            from inventory.models import Inventory
            invs = Inventory.objects.filter(
                product_id__in=target_prods,
                store_id__in=store_ids,
                bin__isnull=False
            ).select_related('bin__shelf__rack__zone__store').order_by('-on_hand')
            for inv in invs:
                key = (inv.store_id, inv.product_id)
                if key not in bin_cache and inv.bin:
                    bin_cache[key] = inv.bin.barcode

        serializer_context = self.get_serializer_context()
        serializer_context['_bin_cache'] = bin_cache

        serializer = self.get_serializer(orders_to_serialize, many=True, context=serializer_context)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    @staticmethod
    def _restock_pos_item_with_batch(pos_item_id, qty_decimal):
        from pos.models import PosItem, PosItemBatch
        if not pos_item_id or qty_decimal <= Decimal('0'):
            return
        PosItem.objects.filter(id=pos_item_id).update(
            stock_quantity=F('stock_quantity') + qty_decimal
        )
        today = timezone.localdate()
        batch = (
            PosItemBatch.objects.select_for_update()
            .filter(pos_item_id=pos_item_id)
            .filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
            .order_by('-created_at', '-id')
            .first()
        )
        if batch:
            batch.quantity = Decimal(str(batch.quantity or 0)) + qty_decimal
            batch.save(update_fields=['quantity'])

    @transaction.atomic
    def perform_update(self, serializer):
        order = Order.objects.select_for_update().get(pk=self.get_object().pk)
        old_status = order.status
        new_status = serializer.validated_data.get('status', old_status)

        if old_status == 'CANCELLED' and new_status == 'CANCELLED':
            serializer.save()
            return

        # Save the updated order
        updated_order = serializer.save()

        # If admin manually advances an unpicked order straight to PACKING, OUT_FOR_DELIVERY, or DELIVERED
        # we must simulate the picking process because STORE was bypassed.
        if old_status in ['PENDING', 'PAYMENT_PENDING', 'CONFIRMED'] and new_status in ['PACKING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'COMPLETED']:
            from inventory.services import handle_pick_adjustment
            for item in updated_order.items.all():
                if item.picked_quantity is None:
                    item.picked_quantity = item.quantity
                    item.save(update_fields=['picked_quantity'])
                if item.product_id:
                    handle_pick_adjustment(item.product, item.quantity, store=updated_order.store, reference_id=f'MANUAL_PICK_{updated_order.order_id}')

        # Always synchronize PickTask when status advances
        if new_status in ['PACKING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'COMPLETED']:
            if hasattr(updated_order, 'pick_task') and updated_order.pick_task.status not in ['COMPLETED', 'CANCELLED']:
                updated_order.pick_task.status = 'COMPLETED'
                if not updated_order.pick_task.completed_at:
                    updated_order.pick_task.completed_at = timezone.now()
                updated_order.pick_task.save()
            # If items have no picked_quantity set, default to quantity
            for item in updated_order.items.filter(picked_quantity__isnull=True):
                item.picked_quantity = item.quantity
                item.save(update_fields=['picked_quantity'])
            # If order reached final delivery, release staging bins on any packages and sync delivery
            if new_status in ['DELIVERED', 'COMPLETED']:
                for pkg in updated_order.packages.all():
                    if pkg.status != 'DISPATCHED':
                        pkg.status = 'DISPATCHED'
                    pkg.staging_bin_barcode = None
                    pkg.save()
                    if hasattr(pkg, 'delivery') and pkg.delivery:
                        if pkg.delivery.status not in ['DELIVERED', 'FAILED']:
                            pkg.delivery.status = 'DELIVERED'
                            if not pkg.delivery.delivered_at:
                                pkg.delivery.delivered_at = timezone.now()
                            pkg.delivery.save()

        # If admin cancels the order: reverse stock (minus already returned qty), Pay Later, loyalty, gift & open shift
        if old_status != 'CANCELLED' and new_status == 'CANCELLED':
            already_returned_map = dict(
                CustomerReturnExchange.objects.filter(order=updated_order)
                .values('order_item_id')
                .annotate(ret_q=Sum('quantity'))
                .values_list('order_item_id', 'ret_q')
            )

            if old_status in ['PENDING', 'PAYMENT_PENDING', 'CONFIRMED']:
                from inventory.services import release_stock
                for item in updated_order.items.filter(is_cancelled=False):
                    rem_qty = max(
                        Decimal('0'),
                        Decimal(str(item.quantity or 0)) - Decimal(str(already_returned_map.get(item.id) or 0)),
                    )
                    if rem_qty <= Decimal('0'):
                        continue
                    if item.product_id:
                        release_stock(item.product, rem_qty, store=updated_order.store, reference_id=f'MANUAL_CANCEL_{updated_order.order_id}')
                    elif item.pos_item_id:
                        self._restock_pos_item_with_batch(item.pos_item_id, rem_qty)
            else:
                from orders.models import ReturnTask, ReturnTaskItem
                task, _ = ReturnTask.objects.get_or_create(
                    order=updated_order,
                    defaults={'store': updated_order.store, 'status': 'PENDING'}
                )
                has_items = False
                for item in updated_order.items.filter(is_cancelled=False):
                    base_qty = Decimal(str(item.picked_quantity if item.picked_quantity is not None else item.quantity or 0))
                    rem_qty = max(Decimal('0'), base_qty - Decimal(str(already_returned_map.get(item.id) or 0)))
                    if rem_qty > Decimal('0'):
                        if item.product_id:
                            ReturnTaskItem.objects.get_or_create(
                                task=task,
                                product=item.product,
                                defaults={'quantity_to_return': rem_qty, 'quantity_returned': 0}
                            )
                            has_items = True
                        elif item.pos_item_id:
                            self._restock_pos_item_with_batch(item.pos_item_id, rem_qty)
                if not has_items and task.status == 'PENDING':
                    task.status = 'COMPLETED'
                    task.save(update_fields=['status'])

                for pkg in updated_order.packages.all():
                    if hasattr(pkg, 'delivery') and pkg.delivery:
                        if pkg.delivery.status not in ['DELIVERED', 'FAILED']:
                            pkg.delivery.status = 'FAILED'
                            pkg.delivery.save()

            if hasattr(updated_order, 'pick_task') and updated_order.pick_task.status not in ['COMPLETED', 'CANCELLED']:
                updated_order.pick_task.status = 'CANCELLED'
                updated_order.pick_task.save()
            for pkg in updated_order.packages.all():
                pkg.staging_bin_barcode = None
                pkg.save()

            # Reverse Pay Later DEBIT ledger & reduce customer total_due if any
            try:
                from orders.models import PosCustomer
                debits = list(PayLaterLedger.objects.select_for_update().filter(order=updated_order, type='DEBIT'))
                already_reversed = PayLaterLedger.objects.filter(
                    order=updated_order, type='CREDIT', notes__icontains='Order Void/Cancel'
                ).exists()
                if debits and not already_reversed:
                    for deb in debits:
                        cust = PosCustomer.objects.select_for_update().filter(id=deb.customer_id).first()
                        if cust:
                            rev_amt = Decimal(str(deb.amount or 0))
                            PayLaterLedger.objects.create(
                                customer=cust,
                                order=updated_order,
                                type='CREDIT',
                                amount=rev_amt,
                                notes=f'Order Void/Cancel Reversal ({updated_order.invoice_number or updated_order.order_id})',
                                created_by=self.request.user,
                            )
                            cust.total_due = max(Decimal('0.00'), Decimal(str(cust.total_due or 0)) - rev_amt)
                            cust.save(update_fields=['total_due'])
            except Exception:
                pass

            # Reverse loyalty redemption & spend if applied on this order
            try:
                from orders.models import PosCustomer
                redemptions = list(PosLoyaltyRedemption.objects.select_for_update().filter(order=updated_order, status='APPLIED'))
                for red in redemptions:
                    red.status = 'REVERSED'
                    red.save(update_fields=['status'])
                    cust = PosCustomer.objects.select_for_update().filter(id=red.customer_id).first()
                    if cust:
                        cust.loyalty_spend = max(Decimal('0.00'), Decimal(str(cust.loyalty_spend or 0)) - Decimal(str(updated_order.total_amount or 0)))
                        cust.save(update_fields=['loyalty_spend'])
            except Exception:
                pass

            # Decrement gift campaign usage counter if a free gift was granted
            try:
                if getattr(updated_order, 'gift_campaign_id', None):
                    PromotionalGiftCampaign.objects.filter(
                        id=updated_order.gift_campaign_id, times_redeemed__gt=0
                    ).update(times_redeemed=F('times_redeemed') - 1)
            except Exception:
                pass

            # Reverse same-day open POSShift drawer totals for voided POS bills
            try:
                if updated_order.order_type == 'OFFLINE' and updated_order.store_id:
                    from orders.models import POSShift, OrderPayment
                    open_shift = (
                        POSShift.objects.select_for_update()
                        .filter(store_id=updated_order.store_id, status='OPEN', opening_time__lte=updated_order.created_at)
                        .order_by('-opening_time')
                        .first()
                    )
                    if open_shift:
                        payments = list(OrderPayment.objects.filter(order=updated_order))
                        cash_rev = Decimal('0.00')
                        upi_rev = Decimal('0.00')
                        card_rev = Decimal('0.00')
                        if payments:
                            for p in payments:
                                pm = str(p.payment_method or '').upper()
                                amt = Decimal(str(p.amount or 0))
                                if pm in ('CASH', 'COD'):
                                    cash_rev += amt
                                elif pm in ('UPI', 'ONLINE'):
                                    upi_rev += amt
                                elif pm in ('CARD',):
                                    card_rev += amt
                        else:
                            pm = str(updated_order.payment_method or '').upper()
                            amt = Decimal(str(updated_order.total_amount or 0))
                            if pm in ('CASH', 'COD'):
                                cash_rev = amt
                            elif pm in ('UPI', 'ONLINE'):
                                upi_rev = amt
                            elif pm == 'CARD':
                                card_rev = amt
                        open_shift.cash_sales_total = max(Decimal('0.00'), Decimal(str(open_shift.cash_sales_total or 0)) - cash_rev)
                        open_shift.upi_sales_total = max(Decimal('0.00'), Decimal(str(open_shift.upi_sales_total or 0)) - upi_rev)
                        open_shift.card_sales_total = max(Decimal('0.00'), Decimal(str(open_shift.card_sales_total or 0)) - card_rev)
                        open_shift.expected_cash_in_drawer = max(Decimal('0.00'), Decimal(str(open_shift.expected_cash_in_drawer or 0)) - cash_rev)
                        open_shift.save(update_fields=['cash_sales_total', 'upi_sales_total', 'card_sales_total', 'expected_cash_in_drawer'])
            except Exception:
                pass

            record_audit_log(
                action='ORDER_CANCEL',
                summary=f'Cancelled order {updated_order.invoice_number or updated_order.order_id} (₹{updated_order.total_amount})',
                request=self.request,
                store=updated_order.store,
                target_model='Order',
                target_id=str(updated_order.id),
                changes={'old_status': old_status, 'new_status': new_status, 'total_amount': float(updated_order.total_amount or 0)},
            )
        elif old_status != new_status:
            record_audit_log(
                action='ORDER_STATUS_UPDATE',
                summary=f'Updated order {updated_order.invoice_number or updated_order.order_id} from {old_status} to {new_status}',
                request=self.request,
                store=updated_order.store,
                target_model='Order',
                target_id=str(updated_order.id),
                changes={'old_status': old_status, 'new_status': new_status},
            )

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def partial_cancel_item(self, request, pk=None):
        order = Order.objects.select_for_update().get(pk=self.get_object().pk)
        if order.status == 'CANCELLED':
            return Response({'error': 'Order is already cancelled.'}, status=status.HTTP_400_BAD_REQUEST)
        item_id = request.data.get('item_id')

        try:
            item = order.items.select_for_update().get(id=item_id)
        except OrderItem.DoesNotExist:
            return Response({'error': 'Item not found in order'}, status=status.HTTP_404_NOT_FOUND)

        if getattr(item, 'is_cancelled', False):
            return Response({'error': 'Item is already cancelled'}, status=status.HTTP_400_BAD_REQUEST)

        already_ret = CustomerReturnExchange.objects.filter(
            order=order, order_item=item
        ).aggregate(s=Sum('quantity'))['s'] or Decimal('0')
        raw_qty = Decimal(str(item.picked_quantity if item.picked_quantity is not None else item.quantity or 0))
        qty_to_cancel = max(Decimal('0'), raw_qty - Decimal(str(already_ret)))
        if qty_to_cancel <= Decimal('0'):
            return Response({'error': 'This item has already been fully returned.'}, status=status.HTTP_400_BAD_REQUEST)

        # Deduct proportional bill-level discount so refund matches net collected price (CGST Act Sec 15(3))
        line_gross = (Decimal(str(item.price or 0)) * qty_to_cancel).quantize(Decimal('0.01'))
        active_gross = sum(
            (Decimal(str(it.price or 0)) * Decimal(str(it.quantity or 0)) for it in order.items.filter(is_cancelled=False) if not getattr(it, 'is_free_gift', False)),
            Decimal('0.00'),
        )
        bill_disc = Decimal(str(order.discount_amount or 0))
        prop_disc = Decimal('0.00')
        if active_gross > Decimal('0.00') and bill_disc > Decimal('0.00') and not getattr(item, 'is_free_gift', False):
            prop_disc = min(line_gross, (bill_disc * (line_gross / active_gross)).quantize(Decimal('0.01')))
        cancel_amount = max(Decimal('0.00'), (line_gross - prop_disc).quantize(Decimal('0.01')))

        order.total_amount = max(Decimal('0.00'), Decimal(str(order.total_amount or 0)) - cancel_amount)
        order.refund_amount = Decimal(str(order.refund_amount or 0)) + cancel_amount

        # Properly handle inventory release based on order status
        if order.status in ['PENDING', 'PAYMENT_PENDING', 'CONFIRMED']:
            if item.product_id:
                from inventory.services import release_stock
                release_stock(item.product, qty_to_cancel, store=order.store)
            elif item.pos_item_id:
                self._restock_pos_item_with_batch(item.pos_item_id, qty_to_cancel)
        elif order.status in ['PACKING', 'PACKED', 'OUT_FOR_DELIVERY', 'DELIVERED', 'COMPLETED']:
            from orders.models import ReturnTask, ReturnTaskItem
            if item.product_id:
                task, _ = ReturnTask.objects.get_or_create(
                    order=order,
                    defaults={'store': order.store, 'status': 'PENDING'}
                )
                if task.status == 'COMPLETED':
                    task.status = 'PENDING'
                    task.save(update_fields=['status'])
                task_item, _ = ReturnTaskItem.objects.get_or_create(
                    task=task,
                    product=item.product,
                    defaults={'quantity_to_return': 0, 'quantity_returned': 0}
                )
                task_item.quantity_to_return += qty_to_cancel
                task_item.save()
            elif item.pos_item_id:
                self._restock_pos_item_with_batch(item.pos_item_id, qty_to_cancel)

        # If paid via Pay Later, credit back the cancelled net amount to customer's Pay Later account
        try:
            from orders.models import PosCustomer
            deb = PayLaterLedger.objects.select_for_update().filter(order=order, type='DEBIT').first()
            if deb and cancel_amount > Decimal('0.00'):
                cust = PosCustomer.objects.select_for_update().filter(id=deb.customer_id).first()
                if cust:
                    credit_amt = min(cancel_amount, Decimal(str(cust.total_due or 0)))
                    if credit_amt > Decimal('0.00'):
                        PayLaterLedger.objects.create(
                            customer=cust,
                            order=order,
                            type='CREDIT',
                            amount=credit_amt,
                            notes=f'Partial Cancel Credit: {item.product_name} ({order.invoice_number or order.order_id})',
                            created_by=request.user,
                        )
                        cust.total_due = max(Decimal('0.00'), Decimal(str(cust.total_due or 0)) - credit_amt)
                        cust.save(update_fields=['total_due'])
        except Exception:
            pass

        item.is_cancelled = True
        item.save(update_fields=['is_cancelled'])
        order.save(update_fields=['total_amount', 'refund_amount'])

        record_audit_log(
            action='ORDER_PARTIAL_CANCEL',
            summary=f'Cancelled item "{item.product_name}" (qty {qty_to_cancel}, ₹{cancel_amount}) on {order.invoice_number or order.order_id}',
            request=request,
            store=order.store,
            target_model='Order',
            target_id=str(order.id),
            changes={'item_id': item.id, 'qty': float(qty_to_cancel), 'refund_amount': float(cancel_amount)},
        )

        serializer = self.get_serializer(order)
        return Response(serializer.data)

    @action(detail=True, methods=['get', 'post'], url_path='digital-bill')
    def digital_bill(self, request, pk=None):
        """
        Generate and return digital bill for WhatsApp / SMS dispatch.
        Accepts optional phone parameter in body or query to override customer phone.
        """
        order = self.get_object()
        phone = (
            request.data.get('phone')
            or request.query_params.get('phone')
            or getattr(order, 'customer_phone', '')
            or (getattr(order.user, 'phone', '') if getattr(order, 'user', None) else '')
        )
        channel = request.data.get('channel') or request.query_params.get('channel') or 'whatsapp'

        from orders.digital_receipt_service import (
            format_whatsapp_bill_text,
            format_sms_bill_text,
            clean_phone_number
        )

        clean_p = clean_phone_number(phone)
        store = getattr(order, 'store', None)

        if channel == 'sms':
            msg_text = format_sms_bill_text(order, store)
            return Response({
                'status': 'success',
                'order_id': order.id,
                'invoice_number': getattr(order, 'invoice_number', None) or f"ED-POS-{order.id}",
                'channel': channel,
                'phone': clean_p,
                'message_text': msg_text,
            }, status=status.HTTP_200_OK)

        msg_text = format_whatsapp_bill_text(order, store)
        if request.method == 'POST' and str(request.data.get('dispatch', 'true')).lower() not in ('false', '0', 'no'):
            from core.whatsapp_service import send_whatsapp_message
            from django.conf import settings as django_settings
            invoice_num = getattr(order, 'invoice_number', None) or getattr(order, 'order_id', None) or f"ED-POS-{order.id}"
            site_url = getattr(django_settings, 'SITE_URL', 'http://localhost:8000').rstrip('/')
            bill_url = f"{site_url}/bill/{invoice_num}/"
            store_name = (store.pos_display_name or store.name) if store else 'Store'
            wa_res = send_whatsapp_message(
                store=store,
                phone=clean_p,
                text_message=msg_text,
                template_name=getattr(store, 'whatsapp_bill_template', '') or '',
                template_params=[store_name, invoice_num, f"{float(order.total_amount or 0):.2f}", bill_url],
            )
            if not wa_res['sent']:
                return Response({
                    'status': 'error',
                    'error': wa_res['error'],
                    'delivery_status': wa_res['status'],
                }, status=status.HTTP_400_BAD_REQUEST if wa_res['status'] == 'NOT_CONFIGURED' else status.HTTP_502_BAD_GATEWAY)
            return Response({
                'status': 'success',
                'sent': True,
                'provider_message_id': wa_res.get('provider_message_id'),
                'order_id': order.id,
                'invoice_number': invoice_num,
                'channel': 'whatsapp',
                'phone': clean_p,
                'message_text': msg_text,
            }, status=status.HTTP_200_OK)

        return Response({
            'status': 'success',
            'order_id': order.id,
            'invoice_number': getattr(order, 'invoice_number', None) or f"ED-POS-{order.id}",
            'channel': channel,
            'phone': clean_p,
            'message_text': msg_text,
        }, status=status.HTTP_200_OK)


class AdminCouponViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCentralCatalogManagerOrReadOnly]
    serializer_class = AdminCouponSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import filter_queryset_by_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = filter_queryset_by_tenant(Coupon.objects.all().order_by('-id'), self.request)
        if sid:
            return qs.filter(store_id=sid)
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import resolve_create_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None
        serializer.save(store=store, tenant=store.tenant if store else resolve_create_tenant(self.request))

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        if serializer.instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can modify global coupons.')
        serializer.save()

    def perform_destroy(self, instance):
        from rest_framework.exceptions import PermissionDenied
        if instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can delete global coupons.')
        instance.delete()


class AdminPosDiscountTierViewSet(viewsets.ModelViewSet):
    permission_classes = [IsCentralCatalogManagerOrReadOnly]
    serializer_class = AdminPosDiscountTierSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import filter_queryset_by_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = filter_queryset_by_tenant(
            PosDiscountTier.objects.annotate(orders_count=Count('orders')).order_by('min_order_amount'),
            self.request,
        )
        if sid:
            qs = qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import resolve_create_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        store = Store.objects.filter(id=sid).first() if sid else None
        serializer.save(store=store, tenant=store.tenant if store else resolve_create_tenant(self.request))

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        if serializer.instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can modify global coupons.')
        serializer.save()

    def perform_destroy(self, instance):
        from rest_framework.exceptions import PermissionDenied
        if instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can delete global coupons.')
        instance.delete()

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        if serializer.instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can modify global discount tiers.')
        if 'store' in self.request.data or 'store_id' in self.request.data:
            sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
            if err:
                raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
            store = Store.objects.filter(id=sid).first() if sid else None
            serializer.save(store=store)
        else:
            serializer.save()

    def perform_destroy(self, instance):
        from rest_framework.exceptions import PermissionDenied
        if instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can delete global discount tiers.')
        instance.delete()


class AdminPosLoyaltyMilestoneViewSet(viewsets.ModelViewSet):
    permission_classes = [IsPromoManagerOrReadOnly]
    serializer_class = AdminPosLoyaltyMilestoneSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import filter_queryset_by_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = filter_queryset_by_tenant(
            PosLoyaltyMilestone.objects.annotate(
                redemptions_count=Count('redemptions', filter=Q(redemptions__status='APPLIED'))
            ).order_by('spend_threshold', 'id'),
            self.request,
        )
        if sid:
            qs = qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        is_global = bool(self.request.data.get('is_global'))
        if is_global:
            if not is_global_admin(self.request.user):
                raise PermissionDenied('Only Admin/CEO can create global loyalty milestones.')
            store = None
        else:
            explicit_store = self.request.data.get('store')
            target_sid = parse_store_id(explicit_store) if explicit_store not in (None, '', 'null') else sid
            store = Store.objects.filter(id=target_sid).first() if target_sid else None
            if store and not is_global_admin(self.request.user) and sid and target_sid != sid:
                raise PermissionDenied('Managers can only create loyalty milestones for their assigned store.')
        from core.utils.tenant_scope import resolve_create_tenant
        serializer.save(store=store, tenant=store.tenant if store else resolve_create_tenant(self.request))

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        if serializer.instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can modify global loyalty milestones.')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        new_store = serializer.validated_data.get('store', serializer.instance.store)
        if not is_global_admin(self.request.user):
            if new_store is None or (sid and new_store.id != sid):
                raise PermissionDenied('Managers can only keep loyalty milestones scoped to their assigned store.')
        serializer.save()

    def perform_destroy(self, instance):
        from rest_framework.exceptions import PermissionDenied
        if instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can delete global loyalty milestones.')
        instance.delete()


class AdminPosLoyaltyRedemptionViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsSupervisorOrManagerOrAdmin]
    serializer_class = AdminPosLoyaltyRedemptionSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import filter_queryset_by_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = PosLoyaltyRedemption.objects.select_related('customer', 'order', 'milestone').order_by('-created_at')
        qs = filter_queryset_by_tenant(qs, self.request, field='order__store__tenant_id')
        if sid:
            qs = qs.filter(order__store_id=sid)
            from warehouse.models import Store as WhStore
            st_type = WhStore.objects.filter(id=sid).values_list('store_type', flat=True).first()
            if st_type in ('SUPER_STORE', 'RETAIL_STORE'):
                qs = qs.filter(order__order_type='OFFLINE')
            elif st_type == 'DARK_STORE':
                qs = qs.filter(order__order_type='ONLINE')
        return qs


class AdminCustomerReturnExchangeViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsCashierOrAbove]
    serializer_class = AdminCustomerReturnExchangeSerializer
    pagination_class = AdminPagination
    queryset = CustomerReturnExchange.objects.all().select_related('order', 'order_item', 'order_item__product', 'order_item__pos_item', 'processed_by').order_by('-created_at')

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        qs = super().get_queryset()
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        if sid:
            qs = qs.filter(order__store_id=sid)
            from warehouse.models import Store as WhStore
            st_type = WhStore.objects.filter(id=sid).values_list('store_type', flat=True).first()
            if st_type in ('SUPER_STORE', 'RETAIL_STORE'):
                qs = qs.filter(order__order_type='OFFLINE')
            elif st_type == 'DARK_STORE':
                qs = qs.filter(order__order_type='ONLINE')

        search = self.request.query_params.get('search') or self.request.query_params.get('q')
        if search:
            clean_s = str(search).strip().lstrip('#').strip()
            ret_q = (
                Q(order__order_id__icontains=clean_s) |
                Q(order__invoice_number__icontains=clean_s) |
                Q(order_item__product_name__icontains=clean_s) |
                Q(order_item__product__name__icontains=clean_s) |
                Q(order_item__product__barcode__icontains=clean_s) |
                Q(order_item__pos_item__name__icontains=clean_s) |
                Q(order_item__pos_item__barcode__icontains=clean_s) |
                Q(condition__icontains=clean_s) |
                Q(action__icontains=clean_s)
            )
            if clean_s.isdigit():
                ret_q |= Q(order__id=int(clean_s)) | Q(id=int(clean_s))
            qs = qs.filter(ret_q).distinct()
        return qs


class AdminPromotionalGiftCampaignViewSet(viewsets.ModelViewSet):
    permission_classes = [IsPromoManagerOrReadOnly]
    serializer_class = AdminPromotionalGiftCampaignSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import filter_queryset_by_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        qs = PromotionalGiftCampaign.objects.select_related('gift_product', 'store').annotate(
            _total_gift_cost=Coalesce(
                Sum('orders__gift_cost_total', filter=~Q(orders__status='CANCELLED')),
                Value(Decimal('0.00')),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        ).order_by('-priority', '-id')
        qs = filter_queryset_by_tenant(qs, self.request)
        if sid:
            qs = qs.filter(Q(store_id=sid) | Q(store__isnull=True))
        return qs

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        from core.utils.tenant_scope import resolve_create_tenant
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        is_global = bool(self.request.data.get('is_global')) or (
            self.request.data.get('store') in (None, '', 'null') and sid is None
        )
        if is_global:
            if not is_global_admin(self.request.user):
                raise PermissionDenied('Only Admin/CEO can create global free gift campaigns.')
            store = None
        else:
            explicit_store = self.request.data.get('store')
            target_sid = parse_store_id(explicit_store) if explicit_store not in (None, '', 'null') else sid
            store = Store.objects.filter(id=target_sid).first() if target_sid else None
            if store and not is_global_admin(self.request.user) and target_sid != sid:
                raise PermissionDenied('Managers can only create gift campaigns for their assigned store.')
        save_kwargs = {'store': store}
        if hasattr(PromotionalGiftCampaign, 'tenant'):
            save_kwargs['tenant'] = store.tenant if store else resolve_create_tenant(self.request)
        serializer.save(**save_kwargs)

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        if serializer.instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can modify global free gift campaigns.')
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store access.'))
        new_store = serializer.validated_data.get('store', serializer.instance.store)
        if not is_global_admin(self.request.user):
            if new_store is None or (sid and new_store.id != sid):
                raise PermissionDenied('Managers can only keep gift campaigns scoped to their assigned store.')
        serializer.save()

    def perform_destroy(self, instance):
        from rest_framework.exceptions import PermissionDenied
        if instance.store_id is None and not is_global_admin(self.request.user):
            raise PermissionDenied('Only Admin/CEO can delete global free gift campaigns.')
        instance.delete()
