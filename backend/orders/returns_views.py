from decimal import Decimal
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.utils import timezone
from django.db.models import F, Q
from .models import ReturnTask, ReturnTaskItem
from .returns_serializers import ReturnTaskSerializer
from core.permissions import IsEmployee
from inventory.models import Inventory, StockMovement
from warehouse.models import Bin
from django.db import transaction
from exidash_backend.pagination import AdminPagination


def _get_or_create_bin_inventory(product, store, bin_obj):
    """Resolve a single bin Inventory row safely with row lock even when multiple batches exist."""
    qs = Inventory.objects.select_for_update().filter(product=product, store=store, bin=bin_obj)
    inv = qs.filter(batch__isnull=True).first() or qs.order_by('id').first()
    if inv:
        return inv
    return Inventory.objects.create(
        product=product,
        store=store,
        bin=bin_obj,
        on_hand=Decimal('0.000'),
        reserved=Decimal('0.000'),
        quarantined=Decimal('0.000'),
    )

class ReturnTaskViewSet(viewsets.ModelViewSet):
    permission_classes = [IsEmployee]
    serializer_class = ReturnTaskSerializer
    pagination_class = AdminPagination

    def get_queryset(self):
        from core.utils.stores import resolve_request_store, is_global_admin
        qs = ReturnTask.objects.all().select_related('order', 'store').prefetch_related('items__product').order_by('-created_at')
        store = resolve_request_store(self.request)
        if store:
            qs = qs.filter(store=store)
        elif hasattr(self.request.user, 'store') and self.request.user.store:
            qs = qs.filter(store=self.request.user.store)
        elif not is_global_admin(self.request.user):
            return qs.none()
        status_param = self.request.query_params.get('status')
        if status_param:
            statuses = [s.strip().upper() for s in status_param.split(',') if s.strip()]
            if statuses:
                qs = qs.filter(status__in=statuses)

        search = self.request.query_params.get('search') or self.request.query_params.get('q')
        if search:
            clean_s = str(search).strip().lstrip('#').strip()
            task_q = (
                Q(order__order_id__icontains=clean_s) |
                Q(order__invoice_number__icontains=clean_s) |
                Q(items__product__name__icontains=clean_s) |
                Q(items__product__barcode__icontains=clean_s)
            )
            if clean_s.isdigit():
                task_q |= Q(order__id=int(clean_s)) | Q(id=int(clean_s))
            qs = qs.filter(task_q).distinct()

        return qs

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def putaway(self, request, pk=None):
        task_obj = self.get_object()
        task = ReturnTask.objects.select_for_update().get(pk=task_obj.pk)
        if task.status == 'COMPLETED':
            return Response({'error': 'Return Task is already completed'}, status=status.HTTP_400_BAD_REQUEST)

        barcode = request.data.get('barcode') or request.data.get('sku')
        bin_barcode = request.data.get('bin_barcode')
        
        if not barcode or not bin_barcode:
            return Response({'error': 'Product barcode/SKU and bin barcode are required'}, status=status.HTTP_400_BAD_REQUEST)

        # Find item in task using resilient multi-candidate barcode resolution
        from catalog.barcode_services import find_product_by_barcode
        target_product = find_product_by_barcode(barcode)
        items = None
        if target_product:
            q_filter = Q(product=target_product)
            if getattr(target_product, 'parent_product_id', None):
                q_filter |= Q(product_id=target_product.parent_product_id) | Q(product__parent_product_id=target_product.parent_product_id)
            items = task.items.select_for_update().filter(q_filter, quantity_returned__lt=F('quantity_to_return'))
            if not items.exists():
                items = task.items.select_for_update().filter(q_filter)

        if not items or not items.exists():
            return Response({'error': 'This product is not part of this return task'}, status=status.HTTP_404_NOT_FOUND)
            
        item = items.first()
        if item.quantity_returned >= item.quantity_to_return:
            return Response({'error': 'This item has already been fully put away'}, status=status.HTTP_400_BAD_REQUEST)

        # Validate Bin
        bin_obj = Bin.resolve_from_barcode(task.store, bin_barcode)
        if not bin_obj:
            return Response({'error': 'Invalid Bin Barcode'}, status=status.HTTP_400_BAD_REQUEST)

        # Increment quantity returned
        item.quantity_returned += 1
        item.save()

        # Add to inventory (route to parent if loose commodity child variant)
        from inventory.services import get_product_weight_ratio
        ratio, parent = get_product_weight_ratio(item.product)
        target_product = parent if parent else item.product
        qty_to_restore = (Decimal('1.000') * ratio).quantize(Decimal('0.001'))

        inv = _get_or_create_bin_inventory(target_product, task.store, bin_obj)
        inv.on_hand += qty_to_restore
        inv.save()

        StockMovement.objects.create(
            inventory=inv,
            movement_type='INBOUND',
            quantity=qty_to_restore,
            reference_id=f'RTO_{task.id}_{task.order.order_id}_BIN_{bin_obj.barcode}',
            performed_by=request.user
        )

        # Query fresh from DB rather than reading get_queryset()'s stale prefetch cache
        all_completed = not ReturnTaskItem.objects.filter(
            task=task,
            quantity_returned__lt=F('quantity_to_return'),
        ).exists()

        if all_completed:
            task.status = 'COMPLETED'
            task.completed_at = timezone.now()
            task.save()
            return Response({'success': True, 'message': 'Item putaway successful. Task is now complete!', 'task_completed': True})

        if task.status == 'PENDING':
            task.status = 'IN_PROGRESS'
            task.save()

        refreshed_task = ReturnTask.objects.select_related('order', 'store').prefetch_related('items__product').get(pk=task.pk)
        return Response({
            'success': True,
            'message': 'Item putaway successful.',
            'task_completed': False,
            'task': ReturnTaskSerializer(refreshed_task, context={'request': request}).data,
        })

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def force_complete(self, request, pk=None):
        """Admin fallback to forcefully complete a return task if STORE is unavailable."""
        if not request.user.role in ['ADMIN', 'MANAGER', 'CEO'] and not request.user.is_superuser:
            return Response({'error': 'Unauthorized'}, status=status.HTTP_403_FORBIDDEN)
            
        task_obj = self.get_object()
        task = ReturnTask.objects.select_for_update().get(pk=task_obj.pk)
        if task.status == 'COMPLETED':
            return Response({'error': 'Task already completed'}, status=status.HTTP_400_BAD_REQUEST)
            
        # We find the first sellable bin in the store to dump the items into (never DMG zone).
        default_bin = (
            Bin.objects.filter(shelf__rack__zone__store=task.store)
            .exclude(shelf__rack__zone__code__iexact='DMG')
            .first()
        )
        if not default_bin:
            return Response({'error': 'No bins available in this store to dump returns.'}, status=status.HTTP_400_BAD_REQUEST)
            
        for item in task.items.select_for_update().all():
            if item.quantity_returned < item.quantity_to_return:
                diff = item.quantity_to_return - item.quantity_returned
                item.quantity_returned = item.quantity_to_return
                item.save()
                
                from inventory.services import get_product_weight_ratio
                ratio, parent = get_product_weight_ratio(item.product)
                target_product = parent if parent else item.product
                qty_to_restore = (Decimal(str(diff)) * ratio).quantize(Decimal('0.001'))

                inv = _get_or_create_bin_inventory(target_product, task.store, default_bin)
                inv.on_hand += qty_to_restore
                inv.save()
                
                StockMovement.objects.create(
                    inventory=inv,
                    movement_type='INBOUND',
                    quantity=qty_to_restore,
                    reference_id=f'RTO_FORCE_{task.id}_BIN_{default_bin.barcode}',
                    performed_by=request.user
                )
                
        task.status = 'COMPLETED'
        task.completed_at = timezone.now()
        task.save()
        return Response({'success': True, 'message': 'Task force-completed and items added to default bin.'})
