from rest_framework import viewsets
from core.permissions import IsEmployeeOrRider, IsManagerOrAdmin
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone
from django.db.models import Q, Sum
from .models import RiderProfile, Delivery
from .serializers import RiderProfileSerializer, DeliverySerializer
import logging

logger = logging.getLogger(__name__)

class RiderProfileViewSet(viewsets.ModelViewSet):
    queryset = RiderProfile.objects.all()
    serializer_class = RiderProfileSerializer
    permission_classes = [IsEmployeeOrRider]

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsManagerOrAdmin()]
        return [IsEmployeeOrRider()]

    def get_queryset(self):
        from core.utils.stores import is_global_admin, get_user_allowed_store_ids
        user = self.request.user
        if is_global_admin(user):
            return RiderProfile.objects.all().select_related('user')
        if getattr(user, 'role', '') == 'MANAGER':
            allowed = get_user_allowed_store_ids(user)
            return (
                RiderProfile.objects.filter(
                    Q(user__store_id__in=allowed) | Q(user__registered_stores__id__in=allowed)
                )
                .distinct()
                .select_related('user')
            )
        return RiderProfile.objects.filter(user=user).select_related('user')

    @action(detail=False, methods=['get', 'patch'])
    def me(self, request):
        profile = RiderProfile.objects.filter(user=request.user).first()
        if not profile:
            return Response({'error': 'Rider profile not found.'}, status=404)
        if request.method == 'PATCH':
            raw = dict(request.data)
            if 'current_lat' in raw and 'current_latitude' not in raw:
                raw['current_latitude'] = raw['current_lat']
            if 'current_lng' in raw and 'current_longitude' not in raw:
                raw['current_longitude'] = raw['current_lng']
            allowed_fields = {'is_online', 'current_latitude', 'current_longitude'}
            data = {k: v for k, v in raw.items() if k in allowed_fields}
            serializer = self.get_serializer(profile, data=data, partial=True)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data)
        return Response(self.get_serializer(profile).data)

    @action(detail=False, methods=['post'])
    def toggle_online(self, request):
        profile = RiderProfile.objects.filter(user=request.user).first()
        if not profile:
            return Response({'error': 'Rider profile not found.'}, status=404)
        if 'is_online' in request.data:
            raw_online = request.data.get('is_online')
            if isinstance(raw_online, bool):
                profile.is_online = raw_online
            else:
                profile.is_online = str(raw_online).strip().lower() in ('true', '1', 'yes', 'on')
        else:
            profile.is_online = not profile.is_online
        profile.save(update_fields=['is_online', 'last_updated'])
        return Response({'is_online': profile.is_online})

class DeliveryViewSet(viewsets.ModelViewSet):
    queryset = Delivery.objects.all()
    serializer_class = DeliverySerializer
    permission_classes = [IsEmployeeOrRider]

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsManagerOrAdmin()]
        return [IsEmployeeOrRider()]

    @staticmethod
    def _rider_store_ids(user):
        store_ids = set()
        if getattr(user, 'store_id', None):
            store_ids.add(user.store_id)
        if hasattr(user, 'registered_stores'):
            store_ids.update(user.registered_stores.values_list('id', flat=True))
        return list(store_ids)

    @staticmethod
    def _build_bin_lookup_q(clean_code):
        return (
            Q(package__staging_bin_barcode__iexact=clean_code)
            | Q(package__barcode__iexact=clean_code)
            | Q(package__staging_bin_barcode__iendswith=f'-{clean_code}')
        )

    def get_queryset(self):
        user = self.request.user
        qs = Delivery.objects.all().select_related(
            'package__order__user',
            'package__order__store',
            'rider__user',
        ).order_by('-id')

        if hasattr(user, 'rider_profile'):
            store_ids = self._rider_store_ids(user)
            if store_ids:
                unassigned_q = Q(rider__isnull=True, status='ASSIGNED', package__order__store_id__in=store_ids)
                qs = qs.filter(Q(rider=user.rider_profile) | unassigned_q)
            else:
                qs = qs.filter(rider=user.rider_profile)
        else:
            from core.utils.stores import is_global_admin, get_user_allowed_store_ids
            if not is_global_admin(user):
                qs = qs.filter(package__order__store_id__in=get_user_allowed_store_ids(user))

        status_param = self.request.query_params.get('status')
        if status_param:
            statuses = [s.strip() for s in status_param.split(',') if s.strip()]
            if statuses:
                qs = qs.filter(status__in=statuses)

        active_param = self.request.query_params.get('active')
        if active_param and active_param.lower() in ['true', '1']:
            qs = qs.filter(status__in=['ASSIGNED', 'AT_STORE', 'OUT_FOR_DELIVERY'])

        return qs

    @action(detail=False, methods=['post'])
    def verify_bin(self, request):
        bin_barcode = request.data.get('bin_barcode')
        if not bin_barcode:
            return Response({'error': 'bin_barcode is required'}, status=400)
            
        user = request.user
        if not hasattr(user, 'rider_profile'):
            return Response({'error': 'Only riders can perform this action'}, status=403)
            
        clean_code = str(bin_barcode).strip()
        store_ids = self._rider_store_ids(user)
        rider_filter = Q(rider=user.rider_profile)
        if store_ids:
            rider_filter |= Q(rider__isnull=True, package__order__store_id__in=store_ids)

        deliveries = list(
            Delivery.objects.filter(
                rider_filter,
                self._build_bin_lookup_q(clean_code),
                status__in=['ASSIGNED', 'AT_STORE'],
                package__status='STAGED'
            )
            .select_related('package__order')
            .prefetch_related('package__order__items__product__parent_product')
        )

        if not deliveries:
            return Response({'error': f'No assigned orders found for barcode "{clean_code}". Please scan your staging bin or package.'}, status=404)

        # Get all items from the associated orders
        items_data = []
        for delivery in deliveries:
            order = delivery.package.order
            for item in order.items.all():
                img = (getattr(item.product, 'effective_image', None) or item.product.image_primary) if item.product else None
                img_url = (img.url if hasattr(img, 'url') else str(img)) if img else None
                eff_qty = item.picked_quantity if item.picked_quantity is not None else item.quantity
                items_data.append({
                    'product_name': item.product_name,
                    'sku': (item.product.sku or item.product.barcode) if item.product else 'N/A',
                    'barcode': item.product.barcode if item.product else 'N/A',
                    'quantity': eff_qty,
                    'image': request.build_absolute_uri(img_url) if (img_url and request) else img_url
                })

        return Response({
            'message': 'Bin verified',
            'bin_barcode': clean_code,
            'items': items_data,
            'delivery_count': len(deliveries)
        })

    @action(detail=False, methods=['post'])
    def pickup_from_bin(self, request):
        bin_barcode = request.data.get('bin_barcode')
        if not bin_barcode:
            return Response({'error': 'bin_barcode is required'}, status=400)
            
        user = request.user
        if not hasattr(user, 'rider_profile'):
            return Response({'error': 'Only riders can perform this action'}, status=403)
            
        from orders.models import Package
        from django.db import transaction
        from rest_framework import status
        
        clean_code = str(bin_barcode).strip()
        store_ids = self._rider_store_ids(user)
        rider_filter = Q(rider=user.rider_profile)
        if store_ids:
            rider_filter |= Q(rider__isnull=True, package__order__store_id__in=store_ids)

        with transaction.atomic():
            # Find all packages that are either assigned to this rider or unassigned in this rider's store
            deliveries = Delivery.objects.select_for_update().filter(
                rider_filter,
                self._build_bin_lookup_q(clean_code),
                status__in=['ASSIGNED', 'AT_STORE'],
                package__status='STAGED'
            )
            
            if not deliveries.exists():
                return Response({'error': f'No assigned orders found for barcode "{clean_code}".'}, status=status.HTTP_404_NOT_FOUND)
                
            collected_count = 0
            order_ids = []
            
            for delivery in deliveries:
                package = delivery.package
                package.status = 'DISPATCHED'
                package.save()
                
                delivery.status = 'OUT_FOR_DELIVERY'
                if delivery.rider is None:
                    delivery.rider = user.rider_profile
                delivery.save()
                
                order = package.order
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
                from orders.realtime import broadcast_order_realtime
                transaction.on_commit(lambda o=order: broadcast_order_realtime(o, 'OUT_FOR_DELIVERY'))
                
                collected_count += 1
                order_ids.append(order.order_id)
                
        return Response({'message': f'{collected_count} package(s) collected. Out for delivery!', 'order_ids': order_ids})

    @action(detail=True, methods=['post'])
    def mark_delivered(self, request, pk=None):
        """Rider marks an order as delivered after handing it to the customer."""
        from rest_framework import status as drf_status
        from django.conf import settings
        from django.db import transaction

        delivery_obj = self.get_object()
        user = request.user
        if not hasattr(user, 'rider_profile'):
            return Response({'error': 'Only riders can mark deliveries.'}, status=drf_status.HTTP_403_FORBIDDEN)

        otp = str(request.data.get('otp') or '').strip()
        is_dev_super_otp = settings.DEBUG and otp == '1234'

        with transaction.atomic():
            delivery = Delivery.objects.select_for_update(of=('self',)).select_related('package__order').get(id=delivery_obj.id)
            if delivery.rider and delivery.rider != user.rider_profile:
                return Response({'error': 'Only the assigned rider can mark this delivery as delivered.'}, status=drf_status.HTTP_403_FORBIDDEN)

            if delivery.status == 'DELIVERED':
                return Response({'error': 'This delivery is already marked as delivered.'}, status=drf_status.HTTP_400_BAD_REQUEST)

            if delivery.status not in ['OUT_FOR_DELIVERY', 'ASSIGNED']:
                return Response({'error': 'Delivery is not in a deliverable state.'}, status=drf_status.HTTP_400_BAD_REQUEST)

            order = delivery.package.order
            if not delivery.rider and order.store_id:
                store_ids = self._rider_store_ids(user)
                if not store_ids or order.store_id not in store_ids:
                    return Response({'error': 'You are not authorized for this store delivery.'}, status=drf_status.HTTP_403_FORBIDDEN)

            requires_otp = bool(order.delivery_otp) or (order.total_amount and order.total_amount > 5000)
            if requires_otp and not order.delivery_otp and delivery.status == 'ASSIGNED':
                import random
                order.delivery_otp = str(random.randint(1000, 9999))
                order.save(update_fields=['delivery_otp'])
            if requires_otp and not is_dev_super_otp:
                if not order.delivery_otp or order.delivery_otp != otp:
                    return Response({'error': 'Valid delivery OTP is required.'}, status=drf_status.HTTP_400_BAD_REQUEST)

            if delivery.rider is None:
                delivery.rider = user.rider_profile
            delivery.status = 'DELIVERED'
            delivery.delivered_at = timezone.now()
            delivery.save()

            order.status = 'DELIVERED'
            order.delivered_at = timezone.now()
            order.save(update_fields=['status', 'delivered_at'])

            # Ensure package status is updated and staging bin cleared
            package = delivery.package
            if package:
                if package.status != 'DISPATCHED':
                    package.status = 'DISPATCHED'
                package.staging_bin_barcode = None
                package.save(update_fields=['status', 'staging_bin_barcode'])

            from orders.realtime import broadcast_order_realtime
            def _after_commit(o=order):
                broadcast_order_realtime(o, 'ORDER_DELIVERED')
                try:
                    from core.tasks import send_order_bill_notification_task
                    send_order_bill_notification_task.delay(o.id, 'DELIVERED')
                except Exception:
                    pass
            transaction.on_commit(_after_commit)

        return Response({'message': f'Order {order.order_id} marked as delivered successfully.'})

    @action(detail=True, methods=['post'])
    def mark_failed(self, request, pk=None):
        """Rider marks an order as failed/cancelled (RTO). Creates a ReturnTask for STORE."""
        from rest_framework import status as drf_status
        from django.db import transaction
        from orders.models import ReturnTask, ReturnTaskItem

        delivery = self.get_object()
        user = request.user
        if not hasattr(user, 'rider_profile'):
            return Response({'error': 'Only riders can mark deliveries as failed.'}, status=drf_status.HTTP_403_FORBIDDEN)

        reason = request.data.get('reason', 'Customer unavailable / Cancelled')

        with transaction.atomic():
            delivery = Delivery.objects.select_for_update(of=('self',)).select_related('package__order__store').get(id=delivery.id)
            if delivery.rider and delivery.rider != user.rider_profile:
                return Response({'error': 'Only the assigned rider can mark this delivery as failed.'}, status=drf_status.HTTP_403_FORBIDDEN)

            order = delivery.package.order
            if not delivery.rider and order.store_id:
                store_ids = self._rider_store_ids(user)
                if store_ids and order.store_id not in store_ids:
                    return Response({'error': 'You are not authorized for this store delivery.'}, status=drf_status.HTTP_403_FORBIDDEN)

            if delivery.status in ['DELIVERED', 'FAILED']:
                return Response({'error': f'This delivery is already marked as {delivery.status}.'}, status=drf_status.HTTP_400_BAD_REQUEST)

            prior_order_status = order.status
            if delivery.rider is None:
                delivery.rider = user.rider_profile
            delivery.status = 'FAILED'
            delivery.save(update_fields=['rider', 'status'])

            from decimal import Decimal
            from users.wallet_service import refund_order_to_wallet_if_applicable
            order.status = 'CANCELLED'
            pm = str(order.payment_method or '').strip().upper()
            wallet_used = Decimal(str(order.wallet_amount_used or 0))
            online_paid = (prior_order_status != 'PAYMENT_PENDING') and (pm not in ['COD', 'PAY_LATER', 'WALLET', 'MIXED'])
            if pm == 'MIXED':
                paid_online_sum = order.payments.filter(
                    payment_method__in=['RAZORPAY', 'UPI', 'CARD', 'ONLINE', 'NET_BANKING']
                ).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
                expected_ref = min(Decimal(str(order.total_amount or 0)), wallet_used + Decimal(str(paid_online_sum)))
                online_paid = paid_online_sum > Decimal('0.00')
            else:
                rem_total = Decimal(str(order.total_amount or 0))
                expected_ref = rem_total if (pm == 'WALLET' or online_paid) else min(rem_total, wallet_used)
            if expected_ref > Decimal('0.00'):
                credited = refund_order_to_wallet_if_applicable(
                    order,
                    expected_ref,
                    prior_order_status=prior_order_status,
                    category='ORDER_REFUND',
                    reference_id=f'DEL_FAIL_{order.order_id}',
                    description=f'Delivery failure refund for Order #{order.order_id}',
                    created_by=user,
                    allow_online_to_wallet=True,
                )
                prev_refund = Decimal(str(order.refund_amount or 0))
                order.refund_amount = prev_refund + expected_ref
                order.refund_status = 'PROCESSED' if credited >= expected_ref else 'PENDING'
            order.save(update_fields=['status', 'refund_amount', 'refund_status'])

            return_store = order.store
            if not return_store:
                from warehouse.models import Store
                rider_sids = self._rider_store_ids(user)
                if rider_sids:
                    return_store = Store.objects.filter(id__in=rider_sids).first()
                if not return_store:
                    return_store = Store.objects.filter(is_active=True, store_type='DARK_STORE').first() or Store.objects.filter(is_active=True).exclude(store_type='MEGA_STORE').first() or Store.objects.first()

            if not return_store:
                logger.error(f"Cannot create ReturnTask for order {order.order_id}: no store found.")
            else:
                task, created = ReturnTask.objects.get_or_create(
                    order=order,
                    store=return_store,
                    defaults={'status': 'PENDING'}
                )
                if created:
                    for item in order.items.all():
                        qty_to_return = item.picked_quantity if item.picked_quantity is not None else item.quantity
                        if qty_to_return > 0 and item.product_id:
                            ReturnTaskItem.objects.get_or_create(
                                task=task,
                                product=item.product,
                                defaults={'quantity_to_return': qty_to_return, 'quantity_returned': 0}
                            )

            from orders.realtime import broadcast_order_realtime
            transaction.on_commit(lambda o=order: broadcast_order_realtime(o, 'DELIVERY_FAILED'))

        return Response({'message': f'Order {order.order_id} marked as failed. Return Task generated.'})

from rest_framework.views import APIView
from django.utils import timezone

class EarningsSummaryView(APIView):
    # This view is for riders to see their earnings summary
    permission_classes = [IsEmployeeOrRider]

    def get(self, request):
        user = request.user
        if not hasattr(user, 'rider_profile'):
            return Response({'error': 'Only riders can view earnings'}, status=403)
            
        from django.db.models import Count
        from django.db.models.functions import TruncDate

        now = timezone.localtime(timezone.now())
        start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        window_start = start_of_day - timezone.timedelta(days=5)

        per_delivery_rate = getattr(user.rider_profile, 'per_delivery_rate', None) or 30
        rate_int = int(per_delivery_rate)

        # Single grouped query for today + past 5 days
        daily_rows = (
            Delivery.objects.filter(
                rider=user.rider_profile,
                status='DELIVERED',
                delivered_at__gte=window_start,
            )
            .annotate(day=TruncDate('delivered_at'))
            .values('day')
            .annotate(trips=Count('id'))
        )
        trips_by_day = {row['day']: row['trips'] for row in daily_rows}
        today_date = start_of_day.date()
        today_trips = trips_by_day.get(today_date, 0)
        today_earnings = today_trips * rate_int

        payouts = []
        for i in range(1, 6):
            day_start = start_of_day - timezone.timedelta(days=i)
            count = trips_by_day.get(day_start.date(), 0)
            if count > 0:
                payouts.append({
                    'date': day_start.strftime('%b %d, %Y'),
                    'trips': count,
                    'amount': count * rate_int
                })

        # Calculate online time from earliest delivery today to now
        first_delivery = (
            Delivery.objects.filter(
                rider=user.rider_profile,
                status='DELIVERED',
                delivered_at__gte=start_of_day,
            )
            .only('delivered_at')
            .order_by('delivered_at')
            .first()
        )
        if first_delivery and first_delivery.delivered_at:
            online_seconds = int((timezone.now() - first_delivery.delivered_at).total_seconds())
            online_hours = online_seconds // 3600
            online_minutes = (online_seconds % 3600) // 60
            time_online = f"{online_hours}h {online_minutes}m"
        else:
            time_online = "0h 0m"
        
        return Response({
            'today_earnings': today_earnings,
            'today_trips': today_trips,
            'time_online': time_online,
            'payouts': payouts
        })
