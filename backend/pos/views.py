from datetime import date, timedelta
from decimal import Decimal
import math
from django.db.models import Q
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions import (
    IsCashierOrAbove,
    IsPosCatalogAccess,
    IsSupervisorOrManagerOrAdmin,
    IsCentralCatalogWriteOrReadOnly,
)
from core.utils.stores import resolve_authorized_store_id
from exidash_backend.pagination import AdminPagination
from warehouse.models import Store
from .models import PosItem
from .serializers import PosItemSerializer
from .services import (
    create_or_update_pos_item,
    find_pos_item_by_barcode,
    inbound_pos_item,
    promote_pos_item_to_online,
    serialize_pos_item_for_billing,
    serialize_pos_items_bulk,
)


def _validate_pos_store(store):
    if not store:
        return Response({'error': 'No active store found.'}, status=status.HTTP_400_BAD_REQUEST)
    if store.store_type == 'MEGA_STORE':
        return Response({'error': 'POS operations are disabled on Mega Store Hubs.'}, status=status.HTTP_403_FORBIDDEN)
    if store.store_type == 'DARK_STORE' and Store.objects.filter(is_active=True, store_type__in=['SUPER_STORE', 'RETAIL_STORE']).exists():
        return Response(
            {'error': 'Walk-in POS items are managed on Super Stores only; Dark Stores are Online-only.'},
            status=status.HTTP_403_FORBIDDEN,
        )
    return None


class PosItemViewSet(viewsets.ModelViewSet):
    """
    Lean POS-Only Catalog CRUD & Quick Onboarding.
    Completely isolated from Online Catalog (catalog.Product).
    """
    permission_classes = [IsPosCatalogAccess]
    serializer_class = PosItemSerializer
    pagination_class = AdminPagination

    def get_permissions(self):
        if self.action == 'destroy':
            return [IsSupervisorOrManagerOrAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        sid, err = resolve_authorized_store_id(self.request, allow_global_for_admin=True)
        if err:
            return PosItem.objects.none()
        from django.db.models import Prefetch
        from .models import PosItemBatch
        qs = PosItem.objects.select_related('category', 'brand', 'vendor', 'linked_online_product').prefetch_related(
            Prefetch('batches', queryset=PosItemBatch.objects.filter(quantity__gt=0).select_related('vendor'))
        )
        if sid:
            qs = qs.filter(store_id=sid)
        q = (self.request.query_params.get('q') or self.request.query_params.get('search') or '').strip()
        if q:
            extra_ids = []
            try:
                from accounting.models import ProductBarcode
                extra_ids = list(
                    ProductBarcode.objects.filter(barcode__icontains=q, is_active=True, pos_item__isnull=False)
                    .values_list('pos_item_id', flat=True)
                )
            except Exception:
                extra_ids = []
            qs = qs.filter(
                Q(name__icontains=q) |
                Q(barcode__icontains=q) |
                Q(sku__icontains=q) |
                Q(id__in=extra_ids) |
                Q(search_keywords__icontains=q)
            )
        include_inactive = str(self.request.query_params.get('include_inactive') or '').lower() in ('true', '1')
        active_only = str(self.request.query_params.get('active_only') or '').lower()
        if not include_inactive and active_only not in ('false', '0'):
            qs = qs.filter(is_active=True)
        is_loose = self.request.query_params.get('is_loose_item')
        if is_loose in ('true', '1'):
            qs = qs.filter(is_loose_item=True)
        elif is_loose in ('false', '0'):
            qs = qs.filter(is_loose_item=False)
        return qs.order_by('name', 'id')

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        items = list(page) if page is not None else list(queryset)
        extra_gtins_map = {}
        if items:
            try:
                from accounting.models import ProductBarcode
                item_ids = [it.id for it in items]
                for pid, code in (
                    ProductBarcode.objects.filter(pos_item_id__in=item_ids, is_active=True)
                    .order_by('-is_primary', 'id')
                    .values_list('pos_item_id', 'barcode')
                ):
                    extra_gtins_map.setdefault(pid, []).append(code)
            except Exception:
                pass
        ctx = self.get_serializer_context()
        ctx['extra_gtins_map'] = extra_gtins_map
        serializer = self.get_serializer(items, many=True, context=ctx)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def perform_create(self, serializer):
        sid, err = resolve_authorized_store_id(self.request)
        if err:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied(detail=err.data.get('error', 'Unauthorized store.'))
        store = Store.objects.filter(id=sid).first()
        store_err = _validate_pos_store(store)
        if store_err:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied(detail=store_err.data.get('error', 'POS disabled on this store type.'))
        serializer.save(
            store=store,
            created_by=self.request.user if getattr(self.request.user, 'is_authenticated', False) else None,
        )

    def perform_update(self, serializer):
        from rest_framework.exceptions import PermissionDenied
        from core.permissions import can_user_edit_selling_price
        instance = serializer.instance
        if not can_user_edit_selling_price(self.request.user, store=instance.store):
            if 'selling_price' in self.request.data:
                try:
                    req_sp = Decimal(str(self.request.data.get('selling_price'))).quantize(Decimal('0.01'))
                except Exception:
                    req_sp = instance.selling_price
                if req_sp != instance.selling_price:
                    raise PermissionDenied(detail='Only Admin, CEO, or Store Manager can change selling price.')
        serializer.save()

    @action(detail=False, methods=['post'], url_path='quick_create')
    def quick_create(self, request):
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid, is_active=True).first()
        store_err = _validate_pos_store(store)
        if store_err:
            return store_err
        try:
            item, created = create_or_update_pos_item(store, request.user, request.data)
        except ValueError as exc:
            msg = str(exc)
            code = status.HTTP_409_CONFLICT if 'already exists' in msg else status.HTTP_400_BAD_REQUEST
            return Response({'error': msg}, status=code)
        except Exception as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        payload = serialize_pos_item_for_billing(item)
        action_msg = (
            f"{'Added' if created else 'Updated'} POS item: {item.name} (Stock {float(item.stock_quantity):g})"
        )
        return Response(
            {
                'message': action_msg,
                'created': created,
                'barcode': item.barcode,
                'pos_item': PosItemSerializer(item).data,
                'product': payload,
                'search_keywords': item.search_keywords or '',
                'sku_status': 'POS_ONLY',
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(detail=False, methods=['get'], url_path='by_barcode')
    def by_barcode(self, request):
        barcode = (request.query_params.get('barcode') or '').strip()
        if not barcode:
            return Response({'error': 'Barcode is required.'}, status=status.HTTP_400_BAD_REQUEST)
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        item = find_pos_item_by_barcode(store, barcode)
        if not item:
            return Response({'error': f'POS item "{barcode}" not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_pos_item_for_billing(item))

    @action(detail=True, methods=['post'], url_path='promote_to_online', permission_classes=[IsCentralCatalogWriteOrReadOnly])
    def promote_to_online(self, request, pk=None):
        item = self.get_object()
        cat = None
        cat_id = request.data.get('category_id')
        if cat_id and str(cat_id).isdigit():
            from catalog.models import Category
            cat = Category.objects.filter(id=int(cat_id)).first()
        try:
            product, created = promote_pos_item_to_online(item, request.user, category=cat)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'success': True,
            'created_online_sku': created,
            'product_id': product.id,
            'sku_status': product.sku_status,
            'message': f'"{item.name}" linked to Online SKU #{product.id} ({product.sku_status}).',
        })

    @action(detail=True, methods=['post'], url_path='inbound', permission_classes=[IsPosCatalogAccess])
    def inbound(self, request, pk=None):
        item = self.get_object()
        store_err = _validate_pos_store(item.store)
        if store_err:
            return store_err
        try:
            updated, sound_qty, damaged_qty, batch_no = inbound_pos_item(item, request.user, request.data)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'success': True,
            'message': f'POS counter stock updated (+{float(sound_qty):g} {updated.unit}, damaged: {float(damaged_qty):g}).',
            'sound_quantity': float(sound_qty),
            'damaged_quantity': float(damaged_qty),
            'batch_number': batch_no,
            'pos_item': PosItemSerializer(updated).data,
            'product': serialize_pos_item_for_billing(updated),
        })

    @action(detail=False, methods=['get'], url_path='check_barcode')
    def check_barcode(self, request):
        """Scan GTIN/SKU for FIFO batch list & cycle count audit on lean PosItem."""
        barcode = (request.query_params.get('barcode') or request.query_params.get('sku') or '').strip()
        if not barcode:
            return Response({'error': 'Barcode or SKU is required.'}, status=status.HTTP_400_BAD_REQUEST)
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        item = find_pos_item_by_barcode(store, barcode)
        if not item:
            return Response({'error': f'POS item "{barcode}" not found.', 'found': False}, status=status.HTTP_404_NOT_FOUND)
        from django.db.models import F
        batches_qs = item.batches.select_related('vendor').order_by(
            F('expiry_date').asc(nulls_last=True), 'created_at', 'id'
        )
        batches_list = [
            {
                'id': b.id,
                'batch_id': b.id,
                'batch_number': b.batch_number,
                'mrp': str(b.mrp or item.mrp or item.selling_price),
                'purchase_price': str(b.purchase_cost or '0.00'),
                'selling_price': str(b.selling_price) if b.selling_price else str(item.selling_price),
                'expiry_date': str(b.expiry_date) if b.expiry_date else None,
                'stock': float(b.quantity),
                'vendor_name': b.vendor.name if b.vendor_id and b.vendor else '',
                'cost_pending': bool(b.cost_pending),
            }
            for b in batches_qs
            if b.quantity > 0
        ]
        return Response({
            'found': True,
            'is_pos_item': True,
            'id': item.id,
            'pos_item_id': item.id,
            'on_hand': float(item.stock_quantity),
            'available': float(item.stock_quantity),
            'reserved': 0,
            'quarantined': 0,
            'stock_unit': item.unit or 'pcs',
            'bin_barcode': 'STORE-STOCK',
            'bins': [],
            'batches': batches_list,
            'product': {
                'id': item.id,
                'name': item.name,
                'sku': item.sku or item.barcode,
                'barcode': item.barcode,
                'mrp': str(item.mrp or item.selling_price),
                'selling_price': str(item.selling_price),
                'purchase_cost': str(item.purchase_cost or '0.00'),
                'unit': item.unit or 'pcs',
                'is_loose_item': bool(item.is_loose_item),
                'expiry_date': str(item.expiry_date) if item.expiry_date else None,
            },
        })

    @action(detail=True, methods=['post'], url_path='cycle_count', permission_classes=[IsPosCatalogAccess])
    def cycle_count(self, request, pk=None):
        """Physical Cycle Count / Damage write-off + optional FIFO batch expiry update for PosItem."""
        from django.db import transaction
        from django.db.models import F, Sum
        from core.utils.dates import parse_indian_date
        import uuid as _uuid

        action_type = str(request.data.get('action') or 'CYCLE_COUNT_EXACT').upper()
        try:
            qty = Decimal(str(request.data.get('quantity', 0))).quantize(Decimal('0.001'))
        except Exception:
            return Response({'error': 'Invalid quantity.'}, status=status.HTTP_400_BAD_REQUEST)
        if qty < Decimal('0.000'):
            return Response({'error': 'Quantity cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)

        batch_id = request.data.get('batch_id')
        raw_expiry = request.data.get('expiry_date')
        expiry_provided = 'expiry_date' in request.data
        parsed_expiry = None
        if expiry_provided and raw_expiry not in (None, ''):
            parsed_expiry = parse_indian_date(str(raw_expiry).strip())
            if not parsed_expiry:
                return Response({'error': 'Invalid expiry date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            item = PosItem.objects.select_for_update().get(pk=self.get_object().pk)
            store_err = _validate_pos_store(item.store)
            if store_err:
                return store_err

            if batch_id and str(batch_id).isdigit():
                batch = item.batches.select_for_update().filter(id=int(batch_id)).first()
                if not batch:
                    return Response({'error': 'Batch not found.'}, status=status.HTTP_404_NOT_FOUND)
                if action_type == 'DAMAGE':
                    if qty > batch.quantity:
                        return Response({'error': f'Cannot mark more than {batch.quantity} damaged.'}, status=status.HTTP_400_BAD_REQUEST)
                    batch.quantity = (batch.quantity - qty).quantize(Decimal('0.001'))
                else:
                    batch.quantity = qty
                if expiry_provided:
                    batch.expiry_date = parsed_expiry
                batch.save()
                # Recompute total stock from all positive batches
                total_batch_stock = item.batches.aggregate(s=Sum('quantity'))['s'] or Decimal('0.000')
                item.stock_quantity = max(Decimal('0.000'), total_batch_stock)
            else:
                if action_type == 'DAMAGE':
                    if qty > item.stock_quantity:
                        return Response({'error': f'Cannot mark more than {item.stock_quantity} damaged.'}, status=status.HTTP_400_BAD_REQUEST)
                    new_total = (item.stock_quantity - qty).quantize(Decimal('0.001'))
                else:
                    new_total = qty
                delta = new_total - item.stock_quantity
                # Adjust batches FIFO when reducing, or add opening/adjustment batch when increasing
                if delta < Decimal('0.000'):
                    rem = -delta
                    for b in item.batches.select_for_update().filter(quantity__gt=0).order_by(
                        F('expiry_date').asc(nulls_last=True), 'created_at', 'id'
                    ):
                        if rem <= Decimal('0.000'):
                            break
                        take = min(b.quantity, rem)
                        b.quantity -= take
                        b.save(update_fields=['quantity'])
                        rem -= take
                elif delta > Decimal('0.000'):
                    item.batches.create(
                        batch_number=f"CNT-{timezone.now().strftime('%Y%m%d')}-{_uuid.uuid4().hex[:4].upper()}",
                        purchase_cost=item.purchase_cost or Decimal('0.00'),
                        mrp=item.mrp or item.selling_price,
                        expiry_date=parsed_expiry if expiry_provided else item.expiry_date,
                        quantity=delta,
                    )
                item.stock_quantity = new_total
                if expiry_provided:
                    item.expiry_date = parsed_expiry

            # Sync item.expiry_date to earliest remaining FIFO batch expiry
            earliest = (
                item.batches.filter(quantity__gt=0, expiry_date__isnull=False)
                .order_by('expiry_date', 'created_at')
                .values_list('expiry_date', flat=True)
                .first()
            )
            if earliest is not None:
                item.expiry_date = earliest
            elif not expiry_provided and item.stock_quantity <= Decimal('0.000'):
                item.expiry_date = None
            item.save()

        return Response({
            'success': True,
            'message': f'Updated {item.name} stock to {float(item.stock_quantity):g} {item.unit}.',
            'on_hand': float(item.stock_quantity),
            'expiry_date': str(item.expiry_date) if item.expiry_date else None,
            'pos_item': PosItemSerializer(item).data,
        })

    @action(detail=True, methods=['patch'], url_path='update_batch', permission_classes=[IsPosCatalogAccess])
    def update_batch(self, request, pk=None):
        """Directly update a PosItemBatch expiry_date, mrp, purchase_cost, or quantity (FIFO sync)."""
        from django.db import transaction
        from django.db.models import Sum
        from core.utils.dates import parse_indian_date

        batch_id = request.data.get('batch_id')
        if not batch_id or not str(batch_id).isdigit():
            return Response({'error': 'Valid batch_id is required.'}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            item = PosItem.objects.select_for_update().get(pk=self.get_object().pk)
            batch = item.batches.select_for_update().filter(id=int(batch_id)).first()
            if not batch:
                return Response({'error': 'Batch not found.'}, status=status.HTTP_404_NOT_FOUND)
            if 'expiry_date' in request.data:
                raw_exp = str(request.data.get('expiry_date') or '').strip()
                if raw_exp:
                    parsed = parse_indian_date(raw_exp)
                    if not parsed:
                        return Response({'error': 'Invalid expiry date format. Use YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)
                    batch.expiry_date = parsed
                else:
                    batch.expiry_date = None
            if 'quantity' in request.data and request.data.get('quantity') not in (None, ''):
                q = Decimal(str(request.data.get('quantity'))).quantize(Decimal('0.001'))
                if q < 0:
                    return Response({'error': 'Quantity cannot be negative.'}, status=status.HTTP_400_BAD_REQUEST)
                batch.quantity = q
            if 'mrp' in request.data and request.data.get('mrp') not in (None, ''):
                batch.mrp = Decimal(str(request.data.get('mrp'))).quantize(Decimal('0.01'))
            if 'purchase_cost' in request.data and request.data.get('purchase_cost') not in (None, ''):
                batch.purchase_cost = Decimal(str(request.data.get('purchase_cost'))).quantize(Decimal('0.01'))
            batch.save()

            item.stock_quantity = max(Decimal('0.000'), item.batches.aggregate(s=Sum('quantity'))['s'] or Decimal('0.000'))
            earliest = (
                item.batches.filter(quantity__gt=0, expiry_date__isnull=False)
                .order_by('expiry_date', 'created_at')
                .values_list('expiry_date', flat=True)
                .first()
            )
            if earliest is not None:
                item.expiry_date = earliest
            item.save()

        return Response({
            'success': True,
            'message': f'Batch {batch.batch_number} updated.',
            'on_hand': float(item.stock_quantity),
            'expiry_date': str(item.expiry_date) if item.expiry_date else None,
        })


class PosUnifiedCatalogView(APIView):
    """
    Unified POS Catalog Sync endpoint combining:
    1. Lean POS-only counter items (`pos.PosItem`)
    2. Store-active Online Catalog SKUs (`catalog.Product`)
    """
    permission_classes = [IsCashierOrAbove]

    def get(self, request):
        sid, err = resolve_authorized_store_id(request)
        if err:
            return err
        store = Store.objects.filter(id=sid).first()
        store_err = _validate_pos_store(store)
        if store_err:
            return store_err

        # 1. Lean POS Items (O(1) bulk queries)
        pos_items_qs = PosItem.objects.filter(
            store=store, is_active=True, linked_online_product__isnull=True
        ).select_related('category', 'brand', 'vendor')
        pos_items_data = serialize_pos_items_bulk(pos_items_qs)

        # 2. Online Catalog SKUs active in this store (reuse existing PosCatalogMixin logic)
        from catalog.models import StoreProduct
        from catalog.pricing_services import calculate_child_store_price
        from inventory.services import get_pos_cost_map

        qs_list = list(
            StoreProduct.objects.filter(store=store, is_active=True)
            .select_related('product', 'product__category', 'product__brand')
            .prefetch_related('product__variants')
        )
        all_prods = []
        selling_prices_map = {}
        active_variants_by_prod = {}
        for sp in qs_list:
            prod = sp.product
            if prod.sku_status in ('LIVE', 'VERIFIED', 'POS_ONLY') and prod.is_active:
                all_prods.append(prod)
                base_p = float(sp.price or prod.mrp or 0.0)
                selling_prices_map[prod.id] = base_p
                active_vars = [v for v in prod.variants.all() if v.is_active]
                active_variants_by_prod[prod.id] = active_vars
                for v in active_vars:
                    all_prods.append(v)
                    v_sp_price = float(calculate_child_store_price(sp.price, v, prod) or v.mrp or 0.0) if sp.price else float(v.mrp or 0.0)
                    selling_prices_map[v.id] = v_sp_price

        cost_map, batches_map = get_pos_cost_map(all_prods, selling_prices_map, store=store, return_batches=True)

        online_products_data = []
        for sp in qs_list:
            prod = sp.product
            if prod.sku_status not in ('LIVE', 'VERIFIED', 'POS_ONLY') or not prod.is_active:
                continue
            variants_data = []
            for v in active_variants_by_prod.get(prod.id, []):
                v_price = selling_prices_map.get(v.id, float(v.mrp or 0.0))
                variants_data.append({
                    'id': v.id,
                    'product_id': v.id,
                    'item_source': 'ONLINE_SKU',
                    'name': v.name,
                    'sku': v.sku or v.barcode,
                    'barcode': v.barcode,
                    'price': v_price,
                    'mrp': float(v.mrp or prod.mrp or sp.price or 0.0),
                    'cost_price': cost_map.get(v.id, round(v_price * 0.85, 2)),
                    'cost_batches': batches_map.get(v.id, []),
                    'weight': str(v.weight or ''),
                    'unit': v.unit or 'pcs',
                    'hsn_code': v.hsn_code or prod.hsn_code or '',
                    'gst_rate': float(v.gst_rate if v.gst_rate is not None else (prod.gst_rate or 0.0)),
                })

            prod_price = float(sp.price or prod.mrp or 0.0)
            online_products_data.append({
                'id': prod.id,
                'product_id': prod.id,
                'item_source': 'ONLINE_SKU',
                'is_pos_item': False,
                'name': prod.name,
                'barcode': prod.barcode,
                'sku': prod.sku or prod.barcode,
                'price': prod_price,
                'mrp': float(prod.mrp or sp.price or 0.0),
                'cost_price': cost_map.get(prod.id, round(prod_price * 0.85, 2)),
                'cost_batches': batches_map.get(prod.id, []),
                'unit': prod.unit or 'pcs',
                'is_veg': prod.is_veg,
                'hsn_code': prod.hsn_code or '',
                'gst_rate': float(prod.gst_rate or 0.0),
                'category_name': prod.category.name if prod.category else '',
                'search_keywords': prod.search_keywords or '',
                'sku_status': prod.sku_status,
                'has_variants': len(variants_data) > 0,
                'variants': variants_data,
            })

        combined = pos_items_data + online_products_data
        return Response({
            'success': True,
            'store_id': store.id,
            'pos_items_count': len(pos_items_data),
            'online_skus_count': len(online_products_data),
            'count': len(combined),
            'timestamp': timezone.now().isoformat(),
            'products': combined,
        })


class PosCatalogOverviewView(APIView):
    """
    Industry-standard unified POS Product Catalog API for Admin Web.
    Combines lean `pos.PosItem` counter entries and store-active `catalog.StoreProduct`
    items with accurate stock units, KPI summary counts, expiry/margin/stock-health
    filters, facet dropdowns, sorting, role-based cost redaction, and strict pagination.
    """
    permission_classes = [IsPosCatalogAccess]

    @staticmethod
    def _can_view_cost(user):
        if not user or not getattr(user, 'is_authenticated', False):
            return False
        if getattr(user, 'is_superuser', False):
            return True
        return str(getattr(user, 'role', '') or '').upper() in ('ADMIN', 'CEO', 'ACCOUNTANT')

    @staticmethod
    def _compute_expiry_info(expiry_str, today, soon_cutoff):
        if not expiry_str:
            return 'NONE', None
        try:
            exp_date = date.fromisoformat(str(expiry_str)[:10])
        except Exception:
            return 'NONE', None
        days_left = (exp_date - today).days
        if exp_date < today:
            return 'EXPIRED', days_left
        if exp_date <= soon_cutoff:
            return 'EXPIRING_SOON', days_left
        return 'OK', days_left

    @staticmethod
    def _compute_stock_status(qty, stock_unit, item_type):
        q = float(qty or 0)
        if q <= 0:
            return 'OUT_OF_STOCK'
        # Loose bulk measured in kg/L has a lower numeric threshold than discrete pcs/packs
        if item_type == 'LOOSE_BULK' and str(stock_unit).lower() in ('kg', 'l'):
            return 'LOW_STOCK' if q < 2 else 'IN_STOCK'
        if item_type == 'LOOSE_BULK' and str(stock_unit).lower() in ('g', 'ml'):
            return 'LOW_STOCK' if q < 500 else 'IN_STOCK'
        return 'LOW_STOCK' if q < 10 else 'IN_STOCK'

    @staticmethod
    def _resolve_store_product_unit(prod):
        if prod.parent_product_id:
            return 'packs'
        if prod.is_loose_item:
            return prod.unit or 'kg'
        if (prod.unit or '').lower() == 'pack':
            return 'pack'
        return 'pcs'

    def get(self, request):
        sid, err = resolve_authorized_store_id(request, allow_global_for_admin=True)
        if err:
            return err
        store = Store.objects.filter(id=sid).first() if sid else None
        if not store:
            return Response({
                'summary': {
                    'total': 0, 'packaged_count': 0, 'loose_count': 0, 'packs_count': 0,
                    'pos_items_count': 0, 'in_stock': 0, 'low_stock': 0, 'out_of_stock': 0,
                    'expiring_soon': 0, 'expired': 0, 'below_cost': 0, 'missing_cost': 0,
                    'can_view_cost': False, 'inventory_cost_value': None,
                },
                'facets': {'categories': [], 'brands': [], 'vendors': []},
                'results': [], 'count': 0, 'page': 1, 'page_size': 25, 'total_pages': 1,
            })

        can_view_cost = self._can_view_cost(request.user)
        today = timezone.now().date()
        soon_cutoff = today + timedelta(days=30)

        from catalog.models import StoreProduct
        from core.utils.inventory_preloader import build_preloaded_inventory_map

        # 1. Fetch lean PosItem entries for this store
        pos_qs = (
            PosItem.objects.filter(store=store)
            .select_related('category', 'brand', 'vendor', 'linked_online_product')
            .prefetch_related('batches', 'batches__vendor')
        )
        pos_serialized = {it.id: PosItemSerializer(it).data for it in pos_qs}

        rows = []
        categories_map = {}
        brands_map = {}
        vendors_map = {}

        def _track_facet(target_map, obj_id, obj_name):
            if obj_id and obj_name:
                target_map[str(obj_id)] = obj_name

        for it in pos_qs:
            item_type = 'LOOSE_BULK' if it.is_loose_item else 'PACKAGED'
            qty = float(it.stock_quantity or 0)
            selling = round(float(it.selling_price or 0), 2)
            mrp = round(float(it.mrp or selling or 0), 2)
            cost = round(float(it.purchase_cost or 0), 2)
            discount_pct = round(((mrp - selling) / mrp) * 100, 1) if mrp > selling and mrp > 0 else 0.0
            exp_str = str(it.expiry_date) if it.expiry_date else None
            exp_status, days_left = self._compute_expiry_info(exp_str, today, soon_cutoff)
            stock_status = self._compute_stock_status(qty, it.unit or 'pcs', item_type)
            margin_amt = round(selling - cost, 2) if cost > 0 else None
            margin_pct = round(((selling - cost) / selling) * 100, 1) if cost > 0 and selling > 0 else None
            below_cost = bool(cost > 0 and selling < cost)
            missing_cost = bool(cost <= 0)

            _track_facet(categories_map, it.category_id, it.category.name if it.category else '')
            _track_facet(brands_map, it.brand_id, it.brand.name if it.brand else '')
            if it.vendor_id and it.vendor:
                _track_facet(vendors_map, it.vendor_id, it.vendor.name)

            rows.append({
                'id': f'pos_{it.id}',
                'source': 'POS_ITEM',
                'pos_item_id': it.id,
                'store_product_id': None,
                'product_id': it.linked_online_product_id,
                'name': it.name,
                'barcode': it.barcode or '',
                'sku': it.barcode or '',
                'brand_id': it.brand_id,
                'brand_name': it.brand.name if it.brand else '',
                'category_id': it.category_id,
                'category_name': it.category.name if it.category else '',
                'vendor_id': it.vendor_id,
                'vendor_name': it.vendor.name if it.vendor else '',
                'vendor_type': it.vendor.vendor_type if it.vendor else '',
                'item_type': item_type,
                'is_loose_item': bool(it.is_loose_item),
                'is_variant_pack': False,
                'stock_quantity': round(qty, 3),
                'stock_unit': it.unit or 'pcs',
                'net_weight_label': '',
                'selling_price': selling,
                'mrp': mrp,
                'discount_pct': discount_pct,
                'purchase_cost': cost if can_view_cost else None,
                'margin_amount': margin_amt if can_view_cost else None,
                'margin_pct': margin_pct if can_view_cost else None,
                'below_cost': below_cost if can_view_cost else False,
                'missing_cost': missing_cost if can_view_cost else False,
                'expiry_date': exp_str,
                'expiry_status': exp_status,
                'days_to_expiry': days_left,
                'stock_status': stock_status,
                'gst_rate': float(it.gst_rate or 0),
                'hsn_code': it.hsn_code or '',
                'is_active': bool(it.is_active),
                'linked_online_product': it.linked_online_product_id,
                'search_keywords': it.search_keywords or '',
                'image_url': None,
                '_cost_val': (qty * cost) if (can_view_cost and qty > 0 and cost > 0) else 0.0,
                '_search': f"{it.name} {it.barcode} {it.search_keywords or ''} {it.brand.name if it.brand else ''} {it.category.name if it.category else ''} {it.vendor.name if it.vendor else ''}".lower(),
                'raw_pos_item': pos_serialized[it.id],
            })

        # 2. Fetch existing StoreProduct items for this store (O(1) preloader — 2 SQL queries total)
        sp_list = list(
            StoreProduct.objects.filter(store=store)
            .select_related('product', 'product__category', 'product__brand', 'product__parent_product')
            .order_by('product__name', 'id')
        )
        preloaded = build_preloaded_inventory_map(sp_list, store)

        for sp in sp_list:
            prod = sp.product
            if not prod:
                continue
            p_data = preloaded.get(sp.id, {})
            is_variant = bool(prod.parent_product_id)
            if is_variant:
                item_type = 'PACK_VARIANT'
            elif prod.is_loose_item:
                item_type = 'LOOSE_BULK'
            else:
                item_type = 'PACKAGED'

            stock_unit = self._resolve_store_product_unit(prod)
            qty = float(p_data.get('available', 0) or 0)
            selling = round(float(sp.price if sp.price is not None else (prod.mrp or 0)), 2)
            mrp = round(float(prod.mrp or selling or 0), 2)
            cost = round(float(p_data.get('cost_price', 0) or 0), 2)
            discount_pct = round(((mrp - selling) / mrp) * 100, 1) if mrp > selling and mrp > 0 else 0.0
            exp_str = p_data.get('expiry_date')
            exp_status, days_left = self._compute_expiry_info(exp_str, today, soon_cutoff)
            stock_status = self._compute_stock_status(qty, stock_unit, item_type)
            margin_amt = round(selling - cost, 2) if cost > 0 else None
            margin_pct = round(((selling - cost) / selling) * 100, 1) if cost > 0 and selling > 0 else None
            below_cost = bool(cost > 0 and selling < cost)
            missing_cost = bool(cost <= 0)

            vendor_id = p_data.get('vendor_id')
            vendor_name = p_data.get('vendor_name') or ''
            if vendor_name == 'Store Owned (Self)':
                vendor_name = ''

            net_weight_label = ''
            if not is_variant and not prod.is_loose_item and prod.weight:
                u = prod.unit or ''
                w = str(prod.weight).strip()
                net_weight_label = w if any(ch.isalpha() for ch in w) else (f'{w} {u}'.strip() if w not in ('', '0', '0.0', '0.00') else '')

            img_url = None
            img_field = getattr(prod, 'effective_image', None) or prod.image_primary
            if img_field:
                try:
                    img_url = request.build_absolute_uri(img_field.url)
                except Exception:
                    img_url = None

            _track_facet(categories_map, prod.category_id, prod.category.name if prod.category else '')
            _track_facet(brands_map, prod.brand_id, prod.brand.name if prod.brand else '')
            if vendor_id and vendor_name:
                _track_facet(vendors_map, vendor_id, vendor_name)

            rows.append({
                'id': f'sp_{sp.id}',
                'source': 'STORE_SKU',
                'pos_item_id': None,
                'store_product_id': sp.id,
                'product_id': prod.id,
                'name': prod.name,
                'barcode': prod.barcode or prod.sku or '',
                'sku': prod.sku or prod.barcode or '',
                'brand_id': prod.brand_id,
                'brand_name': prod.brand.name if prod.brand else '',
                'category_id': prod.category_id,
                'category_name': prod.category.name if prod.category else '',
                'vendor_id': vendor_id,
                'vendor_name': vendor_name,
                'vendor_type': '',
                'item_type': item_type,
                'is_loose_item': bool(prod.is_loose_item),
                'is_variant_pack': is_variant,
                'stock_quantity': round(qty, 3),
                'stock_unit': stock_unit,
                'net_weight_label': net_weight_label,
                'selling_price': selling,
                'mrp': mrp,
                'discount_pct': discount_pct,
                'purchase_cost': cost if can_view_cost else None,
                'margin_amount': margin_amt if can_view_cost else None,
                'margin_pct': margin_pct if can_view_cost else None,
                'below_cost': below_cost if can_view_cost else False,
                'missing_cost': missing_cost if can_view_cost else False,
                'expiry_date': exp_str,
                'expiry_status': exp_status,
                'days_to_expiry': days_left,
                'stock_status': stock_status,
                'gst_rate': float(prod.gst_rate or 0),
                'hsn_code': prod.hsn_code or '',
                'is_active': bool(sp.is_active and prod.is_active),
                'linked_online_product': prod.id if prod.sku_status == 'LIVE' else None,
                'search_keywords': prod.search_keywords or '',
                'image_url': img_url,
                # Only count discrete parent/packaged/pos items toward stock valuation to avoid double-counting child pack variants
                '_cost_val': (qty * cost) if (can_view_cost and not is_variant and qty > 0 and cost > 0) else 0.0,
                '_search': f"{prod.name} {prod.barcode or ''} {prod.sku or ''} {prod.search_keywords or ''} {prod.brand.name if prod.brand else ''} {prod.category.name if prod.category else ''} {vendor_name}".lower(),
                'raw_pos_item': None,
            })

        # 3. Compute accurate KPI summary across ALL store items (before tab/search filter)
        summary = {
            'total': len(rows),
            'packaged_count': sum(1 for r in rows if r['item_type'] == 'PACKAGED'),
            'loose_count': sum(1 for r in rows if r['item_type'] == 'LOOSE_BULK'),
            'packs_count': sum(1 for r in rows if r['item_type'] == 'PACK_VARIANT'),
            'pos_items_count': sum(1 for r in rows if r['source'] == 'POS_ITEM'),
            'in_stock': sum(1 for r in rows if r['stock_status'] == 'IN_STOCK'),
            'low_stock': sum(1 for r in rows if r['stock_status'] == 'LOW_STOCK'),
            'out_of_stock': sum(1 for r in rows if r['stock_status'] == 'OUT_OF_STOCK'),
            'expiring_soon': sum(1 for r in rows if r['expiry_status'] == 'EXPIRING_SOON'),
            'expired': sum(1 for r in rows if r['expiry_status'] == 'EXPIRED'),
            'below_cost': sum(1 for r in rows if r['below_cost']) if can_view_cost else 0,
            'missing_cost': sum(1 for r in rows if r['missing_cost']) if can_view_cost else 0,
            'can_view_cost': can_view_cost,
            'inventory_cost_value': round(sum(r['_cost_val'] for r in rows), 2) if can_view_cost else None,
        }

        # 4. Apply filters
        tab = str(request.query_params.get('tab') or 'all').strip().lower()
        status_filter = str(request.query_params.get('status') or 'all').strip().lower()
        q = str(request.query_params.get('q') or request.query_params.get('search') or '').strip().lower()
        cat_id = str(request.query_params.get('category_id') or '').strip()
        brand_id = str(request.query_params.get('brand_id') or '').strip()
        vendor_id = str(request.query_params.get('vendor_id') or '').strip()
        sort_by = str(request.query_params.get('sort') or 'name_asc').strip().lower()

        filtered = rows
        if tab == 'packaged':
            filtered = [r for r in filtered if r['item_type'] == 'PACKAGED']
        elif tab == 'loose':
            filtered = [r for r in filtered if r['item_type'] == 'LOOSE_BULK']
        elif tab == 'packs':
            filtered = [r for r in filtered if r['item_type'] == 'PACK_VARIANT']
        elif tab == 'pos_items':
            filtered = [r for r in filtered if r['source'] == 'POS_ITEM']

        if status_filter == 'in_stock':
            filtered = [r for r in filtered if r['stock_status'] == 'IN_STOCK']
        elif status_filter == 'low_stock':
            filtered = [r for r in filtered if r['stock_status'] == 'LOW_STOCK']
        elif status_filter == 'out_of_stock':
            filtered = [r for r in filtered if r['stock_status'] == 'OUT_OF_STOCK']
        elif status_filter == 'expiring_soon':
            filtered = [r for r in filtered if r['expiry_status'] == 'EXPIRING_SOON']
        elif status_filter == 'expired':
            filtered = [r for r in filtered if r['expiry_status'] == 'EXPIRED']
        elif status_filter == 'below_cost' and can_view_cost:
            filtered = [r for r in filtered if r['below_cost']]
        elif status_filter == 'missing_cost' and can_view_cost:
            filtered = [r for r in filtered if r['missing_cost']]

        if cat_id:
            filtered = [r for r in filtered if str(r['category_id'] or '') == cat_id]
        if brand_id:
            filtered = [r for r in filtered if str(r['brand_id'] or '') == brand_id]
        if vendor_id:
            if vendor_id == 'self':
                filtered = [r for r in filtered if not r['vendor_id']]
            else:
                filtered = [r for r in filtered if str(r['vendor_id'] or '') == vendor_id]

        if q:
            filtered = [r for r in filtered if q in r['_search']]

        # 5. Sort
        if sort_by == 'name_desc':
            filtered.sort(key=lambda r: r['name'].lower(), reverse=True)
        elif sort_by == 'stock_asc':
            filtered.sort(key=lambda r: (r['stock_quantity'], r['name'].lower()))
        elif sort_by == 'stock_desc':
            filtered.sort(key=lambda r: (-r['stock_quantity'], r['name'].lower()))
        elif sort_by == 'expiry_asc':
            filtered.sort(key=lambda r: (0 if r['expiry_date'] else 1, r['expiry_date'] or '9999-12-31', r['name'].lower()))
        elif sort_by == 'price_asc':
            filtered.sort(key=lambda r: (r['selling_price'], r['name'].lower()))
        elif sort_by == 'price_desc':
            filtered.sort(key=lambda r: (-r['selling_price'], r['name'].lower()))
        elif sort_by == 'margin_asc' and can_view_cost:
            filtered.sort(key=lambda r: (0 if r['margin_pct'] is not None else 1, r['margin_pct'] if r['margin_pct'] is not None else 9999))
        elif sort_by == 'margin_desc' and can_view_cost:
            filtered.sort(key=lambda r: (0 if r['margin_pct'] is not None else 1, -(r['margin_pct'] if r['margin_pct'] is not None else -9999)))
        else:
            filtered.sort(key=lambda r: r['name'].lower())

        # 6. Strictly paginate
        try:
            page = max(1, int(request.query_params.get('page') or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = min(200, max(1, int(request.query_params.get('page_size') or 25)))
        except (TypeError, ValueError):
            page_size = 25

        total_count = len(filtered)
        total_pages = max(1, math.ceil(total_count / page_size)) if total_count > 0 else 1
        if page > total_pages:
            page = total_pages
        start = (page - 1) * page_size
        page_items = []
        for r in filtered[start:start + page_size]:
            item_clean = {k: v for k, v in r.items() if not k.startswith('_')}
            page_items.append(item_clean)

        facets = {
            'categories': sorted([{'id': k, 'name': v} for k, v in categories_map.items()], key=lambda x: x['name'].lower()),
            'brands': sorted([{'id': k, 'name': v} for k, v in brands_map.items()], key=lambda x: x['name'].lower()),
            'vendors': sorted([{'id': k, 'name': v} for k, v in vendors_map.items()], key=lambda x: x['name'].lower()),
        }

        return Response({
            'summary': summary,
            'facets': facets,
            'count': total_count,
            'page': page,
            'page_size': page_size,
            'total_pages': total_pages,
            'results': page_items,
        })
