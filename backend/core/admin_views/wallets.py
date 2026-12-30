from decimal import Decimal
from django.db import transaction
from django.db.models import Q, Sum
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response

from exidash_backend.pagination import AdminPagination
from users.models import User, CustomerWallet, WalletTransaction, Address
from orders.models import Order
from users.serializers import CustomerWalletSerializer, WalletTransactionSerializer
from users.wallet_service import credit_wallet, debit_wallet, get_or_create_wallet, WalletError
from core.permissions import IsAccountantOrAdmin
from core.utils.stores import get_user_allowed_store_ids


class AdminWalletViewSet(viewsets.ReadOnlyModelViewSet):
    """Admin API for inspecting customer wallet balances, passbook history, manual adjustments, and freezes."""
    permission_classes = [IsAccountantOrAdmin]
    serializer_class = CustomerWalletSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        qs = CustomerWallet.objects.select_related('user').order_by('-balance', '-updated_at')
        allowed = get_user_allowed_store_ids(self.request.user)
        if allowed is not None:
            if not allowed:
                return CustomerWallet.objects.none()
            qs = qs.filter(
                Q(user__store_id__in=allowed)
                | Q(user__registered_stores__id__in=allowed)
                | Q(user_id__in=Address.objects.filter(nearest_store_id__in=allowed).values('user_id'))
                | Q(user_id__in=Order.objects.filter(store_id__in=allowed).values('user_id'))
            ).distinct()

        search = (self.request.query_params.get('search') or self.request.query_params.get('q') or '').strip()
        if search:
            qs = qs.filter(
                Q(user__name__icontains=search)
                | Q(user__phone__icontains=search)
                | Q(user__email__icontains=search)
                | Q(user__user_code__icontains=search)
            )
        frozen = self.request.query_params.get('is_frozen')
        if frozen in ('true', '1'):
            qs = qs.filter(is_frozen=True)
        elif frozen in ('false', '0'):
            qs = qs.filter(is_frozen=False)
        return qs

    def retrieve(self, request, *args, **kwargs):
        wallet = self.get_object()
        data = CustomerWalletSerializer(wallet).data
        txs = wallet.transactions.select_related('order', 'created_by')[:60]
        data['transactions'] = WalletTransactionSerializer(txs, many=True).data
        return Response(data)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        qs = self.get_queryset()
        agg = qs.aggregate(
            total_liability=Sum('balance'),
            total_credited=Sum('total_credited'),
            total_debited=Sum('total_debited'),
        )
        return Response({
            'total_wallets': qs.count(),
            'active_wallets_with_balance': qs.filter(balance__gt=0).count(),
            'frozen_wallets': qs.filter(is_frozen=True).count(),
            'total_wallet_liability': float(agg['total_liability'] or Decimal('0.00')),
            'total_credited_lifetime': float(agg['total_credited'] or Decimal('0.00')),
            'total_debited_lifetime': float(agg['total_debited'] or Decimal('0.00')),
        })

    @action(detail=False, methods=['post'])
    def ensure_for_user(self, request):
        user_id = request.data.get('user_id')
        if not user_id:
            return Response({'error': 'user_id is required.'}, status=status.HTTP_400_BAD_REQUEST)
        user = User.objects.filter(pk=user_id).first()
        if not user:
            return Response({'error': 'User not found.'}, status=status.HTTP_404_NOT_FOUND)
        allowed = get_user_allowed_store_ids(request.user)
        if allowed is not None:
            user_allowed = (
                (user.store_id in allowed)
                or user.registered_stores.filter(id__in=allowed).exists()
                or user.addresses.filter(nearest_store_id__in=allowed).exists()
                or user.orders.filter(store_id__in=allowed).exists()
            )
            if not user_allowed:
                return Response({'error': 'Not authorized for this customer.'}, status=status.HTTP_403_FORBIDDEN)
        wallet = get_or_create_wallet(user)
        data = CustomerWalletSerializer(wallet).data
        txs = wallet.transactions.select_related('order', 'created_by')[:50]
        data['transactions'] = WalletTransactionSerializer(txs, many=True).data
        return Response(data)

    @action(detail=True, methods=['post'])
    def adjust(self, request, pk=None):
        wallet = self.get_object()
        tx_type = str(request.data.get('tx_type') or 'CREDIT').strip().upper()
        category = str(request.data.get('category') or 'ADMIN_ADJUSTMENT').strip().upper()
        reason = str(request.data.get('reason') or request.data.get('description') or '').strip()
        raw_amount = request.data.get('amount')

        if tx_type not in ('CREDIT', 'DEBIT'):
            return Response({'error': 'tx_type must be CREDIT or DEBIT.'}, status=status.HTTP_400_BAD_REQUEST)
        if not reason or len(reason) < 3:
            return Response({'error': 'A clear adjustment reason (at least 3 characters) is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if category not in ('ADMIN_ADJUSTMENT', 'CASHBACK', 'ORDER_REFUND', 'RETURN_REFUND'):
            category = 'ADMIN_ADJUSTMENT'

        try:
            if tx_type == 'CREDIT':
                updated_wallet, tx = credit_wallet(
                    wallet.user,
                    raw_amount,
                    category=category,
                    description=f'Admin credit: {reason}',
                    created_by=request.user,
                    allow_frozen=True,
                )
            else:
                updated_wallet, tx = debit_wallet(
                    wallet.user,
                    raw_amount,
                    category='ADMIN_ADJUSTMENT',
                    description=f'Admin debit: {reason}',
                    created_by=request.user,
                )
        except WalletError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        data = CustomerWalletSerializer(updated_wallet).data
        data['transaction'] = WalletTransactionSerializer(tx).data
        data['transactions'] = WalletTransactionSerializer(
            updated_wallet.transactions.select_related('order', 'created_by')[:50],
            many=True,
        ).data
        return Response(data)

    @action(detail=True, methods=['post'])
    def toggle_freeze(self, request, pk=None):
        with transaction.atomic():
            wallet = CustomerWallet.objects.select_for_update().get(pk=self.get_object().pk)
            new_state = not wallet.is_frozen
            reason = str(request.data.get('reason') or '').strip()
            wallet.is_frozen = new_state
            wallet.freeze_reason = reason[:255] if new_state else ''
            wallet.save(update_fields=['is_frozen', 'freeze_reason', 'updated_at'])
        return Response(CustomerWalletSerializer(wallet).data)
