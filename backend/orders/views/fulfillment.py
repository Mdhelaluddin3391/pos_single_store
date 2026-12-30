import logging
import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

try:
    import razorpay
except ImportError:
    razorpay = None

from core.permissions import IsEmployee
from delivery.services import assign_rider_to_package
from inventory.services import handle_pick_adjustment
from ..models import Order, Package, PickTask
from ..serializers import PackageSerializer, PickTaskSerializer

logger = logging.getLogger(__name__)


class PickTaskViewSet(viewsets.ModelViewSet):
    serializer_class = PickTaskSerializer
    permission_classes = [IsEmployee]

    def get_queryset(self):
        user = self.request.user
        qs = PickTask.objects.select_related(
            'order__user', 'order__cashier', 'order__store'
        ).prefetch_related(
            'order__items', 'order__packages__delivery__rider__user'
        ).exclude(order__store__store_type='MEGA_STORE')
        
        terminal_order_statuses = ['DELIVERED', 'COMPLETED', 'CANCELLED', 'RETURNED', 'FAILED']
        from django.db.models import Q
        from core.utils.stores import resolve_request_store, is_global_admin
        store = resolve_request_store(self.request)
        if store:
            if store.store_type == 'MEGA_STORE':
                return qs.none()
            qs = qs.filter(order__store=store)
        elif not is_global_admin(user):
            return qs.none()
        if user.role == 'EMPLOYEE':
            qs = qs.filter(
                Q(status='PENDING') | Q(status='PICKING', assigned_to=user) | Q(status='COMPLETED', assigned_to=user)
            )
        status_param = self.request.query_params.get('status')
        if status_param:
            statuses = [s.strip() for s in status_param.split(',') if s.strip()]
            if statuses:
                qs = qs.filter(status__in=statuses)
        return qs.exclude(order__status__in=terminal_order_statuses)

    @action(detail=False, methods=['get'])
    def summary_counts(self, request):
        from core.utils.stores import resolve_request_store
        from django.db.models import Q
        store = resolve_request_store(request)
        terminal_order_statuses = ['DELIVERED', 'COMPLETED', 'CANCELLED', 'RETURNED', 'FAILED']
        
        picks_qs = PickTask.objects.exclude(order__status__in=terminal_order_statuses).exclude(order__store__store_type='MEGA_STORE')
        if store:
            if store.store_type == 'MEGA_STORE':
                return Response({'pending_picks': 0, 'pending_dispatches': 0})
            picks_qs = picks_qs.filter(order__store=store)
        user = request.user
        if user.is_authenticated and getattr(user, 'role', None) == 'EMPLOYEE':
            picks_qs = picks_qs.filter(
                Q(status='PENDING') | Q(status='PICKING', assigned_to=user) | Q(status='COMPLETED', assigned_to=user)
            )
        pending_picks = picks_qs.filter(status__in=['PENDING', 'PICKING']).count()
        
        packages_qs = Package.objects.filter(order__status='PACKING')
        if store:
            packages_qs = packages_qs.filter(order__store=store)
        pending_dispatches = packages_qs.count()
        
        return Response({
            'pending_picks': pending_picks,
            'pending_dispatches': pending_dispatches
        })

    @action(detail=True, methods=['post'])
    def complete_pick(self, request, pk=None):
        if getattr(request.user, 'role', '') == 'CASHIER' and not getattr(request.user, 'is_superuser', False):
            return Response({'error': 'Cashiers cannot complete warehouse pick tasks.'}, status=status.HTTP_403_FORBIDDEN)
        pick_task_obj = self.get_object()
        if pick_task_obj.order and pick_task_obj.order.store and pick_task_obj.order.store.store_type == 'MEGA_STORE':
            return Response({'error': 'Customer order picking is disabled on Mega Store Hubs.'}, status=status.HTTP_403_FORBIDDEN)
        if pick_task_obj.status in ('COMPLETED', 'CANCELLED'):
            return Response({'error': f'Pick task is already {pick_task_obj.status.lower()}.'}, status=status.HTTP_400_BAD_REQUEST)

        picked_data = request.data.get('picked_items', []) # e.g. [{'item_id': 1, 'picked_qty': 2, 'picked_from_bin': 'A1'}]
        if picked_data is None:
            picked_data = []
        if not isinstance(picked_data, list):
            raise serializers.ValidationError({'error': "'picked_items' must be a list."})

        picked_map = {}
        for entry in picked_data:
            if not isinstance(entry, dict) or entry.get('item_id') is None:
                raise serializers.ValidationError({'error': "Each entry in 'picked_items' must be an object containing 'item_id'."})
            picked_map[entry['item_id']] = entry

        bin_barcode = request.data.get('bin_barcode')

        with transaction.atomic():
            pick_task = PickTask.objects.select_for_update().get(pk=pick_task_obj.pk)
            if pick_task.status in ('COMPLETED', 'CANCELLED'):
                return Response({'error': f'Pick task is already {pick_task.status.lower()}.'}, status=status.HTTP_400_BAD_REQUEST)
            order = Order.objects.select_for_update().get(pk=pick_task.order_id)
            prior_order_status = order.status
            if prior_order_status in ('CANCELLED', 'DELIVERED', 'COMPLETED'):
                return Response({'error': f'Cannot pick order in {prior_order_status} state.'}, status=status.HTTP_400_BAD_REQUEST)
            items_list = list(order.items.all())
            orig_subtotal = sum((Decimal(str(it.price or 0)) * Decimal(str(it.quantity or 0)) for it in items_list), Decimal('0.00'))
            coupon_factor = (
                min(Decimal('1.00'), Decimal(str(order.discount_amount or 0)) / orig_subtotal)
                if orig_subtotal > Decimal('0.00') else Decimal('0.00')
            )
            total_refund = Decimal('0.00')

            for item in items_list:
                picked_item = picked_map.get(item.id, {})
                raw_qty = picked_item.get('picked_qty', item.quantity)
                try:
                    picked_qty = int(raw_qty)
                except (TypeError, ValueError):
                    raise serializers.ValidationError(
                        {'error': f"Invalid 'picked_qty' for '{item.product_name}'."}
                    )
                picked_from_bin = picked_item.get('picked_from_bin')

                # FIX: Prevent over-picking (picked_qty must not exceed ordered quantity)
                if picked_qty > item.quantity:
                    raise serializers.ValidationError(
                        {'error': f'Picked quantity ({picked_qty}) for "{item.product_name}" exceeds ordered quantity ({item.quantity}).'}
                    )
                if picked_qty < 0:
                    raise serializers.ValidationError(
                        {'error': f'Picked quantity cannot be negative for "{item.product_name}".'}
                    )

                item.picked_quantity = picked_qty
                item.save()

                if picked_qty < item.quantity:
                    # Short Pick occurred (scale refund cleanly for any applied coupon discount)
                    short_qty = item.quantity - picked_qty
                    unit_paid = Decimal(str(item.price or 0)) * (Decimal('1.00') - coupon_factor)
                    refund_val = (unit_paid * Decimal(str(short_qty))).quantize(Decimal('0.01'))
                    total_refund += refund_val

                    # Inventory Adjustments via service layer
                    handle_pick_adjustment(item.product, picked_qty, is_short_pick=True, short_qty=short_qty, picked_from_bin=picked_from_bin, store=order.store)

                else:
                    # Normal Pick via service layer
                    handle_pick_adjustment(item.product, picked_qty, is_short_pick=False, short_qty=0, picked_from_bin=picked_from_bin, store=order.store)

            all_missing = all(item.picked_quantity == 0 for item in items_list)

            if all_missing:
                from users.wallet_service import refund_order_to_wallet_if_applicable
                prev_total = Decimal(str(order.total_amount or 0))
                wallet_used = Decimal(str(order.wallet_amount_used or 0))
                pm_upper = str(order.payment_method or '').strip().upper()
                online_paid = (prior_order_status != 'PAYMENT_PENDING') and (pm_upper not in ('COD', 'PAY_LATER', 'WALLET'))
                order.total_amount = Decimal('0.00')
                expected_ref = prev_total if (pm_upper == 'WALLET' or online_paid) else wallet_used
                if expected_ref > Decimal('0.00'):
                    credited = refund_order_to_wallet_if_applicable(
                        order,
                        expected_ref,
                        prior_order_status=prior_order_status,
                        category='ORDER_REFUND',
                        reference_id=f'SP_ALL_{order.order_id}',
                        description=f'Short-pick cancellation refund for Order #{order.order_id}',
                        created_by=request.user,
                        allow_online_to_wallet=True,
                    )
                    order.refund_amount = expected_ref
                    order.refund_status = 'PROCESSED' if credited >= expected_ref else 'PENDING'
                order.status = 'CANCELLED'
                order.save()

                pick_task.status = 'COMPLETED'
                pick_task.completed_at = timezone.now()
                pick_task.save()

                return Response({'message': 'PickTask completed. Order cancelled because all items were missing.'})

            # Process partial short-pick refund cleanly
            if total_refund > Decimal('0.00'):
                from users.wallet_service import refund_order_to_wallet_if_applicable, get_order_already_wallet_refunded
                applied_refund = min(Decimal(str(order.total_amount or 0)), total_refund)
                new_total = max(Decimal('0.00'), Decimal(str(order.total_amount or 0)) - applied_refund)
                order.total_amount = new_total
                pm_upper = str(order.payment_method or '').strip().upper()
                if pm_upper not in ['COD', 'PAY_LATER'] and prior_order_status != 'PAYMENT_PENDING':
                    credited = refund_order_to_wallet_if_applicable(
                        order,
                        applied_refund,
                        prior_order_status=prior_order_status,
                        category='ORDER_REFUND',
                        reference_id=f'SP_PART_{order.order_id}',
                        description=f'Short-pick item refund for Order #{order.order_id}',
                        created_by=request.user,
                        allow_online_to_wallet=True,
                    )
                    order.refund_amount = Decimal(str(order.refund_amount or 0)) + applied_refund
                    order.refund_status = 'PROCESSED' if credited >= applied_refund else 'PENDING'
                elif Decimal(str(order.wallet_amount_used or 0)) > Decimal('0.00'):
                    already_ref = get_order_already_wallet_refunded(order)
                    unrefunded_wallet = max(Decimal('0.00'), Decimal(str(order.wallet_amount_used or 0)) - already_ref)
                    excess_wallet = max(Decimal('0.00'), unrefunded_wallet - new_total)
                    if excess_wallet > Decimal('0.00'):
                        credited = refund_order_to_wallet_if_applicable(
                            order,
                            excess_wallet,
                            prior_order_status=prior_order_status,
                            category='ORDER_REFUND',
                            reference_id=f'SP_EXC_{order.order_id}',
                            description=f'Short-pick excess wallet refund for Order #{order.order_id}',
                            created_by=request.user,
                        )
                        order.refund_amount = Decimal(str(order.refund_amount or 0)) + credited
                        if credited >= excess_wallet:
                            order.refund_status = 'PROCESSED'
            
            order.status = 'PACKING'
            order.packed_at = timezone.now()
            order.save()

            pick_task.status = 'COMPLETED'
            pick_task.completed_at = timezone.now()
            pick_task.save()
            
            # Automatically create a generic Package for MVP
            import uuid
            barcode = f"PKG-{uuid.uuid4().hex[:8].upper()}"
            package = Package.objects.create(order=order, barcode=barcode)
            
            from ..models import PackageItem
            for item in order.items.all():
                if item.picked_quantity and item.picked_quantity > 0:
                    PackageItem.objects.create(package=package, product=item.product, quantity=item.picked_quantity)

            # Resilient Staging Bin Resolution & Rider Assignment
            from warehouse.models import StagingBin
            staging_bin = None
            clean_bin = str(bin_barcode or '').strip()
            
            if clean_bin:
                # Strict store-scoped match when order.store is present
                bin_qs = StagingBin.objects.filter(store=order.store, is_active=True) if order.store else StagingBin.objects.filter(is_active=True)
                staging_bin = bin_qs.filter(barcode__iexact=clean_bin).first() or bin_qs.filter(barcode__icontains=clean_bin).first()
                if not staging_bin:
                    valid_bins = list(bin_qs.values_list('barcode', flat=True)) if order.store else []
                    valid_msg = f" Available staging bins: {', '.join(valid_bins)}" if valid_bins else ""
                    raise serializers.ValidationError({'error': f'Staging Bin "{bin_barcode}" does not exist or is inactive.{valid_msg}'})
            else:
                # Auto-fallback to store's primary active staging bin
                bin_qs = StagingBin.objects.filter(store=order.store, is_active=True) if order.store else StagingBin.objects.filter(is_active=True)
                staging_bin = bin_qs.first()

            if staging_bin:
                # Ensure bin is not occupied by another active STAGED package (exclude delivered/cancelled orders)
                occupied = Package.objects.filter(
                    status='STAGED', 
                    staging_bin_barcode__iexact=staging_bin.barcode
                ).exclude(id=package.id).exclude(order__status__in=['DELIVERED', 'COMPLETED', 'CANCELLED', 'RETURNED']).exists()
                
                if occupied:
                    raise serializers.ValidationError({'error': f'Staging Bin {staging_bin.barcode} is currently occupied by another active order.'})
                    
                package.status = 'STAGED'
                package.staging_bin_barcode = staging_bin.barcode
                package.save()
                
                from delivery.services import assign_rider_to_package
                assign_rider_to_package(package)

            from ..realtime import broadcast_order_realtime
            transaction.on_commit(lambda o=order: broadcast_order_realtime(o, 'ORDER_PACKED'))

        return Response({'message': 'PickTask completed, packed and dispatched.'})


class PackageViewSet(viewsets.ModelViewSet):
    serializer_class = PackageSerializer
    permission_classes = [IsEmployee]

    def get_queryset(self):
        from core.utils.stores import resolve_request_store, is_global_admin
        qs = Package.objects.select_related('order').prefetch_related('items')
        store = resolve_request_store(self.request)
        if store:
            return qs.filter(order__store=store)
        if not is_global_admin(self.request.user):
            return qs.none()
        return qs.all()

    @action(detail=True, methods=['post'])
    def stage_package(self, request, pk=None):
        package = self.get_object()
        bin_barcode = request.data.get('bin_barcode')
        
        # Allow both PACKED and STAGED (re-staging to different bin is valid)
        if package.status not in ['PACKED', 'STAGED']:
            return Response({'error': 'Only PACKED or STAGED packages can be re-staged'}, status=status.HTTP_400_BAD_REQUEST)
            
        from warehouse.models import StagingBin
        order_store = package.order.store if package.order else None
        staging_bin = None
        clean_bin = str(bin_barcode or '').strip()
        
        bin_qs = StagingBin.objects.filter(store=order_store, is_active=True) if order_store else StagingBin.objects.filter(is_active=True)
        if clean_bin:
            staging_bin = bin_qs.filter(barcode__iexact=clean_bin).first() or bin_qs.filter(barcode__icontains=clean_bin).first()
            if not staging_bin:
                return Response({'error': f'Staging Bin "{bin_barcode}" does not exist or is inactive.'}, status=status.HTTP_404_NOT_FOUND)
        else:
            staging_bin = bin_qs.first()
            if not staging_bin:
                return Response({'error': 'No active staging bin available to stage this package.'}, status=status.HTTP_400_BAD_REQUEST)
            
        # Ensure bin is not occupied by another STAGED package (exclude delivered/cancelled orders)
        occupied = Package.objects.filter(
            status='STAGED', 
            staging_bin_barcode__iexact=staging_bin.barcode
        ).exclude(id=package.id).exclude(order__status__in=['DELIVERED', 'COMPLETED', 'CANCELLED', 'RETURNED']).exists()
        
        if occupied:
            return Response({'error': f'Staging Bin {staging_bin.barcode} is already occupied by another order.'}, status=status.HTTP_400_BAD_REQUEST)
            
        package.status = 'STAGED'
        package.staging_bin_barcode = staging_bin.barcode
        package.save()
        
        from delivery.services import assign_rider_to_package
        assign_rider_to_package(package)
        
        return Response({'message': f'Package staged successfully in bin {staging_bin.barcode}'})

    @action(detail=True, methods=['post'])
    def dispatch_package(self, request, pk=None):
        package_obj = self.get_object()
        with transaction.atomic():
            package = Package.objects.select_for_update().get(pk=package_obj.pk)
            order = Order.objects.select_for_update().get(pk=package.order_id)

            if order.status != 'PACKING':
                return Response({'error': 'Order is not packed yet or already dispatched'}, status=status.HTTP_400_BAD_REQUEST)

            from delivery.services import assign_rider_to_package
            rider = assign_rider_to_package(package)
            if not rider:
                return Response({'error': 'No online riders available'}, status=status.HTTP_400_BAD_REQUEST)

            # Mark package as dispatched
            package.status = 'DISPATCHED'
            package.save()

            order.status = 'OUT_FOR_DELIVERY'
            order.dispatched_at = timezone.now()
            if order.total_amount > 5000 and not order.delivery_otp:
                import random
                order.delivery_otp = str(random.randint(1000, 9999))
                phone = order.user.phone if order.user else order.customer_phone
                if phone:
                    try:
                        from core.utils.notifications import send_sms_otp
                        send_sms_otp(phone, order.delivery_otp)
                    except Exception:
                        pass
            order.save()
            
            # Update Delivery status to OUT_FOR_DELIVERY since this is a manual override
            if hasattr(package, 'delivery'):
                package.delivery.status = 'OUT_FOR_DELIVERY'
                package.delivery.save()

        return Response({'message': 'Package dispatched successfully', 'rider': rider.user.name})
